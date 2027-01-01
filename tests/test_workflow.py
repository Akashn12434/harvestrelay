"""Scripted model outputs only. All board reads, writes and restarts use real MCP."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from app.agents import AgentError, Interpretation, OpenAIProvider, Review
from app.blackboard import BlackboardError, connect_blackboard
from app.models import DeliveryRun, Evidence, StockLot
from app.workflow import DeliveryWorkflow, WorkflowError

DATA = json.loads((Path(__file__).resolve().parents[1] / "scenarios" / "benchmarks.json").read_text())
RUN = DeliveryRun.model_validate_json(json.dumps(DATA["delivery_run"]))
PASS = {"verdict": "pass", "reason": "The proposal follows the current restrictions."}
CHALLENGE = {"verdict": "challenge", "reason": "Check the restaurant permission with the coordinator."}
LIMIT = {"action": "restriction", "grade": "small", "order_id": "restaurant", "kg": 2,
         "reason": "The restaurant limits small tomatoes to 2 kg."}
SUPPLY = {"action": "stock", "grade": "standard", "order_id": None, "kg": 2,
          "reason": "Grower B reports 2 kg of standard tomatoes."}
AMBIGUOUS = {"action": "clarify", "grade": None, "order_id": None, "kg": None,
             "reason": "Which grade and unit did the grower mean?"}


def message(source: str, sender: str, quote: str) -> Evidence:
    return Evidence(source_id=source, sender=sender, quote=quote,
                    timestamp=datetime(2027, 1, 1, 7, 15, tzinfo=timezone.utc))


BUYER = message("buyer-2", "restaurant", "Only 2 kg of the small ones today. The rest must be regular.")
GROWER = message("grower-2", "B", "I have 2 kg of standard tomatoes for this run.")


class ScriptedProvider:
    """Fixture provider. It supplies predetermined outputs and never invokes a model."""

    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls = []

    async def complete(self, *, instructions, data, schema):
        self.calls.append((schema, data))
        output = self.outputs.pop(0)
        if isinstance(output, Exception):
            raise output
        if schema is Review and "evidence_ids" not in output:
            output = {**output, "evidence_ids": [data["evidence"][-1]["id"]]}
        return schema.model_validate_json(json.dumps(output))


class WorkflowIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="harvestrelay-workflow-")
        self.addCleanup(temp.cleanup)
        self.storage = Path(temp.name)

    def connect(self):
        return connect_blackboard(self.storage, RUN.run_id)

    async def test_replacement_reopening_restart_and_new_supply(self):
        provider = ScriptedProvider(PASS, LIMIT, PASS)
        async with self.connect() as board:
            workflow = DeliveryWorkflow(board, provider)
            initial = await workflow.initialize(RUN)
            self.assertEqual([row.fulfilled_kg for row in initial.plan.allocations], [8, 10, 2])
            self.assertTrue((await workflow.approve(initial.revision)).approved)
            reduced = await workflow.submit(BUYER)
            self.assertFalse(reduced.approved)
            self.assertEqual([row.fulfilled_kg for row in reduced.plan.allocations], [8, 8, 4])
            self.assertEqual(provider.calls[1][0], Interpretation)
            self.assertEqual(provider.calls[2][0], Review)
            evidence = provider.calls[2][1]["evidence"]
            current = next(row for row in evidence if row["provenance"]["source_id"] == BUYER.source_id)
            self.assertEqual(current["provenance"]["quote"], BUYER.quote)
            self.assertEqual(current["data"]["value"]["max_substitute_kg"], 2)
            records = (await board.packet())["snapshot"]["records"]
            old = next(row for row in records if row["id"] == initial.decision_id)
            self.assertEqual(old["status"], "reopened")
            withdrawn = next(row for row in records if row["id"] in old["closure_basis"]
                             and row["status"] == "withdrawn")
            self.assertEqual(old["reopened_by_event_id"], withdrawn["updated_event_id"])
            self.assertEqual(json.loads(withdrawn["content"])["data"]["value"]["max_substitute_kg"], 6)
            self.assertTrue(any(row["type"] == "observation" and row["provenance"]["quote"] == BUYER.quote
                                for row in records))
            self.assertEqual(await workflow.submit(BUYER), reduced)
            self.assertEqual(len(provider.calls), 3)
            with self.assertRaisesRegex(WorkflowError, "Stale"):
                await workflow.approve(initial.revision)
        async with self.connect() as board:
            self.assertEqual(await DeliveryWorkflow(board).recover(), reduced)
            fresh = ScriptedProvider(SUPPLY, PASS)
            workflow = DeliveryWorkflow(board, fresh)
            final = await workflow.submit(GROWER)
            self.assertEqual([row.fulfilled_kg for row in final.plan.allocations], [8, 10, 4])
            self.assertEqual(final.plan.fulfilled_kg, 22)
            self.assertEqual(final.plan.allocations[1].lots[-1].kg, 2)
            self.assertEqual(final.review.verdict, "pass")
            self.assertEqual(await workflow.submit(GROWER), final)
            self.assertEqual(len(fresh.calls), 2)
            approved = await workflow.approve(final.revision)
            self.assertTrue(approved.approved)
            self.assertEqual(await workflow.approve(final.revision), approved)
        async with self.connect() as board:
            self.assertEqual(await DeliveryWorkflow(board).recover(), approved)

    async def test_ambiguous_input_requires_coordinator_and_survives_restart(self):
        unclear = message("unclear", "B", "I can send another six")
        async with self.connect() as board:
            workflow = DeliveryWorkflow(board, ScriptedProvider(PASS, AMBIGUOUS))
            await workflow.initialize(RUN)
            pending = await workflow.submit(unclear)
            self.assertEqual(pending.plan.status, "blocked")
            self.assertEqual(pending.run.stock_lots, RUN.stock_lots)
            self.assertIn("unclear", pending.clarifications)
            with self.assertRaisesRegex(WorkflowError, "pending"):
                await workflow.approve(pending.revision)
        async with self.connect() as board:
            workflow = DeliveryWorkflow(board, ScriptedProvider(PASS))
            self.assertEqual(await workflow.recover(), pending)
            correction = Interpretation.model_validate(SUPPLY)
            confirmed = await workflow.confirm(unclear.source_id, correction)
            self.assertEqual(confirmed.plan.fulfilled_kg, 22)
            self.assertEqual(confirmed.clarifications, {})
            self.assertEqual(await workflow.confirm(unclear.source_id, correction), confirmed)
            with self.assertRaisesRegex(WorkflowError, "different"):
                await workflow.confirm(unclear.source_id, Interpretation.model_validate({**SUPPLY, "kg": 6}))

    async def test_review_challenge_blocks_approval_until_resolution_and_fresh_review(self):
        async with self.connect() as board:
            workflow = DeliveryWorkflow(board, ScriptedProvider(CHALLENGE))
            challenged = await workflow.initialize(RUN)
            challenge_id, = challenged.challenges
            self.assertIsNone(challenged.review)
            with self.assertRaisesRegex(WorkflowError, "challenges"):
                await workflow.approve(challenged.revision)
        async with self.connect() as board:
            workflow = DeliveryWorkflow(board, ScriptedProvider(PASS))
            self.assertEqual(await workflow.recover(), challenged)
            resolved = await workflow.resolve_challenge(challenge_id, "Verified against the order.")
            self.assertEqual(resolved.challenges, {})
            self.assertEqual(resolved.review.verdict, "pass")
            self.assertEqual(await workflow.resolve_challenge(challenge_id, "Verified against the order."), resolved)
            self.assertTrue((await workflow.approve(resolved.revision)).approved)
            rows = (await board.packet())["snapshot"]["records"]
            self.assertTrue(any(row["type"] == "challenge" and row["status"] == "resolved" for row in rows))
            self.assertTrue(any(row["type"] == "resolution" for row in rows))

    async def test_interrupted_review_and_invalid_citations_fail_closed(self):
        invalid = {**PASS, "evidence_ids": ["invented-record"]}
        async with self.connect() as board:
            workflow = DeliveryWorkflow(board, ScriptedProvider(invalid))
            with self.assertRaisesRegex(AgentError, "cite"):
                await workflow.initialize(RUN)
            draft = await workflow.recover()
            with self.assertRaisesRegex(WorkflowError, "independent review"):
                await workflow.approve(draft.revision)
        async with self.connect() as board:
            workflow = DeliveryWorkflow(board, ScriptedProvider(PASS))
            ready = await workflow.prepare()
            self.assertEqual(ready.decision_id, draft.decision_id)
            self.assertEqual(ready.review.verdict, "pass")

    async def test_python_rejects_unsupported_units_and_wrong_sender(self):
        async with self.connect() as board:
            workflow = DeliveryWorkflow(board, ScriptedProvider(PASS, SUPPLY))
            await workflow.initialize(RUN)
            pending = await workflow.submit(message("unitless", "B", "I have two standard ones"))
            self.assertEqual(pending.plan.status, "blocked")
            self.assertEqual(pending.run.stock_lots, RUN.stock_lots)
            with self.assertRaisesRegex(WorkflowError, "buyer"):
                await workflow.confirm("unitless", Interpretation.model_validate(LIMIT))

    async def test_conflicting_replay_and_stale_revision(self):
        async with self.connect() as board:
            workflow = DeliveryWorkflow(board, ScriptedProvider(PASS, LIMIT, PASS))
            await workflow.initialize(RUN)
            ready = await workflow.submit(BUYER)
            with self.assertRaises(BlackboardError):
                await workflow.submit(message(BUYER.source_id, "restaurant", "Only 1 kg of small tomatoes."))
            self.assertEqual(await workflow.recover(), ready)
            await board.record(key="new-note", record_type="observation",
                               content={"kind": "note", "data": {"text": "Coordinator checked dispatch."}})
            with self.assertRaisesRegex(WorkflowError, "Stale"):
                await workflow.approve(ready.revision)

    async def test_invalid_saved_plan_cannot_be_approved(self):
        async with self.connect() as board:
            workflow = DeliveryWorkflow(board, ScriptedProvider(PASS))
            state = await workflow.initialize(RUN)
            rows = (await board.packet())["snapshot"]["records"]
            original = next(row for row in rows if row["id"] == state.decision_id)
            bad = json.loads(original["content"])
            bad["data"]["allocations"][1]["lots"][0]["kg"] += 1
            decision = await board.record(key="invalid-plan", record_type="decision", content=bad,
                                          closure_basis=original["closure_basis"])
            await board.record(
                key="invalid-review", record_type="observation",
                content={"kind": "review", "data": {"decision_id": decision["record_id"],
                         "result": state.review.model_dump(mode="json")}},
            )
            with self.assertRaisesRegex(ValueError, "Excess fulfillment"):
                await workflow.approve((await board.packet())["revision"])

    async def test_stock_below_packed_blocks_review_and_approval(self):
        async with self.connect() as board:
            provider = ScriptedProvider(PASS, {**SUPPLY, "kg": 7})
            workflow = DeliveryWorkflow(board, provider)
            await workflow.initialize(RUN)
            state = await workflow.submit(message("short", "A", "We have 7 kg of standard tomatoes."))
            self.assertEqual(state.plan.status, "blocked")
            self.assertIn("8 kg already packed", state.plan.blockers[0])
            self.assertEqual(len(provider.calls), 2)
            with self.assertRaisesRegex(WorkflowError, "No valid allocation"):
                await workflow.approve(state.revision)

    async def test_restart_between_replacement_and_withdrawal(self):
        update = message("a-2", "A", "We have 16 kg of standard tomatoes.")
        result = Interpretation.model_validate({**SUPPLY, "kg": 16})
        async with self.connect() as board:
            workflow = DeliveryWorkflow(board, ScriptedProvider(PASS))
            initial = await workflow.initialize(RUN)
            rows = (await board.packet())["snapshot"]["records"]
            old = next(row for row in rows if "A-standard" in row["content"] and row["type"] == "claim")
            # Stop after the real first writes of a stock replacement, before the withdrawal.
            await workflow._record("message:a-2", "message", update.model_dump(mode="json"), evidence=update)
            await workflow._record("intake:a-2", "intake", {
                "source_id": update.source_id, "result": result.model_dump(mode="json"),
            })
            await workflow._store_fact(
                StockLot(lot_id="A-standard", grower_id="A", grade="standard", total_kg=16, evidence=update),
                update.source_id, replaces=old["id"],
            )
        async with self.connect() as board:
            provider = ScriptedProvider(PASS)
            workflow = DeliveryWorkflow(board, provider)
            pending = await workflow.recover()
            self.assertEqual(pending.plan.status, "blocked")
            self.assertEqual(pending.run.orders[0].packed_kg, 8)
            with self.assertRaisesRegex(WorkflowError, "pending"):
                await workflow.approve(pending.revision)
            recovered = await workflow.submit(update)
            self.assertEqual(recovered.plan.fulfilled_kg, 22)
            self.assertEqual([call[0] for call in provider.calls], [Review])
            rows = (await board.packet())["snapshot"]["records"]
            self.assertEqual(next(row for row in rows if row["id"] == initial.decision_id)["status"], "reopened")
            self.assertEqual(await workflow.submit(update), recovered)

    async def test_seed_and_old_message_replays_cannot_restore_superseded_stock(self):
        async with self.connect() as board:
            provider = ScriptedProvider(PASS, {**SUPPLY, "grade": "small", "kg": 4}, PASS)
            workflow = DeliveryWorkflow(board, provider)
            initial = await workflow.initialize(RUN)
            self.assertEqual(await workflow.initialize(RUN), initial)
            updated = await workflow.submit(message("b-1", "B", "Only 4 kg of small tomatoes are available."))
            self.assertEqual(updated.plan.fulfilled_kg, 18)
            self.assertEqual(await workflow.submit(RUN.stock_lots[1].evidence), updated)
            self.assertEqual(await workflow.initialize(RUN), updated)
            with self.assertRaises(BlackboardError):
                await workflow.initialize(RUN.model_copy(update={"stock_lots": RUN.stock_lots[:1]}))
            self.assertEqual(await workflow.recover(), updated)

    async def test_failed_intake_and_retry_keep_the_observation(self):
        async with self.connect() as board:
            provider = ScriptedProvider(PASS, AgentError("Fixture failure"), LIMIT, PASS)
            workflow = DeliveryWorkflow(board, provider)
            await workflow.initialize(RUN)
            with self.assertRaisesRegex(AgentError, "Fixture failure"):
                await workflow.submit(BUYER)
            pending = await workflow.recover()
            self.assertEqual(pending.run.pending_evidence, (BUYER,))
            self.assertEqual(pending.plan.status, "blocked")
            recovered = await workflow.submit(BUYER)
            self.assertEqual(recovered.plan.allocations[1].fulfilled_kg, 8)
            self.assertFalse(recovered.run.pending_evidence)
            self.assertEqual(await workflow.submit(BUYER), recovered)
            self.assertEqual(len(provider.calls), 4)


class ProviderConfigurationTests(unittest.TestCase):
    def test_openai_requires_explicit_configuration(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "", "OPENAI_MODEL": ""}):
            with self.assertRaisesRegex(AgentError, "OPENAI_API_KEY"):
                OpenAIProvider()

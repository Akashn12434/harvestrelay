"""End-to-end checks against the bundled Node server, using isolated storage."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from app.blackboard import BUNDLE, BlackboardError, connect_blackboard


class BlackboardIntegrationTest(unittest.IsolatedAsyncioTestCase):
    def test_pinned_bundle(self):
        self.assertEqual(
            hashlib.sha256(BUNDLE.read_bytes()).hexdigest(),
            "e187f0f3e60d338741de00eec259605d31cdb9531d41437c885c6448dfef121d",
        )

    async def test_delivery_run_survives_restart_and_reopens_decision(self):
        board_id = "tomatoes-run-001"
        task = "Recover confirmed tomato orders for one delivery run"
        restriction = {"buyer_id": "restaurant", "substitute": "small tomatoes", "max_kg": 6}
        evidence = {"source_id": "buyer-message-1", "quote": "Up to 6 kg of small tomatoes is fine."}
        allocation = {"buyer_id": "restaurant", "standard_kg": 6, "small_kg": 4}

        with tempfile.TemporaryDirectory(prefix="harvestrelay-") as temp:
            storage = Path(temp)
            board_dir = storage / board_id
            async with connect_blackboard(storage, board_id) as board:
                opened = await board.open(task)
                self.assertTrue(opened["created"])
                self.assertEqual(opened["blackboard_id"], board_id)
                original = await board.record(
                    key="restriction-1", record_type="claim", content=restriction, provenance=evidence
                )
                decision = await board.record(
                    key="allocation-1", record_type="decision", content=allocation,
                    closure_basis=[original["record_id"]],
                )
                before_restart = await board.packet()
                self.assertEqual(before_restart["revision"], 3)

            # Exiting the stdio context closes the first process before starting the next.
            self.assertTrue((board_dir / "events.jsonl").is_file())
            saved = json.loads((board_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(saved, before_restart["snapshot"])

            async with connect_blackboard(storage, board_id) as board:
                reopened = await board.open(task)
                self.assertFalse(reopened["created"])
                recovered = await board.packet()
                self.assertEqual(recovered, before_restart)
                records = {item["id"]: item for item in recovered["snapshot"]["records"]}
                claim = records[original["record_id"]]
                self.assertEqual(json.loads(claim["content"]), restriction)
                self.assertEqual(claim["provenance"]["quote"], evidence["quote"])
                self.assertEqual(claim["provenance"]["source_id"], evidence["source_id"])
                plan = records[decision["record_id"]]
                self.assertEqual(json.loads(plan["content"]), allocation)
                self.assertEqual(plan["status"], "active")
                self.assertEqual(plan["closure_basis"], [claim["id"]])
                print(f"Restart: revision {recovered['revision']}, identical snapshot and digest")

                withdrawal = await board.withdraw(key="withdraw-1", record_id=claim["id"])
                self.assertEqual(withdrawal["reopened_decisions"], [plan["id"]])
                changed = await board.packet()
                records = {item["id"]: item for item in changed["snapshot"]["records"]}
                self.assertEqual(records[claim["id"]]["status"], "withdrawn")
                self.assertEqual(records[plan["id"]]["status"], "reopened")
                self.assertEqual(records[plan["id"]]["reopened_by_event_id"], withdrawal["event_id"])
                print(f"Withdrawal: {claim['id']} withdrawn, {plan['id']} reopened at revision {changed['revision']}")

                replacement = {
                    "key": "restriction-2",
                    "record_type": "claim",
                    "content": {**restriction, "max_kg": 2},
                    "provenance": {"source_id": "buyer-message-2", "quote": "Only 2 kg of small tomatoes today."},
                }
                new_claim = await board.record(**replacement)
                self.assertFalse(new_claim["deduped"])
                updated = await board.packet()
                records = {item["id"]: item for item in updated["snapshot"]["records"]}
                self.assertEqual(records[new_claim["record_id"]]["status"], "active")
                self.assertEqual(json.loads(records[new_claim["record_id"]]["content"])["max_kg"], 2)
                self.assertEqual(records[plan["id"]]["status"], "reopened")
                self.assertEqual(updated["revision"], 5)

                replay = await board.record(**replacement)
                self.assertTrue(replay["deduped"])
                self.assertEqual(replay["event_id"], new_claim["event_id"])
                self.assertEqual(replay["record_id"], new_claim["record_id"])
                self.assertEqual(replay["revision"], new_claim["revision"])
                self.assertEqual(await board.packet(), updated)
                print(f"Replay: deduped, same record {replay['record_id']} and revision {replay['revision']}")

            events = (board_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(events), 5)
            self.assertEqual([json.loads(line)["revision"] for line in events], [1, 2, 3, 4, 5])
            print(f"Event log: {len(events)} events, {len(records)} records, replacement limit 2 kg")

    async def test_rejects_unknown_dependency_and_conflicting_replay(self):
        with tempfile.TemporaryDirectory(prefix="harvestrelay-") as temp:
            async with connect_blackboard(Path(temp), "validation-run") as board:
                await board.open("Verify invalid requests leave the board intact")
                with self.assertRaisesRegex(BlackboardError, "invalid_dependency"):
                    await board.record(
                        key="invalid-plan", record_type="decision", content={"small_kg": 4},
                        closure_basis=["missing-record"],
                    )
                await board.record(key="buyer-limit", record_type="claim", content={"max_kg": 6})
                before = await board.packet()
                self.assertEqual(before["revision"], 2)
                with self.assertRaises(BlackboardError):
                    await board.record(key="buyer-limit", record_type="claim", content={"max_kg": 2})
                self.assertEqual(await board.packet(), before)

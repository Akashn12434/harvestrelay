"""Single-writer orchestration. Every operation reads the current Blackboard snapshot."""

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from .agents import Interpretation, Review, StructuredProvider, interpret, review
from .allocation import allocate, validate_allocation
from .blackboard import Blackboard
from .models import AllocationPlan, BuyerRestriction, DeliveryRun, Evidence, StockLot


class WorkflowError(ValueError):
    """A delivery run requires clarification, a fresh review, or a new revision."""


@dataclass(frozen=True)
class RunState:
    revision: int
    run: DeliveryRun
    plan: AllocationPlan | None
    decision_id: str | None
    review: Review | None
    challenges: dict[str, str]
    clarifications: dict[str, str]
    approved: bool


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _provenance(message: Evidence | None) -> dict[str, str] | None:
    if message is None:
        return None
    return {"source_id": message.source_id, "quote": message.quote}


class _Snapshot:
    """Reconstruct the delivery run solely from the board, including incomplete writes."""

    def __init__(self, packet: dict):
        self.revision = packet["revision"]
        self.records = []
        for row in packet["snapshot"]["records"]:
            content = json.loads(row["content"])
            self.records.append({**row, "kind": content["kind"], "data": content["data"]})
        roots = self.find("run")
        if len(roots) != 1:
            raise WorkflowError("Delivery run is missing or initialization is incomplete")
        root = roots[0]
        active = [row for row in self.records
                  if row["kind"] in ("stock", "restriction") and row["status"] == "active"]
        active_ids = {row["id"] for row in active}
        # A crash between saving a replacement and withdrawing its predecessor must
        # leave a readable run, but must never make the new plan approvable.
        self.pending_withdrawals = {
            row["data"]["source_id"]: row["data"]["replaces"]
            for row in active if row["data"].get("replaces") in active_ids
        }
        self.facts = [row for row in active if row["id"] not in self.pending_withdrawals.values()]
        self.basis = [root["id"], *(row["id"] for row in self.facts)]
        # A withdrawn claim still proves that its original message was processed.
        self.completed = {row["data"]["source_id"] for row in self.records
                          if row["kind"] in ("stock", "restriction") and row["data"]["source_id"]}
        self.completed.difference_update(self.pending_withdrawals)
        self.messages = {row["data"]["source_id"]: Evidence.model_validate_json(_json(row["data"]))
                         for row in self.find("message")}
        pending = [msg for key, msg in self.messages.items() if key not in self.completed]
        self.run = DeliveryRun.model_validate_json(_json({
            **root["data"],
            "stock_lots": [row["data"]["value"] for row in self.facts if row["kind"] == "stock"],
            "restrictions": [row["data"]["value"] for row in self.facts if row["kind"] == "restriction"],
            "pending_evidence": [msg.model_dump(mode="json") for msg in pending],
        }))
        self.challenges = {row["id"]: row["data"]["reason"] for row in self.find("challenge")}
        self.clarifications = {
            row["data"]["source_id"]: row["data"]["result"]["reason"]
            for row in self.find("intake")
            if row["data"]["result"]["action"] == "clarify" and row["data"]["source_id"] not in self.completed
        }
        self.decision = next((row for row in reversed(self.records)
                              if row["kind"] == "plan" and row["status"] in ("active", "disputed")
                              and row["closure_basis"] == self.basis), None)
        self.plan = None
        self.review = None
        self.approval = None
        if self.decision:
            self.plan = AllocationPlan.model_validate_json(_json(self.decision["data"]))
            decision_id = self.decision["id"]
            reviews = [row for row in self.find("review") if row["data"]["decision_id"] == decision_id]
            if reviews and self.decision["status"] == "active":
                self.review = Review.model_validate_json(_json(reviews[-1]["data"]["result"]))
            self.approval = next((row for row in self.find("approval")
                                  if row["data"]["decision_id"] == decision_id), None)

    def find(self, kind: str) -> list[dict]:
        return [row for row in self.records if row["kind"] == kind and row["status"] == "active"]

    def interpretation(self, source_id: str, kind: str) -> Interpretation | None:
        for row in self.find(kind):
            if row["data"]["source_id"] == source_id:
                return Interpretation.model_validate(row["data"]["result"])
        return None

    def state(self) -> RunState:
        plan = self.plan
        if self.run.pending_evidence or not plan:
            blocked = allocate(self.run)
            plan = blocked if blocked.status == "blocked" else None
        return RunState(
            revision=self.revision, run=self.run, plan=plan,
            decision_id=self.decision["id"] if self.decision else None,
            review=self.review, challenges=self.challenges, clarifications=self.clarifications,
            approved=bool(self.approval and self.review and not self.challenges and not self.run.pending_evidence),
        )


def _fact(run: DeliveryRun, message: Evidence, result: Interpretation) -> StockLot | BuyerRestriction:
    """Bind a proposed update to the known sender, order and lot. Never apply a delta."""
    if result.kg is None or result.kg < 0:
        raise WorkflowError("A nonnegative whole-kilogram quantity is required")
    if result.action == "restriction":
        order = next((order for order in run.orders if order.order_id == result.order_id), None)
        if not order or order.buyer_id != message.sender or result.grade != "small":
            raise WorkflowError("Identify the buyer, order and small-tomato restriction")
        return BuyerRestriction(
            buyer_id=order.buyer_id, order_id=order.order_id, allow_substitute=result.kg > 0,
            max_substitute_kg=result.kg, evidence=message,
        )
    if result.action != "stock" or result.grade is None or result.order_id is not None:
        raise WorkflowError("Identify one grower and stock grade")
    if any(order.buyer_id == message.sender for order in run.orders):
        raise WorkflowError("A buyer cannot report grower stock")
    matching = [lot for lot in run.stock_lots if lot.grower_id == message.sender and lot.grade == result.grade]
    if len(matching) > 1:
        raise WorkflowError("More than one lot matches this grower and grade")
    return StockLot(
        lot_id=matching[0].lot_id if matching else f"{message.sender}-{result.grade}",
        grower_id=message.sender, grade=result.grade, total_kg=result.kg, evidence=message,
    )


def _check_intake(run: DeliveryRun, message: Evidence, result: Interpretation) -> Interpretation:
    if result.action == "clarify":
        return result
    try:
        _fact(run, message, result)
        # Require a literal quantity with units, or an explicit refusal. A coordinator
        # can confirm a quantity that was expressed differently in the original text.
        quantities = re.findall(r"(?<![.,\d-])(\d+)\s*(?:kg|kilograms?)\b", message.quote, re.I)
        refusal = result.action == "restriction" and result.kg == 0 and re.search(
            r"\b(?:no|never|cannot|can't|won't|reject|refuse)\b", message.quote, re.I
        )
        if "?" in message.quote or (not refusal and quantities != [str(result.kg)]):
            raise WorkflowError("Confirm the quantity, unit and intent of this message")
        if result.action == "stock":
            if not any(lot.grower_id == message.sender for lot in run.stock_lots):
                raise WorkflowError("Confirm the new grower before adding stock")
            if re.search(r"\b(?:another|more|extra|additional|less|fewer)\b", message.quote, re.I):
                raise WorkflowError("Confirm the absolute stock total rather than a change")
            grade = r"\b(?:standard|regular)\b" if result.grade == "standard" else r"\bsmall(?:er)?\b"
            if not re.search(grade, message.quote, re.I):
                raise WorkflowError("Confirm the grade of the tomatoes")
        elif result.kg and re.search(r"\b(?:never|cannot|can't|won't|reject|refuse|don't)\b", message.quote, re.I):
            raise WorkflowError("Confirm whether the buyer permits this substitution")
    except WorkflowError as error:
        return Interpretation(action="clarify", grade=None, order_id=None, kg=None, reason=str(error))
    return result


class DeliveryWorkflow:
    """Use one instance per board for all writes in the local application."""

    def __init__(self, board: Blackboard, provider: StructuredProvider | None = None):
        self.board = board
        self.provider = provider
        self._lock = asyncio.Lock()

    async def _read(self) -> _Snapshot:
        return _Snapshot(await self.board.packet())

    async def recover(self) -> RunState:
        """Read-only recovery. No seed data or model credentials are required."""
        async with self._lock:
            return (await self._read()).state()

    async def inspect(self) -> tuple[RunState, list[dict]]:
        """Return the dashboard state and its supporting records from the same revision."""
        async with self._lock:
            view = await self._read()
            return view.state(), view.records

    async def _record(self, key: str, kind: str, data: dict, *, record_type: str = "observation",
                      basis: list[str] | None = None, evidence: Evidence | None = None) -> dict:
        return await self.board.record(
            key=key, record_type=record_type, content={"kind": kind, "data": data},
            closure_basis=basis, provenance=_provenance(evidence),
        )

    async def _store_fact(
        self, value: StockLot | BuyerRestriction, source_id: str | None, replaces: str | None = None,
    ) -> None:
        kind = "stock" if isinstance(value, StockLot) else "restriction"
        identity = value.lot_id if isinstance(value, StockLot) else value.order_id
        key = f"fact:{source_id}" if source_id else f"initial:{kind}:{identity}"
        data = {"source_id": source_id, "value": value.model_dump(mode="json"), "replaces": replaces}
        await self._record(key, kind, data, record_type="claim", evidence=value.evidence)

    async def initialize(self, run: DeliveryRun) -> RunState:
        async with self._lock:
            if run.run_id != self.board.board_id or run.board_id != run.run_id:
                raise WorkflowError("The delivery-run ID must be the Blackboard board ID")
            if run.pending_evidence:
                raise WorkflowError("Submit pending messages separately after initialization")
            await self.board.open("HarvestRelay delivery run")
            # An initialization retry must use the identical seed, including stock and rules.
            seed = _json(run.model_dump(mode="json")).encode("utf-8")
            await self._record("seed", "seed", {"sha256": hashlib.sha256(seed).hexdigest()})
            # The root is written last. An interrupted seed cannot appear ready for approval.
            for fact in (*run.stock_lots, *run.restrictions):
                await self._store_fact(fact, fact.evidence.source_id if fact.evidence else None)
            await self._record("run", "run", run.model_dump(
                mode="json", exclude={"stock_lots", "restrictions", "pending_evidence"}
            ))
            return await self._prepare()

    async def submit(self, message: Evidence) -> RunState:
        async with self._lock:
            view = await self._read()
            source_id = message.source_id
            if source_id in view.completed and source_id not in view.messages:
                # A preloaded offer can be replayed even after it has been superseded.
                initial = next(row for row in view.records
                               if row["kind"] in ("stock", "restriction") and row["data"]["source_id"] == source_id)
                if initial["data"]["value"]["evidence"] != message.model_dump(mode="json"):
                    raise WorkflowError("Source ID already belongs to a different message")
                return await self._prepare()
            if any(msg.source_id != source_id for msg in view.run.pending_evidence):
                raise WorkflowError("Finish the pending message before submitting another")
            await self._record(f"message:{source_id}", "message", message.model_dump(mode="json"),
                               evidence=message)
            if source_id in view.completed:
                return await self._prepare()
            result = view.interpretation(source_id, "confirmation") or view.interpretation(source_id, "intake")
            if result is None:
                if self.provider is None:
                    raise WorkflowError("An intake provider is required to interpret a new message")
                result = _check_intake(view.run, message, await interpret(self.provider, view.run, message))
                await self._record(f"intake:{source_id}", "intake",
                                   {"source_id": source_id, "result": result.model_dump(mode="json")})
            if result.action == "clarify":
                return (await self._read()).state()
            return await self._apply(view, message, result)

    async def confirm(self, source_id: str, correction: Interpretation) -> RunState:
        async with self._lock:
            view = await self._read()
            previous = view.interpretation(source_id, "confirmation")
            if previous is not None and previous != correction:
                raise WorkflowError("This message already has a different coordinator confirmation")
            if source_id not in view.clarifications and previous is None:
                raise WorkflowError("This message is not awaiting coordinator confirmation")
            if source_id in view.completed:
                return await self._prepare()
            message = view.messages[source_id]
            _fact(view.run, message, correction)
            await self._record(f"confirm:{source_id}", "confirmation",
                               {"source_id": source_id, "result": correction.model_dump(mode="json")})
            return await self._apply(view, message, correction)

    async def _apply(self, view: _Snapshot, message: Evidence, result: Interpretation) -> RunState:
        if message.source_id in view.pending_withdrawals:
            await self.board.withdraw(key=f"replace:{message.source_id}",
                                      record_id=view.pending_withdrawals[message.source_id])
            return await self._prepare()
        value = _fact(view.run, message, result)
        field = "lot_id" if isinstance(value, StockLot) else "order_id"
        old = next((row for row in view.facts
                    if row["data"]["value"].get(field) == getattr(value, field)), None)
        if old:
            # Blackboard reopens decisions that directly cite the withdrawn fact.
            await self._store_fact(value, message.source_id, replaces=old["id"])
            await self.board.withdraw(key=f"replace:{message.source_id}", record_id=old["id"])
        else:
            if view.decision:
                # A new lot or restriction did not exist in the previous closure basis.
                await self.board.withdraw(key=f"invalidate:{message.source_id}", record_id=view.decision["id"])
            await self._store_fact(value, message.source_id)
        return await self._prepare()

    async def prepare(self) -> RunState:
        """Resume a proposal or an interrupted review without resubmitting messages."""
        async with self._lock:
            return await self._prepare()

    async def _prepare(self) -> RunState:
        view = await self._read()
        if view.run.pending_evidence or view.challenges:
            return view.state()
        if view.decision is None:
            plan = allocate(view.run)
            if plan.status == "blocked":
                return view.state()
            await self._record(
                "plan:" + ":".join(view.basis), "plan", plan.model_dump(mode="json"),
                record_type="decision", basis=view.basis,
            )
            # The reviewer receives a fresh board snapshot, not the intake agent's context.
            view = await self._read()
        if view.review or self.provider is None:
            return view.state()
        if not view.decision or not view.plan or view.decision["status"] != "active":
            raise WorkflowError("No active proposal is available for review")
        validate_allocation(view.run, view.plan)
        evidence = [{"id": row["id"], "kind": row["kind"], "data": row["data"],
                     "provenance": row["provenance"]}
                    for row in view.records if row["id"] in view.basis]
        finding = await review(self.provider, view.run, view.plan, evidence)
        if (await self.board.packet())["revision"] != view.revision:
            raise WorkflowError("Board changed during review. Refresh before retrying.")
        decision_id = view.decision["id"]
        data = {"decision_id": decision_id, "result": finding.model_dump(mode="json")}
        key = f"review:{decision_id}:{view.revision}"
        if finding.verdict == "challenge":
            await self.board.review_action(
                key=key, action="challenge", record_id=decision_id,
                content={"kind": "challenge", "data": {**data, "reason": finding.reason}},
            )
        else:
            await self._record(key, "review", data, basis=[decision_id, *finding.evidence_ids])
        return (await self._read()).state()

    async def resolve_challenge(self, challenge_id: str, reason: str) -> RunState:
        async with self._lock:
            view = await self._read()
            if not reason.strip() or not any(row["kind"] == "challenge" and row["id"] == challenge_id
                                             for row in view.records):
                raise WorkflowError("Provide a known challenge and a coordinator explanation")
            await self.board.review_action(
                key=f"resolve:{challenge_id}", action="resolve", record_id=challenge_id,
                content={"kind": "resolution", "data": {"reason": reason.strip()}},
            )
            return await self._prepare()

    async def approve(self, expected_revision: int) -> RunState:
        async with self._lock:
            view = await self._read()
            state = view.state()
            if expected_revision != view.revision:
                if (state.approved and view.approval["data"]["revision"] == expected_revision
                        and view.revision == expected_revision + 1):
                    return state
                raise WorkflowError("Stale board revision. Refresh the proposal before approval.")
            if state.challenges or state.run.pending_evidence:
                raise WorkflowError("Resolve all challenges and pending messages before approval")
            if not state.plan or state.plan.status != "proposed" or not state.decision_id:
                raise WorkflowError("No valid allocation is available for approval")
            if not state.review or state.review.verdict != "pass":
                raise WorkflowError("An independent review must pass before approval")
            validate_allocation(state.run, state.plan)
            if state.plan != allocate(state.run):
                raise WorkflowError("The proposal no longer matches the deterministic allocation")
            if not state.approved:
                await self._record(
                    f"approve:{state.decision_id}", "approval",
                    {"decision_id": state.decision_id, "revision": expected_revision},
                    record_type="decision", basis=[state.decision_id, *view.basis],
                )
            return (await self._read()).state()

"""Read-only dashboard projections. Planning and safety checks stay in Python."""

import json

from .models import AllocationPlan, DeliveryRun
from .workflow import RunState


def _rows(run: DeliveryRun, plan: AllocationPlan | None) -> list[dict]:
    grades = {lot.lot_id: lot.grade for lot in run.stock_lots}
    rules = {rule.order_id: rule for rule in run.restrictions}
    allocations = {row.order_id: row for row in plan.allocations} if plan else {}
    rows = []
    for order in sorted(run.orders, key=lambda item: item.confirmation_order):
        rule = rules.get(order.order_id)
        row = allocations.get(order.order_id)
        quantities = {"standard": 0, "small": 0}
        if row:
            for lot in row.lots:
                quantities[grades[lot.lot_id]] += lot.kg
        rows.append({
            "order_id": order.order_id, "buyer": order.buyer_id, "ordered": order.confirmed_kg,
            "packed": order.packed_kg, "limit": rule.max_substitute_kg if rule else 0,
            "standard": quantities["standard"] if row else None,
            "substitute": quantities["small"] if row else None,
            "unmet": row.unmet_kg if row else None, "reason": row.reason if row else None,
        })
    return rows


def _evidence(record: dict) -> dict:
    value = record["data"].get("value", {})
    if record["kind"] == "stock":
        label = f"Grower {value['grower_id']} · {value['total_kg']} kg {value['grade']}"
    elif record["kind"] == "restriction":
        label = f"{value['buyer_id']} · {value['max_substitute_kg']} kg substitute limit"
    elif record["kind"] == "message":
        label = record["data"]["sender"]
    else:
        label = "Confirmed orders and packed stock"
    return {"id": record["id"], "kind": record["kind"], "status": record["status"],
            "label": label, "quote": record["provenance"]["quote"],
            "source": record["provenance"]["source_id"]}


def dashboard(state: RunState, records: list[dict], mode: str) -> dict:
    run = state.run
    plan = state.plan if state.plan and state.plan.status == "proposed" else None
    ordered = sum(order.confirmed_kg for order in run.orders)
    evidence = {row["id"]: _evidence(row) for row in records
                if row["kind"] in ("run", "stock", "restriction", "message")}
    history = []
    for row in reversed(records):
        if row["kind"] != "plan":
            continue
        previous = AllocationPlan.model_validate_json(json.dumps(row["data"]))
        reason = next((fact["id"] for fact in records
                       if row.get("reopened_by_event_id") and
                       fact["updated_event_id"] == row["reopened_by_event_id"] and
                       fact["id"] in row["closure_basis"]), None)
        history.append({
            "id": row["id"], "status": row["status"], "fulfilled": previous.fulfilled_kg,
            "basis": row["closure_basis"], "reopened_by": reason,
            "orders": [{"id": item.order_id, "fulfilled": item.fulfilled_kg}
                       for item in previous.allocations],
        })
    return {
        "mode": mode, "run_id": run.run_id, "delivery_date": run.delivery_date,
        "revision": state.revision, "decision_id": state.decision_id, "approved": state.approved,
        "metrics": {
            "ordered": ordered, "fulfilled": plan.fulfilled_kg if plan else None,
            "shortfall": ordered - plan.fulfilled_kg if plan else None,
            "unused": sum(item.kg for item in plan.unused_stock) if plan else None,
        },
        "buyers": _rows(run, plan), "growers": sorted({lot.grower_id for lot in run.stock_lots}),
        "unused_stock": plan.unused_stock if plan else [],
        "blockers": state.plan.blockers if state.plan else [],
        "review": state.review, "challenges": state.challenges,
        "pending": run.pending_evidence, "clarifications": state.clarifications,
        "evidence": evidence, "history": history,
    }

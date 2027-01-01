"""Deterministic allocation of standard and small tomatoes for one delivery run."""

from collections import Counter
from itertools import product

from .models import (
    AllocationPlan, DeliveryRun, Grade, LotQuantity, OrderAllocation, UnusedStock,
)


def _best_split(
    demand: tuple[int, ...], caps: tuple[int, ...], standard: int, small: int,
) -> tuple[tuple[int, int], ...]:
    """Return (standard, small) per order, in confirmation order.

    Standard stock can serve every order. Only the shortfall after using it
    needs substitutes. For each feasible split of that minimum quantity,
    giving the remaining standard stock to the earliest orders is optimal.
    """
    required = min(small, sum(caps), max(0, sum(demand) - standard))
    if not demand:
        return ()

    best_score = None
    best_split = ()
    # The final order receives the balance, so it needs no search dimension.
    ranges = [range(min(cap, required) + 1) for cap in caps[:-1]]
    for prefix in product(*ranges):
        last = required - sum(prefix)
        if not 0 <= last <= caps[-1]:
            continue
        substitutes = (*prefix, last)
        remaining = standard
        regular = []
        for needed, substitute in zip(demand, substitutes):
            quantity = min(remaining, needed - substitute)
            regular.append(quantity)
            remaining -= quantity
        fulfilled = tuple(a + b for a, b in zip(regular, substitutes))
        score = (sum(fulfilled), fulfilled, -sum(substitutes), tuple(regular))
        if best_score is None or score > best_score:
            best_score = score
            best_split = tuple(zip(regular, substitutes))
    return best_split


def allocate(run: DeliveryRun) -> AllocationPlan:
    """Protect packed stock, optimize remaining demand, and check the result."""
    lots = {lot.lot_id: lot for lot in run.stock_lots}
    limits = {rule.order_id: rule.max_substitute_kg for rule in run.restrictions}
    orders = sorted(run.orders, key=lambda order: order.confirmation_order)
    available = {lot.lot_id: lot.total_kg for lot in run.stock_lots}
    blockers = [
        f"Clarify message {message.source_id} from {message.sender} before approval."
        for message in run.pending_evidence
    ]
    demand = []
    caps = []
    for order in orders:
        packed_small = 0
        for item in order.packed:
            available[item.lot_id] -= item.kg
            if lots[item.lot_id].grade == "small":
                packed_small += item.kg
        limit = limits.get(order.order_id, 0)
        if packed_small > limit:
            blockers.append(f"{order.order_id} has {packed_small} kg of small tomatoes packed, "
                            f"above the permitted {limit} kg.")
        if order.packed_kg < order.confirmed_kg:
            needed = order.confirmed_kg - order.packed_kg
            demand.append(needed)
            caps.append(min(needed, limit - packed_small))

    for lot_id, remaining in available.items():
        if remaining < 0:
            blockers.append(f"Lot {lot_id} has {lots[lot_id].total_kg} kg reported but "
                            f"{lots[lot_id].total_kg - remaining} kg already packed.")
    if blockers:
        return AllocationPlan(run_id=run.run_id, status="blocked", blockers=tuple(blockers))

    by_grade: dict[Grade, list[str]] = {"standard": [], "small": []}
    for lot in sorted(run.stock_lots, key=lambda lot: lot.lot_id):
        by_grade[lot.grade].append(lot.lot_id)
    standard = sum(available[key] for key in by_grade["standard"])
    small = sum(available[key] for key in by_grade["small"])
    splits = iter(_best_split(tuple(demand), tuple(caps), standard, small))
    rows = []
    for order in orders:
        assigned = {item.lot_id: item.kg for item in order.packed}
        if order.packed_kg < order.confirmed_kg:
            for grade, quantity in zip(("standard", "small"), next(splits)):
                for lot_id in by_grade[grade]:
                    if not quantity:
                        break
                    take = min(quantity, available[lot_id])
                    if take:
                        assigned[lot_id] = assigned.get(lot_id, 0) + take
                        available[lot_id] -= take
                        quantity -= take

        unmet = order.confirmed_kg - sum(assigned.values())
        reason = None
        if unmet:
            limit = limits.get(order.order_id, 0)
            used_small = sum(kg for key, kg in assigned.items() if lots[key].grade == "small")
            if not limit:
                reason = "Standard stock is exhausted and this buyer has no substitute permission."
            elif used_small == limit:
                reason = f"Standard stock is exhausted and the buyer's {limit} kg substitute limit is reached."
            else:
                reason = "All eligible stock is allocated. Earlier confirmed orders have priority."
        rows.append(OrderAllocation(
            order_id=order.order_id,
            lots=tuple(LotQuantity(lot_id=key, kg=kg) for key, kg in sorted(assigned.items())),
            unmet_kg=unmet,
            reason=reason,
        ))

    unused = []
    for lot_id, remaining in sorted(available.items()):
        if remaining:
            reason = "All orders are fulfilled."
            if any(row.unmet_kg for row in rows):
                reason = "Remaining buyers have no substitute permission or have reached their limits."
            elif lots[lot_id].grade == "small":
                reason = "All orders are fulfilled. Standard stock takes priority over substitutes."
            unused.append(UnusedStock(lot_id=lot_id, kg=remaining, reason=reason))
    plan = AllocationPlan(
        run_id=run.run_id, status="proposed", allocations=tuple(rows), unused_stock=tuple(unused),
    )
    validate_allocation(run, plan)
    return plan


def validate_allocation(run: DeliveryRun, plan: AllocationPlan) -> None:
    """Audit the proposed quantities directly against the input, without rerunning the search."""
    if plan.status != "proposed" or run.pending_evidence:
        raise ValueError("Blocked plans and unresolved messages cannot be approved")
    if plan.run_id != run.run_id:
        raise ValueError("Allocation belongs to another delivery run")
    orders = {order.order_id: order for order in run.orders}
    lots = {lot.lot_id: lot for lot in run.stock_lots}
    limits = {rule.order_id: rule.max_substitute_kg for rule in run.restrictions if rule.allow_substitute}
    row_ids = [row.order_id for row in plan.allocations]
    if len(row_ids) != len(orders) or set(row_ids) != orders.keys():
        raise ValueError("Each order must appear exactly once")

    used: Counter[str] = Counter()
    for row in plan.allocations:
        order = orders[row.order_id]
        assigned = {item.lot_id: item.kg for item in row.lots}
        if len(assigned) != len(row.lots) or not assigned.keys() <= lots.keys():
            raise ValueError(f"Duplicate or unknown lot on {row.order_id}")
        for packed in order.packed:
            if assigned.get(packed.lot_id, 0) < packed.kg:
                raise ValueError(f"Packed stock cannot be moved from {row.order_id}")
        if row.fulfilled_kg > order.confirmed_kg:
            raise ValueError(f"Excess fulfillment on {row.order_id}")
        if row.fulfilled_kg + row.unmet_kg != order.confirmed_kg or bool(row.unmet_kg) != bool(row.reason):
            raise ValueError(f"Invalid shortfall on {row.order_id}")
        small = sum(kg for key, kg in assigned.items() if lots[key].grade == "small")
        if small > limits.get(row.order_id, 0):
            raise ValueError(f"Unauthorized substitution or exceeded limit on {row.order_id}")
        used.update(assigned)

    for lot_id, kg in used.items():
        if kg > lots[lot_id].total_kg:
            raise ValueError(f"Stock overallocated on {lot_id}")
    unused = {item.lot_id: item.kg for item in plan.unused_stock}
    if len(unused) != len(plan.unused_stock) or not unused.keys() <= lots.keys():
        raise ValueError("Duplicate or unknown unused lot")
    for lot_id, lot in lots.items():
        if used[lot_id] + unused.get(lot_id, 0) != lot.total_kg:
            raise ValueError(f"Stock does not balance on {lot_id}")

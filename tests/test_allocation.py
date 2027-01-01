"""Approved benchmarks and adversarial checks for the independent validator."""

import json
import tempfile
import unittest
from itertools import product
from pathlib import Path

from pydantic import ValidationError

from app.allocation import _best_split, allocate, validate_allocation
from app.models import AllocationPlan, DeliveryRun, LotQuantity, Order, StockLot

FIXTURES = json.loads(
    (Path(__file__).resolve().parents[1] / "scenarios" / "benchmarks.json").read_text(encoding="utf-8")
)
CASES = {case["name"]: case for case in FIXTURES["cases"]}


def load_run(name: str) -> DeliveryRun:
    case = CASES[name]
    data = {**FIXTURES["delivery_run"], **case.get("changes", {})}
    if "replay_offer" in case:
        lot = next(item for item in data["stock_lots"]
                   if item.get("evidence", {}).get("source_id") == case["replay_offer"])
        data["stock_lots"] = [*data["stock_lots"], lot]
    return DeliveryRun.model_validate_json(json.dumps(data))


class AllocationBenchmarks(unittest.IsolatedAsyncioTestCase):
    def check_case(self, name: str, run: DeliveryRun | None = None):
        run = run or load_run(name)
        expected = CASES[name]["expected"]
        plan = allocate(run)
        if "blocked" in expected:
            self.assertEqual(plan.status, "blocked")
            self.assertIn(expected["blocked"], " ".join(plan.blockers))
            self.assertFalse(plan.allocations)
            with self.assertRaisesRegex(ValueError, "cannot be approved"):
                validate_allocation(run, plan)
            return

        validate_allocation(run, plan)
        self.assertEqual(plan.fulfilled_kg, expected["fulfilled_kg"])
        self.assertEqual(allocate(run), plan)
        rows = {row.order_id: row for row in plan.allocations}
        self.assertEqual(rows["salad"].lots, (LotQuantity(lot_id="A-standard", kg=8),))
        grades = {lot.lot_id: lot.grade for lot in run.stock_lots}
        for buyer in ("restaurant", "cafe"):
            row = rows[buyer]
            actual = {"standard": 0, "small": 0}
            for item in row.lots:
                actual[grades[item.lot_id]] += item.kg
            self.assertEqual(actual, expected[buyer])
            if row.unmet_kg:
                self.assertTrue(row.reason)
        self.assertEqual({item.lot_id: item.kg for item in plan.unused_stock}, expected["unused"])
        self.assertTrue(all(item.reason for item in plan.unused_stock))

    def test_01_competing_orders(self):
        self.check_case("01_competing_orders")

    def test_02_reduced_limit(self):
        self.check_case("02_reduced_limit")

    async def test_03_more_standard_stock_after_restart(self):
        from app.blackboard import connect_blackboard

        previous = load_run("02_reduced_limit")
        incoming = load_run("03_more_standard_stock")
        with tempfile.TemporaryDirectory(prefix="harvestrelay-") as directory:
            async with connect_blackboard(Path(directory), previous.board_id) as board:
                await board.open("Recover tomato orders")
                await board.record(
                    key="revised-run", record_type="claim", content=previous.model_dump(mode="json")
                )
            async with connect_blackboard(Path(directory), previous.board_id) as board:
                packet = await board.packet()
                recovered = DeliveryRun.model_validate_json(packet["snapshot"]["records"][0]["content"])
                self.assertEqual(recovered, previous)
                # Only the additional lot arrives after restart. The cap comes from Blackboard.
                new_lot = next(lot for lot in incoming.stock_lots if lot.lot_id == "B-standard")
                updated = DeliveryRun.model_validate({
                    **recovered.model_dump(), "stock_lots": (*recovered.stock_lots, new_lot),
                })
                self.check_case("03_more_standard_stock", updated)

    def test_04_permission_revoked(self):
        self.check_case("04_permission_revoked")
        plan = allocate(load_run("04_permission_revoked"))
        self.assertIn("no substitute permission", plan.allocations[1].reason)
        self.assertIn("limits", plan.unused_stock[0].reason)

    def test_05_standard_only_cafe(self):
        self.check_case("05_standard_only_cafe")

    def test_06_duplicate_offer(self):
        self.check_case("06_duplicate_offer")
        self.assertEqual(load_run("06_duplicate_offer"), load_run("01_competing_orders"))

    def test_07_ambiguous_quantity(self):
        self.check_case("07_ambiguous_quantity")
        pending = load_run("07_ambiguous_quantity")
        baseline = load_run("01_competing_orders")
        self.assertEqual(pending.stock_lots, baseline.stock_lots)
        with self.assertRaisesRegex(ValueError, "unresolved messages"):
            validate_allocation(pending, allocate(baseline))

    def test_08_stock_below_packed(self):
        self.check_case("08_stock_below_packed")
        with self.assertRaisesRegex(ValueError, "overallocated"):
            validate_allocation(load_run("08_stock_below_packed"), allocate(load_run("01_competing_orders")))


class AllocationOptimalityTest(unittest.TestCase):
    def test_all_small_two_buyer_cases(self):
        """Reference search enumerates both grades independently, including unused stock."""
        checked = 0
        for first, second in product(range(1, 6), repeat=2):
            for cap_a, cap_b in product(range(first + 1), range(second + 1)):
                candidates = [
                    ((a, x), (b, y))
                    for x, y in product(range(cap_a + 1), range(cap_b + 1))
                    for a, b in product(range(first - x + 1), range(second - y + 1))
                ]
                for regular, small in product(range(7), repeat=2):
                    feasible = [
                        ((a, x), (b, y)) for (a, x), (b, y) in candidates
                        if a + b <= regular and x + y <= small
                    ]
                    expected = max(feasible, key=lambda pair: (
                        sum(map(sum, pair)), sum(pair[0]), sum(pair[1]),
                        -pair[0][1] - pair[1][1], pair[0][0], pair[1][0],
                    ))
                    actual = _best_split((first, second), (cap_a, cap_b), regular, small)
                    self.assertEqual(actual, expected, (first, second, cap_a, cap_b, regular, small))
                    checked += 1
        self.assertEqual(checked, 19600)


class AllocationSafetyTests(unittest.TestCase):
    def setUp(self):
        self.run_data = load_run("01_competing_orders")
        self.plan = allocate(self.run_data)

    def test_confirmation_priority_and_input_order_independence(self):
        data = self.run_data.model_dump()
        data["orders"] = data["orders"][::-1]
        data["stock_lots"] = data["stock_lots"][::-1]
        self.assertEqual(allocate(DeliveryRun.model_validate(data)), self.plan)
        self.assertEqual(self.plan.allocations[1].fulfilled_kg, 10)
        self.assertEqual(self.plan.allocations[2].fulfilled_kg, 2)

    def test_minimum_substitutions_and_excess_stock(self):
        data = self.run_data.model_dump()
        data["stock_lots"][0]["total_kg"] = 26
        plan = allocate(DeliveryRun.model_validate(data))
        self.assertEqual(plan.fulfilled_kg, 24)
        self.assertEqual({row.lot_id: row.kg for row in plan.unused_stock}, {"A-standard": 2, "B-small": 6})
        self.assertIn("priority", plan.unused_stock[1].reason)

    def test_missing_permission_is_denied(self):
        data = self.run_data.model_dump()
        data["restrictions"] = ()
        plan = allocate(DeliveryRun.model_validate(data))
        self.assertEqual(plan.fulfilled_kg, 14)
        self.assertEqual(plan.unused_stock[0].kg, 6)

    def test_partial_pack_counts_toward_substitute_limit(self):
        data = self.run_data.model_dump()
        data["orders"][1]["packed"] = ({"lot_id": "B-small", "kg": 2},)
        data["restrictions"][0]["max_substitute_kg"] = 2
        plan = allocate(DeliveryRun.model_validate(data))
        self.assertEqual(plan.allocations[1].fulfilled_kg, 8)
        self.assertEqual(plan.allocations[2].fulfilled_kg, 4)
        self.assertIn("2 kg substitute limit", plan.allocations[1].reason)
        data["restrictions"][0]["max_substitute_kg"] = 1
        self.assertEqual(allocate(DeliveryRun.model_validate(data)).status, "blocked")

    def test_rejects_non_integer_or_invalid_quantities(self):
        for quantity in (True, 1.5, "2", -1, 0):
            with self.subTest(quantity=quantity), self.assertRaises(ValidationError):
                LotQuantity(lot_id="A-standard", kg=quantity)
        with self.assertRaises(ValidationError):
            Order(order_id="o", buyer_id="b", confirmed_kg=3, confirmation_order=1,
                  packed=(LotQuantity(lot_id="A-standard", kg=4),))

    def test_rejects_conflicting_offer_and_wrong_buyer(self):
        data = self.run_data.model_dump()
        lot = data["stock_lots"][1]
        data["stock_lots"] += ({**lot, "total_kg": 12},)
        with self.assertRaisesRegex(ValidationError, "Conflicting stock offers"):
            DeliveryRun.model_validate(data)
        data = self.run_data.model_dump()
        data["restrictions"][0]["buyer_id"] = "cafe"
        with self.assertRaisesRegex(ValidationError, "does not match"):
            DeliveryRun.model_validate(data)

    def test_validator_rejects_double_allocation(self):
        data = self.plan.model_dump()
        cafe = data["allocations"][2]
        cafe["lots"][0]["kg"] = 3
        cafe["unmet_kg"] = 3
        with self.assertRaisesRegex(ValueError, "overallocated"):
            validate_allocation(self.run_data, AllocationPlan.model_validate(data))

    def test_validator_rejects_excess_fulfillment(self):
        data = self.plan.model_dump()
        data["allocations"][1]["lots"][0]["kg"] += 1
        with self.assertRaisesRegex(ValueError, "Excess fulfillment"):
            validate_allocation(self.run_data, AllocationPlan.model_validate(data))

    def test_validator_rejects_unauthorized_substitution_and_exceeded_limit(self):
        for case in ("04_permission_revoked", "02_reduced_limit"):
            with self.subTest(case=case), self.assertRaisesRegex(ValueError, "Unauthorized substitution"):
                validate_allocation(load_run(case), self.plan)

    def test_validator_protects_packed_stock_and_checks_unused_stock(self):
        data = self.plan.model_dump()
        data["allocations"][0]["lots"] = ({"lot_id": "B-small", "kg": 8},)
        with self.assertRaisesRegex(ValueError, "Packed stock"):
            validate_allocation(self.run_data, AllocationPlan.model_validate(data))
        data = self.run_data.model_dump()
        data["stock_lots"] += (StockLot(lot_id="extra", grower_id="B", grade="small", total_kg=1),)
        with self.assertRaisesRegex(ValueError, "does not balance"):
            validate_allocation(DeliveryRun.model_validate(data), self.plan)

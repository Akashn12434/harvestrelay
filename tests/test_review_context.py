"""Offline regression for the Phase 5 live review of split stock and unpacked orders."""

import json
import unittest
from pathlib import Path

from app.agents import Review, review
from app.allocation import allocate
from app.models import DeliveryRun


class ReviewContextTest(unittest.IsolatedAsyncioTestCase):
    async def test_split_stock_and_unpacked_orders(self):
        fixtures = json.loads((Path(__file__).parents[1] / "scenarios" / "benchmarks.json").read_text())
        case = fixtures["cases"][2]
        run = DeliveryRun.model_validate_json(json.dumps({**fixtures["delivery_run"], **case["changes"]}))
        plan = allocate(run)
        evidence = [{"id": "r1", "kind": "run", "data": run.model_dump(mode="json")}]
        test = self

        class ScriptedChallenge:
            async def complete(self, *, instructions, data, schema):
                test.assertIs(schema, Review)
                test.assertIn("nothing has been packed yet", instructions)
                test.assertEqual(data["proposal"], plan.model_dump(mode="json"))
                test.assertEqual(data["order_totals"], [
                    {"order_id": "salad", "confirmed_kg": 8, "packed_kg": 8, "standard_kg": 8,
                     "substitute_kg": 0, "fulfilled_kg": 8, "unmet_kg": 0},
                    {"order_id": "restaurant", "confirmed_kg": 10, "packed_kg": 0, "standard_kg": 8,
                     "substitute_kg": 2, "fulfilled_kg": 10, "unmet_kg": 0},
                    {"order_id": "cafe", "confirmed_kg": 6, "packed_kg": 0, "standard_kg": 0,
                     "substitute_kg": 4, "fulfilled_kg": 4, "unmet_kg": 2},
                ])
                return Review(verdict="challenge", reason="Confirm the buyer's limit.", evidence_ids=("r1",))

        finding = await review(ScriptedChallenge(), run, plan, evidence)
        self.assertEqual(finding.verdict, "challenge")

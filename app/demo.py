"""Explicit, reproducible demo fixtures. No model calls are made in this mode."""

import json
from datetime import date
from pathlib import Path

from .agents import Interpretation, Review
from .models import DeliveryRun

EXAMPLES = [
    {"sender": "restaurant", "label": "Change buyer limit",
     "quote": "Only 2 kg of the small ones today. The rest must be regular."},
    {"sender": "B", "label": "Add standard stock",
     "quote": "I have 2 kg of standard tomatoes for this run."},
    {"sender": "B", "label": "Ambiguous offer", "quote": "I can send another six"},
]


def demo_run(run_id: str, delivery_date: date | None = None) -> DeliveryRun:
    path = Path(__file__).resolve().parents[1] / "scenarios" / "benchmarks.json"
    data = json.loads(path.read_text(encoding="utf-8"))["delivery_run"]
    data.update(run_id=run_id, board_id=run_id)
    if delivery_date:
        data["delivery_date"] = delivery_date.isoformat()
    return DeliveryRun.model_validate_json(json.dumps(data))


class ScriptedDemo:
    async def complete(self, *, instructions, data, schema):
        if schema is Review:
            return Review(
                verdict="pass", reason="Scripted review passed. Python checked stock and permissions.",
                evidence_ids=tuple(row["id"] for row in data["evidence"]),
            )
        message = data["message"]
        if all(message[key] == EXAMPLES[0][key] for key in ("sender", "quote")):
            return Interpretation(action="restriction", grade="small", order_id="restaurant", kg=2,
                                  reason="The restaurant accepts up to 2 kg of small tomatoes.")
        if all(message[key] == EXAMPLES[1][key] for key in ("sender", "quote")):
            return Interpretation(action="stock", grade="standard", order_id=None, kg=2,
                                  reason="Grower B has 2 kg of standard tomatoes.")
        return Interpretation(action="clarify", order_id=None, grade=None, kg=None,
                              reason="Confirm the quantity, grade and intent with the sender.")

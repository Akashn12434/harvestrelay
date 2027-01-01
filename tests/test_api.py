"""HTTP tests use the official Blackboard server and temporary local boards."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from fastapi.testclient import TestClient

from app.agents import AgentError, Review
from app.demo import EXAMPLES, demo_run
from app.main import create_app


class DashboardApiTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="harvestrelay-http-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.app = create_app(self.root, "demo")
        self.path = "/api/runs/tomatoes-run-001"

    def message(self, client, index):
        sample = EXAMPLES[index]
        return client.post(self.path + "/messages", json={
            "source_id": f"demo-{index}", "sender": sample["sender"], "quote": sample["quote"],
            "timestamp": "2027-01-01T08:00:00+05:30",
        })

    def test_primary_demo_and_export(self):
        with TestClient(self.app) as client:
            self.assertEqual(client.get("/").status_code, 200)
            catalog = client.get("/api/runs").json()
            self.assertEqual(catalog["mode"], "demo")
            self.assertEqual(len(catalog["runs"]), 1)
            first = client.get(self.path).json()
            self.assertEqual(first["metrics"], {"ordered": 24, "fulfilled": 20, "shortfall": 4, "unused": 0})
            self.assertEqual(first["buyers"][0]["packed"], 8)
            changed = self.message(client, 0).json()
            self.assertEqual(changed["buyers"][1]["limit"], 2)
            self.assertEqual(changed["buyers"][2]["substitute"], 4)
            self.assertEqual(changed["history"][1]["status"], "reopened")
            self.assertIn(changed["history"][1]["reopened_by"], changed["evidence"])
            self.assertEqual(client.post(self.path + "/approve", json={"revision": first["revision"]}).status_code, 409)
            self.assertEqual(self.message(client, 0).json(), changed)
        with TestClient(create_app(self.root, "demo")) as client:
            self.assertEqual(client.get(self.path).json(), changed)
            restored = client.post(self.path + "/recover").json()
            self.assertTrue(restored.pop("recovered"))
            self.assertEqual(restored, changed)
            final = self.message(client, 1).json()
            self.assertEqual(final["metrics"]["fulfilled"], 22)
            self.assertEqual(final["buyers"][1]["substitute"], 2)
            approved = client.post(self.path + "/approve", json={"revision": final["revision"]}).json()
            self.assertTrue(approved["approved"])
            with ZipFile(io.BytesIO(client.get(self.path + "/export").content)) as archive:
                receipt = json.loads(archive.read("receipt.json"))
                self.assertEqual(receipt["revision"], approved["revision"])
                self.assertIn(receipt["html"], archive.namelist())
                self.assertIn("receipt.md", archive.namelist())
                self.assertIn(b"Scripted demo", archive.read("mode.txt"))

    def test_creation_and_clarification(self):
        with TestClient(self.app) as client:
            self.assertEqual(client.get("/api/runs/absent").status_code, 404)
            self.assertEqual(client.post("/api/runs", json={"run_id": "bad name"}).status_code, 422)
            created = client.post("/api/runs", json={"run_id": "new-run", "delivery_date": "2027-01-02"})
            self.assertEqual(created.status_code, 201)
            self.assertEqual(created.json()["delivery_date"], "2027-01-02")
            self.assertEqual(len(client.get("/api/runs").json()["runs"]), 2)
            pending = self.message(client, 2).json()
            self.assertIn("demo-2", pending["clarifications"])
            self.assertIsNone(pending["metrics"]["fulfilled"])
            self.assertEqual(client.post(self.path + "/approve", json={"revision": pending["revision"]}).status_code, 409)
            confirmed = client.post(self.path + "/clarifications/demo-2", json={
                "action": "stock", "kg": 2, "grade": "standard", "order_id": None,
                "reason": "Confirmed 2 kg standard by phone.",
            }).json()
            self.assertEqual(confirmed["metrics"]["fulfilled"], 22)
            self.assertEqual(confirmed["pending"], [])

    def test_challenge_and_resolution(self):
        async def challenge(**kwargs):
            return Review(verdict="challenge", reason="Check the buyer's terms.",
                          evidence_ids=(kwargs["data"]["evidence"][-1]["id"],))

        with TestClient(self.app) as client:
            with patch.object(self.app.state.provider, "complete", side_effect=challenge):
                result = client.post("/api/runs", json={"run_id": "disputed"}).json()
            challenge_id, = result["challenges"]
            self.assertEqual(client.post("/api/runs/disputed/approve",
                                         json={"revision": result["revision"]}).status_code, 409)
            cleared = client.post(f"/api/runs/disputed/challenges/{challenge_id}/resolve",
                                  json={"reason": "Coordinator confirmed the buyer limit."}).json()
            self.assertEqual(cleared["review"]["verdict"], "pass")
            self.assertEqual(cleared["challenges"], {})

    def test_live_failure_never_uses_demo(self):
        with patch("app.main.OpenAIProvider") as provider:
            provider.return_value.complete.side_effect = AgentError("Live model unavailable")
            with TestClient(create_app(self.root, "live")) as client:
                catalog = client.get("/api/runs").json()
                self.assertEqual(catalog, {"mode": "live", "examples": [], "runs": []})
                body = {"run_id": "live-1", "delivery_run": demo_run("live-1").model_dump(mode="json")}
                failed = client.post("/api/runs", json=body)
                self.assertEqual(failed.status_code, 503)
                self.assertEqual(failed.json()["mode"], "live")
                result = client.get("/api/runs/live-1").json()
                self.assertIsNone(result["review"])
                self.assertFalse(result["approved"])

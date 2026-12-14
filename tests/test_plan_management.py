import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient

from web_app import storage
from web_app.main import app


class PlanManagementTests(unittest.IsolatedAsyncioTestCase):
    async def test_duplicate_save_and_owner_only_delete(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(storage, "DB_PATH", Path(directory) / "plans.sqlite"):
                storage.init_db()
                storage.register("owner", "plan-test-password")
                storage.register("other", "plan-test-password")
                owner = {"Authorization": f"Bearer {storage.login('owner', 'plan-test-password')}"}
                other = {"Authorization": f"Bearer {storage.login('other', 'plan-test-password')}"}
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://testserver",
                ) as client:
                    plan = {
                        "title": "图书馆", "destination_name": "图书馆",
                        "destination_lat": 22.53, "destination_lon": 113.93,
                        "plan": {"date": "2026-12-08", "start_hour": 15, "end_hour": 17},
                    }
                    first, second = await asyncio.gather(
                        client.post("/api/plans", headers=owner, json=plan),
                        client.post("/api/plans", headers=owner, json=plan),
                    )
                    self.assertEqual([first.status_code, second.status_code], [200, 200])
                    self.assertEqual(first.json()["id"], second.json()["id"])
                    self.assertEqual(sum(bool(r.json().get("already_saved")) for r in (first, second)), 1)
                    plan_id = first.json()["id"]
                    path = f"/api/plans/{plan_id}"
                    plans = (await client.get("/api/plans", headers=owner)).json()["plans"]
                    self.assertEqual([entry["id"] for entry in plans], [plan_id])
                    self.assertEqual((await client.delete(path)).status_code, 401)
                    self.assertEqual((await client.delete(path, headers=other)).status_code, 403)
                    with storage.connection() as conn:
                        self.assertIsNotNone(conn.execute(
                            "SELECT id FROM travel_plans WHERE id=?", (plan_id,),
                        ).fetchone())
                    self.assertEqual((await client.delete(path, headers=owner)).status_code, 200)
                    self.assertEqual((await client.delete(path, headers=owner)).status_code, 404)
                    self.assertEqual((await client.get("/api/plans", headers=owner)).json()["plans"], [])
                    with storage.connection() as conn:
                        self.assertIsNone(conn.execute(
                            "SELECT id FROM travel_plans WHERE id=?", (plan_id,),
                        ).fetchone())

                    saved_again = await client.post("/api/plans", headers=owner, json=plan)
                    self.assertEqual(saved_again.status_code, 200)
                    self.assertFalse(saved_again.json().get("already_saved", False))
                    distinct = {**plan, "plan": {**plan["plan"], "start_hour": 16}}
                    another = await client.post("/api/plans", headers=owner, json=distinct)
                    self.assertNotEqual(another.json()["id"], saved_again.json()["id"])

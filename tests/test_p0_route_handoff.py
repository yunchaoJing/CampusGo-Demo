import os
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch

from fastapi.testclient import TestClient

import test_glm_agent as glm
from test_route_provider import DEST, ORIGIN, TRANSIT, response
from web_app import storage
from web_app.agent.session import AgentSession
from web_app.main import app
from web_app.schemas.common import Evidence
from web_app.schemas.location import LocationCandidate
from web_app.services.trip_repository import init_trip_storage


class RouteHandoffTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(storage, "DB_PATH", Path(directory) / "routes.sqlite"))
        self.enterContext(patch.dict(os.environ, AMAP_KEY="fixture-amap", ZHIPU_API_KEY="fixture-glm"))
        storage.init_db()
        init_trip_storage()
        for username in ("owner", "other"):
            storage.register(username, "fixture-password")
        self.token = storage.login("owner", "fixture-password")
        self.headers = {"Authorization": f"Bearer {self.token}"}
        self.actor = AgentSession(storage.user_for_token(self.token), self.token)
        self.client = self.enterContext(TestClient(app))
        self.upstream = self.enterContext(patch("route_planner.requests.get"))
        self.model = self.enterContext(patch("requests.Session.post"))
        self.places = self.issue_places(ORIGIN, DEST)

    def issue_places(self, *coordinates):
        evidence = [
            Evidence[LocationCandidate](source="real", data=LocationCandidate(name=f"测试地点 {index}", **point))
            for index, point in enumerate(coordinates)
        ]
        self.actor.issue_candidates(evidence)
        return [item.model_dump(mode="json") for item in evidence]

    def transit(self):
        candidate = deepcopy(TRANSIT["route"]["transits"][0])
        candidate["segments"][0]["railway"] = {"via_stops": [], "alters": [], "spaces": []}
        candidate["segments"][0]["bus"]["buslines"][0].update(
            type="普通公交线路", polyline="113.931,22.531;113.936,22.536",
            departure_stop={"name": "上车站"}, arrival_stop={"name": "换乘站"}, id="bus-101",
        )
        candidate["segments"].append({"bus": {"buslines": [{
            "id": "subway-5", "name": "地铁 5 号线", "type": "地铁线路",
            "departure_stop": {"name": "换乘站"}, "arrival_stop": {"name": "下车站"},
            "distance": "500", "duration": "180", "polyline": "113.936,22.536;113.94,22.54",
        }]}})
        return response({"status": "1", "route": {"transits": [
            {**candidate, "duration": str(seconds)} for seconds in (950, 900, 800, 700, 650)
        ]}})

    def agent(self, mode="transit", *, multileg=False, explicit=False):
        body = {"message": "请规划路线", "route_view": "leg_routes"}
        if multileg:
            body["confirmed_stops"] = self.places
            body["leg_requests"] = [{"leg_index": index, "requested_mode": mode}
                                    for index in range(len(self.places) - 1)]
        else:
            body.update(confirmed_origin=self.places[0], confirmed_destination=self.places[1])
            if explicit:
                body["leg_requests"] = [{"leg_index": 0, "requested_mode": mode}]
        self.model.side_effect = [glm.reply()] if explicit or multileg else [
            glm.reply(glm.call("route_planning", "p0-route", {"mode": mode})), glm.reply(),
        ]
        response_ = self.client.post("/api/agent", json=body, headers=self.headers)
        self.assertEqual(response_.status_code, 200, response_.text)
        data = response_.json()["data"]
        self.assertIsNone(data["route"])
        return data["leg_routes"]

    def draft(self, groups, *, choice=0):
        stops = []
        for index, place in enumerate(self.places):
            data = place["data"]
            stop = {"name": data["name"], "coordinates": {
                key: data[key] for key in ("latitude", "longitude", "coordinate_system")
            }}
            if index < len(groups):
                stop["outbound_mode"] = groups[index]["requested_mode"]
            stops.append(stop)
        selections = []
        for group in groups:
            option = group["route_options"][choice]
            selected = {"estimate_ref": option["estimate_ref"]} if option["estimate_only"] else {
                "selected_route_ref": option["route_ref"]
            }
            selections.append({**selected, **{key: group[key] for key in (
                "leg_id", "route_search_id", "from_confirmation_ref", "to_confirmation_ref",
            )}})
        return {"title": "P0 测试行程", "stops": stops, "route_selections": selections}

    def post(self, path, body, headers=None, key=None):
        auth = self.headers if headers is None else headers
        return self.client.post(path, json=body, headers={**auth, "Idempotency-Key": key or str(uuid4())})

    def assert_error(self, result, status, code):
        self.assertEqual(result.status_code, status, result.text)
        self.assertEqual(result.json()["error"]["code"], code)

    def test_transit_selection_matches_agent_snapshot_and_saved_history(self):
        self.upstream.return_value = self.transit()
        groups = self.agent()
        group = groups[0]
        options = group["route_options"]
        self.assertEqual([item["duration_s"] for item in options], [650, 700, 800])
        self.assertEqual(len({item["route_ref"] for item in options}), 3)
        self.assertEqual(group["recommended_route_ref"], options[0]["route_ref"])
        self.assertEqual([segment["mode"] for segment in options[1]["segments"]], ["walking", "bus", "subway"])
        self.assertEqual(options[1]["transfer_count"], 1)
        self.assertEqual(options[1]["segments"][1]["transit"]["arrival_stop"], "换乘站")
        self.upstream.assert_called_once()
        self.upstream.reset_mock()
        request = self.draft(groups, choice=1)
        key = str(uuid4())
        created = self.post("/api/v3/trips", request, key=key)
        self.assertEqual(created.status_code, 201, created.text)
        proposal = created.json()["data"]
        snapshot = proposal["candidate"]["legs"][0]
        self.assertEqual(snapshot["id"], group["leg_id"])
        self.assertEqual(snapshot["route"], {key: value for key, value in options[1].items() if key != "route_ref"})
        with storage.connection() as db:
            db.execute("UPDATE agent_route_candidates SET expires_at=0")
        self.assertEqual(self.post("/api/v3/trips", request, key=key).json()["data"], proposal)
        confirmed = self.post(f"/api/v3/plan-proposals/{proposal['id']}/confirm", {
            "preview_token": proposal["preview_token"], "expected_base_revision_no": None,
        })
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        path = f"/api/v3/trips/{confirmed.json()['data']['trip_id']}"
        for suffix in ("", "/revisions/1"):
            self.assertEqual(self.client.get(path + suffix, headers=self.headers).json()["data"]["legs"][0], snapshot)
        restored = self.post(path + "/revisions/1/restore-proposals", {"base_revision_no": 1})
        self.assertEqual(restored.status_code, 201, restored.text)
        self.assertEqual(restored.json()["data"]["candidate"]["legs"][0], snapshot)
        self.upstream.assert_not_called()

    def test_reference_scope_and_direction_fail_before_any_new_upstream_call(self):
        self.upstream.return_value = self.transit()
        groups = self.agent()
        request = self.draft(groups)
        self.upstream.reset_mock()
        for username in ("owner", "other"):
            token = storage.login(username, "fixture-password")
            self.assert_error(self.post("/api/v3/trips", request, {"Authorization": f"Bearer {token}"}),
                              422, "INVALID_ROUTE_REFERENCE")
        swapped = deepcopy(request)
        swapped["stops"].reverse()
        swapped["stops"][0]["outbound_mode"] = "transit"
        swapped["stops"][1].pop("outbound_mode")
        self.assert_error(self.post("/api/v3/trips", swapped), 409, "ROUTE_SELECTION_MISMATCH")
        for field in ("route_search_id", "leg_id"):
            tampered = deepcopy(request)
            tampered["route_selections"][0][field] = str(uuid4())
            self.assert_error(self.post("/api/v3/trips", tampered), 409, "ROUTE_SELECTION_MISMATCH")
        with storage.connection() as db:
            db.execute("UPDATE agent_route_candidates SET expires_at=0")
        self.assert_error(self.post("/api/v3/trips", request), 410, "ROUTE_REFERENCE_EXPIRED")
        self.upstream.assert_not_called()
        self.assertEqual(self.client.get("/api/v3/plan-proposals", headers=self.headers).json()["data"]["items"], [])

    def test_cycling_estimate_without_distance_or_geometry_can_be_saved(self):
        self.upstream.return_value = response({"status": "1", "route": {"paths": [{"duration": "720"}]}})
        groups = self.agent("cycling", explicit=True)
        estimate = groups[0]["route_options"][0]
        self.assertEqual(set(estimate), {"estimate_only", "requested_mode", "duration_s", "distance_m", "estimate_ref"})
        self.assertIsNone(estimate["distance_m"])
        self.assertEqual(estimate["duration_s"], 720)
        self.assertEqual(groups[0]["recommended_estimate_ref"], estimate["estimate_ref"])
        self.assertTrue(self.upstream.call_args.args[0].endswith("/v5/direction/bicycling"))
        self.upstream.reset_mock()
        created = self.post("/api/v3/trips", self.draft(groups))
        self.assertEqual(created.status_code, 201, created.text)
        leg = created.json()["data"]["candidate"]["legs"][0]
        self.assertEqual((leg["route_status"], leg["transport_mode"], leg["duration_s"]), ("available", "cycling", 720))
        self.assertIsNone(leg["route"])
        self.assertNotIn("estimate_ref", leg["route_estimate"])
        self.upstream.assert_not_called()

    def test_cycling_cost_duration_with_distance_can_be_read(self):
        self.upstream.return_value = response({"status": "1", "route": {"paths": [
            {"distance": "1200", "cost": {"duration": "360"}},
        ]}})
        option = self.agent("cycling", explicit=True)[0]["route_options"][0]
        self.assertEqual((option["distance_m"], option["duration_s"]), (1200, 360))

    def test_multi_leg_selection_preserves_independent_ids_and_routes(self):
        self.places = self.issue_places(ORIGIN, DEST, {**DEST, "latitude": 22.55})
        self.upstream.return_value = self.transit()
        groups = self.agent(multileg=True)
        self.assertEqual(len({group["leg_id"] for group in groups}), 2)
        self.upstream.reset_mock()
        draft = self.draft(groups)
        draft["route_selections"][0]["selected_route_ref"] = groups[0]["route_options"][1]["route_ref"]
        draft["route_selections"].reverse()
        created = self.post("/api/v3/trips", draft)
        self.assertEqual(created.status_code, 201, created.text)
        legs = created.json()["data"]["candidate"]["legs"]
        self.assertEqual([leg["id"] for leg in legs], [group["leg_id"] for group in groups])
        self.assertEqual([leg["route"]["duration_s"] for leg in legs], [700, 650])
        self.upstream.assert_not_called()

    def test_legacy_keeps_old_response_shape(self):
        self.model.side_effect = [glm.reply()]
        response_ = self.client.post("/api/agent", json={"message": "出行建议"}, headers=self.headers)
        self.assertEqual(response_.status_code, 200, response_.text)
        self.assertNotIn("leg_routes", response_.json()["data"])

import json
import os
from types import SimpleNamespace
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from web_app import storage
from web_app.agent.structured_intent import EditIntent, NewIntent, understand
from web_app.main import app
from web_app.schemas.common import ResponseMeta, Success
from web_app.schemas.location import LocationResult
from web_app.schemas.nearby import NearbyResult
from web_app.schemas.route import RouteEstimate, RouteOption
from web_app.schemas.structured_trip import StructuredConversation
from web_app.services import registry
from web_app.services.base import ServiceError


POINTS = {"深大": (22.53, 113.93), "梧桐山": (22.58, 114.20), "餐厅": (22.581, 114.201)}


def coordinates(label):
    latitude, longitude = POINTS[label]
    return {"latitude": latitude, "longitude": longitude, "coordinate_system": "GCJ-02"}


def intent(*, with_dining=True):
    stops = [
        {"role": "origin", "activity_type": None, "place_query": "深大"},
        {"role": "destination", "activity_type": "hiking", "place_query": "梧桐山",
         "stay_duration_s": 7200, "duration_source": "user_specified", "activity_source": "user_explicit"},
    ]
    if with_dining:
        stops.append({"role": "waypoint", "activity_type": "dining", "notes": "人均80元以内"})
    stops.append({"role": "return", "activity_type": None, "place_query": "深大", "reuse_origin": True})
    return NewIntent.model_validate({"message": "请确认地点", "title": "登山并返校", "stops": stops,
        "travel_date": "2027-01-02", "time_window": {"start_at": "2027-01-02T09:00:00+08:00"}})


class StructuredTripTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(storage, "DB_PATH", Path(directory) / "v4.sqlite"))
        self.enterContext(patch.dict(os.environ, {"AMAP_KEY": "fixture-amap"}))
        self.client = self.enterContext(TestClient(app))
        storage.register("plan-owner", "fixture-password")
        self.headers = {"Authorization": f"Bearer {storage.login('plan-owner', 'fixture-password')}"}
        self.model = self.enterContext(patch("web_app.services.structured_plan.understand", return_value=intent()))
        self.locations = self.enterContext(patch.object(registry.location, "search_location", side_effect=self.location))
        self.nearby = self.enterContext(patch.object(registry.nearby, "search_places", side_effect=self.dining))
        self.routes = self.enterContext(patch.object(registry.route, "get_candidates", side_effect=self.route))

    def location(self, query):
        return Success[LocationResult](meta=ResponseMeta(source="real", module="location"), data=LocationResult(
            exact_match=[{"name": query.keyword, **coordinates(query.keyword)}],
            fuzzy_match=[], requires_confirmation=False,
        ))

    def dining(self, query):
        self.assertEqual(query.category, "dining")
        self.assertEqual(query.limit, 8)
        self.assertEqual(query.center.latitude, POINTS["梧桐山"][0])
        return Success[NearbyResult](meta=ResponseMeta(source="real", module="nearby"), data=NearbyResult(
            places=[{"name": "餐厅", **coordinates("餐厅"), "address": None, "category": "dining",
                     "distance_m": distance, "type": None, "typecode": None} for distance in (800, None, 150, 500, 340)],
        ))

    def route(self, origin, destination, mode):
        if mode == "cycling":
            return [RouteEstimate(duration_s=720)]
        points = [{field: value for field, value in item.model_dump().items()
                   if field in ("latitude", "longitude", "coordinate_system")} for item in (origin, destination)]
        return [RouteOption.model_validate({
            "requested_mode": mode, "estimate_only": False, "coordinate_system": "GCJ-02",
            "distance_m": 1000, "duration_s": duration, "geometry": points,
            "steps": [{"instruction": "步行接驳", "distance_m": 1000, "duration_s": duration}],
            "segments": [{"mode": "walking", "distance_m": 1000, "duration_s": duration, "geometry": points,
                          "start_location": points[0], "end_location": points[1]}],
        }) for duration in (600, 700)]

    def post(self, path, body, key=None, *, headers=None):
        return self.client.post(path, json=body, headers={**(headers or self.headers),
                                                         "Idempotency-Key": key or str(uuid4())})

    def result(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text)
        return response.json()["data"]

    def initial(self):
        return self.result(self.post("/api/agent", {"plan_view": "structured_trip",
            "message": "周末想去梧桐山爬山，爬完之后找一家附近的餐厅吃饭，晚上回深大。"}))

    def batch(self, data, *operations, key=None):
        return self.post("/api/agent", {"plan_view": "structured_trip",
                         "plan_context": data["trip_plan"]["plan_context"],
                         "plan_operations": list(operations)}, key)

    def confirm(self, data, order):
        stop = data["trip_plan"]["stops"][order]
        group = next(item for item in data["trip_plan"]["stop_candidates"] if item["stop_id"] == stop["stop_id"])
        return {"op": "confirm_place", "stop_id": stop["stop_id"],
                "confirmation_ref": group["candidates"][0]["data"]["confirmation_ref"]}

    def choose(self, group, index=0):
        option = group["route_options"][index]
        key = "estimate_ref" if option["estimate_only"] else "route_ref"
        return {"op": "select_route", "selection": {
            **{key: group[key] for key in ("leg_id", "route_search_id", "from_confirmation_ref", "to_confirmation_ref")},
            "estimate_ref" if option["estimate_only"] else "selected_route_ref": option[key],
        }}

    def test_glm_retries_once_on_transient_failure_and_does_not_retry_rate_limit(self):
        request = StructuredConversation(plan_view="structured_trip", message="去梧桐山徒步")
        result = ({"content": intent().model_dump_json(exclude_unset=True)}, "stop")
        with patch.dict(os.environ, {"ZHIPU_API_KEY": "fixture-only", "ZHIPU_MODEL": "", "ZHIPU_REASONING_EFFORT": ""}):
            with patch("web_app.agent.structured_intent._complete",
                       side_effect=[ServiceError(502, "GLM_NETWORK_ERROR", "连接失败"), result]) as request_model:
                self.assertEqual(understand(request).title, "登山并返校")
                self.assertEqual(request_model.call_count, 2)
            with patch("web_app.agent.structured_intent._complete",
                       side_effect=ServiceError(429, "GLM_RATE_LIMITED", "限流")) as request_model:
                with self.assertRaises(ServiceError) as error:
                    understand(request)
                self.assertEqual(error.exception.status, 429)
                request_model.assert_called_once()

    def test_inserting_a_stop_replaces_one_edge_and_cycling_uses_each_pair(self):
        self.model.return_value = intent(with_dining=False)
        start = self.initial()
        ready = self.result(self.batch(start, self.confirm(start, 0), self.confirm(start, 1)))
        first, old = ready["leg_routes"]
        ready = self.result(self.batch(ready, self.choose(first, 1)))
        original_selection = ready["trip_plan"]["legs"][0]["selection"]
        mountain = ready["trip_plan"]["stops"][1]["stop_id"]
        inserted = self.result(self.batch(ready, {"op": "add_stop", "after_stop_id": mountain,
            "stop": {"role": "waypoint", "activity_type": "dining", "place_query": "餐厅"}}))
        self.assertEqual([group["leg_id"] for group in inserted["leg_routes"]], [first["leg_id"]])
        self.routes.reset_mock()
        found = self.result(self.batch(inserted, self.confirm(inserted, 2)))
        self.assertEqual(self.routes.call_count, 2)
        legs = found["leg_routes"]
        self.assertNotIn(old["leg_id"], {group["leg_id"] for group in legs})
        self.assertEqual(legs[0]["route_search_id"], first["route_search_id"])
        self.assertEqual(found["trip_plan"]["legs"][0]["selection"], original_selection)
        self.assertEqual(found["trip_plan"]["stops"][1]["stop_id"], mountain)
        self.assertEqual(found["trip_plan"]["stops"][1]["stay_duration_s"], 7200)
        self.assertEqual([call.args[2] for call in self.routes.call_args_list], ["walking", "transit"])
        self.routes.reset_mock()

        def estimate(origin, destination, mode):
            self.assertEqual(mode, "cycling")
            return [RouteEstimate(duration_s=111 if origin.name == "梧桐山" else 222, distance_m=100)]

        self.routes.side_effect = estimate
        updated = self.result(self.batch(found, *[
            {"op": "set_leg_mode", "leg_id": group["leg_id"], "requested_mode": "cycling"}
            for group in legs[1:]
        ]))
        self.assertEqual([(call.args[0].name, call.args[1].name) for call in self.routes.call_args_list],
                         [("梧桐山", "餐厅"), ("餐厅", "深大")])
        options = [group["route_options"][0] for group in updated["leg_routes"][1:]]
        self.assertEqual([option["duration_s"] for option in options], [111, 222])
        self.assertNotEqual(options[0]["estimate_ref"], options[1]["estimate_ref"])

    def test_dining_provider_retry_and_failure_classification(self):
        from requests import Timeout
        from unittest.mock import Mock
        from web_app.services.nearby import NearbyService
        from web_app.services.nearby_provider import AmapNearbyProvider
        from web_app.services.structured_plan import _search_dining

        provider = NearbyService(AmapNearbyProvider())
        ok = Mock(ok=True, status_code=200, headers={})
        ok.json.return_value = {"status": "1", "pois": [{"name": "fixture", "location": "114,22"}]}
        empty = Mock(ok=True, status_code=200, headers={})
        empty.json.return_value = {"status": "1", "pois": []}
        invalid = Mock(ok=True, status_code=200, headers={})
        invalid.json.return_value = {"status": "1", "pois": "invalid"}
        quota = Mock(ok=True, status_code=200, headers={})
        quota.json.return_value = {"status": "0", "infocode": "10045"}
        limited = Mock(ok=False, status_code=429, headers={"Retry-After": "10"})
        down = Mock(ok=False, status_code=503, headers={})
        cases = [
            ([Timeout(), ok], None), ([down, ok], None), ([empty, ok], None),
            ([Timeout(), Timeout()], "AMAP_TIMEOUT"), ([down, down], "UPSTREAM_ERROR"),
            ([invalid], "INVALID_PROVIDER_RESPONSE"), ([limited], "RATE_LIMITED"),
            ([quota], "RATE_LIMITED"), ([empty, empty], "NO_RESULTS"),
        ]
        for replies, error in cases:
            with self.subTest(error=error), patch("module3_places_mcp.requests.get", side_effect=replies) as get, \
                    patch("web_app.services.structured_plan.sleep"):
                def lookup():
                    return _search_dining(provider, "fixture-stop", coordinates("梧桐山"), None)
                if error:
                    with self.assertRaises(ServiceError) as caught:
                        lookup()
                    self.assertEqual(caught.exception.error.code, error)
                else:
                    self.assertEqual(lookup().data.places[0].name, "fixture")
                self.assertEqual(get.call_count, len(replies))
                if replies[0] is empty:
                    self.assertNotIn("keywords", get.call_args.kwargs["params"])
                    self.assertEqual(get.call_args.kwargs["params"]["types"], "050000")

    def test_dining_failure_recommend_again_and_rollback(self):
        model = intent()
        model.stops[1].role = "waypoint"
        self.model.return_value = model
        start = self.initial()
        self.assertEqual(start["trip_plan"]["stops"][1]["role"], "destination")
        with patch.object(registry.nearby, "search_places", side_effect=ServiceError(429, "RATE_LIMITED", "限流")):
            initial = self.result(self.batch(start, self.confirm(start, 0), self.confirm(start, 1)))
        t = initial["trip_plan"]
        meal = t["stops"][2]["stop_id"]
        issue = next(i for i in t["issues"] if i["code"] == "RATE_LIMITED")
        self.assertEqual(issue["details"]["stop_id"], meal)
        selected = self.result(self.batch(initial, self.choose(initial["leg_routes"][0])))
        self.nearby.assert_not_called()
        retry = {"op": "update_stop", "stop_id": meal, "changes": {"place_query": "餐厅"}}
        self.routes.reset_mock()
        ready = self.result(self.batch(selected, retry))
        plan = ready["trip_plan"]
        self.assertEqual(plan["legs"], selected["trip_plan"]["legs"])
        self.assertEqual(plan["stop_candidates"][0]["stop_id"], meal)
        self.assertEqual(len(plan["stop_candidates"][0]["candidates"]), 3)
        with patch.object(registry.nearby, "search_places", side_effect=ServiceError(504, "AMAP_TIMEOUT", "超时")) as fail:
            self.assertEqual(self.batch(ready, retry).status_code, 504)
            self.assertEqual(fail.call_count, 2)
        cached = self.result(self.client.get(f"/api/agent/plans/{plan['plan_context']['plan_id']}",
                                             headers=self.headers))["trip_plan"]
        self.assertEqual(plan, cached)
        self.routes.assert_not_called()

    def test_destination_prefixed_dining_query_uses_confirmed_center(self):
        planned = intent()
        planned.stops[2].place_query = "梧桐山附近餐厅"
        planned.stops[2].stay_duration_s = 3600
        self.model.return_value = planned
        start = self.initial()
        stops = start["trip_plan"]["stops"]
        self.assertIsNone(stops[2]["place_query"])
        self.assertEqual([call.args[0].keyword for call in self.locations.call_args_list], ["深大", "梧桐山"])
        self.nearby.assert_not_called()
        ready = self.result(self.batch(start, self.confirm(start, 0), self.confirm(start, 1)))
        self.nearby.assert_called_once()
        query = self.nearby.call_args.args[0]
        self.assertEqual(query.center.model_dump(), coordinates("梧桐山"))
        self.assertEqual(query.keyword, "餐厅")
        group, = ready["trip_plan"]["stop_candidates"]
        self.assertEqual(group["stop_id"], stops[2]["stop_id"])
        self.assertEqual(len(group["candidates"]), 3)
        selected = self.result(self.batch(ready, self.choose(ready["leg_routes"][0])))
        self.routes.reset_mock()
        after = self.result(self.batch(selected, self.confirm(selected, 2)))["trip_plan"]
        self.assertEqual([s["stop_id"] for s in after["stops"]], [s["stop_id"] for s in stops])
        self.assertEqual(after["stops"][2]["stay_duration_s"], 3600)
        self.assertEqual(after["stops"][1]["place"], selected["trip_plan"]["stops"][1]["place"])
        self.assertEqual(after["legs"][0]["selection"], selected["trip_plan"]["legs"][0]["selection"])
        self.assertEqual([(call.args[0].name, call.args[1].name) for call in self.routes.call_args_list],
                         [("梧桐山", "餐厅"), ("餐厅", "深大")])

    def test_natural_itinerary_dining_confirmation_timeline_and_edits(self):
        start = self.initial()
        stops = start["trip_plan"]["stops"]
        self.assertEqual([stop["role"] for stop in stops], ["origin", "destination", "waypoint", "return"])
        self.assertEqual([stop["activity_type"] for stop in stops], [None, "hiking", "dining", None])
        self.nearby.assert_not_called()
        self.routes.assert_not_called()
        day = self.result(self.batch(start, self.confirm(start, 0), self.confirm(start, 1)))
        self.assertEqual(day["trip_plan"]["stops"][0]["confirmation_ref"], day["trip_plan"]["stops"][-1]["confirmation_ref"])
        self.assertNotEqual(day["trip_plan"]["stops"][0]["stop_id"], day["trip_plan"]["stops"][-1]["stop_id"])
        self.assertEqual(len(day["leg_routes"]), 1)
        self.nearby.assert_called_once()
        (restaurant_choices,) = day["trip_plan"]["stop_candidates"]
        self.assertEqual(restaurant_choices["stop_id"], stops[2]["stop_id"])
        self.assertEqual([entry["data"]["distance_m"] for entry in restaurant_choices["candidates"]], [150, 340, 500])
        self.assertIn("agent", day["tool_modules"])
        row = self.result(self.batch(day, self.confirm(day, 2)))
        self.assertEqual(len(row["leg_routes"]), 3)
        meal = row["trip_plan"]["stops"][2]
        context = row["trip_plan"]["plan_context"]
        request = {"plan_view": "structured_trip", "message": "用餐改为75分钟", "plan_context": context}
        self.model.return_value = EditIntent.model_validate({"message": "更新停留", "operations": [
            {"op": "update_stop", "stop_id": meal["stop_id"], "changes": {"stay_duration_s": 4500}},
        ]})
        previous_routes = self.routes.call_count
        edited = self.result(self.post("/api/agent", request, "natural-edit"))
        self.assertEqual(edited["trip_plan"]["stops"][2]["stay_duration_s"], 4500)
        self.assertEqual(edited["trip_plan"]["stops"][2]["duration_source"], "user_specified")
        self.assertNotEqual(edited["trip_plan"]["stops"][3]["arrival_at"], row["trip_plan"]["stops"][3]["arrival_at"])
        self.assertEqual(edited["trip_plan"]["plan_context"]["revision"], context["revision"] + 1)
        self.assertEqual(self.result(self.post("/api/agent", request, "natural-edit")), edited)
        self.assertEqual(self.routes.call_count, previous_routes)
        self.assertEqual(edited["trip_plan"]["stops"][0]["departure_source"], "backend_calculated")

    def test_operations_atomic_revision_and_replay(self):
        start = self.initial()
        first = start["trip_plan"]["stops"][0]["stop_id"]
        operation = {"op": "add_stop", "after_stop_id": first,
                     "stop": {"role": "waypoint", "activity_type": "rest"}}
        def submit(index):
            return self.batch(start, operation, key=f"parallel-{index}")
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(submit, (0, 1)))
        self.assertEqual(sorted(item.status_code for item in responses), [200, 409])
        index = next(i for i, item in enumerate(responses) if item.status_code == 200)
        loser = responses[1 - index].json()
        self.assertEqual(loser["error"]["code"], "STALE_PLAN_REVISION")
        data = self.result(responses[index])
        added = data["operation_results"][0]
        self.assertEqual((added["sequence"], added["role"]), (2, "waypoint"))
        self.assertEqual(self.result(submit(index)), data)
        conflict = self.batch(start, {"op": "update_trip", "changes": {"title": "不同意图"}}, key=f"parallel-{index}")
        self.assertEqual(conflict.json()["error"]["code"], "IDEMPOTENCY_KEY_REUSED")
        path = "/api/agent/plans/" + data["trip_plan"]["plan_context"]["plan_id"]
        current = self.result(self.client.get(path, headers=self.headers))
        self.assertEqual(current["operation_results"], [])
        self.assertEqual(len(current["trip_plan"]["stops"]), 5)
        bad = self.batch(current, {"op": "update_trip", "changes": {"title": "不能生效"}},
                         {"op": "move_stop", "stop_id": first, "after_stop_id": added["stop_id"]})
        self.assertEqual(bad.status_code, 422)
        self.assertEqual(self.result(self.client.get(path, headers=self.headers)), current)
        self.assertEqual(self.post("/api/agent", {
            "plan_view": "structured_trip", "message": "同时存在", "plan_operations": [operation],
            "plan_context": current["trip_plan"]["plan_context"],
        }).status_code, 422)

    def test_repeated_directed_leg_uses_different_refs_and_survives_saving(self):
        self.model.return_value = NewIntent.model_validate({
            "message": "确认站点", "title": "重复往返", "travel_date": "2027-01-02",
            "stops": [
                {"role": "origin", "activity_type": None, "place_query": "深大"},
                {"role": "destination", "activity_type": "hiking", "place_query": "梧桐山"},
                {"role": "waypoint", "activity_type": None, "place_query": "深大"},
                {"role": "waypoint", "activity_type": None, "place_query": "梧桐山"},
            ],
        })
        start = self.initial()
        stops = start["trip_plan"]["stops"]
        row = self.result(self.batch(start, self.confirm(start, 0), self.confirm(start, 1),
            {"op": "confirm_place", "stop_id": stops[2]["stop_id"], "reuse_confirmed_stop_id": stops[0]["stop_id"]},
            {"op": "confirm_place", "stop_id": stops[3]["stop_id"], "reuse_confirmed_stop_id": stops[1]["stop_id"]}))
        groups = row["leg_routes"]
        self.assertEqual(len(groups), 3)
        self.assertEqual(groups[0]["from_confirmation_ref"], groups[2]["from_confirmation_ref"])
        self.assertNotEqual(groups[0]["leg_id"], groups[2]["leg_id"])
        self.assertNotEqual(groups[0]["route_options"][0]["route_ref"], groups[2]["route_options"][0]["route_ref"])
        mismatch = self.choose(groups[0])
        mismatch["selection"]["leg_id"] = groups[2]["leg_id"]
        self.assertEqual(self.batch(row, mismatch).json()["error"]["code"], "ROUTE_SELECTION_MISMATCH")
        data = self.result(self.batch(row, self.choose(groups[0], 1), self.choose(groups[1]), self.choose(groups[2])))
        self.routes.reset_mock()
        saved = self.save(data)
        self.assertEqual([leg["duration_s"] for leg in saved["legs"]], [700, 600, 600])
        self.routes.assert_not_called()

    def test_page_and_natural_edit_share_revision_and_move_remove_are_replayable(self):
        start = self.initial()
        stops = start["trip_plan"]["stops"]
        first, main, meal, _ = [stop["stop_id"] for stop in stops]
        applying = Event()
        finished = Event()

        def natural(*args):
            applying.set()
            self.assertTrue(finished.wait(5))
            return EditIntent.model_validate({"message": "改名", "operations": [
                {"op": "update_trip", "changes": {"title": "过时的自然语言修改"}},
            ]})

        self.model.side_effect = natural
        body = {"plan_view": "structured_trip", "message": "改名", "plan_context": start["trip_plan"]["plan_context"]}
        with ThreadPoolExecutor(max_workers=1) as pool:
            recorded = pool.submit(self.post, "/api/agent", body, "natural-race")
            try:
                self.assertTrue(applying.wait(5))
                page = self.result(self.batch(start, {"op": "move_stop", "stop_id": meal, "after_stop_id": first},
                                              key="page-move"))
            finally:
                finished.set()
            self.assertEqual(recorded.result().json()["error"]["code"], "STALE_PLAN_REVISION")
        self.assertEqual(page["trip_plan"]["stops"][1]["stop_id"], meal)
        self.assertEqual(self.result(self.batch(start, {"op": "move_stop", "stop_id": meal, "after_stop_id": first},
                                                key="page-move")), page)
        removed = self.result(self.batch(page, {"op": "remove_stop", "stop_id": meal}, key="page-remove"))
        self.assertEqual(removed["trip_plan"]["stops"][1]["stop_id"], main)
        self.assertEqual(self.result(self.batch(page, {"op": "remove_stop", "stop_id": meal},
                                                key="page-remove")), removed)

    def test_cycling_estimate_persists_and_legacy_view_is_preserved(self):
        self.model.return_value = intent(with_dining=False)
        start = self.initial()
        row = self.result(self.batch(start, self.confirm(start, 0), self.confirm(start, 1)))
        group = row["leg_routes"][0]
        mode = {"op": "set_leg_mode", "leg_id": group["leg_id"], "requested_mode": "cycling"}
        row = self.result(self.batch(row, mode))
        group, other = row["leg_routes"]
        self.assertEqual(group["route_options"][0]["duration_s"], 720)
        self.assertNotIn("geometry", group["route_options"][0])
        selected = self.result(self.batch(row, self.choose(group), self.choose(other)))
        self.routes.reset_mock()
        saved = self.save(selected)
        self.assertEqual(saved["legs"][0]["route_estimate"]["duration_s"], 720)
        self.assertNotIn("estimate_ref", saved["legs"][0]["route_estimate"])
        self.assertIsNone(saved["legs"][0]["route"])
        self.routes.assert_not_called()

    def test_advice_is_grounded_revision_scoped_and_restored_without_upstreams(self):
        planned = intent()
        planned.stops[2].stay_duration_s = 2700
        planned.stops[0].departure_at = planned.time_window.start_at
        planned.time_window = None
        self.model.return_value = planned
        start = self.initial()
        confirmed = self.result(self.batch(start, self.confirm(start, 0), self.confirm(start, 1)))
        confirmed = self.result(self.batch(confirmed, self.confirm(confirmed, 2)))
        current = self.result(self.batch(confirmed, *(self.choose(group) for group in confirmed["leg_routes"])))
        body = {"plan_context": current["trip_plan"]["plan_context"]}
        def forecast(query):
            if query.latitude == POINTS["餐厅"][0]:
                raise ServiceError(502, "UPSTREAM_ERROR", "暂时无数据")
            return SimpleNamespace(meta=ResponseMeta(source="real", module="weather"),
                data=SimpleNamespace(timezone="Asia/Shanghai", weather=[
                    SimpleNamespace(time=f"{query.date}T{hour:02}:00", temperature=19,
                                    precipitation_probability=70 if hour == query.start_hour + 1 else 10,
                                    precipitation=1.2 if hour == query.start_hour + 1 else 0, wind_speed=10)
                    for hour in range(query.start_hour, query.end_hour + 1)
                    if not (query.latitude == POINTS["梧桐山"][0] and hour == query.end_hour)
                ]))
        def complete(connection, key, config, messages, **options):
            catalog = json.loads(messages[-1]["content"])
            return {"content": json.dumps({"overall": catalog["summaries"][0],
                "order": [item["category"] for item in catalog["items"]]})}, "stop"

        with patch.dict(os.environ, {"ZHIPU_API_KEY": "fixture-only"}):
            weather = self.enterContext(patch.object(registry.weather, "get_weather", side_effect=forecast))
            model = self.enterContext(patch("web_app.services.travel_advice._complete", side_effect=complete))
            self.assertEqual(self.client.post("/api/v3/trip-advice", json=body).status_code, 401)
            original = self.result(self.post("/api/v3/trip-advice", body))
            self.assertEqual(original["weather_stops"], 3)
            by_category = {item["category"]: item for item in original["items"]}
            self.assertEqual(len(by_category["transport"]["evidence"]), 3)
            self.assertIn("出发 01-02 09:00", by_category["schedule"]["evidence"][0])
            self.assertEqual(by_category["schedule"]["level"], "normal")
            self.assertIn("无法核实", "\n".join(by_category["risk"]["evidence"]))
            self.assertIn("停留 120 分钟", "\n".join(by_category["activity"]["evidence"]))
            self.assertIn("降雨概率 70%", "\n".join(by_category["weather"]["evidence"]))
            self.assertIn("预报覆盖不完整", by_category["weather"]["content"])
            self.assertIn("明显恶化", "\n".join(by_category["weather"]["evidence"]))
            self.assertIn("缩短", by_category["weather"]["content"])
            self.assertEqual(by_category["weather"]["level"], "warning")
            restaurant = current["trip_plan"]["stops"][2]
            edited = self.result(self.batch(current, {"op": "update_stop", "stop_id": restaurant["stop_id"],
                                                     "changes": {"stay_duration_s": 3600}}))
            self.assertIsNone(edited["trip_plan"]["travel_advice"])
            self.assertEqual(self.post("/api/v3/trip-advice", body).status_code, 409)
            fresh = self.result(self.post("/api/v3/trip-advice",
                                          {"plan_context": edited["trip_plan"]["plan_context"]}))
            self.assertNotEqual(original["plan_revision"], fresh["plan_revision"])
            self.assertIn("停留 60 分钟", "\n".join(next(item["evidence"] for item in fresh["items"]
                                                            if item["category"] == "activity")))
            weather.reset_mock()
            model.reset_mock()
            self.routes.reset_mock()
            saved = self.save(edited)
            self.assertEqual(saved["travel_advice"], fresh)
            weather.assert_not_called()
            model.assert_not_called()
            self.routes.assert_not_called()

    def test_replacement_search_keeps_confirmed_plan_and_old_route_cache_does_not_clear_selection(self):
        start = self.initial()
        places = self.result(self.batch(start, self.confirm(start, 0), self.confirm(start, 1)))
        meal = self.result(self.batch(places, self.confirm(places, 2)))
        chosen = self.result(self.batch(meal, *(self.choose(group) for group in meal["leg_routes"])))
        plan = chosen["trip_plan"]
        stop_id = plan["stops"][2]["stop_id"]
        search = {"op": "update_stop", "stop_id": stop_id, "changes": {"place_query": "粤菜"}}
        self.routes.reset_mock()
        with patch.object(registry.nearby, "search_places", side_effect=ServiceError(502, "UPSTREAM_ERROR", "上游不可用")):
            failure = self.batch(chosen, search)
            self.assertEqual(failure.status_code, 502)
        cached = self.result(self.client.get(f"/api/agent/plans/{plan['plan_context']['plan_id']}",
                                             headers=self.headers))["trip_plan"]
        self.assertEqual(cached, plan)
        with patch.object(registry.nearby, "search_places", return_value=self.dining(SimpleNamespace(
            limit=8, category="dining", center=SimpleNamespace(latitude=POINTS["梧桐山"][0])
        ))):
            found = self.result(self.batch(chosen, search))
        self.routes.assert_not_called()
        self.assertEqual(found["trip_plan"]["stops"], plan["stops"])
        self.assertEqual(found["trip_plan"]["legs"], plan["legs"])
        with patch.object(registry.route, "get_candidates", side_effect=ServiceError(502, "UPSTREAM_ERROR", "折返失败")):
            failure = self.batch(found, self.confirm(found, 2))
            self.assertEqual(failure.status_code, 502)
            self.assertIn("原行程已保留", failure.json()["error"]["message"])
        cached = self.result(self.client.get(f"/api/agent/plans/{plan['plan_context']['plan_id']}",
                                             headers=self.headers))["trip_plan"]
        self.assertEqual(cached, found["trip_plan"])
        from time import time
        with patch("web_app.services.structured_plan.time", return_value=time() + 40), patch.dict(
            os.environ, {"AMAP_KEY": "fixture-amap"}
        ):
            changed = self.result(self.batch(found, self.confirm(found, 2)))
        self.assertEqual(self.routes.call_count, 2)
        updated = changed["trip_plan"]
        self.assertEqual(updated["legs"][0]["selection"], plan["legs"][0]["selection"])
        self.assertEqual([(stop["stop_id"], stop["stay_duration_s"]) for stop in updated["stops"]],
                         [(stop["stop_id"], stop["stay_duration_s"]) for stop in plan["stops"]])
        self.assertEqual(updated["stops"][1]["place"], plan["stops"][1]["place"])

    def test_calm_weather_and_short_routes_have_no_action_cards(self):
        from web_app.services.travel_advice import _build_items

        origin = SimpleNamespace(id="origin", sequence=1, name="深大", structured_stop={"role": "origin"},
                                 arrival_at=None, departure_at=intent().time_window.start_at, notes=None)
        destination = SimpleNamespace(id="park", sequence=2, name="公园", structured_stop={"role": "destination",
            "activity_type": "hiking"}, arrival_at=origin.departure_at, departure_at=origin.departure_at,
            stay_duration_s=3600, notes=None)
        forecasts = {stop.id: ([SimpleNamespace(time="2027-01-02T09:00", temperature=23,
                       precipitation_probability=10, precipitation=0, wind_speed=5)], 1)
                     for stop in (origin, destination)}
        short_walk = SimpleNamespace(transport_mode="walking", route_estimate=None,
                                     route=SimpleNamespace(distance_m=700, duration_s=600, transfer_count=None))
        snapshot = SimpleNamespace(stops=[origin, destination], legs=[short_walk], start_at=origin.departure_at)
        items, count = _build_items(snapshot, forecasts, {})
        self.assertEqual(count, 2)
        self.assertTrue(all(item.level == "normal" and not item.content for item in items))

    def test_advice_refresh_preserves_last_success_until_replacement_is_valid(self):
        planned = intent()
        planned.stops[2].stay_duration_s = 2700
        self.model.return_value = planned
        start = self.initial()
        confirmed = self.result(self.batch(start, self.confirm(start, 0), self.confirm(start, 1)))
        confirmed = self.result(self.batch(confirmed, self.confirm(confirmed, 2)))
        current = self.result(self.batch(confirmed, *(self.choose(group) for group in confirmed["leg_routes"])))
        context = current["trip_plan"]["plan_context"]
        body = {"plan_context": context}
        advice_path = "/api/v3/trip-advice"
        plan_path = f"/api/agent/plans/{context['plan_id']}"

        def completion(reverse=False):
            def complete(connection, key, config, messages, **options):
                catalog = json.loads(messages[-1]["content"])
                categories = [item["category"] for item in catalog["items"]]
                return {"content": json.dumps({"overall": catalog["summaries"][0],
                    "order": list(reversed(categories)) if reverse else categories})}, "stop"
            return complete

        with patch.dict(os.environ, {"ZHIPU_API_KEY": "fixture-only"}), patch.object(
            registry.weather, "get_weather", side_effect=ServiceError(502, "UPSTREAM_ERROR", "暂时无数据"),
        ), patch("web_app.services.travel_advice._complete", side_effect=completion()) as model:
            original = self.result(self.post(advice_path, body))

            model.side_effect = ServiceError(502, "GLM_NETWORK_ERROR", "智谱暂时不可用")
            failed = self.post(advice_path, body)
            self.assertEqual(failed.status_code, 502)
            self.assertEqual(failed.json()["error"]["code"], "GLM_NETWORK_ERROR")
            retained = self.result(self.client.get(plan_path, headers=self.headers))["trip_plan"]
            self.assertEqual(retained["plan_context"], context)
            self.assertEqual(retained["travel_advice"], original)

            model.side_effect = None
            model.return_value = ({"content": "{}"}, "stop")
            invalid = self.post(advice_path, body)
            self.assertEqual(invalid.status_code, 502)
            self.assertEqual(invalid.json()["error"]["code"], "GLM_INVALID_JSON")
            retained = self.result(self.client.get(plan_path, headers=self.headers))["trip_plan"]
            self.assertEqual(retained["travel_advice"], original)

            model.side_effect = completion(reverse=True)
            fresh = self.result(self.post(advice_path, body))
            self.assertEqual(fresh["items"], list(reversed(original["items"])))
            updated = self.result(self.client.get(plan_path, headers=self.headers))["trip_plan"]
            self.assertEqual(updated["plan_context"], context)
            self.assertEqual(updated["travel_advice"], fresh)

    def save(self, state):
        body = {"plan_context": state["trip_plan"]["plan_context"]}
        self.assertEqual(self.post("/api/v3/trips", {**body, "route_selections": []}).status_code, 422)
        proposal = self.result(self.post("/api/v3/trips", body), 201)
        reply = self.result(self.post(f"/api/v3/plan-proposals/{proposal['id']}/confirm", {
            "expected_base_revision_no": None, "preview_token": proposal["preview_token"],
        }))
        path = f"/api/v3/trips/{reply['trip_id']}"
        old = self.result(self.client.get(path, headers=self.headers))
        self.assertIn("id", old["stops"][0])
        self.assertNotIn("structured_stop", old["stops"][0])
        saved = self.result(self.client.get(path + "/revisions/1?view=structured_trip", headers=self.headers))
        self.assertEqual(saved["stops"], proposal["candidate"]["stops"])
        self.assertEqual(saved["legs"], proposal["candidate"]["legs"])
        restore = self.result(self.post(path + "/revisions/1/restore-proposals", {"base_revision_no": 1}), 201)
        restored = self.result(self.post(f"/api/v3/plan-proposals/{restore['id']}/confirm", {
            "expected_base_revision_no": 1, "preview_token": restore["preview_token"],
        }))
        history = self.result(self.client.get(path + f"/revisions/{restored['revision_no']}?view=structured_trip",
                                              headers=self.headers))
        self.assertEqual(history["stops"], saved["stops"])
        self.assertEqual(history["legs"], saved["legs"])
        self.assertEqual(history.get("travel_advice"), saved.get("travel_advice"))
        return saved

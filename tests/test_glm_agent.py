import json
import os
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import requests
from fastapi.testclient import TestClient

from test_agent_tool_registry import POI, upstream
from test_route_provider import TRANSIT
from web_app import storage
from web_app.agent import glm_agent, session as agent_session
from web_app.main import app
from web_app.schemas.agent import AgentResult
from web_app.schemas.common import Success

PROMPTS = {
    "A": "请给我一个校园出行建议。",
    "B": "帮我搜索深圳大学粤海校区。",
    "C": "帮我查询深圳大学粤海校区的天气，并判断今天是否适合户外运动。",
    "D": "帮我规划从深圳大学粤海校区到深圳北站的出行路线，并结合天气给出建议。",
}
CAMPUS = "深圳大学粤海校区"
STATION = "深圳北站"
TODAY = datetime.now(glm_agent.SHANGHAI).date().isoformat()


def call(name, call_id, arguments):
    return {"id": call_id, "type": "function", "function": {
        "name": name, "arguments": arguments if isinstance(arguments, str) else json.dumps(arguments),
    }}


def reply(*calls, text=None, status="completed", advice="出门前查看天气，步行时留意交通。",
          model=glm_agent.DEFAULT_MODEL, reasoning=None):
    if text is None and not calls:
        text = json.dumps({"status": status, "message": advice, "missing_fields": []})
    message = {"role": "assistant", "content": text, "tool_calls": list(calls)}
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    return upstream({"model": model, "choices": [{
        "message": message, "finish_reason": "tool_calls" if calls else "stop",
    }]})


def search(name, call_id):
    return call("search_location", call_id, {"keyword": name})


def weather(ref="r1_1"):
    return call("get_weather", "call-weather", {
        "place_ref": ref, "date": TODAY, "start_hour": 8, "end_hour": 8,
    })


def location_data(name, coordinates="113.93,22.53"):
    return upstream({"status": "1", "count": "1", "pois": [{**POI, "name": name, "location": coordinates}]})


def weather_data():
    return upstream({"hourly": {"time": [f"{TODAY}T08:00"], "temperature_2m": [23],
                                "relative_humidity_2m": [65], "precipitation": [0],
                                "precipitation_probability": [20], "wind_speed_10m": [8]}})


class MockGlmAgentTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(storage, "DB_PATH", Path(directory) / "agent.sqlite"))
        storage.init_db()
        storage.register("agent-owner", "fixture-password")
        self.token = storage.login("agent-owner", "fixture-password")
        self.env = self.enterContext(patch.dict(os.environ, ZHIPU_API_KEY="fixture-glm", AMAP_KEY="fixture-amap",
                                                ZHIPU_MODEL="", ZHIPU_REASONING_EFFORT=""))
        self.http = self.enterContext(patch("requests.Session.post"))
        self.provider = self.enterContext(patch("weather_mcp.get_http_session")).return_value.get
        self.route = self.enterContext(patch("route_planner.requests.get"))
        self.enterContext(patch("weather_mcp.get_cached_weather", return_value=None))
        self.enterContext(patch("weather_mcp.save_weather_cache"))
        self.enterContext(patch("weather_mcp.get_cooldown_remaining", return_value=0))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.bodies = []

    def script(self, *replies):
        responses = iter(replies)

        def post(url, **kwargs):
            self.assertEqual(url, glm_agent.URL)
            self.assertEqual(kwargs["headers"]["Authorization"], "Bearer fixture-glm")
            self.assertFalse(kwargs["allow_redirects"])
            self.bodies.append(deepcopy(kwargs["json"]))
            return next(responses)

        self.http.side_effect = post

    def submit(self, case, *, headers=None, **fields):
        if headers is None:
            headers = {"Authorization": f"Bearer {self.token}"}
        return self.client.post("/api/agent", headers=headers, json={"message": PROMPTS[case], **fields})

    def success(self, case, **fields):
        response = self.submit(case, **fields)
        self.assertEqual(response.status_code, 200, response.text)
        return Success[AgentResult].model_validate(json.loads(response.text)).data

    def returned(self, index):
        return [(msg["tool_call_id"], json.loads(msg["content"]))
                for msg in self.bodies[index]["messages"] if msg["role"] == "tool"]

    def test_A_basic_json(self):
        self.script(reply())
        self.assertEqual(self.success("A").tool_modules, [])
        self.assertEqual(len(self.bodies), 1)
        self.assertEqual(self.bodies[0]["model"], "glm-5.3-flash")
        self.assertEqual(self.bodies[0]["thinking"], {"type": "enabled", "clear_thinking": False})
        self.assertEqual(self.bodies[0]["reasoning_effort"], "high")
        self.assertFalse(self.bodies[0]["do_sample"])
        self.assertNotIn("temperature", self.bodies[0])
        self.assertNotIn("top_p", self.bodies[0])
        self.assertEqual(self.bodies[0]["tool_choice"], "auto")
        self.assertNotIn("response_format", self.bodies[0])
        self.assertEqual(self.client.get("/api/capabilities").json()["agent"], "ready")
        self.provider.assert_not_called()

    def test_B_single_location_and_correlated_result(self):
        self.provider.return_value = location_data(CAMPUS)
        self.script(reply(search(CAMPUS, "call-campus")), reply())
        self.assertEqual(self.success("B").candidates[0].data.name, CAMPUS)
        [(call_id, output)] = self.returned(1)
        self.assertEqual((call_id, output["data"]["place_ref"]), ("call-campus", "r1_1"))
        assistant = self.bodies[1]["messages"][-2]
        self.assertEqual(assistant["tool_calls"], [search(CAMPUS, "call-campus")])
        self.assertEqual(self.provider.call_args.kwargs["params"]["keywords"], CAMPUS)

    def test_C_location_then_weather(self):
        self.provider.side_effect = [location_data(CAMPUS), weather_data()]
        search_call = search(CAMPUS, "call-campus")
        search_call["index"] = 0
        first = reply(search_call, reasoning="  private fixture one\n")
        second = reply(weather(), text="稍等。", reasoning="private fixture two")
        final = reply(advice="08:00 预报 23℃、降水概率 20%，可考虑在该时段户外运动。", reasoning="private fixture final")
        self.script(first, second, final)
        response = self.submit("C")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("reasoning_content", response.text)
        self.assertNotIn("private fixture", response.text)
        actual = Success[AgentResult].model_validate(response.json()).data
        self.assertEqual(actual.tool_modules, ["location", "weather"])
        self.assertEqual(actual.weather.data.weather[0].temperature, 23)
        self.assertIn("户外运动", actual.message)
        location, forecast = [value for _, value in self.returned(2)]
        self.assertEqual(location["data"]["exact_match"][0]["latitude"], 22.53)
        self.assertEqual(forecast["data"]["weather"][0]["temperature"], 23)
        self.assertEqual(self.provider.call_args.kwargs["params"]["start_date"], TODAY)
        continuation = self.bodies[2]["messages"][-4:]
        self.assertEqual([entry["role"] for entry in continuation], ["assistant", "tool", "assistant", "tool"])
        self.assertEqual(continuation[0], first.json.return_value["choices"][0]["message"])
        self.assertEqual(continuation[2], second.json.return_value["choices"][0]["message"])
        self.assertEqual([continuation[i]["tool_call_id"] for i in (1, 3)], ["call-campus", "call-weather"])
        self.assertTrue(all("response_format" not in body for body in self.bodies))

    def test_D_batch_locations_then_existing_transit_route_and_weather(self):
        self.provider.side_effect = [location_data(CAMPUS), location_data(STATION, "113.94,22.54"), weather_data()]
        self.route.return_value = upstream(TRANSIT)
        self.script(reply(search(CAMPUS, "call-campus"), search(STATION, "call-station")),
                    reply(status="needs_confirmation"))
        selection = self.success("D")
        self.assertEqual([c.data.name for c in selection.candidates], [CAMPUS, STATION])
        self.assertEqual(selection.status, "needs_confirmation")
        self.route.assert_not_called()
        route = call("route_planning", "call-route", {"mode": "transit"})
        self.script(reply(route, weather("confirmed_origin")),
                    reply(advice="可乘测试公交 101。08:00 有降雨可能，候车时可带伞。"))
        history = [{"role": "user", "content": PROMPTS["D"]},
                   {"role": "assistant", "content": selection.message}]
        actual = self.success("D", confirmed_origin=selection.candidates[0].model_dump(mode="json"),
                              confirmed_destination=selection.candidates[1].model_dump(mode="json"),
                              message="请用我已确认的地点继续规划。", history=history)
        self.assertEqual(selection.tool_modules + actual.tool_modules, ["location", "route", "weather"])
        self.assertEqual(actual.route.data.routes[0].duration_s, 390)
        self.assertEqual(len(actual.route.data.routes[0].geometry), 3)
        self.assertEqual(actual.weather.data.weather[0].temperature, 23)
        self.assertIn("测试公交 101", actual.message)
        params = self.route.call_args.kwargs["params"]
        self.assertEqual((params["origin"], params["destination"], params["city"]),
                         ("113.930000,22.530000", "113.940000,22.540000", "深圳"))
        returned = dict(self.returned(1) + self.returned(3))
        self.assertEqual(list(returned), ["call-campus", "call-station", "call-route", "call-weather"])
        self.assertEqual(returned["call-route"]["data"]["routes"][0]["duration_s"], 390)
        self.assertNotIn("geometry", returned["call-route"]["data"]["routes"][0])
        self.assertEqual(self.bodies[2]["messages"][1:3], history)
        definitions = {tool["function"]["name"]: tool["function"]["parameters"] for tool in self.bodies[2]["tools"]}
        self.assertEqual(set(definitions["route_planning"]["properties"]), {"mode", "city"})
        self.assertEqual(definitions["route_planning"]["required"], ["mode"])
        self.assertEqual(set(definitions["get_weather"]["properties"]["place_ref"]["enum"]),
                         {"confirmed_origin", "confirmed_destination"})
        self.assertIn("origin_ref", glm_agent.EXECUTOR.registry.argument_schema("route_planning")["required"])

    def confirmed_route_candidates(self):
        self.provider.side_effect = [location_data(CAMPUS), location_data(STATION, "113.94,22.54")]
        self.script(reply(search(CAMPUS, "campus"), search(STATION, "station")), reply(status="needs_confirmation"))
        return [item.model_dump(mode="json") for item in self.success("D").candidates]

    def test_confirmed_route_ignores_wrong_or_swapped_model_refs_and_client_coordinates(self):
        origin, destination = self.confirmed_route_candidates()
        origin["data"].update(latitude=0, longitude=0)
        destination["data"].update(latitude=1, longitude=1)
        self.route.return_value = upstream(TRANSIT)
        for start, end in ((CAMPUS, STATION), ("r1_2", "r1_1"), ("not-found", "invalid"),
                           ("confirmed_destination", "confirmed_origin")):
            with self.subTest(start=start, end=end):
                route = call("route_planning", "bound", {"origin_ref": start, "destination_ref": end, "mode": "transit"})
                self.script(reply(route), reply())
                actual = self.success("D", confirmed_origin=origin, confirmed_destination=destination,
                                      history=[{"role": "assistant", "content": "上一轮临时引用是 r1_1 和 r1_2。"}])
                self.assertIsNotNone(actual.route)
                params = self.route.call_args.kwargs["params"]
                self.assertEqual((params["origin"], params["destination"]),
                                 ("113.930000,22.530000", "113.940000,22.540000"))
                self.assertEqual(self.bodies[-1]["messages"][-2]["tool_calls"], [route])
        self.assertEqual(self.route.call_count, 4)

    def test_route_requires_both_confirmed_roles(self):
        origin, destination = self.confirmed_route_candidates()
        route = call("route_planning", "unconfirmed", {"mode": "transit"})
        for confirmed in ({}, {"confirmed_origin": origin}, {"confirmed_destination": destination}):
            with self.subTest(confirmed=list(confirmed)):
                self.script(reply(route), reply())
                actual = self.success("D", **confirmed)
                self.assertEqual(actual.status, "needs_confirmation")
                self.assertIsNone(actual.route)
                self.assertEqual(self.returned(-1)[-1][1]["error"]["code"], "LOCATION_CONFIRMATION_REQUIRED")
        self.route.assert_not_called()

    def test_confirmed_route_rejects_invalid_planning_parameters(self):
        origin, destination = self.confirmed_route_candidates()
        self.script(reply(call("route_planning", "invalid-mode", {"mode": "teleport"})), reply())
        actual = self.success("D", confirmed_origin=origin, confirmed_destination=destination)
        self.assertIsNone(actual.route)
        self.assertEqual(self.returned(-1)[0][1]["error"]["code"], "INVALID_ARGUMENT")
        self.route.assert_not_called()

    def test_weather_uses_confirmed_role_and_rejects_stale_references_or_coordinates(self):
        origin, destination = self.confirmed_route_candidates()
        destination["data"].update(latitude=1, longitude=1)
        self.provider.reset_mock(side_effect=True)
        self.provider.return_value = weather_data()
        arbitrary_coordinates = call("get_weather", "bad-coordinates", {
            **json.loads(weather("confirmed_origin")["function"]["arguments"]), "latitude": 0, "longitude": 0,
        })
        self.script(reply(weather("r1_2"), arbitrary_coordinates),
                    reply(weather("confirmed_destination")), reply())
        result = self.success("D", confirmed_origin=origin, confirmed_destination=destination)
        tool_results = [result for _, result in self.returned(-1)]
        self.assertEqual([item["error"]["code"] for item in tool_results[:2]],
                         ["REFERENCE_NOT_FOUND", "INVALID_ARGUMENT"])
        self.assertIn("confirmed_destination", tool_results[0]["error"]["message"])
        self.assertEqual((result.weather.data.latitude, result.weather.data.longitude), (22.54, 113.94))
        self.provider.assert_called_once()

    def test_missing_key_preserves_existing_501(self):
        self.env["ZHIPU_API_KEY"] = ""
        self.assertEqual(self.submit("A").status_code, 501)
        self.http.assert_not_called()

    def test_ambiguous_location_cannot_be_used_until_user_confirms(self):
        self.provider.return_value = upstream({"status": "1", "count": "1", "pois": [{**POI, "name": "近似地点"}]})
        self.script(reply(search(CAMPUS, "campus")), reply(weather()), reply(status="needs_confirmation"))
        actual = self.success("C")
        self.assertEqual(actual.status, "needs_confirmation")
        self.assertIsNone(actual.weather)
        self.assertNotIn("place_ref", self.returned(1)[0][1]["data"])
        self.assertEqual(self.returned(2)[1][1]["error"]["code"], "REFERENCE_NOT_FOUND")
        self.provider.assert_called_once()

    def test_tool_errors_return_to_glm(self):
        self.provider.side_effect = RuntimeError("fixture-amap")
        self.script(reply(call("get_weather", "bad-json", "{"), call("does_not_exist", "unknown", {}),
                          search(CAMPUS, "exception")), reply())
        actual = self.success("B")
        self.assertEqual(actual.candidates, [])
        self.assertNotIn("fixture-amap", actual.message)
        self.assertEqual([item["error"]["code"] for _, item in self.returned(1)],
                         ["INVALID_ARGUMENT_JSON", "UNKNOWN_TOOL", "UPSTREAM_ERROR"])

    def test_user_confirmed_candidate_is_available_on_followup(self):
        self.provider.return_value = location_data(CAMPUS)
        self.script(reply(search(CAMPUS, "candidate")), reply())
        candidate = self.success("B").candidates[0].model_dump(mode="json")
        candidate["data"].update(name="不可信的地点名称", latitude=0, longitude=0)
        self.provider.return_value = weather_data()
        local_weather = call("get_weather", "weather-by-confirmation", {"date": TODAY, "start_hour": 8, "end_hour": 8})
        self.script(reply(local_weather), reply())
        result = self.success("C", confirmed_origin=candidate)
        self.assertEqual(result.tool_modules, ["weather"])
        prompt = self.bodies[2]["messages"][0]["content"]
        self.assertIn("confirmed_origin", prompt)
        self.assertIn(CAMPUS, prompt)
        self.assertNotIn("不可信的地点名称", prompt)
        self.assertEqual((result.weather.data.latitude, result.weather.data.longitude), (22.53, 113.93))
        self.assertEqual(self.provider.call_args.kwargs["params"]["start_date"], TODAY)

    def test_unconfigured_location_is_explicit(self):
        self.env["AMAP_KEY"] = ""
        self.script(reply(search(CAMPUS, "campus")), reply())
        actual = self.success("B")
        self.assertIn("地点服务尚未配置", actual.message)
        self.assertEqual(self.returned(1)[0][1]["error"]["code"], "PROVIDER_NOT_CONFIGURED")

    def test_invalid_json_and_incomplete_schema(self):
        self.env["ZHIPU_MODEL"] = glm_agent.COMPARISON_MODEL
        for text in ("```json\n{}\n```", "{}", '[]',
                     '{"status":"completed","message":"建议","missing_fields":[1]}',
                     '{"status":"completed","message":1,"missing_fields":[]}',
                     '{"status":"completed","message":"建议","missing_fields":[],"route":{}}'):
            with self.subTest(text=text):
                self.script(reply(text=text, model=glm_agent.COMPARISON_MODEL))
                error = self.submit("A")
                self.assertEqual((error.status_code, error.json()["error"]["code"]), (502, "GLM_INVALID_JSON"))

    def test_flash_reasoning_effort_configuration(self):
        for effort in ("low", "max"):
            self.env["ZHIPU_REASONING_EFFORT"] = effort
            self.script(reply())
            self.success("A")
            self.assertEqual(self.bodies[-1]["reasoning_effort"], effort)
            self.assertEqual(self.bodies[-1]["thinking"]["type"], "enabled")

    def test_legacy_flash_comparison_profile(self):
        self.env["ZHIPU_MODEL"] = glm_agent.COMPARISON_MODEL
        self.env["ZHIPU_REASONING_EFFORT"] = "max"
        self.script(reply(model=glm_agent.COMPARISON_MODEL))
        self.success("A")
        self.assertEqual(self.bodies[0]["model"], "glm-4.7-flash")
        self.assertEqual(self.bodies[0]["thinking"], {"type": "disabled"})
        self.assertNotIn("reasoning_effort", self.bodies[0])
        self.assertNotIn("response_format", self.bodies[0])

    def test_json_repair_has_no_tools_and_keeps_tool_context(self):
        self.provider.return_value = location_data(CAMPUS)
        search_reply = reply(search(CAMPUS, "call-campus"), reasoning="private fixture before repair")
        invalid = reply(text="地点有结果。", reasoning="private fixture malformed answer")
        self.script(search_reply, invalid, reply())
        self.assertEqual(self.success("B").candidates[0].data.name, CAMPUS)
        self.assertNotIn("response_format", self.bodies[1])
        repair = self.bodies[2]
        self.assertEqual(repair["response_format"], {"type": "json_object"})
        self.assertNotIn("tools", repair)
        self.assertNotIn("tool_choice", repair)
        self.assertEqual(repair["messages"][-4], search_reply.json.return_value["choices"][0]["message"])
        self.assertEqual(repair["messages"][-3]["tool_call_id"], "call-campus")
        self.assertEqual(repair["messages"][-2], invalid.json.return_value["choices"][0]["message"])
        self.provider.assert_called_once()

    def test_invalid_repair_is_rejected_without_further_attempts(self):
        self.script(reply(text="{}"), reply(text='{ "status": "completed", "message": 5, "missing_fields": [] }'))
        error = self.submit("A")
        self.assertEqual((error.status_code, error.json()["error"]["code"]), (502, "GLM_INVALID_JSON"))
        self.assertEqual(self.http.call_count, 2)

    def test_invalid_model_settings_do_not_call_provider(self):
        self.env["ZHIPU_REASONING_EFFORT"] = "medium"
        for model in ("glm-5.3-flash", "unsupported-model"):
            self.env["ZHIPU_MODEL"] = model
            response = self.submit("A")
            self.assertEqual((response.status_code, response.json()["error"]["code"]), (503, "GLM_INVALID_CONFIG"))
        self.http.assert_not_called()

    def test_http_errors(self):
        for exception, status, code in ((requests.Timeout("fixture-glm"), 504, "GLM_TIMEOUT"),
                                        (requests.ConnectionError("fixture-glm"), 502, "GLM_NETWORK_ERROR")):
            with self.subTest(code=code):
                self.http.side_effect = exception
                response = self.submit("A")
                self.assertEqual((response.status_code, response.json()["error"]["code"]), (status, code))
                self.assertNotIn("fixture-glm", response.text)
        self.script(upstream({}, status=429))
        self.assertEqual(self.submit("A").json()["error"]["code"], "GLM_RATE_LIMITED")
        self.script(upstream({"error": {"code": "1305", "message": "fixture-glm"}}, status=200,
                             headers={"Retry-After": "19"}))
        response = self.submit("A")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["error"]["details"],
                         {"provider_code": "1305", "retry_after_seconds": 19, "http_status": 200})
        self.assertNotIn("fixture-glm", response.text)

    def test_tool_round_limit(self):
        self.provider.return_value = location_data(CAMPUS)
        with patch.object(glm_agent, "MAX_TOOL_ROUNDS", 2):
            self.script(*(reply(search(CAMPUS, f"call-{i}")) for i in range(3)))
            response = self.submit("B")
        self.assertEqual(response.json()["error"]["code"], "GLM_TOOL_ROUND_LIMIT")
        self.assertEqual((self.http.call_count, self.provider.call_count), (3, 2))

    def test_anonymous_invalid_and_revoked_sessions_never_call_glm(self):
        for headers in ({}, {"Authorization": "Bearer invalid-session"}):
            response = self.submit("A", headers=headers)
            self.assertEqual((response.status_code, response.json()["error"]["code"]), (401, "AUTH_REQUIRED"))
        self.script(reply())
        cookie = {"Cookie": f"campusgo_session={self.token}"}
        self.assertEqual(self.success("A", headers=cookie).status, "completed")
        bearer = {"Authorization": f"Bearer {self.token}"}
        self.assertEqual(self.client.post("/api/auth/logout", headers=bearer).status_code, 200)
        self.assertEqual(self.submit("A", headers=bearer).status_code, 401)
        self.assertEqual(self.submit("A", headers=cookie).status_code, 401)
        self.assertEqual(self.http.call_count, 1)

    def test_revocation_stops_subsequent_model_and_tool_calls(self):
        def post(*args, **kwargs):
            storage.logout(self.token)
            return reply(search(CAMPUS, "first"))

        self.http.side_effect = post
        self.assertEqual(self.submit("B").status_code, 401)
        self.http.assert_called_once()
        self.provider.assert_not_called()

    def test_rate_limit_is_per_user_across_sessions(self):
        another_session = storage.login("agent-owner", "fixture-password")
        other_headers = {"Authorization": f"Bearer {another_session}"}
        self.script(reply(), reply(), reply())
        with patch.object(agent_session, "REQUESTS_PER_WINDOW", 2), patch.object(agent_session, "time", return_value=100):
            self.success("A")
            self.success("A", headers=other_headers)
            response = self.submit("A", headers=other_headers)
            self.assertEqual((response.status_code, response.json()["error"]["code"]), (429, "AGENT_RATE_LIMITED"))
            self.assertEqual(response.json()["error"]["details"]["retry_after_seconds"], 60)
            self.assertEqual(self.http.call_count, 2)
        with patch.object(agent_session, "REQUESTS_PER_WINDOW", 2), patch.object(agent_session, "time", return_value=160):
            self.success("A")
        self.assertEqual(self.http.call_count, 3)

    def test_unconfirmed_exact_search_results_cannot_trigger_route(self):
        self.provider.side_effect = [location_data(CAMPUS), location_data(STATION)]
        route = call("route_planning", "unconfirmed", {
            "origin_ref": "r1_1", "destination_ref": "r1_2", "mode": "transit",
        })
        self.script(reply(search(CAMPUS, "campus"), search(STATION, "station")), reply(route), reply())
        actual = self.success("D")
        self.assertEqual(actual.status, "needs_confirmation")
        self.assertIsNone(actual.route)
        self.route.assert_not_called()
        self.assertEqual(self.returned(2)[-1][1]["error"]["code"], "LOCATION_CONFIRMATION_REQUIRED")

    def test_forged_expired_and_cross_session_references_never_call_glm_or_route(self):
        self.provider.return_value = location_data(CAMPUS)
        self.script(reply(search(CAMPUS, "campus")), reply())
        candidate = self.success("B").candidates[0].model_dump(mode="json")
        self.assertTrue(candidate["data"]["confirmation_ref"])
        storage.register("agent-other", "fixture-password")
        other_user = storage.login("agent-other", "fixture-password")
        another_session = storage.login("agent-owner", "fixture-password")
        forged = deepcopy(candidate)
        forged["data"]["confirmation_ref"] = "x" * 32
        for token, evidence in ((other_user, candidate), (another_session, candidate), (self.token, forged)):
            response = self.submit("D", headers={"Authorization": f"Bearer {token}"}, confirmed_origin=evidence)
            self.assertEqual((response.status_code, response.json()["error"]["code"]),
                             (422, "INVALID_PLACE_REFERENCE"))
        missing = deepcopy(candidate)
        del missing["data"]["confirmation_ref"]
        self.assertEqual(self.submit("D", confirmed_origin=missing).status_code, 422)
        with storage.connection() as db:
            db.execute("UPDATE agent_place_candidates SET expires_at = 0")
        self.assertEqual(self.submit("D", confirmed_origin=candidate).status_code, 422)
        self.assertEqual(self.http.call_count, 2)
        self.route.assert_not_called()

"""Opt-in protocol probes and the original authenticated CampusGo live cases."""

import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from secrets import token_urlsafe
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4
from unittest.mock import patch

import requests
from fastapi.testclient import TestClient

from test_glm_agent import PROMPTS, STATION, TODAY
from web_app import storage
from web_app.agent import glm_agent
from web_app.main import app
from web_app.schemas.agent import AgentResult
from web_app.schemas.common import Success
from web_app.services.base import ServiceError
from web_app.services.trip_repository import init_trip_storage


def probe_tool(name, description, properties):
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": list(properties),
    }}}


LOOKUP = probe_tool("probe_lookup", "返回用于后续验证的测试地点编码。", {})
CHECK = probe_tool("probe_check", "验证上一工具返回的测试编码。", {"code": {"type": "string"}})
PROBE_CODE = "south-gate-test"


class LiveGlmAgentTests(unittest.TestCase):
    pause_seconds = None
    next_request_at = 0.0

    def setUp(self):
        if os.getenv("CAMPUSGO_LIVE") != "1":
            self.skipTest("CAMPUSGO_LIVE is disabled")
        if not os.getenv("ZHIPU_API_KEY", "").strip():
            self.skipTest("MISSING_ZHIPU_API_KEY (0 requests sent)")
        if self.pause_seconds is not None:
            self.skipTest(f"Earlier GLM rate limit; remaining cases stopped. Retry after {self.pause_seconds}s or later.")
        self.config = glm_agent.ModelConfig.from_env()
        if self._testMethodName.startswith("test_0"):
            return
        if not self._testMethodName.startswith("test_A_") and not os.getenv("AMAP_KEY", "").strip():
            self.skipTest("MISSING_AMAP_KEY")
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(storage, "DB_PATH", Path(directory) / "agent-live.sqlite"))
        storage.init_db()
        password = token_urlsafe(24)
        storage.register("agent-live", password)
        self.token = storage.login("agent-live", password)

    @contextmanager
    def observe_requests(self, case):
        rounds = []
        original_post = requests.Session.post

        def observe(session, url, **kwargs):
            if url != glm_agent.URL:
                return original_post(session, url, **kwargs)
            messages = kwargs["json"]["messages"]
            tool_results = [json.loads(entry["content"]) for entry in messages if entry["role"] == "tool"]
            sent = [{"tool": value["tool_name"], "status": value["status"],
                     "error": (value["error"] or {}).get("code")} for value in tool_results]
            # Avoid recording model-controlled tool names or response text.
            for result in sent:
                if result["tool"] not in {"search_location", "get_weather", "route_planning", "search_places",
                                          "assess_risk", "probe_lookup", "probe_check"}:
                    result["tool"] = "unknown"
            payload = kwargs["json"]
            row = {"http": None, "model": None, "reasoning_effort": payload.get("reasoning_effort"),
                   "json_mode": "response_format" in payload,
                   "elapsed_ms": None, "prompt_tokens": None, "completion_tokens": None, "total_tokens": None,
                   "finish_reason": None, "tool_calls": None, "verified_model": False, "results_sent": sent}
            rounds.append(row)
            sleep(max(0, self.next_request_at - monotonic()))
            started = monotonic()
            try:
                response = original_post(session, url, **kwargs)
            finally:
                row["elapsed_ms"] = round((monotonic() - started) * 1000, 1)
                type(self).next_request_at = monotonic() + 2
            row["http"] = response.status_code
            try:
                body = response.json()
                model = body.get("model", "").lower()
                if model in (glm_agent.DEFAULT_MODEL, glm_agent.COMPARISON_MODEL):
                    row["model"] = model
                    row["verified_model"] = model == payload["model"]
                for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    value = (body.get("usage") or {}).get(field)
                    row[field] = value if type(value) is int and value >= 0 else None
                choice = body["choices"][0]
                reason = choice.get("finish_reason")
                if reason in ("stop", "tool_calls", "length", "sensitive", "network_error"):
                    row["finish_reason"] = reason
                calls = choice["message"].get("tool_calls")
                row["tool_calls"] = len(calls) if isinstance(calls, list) else 0
            except (AttributeError, IndexError, KeyError, TypeError, ValueError):
                pass
            return response

        try:
            with patch.object(requests.Session, "post", new=observe):
                yield rounds
        finally:
            print(json.dumps({"live_case": case, "glm_rounds": rounds}, ensure_ascii=False))

    def stop_if_limited(self, error_code, details):
        if error_code == "GLM_RATE_LIMITED":
            type(self).pause_seconds = max(60, details.get("retry_after_seconds", 0))
            self.fail(f"GLM rate limited ({details}); no retries. Pause at least {self.pause_seconds}s.")

    def submit(self, case, **fields):
        client = TestClient(app)
        self.addCleanup(client.close)
        with self.observe_requests(f"CampusGo-{case}") as rounds:
            response = client.post("/api/agent", headers={"Authorization": f"Bearer {self.token}"},
                                   json={"message": PROMPTS[case], **fields})
        payload = json.loads(response.text)
        error = payload.get("error") or {}
        if response.status_code != 200:
            print(json.dumps({"live_case": f"CampusGo-{case}", "agent_http": response.status_code, "json_valid": False}))
        self.stop_if_limited(error.get("code"), error.get("details") or {})
        self.assertEqual(response.status_code, 200, error.get("code"))
        self.assertTrue(rounds and all(row["verified_model"] for row in rounds))
        result = Success[AgentResult].model_validate(payload).data
        print(json.dumps({"live_case": f"CampusGo-{case}", "agent_http": response.status_code, "json_valid": True}))
        return result, rounds

    def complete_probe(self, session, config, messages, tools=None, *, json_mode=False):
        try:
            return glm_agent._complete(session, os.environ["ZHIPU_API_KEY"].strip(), config,
                                       messages, tools, json_mode=json_mode)
        except ServiceError as error:
            self.stop_if_limited(error.error.code, error.error.details or {})
            self.fail(f"Protocol probe failed: {error.error.code}")

    def tool_probe(self, case, config, names, *, json_mode=False):
        definitions = [LOOKUP, CHECK] if len(names) == 2 else [LOOKUP]
        instructions = "必须先调用 probe_lookup 获取测试编码。"
        if len(names) == 2:
            instructions += "收到返回的编码后，才用该编码调用 probe_check。"
        messages = [{"role": "user", "content": instructions +
                     '工具调用完成后只返回 JSON 对象，字段为 status="completed"、message 字符串、missing_fields=[]。'}]
        with self.observe_requests(case), requests.Session() as session:
            for expected in names:
                message, reason = self.complete_probe(session, config, messages, definitions, json_mode=json_mode)
                calls = glm_agent._validated_calls(message, reason)
                self.assertEqual(len(calls), 1, "expected one tool call for this model round")
                function = calls[0]["function"]
                self.assertTrue(function["name"] == expected, "unexpected tool choice")
                try:
                    args = glm_agent._parse_json(function["arguments"])
                except (ValueError, RecursionError):
                    self.fail("Probe tool arguments were not valid JSON")
                self.assertTrue(args == ({} if expected == "probe_lookup" else {"code": PROBE_CODE}),
                                "tool arguments did not match the probe")
                result = {"code": PROBE_CODE} if expected == "probe_lookup" else {"verified": True}
                value = {"tool_name": expected, "status": "success", "data": result, "error": None}
                messages.extend((message, {"role": "tool", "tool_call_id": calls[0]["id"],
                                           "content": json.dumps(value)}))
            message, reason = self.complete_probe(session, config, messages, definitions, json_mode=json_mode)
            self.assertEqual(reason, "stop")
            self.assertFalse(glm_agent._validated_calls(message, reason))
            self.validate_probe_json(case, message)

    def validate_probe_json(self, case, message):
        try:
            glm_agent.AgentReply.model_validate(glm_agent._parse_json(message.get("content")))
        except (TypeError, ValueError, RecursionError):
            print(json.dumps({"live_case": case, "json_valid": False}))
            self.fail("Model final JSON did not pass the CampusGo schema")
        print(json.dumps({"live_case": case, "json_valid": True}))

    def test_0A_basic_response(self):
        with self.observe_requests("A"), requests.Session() as session:
            message, reason = self.complete_probe(session, self.config, [{"role": "user", "content": "回复‘已连接’。"}])
            self.assertEqual(reason, "stop")
            self.assertTrue(bool(message.get("content")))

    def test_0B_single_tool(self):
        self.tool_probe("B", self.config, ["probe_lookup"])

    def test_0C_two_tools_compare_high_and_max(self):
        efforts = ("high", "max") if self.config.json_mode_supported else (self.config.reasoning_effort,)
        for effort in efforts:
            self.tool_probe(f"C-{effort}", replace(self.config, reasoning_effort=effort), ["probe_lookup", "probe_check"])

    def test_0D_json_mode_and_tool_combination(self):
        if not self.config.json_mode_supported:
            self.skipTest("Provider JSON Mode is only enabled for the 5.3 profile")
        with self.observe_requests("D-json"), requests.Session() as session:
            messages = [{"role": "user", "content": '返回 JSON 对象，字段为 status="completed"、message 字符串、missing_fields=[]。'}]
            message, reason = self.complete_probe(session, self.config, messages, json_mode=True)
            self.assertEqual(reason, "stop")
            self.validate_probe_json("D-json", message)
        self.tool_probe("D-json-with-tools", self.config, ["probe_lookup"], json_mode=True)

    def test_A_basic_json(self):
        data, rounds = self.submit("A")
        self.assertEqual(data.status, "completed")
        self.assertEqual(len(rounds), 1)
        self.assertEqual(data.tool_modules, [])

    def test_B_single_location(self):
        data, rounds = self.submit("B")
        self.assertEqual(len(rounds), 2)
        self.assertEqual([(row["tool"], row["status"]) for row in rounds[-1]["results_sent"]],
                         [("search_location", "success")])
        self.assertTrue(any("深圳大学" in c.data.name and "粤海" in c.data.name for c in data.candidates))

    def test_C_location_then_weather(self):
        data, rounds = self.submit("C")
        self.assertGreaterEqual(len(rounds), 3)
        self.assertTrue(rounds[1]["results_sent"])
        self.assertEqual(rounds[1]["results_sent"][0]["tool"], "search_location")
        self.assertIn({"tool": "get_weather", "status": "success", "error": None}, rounds[-1]["results_sent"])
        self.assertEqual(data.status, "completed")
        self.assertIsNotNone(data.weather)
        self.assertEqual(data.weather.data.date, TODAY)

    def test_D_route_and_weather(self):
        selection, _ = self.submit("D", message=PROMPTS["D"] + "请先查找两地候选，等我确认后再规划路线。")
        campus = [c for c in selection.candidates if "深圳大学" in c.data.name and "粤海" in c.data.name]
        station = [c for c in selection.candidates if c.data.name == STATION]
        self.assertIsNone(selection.route)
        self.assertEqual((len(campus), len(station)), (1, 1), "候选不唯一或缺失，需要人工选择后重跑确认回合")
        data, rounds = self.submit("D", confirmed_origin=campus[0].model_dump(mode="json"),
                                   confirmed_destination=station[0].model_dump(mode="json"))
        self.assertIn({"tool": "route_planning", "status": "success", "error": None}, rounds[-1]["results_sent"])
        self.assertIn({"tool": "get_weather", "status": "success", "error": None}, rounds[-1]["results_sent"])
        self.assertEqual(data.status, "completed")
        self.assertIsNotNone(data.route)
        self.assertIsNotNone(data.weather)

    def test_E_p0_route_reference_and_cycling(self):
        init_trip_storage()
        upstream = []
        send = requests.Session.send

        def observe(session, request, **kwargs):
            url = urlsplit(request.url)
            started = monotonic()
            response = send(session, request, **kwargs)
            if url.hostname == "restapi.amap.com":
                data = response.json()
                code = str(data.get("infocode"))
                row = {"path": url.path, "http": response.status_code,
                       "business_code": code if code.isdecimal() else None,
                       "ms": round((monotonic() - started) * 1000)}
                if url.path.endswith("/transit/integrated"):
                    row["upstream_candidates"] = len((data.get("route") or {}).get("transits") or [])
                upstream.append(row)
                print(json.dumps({"live_amap": row}))
                if response.status_code == 429 or code == "10045":
                    self.fail("高德限流，已停止真实验收")
            return response

        with patch.object(requests.Session, "send", new=observe):
            first_message = "请搜索深圳大学粤海校区和深圳北站，等待我确认后再规划公交路线。"
            places, _ = self.submit("D", message=first_message, route_view="leg_routes")
            origin = next(c for c in places.candidates if c.data.name.replace("(", "").replace(")", "") == "深圳大学粤海校区")
            destination = next(c for c in places.candidates if c.data.name == STATION)
            confirmed = {"confirmed_origin": origin.model_dump(mode="json"),
                         "confirmed_destination": destination.model_dump(mode="json")}
            result, rounds = self.submit("D", **confirmed, route_view="leg_routes",
                                         message="请用已确认的地点规划公共交通路线。需要查询实际路线。")
            self.assertTrue(any(item["tool"] == "route_planning" for row in rounds for item in row["results_sent"]))
            self.assertIsNone(result.route)
            group, = result.leg_routes
            self.assertIsNone(group.error)
            self.assertGreaterEqual(len(group.route_options), 2)
            self.assertLessEqual(len(group.route_options), 3)
            chosen = next((item for item in group.route_options
                           if {"bus", "subway"} <= {segment.mode for segment in item.segments}),
                          group.route_options[1])
            self.assertEqual(len({item.route_ref for item in group.route_options}), len(group.route_options))
            before_save = len(upstream)
            auth = {"Authorization": f"Bearer {self.token}"}
            stops = []
            for index, place in enumerate((origin.data, destination.data)):
                stops.append({
                    "name": place.name, "outbound_mode": "transit" if index == 0 else None,
                    "coordinates": place.model_dump(include={"latitude", "longitude", "coordinate_system"}),
                })
            selection = group.model_dump(mode="json", include={
                "leg_id", "route_search_id", "from_confirmation_ref", "to_confirmation_ref",
            })
            selection["selected_route_ref"] = chosen.route_ref
            with TestClient(app) as client:
                draft = client.post("/api/v3/trips", headers={**auth, "Idempotency-Key": str(uuid4())},
                                    json={"title": "真实路线快照验收", "stops": stops, "route_selections": [selection]})
                self.assertEqual(draft.status_code, 201, draft.json().get("error", {}))
                proposal = draft.json()["data"]
                snapshot = proposal["candidate"]["legs"][0]
                self.assertEqual(snapshot["route"], chosen.model_dump(mode="json", exclude={"route_ref"}))
                applied = client.post(f"/api/v3/plan-proposals/{proposal['id']}/confirm",
                                      headers={**auth, "Idempotency-Key": str(uuid4())}, json={
                    "preview_token": proposal["preview_token"], "expected_base_revision_no": None,
                })
                self.assertEqual(applied.status_code, 200)
                saved = client.get(f"/api/v3/trips/{applied.json()['data']['trip_id']}", headers=auth)
                self.assertEqual(saved.status_code, 200)
                self.assertEqual(saved.json()["data"]["legs"][0], snapshot)
            self.assertEqual(len(upstream), before_save)
            print(json.dumps({"live_handoff": {"public_candidates": len(group.route_options),
                "segment_modes": [segment.mode for segment in chosen.segments],
                "distance_m": chosen.distance_m, "duration_s": chosen.duration_s,
                "geometry_points": len(chosen.geometry), "draft_http": 201, "confirm_http": 200,
                "read_http": 200, "amap_requests_after_selection": 0}}))

            cycling, _ = self.submit("D", **confirmed, route_view="leg_routes",
                                     leg_requests=[{"leg_index": 0, "requested_mode": "cycling"}],
                                     message="请查询已确认地点之间的预计骑行耗时。")
            cycling_group, = cycling.leg_routes
            self.assertIsNone(cycling_group.error)
            estimate, = cycling_group.route_options
            self.assertTrue(estimate.estimate_only and estimate.estimate_ref)
            self.assertTrue(any(row["path"].endswith("/direction/bicycling") and row["http"] == 200
                                and row["business_code"] == "10000" for row in upstream))
            before_save = len(upstream)
            stops[0]["outbound_mode"] = "cycling"
            selection = cycling_group.model_dump(mode="json", include={
                "leg_id", "route_search_id", "from_confirmation_ref", "to_confirmation_ref",
            })
            selection["estimate_ref"] = estimate.estimate_ref
            with TestClient(app) as client:
                draft = client.post("/api/v3/trips", headers={**auth, "Idempotency-Key": str(uuid4())},
                                    json={"title": "真实骑行估算验收", "stops": stops, "route_selections": [selection]})
                self.assertEqual(draft.status_code, 201, draft.json().get("error", {}))
                proposal = draft.json()["data"]
                leg = proposal["candidate"]["legs"][0]
                self.assertIsNone(leg["route"])
                self.assertEqual(leg["route_estimate"], estimate.model_dump(mode="json", exclude={"estimate_ref"}))
                applied = client.post(f"/api/v3/plan-proposals/{proposal['id']}/confirm",
                                      headers={**auth, "Idempotency-Key": str(uuid4())}, json={
                    "preview_token": proposal["preview_token"], "expected_base_revision_no": None,
                })
                self.assertEqual(applied.status_code, 200)
                saved = client.get(f"/api/v3/trips/{applied.json()['data']['trip_id']}", headers=auth)
                self.assertEqual(saved.status_code, 200)
                self.assertEqual(saved.json()["data"]["legs"][0], leg)
            self.assertEqual(len(upstream), before_save)
            print(json.dumps({"live_cycling": {"duration_s": estimate.duration_s,
                "distance_m": estimate.distance_m, "estimate_only": estimate.estimate_only,
                "draft_http": 201, "confirm_http": 200, "read_http": 200, "amap_requests_after_selection": 0}}))

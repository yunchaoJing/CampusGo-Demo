"""Read-only PR review harness. Upstream HTTP is intercepted for every test."""
import asyncio
import io
import os
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest.mock import patch

import module3_places_mcp as places
import places_api
import requests
import weather_mcp

CENTER = (22.5333, 113.9345)
POI = {"name": "园区", "address": [], "location": "113.936000,22.535000",
       "distance": "0", "type": "风景名胜;公园广场", "typecode": "110100"}


class PRChecks(unittest.TestCase):
    def setUp(self):
        self.env = self.enterContext(patch.dict(os.environ, {"AMAP_KEY": "mock-only-value"}))
        self.http = self.enterContext(patch.object(places.requests, "get"))
        self.http.return_value.status_code = 200
        self.http.return_value.ok = True
        self.http.return_value.headers = {}
        self.http.return_value.json.return_value = {"status": "1", "pois": [POI]}

    def call(self, **changes):
        return places.search_places(**{
            "latitude": CENTER[0], "longitude": CENTER[1], "keyword": "公园", **changes,
        })

    def test_import_and_mcp_registration(self):
        self.assertIs(places_api.search_places, places.search_places)
        self.assertIsNot(places.mcp, weather_mcp.mcp)
        catalog = asyncio.run(places.mcp.list_tools())
        self.assertEqual([tool.name for tool in catalog], ["search_places"])
        self.assertEqual(set(catalog[0].inputSchema["properties"]),
                         {"latitude", "longitude", "keyword", "radius", "limit", "category"})

    def test_bounds_and_category_mappings(self):
        for category, expected in [("公园", "110100"), ("景点", "110000"),
                                   ("餐饮", "050000"), ("商场", "060100")]:
            with self.subTest(category=category):
                self.assertTrue(self.call(keyword="", category=category)["success"])
                self.assertEqual(self.http.call_args.kwargs["params"]["types"], expected)
        for latitude, longitude, radius, limit in [(-90, -180, 1, 1), (90, 180, 50000, 25)]:
            with self.subTest(radius=radius):
                self.assertTrue(self.call(latitude=latitude, longitude=longitude,
                                          radius=radius, limit=limit)["success"])
                params = self.http.call_args.kwargs["params"]
                self.assertEqual((params["radius"], params["offset"]), (radius, limit))

    def test_invalid_values_stop_before_http(self):
        for bad in [{"latitude": 91}, {"longitude": -181}, {"longitude": float("nan")},
                    {"radius": 0}, {"radius": 50001}, {"limit": 0}, {"limit": 26},
                    {"category": "不存在"}, {"keyword": " ", "category": " "}]:
            with self.subTest(bad=bad):
                self.assertFalse(self.call(**bad)["success"])
        self.http.assert_not_called()

    def test_missing_key_stops_before_http(self):
        self.env.pop("AMAP_KEY", None)
        result = self.call()
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "MISSING_AMAP_KEY")
        self.assertIn("AMAP_KEY", result["message"])
        self.http.assert_not_called()

    def test_success_shape_order_timeout_and_one_request(self):
        result = self.call(keyword="公园&offset=999", category="公园")
        self.http.assert_called_once()
        self.assertEqual(self.http.call_args.args, ("https://restapi.amap.com/v3/place/around",))
        self.assertEqual(self.http.call_args.kwargs["timeout"], 10)
        params = self.http.call_args.kwargs["params"]
        self.assertEqual(params["location"], "113.934500,22.533300")
        self.assertEqual(params["offset"], 10)
        self.assertEqual(params["keywords"], "公园&offset=999")
        self.assertEqual(set(result), {"success", "center", "keyword", "category", "count",
                                       "places", "message"})
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["places"][0], {
            "name": "园区", "address": "", "longitude": 113.936, "latitude": 22.535,
            "type": POI["type"], "typecode": POI["typecode"], "distance_meters": 0,
        })

    def test_empty_invalid_json_and_business_quota(self):
        self.http.return_value.json.return_value = {"status": "1", "pois": []}
        result = self.call()
        self.assertTrue(result["success"])
        self.assertEqual((result["count"], result["places"]), (0, []))
        self.http.return_value.json.return_value = {
            "status": "0", "infocode": "10045", "info": "USER_ABROAD_DAILY_QUERY_OVER_LIMIT",
        }
        result = self.call()
        self.assertFalse(result["success"])
        self.assertIn("10045", result["message"])
        self.assertEqual(result["error_code"], "RATE_LIMITED")
        self.assertEqual(result["infocode"], "10045")
        self.http.return_value.json.side_effect = ValueError("private-upstream-text")
        result = self.call()
        self.assertFalse(result["success"])
        self.assertNotIn("private-upstream-text", result["message"])

    def test_network_and_timeout_do_not_echo_raw_exception(self):
        for error, expected in [(requests.ConnectionError, "网络错误"), (requests.Timeout, "超时")]:
            self.http.side_effect = error("private-upstream-text")
            result = self.call()
            self.assertFalse(result["success"])
            self.assertIn(expected, result["message"])
            self.assertNotIn("private-upstream-text", result["message"])

    def test_malformed_json_shape_should_return_failure(self):
        for payload in [[], {}, {"status": "1"}, {"status": "1", "pois": ["not-object"]},
                        {"status": "1", "pois": "x"}, {"status": "1", "pois": None}]:
            with self.subTest(payload=payload):
                self.http.return_value.json.return_value = payload
                result = self.call()
                self.assertFalse(result["success"])
                self.assertEqual(result["error_code"], "AMAP_INVALID_RESPONSE")

    def test_reported_poi_coordinates_must_be_finite_and_in_range(self):
        self.http.return_value.json.return_value = {
            "status": "1", "pois": [{**POI, "location": invalid}
                                    for invalid in ("NaN,22", "113,Inf", "200,22", "113,-95",
                                                    "", "abc,22", [], None, "113,")] + [POI],
        }
        self.assertEqual(self.call()["count"], 1)

    def test_http_429_should_be_classified_as_rate_limit(self):
        response = requests.Response()
        response.status_code = 429
        response.url = places.AMAP_URL
        response.headers["Retry-After"] = "12"
        self.http.return_value = response
        result = self.call()
        self.assertFalse(result["success"])
        self.assertIn("限流", result["message"])
        self.assertEqual(result["error_code"], "RATE_LIMITED")
        self.assertEqual(result["status_code"], 429)
        self.assertEqual(result["retry_after_seconds"], 12)
        self.http.assert_called_once()

    def test_direct_python_inputs_should_reject_wrong_types(self):
        for invalid in [{"latitude": True}, {"longitude": False}, {"radius": True}, {"limit": True},
                        {"keyword": 123}, {"keyword": None}, {"category": ["公园"]}, {"category": None},
                        {"radius": 1.5}, {"limit": 1.5}]:
            with self.subTest(invalid=invalid):
                result = self.call(**invalid)
                self.assertFalse(result["success"])
                self.assertEqual(result["error_code"], "INVALID_INPUT")
                self.http.assert_not_called()

    def test_cli_displays_a_zero_meter_distance(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertTrue(places_api.show("公园", *CENTER, 1000))
        self.assertIn("| 0m", out.getvalue())

    def test_invalid_pois_do_not_discard_other_valid_places(self):
        record = {**POI, "address": {"unexpected": True}, "type": 12, "distance": "²"}
        payload = {"status": 1, "pois": [False, {}, {"name": "缺坐标"}, record]}
        self.http.return_value.json.return_value = payload
        with self.assertLogs(places.logger, level="DEBUG") as messages:
            result = self.call()
        self.assertTrue(result["success"])
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["places"][0]["address"], "")
        self.assertEqual(result["places"][0]["type"], "")
        self.assertIsNone(result["places"][0]["distance_meters"])
        self.assertIn("Skipped 3", messages.output[0])
        self.assertNotIn("mock-only-value", messages.output[0])

    def test_all_invalid_coordinates_are_not_reported_as_empty(self):
        self.http.return_value.json.return_value = {"status": "1", "pois": [{"name": "缺坐标"}]}
        result = self.call()
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "AMAP_INVALID_RESPONSE")

    def test_http_500_is_an_http_error(self):
        response = requests.Response()
        response.status_code = 500
        self.http.return_value = response
        result = self.call()
        self.assertEqual((result["error_code"], result["status_code"]), ("AMAP_HTTP_ERROR", 500))
        self.http.assert_called_once()

    def test_http_date_retry_after_and_invalid_headers(self):
        fixed = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)
        self.http.return_value.status_code = 429
        with patch.object(places, "datetime") as clock:
            clock.now.return_value = fixed
            for header, expected in [
                (format_datetime(fixed + timedelta(seconds=45), usegmt=True), 45),
                (format_datetime(fixed - timedelta(seconds=5), usegmt=True), 0),
                (" 0 ", 0), ("bad-value", None), ("-1", None), (None, None),
            ]:
                with self.subTest(header=header):
                    self.http.return_value.headers = {} if header is None else {"Retry-After": header}
                    result = self.call()
                    self.assertEqual(result["error_code"], "RATE_LIMITED")
                    self.assertEqual(result.get("retry_after_seconds"), expected)

    def test_business_quota_by_code_retains_header_without_echoing_info(self):
        self.http.return_value.headers = {"Retry-After": "30"}
        self.http.return_value.json.return_value = {
            "status": "0", "infocode": 10003, "info": "private diagnostic mock-only-value",
        }
        result = self.call()
        self.assertEqual(result["error_code"], "RATE_LIMITED")
        self.assertEqual(result["status_code"], 200)
        self.assertEqual(result["infocode"], "10003")
        self.assertEqual(result["retry_after_seconds"], 30)
        self.assertNotIn("mock-only-value", str(result))
        self.http.assert_called_once()

    def test_other_business_failure_does_not_echo_raw_upstream_fields(self):
        self.http.return_value.json.return_value = {
            "status": "0", "infocode": "mock-only-value", "info": "private diagnostic mock-only-value",
        }
        result = self.call()
        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "AMAP_API_ERROR")
        self.assertNotIn("mock-only-value", str(result))


if __name__ == "__main__":
    unittest.main(verbosity=2)

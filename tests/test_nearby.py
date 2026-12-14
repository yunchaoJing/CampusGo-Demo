import os
import unittest
from unittest.mock import patch

import requests
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from web_app.main import app
from web_app.schemas.nearby import NearbyQuery
from web_app.services.registry import nearby


CENTER = {"latitude": 22.532641, "longitude": 113.936577, "coordinate_system": "GCJ-02"}
BODY = {**CENTER, "keyword": "咖啡店", "radius_m": 1000, "limit": 5}
AMP_POI = {"name": "测试地点", "address": [], "type": "风景名胜;公园广场", "typecode": "110100",
           "location": "113.936577,22.532641", "distance": "0"}


class NearbyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.environment = self.enterContext(patch.dict(os.environ, {"AMAP_KEY": "test-only-key"}))
        self.http = self.enterContext(patch("module3_places_mcp.requests.get"))
        self.http.return_value.status_code = 200
        self.http.return_value.ok = True
        self.http.return_value.headers = {}
        self.http.return_value.json.return_value = {"status": "1", "pois": [AMP_POI]}
        self.client = await self.enterAsyncContext(AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver",
        ))

    async def test_flat_request_uses_existing_mcp_and_returns_real_fields(self):
        with patch("web_app.services.nearby_provider.wgs84_to_gcj02") as convert:
            response = await self.client.post("/api/nearby", json=BODY)
        convert.assert_not_called()
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["meta"], {"module": "nearby", "source": "real"})
        self.assertEqual(payload["data"]["places"], [{
            **CENTER, "name": "测试地点", "address": None, "category": "park", "distance_m": 0,
            "type": "风景名胜;公园广场", "typecode": "110100",
        }])
        self.http.assert_called_once()
        params = self.http.call_args.kwargs["params"]
        self.assertEqual((params["location"], params["keywords"], params["radius"], params["offset"]),
                         ("113.936577,22.532641", "咖啡店", 1000, 5))
        self.assertNotIn("types", params)
        self.assertNotIn("test-only-key", response.text)

    async def test_nested_service_call_supports_chinese_category_and_wgs84(self):
        query = NearbyQuery(center={**CENTER, "coordinate_system": "WGS84"}, category="公园")
        with patch("web_app.services.nearby_provider.wgs84_to_gcj02", return_value=(113.94, 22.53)) as convert:
            result = nearby.search_places(query)
        convert.assert_called_once_with(CENTER["longitude"], CENTER["latitude"])
        self.assertEqual(result.data.places[0].coordinate_system, "GCJ-02")
        params = self.http.call_args.kwargs["params"]
        self.assertEqual((params["location"], params["types"], params["radius"]),
                         ("113.940000,22.530000", "110100", 2000))

    async def test_valid_empty_response_is_http_200(self):
        self.http.return_value.json.return_value = {"status": "1", "pois": []}
        response = await self.client.post("/api/nearby", json=BODY)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["places"], [])

    async def test_missing_distance_and_category_are_not_invented(self):
        self.http.return_value.json.return_value = {
            "status": "1", "pois": [{**AMP_POI, "distance": [], "typecode": "060200"}],
        }
        response = await self.client.post("/api/nearby", json=BODY)
        place = response.json()["data"]["places"][0]
        self.assertIsNone(place["distance_m"])
        self.assertIsNone(place["category"])

    async def test_invalid_inputs_never_call_upstream(self):
        with self.assertRaises(ValidationError):
            NearbyQuery(center=CENTER)
        for change in [{"latitude": 91}, {"longitude": True}, {"longitude": "NaN"}, {"limit": 26},
                       {"limit": True}, {"radius_m": 5001}, {"category": "coffee"},
                       {"category": "未知分类"}, {"keyword": " "}]:
            with self.subTest(change=change):
                response = await self.client.post("/api/nearby", json={**BODY, **change})
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["error"]["code"], "INVALID_INPUT")
        self.http.assert_not_called()

    async def test_configuration_controls_capability_and_requests(self):
        self.assertEqual((await self.client.get("/api/capabilities")).json()["nearby"], "ready")
        self.environment["AMAP_KEY"] = ""
        self.assertEqual((await self.client.get("/api/capabilities")).json()["nearby"], "unavailable")
        response = await self.client.post("/api/nearby", json=BODY)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "MISSING_AMAP_KEY")
        self.http.assert_not_called()

    async def test_http_rate_limit_preserves_wait(self):
        self.http.return_value.status_code = 429
        self.http.return_value.headers = {"Retry-After": "17"}
        response = await self.client.post("/api/nearby", json=BODY)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["error"]["code"], "RATE_LIMITED")
        self.assertEqual(response.json()["error"]["details"], {"retry_after_seconds": 17})
        self.http.assert_called_once()

    async def test_business_quota_and_timeout_have_sanitized_errors(self):
        self.http.return_value.json.return_value = {
            "status": "0", "infocode": "10045", "info": "UPSTREAM_LIMIT_test-only-key",
        }
        quota = await self.client.post("/api/nearby", json=BODY)
        self.assertEqual(quota.status_code, 429)
        self.assertEqual(quota.json()["error"]["details"]["infocode"], "10045")
        self.assertNotIn("test-only-key", quota.text)
        self.http.side_effect = requests.Timeout("test-only-key")
        timed_out = await self.client.post("/api/nearby", json=BODY)
        self.assertEqual(timed_out.status_code, 504)
        self.assertEqual(timed_out.json()["error"]["code"], "AMAP_TIMEOUT")
        self.assertNotIn("test-only-key", timed_out.text)

"""CampusGo 模块三：周边地点搜索 MCP Server

工具：search_places(latitude, longitude, keyword, radius, limit, category)
数据源：高德地图 POI 周边搜索 v3  (/v3/place/around)
约束：Python + FastMCP(mcp<2) + mcp.run(transport="stdio")；AMAP_KEY 只从环境变量读取

运行：
    pip install -r requirements.txt
    set AMAP_KEY=你的高德Web服务Key          (PowerShell: $env:AMAP_KEY="...")
    python module3_places_mcp.py             # 作为 MCP Server 启动（stdio）
"""

from __future__ import annotations

import logging
import math
import os
import sys
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

try:
    import requests
    from mcp.server.fastmcp import FastMCP
except ModuleNotFoundError as exc:
    print(f'缺少依赖 {exc.name}，请先执行：pip install -r requirements.txt', file=sys.stderr)
    raise SystemExit(1)
#      API地址   （周边地点搜索）
AMAP_URL = "https://restapi.amap.com/v3/place/around"
TIMEOUT = 10
# 高德 Web 服务公布的访问频率、日调用量和余额限制。
RATE_LIMIT_CODES = {
    "10003", "10004", "10010", "10014", "10015", "10019", "10020", "10021",
    "10029", "10044", "10045", "40000", "40003",
}
logger = logging.getLogger(__name__)

# 关键词 -> 高德 POI 分类码（务必对照高德《POI 分类编码表》核对后再交付）
CATEGORY_TYPES = {
    "公园": "110100",   # 风景名胜 > 公园广场
    "景点": "110000",   # 风景名胜
    "餐饮": "050000",   # 餐饮服务
    "商场": "060100",   # 购物服务 > 商场
}

RADIUS_MAX = 50000   # 高德 radius 上限 50000 米
LIMIT_MAX = 25       # 高德 offset 单页上限 25

mcp = FastMCP("campusgo-places")


def _fail(message: str, error_code: str, **extra) -> dict:
    """统一失败返回结构。"""
    return {"success": False, "message": message, "error_code": error_code,
            "count": 0, "places": [], **extra}


def _clean(value) -> str:
    """高德缺失文本字段可能以空数组表示。"""
    return value if isinstance(value, str) else ""


def _retry_after_seconds(header: str | None) -> int | None:
    if not header:
        return None
    value = header.strip()
    try:
        if value.isascii() and value.isdecimal():
            return int(value)
        deadline = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if deadline.tzinfo is None:
        return None
    return max(0, math.ceil((deadline - datetime.now(timezone.utc)).total_seconds()))


def _rate_limited(message: str, response: requests.Response, **details) -> dict:
    wait = _retry_after_seconds(response.headers.get("Retry-After"))
    if wait is not None:
        details["retry_after_seconds"] = wait
    return _fail(message, "RATE_LIMITED", status_code=response.status_code, **details)


def _coordinates(value: object) -> tuple[float, float] | None:
    if not isinstance(value, str) or "," not in value:
        return None
    lng_text, lat_text = value.split(",", 1)
    try:
        longitude, latitude = float(lng_text), float(lat_text)
    except ValueError:
        return None
    if (math.isfinite(longitude) and math.isfinite(latitude)
            and -180 <= longitude <= 180 and -90 <= latitude <= 90):
        return longitude, latitude
    return None


def _number_in_range(value: object, lower: int, upper: int) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and lower <= value <= upper


def _distance_meters(value: object) -> int | None:
    if type(value) is int:
        return value if value >= 0 else None
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _fetch(latitude: float, longitude: float, keywords: str, types: str,
           radius: int, limit: int) -> tuple[list[dict], dict | None]:
    """调用高德周边搜索，返回地点列表和可选的结构化错误。"""
    key = os.environ.get("AMAP_KEY", "").strip()
    if not key:
        return [], _fail("未配置环境变量 AMAP_KEY", "MISSING_AMAP_KEY")
    params = {
        "key": key,
        "location": f"{longitude:.6f},{latitude:.6f}",  # 高德坐标为 经度,纬度
        "radius": radius,
        "offset": limit,
        "page": 1,
        "extensions": "all",
        "sortrule": "distance",
    }
    if keywords:
        params["keywords"] = keywords
    if types:
        params["types"] = types

    try:
        resp = requests.get(AMAP_URL, params=params, timeout=TIMEOUT)
    except requests.exceptions.Timeout:
        return [], _fail("高德 API 请求超时", "AMAP_TIMEOUT")
    except requests.exceptions.RequestException:
        return [], _fail("高德 API 网络错误", "AMAP_NETWORK_ERROR")

    if resp.status_code == 429:
        return [], _rate_limited("高德 API 限流，请稍后重试", resp)
    if not resp.ok:
        return [], _fail("高德 API HTTP 请求失败", "AMAP_HTTP_ERROR", status_code=resp.status_code)

    try:
        data = resp.json()
    except ValueError:
        return [], _fail("高德 API 返回内容无法解析为 JSON", "AMAP_INVALID_JSON")

    if not isinstance(data, dict) or str(data.get("status")) not in ("0", "1"):
        return [], _fail("高德 API 响应结构异常", "AMAP_INVALID_RESPONSE")
    if str(data["status"]) == "0":
        raw_code = data.get("infocode")
        infocode = str(raw_code) if type(raw_code) in (str, int) else ""
        details = {"infocode": infocode} if (
            len(infocode) == 5 and infocode.isascii() and infocode.isdecimal()
        ) else {}
        info = _clean(data.get("info")).upper()
        suffix = f"（{infocode}）" if details else ""
        if infocode in RATE_LIMIT_CODES or any(w in info for w in ("LIMIT", "FREQUENT", "EXCEEDED")):
            return [], _rate_limited(f"高德 API 限流或额度超限{suffix}，请检查调用额度", resp, **details)
        return [], _fail(f"高德 API 业务错误{suffix}", "AMAP_API_ERROR", **details)

    pois = data.get("pois")
    if not isinstance(pois, list):
        return [], _fail("高德 API 的 pois 字段不是列表", "AMAP_INVALID_RESPONSE")
    places: list[dict] = []
    for poi in pois:
        if not isinstance(poi, dict):
            continue
        name = _clean(poi.get("name")).strip()
        coords = _coordinates(poi.get("location"))
        if not name or coords is None:
            continue
        poi_lng, poi_lat = coords
        item = {
            "name": name,
            "address": _clean(poi.get("address")),
            "latitude": poi_lat,
            "longitude": poi_lng,
            "type": _clean(poi.get("type")),
            "typecode": _clean(poi.get("typecode")),
            "distance_meters": _distance_meters(poi.get("distance")),
        }
        places.append(item)
    if len(places) != len(pois):
        logger.debug("Skipped %d malformed Amap POIs out of %d", len(pois) - len(places), len(pois))
    if pois and not places:
        return [], _fail("高德返回的地点均缺少有效名称或坐标", "AMAP_INVALID_RESPONSE")
    return places, None


@mcp.tool()
def search_places(
    latitude: float,
    longitude: float,
    keyword: str = "",
    radius: int = 3000,
    limit: int = 10,
    category: str = "",
) -> dict:
    """按中心坐标搜索周边地点（公园 / 餐饮 / 景点 / 商场）。

    Args:
        latitude: GCJ-02 中心点纬度，-90 ~ 90
        longitude: GCJ-02 中心点经度，-180 ~ 180
        keyword: 搜索关键词，如 "公园" / "咖啡" / "深圳湾"
        radius: 搜索半径（米），1 ~ 50000，默认 3000
        limit: 返回数量上限，1 ~ 25，默认 10
        category: 可选分类，取值 公园 / 景点 / 餐饮 / 商场；与 keyword 二选一或叠加

    Returns:
        success、center、keyword、category、count、places[]、message
        places 每项：name、address、latitude、longitude、type、typecode、distance_meters
        地点坐标沿用 GCJ-02。失败时含 error_code，限流时可能含 retry_after_seconds。
    """
    # ---- 参数校验 ----
    if not _number_in_range(latitude, -90, 90):
        return _fail("latitude 必须是 -90 ~ 90 之间的数值", "INVALID_INPUT")
    if not _number_in_range(longitude, -180, 180):
        return _fail("longitude 必须是 -180 ~ 180 之间的数值", "INVALID_INPUT")
    if not isinstance(radius, int) or not _number_in_range(radius, 1, RADIUS_MAX):
        return _fail(f"radius 必须是 1 ~ {RADIUS_MAX} 之间的整数（单位：米）", "INVALID_INPUT")
    if not isinstance(limit, int) or not _number_in_range(limit, 1, LIMIT_MAX):
        return _fail(f"limit 必须是 1 ~ {LIMIT_MAX} 之间的整数", "INVALID_INPUT")
    if not isinstance(keyword, str):
        return _fail("keyword 必须是字符串", "INVALID_INPUT")
    if not isinstance(category, str):
        return _fail("category 必须是字符串", "INVALID_INPUT")
    keyword = keyword.strip()
    category = category.strip()
    if category and category not in CATEGORY_TYPES:
        return _fail(f"category 不支持，可选 {list(CATEGORY_TYPES)}", "INVALID_INPUT")
    if not keyword and not category:
        return _fail("keyword 与 category 至少提供一个", "INVALID_INPUT")

    poi_types = CATEGORY_TYPES.get(category, "")

    # ---- 调用 ----
    places, error = _fetch(latitude, longitude, keyword, poi_types, radius, limit)
    if error is not None:
        return {**error, "center": {"latitude": latitude, "longitude": longitude}}

    if not places:
        # 无结果是正常业务结果，不能补数据
        return {
            "success": True,
            "center": {"latitude": latitude, "longitude": longitude},
            "keyword": keyword or category,
            "category": category,
            "count": 0,
            "places": [],
            "message": f"半径 {radius} 米内未找到匹配地点，可扩大半径或更换关键词",
        }

    return {
        "success": True,
        "center": {"latitude": latitude, "longitude": longitude},
        "keyword": keyword or category,
        "category": category,
        "count": len(places),
        "places": places,
        "message": "",
    }


if __name__ == "__main__":
    mcp.run(transport="stdio")

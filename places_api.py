r"""
  模块三 周边搜索：脚本版测试

用法（先设置 $env:AMAP_KEY="你的Key"）：
    python places_api.py                          # 默认深大粤海，搜 公园/餐饮/景点
    python places_api.py 公园                      # 指定关键词
    python places_api.py 餐饮 22.6,114.05 2000     # 关键词 + 中心点(纬度,经度) + 半径
"""

import os
import sys

from module3_places_mcp import search_places

CENTER = (22.5333, 113.9345)   # 默认中心深圳大学粤海校区


def show(keyword: str, lat: float, lng: float, radius: int) -> bool:

    """输出格式控制函数，默认为输出条数limit=10，搜索半径radius=3000"""
    r = search_places(lat, lng, keyword, radius)          # 与 MCP 工具同一个函数
    if not r["success"]:
        print(f"【{keyword}】失败：{r['message']}")
        return False
    print(f"【{keyword}】{r['count']} 条")
    for p in r["places"]:
        distance = p["distance_meters"]
        distance_text = f"{distance}m" if distance is not None else "-"
        print(f"  {p['name']} | {p['address'] or '无地址'} | "
              f"{p['latitude']:.6f},{p['longitude']:.6f} | {p['type']} | {distance_text}")
    if not r["places"]:
        print(f"  {r['message']}")
    return r["count"] > 0


def main() -> int:
    if not os.environ.get("AMAP_KEY", "").strip():
        print('[提示] 未设置 AMAP_KEY，结果只会是「未配置环境变量 AMAP_KEY」；'
              '先执行 $env:AMAP_KEY="你的Key"')

    args = sys.argv[1:]
    lat, lng, radius = *CENTER, 3000
    try:
        if len(args) > 1:
            lat, lng = map(float, args[1].split(","))
        if len(args) > 2:
            radius = int(args[2])
    except ValueError:
        print("参数格式：   关键词 [纬度,经度 [半径]]    ），例如 餐饮 22.6,114.05 2000")
        return 2

    keywords = args[:1] or ["公园", "餐饮", "景点"]
    hits = sum(show(kw, lat, lng, radius) for kw in keywords)

    print(f"\n{hits}/{len(keywords)} 个查询有结果")
    return 0 if hits else 1


if __name__ == "__main__":
    raise SystemExit(main())

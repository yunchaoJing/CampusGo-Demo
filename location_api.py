import requests
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import os

# 从环境变量读取高德 Key
AMAP_KEY = os.getenv("AMAP_KEY")

# 中国时区
TIMEZONE = ZoneInfo("Asia/Shanghai")


def get_location(location):
    """根据地点名称搜索地点"""

    url = "https://restapi.amap.com/v3/place/text"

    params = {
        "key": AMAP_KEY,
        "keywords": location,
        "city": "深圳",
        "extensions": "base"
    }

    response = requests.get(url, params=params, timeout=15)
    response.raise_for_status()

    data = response.json()

    if data["status"] != "1":
        print("地点搜索失败：", data["info"])
        return None

    pois = data["pois"]

    if not pois:
        print("没有找到这个地点")
        return None

    return pois


def get_weather(latitude, longitude, date, start_time, end_time):
    """查询指定日期、指定时间段的逐小时天气"""

    url = "https://api.open-meteo.com/v1/forecast"

    start_hour = f"{date}T{start_time}"
    end_hour = f"{date}T{end_time}"

    params = {
        "latitude": latitude,
        "longitude": longitude,

        "hourly": (
            "temperature_2m,"
            "relative_humidity_2m,"
            "precipitation,"
            "precipitation_probability,"
            "wind_speed_10m"
        ),

        "start_hour": start_hour,
        "end_hour": end_hour,

        "timezone": "Asia/Shanghai"
    }

    response = requests.get(url, params=params, timeout=15)
    response.raise_for_status()

    return response.json()


if __name__ == "__main__":

    # 1. 用户输入
    location = input("请输入地点：")

    print("日期输入方式:1. 明天  2. 指定日期")
    choice = input("请选择：")

    if choice == "1":
        date = (datetime.now(TIMEZONE) + timedelta(days=1)).strftime("%Y-%m-%d")
    else:
        date = input("请输入日期（YYYY-MM-DD）：")

    start_time = input("请输入开始时间（HH:MM）：")
    end_time = input("请输入结束时间（HH:MM）：")

    # 2. 地点搜索
    results = get_location(location)

    if results:

        # 暂时使用搜索结果中的第一个地点
        place = results[0]

        print("\n地点名称：", place["name"])
        print("详细地址：", place["address"])

        # 3. 提取经纬度
        longitude, latitude = place["location"].split(",")

        # 4. 查询天气
        weather = get_weather(
            float(latitude),
            float(longitude),
            date,
            start_time,
            end_time
        )

        # 5. 提取逐小时天气
        hourly = weather["hourly"]

        print("\n========== 天气预报 ==========")
        print("地点：", place["name"])
        print("日期：", date)
        print("时间：", start_time, "-", end_time)

        for i in range(len(hourly["time"])):

            print("\n时间：", hourly["time"][i])
            print("气温：", hourly["temperature_2m"][i], "°C")
            print("湿度：", hourly["relative_humidity_2m"][i], "%")
            print("降水量：", hourly["precipitation"][i], "mm")
            print("降水概率：", hourly["precipitation_probability"][i], "%")
            print("风速：", hourly["wind_speed_10m"][i], "km/h")

        print("\n========== 查询结束 ==========")
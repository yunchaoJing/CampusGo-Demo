import requests


def get_weather(latitude, longitude,forecast_days=1):
    """
    根据经纬度查询当前位置的当前天气。
    """

    # 1. API 地址
    url = "https://api.open-meteo.com/v1/forecast"

    # 2. 请求参数
    params = {
        "latitude": latitude,
        "longitude": longitude,
        "current": "temperature_2m,relative_humidity_2m,precipitation,wind_speed_10m",
        "timezone": "Asia/Shanghai"
    }

    # 3. 发送 GET 请求
    response = requests.get(url, params=params, timeout=15)

    # 4. 检查请求是否成功
    response.raise_for_status()

    # 5. 将 JSON 转换为 Python 字典
    data = response.json()

    # 6. 返回天气数据
    return data


if __name__ == "__main__":

    # 北京附近的测试坐标
    weather = get_weather(39.89455, 116.35983)

    # 提取当前天气
    current = weather["current"]

    print("天气查询成功！")
    print("查询时间：", current["time"])
    print("当前气温：", current["temperature_2m"], "°C")
    print("相对湿度：", current["relative_humidity_2m"], "%")
    print("降水量：", current["precipitation"], "mm")
    print("风速：", current["wind_speed_10m"], "km/h")

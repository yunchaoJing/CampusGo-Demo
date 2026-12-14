import weather_mcp

from ..schemas.weather import WeatherQuery, WeatherRequest, WeatherResult
from .base import Service, unwrap_mcp


class WeatherService(Service[WeatherQuery, WeatherResult]):
    module = "weather"
    result_model = WeatherResult

    def __init__(self):
        super().__init__(lambda request: unwrap_mcp(self.legacy(request)))

    def get_weather(self, request: WeatherQuery):
        return self.run(request)

    def legacy(self, request: WeatherRequest | WeatherQuery) -> dict:
        return weather_mcp.get_weather(**request.model_dump(mode="json"))

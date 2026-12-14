from fastapi import APIRouter

from ..schemas.common import Success
from ..schemas.weather import WeatherQuery, WeatherRequest, WeatherResult
from ..services import registry
from .contract import ERROR_RESPONSES, module_router

router = module_router("weather")
legacy_router = APIRouter()


@router.post("/api/weather/forecast", response_model=Success[WeatherResult], responses=ERROR_RESPONSES)
def forecast(body: WeatherQuery):
    return registry.weather.get_weather(body)


@legacy_router.post("/api/weather")
def legacy_weather(body: WeatherRequest):
    return registry.weather.legacy(body)

router.include_router(legacy_router)

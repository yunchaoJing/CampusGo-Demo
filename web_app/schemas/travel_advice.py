from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field


AdviceCategory = Literal["weather", "schedule", "transport", "activity", "risk"]
AdviceLevel = Literal["normal", "reminder", "warning"]


class AdviceItem(BaseModel):
    category: AdviceCategory
    title: str
    content: str
    level: AdviceLevel
    evidence: list[str]


class TravelAdvice(BaseModel):
    plan_revision: int = Field(ge=1)
    generated_at: AwareDatetime
    overall: str
    items: list[AdviceItem] = Field(min_length=5, max_length=5)
    weather_stops: int = Field(ge=0)

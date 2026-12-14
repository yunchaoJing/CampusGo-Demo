from datetime import date
from typing import Annotated, Generic, Literal, Self, TypeVar
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_serializer, model_validator

from .agent import AgentMessage, AgentResult, LegRoutes
from .common import Coordinates, Evidence, NonBlank, ToolError
from .location import LocationCandidate
from .route import CandidateMode, RouteEstimate, RouteOption
from .travel_advice import TravelAdvice
from .trips import PlanProposal, PlanRevision, RouteSelection, TripAlert, TripFields, TripLeg, TripPlan, TripResponseMeta, TripStop

Role = Literal["origin", "destination", "waypoint", "return"]
Activity = Literal["hiking", "dining", "rest", "sightseeing", "shopping", "other"]
ActivitySource = Literal["user_explicit", "user_implied", "agent_suggestion"]
TimeSource = Literal["user_specified", "backend_calculated", "unknown"]
PlaceRef = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{32}$")]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlanContext(StrictModel):
    plan_id: UUID
    revision: int = Field(ge=1, strict=True)


class StopConstraints(StrictModel):
    earliest_arrival_at: AwareDatetime | None = None
    latest_arrival_at: AwareDatetime | None = None
    earliest_departure_at: AwareDatetime | None = None
    latest_departure_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def check_intervals(self) -> Self:
        for earliest, latest in ((self.earliest_arrival_at, self.latest_arrival_at),
                                 (self.earliest_departure_at, self.latest_departure_at)):
            if earliest and latest and earliest > latest:
                raise ValueError("时间约束的最早时间不能迟于最晚时间")
        return self


class StopChanges(StrictModel):
    role: Role | None = None
    activity_type: Activity | None = None
    place_query: NonBlank | None = Field(default=None, max_length=100)
    stay_duration_s: int | None = Field(default=None, ge=0, le=604800, strict=True)
    arrival_at: AwareDatetime | None = None
    departure_at: AwareDatetime | None = None
    time_constraints: StopConstraints = Field(default_factory=StopConstraints)
    notes: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def check_changes(self) -> Self:
        if not self.model_fields_set or ("role" in self.model_fields_set and self.role is None):
            raise ValueError("请提供有效的停靠点修改")
        return self


class NewStop(StopChanges):
    role: Role
    activity_type: Activity | None


class AddStop(StrictModel):
    op: Literal["add_stop"]
    after_stop_id: UUID | None
    stop: NewStop


class MoveStop(StrictModel):
    op: Literal["move_stop"]
    stop_id: UUID
    after_stop_id: UUID | None


class RemoveStop(StrictModel):
    op: Literal["remove_stop"]
    stop_id: UUID


class UpdateStop(StrictModel):
    op: Literal["update_stop"]
    stop_id: UUID
    changes: StopChanges


class ConfirmPlace(StrictModel):
    op: Literal["confirm_place"]
    stop_id: UUID
    confirmation_ref: PlaceRef | None = None
    reuse_confirmed_stop_id: UUID | None = None

    @model_validator(mode="after")
    def check_choice(self) -> Self:
        if (self.confirmation_ref is None) == (self.reuse_confirmed_stop_id is None):
            raise ValueError("请选择一个地点引用或复用已确认的站点")
        return self


class SetLegMode(StrictModel):
    op: Literal["set_leg_mode"]
    leg_id: UUID
    requested_mode: CandidateMode


class SelectRoute(StrictModel):
    op: Literal["select_route"]
    selection: RouteSelection


class TripChanges(StrictModel):
    title: NonBlank | None = Field(default=None, max_length=100)
    travel_date: date | None = None
    start_at: AwareDatetime | None = None
    end_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def check_changes(self) -> Self:
        if not self.model_fields_set or ("title" in self.model_fields_set and self.title is None):
            raise ValueError("请提供有效的行程修改")
        return self


class UpdateTrip(StrictModel):
    op: Literal["update_trip"]
    changes: TripChanges


PlanOperation = Annotated[
    AddStop | MoveStop | RemoveStop | UpdateStop | ConfirmPlace | SetLegMode | SelectRoute | UpdateTrip,
    Field(discriminator="op"),
]


class StructuredConversation(StrictModel):
    plan_view: Literal["structured_trip"]
    message: NonBlank = Field(max_length=2000)
    history: list[AgentMessage] = Field(default_factory=list, max_length=20)
    plan_context: PlanContext | None = None


class StructuredOperations(StrictModel):
    plan_view: Literal["structured_trip"]
    plan_context: PlanContext
    plan_operations: list[PlanOperation] = Field(min_length=1, max_length=20)


class StructuredDraft(StrictModel):
    plan_context: PlanContext


class StopFacts(StrictModel):
    role: Role
    activity_type: Activity | None = None
    activity_source: ActivitySource | None = None
    duration_source: Literal["user_specified", "derived_from_user_times", "agent_estimate", "unknown"] = "unknown"
    arrival_source: TimeSource = "unknown"
    departure_source: TimeSource = "unknown"
    time_constraints: StopConstraints = Field(default_factory=StopConstraints)


class PlanPlace(StrictModel):
    name: str
    coordinates: Coordinates
    address: str | None = None
    source_poi_id: str | None = None


class PlanningStop(StopFacts):
    stop_id: UUID
    sequence: int = Field(ge=1, le=20)
    place_status: Literal["unresolved", "needs_confirmation", "confirmed"]
    place_query: str | None = None
    place: PlanPlace | None = None
    confirmation_ref: PlaceRef | None = None
    stay_duration_s: int | None = Field(default=None, ge=0, le=604800)
    arrival_at: AwareDatetime | None = None
    departure_at: AwareDatetime | None = None
    notes: str | None = None


class PlanningLeg(StrictModel):
    leg_id: UUID
    from_stop_id: UUID
    to_stop_id: UUID
    status: Literal["blocked_by_place", "awaiting_route", "available", "unavailable"]
    requested_mode: CandidateMode | None = None
    transport_mode: CandidateMode | None = None
    duration_s: int | None = Field(default=None, ge=0)
    duration_source: Literal["route_option", "route_estimate", "unknown"] = "unknown"
    selection: RouteSelection | None = None
    selection_basis: Literal["recommended", "user_selected"] | None = None

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        if self.selection is None:
            data.pop("selection", None)
            data.pop("selection_basis", None)
        return data


class StructuredLegRoutes(LegRoutes):
    from_stop_id: UUID
    to_stop_id: UUID


class StopCandidates(StrictModel):
    stop_id: UUID
    candidates: list[Evidence[LocationCandidate]]


class TripPlanView(StrictModel):
    travel_advice: TravelAdvice | None = None
    plan_context: PlanContext
    title: str
    timezone: Literal["Asia/Shanghai"] = "Asia/Shanghai"
    travel_date: date | None = None
    time_window: dict[Literal["start_at", "end_at"], AwareDatetime] = Field(default_factory=dict)
    stops: list[PlanningStop] = Field(max_length=20)
    legs: list[PlanningLeg] = Field(max_length=19)
    stop_candidates: list[StopCandidates] = Field(max_length=20)
    timeline_status: Literal["partial", "estimated", "conflict"]
    issues: list[ToolError]


class OperationResult(StrictModel):
    op_index: int = Field(ge=0, le=19)
    op: Literal["add_stop", "move_stop", "remove_stop", "update_stop", "confirm_place",
                "set_leg_mode", "select_route", "update_trip"]
    changed: bool
    stop_id: UUID | None = None
    sequence: int | None = None
    role: Role | None = None

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        for field in ("stop_id", "sequence", "role"):
            if getattr(self, field) is None:
                data.pop(field, None)
        return data


class StructuredAgentResult(AgentResult):
    route: None = None
    leg_routes: list[StructuredLegRoutes]
    trip_plan: TripPlanView
    operation_results: list[OperationResult]


class StoredStop(StopFacts, PlanPlace):
    stop_id: UUID
    sequence: int
    stay_duration_s: int | None
    arrival_at: AwareDatetime | None
    departure_at: AwareDatetime | None
    notes: str | None


class StoredLeg(StrictModel):
    leg_id: UUID
    from_stop_id: UUID
    to_stop_id: UUID
    route_status: Literal["available"]
    requested_mode: CandidateMode
    transport_mode: CandidateMode
    distance_m: float | None
    duration_s: int
    route: RouteOption | None
    route_estimate: RouteEstimate | None = None


class StructuredSnapshot(TripFields):
    travel_advice: TravelAdvice | None = None
    stops: list[StoredStop]
    legs: list[StoredLeg]
    alerts: list[TripAlert]


class LegacyLegView(TripLeg):
    distance_m: float | None
    duration_s: int | None


class LegacySnapshot(TripFields):
    stops: list[TripStop]
    legs: list[LegacyLegView]
    alerts: list[TripAlert]


class ProposalReply(PlanProposal):
    preview_token: str | None
    candidate: StructuredSnapshot | LegacySnapshot
    diff: list[dict]
    review: dict


class StructuredHistory(TripPlan, StructuredSnapshot):
    revision: PlanRevision


class LegacyHistory(TripPlan, LegacySnapshot):
    revision: PlanRevision


class ConfirmedTrip(StrictModel):
    trip_id: UUID
    revision_no: int
    proposal_id: UUID


Reply = TypeVar("Reply", bound=BaseModel)


class TripSuccess(StrictModel, Generic[Reply]):
    success: Literal[True]
    data: Reply
    error: None
    meta: TripResponseMeta

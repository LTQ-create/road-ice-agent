from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Observation(InputModel):
    road_id: str
    observed_at: datetime
    received_at: datetime | None = None
    surface_temperature_c: Annotated[float, Field(strict=True)] | None = None
    surface_wet: StrictBool | None = None
    source_kind: Literal["fixed", "mobile", "manual"]
    source_label: str = Field(min_length=1, max_length=120)
    simulated: Literal[True] = True

    @field_validator("observed_at", "received_at")
    @classmethod
    def aware_time(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.utcoffset() is None:
            raise ValueError("时间戳必须包含时区")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def has_measurement(self):
        if self.surface_temperature_c is None and self.surface_wet is None:
            raise ValueError("至少提供一项路面观测；轨迹经过不等于有效观测")
        if self.received_at is not None and self.received_at < self.observed_at:
            raise ValueError("接收时间不能早于采集时间")
        return self


class Weather(InputModel):
    air_temperature_c: float
    precipitation_mm_h: float = Field(ge=0)
    simulated: Literal[True] = True


class SurfaceForecast(InputModel):
    road_id: str
    issued_at: datetime
    target_at: datetime
    surface_temperature_c: Annotated[float, Field(strict=True)]
    model_id: str = Field(min_length=1, max_length=120)
    simulated: Literal[True] = True

    @field_validator("issued_at", "target_at")
    @classmethod
    def aware_time(cls, value: datetime) -> datetime:
        return Observation.aware_time(value)

    @model_validator(mode="after")
    def has_thirty_minute_horizon(self):
        if self.target_at - self.issued_at != timedelta(minutes=30):
            raise ValueError("路温预测的目标时刻应为发报时刻后 30 分钟")
        return self


class InspectionReceipt(InputModel):
    finding: Literal["ice_present", "no_ice_found", "inconclusive"]
    notes: str = Field(default="", max_length=300)

    @field_validator("notes")
    @classmethod
    def trim_notes(cls, value: str) -> str:
        return value.strip()


class ControlInspection(InputModel):
    road_id: str
    evaluation_id: str


class EvaluateRequest(InputModel):
    as_of: datetime
    observations: list[Observation] = Field(default_factory=list, max_length=100)
    surface_forecasts: list[SurfaceForecast] = Field(default_factory=list, max_length=100)
    weather: Weather | None = None
    step_index: int | None = Field(default=None, ge=0)
    mobile_position_index: int | None = Field(default=None, ge=0)

    @field_validator("as_of")
    @classmethod
    def aware_time(cls, value: datetime) -> datetime:
        return Observation.aware_time(value)

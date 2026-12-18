"""Typed, local-only P2 exchange formats. No credentials or broker transport."""

from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, PositiveFloat, model_validator


class OrderDraft(BaseModel):
    code: str = Field(pattern=r"^(sh\d{6}|sz\d{6}|hk\d{5}|us[A-Z]{1,6})$")
    side: Literal["buy", "sell"]
    shares: int = Field(gt=0, strict=True)
    limit: PositiveFloat
    plan_id: int
    manual_only: Literal[True] = True


class AsOfSample(BaseModel):
    code: str
    available_at: AwareDatetime
    observed_at: AwareDatetime
    adjusted_close: PositiveFloat
    suspended: bool
    listed: bool
    upper: PositiveFloat | None
    lower: PositiveFloat | None

    @model_validator(mode="after")
    def check(self):
        if self.observed_at > self.available_at:
            raise ValueError("行情不能在观察前可用")
        return self

    def eligible(self, when: datetime):
        return self.available_at <= when and self.listed and not self.suspended


class Narrative(BaseModel):
    template: str = Field(pattern=r"^[^0-9{}]+$")
    field: Literal["line", "growth", "star", "amount"]

    def render(self, plan):
        return self.template + " " + str(plan[self.field])

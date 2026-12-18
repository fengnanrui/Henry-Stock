"""Pydantic v1 pure-Python wheel for the Android runtime."""

import json
from typing import ClassVar

import pydantic


class BaseModel(pydantic.BaseModel):
    model_config: ClassVar[dict] = {}

    class Config:
        allow_inf_nan = False
        extra = "forbid"

    def __init__(self, **values):
        super().__init__(**values)
        if hasattr(self, "ordered"):
            self.ordered()

    def model_dump(self, mode="python"):
        return json.loads(self.json()) if mode == "json" else self.dict()

    @classmethod
    def model_validate(cls, values):
        return cls.parse_obj(values)


def model_validator(*, mode):
    if mode != "after":
        raise ValueError(mode)

    def register(func):
        if func.__name__ != "ordered":
            raise ValueError("unsupported validation")
        return func

    return register

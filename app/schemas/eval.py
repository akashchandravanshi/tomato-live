"""Strict actor seeding contracts for the optional evaluation hook."""

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat


class EvalNearCoordinates(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    lat: FiniteFloat = Field(ge=-90, le=90)
    lng: FiniteFloat = Field(ge=-180, le=180)


class EvalActorsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    riders: int = Field(ge=0, le=500)
    restaurants: int = Field(ge=0, le=500)
    customers: int = Field(ge=0, le=500)
    near: EvalNearCoordinates
    rider_capacity: int = Field(gt=0)


class EvalRiderActor(BaseModel):
    id: int
    token: str
    capacity: int


class EvalActor(BaseModel):
    id: int
    token: str


class EvalActorsResponse(BaseModel):
    riders: list[EvalRiderActor]
    restaurants: list[EvalActor]
    customers: list[EvalActor]

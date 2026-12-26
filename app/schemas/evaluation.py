"""Exact evaluation hook schemas for POST /api/eval/actors."""

from uuid import UUID

from pydantic import BaseModel, Field


class GeoPoint(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class EvalActorsRequest(BaseModel):
    riders: int = Field(ge=0, le=500)
    restaurants: int = Field(ge=0, le=100)
    customers: int = Field(ge=0, le=200)
    near: GeoPoint
    rider_capacity: int = Field(default=2, ge=1, le=20)


class EvalRiderActor(BaseModel):
    id: UUID
    token: str
    capacity: int


class EvalSimpleActor(BaseModel):
    id: UUID
    token: str


class EvalActorsResponse(BaseModel):
    """Exact required shape for POST /api/eval/actors."""

    riders: list[EvalRiderActor]
    restaurants: list[EvalSimpleActor]
    customers: list[EvalSimpleActor]

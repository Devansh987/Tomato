"""Evaluation hook endpoints (enabled only when EVAL_MODE=true)."""

from fastapi import APIRouter, Depends

from app.core.config import get_settings
from app.core.dependencies import get_evaluation_service
from app.core.exceptions import NotFoundError
from app.schemas.evaluation import EvalActorsRequest, EvalActorsResponse
from app.services.evaluation_service import EvaluationService

router = APIRouter(prefix="/api/eval", tags=["Evaluation"])


@router.post(
    "/actors",
    response_model=EvalActorsResponse,
    summary="Seed riders, restaurants, customers with DB records, JWTs, and Redis GEO locations",
)
async def create_eval_actors(
    payload: EvalActorsRequest,
    service: EvaluationService = Depends(get_evaluation_service),
) -> EvalActorsResponse:
    settings = get_settings()
    if not settings.EVAL_MODE:
        raise NotFoundError("Evaluation endpoints are disabled", code="EVAL_MODE_DISABLED")
    return await service.seed_actors(payload)

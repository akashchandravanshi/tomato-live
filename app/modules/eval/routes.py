"""Opt-in actor seeding endpoint for automated evaluation."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.database.session import get_db
from app.modules.eval import service
from app.schemas.eval import EvalActorsRequest, EvalActorsResponse


router = APIRouter(prefix="/eval", tags=["evaluation"])


@router.post("/actors", response_model=EvalActorsResponse)
def create_evaluation_actors(
    request: EvalActorsRequest,
    db: Annotated[Session, Depends(get_db)],
) -> EvalActorsResponse:
    """Seed evaluator actors only when the explicit environment flag is on."""
    if not get_settings().eval_hooks_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found.")
    try:
        return service.seed_evaluation_actors(db, request)
    except service.EvaluationActorSeedError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Evaluation actor seeding is temporarily unavailable.",
        ) from None

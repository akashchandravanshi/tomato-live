"""Authenticated customer support endpoint."""

from typing import Annotated

from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.models.enums import UserRole
from app.models.user import User
from app.modules.auth.dependencies import require_roles
from app.modules.support import service
from app.schemas.support import SupportAskRequest, SupportAskResponse


class RedactingSupportRoute(APIRoute):
    """Prevent invalid customer questions from appearing in 422 responses."""

    def get_route_handler(self) -> Callable[[Request], Response]:
        original_handler = super().get_route_handler()

        async def handler(request: Request) -> Response:
            try:
                return await original_handler(request)
            except RequestValidationError as error:
                safe_details = [
                    {
                        key: value
                        for key, value in detail.items()
                        if key not in {"input", "ctx"}
                    }
                    for detail in error.errors()
                ]
                return JSONResponse(
                    status_code=422,
                    content={"detail": jsonable_encoder(safe_details)},
                )

        return handler


router = APIRouter(
    prefix="/support",
    tags=["support"],
    route_class=RedactingSupportRoute,
)


@router.post("/ask", response_model=SupportAskResponse)
def ask_support(
    request: SupportAskRequest,
    current_user: Annotated[
        User,
        Depends(require_roles(UserRole.CUSTOMER)),
    ],
    db: Annotated[Session, Depends(get_db)],
) -> SupportAskResponse:
    """Answer a customer question using only their own verified order data."""
    try:
        return service.ask_customer_support(
            db,
            customer=current_user,
            request=request,
        )
    except service.SupportOrderNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found.",
        ) from None
    except service.SupportPersistenceError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Support service temporarily unavailable.",
        ) from None

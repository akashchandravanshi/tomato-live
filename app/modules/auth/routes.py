"""Authentication API routes with redacted validation failures."""

from collections.abc import Callable

from fastapi import APIRouter, Depends, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.modules.auth import service
from app.schemas.auth import (
    TokenResponse,
    UserLoginRequest,
    UserRegistrationRequest,
    UserResponse,
)


class RedactingAuthRoute(APIRoute):
    """Prevent request values from appearing in auth validation responses."""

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
    prefix="/auth",
    tags=["auth"],
    route_class=RedactingAuthRoute,
)


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=201,
)
def register(
    request: UserRegistrationRequest,
    db: Session = Depends(get_db),
) -> UserResponse:
    return service.register_user(db, request)


@router.post("/login", response_model=TokenResponse)
def login(
    request: UserLoginRequest,
    db: Session = Depends(get_db),
) -> TokenResponse:
    return service.login_user(db, request)

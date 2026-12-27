"""Authentication use cases backed by the application database session."""

import secrets

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password, verify_password
from app.models.enums import UserRole
from app.models.user import User
from app.schemas.auth import TokenResponse, UserLoginRequest, UserRegistrationRequest


_DUPLICATE_REGISTRATION_DETAIL = "Unable to register with the supplied credentials."
_INVALID_CREDENTIALS_DETAIL = "Invalid email or password."
_DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(32))


def register_user(db: Session, request: UserRegistrationRequest) -> User:
    """Create a customer account, handling duplicate-email races safely."""
    normalized_email = str(request.email).casefold()
    password_hash = hash_password(request.password.get_secret_value())
    try:
        existing_id = db.scalar(
            select(User.id).where(User.email == normalized_email)
        )
        if existing_id is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=_DUPLICATE_REGISTRATION_DETAIL,
            )

        user = User(
            email=normalized_email,
            password_hash=password_hash,
            role=UserRole.CUSTOMER.value,
        )
        db.add(user)
        db.flush()
        db.refresh(user)
        db.commit()
        return user
    except IntegrityError:
        _rollback_safely(db)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_DUPLICATE_REGISTRATION_DETAIL,
        ) from None
    except SQLAlchemyError:
        _rollback_safely(db)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database temporarily unavailable.",
        ) from None


def login_user(db: Session, request: UserLoginRequest) -> TokenResponse:
    """Authenticate a user and return an access token or a generic failure."""
    normalized_email = str(request.email).casefold()
    try:
        user = db.scalar(select(User).where(User.email == normalized_email))
    except SQLAlchemyError:
        _rollback_safely(db)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database temporarily unavailable.",
        ) from None

    password = request.password.get_secret_value()
    hash_to_verify = user.password_hash if user is not None else _DUMMY_PASSWORD_HASH
    password_is_valid = verify_password(password, hash_to_verify)
    if user is None or not password_is_valid or not user.is_active:
        raise _invalid_credentials()

    settings = get_settings()
    token = create_access_token(subject=str(user.id))
    return TokenResponse(
        access_token=token,
        expires_in=settings.access_token_expiration_minutes * 60,
    )


def _invalid_credentials() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=_INVALID_CREDENTIALS_DETAIL,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _rollback_safely(db: Session) -> None:
    """Attempt rollback without leaking a secondary database exception."""
    try:
        db.rollback()
    except SQLAlchemyError:
        pass

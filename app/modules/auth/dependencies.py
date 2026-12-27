"""FastAPI dependencies for resolving authenticated users."""

from collections.abc import Callable

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.security import verify_access_token
from app.database.session import get_db
from app.models.enums import UserRole
from app.models.user import User


_bearer_scheme = HTTPBearer(auto_error=False)
_MAX_USER_ID = 2**31 - 1


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """Validate a bearer token and load its active user from the database."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _authentication_error()

    claims = verify_access_token(credentials.credentials)
    if claims is None:
        raise _authentication_error()

    subject = claims.get("sub")
    if (
        not isinstance(subject, str)
        or not subject
        or not subject.isascii()
        or not subject.isdecimal()
    ):
        raise _authentication_error()

    try:
        user_id = int(subject)
    except (TypeError, ValueError, OverflowError):
        raise _authentication_error() from None

    if user_id < 1 or user_id > _MAX_USER_ID:
        raise _authentication_error()

    try:
        user = db.get(User, user_id)
    except SQLAlchemyError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service temporarily unavailable.",
        ) from None

    if user is None or not user.is_active:
        raise _authentication_error()

    return user


def require_roles(*allowed_roles: UserRole) -> Callable[..., User]:
    """Return a dependency that permits only users with an allowed database role."""
    accepted_roles = frozenset(allowed_roles)

    def role_dependency(
        current_user: User = Depends(get_current_user),
    ) -> User:
        if current_user.role not in accepted_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions.",
            )
        return current_user

    return role_dependency


def _authentication_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid authentication credentials.",
        headers={"WWW-Authenticate": "Bearer"},
    )

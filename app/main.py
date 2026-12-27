from fastapi import Depends, FastAPI, HTTPException
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.modules.dispatch.routes import router as dispatch_router
from app.modules.eval.routes import router as eval_router
from app.modules.auth.routes import router as auth_router
from app.modules.orders.routes import router as orders_router
from app.modules.payments.routes import router as payments_router
from app.modules.support.routes import router as support_router
from app.modules.tracking.routes import router as tracking_router
from app.core.config import get_settings

app = FastAPI(
    title="Tomato Live API",
    description="Order Dispatch and Live Tracking Backend",
    version="1.0.0",
)

app.include_router(auth_router, prefix="/api")
app.include_router(orders_router, prefix="/api")
app.include_router(dispatch_router, prefix="/api")
app.include_router(tracking_router, prefix="/api")
app.include_router(payments_router, prefix="/api")
app.include_router(support_router, prefix="/api")

try:
    _eval_hooks_enabled = get_settings().eval_hooks_enabled
except ValidationError:
    _eval_hooks_enabled = False
if _eval_hooks_enabled:
    app.include_router(eval_router, prefix="/api")


@app.get("/")
def root():
    return {
        "message": "Tomato Live API is running!",
        "status": "healthy",
    }


@app.get("/health/db", tags=["health"])
def database_health(db: Session = Depends(get_db)) -> dict[str, str]:
    """Check database query availability without returning database details."""
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError:
        raise HTTPException(
            status_code=503,
            detail="Database unavailable",
        ) from None

    return {"status": "healthy"}

"""FastAPI entry point for the payment service and same-origin dashboard."""

import base64
import secrets
from asyncio import Lock
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.staticfiles import StaticFiles

from app.api import dashboard, predictions, webhooks
from app.config import get_model_cfg, get_settings, validate_runtime
from app.database import close_db, get_engine, init_db
from app.redis_history import history_cache
from app.scoring.model import init_model

ROOT = Path(__file__).resolve().parent.parent


class MerchantAccess:
    """Protect the page, API, docs and EventSource with one browser challenge."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in {"/api/v1/webhooks/razorpay", "/healthz"}:
            return await self.app(scope, receive, send)
        settings = get_settings()
        if settings.dashboard_password:
            encoded = base64.b64encode(f"merchant:{settings.dashboard_password}".encode())
            auth = Headers(scope=scope).get("authorization", "").encode()
            if not secrets.compare_digest(auth, b"Basic " + encoded):
                response = PlainTextResponse(
                    "Merchant credentials required", status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="NoFraud", charset="UTF-8"'},
                )
                return await response(scope, receive, send)
        return await self.app(scope, receive, send)


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_runtime()
    model = get_model_cfg()
    init_model(ROOT / model["artifact_path"], ROOT / model["version_path"])
    try:
        await init_db()
        yield
    finally:
        cache = history_cache()
        if cache is not None:
            await cache.aclose()
        history_cache.cache_clear()
        await close_db()


def create_app() -> FastAPI:
    app = FastAPI(title="AegisPay", version="1.0.0", lifespan=lifespan)
    app.state.demo_lock = Lock()
    app.state.demo_snapshot = None
    app.add_middleware(MerchantAccess)

    @app.get("/healthz")
    async def health():
        try:
            async with get_engine().connect() as conn:
                await conn.execute(text("SELECT 1"))
        except SQLAlchemyError:
            raise HTTPException(503, "Ledger unavailable") from None
        return {"status": "ok"}

    app.include_router(webhooks.router, prefix="/api/v1/webhooks", tags=["Webhooks"])
    app.include_router(dashboard.router, prefix="/api/v1/dashboard", tags=["Dashboard"])
    app.include_router(predictions.router, prefix="/api/v1/predictions", tags=["Predictions"])
    dashboard_dist = ROOT / "dashboard" / "dist"
    if (dashboard_dist / "index.html").is_file():
        app.mount("/", StaticFiles(directory=dashboard_dist, html=True), name="dashboard")
    return app


app = create_app()

"""
app/main.py — FastAPI Application and Dependency Injection.

Spec §10.1:
  - 100% of I/O lives in the API route handler or its direct delegates.
  - The scoring and decision core remain pure functions.
"""
from __future__ import annotations

import logging
from asyncio import Lock
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api import dashboard, predictions, webhooks
from app.database import init_db
from app.config import get_model_cfg, get_settings, get_velocity_review_limit, get_verify_threshold_ratio
from app.scoring.model import init_model

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    logger.info("Starting AegisPay API...")
    get_verify_threshold_ratio()
    get_velocity_review_limit()
    model = get_model_cfg()
    init_model(ROOT / model["artifact_path"], ROOT / model["version_path"])
    await init_db()
    yield
    # Shutdown
    logger.info("Shutting down AegisPay API...")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="AegisPay",
        version="1.0.0",
        lifespan=lifespan,
        debug=settings.app_env == "development"
    )
    app.state.demo_lock = Lock()
    app.state.demo_snapshot = None

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173"], # Vite dev server
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(webhooks.router, prefix="/api/v1/webhooks", tags=["Webhooks"])
    app.include_router(dashboard.router, prefix="/api/v1/dashboard", tags=["Dashboard"])
    app.include_router(predictions.router, prefix="/api/v1/predictions", tags=["Predictions"])

    dashboard_dist = ROOT / "dashboard" / "dist"
    if (dashboard_dist / "index.html").is_file():
        app.mount("/", StaticFiles(directory=dashboard_dist, html=True), name="dashboard")

    return app

app = create_app()

import pytest
from typing import AsyncGenerator
from httpx import AsyncClient, ASGITransport
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
import os

# Override settings before app is imported
os.environ.update(
    DATABASE_URL="sqlite+aiosqlite:///test.db",
    RAZORPAY_WEBHOOK_SECRET="test-webhook-secret-only",
    APP_ENV="development",
    DASHBOARD_PASSWORD="",
    REDIS_URL="",
)

from app.main import app, ROOT
from app.audit.models import Base
from app.config import get_model_cfg
from app.database import get_session
from app.scoring.model import init_model

@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch):
    from app.config import load_config
    from app.decision import circuit_breaker

    monkeypatch.setitem(load_config()["razorpay"], "mock_mode", True)
    monkeypatch.setitem(load_config(), "shadow_mode", False)
    monkeypatch.setattr(circuit_breaker, "_breaker", circuit_breaker.CircuitBreaker())


@pytest.fixture(scope="session", autouse=True)
def loaded_model():
    model = get_model_cfg()
    init_model(ROOT / model["artifact_path"], ROOT / model["version_path"])


@pytest.fixture
async def test_sessions(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield session_factory
    finally:
        await engine.dispose()


@pytest.fixture
async def db_session(test_sessions) -> AsyncGenerator[AsyncSession, None]:
    """Provide a session for test functions to directly interact with DB."""
    async with test_sessions() as session:
        yield session


@pytest.fixture
async def client(test_sessions) -> AsyncGenerator[AsyncClient, None]:
    """Provide an HTTP client that talks directly to the ASGI app."""
    async def override_get_session() -> AsyncGenerator[AsyncSession, None]:
        async with test_sessions() as session:
            yield session

    app.dependency_overrides[get_session] = override_get_session
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as ac:
            yield ac
    finally:
        app.dependency_overrides.pop(get_session)

"""FastAPI application factory for CricWAR."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.app.api.v1.router import api_v1_router
from backend.app.config import Settings, get_settings
from backend.app.db.duckdb_client import connect_duckdb
from backend.app.db.metadata_db import (
    create_metadata_engine,
    create_session_factory,
    init_metadata_db,
)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Construct and configure a CricWAR FastAPI application instance."""
    resolved_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        resolved_settings.ensure_data_dirs()
        engine = create_metadata_engine(resolved_settings.metadata_db_url)
        init_metadata_db(engine)
        application.state.settings = resolved_settings
        application.state.metadata_engine = engine
        application.state.metadata_session_factory = create_session_factory(engine)
        application.state.metadata_cache = {}
        db_path_str = str(resolved_settings.duckdb_path)
        ro_conn = (
            connect_duckdb(resolved_settings.duckdb_path, read_only=True)
            if db_path_str != ":memory:" and Path(db_path_str).exists()
            else None
        )
        application.state.duckdb_ro_conn = ro_conn
        try:
            yield
        finally:
            if ro_conn is not None:
                ro_conn.close()
            engine.dispose()

    application = FastAPI(
        title="CricWAR Analytics API",
        version="0.1.0",
        description="Modular Cricket Analytics, True Stats & Visualization Platform",
        lifespan=lifespan,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.include_router(api_v1_router)
    return application


app = create_app()

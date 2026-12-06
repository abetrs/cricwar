"""Integration tests for FastAPI /api/v1/health endpoint."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.db.duckdb_client import apply_migrations, duckdb_session
from backend.app.main import create_app
from etl.entity_resolution.register_loader import seed_standard_teams


def test_health_reports_degraded_before_duckdb_init(tmp_path: Path) -> None:
    settings = Settings(
        data_dir=tmp_path,
        duckdb_path=tmp_path / "missing.duckdb",
        metadata_db_url=f"sqlite:///{(tmp_path / 'meta.sqlite').as_posix()}",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        resp = client.get("/api/v1/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "degraded"
        assert body["duckdb"]["ready"] is False
        assert body["metadata"]["ready"] is True


def test_health_reports_ok_after_duckdb_init(tmp_path: Path) -> None:
    duckdb_file = tmp_path / "cricwar.duckdb"
    with duckdb_session(duckdb_file, read_only=False) as conn:
        apply_migrations(conn)
        seed_standard_teams(conn)

    settings = Settings(
        data_dir=tmp_path,
        duckdb_path=duckdb_file,
        metadata_db_url=f"sqlite:///{(tmp_path / 'meta.sqlite').as_posix()}",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        resp = client.get("/api/v1/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["duckdb"]["ready"] is True
        assert body["duckdb"]["table_counts"]["teams"] >= 20
        assert body["duckdb"]["table_counts"]["deliveries"] == 0
        assert body["duckdb"]["integrity_violations"] == []
        assert body["metadata"]["ready"] is True

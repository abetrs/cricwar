"""FastAPI integration tests for Phase 3 Query, SQL Preview, Metadata, and Review Queue APIs."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.db.duckdb_client import apply_migrations, duckdb_session
from backend.app.db.metadata_db import (
    create_metadata_engine,
    create_session_factory,
    enqueue_review_item,
    init_metadata_db,
)
from backend.app.main import create_app
from backend.tests.unit.test_query_engine import seed_golden_multi_era_dataset
from etl.entity_resolution.register_loader import seed_standard_teams


def _build_seeded_settings(tmp_path: Path) -> Settings:
    duckdb_file = tmp_path / "phase3.duckdb"
    meta_url = f"sqlite:///{(tmp_path / 'phase3_meta.sqlite').as_posix()}"

    with duckdb_session(duckdb_file, read_only=False) as conn:
        apply_migrations(conn)
        seed_standard_teams(conn)
        seed_golden_multi_era_dataset(conn)

    engine = create_metadata_engine(meta_url)
    init_metadata_db(engine)
    sf = create_session_factory(engine)
    with sf() as session:
        enqueue_review_item(
            session,
            source="charles_davis_pdf",
            issue_type="innings_total_mismatch",
            reference_key="cd_1975_m1",
            payload={"expected": 291, "actual": 290},
        )
        session.commit()
    engine.dispose()

    return Settings(data_dir=tmp_path, duckdb_path=duckdb_file, metadata_db_url=meta_url)


def test_phase3_query_metadata_and_review_endpoints(tmp_path: Path) -> None:
    app = create_app(_build_seeded_settings(tmp_path))
    with TestClient(app) as client:
        # 1. GET /api/v1/metadata/dimensions
        dim_resp = client.get("/api/v1/metadata/dimensions")
        assert dim_resp.status_code == 200
        dims = dim_resp.json()
        filter_keys = {f["key"] for f in dims["filters"]}
        assert {"format", "phase", "bowler_category", "is_captain", "home_away_neutral", "line_bucket"}.issubset(filter_keys)

        # 2. GET /api/v1/metadata/entities/search
        p_resp = client.get("/api/v1/metadata/entities/search", params={"type": "player", "q": "kohli"})
        assert p_resp.status_code == 200
        assert p_resp.json()["items"][0]["id"] == "p_kohli"

        v_resp = client.get("/api/v1/metadata/entities/search", params={"type": "venue", "q": "Lord"})
        assert v_resp.status_code == 200
        assert v_resp.json()["items"][0]["id"] == "vn_lords"

        # 3. POST /api/v1/query/sql-preview
        prev_resp = client.post(
            "/api/v1/query/sql-preview",
            json={
                "domain": "batting",
                "group_by": ["player"],
                "metrics": ["runs", "boundary_pct"],
                "filters": {
                    "op": "AND",
                    "conditions": [{"field": "phase", "operator": "eq", "value": "death"}],
                },
            },
        )
        assert prev_resp.status_code == 200
        prev_body = prev_resp.json()
        assert prev_body["granularity_scope"] == "ball_by_ball_only"
        assert "filter:phase" in prev_body["ball_level_triggers"]

        # 4. POST /api/v1/query (valid)
        q_resp = client.post(
            "/api/v1/query",
            json={
                "domain": "batting",
                "group_by": ["player"],
                "metrics": ["runs", "balls_faced", "strike_rate"],
                "filters": {
                    "op": "AND",
                    "conditions": [{"field": "format", "operator": "eq", "value": "TEST"}],
                },
                "sort": [{"field": "runs", "direction": "desc"}],
                "include_sql_debug": True,
            },
        )
        assert q_resp.status_code == 200
        q_body = q_resp.json()
        assert q_body["meta"]["granularity_scope"] == "all_eras"
        assert q_body["rows"][0]["player_id"] == "p_ban"
        assert q_body["rows"][0]["runs"] == 165
        assert q_body["meta"]["sql_debug"] is not None

        # 5. POST /api/v1/query (invalid unknown filter -> 422)
        bad_resp = client.post(
            "/api/v1/query",
            json={
                "domain": "batting",
                "filters": {
                    "op": "AND",
                    "conditions": [{"field": "not_a_real_column", "operator": "eq", "value": 1}],
                },
            },
        )
        assert bad_resp.status_code == 422

        # 6. GET & POST /api/v1/review-queue
        rq_list = client.get("/api/v1/review-queue")
        assert rq_list.status_code == 200
        items = rq_list.json()["items"]
        assert len(items) == 1
        rid = items[0]["review_id"]

        rq_res = client.post(
            f"/api/v1/review-queue/{rid}/resolve",
            json={"status": "resolved", "resolution": {"note": "verified manually"}},
        )
        assert rq_res.status_code == 200
        assert rq_res.json()["status"] == "resolved"
        assert client.get("/api/v1/review-queue", params={"status": "pending"}).json()["items"] == []

"""Integration tests for Module 4 Player Profile, Splits, Appearances & Drill-Down REST APIs."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.main import create_app
from backend.tests.unit.test_positional_and_powerplays import _seed_golden_db


def test_player_and_drilldown_endpoints(tmp_path: Path) -> None:
    db_file = tmp_path / "m4_test.duckdb"
    mem_conn = _seed_golden_db()
    # Export golden DB into a file-backed DuckDB so FastAPI read_only sessions can read it
    mem_conn.execute(f"ATTACH '{db_file.as_posix()}' AS out_db")
    for tbl in [
        "schema_migrations", "players", "player_aliases", "venues", "venue_aliases",
        "teams", "series", "matches", "match_squads", "innings",
        "innings_batting", "innings_bowling", "innings_fielding", "deliveries",
        "context_par_batting", "innings_powerplays", "delivery_phases",
        "innings_bowling_roles", "innings_batting_positional_ctx", "innings_bowling_role_ctx",
        "match_pitch_factors", "true_context_baselines",
    ]:
        mem_conn.execute(f"CREATE TABLE out_db.{tbl} AS SELECT * FROM main.{tbl}")
    mem_conn.execute("DETACH out_db")
    mem_conn.close()

    settings = Settings(
        duckdb_path=db_file,
        metadata_db_url=f"sqlite:///{(tmp_path / 'meta.db').as_posix()}",
    )
    app = create_app(settings)

    with TestClient(app) as client:
        # 1. Player Directory
        r = client.get("/api/v1/players?q=Star")
        assert r.status_code == 200
        assert r.json()["items"][0]["player_id"] == "p_star"

        # 2. Player Profile
        r = client.get("/api/v1/players/p_star/profile?format=ODI")
        assert r.status_code == 200
        body = r.json()
        assert body["bio"]["name"] == "Star Batter"
        assert body["active_batting"]["pos_avg_index"] > 150.0
        assert body["active_batting"]["pos_adj_avg"] > 75.0

        # 2b. Metrics Glossary & Dimensions
        rg = client.get("/api/v1/metadata/metrics-glossary")
        assert rg.status_code == 200
        g_items = rg.json()["items"]
        assert any(it["key"] == "true_avg_index" for it in g_items)
        assert not any("shrunk" in it["key"] for it in g_items)

        rd = client.get("/api/v1/metadata/dimensions")
        assert rd.status_code == 200
        assert "all_round" in rd.json()["metrics"]
        assert any(f["key"] == "competition" for f in rd.json()["filters"])
        assert any(g["key"] == "competition" for g in rd.json()["group_by"])

        rc = client.get("/api/v1/metadata/entities/search?type=competition&q=wc")
        assert rc.status_code == 200
        assert "items" in rc.json()

        # 3. Player Splits
        r = client.get("/api/v1/players/p_star/splits?discipline=batting&format=ODI")
        assert r.status_code == 200
        splits = r.json()
        assert len(splits["by_year"]) == 2
        assert len(splits["by_phase_powerplay"]) >= 2

        # 4. Player Appearances
        r = client.get("/api/v1/players/p_star/appearances?discipline=batting&format=ODI")
        assert r.status_code == 200
        apps = r.json()
        assert apps["total_items"] == 2
        assert apps["items"][0]["external_match_url"].startswith(
            "https://www.espncricinfo.com/ci/engine/match/"
        )

        # 5. Match Drill-Down endpoint
        r = client.post(
            "/api/v1/query/drilldown",
            json={
                "query": {
                    "domain": "team",
                    "group_by": ["team"],
                    "filters": {
                        "op": "AND",
                        "conditions": [
                            {"field": "format", "operator": "eq", "value": "ODI"},
                            {"field": "powerplay_filter", "operator": "eq", "value": "batting_pp"},
                        ],
                    },
                },
                "slice_filters": {"team_id": "t_ind"},
            },
        )
        assert r.status_code == 200
        dd = r.json()
        assert dd["granularity_scope"] == "ball_by_ball_only"
        assert dd["total_items"] == 2
        assert dd["items"][0]["external_match_url"].startswith(
            "https://www.espncricinfo.com/ci/engine/match/"
        )

        # 6. 404 on unknown player
        r = client.get("/api/v1/players/nonexistent/profile")
        assert r.status_code == 404

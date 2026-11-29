"""E2E tests for backend/routers/possessions.py (Possessions & Worksites CRUD + ELR tracks)."""

from datetime import datetime, timezone

from fastapi.testclient import TestClient
import pytest

import main
from routers import possessions as poss_router
from tests.conftest import FakeConnection, FakeCursor

pytestmark = pytest.mark.e2e


@pytest.fixture
def client(monkeypatch):
    """Return a TestClient with background ingestion disabled and geometry resolver stubbed."""
    monkeypatch.setattr(main, "start_background_ingestion", lambda: None)
    monkeypatch.setattr(poss_router, "ensure_possessions_tables", lambda _cur: None)
    monkeypatch.setattr(
        poss_router,
        "resolve_possession_geometries",
        lambda _cur, _data: (
            {"ways": [{"coords": [[0, 0], [10, 0]]}], "markers": [], "bbox": [0, 0, 10, 0]},
            {"ways": [{"coords": [[500000, 180000], [501000, 180000]]}], "markers": [], "bbox": [500000, 180000, 501000, 180000]},
        ),
    )
    monkeypatch.setattr(
        poss_router,
        "resolve_worksite_geometries",
        lambda _cur, _parent, _data: (
            {"ways": [], "markers": [], "bbox": None},
            {"ways": [], "markers": [], "bbox": None},
        ),
    )
    monkeypatch.setattr(
        poss_router,
        "detect_isolated_possession_tracks",
        lambda *_a: [{"line_name": "Platform 1", "is_isolated": True, "from_limits": [], "to_limits": []}],
    )
    with TestClient(main.app) as tc:
        yield tc


def test_possessions_crud_and_worksites_e2e(client, monkeypatch):
    """Covers list, create, update (200/404), delete (200/404), worksites, and elr-tracks."""
    now = datetime(2026, 11, 27, 14, 0, tzinfo=timezone.utc)
    sample_poss = {
        "id": 1,
        "won_ref": "WON Wk34",
        "title": "Slough Up Main Renewal",
        "picop_name": "A. Smith",
        "status": "Planned",
        "ole_isolation": "Earthed",
        "limit_mode": "signal_points",
        "tps_geometry": {"ways": [], "markers": [], "bbox": None},
        "nwr_geometry": {"ways": [], "markers": [], "bbox": None},
        "created_at": now,
        "updated_at": now,
    }
    sample_ws = {
        "id": 10,
        "possession_id": 1,
        "title": "WS-1 Tamping",
        "es_name": "B. Jones",
        "created_at": now,
    }

    # GET /api/possessions
    monkeypatch.setattr(
        poss_router,
        "get_conn",
        lambda: FakeConnection(FakeCursor(responses=[[sample_poss], [sample_ws]])),
    )
    r_list = client.get("/api/possessions")
    assert r_list.status_code == 200
    assert len(r_list.json()["possessions"]) == 1
    assert len(r_list.json()["possessions"][0]["worksites"]) == 1

    # POST /api/possessions
    monkeypatch.setattr(
        poss_router,
        "get_conn",
        lambda: FakeConnection(FakeCursor(responses=[[sample_poss]])),
    )
    r_create = client.post(
        "/api/possessions",
        json={
            "title": "Slough Up Main Renewal",
            "won_ref": "WON Wk34",
            "picop_name": "A. Smith",
            "lines": [
                {
                    "line_name": "Platform 1/2 & Up Main",
                    "limit_mode": "signal_points",
                    "from_limits": [
                        {"asset_type": "node", "asset_id": 1, "label": "Plt 1 Buffers", "qualifier": "buffer"},
                        {"asset_type": "node", "asset_id": 2, "label": "Plt 2 Buffers", "qualifier": "buffer"},
                    ],
                    "to_limits": [
                        {"asset_type": "signal", "asset_id": 3, "label": "T200", "qualifier": "at"},
                    ],
                },
                {"line_name": "Down Slow", "limit_mode": "elr_mileage", "elr": "MLN1", "start_meters": 28000, "end_meters": 32000},
            ],
        },
    )
    assert r_create.status_code == 200
    assert r_create.json()["id"] == 1
    assert len(r_create.json()["isolated_suggestions"]) == 1
    assert "preview_tps_geometry" in r_create.json()["isolated_suggestions"][0]
    assert "preview_nwr_geometry" in r_create.json()["isolated_suggestions"][0]

    # PUT /api/possessions/{id} (200 + 404)
    monkeypatch.setattr(
        poss_router,
        "get_conn",
        lambda: FakeConnection(FakeCursor(responses=[[sample_poss], [sample_ws]])),
    )
    r_upd = client.put("/api/possessions/1", json={"title": "Slough Updated", "status": "Active"})
    assert r_upd.status_code == 200
    monkeypatch.setattr(poss_router, "get_conn", lambda: FakeConnection(FakeCursor(responses=[[]])))
    assert client.put("/api/possessions/999", json={"title": "Missing"}).status_code == 404

    # PATCH /api/possessions/{id}/style (200 + 404)
    styled_poss = {
        **sample_poss,
        "color": "#ef4444",
        "render_style": {"pattern": "double", "thickness": "bold", "halo": True, "halo_opacity": 0.45, "labels": "always"},
    }
    monkeypatch.setattr(
        poss_router,
        "get_conn",
        lambda: FakeConnection(FakeCursor(responses=[[{"id": 1, "color": "#f59e0b", "render_style": {}}], [styled_poss]])),
    )
    r_style = client.patch(
        "/api/possessions/1/style",
        json={"color": "#ef4444", "pattern": "double", "thickness": "bold", "halo": True, "halo_opacity": 0.45, "labels": "always"},
    )
    assert r_style.status_code == 200
    assert r_style.json()["render_style"]["pattern"] == "double"
    monkeypatch.setattr(poss_router, "get_conn", lambda: FakeConnection(FakeCursor(responses=[[]])))
    assert client.patch("/api/possessions/999/style", json={"pattern": "solid"}).status_code == 404

    # GET /api/possessions/{id}/won (200 + station name lookup + 404)
    won_poss = {
        **sample_poss,
        "lines": [
            {
                "line_name": "Up E&G",
                "from_limits": [{"asset_type": "signal", "label": "SIG: CQ53", "qualifier": "beyond"}],
                "to_limits": [{"asset_type": "signal", "label": "P5: GLGQHL", "qualifier": "approach"}],
            }
        ],
    }
    monkeypatch.setattr(
        poss_router,
        "get_conn",
        lambda: FakeConnection(
            FakeCursor(responses=[[won_poss], [{"abbrev": "GLGQHL", "longname": "GLASGOW QUEEN STREET"}]])
        ),
    )
    r_won = client.get("/api/possessions/1/won?include_header=true")
    assert r_won.status_code == 200
    assert r_won.json()["filename"].endswith("_WON.txt")
    assert "Glasgow Queen Street" in r_won.json()["text"]
    monkeypatch.setattr(poss_router, "get_conn", lambda: FakeConnection(FakeCursor(responses=[[]])))
    assert client.get("/api/possessions/999/won").status_code == 404

    # POST & DELETE worksites (400 unconfirmed, 200 confirmed, 400 non-adjacent, PATCH update, 404)
    unconfirmed_poss = {**sample_poss, "limits_confirmed": False}
    confirmed_poss = {
        **sample_poss,
        "limits_confirmed": True,
        "lines": [{"line_name": "Up Fast"}, {"line_name": "Down Fast"}, {"line_name": "Up Slow"}],
    }
    monkeypatch.setattr(
        poss_router,
        "get_conn",
        lambda: FakeConnection(FakeCursor(responses=[[unconfirmed_poss]])),
    )
    assert client.post("/api/possessions/1/worksites", json={"title": "WS-1"}).status_code == 400

    monkeypatch.setattr(
        poss_router,
        "get_conn",
        lambda: FakeConnection(FakeCursor(responses=[[confirmed_poss]])),
    )
    r_bad_adj = client.post(
        "/api/possessions/1/worksites",
        json={"title": "WS-Bad", "all_lines": False, "selected_lines": ["Up Fast", "Up Slow"]},
    )
    assert r_bad_adj.status_code == 400

    monkeypatch.setattr(
        poss_router,
        "get_conn",
        lambda: FakeConnection(FakeCursor(responses=[[confirmed_poss]])),
    )
    r_conf = client.patch("/api/possessions/1/confirm-limits", json={"confirmed": True})
    assert r_conf.status_code == 200

    monkeypatch.setattr(
        poss_router,
        "get_conn",
        lambda: FakeConnection(FakeCursor(responses=[[confirmed_poss], []])),
    )
    r_ranges = client.get("/api/possessions/1/elr-ranges")
    assert r_ranges.status_code == 200
    assert len(r_ranges.json()["ordered_lines"]) == 3

    monkeypatch.setattr(
        poss_router,
        "get_conn",
        lambda: FakeConnection(FakeCursor(responses=[[confirmed_poss], [sample_ws]])),
    )
    r_ws = client.post(
        "/api/possessions/1/worksites",
        json={
            "title": "WS-1 Tamping",
            "es_name": "B. Jones",
            "elr": "MLN1",
            "nature_of_work": "Plain Line Tamping",
            "color": "#06b6d4",
            "all_lines": True,
        },
    )
    assert r_ws.status_code == 200
    assert r_ws.json()["id"] == 10

    monkeypatch.setattr(
        poss_router,
        "get_conn",
        lambda: FakeConnection(FakeCursor(responses=[[confirmed_poss], [sample_ws]])),
    )
    r_ws_patch = client.patch(
        "/api/possessions/1/worksites/10",
        json={"title": "WS-1 Updated", "color": "#a855f7", "all_lines": True},
    )
    assert r_ws_patch.status_code == 200

    monkeypatch.setattr(poss_router, "get_conn", lambda: FakeConnection(FakeCursor(responses=[[]])))
    assert client.post("/api/possessions/999/worksites", json={"title": "WS"}).status_code == 404

    monkeypatch.setattr(poss_router, "get_conn", lambda: FakeConnection(FakeCursor(responses=[[{"id": 10}]])))
    assert client.delete("/api/possessions/1/worksites/10").status_code == 200
    monkeypatch.setattr(poss_router, "get_conn", lambda: FakeConnection(FakeCursor(responses=[[]])))
    assert client.delete("/api/possessions/1/worksites/999").status_code == 404

    # DELETE /api/possessions/{id} (200 + 404)
    monkeypatch.setattr(poss_router, "get_conn", lambda: FakeConnection(FakeCursor(responses=[[{"id": 1}]])))
    assert client.delete("/api/possessions/1").status_code == 200
    monkeypatch.setattr(poss_router, "get_conn", lambda: FakeConnection(FakeCursor(responses=[[]])))
    assert client.delete("/api/possessions/999").status_code == 404

    # GET /api/possessions/elr-tracks
    monkeypatch.setattr(
        poss_router,
        "get_conn",
        lambda: FakeConnection(
            FakeCursor(responses=[[{"track_id": "1100", "min_meters": 0, "max_meters": 50000, "segment_count": 4}]])
        ),
    )
    r_trks = client.get("/api/possessions/elr-tracks?elr=MLN1")
    assert r_trks.status_code == 200
    assert r_trks.json()["elr"] == "MLN1"
    assert r_trks.json()["tracks"][0]["track_id"] == "1100"

    # GET /api/possessions/tps-segment
    monkeypatch.setattr(
        poss_router,
        "find_tps_segment_at_point",
        lambda _cur, x, y, max_dist=18.0: {
            "key": "points:743|signal:101",
            "from_limit": {"asset_type": "signal", "asset_id": 101, "label": "SIG: SC5591", "qualifier": "at"},
            "to_limit": {"asset_type": "points", "asset_id": 743, "label": "POINTS: 743", "qualifier": "at"},
            "label": "SIG: SC5591 → POINTS: 743",
            "tps_coords": [[0.0, 0.0], [100.0, 0.0]],
        },
    )
    monkeypatch.setattr(poss_router, "get_conn", lambda: FakeConnection(FakeCursor()))
    r_seg = client.get("/api/possessions/tps-segment?x=50&y=0")
    assert r_seg.status_code == 200
    assert r_seg.json()["segment"]["label"] == "SIG: SC5591 → POINTS: 743"

    # POST /api/possessions/1/won (live preview + save merged layout)
    monkeypatch.setattr(
        poss_router,
        "get_conn",
        lambda: FakeConnection(FakeCursor(responses=[[sample_poss]])),
    )
    r_won_post = client.post(
        "/api/possessions/1/won",
        json={
            "include_header": False,
            "save": True,
            "won_config": {
                "mode": "merge_all",
                "groups": [
                    {
                        "heading_override": "ALL LINES",
                        "line_indices": [0],
                        "from_limit_keys": ["0:from:0"],
                        "to_limit_keys": ["0:to:0"],
                    }
                ],
            },
        },
    )
    assert r_won_post.status_code == 200
    body = r_won_post.json()
    assert body["saved"] is True
    assert "ALL LINES:" in body["text"]

    # GET /api/possessions/asset-line (station track match & NWR track_id fallback)
    monkeypatch.setattr(poss_router, "get_asset_geo_point", lambda *_a: {"track_id": "1100", "elr": "LEC3"})
    monkeypatch.setattr(
        poss_router,
        "get_conn",
        lambda: FakeConnection(
            FakeCursor(
                responses=[
                    [{"point_node_id": 10, "end_node_id": 10, "start_node_id": 9, "x": 120.0, "y": 40.0}],
                    [{"name": "U-3", "longname": "3"}],
                ]
            )
        ),
    )
    r_al = client.get("/api/possessions/asset-line?asset_type=signal&asset_id=47153")
    assert r_al.status_code == 200
    assert r_al.json()["line_name"] == "Platform 3"

    monkeypatch.setattr(
        poss_router,
        "get_conn",
        lambda: FakeConnection(
            FakeCursor(responses=[[{"node_id": 55, "netx": 10.0, "nety": 20.0}], []])
        ),
    )
    r_al2 = client.get("/api/possessions/asset-line?asset_type=node&asset_id=55")
    assert r_al2.status_code == 200
    assert r_al2.json()["line_name"] == "Up Main Fast"





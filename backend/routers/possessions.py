"""FastAPI CRUD router for Engineers' Possessions (PICOP / T3) and Worksites (ES)."""

import json
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from config import ensure_possessions_tables, get_conn
from ingest_nwr import decode_track_id
from possession_isolated import friendly_track_label
from possession_routing import detect_isolated_possession_tracks, find_tps_segment_at_point
from possessions import (
    compute_possession_elr_ranges,
    compute_possession_line_elr_ranges,
    extract_won_station_codes,
    format_possession_won_text,
    get_possession_ordered_lines,
    resolve_possession_geometries,
    resolve_worksite_geometries,
    validate_adjacent_worksite_lines,
    validate_worksite_within_possession_limits,
)
from routers.asset_handlers.geo import get_asset_geo_point

router = APIRouter(tags=["possessions"])


class PossessionLimitPoint(BaseModel):
    """A single picked From/To limit endpoint (signal, points, or buffer/node)."""

    asset_type: Optional[str] = None
    asset_id: Optional[int] = None
    label: Optional[str] = None
    qualifier: str = "at"
    distance_meters: Optional[int] = None


class PossessionExtraSegment(BaseModel):
    """An extra user-picked track segment between two signals/points/buffers on a line."""

    from_limit: PossessionLimitPoint
    to_limit: PossessionLimitPoint
    label: Optional[str] = None


class PossessionLinePayload(BaseModel):
    """A single blocked line (with freeform designation and one or more From/To limits)."""

    line_name: Optional[str] = None
    is_isolated: bool = False
    limit_mode: str = "signal_points"
    from_limits: list[PossessionLimitPoint] = Field(default_factory=list)
    to_limits: list[PossessionLimitPoint] = Field(default_factory=list)
    extra_segments: list[PossessionExtraSegment] = Field(default_factory=list)
    start_asset_type: Optional[str] = None
    start_asset_id: Optional[int] = None
    start_label: Optional[str] = None
    start_qualifier: str = "at"
    end_asset_type: Optional[str] = None
    end_asset_id: Optional[int] = None
    end_label: Optional[str] = None
    end_qualifier: str = "at"
    elr: Optional[str] = None
    start_meters: Optional[int] = None
    end_meters: Optional[int] = None
    track_ids: list[str] = Field(default_factory=list)


class PossessionPayload(BaseModel):
    """Request body for creating or updating an Engineers' Possession."""

    won_ref: Optional[str] = None
    title: str = Field(..., min_length=1, max_length=200)
    picop_name: Optional[str] = None
    picop_contact: Optional[str] = None
    start_dt: Optional[str] = None
    end_dt: Optional[str] = None
    lines_blocked: Optional[str] = None
    ole_isolation: str = "N/A"
    status: str = "Planned"
    notes: Optional[str] = None
    color: str = "#f59e0b"
    limit_mode: str = "signal_points"
    start_asset_type: Optional[str] = None
    start_asset_id: Optional[int] = None
    start_label: Optional[str] = None
    start_qualifier: str = "at"
    end_asset_type: Optional[str] = None
    end_asset_id: Optional[int] = None
    end_label: Optional[str] = None
    end_qualifier: str = "at"
    elr: Optional[str] = None
    start_meters: Optional[int] = None
    end_meters: Optional[int] = None
    track_ids: list[str] = Field(default_factory=list)
    lines: list[PossessionLinePayload] = Field(default_factory=list)
    render_style: dict[str, Any] = Field(default_factory=dict)


class PossessionStylePayload(BaseModel):
    """Per-possession visual rendering style update (persisted to PostgreSQL)."""

    color: Optional[str] = None
    pattern: Optional[str] = None
    thickness: Optional[str] = None
    halo: Optional[bool] = None
    halo_opacity: Optional[float] = None
    labels: Optional[str] = None


class WonGroupPayload(BaseModel):
    """A single merged WON entry configuration (line order, heading override, and ticked limits)."""

    heading_override: Optional[str] = None
    line_indices: list[int] = Field(default_factory=list)
    from_limit_keys: list[str] = Field(default_factory=list)
    to_limit_keys: list[str] = Field(default_factory=list)


class WonConfigPayload(BaseModel):
    """Per-possession WON export merge & blocking-point selection configuration."""

    mode: str = "separate"
    groups: list[WonGroupPayload] = Field(default_factory=list)


class WonPreviewPayload(BaseModel):
    """Request body for live WON preview and optional persistence of merge layout."""

    include_header: bool = True
    won_config: Optional[WonConfigPayload] = None
    save: bool = False


class ConfirmLimitsPayload(BaseModel):
    """Toggle confirmation lock on a possession's blocking points."""

    confirmed: bool = True


class WorksitePayload(BaseModel):
    """Request body for adding or updating an inner Engineering Supervisor (ES) worksite."""

    title: str = Field(..., min_length=1, max_length=200)
    es_name: Optional[str] = None
    elr: Optional[str] = None
    nature_of_work: Optional[str] = None
    color: str = "#06b6d4"
    render_style: dict[str, Any] = Field(default_factory=dict)
    all_lines: bool = True
    selected_lines: list[str] = Field(default_factory=list)
    wmb_start_label: Optional[str] = None
    wmb_end_label: Optional[str] = None
    start_asset_type: Optional[str] = None
    start_asset_id: Optional[int] = None
    end_asset_type: Optional[str] = None
    end_asset_id: Optional[int] = None
    start_meters: Optional[int] = None
    end_meters: Optional[int] = None
    notes: Optional[str] = None


def _serialize_row(row: dict[str, Any]) -> dict[str, Any]:
    """Convert DB timestamp columns to ISO strings for JSON serialization."""
    out = dict(row)
    for k in ("created_at", "updated_at"):
        if out.get(k) is not None and hasattr(out[k], "isoformat"):
            out[k] = out[k].isoformat()
    return out


@router.get("/api/possessions")
def api_list_possessions() -> dict[str, Any]:
    """Return all saved Engineers' Possessions with nested Worksites and geometries."""
    with get_conn() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            ensure_possessions_tables(cur)
            cur.execute(
                "SELECT * FROM engineers_possessions ORDER BY updated_at DESC, id DESC"
            )
            possessions = [_serialize_row(r) for r in cur.fetchall()]
            cur.execute(
                "SELECT * FROM possession_worksites ORDER BY id ASC"
            )
            ws_by_pid: dict[int, list[dict[str, Any]]] = {}
            for ws in cur.fetchall():
                pid = int(ws["possession_id"])
                ws_by_pid.setdefault(pid, []).append(_serialize_row(ws))
            for p in possessions:
                p["worksites"] = ws_by_pid.get(int(p["id"]), [])
            conn.commit()
    return {"possessions": possessions}


def _normalize_possession_data(data: dict[str, Any]) -> dict[str, Any]:
    """Sync top-level summary fields from ``lines`` when multi-line entries are provided."""
    lines = data.get("lines") or []
    if lines:
        names = [ln["line_name"].strip() for ln in lines if (ln.get("line_name") or "").strip()]
        if names and not (data.get("lines_blocked") or "").strip():
            data["lines_blocked"] = ", ".join(names)
        first = lines[0]
        from_lims = first.get("from_limits") or []
        to_lims = first.get("to_limits") or []
        if from_lims and not first.get("start_asset_id"):
            first["start_asset_type"] = from_lims[0].get("asset_type")
            first["start_asset_id"] = from_lims[0].get("asset_id")
            first["start_label"] = from_lims[0].get("label")
            first["start_qualifier"] = from_lims[0].get("qualifier") or "at"
        if to_lims and not first.get("end_asset_id"):
            first["end_asset_type"] = to_lims[0].get("asset_type")
            first["end_asset_id"] = to_lims[0].get("asset_id")
            first["end_label"] = to_lims[0].get("label")
            first["end_qualifier"] = to_lims[0].get("qualifier") or "at"
        for key in (
            "limit_mode", "start_asset_type", "start_asset_id", "start_label", "start_qualifier",
            "end_asset_type", "end_asset_id", "end_label", "end_qualifier",
            "elr", "start_meters", "end_meters", "track_ids",
        ):
            data[key] = first.get(key)
    return data


def _attach_isolated_preview_geometries(
    cur: Any,
    suggestions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Attach lightweight TPS & NWR preview geometries to each isolated track suggestion."""
    enriched: list[dict[str, Any]] = []
    for sug in suggestions:
        item = dict(sug)
        try:
            p_tps, p_nwr = resolve_possession_geometries(cur, {"lines": [sug]})
            item["preview_tps_geometry"] = p_tps
            item["preview_nwr_geometry"] = p_nwr
        except Exception:
            item["preview_tps_geometry"] = {"ways": [], "markers": [], "bbox": None}
            item["preview_nwr_geometry"] = {"ways": [], "markers": [], "bbox": None}
        enriched.append(item)
    return enriched


@router.get("/api/possessions/tps-segment")
def api_get_tps_track_segment(
    x: float = Query(..., description="TPS schematic world X coordinate"),
    y: float = Query(..., description="TPS schematic world Y coordinate"),
    radius: float = Query(18.0, ge=2.0, le=120.0, description="Max pick distance in TPS units"),
) -> dict[str, Any]:
    """Resolve the TPS track segment between nearest signals, points, or buffers at ``(x, y)``."""
    with get_conn() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            seg = find_tps_segment_at_point(cur, x, y, max_dist=radius)
            return {"segment": seg}


@router.get("/api/possessions/asset-line")
def api_get_possession_asset_line(
    asset_type: str = Query(..., description="TPS asset type (signal, points, or node)"),
    asset_id: int = Query(..., description="Database primary key / node ID"),
) -> dict[str, Any]:
    """Resolve the human-readable track/line name and TPS coordinates for a staged limit asset."""
    atype = asset_type.strip().lower()
    nid: Optional[int] = None
    ax: Optional[float] = None
    ay: Optional[float] = None
    line_name: Optional[str] = None
    track_id: Optional[str] = None
    elr: Optional[str] = None

    with get_conn() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            if atype in ("signal", "points"):
                cur.execute(
                    "SELECT point_node_id, end_node_id, start_node_id, x, y FROM signals WHERE pk = %s",
                    (asset_id,),
                )
                row = cur.fetchone()
                if row:
                    nid = row.get("point_node_id") or row.get("end_node_id") or row.get("start_node_id")
                    ax = float(row["x"]) if row.get("x") is not None else None
                    ay = float(row["y"]) if row.get("y") is not None else None
            elif atype == "node":
                cur.execute("SELECT node_id, netx, nety FROM nodes WHERE node_id = %s", (asset_id,))
                row = cur.fetchone()
                if row:
                    nid = int(row["node_id"])
                    ax = float(row["netx"]) if row.get("netx") is not None else None
                    ay = float(row["nety"]) if row.get("nety") is not None else None

            if nid is not None:
                cur.execute(
                    "SELECT DISTINCT name, longname FROM station_tracks WHERE %s = ANY(node_ids) LIMIT 10",
                    (int(nid),),
                )
                st_rows = cur.fetchall()
                if st_rows:
                    lbl = friendly_track_label(st_rows, "")
                    if lbl:
                        line_name = lbl

            geo = get_asset_geo_point(cur, atype, asset_id, None)
            if geo:
                track_id = geo.get("track_id")
                elr = geo.get("elr")
                if not line_name and track_id:
                    decoded = decode_track_id(str(track_id))
                    # Strip trailing "(1100)" and title-case for compact UI chip display
                    base = decoded.split(" (", maxsplit=1)[0].strip().title()
                    line_name = base if base and base != "Unknown" else str(track_id)

    return {
        "asset_type": atype,
        "asset_id": asset_id,
        "line_name": line_name,
        "track_id": track_id,
        "elr": elr,
        "x": ax,
        "y": ay,
    }


@router.post("/api/possessions")
def api_create_possession(body: PossessionPayload) -> dict[str, Any]:
    """Create a new Engineers' Possession, resolving both TPS and NWR geometries."""
    data = _normalize_possession_data(body.model_dump())
    with get_conn() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            ensure_possessions_tables(cur)
            tps_geom, nwr_geom = resolve_possession_geometries(cur, data)
            cur.execute(
                """
                INSERT INTO engineers_possessions (
                    won_ref, title, picop_name, picop_contact, start_dt, end_dt,
                    lines_blocked, ole_isolation, status, notes, color,
                    limit_mode, start_asset_type, start_asset_id, start_label, start_qualifier,
                    end_asset_type, end_asset_id, end_label, end_qualifier,
                    elr, start_meters, end_meters, track_ids, lines, render_style, tps_geometry, nwr_geometry
                ) VALUES (
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb
                )
                RETURNING *
                """,
                (
                    data["won_ref"], data["title"], data["picop_name"], data["picop_contact"],
                    data["start_dt"], data["end_dt"], data["lines_blocked"], data["ole_isolation"],
                    data["status"], data["notes"], data["color"], data["limit_mode"],
                    data["start_asset_type"], data["start_asset_id"], data["start_label"], data["start_qualifier"],
                    data["end_asset_type"], data["end_asset_id"], data["end_label"], data["end_qualifier"],
                    data["elr"], data["start_meters"], data["end_meters"],
                    json.dumps(data["track_ids"] or []), json.dumps(data["lines"] or []),
                    json.dumps(data.get("render_style") or {}),
                    json.dumps(tps_geom), json.dumps(nwr_geom),
                ),
            )
            created = _serialize_row(cur.fetchone())
            created["worksites"] = []
            created["isolated_suggestions"] = _attach_isolated_preview_geometries(
                cur,
                detect_isolated_possession_tracks(cur, (tps_geom or {}).get("ways") or []),
            )
            conn.commit()
    return created


@router.put("/api/possessions/{possession_id}")
def api_update_possession(possession_id: int, body: PossessionPayload) -> dict[str, Any]:
    """Update an existing Engineers' Possession and re-resolve its geometries."""
    data = _normalize_possession_data(body.model_dump())
    with get_conn() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            ensure_possessions_tables(cur)
            tps_geom, nwr_geom = resolve_possession_geometries(cur, data)
            cur.execute(
                """
                UPDATE engineers_possessions SET
                    won_ref = %s, title = %s, picop_name = %s, picop_contact = %s,
                    start_dt = %s, end_dt = %s, lines_blocked = %s, ole_isolation = %s,
                    status = %s, notes = %s, color = %s, limit_mode = %s,
                    start_asset_type = %s, start_asset_id = %s, start_label = %s, start_qualifier = %s,
                    end_asset_type = %s, end_asset_id = %s, end_label = %s, end_qualifier = %s,
                    elr = %s, start_meters = %s, end_meters = %s,
                    track_ids = %s::jsonb, lines = %s::jsonb, render_style = %s::jsonb,
                    tps_geometry = %s::jsonb, nwr_geometry = %s::jsonb,
                    updated_at = NOW()
                WHERE id = %s
                RETURNING *
                """,
                (
                    data["won_ref"], data["title"], data["picop_name"], data["picop_contact"],
                    data["start_dt"], data["end_dt"], data["lines_blocked"], data["ole_isolation"],
                    data["status"], data["notes"], data["color"], data["limit_mode"],
                    data["start_asset_type"], data["start_asset_id"], data["start_label"], data["start_qualifier"],
                    data["end_asset_type"], data["end_asset_id"], data["end_label"], data["end_qualifier"],
                    data["elr"], data["start_meters"], data["end_meters"],
                    json.dumps(data["track_ids"] or []), json.dumps(data["lines"] or []),
                    json.dumps(data.get("render_style") or {}),
                    json.dumps(tps_geom), json.dumps(nwr_geom),
                    possession_id,
                ),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Possession not found")
            updated = _serialize_row(row)
            cur.execute(
                "SELECT * FROM possession_worksites WHERE possession_id = %s ORDER BY id ASC",
                (possession_id,),
            )
            updated["worksites"] = [_serialize_row(w) for w in cur.fetchall()]
            updated["isolated_suggestions"] = _attach_isolated_preview_geometries(
                cur,
                detect_isolated_possession_tracks(cur, (tps_geom or {}).get("ways") or []),
            )
            conn.commit()
    return updated


@router.patch("/api/possessions/{possession_id}/style")
def api_update_possession_style(possession_id: int, body: PossessionStylePayload) -> dict[str, Any]:
    """Update colour and per-possession rendering style in PostgreSQL without re-routing."""
    patch = body.model_dump(exclude_none=True)
    new_color = patch.pop("color", None)
    with get_conn() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            ensure_possessions_tables(cur)
            cur.execute(
                "SELECT id, color, render_style FROM engineers_possessions WHERE id = %s",
                (possession_id,),
            )
            existing = cur.fetchone()
            if not existing:
                raise HTTPException(status_code=404, detail="Possession not found")
            merged_style = dict(existing.get("render_style") or {})
            merged_style.update(patch)
            final_color = new_color or existing.get("color") or "#f59e0b"
            cur.execute(
                """
                UPDATE engineers_possessions
                SET color = %s, render_style = %s::jsonb, updated_at = NOW()
                WHERE id = %s
                RETURNING *
                """,
                (final_color, json.dumps(merged_style), possession_id),
            )
            updated = _serialize_row(cur.fetchone())
            conn.commit()
    return updated


def _build_won_export_response(
    cur: Any,
    possession_id: int,
    include_header: bool,
    won_config: Optional[dict[str, Any]] = None,
    save_config: bool = False,
) -> dict[str, Any]:
    """Load a possession, optionally persist ``won_config``, and format WON text."""
    ensure_possessions_tables(cur)
    cur.execute("SELECT * FROM engineers_possessions WHERE id = %s", (possession_id,))
    row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Possession not found")
    poss = _serialize_row(row)

    saved = False
    if save_config and won_config is not None:
        merged_style = dict(poss.get("render_style") or {})
        merged_style["won_config"] = won_config
        cur.execute(
            """
            UPDATE engineers_possessions
            SET render_style = %s::jsonb, updated_at = NOW()
            WHERE id = %s
            """,
            (json.dumps(merged_style), possession_id),
        )
        poss["render_style"] = merged_style
        saved = True

    station_names: dict[str, str] = {}
    stn_codes = extract_won_station_codes(poss)
    if stn_codes:
        cur.execute(
            "SELECT UPPER(abbrev) AS abbrev, longname FROM stations WHERE UPPER(abbrev) = ANY(%s)",
            (stn_codes,),
        )
        for sr in cur.fetchall():
            if sr.get("abbrev") and sr.get("longname"):
                station_names[sr["abbrev"]] = str(sr["longname"]).strip().title()

    cur.execute(
        "SELECT * FROM possession_worksites WHERE possession_id = %s ORDER BY id ASC",
        (possession_id,),
    )
    poss["worksites"] = [_serialize_row(ws) for ws in (cur.fetchall() or [])]

    effective_cfg = won_config if won_config is not None else (poss.get("render_style") or {}).get("won_config")
    text = format_possession_won_text(
        poss,
        include_header=include_header,
        station_names=station_names,
        won_config=effective_cfg,
    )
    base_slug = (poss.get("won_ref") or poss.get("title") or f"possession_{possession_id}").strip()
    safe_slug = (
        "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in base_slug).strip("_")
        or f"possession_{possession_id}"
    )
    return {
        "id": possession_id,
        "title": poss.get("title"),
        "won_ref": poss.get("won_ref"),
        "filename": f"{safe_slug}_WON.txt",
        "text": text,
        "won_config": effective_cfg,
        "saved": saved,
    }


@router.get("/api/possessions/{possession_id}/won")
def api_export_possession_won(
    possession_id: int,
    include_header: bool = Query(True),
) -> dict[str, Any]:
    """Return Weekly Operating Notice (WON) formatted text for a possession."""
    with get_conn() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            return _build_won_export_response(cur, possession_id, include_header=include_header)


@router.post("/api/possessions/{possession_id}/won")
def api_preview_or_save_possession_won(
    possession_id: int,
    body: WonPreviewPayload,
) -> dict[str, Any]:
    """Preview WON text with custom merge/blocking-point config, optionally persisting to PostgreSQL."""
    cfg_dict = body.won_config.model_dump() if body.won_config is not None else None
    with get_conn() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            result = _build_won_export_response(
                cur,
                possession_id,
                include_header=body.include_header,
                won_config=cfg_dict,
                save_config=body.save,
            )
            if body.save:
                conn.commit()
    return result


@router.delete("/api/possessions/{possession_id}")
def api_delete_possession(possession_id: int) -> dict[str, Any]:
    """Delete an Engineers' Possession (cascading its inner worksites)."""
    with get_conn() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            ensure_possessions_tables(cur)
            cur.execute(
                "DELETE FROM engineers_possessions WHERE id = %s RETURNING id",
                (possession_id,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Possession not found")
            conn.commit()
    return {"deleted": True, "id": possession_id}


@router.patch("/api/possessions/{possession_id}/confirm-limits")
def api_confirm_possession_limits(
    possession_id: int,
    body: ConfirmLimitsPayload,
) -> dict[str, Any]:
    """Confirm (lock) or unlock a possession's blocking points so worksites can be added."""
    with get_conn() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            ensure_possessions_tables(cur)
            cur.execute(
                """
                UPDATE engineers_possessions
                SET limits_confirmed = %s, updated_at = NOW()
                WHERE id = %s
                RETURNING *
                """,
                (bool(body.confirmed), possession_id),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Possession not found")
            updated = _serialize_row(row)
            conn.commit()
    return updated


@router.get("/api/possessions/{possession_id}/elr-ranges")
def api_get_possession_elr_ranges(possession_id: int) -> dict[str, Any]:
    """Return covered ELR mileage ranges and spatially ordered line titles for a possession."""
    with get_conn() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            ensure_possessions_tables(cur)
            cur.execute("SELECT * FROM engineers_possessions WHERE id = %s", (possession_id,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Possession not found")
            poss = _serialize_row(row)
            elr_ranges = compute_possession_elr_ranges(cur, poss)
            line_elr_ranges = compute_possession_line_elr_ranges(cur, poss)
            ordered_lines = get_possession_ordered_lines(poss)
    return {
        "possession_id": possession_id,
        "limits_confirmed": bool(poss.get("limits_confirmed")),
        "elr_ranges": elr_ranges,
        "line_elr_ranges": line_elr_ranges,
        "ordered_lines": ordered_lines,
    }


@router.post("/api/possessions/{possession_id}/worksites")
def api_create_worksite(possession_id: int, body: WorksitePayload) -> dict[str, Any]:
    """Add an inner Engineering Supervisor (ES) worksite to a confirmed possession."""
    data = body.model_dump()
    with get_conn() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            ensure_possessions_tables(cur)
            cur.execute(
                "SELECT * FROM engineers_possessions WHERE id = %s",
                (possession_id,),
            )
            parent = cur.fetchone()
            if not parent:
                raise HTTPException(status_code=404, detail="Possession not found")
            if not parent.get("limits_confirmed"):
                raise HTTPException(
                    status_code=400,
                    detail="Confirm possession blocking points before adding worksites.",
                )
            if not data.get("all_lines", True):
                ok, err_msg = validate_adjacent_worksite_lines(parent, data.get("selected_lines") or [])
                if not ok:
                    raise HTTPException(status_code=400, detail=err_msg)
            in_bounds, bound_errs = validate_worksite_within_possession_limits(
                cur,
                parent,
                data.get("elr"),
                data.get("start_meters"),
                data.get("end_meters"),
                all_lines=bool(data.get("all_lines", True)),
                selected_lines=data.get("selected_lines") or [],
            )
            if not in_bounds:
                raise HTTPException(status_code=400, detail=" ".join(bound_errs))
            tps_geom, nwr_geom = resolve_worksite_geometries(cur, parent, data)
            cur.execute(
                """
                INSERT INTO possession_worksites (
                    possession_id, title, es_name, elr, nature_of_work,
                    color, render_style, all_lines, selected_lines,
                    wmb_start_label, wmb_end_label,
                    start_asset_type, start_asset_id, end_asset_type, end_asset_id,
                    start_meters, end_meters, notes, tps_geometry, nwr_geometry
                ) VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s::jsonb, %s, %s::jsonb,
                    %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s, %s::jsonb, %s::jsonb
                )
                RETURNING *
                """,
                (
                    possession_id,
                    data["title"],
                    data["es_name"],
                    (data.get("elr") or "").strip().upper() or None,
                    data.get("nature_of_work"),
                    data.get("color") or "#06b6d4",
                    json.dumps(data.get("render_style") or {}),
                    bool(data.get("all_lines", True)),
                    json.dumps(data.get("selected_lines") or []),
                    data["wmb_start_label"],
                    data["wmb_end_label"],
                    data["start_asset_type"],
                    data["start_asset_id"],
                    data["end_asset_type"],
                    data["end_asset_id"],
                    data["start_meters"],
                    data["end_meters"],
                    data["notes"],
                    json.dumps(tps_geom),
                    json.dumps(nwr_geom),
                ),
            )
            created = _serialize_row(cur.fetchone())
            conn.commit()
    return created


@router.patch("/api/possessions/{possession_id}/worksites/{worksite_id}")
def api_update_worksite(
    possession_id: int,
    worksite_id: int,
    body: WorksitePayload,
) -> dict[str, Any]:
    """Update an existing inner worksite (mileage, lines, nature of work, or plot styling)."""
    data = body.model_dump()
    with get_conn() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            ensure_possessions_tables(cur)
            cur.execute("SELECT * FROM engineers_possessions WHERE id = %s", (possession_id,))
            parent = cur.fetchone()
            if not parent:
                raise HTTPException(status_code=404, detail="Possession not found")
            if not data.get("all_lines", True):
                ok, err_msg = validate_adjacent_worksite_lines(parent, data.get("selected_lines") or [])
                if not ok:
                    raise HTTPException(status_code=400, detail=err_msg)
            in_bounds, bound_errs = validate_worksite_within_possession_limits(
                cur,
                parent,
                data.get("elr"),
                data.get("start_meters"),
                data.get("end_meters"),
                all_lines=bool(data.get("all_lines", True)),
                selected_lines=data.get("selected_lines") or [],
            )
            if not in_bounds:
                raise HTTPException(status_code=400, detail=" ".join(bound_errs))
            tps_geom, nwr_geom = resolve_worksite_geometries(cur, parent, data)
            cur.execute(
                """
                UPDATE possession_worksites
                SET title = %s, es_name = %s, elr = %s, nature_of_work = %s,
                    color = %s, render_style = %s::jsonb, all_lines = %s, selected_lines = %s::jsonb,
                    wmb_start_label = %s, wmb_end_label = %s,
                    start_asset_type = %s, start_asset_id = %s, end_asset_type = %s, end_asset_id = %s,
                    start_meters = %s, end_meters = %s, notes = %s,
                    tps_geometry = %s::jsonb, nwr_geometry = %s::jsonb
                WHERE id = %s AND possession_id = %s
                RETURNING *
                """,
                (
                    data["title"],
                    data["es_name"],
                    (data.get("elr") or "").strip().upper() or None,
                    data.get("nature_of_work"),
                    data.get("color") or "#06b6d4",
                    json.dumps(data.get("render_style") or {}),
                    bool(data.get("all_lines", True)),
                    json.dumps(data.get("selected_lines") or []),
                    data["wmb_start_label"],
                    data["wmb_end_label"],
                    data["start_asset_type"],
                    data["start_asset_id"],
                    data["end_asset_type"],
                    data["end_asset_id"],
                    data["start_meters"],
                    data["end_meters"],
                    data["notes"],
                    json.dumps(tps_geom),
                    json.dumps(nwr_geom),
                    worksite_id,
                    possession_id,
                ),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Worksite not found")
            updated = _serialize_row(row)
            conn.commit()
    return updated


@router.delete("/api/possessions/{possession_id}/worksites/{worksite_id}")
def api_delete_worksite(possession_id: int, worksite_id: int) -> dict[str, Any]:
    """Remove an inner worksite from a possession."""
    with get_conn() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            ensure_possessions_tables(cur)
            cur.execute(
                "DELETE FROM possession_worksites WHERE id = %s AND possession_id = %s RETURNING id",
                (worksite_id, possession_id),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Worksite not found")
            conn.commit()
    return {"deleted": True, "id": worksite_id}


@router.get("/api/possessions/elr-tracks")
def api_get_elr_tracks(elr: str = Query(..., min_length=2, max_length=12)) -> dict[str, Any]:
    """Return available NWR track IDs and mileage bounds for an ELR corridor."""
    elr_u = elr.strip().upper()
    with get_conn() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT track_id,
                       MIN(start_meters) AS min_meters,
                       MAX(end_meters) AS max_meters,
                       COUNT(*) AS segment_count
                FROM nwr_track_centrelines
                WHERE UPPER(elr) = %s
                GROUP BY track_id
                ORDER BY track_id ASC
                """,
                (elr_u,),
            )
            tracks = []
            for r in cur.fetchall():
                tid = str(r["track_id"] or "")
                tracks.append(
                    {
                        "track_id": tid,
                        "decoded": decode_track_id(tid) if tid else "",
                        "min_meters": int(r["min_meters"] or 0),
                        "max_meters": int(r["max_meters"] or 0),
                        "segment_count": int(r["segment_count"] or 0),
                    }
                )
    return {"elr": elr_u, "tracks": tracks}

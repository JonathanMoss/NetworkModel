"""Geometry resolution helpers for Engineers' Possessions and inner Worksites.

Resolves both TPS Schematic (``netx, nety``) and NWR Geographic Track Model
(OSGB36 Easting/Northing) polylines and limit markers from either:
  1. Signal / Points limits (including ``at``, ``approach``, ``beyond``, and
     ``buffer`` qualifiers), using bounded BFS shortest-path traversal over TPS
     ``edges`` and clipped NWR ``nwr_track_centrelines``.
  2. ELR + Start/End Mileage + Track ID(s), clipping NWR centrelines directly
     and resolving correlated TPS edges in that ELR mileage range.
"""

import math
import re
import textwrap
from typing import Any, Optional

from config import decode_code, get_saved_track_override
from geometry import meters_to_miles_chains, slice_polyline
from possession_routing import (
    find_nwr_internal_crossovers,
    find_nwr_straight_path,
    find_tps_internal_crossovers,
    find_tps_straight_path,
)
from routers.asset_handlers.geo import get_asset_geo_point

QUALIFIER_PREFIXES: dict[str, str] = {
    "at": "",
    "approach": "Approach to ",
    "beyond": "Beyond ",
    "clear_of": "Clear of ",
    "buffer": "Buffer / ",
}


def format_limit_label(
    base_label: Optional[str],
    qualifier: Optional[str],
    role: str,
) -> str:
    """Format a human-readable protecting/limit marker label."""
    clean = (base_label or "").strip() or role
    prefix = QUALIFIER_PREFIXES.get((qualifier or "at").lower(), "")
    if prefix and not clean.lower().startswith(prefix.lower()):
        clean = f"{prefix}{clean}"
    return f"{role}: {clean}"


def _compute_bbox(ways: list[dict[str, Any]], markers: list[dict[str, Any]]) -> Optional[list[float]]:
    """Compute ``[min_x, min_y, max_x, max_y]`` across ways and markers."""
    min_x, min_y = float("inf"), float("inf")
    max_x, max_y = float("-inf"), float("-inf")
    for w in ways:
        for pt in w.get("coords") or []:
            if len(pt) >= 2 and pt[0] is not None and pt[1] is not None:
                min_x = min(min_x, float(pt[0]))
                max_x = max(max_x, float(pt[0]))
                min_y = min(min_y, float(pt[1]))
                max_y = max(max_y, float(pt[1]))
    for m in markers:
        if m.get("x") is not None and m.get("y") is not None:
            min_x = min(min_x, float(m["x"]))
            max_x = max(max_x, float(m["x"]))
            min_y = min(min_y, float(m["y"]))
            max_y = max(max_y, float(m["y"]))
    if min_x == float("inf"):
        return None
    return [round(min_x, 2), round(min_y, 2), round(max_x, 2), round(max_y, 2)]


def _resolve_tps_endpoint(
    cur: Any,
    asset_type: Optional[str],
    asset_id: Optional[int],
    qualifier: str = "at",
) -> Optional[dict[str, Any]]:
    """Resolve a TPS signal, points, or node endpoint to TPS + OSGB36 coordinates."""
    if not asset_type or asset_id is None:
        return None

    node_id: Optional[int] = None
    tps_x: Optional[float] = None
    tps_y: Optional[float] = None
    label: str = f"{asset_type} #{asset_id}"
    elr: Optional[str] = None
    km_value: Optional[int] = None
    qual = (qualifier or "at").lower()

    if asset_type in ("signal", "points"):
        cur.execute(
            """
            SELECT pk, signal_id, name, master_name, start_node_id, end_node_id,
                   point_node_id, x, y, km_region_id
            FROM signals WHERE pk = %s
            """,
            (asset_id,),
        )
        sig = cur.fetchone()
        if not sig:
            return None
        label = sig["name"] or sig["master_name"] or f"Signal #{sig['signal_id']}"
        tps_x = float(sig["x"]) if sig["x"] is not None else None
        tps_y = float(sig["y"]) if sig["y"] is not None else None
        # Anchor at the asset's actual physical node (end_node for signals/buffers,
        # point_node for points). Qualifiers ("approach"/"beyond"/"buffer") describe
        # operational PLB placement rather than jumping back to an approach-edge tail.
        if asset_type == "points":
            raw_nid = sig["point_node_id"] or sig["end_node_id"] or sig["start_node_id"]
            node_id = int(raw_nid) if raw_nid is not None else None
        else:
            raw_nid = sig["end_node_id"] or sig["start_node_id"]
            node_id = int(raw_nid) if raw_nid is not None else None

        if node_id is not None:
            cur.execute(
                "SELECT netx, nety, km_region_id, km_value FROM nodes WHERE node_id = %s",
                (node_id,),
            )
            nd = cur.fetchone()
            if nd:
                if tps_x is None and nd["netx"] is not None:
                    tps_x, tps_y = float(nd["netx"]), float(nd["nety"])
                km_reg = sig["km_region_id"] or nd["km_region_id"]
                elr = decode_code("kmregionmasterdesc", km_reg) if km_reg else None
                km_value = int(nd["km_value"]) if nd["km_value"] is not None else None
    elif asset_type == "node":
        cur.execute(
            "SELECT node_id, netx, nety, km_region_id, km_value FROM nodes WHERE node_id = %s",
            (asset_id,),
        )
        nd = cur.fetchone()
        if not nd:
            return None
        node_id = int(nd["node_id"])
        tps_x = float(nd["netx"]) if nd["netx"] is not None else None
        tps_y = float(nd["nety"]) if nd["nety"] is not None else None
        label = f"Node #{node_id}"
        elr = decode_code("kmregionmasterdesc", nd["km_region_id"]) if nd["km_region_id"] else None
        km_value = int(nd["km_value"]) if nd["km_value"] is not None else None
    else:
        return None

    nwr_x: Optional[float] = None
    nwr_y: Optional[float] = None
    nwr_track_id: Optional[str] = None
    try:
        saved_fid = get_saved_track_override(cur, asset_type, int(asset_id))
        geo = get_asset_geo_point(cur, asset_type, int(asset_id), saved_fid)
        if geo.get("x") is not None and geo.get("y") is not None:
            nwr_x = float(geo["x"])
            nwr_y = float(geo["y"])
        if not elr and geo.get("elr"):
            elr = geo["elr"]
        if geo.get("track_id"):
            nwr_track_id = str(geo["track_id"])
    except Exception:
        pass

    return {
        "asset_type": asset_type,
        "asset_id": int(asset_id),
        "node_id": node_id,
        "x": tps_x,
        "y": tps_y,
        "nwr_x": nwr_x,
        "nwr_y": nwr_y,
        "track_id": nwr_track_id,
        "label": label,
        "elr": elr,
        "km_value": km_value,
        "qualifier": qual,
    }


def _resolve_nwr_ways_by_elr_mileage(
    cur: Any,
    elr: str,
    start_m: int,
    end_m: int,
    track_ids: Optional[list[str]] = None,
) -> list[dict[str, Any]]:
    """Clip NWR track centrelines on ``elr`` between ``[lo_m, hi_m]``."""
    lo_m, hi_m = min(start_m, end_m), max(start_m, end_m)
    elr_u = elr.strip().upper()
    if track_ids:
        cur.execute(
            """
            SELECT fid, elr, track_id, start_meters, end_meters, coords
            FROM nwr_track_centrelines
            WHERE UPPER(elr) = %s
              AND track_id = ANY(%s)
              AND COALESCE(end_meters, 0) >= %s
              AND COALESCE(start_meters, 0) <= %s
            LIMIT 80
            """,
            (elr_u, [str(t) for t in track_ids], lo_m, hi_m),
        )
    else:
        cur.execute(
            """
            SELECT fid, elr, track_id, start_meters, end_meters, coords
            FROM nwr_track_centrelines
            WHERE UPPER(elr) = %s
              AND COALESCE(end_meters, 0) >= %s
              AND COALESCE(start_meters, 0) <= %s
            LIMIT 80
            """,
            (elr_u, lo_m, hi_m),
        )

    ways: list[dict[str, Any]] = []
    for row in cur.fetchall():
        raw_coords = row.get("coords") or []
        if len(raw_coords) < 2:
            continue
        c_start = float(row.get("start_meters") or 0.0)
        c_end = float(row.get("end_meters") or 0.0)
        if c_end > c_start:
            clipped = slice_polyline(raw_coords, c_start, c_end, lo_m, hi_m)
        else:
            clipped = raw_coords
        if len(clipped) >= 2:
            ways.append(
                {
                    "fid": row["fid"],
                    "elr": row["elr"],
                    "track_id": row["track_id"],
                    "coords": clipped,
                }
            )
    return ways


def _resolve_tps_ways_by_elr_mileage(
    cur: Any,
    elr: str,
    start_m: int,
    end_m: int,
) -> list[dict[str, Any]]:
    """Resolve TPS schematic edges on ``elr`` within ``[lo_m, hi_m]``."""
    lo_m, hi_m = min(start_m, end_m), max(start_m, end_m)
    cur.execute(
        """
        SELECT code_id FROM lookup_codes
        WHERE category = 'kmregionmasterdesc'
          AND (UPPER(label) = %s OR UPPER(vanilla_text) = %s)
        """,
        (elr.strip().upper(), elr.strip().upper()),
    )
    reg_ids = [int(r["code_id"]) for r in cur.fetchall() if str(r["code_id"]).isdigit()]
    if not reg_ids:
        return []

    cur.execute(
        """
        SELECT e.x0, e.y0, e.x1, e.y1
        FROM edges e
        JOIN nodes sn ON sn.node_id = e.start_node_id
        JOIN nodes en ON en.node_id = e.end_node_id
        WHERE (sn.km_region_id = ANY(%s) OR en.km_region_id = ANY(%s))
          AND GREATEST(COALESCE(sn.km_value, 0), COALESCE(en.km_value, 0)) >= %s
          AND LEAST(COALESCE(sn.km_value, 0), COALESCE(en.km_value, 0)) <= %s
        LIMIT 400
        """,
        (reg_ids, reg_ids, lo_m, hi_m),
    )
    ways: list[dict[str, Any]] = []
    for row in cur.fetchall():
        if row["x0"] is not None and row["x1"] is not None:
            ways.append(
                {
                    "coords": [
                        [float(row["x0"]), float(row["y0"])],
                        [float(row["x1"]), float(row["y1"])],
                    ]
                }
            )
    return ways


def _extract_limit_specs(line: dict[str, Any], side: str) -> list[dict[str, Any]]:
    """Extract normalized From or To limit specs from a line dict (supports legacy single-endpoint fields)."""
    key = "from_limits" if side == "from" else "to_limits"
    raw = line.get(key)
    if isinstance(raw, list) and raw:
        return [
            item
            for item in raw
            if isinstance(item, dict)
            and (item.get("asset_id") is not None or (item.get("label") or "").strip())
        ]
    prefix = "start" if side == "from" else "end"
    aid = line.get(f"{prefix}_asset_id")
    lbl = (line.get(f"{prefix}_label") or "").strip()
    if aid is not None or lbl:
        return [
            {
                "asset_type": line.get(f"{prefix}_asset_type"),
                "asset_id": aid,
                "label": lbl or None,
                "qualifier": line.get(f"{prefix}_qualifier") or "at",
            }
        ]
    return []


def _resolve_pair_nwr_ways(
    cur: Any,
    start_ep: dict[str, Any],
    end_ep: dict[str, Any],
    explicit_track_ids: list[str],
) -> list[dict[str, Any]]:
    """Resolve NWR geographic ways between one From endpoint and one To endpoint."""
    ways = find_nwr_straight_path(cur, start_ep, end_ep)
    if ways:
        return ways
    same_elr = (
        bool(start_ep["elr"])
        and bool(end_ep["elr"])
        and start_ep["elr"].upper() == end_ep["elr"].upper()
    )
    if same_elr and start_ep["km_value"] is not None and end_ep["km_value"] is not None:
        matched_tids = sorted(
            {str(t) for t in (start_ep.get("track_id"), end_ep.get("track_id")) if t}
        )
        effective_tids = explicit_track_ids or matched_tids or None
        return _resolve_nwr_ways_by_elr_mileage(
            cur,
            start_ep["elr"],
            start_ep["km_value"],
            end_ep["km_value"],
            effective_tids,
        )
    if start_ep["nwr_x"] is not None and end_ep["nwr_x"] is not None:
        return [{"coords": [[start_ep["nwr_x"], start_ep["nwr_y"]], [end_ep["nwr_x"], end_ep["nwr_y"]]]}]
    return []


def _resolve_single_line_geometries(
    cur: Any,
    line: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Resolve TPS & NWR ways and markers for a single blocked line entry (supports multi-From/To)."""
    limit_mode = (line.get("limit_mode") or "signal_points").lower()
    line_name = (line.get("line_name") or "").strip()
    tps_ways: list[dict[str, Any]] = []
    tps_markers: list[dict[str, Any]] = []
    nwr_ways: list[dict[str, Any]] = []
    nwr_markers: list[dict[str, Any]] = []

    if limit_mode == "elr_mileage":
        elr = (line.get("elr") or "").strip().upper()
        start_m = line.get("start_meters")
        end_m = line.get("end_meters")
        track_ids = line.get("track_ids") or []
        if elr and start_m is not None and end_m is not None:
            s_m, e_m = int(start_m), int(end_m)
            nwr_ways = _resolve_nwr_ways_by_elr_mileage(cur, elr, s_m, e_m, track_ids)
            tps_ways = _resolve_tps_ways_by_elr_mileage(cur, elr, s_m, e_m)
            s_lbl = f"PLB Start: {elr} {meters_to_miles_chains(s_m) or f'{s_m}m'}"
            e_lbl = f"PLB End: {elr} {meters_to_miles_chains(e_m) or f'{e_m}m'}"
            if nwr_ways:
                first_pt = nwr_ways[0]["coords"][0]
                last_pt = nwr_ways[-1]["coords"][-1]
                nwr_markers.append({"x": first_pt[0], "y": first_pt[1], "label": s_lbl, "role": "start"})
                nwr_markers.append({"x": last_pt[0], "y": last_pt[1], "label": e_lbl, "role": "end"})
            if tps_ways:
                tps_markers.append({"x": tps_ways[0]["coords"][0][0], "y": tps_ways[0]["coords"][0][1], "label": s_lbl, "role": "start"})
                tps_markers.append({"x": tps_ways[-1]["coords"][-1][0], "y": tps_ways[-1]["coords"][-1][1], "label": e_lbl, "role": "end"})
    else:
        from_specs = _extract_limit_specs(line, "from")
        to_specs = _extract_limit_specs(line, "to")

        resolved_froms: list[dict[str, Any]] = []
        resolved_tos: list[dict[str, Any]] = []

        for spec in from_specs:
            ep = _resolve_tps_endpoint(cur, spec.get("asset_type"), spec.get("asset_id"), spec.get("qualifier") or "at")
            if not ep:
                continue
            resolved_froms.append(ep)
            lbl = format_limit_label(spec.get("label") or ep["label"], spec.get("qualifier"), "PLB Start")
            if ep["x"] is not None:
                tps_markers.append({"x": ep["x"], "y": ep["y"], "label": lbl, "role": "start"})
            if ep["nwr_x"] is not None:
                nwr_markers.append({"x": ep["nwr_x"], "y": ep["nwr_y"], "label": lbl, "role": "start"})

        for spec in to_specs:
            ep = _resolve_tps_endpoint(cur, spec.get("asset_type"), spec.get("asset_id"), spec.get("qualifier") or "at")
            if not ep:
                continue
            resolved_tos.append(ep)
            lbl = format_limit_label(spec.get("label") or ep["label"], spec.get("qualifier"), "PLB End")
            if ep["x"] is not None:
                tps_markers.append({"x": ep["x"], "y": ep["y"], "label": lbl, "role": "end"})
            if ep["nwr_x"] is not None:
                nwr_markers.append({"x": ep["nwr_x"], "y": ep["nwr_y"], "label": lbl, "role": "end"})

        seen_tps_edges: set[tuple[tuple[float, float], tuple[float, float]]] = set()
        seen_nwr_ways: set[tuple[Any, tuple[float, float], tuple[float, float]]] = set()
        explicit_tids = line.get("track_ids") or []

        def _append_endpoint_pair_ways(start_ep: dict[str, Any], end_ep: dict[str, Any]) -> None:
            path_coords = find_tps_straight_path(cur, start_ep["node_id"], end_ep["node_id"])
            if len(path_coords) < 2 and start_ep["x"] is not None and end_ep["x"] is not None:
                path_coords = [[start_ep["x"], start_ep["y"]], [end_ep["x"], end_ep["y"]]]
            if len(path_coords) >= 2:
                # Deduplicate overlapping TPS edges when fanning in/out across shared trunk sections
                cur_run: list[list[float]] = []
                for i in range(len(path_coords) - 1):
                    p0, p1 = path_coords[i], path_coords[i + 1]
                    k0 = (round(float(p0[0]), 2), round(float(p0[1]), 2))
                    k1 = (round(float(p1[0]), 2), round(float(p1[1]), 2))
                    ekey = (k0, k1) if k0 <= k1 else (k1, k0)
                    if ekey in seen_tps_edges:
                        if len(cur_run) >= 2:
                            tps_ways.append({"coords": cur_run})
                        cur_run = []
                    else:
                        seen_tps_edges.add(ekey)
                        if not cur_run:
                            cur_run = [p0, p1]
                        else:
                            cur_run.append(p1)
                if len(cur_run) >= 2:
                    tps_ways.append({"coords": cur_run})

            for nw in _resolve_pair_nwr_ways(cur, start_ep, end_ep, explicit_tids):
                cs = nw.get("coords") or []
                if len(cs) < 2:
                    continue
                c0 = (round(float(cs[0][0]), 1), round(float(cs[0][1]), 1))
                c1 = (round(float(cs[-1][0]), 1), round(float(cs[-1][1]), 1))
                wkey = (nw.get("fid"), c0, c1) if c0 <= c1 else (nw.get("fid"), c1, c0)
                if wkey not in seen_nwr_ways:
                    seen_nwr_ways.add(wkey)
                    nwr_ways.append(nw)

        for start_ep in resolved_froms:
            for end_ep in resolved_tos:
                _append_endpoint_pair_ways(start_ep, end_ep)

        for seg in line.get("extra_segments") or []:
            if not isinstance(seg, dict):
                continue
            fl = seg.get("from_limit") or {}
            tl = seg.get("to_limit") or {}
            sep = _resolve_tps_endpoint(cur, fl.get("asset_type"), fl.get("asset_id"), fl.get("qualifier") or "at")
            eep = _resolve_tps_endpoint(cur, tl.get("asset_type"), tl.get("asset_id"), tl.get("qualifier") or "at")
            if sep and eep:
                _append_endpoint_pair_ways(sep, eep)

    if line_name:
        for coll in (tps_ways, tps_markers, nwr_ways, nwr_markers):
            for item in coll:
                item["line_name"] = line_name
    if line.get("is_isolated"):
        for w in nwr_ways:
            w["is_isolated"] = True

    return tps_ways, tps_markers, nwr_ways, nwr_markers


def resolve_possession_geometries(
    cur: Any,
    payload: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve both TPS Schematic and NWR OSGB36 geometries for a single- or multi-line possession."""
    raw_lines = payload.get("lines") or []
    line_entries = raw_lines if isinstance(raw_lines, list) and len(raw_lines) > 0 else [payload]

    tps_ways: list[dict[str, Any]] = []
    tps_markers: list[dict[str, Any]] = []
    nwr_ways: list[dict[str, Any]] = []
    nwr_markers: list[dict[str, Any]] = []

    for line in line_entries:
        tw, tm, nw, nm = _resolve_single_line_geometries(cur, line)
        tps_ways.extend(tw)
        tps_markers.extend(tm)
        nwr_ways.extend(nw)
        nwr_markers.extend(nm)

    # Automatically include internal points/crossovers completely within the possession
    if tps_ways:
        tps_ways.extend(find_tps_internal_crossovers(cur, tps_ways))
    if nwr_ways:
        nwr_ways.extend(find_nwr_internal_crossovers(cur, nwr_ways))

    tps_geom = {"ways": tps_ways, "markers": tps_markers, "bbox": _compute_bbox(tps_ways, tps_markers)}
    nwr_geom = {"ways": nwr_ways, "markers": nwr_markers, "bbox": _compute_bbox(nwr_ways, nwr_markers)}
    return tps_geom, nwr_geom


def resolve_worksite_geometries(
    cur: Any,
    parent_possession: dict[str, Any],
    ws_payload: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve TPS & NWR geometries for an inner Engineering Supervisor (ES) worksite."""
    has_assets = ws_payload.get("start_asset_type") and ws_payload.get("start_asset_id") is not None
    sub_payload = {
        "limit_mode": "signal_points" if has_assets else "elr_mileage",
        "start_asset_type": ws_payload.get("start_asset_type"),
        "start_asset_id": ws_payload.get("start_asset_id"),
        "start_label": ws_payload.get("wmb_start_label") or "WMB Start",
        "start_qualifier": "at",
        "end_asset_type": ws_payload.get("end_asset_type"),
        "end_asset_id": ws_payload.get("end_asset_id"),
        "end_label": ws_payload.get("wmb_end_label") or "WMB End",
        "end_qualifier": "at",
        "elr": parent_possession.get("elr"),
        "start_meters": ws_payload.get("start_meters"),
        "end_meters": ws_payload.get("end_meters"),
        "track_ids": parent_possession.get("track_ids") or [],
    }
    tps_geom, nwr_geom = resolve_possession_geometries(cur, sub_payload)
    for geom in (tps_geom, nwr_geom):
        for m in geom.get("markers", []):
            m["label"] = m["label"].replace("PLB Start:", "WMB Start:").replace("PLB End:", "WMB End:")
    return tps_geom, nwr_geom


_PLATFORM_LABEL_RE = re.compile(
    r"^(?:P|PLT|PLAT(?:FORM)?)\s*(\d+[A-Z]?)\s*[:\-]\s*([A-Z0-9]+)$",
    re.IGNORECASE,
)


def _plat_sort_key(plat: str) -> tuple[int, str]:
    """Natural sort key for platform numbers like '5', '6', '7', '10A'."""
    m = re.match(r"^(\d+)(.*)$", plat.strip())
    return (int(m.group(1)), m.group(2)) if m else (9999, plat)


def _apply_won_qualifier(asset_text: str, qual: str, dist: Any) -> str:
    """Prefix an asset phrase with optional metre offset and WON qualifier wording."""
    dist_prefix = f"{int(dist)} metres " if dist is not None and int(dist) > 0 else ""
    if qual == "beyond":
        return f"{dist_prefix}BEYOND {asset_text}"
    if qual == "approach":
        return f"{dist_prefix}ON THE APPROACH TO {asset_text}"
    if qual == "clear_of":
        return f"CLEAR OF {asset_text}"
    if qual == "buffer":
        if "buffer" in asset_text.lower():
            return f"{dist_prefix}{asset_text}"
        return f"{dist_prefix}the buffer stops at {asset_text}"
    return f"{dist_prefix}{asset_text}"


def _format_won_asset_phrase(spec: dict[str, Any]) -> str:
    """Format a single From/To limit point into authentic UK WON wording."""
    raw_lbl = (spec.get("label") or "").strip()
    atype = (spec.get("asset_type") or "").lower()
    qual = (spec.get("qualifier") or "at").lower()
    dist = spec.get("distance_meters")

    # Strip internal TPS prefixes like "SIG: " or "PTS: " for clean WON prose
    clean = re.sub(r"^(?:SIG|PTS|SIGNAL|POINTS)\s*:\s*", "", raw_lbl, flags=re.IGNORECASE).strip()
    if not clean:
        clean = "limit"

    lower_clean = clean.lower()
    is_buf_lbl = lower_clean.startswith(("signal ", "buffer", "the buffer", "ubs:", "dbs:", "ubs ", "dbs "))
    if atype == "signal" and not is_buf_lbl:
        asset_text = f"Signal {clean}"
    elif atype == "points" and "point" not in lower_clean:
        asset_text = f"No. {clean} points"
    else:
        asset_text = clean

    return _apply_won_qualifier(asset_text, qual, dist)


def _format_won_limit_side(
    specs: list[dict[str, Any]],
    station_names: Optional[dict[str, str]] = None,
) -> str:
    """Format a list of From or To limits, grouping platform buffers at the same station."""
    if not specs:
        return "TBC"
    stn_map = station_names or {}
    phrases: list[str] = []
    # Group platform-buffer specs by (station_code, qualifier, distance_meters) preserving order
    grouped_plats: dict[tuple[str, str, Optional[int]], list[str]] = {}
    group_order: list[tuple[str, Any]] = []

    for spec in specs:
        raw_lbl = (spec.get("label") or "").strip()
        clean = re.sub(r"^(?:SIG|PTS|SIGNAL|POINTS)\s*:\s*", "", raw_lbl, flags=re.IGNORECASE).strip()
        pm = _PLATFORM_LABEL_RE.match(clean)
        if pm:
            plat_num = pm.group(1).upper()
            stn_code = pm.group(2).upper()
            qual = (spec.get("qualifier") or "at").lower()
            dist = spec.get("distance_meters")
            gkey = (stn_code, qual, int(dist) if dist is not None else None)
            if gkey not in grouped_plats:
                grouped_plats[gkey] = []
                group_order.append(("plat", gkey))
            if plat_num not in grouped_plats[gkey]:
                grouped_plats[gkey].append(plat_num)
        else:
            group_order.append(("raw", spec))

    for kind, item in group_order:
        if kind == "plat":
            stn_code, qual, dist = item
            plats = sorted(grouped_plats[item], key=_plat_sort_key)
            stn_label = stn_map.get(stn_code) or stn_code
            noun = "Platforms" if len(plats) > 1 else "Platform"
            asset_text = f"Buffers {noun} {', '.join(plats)} {stn_label}"
            phrases.append(_apply_won_qualifier(asset_text, qual, dist))
        else:
            phrases.append(_format_won_asset_phrase(item))

    return _join_won_phrases(phrases)


def _join_won_phrases(phrases: list[str]) -> str:
    """Join one or more WON endpoint phrases grammatically."""
    if not phrases:
        return "TBC"
    if len(phrases) == 1:
        return phrases[0]
    return ", ".join(phrases[:-1]) + f" and {phrases[-1]}"


def extract_won_station_codes(possession: dict[str, Any]) -> list[str]:
    """Return distinct station abbreviations referenced by platform-buffer labels."""
    codes: set[str] = set()
    raw_lines = possession.get("lines") or []
    line_entries = raw_lines if isinstance(raw_lines, list) and raw_lines else [possession]
    for ln in line_entries:
        for side in ("from", "to"):
            for spec in _extract_limit_specs(ln, side):
                raw_lbl = (spec.get("label") or "").strip()
                clean = re.sub(r"^(?:SIG|PTS|SIGNAL|POINTS)\s*:\s*", "", raw_lbl, flags=re.IGNORECASE).strip()
                pm = _PLATFORM_LABEL_RE.match(clean)
                if pm:
                    codes.add(pm.group(2).upper())
    return sorted(codes)


def _collect_way_points_by_line(possession: dict[str, Any]) -> dict[str, list[tuple[float, float]]]:
    """Collect coordinate points grouped by ``line_name`` from stored TPS (or NWR) geometry."""
    for geom_key in ("tps_geometry", "nwr_geometry"):
        ways = (possession.get(geom_key) or {}).get("ways") or []
        by_name: dict[str, list[tuple[float, float]]] = {}
        for way in ways:
            lname = (way.get("line_name") or "").strip()
            if not lname:
                continue
            coords = way.get("coords") or []
            if coords:
                by_name.setdefault(lname, []).extend(
                    (float(pt[0]), float(pt[1])) for pt in coords if len(pt) >= 2
                )
        if by_name:
            return by_name
    return {}


def _assign_isolated_to_main_lines(
    possession: dict[str, Any],
    main_lines: list[dict[str, Any]],
    isolated_lines: list[dict[str, Any]],
) -> dict[int, list[str]]:
    """Assign each auto-included isolated line to its closest main line heading."""
    assigned: dict[int, list[str]] = {i: [] for i in range(len(main_lines))}
    if not main_lines or not isolated_lines:
        return assigned

    by_name = _collect_way_points_by_line(possession) if len(main_lines) > 1 else {}
    main_pts = [
        by_name.get((ln.get("line_name") or "").strip(), [])
        for ln in main_lines
    ]

    for iso in isolated_lines:
        raw_name = (iso.get("line_name") or "").strip()
        if not raw_name:
            continue
        target_idx = 0
        if len(main_lines) > 1 and by_name:
            ipts = by_name.get(raw_name, [])
            if ipts:
                best_dist = float("inf")
                for m_idx, mpts in enumerate(main_pts):
                    if not mpts:
                        continue
                    dist = min(math.hypot(a[0] - b[0], a[1] - b[1]) for a in ipts for b in mpts)
                    if dist < best_dist:
                        best_dist = dist
                        target_idx = m_idx
        upper_name = raw_name.upper()
        if upper_name not in assigned[target_idx]:
            assigned[target_idx].append(upper_name)

    return assigned


def _resolve_won_line_heading(
    ln: dict[str, Any],
    idx: int,
    line_entries: list[dict[str, Any]],
    possession: dict[str, Any],
    nwr_ways: list[dict[str, Any]],
) -> str:
    """Resolve a clean uppercase WON line heading for a single possession line entry."""
    _tid_prefix_names = {
        "11": "UP FAST", "12": "UP SLOW", "13": "UP GOODS", "14": "UP SINGLE", "15": "UP LOOP",
        "21": "DOWN FAST", "22": "DOWN SLOW", "23": "DOWN GOODS", "24": "DOWN SINGLE", "25": "DOWN LOOP",
        "31": "REVERSIBLE FAST", "32": "REVERSIBLE SLOW", "34": "SINGLE",
    }
    raw_name = (ln.get("line_name") or "").strip()
    if not raw_name and len(line_entries) == 1:
        raw_name = (possession.get("lines_blocked") or "").strip()
    if not raw_name and nwr_ways:
        first_tid = str(nwr_ways[0].get("track_id") or "")
        raw_name = _tid_prefix_names.get(first_tid[:2], "")
    if not raw_name:
        raw_name = f"LINE {idx + 1}"
    heading = raw_name.upper()
    if not ln.get("is_isolated") and not any(
        tok in heading for tok in ("LINE", "PLATFORM", "LOOP", "SIDING", "ROAD", "TRACK")
    ):
        heading = f"{heading} LINE"
    return heading


def _collect_group_limit_specs(
    keys: list[str],
    side: str,
    line_entries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Collect deduplicated limit specs for a WON merge group from ``'<line_idx>:<side>:<pt_idx>'`` keys."""
    specs: list[dict[str, Any]] = []
    seen_ids: set[tuple[Any, Any, Any, Any]] = set()
    for raw_key in keys:
        parts = str(raw_key).split(":")
        if len(parts) != 3 or parts[1] != side:
            continue
        try:
            l_idx, p_idx = int(parts[0]), int(parts[2])
        except ValueError:
            continue
        if not 0 <= l_idx < len(line_entries):
            continue
        side_specs = _extract_limit_specs(line_entries[l_idx], side)
        if not 0 <= p_idx < len(side_specs):
            continue
        spec = side_specs[p_idx]
        dedup_key = (
            spec.get("asset_type"),
            spec.get("asset_id") if spec.get("asset_id") is not None else (spec.get("label") or "").strip().upper(),
            (spec.get("qualifier") or "at").lower(),
            spec.get("distance_meters"),
        )
        if dedup_key not in seen_ids:
            seen_ids.add(dedup_key)
            specs.append(spec)
    return specs


def _format_won_custom_group(
    group: dict[str, Any],
    line_entries: list[dict[str, Any]],
    possession: dict[str, Any],
    nwr_ways: list[dict[str, Any]],
    station_names: Optional[dict[str, str]],
    line_width: int,
) -> Optional[str]:
    """Format a single user-configured merged WON entry block."""
    raw_indices = group.get("line_indices") or []
    valid_indices = [int(i) for i in raw_indices if isinstance(i, int) and 0 <= i < len(line_entries)]
    override = (group.get("heading_override") or "").strip().upper()
    if override:
        heading = override
    elif valid_indices:
        names: list[str] = []
        for l_idx in valid_indices:
            lbl = _resolve_won_line_heading(line_entries[l_idx], l_idx, line_entries, possession, nwr_ways)
            if lbl not in names:
                names.append(lbl)
        heading = ", ".join(names)
    else:
        return None

    from_specs = _collect_group_limit_specs(group.get("from_limit_keys") or [], "from", line_entries)
    to_specs = _collect_group_limit_specs(group.get("to_limit_keys") or [], "to", line_entries)
    from_str = _format_won_limit_side(from_specs, station_names)
    to_str = _format_won_limit_side(to_specs, station_names)
    sentence = f"Between {from_str} and {to_str}."
    wrapped = textwrap.fill(sentence, width=line_width)
    return f"{heading}:\n{wrapped}"


def format_possession_won_text(
    possession: dict[str, Any],
    include_header: bool = True,
    line_width: int = 74,
    station_names: Optional[dict[str, str]] = None,
    won_config: Optional[dict[str, Any]] = None,
) -> str:
    """Format a saved Engineers' Possession into Weekly Operating Notice (WON) text."""
    blocks: list[str] = []

    if include_header:
        hdr_lines: list[str] = []
        title = (possession.get("title") or "ENGINEERS' POSSESSION").strip().upper()
        won_ref = (possession.get("won_ref") or "").strip()
        hdr_lines.append(f"{won_ref} — {title}" if won_ref else title)
        window_parts = [p for p in ((possession.get("start_dt") or "").strip(), (possession.get("end_dt") or "").strip()) if p]
        if window_parts:
            hdr_lines.append(f"Timing: {' to '.join(window_parts)}")
        meta_parts: list[str] = []
        if (possession.get("picop_name") or "").strip():
            meta_parts.append(f"PICOP: {possession['picop_name'].strip()}")
        if (possession.get("ole_isolation") or "").strip() and possession["ole_isolation"] != "N/A":
            meta_parts.append(f"OLE: {possession['ole_isolation'].strip()}")
        if meta_parts:
            hdr_lines.append(" | ".join(meta_parts))
        blocks.append("\n".join(hdr_lines))

    raw_lines = possession.get("lines") or []
    line_entries = raw_lines if isinstance(raw_lines, list) and raw_lines else [possession]
    nwr_ways = (possession.get("nwr_geometry") or {}).get("ways") or []

    effective_cfg = won_config if won_config is not None else (possession.get("render_style") or {}).get("won_config")
    cfg_mode = (effective_cfg.get("mode") or "separate").lower() if isinstance(effective_cfg, dict) else "separate"
    cfg_groups = effective_cfg.get("groups") if isinstance(effective_cfg, dict) else None

    if cfg_mode in ("merge_all", "custom") and isinstance(cfg_groups, list) and cfg_groups:
        for grp in cfg_groups:
            if not isinstance(grp, dict):
                continue
            blk = _format_won_custom_group(grp, line_entries, possession, nwr_ways, station_names, line_width)
            if blk:
                blocks.append(blk)
    else:
        # Fold auto-included isolated tracks (e.g. Platform 1, Up Bay Siding) into the
        # adjacent main line heading rather than emitting verbose internal points/buffer blocks.
        main_lines = [ln for ln in line_entries if not ln.get("is_isolated")]
        isolated_lines = [ln for ln in line_entries if ln.get("is_isolated")]
        isolated_by_main = _assign_isolated_to_main_lines(possession, main_lines, isolated_lines)
        render_lines = main_lines if main_lines else line_entries

        for idx, ln in enumerate(render_lines):
            heading = _resolve_won_line_heading(ln, idx, line_entries, possession, nwr_ways)
            attached_iso = isolated_by_main.get(idx) if main_lines else None
            if attached_iso:
                heading = ", ".join([heading, *attached_iso])

            from_specs = _extract_limit_specs(ln, "from")
            to_specs = _extract_limit_specs(ln, "to")
            from_str = _format_won_limit_side(from_specs, station_names)
            to_str = _format_won_limit_side(to_specs, station_names)

            sentence = f"Between {from_str} and {to_str}."
            wrapped = textwrap.fill(sentence, width=line_width)
            blocks.append(f"{heading}:\n{wrapped}")

    if include_header and (possession.get("notes") or "").strip():
        notes_wrapped = textwrap.fill(f"Notes: {possession['notes'].strip()}", width=line_width)
        blocks.append(notes_wrapped)

    return "\n\n".join(blocks) + "\n"

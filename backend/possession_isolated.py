"""Isolated-track graph-cut detection and TPS track-segment picking for possessions.

Provides two TPS corridor graph analyzers:
  1. ``detect_isolated_possession_tracks``: removes a possession's blocked TPS
     nodes from the local track graph and flood-fills adjacent bounded components
     (platforms, goods lines, loops, dead-end bays/sidings) whose connections are
     completely enclosed by the possession, expanding plain-node endpoints to
     the nearest real protecting signal, points, or buffer stop.
  2. ``find_tps_segment_at_point``: resolves the selectable TPS track segment
     under a cursor coordinate between its nearest real signals, points, or
     buffer stops for the interactive "+ Pick Track" UI mode.
"""

from collections import deque
import math
import re
from typing import Any, Optional


def _dist2_point_to_segment(
    px: float,
    py: float,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
) -> float:
    """Return squared Euclidean distance from ``(px, py)`` to segment ``(x0, y0)-(x1, y1)``."""
    dx, dy = x1 - x0, y1 - y0
    l2 = dx * dx + dy * dy
    if l2 <= 1e-12:
        return (px - x0) ** 2 + (py - y0) ** 2
    t = max(0.0, min(1.0, ((px - x0) * dx + (py - y0) * dy) / l2))
    proj_x, proj_y = x0 + t * dx, y0 + t * dy
    return (px - proj_x) ** 2 + (py - proj_y) ** 2


def friendly_track_label(st_rows: list[dict[str, Any]], fallback: str) -> str:
    """Derive a clean human-readable line designation from TPS ``station_tracks`` rows."""
    for r in st_rows:
        name = (r.get("name") or "").strip().upper()
        longn = (r.get("longname") or "").strip().upper()
        pm = re.match(r"^(?:[UD]-)?(\d+[A-Z]?)$", name)
        if pm and longn.isdigit():
            return f"Platform {pm.group(1)}"
    for r in st_rows:
        name = (r.get("name") or "").strip().upper()
        longn = (r.get("longname") or "").strip().upper()
        if "UDG" in name or longn == "UDG":
            return "Up & Down Goods Line"
        if re.search(r"(?:^|-)UGL?$|(?:^|-)UG$", name) or longn in ("UG", "UGL"):
            return "Up Goods Line"
        if re.search(r"(?:^|-)DGL?$|(?:^|-)DG$", name) or longn in ("DG", "DGL"):
            return "Down Goods Line"
        if "GOODS" in name or "FREIGHT" in name:
            return "Goods Line"
        if "BAY" in name:
            return "Bay Platform"
        if "SDG" in name or "SIDING" in name:
            return "Siding"
        if "LOOP" in name or "UL" in name or "DL" in name:
            return "Loop Line"
        if "DEP" in name or "ARR" in name:
            return "Depot / Arrival Siding"
    return fallback


_friendly_track_label = friendly_track_label


def _canonical_through_track_key(st_row: dict[str, Any]) -> Optional[str]:
    """Return a grouping key for named through-tracks (platforms, goods lines, loops), else None."""
    name = (st_row.get("name") or "").strip().upper()
    longn = (st_row.get("longname") or "").strip().upper()
    if any(tok in name for tok in ("SDG", "SIDING", "DEP", "ARR", "BAY")):
        return None
    pm = re.match(r"^(?:[UDE]-)?(\d+[A-Z]?)$", name)
    if pm and longn.isdigit():
        return f"PLAT:{pm.group(1)}"
    if "UDG" in name or longn == "UDG":
        return "GOODS:UDG"
    if re.search(r"(?:^|-)UGL?$|(?:^|-)UG$", name) or longn in ("UG", "UGL"):
        return "GOODS:UG"
    if re.search(r"(?:^|-)DGL?$|(?:^|-)DG$", name) or longn in ("DG", "DGL"):
        return "GOODS:DG"
    if "GOODS" in name or "LOOP" in name:
        return f"TRACK:{re.sub(r'^[UDE]-', '', name)}"
    return None


def _is_valid_possession_limit_signal(sig: dict[str, Any]) -> bool:
    """Return True if a ``signals`` row is a real protecting signal, points, or buffer stop.

    Excludes TPS station stopping-point markers (``interlocking_sys_id == 1``)
    unless explicitly marked as a buffer stop, signal, or points.
    """
    nm_u = (sig.get("name") or "").strip().upper()
    sys_id = sig.get("interlocking_sys_id")
    if bool(sig.get("bumper")) or sys_id in (2, 15, 16):
        return True
    if nm_u.startswith(("POINT", "SIG:", "SIG ", "UBS:", "DBS:")) or "BUFFER" in nm_u:
        return True
    if sys_id == 1:
        return False
    return bool(nm_u)


def _pick_track_group_endpoints(
    group_nodes: set[int],
    comp: set[int],
    touch_blocked: set[int],
    adj: dict[int, dict[int, float]],
    node_xy: dict[int, tuple[float, float]],
    sig_by_node: dict[int, dict[str, Any]],
) -> tuple[int, int]:
    """Pick the two farthest endpoints of a named track group inside ``comp``.

    Whenever an endpoint is a plain track node (not a signal, points, or buffer),
    expands outward via BFS inside ``comp | touch_blocked`` to the nearest real
    signal, points, or buffer stop.
    """
    pts = [n for n in group_nodes if n in node_xy]
    if len(pts) < 2:
        lst = sorted(group_nodes)
        return lst[0], lst[-1]

    best_pair = (pts[0], pts[1])
    best_d2 = -1.0
    for i, a in enumerate(pts):
        ax, ay = node_xy[a]
        for b in pts[i + 1 :]:
            bx, by = node_xy[b]
            d2 = (bx - ax) ** 2 + (by - ay) ** 2
            if d2 > best_d2:
                best_d2 = d2
                best_pair = (a, b)

    allowed = comp | touch_blocked

    def _expand_to_limit(end_nid: int, other_nid: int) -> int:
        if end_nid in sig_by_node:
            return end_nid
        q: deque[tuple[int, int]] = deque([(end_nid, 0)])
        seen = {end_nid, other_nid}
        fallback_touch: Optional[int] = None
        while q:
            curr, depth = q.popleft()
            if depth >= 12:
                continue
            nbs = [v for v in adj.get(curr, {}) if v in allowed and v not in seen]
            nbs.sort(key=lambda v: (1 if v in group_nodes else 0, 1 if v in touch_blocked else 0))
            for nxt in nbs:
                seen.add(nxt)
                if nxt in sig_by_node:
                    if nxt in comp:
                        return nxt
                    if fallback_touch is None:
                        fallback_touch = nxt
                elif nxt in comp:
                    q.append((nxt, depth + 1))
        return fallback_touch if fallback_touch is not None else end_nid

    n_a, n_b = best_pair
    exp_a = _expand_to_limit(n_a, n_b)
    exp_b = _expand_to_limit(n_b, exp_a)
    return exp_a, exp_b


def _asset_limit_for_node(
    node_id: int,
    sig_by_node: dict[int, dict[str, Any]],
    default_qualifier: str = "at",
) -> dict[str, Any]:
    """Build a From/To limit point dict from the best signal/points asset at ``node_id``."""
    sig = sig_by_node.get(node_id)
    if sig:
        is_pts = (
            sig.get("interlocking_sys_id") in (15, 16)
            or (sig.get("name") or "").upper().startswith("POINT")
        )
        return {
            "asset_type": "points" if is_pts else "signal",
            "asset_id": int(sig["pk"]),
            "label": (sig.get("name") or sig.get("master_name") or f"Node #{node_id}").strip(),
            "qualifier": default_qualifier,
            "distance_meters": None,
        }
    return {
        "asset_type": "node",
        "asset_id": int(node_id),
        "label": f"Node #{node_id}",
        "qualifier": default_qualifier,
        "distance_meters": None,
    }


def _extract_trapped_component_suggestions(
    cur: Any,
    comp: set[int],
    touch_blocked: set[int],
    adj: dict[int, dict[int, float]],
    node_xy: dict[int, tuple[float, float]],
) -> list[dict[str, Any]]:
    """Convert a trapped TPS node component into ready-to-add possession line suggestions."""
    all_nids = list(comp | touch_blocked)
    cur.execute(
        """
        SELECT pk, name, master_name, interlocking_sys_id, bumper, start_node_id, end_node_id, point_node_id
        FROM signals
        WHERE end_node_id = ANY(%s) OR point_node_id = ANY(%s)
        """,
        (all_nids, all_nids),
    )
    sig_rows = cur.fetchall()
    sig_by_node: dict[int, dict[str, Any]] = {}
    buffer_sigs: list[tuple[int, dict[str, Any]]] = []

    for s in sig_rows:
        if not _is_valid_possession_limit_signal(s):
            continue
        anchor = s.get("point_node_id") or s.get("end_node_id")
        if anchor is None:
            continue
        anid = int(anchor)
        is_pts = s.get("interlocking_sys_id") in (15, 16) or (s.get("name") or "").upper().startswith("POINT")
        if anid not in sig_by_node or is_pts:
            sig_by_node[anid] = s
        nm_u = (s.get("name") or "").upper()
        is_buf = (
            bool(s.get("bumper"))
            or s.get("interlocking_sys_id") == 2
            or bool(re.search(r"\b(?:BUFFER|UBS|DBS|BAY)\b", nm_u))
        )
        if is_buf and anid in comp:
            buffer_sigs.append((anid, s))

    cur.execute(
        "SELECT DISTINCT name, longname, node_ids FROM station_tracks WHERE node_ids && %s",
        (list(comp),),
    )
    st_rows = cur.fetchall()

    suggestions: list[dict[str, Any]] = []
    seen_pairs: set[tuple[Any, Any]] = set()
    touch_sorted = sorted(touch_blocked)

    # 1. Emit one clean suggestion per distinct named through-track inside comp
    track_groups: dict[str, tuple[list[dict[str, Any]], set[int]]] = {}
    for st in st_rows:
        gkey = _canonical_through_track_key(st)
        if not gkey:
            continue
        in_comp = {int(n) for n in (st.get("node_ids") or []) if int(n) in comp}
        if len(in_comp) < 2:
            continue
        if gkey not in track_groups:
            track_groups[gkey] = ([], set())
        track_groups[gkey][0].append(st)
        track_groups[gkey][1].update(in_comp)

    for gkey in sorted(track_groups):
        g_rows, g_nodes = track_groups[gkey]
        n_from, n_to = _pick_track_group_endpoints(g_nodes, comp, touch_blocked, adj, node_xy, sig_by_node)
        from_lim = _asset_limit_for_node(n_from, sig_by_node, "at")
        to_lim = _asset_limit_for_node(n_to, sig_by_node, "at")
        pkey = (min(str(from_lim["asset_id"]), str(to_lim["asset_id"])), max(str(from_lim["asset_id"]), str(to_lim["asset_id"])))
        if pkey in seen_pairs:
            continue
        seen_pairs.add(pkey)
        line_name = _friendly_track_label(g_rows, "Isolated Loop / Platform")
        suggestions.append(
            {
                "line_name": line_name,
                "is_isolated": True,
                "limit_mode": "signal_points",
                "from_limits": [from_lim],
                "to_limits": [to_lim],
                "reason": "All connections to this line are under possession",
            }
        )

    # Fallback if a 2-ended trapped loop had no named through-track in station_tracks
    if not track_groups and len(touch_sorted) >= 2:
        n_start_b, n_end_b = touch_sorted[0], touch_sorted[-1]
        q_loop: deque[tuple[int, list[int]]] = deque([(n_start_b, [n_start_b])])
        seen_loop = {n_start_b}
        interior_path: list[int] = []
        while q_loop:
            u, path = q_loop.popleft()
            if u == n_end_b and len(path) >= 3:
                interior_path = path[1:-1]
                break
            for v in adj.get(u, {}):
                if v in seen_loop:
                    continue
                if v == n_end_b and u != n_start_b:
                    interior_path = path[1:]
                    q_loop.clear()
                    break
                if v in comp:
                    seen_loop.add(v)
                    q_loop.append((v, path + [v]))

        sig_interior = [n for n in interior_path if n in sig_by_node]
        if len(sig_interior) >= 2:
            n_from, n_to = sig_interior[0], sig_interior[-1]
        elif len(interior_path) >= 2:
            n_from, n_to = interior_path[0], interior_path[-1]
        else:
            n_from, n_to = n_start_b, n_end_b

        from_lim = _asset_limit_for_node(n_from, sig_by_node, "at")
        to_lim = _asset_limit_for_node(n_to, sig_by_node, "at")
        line_name = _friendly_track_label(st_rows, "Isolated Loop / Platform")
        pkey = (min(str(from_lim["asset_id"]), str(to_lim["asset_id"])), max(str(from_lim["asset_id"]), str(to_lim["asset_id"])))
        seen_pairs.add(pkey)
        suggestions.append(
            {
                "line_name": line_name,
                "is_isolated": True,
                "limit_mode": "signal_points",
                "from_limits": [from_lim],
                "to_limits": [to_lim],
                "reason": "All connections to this line are under possession",
            }
        )

    # 2. Trapped dead-end bays / sidings terminating at buffer stops inside the component
    seen_buf_nodes: set[int] = set()
    for buf_nid, buf_sig in buffer_sigs:
        if buf_nid in seen_buf_nodes:
            continue
        seen_buf_nodes.add(buf_nid)
        q: deque[tuple[int, list[int]]] = deque([(buf_nid, [buf_nid])])
        seen_walk = {buf_nid}
        anchor_nid: Optional[int] = None
        spur_nodes: list[int] = [buf_nid]
        while q:
            u, path = q.popleft()
            if u != buf_nid and (u in touch_blocked or (u in sig_by_node and sig_by_node[u].get("interlocking_sys_id") in (15, 16))):
                anchor_nid = u
                spur_nodes = path
                break
            for v in adj.get(u, {}):
                if v not in seen_walk and (v in comp or v in touch_blocked):
                    seen_walk.add(v)
                    q.append((v, path + [v]))

        if anchor_nid is None and touch_sorted:
            anchor_nid = touch_sorted[0]
        if anchor_nid is None:
            continue

        from_lim = _asset_limit_for_node(anchor_nid, sig_by_node, "at")
        buf_label = (buf_sig.get("name") or buf_sig.get("master_name") or f"Buffer #{buf_nid}").strip()
        to_lim = {
            "asset_type": "signal",
            "asset_id": int(buf_sig["pk"]),
            "label": buf_label,
            "qualifier": "buffer",
            "distance_meters": None,
        }
        pkey = (from_lim["asset_id"], to_lim["asset_id"])
        if pkey in seen_pairs:
            continue
        seen_pairs.add(pkey)

        spur_set = {n for n in spur_nodes if n != anchor_nid}
        spur_sts = [r for r in st_rows if spur_set & set(r.get("node_ids") or [])]
        if "UBS" in buf_label.upper():
            default_name = "Up Bay Siding"
        elif "DBS" in buf_label.upper():
            default_name = "Down Bay Siding"
        else:
            default_name = "Siding"
        line_name = _friendly_track_label(spur_sts, default_name)
        suggestions.append(
            {
                "line_name": line_name,
                "is_isolated": True,
                "limit_mode": "signal_points",
                "from_limits": [from_lim],
                "to_limits": [to_lim],
                "reason": "Dead-end siding/bay isolated by this possession",
            }
        )

    return suggestions


def detect_isolated_possession_tracks(
    cur: Any,
    blocked_tps_ways: list[dict[str, Any]],
    max_comp_nodes: int = 120,
    max_comp_len_m: float = 5000.0,
) -> list[dict[str, Any]]:
    """Detect tracks (bays, sidings, platforms, loops) completely isolated by a possession.

    Removes the possession's blocked TPS nodes from the local corridor graph and
    flood-fills each adjacent unblocked component. Any bounded component whose
    entire boundary connects only to ``blocked_nodes`` (no escape to the open
    network) is converted into ready-to-add line suggestions.
    """
    if not blocked_tps_ways:
        return []

    blocked_xy: set[tuple[float, float]] = set()
    min_x, min_y = float("inf"), float("inf")
    max_x, max_y = float("-inf"), float("-inf")
    for w in blocked_tps_ways:
        for pt in w.get("coords") or []:
            if len(pt) < 2:
                continue
            rx, ry = round(float(pt[0]), 1), round(float(pt[1]), 1)
            blocked_xy.add((rx, ry))
            min_x, max_x = min(min_x, rx), max(max_x, rx)
            min_y, max_y = min(min_y, ry), max(max_y, ry)

    if len(blocked_xy) < 2 or min_x == float("inf"):
        return []

    pad = 250.0
    cur.execute(
        """
        SELECT start_node_id, end_node_id, x0, y0, x1, y1, length
        FROM edges
        WHERE max_x >= %s AND min_x <= %s AND max_y >= %s AND min_y <= %s
        """,
        (min_x - pad, max_x + pad, min_y - pad, max_y + pad),
    )
    rows = cur.fetchall()
    if not rows:
        return []

    adj: dict[int, dict[int, float]] = {}
    node_xy: dict[int, tuple[float, float]] = {}
    blocked_nodes: set[int] = set()
    for r in rows:
        a, b = r.get("start_node_id"), r.get("end_node_id")
        if a is None or b is None or r.get("x0") is None or r.get("x1") is None:
            continue
        ia, ib = int(a), int(b)
        p0 = (round(float(r["x0"]), 1), round(float(r["y0"]), 1))
        p1 = (round(float(r["x1"]), 1), round(float(r["y1"]), 1))
        elen = float(r.get("length") or 0.0)
        adj.setdefault(ia, {})[ib] = elen
        adj.setdefault(ib, {})[ia] = elen
        node_xy[ia] = p0
        node_xy[ib] = p1
        if p0 in blocked_xy:
            blocked_nodes.add(ia)
        if p1 in blocked_xy:
            blocked_nodes.add(ib)

    if not blocked_nodes:
        return []

    visited: set[int] = set(blocked_nodes)
    suggestions: list[dict[str, Any]] = []
    esc_min_x, esc_max_x = min_x - pad + 20.0, max_x + pad - 20.0
    esc_min_y, esc_max_y = min_y - pad + 20.0, max_y + pad - 20.0

    for bn in sorted(blocked_nodes):
        for nb in adj.get(bn, {}):
            if nb in visited:
                continue
            comp: set[int] = {nb}
            q: deque[int] = deque([nb])
            visited.add(nb)
            touch_blocked: set[int] = {bn}
            escaped = False
            total_len = 0.0
            seen_e: set[tuple[int, int]] = set()

            while q:
                u = q.popleft()
                if len(comp) > max_comp_nodes:
                    escaped = True
                    break
                for v, el in adj.get(u, {}).items():
                    ek = (u, v) if u <= v else (v, u)
                    if ek not in seen_e:
                        seen_e.add(ek)
                        total_len += el
                    if v in blocked_nodes:
                        touch_blocked.add(v)
                    elif v not in comp:
                        vx, vy = node_xy[v]
                        if vx < esc_min_x or vx > esc_max_x or vy < esc_min_y or vy > esc_max_y:
                            escaped = True
                            break
                        comp.add(v)
                        visited.add(v)
                        q.append(v)
                if escaped:
                    break

            if not escaped and total_len <= max_comp_len_m and len(comp) >= 2:
                suggestions.extend(_extract_trapped_component_suggestions(cur, comp, touch_blocked, adj, node_xy))

    return suggestions


def _walk_tps_to_limit(
    start_nid: int,
    prev_nid: int,
    adj: dict[int, dict[int, tuple[float, float]]],
    node_xy: dict[int, tuple[float, float]],
    node_limits: dict[int, dict[str, Any]],
    max_hops: int = 24,
) -> tuple[dict[str, Any], list[list[float]]]:
    """Walk straight along TPS edges from ``start_nid`` away from ``prev_nid`` to a limit asset."""
    walked_coords: list[list[float]] = []
    cur_nid = start_nid
    prv_nid = prev_nid
    visited: set[int] = {prev_nid, start_nid}

    for _ in range(max_hops):
        if cur_nid in node_limits:
            return node_limits[cur_nid], walked_coords
        nbs = [nb for nb in adj.get(cur_nid, {}) if nb not in visited]
        if not nbs:
            break
        px, py = node_xy[prv_nid]
        cx, cy = node_xy[cur_nid]
        in_dx, in_dy = cx - px, cy - py
        in_norm = math.hypot(in_dx, in_dy) or 1.0
        best_nb = nbs[0]
        best_dot = -2.0
        for nb in nbs:
            nx, ny = node_xy[nb]
            out_dx, out_dy = nx - cx, ny - cy
            out_norm = math.hypot(out_dx, out_dy) or 1.0
            dot = (in_dx * out_dx + in_dy * out_dy) / (in_norm * out_norm)
            if dot > best_dot:
                best_dot = dot
                best_nb = nb
        visited.add(best_nb)
        nx, ny = node_xy[best_nb]
        walked_coords.append([nx, ny])
        prv_nid, cur_nid = cur_nid, best_nb

    if cur_nid in node_limits:
        return node_limits[cur_nid], walked_coords
    return {
        "asset_type": "node",
        "asset_id": cur_nid,
        "label": f"Node #{cur_nid}",
        "qualifier": "at",
    }, walked_coords


def find_tps_segment_at_point(
    cur: Any,
    wx: float,
    wy: float,
    max_dist: float = 18.0,
) -> Optional[dict[str, Any]]:
    """Find the TPS track segment between nearest signals/points/buffers under ``(wx, wy)``."""
    pad = 600.0
    cur.execute(
        """
        SELECT start_node_id, end_node_id, x0, y0, x1, y1
        FROM edges
        WHERE max_x >= %s AND min_x <= %s AND max_y >= %s AND min_y <= %s
        """,
        (wx - pad, wx + pad, wy - pad, wy + pad),
    )
    edge_rows = cur.fetchall()
    if not edge_rows:
        return None

    adj: dict[int, dict[int, tuple[float, float]]] = {}
    node_xy: dict[int, tuple[float, float]] = {}
    best_edge: Optional[tuple[int, int]] = None
    best_d2 = max_dist * max_dist

    for r in edge_rows:
        if r["x0"] is None or r["x1"] is None:
            continue
        u, v = int(r["start_node_id"]), int(r["end_node_id"])
        p0, p1 = (float(r["x0"]), float(r["y0"])), (float(r["x1"]), float(r["y1"]))
        node_xy[u] = p0
        node_xy[v] = p1
        adj.setdefault(u, {})[v] = p1
        adj.setdefault(v, {})[u] = p0
        d2 = _dist2_point_to_segment(wx, wy, p0[0], p0[1], p1[0], p1[1])
        if d2 < best_d2:
            best_d2 = d2
            best_edge = (u, v)

    if best_edge is None:
        return None

    all_nids = list(node_xy.keys())
    cur.execute(
        """
        SELECT pk, name, master_name, interlocking_sys_id, bumper,
               start_node_id, end_node_id, point_node_id
        FROM signals
        WHERE start_node_id = ANY(%s) OR end_node_id = ANY(%s) OR point_node_id = ANY(%s)
        """,
        (all_nids, all_nids, all_nids),
    )
    node_limits: dict[int, dict[str, Any]] = {}
    for sig in cur.fetchall():
        if not _is_valid_possession_limit_signal(sig):
            continue
        is_pts = sig.get("interlocking_sys_id") in (15, 16)
        raw_lbl = (sig.get("name") or sig.get("master_name") or f"#{sig['pk']}").strip()
        is_buf = bool(sig.get("bumper")) or sig.get("interlocking_sys_id") == 2 or any(
            tok in raw_lbl.upper() for tok in ("BUFFER", "UBS", "DBS")
        )
        spec = {
            "asset_type": "points" if is_pts else "signal",
            "asset_id": int(sig["pk"]),
            "label": raw_lbl,
            "qualifier": "buffer" if is_buf else "at",
        }
        for col in ("point_node_id", "end_node_id", "start_node_id"):
            snid = sig.get(col)
            if snid is not None and int(snid) in node_xy:
                nid = int(snid)
                if nid not in node_limits or is_pts or is_buf:
                    node_limits[nid] = spec
                break

    u, v = best_edge
    lim_u, coords_u = _walk_tps_to_limit(u, v, adj, node_xy, node_limits)
    lim_v, coords_v = _walk_tps_to_limit(v, u, adj, node_xy, node_limits)

    full_coords = list(reversed(coords_u)) + [list(node_xy[u]), list(node_xy[v])] + coords_v
    key_a = f"{lim_u['asset_type']}:{lim_u['asset_id']}"
    key_b = f"{lim_v['asset_type']}:{lim_v['asset_id']}"
    seg_key = f"{key_a}|{key_b}" if key_a <= key_b else f"{key_b}|{key_a}"

    return {
        "key": seg_key,
        "from_limit": lim_u,
        "to_limit": lim_v,
        "label": f"{lim_u['label']} → {lim_v['label']}",
        "tps_coords": full_coords,
    }


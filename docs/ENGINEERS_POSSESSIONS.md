# Engineers' Possessions (PICOP / T3), Worksites & WON Export

This document describes the architecture, routing algorithms, isolated-track analysis, interactive TPS track picking, and Weekly Operating Notice (WON) export/merge system in the Network Rail Explorer.

---

## 1. Architecture Overview

| Layer | File(s) | Responsibility |
| --- | --- | --- |
| **API Router** | `backend/routers/possessions.py` | FastAPI CRUD endpoints for possessions & worksites, per-possession style updates, TPS segment lookup, and WON preview/export/persistence. |
| **Geometry & WON Engine** | `backend/possessions.py` | Endpoint resolution, multi-line / multi-From-To / `extra_segments` union & deduplication, and UK WON Section B text formatting (including merged custom groups). |
| **Track-Graph Routing** | `backend/possession_routing.py` | Direction-aware straight-route Dijkstra over TPS `edges` and NWR `nwr_track_centrelines`, plus TPS & two-pass NWR internal crossover highlighting. |
| **Isolated & Segment Graph Analysis** | `backend/possession_isolated.py` | Post-save isolated-track graph-cut detection (flood-fill, per-track splitting, outward BFS limit expansion) and cursor-based TPS segment resolution (`find_tps_segment_at_point`). |
| **Canvas Renderer** | `backend/static/js/render-possessions.js` | Draws ticked possessions, per-possession styles (dashed/solid/dotted/double, thickness, halo, PLB labels), inner worksites, isolated hover previews, and `+ Pick Track` overlays on TPS & NWR canvases. |
| **Possessions Drawer UI** | `backend/static/js/possessions-ui.js` | Drawer list, visibility checkboxes, style customizer, multi-line create/edit form, worksite form, and post-save isolated-track prompt. |
| **Batch Pre-Select Staging** | `backend/static/js/possessions-staging.js` | Multi-select signals/points/buffers (`🎯 Pre-Select` / `Shift+Click`) into a Staged Limits tray with one-click `→ From` / `→ To` line assignment. |
| **Interactive Track Picker** | `backend/static/js/possessions-track-pick.js` | TPS Schematic hover-highlight and click-to-toggle `+ Pick Track` workflow (`GET /api/possessions/tps-segment`). |
| **WON Modal & Merge Builder** | `backend/static/js/possessions-won.js` | WON Export modal with Separate / Merge All / Custom Groups layout modes, line ordering, custom heading overrides, blocking-point tick boxes, and layout persistence. |

---

## 2. Track-Graph Routing & Crossovers

1. **Straight-Route Dijkstra (TPS & NWR)**:
   - Disallows physically impossible reversals (`cos(angle) < -0.15`) and heavily penalizes diverging turnouts/crossovers (`_TPS_CROSSOVER_PENALTY`, `_NWR_CROSSOVER_TRACK_PENALTY`, `_NWR_DIVERGING_ANGLE_PENALTY`, `_NWR_TRACK_CHANGE_PENALTY`) so routes stay on the intended through-road.
   - Supports multi-From / multi-To fan-in & fan-out per line entry, deduplicating shared trunk edges/centrelines.
   - Preserves `0m 00ch` dead-end terminus buffers and stitches `NULL`-node ELR boundaries cleanly on NWR.
2. **Internal Crossovers**:
   - **TPS (`find_tps_internal_crossovers`)**: Includes short unblocked edges / degree-2 chains whose both ends land on blocked nodes.
   - **NWR (`find_nwr_internal_crossovers`)**: Two-pass algorithm:
     - *Pass 1*: Extends clipped `is_isolated` centrelines whose unclipped end lands on another blocked line and registers the full centreline into `way_boxes`.
     - *Pass 2*: Includes crossovers (`*7xx`) and short connecting leads (`<= 150m`) whose both ends lie on `way_boxes`.

---

## 3. Isolated Track Detection & Real-Limit Expansion

After creating or updating a possession (`POST /api/possessions`, `PUT /api/possessions/{id}`):
1. `detect_isolated_possession_tracks()` removes the possession's blocked TPS nodes from the local corridor graph and flood-fills adjacent unblocked components.
2. Bounded components completely enclosed by blocked nodes (no escape to the open network) are split into clean per-track suggestions:
   - Named through-tracks (platforms, goods lines, loops) via `_canonical_through_track_key()`.
   - Dead-end bays and sidings terminating at buffer stops.
3. Plain track-node endpoints expand via outward-preferring bounded BFS (up to 12 hops) to the nearest real **Signal, Points, or Buffer Stop** (filtering out TPS station stopping-point markers with `interlocking_sys_id == 1`).
4. Each suggestion receives `preview_tps_geometry` and `preview_nwr_geometry` for live cyan hover previews in the **Isolated Tracks Detected** prompt (checkboxes default to unticked).

---

## 4. Interactive TPS `+ Pick Track` Mode

Each line card in the possession editor provides a **`+ Pick Track`** toggle button:
- Hovering on the TPS Schematic calls `GET /api/possessions/tps-segment?x=&y=&radius=` (`find_tps_segment_at_point()`), walking straight in both directions from the nearest edge to the closest real signals, points, or buffers.
- Clicking toggles the segment in `line.extra_segments` (cyan `+ Add` / rose `− Remove`, live emerald draft preview, removable chip in the line card, `Esc` or `Done` to exit).
- On save, `extra_segments` are resolved on **both TPS & NWR Geo views** without adding extra PLB markers or modifying the line's WON From/To limits.

---

## 5. Weekly Operating Notice (WON) Export & Merge Builder

- **Endpoints**:
  - `GET /api/possessions/{id}/won?include_header=true` — formats WON text using any saved `render_style.won_config`.
  - `POST /api/possessions/{id}/won` — accepts `{ include_header, won_config, save }` for live preview and optional persistence into `engineers_possessions.render_style["won_config"]`.
- **Layout Modes**:
  - `separate`: One WON block per main line, with auto-included isolated tracks folded into their spatially adjacent main line heading.
  - `merge_all`: Single merged entry with tickable/reorderable lines, optional custom heading override (e.g. `ALL LINES`), and grouped **From** / **To** blocking-point tick boxes (main-line limits pre-ticked, isolated-line internal limits unticked by default).
  - `custom`: Multiple user-defined merged entry groups (`+ Add Group`), each with its own line list, ordering, heading override, and blocking-point tick boxes.

---

## 6. Key API Endpoints

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/api/possessions` | List all saved possessions (with nested inner worksites). |
| `POST` | `/api/possessions` | Create a possession, resolve TPS/NWR geometries, and return `isolated_suggestions`. |
| `PUT` | `/api/possessions/{id}` | Update a possession, re-resolve geometries, and return `isolated_suggestions`. |
| `PATCH` | `/api/possessions/{id}/style` | Persist colour and per-possession `render_style` without re-routing. |
| `DELETE` | `/api/possessions/{id}` | Delete a possession (cascading its worksites). |
| `GET` | `/api/possessions/tps-segment` | Resolve selectable TPS track segment between nearest signals/points/buffers at `(x, y)`. |
| `GET` / `POST` | `/api/possessions/{id}/won` | Preview, export, or persist WON Section B text & merge configuration. |
| `POST` / `DELETE` | `/api/possessions/{id}/worksites[/{ws_id}]` | Add or remove an inner Engineering Supervisor (ES) worksite. |


/**
 * @fileoverview Interactive TPS Schematic "+ Pick Track" hover-highlight and
 * click-to-toggle extra track segment picker for Engineers' Possessions.
 */

/**
 * Build a canonical order-independent key for an extra track segment.
 *
 * @param {object} seg Segment with `from_limit` and `to_limit` specs.
 * @returns {string} Canonical deduplication key.
 */
function buildExtraSegmentKey(seg) {
  if (!seg) return "";
  if (seg.key) return seg.key;
  const f = seg.from_limit || {};
  const t = seg.to_limit || {};
  const ka = `${f.asset_type || ""}:${f.asset_id ?? ""}`;
  const kb = `${t.asset_type || ""}:${t.asset_id ?? ""}`;
  return ka <= kb ? `${ka}|${kb}` : `${kb}|${ka}`;
}

/**
 * Sync all picked draft extra segments with cached TPS coordinates into `STATE`
 * so the canvas overlay renders live emerald previews while editing.
 */
function syncPickedDraftSegmentsToState() {
  const segs = [];
  for (const ln of POSS_FORM_LINES || []) {
    for (const seg of ln.extra_segments || []) {
      if (Array.isArray(seg.tps_coords) && seg.tps_coords.length >= 2) {
        segs.push(seg);
      }
    }
  }
  STATE.pickedDraftSegments = segs;
}

window.removePossessionExtraSegment = function (lineIdx, segIdx) {
  syncPossessionLinesFromDom();
  const ln = POSS_FORM_LINES[lineIdx];
  if (!ln || !Array.isArray(ln.extra_segments)) return;
  ln.extra_segments.splice(segIdx, 1);
  renderPossessionLinesEditor();
  requestRender();
};

window.togglePossessionTrackPick = function (lineIdx) {
  syncPossessionLinesFromDom();
  const cur = STATE.possessionPickTarget;
  if (cur && typeof cur === "object" && cur.kind === "line_track" && cur.idx === lineIdx) {
    cancelPossessionMapPick();
    return;
  }
  startPossessionMapPick({ kind: "line_track", idx: lineIdx });
  renderPossessionLinesEditor();
};

let _trackHoverAbort = null;
let _trackHoverTimer = null;
let _lastTrackHoverPos = null;

function resetTrackPickHoverState() {
  _lastTrackHoverPos = null;
  if (_trackHoverTimer) {
    clearTimeout(_trackHoverTimer);
    _trackHoverTimer = null;
  }
  if (_trackHoverAbort) {
    _trackHoverAbort.abort();
    _trackHoverAbort = null;
  }
}

async function fetchTpsTrackSegmentAt(wx, wy) {
  if (_trackHoverAbort) _trackHoverAbort.abort();
  _trackHoverAbort = new AbortController();
  const zoom = STATE.tpsCam?.zoom || 1;
  const radius = Math.max(10, Math.min(45, 16 / zoom));
  const res = await fetch(
    `/api/possessions/tps-segment?x=${wx.toFixed(1)}&y=${wy.toFixed(1)}&radius=${radius.toFixed(1)}`,
    { signal: _trackHoverAbort.signal }
  );
  if (!res.ok) return null;
  const data = await res.json();
  return data.segment || null;
}

function handlePossessionTrackHover(wx, wy, targetCanvas) {
  const target = STATE.possessionPickTarget;
  if (!target || target.kind !== "line_track") return;
  if (_lastTrackHoverPos && Math.hypot(wx - _lastTrackHoverPos[0], wy - _lastTrackHoverPos[1]) < 1.5) {
    return;
  }
  _lastTrackHoverPos = [wx, wy];
  if (_trackHoverTimer) clearTimeout(_trackHoverTimer);
  _trackHoverTimer = setTimeout(async () => {
    try {
      const seg = await fetchTpsTrackSegmentAt(wx, wy);
      const curTarget = STATE.possessionPickTarget;
      if (!curTarget || curTarget.kind !== "line_track") return;
      if (!seg) {
        if (STATE.hoverTrackSegment) {
          STATE.hoverTrackSegment = null;
          targetCanvas?.classList.remove("has-target");
          requestRender();
        }
        return;
      }
      const ln = POSS_FORM_LINES[curTarget.idx];
      const existing = Array.isArray(ln?.extra_segments) ? ln.extra_segments : [];
      const isAdded = existing.some((e) => buildExtraSegmentKey(e) === seg.key);
      STATE.hoverTrackSegment = { ...seg, isAdded, lineIdx: curTarget.idx };
      targetCanvas?.classList.add("has-target");
      requestRender();
    } catch (err) {
      if (err && err.name === "AbortError") return;
    }
  }, 55);
}

async function handlePossessionTrackClick(wx, wy) {
  const target = STATE.possessionPickTarget;
  if (!target || target.kind !== "line_track") return;
  syncPossessionLinesFromDom();
  const ln = POSS_FORM_LINES[target.idx];
  if (!ln) return;
  let seg = STATE.hoverTrackSegment;
  if (!seg) {
    try {
      seg = await fetchTpsTrackSegmentAt(wx, wy);
    } catch (_err) {
      return;
    }
  }
  if (!seg) return;
  if (!Array.isArray(ln.extra_segments)) ln.extra_segments = [];
  const existIdx = ln.extra_segments.findIndex((e) => buildExtraSegmentKey(e) === seg.key);
  if (existIdx >= 0) {
    ln.extra_segments.splice(existIdx, 1);
    STATE.hoverTrackSegment = { ...seg, isAdded: false, lineIdx: target.idx };
  } else {
    ln.extra_segments.push({
      key: seg.key,
      from_limit: seg.from_limit,
      to_limit: seg.to_limit,
      label: seg.label,
      tps_coords: seg.tps_coords,
    });
    STATE.hoverTrackSegment = { ...seg, isAdded: true, lineIdx: target.idx };
  }
  renderPossessionLinesEditor();
  requestRender();
}


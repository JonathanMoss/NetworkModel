/**
 * @fileoverview HTML5 Canvas overlay renderer for Engineers' Possessions
 * (PICOP / T3) and inner Worksites (ES zones) on both TPS and NWR views.
 * Supports multi-possession visibility checkboxes and per-possession styles
 * (colour, line pattern, thickness, halo glow/opacity, and PLB label mode).
 */

/**
 * Resolve normalized rendering style options for a possession.
 *
 * @param {object} poss Possession record from API.
 * @param {boolean} isNwr Whether rendering on NWR Geographic view.
 * @param {boolean} isActive Whether this possession is currently focused.
 * @returns {object} Normalized style parameters.
 */
function resolvePossessionRenderStyle(poss, isNwr, isActive) {
  const rs = poss.render_style || {};
  const thicknessScale =
    rs.thickness === "thin" ? 0.68 : rs.thickness === "bold" ? 1.55 : 1.0;
  const baseHaloW = isNwr ? (isActive ? 5.2 : 3.8) : isActive ? 14 : 10;
  const baseCoreW = isNwr ? (isActive ? 2.6 : 1.9) : isActive ? 5.0 : 3.6;
  const defaultHaloAlpha = isNwr ? (isActive ? 0.3 : 0.18) : isActive ? 0.38 : 0.22;
  const haloAlpha =
    typeof rs.halo_opacity === "number" && !Number.isNaN(rs.halo_opacity)
      ? Math.max(0, Math.min(0.65, rs.halo_opacity))
      : defaultHaloAlpha;
  return {
    color: poss.color || "#f59e0b",
    pattern: rs.pattern || "dashed",
    halo: rs.halo !== false,
    haloWidth: baseHaloW * thicknessScale,
    haloAlpha,
    coreWidth: baseCoreW * thicknessScale,
    labels: rs.labels || "zoomed",
  };
}

/**
 * Draw all ticked Engineers' Possessions and their inner Worksites onto the
 * active TPS Schematic or NWR Geographic Track Model canvas.
 *
 * @param {CanvasRenderingContext2D} targetCtx Target 2D canvas context.
 * @param {"tps"|"nwr"} targetView Coordinate space (`"tps"` or `"nwr"`).
 */
function drawPossessionsOverlay(targetCtx, targetView) {
  const isNwr = targetView === "nwr";
  const layerOn = isNwr ? STATE.nwrLayers?.possessions : STATE.layers?.possessions;
  const hoverIso = STATE.hoverIsolatedPreview;
  const hoverSeg = !isNwr ? STATE.hoverTrackSegment : null;
  const draftSegs = !isNwr && Array.isArray(STATE.pickedDraftSegments) ? STATE.pickedDraftSegments : [];
  const possFormEl = typeof document !== "undefined" ? document.getElementById("poss-form") : null;
  const isPossFormOpen = Boolean(possFormEl && !possFormEl.classList.contains("hidden"));
  const stagedLims =
    !isNwr && isPossFormOpen && Array.isArray(STATE.stagedPossessionLimits)
      ? STATE.stagedPossessionLimits
      : [];
  const hasAnyPreview = Boolean(hoverIso || hoverSeg || draftSegs.length || stagedLims.length);
  if (!layerOn && !hasAnyPreview) return;
  const list = STATE.possessions || [];
  const visibleIds = STATE.visiblePossessionIds;
  const hasVisiblePoss = layerOn && list.length > 0 && visibleIds && visibleIds.size > 0;
  if (!hasVisiblePoss && !hasAnyPreview) return;

  const c = targetCtx.canvas || (isNwr ? nwrCanvas : canvas);
  const w = c.clientWidth;
  const h = c.clientHeight;
  const cam = isNwr ? STATE.nwrCam : STATE.tpsCam;
  if (!cam) return;

  const toScreen = (wx, wy) =>
    isNwr
      ? [(wx - cam.camX) * cam.zoom + w / 2, (cam.camY - wy) * cam.zoom + h / 2]
      : [(wx - cam.camX) * cam.zoom + w / 2, (wy - cam.camY) * cam.zoom + h / 2];

  targetCtx.save();

  for (const poss of hasVisiblePoss ? list : []) {
    if (poss.status === "Cancelled") continue;
    if (!visibleIds.has(poss.id)) continue;
    const geom = isNwr ? poss.nwr_geometry : poss.tps_geometry;
    if (!geom) continue;

    const isActive = STATE.activePossessionId === poss.id;
    const st = resolvePossessionRenderStyle(poss, isNwr, isActive);
    const baseCol = st.color;
    const ways = geom.ways || [];
    const markers = geom.markers || [];

    // 1. Possession blocked-line band (optional glow halo + styled core)
    for (const way of ways) {
      const pts = way.coords || [];
      if (pts.length < 2) continue;
      targetCtx.beginPath();
      const [x0, y0] = toScreen(pts[0][0], pts[0][1]);
      targetCtx.moveTo(x0, y0);
      for (let i = 1; i < pts.length; i++) {
        const [xi, yi] = toScreen(pts[i][0], pts[i][1]);
        targetCtx.lineTo(xi, yi);
      }

      // Optional outer hazard halo
      if (st.halo && st.haloAlpha > 0) {
        targetCtx.save();
        targetCtx.strokeStyle = baseCol;
        targetCtx.globalAlpha = st.haloAlpha;
        targetCtx.lineWidth = st.haloWidth;
        targetCtx.lineCap = "round";
        targetCtx.lineJoin = "round";
        targetCtx.stroke();
        targetCtx.restore();
      }

      // Styled core line (dashed / solid / dotted / double-stripe)
      targetCtx.lineCap = "round";
      targetCtx.lineJoin = "round";
      if (st.pattern === "solid") {
        targetCtx.strokeStyle = baseCol;
        targetCtx.lineWidth = st.coreWidth;
        targetCtx.setLineDash([]);
        targetCtx.stroke();
      } else if (st.pattern === "dotted") {
        targetCtx.strokeStyle = baseCol;
        targetCtx.lineWidth = st.coreWidth;
        targetCtx.setLineDash(isNwr ? [2, 4] : [3, 6]);
        targetCtx.stroke();
        targetCtx.setLineDash([]);
      } else if (st.pattern === "double") {
        // Outer colour rail + dark inner gap for high-contrast double-stripe look
        targetCtx.strokeStyle = baseCol;
        targetCtx.lineWidth = st.coreWidth * 1.65;
        targetCtx.setLineDash([]);
        targetCtx.stroke();
        targetCtx.strokeStyle = "#0f172a";
        targetCtx.lineWidth = Math.max(1.0, st.coreWidth * 0.55);
        targetCtx.setLineDash(isNwr ? [6, 4] : [8, 5]);
        targetCtx.stroke();
        targetCtx.setLineDash([]);
      } else {
        targetCtx.strokeStyle = baseCol;
        targetCtx.lineWidth = st.coreWidth;
        targetCtx.setLineDash(isNwr ? [7, 5] : [10, 6]);
        targetCtx.stroke();
        targetCtx.setLineDash([]);
      }
    }

    // 2. Possession Limit Board (PLB) / Protecting Signal markers
    for (const m of markers) {
      if (m.x === null || m.x === undefined || m.y === null || m.y === undefined) continue;
      const [sx, sy] = toScreen(m.x, m.y);
      const isStart = m.role === "start";
      const markerCol = isStart ? "#ef4444" : baseCol;

      // Diamond limit board marker
      const sz = isNwr ? (isActive ? 6.5 : 5.2) : isActive ? 8 : 6.5;
      targetCtx.beginPath();
      targetCtx.moveTo(sx, sy - sz);
      targetCtx.lineTo(sx + sz, sy);
      targetCtx.lineTo(sx, sy + sz);
      targetCtx.lineTo(sx - sz, sy);
      targetCtx.closePath();
      targetCtx.fillStyle = markerCol;
      targetCtx.fill();
      targetCtx.strokeStyle = "#ffffff";
      targetCtx.lineWidth = 1.6;
      targetCtx.stroke();

      // Floating PLB label badge (always / zoomed / off)
      const showLabel =
        st.labels === "always"
          ? true
          : st.labels === "off"
          ? false
          : isActive || (isNwr ? cam.zoom >= 0.04 : cam.zoom >= 0.35);
      if (showLabel && m.label) {
        const prefixParts = [];
        if (poss.won_ref) prefixParts.push(poss.won_ref);
        if (m.line_name) prefixParts.push(m.line_name);
        const tag = prefixParts.length ? `[${prefixParts.join(" • ")}] ${m.label}` : m.label;
        targetCtx.font = "700 10px Inter, sans-serif";
        const tw = targetCtx.measureText(tag).width;
        const bx = sx + 10;
        const by = sy - 10;
        targetCtx.fillStyle = "rgba(15, 23, 42, 0.92)";
        targetCtx.fillRect(bx - 4, by, tw + 8, 17);
        targetCtx.strokeStyle = markerCol;
        targetCtx.lineWidth = 1.2;
        targetCtx.strokeRect(bx - 4, by, tw + 8, 17);
        targetCtx.fillStyle = "#fef3c7";
        targetCtx.textBaseline = "middle";
        targetCtx.fillText(tag, bx, by + 8.5);
      }
    }

    // 3. Inner Worksites (ES Zones) rendered ABOVE the track as oriented corridor boxes
    for (const ws of poss.worksites || []) {
      if (STATE.hiddenWorksiteIds && STATE.hiddenWorksiteIds.has(ws.id)) continue;
      const wsGeom = isNwr ? ws.nwr_geometry : ws.tps_geometry;
      if (!wsGeom) continue;
      const wsCol = ws.color || "#06b6d4";
      const wsRs = ws.render_style || {};
      const fillOpacity =
        typeof wsRs.fill_opacity === "number" && !Number.isNaN(wsRs.fill_opacity)
          ? Math.max(0.05, Math.min(0.65, wsRs.fill_opacity))
          : 0.22;
      const isSolidBorder = wsRs.border_style === "solid";

      const poly = wsGeom.box_polygon;
      if (Array.isArray(poly) && poly.length >= 3) {
        targetCtx.save();
        targetCtx.beginPath();
        const [bx0, by0] = toScreen(poly[0][0], poly[0][1]);
        targetCtx.moveTo(bx0, by0);
        for (let i = 1; i < poly.length; i++) {
          const [bxi, byi] = toScreen(poly[i][0], poly[i][1]);
          targetCtx.lineTo(bxi, byi);
        }
        targetCtx.closePath();

        // Translucent corridor fill extending outside the selected tracks
        targetCtx.fillStyle = wsCol;
        targetCtx.globalAlpha = fillOpacity;
        targetCtx.fill();

        // Crisp outer worksite boundary box
        targetCtx.globalAlpha = 0.95;
        targetCtx.strokeStyle = wsCol;
        targetCtx.lineWidth = isNwr ? (isActive ? 2.4 : 1.8) : isActive ? 3.0 : 2.2;
        targetCtx.setLineDash(isSolidBorder ? [] : isNwr ? [6, 4] : [8, 5]);
        targetCtx.stroke();
        targetCtx.setLineDash([]);
        targetCtx.restore();
      } else {
        // Fallback track stroke if polygon unavailable
        for (const way of wsGeom.ways || []) {
          const pts = way.coords || [];
          if (pts.length < 2) continue;
          targetCtx.beginPath();
          const [wx0, wy0] = toScreen(pts[0][0], pts[0][1]);
          targetCtx.moveTo(wx0, wy0);
          for (let i = 1; i < pts.length; i++) {
            const [wxi, wyi] = toScreen(pts[i][0], pts[i][1]);
            targetCtx.lineTo(wxi, wyi);
          }
          targetCtx.strokeStyle = wsCol;
          targetCtx.lineWidth = isNwr ? (isActive ? 2.4 : 1.8) : isActive ? 4.2 : 3.0;
          targetCtx.setLineDash(isSolidBorder ? [] : [5, 5]);
          targetCtx.stroke();
          targetCtx.setLineDash([]);
        }
      }

      // Perpendicular WMB end-bars spanning across the corridor width at Start & End
      const wmbBars = wsGeom.wmb_bars;
      if (Array.isArray(wmbBars) && wmbBars.length) {
        targetCtx.save();
        for (const bar of wmbBars) {
          if (!Array.isArray(bar) || bar.length < 2) continue;
          const [ax, ay] = toScreen(bar[0][0], bar[0][1]);
          const [bx, by] = toScreen(bar[1][0], bar[1][1]);
          // Slight outward overhang for crisp rail-diagram WMB end-bar look
          const dx = bx - ax;
          const dy = by - ay;
          const blen = Math.hypot(dx, dy) || 1;
          const ext = isNwr ? 3.5 : 5;
          const ox = (dx / blen) * ext;
          const oy = (dy / blen) * ext;

          // White halo under-stroke for high contrast
          targetCtx.beginPath();
          targetCtx.moveTo(ax - ox, ay - oy);
          targetCtx.lineTo(bx + ox, by + oy);
          targetCtx.strokeStyle = "#ffffff";
          targetCtx.lineWidth = isNwr ? 4.8 : 6.0;
          targetCtx.lineCap = "round";
          targetCtx.stroke();

          // Coloured WMB bar
          targetCtx.beginPath();
          targetCtx.moveTo(ax - ox, ay - oy);
          targetCtx.lineTo(bx + ox, by + oy);
          targetCtx.strokeStyle = wsCol;
          targetCtx.lineWidth = isNwr ? 2.8 : 3.6;
          targetCtx.lineCap = "round";
          targetCtx.stroke();
        }
        targetCtx.restore();
      } else {
        for (const wm of wsGeom.markers || []) {
          if (wm.x === null || wm.x === undefined || wm.y === null || wm.y === undefined) continue;
          const [sx, sy] = toScreen(wm.x, wm.y);
          targetCtx.beginPath();
          targetCtx.arc(sx, sy, isNwr ? 4.8 : 5.5, 0, Math.PI * 2);
          targetCtx.fillStyle = wsCol;
          targetCtx.fill();
          targetCtx.strokeStyle = "#ffffff";
          targetCtx.lineWidth = 1.4;
          targetCtx.stroke();
        }
      }

      // Floating Worksite Title + Nature of Work badge anchored above box center
      const center = wsGeom.box_center;
      const showWsBadge = st.labels !== "off" && (isActive || (isNwr ? cam.zoom >= 0.03 : cam.zoom >= 0.3));
      if (showWsBadge && Array.isArray(center) && center.length >= 2) {
        const [cx, cy] = toScreen(center[0], center[1]);
        const line1 = `🔧 ${ws.title}${ws.elr ? ` (${ws.elr})` : ""}`;
        const line2 = ws.nature_of_work ? ws.nature_of_work : "";
        targetCtx.font = "700 10px Inter, sans-serif";
        const tw1 = targetCtx.measureText(line1).width;
        targetCtx.font = "500 9px Inter, sans-serif";
        const tw2 = line2 ? targetCtx.measureText(line2).width : 0;
        const bw = Math.max(tw1, tw2) + 12;
        const bh = line2 ? 28 : 17;
        const rx = cx - bw / 2;
        const ry = cy - bh - 10;
        targetCtx.fillStyle = "rgba(15, 23, 42, 0.92)";
        targetCtx.fillRect(rx, ry, bw, bh);
        targetCtx.strokeStyle = wsCol;
        targetCtx.lineWidth = 1.4;
        targetCtx.strokeRect(rx, ry, bw, bh);
        targetCtx.fillStyle = "#f8fafc";
        targetCtx.font = "700 10px Inter, sans-serif";
        targetCtx.textBaseline = "middle";
        targetCtx.fillText(line1, rx + 6, ry + (line2 ? 9 : 8.5));
        if (line2) {
          targetCtx.fillStyle = "#cbd5e1";
          targetCtx.font = "500 9px Inter, sans-serif";
          targetCtx.fillText(line2, rx + 6, ry + 20);
        }
      }
    }
  }

  // 4. Hover preview highlight for an Isolated Track suggestion (bright cyan glow)
  if (hoverIso) {
    const pGeom = isNwr ? hoverIso.preview_nwr_geometry : hoverIso.preview_tps_geometry;
    if (pGeom) {
      for (const way of pGeom.ways || []) {
        const pts = way.coords || [];
        if (pts.length < 2) continue;
        targetCtx.beginPath();
        const [px0, py0] = toScreen(pts[0][0], pts[0][1]);
        targetCtx.moveTo(px0, py0);
        for (let i = 1; i < pts.length; i++) {
          const [pxi, pyi] = toScreen(pts[i][0], pts[i][1]);
          targetCtx.lineTo(pxi, pyi);
        }
        targetCtx.save();
        targetCtx.strokeStyle = "#22d3ee";
        targetCtx.globalAlpha = 0.45;
        targetCtx.lineWidth = isNwr ? 8.5 : 16;
        targetCtx.lineCap = "round";
        targetCtx.lineJoin = "round";
        targetCtx.stroke();
        targetCtx.restore();

        targetCtx.strokeStyle = "#67e8f9";
        targetCtx.lineWidth = isNwr ? 3.2 : 5.5;
        targetCtx.lineCap = "round";
        targetCtx.setLineDash([]);
        targetCtx.stroke();
      }
      const pMarkers = pGeom.markers || [];
      for (let i = 0; i < pMarkers.length; i++) {
        const pm = pMarkers[i];
        if (pm.x === null || pm.x === undefined || pm.y === null || pm.y === undefined) continue;
        const [sx, sy] = toScreen(pm.x, pm.y);
        targetCtx.beginPath();
        targetCtx.arc(sx, sy, isNwr ? 5.5 : 7, 0, Math.PI * 2);
        targetCtx.fillStyle = "#06b6d4";
        targetCtx.fill();
        targetCtx.strokeStyle = "#ffffff";
        targetCtx.lineWidth = 1.8;
        targetCtx.stroke();
        if (i === 0 && hoverIso.line_name) {
          const tag = `Preview: ${hoverIso.line_name}`;
          targetCtx.font = "700 10.5px Inter, sans-serif";
          const tw = targetCtx.measureText(tag).width;
          targetCtx.fillStyle = "rgba(8, 47, 73, 0.94)";
          targetCtx.fillRect(sx + 10, sy - 10, tw + 10, 18);
          targetCtx.strokeStyle = "#22d3ee";
          targetCtx.lineWidth = 1.3;
          targetCtx.strokeRect(sx + 10, sy - 10, tw + 10, 18);
          targetCtx.fillStyle = "#cffafe";
          targetCtx.textBaseline = "middle";
          targetCtx.fillText(tag, sx + 15, sy - 1);
        }
      }
    }
  }

  // 5. Draft extra track segments picked in the open possession editor (TPS view)
  if (draftSegs.length) {
    for (const seg of draftSegs) {
      const pts = seg.tps_coords || [];
      if (pts.length < 2) continue;
      targetCtx.beginPath();
      const [dx0, dy0] = toScreen(pts[0][0], pts[0][1]);
      targetCtx.moveTo(dx0, dy0);
      for (let i = 1; i < pts.length; i++) {
        const [dxi, dyi] = toScreen(pts[i][0], pts[i][1]);
        targetCtx.lineTo(dxi, dyi);
      }
      targetCtx.save();
      targetCtx.strokeStyle = "#10b981";
      targetCtx.globalAlpha = 0.38;
      targetCtx.lineWidth = 13;
      targetCtx.lineCap = "round";
      targetCtx.lineJoin = "round";
      targetCtx.stroke();
      targetCtx.restore();

      targetCtx.strokeStyle = "#34d399";
      targetCtx.lineWidth = 4.5;
      targetCtx.lineCap = "round";
      targetCtx.setLineDash([6, 4]);
      targetCtx.stroke();
      targetCtx.setLineDash([]);
    }
  }

  // 6. Live TPS hover-highlight for "+ Pick Track" mode (cyan = add, rose = remove)
  if (hoverSeg && Array.isArray(hoverSeg.tps_coords) && hoverSeg.tps_coords.length >= 2) {
    const pts = hoverSeg.tps_coords;
    const isRem = Boolean(hoverSeg.isAdded);
    const glowCol = isRem ? "#f43f5e" : "#22d3ee";
    const coreCol = isRem ? "#fda4af" : "#67e8f9";
    const bgCol = isRem ? "rgba(76, 5, 25, 0.94)" : "rgba(8, 47, 73, 0.94)";
    const txtCol = isRem ? "#ffe4e6" : "#cffafe";

    targetCtx.beginPath();
    const [hx0, hy0] = toScreen(pts[0][0], pts[0][1]);
    targetCtx.moveTo(hx0, hy0);
    for (let i = 1; i < pts.length; i++) {
      const [hxi, hyi] = toScreen(pts[i][0], pts[i][1]);
      targetCtx.lineTo(hxi, hyi);
    }
    targetCtx.save();
    targetCtx.strokeStyle = glowCol;
    targetCtx.globalAlpha = 0.48;
    targetCtx.lineWidth = 16;
    targetCtx.lineCap = "round";
    targetCtx.lineJoin = "round";
    targetCtx.stroke();
    targetCtx.restore();

    targetCtx.strokeStyle = coreCol;
    targetCtx.lineWidth = 5.5;
    targetCtx.lineCap = "round";
    targetCtx.setLineDash([]);
    targetCtx.stroke();

    // Endpoint dots & action badge
    for (const endPt of [pts[0], pts[pts.length - 1]]) {
      const [ex, ey] = toScreen(endPt[0], endPt[1]);
      targetCtx.beginPath();
      targetCtx.arc(ex, ey, 6.5, 0, Math.PI * 2);
      targetCtx.fillStyle = glowCol;
      targetCtx.fill();
      targetCtx.strokeStyle = "#ffffff";
      targetCtx.lineWidth = 1.6;
      targetCtx.stroke();
    }

    const mid = pts[Math.floor(pts.length / 2)];
    const [mx, my] = toScreen(mid[0], mid[1]);
    const actionPrefix = isRem ? "− Remove: " : "+ Add: ";
    const tag = `${actionPrefix}${hoverSeg.label || "Track segment"}`;
    targetCtx.font = "700 10.5px Inter, sans-serif";
    const tw = targetCtx.measureText(tag).width;
    targetCtx.fillStyle = bgCol;
    targetCtx.fillRect(mx - tw / 2 - 6, my - 24, tw + 12, 18);
    targetCtx.strokeStyle = glowCol;
    targetCtx.lineWidth = 1.3;
    targetCtx.strokeRect(mx - tw / 2 - 6, my - 24, tw + 12, 18);
    targetCtx.fillStyle = txtCol;
    targetCtx.textBaseline = "middle";
    targetCtx.fillText(tag, mx - tw / 2, my - 15);
  }

  // 7. Batch Pre-Selected ("Staged") Limits numbered rings on TPS schematic (colour-coded by From/To role)
  if (stagedLims.length) {
    const formLines = typeof POSS_FORM_LINES !== "undefined" && Array.isArray(POSS_FORM_LINES) ? POSS_FORM_LINES : [];
    for (let i = 0; i < stagedLims.length; i++) {
      const s = stagedLims[i];
      if (s.x === null || s.x === undefined || s.y === null || s.y === undefined) continue;
      const [sx, sy] = toScreen(s.x, s.y);
      const isHovered = STATE.hoverStagedLimitKey === s.key;
      const r = isHovered ? 13 : 9.5;
      const roles = typeof getStagedAssetAssignments === "function" ? getStagedAssetAssignments(formLines, s) : [];
      const hasFrom = roles.some((rl) => rl.side === "from");
      const hasTo = roles.some((rl) => rl.side === "to");
      const roleTag = hasFrom && hasTo ? "FROM/TO" : hasFrom ? "FROM" : hasTo ? "TO" : "";
      const fillCol =
        hasFrom && hasTo
          ? "#d97706"
          : hasFrom
          ? "#dc2626"
          : hasTo
          ? "#059669"
          : isHovered
          ? "#d946ef"
          : "#7e22ce";
      const haloCol =
        hasFrom && hasTo
          ? "#fbbf24"
          : hasFrom
          ? "#f87171"
          : hasTo
          ? "#34d399"
          : isHovered
          ? "#f0abfc"
          : "#a855f7";

      // Outer halo ring
      targetCtx.save();
      targetCtx.beginPath();
      targetCtx.arc(sx, sy, r + 4, 0, Math.PI * 2);
      targetCtx.strokeStyle = haloCol;
      targetCtx.globalAlpha = isHovered ? 0.68 : 0.38;
      targetCtx.lineWidth = isHovered ? 6 : 4;
      targetCtx.stroke();
      targetCtx.restore();

      // Crisp marker circle
      targetCtx.beginPath();
      targetCtx.arc(sx, sy, r, 0, Math.PI * 2);
      targetCtx.fillStyle = fillCol;
      targetCtx.fill();
      targetCtx.strokeStyle = "#ffffff";
      targetCtx.lineWidth = 1.8;
      targetCtx.stroke();

      // Index number inside circle
      targetCtx.font = "700 9.5px Inter, sans-serif";
      targetCtx.fillStyle = "#ffffff";
      targetCtx.textAlign = "center";
      targetCtx.textBaseline = "middle";
      targetCtx.fillText(String(i + 1), sx, sy + 0.5);
      targetCtx.textAlign = "left";

      // Label tag when hovered or zoomed in
      if (isHovered || cam.zoom >= 0.35) {
        const tag = roleTag ? `#${i + 1} ${roleTag} • ${s.label}` : `#${i + 1} ${s.label}`;
        targetCtx.font = "700 10px Inter, sans-serif";
        const tw = targetCtx.measureText(tag).width;
        const bx = sx + r + 6;
        const by = sy - 9;
        targetCtx.fillStyle = "rgba(15, 23, 42, 0.94)";
        targetCtx.fillRect(bx - 4, by, tw + 8, 17);
        targetCtx.strokeStyle = haloCol;
        targetCtx.lineWidth = 1.3;
        targetCtx.strokeRect(bx - 4, by, tw + 8, 17);
        targetCtx.fillStyle = "#f8fafc";
        targetCtx.textBaseline = "middle";
        targetCtx.fillText(tag, bx, by + 8.5);
      }
    }
  }

  targetCtx.restore();
}

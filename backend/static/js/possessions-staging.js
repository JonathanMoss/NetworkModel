/**
 * @fileoverview Batch Pre-Selection ("Staged Limits") for Engineers' Possessions.
 *
 * Allows users to rapidly multi-select signals, points, and buffer stops on the
 * TPS Schematic (via "Pre-Select / Batch Select" toggle mode or Shift+Click
 * anytime), then assign each staged limit to any line's From or To slots with
 * one click while keeping assignment counts visible.
 */

/**
 * Normalize a TPS canvas hit candidate into a staged possession limit object.
 *
 * @param {object|null} candidate Hit candidate from `handleCanvasClick`.
 * @returns {object|null} Normalized staged limit or null if invalid.
 */
function normalizeStagedLimitCandidate(candidate) {
  if (!candidate || candidate.id === null || candidate.id === undefined) return null;
  const rawType = String(candidate.type || "").toLowerCase();
  if (rawType !== "signal" && rawType !== "points" && rawType !== "node") {
    return null;
  }
  const rawTitle = String(candidate.title || `${rawType} #${candidate.id}`).trim();
  const isBuffer = /buffer|\bubs\b|\bdbs\b/i.test(rawTitle);
  const cleanLabel = rawTitle.replace(/^(Signal|Points|Buffer Stop)\s+/i, "").trim() || rawTitle;
  return {
    key: `${rawType}:${candidate.id}`,
    asset_type: rawType,
    asset_id: candidate.id,
    label: cleanLabel,
    line_name: candidate.line_name || "",
    qualifier: isBuffer ? "buffer" : "at",
    x: typeof candidate.x === "number" ? candidate.x : null,
    y: typeof candidate.y === "number" ? candidate.y : null,
  };
}

/**
 * Toggle a normalized staged limit inside an array (adds if absent, removes if present).
 *
 * @param {Array<object>} list Existing staged limits array.
 * @param {object} item Normalized staged limit object.
 * @returns {{list: Array<object>, added: boolean}} Updated list and toggle state.
 */
function toggleStagedLimitInList(list, item) {
  const arr = Array.isArray(list) ? list.slice() : [];
  if (!item || !item.key) return { list: arr, added: false };
  const idx = arr.findIndex((x) => x.key === item.key);
  if (idx >= 0) {
    arr.splice(idx, 1);
    return { list: arr, added: false };
  }
  arr.push(item);
  return { list: arr, added: true };
}

/**
 * Return all line/side assignments referencing a staged asset across `lines`.
 *
 * @param {Array<object>} lines Current `POSS_FORM_LINES` array.
 * @param {object} item Staged limit object.
 * @returns {Array<{lineIdx: number, side: "from"|"to"}>} Assignment descriptors.
 */
function getStagedAssetAssignments(lines, item) {
  if (!Array.isArray(lines) || !item) return [];
  const res = [];
  for (let i = 0; i < lines.length; i++) {
    const ln = lines[i];
    for (const [key, side] of [
      ["from_limits", "from"],
      ["to_limits", "to"],
    ]) {
      const hit = (ln[key] || []).some(
        (pt) =>
          pt &&
          String(pt.asset_type || "") === String(item.asset_type) &&
          String(pt.asset_id ?? "") === String(item.asset_id ?? "")
      );
      if (hit) res.push({ lineIdx: i, side });
    }
  }
  return res;
}

/**
 * Count how many From/To limit slots across all form lines currently reference a staged asset.
 *
 * @param {Array<object>} lines Current `POSS_FORM_LINES` array.
 * @param {object} item Staged limit object.
 * @returns {number} Assignment count.
 */
function countStagedAssetAssignments(lines, item) {
  return getStagedAssetAssignments(lines, item).length;
}

/**
 * Toggle a staged limit on a target line's From or To side:
 * - If already present on that line & side, removes it (leaving at least 1 empty slot).
 * - Otherwise fills the first empty slot or appends a new slot.
 *
 * @param {Array<object>} lines Working `POSS_FORM_LINES` array (mutated in place).
 * @param {number} lineIdx Target line index.
 * @param {"from"|"to"} side Target side.
 * @param {object} item Staged limit item.
 * @returns {boolean} True if now assigned on that side, false if removed.
 */
function toggleStagedLimitOnLine(lines, lineIdx, side, item) {
  if (!Array.isArray(lines) || !item) return false;
  const ln = lines[lineIdx];
  if (!ln) return false;
  const key = side === "from" ? "from_limits" : "to_limits";
  if (!Array.isArray(ln[key])) ln[key] = [];
  const arr = ln[key];
  const existIdx = arr.findIndex(
    (p) =>
      p &&
      String(p.asset_type || "") === String(item.asset_type) &&
      String(p.asset_id ?? "") === String(item.asset_id ?? "")
  );
  if (existIdx >= 0) {
    arr.splice(existIdx, 1);
    if (!arr.length) {
      arr.push({ asset_type: "", asset_id: "", label: "", qualifier: "at", distance_meters: "" });
    }
    return false;
  }

  const emptyIdx = arr.findIndex((p) => !p || (!p.asset_id && !(p.label || "").trim()));
  const newPt = {
    asset_type: item.asset_type,
    asset_id: item.asset_id,
    label: item.label,
    qualifier: item.qualifier || "at",
    distance_meters: "",
  };
  if (emptyIdx >= 0) {
    arr[emptyIdx] = newPt;
  } else {
    arr.push(newPt);
  }
  return true;
}

function assignStagedLimitToLine(lines, lineIdx, side, item) {
  if (!Array.isArray(lines) || !item) return false;
  const ln = lines[lineIdx];
  if (!ln) return false;
  const key = side === "from" ? "from_limits" : "to_limits";
  const already = (ln[key] || []).some(
    (p) =>
      p &&
      String(p.asset_type || "") === String(item.asset_type) &&
      String(p.asset_id ?? "") === String(item.asset_id ?? "")
  );
  if (already) return true;
  return toggleStagedLimitOnLine(lines, lineIdx, side, item);
}

/**
 * Toggle interactive Batch Select Limits mode (can be used both before opening
 * "+ New" and while editing any possession).
 */
window.toggleBatchSelectLimits = function () {
  const cur = STATE.possessionPickTarget;
  if (cur && typeof cur === "object" && cur.kind === "batch_stage") {
    cancelPossessionMapPick();
    return;
  }
  startPossessionMapPick({ kind: "batch_stage" });
  renderStagedLimitsTray();
};

/**
 * Clear all pre-selected staged limits.
 */
window.clearStagedPossessionLimits = function () {
  STATE.stagedPossessionLimits = [];
  STATE.hoverStagedLimitKey = null;
  renderStagedLimitsTray();
  requestRender();
};

/**
 * Remove a single staged limit from the tray by key.
 *
 * @param {string} key Canonical `asset_type:asset_id` key.
 */
window.removeStagedPossessionLimit = function (key) {
  STATE.stagedPossessionLimits = (STATE.stagedPossessionLimits || []).filter((x) => x.key !== key);
  if (STATE.hoverStagedLimitKey === key) STATE.hoverStagedLimitKey = null;
  renderStagedLimitsTray();
  requestRender();
};

/**
 * Toggle a staged limit on the currently targeted line's From or To slots.
 *
 * @param {string} key Staged limit key.
 * @param {"from"|"to"} side Side to toggle.
 */
window.assignStagedLimit = function (key, side) {
  if (typeof syncPossessionLinesFromDom === "function") syncPossessionLinesFromDom();
  const item = (STATE.stagedPossessionLimits || []).find((x) => x.key === key);
  if (!item) return;
  if (!POSS_FORM_LINES.length) POSS_FORM_LINES = [createEmptyPossessionLine()];
  let targetIdx = Number(STATE.stagedTargetLineIdx || 0);
  if (targetIdx < 0 || targetIdx >= POSS_FORM_LINES.length) targetIdx = 0;
  toggleStagedLimitOnLine(POSS_FORM_LINES, targetIdx, side, item);
  renderPossessionLinesEditor();
  requestRender();
};

/**
 * Add a new line in the possession editor and immediately select it as the
 * active target for staged-limit assignment.
 */
window.addLineAndSelectAsStageTarget = function () {
  if (typeof syncPossessionLinesFromDom === "function") syncPossessionLinesFromDom();
  POSS_FORM_LINES.push(createEmptyPossessionLine());
  STATE.stagedTargetLineIdx = POSS_FORM_LINES.length - 1;
  renderPossessionLinesEditor();
};

/**
 * Enrich a newly staged limit with its track/line name (and exact TPS coords)
 * via `/api/possessions/asset-line`.
 *
 * @param {object} item Staged limit object.
 */
async function enrichStagedLimitLineName(item) {
  if (!item || !item.asset_type || item.asset_id === null || item.asset_id === undefined) return;
  try {
    const res = await fetch(
      `/api/possessions/asset-line?asset_type=${encodeURIComponent(item.asset_type)}&asset_id=${encodeURIComponent(item.asset_id)}`
    );
    if (!res.ok) return;
    const data = await res.json();
    const target = (STATE.stagedPossessionLimits || []).find((x) => x.key === item.key);
    if (!target) return;
    if (data.line_name) target.line_name = data.line_name;
    if (target.x === null && typeof data.x === "number") target.x = data.x;
    if (target.y === null && typeof data.y === "number") target.y = data.y;
    renderStagedLimitsTray();
    requestRender();
  } catch (_err) {
    // Ignore transient network errors
  }
}

/**
 * Handle a TPS canvas click during Batch Select mode or Shift+Click inside a possession.
 *
 * @param {Array<object>} candidates Merged hit candidates at click location.
 */
function handleBatchStageClick(candidates) {
  const list = Array.isArray(candidates) ? candidates : [candidates];
  const best =
    list.find((c) => c && (c.type === "points" || c.type === "signal")) ||
    list.find((c) => c && c.type === "node");
  const item = normalizeStagedLimitCandidate(best);
  if (!item) return;
  const res = toggleStagedLimitInList(STATE.stagedPossessionLimits || [], item);
  STATE.stagedPossessionLimits = res.list;
  renderStagedLimitsTray();
  requestRender();
  if (res.added) {
    enrichStagedLimitLineName(item);
  }
}

/**
 * Render the in-form Staged Limits tray (only shown within an open possession).
 */
function renderStagedLimitsTray() {
  const staged = STATE.stagedPossessionLimits || [];
  const isBatchOn =
    STATE.possessionPickTarget &&
    typeof STATE.possessionPickTarget === "object" &&
    STATE.possessionPickTarget.kind === "batch_stage";

  const tray = document.getElementById("poss-staged-tray");
  if (!tray) return;
  const lines = Array.isArray(POSS_FORM_LINES) && POSS_FORM_LINES.length ? POSS_FORM_LINES : [];
  let targetIdx = Number(STATE.stagedTargetLineIdx || 0);
  if (targetIdx < 0 || targetIdx >= lines.length) {
    targetIdx = 0;
    STATE.stagedTargetLineIdx = 0;
  }

  const lineOptionsHtml = lines
    .map((ln, idx) => {
      const name = (ln.line_name || "").trim();
      const lbl = name ? `Line ${idx + 1}: ${name}` : `Line ${idx + 1}`;
      return `<option value="${idx}" ${idx === targetIdx ? "selected" : ""}>${escapeHtml(lbl)}</option>`;
    })
    .join("");

  const chipsHtml = staged.length
    ? `<div class="poss-staged-target-row">
         <span>Target Line:</span>
         <select id="poss-staged-target-select" class="poss-staged-target-select">${lineOptionsHtml}</select>
         <button type="button" class="btn btn-xs btn-secondary" onclick="addLineAndSelectAsStageTarget()" title="Add a new line and target it">+ New Line</button>
       </div>
       <div class="poss-staged-list">
         ${staged
           .map((s, i) => {
             const icon = s.qualifier === "buffer" ? "🛑" : s.asset_type === "points" ? "🔀" : "🚦";
             const roles = getStagedAssetAssignments(lines, s);
             const onTargetFrom = roles.some((r) => r.lineIdx === targetIdx && r.side === "from");
             const onTargetTo = roles.some((r) => r.lineIdx === targetIdx && r.side === "to");
             const rolePills = roles
               .map(
                 (r) =>
                   `<span class="poss-staged-role-pill ${r.side === "from" ? "role-from" : "role-to"}">L${r.lineIdx + 1} ${r.side === "from" ? "FROM" : "TO"}</span>`
               )
               .join("");
             const lineBadge = s.line_name
               ? `<span class="poss-staged-line-pill" title="Track / Line">${escapeHtml(s.line_name)}</span>`
               : "";
             return `
               <div class="poss-staged-chip ${roles.length ? "is-assigned" : ""}" data-stage-key="${escapeHtml(s.key)}">
                 <div class="poss-staged-chip-main">
                   <span class="poss-staged-chip-lbl" title="${escapeHtml(s.label)}${s.line_name ? ` (${escapeHtml(s.line_name)})` : ""}">
                     <strong>#${i + 1}</strong> ${icon} ${escapeHtml(s.label)} ${lineBadge}
                   </span>
                   ${rolePills ? `<span class="poss-staged-roles-row">${rolePills}</span>` : ""}
                 </div>
                 <span class="poss-staged-chip-btns">
                   <button type="button" class="btn btn-xs ${onTargetFrom ? "btn-stage-from-on" : "btn-secondary"}" onclick="assignStagedLimit('${escapeHtml(s.key)}', 'from')" title="${onTargetFrom ? "Click to remove from Line " + (targetIdx + 1) + " From" : "Assign to Line " + (targetIdx + 1) + " From"}">${onTargetFrom ? "✓ From" : "+ From"}</button>
                   <button type="button" class="btn btn-xs ${onTargetTo ? "btn-stage-to-on" : "btn-secondary"}" onclick="assignStagedLimit('${escapeHtml(s.key)}', 'to')" title="${onTargetTo ? "Click to remove from Line " + (targetIdx + 1) + " To" : "Assign to Line " + (targetIdx + 1) + " To"}">${onTargetTo ? "✓ To" : "+ To"}</button>
                   <button type="button" class="btn btn-xs btn-secondary" onclick="removeStagedPossessionLimit('${escapeHtml(s.key)}')" title="Remove from tray">&times;</button>
                 </span>
               </div>`;
           })
           .join("")}
       </div>`
    : `<div class="poss-staged-empty"><strong>Step 1:</strong> Click <strong>🎯 Batch Select</strong> (or <strong>Shift+Click</strong> on TPS) to collect signals, points &amp; buffers. <strong>Step 2:</strong> Toggle <strong>+ From</strong> / <strong>+ To</strong> on each item to assign it to a line.</div>`;

  tray.innerHTML = `
    <div class="poss-staged-head">
      <span>⚡ Staged Limits${staged.length ? ` (${staged.length})` : ""}</span>
      <div class="poss-staged-head-btns">
        <button type="button" class="btn btn-xs btn-secondary ${isBatchOn ? "btn-pick-active" : ""}" onclick="toggleBatchSelectLimits()" title="Click multiple signals, points, or buffers on TPS map">
          ${isBatchOn ? "✓ Done Selecting" : "🎯 Batch Select"}
        </button>
        ${staged.length ? `<button type="button" class="btn btn-xs btn-secondary" onclick="clearStagedPossessionLimits()" title="Clear all staged limits">Clear</button>` : ""}
      </div>
    </div>
    ${chipsHtml}`;

  // Highlight active target line card so it is obvious which line receives From/To toggles
  document.querySelectorAll("#poss-lines-container .poss-line-card").forEach((card) => {
    card.classList.toggle("is-stage-target", staged.length > 0 && Number(card.dataset.idx) === targetIdx);
  });

  const sel = tray.querySelector("#poss-staged-target-select");
  sel?.addEventListener("change", () => {
    STATE.stagedTargetLineIdx = Number(sel.value);
    renderStagedLimitsTray();
  });
  bindStagedChipHoverEvents(tray);
}

let _stagedHoverPanTimer = null;

function bindStagedChipHoverEvents(root) {
  root.querySelectorAll("[data-stage-key]").forEach((el) => {
    const key = el.dataset.stageKey;
    el.addEventListener("mouseenter", () => {
      STATE.hoverStagedLimitKey = key;
      requestRender();
      if (_stagedHoverPanTimer) clearTimeout(_stagedHoverPanTimer);
      const item = (STATE.stagedPossessionLimits || []).find((x) => x.key === key);
      if (item && typeof item.x === "number" && typeof item.y === "number" && typeof flyToTps === "function") {
        _stagedHoverPanTimer = setTimeout(() => {
          if (STATE.hoverStagedLimitKey === key) {
            const z = Math.max(STATE.tpsCam?.zoom || 0.75, 0.75);
            flyToTps(item.x, item.y, z, true);
          }
        }, 70);
      }
    });
    el.addEventListener("mouseleave", () => {
      if (_stagedHoverPanTimer) {
        clearTimeout(_stagedHoverPanTimer);
        _stagedHoverPanTimer = null;
      }
      if (STATE.hoverStagedLimitKey === key) {
        STATE.hoverStagedLimitKey = null;
        requestRender();
      }
    });
  });
}


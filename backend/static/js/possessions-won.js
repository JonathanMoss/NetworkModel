/**
 * @fileoverview Weekly Operating Notice (WON) Preview, Merge Builder, Line
 * Ordering, Blocking-Point Tick-Box Selector, and Export/Persistence UI.
 */

/**
 * Return the normalized array of line entries for a possession record.
 *
 * @param {object|null} poss Possession object.
 * @returns {Array<object>} Line entries.
 */
function getWonLineEntries(poss) {
  if (!poss) return [];
  if (Array.isArray(poss.lines) && poss.lines.length) return poss.lines;
  return [poss];
}

/**
 * Extract normalized From or To limit points from a possession line entry.
 *
 * @param {object} ln Possession line entry.
 * @param {"from"|"to"} side Which side to extract.
 * @returns {Array<object>} Limit point specs.
 */
function getWonLineSideLimits(ln, side) {
  if (!ln) return [];
  const key = side === "from" ? "from_limits" : "to_limits";
  if (Array.isArray(ln[key]) && ln[key].length) {
    return ln[key].filter(
      (p) => p && ((p.asset_id !== null && p.asset_id !== undefined) || (p.label || "").trim())
    );
  }
  const prefix = side === "from" ? "start" : "end";
  if (
    (ln[`${prefix}_asset_id`] !== null && ln[`${prefix}_asset_id`] !== undefined) ||
    (ln[`${prefix}_label`] || "").trim()
  ) {
    return [
      {
        asset_type: ln[`${prefix}_asset_type`] || "",
        asset_id: ln[`${prefix}_asset_id`],
        label: ln[`${prefix}_label`] || "",
        qualifier: ln[`${prefix}_qualifier`] || "at",
      },
    ];
  }
  return [];
}

/**
 * Build a default merged WON group from a list of line entries, pre-ticking
 * main-line blocking points and leaving isolated-line internal limits unticked.
 *
 * @param {Array<object>} lineEntries Possession lines.
 * @param {Array<number>|null} indices Optional subset of line indices.
 * @returns {object} Merged group specification.
 */
function buildDefaultMergedGroup(lineEntries, indices = null) {
  const chosen =
    Array.isArray(indices) && indices.length
      ? indices.slice()
      : (lineEntries || []).map((_, i) => i);
  const hasMain = chosen.some((i) => !lineEntries[i]?.is_isolated);
  const fromKeys = [];
  const toKeys = [];
  for (const lIdx of chosen) {
    const ln = lineEntries[lIdx];
    if (!ln) continue;
    if (hasMain && ln.is_isolated) continue;
    getWonLineSideLimits(ln, "from").forEach((_, pIdx) => fromKeys.push(`${lIdx}:from:${pIdx}`));
    getWonLineSideLimits(ln, "to").forEach((_, pIdx) => toKeys.push(`${lIdx}:to:${pIdx}`));
  }
  return {
    heading_override: "",
    line_indices: chosen,
    from_limit_keys: fromKeys,
    to_limit_keys: toKeys,
  };
}

(function initPossessionWonModal() {
  let _activeWonId = null;
  let _activeWonFilename = "possession_WON.txt";
  let _activeWonConfig = { mode: "separate", groups: [] };
  let _wonPreviewTimer = null;
  const wonModal = document.getElementById("poss-won-modal");
  const wonPre = document.getElementById("poss-won-text");
  const wonTitle = document.getElementById("poss-won-modal-title");
  const wonHeaderChk = document.getElementById("chk-won-include-header");
  const wonBuilder = document.getElementById("poss-won-builder");
  const wonAddGroupBtn = document.getElementById("btn-won-add-group");

  function getActiveWonPossession() {
    return (STATE.possessions || []).find((p) => p.id === _activeWonId) || null;
  }

  function renderWonBuilder() {
    const poss = getActiveWonPossession();
    const lines = getWonLineEntries(poss);
    const mode = _activeWonConfig?.mode || "separate";

    document.querySelectorAll(".poss-won-mode-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.wonMode === mode);
    });
    wonAddGroupBtn?.classList.toggle("hidden", mode !== "custom");

    if (!wonBuilder) return;
    if (mode === "separate") {
      wonBuilder.classList.add("hidden");
      wonBuilder.innerHTML = "";
      return;
    }

    const groups = Array.isArray(_activeWonConfig.groups) ? _activeWonConfig.groups : [];
    wonBuilder.classList.remove("hidden");
    wonBuilder.innerHTML = groups
      .map((grp, gIdx) => {
        const selectedSet = new Set(grp.line_indices || []);
        const orderedIndices = [
          ...(grp.line_indices || []).filter((i) => i >= 0 && i < lines.length),
          ...lines.map((_, i) => i).filter((i) => !selectedSet.has(i)),
        ];
        const fromSet = new Set(grp.from_limit_keys || []);
        const toSet = new Set(grp.to_limit_keys || []);

        const lineRowsHtml = orderedIndices
          .map((lIdx) => {
            const ln = lines[lIdx];
            const isChecked = selectedSet.has(lIdx);
            const posInSel = (grp.line_indices || []).indexOf(lIdx);
            const lbl = (ln.line_name || "").trim() || `Line ${lIdx + 1}`;
            const isoTag = ln.is_isolated ? `<span class="poss-won-iso-tag">isolated</span>` : "";
            const moveBtns = isChecked
              ? `<span class="poss-won-move-btns">
                  <button type="button" class="btn btn-xs btn-secondary" data-won-move="up" data-gidx="${gIdx}" data-lidx="${lIdx}" ${posInSel <= 0 ? "disabled" : ""} title="Move up">↑</button>
                  <button type="button" class="btn btn-xs btn-secondary" data-won-move="down" data-gidx="${gIdx}" data-lidx="${lIdx}" ${posInSel >= (grp.line_indices || []).length - 1 ? "disabled" : ""} title="Move down">↓</button>
                </span>`
              : "";
            return `
              <div class="poss-won-line-item ${isChecked ? "is-checked" : ""}">
                <label>
                  <input type="checkbox" class="won-grp-line-chk" data-gidx="${gIdx}" data-lidx="${lIdx}" ${isChecked ? "checked" : ""} />
                  <span>${escapeHtml(lbl)}</span>
                  ${isoTag}
                </label>
                ${moveBtns}
              </div>`;
          })
          .join("");

        const buildSideChks = (side, activeSet) => {
          const items = [];
          for (const lIdx of grp.line_indices || []) {
            const ln = lines[lIdx];
            if (!ln) continue;
            const lName = (ln.line_name || "").trim() || `Line ${lIdx + 1}`;
            getWonLineSideLimits(ln, side).forEach((lim, pIdx) => {
              const k = `${lIdx}:${side}:${pIdx}`;
              const limLbl = (lim.label || "Limit").replace(/^(?:SIG|PTS|SIGNAL|POINTS)\s*:\s*/i, "").trim();
              const qual = lim.qualifier && lim.qualifier !== "at" ? ` [${lim.qualifier}]` : "";
              items.push(`
                <label class="poss-won-bp-item">
                  <input type="checkbox" class="won-grp-bp-chk" data-gidx="${gIdx}" data-side="${side}" data-key="${escapeHtml(k)}" ${activeSet.has(k) ? "checked" : ""} />
                  <span>${escapeHtml(limLbl)}${escapeHtml(qual)} <small>(${escapeHtml(lName)})</small></span>
                </label>`);
            });
          }
          return items.length
            ? items.join("")
            : `<span class="poss-muted">Tick at least one line to select blocking points.</span>`;
        };

        const grpTitle = mode === "custom" ? `Entry Group ${gIdx + 1}` : "Merged Entry";
        const removeBtn =
          mode === "custom" && groups.length > 1
            ? `<button type="button" class="btn btn-xs btn-secondary won-rm-grp-btn" data-gidx="${gIdx}" title="Remove group">&times;</button>`
            : "";

        return `
          <div class="poss-won-group-card" data-gidx="${gIdx}">
            <div class="poss-won-group-head">
              <strong>${grpTitle}</strong>
              <input type="text" class="won-grp-heading-input" data-gidx="${gIdx}" value="${escapeHtml(grp.heading_override || "")}" placeholder="Optional custom heading (e.g. ALL LINES)" />
              ${removeBtn}
            </div>
            <div class="poss-won-group-section">
              <div class="poss-won-sec-title">Lines Listed (tick &amp; order)</div>
              <div class="poss-won-lines-list">${lineRowsHtml}</div>
            </div>
            <div class="poss-won-bp-grid">
              <div class="poss-won-bp-col">
                <div class="poss-won-sec-title">From (Start Blocking Points)</div>
                ${buildSideChks("from", fromSet)}
              </div>
              <div class="poss-won-bp-col">
                <div class="poss-won-sec-title">To (End Blocking Points)</div>
                ${buildSideChks("to", toSet)}
              </div>
            </div>
          </div>`;
      })
      .join("");

    wonBuilder.querySelectorAll(".won-grp-heading-input").forEach((inp) => {
      inp.addEventListener("input", () => {
        const g = _activeWonConfig.groups[Number(inp.dataset.gidx)];
        if (!g) return;
        g.heading_override = inp.value;
        scheduleWonPreview();
      });
    });
    wonBuilder.querySelectorAll(".won-grp-line-chk").forEach((chk) => {
      chk.addEventListener("change", () => {
        const gIdx = Number(chk.dataset.gidx);
        const lIdx = Number(chk.dataset.lidx);
        const g = _activeWonConfig.groups[gIdx];
        if (!g) return;
        const arr = g.line_indices || [];
        if (chk.checked) {
          if (!arr.includes(lIdx)) arr.push(lIdx);
          const ln = lines[lIdx];
          if (ln && !ln.is_isolated) {
            getWonLineSideLimits(ln, "from").forEach((_, pIdx) => {
              const k = `${lIdx}:from:${pIdx}`;
              if (!g.from_limit_keys.includes(k)) g.from_limit_keys.push(k);
            });
            getWonLineSideLimits(ln, "to").forEach((_, pIdx) => {
              const k = `${lIdx}:to:${pIdx}`;
              if (!g.to_limit_keys.includes(k)) g.to_limit_keys.push(k);
            });
          }
        } else {
          g.line_indices = arr.filter((i) => i !== lIdx);
          g.from_limit_keys = (g.from_limit_keys || []).filter((k) => !k.startsWith(`${lIdx}:`));
          g.to_limit_keys = (g.to_limit_keys || []).filter((k) => !k.startsWith(`${lIdx}:`));
        }
        renderWonBuilder();
        fetchAndRenderWon(false);
      });
    });
    wonBuilder.querySelectorAll("[data-won-move]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const g = _activeWonConfig.groups[Number(btn.dataset.gidx)];
        const lIdx = Number(btn.dataset.lidx);
        if (!g) return;
        const arr = g.line_indices || [];
        const pos = arr.indexOf(lIdx);
        const swap = btn.dataset.wonMove === "up" ? pos - 1 : pos + 1;
        if (pos >= 0 && swap >= 0 && swap < arr.length) {
          [arr[pos], arr[swap]] = [arr[swap], arr[pos]];
          renderWonBuilder();
          fetchAndRenderWon(false);
        }
      });
    });
    wonBuilder.querySelectorAll(".won-grp-bp-chk").forEach((chk) => {
      chk.addEventListener("change", () => {
        const g = _activeWonConfig.groups[Number(chk.dataset.gidx)];
        if (!g) return;
        const sideKey = chk.dataset.side === "from" ? "from_limit_keys" : "to_limit_keys";
        const k = chk.dataset.key;
        if (!Array.isArray(g[sideKey])) g[sideKey] = [];
        if (chk.checked) {
          if (!g[sideKey].includes(k)) g[sideKey].push(k);
        } else {
          g[sideKey] = g[sideKey].filter((x) => x !== k);
        }
        fetchAndRenderWon(false);
      });
    });
    wonBuilder.querySelectorAll(".won-rm-grp-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const gIdx = Number(btn.dataset.gidx);
        if (_activeWonConfig.groups.length <= 1) return;
        _activeWonConfig.groups.splice(gIdx, 1);
        renderWonBuilder();
        fetchAndRenderWon(false);
      });
    });
  }

  function scheduleWonPreview() {
    if (_wonPreviewTimer) clearTimeout(_wonPreviewTimer);
    _wonPreviewTimer = setTimeout(() => {
      fetchAndRenderWon(false);
    }, 120);
  }

  async function fetchAndRenderWon(saveLayout = false) {
    if (!_activeWonId || !wonPre) return;
    const inc = wonHeaderChk ? wonHeaderChk.checked : true;
    try {
      const res = await fetch(`/api/possessions/${_activeWonId}/won`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          include_header: inc,
          won_config: _activeWonConfig,
          save: Boolean(saveLayout),
        }),
      });
      if (!res.ok) return;
      const data = await res.json();
      _activeWonFilename = data.filename || `possession_${_activeWonId}_WON.txt`;
      if (wonTitle) wonTitle.textContent = `WON Preview — ${data.title || `#${_activeWonId}`}`;
      wonPre.textContent = data.text || "";
      if (saveLayout && data.saved) {
        const poss = getActiveWonPossession();
        if (poss) {
          poss.render_style = {
            ...(poss.render_style || {}),
            won_config: JSON.parse(JSON.stringify(_activeWonConfig)),
          };
        }
        const saveBtn = document.getElementById("btn-save-won-layout");
        if (saveBtn) {
          const orig = saveBtn.textContent;
          saveBtn.textContent = "✓ Saved!";
          setTimeout(() => {
            saveBtn.textContent = orig;
          }, 1500);
        }
      }
    } catch (err) {
      console.error("Failed to fetch WON text:", err);
      wonPre.textContent = "Failed to generate WON text.";
    }
  }

  window.openPossessionWonModal = function (possessionId) {
    _activeWonId = possessionId;
    const poss = getActiveWonPossession();
    const savedCfg = poss?.render_style?.won_config;
    if (savedCfg && typeof savedCfg === "object" && savedCfg.mode) {
      _activeWonConfig = JSON.parse(JSON.stringify(savedCfg));
    } else {
      _activeWonConfig = { mode: "separate", groups: [] };
    }
    wonModal?.classList.remove("hidden");
    renderWonBuilder();
    fetchAndRenderWon(false);
  };

  document.querySelectorAll(".poss-won-mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const newMode = btn.dataset.wonMode || "separate";
      const poss = getActiveWonPossession();
      const lines = getWonLineEntries(poss);
      _activeWonConfig.mode = newMode;
      if (newMode === "merge_all") {
        _activeWonConfig.groups = [buildDefaultMergedGroup(lines)];
      } else if (newMode === "custom") {
        if (!Array.isArray(_activeWonConfig.groups) || !_activeWonConfig.groups.length) {
          _activeWonConfig.groups = [buildDefaultMergedGroup(lines)];
        }
      } else {
        _activeWonConfig.groups = [];
      }
      renderWonBuilder();
      fetchAndRenderWon(false);
    });
  });

  wonAddGroupBtn?.addEventListener("click", () => {
    const poss = getActiveWonPossession();
    const lines = getWonLineEntries(poss);
    if (!Array.isArray(_activeWonConfig.groups)) _activeWonConfig.groups = [];
    const used = new Set(_activeWonConfig.groups.flatMap((g) => g.line_indices || []));
    const unused = lines.map((_, i) => i).filter((i) => !used.has(i));
    _activeWonConfig.groups.push(
      unused.length
        ? buildDefaultMergedGroup(lines, unused)
        : { heading_override: "", line_indices: [], from_limit_keys: [], to_limit_keys: [] }
    );
    renderWonBuilder();
    fetchAndRenderWon(false);
  });

  document.getElementById("btn-save-won-layout")?.addEventListener("click", () => {
    fetchAndRenderWon(true);
  });
  wonHeaderChk?.addEventListener("change", () => fetchAndRenderWon(false));
  document.getElementById("btn-close-won-modal")?.addEventListener("click", () => {
    wonModal?.classList.add("hidden");
  });
  wonModal?.addEventListener("click", (e) => {
    if (e.target === wonModal) wonModal.classList.add("hidden");
  });
  document.getElementById("btn-copy-won")?.addEventListener("click", async () => {
    if (!wonPre) return;
    try {
      await navigator.clipboard.writeText(wonPre.textContent || "");
      const btn = document.getElementById("btn-copy-won");
      if (btn) {
        const orig = btn.textContent;
        btn.textContent = "✓ Copied!";
        setTimeout(() => {
          btn.textContent = orig;
        }, 1500);
      }
    } catch (err) {
      console.error("Copy failed:", err);
    }
  });
  document.getElementById("btn-download-won")?.addEventListener("click", () => {
    if (!wonPre) return;
    const blob = new Blob([wonPre.textContent || ""], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = _activeWonFilename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  });
})();


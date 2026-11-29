/**
 * @fileoverview Inner Worksite (ES Zone) workflow: possession blocking-point
 * confirmation lock, ELR + Miles/Chains mileage picker, adjacent line selection,
 * Nature of Work, and per-worksite plot styling.
 */

const _METERS_PER_MILE = 1609.344;
const _METERS_PER_CHAIN = 20.1168;

/**
 * Convert UK railway Miles & Chains into rounded integer metres.
 *
 * @param {number|string} miles Whole miles.
 * @param {number|string} chains Chains (0–79).
 * @returns {number|null} Distance in metres or null if invalid.
 */
function milesChainsToMeters(miles, chains) {
  const m = Number(miles);
  const c = Number(chains || 0);
  if (Number.isNaN(m) || Number.isNaN(c) || m < 0 || c < 0 || c >= 80) return null;
  return Math.round(m * _METERS_PER_MILE + c * _METERS_PER_CHAIN);
}

/**
 * Convert metres into `{ miles, chains }` (80 chains = 1 mile).
 *
 * @param {number|null|undefined} meters Distance in metres.
 * @returns {{miles: number, chains: number}|null} Miles & chains parts.
 */
function metersToMilesChainsParts(meters) {
  if (meters === null || meters === undefined || Number.isNaN(Number(meters))) return null;
  const totalChains = Math.round(Number(meters) / _METERS_PER_CHAIN);
  const miles = Math.floor(totalChains / 80);
  const chains = totalChains % 80;
  return { miles, chains };
}

/**
 * Format metres as compact UK `133m 40ch` label.
 *
 * @param {number|null|undefined} meters Distance in metres.
 * @returns {string} Formatted miles/chains string.
 */
function formatMilesChainsLabel(meters) {
  const parts = metersToMilesChainsParts(meters);
  if (!parts) return "";
  return `${parts.miles}m ${String(parts.chains).padStart(2, "0")}ch`;
}

/**
 * Check whether an array of spatial line rank indices forms a contiguous adjacent block.
 *
 * @param {Array<number>} ranks Spatial order indices of selected lines.
 * @returns {boolean} True when selected lines are adjacent to each other.
 */
function areSpatialRanksAdjacent(ranks) {
  if (!Array.isArray(ranks) || ranks.length <= 1) return true;
  const uniq = Array.from(new Set(ranks.map(Number))).sort((a, b) => a - b);
  return uniq[uniq.length - 1] - uniq[0] + 1 === uniq.length;
}

/**
 * Confirm (lock) or unlock a possession's blocking points.
 *
 * @param {number} possessionId Possession ID.
 * @param {boolean} confirmed True to confirm/lock, false to unlock.
 */
window.togglePossessionLimitsConfirmed = async function (possessionId, confirmed) {
  const poss = (STATE.possessions || []).find((p) => p.id === possessionId);
  if (!confirmed && poss && (poss.worksites || []).length > 0) {
    const ok = window.confirm(
      `This possession already has ${poss.worksites.length} worksite(s). Unlocking limits lets you edit possession blocking points — continue?`
    );
    if (!ok) return;
  }
  try {
    const res = await fetch(`/api/possessions/${possessionId}/confirm-limits`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirmed: Boolean(confirmed) }),
    });
    if (res.ok) {
      await loadPossessions();
    }
  } catch (err) {
    console.error("Failed to update limits confirmation:", err);
  }
};

(function initPossessionWorksiteForm() {
  let _wsElrRanges = [];
  let _wsLineElrRanges = {};
  let _wsOrderedLines = [];

  function setWorksiteError(msg, showSnapBtn = false) {
    const el = document.getElementById("poss-ws-error");
    if (!el) return;
    if (msg) {
      el.innerHTML = `<span>${escapeHtml(msg)}</span>${
        showSnapBtn
          ? ` <button type="button" class="btn btn-xs btn-accent" id="btn-ws-snap-bounds" style="margin-left:6px;">✂️ Snap to Safe Range</button>`
          : ""
      }`;
      el.classList.remove("hidden");
      if (showSnapBtn) {
        document.getElementById("btn-ws-snap-bounds")?.addEventListener("click", () => {
          const elrCode = document.getElementById("poss-ws-elr")?.value;
          if (elrCode) {
            prefillMileageFromElr(elrCode);
            validateWorksiteLineSelection();
          }
        });
      }
    } else {
      el.innerHTML = "";
      el.classList.add("hidden");
    }
  }

  function updateSelectedElrHint() {
    const sel = document.getElementById("poss-ws-elr");
    const hint = document.getElementById("poss-ws-elr-hint");
    if (!sel || !hint) return;
    const chosen = _wsElrRanges.find((r) => r.elr === sel.value);
    if (chosen) {
      hint.textContent = `Covered by possession: ${chosen.min_mc} – ${chosen.max_mc} (${chosen.min_meters}m – ${chosen.max_meters}m)`;
    } else {
      hint.textContent = "Enter ELR & Miles/Chains within the possession limits.";
    }
  }

  function prefillMileageFromElr(elrCode) {
    const chosen = _wsElrRanges.find((r) => r.elr === elrCode);
    if (!chosen) return;
    // Prefer the safe common intersection across all lines covering elrCode so default All Lines is always valid
    let lo = chosen.min_meters;
    let hi = chosen.max_meters;
    const lineNames = Object.keys(_wsLineElrRanges || {});
    if (lineNames.length) {
      let commonLo = -Infinity;
      let commonHi = Infinity;
      let count = 0;
      for (const ln of lineNames) {
        const rng = _wsLineElrRanges[ln]?.[elrCode];
        if (rng) {
          commonLo = Math.max(commonLo, rng.min_meters);
          commonHi = Math.min(commonHi, rng.max_meters);
          count += 1;
        }
      }
      if (count > 0 && commonLo < commonHi) {
        lo = commonLo;
        hi = commonHi;
      }
    }
    const sParts = metersToMilesChainsParts(lo);
    const eParts = metersToMilesChainsParts(hi);
    if (sParts) {
      document.getElementById("poss-ws-from-miles").value = sParts.miles;
      document.getElementById("poss-ws-from-chains").value = sParts.chains;
    }
    if (eParts) {
      document.getElementById("poss-ws-to-miles").value = eParts.miles;
      document.getElementById("poss-ws-to-chains").value = eParts.chains;
    }
  }

  function validateWorksiteBounds(allLines, selectedLines) {
    const elr = (document.getElementById("poss-ws-elr")?.value || "").trim().toUpperCase();
    const sm = milesChainsToMeters(
      document.getElementById("poss-ws-from-miles")?.value,
      document.getElementById("poss-ws-from-chains")?.value
    );
    const em = milesChainsToMeters(
      document.getElementById("poss-ws-to-miles")?.value,
      document.getElementById("poss-ws-to-chains")?.value
    );
    if (!elr || sm === null || em === null) return [];
    const wsLo = Math.min(sm, em);
    const wsHi = Math.max(sm, em);
    const tol = 25;
    const targetLines = allLines
      ? _wsOrderedLines.map((x) => x.line_name).filter((n) => _wsLineElrRanges[n])
      : selectedLines;
    const errs = [];
    for (const ln of targetLines) {
      const rng = _wsLineElrRanges[ln]?.[elr];
      if (!rng) {
        errs.push(`${ln}: does not cover ELR ${elr} in this possession.`);
      } else if (wsLo < rng.min_meters - tol || wsHi > rng.max_meters + tol) {
        errs.push(`${ln}: strays outside possession limits on ${elr} (allowed ${rng.min_mc} – ${rng.max_mc}).`);
      }
    }
    return errs;
  }

  function validateWorksiteLineSelection() {
    const allChk = document.getElementById("poss-ws-all-lines");
    let allLines = Boolean(allChk?.checked);
    let selectedLines = [];
    if (!allLines) {
      const checked = Array.from(document.querySelectorAll(".poss-ws-line-chk:checked"));
      if (!checked.length) {
        setWorksiteError("Select at least one line (or tick All Lines).");
        return { valid: false, allLines: false, selectedLines: [] };
      }
      const ranks = checked.map((c) => Number(c.dataset.rank));
      selectedLines = checked.map((c) => c.value);
      if (!areSpatialRanksAdjacent(ranks)) {
        setWorksiteError("Selected lines must be adjacent to each other.");
        return { valid: false, allLines: false, selectedLines };
      }
    }
    const boundErrs = validateWorksiteBounds(allLines, selectedLines);
    if (boundErrs.length) {
      setWorksiteError(`⚠️ ${boundErrs.join(" ")}`, true);
      return { valid: false, allLines, selectedLines };
    }
    setWorksiteError("");
    return { valid: true, allLines, selectedLines };
  }

  function renderWorksiteLineCheckboxes(allLines, selectedLines) {
    const box = document.getElementById("poss-ws-lines-box");
    const listEl = document.getElementById("poss-ws-lines-list");
    const allChk = document.getElementById("poss-ws-all-lines");
    if (!box || !listEl || !allChk) return;
    allChk.checked = Boolean(allLines);
    box.classList.toggle("hidden", Boolean(allLines));
    const selSet = new Set(selectedLines || []);
    listEl.innerHTML = _wsOrderedLines
      .map(
        (ln) => `
      <label class="poss-ws-line-item">
        <input type="checkbox" class="poss-ws-line-chk" value="${escapeHtml(ln.line_name)}" data-rank="${ln.spatial_order}" ${selSet.has(ln.line_name) ? "checked" : ""} />
        <span>${escapeHtml(ln.line_name)}</span>
      </label>`
      )
      .join("");
    listEl.querySelectorAll(".poss-ws-line-chk").forEach((chk) => {
      chk.addEventListener("change", validateWorksiteLineSelection);
    });
  }

  async function openWorksiteModal(possessionId, existingWs = null) {
    const poss = (STATE.possessions || []).find((p) => p.id === possessionId);
    if (!poss) return;
    if (!poss.limits_confirmed && !existingWs) {
      window.alert("Please confirm the possession blocking points first before adding worksites.");
      return;
    }
    document.getElementById("poss-form")?.classList.add("hidden");
    const wsForm = document.getElementById("poss-ws-form");
    if (!wsForm) return;
    wsForm.reset();
    setWorksiteError("");

    document.getElementById("poss-ws-parent-id").value = possessionId;
    document.getElementById("poss-ws-edit-id").value = existingWs ? existingWs.id : "";
    document.getElementById("poss-ws-form-title").textContent = existingWs
      ? `Edit Worksite — ${existingWs.title}`
      : "Add Inner Worksite (ES Zone)";
    document.getElementById("poss-ws-submit-btn").textContent = existingWs ? "Save Worksite" : "Add Worksite";

    // Fetch covered ELRs, per-line ELR bounds & spatially ordered possession line titles
    _wsElrRanges = [];
    _wsLineElrRanges = {};
    _wsOrderedLines = [];
    try {
      const res = await fetch(`/api/possessions/${possessionId}/elr-ranges`);
      if (res.ok) {
        const data = await res.json();
        _wsElrRanges = data.elr_ranges || [];
        _wsLineElrRanges = data.line_elr_ranges || {};
        _wsOrderedLines = data.ordered_lines || [];
      }
    } catch (err) {
      console.error("Failed to fetch possession ELR ranges:", err);
    }

    const elrSel = document.getElementById("poss-ws-elr");
    if (elrSel) {
      if (_wsElrRanges.length) {
        elrSel.innerHTML = _wsElrRanges
          .map(
            (r) =>
              `<option value="${escapeHtml(r.elr)}">${escapeHtml(r.elr)} (${escapeHtml(r.min_mc)} – ${escapeHtml(r.max_mc)})</option>`
          )
          .join("");
      } else {
        const fallbackElr = (poss.elr || "").trim().toUpperCase() || "ELR";
        elrSel.innerHTML = `<option value="${escapeHtml(fallbackElr)}">${escapeHtml(fallbackElr)}</option>`;
      }
    }

    if (existingWs) {
      document.getElementById("poss-ws-title").value = existingWs.title || "";
      document.getElementById("poss-ws-es").value = existingWs.es_name || "";
      document.getElementById("poss-ws-nature").value = existingWs.nature_of_work || "";
      document.getElementById("poss-ws-color").value = existingWs.color || "#06b6d4";
      const rs = existingWs.render_style || {};
      document.getElementById("poss-ws-border-style").value = rs.border_style || "dashed";
      const opPct = Math.round((typeof rs.fill_opacity === "number" ? rs.fill_opacity : 0.22) * 100);
      document.getElementById("poss-ws-fill-opacity").value = opPct;
      document.getElementById("poss-ws-fill-opacity-val").textContent = `${opPct}%`;
      if (existingWs.elr && elrSel) elrSel.value = existingWs.elr;
      const sP = metersToMilesChainsParts(existingWs.start_meters);
      const eP = metersToMilesChainsParts(existingWs.end_meters);
      if (sP) {
        document.getElementById("poss-ws-from-miles").value = sP.miles;
        document.getElementById("poss-ws-from-chains").value = sP.chains;
      }
      if (eP) {
        document.getElementById("poss-ws-to-miles").value = eP.miles;
        document.getElementById("poss-ws-to-chains").value = eP.chains;
      }
      renderWorksiteLineCheckboxes(existingWs.all_lines !== false, existingWs.selected_lines || []);
    } else {
      document.getElementById("poss-ws-color").value = "#06b6d4";
      document.getElementById("poss-ws-border-style").value = "dashed";
      document.getElementById("poss-ws-fill-opacity").value = 22;
      document.getElementById("poss-ws-fill-opacity-val").textContent = "22%";
      if (elrSel && elrSel.value) prefillMileageFromElr(elrSel.value);
      renderWorksiteLineCheckboxes(true, []);
    }

    updateSelectedElrHint();
    validateWorksiteLineSelection();
    wsForm.classList.remove("hidden");
  }

  window.openAddWorksiteForm = function (possessionId) {
    openWorksiteModal(possessionId, null);
  };

  window.openEditWorksiteForm = function (possessionId, worksiteId) {
    const poss = (STATE.possessions || []).find((p) => p.id === possessionId);
    const ws = (poss?.worksites || []).find((w) => w.id === worksiteId);
    if (ws) openWorksiteModal(possessionId, ws);
  };

  document.getElementById("poss-ws-elr")?.addEventListener("change", (e) => {
    updateSelectedElrHint();
    if (!document.getElementById("poss-ws-edit-id")?.value) {
      prefillMileageFromElr(e.target.value);
    }
    validateWorksiteLineSelection();
  });

  ["poss-ws-from-miles", "poss-ws-from-chains", "poss-ws-to-miles", "poss-ws-to-chains"].forEach((id) => {
    document.getElementById(id)?.addEventListener("input", validateWorksiteLineSelection);
  });

  document.getElementById("poss-ws-all-lines")?.addEventListener("change", (e) => {
    document.getElementById("poss-ws-lines-box")?.classList.toggle("hidden", e.target.checked);
    validateWorksiteLineSelection();
  });

  document.getElementById("poss-ws-fill-opacity")?.addEventListener("input", (e) => {
    const lbl = document.getElementById("poss-ws-fill-opacity-val");
    if (lbl) lbl.textContent = `${e.target.value}%`;
  });

  document.getElementById("poss-ws-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const pid = document.getElementById("poss-ws-parent-id").value;
    const editWsId = document.getElementById("poss-ws-edit-id").value;
    if (!pid) return;
    const titleVal = (document.getElementById("poss-ws-title")?.value || "").trim();
    if (!titleVal) {
      setWorksiteError("Enter a Worksite Title.");
      return;
    }

    const lineCheck = validateWorksiteLineSelection();
    if (!lineCheck.valid) return;

    const startM = milesChainsToMeters(
      document.getElementById("poss-ws-from-miles").value,
      document.getElementById("poss-ws-from-chains").value
    );
    const endM = milesChainsToMeters(
      document.getElementById("poss-ws-to-miles").value,
      document.getElementById("poss-ws-to-chains").value
    );
    if (startM === null || endM === null) {
      setWorksiteError("Enter valid From and To Miles & Chains (chains must be 0–79).");
      return;
    }

    const elrVal = (document.getElementById("poss-ws-elr")?.value || "").trim().toUpperCase();
    const payload = {
      title: document.getElementById("poss-ws-title").value.trim(),
      es_name: document.getElementById("poss-ws-es").value.trim() || null,
      elr: elrVal || null,
      nature_of_work: document.getElementById("poss-ws-nature").value.trim() || null,
      color: document.getElementById("poss-ws-color").value || "#06b6d4",
      render_style: {
        border_style: document.getElementById("poss-ws-border-style").value || "dashed",
        fill_opacity: Number(document.getElementById("poss-ws-fill-opacity").value || 22) / 100,
      },
      all_lines: lineCheck.allLines,
      selected_lines: lineCheck.selectedLines,
      wmb_start_label: `${elrVal} ${formatMilesChainsLabel(startM)}`.trim(),
      wmb_end_label: `${elrVal} ${formatMilesChainsLabel(endM)}`.trim(),
      start_meters: startM,
      end_meters: endM,
    };

    const url = editWsId
      ? `/api/possessions/${pid}/worksites/${editWsId}`
      : `/api/possessions/${pid}/worksites`;
    const method = editWsId ? "PATCH" : "POST";

    try {
      const res = await fetch(url, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        setWorksiteError(errData.detail || "Failed to save worksite.");
        return;
      }
      document.getElementById("poss-ws-form")?.classList.add("hidden");
      await loadPossessions();
      if (typeof focusPossession === "function") focusPossession(Number(pid));
    } catch (err) {
      console.error("Failed to save worksite:", err);
      setWorksiteError("Network error while saving worksite.");
    }
  });
})();


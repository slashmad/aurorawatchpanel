// Coronal Hole Calendar: observed central-meridian passages, expected high-speed
// stream (HSS) windows and recurrence predictions one or more rotations ahead.
(function () {
  "use strict";

  const OVERLAY_ID = "chcal-overlay";
  const BTN_ID = "btn-open-ch-calendar";
  const STYLE_ID = "chcal-style";
  const API = "/api/coronal_holes/grouped";

  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const dayKey = (d) => d.toISOString().slice(0, 10);
  const fmtDay = (iso) => iso ? new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" }) : "–";
  const fmtTime = (iso) => iso ? new Date(iso).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "UTC" }) + " UTC" : "–";

  const css = `
  #${OVERLAY_ID}{position:fixed;inset:0;display:none;z-index:9999}
  #${OVERLAY_ID}[data-open="1"]{display:block}
  #${OVERLAY_ID} .chcal-backdrop{position:absolute;inset:0;background:rgba(0,0,0,.6)}
  #${OVERLAY_ID} .chcal-modal{position:absolute;inset:4% 6%;background:#0b0f14;border:1px solid #1f2937;border-radius:16px;
    box-shadow:0 10px 40px rgba(0,0,0,.35);display:flex;flex-direction:column;padding:14px 16px;gap:10px;color:#e5e7eb;overflow:auto}
  .chcal-header{display:flex;align-items:center;justify-content:space-between;gap:12px}
  .chcal-header h3{margin:0;font-size:1.1rem}
  .chcal-close{background:transparent;border:0;color:#9ca3af;font-size:1.8rem;line-height:1;cursor:pointer}
  .chcal-toolbar{display:flex;align-items:center;gap:12px;justify-content:center}
  .chcal-nav{border:0;background:#111827;color:#e5e7eb;padding:.25rem .7rem;border-radius:8px;cursor:pointer}
  .chcal-month{min-width:200px;text-align:center;font-weight:600}
  .chcal-legend{display:flex;flex-wrap:wrap;gap:14px;justify-content:center;font-size:.82rem;opacity:.85}
  .chcal-legend span{display:inline-flex;align-items:center;gap:6px}
  .chcal-grid-head,.chcal-grid{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:6px}
  .chcal-grid-head div{opacity:.7;text-align:center;font-size:.85rem}
  .chcal-cell{min-height:74px;background:#0f172a;border:1px solid #1f2937;border-radius:10px;padding:5px 6px;position:relative;cursor:pointer;overflow:hidden}
  .chcal-cell[aria-disabled="true"]{visibility:hidden}
  .chcal-cell.is-today{border-color:#60a5fa}
  .chcal-cell.is-selected{outline:2px solid #fbbf24}
  .chcal-day{font-size:.9rem;opacity:.9}
  .chcal-tags{display:flex;flex-wrap:wrap;gap:3px;margin-top:3px}
  .chcal-tag{font-size:.7rem;padding:0 5px;border-radius:8px;border:1px solid transparent;white-space:nowrap}
  .chcal-tag.pos{background:#7f1d1d;border-color:#f87171}
  .chcal-tag.neg{background:#1e3a8a;border-color:#60a5fa}
  .chcal-tag.mixed{background:#374151;border-color:#9ca3af}
  .chcal-tag.pred{background:transparent;border-style:dashed}
  .chcal-tag.highlat{opacity:.55}
  .chcal-hss{position:absolute;left:0;right:0;bottom:0;height:6px;background:#f59e0b}
  .chcal-hss.pred{background:repeating-linear-gradient(90deg,#f59e0b 0 6px,transparent 6px 10px)}
  .chcal-swatch{width:14px;height:6px;background:#f59e0b;display:inline-block}
  .chcal-swatch.pred{background:repeating-linear-gradient(90deg,#f59e0b 0 4px,transparent 4px 7px)}
  .chcal-details{border-top:1px solid #1f2937;padding-top:10px;display:grid;gap:10px;grid-template-columns:repeat(auto-fill,minmax(260px,1fr))}
  .chcal-item{background:#0b1220;border:1px solid #1f2937;border-radius:12px;padding:8px 10px;font-size:.88rem;line-height:1.45}
  .chcal-item.pred{border-style:dashed}
  .chcal-item img{display:block;width:100%;height:auto;border-radius:8px;margin-top:6px}
  .chcal-empty{opacity:.65}
  @media (max-width:700px){#${OVERLAY_ID} .chcal-modal{inset:0;border-radius:0}.chcal-cell{min-height:60px}}
  `;

  function injectStyleOnce() {
    if (document.getElementById(STYLE_ID)) return;
    const s = document.createElement("style");
    s.id = STYLE_ID;
    s.textContent = css;
    document.head.appendChild(s);
  }

  function ensureOverlay() {
    let overlay = document.getElementById(OVERLAY_ID);
    if (overlay) return overlay;
    overlay = document.createElement("div");
    overlay.id = OVERLAY_ID;
    overlay.innerHTML = `
      <div class="chcal-backdrop" data-chcal-close></div>
      <div class="chcal-modal" role="dialog" aria-label="Coronal Hole Calendar">
        <div class="chcal-header">
          <h3>Coronal Hole Calendar</h3>
          <button class="chcal-close" data-chcal-close aria-label="Close">×</button>
        </div>
        <div class="chcal-toolbar">
          <button data-nav="prev" class="chcal-nav" aria-label="Previous month">◀</button>
          <span class="chcal-month"></span>
          <button data-nav="next" class="chcal-nav" aria-label="Next month">▶</button>
        </div>
        <div class="chcal-legend">
          <span><span class="chcal-tag pos">CH +</span> central-meridian passage, positive</span>
          <span><span class="chcal-tag neg">CH −</span> negative</span>
          <span><span class="chcal-tag pos pred">CH</span> predicted recurrence</span>
          <span><span class="chcal-swatch"></span> expected HSS (2–4 d after passage)</span>
          <span><span class="chcal-swatch pred"></span> predicted HSS</span>
        </div>
        <div class="chcal-grid-head"></div>
        <div class="chcal-grid"></div>
        <div class="chcal-details"></div>
      </div>`;
    document.body.appendChild(overlay);
    const head = overlay.querySelector(".chcal-grid-head");
    ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].forEach(w => {
      const d = document.createElement("div");
      d.textContent = w;
      head.appendChild(d);
    });
    return overlay;
  }

  function setOpen(overlay, open) {
    overlay.setAttribute("data-open", open ? "1" : "0");
    document.body.style.overflow = open ? "hidden" : "";
  }

  const polClass = (it) => it.polarity === "+" ? "pos" : it.polarity === "-" ? "neg" : "mixed";
  const name = (it) => it.swpc_number != null ? `CH ${it.swpc_number}` : `#${it.track_id}`;

  // Map every UTC day to the passages and HSS windows that touch it.
  function buildDays(payload) {
    const days = Object.create(null);
    const get = (k) => (days[k] ||= { cm: [], hss: [] });
    const add = (it, predicted) => {
      if (it.cm_passage) get(it.cm_passage.slice(0, 10)).cm.push({ ...it, predicted });
      if (it.hss_start && it.hss_end) {
        const end = new Date(it.hss_end);
        for (let d = new Date(it.hss_start.slice(0, 10) + "T00:00:00Z"); d <= end; d.setUTCDate(d.getUTCDate() + 1)) {
          get(dayKey(d)).hss.push({ ...it, predicted });
        }
      }
    };
    (payload.observed || []).forEach(it => add(it, false));
    (payload.predictions || []).forEach(it => add(it, true));
    return days;
  }

  function itemHtml(it, kind) {
    const pol = it.polarity === "+" ? "positive" : it.polarity === "-" ? "negative" : "mixed / unknown";
    const b = it.b_mean_g != null ? ` (${it.b_mean_g > 0 ? "+" : ""}${it.b_mean_g.toFixed(1)} G)` : "";
    const swpc = it.swpc_number != null
      ? `SWPC CH ${esc(it.swpc_number)} (${it.swpc_source === "manual" ? "entered manually" : "from synoptic map"})`
      : `Track #${esc(it.track_id)} (no SWPC number)`;
    const lat = it.lat_deg != null ? `${it.lat_deg >= 0 ? "N" : "S"}${Math.abs(Math.round(it.lat_deg))}°` : "–";
    const header = kind === "hss" ? "High-speed stream expected" : it.predicted ? "Predicted passage" : "Central-meridian passage";
    return `
      <div class="chcal-item ${it.predicted ? "pred" : ""}">
        <b>${esc(header)}: ${esc(name(it))}</b><br>
        ${esc(swpc)}<br>
        Polarity: ${esc(pol + b)} · latitude ${esc(lat)}${it.geoeffective ? "" : " (high latitude, Earth impact less likely)"}<br>
        Max area: ${esc(it.max_area_pct != null ? it.max_area_pct.toFixed(1) : "–")} % of the visible hemisphere<br>
        CM passage: ${esc(fmtTime(it.cm_passage))}<br>
        HSS window: ${esc(fmtDay(it.hss_start))} – ${esc(fmtDay(it.hss_end))}
        ${it.predicted ? `<br>Recurrence of the ${esc(fmtDay(it.ref_cm_passage))} passage, ${esc(it.rotation_offset)} rotation(s) later · confidence ${Math.round((it.confidence || 0) * 100)} %` : ""}
        ${it.overlay_url ? `<img loading="lazy" src="${esc(it.overlay_url)}" alt="${esc(name(it))} in SDO/AIA 211">` : ""}
      </div>`;
  }

  function renderDetails(el, key, entry) {
    if (!entry || (!entry.cm.length && !entry.hss.length)) {
      el.innerHTML = `<div class="chcal-empty">${esc(key)}: no coronal hole passage or expected high-speed stream.</div>`;
      return;
    }
    const seen = new Set();
    const hss = entry.hss.filter(it => {
      const k = `${it.track_id}-${it.predicted}-${it.cm_passage}`;
      if (seen.has(k)) return false;
      seen.add(k);
      return true;
    });
    el.innerHTML = entry.cm.map(it => itemHtml(it, "cm")).join("") + hss.map(it => itemHtml(it, "hss")).join("");
  }

  async function openCalendar(overlay) {
    setOpen(overlay, true);
    const now = new Date();
    let y = now.getUTCFullYear();
    let m = now.getUTCMonth();
    const elTitle = overlay.querySelector(".chcal-month");
    const elGrid = overlay.querySelector(".chcal-grid");
    const elDetails = overlay.querySelector(".chcal-details");

    async function renderMonth() {
      elTitle.textContent = new Date(Date.UTC(y, m, 1)).toLocaleString("en-GB", { month: "long", year: "numeric", timeZone: "UTC" });
      elGrid.innerHTML = "";
      elDetails.innerHTML = '<div class="chcal-empty">Loading…</div>';
      let payload;
      try {
        const url = new URL(API, window.location.origin);
        url.searchParams.set("month", `${y}-${String(m + 1).padStart(2, "0")}`);
        const r = await fetch(url, { cache: "no-cache" });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        payload = await r.json();
      } catch (err) {
        elDetails.innerHTML = `<div class="chcal-empty">Could not load data (${esc(err.message)}).</div>`;
        return;
      }
      const days = buildDays(payload);
      const firstDow = (new Date(Date.UTC(y, m, 1)).getUTCDay() + 6) % 7;
      const daysInMonth = new Date(Date.UTC(y, m + 1, 0)).getUTCDate();
      const todayKey = dayKey(new Date());
      for (let i = 0; i < firstDow; i++) {
        const ph = document.createElement("div");
        ph.className = "chcal-cell";
        ph.setAttribute("aria-disabled", "true");
        elGrid.appendChild(ph);
      }
      for (let d = 1; d <= daysInMonth; d++) {
        const key = dayKey(new Date(Date.UTC(y, m, d)));
        const entry = days[key];
        const cell = document.createElement("div");
        cell.className = "chcal-cell" + (key === todayKey ? " is-today" : "");
        cell.tabIndex = 0;
        const tags = (entry?.cm || []).map(it =>
          `<span class="chcal-tag ${polClass(it)} ${it.predicted ? "pred" : ""} ${it.geoeffective ? "" : "highlat"}">${esc(name(it))} ${esc(it.polarity === "-" ? "−" : it.polarity || "")}</span>`).join("");
        const hss = entry?.hss?.length
          ? `<div class="chcal-hss ${entry.hss.every(it => it.predicted) ? "pred" : ""}" title="Expected high-speed stream"></div>` : "";
        cell.innerHTML = `<div class="chcal-day">${d}</div><div class="chcal-tags">${tags}</div>${hss}`;
        const select = () => {
          elGrid.querySelectorAll(".is-selected").forEach(c => c.classList.remove("is-selected"));
          cell.classList.add("is-selected");
          renderDetails(elDetails, key, entry);
        };
        cell.addEventListener("click", select);
        cell.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(); } });
        elGrid.appendChild(cell);
        if (key === todayKey) select();
      }
      if (!elGrid.querySelector(".is-selected")) {
        elDetails.innerHTML = `<div class="chcal-empty">Data analysed up to ${esc(fmtTime(payload.observed_until))}. Select a day.</div>`;
      }
    }

    overlay.querySelector(".chcal-toolbar").onclick = (ev) => {
      const b = ev.target.closest("[data-nav]");
      if (!b) return;
      m += b.dataset.nav === "prev" ? -1 : 1;
      if (m < 0) { m = 11; y--; }
      if (m > 11) { m = 0; y++; }
      renderMonth();
    };
    await renderMonth();
  }

  function init() {
    injectStyleOnce();
    const overlay = ensureOverlay();
    document.addEventListener("click", (ev) => {
      if (ev.target.closest(`#${BTN_ID}, [data-chcal-open]`)) { ev.preventDefault(); openCalendar(overlay); }
      if (ev.target.closest("[data-chcal-close]")) { ev.preventDefault(); setOpen(overlay, false); }
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && overlay.getAttribute("data-open") === "1") setOpen(overlay, false);
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init, { once: true });
  } else {
    init();
  }
})();

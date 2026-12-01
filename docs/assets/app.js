/* =========================================================
   Sarraf Pulse (نبض الصرف) — Real-Time Client Application
   ========================================================= */

(() => {
  "use strict";

  const STATE = {
    latest: null,
    history: [],
    unitMode: "native", // "native" | "1" | "100"
    chartSeries: "iran", // "iran" | "iraq" | "cross"
    pollSeconds: 60,
    countdown: 60,
  };

  const $ = (id) => document.getElementById(id);

  // Number formatters (Latin digits with clean commas for financial clarity)
  const fmtInt = (n) => (n == null || Number.isNaN(n) ? "—" : Math.round(n).toLocaleString("en-US"));
  const fmtDec = (n, d = 2) =>
    n == null || Number.isNaN(n)
      ? "—"
      : Number(n).toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: d });

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.classList.remove("show"), 2600);
  }

  /* ---------------- Theme ---------------- */
  function initTheme() {
    const saved = localStorage.getItem("sarraf_theme") || "dark";
    document.documentElement.setAttribute("data-theme", saved);
    $("theme-toggle").addEventListener("click", () => {
      const cur = document.documentElement.getAttribute("data-theme");
      const next = cur === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", next);
      localStorage.setItem("sarraf_theme", next);
      renderMainChart();
      renderAllSparklines();
    });
  }

  /* ---------------- Live Clocks ---------------- */
  function updateClocks() {
    const now = new Date();
    const opts = { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false };
    try {
      $("clock-baghdad").textContent = new Intl.DateTimeFormat("en-GB", { ...opts, timeZone: "Asia/Baghdad" }).format(now);
      $("clock-tehran").textContent = new Intl.DateTimeFormat("en-GB", { ...opts, timeZone: "Asia/Tehran" }).format(now);
    } catch {
      $("clock-baghdad").textContent = now.toISOString().slice(11, 19);
      $("clock-tehran").textContent = now.toISOString().slice(11, 19);
    }
    if (STATE.latest?.updated_epoch) {
      $("last-updated-rel").textContent = formatRelativeArabic(STATE.latest.updated_epoch);
    }
  }

  function formatRelativeArabic(epochSec) {
    const diff = Math.max(0, Math.floor(Date.now() / 1000) - epochSec);
    if (diff < 60) return `منذ ${diff} ثانية`;
    const mins = Math.floor(diff / 60);
    if (mins < 60) return `منذ ${mins} دقيقة`;
    const hrs = Math.floor(mins / 60);
    if (hrs < 24) return `منذ ${hrs} ساعة`;
    const days = Math.floor(hrs / 24);
    return `منذ ${days} يوم`;
  }

  /* ---------------- Fetch Live JSON ---------------- */
  async function fetchData(manual = false) {
    const btn = $("refresh-btn");
    if (manual) btn.classList.add("spinning");
    const bust = `?t=${Date.now()}`;
    try {
      const [latestRes, histRes] = await Promise.all([
        fetch(`./data/latest.json${bust}`, { cache: "no-store" }),
        fetch(`./data/history.json${bust}`, { cache: "no-store" }).catch(() => null),
      ]);
      if (!latestRes.ok) throw new Error(`HTTP ${latestRes.status}`);
      const latest = await latestRes.json();
      const history = histRes && histRes.ok ? await histRes.json() : [];

      STATE.latest = latest;
      STATE.history = Array.isArray(history) ? history : [];
      STATE.countdown = STATE.pollSeconds;

      renderAll(manual);
      if (manual) showToast("تم تحديث الأسعار من الوكيل بنجاح");
    } catch (err) {
      console.error("Failed to fetch rates:", err);
      if (manual) showToast("تعذر تحديث البيانات حالياً");
    } finally {
      if (manual) setTimeout(() => btn.classList.remove("spinning"), 400);
    }
  }

  /* ---------------- Render All ---------------- */
  function renderAll(flash = false) {
    const d = STATE.latest;
    if (!d) return;

    renderHeaderAndIndicators(d);
    renderRateCards(d, flash);
    renderCrossAndSpreads(d);
    renderTehranExchanges(d);
    renderAgentTelemetry(d);
    updateConverter();
    renderAllSparklines();
    renderMainChart();
  }

  function renderHeaderAndIndicators(d) {
    const pill = $("agent-status-pill");
    const stText = $("agent-status-text");
    if (d.agent?.status === "operational") {
      pill.classList.remove("degraded");
      stText.textContent = "الوكيل الذكي يعمل 24/7 • متصل";
    } else {
      pill.classList.add("degraded");
      stText.textContent = "الوكيل يعمل بوضع احتياطي";
    }

    $("last-updated-rel").textContent = formatRelativeArabic(d.updated_epoch);
    $("sources-summary-badge").textContent = `${d.agent?.healthy_sources ?? 0}/${d.agent?.total_sources ?? 0} مصادر متصلة`;

    if (d.indicators?.gold_oz_usd?.price) {
      $("gold-price").textContent = `$${fmtInt(d.indicators.gold_oz_usd.price)}`;
    }
    if (d.indicators?.brent_usd?.price) {
      $("brent-price").textContent = `$${fmtDec(d.indicators.brent_usd.price, 2)}`;
    }

    const exact = new Date(d.updated_at_utc);
    $("footer-exact-time").textContent = `UTC: ${d.updated_at_utc} • Local: ${exact.toLocaleString("ar-IQ")}`;

    const fullApiUrl = new URL("./data/latest.json", window.location.href).href;
    $("api-endpoint-url").textContent = fullApiUrl;
  }

  function setDeltaBadge(el, dir, pct) {
    el.className = `delta-badge ${dir || "flat"}`;
    const arrow = dir === "up" ? "▲" : dir === "down" ? "▼" : "•";
    el.textContent = `${arrow} ${fmtDec(pct ?? 0, 2)}%`;
  }

  function setPrice(el, text, flash) {
    el.textContent = text;
    if (flash) {
      el.classList.remove("flash");
      void el.offsetWidth;
      el.classList.add("flash");
    }
  }

  function renderRateCards(d, flash) {
    const mode = STATE.unitMode;
    const irtMult = mode === "100" ? 100 : 1;
    const iqdUse100 = mode !== "1";

    // 1. Iran Street
    const irSt = d.iran.street;
    setPrice($("irt-street-price"), fmtInt(irSt.toman * irtMult), flash);
    $("irt-street-unit").textContent = irtMult === 100 ? "تومان / $100" : "تومان / $1";
    $("irt-street-source").textContent = irSt.source || "السوق الحر — طهران";
    $("irt-street-alt").textContent =
      irtMult === 100
        ? `الدولار الواحد: ${fmtInt(irSt.toman)} تومان`
        : `بالريال الإيراني: ${fmtInt(irSt.rial)} ريال`;
    setDeltaBadge($("irt-street-delta"), irSt.direction, irSt.change_pct);

    if (d.iran.usdt_24_7?.toman) {
      $("irt-usdt-val").textContent = fmtInt(d.iran.usdt_24_7.toman * irtMult);
    }

    const low = (irSt.low_toman || irSt.toman) * irtMult;
    const high = (irSt.high_toman || irSt.toman) * irtMult;
    $("irt-street-low").textContent = fmtInt(low);
    $("irt-street-high").textContent = fmtInt(high);
    const pctPos = high > low ? Math.min(100, Math.max(8, ((irSt.toman * irtMult - low) / (high - low)) * 100)) : 65;
    $("irt-street-range").style.width = `${pctPos}%`;

    // 2. Iran Bourse (ICE)
    const irBo = d.iran.bourse;
    setPrice($("irt-bourse-price"), fmtInt(irBo.toman * irtMult), flash);
    $("irt-bourse-unit").textContent = irtMult === 100 ? "تومان / $100" : "تومان / $1";
    $("irt-bourse-source").textContent = irBo.source || "مركز مبادلة العملات (ICE)";
    $("irt-bourse-alt").textContent =
      irtMult === 100
        ? `الدولار الواحد: ${fmtInt(irBo.toman)} تومان`
        : `بالريال: ${fmtInt(irBo.rial)} ريال`;
    $("irt-gap-badge").textContent = `فجوة الشارع +${fmtDec(d.iran.gap_pct, 1)}%`;
    $("irt-bourse-diff").textContent = `الفرق عن الشارع: +${fmtInt(d.iran.gap_toman * irtMult)} تومان`;
    $("irt-transfer-sell").textContent = `${fmtInt((irBo.transfer_sell_toman || irBo.toman) * irtMult)} ت`;
    $("irt-transfer-buy").textContent = `${fmtInt((irBo.transfer_buy_toman || irBo.toman) * irtMult)} ت`;

    // 3. Iraq Street
    const iqSt = d.iraq.street;
    const iqStVal = iqdUse100 ? iqSt.per_100_usd : iqSt.per_1_usd;
    setPrice($("iqd-street-price"), iqdUse100 ? fmtInt(iqStVal) : fmtDec(iqStVal, 1), flash);
    $("iqd-street-unit").textContent = iqdUse100 ? "دينار / $100" : "دينار / $1";
    $("iqd-street-source").textContent = iqSt.source || "بورصة بغداد (الكفاح والحارثية)";
    $("iqd-street-alt").textContent = iqdUse100
      ? `الدولار الواحد: ${fmtDec(iqSt.per_1_usd, 1)} د.ع`
      : `كل 100 دولار: ${fmtInt(iqSt.per_100_usd)} د.ع`;
    $("iqd-street-ref").textContent = `الإغلاق المرجعي: ${fmtInt(iqSt.ref_per_100)} د.ع`;
    setDeltaBadge($("iqd-street-delta"), iqSt.direction, iqSt.change_pct);
    $("iqd-shop-sell").textContent = `${fmtInt(iqSt.shop_sell_per_100)} د.ع`;
    $("iqd-shop-buy").textContent = `${fmtInt(iqSt.shop_buy_per_100)} د.ع`;

    // 4. Iraq Official (CBI)
    const iqOf = d.iraq.official;
    const iqOfVal = iqdUse100 ? iqOf.per_100_usd : iqOf.per_1_usd;
    setPrice($("iqd-official-price"), iqdUse100 ? fmtInt(iqOfVal) : fmtDec(iqOfVal, 1), flash);
    $("iqd-official-unit").textContent = iqdUse100 ? "دينار / $100" : "دينار / $1";
    $("iqd-official-source").textContent = iqOf.source || "البنك المركزي العراقي (CBI)";
    $("iqd-official-alt").textContent = iqdUse100
      ? `الدولار الواحد: ${fmtDec(iqOf.per_1_usd, 1)} د.ع`
      : `كل 100 دولار: ${fmtInt(iqOf.per_100_usd)} د.ع`;
    $("iqd-gap-badge").textContent = `فجوة الشارع +${fmtDec(d.iraq.gap_pct, 1)}%`;
    $("iqd-official-diff").textContent = `الفرق عن الشارع: +${fmtInt(iqdUse100 ? d.iraq.gap_per_100 : d.iraq.gap_per_100 / 100)} د.ع`;
  }

  function renderCrossAndSpreads(d) {
    const c = d.cross;
    $("cross-direct-1").textContent = `${fmtDec(c.direct_market_iqd_to_toman, 2)} تومان`;
    $("cross-direct-100k").textContent = `${fmtInt(c.per_100k_iqd_direct_toman)} تومان`;
    $("cross-via-usd-1").textContent = `${fmtDec(c.iqd_to_toman_via_usd, 2)} تومان`;
    $("cross-via-usd-100k").textContent = `${fmtInt(c.per_100k_iqd_via_usd_toman)} تومان`;

    const arbSign = c.arbitrage_pct >= 0 ? "+" : "";
    $("arb-badge").textContent = `فرق المراجحة ${arbSign}${fmtDec(c.arbitrage_pct, 2)}%`;

    $("spread-iran-text").textContent = `+${fmtInt(d.iran.gap_toman)} ت (${fmtDec(d.iran.gap_pct, 1)}%)`;
    $("spread-iran-bar").style.width = `${Math.min(100, Math.max(6, d.iran.gap_pct))}%`;

    $("spread-iraq-text").textContent = `+${fmtInt(d.iraq.gap_per_100)} د.ع / 100$ (${fmtDec(d.iraq.gap_pct, 1)}%)`;
    $("spread-iraq-bar").style.width = `${Math.min(100, Math.max(6, d.iraq.gap_pct * 2.5))}%`;
  }

  function renderTehranExchanges(d) {
    const list = $("tehran-exchanges-list");
    const items = d.iran.tehran_exchanges || [];
    if (!items.length) {
      list.innerHTML = `<div class="exchange-item"><span class="muted">لا تتوفر بيانات صرافات حالياً</span></div>`;
    } else {
      list.innerHTML = items
        .map(
          (ex) => `
        <div class="exchange-item">
          <div>
            <span class="exchange-name">${escapeHtml(ex.name)}</span>
            <span class="exchange-time">آخر تحديث: ${escapeHtml(ex.source_time || "حي")}</span>
          </div>
          <span class="exchange-rate mono">${fmtInt(ex.toman)} ت</span>
        </div>`
        )
        .join("");
    }

    const u = d.iran.usdt_24_7 || {};
    $("usdt-spot-source").textContent = u.source || "USDT/IRT";
    $("usdt-buy").textContent = u.buy_toman ? fmtInt(u.buy_toman) : fmtInt(u.toman);
    $("usdt-sell").textContent = u.sell_toman ? fmtInt(u.sell_toman) : fmtInt(u.toman);
    const ch = u.signed_change_pct ?? u.change_pct ?? 0;
    const elCh = $("usdt-change");
    elCh.textContent = `${ch > 0 ? "+" : ""}${fmtDec(ch, 2)}%`;
    elCh.style.color = ch > 0 ? "var(--emerald)" : ch < 0 ? "var(--rose)" : "var(--text)";
  }

  function renderAgentTelemetry(d) {
    $("agent-runs").textContent = fmtInt(d.agent?.run_count ?? 1);
    $("agent-schedule").textContent = d.agent?.schedule || "كل 15 دقيقة • 24/7";

    const grid = $("sources-grid");
    const sources = d.agent?.sources || [];
    grid.innerHTML = sources
      .map(
        (s) => `
      <div class="source-card" title="${escapeHtml(s.error || "متصل ويعمل بنجاح")}">
        <div class="source-left">
          <span class="status-dot ${s.ok ? "ok" : "fail"}"></span>
          <span class="source-name">${escapeHtml(s.name)}</span>
        </div>
        <span class="source-latency mono">${s.ok ? `${s.latency_ms}ms` : "بديل"}</span>
      </div>`
      )
      .join("");
  }

  function escapeHtml(str) {
    return String(str).replace(/[&<>"']/g, (m) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[m]));
  }

  /* ---------------- Smart Currency Converter ---------------- */
  function getUsdRatesMap() {
    const d = STATE.latest;
    if (!d) return null;
    return {
      USD: { perUsd: 1, label: "دولار" },
      IQD_STREET: { perUsd: d.iraq.street.per_1_usd, label: "د.ع (شارع)" },
      IQD_OFFICIAL: { perUsd: d.iraq.official.per_1_usd, label: "د.ع (رسمي)" },
      IRT_STREET: { perUsd: d.iran.street.toman, label: "تومان (شارع)" },
      IRT_BOURSE: { perUsd: d.iran.bourse.toman, label: "تومان (بورصة)" },
      IRT_USDT: { perUsd: d.iran.usdt_24_7?.toman || d.iran.street.toman, label: "تومان (USDT)" },
    };
  }

  function updateConverter() {
    const rates = getUsdRatesMap();
    if (!rates) return;

    const raw = $("conv-amount").value.replace(/,/g, "").trim();
    const amount = parseFloat(raw) || 0;
    const fromKey = $("conv-from").value;
    const toKey = $("conv-to").value;

    const fromR = rates[fromKey];
    const toR = rates[toKey];
    if (!fromR || !toR || !fromR.perUsd) return;

    const inUsd = amount / fromR.perUsd;
    const result = inUsd * toR.perUsd;
    const unitRate = toR.perUsd / fromR.perUsd;

    const decimals = toKey === "USD" ? 2 : result < 100 ? 2 : 0;
    $("conv-output").textContent = `${fmtDec(result, decimals)} ${toR.label}`;
    $("conv-unit-rate").textContent = `1 ${fromR.label} = ${fmtDec(unitRate, unitRate < 10 ? 4 : 2)} ${toR.label}`;
  }

  /* ---------------- High-DPI Canvas Sparklines ---------------- */
  function getSeriesValues(key, fallbackVal) {
    const vals = STATE.history.map((h) => h[key]).filter((v) => typeof v === "number" && v > 0);
    if (vals.length >= 2) return vals.slice(-32);
    // Gentle flat baseline with tiny micro-reference when history has only 1 point so far
    if (fallbackVal) return [fallbackVal, fallbackVal];
    return [1, 1];
  }

  function drawSparkline(canvasId, values, strokeColor) {
    const canvas = $(canvasId);
    if (!canvas) return;
    const dpr = window.devicePixelRatio || 1;
    const parentW = canvas.parentElement ? canvas.parentElement.clientWidth : 0;
    const w = Math.max(120, parentW || canvas.clientWidth || 260);
    const h = canvas.parentElement?.clientHeight || 44;
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    canvas.style.width = `${w}px`;
    canvas.style.height = `${h}px`;
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);

    if (values.length < 2) return;
    const min = Math.min(...values);
    const max = Math.max(...values);
    const pad = 6;
    const span = max - min || 1;

    const pts = values.map((v, i) => ({
      x: (i / (values.length - 1)) * w,
      y: max === min ? h / 2 : h - pad - ((v - min) / span) * (h - pad * 2),
    }));

    // Gradient fill
    const grad = ctx.createLinearGradient(0, 0, 0, h);
    grad.addColorStop(0, strokeColor + "38");
    grad.addColorStop(1, strokeColor + "00");

    ctx.beginPath();
    ctx.moveTo(pts[0].x, pts[0].y);
    for (let i = 1; i < pts.length; i++) {
      const cx = (pts[i - 1].x + pts[i].x) / 2;
      ctx.quadraticCurveTo(pts[i - 1].x, pts[i - 1].y, cx, (pts[i - 1].y + pts[i].y) / 2);
    }
    const last = pts[pts.length - 1];
    ctx.lineTo(last.x, last.y);

    ctx.strokeStyle = strokeColor;
    ctx.lineWidth = 2.2;
    ctx.stroke();

    ctx.lineTo(w, h);
    ctx.lineTo(0, h);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();

    // Terminal glowing dot
    ctx.beginPath();
    ctx.arc(last.x - 2, last.y, 3.2, 0, Math.PI * 2);
    ctx.fillStyle = strokeColor;
    ctx.fill();
  }

  function renderAllSparklines() {
    const d = STATE.latest;
    if (!d) return;
    drawSparkline("spark-irt-street", getSeriesValues("irt_street", d.iran.street.toman), "#f59e0b");
    drawSparkline("spark-irt-bourse", getSeriesValues("irt_bourse", d.iran.bourse.toman), "#eab308");
    drawSparkline("spark-iqd-street", getSeriesValues("iqd_street_100", d.iraq.street.per_100_usd), "#10b981");
    drawSparkline("spark-iqd-official", getSeriesValues("iqd_official_100", d.iraq.official.per_100_usd), "#14b8a6");
  }

  /* ---------------- Main Interactive Historical Chart ---------------- */
  let chartGeometry = null;

  function getMainChartConfig() {
    const d = STATE.latest;
    const hist = STATE.history.length ? STATE.history : d ? [{
      t: d.updated_epoch,
      iso: d.updated_at_utc,
      irt_street: d.iran.street.toman,
      irt_bourse: d.iran.bourse.toman,
      irt_usdt: d.iran.usdt_24_7?.toman,
      iqd_street_100: d.iraq.street.per_100_usd,
      iqd_official_100: d.iraq.official.per_100_usd,
      iqd_to_irt: d.cross.direct_market_iqd_to_toman,
    }] : [];

    // Ensure at least 2 visual points for clean baseline on first-ever run
    const points = hist.length === 1 ? [{ ...hist[0], t: hist[0].t - 900 }, hist[0]] : hist;

    if (STATE.chartSeries === "iran") {
      return {
        points,
        unit: "تومان",
        lines: [
          { key: "irt_street", label: "تومان الشارع (السوق الحر)", color: "#f59e0b" },
          { key: "irt_bourse", label: "تومان البورصة (ICE)", color: "#38bdf8" },
          { key: "irt_usdt", label: "تتر 24/7 (USDT)", color: "#a855f7" },
        ],
      };
    }
    if (STATE.chartSeries === "iraq") {
      return {
        points,
        unit: "د.ع / $100",
        lines: [
          { key: "iqd_street_100", label: "دينار الشارع (بغداد)", color: "#10b981" },
          { key: "iqd_official_100", label: "الدينار الرسمي (CBI)", color: "#38bdf8" },
        ],
      };
    }
    return {
      points,
      unit: "تومان / 1 د.ع",
      lines: [{ key: "iqd_to_irt", label: "سعر الدينار مقابل التومان المباشر", color: "#06b6d4" }],
    };
  }

  function renderMainChart(hoverIdx = -1) {
    const canvas = $("main-chart");
    if (!canvas || !STATE.latest) return;

    const cfg = getMainChartConfig();
    $("chart-legend").innerHTML = cfg.lines
      .map(
        (l) => `<span class="legend-item"><span class="legend-swatch" style="background:${l.color}"></span>${l.label}</span>`
      )
      .join("");

    const dpr = window.devicePixelRatio || 1;
    const parentW = canvas.parentElement ? canvas.parentElement.clientWidth : 0;
    const parentH = canvas.parentElement ? canvas.parentElement.clientHeight : 0;
    const w = Math.max(220, parentW || canvas.clientWidth || 320);
    const h = Math.max(180, parentH || canvas.clientHeight || 230);
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    canvas.style.width = `${w}px`;
    canvas.style.height = `${h}px`;
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);

    const isLight = document.documentElement.getAttribute("data-theme") === "light";
    const gridColor = isLight ? "rgba(15,23,42,0.08)" : "rgba(148,163,184,0.1)";
    const labelColor = isLight ? "#64748b" : "#8494ad";

    const compact = w < 440;
    const pad = { top: 16, right: compact ? 10 : 16, bottom: 28, left: compact ? 54 : 68 };
    const cw = w - pad.left - pad.right;
    const ch = h - pad.top - pad.bottom;

    const allVals = [];
    cfg.points.forEach((p) =>
      cfg.lines.forEach((l) => {
        if (typeof p[l.key] === "number" && p[l.key] > 0) allVals.push(p[l.key]);
      })
    );
    if (!allVals.length) return;

    let minV = Math.min(...allVals);
    let maxV = Math.max(...allVals);
    if (minV === maxV) {
      minV *= 0.98;
      maxV *= 1.02;
    } else {
      const margin = (maxV - minV) * 0.12;
      minV -= margin;
      maxV += margin;
    }

    const xOf = (i) => pad.left + (i / Math.max(1, cfg.points.length - 1)) * cw;
    const yOf = (v) => pad.top + ch - ((v - minV) / (maxV - minV)) * ch;

    // Horizontal grid & Y labels
    ctx.font = `500 11px "JetBrains Mono", monospace`;
    ctx.fillStyle = labelColor;
    ctx.textAlign = "right";
    const ticks = 4;
    for (let t = 0; t <= ticks; t++) {
      const ratio = t / ticks;
      const y = pad.top + ratio * ch;
      const val = maxV - ratio * (maxV - minV);
      ctx.strokeStyle = gridColor;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(pad.left, y);
      ctx.lineTo(w - pad.right, y);
      ctx.stroke();
      ctx.fillText(fmtDec(val, val < 500 ? 1 : 0), pad.left - 8, y + 4);
    }

    // X time labels
    ctx.textAlign = "center";
    const xTicks = Math.min(5, cfg.points.length);
    for (let i = 0; i < xTicks; i++) {
      const idx = Math.round((i / Math.max(1, xTicks - 1)) * (cfg.points.length - 1));
      const p = cfg.points[idx];
      const dt = new Date(p.t * 1000);
      const lbl = `${String(dt.getHours()).padStart(2, "0")}:${String(dt.getMinutes()).padStart(2, "0")}`;
      ctx.fillText(lbl, xOf(idx), h - 10);
    }

    // Draw lines
    cfg.lines.forEach((line, lineIdx) => {
      const pts = [];
      cfg.points.forEach((p, idx) => {
        const v = p[line.key];
        if (typeof v === "number" && v > 0) pts.push({ x: xOf(idx), y: yOf(v), v, idx });
      });
      if (pts.length < 2) return;

      ctx.beginPath();
      ctx.moveTo(pts[0].x, pts[0].y);
      for (let i = 1; i < pts.length; i++) {
        ctx.lineTo(pts[i].x, pts[i].y);
      }
      ctx.strokeStyle = line.color;
      ctx.lineWidth = lineIdx === 0 ? 2.6 : 2;
      ctx.stroke();

      if (lineIdx === 0) {
        const grad = ctx.createLinearGradient(0, pad.top, 0, pad.top + ch);
        grad.addColorStop(0, line.color + "30");
        grad.addColorStop(1, line.color + "00");
        ctx.lineTo(pts[pts.length - 1].x, pad.top + ch);
        ctx.lineTo(pts[0].x, pad.top + ch);
        ctx.closePath();
        ctx.fillStyle = grad;
        ctx.fill();
      }
    });

    // Hover crosshair
    if (hoverIdx >= 0 && hoverIdx < cfg.points.length) {
      const hx = xOf(hoverIdx);
      ctx.strokeStyle = isLight ? "rgba(15,23,42,0.3)" : "rgba(248,250,252,0.35)";
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(hx, pad.top);
      ctx.lineTo(hx, pad.top + ch);
      ctx.stroke();
      ctx.setLineDash([]);

      cfg.lines.forEach((l) => {
        const v = cfg.points[hoverIdx][l.key];
        if (typeof v === "number" && v > 0) {
          ctx.beginPath();
          ctx.arc(hx, yOf(v), 5, 0, Math.PI * 2);
          ctx.fillStyle = l.color;
          ctx.fill();
          ctx.strokeStyle = "#070b14";
          ctx.lineWidth = 2;
          ctx.stroke();
        }
      });
    }

    chartGeometry = { pad, cw, w, cfg };
  }

  function initChartInteractions() {
    const canvas = $("main-chart");
    const tip = $("chart-tooltip");

    const handlePointer = (clientX) => {
      if (!chartGeometry) return;
      const rect = canvas.getBoundingClientRect();
      const x = clientX - rect.left;
      const { pad, cw, cfg } = chartGeometry;
      const ratio = Math.min(1, Math.max(0, (x - pad.left) / cw));
      const idx = Math.round(ratio * (cfg.points.length - 1));
      renderMainChart(idx);

      const p = cfg.points[idx];
      const dt = new Date(p.t * 1000).toLocaleString("ar-IQ", {
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      });
      const rows = cfg.lines
        .map((l) => {
          const v = p[l.key];
          if (!v) return "";
          return `<div style="display:flex;justify-content:space-between;gap:12px;margin-top:4px;">
            <span style="color:${l.color}">● ${l.label}</span>
            <strong class="mono">${fmtDec(v, v < 500 ? 2 : 0)}</strong>
          </div>`;
        })
        .join("");

      tip.innerHTML = `<div style="color:#94a3b8;font-size:0.72rem;margin-bottom:4px;">${dt}</div>${rows}`;
      tip.hidden = false;
      const tipW = Math.min(210, rect.width - 20);
      const leftPos = Math.min(rect.width - tipW - 8, Math.max(8, x + 12));
      tip.style.left = `${leftPos}px`;
      tip.style.top = `12px`;
    };

    canvas.addEventListener("mousemove", (e) => handlePointer(e.clientX));
    canvas.addEventListener("touchstart", (e) => {
      if (e.touches[0]) handlePointer(e.touches[0].clientX);
    }, { passive: true });
    canvas.addEventListener("touchmove", (e) => {
      if (e.touches[0]) handlePointer(e.touches[0].clientX);
    }, { passive: true });
    canvas.addEventListener("touchend", () => {
      tip.hidden = true;
      renderMainChart(-1);
    });

    canvas.addEventListener("mouseleave", () => {
      tip.hidden = true;
      renderMainChart(-1);
    });

    document.querySelectorAll(".chart-tabs .tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".chart-tabs .tab-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        STATE.chartSeries = btn.dataset.series;
        renderMainChart();
      });
    });
  }

  /* ---------------- Wire Controls ---------------- */
  function initControls() {
    // Unit switcher
    document.querySelectorAll(".segmented .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".segmented .seg-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        STATE.unitMode = btn.dataset.unit;
        if (STATE.latest) renderRateCards(STATE.latest, true);
      });
    });

    // Manual refresh
    $("refresh-btn").addEventListener("click", () => fetchData(true));

    // Converter events
    $("conv-amount").addEventListener("input", updateConverter);
    $("conv-from").addEventListener("change", updateConverter);
    $("conv-to").addEventListener("change", updateConverter);
    $("conv-swap").addEventListener("click", () => {
      const f = $("conv-from");
      const t = $("conv-to");
      const tmp = f.value;
      f.value = t.value;
      t.value = tmp;
      updateConverter();
    });

    document.querySelectorAll(".q-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        $("conv-amount").value = chip.dataset.val;
        if (chip.dataset.cur) {
          $("conv-from").value = chip.dataset.cur;
          $("conv-to").value = chip.dataset.cur.startsWith("IQD") ? "IRT_STREET" : "IQD_STREET";
        } else {
          $("conv-from").value = "USD";
        }
        updateConverter();
      });
    });

    $("copy-result-btn").addEventListener("click", async () => {
      const text = `${$("conv-amount").value} (${$("conv-from").selectedOptions[0].text}) = ${$("conv-output").textContent}`;
      try {
        await navigator.clipboard.writeText(text);
        showToast("تم نسخ نتيجة التحويل");
      } catch {
        showToast(text);
      }
    });

    $("copy-api-btn").addEventListener("click", async () => {
      const url = $("api-endpoint-url").textContent;
      try {
        await navigator.clipboard.writeText(url);
        showToast("تم نسخ رابط الـ JSON API");
      } catch {
        showToast("الرابط جاهز للاستخدام");
      }
    });

    window.addEventListener("resize", () => {
      renderAllSparklines();
      renderMainChart();
    });
  }

  /* ---------------- Boot ---------------- */
  function boot() {
    initTheme();
    initControls();
    initChartInteractions();
    updateClocks();
    setInterval(updateClocks, 1000);

    // Poll countdown every second; re-fetch JSON every 60s
    setInterval(() => {
      STATE.countdown -= 1;
      if (STATE.countdown <= 0) {
        STATE.countdown = STATE.pollSeconds;
        fetchData(false);
      }
      $("next-poll-badge").textContent = `فحص خلال ${STATE.countdown}ث`;
    }, 1000);

    fetchData(false);
  }

  document.addEventListener("DOMContentLoaded", boot);
})();

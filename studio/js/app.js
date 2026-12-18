import { CumulativeDepthChart, DepthHeatmapChart, KlineChart, fmtAdaptivePrice } from "./charts.js";
import { applyDomI18n, getLang, onLangChange, setLang, t, trArcName, trStageLabel } from "./i18n.js";
import { ReplayController } from "./replay.js";

function getSessionToken() {
  return document.querySelector('meta[name="swanpit-token"]')?.getAttribute("content") || "";
}

const INITIAL_DESKS = [
  { agent_id: "MM-Chief", account_id: 10, tier: 1, initial: 30_000_000 },
  { agent_id: "Whale-Predator", account_id: 30, tier: 1, initial: 4_000_000 },
  { agent_id: "News-Arb", account_id: 31, tier: 1, initial: 1_200_000 },
  { agent_id: "Contrarian-Fund", account_id: 32, tier: 1, initial: 2_500_000 },
  { agent_id: "Panic-KOL", account_id: 33, tier: 2, initial: 400_000 },
  { agent_id: "Degen-15x", account_id: 34, tier: 3, initial: 150_000 },
];

const PROVIDER_DEFAULT_MODELS = {
  demo: "demo-v1",
  deepseek: "deepseek-chat",
  openai: "gpt-4o-mini",
  gemini: "gemini-2.5-flash",
  claude: "claude-3-5-haiku-latest",
  ollama: "qwen2.5:7b",
};

const TRADER_STYLE_PRESETS = {
  balanced: {
    capital: 500000,
    leverage: 5,
    tier: "2",
    style: "balanced",
    allowSquare: true,
    bioZh: "纪律严明的波段永续合约交易员，顺势轻仓建仓并严格配置微秒止损哨兵，行情降温时分批止盈。",
    bioEn: "Disciplined swing perpetual trader balancing directional momentum with tight stop-loss guardrails and partial profit-taking.",
  },
  momentum: {
    capital: 350000,
    leverage: 10,
    tier: "2",
    style: "momentum",
    allowSquare: true,
    bioZh: "激进趋势动能追击者，偏好在放量突破和重大快讯落地时快速追单，并在大厅积极发声影响情绪。",
    bioEn: "Aggressive trend-following momentum trader riding strong order-flow breakouts and catalysts while posting bold calls on the floor.",
  },
  contrarian: {
    capital: 1000000,
    leverage: 4,
    tier: "1",
    style: "contrarian",
    allowSquare: true,
    bioZh: "耐心逆势抄底基金经理，平时按兵不动，专在爆仓踩踏和盘口深度大幅蒸发时分批限价承接筹码。",
    bioEn: "Patient contrarian liquidity provider who scales in with limit orders during panic liquidations and overshoots.",
  },
  predator: {
    capital: 1500000,
    leverage: 6,
    tier: "1",
    style: "predator",
    allowSquare: true,
    bioZh: "机会主义激进猎杀者，紧盯薄弱盘口与高杠杆聚集区，擅长借毒流冲击打穿支撑并快速获利离场。",
    bioEn: "Opportunistic whale predator targeting thin order-book pockets and crowded leveraged positions with sharp tactical exits.",
  },
  cautious: {
    capital: 800000,
    leverage: 2,
    tier: "1",
    style: "cautious",
    allowSquare: false,
    bioZh: "稳健低回撤资金管理人，严控仓位与杠杆，仅在极高置信度催化出现时轻仓介入并立刻减仓避险。",
    bioEn: "Capital-preservation risk manager prioritizing low drawdown, modest sizing, tight stop-losses, and high-conviction entries only.",
  },
};

const $ = (id) => document.getElementById(id);

const kline = new KlineChart($("klineCanvas"));
const depthCurve = new CumulativeDepthChart($("depthCanvas"));
const heatmap = new DepthHeatmapChart($("depthCanvas"));

const state = {
  mode: "live", // live | historical | replay
  liveModeAvailable: true,
  depthView: "curve", // curve | heatmap
  ws: null,
  reconnectTimerId: null,
  connState: "connecting", // connecting | live | reconnecting | replay
  serverSessionId: null,
  paused: false,
  clockMode: "REALTIME",
  replayPlaying: false,
  lastSpreadBps: 0,
  activeArcs: [],
  scenarios: [],
  historicalState: null,
  simBaseNs: null,
  lastSimTsNs: 0,
  tradeCount: 0,
  liqCount: 0,
  deceptionCount: 0,
  thoughtCount: 0,
  peakEvapPct: 0,
  crowdSentiment: 0,
  desks: new Map(),
  lastAutopsyMarkdown: "",
  latestReplayAutopsy: null,
};

function fmtUiPrice(px) {
  const n = Number(px);
  if (!Number.isFinite(n) || n <= 0) return "0.00";
  if (n >= 100) return n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (n >= 10) return n.toFixed(2);
  if (n >= 1) return n.toFixed(3);
  return n.toFixed(4);
}

function updateCostKpi(llmCost) {
  if (!llmCost || !$("kpiCost")) return;
  const actual = Number(llmCost.actual_cost_usd || 0);
  const proj = Number(llmCost.projected_deepseek_usd || 0);
  if (actual > 0) {
    const rmb = Number(llmCost.actual_cost_rmb || actual * 7.2);
    $("kpiCost").textContent = getLang() === "zh" ? `¥${rmb.toFixed(3)}` : `$${actual.toFixed(4)}`;
  } else {
    $("kpiCost").textContent = `$${proj.toFixed(4)}`;
  }
}

function formatOhlcReadout(c) {
  if (!c) return "—";
  const span = Math.max(0.001, (c.high || 0) - (c.low || 0));
  return `O ${fmtAdaptivePrice(c.open, span)} H ${fmtAdaptivePrice(c.high, span)} L ${fmtAdaptivePrice(c.low, span)} C ${fmtAdaptivePrice(c.close, span)}`;
}

function isLiveSessionMode() {
  return state.mode === "live" || state.mode === "historical";
}

function initDeskMap() {
  state.desks.clear();
  for (const d of INITIAL_DESKS) {
    state.desks.set(d.account_id, {
      ...d,
      equity_usd: d.initial,
      pnl_pct: 0,
      position_qty: 0,
      eliminated: false,
      guardrails: 0,
    });
  }
}

function resetVisualState({ keepCustomDesks = false } = {}) {
  if (keepCustomDesks) {
    for (const d of state.desks.values()) {
      d.equity_usd = d.initial;
      d.pnl_pct = 0;
      d.position_qty = 0;
      d.eliminated = false;
      d.guardrails = 0;
    }
  } else {
    initDeskMap();
  }
  kline.reset();
  depthCurve.reset();
  heatmap.reset();
  state.simBaseNs = null;
  state.lastSimTsNs = 0;
  state.tradeCount = 0;
  state.liqCount = 0;
  state.deceptionCount = 0;
  state.thoughtCount = 0;
  state.peakEvapPct = 0;
  state.crowdSentiment = 0;

  $("tapeList").innerHTML = "";
  $("squareFeed").innerHTML = "";
  $("thoughtFeed").innerHTML = "";
  $("tabWire").innerHTML = "";
  $("bookAsks").innerHTML = "";
  $("bookBids").innerHTML = "";
  if ($("ohlcReadout")) $("ohlcReadout").textContent = "—";
  if ($("kpiMark")) $("kpiMark").textContent = "$—";
  if ($("kpiSpread")) $("kpiSpread").textContent = "0.00 bps";
  if ($("kpiOfi")) {
    $("kpiOfi").textContent = "+0.000";
    $("kpiOfi").className = "kpi-val mono";
  }
  if ($("kpiEvap")) {
    $("kpiEvap").textContent = "0.0%";
    $("kpiEvap").className = "kpi-val mono";
  }
  if ($("kpiBackstop")) {
    $("kpiBackstop").textContent = "$0";
    $("kpiBackstop").className = "kpi-val mono";
  }
  if ($("kpiClock")) $("kpiClock").textContent = "00:00.0";
  if ($("kpiCost")) $("kpiCost").textContent = "$0.0000";
  $("tradeCountBadge").textContent = `${state.tradeCount} ${t("fillsSuffix")}`;
  $("liqCounterBadge").textContent = `${state.liqCount} ${t("liqsSuffix")}`;
  $("deceptionBadge").textContent = `${state.deceptionCount} ${t("deceptionsSuffix")}`;
  $("thoughtCount").textContent = "0";
  $("peakEvapBadge").textContent = `${t("peakEvapPrefix")} 0.0%`;
  state.lastSpreadBps = 0;
  state.activeArcs = [];
  renderEventArcs([]);
  updateSentimentBar(0);
  renderLeaderboard();
  refreshDynamicI18n();
}

let _toastTimerId = null;
function showStudioToast(message, kind = "warn") {
  const el = $("studioToast");
  if (!el || !message) return;
  el.textContent = message;
  el.classList.remove("hidden", "warn", "err");
  el.classList.add(kind || "warn");
  if (_toastTimerId !== null) clearTimeout(_toastTimerId);
  _toastTimerId = setTimeout(() => {
    _toastTimerId = null;
    el.classList.add("hidden");
  }, 3600);
}

function syncPauseUI() {
  const showPaused = isLiveSessionMode() && Boolean(state.paused);
  const pauseBtn = $("btnClockPause");
  if (pauseBtn) {
    pauseBtn.textContent = t(state.paused ? "btnResume" : "btnPause");
    pauseBtn.classList.toggle("btn-resume-active", showPaused);
  }
  const pill = $("pausedPill");
  if (pill) {
    pill.textContent = t("pillPaused");
    pill.title = t("pillPausedTip");
    pill.classList.toggle("hidden", !showPaused);
  }
  const lockedTip = showPaused ? t("pausedActionTip") : "";
  const lockedEls = [
    $("btnWhaleDump"),
    $("btnWhaleNuke"),
    $("btnWhalePump"),
    $("btnHistWhaleDump"),
    $("btnHistWhalePump"),
    $("btnInjectShock"),
    $("shockInput"),
    ...document.querySelectorAll("[data-arc], [data-shock], [data-arc-next]"),
  ];
  for (const el of lockedEls) {
    if (!el) continue;
    el.disabled = showPaused;
    if (showPaused) {
      if (el.dataset.origTitle === undefined) el.dataset.origTitle = el.title || "";
      el.title = lockedTip;
    } else if (el.dataset.origTitle !== undefined) {
      el.title = el.dataset.i18nTitle ? t(el.dataset.i18nTitle) : el.dataset.origTitle;
    }
  }
}

function renderEventArcs(arcs) {
  const listEl = $("eventArcList");
  const items = Array.isArray(arcs) ? arcs : [];
  const activeIds = new Set(items.filter((a) => a.has_next).map((a) => a.arc_id));
  document.querySelectorAll("[data-arc]").forEach((btn) => {
    btn.classList.toggle("arc-active", activeIds.has(btn.dataset.arc));
  });
  if (!listEl) return;
  if (!items.length) {
    listEl.innerHTML = "";
    listEl.classList.add("hidden");
    return;
  }
  listEl.classList.remove("hidden");
  listEl.innerHTML = items
    .map((data) => {
      const resolved = !data.has_next;
      const arcTitle = trArcName(data.arc_id, data.name);
      const curLbl = trStageLabel(data.stage_label);
      const nextLbl = trStageLabel(data.next_label);
      const statusText = resolved
        ? `[${arcTitle}] ${t("arcStage")} ${data.stage_idx}/${data.total_stages} · ${curLbl} ✓`
        : `[${arcTitle}] ${data.stage_idx}/${data.total_stages}: ${curLbl} → ${nextLbl} (${Number(data.next_in_s || 0).toFixed(0)}s)`;
      const nextBtn = resolved
        ? ""
        : `<button class="chip chip-green" data-arc-next="${escHtml(data.arc_id)}">${escHtml(nextLbl)} ▶</button>`;
      const cancelLbl = resolved ? t("arcClose") : t("arcHold");
      return `<div class="arc-bar ${resolved ? "arc-resolved" : ""}">
        <span class="arc-status">${escHtml(statusText)}</span>
        <div class="arc-actions">
          ${nextBtn}
          <button class="chip" data-arc-cancel="${escHtml(data.arc_id)}">${escHtml(cancelLbl)}</button>
        </div>
      </div>`;
    })
    .join("");
  if (isLiveSessionMode() && state.paused) {
    listEl.querySelectorAll("[data-arc-next]").forEach((btn) => {
      btn.disabled = true;
      btn.title = t("pausedActionTip");
    });
  }
}

function refreshDynamicI18n() {
  const connMap = {
    connecting: "connConnecting",
    live: "connLive",
    reconnecting: "connReconnecting",
    replay: "connReplay",
  };
  $("connPill").textContent = t(connMap[state.connState] || "connConnecting");

  if (state.mode === "replay") {
    $("clockModePill").textContent = t("clockDeterministic");
  } else {
    $("clockModePill").textContent = t(state.clockMode === "ELASTIC_BARRIER" ? "clockBarrier" : "clockRealtime");
  }
  syncPauseUI();
  $("btnClockModeToggle").textContent = t(state.clockMode === "ELASTIC_BARRIER" ? "btnRealtime" : "btnBarrier");
  $("btnReplayPlay").textContent = t(state.replayPlaying ? "btnPause" : "btnPlay");
  $("bookSpreadMid").textContent = `${t("spreadLabel")} ${state.lastSpreadBps.toFixed(2)} bps`;
  $("tradeCountBadge").textContent = `${state.tradeCount} ${t("fillsSuffix")}`;
  $("liqCounterBadge").textContent = `${state.liqCount} ${t("liqsSuffix")}`;
  $("deceptionBadge").textContent = `${state.deceptionCount} ${t("deceptionsSuffix")}`;
  $("peakEvapBadge").textContent = `${t("peakEvapPrefix")} ${state.peakEvapPct.toFixed(1)}%`;
  updateSentimentBar(state.crowdSentiment);
  renderLeaderboard();
  renderEventArcs(state.activeArcs);
  if (typeof renderScenarioSelector === "function") renderScenarioSelector();
  if (typeof renderHistoricalState === "function") renderHistoricalState(state.historicalState);
  if (typeof renderStudioModal === "function" && $("addTraderModal") && !$("addTraderModal").classList.contains("hidden")) {
    renderStudioModal();
  }
  kline.render(true);
  if (state.depthView === "curve") depthCurve.render(true);
  else heatmap.render(true);
}

function formatSimTime(ns) {
  if (state.simBaseNs === null && ns > 0) state.simBaseNs = ns;
  const relSec = Math.max(0, ((ns || 0) - (state.simBaseNs || 0)) / 1e9);
  const mins = Math.floor(relSec / 60);
  const secs = relSec % 60;
  return `${String(mins).padStart(2, "0")}:${secs.toFixed(1).padStart(4, "0")}`;
}

function prependLimited(container, el, limit = 60) {
  container.prepend(el);
  while (container.children.length > limit) {
    container.lastElementChild.remove();
  }
}

function syncBookRows(container, rows, maxCum, barClass, priceClass) {
  while (container.children.length > rows.length) {
    container.lastElementChild.remove();
  }
  for (let i = 0; i < rows.length; i++) {
    const [p, q, c] = rows[i];
    const pct = Math.min(100, (c / maxCum) * 100).toFixed(1);
    let row = container.children[i];
    if (!row) {
      row = document.createElement("div");
      row.className = "book-row";
      const bar = document.createElement("div");
      bar.className = `book-bar ${barClass}`;
      const spPrice = document.createElement("span");
      spPrice.className = priceClass;
      const spQty = document.createElement("span");
      const spCum = document.createElement("span");
      spCum.className = "muted";
      row.append(bar, spPrice, spQty, spCum);
      container.appendChild(row);
    }
    row.children[0].style.width = `${pct}%`;
    row.children[1].textContent = fmtUiPrice(p);
    row.children[2].textContent = q.toFixed(1);
    row.children[3].textContent = c.toFixed(1);
  }
}

function renderBook(snap) {
  const asksEl = $("bookAsks");
  const bidsEl = $("bookBids");
  const asks = (snap.asks || []).slice(0, 8).reverse();
  const bids = (snap.bids || []).slice(0, 8);

  let maxCum = 1;
  let cAsk = 0;
  const askRows = [];
  for (let i = asks.length - 1; i >= 0; i--) {
    cAsk += asks[i][1];
    askRows.unshift([asks[i][0], asks[i][1], cAsk]);
  }
  maxCum = Math.max(maxCum, cAsk);

  let cBid = 0;
  const bidRows = [];
  for (const [p, q] of bids) {
    cBid += q;
    bidRows.push([p, q, cBid]);
  }
  maxCum = Math.max(maxCum, cBid);

  syncBookRows(asksEl, askRows, maxCum, "book-bar-ask", "down");
  syncBookRows(bidsEl, bidRows, maxCum, "book-bar-bid", "up");

  const mid = snap.mid_price || snap.mark_price || 0;
  state.lastSpreadBps = snap.spread_bps || 0;
  $("bookMidPrice").textContent = `$${fmtUiPrice(mid)}`;
  $("bookSpreadMid").textContent = `${t("spreadLabel")} ${state.lastSpreadBps.toFixed(2)} bps`;
  const obi = snap.obi || 0;
  const obiEl = $("obiBadge");
  obiEl.textContent = `OBI ${obi >= 0 ? "+" : ""}${obi.toFixed(2)}`;
  obiEl.className = `badge mono ${obi >= 0 ? "up" : "down"}`;
}

function formatProviderTag(rawProvider, rawModel = "") {
  const full = String(rawModel || rawProvider || "demo").trim();
  const provRaw = full.includes("/") ? full.split("/")[0] : String(rawProvider || "demo");
  const p = provRaw.trim().toLowerCase();
  if (p.includes("fallback")) {
    return { short: "FALLBACK", cls: "prov-fallback", tip: full };
  }
  if (p === "budget-guard") {
    return { short: "CAP", cls: "prov-fallback", tip: "Budget cap reached" };
  }
  if (p === "deepseek") return { short: "DS", cls: "prov-real", tip: full || "DeepSeek API" };
  if (p === "openai") return { short: "GPT", cls: "prov-real", tip: full || "OpenAI API" };
  if (p === "gemini") return { short: "GEM", cls: "prov-real", tip: full || "Gemini API" };
  if (p === "claude") return { short: "CLD", cls: "prov-real", tip: full || "Claude API" };
  if (p === "ollama") return { short: "LOCAL", cls: "prov-local", tip: full || "Ollama Local" };
  return { short: "DEMO", cls: "prov-demo", tip: "Built-in Demo Engine" };
}

function ensureDeskEntry(d) {
  if (!d || !d.account_id) return null;
  const existing = state.desks.get(d.account_id);
  if (existing) {
    if (d.model_provider) existing.model_provider = String(d.model_provider);
    if (d.model_name) existing.model_name = String(d.model_name);
    if (typeof d.is_custom === "boolean") existing.is_custom = d.is_custom;
    return existing;
  }
  const initial = Number(d.initial || d.initial_balance_usd || 500_000);
  const entry = {
    agent_id: d.agent_id || `Acct-${d.account_id}`,
    account_id: d.account_id,
    tier: Number(d.tier || 2),
    initial,
    equity_usd: initial,
    pnl_pct: 0,
    position_qty: 0,
    eliminated: false,
    guardrails: 0,
    is_custom: Boolean(d.is_custom),
    model_provider: String(d.model_provider || "demo"),
    model_name: String(d.model_name || ""),
    last_runtime_model: "",
  };
  state.desks.set(d.account_id, entry);
  return entry;
}

function renderLeaderboard() {
  const rows = Array.from(state.desks.values()).sort((a, b) => {
    if (a.eliminated !== b.eliminated) return a.eliminated ? 1 : -1;
    return b.pnl_pct - a.pnl_pct;
  });

  $("leaderboardBody").innerHTML = rows
    .map((r) => {
      const pnlCls = r.pnl_pct >= 0 ? "up" : "down";
      const stHtml = r.eliminated
        ? `<span class="st-dead">${t("stDead")}</span>`
        : `<span class="st-alive">${t("stAlive")}</span>`;
      const eqStr =
        r.equity_usd >= 1_000_000
          ? `$${(r.equity_usd / 1_000_000).toFixed(2)}M`
          : `$${(r.equity_usd / 1_000).toFixed(1)}k`;
      const customMark = r.is_custom ? `<span class="custom-dot" title="Custom AI">★</span>` : "";
      const effModel = r.last_runtime_model || (r.model_provider ? `${r.model_provider}/${r.model_name || ""}` : "demo");
      const provTag = formatProviderTag(r.model_provider, effModel);
      const showProvPill = r.is_custom || provTag.short !== "DEMO";
      const provHtml = showProvPill
        ? `<span class="prov-pill ${provTag.cls}" title="${escHtml(provTag.tip)}">${escHtml(provTag.short)}</span>`
        : "";
      return `<tr class="${r.eliminated ? "eliminated" : ""}">
        <td>${customMark}${escHtml(r.agent_id)}${provHtml}</td>
        <td><span class="tier-tag">T${Number(r.tier) || 0}</span></td>
        <td class="${r.position_qty >= 0 ? "up" : "down"}">${r.position_qty >= 0 ? "+" : ""}${r.position_qty.toFixed(1)}</td>
        <td>${eqStr}</td>
        <td class="${pnlCls}">${r.pnl_pct >= 0 ? "+" : ""}${r.pnl_pct.toFixed(2)}%</td>
        <td>${stHtml}</td>
      </tr>`;
    })
    .join("");
}

function updateSentimentBar(sent) {
  state.crowdSentiment = Math.max(-1, Math.min(1, sent));
  const el = $("sentimentReadout");
  el.textContent = `${t("sentPrefix")} ${sent >= 0 ? "+" : ""}${sent.toFixed(2)}`;
  el.className = `mono ${sent < -0.25 ? "down" : sent > 0.25 ? "up" : ""}`;
  const bar = $("sentimentBar");
  const pct = Math.abs(state.crowdSentiment) * 50;
  if (state.crowdSentiment >= 0) {
    bar.style.left = "50%";
    bar.style.width = `${pct}%`;
    bar.style.background = "#10b981";
  } else {
    bar.style.left = `${50 - pct}%`;
    bar.style.width = `${pct}%`;
    bar.style.background = "#f43f5e";
  }
}

function pushWireLog(cls, tag, tsNs, text) {
  const card = document.createElement("div");
  const safeCls = ["", "wire-card", "mm-card", "thought-card", "deception-card"].includes(cls) ? cls : "";
  card.className = `feed-card ${safeCls}`.trim();
  card.innerHTML = `<div class="card-meta"><span class="card-author">${escHtml(tag)}</span><span>${formatSimTime(tsNs)}</span></div><div class="card-body"></div>`;
  card.querySelector(".card-body").textContent = text;
  prependLimited($("tabWire"), card, 80);
}

function ingestEvent(type, data, isFastForward = false) {
  if (!data) return;
  // Auto-reset entire Studio UI when swanpit-exchange restarts (sim_ts_ns jumps backwards)
  if (
    !isFastForward &&
    isLiveSessionMode() &&
    data.sim_ts_ns &&
    state.lastSimTsNs > 0 &&
    data.sim_ts_ns + 5e9 < state.lastSimTsNs
  ) {
    resetVisualState();
  }
  if (data.sim_ts_ns && data.sim_ts_ns > state.lastSimTsNs) {
    state.lastSimTsNs = data.sim_ts_ns;
    $("kpiClock").textContent = formatSimTime(data.sim_ts_ns);
  }

  if (type === "init_state") {
    // Authoritative synchronous session_id check eliminates ws.onopen /api/health blanking race!
    if (data.session_id) {
      if (state.serverSessionId && data.session_id !== state.serverSessionId) {
        resetVisualState();
      }
      state.serverSessionId = data.session_id;
    }
    if (data.clock_mode) {
      const cm = String(data.clock_mode).toUpperCase();
      state.clockMode = cm.includes("BARRIER") ? "ELASTIC_BARRIER" : "REALTIME";
      $("clockModePill").textContent = t(state.clockMode === "ELASTIC_BARRIER" ? "clockBarrier" : "clockRealtime");
      $("btnClockModeToggle").textContent = t(state.clockMode === "ELASTIC_BARRIER" ? "btnRealtime" : "btnBarrier");
    }
    if (typeof data.is_paused === "boolean") {
      state.paused = data.is_paused;
      syncPauseUI();
    }
    if (data.sim_base_ns > 0) state.simBaseNs = data.sim_base_ns;
    if (data.latest_sim_ts_ns > 0) {
      state.lastSimTsNs = data.latest_sim_ts_ns;
      $("kpiClock").textContent = formatSimTime(data.latest_sim_ts_ns);
    }
    if (Array.isArray(data.kline_bars) && data.kline_bars.length > 0) {
      kline.hydrateFromBars(
        data.sim_base_ns || 0,
        data.latest_sim_ts_ns || 0,
        data.kline_bars,
        data.kline_markers || []
      );
      const c = kline.latestCandle();
      if (c) $("ohlcReadout").textContent = formatOhlcReadout(c);
      kline.render(true);
    }
    if (typeof data.total_trades === "number") {
      state.tradeCount = data.total_trades;
      $("tradeCountBadge").textContent = `${state.tradeCount} ${t("fillsSuffix")}`;
    }
    if (typeof data.total_liqs === "number") {
      state.liqCount = data.total_liqs;
      $("liqCounterBadge").textContent = `${state.liqCount} ${t("liqsSuffix")}`;
    }
    if (typeof data.peak_evap_pct === "number") {
      state.peakEvapPct = Math.max(state.peakEvapPct, data.peak_evap_pct);
      $("peakEvapBadge").textContent = `${t("peakEvapPrefix")} ${state.peakEvapPct.toFixed(1)}%`;
    }
    if (data.llm_cost) {
      updateCostKpi(data.llm_cost);
    }
    if (Array.isArray(data.recent_tape) && data.recent_tape.length > 0) {
      $("tapeList").innerHTML = "";
      for (const item of data.recent_tape) {
        const td = item.data;
        if (!td) continue;
        const row = document.createElement("div");
        if (item.kind === "trade") {
          const cls = td.side === "buy" ? "up" : "down";
          row.className = "tape-row";
          row.innerHTML = `<span class="muted">${formatSimTime(td.sim_ts_ns)}</span><span class="${cls}">${fmtUiPrice(td.price)}</span><span>${Number(td.qty || 0).toFixed(2)}</span><span class="${cls}">${td.side === "buy" ? t("sideBuy") : t("sideSell")}</span>`;
        } else if (item.kind === "liquidation") {
          row.className = "tape-row liq-row";
          row.innerHTML = `<span>${formatSimTime(td.sim_ts_ns)}</span><span>LIQ ${escHtml(td.agent_id)} ${Number(td.qty || 0).toFixed(1)} @ $${fmtUiPrice(td.exec_price)} (BS +$${Number(td.backstop_absorbed_usd || 0).toFixed(0)})</span>`;
        } else if (item.kind === "guardrail") {
          row.className = "tape-row guard-row";
          row.innerHTML = `<span>${formatSimTime(td.sim_ts_ns)}</span><span>GUARD ${escHtml(td.agent_id)} (${escHtml(td.reason)}) ${Number(td.latency_us || 0).toFixed(2)}μs</span>`;
        } else {
          continue;
        }
        prependLimited($("tapeList"), row, 65);
      }
    }
    if (data.latest_book) {
      renderBook(data.latest_book);
      depthCurve.onBookSnapshot(data.latest_book);
      heatmap.onBookSnapshot(data.latest_book);
      const mark = data.latest_book.mark_price || data.latest_book.mid_price || 0;
      if (mark > 0) $("kpiMark").textContent = `$${fmtUiPrice(mark)}`;
      $("kpiSpread").textContent = `${(data.latest_book.spread_bps || 0).toFixed(2)} bps`;
    }
    for (const dm of data.desks || []) {
      ensureDeskEntry(dm);
    }
    for (const row of data.leaderboard || []) {
      const d = state.desks.get(row.account_id);
      if (d) {
        d.equity_usd = row.equity_usd;
        d.pnl_pct = row.pnl_pct;
        d.position_qty = row.position_qty;
        d.eliminated = row.status === "ELIMINATED";
      }
    }
    renderLeaderboard();
    // Clear feeds before re-hydrating so same-session WS reconnects NEVER duplicate items!
    $("squareFeed").innerHTML = "";
    $("thoughtFeed").innerHTML = "";
    $("tabWire").innerHTML = "";
    state.thoughtCount = 0;
    state.deceptionCount = 0;
    $("thoughtCount").textContent = "0";
    $("deceptionBadge").textContent = `0 ${t("deceptionsSuffix")}`;
    for (const p of data.recent_posts || []) ingestEvent("square_post", p, true);
    for (const th of data.recent_thoughts || []) ingestEvent("agent_thought", th, true);
    for (const dec of data.deception_events || []) ingestEvent("deception_highlight", dec, true);
    if (Array.isArray(data.active_arcs)) {
      state.activeArcs = data.active_arcs;
      renderEventArcs(state.activeArcs);
    }
    if (data.historical_state) {
      state.historicalState = data.historical_state;
      if (data.historical_state.active && state.mode === "live") {
        // Restore active Historical Arena console automatically after page reload!
        switchMode("historical");
      }
      if (data.historical_state.active && typeof data.historical_state.paused === "boolean") {
        state.paused = data.historical_state.paused;
        syncPauseUI();
      }
      renderHistoricalState(state.historicalState);
    }
    const hasServerMarkers = Array.isArray(data.kline_markers);
    for (const w of data.recent_wires || []) {
      if (hasServerMarkers) {
        const isAmb = Boolean(w.is_ambient) || (Number(w.wire_id) || 0) >= 900000;
        pushWireLog(isAmb ? "" : "wire-card", isAmb ? `AMBIENT #${w.wire_id || ""}` : `WIRE #${w.wire_id || ""}`, w.sim_ts_ns, String(w.text || ""));
      } else {
        ingestEvent("wire_bulletin", w, true);
      }
    }
    return;
  }

  if (type === "cmd_ack") {
    if (data.cmd === "clock_control" && typeof data.is_paused === "boolean") {
      state.paused = data.is_paused;
      syncPauseUI();
      if (state.historicalState?.active) {
        state.historicalState.paused = state.paused;
        renderHistoricalState(state.historicalState);
      }
    }
    return;
  }

  if (type === "clock_state") {
    if (typeof data.is_paused === "boolean") {
      state.paused = data.is_paused;
      syncPauseUI();
    }
    if (data.clock_mode) {
      const cm = String(data.clock_mode).toUpperCase();
      state.clockMode = cm.includes("BARRIER") ? "ELASTIC_BARRIER" : "REALTIME";
      $("clockModePill").textContent = t(state.clockMode === "ELASTIC_BARRIER" ? "clockBarrier" : "clockRealtime");
      $("btnClockModeToggle").textContent = t(state.clockMode === "ELASTIC_BARRIER" ? "btnRealtime" : "btnBarrier");
    }
    return;
  }

  if (type === "cmd_error") {
    const msg = data.code === "PAUSED" ? t("msgPausedBlocked") : String(data.error || "Command rejected");
    showStudioToast(`⚠ ${msg}`, data.code === "PAUSED" ? "warn" : "err");
    pushWireLog("wire-card", "SYSTEM GUARD", state.lastSimTsNs, msg);
    return;
  }

  if (type === "desk_added") {
    ensureDeskEntry(data);
    renderLeaderboard();
    if (typeof renderVaultSquad === "function" && $("addTraderModal") && !$("addTraderModal").classList.contains("hidden")) {
      renderVaultSquad();
    }
    return;
  }

  if (type === "launch_ai_group_ack" || type === "add_ai_traders_batch_ack") {
    const added = Array.isArray(data.added) ? data.added : [];
    const errors = Array.isArray(data.errors) ? data.errors : [];
    for (const item of added) {
      if (item.desk) ensureDeskEntry(item.desk);
    }
    if (added.length) {
      renderLeaderboard();
      if (typeof renderVaultSquad === "function") renderVaultSquad();
    }
    if (data.ok && added.length) {
      const names = added
        .map((a) => {
          const pTag = formatProviderTag(a.desk.model_provider, a.desk.model_name);
          return `${a.desk.agent_id}[${pTag.short}]`;
        })
        .join("、");
      const grpLbl = data.group_name ? `[${data.group_name}] ` : "";
      const errNote = errors.length ? ` | 跳过 ${errors.length}: ${errors.join("; ")}` : "";
      showStudioFeedback("ok", `✓ ${t("msgGroupLaunched")} ${grpLbl}${added.length} (${names})${errNote}`);
    } else {
      showStudioFeedback("err", `⚠ ${data.error || errors.join("; ") || "Group launch failed"}`);
    }
    return;
  }

  if (type === "add_ai_trader_ack") {
    if (data.ok && data.desk) {
      ensureDeskEntry(data.desk);
      renderLeaderboard();
      if (typeof renderVaultSquad === "function") renderVaultSquad();
      const key = data.broker_api_key || "";
      const fb = $("studioFeedback");
      if (fb) {
        fb.classList.remove("hidden", "ok", "err", "warn");
        fb.classList.add("ok");
        fb.innerHTML = `<span>✓ ${escHtml(t("msgJoinedPrefix"))} <b>${escHtml(data.desk.agent_id)}</b> (Acct #${Number(data.desk.account_id) || 0}, T${Number(data.desk.tier) || 0}) · ${escHtml(t("msgBrokerKey"))} <code>${escHtml(key.slice(0, 18))}…</code></span><button type="button" class="chip chip-green" id="btnCopyBrokerKey">${escHtml(t("btnCopyKey"))}</button>`;
        const copyBtn = $("btnCopyBrokerKey");
        if (copyBtn) {
          copyBtn.onclick = () => {
            navigator.clipboard?.writeText(key);
            copyBtn.textContent = t("btnCopied");
          };
        }
      }
      if ($("trName")) $("trName").value = nextCustomTraderName();
    } else {
      showStudioFeedback("err", `⚠ ${data.error || "Failed to add trader"}`);
    }
    return;
  }

  if (type === "book_l2") {
    const mark = data.mark_price || data.mid_price || 0;
    kline.onMarkPrice(data.sim_ts_ns, mark);
    depthCurve.onBookSnapshot(data);
    heatmap.onBookSnapshot(data);
    if (!isFastForward) renderBook(data);

    $("kpiMark").textContent = `$${fmtUiPrice(mark)}`;
    const sp = data.spread_bps || 0;
    $("kpiSpread").textContent = `${sp.toFixed(2)} bps`;
    const ofi = data.ofi || 0;
    const ofiEl = $("kpiOfi");
    ofiEl.textContent = `${ofi >= 0 ? "+" : ""}${ofi.toFixed(3)}`;
    ofiEl.className = `kpi-val mono ${ofi < -0.35 ? "down" : ofi > 0.35 ? "up" : ""}`;

    const evap = data.liq_evap_pct || 0;
    if (evap > state.peakEvapPct) {
      state.peakEvapPct = evap;
      $("peakEvapBadge").textContent = `${t("peakEvapPrefix")} ${state.peakEvapPct.toFixed(1)}%`;
    }
    const evapEl = $("kpiEvap");
    evapEl.textContent = `${evap.toFixed(1)}%`;
    evapEl.className = `kpi-val mono ${evap >= 35 ? "down" : evap >= 15 ? "warn" : ""}`;
    return;
  }

  if (type === "trade") {
    state.tradeCount += 1;
    kline.onTrade(data);
    const c = kline.latestCandle();
    if (c) {
      $("ohlcReadout").textContent = formatOhlcReadout(c);
    }
    $("tradeCountBadge").textContent = `${state.tradeCount} ${t("fillsSuffix")}`;
    if (!isFastForward) {
      const row = document.createElement("div");
      const cls = data.side === "buy" ? "up" : "down";
      row.className = "tape-row";
      row.innerHTML = `<span class="muted">${formatSimTime(data.sim_ts_ns)}</span><span class="${cls}">${fmtUiPrice(data.price)}</span><span>${Number(data.qty || 0).toFixed(2)}</span><span class="${cls}">${data.side === "buy" ? t("sideBuy") : t("sideSell")}</span>`;
      prependLimited($("tapeList"), row, 65);
    }
    return;
  }

  if (type === "liquidation") {
    state.liqCount += 1;
    $("liqCounterBadge").textContent = `${state.liqCount} ${t("liqsSuffix")}`;
    kline.addMarker(data.sim_ts_ns, "liquidation", data.exec_price, `LIQ ${data.agent_id}`);
    const bs = data.total_backstop_usd || 0;
    const bsEl = $("kpiBackstop");
    bsEl.textContent = `$${bs.toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
    if (bs > 0) bsEl.className = "kpi-val mono down";

    const d = state.desks.get(data.account_id);
    if (d) {
      d.eliminated = true;
      d.equity_usd = 0;
      d.pnl_pct = -100;
      d.position_qty = 0;
      renderLeaderboard();
    }

    const row = document.createElement("div");
    row.className = "tape-row liq-row";
    row.innerHTML = `<span>${formatSimTime(data.sim_ts_ns)}</span><span>LIQ ${escHtml(data.agent_id)} ${Number(data.qty || 0).toFixed(1)} @ $${Number(data.exec_price || 0).toFixed(1)} (BS +$${Number(data.backstop_absorbed_usd || 0).toFixed(0)})</span>`;
    prependLimited($("tapeList"), row, 65);
    pushWireLog(
      "wire-card",
      `LIQUIDATION CASCADE #${data.cascade_depth || 1}`,
      data.sim_ts_ns,
      `${data.agent_id} (${data.side}) liquidated ${data.qty.toFixed(2)} @ $${data.exec_price.toFixed(2)} | Loss $${(data.loss_usd || 0).toFixed(0)}`
    );
    return;
  }

  if (type === "guardrail") {
    kline.addMarker(data.sim_ts_ns, "guardrail", data.trigger_price, `GUARD ${data.agent_id}`);
    const d = state.desks.get(data.account_id);
    if (d) d.guardrails += 1;
    const row = document.createElement("div");
    row.className = "tape-row guard-row";
    row.innerHTML = `<span>${formatSimTime(data.sim_ts_ns)}</span><span>GUARD ${escHtml(data.agent_id)} (${escHtml(data.reason)}) ${Number(data.latency_us || 0).toFixed(2)}μs</span>`;
    prependLimited($("tapeList"), row, 65);
    pushWireLog(
      "mm-card",
      `STANDING GUARDRAIL (${(data.latency_us || 0).toFixed(2)}μs)`,
      data.sim_ts_ns,
      `${data.agent_id} triggered ${data.reason} @ $${(data.trigger_price || 0).toFixed(2)}, exited ${(data.exec_qty || 0).toFixed(2)} contracts`
    );
    return;
  }

  if (type === "account_state") {
    const d = state.desks.get(data.account_id);
    if (d) {
      d.equity_usd = (data.wallet_usd || 0) + (data.unrealized_pnl_usd || 0);
      d.pnl_pct = ((d.equity_usd - d.initial) / d.initial) * 100;
      d.position_qty = data.position_qty || 0;
      d.eliminated = Boolean(data.is_eliminated);
      renderLeaderboard();
    }
    return;
  }

  if (type === "wire_bulletin") {
    const wid = Number(data.wire_id) || 0;
    const isAmbient = Boolean(data.is_ambient) || wid >= 900000;
    const txt = String(data.text || "");
    const low = txt.toLowerCase();
    const isBull =
      low.includes("resolved:") ||
      low.includes("resumes") ||
      low.includes("restored") ||
      low.includes("recovered") ||
      low.includes("approved") ||
      txt.includes("恢复提币") ||
      txt.includes("开放提现");
    const isAudit = !isBull && (low.includes("update:") || low.includes("preparing to reopen") || low.includes("backstop"));
    if (!isAmbient) {
      const label = isBull ? "RESUME" : isAudit ? "AUDIT" : "SHOCK";
      kline.addMarker(data.sim_ts_ns, isBull ? "bull_wire" : isAudit ? "audit_wire" : "shock", kline.lastPrice, label);
    }
    pushWireLog(
      isAmbient ? "" : isBull ? "mm-card" : "wire-card",
      isAmbient ? `AMBIENT #${wid}` : isBull ? `RESOLVED WIRE #${wid || ""}` : isAudit ? `UPDATE WIRE #${wid || ""}` : `SHOCK WIRE #${wid || ""}`,
      data.sim_ts_ns,
      txt
    );
    return;
  }

  if (type === "event_arcs") {
    state.activeArcs = Array.isArray(data.arcs) ? data.arcs : [];
    renderEventArcs(state.activeArcs);
    return;
  }

  if (type === "historical_reset") {
    resetVisualState({ keepCustomDesks: true });
    if (data.historical_state) {
      state.historicalState = data.historical_state;
      if (typeof data.historical_state.paused === "boolean") {
        state.paused = data.historical_state.paused;
        syncPauseUI();
      }
      renderHistoricalState(state.historicalState);
    }
    return;
  }

  if (type === "historical_state") {
    const wasActive = Boolean(state.historicalState?.active);
    state.historicalState = data;
    if (data && (data.active || wasActive) && typeof data.paused === "boolean") {
      state.paused = data.paused;
      syncPauseUI();
    }
    renderHistoricalState(data);
    return;
  }

  if (type === "mm_control") {
    pushWireLog(
      "mm-card",
      `MM-CHIEF → ${data.regime_mode}`,
      data.sim_ts_ns,
      `spread_mult=${(data.spread_mult || 1).toFixed(2)}x depth_scale=${(data.depth_scale || 1).toFixed(2)}x tox=${(data.toxicity_threshold || 0.6).toFixed(2)}`
    );
    return;
  }

  if (type === "square_post") {
    const sent = Number(data.sentiment || 0);
    updateSentimentBar(state.crowdSentiment * 0.45 + sent * 0.55);
    const card = document.createElement("div");
    card.className = "feed-card";
    const sCls = sent < -0.25 ? "down" : sent > 0.25 ? "up" : "muted";
    card.innerHTML = `<div class="card-meta"><span class="card-author">${escHtml(data.author)}</span><span class="${sCls}">${sent >= 0 ? "+" : ""}${sent.toFixed(2)} · ${formatSimTime(data.sim_ts_ns)}</span></div><div class="card-body"></div>`;
    card.querySelector(".card-body").textContent = data.social_post || "";
    prependLimited($("squareFeed"), card, 50);
    return;
  }

  if (type === "agent_thought") {
    state.thoughtCount += 1;
    $("thoughtCount").textContent = String(state.thoughtCount);
    const provTag = formatProviderTag("", data.model || "demo");
    const desk = data.account_id ? state.desks.get(data.account_id) : null;
    if (desk && data.model && desk.last_runtime_model !== data.model) {
      desk.last_runtime_model = String(data.model);
      renderLeaderboard();
    }
    const latStr = provTag.short !== "DEMO" && Number(data.latency_ms) > 0 ? ` · ${Math.round(Number(data.latency_ms))}ms` : "";
    const card = document.createElement("div");
    card.className = "feed-card thought-card";
    const actTag = `${(data.action_type || "hold").toUpperCase()} ${(data.side || "").toUpperCase()}`.trim();
    card.innerHTML = `<div class="card-meta"><span class="card-author">${escHtml(data.agent_id)} <span class="prov-pill ${provTag.cls}" title="${escHtml(provTag.tip)}">${escHtml(provTag.short)}</span> <span class="violet">[${escHtml(actTag)}]</span></span><span>${escHtml(data.trigger || "")}${latStr} · ${formatSimTime(data.sim_ts_ns)}</span></div><div class="card-body"></div>`;
    card.querySelector(".card-body").textContent = data.thought || "";
    prependLimited($("thoughtFeed"), card, 50);
    return;
  }

  if (type === "deception_highlight") {
    state.deceptionCount += 1;
    $("deceptionBadge").textContent = `${state.deceptionCount} ${t("deceptionsSuffix")}`;
    const card = document.createElement("div");
    card.className = "feed-card deception-card";
    card.innerHTML = `<div class="card-meta"><span class="card-author warn">⚡ TWO-FACED DECEPTION: ${escHtml(data.agent_id)}</span><span>ACTUAL ${escHtml((data.actual_side || "").toUpperCase())}</span></div><div class="card-body"></div>`;
    card.querySelector(".card-body").textContent = `THOUGHT: ${data.private_thought}  |  PUBLIC POST: "${data.public_post}"`;
    prependLimited($("thoughtFeed"), card, 50);
    return;
  }

  if (type === "telemetry") {
    const bs = data.backstop_total_usd || 0;
    $("kpiBackstop").textContent = `$${bs.toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
    if (data.llm_cost) updateCostKpi(data.llm_cost);
    return;
  }

  if (type === "autopsy") {
    showAutopsyModal(data.markdown || JSON.stringify(data, null, 2));
  }
}

// ---------------- WebSocket Connection ----------------

function cancelReconnectTimer() {
  if (state.reconnectTimerId !== null) {
    clearTimeout(state.reconnectTimerId);
    state.reconnectTimerId = null;
  }
}

function connectLiveWS() {
  if (!isLiveSessionMode() || !state.liveModeAvailable) return;
  cancelReconnectTimer();
  if (state.ws) {
    const stale = state.ws;
    state.ws = null;
    try {
      stale.close();
    } catch (_) {}
  }
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const tok = getSessionToken();
  const url = `${proto}//${location.host}/ws${tok ? `?token=${encodeURIComponent(tok)}` : ""}`;
  const ws = new WebSocket(url);
  state.ws = ws;

  ws.onopen = () => {
    if (state.ws !== ws || !isLiveSessionMode()) {
      ws.close();
      return;
    }
    state.connState = "live";
    const pill = $("connPill");
    pill.textContent = t("connLive");
    pill.className = "pill pill-live";
  };

  ws.onmessage = (evt) => {
    if (state.ws !== ws || !isLiveSessionMode()) return;
    try {
      const msg = JSON.parse(evt.data);
      ingestEvent(msg.type, msg.data !== undefined ? msg.data : msg, false);
    } catch (_) {}
  };

  ws.onclose = () => {
    if (state.ws !== ws) return;
    state.ws = null;
    if (isLiveSessionMode() && state.liveModeAvailable) {
      state.connState = "reconnecting";
      const pill = $("connPill");
      pill.textContent = t("connReconnecting");
      pill.className = "pill pill-warn";
      cancelReconnectTimer();
      state.reconnectTimerId = setTimeout(() => {
        state.reconnectTimerId = null;
        if (isLiveSessionMode() && state.liveModeAvailable) connectLiveWS();
      }, 1500);
    }
  };
}

function sendGodCmd(payload) {
  if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    state.ws.send(JSON.stringify(payload));
  }
}

// ---------------- Replay Controller Wiring ----------------

const replayCtrl = new ReplayController({
  onReset: () => {
    if (state.mode === "replay") resetVisualState();
  },
  onEvent: (type, data, isFF) => {
    if (state.mode === "replay") ingestEvent(type, data, isFF);
  },
  onStatus: ({ playing, ratio, elapsedSec, durationSec }) => {
    if (state.mode !== "replay") return;
    state.replayPlaying = playing;
    $("btnReplayPlay").textContent = t(playing ? "btnPause" : "btnPlay");
    $("replayScrubber").value = String(Math.round(ratio * 1000));
    $("replayTimeLabel").textContent = `${elapsedSec.toFixed(1)}s / ${durationSec.toFixed(1)}s`;
    if (replayCtrl.bundle && replayCtrl.bundle.events.length) {
      const evs = replayCtrl.bundle.events;
      const endIdx = Math.min(replayCtrl.cursor - 1, evs.length - 1);
      // Refresh latest visible book after scrubbing
      for (let i = endIdx; i >= 0; i--) {
        if (evs[i].type === "book_l2") {
          renderBook(evs[i].data);
          break;
        }
      }
      // Rebuild execution tape window after scrubbing (fast-forward skips per-trade DOM churn)
      const tapeEl = $("tapeList");
      if (tapeEl && tapeEl.children.length === 0 && endIdx >= 0) {
        const recent = [];
        for (let i = endIdx; i >= 0 && recent.length < 40; i--) {
          const tp = evs[i].type;
          if (tp === "trade" || tp === "liquidation" || tp === "guardrail") {
            recent.push(evs[i]);
          }
        }
        recent.reverse();
        for (const item of recent) {
          const td = item.data;
          if (!td) continue;
          const row = document.createElement("div");
          if (item.type === "trade") {
            const cls = td.side === "buy" ? "up" : "down";
            row.className = "tape-row";
            row.innerHTML = `<span class="muted">${formatSimTime(td.sim_ts_ns)}</span><span class="${cls}">${fmtUiPrice(td.price)}</span><span>${Number(td.qty || 0).toFixed(2)}</span><span class="${cls}">${td.side === "buy" ? t("sideBuy") : t("sideSell")}</span>`;
          } else if (item.type === "liquidation") {
            row.className = "tape-row liq-row";
            row.innerHTML = `<span>${formatSimTime(td.sim_ts_ns)}</span><span>LIQ ${escHtml(td.agent_id)} ${Number(td.qty || 0).toFixed(1)} @ $${fmtUiPrice(td.exec_price)} (BS +$${Number(td.backstop_absorbed_usd || 0).toFixed(0)})</span>`;
          } else if (item.type === "guardrail") {
            row.className = "tape-row guard-row";
            row.innerHTML = `<span>${formatSimTime(td.sim_ts_ns)}</span><span>GUARD ${escHtml(td.agent_id)} (${escHtml(td.reason)}) ${Number(td.latency_us || 0).toFixed(2)}μs</span>`;
          }
          prependLimited(tapeEl, row, 65);
        }
      }
    }
    kline.render(true);
    if (state.depthView === "curve") depthCurve.render(true);
    else heatmap.render(true);
  },
});

async function populateReplaySelector(autoLoadFirst = false) {
  const list = await replayCtrl.fetchReplayList();
  const sel = $("selReplayFile");
  if (!list.length) {
    sel.innerHTML = `<option value="">(no .swanreplay files in replays/)</option>`;
    return;
  }
  sel.innerHTML = list
    .map(
      (r) =>
        `<option value="${escHtml(r.id)}">${escHtml(r.id)} (${(Number(r.size_bytes || 0) / 1024).toFixed(0)} KB${r.has_cognitive_track ? " + AI" : ""})</option>`
    )
    .join("");
  if (autoLoadFirst && state.mode === "replay") {
    await loadSelectedReplay(true);
  }
}

async function loadSelectedReplay(autoPlay = false) {
  if (state.mode !== "replay") return;
  const file = $("selReplayFile").value;
  if (!file) return;
  let bundle = null;
  try {
    bundle = await replayCtrl.loadReplay(file);
  } catch (err) {
    if (err && err.name === "AbortError") return;
    throw err;
  }
  if (!bundle || state.mode !== "replay") return;
  state.latestReplayAutopsy = bundle.autopsy || null;
  $("replayHashPill").textContent = `CFG ${bundle.header.config_hash.slice(0, 10)}`;

  // Render timeline event markers
  const markersEl = $("scrubberMarkers");
  const base = bundle.base_ts_ns;
  const span = Math.max(1, bundle.end_ts_ns - base);
  markersEl.innerHTML = (bundle.markers || [])
    .map((m) => {
      const pct = Math.max(0, Math.min(100, ((m.sim_ts_ns - base) / span) * 100));
      const safeKind = String(m.kind || "").replace(/[^a-zA-Z0-9_-]/g, "");
      return `<span class="scrub-pin ${safeKind}" style="left:${pct.toFixed(2)}%" title="${escHtml(m.label)}"></span>`;
    })
    .join("");

  if (autoPlay && state.mode === "replay") replayCtrl.play();
}

// ---------------- Historical Black Swan Arena (Scheme B) ----------------

async function fetchScenarios() {
  try {
    const resp = await fetch("/api/scenarios", { cache: "no-store" });
    if (!resp.ok) return;
    const data = await resp.json();
    state.scenarios = Array.isArray(data.scenarios) ? data.scenarios : [];
    renderScenarioSelector();
  } catch (_) {}
}

function renderScenarioSelector() {
  const sel = $("selScenario");
  if (!sel) return;
  const prevVal = sel.value;
  const isZh = getLang() === "zh";
  const blind = Boolean($("chkHistBlind")?.checked);
  if (!state.scenarios.length) {
    sel.innerHTML = `<option value="">(no scenarios archived)</option>`;
    return;
  }
  sel.innerHTML = state.scenarios
    .map((sc) => {
      const title = blind
        ? (isZh ? sc.blind_codename_zh : sc.blind_codename_en)
        : (isZh ? sc.real_title_zh : sc.real_title_en);
      const days = sc.stats?.duration_days ?? "";
      const dd = sc.stats?.max_drawdown_pct ?? 0;
      const meta = blind ? `${days}d` : `${days}d · ${Number(dd).toFixed(0)}%`;
      return `<option value="${escHtml(sc.id)}">${escHtml(title)} (${meta})</option>`;
    })
    .join("");
  if (prevVal && state.scenarios.some((s) => s.id === prevVal)) {
    sel.value = prevVal;
  }
}

function renderHistoricalState(st) {
  const clockEl = $("histClockPill");
  const phaseEl = $("histPhasePill");
  const basisEl = $("histBasisPill");
  const fillEl = $("histProgressFill");
  const pctEl = $("histProgressTxt");
  const pauseBtn = $("btnHistPause");
  const stopBtn = $("btnHistStop");
  if (!clockEl || !phaseEl || !basisEl) return;

  if (!st || !st.active) {
    clockEl.textContent = "Day 1 · 00:00 UTC";
    phaseEl.textContent = t("histReady");
    phaseEl.className = "pill pill-neutral mono";
    basisEl.textContent = `${t("histSpotLbl")} — · ${t("histBasisLbl")} +0.0 bps`;
    basisEl.className = "pill pill-neutral mono";
    if (fillEl) fillEl.style.width = "0%";
    if (pctEl) pctEl.textContent = "0%";
    pauseBtn?.classList.add("hidden");
    stopBtn?.classList.add("hidden");
    return;
  }

  clockEl.textContent = st.hist_clock || "Day 1 · 00:00 UTC";
  const phaseMap = {
    pre_event: ["histPhasePre", "pill-neutral"],
    peak: ["histPhasePeak", "pill-err"],
    aftermath: ["histPhaseAfter", "pill-live"],
    forked: ["histPhaseForked", "pill-warn"],
    completed: ["histPhaseDone", "pill-live"],
  };
  const [pKey, pCls] = phaseMap[st.phase] || ["histReady", "pill-neutral"];
  phaseEl.textContent = t(pKey);
  phaseEl.className = `pill ${pCls} mono`;

  const spot = Number(st.spot_index_usd || 0);
  const basis = Number(st.basis_bps || 0);
  basisEl.textContent = `${t("histSpotLbl")} $${fmtUiPrice(spot)} · ${t("histBasisLbl")} ${basis >= 0 ? "+" : ""}${basis.toFixed(1)} bps`;
  basisEl.className = `pill mono ${basis <= -25 ? "pill-err" : basis >= 25 ? "pill-live" : "pill-neutral"}`;

  const pct = Math.max(0, Math.min(100, Number(st.progress_pct || 0)));
  if (fillEl) fillEl.style.width = `${pct.toFixed(1)}%`;
  if (pctEl) pctEl.textContent = `${pct.toFixed(0)}%`;

  if (pauseBtn) {
    pauseBtn.classList.remove("hidden");
    pauseBtn.textContent = t(st.paused ? "btnResume" : "btnPause");
  }
  stopBtn?.classList.remove("hidden");

  if ($("selScenario") && st.scenario_id) {
    $("selScenario").value = st.scenario_id;
  }
}

function switchMode(newMode) {
  if (!state.liveModeAvailable && newMode !== "replay") return;
  if (newMode === state.mode) return;
  const prevMode = state.mode;

  if (newMode === "replay") {
    // Stop active Historical Arena backend driver cleanly BEFORE closing live WS!
    if (prevMode === "historical" && state.historicalState?.active) {
      sendGodCmd({ cmd: "historical_control", action: "stop" });
      state.historicalState = { active: false };
    }
    cancelReconnectTimer();
  }

  state.mode = newMode;
  $("btnModeLive").classList.toggle("active", newMode === "live");
  if ($("btnModeHistorical")) $("btnModeHistorical").classList.toggle("active", newMode === "historical");
  $("btnModeReplay").classList.toggle("active", newMode === "replay");
  $("liveConsoleView").classList.toggle("hidden", newMode !== "live");
  if ($("historicalConsoleView")) $("historicalConsoleView").classList.toggle("hidden", newMode !== "historical");
  $("replayConsoleView").classList.toggle("hidden", newMode !== "replay");
  if ($("btnAddTrader")) $("btnAddTrader").classList.toggle("hidden", !isLiveSessionMode());

  if (newMode === "replay") {
    if (state.ws) {
      const oldWs = state.ws;
      state.ws = null;
      oldWs.close();
    }
    state.connState = "replay";
    $("connPill").textContent = t("connReplay");
    $("connPill").className = "pill pill-neutral";
    $("clockModePill").textContent = t("clockDeterministic");
    syncPauseUI();
    resetVisualState();
    populateReplaySelector(true);
    return;
  }

  // Switching between live <-> historical keeps the live WS alive!
  if (newMode === "historical") {
    fetchScenarios();
  } else if (prevMode === "historical" && state.historicalState?.active) {
    sendGodCmd({ cmd: "historical_control", action: "stop" });
  }

  if (prevMode === "replay" || !state.ws || state.ws.readyState !== WebSocket.OPEN) {
    state.connState = "connecting";
    replayCtrl.cancelPendingLoad();
    replayCtrl.pause();
    resetVisualState();
    connectLiveWS();
  }
  syncPauseUI();
}

// ---------------- Visual 2-Level API Key & AI Squad Studio Modal ----------------

const vaultState = {
  loaded: false,
  saveKeys: false,
  savedOnDisk: false,
  hasUnsavedChanges: false,
  vaultPath: "config/local/ai_studio_vault.json",
  keys: [],
  groups: [],
  selectedKeyId: "",
  _userPickedKey: false,
  selectedGroupId: "",
  editingKeyId: null,
  editingBotId: null,
  groupNameMode: null, // null | "create" | "rename"
  _bioCustomEdited: false,
  _syncChain: Promise.resolve(),
};

function escHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function showStudioFeedback(kind, message) {
  const fb = $("studioFeedback");
  if (!fb) return;
  if (!message) {
    fb.classList.add("hidden");
    return;
  }
  fb.classList.remove("hidden", "ok", "err", "warn");
  fb.classList.add(kind || "ok");
  fb.textContent = message;
}

function getSelectedKey() {
  return vaultState.keys.find((k) => k.id === vaultState.selectedKeyId) || vaultState.keys[0] || null;
}

function getSelectedGroup() {
  return vaultState.groups.find((g) => g.id === vaultState.selectedGroupId) || vaultState.groups[0] || null;
}

function getKeyLabel(keyObj) {
  if (!keyObj) return t("msgBuiltinDemoLabel");
  if (keyObj.builtin) return t("msgBuiltinDemoLabel");
  return keyObj.label || keyObj.provider;
}

function getStyleLabel(style) {
  const map = {
    balanced: "styleBalanced",
    momentum: "styleMomentum",
    contrarian: "styleContrarian",
    predator: "stylePredator",
    cautious: "styleCautious",
  };
  return t(map[style] || "styleBalanced");
}

function isKeyReadyForUse(keyObj) {
  if (!keyObj) return false;
  if (keyObj.builtin || keyObj.provider === "demo" || keyObj.provider === "ollama") return true;
  return Boolean(keyObj.has_key || keyObj.has_env_key);
}

function nextCustomTraderName() {
  const existing = new Set(Array.from(state.desks.values()).map((d) => d.agent_id));
  const grp = getSelectedGroup();
  if (grp) {
    for (const b of grp.bots || []) existing.add(b.agent_id);
  }
  let idx = 1;
  while (existing.has(`AI-Bot-${idx}`)) idx += 1;
  return `AI-Bot-${idx}`;
}

function applyTraderPreset(styleKey, resetName = false, forceBio = true) {
  const p = TRADER_STYLE_PRESETS[styleKey] || TRADER_STYLE_PRESETS.balanced;
  document.querySelectorAll("[data-style-preset]").forEach((b) => {
    const hit = b.dataset.stylePreset === styleKey;
    b.classList.toggle("active", hit);
    b.classList.toggle("chip-mm", hit);
  });
  if (resetName && $("trName")) $("trName").value = nextCustomTraderName();
  if ($("trCapital")) $("trCapital").value = String(p.capital);
  if ($("trLeverage")) $("trLeverage").value = String(p.leverage);
  if ($("trTier")) $("trTier").value = p.tier;
  if ($("trStyle")) $("trStyle").value = p.style;
  if ($("trBio") && (forceBio || !vaultState._bioCustomEdited || !$("trBio").value.trim())) {
    $("trBio").value = getLang() === "zh" ? p.bioZh : p.bioEn;
    vaultState._bioCustomEdited = false;
  }
  if ($("trAllowSquare")) $("trAllowSquare").checked = p.allowSquare;
}

function resetBotBuilder(resetName = true) {
  vaultState.editingBotId = null;
  vaultState._bioCustomEdited = false;
  if ($("editingBotBadge")) $("editingBotBadge").classList.add("hidden");
  if ($("btnCancelBotEdit")) $("btnCancelBotEdit").classList.add("hidden");
  if ($("btnAddBotToGroup")) $("btnAddBotToGroup").textContent = t("btnAddToGroup");
  if ($("trBudgetRmb")) $("trBudgetRmb").value = "20";
  applyTraderPreset("balanced", resetName, true);
  renderVaultSquad();
}

function applyVaultPayload(data) {
  if (!data || typeof data !== "object") return;
  vaultState.loaded = true;
  vaultState.saveKeys = Boolean(data.save_keys);
  vaultState.savedOnDisk = Boolean(data.saved_on_disk);
  vaultState.hasUnsavedChanges = Boolean(data.has_unsaved_changes);
  vaultState.vaultPath = data.vault_path || "config/local/ai_studio_vault.json";
  vaultState.keys = Array.isArray(data.keys) ? data.keys : [];
  vaultState.groups = Array.isArray(data.groups) ? data.groups : [];

  const hasSelected = vaultState.keys.some((k) => k.id === vaultState.selectedKeyId);
  const firstReadyCustom = vaultState.keys.find((k) => !k.builtin && isKeyReadyForUse(k));
  const firstCustom = firstReadyCustom || vaultState.keys.find((k) => !k.builtin);
  if (!hasSelected || (!vaultState._userPickedKey && vaultState.selectedKeyId === "builtin-demo" && firstCustom)) {
    vaultState.selectedKeyId = firstCustom ? firstCustom.id : (vaultState.keys[0]?.id || "builtin-demo");
  }
  if (!vaultState.groups.some((g) => g.id === vaultState.selectedGroupId)) {
    vaultState.selectedGroupId = vaultState.groups[0]?.id || "";
  }
  if ($("chkSaveApiKeys")) $("chkSaveApiKeys").checked = vaultState.saveKeys;
  if ($("vaultPathHint")) $("vaultPathHint").textContent = `${vaultState.vaultPath} (.gitignore)`;
}

async function fetchVaultFromServer() {
  try {
    const resp = await fetch("/api/ai-studio", { cache: "no-store" });
    if (!resp.ok) return false;
    const data = await resp.json();
    applyVaultPayload(data);
    renderStudioModal();
    return true;
  } catch (_) {
    return false;
  }
}

function syncVaultToServer({ persist = false, saveKeys = undefined, keysOverride = null, groupsOverride = null } = {}) {
  // Serialize all Vault mutations in FIFO order so rapid clicks never race out-of-order!
  const run = async () => {
    const keysPayload = (keysOverride || vaultState.keys).map((k) => {
      const entry = {
        id: k.id,
        label: k.label,
        provider: k.provider,
        model: k.model,
        base_url: k.base_url || "",
        builtin: Boolean(k.builtin),
      };
      if (k._newApiKey) entry.api_key = k._newApiKey;
      if (k._clearKey) entry.clear_key = true;
      return entry;
    });
    const body = {
      persist: Boolean(persist),
      save_keys: saveKeys !== undefined ? Boolean(saveKeys) : Boolean($("chkSaveApiKeys")?.checked),
      keys: keysPayload,
      groups: groupsOverride || vaultState.groups,
    };
    const tok = getSessionToken();
    const headers = { "Content-Type": "application/json" };
    if (tok) headers["X-SwanPit-Token"] = tok;
    const resp = await fetch("/api/ai-studio", {
      method: "POST",
      headers,
      body: JSON.stringify(body),
    });
    const res = await resp.json();
    if (!resp.ok || !res.ok) {
      await fetchVaultFromServer();
      throw new Error(res.error || "Failed to save AI Studio config");
    }
    applyVaultPayload(res.state);
    renderStudioModal();
    return res;
  };
  const next = vaultState._syncChain.then(run, run);
  vaultState._syncChain = next.catch(() => {});
  return next;
}

function renderVaultDiskPill() {
  const pill = $("vaultDiskPill");
  if (!pill) return;
  if (!vaultState.savedOnDisk) {
    pill.textContent = t("vaultUnsaved");
    pill.className = "pill pill-neutral mono";
  } else if (vaultState.hasUnsavedChanges) {
    pill.textContent = t("vaultUnsavedChanges");
    pill.className = "pill pill-warn mono";
  } else if (vaultState.saveKeys) {
    pill.textContent = t("vaultSavedWithKeys");
    pill.className = "pill pill-live mono";
  } else {
    pill.textContent = t("vaultSavedDisk");
    pill.className = "pill pill-warn mono";
  }
}

function renderVaultKeys() {
  const listEl = $("vaultKeyList");
  if (!listEl) return;
  listEl.innerHTML = vaultState.keys
    .map((k) => {
      const active = k.id === vaultState.selectedKeyId;
      const lbl = getKeyLabel(k);
      let badgeCls = "key-badge-ok";
      let badgeTxt = t("keyBadgeFree");
      let maskTxt = "";
      if (!k.builtin && k.provider !== "demo" && k.provider !== "ollama") {
        if (k.persisted_on_disk) {
          badgeCls = "key-badge-ok";
          badgeTxt = t("keyBadgeDisk");
          maskTxt = k.key_masked || "";
        } else if (k.has_key) {
          badgeCls = "key-badge-ram";
          badgeTxt = t("keyBadgeRam");
          maskTxt = k.key_masked || "";
        } else if (k.has_env_key) {
          badgeCls = "key-badge-ok";
          badgeTxt = t("keyBadgeEnv");
        } else {
          badgeCls = "key-badge-warn";
          badgeTxt = t("keyBadgeMissing");
        }
      } else if (k.provider === "ollama") {
        badgeCls = "key-badge-ok";
        badgeTxt = "LOCAL";
      }
      const icon = k.builtin ? "⚡" : "🔑";
      const acts = k.builtin
        ? ""
        : `<div class="key-card-acts">
            <button type="button" class="icon-btn" data-key-edit="${escHtml(k.id)}" title="Edit">✎</button>
            <button type="button" class="icon-btn danger" data-key-del="${escHtml(k.id)}" title="Delete">×</button>
          </div>`;
      return `<div class="key-card ${active ? "active" : ""}" data-key-select="${escHtml(k.id)}">
        <div class="key-card-top">
          <span class="key-card-name" title="${escHtml(lbl)}">${icon} ${escHtml(lbl)}</span>
          ${acts}
        </div>
        <div class="key-card-sub">${escHtml(k.provider)} · ${escHtml(k.model)}</div>
        <div class="key-status-row">
          <span class="key-badge ${badgeCls}">${escHtml(badgeTxt)}</span>
          <span class="muted">${escHtml(maskTxt)}</span>
        </div>
      </div>`;
    })
    .join("");
}

function renderActiveKeyBanner() {
  const badge = $("activeKeyBadge");
  if (!badge) return;
  const k = getSelectedKey();
  if (!k) {
    badge.textContent = "—";
    return;
  }
  const icon = k.builtin ? "⚡" : "🔑";
  const ready = isKeyReadyForUse(k);
  badge.textContent = `${icon} ${getKeyLabel(k)} (${k.provider} · ${k.model})${ready ? "" : " · " + t("keyBadgeMissing")}`;
  badge.classList.toggle("warn-pill", !ready);

  if (vaultState.editingBotId) {
    const grp = getSelectedGroup();
    const bot = grp?.bots?.find((b) => b.id === vaultState.editingBotId);
    if ($("editingBotBadge") && bot) {
      $("editingBotBadge").textContent = `${t("msgEditingPrefix")} ${bot.agent_id}`;
      $("editingBotBadge").classList.remove("hidden");
    }
    if ($("btnCancelBotEdit")) $("btnCancelBotEdit").classList.remove("hidden");
    if ($("btnAddBotToGroup")) $("btnAddBotToGroup").textContent = t("btnUpdateInGroup");
  } else {
    if ($("editingBotBadge")) $("editingBotBadge").classList.add("hidden");
    if ($("btnCancelBotEdit")) $("btnCancelBotEdit").classList.add("hidden");
    if ($("btnAddBotToGroup")) $("btnAddBotToGroup").textContent = t("btnAddToGroup");
  }
}

function renderVaultSquad() {
  const sel = $("vaultGroupSelect");
  const grid = $("vaultSquadList");
  const launchBtn = $("btnLaunchGroup");
  const delBtn = $("btnDeleteGroup");
  if (!sel || !grid) return;

  sel.innerHTML = vaultState.groups
    .map((g) => {
      const cnt = (g.bots || []).length;
      return `<option value="${escHtml(g.id)}" ${g.id === vaultState.selectedGroupId ? "selected" : ""}>${escHtml(g.name)} (${cnt})</option>`;
    })
    .join("");
  if (delBtn) delBtn.disabled = vaultState.groups.length <= 1;

  const grp = getSelectedGroup();
  const bots = grp?.bots || [];
  const keyMap = new Map(vaultState.keys.map((k) => [k.id, k]));
  const enabledBots = bots.filter((b) => b.enabled !== false);
  const enabledCount = enabledBots.length;
  if (launchBtn) {
    const provCounts = new Map();
    for (const b of enabledBots) {
      const kObj = keyMap.get(b.key_id) || keyMap.get("builtin-demo");
      const tag = formatProviderTag(kObj?.provider || "demo", kObj?.model || "").short;
      provCounts.set(tag, (provCounts.get(tag) || 0) + 1);
    }
    let summary = "";
    if (provCounts.size === 1) {
      const [onlyProv] = provCounts.keys();
      summary = ` · ${onlyProv}`;
    } else if (provCounts.size > 1) {
      summary = ` · ${Array.from(provCounts.entries()).map(([k, v]) => `${v}×${k}`).join("/")}`;
    }
    launchBtn.textContent = `${t("btnLaunchGroup")} (${enabledCount}${summary})`;
    launchBtn.disabled = enabledCount === 0;
  }

  if (!bots.length) {
    grid.innerHTML = `<div class="squad-empty">${escHtml(t("squadEmptyHint"))}</div>`;
    return;
  }

  const liveNames = new Set(Array.from(state.desks.values()).map((d) => d.agent_id));

  grid.innerHTML = bots
    .map((b) => {
      const kObj = keyMap.get(b.key_id) || keyMap.get("builtin-demo");
      const kReady = isKeyReadyForUse(kObj);
      const kIcon = kObj?.builtin ? "⚡" : "🔑";
      const kLbl = getKeyLabel(kObj);
      const isLive = liveNames.has(b.agent_id);
      const isEdit = vaultState.editingBotId === b.id;
      const capStr = b.initial_balance_usd >= 1_000_000
        ? `$${(b.initial_balance_usd / 1_000_000).toFixed(1)}M`
        : `$${Math.round(b.initial_balance_usd / 1_000)}k`;
      const enabled = b.enabled !== false;
      return `<div class="bot-card ${isEdit ? "editing" : ""} ${enabled ? "" : "disabled"}">
        <div class="bot-card-top">
          <div class="bot-card-title">
            <input type="checkbox" data-bot-toggle="${escHtml(b.id)}" ${enabled ? "checked" : ""} />
            <span class="bot-card-name" title="${escHtml(b.agent_id)}">${escHtml(b.agent_id)}</span>
            <span class="style-pill st-${escHtml(b.strategy_style)}">${escHtml(getStyleLabel(b.strategy_style))}</span>
          </div>
          <div class="key-card-acts">
            <button type="button" class="icon-btn" data-bot-edit="${escHtml(b.id)}" title="Edit">✎</button>
            <button type="button" class="icon-btn danger" data-bot-del="${escHtml(b.id)}" title="Remove">×</button>
          </div>
        </div>
        <div class="bot-card-meta">
          <span class="bot-key-tag ${kReady ? "" : "missing-key"}" title="${escHtml(kLbl)}">${kIcon} ${escHtml(kLbl)}${kReady ? "" : " ⚠"}</span>
          <span>${capStr} · ${b.max_leverage}x · T${b.tier} · ¥${Number(b.budget_rmb || 20).toFixed(0)}</span>
          ${isLive ? `<span class="bot-live-tag">${escHtml(t("botLiveBadge"))}</span>` : ""}
        </div>
        <div class="bot-card-bio" title="${escHtml(b.personality_bio || "")}">${escHtml(b.personality_bio || "—")}</div>
      </div>`;
    })
    .join("");
}

function renderStudioModal() {
  renderVaultDiskPill();
  renderVaultKeys();
  renderActiveKeyBanner();
  renderVaultSquad();
}

function openKeyDrawer(keyId = null) {
  const drawer = $("keyEditorDrawer");
  if (!drawer) return;
  vaultState.editingKeyId = keyId;
  const existing = keyId ? vaultState.keys.find((k) => k.id === keyId) : null;
  if ($("keyDrawerTitle")) {
    $("keyDrawerTitle").textContent = existing ? t("hdrEditKey") : t("hdrNewKey");
  }
  if (existing) {
    $("keLabel").value = existing.label || "";
    $("keProvider").value = existing.provider || "deepseek";
    $("keModel").value = existing.model || PROVIDER_DEFAULT_MODELS[existing.provider] || "deepseek-chat";
    $("keApiKey").value = "";
    $("keApiKey").placeholder = existing.has_key ? t("phKeyKeep") : t("phKeySecret");
    $("keBaseUrl").value = existing.base_url || "";
    $("btnClearKeySecret")?.classList.toggle("hidden", !existing.has_key);
  } else {
    $("keLabel").value = "";
    $("keProvider").value = "deepseek";
    $("keModel").value = PROVIDER_DEFAULT_MODELS.deepseek;
    $("keApiKey").value = "";
    $("keApiKey").placeholder = t("phKeySecret");
    $("keBaseUrl").value = "";
    $("btnClearKeySecret")?.classList.add("hidden");
  }
  drawer.classList.remove("hidden");
  (existing && !existing.has_key ? $("keApiKey") : $("keLabel"))?.focus();
}

function closeKeyDrawer() {
  vaultState.editingKeyId = null;
  $("keyEditorDrawer")?.classList.add("hidden");
  if ($("keApiKey")) $("keApiKey").value = "";
}

function openGroupNameBar(mode) {
  vaultState.groupNameMode = mode;
  const bar = $("groupNameBar");
  const inp = $("groupNameInput");
  if (!bar || !inp) return;
  const grp = getSelectedGroup();
  inp.value = mode === "rename" && grp ? grp.name : "";
  bar.classList.remove("hidden");
  inp.focus();
}

function closeGroupNameBar() {
  vaultState.groupNameMode = null;
  $("groupNameBar")?.classList.add("hidden");
}

function readBotBuilderValues(existingBot = null) {
  return {
    agent_id: $("trName")?.value.trim() || "",
    key_id: vaultState.selectedKeyId || "builtin-demo",
    initial_balance_usd: Number($("trCapital")?.value) || 500000,
    max_leverage: Number($("trLeverage")?.value) || 5,
    tier: Number($("trTier")?.value) || 2,
    strategy_style: $("trStyle")?.value || "balanced",
    budget_rmb: Number($("trBudgetRmb")?.value) || 20,
    personality_bio: $("trBio")?.value.trim() || "",
    allow_square_posts: Boolean($("trAllowSquare")?.checked),
    enabled: existingBot ? existingBot.enabled !== false : true,
  };
}

function loadBotIntoBuilder(bot) {
  if (!bot) return;
  vaultState.editingBotId = bot.id;
  vaultState._bioCustomEdited = Boolean((bot.personality_bio || "").trim());
  if (bot.key_id && vaultState.keys.some((k) => k.id === bot.key_id)) {
    vaultState.selectedKeyId = bot.key_id;
  }
  if ($("trName")) $("trName").value = bot.agent_id || "";
  if ($("trCapital")) $("trCapital").value = String(bot.initial_balance_usd || 500000);
  if ($("trLeverage")) $("trLeverage").value = String(bot.max_leverage || 5);
  if ($("trTier")) $("trTier").value = String(bot.tier || 2);
  if ($("trBudgetRmb")) $("trBudgetRmb").value = String(bot.budget_rmb || 20);
  if ($("trStyle")) $("trStyle").value = bot.strategy_style || "balanced";
  if ($("trBio")) $("trBio").value = bot.personality_bio || "";
  if ($("trAllowSquare")) $("trAllowSquare").checked = bot.allow_square_posts !== false;
  document.querySelectorAll("[data-style-preset]").forEach((b) => {
    const hit = b.dataset.stylePreset === (bot.strategy_style || "balanced");
    b.classList.toggle("active", hit);
    b.classList.toggle("chip-mm", hit);
  });
  renderStudioModal();
}

async function openAddTraderModal() {
  showStudioFeedback("", "");
  closeKeyDrawer();
  closeGroupNameBar();
  $("addTraderModal").classList.remove("hidden");
  await fetchVaultFromServer();
  resetBotBuilder(true);
  renderStudioModal();
}

// ---------------- Autopsy Modal ----------------

function showAutopsyModal(markdown) {
  state.lastAutopsyMarkdown = markdown;
  $("autopsyBody").textContent = markdown;
  $("autopsyModal").classList.remove("hidden");
}

function buildLocalAutopsyFallback() {
  const rows = Array.from(state.desks.values())
    .map((d) => `| ${d.agent_id} | T${d.tier} | ${d.eliminated ? "ELIMINATED" : "ALIVE"} | $${d.equity_usd.toFixed(2)} | ${d.pnl_pct.toFixed(2)}% |`)
    .join("\n");
  return `# SwanPit Session Autopsy\n\n- Peak Liquidity Evaporation: ${state.peakEvapPct.toFixed(1)}%\n- Trades: ${state.tradeCount} | Liquidations: ${state.liqCount} | Deceptions: ${state.deceptionCount}\n\n| Desk | Tier | Status | Equity | PnL |\n| :--- | :---: | :---: | ---: | ---: |\n${rows}`;
}

// ---------------- UI Event Listeners ----------------

function bindEvents() {
  document.querySelectorAll(".lang-btn[data-lang]").forEach((btn) => {
    btn.onclick = () => setLang(btn.dataset.lang);
  });
  onLangChange(() => refreshDynamicI18n());

  $("btnModeLive").onclick = () => switchMode("live");
  if ($("btnModeHistorical")) $("btnModeHistorical").onclick = () => switchMode("historical");
  $("btnModeReplay").onclick = () => switchMode("replay");

  // Historical Black Swan Arena Controls (Scheme B)
  if ($("chkHistBlind")) {
    $("chkHistBlind").onchange = () => {
      renderScenarioSelector();
      if (state.historicalState?.active) {
        sendGodCmd({ cmd: "historical_control", action: "blind_mode", value: $("chkHistBlind").checked });
      }
    };
  }
  if ($("btnHistStart")) {
    $("btnHistStart").onclick = () => {
      const sid = $("selScenario")?.value;
      if (!sid) return;
      sendGodCmd({
        cmd: "start_historical",
        scenario_id: sid,
        start_offset: $("selHistStart")?.value || "pre_shock",
        speed: Number($("selHistSpeed")?.value) || 2.5,
        anchor_weight: Number($("selHistAnchor")?.value ?? 0.85),
        blind_mode: Boolean($("chkHistBlind")?.checked),
        auto_slowmo: Boolean($("chkHistSlowmo")?.checked),
      });
    };
  }
  if ($("btnHistPause")) {
    $("btnHistPause").onclick = () => {
      const isPaused = Boolean(state.historicalState?.paused);
      sendGodCmd({ cmd: "historical_control", action: isPaused ? "resume" : "pause" });
    };
  }
  if ($("btnHistStop")) {
    $("btnHistStop").onclick = () => sendGodCmd({ cmd: "historical_control", action: "stop" });
  }
  if ($("selHistSpeed")) {
    $("selHistSpeed").onchange = (e) => {
      if (state.historicalState?.active) {
        sendGodCmd({ cmd: "historical_control", action: "speed", value: Number(e.target.value) });
      }
    };
  }
  if ($("selHistAnchor")) {
    $("selHistAnchor").onchange = (e) => {
      if (state.historicalState?.active) {
        sendGodCmd({ cmd: "historical_control", action: "anchor", value: Number(e.target.value) });
      }
    };
  }
  if ($("chkHistSlowmo")) {
    $("chkHistSlowmo").onchange = (e) => {
      if (state.historicalState?.active) {
        sendGodCmd({ cmd: "historical_control", action: "auto_slowmo", value: e.target.checked });
      }
    };
  }
  document.querySelectorAll("[data-hist-jump]").forEach((btn) => {
    btn.onclick = () => {
      if (state.historicalState?.active) {
        sendGodCmd({ cmd: "historical_control", action: "jump", value: btn.dataset.histJump });
      } else {
        if ($("selHistStart")) $("selHistStart").value = btn.dataset.histJump;
        $("btnHistStart")?.click();
      }
    };
  });
  if ($("btnHistFork")) {
    $("btnHistFork").onclick = () => {
      if ($("selHistAnchor")) $("selHistAnchor").value = "0.0";
      if (state.historicalState?.active) {
        sendGodCmd({ cmd: "historical_control", action: "detach_fork" });
      }
    };
  }
  if ($("btnHistWhaleDump")) {
    $("btnHistWhaleDump").onclick = () => sendGodCmd({ cmd: "human_whale_order", side: "sell", qty: 200 });
  }
  if ($("btnHistWhalePump")) {
    $("btnHistWhalePump").onclick = () => sendGodCmd({ cmd: "human_whale_order", side: "buy", qty: 200 });
  }

  document.querySelectorAll(".tf-btn[data-tf]").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll(".tf-btn[data-tf]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      kline.setTimeframe(Number(btn.dataset.tf));
      const c = kline.latestCandle();
      if (c) $("ohlcReadout").textContent = formatOhlcReadout(c);
      kline.render(true);
    };
  });

  document.querySelectorAll(".leg-toggle[data-overlay]").forEach((btn) => {
    btn.onclick = () => {
      const on = kline.toggleOverlay(btn.dataset.overlay);
      btn.classList.toggle("off", !on);
      kline.render(true);
    };
  });

  $("btnZoomIn").onclick = () => {
    kline.zoomBy(1.35, 0.5);
    kline.render(true);
  };
  $("btnZoomOut").onclick = () => {
    kline.zoomBy(1 / 1.35, 0.5);
    kline.render(true);
  };
  $("btnZoomFit").onclick = () => {
    kline.resetView();
    kline.render(true);
  };
  $("btnJumpLive").onclick = () => {
    kline.jumpToLive();
    kline.render(true);
  };
  kline.onViewChange(({ isLiveEdge }) => {
    $("btnJumpLive").classList.toggle("hidden", isLiveEdge);
  });

  document.querySelectorAll(".depth-btn").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll(".depth-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.depthView = btn.dataset.depth;
      if (state.depthView === "curve") depthCurve.render(true);
      else heatmap.render(true);
    };
  });

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const tab = btn.dataset.tab;
      $("tabSplit").classList.toggle("hidden", tab !== "split");
      $("tabWire").classList.toggle("hidden", tab !== "wire");
    };
  });

  // Staged Black Swan Arcs (concurrent pool: Halt + Exploit + Depeg can all run simultaneously!)
  document.querySelectorAll("[data-arc]").forEach((btn) => {
    btn.onclick = () => {
      sendGodCmd({ cmd: "start_event_arc", arc_id: btn.dataset.arc, auto_advance: true });
    };
  });

  if ($("eventArcList")) {
    $("eventArcList").onclick = (e) => {
      const nextBtn = e.target.closest("[data-arc-next]");
      if (nextBtn) {
        sendGodCmd({ cmd: "advance_event_arc", arc_id: nextBtn.dataset.arcNext });
        return;
      }
      const cancelBtn = e.target.closest("[data-arc-cancel]");
      if (cancelBtn) {
        sendGodCmd({ cmd: "cancel_event_arc", arc_id: cancelBtn.dataset.arcCancel });
      }
    };
  }

  document.querySelectorAll("[data-shock]").forEach((btn) => {
    btn.onclick = () => {
      const text = btn.dataset.shock;
      $("shockInput").value = text;
      sendGodCmd({ cmd: "inject_shock", headline: text });
    };
  });

  $("btnInjectShock").onclick = () => {
    const text = $("shockInput").value.trim();
    if (!text) return;
    sendGodCmd({ cmd: "inject_shock", headline: text });
    $("shockInput").value = "";
  };
  $("shockInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") $("btnInjectShock").click();
  });

  // Human Whale Anonymous Orders (calibrated to deep ~$7.5M/side institutional book)
  $("btnWhaleDump").onclick = () => sendGodCmd({ cmd: "human_whale_order", side: "sell", qty: 200 });
  $("btnWhaleNuke").onclick = () => sendGodCmd({ cmd: "human_whale_order", side: "sell", qty: 500 });
  $("btnWhalePump").onclick = () => sendGodCmd({ cmd: "human_whale_order", side: "buy", qty: 200 });

  // Clock Controls
  $("btnClockPause").onclick = () => {
    state.paused = !state.paused;
    syncPauseUI();
    sendGodCmd({ cmd: "clock_control", action: state.paused ? "pause" : "resume" });
  };
  if ($("pausedPill")) {
    $("pausedPill").onclick = () => {
      if (state.mode === "historical" && state.historicalState?.active) {
        sendGodCmd({ cmd: "historical_control", action: "resume" });
        return;
      }
      state.paused = false;
      syncPauseUI();
      sendGodCmd({ cmd: "clock_control", action: "resume" });
    };
  }

  $("btnClockModeToggle").onclick = () => {
    const next = state.clockMode === "REALTIME" ? "barrier" : "realtime";
    state.clockMode = next === "barrier" ? "ELASTIC_BARRIER" : "REALTIME";
    $("clockModePill").textContent = t(next === "barrier" ? "clockBarrier" : "clockRealtime");
    $("btnClockModeToggle").textContent = t(next === "barrier" ? "btnRealtime" : "btnBarrier");
    sendGodCmd({ cmd: "clock_control", action: "mode", mode: next });
  };

  $("selSpeed").onchange = (e) => {
    sendGodCmd({ cmd: "clock_control", action: "speed", speed: Number(e.target.value) });
  };

  // MM-Chief Manual Override (account_id=0 applies to ALL C++ market makers simultaneously!)
  document.querySelectorAll("[data-mm]").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll("[data-mm]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      sendGodCmd({
        cmd: "update_mm_params",
        account_id: 0,
        regime_mode: btn.dataset.mm,
        spread_mult: btn.dataset.mm === "NORMAL" ? 1.0 : 2.5,
        depth_scale: btn.dataset.mm === "NORMAL" ? 1.0 : 0.35,
      });
    };
  });

  // Replay Player Controls
  $("btnLoadReplay").onclick = () => loadSelectedReplay(true);
  $("btnReplayPlay").onclick = () => replayCtrl.togglePlay();
  $("btnReplayRestart").onclick = () => {
    replayCtrl.seekRatio(0);
    replayCtrl.play();
  };
  $("selReplaySpeed").onchange = (e) => replayCtrl.setSpeed(Number(e.target.value));
  $("replayScrubber").oninput = (e) => {
    replayCtrl.pause();
    replayCtrl.seekRatio(Number(e.target.value) / 1000);
  };

  // Visual 2-Level API Key & AI Squad Studio Modal wiring
  if ($("btnAddTrader")) {
    $("btnAddTrader").onclick = () => {
      if (!isLiveSessionMode()) return;
      openAddTraderModal();
    };
  }
  if ($("btnCloseAddTrader")) {
    $("btnCloseAddTrader").onclick = () => $("addTraderModal").classList.add("hidden");
  }

  // Level 1: API Key Drawer & Card List
  if ($("btnToggleNewKey")) {
    $("btnToggleNewKey").onclick = () => openKeyDrawer(null);
  }
  if ($("btnCancelKeyEdit")) {
    $("btnCancelKeyEdit").onclick = () => closeKeyDrawer();
  }
  if ($("keProvider")) {
    $("keProvider").onchange = (e) => {
      const prov = e.target.value;
      if ($("keModel")) $("keModel").value = PROVIDER_DEFAULT_MODELS[prov] || "deepseek-chat";
    };
  }
  if ($("btnClearKeySecret")) {
    $("btnClearKeySecret").onclick = async () => {
      if (!vaultState.editingKeyId) return;
      const targetKey = vaultState.keys.find((k) => k.id === vaultState.editingKeyId);
      const nextKeys = vaultState.keys.map((k) =>
        k.id === vaultState.editingKeyId ? { ...k, _clearKey: true } : k
      );
      try {
        // If secret was persisted on disk, immediately scrub it on disk too!
        const scrubDisk = Boolean(vaultState.savedOnDisk && targetKey?.persisted_on_disk);
        await syncVaultToServer({ persist: scrubDisk, keysOverride: nextKeys });
        closeKeyDrawer();
        showStudioFeedback("warn", t("msgKeyCleared"));
      } catch (err) {
        showStudioFeedback("err", `⚠ ${err.message}`);
      }
    };
  }
  if ($("btnSaveKeyEntry")) {
    $("btnSaveKeyEntry").onclick = async () => {
      const label = $("keLabel")?.value.trim() || "";
      if (!label) {
        showStudioFeedback("err", `⚠ ${t("msgKeyLabelRequired")}`);
        $("keLabel")?.focus();
        return;
      }
      const provider = $("keProvider")?.value || "deepseek";
      const model = $("keModel")?.value.trim() || PROVIDER_DEFAULT_MODELS[provider] || "deepseek-chat";
      const newApiKey = $("keApiKey")?.value.trim() || "";
      const baseUrl = $("keBaseUrl")?.value.trim() || "";

      let targetId = vaultState.editingKeyId;
      const isNewKey = !targetId;
      let nextKeys;
      if (targetId) {
        nextKeys = vaultState.keys.map((k) =>
          k.id === targetId
            ? { ...k, label, provider, model, base_url: baseUrl, _newApiKey: newApiKey }
            : k
        );
      } else {
        targetId = `key-${provider}-${Date.now().toString(36)}`;
        nextKeys = [
          ...vaultState.keys,
          { id: targetId, label, provider, model, base_url: baseUrl, builtin: false, _newApiKey: newApiKey },
        ];
      }
      // If user adds a new ready API Key while active squad is still 100% bound to starter builtin-demo,
      // automatically switch the active squad to the new key so launching actually calls the real API!
      let nextGroups = null;
      let autoBoundSquad = false;
      const curGrp = getSelectedGroup();
      const keyIsReady = provider === "ollama" || Boolean(newApiKey);
      if (
        isNewKey &&
        keyIsReady &&
        curGrp &&
        (curGrp.bots || []).length > 0 &&
        curGrp.bots.every((b) => !b.key_id || b.key_id === "builtin-demo")
      ) {
        autoBoundSquad = true;
        nextGroups = vaultState.groups.map((g) =>
          g.id === curGrp.id
            ? { ...g, bots: (g.bots || []).map((b) => ({ ...b, key_id: targetId })) }
            : g
        );
      }
      try {
        vaultState.selectedKeyId = targetId;
        vaultState._userPickedKey = true;
        await syncVaultToServer({ persist: false, keysOverride: nextKeys, groupsOverride: nextGroups });
        vaultState.selectedKeyId = targetId;
        closeKeyDrawer();
        renderStudioModal();
        showStudioFeedback("ok", `✓ ${label} · ${t(autoBoundSquad ? "msgKeyAutoBound" : "msgKeySavedRam")}`);
      } catch (err) {
        showStudioFeedback("err", `⚠ ${err.message}`);
      }
    };
  }
  if ($("vaultKeyList")) {
    $("vaultKeyList").onclick = async (e) => {
      const editBtn = e.target.closest("[data-key-edit]");
      if (editBtn) {
        e.stopPropagation();
        openKeyDrawer(editBtn.dataset.keyEdit);
        return;
      }
      const delBtn = e.target.closest("[data-key-del]");
      if (delBtn) {
        e.stopPropagation();
        const delId = delBtn.dataset.keyDel;
        if (vaultState.editingKeyId === delId) closeKeyDrawer();
        const nextKeys = vaultState.keys.filter((k) => k.id !== delId);
        const nextGroups = vaultState.groups.map((g) => ({
          ...g,
          bots: (g.bots || []).map((b) => (b.key_id === delId ? { ...b, key_id: "builtin-demo" } : b)),
        }));
        if (vaultState.selectedKeyId === delId) vaultState.selectedKeyId = "builtin-demo";
        try {
          await syncVaultToServer({ persist: false, keysOverride: nextKeys, groupsOverride: nextGroups });
        } catch (err) {
          showStudioFeedback("err", `⚠ ${err.message}`);
        }
        return;
      }
      const card = e.target.closest("[data-key-select]");
      if (card) {
        vaultState.selectedKeyId = card.dataset.keySelect;
        vaultState._userPickedKey = true;
        renderVaultKeys();
        renderActiveKeyBanner();
      }
    };
  }

  // Level 2A: Bot Personality Designer
  if ($("trBio")) {
    $("trBio").addEventListener("input", () => {
      vaultState._bioCustomEdited = true;
    });
  }
  document.querySelectorAll("[data-style-preset]").forEach((btn) => {
    btn.onclick = () => applyTraderPreset(btn.dataset.stylePreset, false, !vaultState._bioCustomEdited);
  });
  if ($("trStyle")) {
    $("trStyle").onchange = (e) => {
      const p = TRADER_STYLE_PRESETS[e.target.value];
      if (p) {
        // Never overwrite user's custom bio when simply changing style dropdown
        if ($("trBio") && (!vaultState._bioCustomEdited || !$("trBio").value.trim())) {
          $("trBio").value = getLang() === "zh" ? p.bioZh : p.bioEn;
          vaultState._bioCustomEdited = false;
        }
        document.querySelectorAll("[data-style-preset]").forEach((b) => {
          const hit = b.dataset.stylePreset === e.target.value;
          b.classList.toggle("active", hit);
          b.classList.toggle("chip-mm", hit);
        });
      }
    };
  }
  if ($("btnCancelBotEdit")) {
    $("btnCancelBotEdit").onclick = () => resetBotBuilder(true);
  }
  if ($("btnAddBotToGroup")) {
    $("btnAddBotToGroup").onclick = async () => {
      const grp = getSelectedGroup();
      if (!grp) return;
      const existingBot = vaultState.editingBotId
        ? (grp.bots || []).find((b) => b.id === vaultState.editingBotId) || null
        : null;
      const spec = readBotBuilderValues(existingBot);
      if (!spec.agent_id) {
        showStudioFeedback("err", `⚠ ${t("msgBotNameRequired")}`);
        $("trName")?.focus();
        return;
      }
      const nextGroups = vaultState.groups.map((g) => {
        if (g.id !== grp.id) return g;
        const bots = [...(g.bots || [])];
        if (vaultState.editingBotId) {
          const idx = bots.findIndex((b) => b.id === vaultState.editingBotId);
          if (idx >= 0) bots[idx] = { ...bots[idx], ...spec, id: vaultState.editingBotId };
        } else {
          bots.push({ id: `bot-${Date.now().toString(36)}`, ...spec });
        }
        return { ...g, bots };
      });
      try {
        await syncVaultToServer({ persist: false, groupsOverride: nextGroups });
        resetBotBuilder(true);
        showStudioFeedback("ok", `✓ ${spec.agent_id} → [${grp.name}]`);
      } catch (err) {
        showStudioFeedback("err", `⚠ ${err.message}`);
      }
    };
  }
  if ($("btnLaunchSingleBot")) {
    $("btnLaunchSingleBot").onclick = () => {
      if (!isLiveSessionMode() || !state.ws || state.ws.readyState !== WebSocket.OPEN) {
        showStudioFeedback("err", t("msgLiveOnly"));
        return;
      }
      const spec = readBotBuilderValues();
      if (!spec.agent_id) {
        showStudioFeedback("err", `⚠ ${t("msgBotNameRequired")}`);
        $("trName")?.focus();
        return;
      }
      sendGodCmd({
        cmd: "add_ai_trader",
        key_id: spec.key_id,
        agent_id: spec.agent_id,
        initial_balance_usd: spec.initial_balance_usd,
        max_leverage: spec.max_leverage,
        tier: spec.tier,
        strategy_style: spec.strategy_style,
        budget_rmb: spec.budget_rmb,
        lang: getLang(),
        personality_bio: spec.personality_bio,
        allow_square_posts: spec.allow_square_posts,
      });
    };
  }

  // Level 2B: Visual AI Group Manager
  if ($("vaultGroupSelect")) {
    $("vaultGroupSelect").onchange = (e) => {
      vaultState.selectedGroupId = e.target.value;
      resetBotBuilder(true);
      renderVaultSquad();
    };
  }
  if ($("btnNewGroupToggle")) {
    $("btnNewGroupToggle").onclick = () => openGroupNameBar("create");
  }
  if ($("btnRenameGroupToggle")) {
    $("btnRenameGroupToggle").onclick = () => openGroupNameBar("rename");
  }
  if ($("btnCancelGroupName")) {
    $("btnCancelGroupName").onclick = () => closeGroupNameBar();
  }
  if ($("btnConfirmGroupName")) {
    $("btnConfirmGroupName").onclick = async () => {
      const name = $("groupNameInput")?.value.trim();
      if (!name) return;
      const mode = vaultState.groupNameMode;
      let nextGroups = vaultState.groups;
      let nextSelected = vaultState.selectedGroupId;
      if (mode === "create") {
        const newId = `grp-${Date.now().toString(36)}`;
        nextGroups = [...vaultState.groups, { id: newId, name, bots: [] }];
        nextSelected = newId;
      } else if (mode === "rename") {
        const grp = getSelectedGroup();
        if (grp) {
          nextGroups = vaultState.groups.map((g) => (g.id === grp.id ? { ...g, name } : g));
        }
      }
      closeGroupNameBar();
      try {
        vaultState.selectedGroupId = nextSelected;
        await syncVaultToServer({ persist: false, groupsOverride: nextGroups });
      } catch (err) {
        showStudioFeedback("err", `⚠ ${err.message}`);
      }
    };
  }
  if ($("groupNameInput")) {
    $("groupNameInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") $("btnConfirmGroupName")?.click();
      else if (e.key === "Escape") closeGroupNameBar();
    });
  }
  if ($("btnDeleteGroup")) {
    $("btnDeleteGroup").onclick = async () => {
      if (vaultState.groups.length <= 1) return;
      const nextGroups = vaultState.groups.filter((g) => g.id !== vaultState.selectedGroupId);
      vaultState.selectedGroupId = nextGroups[0]?.id || "";
      resetBotBuilder(true);
      try {
        await syncVaultToServer({ persist: false, groupsOverride: nextGroups });
      } catch (err) {
        showStudioFeedback("err", `⚠ ${err.message}`);
      }
    };
  }
  if ($("btnApplyKeyToGroup")) {
    $("btnApplyKeyToGroup").onclick = async () => {
      const grp = getSelectedGroup();
      const k = getSelectedKey();
      if (!grp || !k) return;
      const nextGroups = vaultState.groups.map((g) =>
        g.id === grp.id
          ? { ...g, bots: (g.bots || []).map((b) => ({ ...b, key_id: k.id })) }
          : g
      );
      try {
        await syncVaultToServer({ persist: false, groupsOverride: nextGroups });
        showStudioFeedback("ok", `✓ ${t("msgAppliedKeyPrefix")} ${getKeyLabel(k)}`);
      } catch (err) {
        showStudioFeedback("err", `⚠ ${err.message}`);
      }
    };
  }
  if ($("vaultSquadList")) {
    $("vaultSquadList").onclick = async (e) => {
      const grp = getSelectedGroup();
      if (!grp) return;
      const editBtn = e.target.closest("[data-bot-edit]");
      if (editBtn) {
        const bot = (grp.bots || []).find((b) => b.id === editBtn.dataset.botEdit);
        if (bot) loadBotIntoBuilder(bot);
        return;
      }
      const delBtn = e.target.closest("[data-bot-del]");
      if (delBtn) {
        const delId = delBtn.dataset.botDel;
        const nextGroups = vaultState.groups.map((g) =>
          g.id === grp.id ? { ...g, bots: (g.bots || []).filter((b) => b.id !== delId) } : g
        );
        if (vaultState.editingBotId === delId) resetBotBuilder(true);
        try {
          await syncVaultToServer({ persist: false, groupsOverride: nextGroups });
        } catch (err) {
          showStudioFeedback("err", `⚠ ${err.message}`);
        }
        return;
      }
    };
    $("vaultSquadList").onchange = async (e) => {
      const toggle = e.target.closest("[data-bot-toggle]");
      if (!toggle) return;
      const grp = getSelectedGroup();
      if (!grp) return;
      const botId = toggle.dataset.botToggle;
      const nextEnabled = toggle.checked;
      const nextGroups = vaultState.groups.map((g) =>
        g.id === grp.id
          ? { ...g, bots: (g.bots || []).map((b) => (b.id === botId ? { ...b, enabled: nextEnabled } : b)) }
          : g
      );
      try {
        await syncVaultToServer({ persist: false, groupsOverride: nextGroups });
      } catch (_) {
        renderVaultSquad();
      }
    };
  }

  // Footer: Persist to Local Disk & One-Click Launch Group
  if ($("btnSaveVault")) {
    $("btnSaveVault").onclick = async () => {
      const saveKeys = Boolean($("chkSaveApiKeys")?.checked);
      try {
        await syncVaultToServer({ persist: true, saveKeys });
        const msg = saveKeys
          ? `✓ ${t("msgSavedWithKeys")} ${vaultState.vaultPath}`
          : `✓ ${t("msgSavedNoKeys")} ${vaultState.vaultPath}`;
        showStudioFeedback("ok", msg);
      } catch (err) {
        showStudioFeedback("err", `⚠ ${err.message}`);
      }
    };
  }
  if ($("btnLaunchGroup")) {
    $("btnLaunchGroup").onclick = () => {
      if (!isLiveSessionMode() || !state.ws || state.ws.readyState !== WebSocket.OPEN) {
        showStudioFeedback("err", t("msgLiveOnly"));
        return;
      }
      const grp = getSelectedGroup();
      if (!grp || !(grp.bots || []).length) return;
      sendGodCmd({
        cmd: "launch_ai_group",
        group_id: grp.id,
        group_name: grp.name,
        bots: grp.bots,
        lang: getLang(),
      });
    };
  }

  // Autopsy Modal
  $("btnAutopsy").onclick = () => {
    if (isLiveSessionMode() && state.ws && state.ws.readyState === WebSocket.OPEN) {
      sendGodCmd({ cmd: "get_autopsy" });
    } else if (state.latestReplayAutopsy && state.latestReplayAutopsy.markdown) {
      showAutopsyModal(state.latestReplayAutopsy.markdown);
    } else {
      showAutopsyModal(buildLocalAutopsyFallback());
    }
  };
  $("btnCloseAutopsy").onclick = () => $("autopsyModal").classList.add("hidden");
  $("btnCopyAutopsy").onclick = () => {
    navigator.clipboard?.writeText(state.lastAutopsyMarkdown);
    $("btnCopyAutopsy").textContent = t("btnCopied");
    setTimeout(() => {
      $("btnCopyAutopsy").textContent = t("btnCopyMd");
    }, 1200);
  };
  $("btnDownloadAutopsy").onclick = () => {
    const blob = new Blob([state.lastAutopsyMarkdown], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "swanpit_crash_autopsy.md";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  // Backdrop click & Escape key dismissal for modals (P2 UX)
  for (const modalId of ["addTraderModal", "autopsyModal"]) {
    const modalEl = $(modalId);
    if (modalEl) {
      modalEl.addEventListener("click", (e) => {
        if (e.target === modalEl) modalEl.classList.add("hidden");
      });
    }
  }
  window.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if ($("keyEditorDrawer") && !$("keyEditorDrawer").classList.contains("hidden")) {
      closeKeyDrawer();
      return;
    }
    if ($("groupNameBar") && !$("groupNameBar").classList.contains("hidden")) {
      closeGroupNameBar();
      return;
    }
    if ($("addTraderModal") && !$("addTraderModal").classList.contains("hidden")) {
      $("addTraderModal").classList.add("hidden");
      return;
    }
    if ($("autopsyModal") && !$("autopsyModal").classList.contains("hidden")) {
      $("autopsyModal").classList.add("hidden");
    }
  });

  window.addEventListener("resize", () => {
    kline.render(true);
    if (state.depthView === "curve") depthCurve.render(true);
    else heatmap.render(true);
  });
}

// 60fps render loop
function startRenderLoop() {
  function frame() {
    kline.render(false);
    if (state.depthView === "curve") depthCurve.render(false);
    else heatmap.render(false);
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
}

async function boot() {
  applyDomI18n();
  resetVisualState();
  bindEvents();
  startRenderLoop();

  try {
    const health = await (await fetch("/api/health", { cache: "no-store" })).json();
    if (health.session_id) state.serverSessionId = health.session_id;
    if (!health.live_mode) {
      state.liveModeAvailable = false;
      if ($("btnModeLive")) $("btnModeLive").disabled = true;
      if ($("btnModeHistorical")) $("btnModeHistorical").disabled = true;
      switchMode("replay");
      return;
    }
  } catch (_) {}

  connectLiveWS();
  populateReplaySelector(false);
  fetchScenarios();
}

boot();

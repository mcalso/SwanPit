import {
  CumulativeDepthChart,
  DepthHeatmapChart,
  EquityCurveChart,
  EquityRaceChart,
  KlineChart,
  fmtAdaptivePrice,
  getRaceColor,
} from "./charts.js";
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

const INITIAL_SYSTEM_POOLS = [
  { agent_id: "MM-2 Passive", account_id: 11, pool_kind: "mm", initial: 20_000_000, max_leverage: 5 },
  { agent_id: "Retail-Hawkes", account_id: 20, pool_kind: "flow", initial: 100_000_000, max_leverage: 5 },
  { agent_id: "Arb-MeanRev", account_id: 21, pool_kind: "flow", initial: 50_000_000, max_leverage: 5 },
  { agent_id: "Momentum-Chaser", account_id: 22, pool_kind: "flow", initial: 30_000_000, max_leverage: 5 },
  { agent_id: "Human-Whale", account_id: 99, pool_kind: "human", initial: 25_000_000, max_leverage: 4 },
];

const DIRECTOR_SCRIPTS = {
  arcs: [
    { id: "fake_hack_whipsaw", zh: "🎭 假黑客乌龙→官方辟谣 (3阶段反转)", en: "🎭 Fake Hack Rumor → Debunked (3-Stage)" },
    { id: "custodian_halt", zh: "🔴 托管商暂停提币→审计→恢复 (3阶段)", en: "🔴 Custodian Withdrawal Halt (3-Stage)" },
    { id: "stablecoin_depeg", zh: "🔴 稳定币脱锚 $0.91→托底→锚定 (3阶段)", en: "🔴 Stablecoin Depeg $0.91 (3-Stage)" },
    { id: "bridge_exploit", zh: "🔴 跨链桥被盗 $4.2亿→追回 (3阶段)", en: "🔴 Bridge Exploit $420M (3-Stage)" },
    { id: "sec_lawsuit", zh: "⚖️ SEC 突袭起诉→驳回冻结→和解 (3阶段)", en: "⚖️ SEC Lawsuit → Freeze Denied (3-Stage)" },
  ],
  shocks: [
    { id: "etf_approved", zh: "🟢 ETF 正式获批·机构狂买", en: "🟢 Spot ETF Approved · Inflow Surge" },
    { id: "fed_cut", zh: "🟢 美联储意外紧急降息 50bps", en: "🟢 Surprise 50bps Emergency Rate Cut" },
    { id: "sovereign_bid", zh: "🟢 主权基金百亿扫货配置", en: "🟢 Sovereign Wealth Fund Accumulation" },
    { id: "short_squeeze", zh: "🟢 负费率飙升·空头暴力逼空", en: "🟢 Perpetual Funding Short Squeeze" },
    { id: "cpi_hawkish", zh: "🔴 CPI 爆表·鹰派加息恐慌", en: "🔴 Hot CPI Shock · Hawkish Selloff" },
    { id: "whale_dump_alert", zh: "🔴 巨鲸 30,000 枚转入交易所", en: "🔴 Whale 30k Units Sent to Exchange" },
    { id: "mm_insolvency_rumor", zh: "🔴 顶级做市基金传闻流动性危机", en: "🔴 Top MM Liquidity Crunch Rumor" },
    { id: "options_gamma_pin", zh: "🟡 $4.5亿期权交割·多空激辩", en: "🟡 $450M Options Gamma Pin (Split)" },
  ],
};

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

const sharedRaceHiddenAccounts = new Set();
const kline = new KlineChart($("klineCanvas"));
const depthCurve = new CumulativeDepthChart($("depthCanvas"));
const heatmap = new DepthHeatmapChart($("depthCanvas"));
const equityRace = $("raceCanvas")
  ? new EquityRaceChart($("raceCanvas"), {
      compact: true,
      hiddenAccounts: sharedRaceHiddenAccounts,
      onSelectAccount: (acctId) => openDeskDetailModal(acctId),
    })
  : null;
const raceModalChart = $("raceModalCanvas")
  ? new EquityRaceChart($("raceModalCanvas"), {
      compact: false,
      hiddenAccounts: sharedRaceHiddenAccounts,
      onSelectAccount: (acctId) => {
        closeRaceModal();
        openDeskDetailModal(acctId);
      },
    })
  : null;
const deskEquityChart = $("deskEquityCanvas") ? new EquityCurveChart($("deskEquityCanvas")) : null;

const state = {
  mode: "live", // live | historical | replay
  liveModeAvailable: true,
  depthView: "curve", // curve | heatmap | race
  raceIncludeWhale: false,
  _raceSyncTimerId: null,
  _raceLegendHover: false,
  _raceLegendPointerDown: false,
  ws: null,
  reconnectTimerId: null,
  connState: "connecting", // connecting | live | reconnecting | replay
  serverSessionId: null,
  paused: false,
  clockMode: "REALTIME",
  replayPlaying: false,
  lastSpreadBps: 0,
  activeArcs: [],
  arcAutoAdvance: true,
  ambientIntervalS: 30,
  whaleExecMode: "market", // market | twap
  whaleProgram: { active: false },
  scenarios: [],
  historicalState: null,
  historicalPendingStart: false,
  historicalFacts: [],
  pendingExitReplayResume: false,
  replayPauseEpoch: 0,
  simBaseNs: null,
  lastSimTsNs: 0,
  tradeCount: 0,
  liqCount: 0,
  deceptionCount: 0,
  thoughtCount: 0,
  peakEvapPct: 0,
  crowdSentiment: 0,
  lbView: "ai", // ai | pools
  _lbHover: false,
  _lbPointerDown: false,
  _lbRenderTimerId: null,
  _lbRenderedView: null,
  desks: new Map(),
  systemPools: new Map(),
  squarePosts: [],
  thoughtItems: [],
  squareFilter: "ALL",
  thoughtFilter: "ALL",
  inspectedDeskAccountId: null,
  inspectedDeskDetail: null,
  inspectedDeskTab: "thoughts",
  _deskRefreshTimerId: null,
  lastLlmCost: null,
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
  if (!llmCost) return;
  state.lastLlmCost = llmCost;
  if (!$("kpiCost")) return;
  const actual = Number(llmCost.actual_cost_usd || 0);
  const proj = Number(llmCost.projected_deepseek_usd || 0);
  if (actual > 0) {
    const rmb = Number(llmCost.actual_cost_rmb || actual * 7.2);
    $("kpiCost").textContent = getLang() === "zh" ? `¥${rmb.toFixed(3)}` : `$${actual.toFixed(4)}`;
  } else {
    $("kpiCost").textContent = `$${proj.toFixed(4)}`;
  }
}

function fmtCompactUsd(val) {
  const n = Number(val) || 0;
  const abs = Math.abs(n);
  const sign = n < 0 ? "-" : "";
  if (abs >= 1_000_000_000) return `${sign}$${(abs / 1_000_000_000).toFixed(2)}B`;
  if (abs >= 1_000_000) return `${sign}$${(abs / 1_000_000).toFixed(2)}M`;
  if (abs >= 1_000) return `${sign}$${(abs / 1_000).toFixed(1)}k`;
  if (abs > 0) return `${sign}$${abs.toFixed(0)}`;
  return "$0";
}

function makeFreshDeskMetrics(initial) {
  return {
    equity_usd: initial,
    wallet_usd: initial,
    unrealized_pnl_usd: 0,
    realized_pnl_usd: 0,
    pnl_pct: 0,
    position_qty: 0,
    avg_entry_price: 0,
    liq_price: 0,
    realized_fee_usd: 0,
    eliminated: false,
    eliminated_ts_ns: 0,
    guardrails: 0,
    wakeups: 0,
    orders_submitted: 0,
    volume_usd: 0,
    volume_contracts: 0,
    fills: 0,
    closed_trades: 0,
    winning_trades: 0,
    losing_trades: 0,
    win_rate_pct: null,
    peak_equity_usd: initial,
    max_drawdown_pct: 0,
    equity_curve: [],
    recent_fills: [],
    _localPos: 0,
    _localAvgEntry: 0,
    _grossProfit: 0,
    _grossLoss: 0,
  };
}

function formatOhlcReadout(c) {
  if (!c) return "—";
  const span = Math.max(0.001, (c.high || 0) - (c.low || 0));
  return `O ${fmtAdaptivePrice(c.open, span)} H ${fmtAdaptivePrice(c.high, span)} L ${fmtAdaptivePrice(c.low, span)} C ${fmtAdaptivePrice(c.close, span)}`;
}

function isLiveSessionMode() {
  return state.mode === "live" || state.mode === "historical";
}

function initSystemPoolMap() {
  state.systemPools.clear();
  for (const sp of INITIAL_SYSTEM_POOLS) {
    state.systemPools.set(sp.account_id, {
      ...sp,
      tier: 0,
      is_custom: false,
      is_system_pool: true,
      respawn_count: 0,
      strategy_style: sp.pool_kind,
      model_provider: sp.pool_kind === "human" ? "human" : "cpp20",
      model_name: sp.pool_kind === "human" ? "console" : "engine-bot",
      last_runtime_model: "",
      ...makeFreshDeskMetrics(sp.initial),
    });
  }
}

function getPoolDisplayName(pool) {
  if (!pool) return "";
  const key = `poolName${Number(pool.account_id)}`;
  const localized = t(key);
  return localized && localized !== key ? localized : pool.agent_id;
}

function getPoolKindTag(poolKind) {
  if (poolKind === "mm") return { cls: "pool-mm", label: t("poolTagMm") };
  if (poolKind === "human") return { cls: "pool-human", label: t("poolTagHuman") };
  return { cls: "pool-flow", label: t("poolTagFlow") };
}

function initDeskMap() {
  state.desks.clear();
  for (const d of INITIAL_DESKS) {
    state.desks.set(d.account_id, {
      ...d,
      is_custom: false,
      is_system_pool: false,
      strategy_style: "balanced",
      model_provider: "demo",
      model_name: "",
      last_runtime_model: "",
      ...makeFreshDeskMetrics(d.initial),
    });
  }
  initSystemPoolMap();
}

function resetVisualState({ keepCustomDesks = false } = {}) {
  if (keepCustomDesks) {
    for (const d of state.desks.values()) {
      Object.assign(d, makeFreshDeskMetrics(d.initial));
    }
    initSystemPoolMap();
  } else {
    initDeskMap();
  }
  kline.reset();
  depthCurve.reset();
  heatmap.reset();
  equityRace?.reset(!keepCustomDesks);
  raceModalChart?.reset(false);
  state.simBaseNs = null;
  state.lastSimTsNs = 0;
  state.tradeCount = 0;
  state.liqCount = 0;
  state.deceptionCount = 0;
  state.thoughtCount = 0;
  state.peakEvapPct = 0;
  state.crowdSentiment = 0;
  state.squarePosts = [];
  state.thoughtItems = [];
  state.historicalFacts = [];
  state.lastLlmCost = null;
  state.inspectedDeskDetail = null;
  state.whaleProgram = { active: false };
  renderWhaleProgramBar(state.whaleProgram);
  updateWhalePositionChip();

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
  syncFeedFilterOptions();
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
    $("btnWhalePump"),
    $("btnWhaleFlatten"),
    $("btnComboPumpDump"),
    $("btnComboDumpPump"),
    $("btnFireScript"),
    $("btnRandomEvent"),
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
  updateWhalePositionChip();
}

function populateDirectorScripts() {
  const sel = $("selDirectorScript");
  if (!sel) return;
  const prev = sel.value || "arc:fake_hack_whipsaw";
  const isZh = getLang() === "zh";
  const makeOpts = (prefix, list) =>
    list
      .map((item) => `<option value="${escHtml(`${prefix}:${item.id}`)}">${escHtml(isZh ? item.zh : item.en)}</option>`)
      .join("");
  sel.innerHTML =
    `<optgroup label="${escHtml(t("scriptGrpArcs"))}">${makeOpts("arc", DIRECTOR_SCRIPTS.arcs)}</optgroup>` +
    `<optgroup label="${escHtml(t("scriptGrpShocks"))}">${makeOpts("shock", DIRECTOR_SCRIPTS.shocks)}</optgroup>`;
  if (Array.from(sel.options).some((o) => o.value === prev)) {
    sel.value = prev;
  }
}

function syncDirectorControlsUI() {
  const rBtn = $("btnArcRhythm");
  if (rBtn) {
    rBtn.textContent = t(state.arcAutoAdvance ? "arcRhythmAuto" : "arcRhythmManual");
    rBtn.classList.toggle("chip-amber", state.arcAutoAdvance);
    rBtn.classList.toggle("active", state.arcAutoAdvance);
  }
  const freqSel = $("selAmbientFreq");
  if (freqSel) {
    const iv = Number(state.ambientIntervalS);
    const key = iv <= 0 ? "0" : iv >= 50 ? "60" : iv <= 18 ? "12" : "30";
    if (freqSel.value !== key) freqSel.value = key;
  }
}

function updateWhalePositionChip() {
  const el = $("whalePosChip");
  if (!el) return;
  const hw = state.systemPools.get(99);
  if (!hw) return;
  const pos = Number(hw.position_qty || 0);
  const eq = Number(hw.equity_usd ?? hw.initial);
  const pnlPct = Number(hw.pnl_pct || 0);
  el.classList.remove("up", "down");
  if (Math.abs(pos) < 0.05) {
    el.textContent = `${t("whalePosFlat")} · ${fmtCompactUsd(eq)}`;
  } else {
    el.classList.add(pnlPct >= 0 ? "up" : "down");
    el.textContent = `${pos >= 0 ? "+" : ""}${pos.toFixed(0)} (${pnlPct >= 0 ? "+" : ""}${pnlPct.toFixed(1)}%)`;
  }
  const flatBtn = $("btnWhaleFlatten");
  if (flatBtn && !state.paused) {
    flatBtn.disabled = Math.abs(pos) < 0.05;
  }
}

function renderWhaleProgramBar(prog) {
  const bar = $("whaleProgBar");
  const txt = $("whaleProgText");
  if (!bar || !txt) return;
  if (!prog || !prog.active) {
    bar.classList.add("hidden");
    txt.textContent = "";
    return;
  }
  const phaseKeyMap = {
    twap_buy: "progTwapBuy",
    twap_sell: "progTwapSell",
    lure_pump: "progLurePump",
    lure_dump: "progLureDump",
    trap_wait: "progTrapWait",
    harvest_dump: "progHarvestDump",
    harvest_pump: "progHarvestPump",
  };
  const lbl = t(phaseKeyMap[prog.phase] || "progTwapBuy");
  const stepStr = prog.total_steps ? ` ${Number(prog.step || 0)}/${Number(prog.total_steps)}` : "";
  const qtyStr = prog.target_qty ? ` (${Number(prog.executed_qty || 0).toFixed(0)}/${Number(prog.target_qty).toFixed(0)})` : "";
  txt.textContent = `⚡ ${lbl}${stepStr}${qtyStr}`;
  bar.classList.remove("hidden");
}

function readWhaleOrderQty() {
  const inp = $("whaleQtyInput");
  const v = Number(inp ? inp.value : 200);
  if (!Number.isFinite(v) || v <= 0) return 200;
  return Math.max(1, Math.min(50000, Math.round(v)));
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
      const paceSuffix = data.auto_advance ? `(${Number(data.next_in_s || 0).toFixed(0)}s)` : `[${t("arcManualTag")}]`;
      const statusText = resolved
        ? `[${arcTitle}] ${t("arcStage")} ${data.stage_idx}/${data.total_stages} · ${curLbl} ✓`
        : `[${arcTitle}] ${data.stage_idx}/${data.total_stages}: ${curLbl} → ${nextLbl} ${paceSuffix}`;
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
  syncFeedFilterOptions();
  renderLeaderboard();
  renderSquareFeed();
  renderThoughtFeed();
  if (state.inspectedDeskAccountId !== null) {
    renderDeskDetailModal(state.inspectedDeskDetail || buildLocalDeskDetail(state.inspectedDeskAccountId));
  }
  renderEventArcs(state.activeArcs);
  populateDirectorScripts();
  syncDirectorControlsUI();
  updateWhalePositionChip();
  renderWhaleProgramBar(state.whaleProgram);
  if (typeof renderScenarioSelector === "function") renderScenarioSelector();
  if (typeof renderHistoricalState === "function") renderHistoricalState(state.historicalState);
  if (typeof renderHistDossierModal === "function" && $("histDossierModal") && !$("histDossierModal").classList.contains("hidden")) {
    renderHistDossierModal();
  }
  if (typeof renderStudioModal === "function" && $("addTraderModal") && !$("addTraderModal").classList.contains("hidden")) {
    renderStudioModal();
  }
  kline.render(true);
  if (state.depthView === "curve") depthCurve.render(true);
  else if (state.depthView === "heatmap") heatmap.render(true);
  else if (equityRace) equityRace.render(true);
  if ($("raceModal") && !$("raceModal").classList.contains("hidden")) {
    syncEquityRaceCharts(true);
  }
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
    if (d.strategy_style) existing.strategy_style = String(d.strategy_style);
    if (typeof d.is_custom === "boolean") existing.is_custom = d.is_custom;
    return existing;
  }
  const initial = Number(d.initial || d.initial_balance_usd || 500_000);
  const entry = {
    agent_id: d.agent_id || `Acct-${d.account_id}`,
    account_id: d.account_id,
    tier: Number(d.tier || 2),
    initial,
    is_custom: Boolean(d.is_custom),
    strategy_style: String(d.strategy_style || "balanced"),
    model_provider: String(d.model_provider || "demo"),
    model_name: String(d.model_name || ""),
    last_runtime_model: "",
    ...makeFreshDeskMetrics(initial),
  };
  state.desks.set(d.account_id, entry);
  syncFeedFilterOptions();
  return entry;
}

function recordLocalDeskFill(desk, sideMult, isMaker, px, qty, simTsNs) {
  if (!desk || !(px > 0) || !(qty > 0)) return;
  const notional = px * qty;
  desk.fills = (desk.fills || 0) + 1;
  desk.volume_contracts = (desk.volume_contracts || 0) + qty;
  desk.volume_usd = (desk.volume_usd || 0) + notional;

  const prevPos = Number(desk._localPos || 0);
  const signedQty = sideMult * qty;
  let closing = false;
  let rpnl = 0;
  if (prevPos === 0 || (prevPos > 0 && signedQty > 0) || (prevPos < 0 && signedQty < 0)) {
    const newAbs = Math.abs(prevPos) + qty;
    desk._localAvgEntry = newAbs > 1e-12 ? (Math.abs(prevPos) * (desk._localAvgEntry || 0) + qty * px) / newAbs : 0;
    desk._localPos = prevPos + signedQty;
  } else {
    closing = true;
    const closeQty = Math.min(Math.abs(prevPos), qty);
    rpnl = prevPos > 0 ? (px - (desk._localAvgEntry || px)) * closeQty : ((desk._localAvgEntry || px) - px) * closeQty;
    desk.realized_pnl_usd = (desk.realized_pnl_usd || 0) + rpnl;
    desk.closed_trades = (desk.closed_trades || 0) + 1;
    if (rpnl > 1e-6) {
      desk.winning_trades = (desk.winning_trades || 0) + 1;
      desk._grossProfit = (desk._grossProfit || 0) + rpnl;
    } else if (rpnl < -1e-6) {
      desk.losing_trades = (desk.losing_trades || 0) + 1;
      desk._grossLoss = (desk._grossLoss || 0) + Math.abs(rpnl);
    }
    desk.win_rate_pct = desk.closed_trades > 0 ? (desk.winning_trades / desk.closed_trades) * 100 : null;
    const rem = prevPos + signedQty;
    if (Math.abs(rem) <= 1e-9) {
      desk._localPos = 0;
      desk._localAvgEntry = 0;
    } else if ((prevPos > 0 && rem < 0) || (prevPos < 0 && rem > 0)) {
      desk._localPos = rem;
      desk._localAvgEntry = px;
    } else {
      desk._localPos = rem;
    }
  }
  if (!Array.isArray(desk.recent_fills)) desk.recent_fills = [];
  desk.recent_fills.push({
    sim_ts_ns: simTsNs || state.lastSimTsNs,
    side: sideMult > 0 ? "buy" : "sell",
    role: isMaker ? "maker" : "taker",
    price: px,
    qty,
    notional_usd: notional,
    realized_pnl_usd: closing ? rpnl : null,
  });
  if (desk.recent_fills.length > 80) desk.recent_fills = desk.recent_fills.slice(-80);
}

function recordLocalEquitySample(desk, simTsNs) {
  if (!desk) return;
  const eq = Number(desk.equity_usd || 0);
  if (!(desk.peak_equity_usd > 0)) desk.peak_equity_usd = Math.max(desk.initial || 1, eq);
  if (eq > desk.peak_equity_usd) desk.peak_equity_usd = eq;
  if (desk.peak_equity_usd > 0) {
    const dd = Math.max(0, ((desk.peak_equity_usd - eq) / desk.peak_equity_usd) * 100);
    if (dd > (desk.max_drawdown_pct || 0)) desk.max_drawdown_pct = dd;
  }
  const ts = Number(simTsNs || state.lastSimTsNs || 0);
  if (!Array.isArray(desk.equity_curve)) desk.equity_curve = [];
  const curve = desk.equity_curve;
  if (
    !curve.length ||
    ts < curve[curve.length - 1][0] ||
    ts - curve[curve.length - 1][0] >= 1_000_000_000 ||
    Math.abs(eq - curve[curve.length - 1][1]) >= Math.max(1, Math.abs(curve[curve.length - 1][1]) * 0.005)
  ) {
    if (curve.length && ts < curve[curve.length - 1][0]) curve.length = 0;
    curve.push([ts, Math.round(eq * 100) / 100, Number(desk.position_qty || 0)]);
    if (curve.length > 400) {
      desk.equity_curve = curve.slice(0, 200).filter((_, i) => i % 2 === 0).concat(curve.slice(200));
    }
  }
}

function scheduleLeaderboardRender() {
  updateWhalePositionChip();
  if (state._lbRenderTimerId !== null) return;
  state._lbRenderTimerId = setTimeout(() => {
    state._lbRenderTimerId = null;
    renderLeaderboard();
  }, 120);
}

function renderLeaderboard(opts = {}) {
  const isPoolsView = state.lbView === "pools";
  const poolAlert = Array.from(state.systemPools.values()).some((p) => p.eliminated);
  document.querySelectorAll("#lbViewTabs [data-lb-view]").forEach((btn) => {
    const v = btn.dataset.lbView;
    btn.classList.toggle("active", v === state.lbView);
    if (v === "pools") {
      btn.classList.toggle("pool-alert", poolAlert);
      btn.title = t("lbTabPoolsTip");
    }
  });

  const tbody = $("leaderboardBody");
  if (!tbody) {
    updateWhalePositionChip();
    return;
  }

  // Clear only when switching between AI Squad and System Pools views (never destroy live <tr> on ticks!)
  if (state._lbRenderedView !== state.lbView) {
    tbody.textContent = "";
    state._lbRenderedView = state.lbView;
  }

  const existingByAcct = new Map();
  const existingOrder = [];
  for (const child of Array.from(tbody.children)) {
    const acct = Number(child.dataset?.inspectAcct);
    if (Number.isFinite(acct)) {
      existingByAcct.set(acct, child);
      existingOrder.push(acct);
    }
  }

  const sourceMap = isPoolsView ? state.systemPools : state.desks;
  const freezeOrder =
    !opts.forceReorder && (state._lbHover || state._lbPointerDown) && existingOrder.length > 0;

  let rows;
  if (freezeOrder) {
    const seen = new Set();
    rows = [];
    for (const acct of existingOrder) {
      const item = sourceMap.get(acct);
      if (item) {
        rows.push(item);
        seen.add(acct);
      }
    }
    for (const item of sourceMap.values()) {
      if (!seen.has(item.account_id)) rows.push(item);
    }
  } else if (isPoolsView) {
    rows = Array.from(sourceMap.values());
  } else {
    rows = Array.from(sourceMap.values()).sort((a, b) => {
      if (a.eliminated !== b.eliminated) return a.eliminated ? 1 : -1;
      const diff = (b.pnl_pct || 0) - (a.pnl_pct || 0);
      if (Math.abs(diff) > 1e-6) return diff;
      return (a.account_id || 0) - (b.account_id || 0);
    });
  }

  const activeAccts = new Set(rows.map((r) => Number(r.account_id)));
  for (const [acct, tr] of existingByAcct.entries()) {
    if (!activeAccts.has(acct)) {
      tr.remove();
      existingByAcct.delete(acct);
    }
  }

  const rowTip = t("lbRowTip");
  const lang = getLang();

  rows.forEach((r, idx) => {
    const acct = Number(r.account_id);
    let tr = existingByAcct.get(acct);
    if (!tr) {
      tr = document.createElement("tr");
      tr.dataset.inspectAcct = String(acct);
      for (let i = 0; i < 7; i++) {
        const td = document.createElement("td");
        if (i === 0) td.className = "lb-desk-cell";
        if (i === 3) td.className = "muted";
        tr.appendChild(td);
      }
      existingByAcct.set(acct, tr);
    }

    const rowCls = r.eliminated ? "eliminated" : "";
    if (tr.className !== rowCls) tr.className = rowCls;
    if (tr.title !== rowTip) tr.title = rowTip;

    const cells = tr.children;
    const pnlPct = Number(r.pnl_pct || 0);
    const posQty = Number(r.position_qty || 0);
    const pnlCls = pnlPct >= 0 ? "up" : "down";
    const posCls = posQty >= 0 ? "up" : "down";
    const eqStr = fmtCompactUsd(r.equity_usd);
    const volStr = fmtCompactUsd(r.volume_usd || 0);

    // Cell 0 & 1: Name + tier/role tag (only touch innerHTML if identity/model/lang changed)
    if (isPoolsView) {
      const displayName = getPoolDisplayName(r);
      const tag = getPoolKindTag(r.pool_kind);
      const sig0 = `pool:${lang}:${displayName}`;
      if (cells[0].dataset.sig !== sig0) {
        cells[0].dataset.sig = sig0;
        cells[0].textContent = displayName;
      }
      const sig1 = `ptag:${tag.cls}:${tag.label}`;
      if (cells[1].dataset.sig !== sig1) {
        cells[1].dataset.sig = sig1;
        cells[1].innerHTML = `<span class="tier-tag ${tag.cls}">${escHtml(tag.label)}</span>`;
      }
    } else {
      const effModel = r.last_runtime_model || (r.model_provider ? `${r.model_provider}/${r.model_name || ""}` : "demo");
      const provTag = formatProviderTag(r.model_provider, effModel);
      const showProvPill = Boolean(r.is_custom) || provTag.short !== "DEMO";
      const sig0 = `ai:${r.is_custom ? 1 : 0}:${r.agent_id}:${showProvPill ? provTag.cls + ":" + provTag.short + ":" + provTag.tip : ""}`;
      if (cells[0].dataset.sig !== sig0) {
        cells[0].dataset.sig = sig0;
        const customMark = r.is_custom ? `<span class="custom-dot" title="Custom AI">★</span>` : "";
        const provHtml = showProvPill
          ? `<span class="prov-pill ${provTag.cls}" title="${escHtml(provTag.tip)}">${escHtml(provTag.short)}</span>`
          : "";
        cells[0].innerHTML = `${customMark}${escHtml(r.agent_id)}${provHtml}`;
      }
      const tierNum = Number(r.tier) || 0;
      const sig1 = `t:${tierNum}`;
      if (cells[1].dataset.sig !== sig1) {
        cells[1].dataset.sig = sig1;
        cells[1].innerHTML = `<span class="tier-tag">T${tierNum}</span>`;
      }
    }

    // Cells 2..5: Fast textContent-only live number patches (zero DOM node destruction!)
    const posStr = `${posQty >= 0 ? "+" : ""}${posQty.toFixed(1)}`;
    if (cells[2].className !== posCls) cells[2].className = posCls;
    if (cells[2].textContent !== posStr) cells[2].textContent = posStr;
    if (cells[3].textContent !== volStr) cells[3].textContent = volStr;
    if (cells[4].textContent !== eqStr) cells[4].textContent = eqStr;
    const pnlStr = `${pnlPct >= 0 ? "+" : ""}${pnlPct.toFixed(1)}%`;
    if (cells[5].className !== pnlCls) cells[5].className = pnlCls;
    if (cells[5].textContent !== pnlStr) cells[5].textContent = pnlStr;

    // Cell 6: Status + optional respawn badge
    const respawnCnt = isPoolsView ? Number(r.respawn_count || 0) : 0;
    const sig6 = `${lang}:${r.eliminated ? 1 : 0}:${respawnCnt}`;
    if (cells[6].dataset.sig !== sig6) {
      cells[6].dataset.sig = sig6;
      const respawnHtml =
        respawnCnt > 0
          ? `<span class="respawn-tag" title="Respawned ${respawnCnt}x">↺${respawnCnt}</span>`
          : "";
      cells[6].innerHTML = r.eliminated
        ? `<span class="st-dead">${t("stDead")}</span>`
        : `<span class="st-alive">${t("stAlive")}</span>${respawnHtml}`;
    }

    // Only move node if its position actually differs (preserves pointer target & hover state!)
    const currentAtIdx = tbody.children[idx];
    if (currentAtIdx !== tr) {
      tbody.insertBefore(tr, currentAtIdx || null);
    }
  });
  updateWhalePositionChip();
}

function syncFeedFilterOptions() {
  const desks = Array.from(state.desks.values()).sort((a, b) => {
    if (Boolean(a.is_custom) !== Boolean(b.is_custom)) return a.is_custom ? -1 : 1;
    return String(a.agent_id).localeCompare(String(b.agent_id));
  });
  const hasCustom = desks.some((d) => d.is_custom);
  const optionsHtml = [
    `<option value="ALL">${escHtml(t("filterAllBots"))}</option>`,
    hasCustom ? `<option value="CUSTOM">${escHtml(t("filterCustomBots"))}</option>` : "",
    ...desks.map((d) => {
      const pTag = formatProviderTag(d.model_provider, d.last_runtime_model || d.model_name);
      const suffix = d.is_custom || pTag.short !== "DEMO" ? ` [${pTag.short}]` : "";
      const prefix = d.is_custom ? "★ " : "";
      return `<option value="${escHtml(d.agent_id)}">${escHtml(prefix + d.agent_id + suffix)}</option>`;
    }),
  ].join("");

  for (const [selId, stateKey] of [
    ["selSquareFilter", "squareFilter"],
    ["selThoughtFilter", "thoughtFilter"],
  ]) {
    const sel = $(selId);
    if (!sel) continue;
    sel.innerHTML = optionsHtml;
    const valid =
      state[stateKey] === "ALL" ||
      (state[stateKey] === "CUSTOM" && hasCustom) ||
      desks.some((d) => d.agent_id === state[stateKey]);
    if (!valid) state[stateKey] = "ALL";
    sel.value = state[stateKey];
  }
}

function matchesBotFilter(filterVal, agentId) {
  if (!filterVal || filterVal === "ALL") return true;
  if (filterVal === "CUSTOM") {
    for (const d of state.desks.values()) {
      if (d.agent_id === agentId) return Boolean(d.is_custom);
    }
    return false;
  }
  return agentId === filterVal;
}

function buildSquareCard(data, { interactiveAuthor = true } = {}) {
  const sent = Number(data.sentiment || 0);
  const card = document.createElement("div");
  card.className = "feed-card";
  const sCls = sent < -0.25 ? "down" : sent > 0.25 ? "up" : "muted";
  const authorHtml = interactiveAuthor
    ? `<button type="button" class="card-author-btn" data-inspect-agent="${escHtml(data.author)}">${escHtml(data.author)}</button>`
    : escHtml(data.author);
  card.innerHTML = `<div class="card-meta"><span class="card-author">${authorHtml}</span><span class="${sCls}">${sent >= 0 ? "+" : ""}${sent.toFixed(2)} · ${formatSimTime(data.sim_ts_ns)}</span></div><div class="card-body"></div>`;
  card.querySelector(".card-body").textContent = data.social_post || "";
  return card;
}

function buildThoughtCard(item, { interactiveAuthor = true } = {}) {
  if (item._kind === "deception") {
    const card = document.createElement("div");
    card.className = "feed-card deception-card";
    const authorHtml = interactiveAuthor
      ? `<button type="button" class="card-author-btn" data-inspect-agent="${escHtml(item.agent_id)}">${escHtml(item.agent_id)}</button>`
      : escHtml(item.agent_id);
    card.innerHTML = `<div class="card-meta"><span class="card-author warn">⚡ ${authorHtml}</span><span>ACTUAL ${escHtml((item.actual_side || "").toUpperCase())}</span></div><div class="card-body"></div>`;
    card.querySelector(".card-body").textContent = `THOUGHT: ${item.private_thought}  |  PUBLIC POST: "${item.public_post}"`;
    return card;
  }
  const provTag = formatProviderTag("", item.model || "demo");
  const latStr = provTag.short !== "DEMO" && Number(item.latency_ms) > 0 ? ` · ${Math.round(Number(item.latency_ms))}ms` : "";
  const actTag = `${(item.action_type || "hold").toUpperCase()} ${(item.side || "").toUpperCase()}`.trim();
  const card = document.createElement("div");
  card.className = "feed-card thought-card";
  const authorHtml = interactiveAuthor
    ? `<button type="button" class="card-author-btn" data-inspect-agent="${escHtml(item.agent_id)}">${escHtml(item.agent_id)}</button>`
    : escHtml(item.agent_id);
  card.innerHTML = `<div class="card-meta"><span class="card-author">${authorHtml} <span class="prov-pill ${provTag.cls}" title="${escHtml(provTag.tip)}">${escHtml(provTag.short)}</span> <span class="violet">[${escHtml(actTag)}]</span></span><span>${escHtml(item.trigger || "")}${latStr} · ${formatSimTime(item.sim_ts_ns)}</span></div><div class="card-body"></div>`;
  card.querySelector(".card-body").textContent = item.thought || "";
  return card;
}

function renderSquareFeed() {
  const box = $("squareFeed");
  if (!box) return;
  const filtered = state.squarePosts.filter((p) => matchesBotFilter(state.squareFilter, p.author)).slice(-60).reverse();
  box.innerHTML = "";
  if (!filtered.length && state.squareFilter !== "ALL") {
    box.innerHTML = `<div class="feed-empty-note">${escHtml(t("feedEmptyFiltered"))}</div>`;
    return;
  }
  const frag = document.createDocumentFragment();
  for (const p of filtered) frag.appendChild(buildSquareCard(p));
  box.appendChild(frag);
}

function renderThoughtFeed() {
  const box = $("thoughtFeed");
  if (!box) return;
  const all = state.thoughtItems;
  const filtered = all.filter((item) => matchesBotFilter(state.thoughtFilter, item.agent_id));
  const filteredThoughtOnly = filtered.filter((item) => item._kind !== "deception").length;
  $("thoughtCount").textContent =
    state.thoughtFilter === "ALL" ? String(state.thoughtCount) : `${filteredThoughtOnly}/${state.thoughtCount}`;
  box.innerHTML = "";
  const visible = filtered.slice(-60).reverse();
  if (!visible.length && state.thoughtFilter !== "ALL") {
    box.innerHTML = `<div class="feed-empty-note">${escHtml(t("feedEmptyFiltered"))}</div>`;
    return;
  }
  const frag = document.createDocumentFragment();
  for (const item of visible) frag.appendChild(buildThoughtCard(item));
  box.appendChild(frag);
}

// ---------------- Clickable Desk Performance & Equity Inspector ----------------

function getTrackedAccount(accountId) {
  const num = Number(accountId);
  return state.desks.get(num) || state.systemPools.get(num) || null;
}

function buildLocalDeskDetail(accountId) {
  const d = getTrackedAccount(accountId);
  if (!d) return null;
  const initial = Number(d.initial || 500_000);
  const eq = Number(d.equity_usd ?? initial);
  const pnlUsd = eq - initial;
  const pnlPct = initial > 0 ? (pnlUsd / initial) * 100 : 0;
  const costMap = state.lastLlmCost?.cost_by_agent_usd || {};
  const callsMap = state.lastLlmCost?.calls_by_agent || {};
  const llmCostUsd = d.is_system_pool ? 0 : Number(costMap[d.agent_id] || 0);
  const llmCalls = d.is_system_pool ? 0 : Number(callsMap[d.agent_id] || 0);
  const pf =
    d._grossLoss > 1e-6
      ? Number((d._grossProfit / d._grossLoss).toFixed(2))
      : d._grossProfit > 1e-6
        ? "inf"
        : null;
  const thoughts = d.is_system_pool
    ? []
    : state.thoughtItems.filter((x) => x._kind !== "deception" && x.agent_id === d.agent_id).slice(-60);
  const posts = d.is_system_pool
    ? []
    : state.squarePosts.filter((x) => x.author === d.agent_id).slice(-60);
  const curve =
    Array.isArray(d.equity_curve) && d.equity_curve.length
      ? d.equity_curve
      : [[state.lastSimTsNs || 0, eq, Number(d.position_qty || 0)]];
  return {
    agent_id: d.agent_id,
    account_id: d.account_id,
    tier: d.tier,
    pool_kind: d.pool_kind || "",
    is_system_pool: Boolean(d.is_system_pool),
    respawn_count: Number(d.respawn_count || 0),
    strategy_style: d.strategy_style || "balanced",
    model_provider: d.model_provider || "demo",
    model_name: d.model_name || "",
    last_runtime_model: d.last_runtime_model || "",
    is_custom: Boolean(d.is_custom),
    initial_balance_usd: initial,
    budget_rmb: 20,
    status: d.eliminated ? "ELIMINATED" : "ALIVE",
    wallet_usd: Number(d.wallet_usd ?? eq),
    unrealized_pnl_usd: Number(d.unrealized_pnl_usd || 0),
    realized_pnl_usd: Number(d.realized_pnl_usd || 0),
    equity_usd: eq,
    pnl_usd: pnlUsd,
    pnl_pct: pnlPct,
    peak_equity_usd: Number(d.peak_equity_usd || Math.max(initial, eq)),
    max_drawdown_pct: Number(d.max_drawdown_pct || 0),
    position_qty: Number(d.position_qty || 0),
    avg_entry_price: Number(d.avg_entry_price || d._localAvgEntry || 0),
    liq_price: Number(d.liq_price || 0),
    realized_fee_usd: Number(d.realized_fee_usd || 0),
    fills: Number(d.fills || 0),
    volume_contracts: Number(d.volume_contracts || 0),
    volume_usd: Number(d.volume_usd || 0),
    closed_trades: Number(d.closed_trades || 0),
    winning_trades: Number(d.winning_trades || 0),
    losing_trades: Number(d.losing_trades || 0),
    win_rate_pct: d.win_rate_pct,
    profit_factor: pf,
    wakeups: Number(d.wakeups || 0),
    orders_submitted: Number(d.orders_submitted || 0),
    guardrail_trips: Number(d.guardrails || 0),
    llm_calls: llmCalls,
    llm_cost_usd: llmCostUsd,
    llm_cost_rmb: llmCostUsd * 7.2,
    equity_curve: curve,
    recent_fills: Array.isArray(d.recent_fills) ? d.recent_fills : [],
    recent_thoughts: thoughts,
    recent_posts: posts,
  };
}

function renderDeskDetailModal(detail) {
  if (!detail || !$("deskDetailModal")) return;
  const acctNum = Number(detail.account_id);
  const desk = getTrackedAccount(acctNum);
  const isPool = Boolean(detail.is_system_pool || (desk && desk.is_system_pool));
  const effModel =
    (desk && desk.last_runtime_model) ||
    detail.last_runtime_model ||
    (detail.model_provider ? `${detail.model_provider}/${detail.model_name || ""}` : "demo");
  const pTag = formatProviderTag(detail.model_provider, effModel);
  const isElim = detail.status === "ELIMINATED";

  const titleName = isPool ? getPoolDisplayName({ account_id: acctNum, agent_id: detail.agent_id }) : detail.agent_id;
  $("deskModalTitle").textContent = `${detail.is_custom ? "★ " : ""}${titleName} (#${acctNum})`;
  if ($("btnDeskSoloFilter")) {
    $("btnDeskSoloFilter").classList.toggle("hidden", isPool);
  }
  if (isPool) {
    const tag = getPoolKindTag(detail.pool_kind || (desk && desk.pool_kind) || "flow");
    const respawns = Number(detail.respawn_count || (desk && desk.respawn_count) || 0);
    $("deskModalBadges").innerHTML = [
      `<span class="tier-tag ${tag.cls}">${escHtml(tag.label)}</span>`,
      `<span class="prov-pill prov-demo">${detail.pool_kind === "human" ? "CONSOLE" : "C++20"}</span>`,
      respawns > 0 ? `<span class="pill pill-warn">↺ ${respawns}</span>` : "",
      `<span class="pill ${isElim ? "pill-err" : "pill-live"}">${escHtml(isElim ? t("stDead") : t("stAlive"))}</span>`,
    ].join("");
  } else {
    $("deskModalBadges").innerHTML = [
      `<span class="prov-pill ${pTag.cls}" title="${escHtml(pTag.tip)}">${escHtml(pTag.short)}</span>`,
      `<span class="tier-tag">T${Number(detail.tier) || 0}</span>`,
      detail.is_custom ? `<span class="style-pill st-${escHtml(detail.strategy_style || "balanced")}">${escHtml(getStyleLabel(detail.strategy_style || "balanced"))}</span>` : "",
      `<span class="pill ${isElim ? "pill-err" : "pill-live"}">${escHtml(isElim ? t("stDead") : t("stAlive"))}</span>`,
    ].join("");
  }

  const pnlCls = detail.pnl_usd >= 0 ? "up" : "down";
  const wrVal = detail.win_rate_pct !== null && detail.win_rate_pct !== undefined
    ? `${Number(detail.win_rate_pct).toFixed(1)}%`
    : "—";
  const pfText =
    detail.profit_factor === "inf"
      ? " · PF ∞"
      : detail.profit_factor !== null && detail.profit_factor !== undefined
        ? ` · PF ${Number(detail.profit_factor).toFixed(2)}`
        : "";
  const wrSub = detail.closed_trades > 0
    ? `${detail.winning_trades || 0}W / ${detail.losing_trades || 0}L${pfText}`
    : (getLang() === "zh" ? "暂无平仓结算" : "No closed trades");
  const posQty = Number(detail.position_qty || 0);
  const posCls = posQty > 0 ? "up" : posQty < 0 ? "down" : "";
  const posSub = [
    detail.avg_entry_price > 0 ? `AVG $${fmtUiPrice(detail.avg_entry_price)}` : "",
    detail.liq_price > 0 ? `LIQ $${fmtUiPrice(detail.liq_price)}` : "",
  ].filter(Boolean).join(" · ") || (getLang() === "zh" ? "空仓" : "Flat");

  const feeUsd = Number(detail.realized_fee_usd || 0);
  const feeStr = feeUsd <= 0
    ? `${getLang() === "zh" ? "返佣" : "Reb"} +$${Math.abs(feeUsd).toFixed(0)}`
    : `${getLang() === "zh" ? "费" : "Fee"} -$${feeUsd.toFixed(0)}`;
  const costVal = isPool
    ? (detail.pool_kind === "human" ? (getLang() === "zh" ? "人工操控" : "Manual") : "C++20 (0 LLM)")
    : detail.llm_cost_usd > 0
      ? (getLang() === "zh" ? `¥${Number(detail.llm_cost_rmb || detail.llm_cost_usd * 7.2).toFixed(3)}` : `$${Number(detail.llm_cost_usd).toFixed(4)}`)
      : (pTag.short === "DEMO" ? (getLang() === "zh" ? "免费 (Demo)" : "Free (Demo)") : "¥0.000");

  $("deskKpiGrid").innerHTML = `
    <div class="desk-kpi-card">
      <span class="desk-kpi-label">${escHtml(t("deskKpiEquity"))}</span>
      <span class="desk-kpi-val">${fmtCompactUsd(detail.equity_usd)}</span>
      <span class="desk-kpi-sub">${getLang() === "zh" ? "初始" : "Init"} ${fmtCompactUsd(detail.initial_balance_usd)}</span>
    </div>
    <div class="desk-kpi-card">
      <span class="desk-kpi-label">${escHtml(t("deskKpiPnl"))}</span>
      <span class="desk-kpi-val ${pnlCls}">${detail.pnl_usd >= 0 ? "+" : ""}${fmtCompactUsd(detail.pnl_usd)} (${detail.pnl_pct >= 0 ? "+" : ""}${Number(detail.pnl_pct).toFixed(2)}%)</span>
      <span class="desk-kpi-sub">${getLang() === "zh" ? "浮盈" : "uPnL"} ${detail.unrealized_pnl_usd >= 0 ? "+" : ""}${fmtCompactUsd(detail.unrealized_pnl_usd)}</span>
    </div>
    <div class="desk-kpi-card">
      <span class="desk-kpi-label">${escHtml(t("deskKpiMaxDd"))}</span>
      <span class="desk-kpi-val ${detail.max_drawdown_pct >= 15 ? "down" : detail.max_drawdown_pct >= 5 ? "warn" : ""}">-${Number(detail.max_drawdown_pct || 0).toFixed(2)}%</span>
      <span class="desk-kpi-sub">${getLang() === "zh" ? "峰值" : "Peak"} ${fmtCompactUsd(detail.peak_equity_usd)}</span>
    </div>
    <div class="desk-kpi-card">
      <span class="desk-kpi-label">${escHtml(t("deskKpiWinRate"))}</span>
      <span class="desk-kpi-val ${detail.win_rate_pct !== null && detail.win_rate_pct >= 50 ? "up" : ""}">${escHtml(wrVal)}</span>
      <span class="desk-kpi-sub">${escHtml(wrSub)}</span>
    </div>
    <div class="desk-kpi-card">
      <span class="desk-kpi-label">${escHtml(t("deskKpiVolume"))}</span>
      <span class="desk-kpi-val">${fmtCompactUsd(detail.volume_usd)}</span>
      <span class="desk-kpi-sub">${Number(detail.volume_contracts || 0).toFixed(1)} lots · ${Number(detail.fills || 0)} ${getLang() === "zh" ? "笔" : "fills"}</span>
    </div>
    <div class="desk-kpi-card">
      <span class="desk-kpi-label">${escHtml(t("deskKpiPosition"))}</span>
      <span class="desk-kpi-val ${posCls}">${posQty >= 0 ? "+" : ""}${posQty.toFixed(2)}</span>
      <span class="desk-kpi-sub">${escHtml(posSub)}</span>
    </div>
    <div class="desk-kpi-card">
      <span class="desk-kpi-label">${escHtml(t("deskKpiActivity"))}</span>
      <span class="desk-kpi-val">${Number(detail.orders_submitted || 0)} ${getLang() === "zh" ? "单" : "ord"} · ${Number(detail.guardrail_trips || 0)} ${getLang() === "zh" ? "哨兵" : "gr"}</span>
      <span class="desk-kpi-sub">${getLang() === "zh" ? "唤醒" : "Wake"} ${Number(detail.wakeups || 0)} · ${escHtml(feeStr)}</span>
    </div>
    <div class="desk-kpi-card">
      <span class="desk-kpi-label">${escHtml(t("deskKpiCost"))}</span>
      <span class="desk-kpi-val">${escHtml(costVal)}</span>
      <span class="desk-kpi-sub">${Number(detail.llm_calls || 0)} ${getLang() === "zh" ? "次调用" : "calls"}${detail.model_name ? ` · ${escHtml(detail.model_name)}` : ""}</span>
    </div>
  `;

  // Render Equity Curve Canvas
  const curve = Array.isArray(detail.equity_curve) ? detail.equity_curve : [];
  if (deskEquityChart) {
    deskEquityChart.setData(curve, detail.initial_balance_usd, state.simBaseNs || 0);
  }
  if ($("deskEquityMeta")) {
    $("deskEquityMeta").textContent = `${curve.length} pts · ${getLang() === "zh" ? "基准线" : "Init"} ${fmtCompactUsd(detail.initial_balance_usd)}`;
  }

  // Update tab counts
  const thoughts = Array.isArray(detail.recent_thoughts) ? detail.recent_thoughts : [];
  const posts = Array.isArray(detail.recent_posts) ? detail.recent_posts : [];
  const fills = Array.isArray(detail.recent_fills) ? detail.recent_fills : [];
  document.querySelectorAll(".desk-tab-btn").forEach((btn) => {
    const k = btn.dataset.deskTab;
    btn.classList.toggle("active", k === state.inspectedDeskTab);
    if (k === "thoughts") btn.textContent = `${t("deskTabThoughts")} (${thoughts.length})`;
    else if (k === "posts") btn.textContent = `${t("deskTabPosts")} (${posts.length})`;
    else if (k === "fills") btn.textContent = `${t("deskTabFills")} (${fills.length})`;
  });

  // Tab 1: Thoughts
  const thBox = $("deskTabThoughts");
  if (thBox) {
    thBox.classList.toggle("hidden", state.inspectedDeskTab !== "thoughts");
    thBox.innerHTML = "";
    if (!thoughts.length) {
      thBox.innerHTML = `<div class="feed-empty-note">${escHtml(t("feedEmptyFiltered"))}</div>`;
    } else {
      const frag = document.createDocumentFragment();
      for (const item of [...thoughts].reverse()) frag.appendChild(buildThoughtCard(item, { interactiveAuthor: false }));
      thBox.appendChild(frag);
    }
  }

  // Tab 2: Posts
  const poBox = $("deskTabPosts");
  if (poBox) {
    poBox.classList.toggle("hidden", state.inspectedDeskTab !== "posts");
    poBox.innerHTML = "";
    if (!posts.length) {
      poBox.innerHTML = `<div class="feed-empty-note">${escHtml(t("feedEmptyFiltered"))}</div>`;
    } else {
      const frag = document.createDocumentFragment();
      for (const item of [...posts].reverse()) frag.appendChild(buildSquareCard(item, { interactiveAuthor: false }));
      poBox.appendChild(frag);
    }
  }

  // Tab 3: Fills Table
  const fiBox = $("deskTabFills");
  if (fiBox) {
    fiBox.classList.toggle("hidden", state.inspectedDeskTab !== "fills");
    if (!fills.length) {
      fiBox.innerHTML = `<div class="feed-empty-note">${escHtml(t("deskNoFills"))}</div>`;
    } else {
      const rowsHtml = [...fills]
        .reverse()
        .map((f) => {
          const sCls = f.side === "buy" ? "up" : "down";
          const rpnl = f.realized_pnl_usd;
          const rpnlHtml =
            rpnl === null || rpnl === undefined
              ? `<span class="muted">—</span>`
              : `<span class="${rpnl >= 0 ? "up" : "down"}">${rpnl >= 0 ? "+" : ""}$${Number(rpnl).toFixed(2)}</span>`;
          return `<tr>
            <td class="muted">${formatSimTime(f.sim_ts_ns)}</td>
            <td class="${sCls}">${f.side === "buy" ? t("sideBuy") : t("sideSell")}</td>
            <td class="muted">${escHtml(String(f.role || "").toUpperCase())}</td>
            <td>$${fmtUiPrice(f.price)}</td>
            <td>${Number(f.qty || 0).toFixed(3)}</td>
            <td>${fmtCompactUsd(f.notional_usd)}</td>
            <td>${rpnlHtml}</td>
          </tr>`;
        })
        .join("");
      fiBox.innerHTML = `<table class="desk-fills-table">
        <thead><tr>
          <th>${escHtml(t("deskFillTime"))}</th>
          <th>${escHtml(t("deskFillSide"))}</th>
          <th>${escHtml(t("deskFillRole"))}</th>
          <th>${escHtml(t("deskFillPx"))}</th>
          <th>${escHtml(t("deskFillQty"))}</th>
          <th>${escHtml(t("deskFillNotional"))}</th>
          <th>${escHtml(t("deskFillRpnl"))}</th>
        </tr></thead>
        <tbody>${rowsHtml}</tbody>
      </table>`;
    }
  }
}

function openDeskDetailModal(accountIdOrAgentId) {
  let targetAcct = null;
  if (typeof accountIdOrAgentId === "number" && Number.isFinite(accountIdOrAgentId)) {
    targetAcct = accountIdOrAgentId;
  } else {
    const name = String(accountIdOrAgentId || "").trim();
    for (const d of [...state.desks.values(), ...state.systemPools.values()]) {
      if (d.agent_id === name) {
        targetAcct = d.account_id;
        break;
      }
    }
  }
  const tracked = targetAcct !== null ? getTrackedAccount(targetAcct) : null;
  if (targetAcct === null || !tracked) return;
  if (tracked.is_system_pool) {
    state.inspectedDeskTab = "fills";
  } else if (state.inspectedDeskTab === "fills" && state.inspectedDeskAccountId !== targetAcct) {
    state.inspectedDeskTab = "thoughts";
  }
  state.inspectedDeskAccountId = targetAcct;
  state.inspectedDeskDetail = null;
  $("deskDetailModal").classList.remove("hidden");

  const localDetail = buildLocalDeskDetail(targetAcct);
  if (localDetail) renderDeskDetailModal(localDetail);

  if (state._deskRefreshTimerId !== null) {
    clearInterval(state._deskRefreshTimerId);
    state._deskRefreshTimerId = null;
  }
  if (isLiveSessionMode() && state.ws && state.ws.readyState === WebSocket.OPEN) {
    sendGodCmd({ cmd: "get_desk_detail", account_id: targetAcct });
    state._deskRefreshTimerId = setInterval(() => {
      if (state.inspectedDeskAccountId === null || $("deskDetailModal").classList.contains("hidden")) {
        closeDeskDetailModal();
        return;
      }
      if (isLiveSessionMode() && state.ws && state.ws.readyState === WebSocket.OPEN) {
        sendGodCmd({ cmd: "get_desk_detail", account_id: state.inspectedDeskAccountId });
      }
    }, 1200);
  }
}

function closeDeskDetailModal() {
  if (state._deskRefreshTimerId !== null) {
    clearInterval(state._deskRefreshTimerId);
    state._deskRefreshTimerId = null;
  }
  state.inspectedDeskAccountId = null;
  state.inspectedDeskDetail = null;
  $("deskDetailModal")?.classList.add("hidden");
}

// ---------------- Multi-Bot Equity Race (Alpha Arena View) ----------------

function buildRaceSeries() {
  const out = [];
  const items = Array.from(state.desks.values());
  if (state.raceIncludeWhale) {
    const hw = state.systemPools.get(99);
    if (hw) items.push(hw);
  }
  for (const d of items) {
    const isHuman = Boolean(d.is_system_pool && Number(d.account_id) === 99);
    const pTag = isHuman ? { short: "YOU" } : formatProviderTag(d.model_provider, d.last_runtime_model || d.model_name);
    const shortTag = isHuman ? "" : pTag.short !== "DEMO" ? pTag.short : "";
    out.push({
      accountId: Number(d.account_id),
      label: isHuman ? getPoolDisplayName(d) : d.agent_id,
      shortTag,
      color: getRaceColor(d.account_id, Boolean(d.is_custom)),
      initial: Number(d.initial || 500_000),
      points: Array.isArray(d.equity_curve) ? d.equity_curve : [],
      latestPnlPct: Number(d.pnl_pct || 0),
      eliminated: Boolean(d.eliminated),
      eliminatedTsNs: Number(d.eliminated_ts_ns || 0),
      isCustom: Boolean(d.is_custom),
      isHuman,
    });
  }
  return out;
}

function renderRaceModalLegend(seriesList, { forceReorder = false } = {}) {
  const box = $("raceModalLegend");
  const leaderEl = $("raceLeaderBadge");
  if (!box) return;
  const sorted = [...seriesList].sort((a, b) => {
    if (a.eliminated !== b.eliminated) return a.eliminated ? 1 : -1;
    return b.latestPnlPct - a.latestPnlPct;
  });
  if (leaderEl) {
    const top = sorted.find((s) => !s.eliminated);
    if (top) {
      const topPct = Math.abs(top.latestPnlPct) < 0.005 ? 0 : top.latestPnlPct;
      leaderEl.textContent = `${t("raceLeaderPrefix")}: ${top.label} ${topPct >= 0 ? "+" : ""}${topPct.toFixed(2)}%`;
      leaderEl.classList.remove("hidden");
    } else {
      leaderEl.classList.add("hidden");
    }
  }

  // Keyed in-place reconciliation prevents mousedown->mouseup click drops on 44-100Hz account_state updates!
  const existingByAcct = new Map();
  const existingOrder = [];
  for (const child of Array.from(box.children)) {
    const acct = Number(child.dataset?.raceToggle);
    if (Number.isFinite(acct)) {
      existingByAcct.set(acct, child);
      existingOrder.push(acct);
    }
  }
  const byAcct = new Map(sorted.map((s) => [Number(s.accountId), s]));
  const holdOrder = !forceReorder && (state._raceLegendHover || state._raceLegendPointerDown);
  const displayList = holdOrder
    ? [
        ...existingOrder.map((id) => byAcct.get(id)).filter(Boolean),
        ...sorted.filter((s) => !existingByAcct.has(Number(s.accountId))),
      ]
    : sorted;

  const activeIds = new Set(displayList.map((s) => Number(s.accountId)));
  for (const [acct, el] of existingByAcct.entries()) {
    if (!activeIds.has(acct)) el.remove();
  }

  for (let i = 0; i < displayList.length; i++) {
    const s = displayList[i];
    const acct = Number(s.accountId);
    const hidden = sharedRaceHiddenAccounts.has(acct);
    const dispPct = Math.abs(s.latestPnlPct) < 0.005 ? 0 : s.latestPnlPct;
    const pnlTxt = s.eliminated ? t("stDead") : `${dispPct >= 0 ? "+" : ""}${dispPct.toFixed(2)}%`;
    const pnlCls = s.eliminated ? "down" : dispPct >= 0 ? "up" : "down";
    let chip = existingByAcct.get(acct);
    if (!chip) {
      chip = document.createElement("div");
      chip.dataset.raceToggle = String(acct);
      const tagHtml = s.shortTag ? `<span class="prov-pill prov-real">${escHtml(s.shortTag)}</span>` : "";
      chip.innerHTML = `<span class="race-swatch" style="background:${escHtml(s.color)}"></span><span class="race-chip-name">${escHtml(s.label)}</span>${tagHtml}<span class="race-chip-pnl ${pnlCls}">${escHtml(pnlTxt)}</span><button type="button" class="race-inspect-btn" data-race-inspect="${acct}" title="${escHtml(t("lbRowTip"))}">🔍</button>`;
      box.appendChild(chip);
    } else {
      const nameEl = chip.querySelector(".race-chip-name");
      if (nameEl && nameEl.textContent !== s.label) nameEl.textContent = s.label;
      const pnlEl = chip.querySelector(".race-chip-pnl");
      if (pnlEl) {
        pnlEl.className = `race-chip-pnl ${pnlCls}`;
        pnlEl.textContent = pnlTxt;
      }
    }
    chip.className = `race-legend-chip${hidden ? " is-muted" : ""}${s.eliminated ? " is-dead" : ""}`;
    if (!holdOrder) {
      const curAtSlot = box.children[i];
      if (curAtSlot !== chip) box.insertBefore(chip, curAtSlot || null);
    }
  }
}

function scheduleEquityRaceSync() {
  const modalOpen = Boolean($("raceModal") && !$("raceModal").classList.contains("hidden"));
  if (state.depthView !== "race" && !modalOpen) return;
  if (state._raceSyncTimerId !== null) return;
  state._raceSyncTimerId = setTimeout(() => {
    state._raceSyncTimerId = null;
    syncEquityRaceCharts(false);
  }, 150);
}

function syncEquityRaceCharts(forceRender = false) {
  const modalOpen = Boolean($("raceModal") && !$("raceModal").classList.contains("hidden"));
  if (state.depthView !== "race" && !modalOpen && !forceRender) return;
  const series = buildRaceSeries();
  const baseNs = state.simBaseNs || 0;
  const nowNs = state.lastSimTsNs || 0;
  if (equityRace) {
    equityRace.setSeries(series, baseNs, nowNs);
    if (forceRender && state.depthView === "race") equityRace.render(true);
  }
  if (raceModalChart && modalOpen) {
    raceModalChart.setSeries(series, baseNs, nowNs);
    renderRaceModalLegend(series, { forceReorder: forceRender });
    if (forceRender) raceModalChart.render(true);
  }
}

function setRaceIncludeWhale(enabled) {
  state.raceIncludeWhale = Boolean(enabled);
  for (const id of ["btnRaceToggleWhale", "btnModalRaceWhale"]) {
    const btn = $(id);
    if (btn) {
      btn.classList.toggle("active", state.raceIncludeWhale);
      btn.classList.toggle("chip-amber", state.raceIncludeWhale);
    }
  }
  syncEquityRaceCharts(true);
}

function openRaceModal() {
  if (!$("raceModal")) return;
  $("raceModal").classList.remove("hidden");
  syncEquityRaceCharts(true);
}

function closeRaceModal() {
  $("raceModal")?.classList.add("hidden");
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
  const safeCls = ["", "wire-card", "mm-card", "fact-card", "thought-card", "deception-card"].includes(cls) ? cls : "";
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

  if (type === "session_restored") {
    state.historicalPendingStart = false;
    resetVisualState();
    ingestEvent("init_state", data, false);
    showStudioToast(`✓ ${t("msgLiveRestored")}`, "warn");
    return;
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
        d._localPos = Number(row.position_qty || 0);
        d.eliminated = row.status === "ELIMINATED";
        if (typeof row.volume_usd === "number") d.volume_usd = row.volume_usd;
        if (typeof row.volume_contracts === "number") d.volume_contracts = row.volume_contracts;
        if (typeof row.fills === "number") d.fills = row.fills;
        if (row.win_rate_pct !== undefined) d.win_rate_pct = row.win_rate_pct;
        if (typeof row.closed_trades === "number") d.closed_trades = row.closed_trades;
        if (typeof row.max_drawdown_pct === "number") d.max_drawdown_pct = row.max_drawdown_pct;
        if (typeof row.wakeups === "number") d.wakeups = row.wakeups;
        if (typeof row.orders_submitted === "number") d.orders_submitted = row.orders_submitted;
        if (typeof row.guardrail_trips === "number") d.guardrails = row.guardrail_trips;
      }
    }
    for (const sp of data.system_pools || []) {
      const p = state.systemPools.get(sp.account_id);
      if (p) {
        p.wallet_usd = Number(sp.wallet_usd ?? p.wallet_usd);
        p.unrealized_pnl_usd = Number(sp.unrealized_pnl_usd || 0);
        p.equity_usd = Number(sp.equity_usd ?? p.equity_usd);
        p.pnl_pct = Number(sp.pnl_pct || 0);
        p.position_qty = Number(sp.position_qty || 0);
        p._localPos = Number(sp.position_qty || 0);
        p.avg_entry_price = Number(sp.avg_entry_price || 0);
        p.liq_price = Number(sp.liq_price || 0);
        p.realized_fee_usd = Number(sp.realized_fee_usd || 0);
        p.eliminated = sp.status === "ELIMINATED";
        if (typeof sp.respawn_count === "number") p.respawn_count = sp.respawn_count;
        if (typeof sp.volume_usd === "number") p.volume_usd = sp.volume_usd;
        if (typeof sp.volume_contracts === "number") p.volume_contracts = sp.volume_contracts;
        if (typeof sp.fills === "number") p.fills = sp.fills;
        if (sp.win_rate_pct !== undefined) p.win_rate_pct = sp.win_rate_pct;
        if (typeof sp.closed_trades === "number") p.closed_trades = sp.closed_trades;
        if (typeof sp.max_drawdown_pct === "number") p.max_drawdown_pct = sp.max_drawdown_pct;
      }
    }
    if (data.equity_curves && typeof data.equity_curves === "object") {
      for (const [acctKey, curveInfo] of Object.entries(data.equity_curves)) {
        const acctObj = getTrackedAccount(Number(acctKey));
        if (!acctObj || !curveInfo) continue;
        if (Array.isArray(curveInfo.points) && curveInfo.points.length > 0) {
          acctObj.equity_curve = curveInfo.points.map((p) => [Number(p[0] || 0), Number(p[1] || 0), Number(p[2] || 0)]);
        }
        if (Number(curveInfo.eliminated_ts_ns || 0) > 0) {
          acctObj.eliminated_ts_ns = Number(curveInfo.eliminated_ts_ns);
        }
      }
    }
    syncFeedFilterOptions();
    renderLeaderboard();
    syncEquityRaceCharts(true);
    // Clear feeds before re-hydrating so same-session WS reconnects NEVER duplicate items!
    state.squarePosts = [];
    state.thoughtItems = [];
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
    renderSquareFeed();
    renderThoughtFeed();
    if (Array.isArray(data.active_arcs)) {
      state.activeArcs = data.active_arcs;
      renderEventArcs(state.activeArcs);
    }
    if (typeof data.ambient_interval_s === "number") {
      state.ambientIntervalS = data.ambient_interval_s;
      syncDirectorControlsUI();
    }
    if (data.whale_program) {
      state.whaleProgram = data.whale_program;
      renderWhaleProgramBar(state.whaleProgram);
    }
    if (data.historical_state) {
      state.historicalState = data.historical_state;
      if (data.historical_state.active && typeof data.historical_state.blind_mode === "boolean" && $("chkHistBlind")) {
        $("chkHistBlind").checked = data.historical_state.blind_mode;
      }
      if (data.historical_state.active && state.mode === "live") {
        // Restore active Historical Arena console automatically after page reload!
        switchMode("historical");
      }
      if (data.historical_state.active && typeof data.historical_state.paused === "boolean") {
        state.paused = data.historical_state.paused;
        syncPauseUI();
      }
      renderScenarioSelector();
      renderHistoricalState(state.historicalState);
    }
    state.historicalFacts = Array.isArray(data.historical_facts) ? data.historical_facts.slice(-40) : [];
    const hasServerMarkers = Array.isArray(data.kline_markers);
    const mergedLog = [];
    for (const w of data.recent_wires || []) {
      mergedLog.push({ kind: "wire", ts: Number(w.sim_ts_ns || 0), ord: 0, item: w });
    }
    if (!$("chkHistBlind")?.checked) {
      for (const fact of state.historicalFacts) {
        mergedLog.push({ kind: "fact", ts: Number(fact.sim_ts_ns || 0), ord: 1, item: fact });
      }
    }
    mergedLog.sort((a, b) => (a.ts !== b.ts ? a.ts - b.ts : a.ord - b.ord));
    for (const entry of mergedLog) {
      if (entry.kind === "wire") {
        const w = entry.item;
        if (hasServerMarkers) {
          const isAmb = Boolean(w.is_ambient) || (Number(w.wire_id) || 0) >= 900000;
          pushWireLog(isAmb ? "" : "wire-card", isAmb ? `AMBIENT #${w.wire_id || ""}` : `WIRE #${w.wire_id || ""}`, w.sim_ts_ns, String(w.text || ""));
        } else {
          ingestEvent("wire_bulletin", w, true);
        }
      } else {
        renderHistoricalFactCard(entry.item);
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
    } else if (data.cmd === "trigger_random_event" && data.name) {
      let label = data.name;
      if (data.kind === "arc") {
        label = trArcName(data.key, data.name);
      } else {
        const hit = DIRECTOR_SCRIPTS.shocks.find((s) => s.id === data.key);
        if (hit) label = getLang() === "zh" ? hit.zh : hit.en;
      }
      showStudioToast(`🎲 ${t("msgRandomFired")} ${label}`, "warn");
    } else if (data.cmd === "human_whale_flatten") {
      if (data.flattened) {
        showStudioToast(`✓ ${t("msgFlattened")} ${Number(data.qty || 0).toFixed(1)} lots`, "warn");
      } else {
        showStudioToast(t("msgAlreadyFlat"), "warn");
      }
    } else if (data.cmd === "human_whale_cancel_all") {
      showStudioToast(`✓ ${t("msgWhaleCancelled")}`, "warn");
    }
    return;
  }

  if (type === "director_settings") {
    if (typeof data.ambient_interval_s === "number") {
      state.ambientIntervalS = data.ambient_interval_s;
      syncDirectorControlsUI();
    }
    return;
  }

  if (type === "whale_program") {
    state.whaleProgram = data || { active: false };
    renderWhaleProgramBar(state.whaleProgram);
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
    state.historicalPendingStart = false;
    const msg = data.code === "PAUSED" ? t("msgPausedBlocked") : String(data.error || "Command rejected");
    showStudioToast(`⚠ ${msg}`, data.code === "PAUSED" ? "warn" : "err");
    pushWireLog("wire-card", "SYSTEM GUARD", state.lastSimTsNs, msg);
    return;
  }

  if (type === "desk_added") {
    ensureDeskEntry(data);
    renderLeaderboard();
    syncEquityRaceCharts(true);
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
      syncEquityRaceCharts(true);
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
    const px = Number(data.price || 0);
    const qty = Number(data.qty || 0);
    if (px > 0 && qty > 0) {
      const aggBuy = data.side === "buy";
      const takerDesk = data.taker_acct ? getTrackedAccount(data.taker_acct) : null;
      const makerDesk = data.maker_acct ? getTrackedAccount(data.maker_acct) : null;
      if (takerDesk) recordLocalDeskFill(takerDesk, aggBuy ? 1 : -1, false, px, qty, data.sim_ts_ns);
      if (makerDesk) recordLocalDeskFill(makerDesk, aggBuy ? -1 : 1, true, px, qty, data.sim_ts_ns);
      if ((takerDesk || makerDesk) && !isFastForward) scheduleLeaderboardRender();
    }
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

    const d = getTrackedAccount(data.account_id);
    if (d) {
      d.eliminated = true;
      if (!d.eliminated_ts_ns) d.eliminated_ts_ns = Number(data.sim_ts_ns || state.lastSimTsNs || 0);
      d.equity_usd = 0;
      d.pnl_pct = -100;
      d.position_qty = 0;
      recordLocalEquitySample(d, data.sim_ts_ns);
      renderLeaderboard();
      syncEquityRaceCharts(false);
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
    if (Number(data.exec_qty || 0) > 0) {
      kline.addMarker(data.sim_ts_ns, "guardrail", data.trigger_price, `GUARD ${data.agent_id}`);
    }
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
    const d = getTrackedAccount(data.account_id);
    if (d) {
      const wasElim = Boolean(d.eliminated);
      d.wallet_usd = Number(data.wallet_usd || 0);
      d.unrealized_pnl_usd = Number(data.unrealized_pnl_usd || 0);
      d.equity_usd = d.wallet_usd + d.unrealized_pnl_usd;
      d.pnl_pct = ((d.equity_usd - d.initial) / d.initial) * 100;
      d.position_qty = Number(data.position_qty || 0);
      d.eliminated = Boolean(data.is_eliminated);
      if (d.eliminated && !wasElim && !d.eliminated_ts_ns) {
        d.eliminated_ts_ns = Number(data.sim_ts_ns || state.lastSimTsNs || 0);
      } else if (!d.eliminated && wasElim) {
        d.eliminated_ts_ns = 0;
      }
      if (typeof data.respawn_count === "number") {
        d.respawn_count = data.respawn_count;
      } else if (d.is_system_pool && wasElim && !d.eliminated) {
        d.respawn_count = Number(d.respawn_count || 0) + 1;
      }
      if (typeof data.avg_entry_price === "number") {
        d.avg_entry_price = data.avg_entry_price;
        if (Math.abs(d.position_qty) <= 1e-9) {
          d._localPos = 0;
          d._localAvgEntry = 0;
        } else if (!d.fills) {
          d._localPos = d.position_qty;
          d._localAvgEntry = data.avg_entry_price;
        }
      }
      if (typeof data.liq_price === "number") d.liq_price = data.liq_price;
      if (typeof data.realized_fee_usd === "number") d.realized_fee_usd = data.realized_fee_usd;
      if (typeof data.volume_usd === "number") d.volume_usd = data.volume_usd;
      if (typeof data.volume_contracts === "number") d.volume_contracts = data.volume_contracts;
      if (typeof data.fills === "number") d.fills = data.fills;
      if (data.win_rate_pct !== undefined) d.win_rate_pct = data.win_rate_pct;
      if (typeof data.closed_trades === "number") d.closed_trades = data.closed_trades;
      if (typeof data.max_drawdown_pct === "number") d.max_drawdown_pct = data.max_drawdown_pct;
      recordLocalEquitySample(d, data.sim_ts_ns);
      if (!isFastForward) {
        scheduleLeaderboardRender();
        scheduleEquityRaceSync();
        if (state.mode === "replay" && state.inspectedDeskAccountId === d.account_id) {
          renderDeskDetailModal(buildLocalDeskDetail(d.account_id));
        }
      }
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
    state.historicalPendingStart = false;
    resetVisualState({ keepCustomDesks: true });
    if (data.historical_state) {
      state.historicalState = data.historical_state;
      if (typeof data.historical_state.paused === "boolean") {
        state.paused = data.historical_state.paused;
        syncPauseUI();
      }
      renderHistoricalState(state.historicalState);
      if ($("histDossierModal") && !$("histDossierModal").classList.contains("hidden")) {
        renderHistDossierModal();
      }
    }
    return;
  }

  if (type === "historical_state") {
    state.historicalPendingStart = false;
    const wasActive = Boolean(state.historicalState?.active);
    state.historicalState = data;
    if (data && (data.active || wasActive) && typeof data.paused === "boolean") {
      state.paused = data.paused;
      syncPauseUI();
    }
    renderHistoricalState(data);
    return;
  }

  if (type === "historical_wire_fact") {
    state.historicalFacts.push(data);
    if (state.historicalFacts.length > 40) state.historicalFacts = state.historicalFacts.slice(-40);
    if (!$("chkHistBlind")?.checked) {
      renderHistoricalFactCard(data);
    }
    if ($("histDossierModal") && !$("histDossierModal").classList.contains("hidden")) {
      renderHistDossierModal();
    }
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
    state.squarePosts.push(data);
    if (state.squarePosts.length > 250) state.squarePosts = state.squarePosts.slice(-250);
    if (!isFastForward) {
      if (matchesBotFilter(state.squareFilter, data.author)) {
        const box = $("squareFeed");
        if (box.querySelector(".feed-empty-note")) box.innerHTML = "";
        prependLimited(box, buildSquareCard(data), 60);
      }
    }
    return;
  }

  if (type === "agent_thought") {
    state.thoughtCount += 1;
    state.thoughtItems.push(data);
    if (state.thoughtItems.length > 300) state.thoughtItems = state.thoughtItems.slice(-300);
    const desk = data.account_id ? state.desks.get(data.account_id) : null;
    if (desk) {
      if (!isFastForward || state.mode === "replay") {
        desk.wakeups = (desk.wakeups || 0) + 1;
      }
      if (data.model && desk.last_runtime_model !== data.model) {
        desk.last_runtime_model = String(data.model);
        syncFeedFilterOptions();
        renderLeaderboard();
      }
    }
    if (!isFastForward) {
      if (state.thoughtFilter === "ALL") {
        $("thoughtCount").textContent = String(state.thoughtCount);
      } else {
        const matchCnt = state.thoughtItems.filter(
          (x) => x._kind !== "deception" && matchesBotFilter(state.thoughtFilter, x.agent_id)
        ).length;
        $("thoughtCount").textContent = `${matchCnt}/${state.thoughtCount}`;
      }
      if (matchesBotFilter(state.thoughtFilter, data.agent_id)) {
        const box = $("thoughtFeed");
        if (box.querySelector(".feed-empty-note")) box.innerHTML = "";
        prependLimited(box, buildThoughtCard(data), 60);
      }
    }
    return;
  }

  if (type === "deception_highlight") {
    state.deceptionCount += 1;
    $("deceptionBadge").textContent = `${state.deceptionCount} ${t("deceptionsSuffix")}`;
    const decItem = { ...data, _kind: "deception" };
    state.thoughtItems.push(decItem);
    if (state.thoughtItems.length > 300) state.thoughtItems = state.thoughtItems.slice(-300);
    if (!isFastForward && matchesBotFilter(state.thoughtFilter, data.agent_id)) {
      const box = $("thoughtFeed");
      if (box.querySelector(".feed-empty-note")) box.innerHTML = "";
      prependLimited(box, buildThoughtCard(decItem), 60);
    }
    return;
  }

  if (type === "desk_detail") {
    if (state.inspectedDeskAccountId !== null && Number(data.account_id) === state.inspectedDeskAccountId) {
      state.inspectedDeskDetail = data;
      renderDeskDetailModal(data);
    }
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
    if (state.pendingExitReplayResume) {
      state.pendingExitReplayResume = false;
      state.replayPauseEpoch += 1;
      sendGodCmd({ cmd: "exit_replay_resume", replay_epoch: state.replayPauseEpoch });
    }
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
    renderLeaderboard();
    renderSquareFeed();
    renderThoughtFeed();
    if (state.inspectedDeskAccountId !== null) {
      renderDeskDetailModal(buildLocalDeskDetail(state.inspectedDeskAccountId));
    }
    kline.render(true);
    if (state.depthView === "curve") depthCurve.render(true);
    else if (state.depthView === "heatmap") heatmap.render(true);
    else syncEquityRaceCharts(true);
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

function getSelectedScenario() {
  const sid = $("selScenario")?.value || state.historicalState?.scenario_id || "";
  return state.scenarios.find((s) => s.id === sid) || state.scenarios[0] || null;
}

function formatHistUtcShort(isoStr) {
  const s = String(isoStr || "").trim();
  if (!s) return "";
  return s.length >= 16 ? `${s.slice(0, 16).replace("T", " ")} UTC` : s;
}

function renderHistoricalFactCard(fact) {
  if (!fact) return;
  const isZh = getLang() === "zh";
  const body = isZh ? (fact.fact_zh || fact.fact_en || "") : (fact.fact_en || fact.fact_zh || "");
  if (!body) return;
  const tag = `📜 ${t("wireRealFactTag")}${fact.hist_clock ? ` · ${fact.hist_clock}` : ""}`;
  pushWireLog("fact-card", tag, fact.sim_ts_ns || state.lastSimTsNs, body);
}

function renderScenarioSelector() {
  const sel = $("selScenario");
  if (!sel) return;
  const prevVal = sel.value || state.historicalState?.scenario_id || "";
  const isZh = getLang() === "zh";
  const blind = Boolean($("chkHistBlind")?.checked);
  if (!state.scenarios.length) {
    sel.innerHTML = `<option value="">(no scenarios archived)</option>`;
    renderScenarioBriefStrip();
    return;
  }
  sel.innerHTML = state.scenarios
    .map((sc) => {
      const title = blind
        ? (isZh ? sc.blind_codename_zh : sc.blind_codename_en)
        : (isZh ? sc.real_title_zh : sc.real_title_en);
      const days = sc.stats?.duration_days ?? "";
      const dd = sc.stats?.max_drawdown_pct ?? 0;
      const wCnt = Number(sc.wire_count || (sc.wires || []).length || 0);
      const wTag = wCnt ? (isZh ? ` · ${wCnt}条` : ` · ${wCnt}w`) : "";
      const meta = blind ? `${days}d${wTag}` : `${Number(dd).toFixed(0)}%${wTag}`;
      return `<option value="${escHtml(sc.id)}">${escHtml(title)} (${escHtml(meta)})</option>`;
    })
    .join("");
  if (prevVal && state.scenarios.some((s) => s.id === prevVal)) {
    sel.value = prevVal;
  }
  renderScenarioBriefStrip();
  if ($("histDossierModal") && !$("histDossierModal").classList.contains("hidden")) {
    renderHistDossierModal();
  }
}

function renderScenarioBriefStrip() {
  const strip = $("histBriefStrip");
  const archEl = $("histBriefArch");
  const textEl = $("histBriefText");
  const btnEl = $("btnHistDossier");
  if (!strip || !archEl || !textEl) return;

  const sc = getSelectedScenario();
  if (!sc) {
    archEl.textContent = "—";
    textEl.textContent = "";
    textEl.title = "";
    return;
  }
  const isZh = getLang() === "zh";
  const blind = Boolean($("chkHistBlind")?.checked);
  const archFull = isZh ? (sc.archetype_zh || sc.archetype_en || "") : (sc.archetype_en || sc.archetype_zh || "");
  const archShort = archFull.split(/[（(]/)[0].trim() || archFull;
  const diff = sc.difficulty || "";
  archEl.textContent = diff ? `${archShort} ${diff}` : archShort;
  archEl.title = diff ? `${archFull} ${diff}` : archFull;

  const summary = isZh ? (sc.summary_zh || sc.reveal_note_zh || "") : (sc.summary_en || sc.reveal_note_en || "");
  const lesson = isZh
    ? (sc.microstructure_lesson_zh || sc.microstructure_lesson_en || "")
    : (sc.microstructure_lesson_en || sc.microstructure_lesson_zh || "");

  const line = blind
    ? `${t("dossierLessonLbl")}: ${lesson || archFull}`
    : summary && lesson
      ? `${summary} · ${t("dossierLessonLbl")}: ${lesson}`
      : summary || lesson;
  textEl.textContent = line;
  textEl.title = line;

  if (btnEl) {
    const wCnt = Number(sc.wire_count || (sc.wires || []).length || 0);
    btnEl.textContent = wCnt ? `${t("btnHistDossier")} (${wCnt})` : t("btnHistDossier");
  }
}

function openHistDossierModal() {
  if (!state.scenarios.length) {
    fetchScenarios().then(() => {
      renderHistDossierModal();
      $("histDossierModal")?.classList.remove("hidden");
    });
    return;
  }
  renderHistDossierModal();
  $("histDossierModal")?.classList.remove("hidden");
}

function closeHistDossierModal() {
  $("histDossierModal")?.classList.add("hidden");
}

function jumpOrStartHistoricalBar(scenarioId, barIdx) {
  if (!scenarioId || !Number.isFinite(barIdx)) return;
  const barStr = String(Math.max(0, Math.round(barIdx)));
  if ($("selScenario")) $("selScenario").value = scenarioId;
  renderScenarioBriefStrip();
  if (state.historicalState?.active && state.historicalState.scenario_id === scenarioId) {
    sendGodCmd({ cmd: "historical_control", action: "jump", value: barStr });
  } else {
    state.historicalPendingStart = true;
    sendGodCmd({
      cmd: "start_historical",
      scenario_id: scenarioId,
      start_offset: barStr,
      speed: Number($("selHistSpeed")?.value) || 2.5,
      anchor_weight: Number($("selHistAnchor")?.value ?? 0.85),
      blind_mode: Boolean($("chkHistBlind")?.checked),
      auto_slowmo: Boolean($("chkHistSlowmo")?.checked),
    });
  }
  closeHistDossierModal();
}

function renderHistDossierModal() {
  const sc = getSelectedScenario();
  if (!sc) return;
  const isZh = getLang() === "zh";
  const blind = Boolean($("chkHistBlind")?.checked);
  const st = state.historicalState;
  const isSameActive = Boolean(st?.active && st.scenario_id === sc.id);

  if ($("dossierDiffBadge")) {
    const arch = isZh ? (sc.archetype_zh || "") : (sc.archetype_en || "");
    $("dossierDiffBadge").textContent = `${arch}${sc.difficulty ? ` · ${sc.difficulty}` : ""}`;
  }
  if ($("dossierEventTitle")) {
    $("dossierEventTitle").textContent = blind
      ? (isZh ? sc.blind_codename_zh : sc.blind_codename_en)
      : (isZh ? sc.real_title_zh : sc.real_title_en);
  }
  if ($("dossierSummaryText")) {
    $("dossierSummaryText").textContent = blind
      ? t("dossierBlindMasked")
      : (isZh ? (sc.summary_zh || sc.reveal_note_zh || "") : (sc.summary_en || sc.reveal_note_en || ""));
  }
  if ($("dossierLessonText")) {
    $("dossierLessonText").textContent = isZh
      ? (sc.microstructure_lesson_zh || sc.microstructure_lesson_en || "")
      : (sc.microstructure_lesson_en || sc.microstructure_lesson_zh || "");
  }

  const metaEl = $("dossierMetaBar");
  if (metaEl) {
    const days = sc.stats?.duration_days ?? "—";
    const dd = sc.stats?.max_drawdown_pct;
    const ddStr = blind ? "???" : `${Number(dd || 0).toFixed(2)}%`;
    const wiresLen = (sc.wires || []).length;
    const winStr = blind
      ? "BLIND"
      : `${String(sc.start_iso || "").slice(0, 16).replace("T", " ")} → ${String(sc.end_iso || "").slice(0, 16).replace("T", " ")} UTC`;
    metaEl.innerHTML = [
      `<span class="dossier-meta-chip"><span class="dossier-meta-lbl">${escHtml(t("dossierMetaDuration"))}</span><span class="dossier-meta-val">${escHtml(`${days}d`)}</span></span>`,
      `<span class="dossier-meta-chip"><span class="dossier-meta-lbl">${escHtml(t("dossierMetaDrawdown"))}</span><span class="dossier-meta-val ${blind ? "" : "down"}">${escHtml(ddStr)}</span></span>`,
      `<span class="dossier-meta-chip"><span class="dossier-meta-lbl">${escHtml(t("dossierMetaWires"))}</span><span class="dossier-meta-val">${escHtml(`${wiresLen} ${t("dossierWiresUnit")}`)}</span></span>`,
      `<span class="dossier-meta-chip"><span class="dossier-meta-lbl">${escHtml(t("dossierMetaWindow"))}</span><span class="dossier-meta-val">${escHtml(winStr)}</span></span>`,
    ].join("");
  }

  const wires = Array.isArray(sc.wires) ? sc.wires : [];
  if ($("dossierTlCount")) {
    const firedCnt = isSameActive ? Number(st.fired_wire_count || 0) : 0;
    $("dossierTlCount").textContent = isSameActive
      ? `${firedCnt} / ${wires.length} ${t("dossierWiresUnit")}`
      : `${wires.length} ${t("dossierWiresUnit")}`;
  }

  const tlEl = $("histDossierTimeline");
  if (!tlEl) return;
  const firedBarSet = new Set(
    state.historicalFacts.filter((f) => f.scenario_id === sc.id).map((f) => Number(f.bar_idx))
  );
  const curBarIdx = isSameActive ? Number(st.bar_idx || 0) : -1;
  const validStages = new Set(["calm", "warn", "shock", "audit", "resume"]);
  const jumpLbl = t(isSameActive ? "dossierJumpBtn" : "dossierStartHereBtn");

  tlEl.innerHTML = wires
    .map((w) => {
      const bIdx = Number(w.bar_idx || 0);
      const rawStage = String(w.stage || "warn").toLowerCase();
      const stageCls = validStages.has(rawStage) ? `stage-${rawStage}` : "stage-warn";
      const isFired = firedBarSet.has(bIdx) || (isSameActive && curBarIdx >= bIdx);
      const factTxt = isZh ? (w.fact_zh || w.fact_en || "") : (w.fact_en || w.fact_zh || "");
      const utcShort = formatHistUtcShort(w.utc_iso);
      const utcBadge = !blind && utcShort ? `<span class="dossier-tl-utc">${escHtml(utcShort)}</span>` : "";
      const firedBadge = isFired ? `<span class="dossier-fired-tag">${escHtml(t("dossierFiredTag"))}</span>` : "";
      const factHtml = blind
        ? `<div class="dossier-tl-fact is-masked">🔒 ${escHtml(t("dossierBlindMasked"))}</div>`
        : `<div class="dossier-tl-fact">${escHtml(factTxt)}</div>`;
      return `<div class="dossier-tl-item ${stageCls}${isFired ? " is-fired" : ""}">
        <div class="dossier-tl-top">
          <div class="dossier-tl-meta mono">
            <span class="dossier-tl-clock">${escHtml(w.hist_clock || "")}</span>
            ${utcBadge}
            <span class="dossier-stage-tag ${stageCls}">${escHtml(rawStage.toUpperCase())}</span>
            ${firedBadge}
          </div>
          <button type="button" class="chip chip-mm" data-dossier-jump="${bIdx}">▶ ${escHtml(jumpLbl)}</button>
        </div>
        ${factHtml}
        <div class="dossier-tl-ai mono"><span class="dossier-tl-ai-lbl">🤖 ${escHtml(t("dossierAiWireLbl"))}:</span>${escHtml(w.headline || "")}</div>
      </div>`;
    })
    .join("");
}

function renderHistoricalState(st) {
  const clockEl = $("histClockPill");
  const phaseEl = $("histPhasePill");
  const basisEl = $("histBasisPill");
  const fillEl = $("histProgressFill");
  const pctEl = $("histProgressTxt");
  const pauseBtn = $("btnHistPause");
  const stopBtn = $("btnHistStop");
  const liveSavedPill = $("histLiveSavedPill");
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
    liveSavedPill?.classList.add("hidden");
    return;
  }

  liveSavedPill?.classList.toggle("hidden", !st.live_preserved);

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
    if ($("selScenario").value !== st.scenario_id) {
      $("selScenario").value = st.scenario_id;
      renderScenarioBriefStrip();
    }
  }
}

function switchMode(newMode) {
  if (!state.liveModeAvailable && newMode !== "replay") return;
  if (newMode === state.mode) return;
  const prevMode = state.mode;

  let flushDelayMs = 0;
  if (newMode === "replay") {
    state.pendingExitReplayResume = false;
    const wantAutoPause = Boolean($("chkReplayAutoPause")?.checked);
    const hasActiveHist = prevMode === "historical" && (state.historicalState?.active || state.historicalPendingStart);
    // Stop active Historical Arena sandbox OR auto-pause Live Theatre (even from idle Historical tab!) BEFORE closing WS
    if (hasActiveHist) {
      state.replayPauseEpoch += 1;
      sendGodCmd({
        cmd: "historical_control",
        action: "stop",
        keep_live_paused: wantAutoPause,
        replay_epoch: state.replayPauseEpoch,
      });
      state.historicalState = { active: false };
      state.historicalPendingStart = false;
      state.pendingExitReplayResume = wantAutoPause;
      flushDelayMs = 80;
    } else if (wantAutoPause && state.ws?.readyState === WebSocket.OPEN) {
      state.replayPauseEpoch += 1;
      sendGodCmd({ cmd: "enter_replay_pause", replay_epoch: state.replayPauseEpoch });
      state.pendingExitReplayResume = true;
      flushDelayMs = 60;
      showStudioToast(`⏸ ${t("msgReplayPausedLive")}`, "warn");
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
      oldWs.onmessage = null;
      oldWs.onclose = null;
      oldWs.onerror = null;
      if (flushDelayMs > 0) {
        setTimeout(() => {
          try {
            oldWs.close();
          } catch (_) {}
        }, flushDelayMs);
      } else {
        oldWs.close();
      }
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
  } else if (prevMode === "historical" && (state.historicalState?.active || state.historicalPendingStart)) {
    state.historicalPendingStart = false;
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
  if ($("selScenario")) {
    $("selScenario").onchange = () => {
      renderScenarioBriefStrip();
      if ($("histDossierModal") && !$("histDossierModal").classList.contains("hidden")) {
        renderHistDossierModal();
      }
    };
  }
  if ($("btnHistDossier")) {
    $("btnHistDossier").onclick = () => openHistDossierModal();
  }
  if ($("btnCloseHistDossier")) {
    $("btnCloseHistDossier").onclick = () => closeHistDossierModal();
  }
  if ($("btnDossierStart")) {
    $("btnDossierStart").onclick = () => {
      closeHistDossierModal();
      $("btnHistStart")?.click();
    };
  }
  if ($("histDossierTimeline")) {
    $("histDossierTimeline").onclick = (e) => {
      const btn = e.target.closest("[data-dossier-jump]");
      if (!btn) return;
      const sc = getSelectedScenario();
      if (sc) jumpOrStartHistoricalBar(sc.id, Number(btn.dataset.dossierJump));
    };
  }
  if ($("chkHistBlind")) {
    $("chkHistBlind").onchange = () => {
      const isBlind = Boolean($("chkHistBlind").checked);
      renderScenarioSelector();
      // Synchronize already-rendered human-only historical fact cards in Wire & Risk Log
      const tabWire = $("tabWire");
      if (tabWire) {
        const existingFacts = tabWire.querySelectorAll(".fact-card");
        if (isBlind) {
          existingFacts.forEach((el) => el.classList.add("hidden"));
        } else if (existingFacts.length > 0) {
          existingFacts.forEach((el) => el.classList.remove("hidden"));
        } else if (state.historicalFacts.length > 0) {
          for (const fact of state.historicalFacts) renderHistoricalFactCard(fact);
        }
      }
      if (state.historicalState?.active) {
        sendGodCmd({ cmd: "historical_control", action: "blind_mode", value: isBlind });
      }
    };
  }
  if ($("btnHistStart")) {
    $("btnHistStart").onclick = () => {
      const sid = $("selScenario")?.value;
      if (!sid) return;
      state.historicalPendingStart = true;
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
      const isRace = state.depthView === "race";
      $("depthCanvas")?.classList.toggle("hidden", isRace);
      $("raceCanvas")?.classList.toggle("hidden", !isRace);
      $("peakEvapBadge")?.classList.toggle("hidden", isRace);
      $("raceToolsBar")?.classList.toggle("hidden", !isRace);
      if (state.depthView === "curve") depthCurve.render(true);
      else if (state.depthView === "heatmap") heatmap.render(true);
      else syncEquityRaceCharts(true);
    };
  });
  if ($("btnRaceToggleWhale")) {
    $("btnRaceToggleWhale").onclick = () => setRaceIncludeWhale(!state.raceIncludeWhale);
  }
  if ($("btnModalRaceWhale")) {
    $("btnModalRaceWhale").onclick = () => setRaceIncludeWhale(!state.raceIncludeWhale);
  }
  if ($("btnExpandRace")) {
    $("btnExpandRace").onclick = () => openRaceModal();
  }
  if ($("btnCloseRaceModal")) {
    $("btnCloseRaceModal").onclick = () => closeRaceModal();
  }
  if ($("raceModalLegend")) {
    const leg = $("raceModalLegend");
    leg.addEventListener("mouseenter", () => {
      state._raceLegendHover = true;
    });
    leg.addEventListener("mouseleave", () => {
      state._raceLegendHover = false;
      if (!state._raceLegendPointerDown) syncEquityRaceCharts(false);
    });
    leg.addEventListener("pointerdown", () => {
      state._raceLegendPointerDown = true;
    });
    window.addEventListener("pointerup", () => {
      if (state._raceLegendPointerDown) {
        state._raceLegendPointerDown = false;
        if (!state._raceLegendHover) syncEquityRaceCharts(false);
      }
    });
    leg.onclick = (e) => {
      const inspBtn = e.target.closest("[data-race-inspect]");
      if (inspBtn) {
        e.stopPropagation();
        closeRaceModal();
        openDeskDetailModal(Number(inspBtn.dataset.raceInspect));
        return;
      }
      const chip = e.target.closest("[data-race-toggle]");
      if (chip) {
        const acctId = Number(chip.dataset.raceToggle);
        if (sharedRaceHiddenAccounts.has(acctId)) sharedRaceHiddenAccounts.delete(acctId);
        else sharedRaceHiddenAccounts.add(acctId);
        equityRace && (equityRace._dirty = true);
        raceModalChart && (raceModalChart._dirty = true);
        syncEquityRaceCharts(true);
      }
    };
  }

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const tab = btn.dataset.tab;
      $("tabSplit").classList.toggle("hidden", tab !== "split");
      $("tabWire").classList.toggle("hidden", tab !== "wire");
    };
  });

  // Wire Director Console: Rhythm Toggle, Ambient Freq, Script Library, Random Event & Staged Arcs
  if ($("btnArcRhythm")) {
    $("btnArcRhythm").onclick = () => {
      state.arcAutoAdvance = !state.arcAutoAdvance;
      syncDirectorControlsUI();
    };
  }
  if ($("selAmbientFreq")) {
    $("selAmbientFreq").onchange = (e) => {
      const val = Number(e.target.value);
      state.ambientIntervalS = Number.isFinite(val) ? val : 30;
      sendGodCmd({ cmd: "set_ambient_interval", interval_s: state.ambientIntervalS });
    };
  }
  if ($("btnFireScript")) {
    $("btnFireScript").onclick = () => {
      const raw = String($("selDirectorScript")?.value || "");
      const [kind, key] = raw.split(":");
      if (kind === "arc" && key) {
        sendGodCmd({ cmd: "start_event_arc", arc_id: key, auto_advance: state.arcAutoAdvance });
      } else if (kind === "shock" && key) {
        sendGodCmd({ cmd: "inject_shock", preset_id: key });
      }
    };
  }
  if ($("btnRandomEvent")) {
    $("btnRandomEvent").onclick = () => {
      sendGodCmd({ cmd: "trigger_random_event", auto_advance: state.arcAutoAdvance });
    };
  }
  document.querySelectorAll("[data-arc]").forEach((btn) => {
    btn.onclick = () => {
      sendGodCmd({ cmd: "start_event_arc", arc_id: btn.dataset.arc, auto_advance: state.arcAutoAdvance });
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

  // Human Whale Pro Desk: Flexible Qty, Market vs TWAP 8s, Bart Combos, Flatten & Cancel
  if ($("whalePosChip")) {
    $("whalePosChip").onclick = () => openDeskDetailModal(99);
  }
  if ($("whaleQtyPresets")) {
    $("whaleQtyPresets").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-whale-qty]");
      if (!btn) return;
      const q = Number(btn.dataset.whaleQty) || 200;
      if ($("whaleQtyInput")) $("whaleQtyInput").value = String(q);
      $("whaleQtyPresets").querySelectorAll("[data-whale-qty]").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
    });
  }
  if ($("whaleQtyInput")) {
    $("whaleQtyInput").oninput = () => {
      const cur = Number($("whaleQtyInput").value);
      $("whaleQtyPresets")?.querySelectorAll("[data-whale-qty]").forEach((b) => {
        b.classList.toggle("active", Number(b.dataset.whaleQty) === cur);
      });
    };
  }
  if ($("whaleExecMode")) {
    $("whaleExecMode").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-whale-mode]");
      if (!btn) return;
      state.whaleExecMode = btn.dataset.whaleMode === "twap" ? "twap" : "market";
      $("whaleExecMode").querySelectorAll("[data-whale-mode]").forEach((b) => {
        b.classList.toggle("active", b.dataset.whaleMode === state.whaleExecMode);
      });
    });
  }
  const fireWhaleDirection = (side) => {
    const qty = readWhaleOrderQty();
    if (state.whaleExecMode === "twap") {
      sendGodCmd({
        cmd: "human_whale_program",
        mode: side === "buy" ? "twap_buy" : "twap_sell",
        qty,
        slices: 8,
        duration_s: 8.0,
      });
    } else {
      sendGodCmd({ cmd: "human_whale_order", side, qty });
    }
  };
  $("btnWhaleDump").onclick = () => fireWhaleDirection("sell");
  $("btnWhalePump").onclick = () => fireWhaleDirection("buy");
  if ($("btnWhaleFlatten")) {
    $("btnWhaleFlatten").onclick = () => sendGodCmd({ cmd: "human_whale_flatten" });
  }
  if ($("btnWhaleCancel")) {
    $("btnWhaleCancel").onclick = () => sendGodCmd({ cmd: "human_whale_cancel_all" });
  }
  if ($("btnStopWhaleProg")) {
    $("btnStopWhaleProg").onclick = () => sendGodCmd({ cmd: "human_whale_cancel_all" });
  }
  if ($("btnComboPumpDump")) {
    $("btnComboPumpDump").onclick = () => {
      sendGodCmd({ cmd: "human_whale_program", mode: "combo_pump_dump", qty: readWhaleOrderQty() });
    };
  }
  if ($("btnComboDumpPump")) {
    $("btnComboDumpPump").onclick = () => {
      sendGodCmd({ cmd: "human_whale_program", mode: "combo_dump_pump", qty: readWhaleOrderQty() });
    };
  }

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
  if ($("chkReplayAutoPause")) {
    try {
      const saved = localStorage.getItem("swanpit_replay_autopause");
      if (saved === "0") $("chkReplayAutoPause").checked = false;
    } catch (_) {}
    $("chkReplayAutoPause").onchange = (e) => {
      try {
        localStorage.setItem("swanpit_replay_autopause", e.target.checked ? "1" : "0");
      } catch (_) {}
    };
  }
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

  // Bot Feed Filters & Clickable Desk Performance Inspector
  if ($("selSquareFilter")) {
    $("selSquareFilter").onchange = (e) => {
      state.squareFilter = e.target.value || "ALL";
      renderSquareFeed();
    };
  }
  if ($("selThoughtFilter")) {
    $("selThoughtFilter").onchange = (e) => {
      state.thoughtFilter = e.target.value || "ALL";
      renderThoughtFeed();
    };
  }
  if ($("lbViewTabs")) {
    $("lbViewTabs").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-lb-view]");
      if (!btn) return;
      state.lbView = btn.dataset.lbView === "pools" ? "pools" : "ai";
      renderLeaderboard({ forceReorder: true });
    });
  }
  if ($("leaderboardBody")) {
    const lb = $("leaderboardBody");
    lb.addEventListener("mouseenter", () => {
      state._lbHover = true;
    });
    lb.addEventListener("mouseleave", () => {
      state._lbHover = false;
      if (!state._lbPointerDown) renderLeaderboard();
    });
    lb.addEventListener("pointerdown", () => {
      state._lbPointerDown = true;
    });
    window.addEventListener("pointerup", () => {
      if (state._lbPointerDown) {
        state._lbPointerDown = false;
        if (!state._lbHover) renderLeaderboard();
      }
    });
    window.addEventListener("pointercancel", () => {
      state._lbPointerDown = false;
    });
    lb.addEventListener("click", (e) => {
      const tr = e.target.closest("tr[data-inspect-acct]");
      if (tr) openDeskDetailModal(Number(tr.dataset.inspectAcct));
    });
  }
  for (const feedId of ["squareFeed", "thoughtFeed"]) {
    const feedEl = $(feedId);
    if (feedEl) {
      feedEl.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-inspect-agent]");
        if (btn) openDeskDetailModal(btn.dataset.inspectAgent);
      });
    }
  }
  if ($("btnCloseDeskModal")) {
    $("btnCloseDeskModal").onclick = () => closeDeskDetailModal();
  }
  if ($("btnDeskSoloFilter")) {
    $("btnDeskSoloFilter").onclick = () => {
      const d = state.desks.get(state.inspectedDeskAccountId);
      if (d) {
        state.squareFilter = d.agent_id;
        state.thoughtFilter = d.agent_id;
        syncFeedFilterOptions();
        renderSquareFeed();
        renderThoughtFeed();
        // Ensure Truman Split tab is visible so user sees the filtered feeds right away
        document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === "split"));
        $("tabSplit")?.classList.remove("hidden");
        $("tabWire")?.classList.add("hidden");
      }
      closeDeskDetailModal();
    };
  }
  document.querySelectorAll(".desk-tab-btn").forEach((btn) => {
    btn.onclick = () => {
      state.inspectedDeskTab = btn.dataset.deskTab || "thoughts";
      if (state.inspectedDeskAccountId !== null) {
        renderDeskDetailModal(state.inspectedDeskDetail || buildLocalDeskDetail(state.inspectedDeskAccountId));
      }
    };
  });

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
  for (const modalId of ["addTraderModal", "autopsyModal", "deskDetailModal", "histDossierModal", "raceModal"]) {
    const modalEl = $(modalId);
    if (modalEl) {
      modalEl.addEventListener("click", (e) => {
        if (e.target === modalEl) {
          if (modalId === "deskDetailModal") closeDeskDetailModal();
          else if (modalId === "histDossierModal") closeHistDossierModal();
          else if (modalId === "raceModal") closeRaceModal();
          else modalEl.classList.add("hidden");
        }
      });
    }
  }
  window.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if ($("raceModal") && !$("raceModal").classList.contains("hidden")) {
      closeRaceModal();
      return;
    }
    if ($("histDossierModal") && !$("histDossierModal").classList.contains("hidden")) {
      closeHistDossierModal();
      return;
    }
    if ($("deskDetailModal") && !$("deskDetailModal").classList.contains("hidden")) {
      closeDeskDetailModal();
      return;
    }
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
    else if (state.depthView === "heatmap") heatmap.render(true);
    else equityRace?.render(true);
    if (raceModalChart && $("raceModal") && !$("raceModal").classList.contains("hidden")) raceModalChart.render(true);
    if (deskEquityChart && state.inspectedDeskAccountId !== null) deskEquityChart.render(true);
  });
}

// 60fps render loop
function startRenderLoop() {
  function frame() {
    kline.render(false);
    if (state.depthView === "curve") depthCurve.render(false);
    else if (state.depthView === "heatmap") heatmap.render(false);
    else equityRace?.render(false);
    if (raceModalChart && $("raceModal") && !$("raceModal").classList.contains("hidden")) {
      raceModalChart.render(false);
    }
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
}

async function boot() {
  applyDomI18n();
  populateDirectorScripts();
  syncDirectorControlsUI();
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

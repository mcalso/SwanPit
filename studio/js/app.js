import { CumulativeDepthChart, DepthHeatmapChart, KlineChart } from "./charts.js";
import { applyDomI18n, getLang, onLangChange, setLang, t, trArcName, trStageLabel } from "./i18n.js";
import { ReplayController } from "./replay.js";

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
  mode: "live", // live | replay
  depthView: "curve", // curve | heatmap
  ws: null,
  connState: "connecting", // connecting | live | reconnecting | replay
  serverSessionId: null,
  paused: false,
  clockMode: "REALTIME",
  replayPlaying: false,
  lastSpreadBps: 0,
  activeArcs: [],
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

function resetVisualState() {
  initDeskMap();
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
        : `<button class="chip chip-green" data-arc-next="${data.arc_id}">${nextLbl} ▶</button>`;
      const cancelLbl = resolved ? t("arcClose") : t("arcHold");
      return `<div class="arc-bar ${resolved ? "arc-resolved" : ""}">
        <span class="arc-status">${statusText}</span>
        <div class="arc-actions">
          ${nextBtn}
          <button class="chip" data-arc-cancel="${data.arc_id}">${cancelLbl}</button>
        </div>
      </div>`;
    })
    .join("");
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
  $("btnClockPause").textContent = t(state.paused ? "btnResume" : "btnPause");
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

  asksEl.innerHTML = askRows
    .map(([p, q, c]) => {
      const pct = Math.min(100, (c / maxCum) * 100).toFixed(1);
      return `<div class="book-row"><div class="book-bar book-bar-ask" style="width:${pct}%"></div><span class="down">${p.toFixed(2)}</span><span>${q.toFixed(1)}</span><span class="muted">${c.toFixed(1)}</span></div>`;
    })
    .join("");

  bidsEl.innerHTML = bidRows
    .map(([p, q, c]) => {
      const pct = Math.min(100, (c / maxCum) * 100).toFixed(1);
      return `<div class="book-row"><div class="book-bar book-bar-bid" style="width:${pct}%"></div><span class="up">${p.toFixed(2)}</span><span>${q.toFixed(1)}</span><span class="muted">${c.toFixed(1)}</span></div>`;
    })
    .join("");

  const mid = snap.mid_price || snap.mark_price || 0;
  state.lastSpreadBps = snap.spread_bps || 0;
  $("bookMidPrice").textContent = `$${mid.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  $("bookSpreadMid").textContent = `${t("spreadLabel")} ${state.lastSpreadBps.toFixed(2)} bps`;
  const obi = snap.obi || 0;
  const obiEl = $("obiBadge");
  obiEl.textContent = `OBI ${obi >= 0 ? "+" : ""}${obi.toFixed(2)}`;
  obiEl.className = `badge mono ${obi >= 0 ? "up" : "down"}`;
}

function ensureDeskEntry(d) {
  if (!d || !d.account_id) return null;
  const existing = state.desks.get(d.account_id);
  if (existing) return existing;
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
      return `<tr class="${r.eliminated ? "eliminated" : ""}">
        <td>${customMark}${r.agent_id}</td>
        <td><span class="tier-tag">T${r.tier}</span></td>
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
  card.className = `feed-card ${cls}`;
  card.innerHTML = `<div class="card-meta"><span class="card-author">${tag}</span><span>${formatSimTime(tsNs)}</span></div><div class="card-body"></div>`;
  card.querySelector(".card-body").textContent = text;
  prependLimited($("tabWire"), card, 80);
}

function ingestEvent(type, data, isFastForward = false) {
  if (!data) return;
  // Auto-reset entire Studio UI when swanpit-exchange restarts (sim_ts_ns jumps backwards)
  if (
    !isFastForward &&
    state.mode === "live" &&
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
    if (data.clock_mode) $("clockModePill").textContent = data.clock_mode.toUpperCase();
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
    for (const p of data.recent_posts || []) ingestEvent("square_post", p, true);
    for (const th of data.recent_thoughts || []) ingestEvent("agent_thought", th, true);
    if (Array.isArray(data.active_arcs)) {
      state.activeArcs = data.active_arcs;
      renderEventArcs(state.activeArcs);
    }
    for (const w of data.recent_wires || []) ingestEvent("wire_bulletin", w, true);
    return;
  }

  if (type === "desk_added") {
    ensureDeskEntry(data);
    renderLeaderboard();
    return;
  }

  if (type === "add_ai_traders_batch_ack") {
    const fb = $("batchFeedback");
    if (!fb) return;
    fb.classList.remove("hidden", "ok", "err");
    const added = Array.isArray(data.added) ? data.added : [];
    const errors = Array.isArray(data.errors) ? data.errors : [];
    for (const item of added) {
      if (item.desk) ensureDeskEntry(item.desk);
    }
    if (added.length) renderLeaderboard();
    if (data.ok && added.length) {
      fb.classList.add("ok");
      const names = added.map((a) => `${a.desk.agent_id}(#${a.desk.account_id})`).join("、");
      const errNote = errors.length ? ` | 跳过 ${errors.length}: ${errors.join("; ")}` : "";
      fb.textContent = `✓ ${t("msgBatchLaunched")} ${added.length} (${names})${errNote}`;
      if ($("trBatchApiKey")) $("trBatchApiKey").value = "";
    } else {
      fb.classList.add("err");
      fb.textContent = `⚠ ${data.error || errors.join("; ") || "Batch launch failed"}`;
    }
    return;
  }

  if (type === "add_ai_trader_ack") {
    const fb = $("addTraderFeedback");
    if (!fb) return;
    fb.classList.remove("hidden", "ok", "err");
    if (data.ok && data.desk) {
      ensureDeskEntry(data.desk);
      renderLeaderboard();
      fb.classList.add("ok");
      const key = data.broker_api_key || "";
      fb.innerHTML = `<span>✓ ${t("msgJoinedPrefix")} <b>${data.desk.agent_id}</b> (Acct #${data.desk.account_id}, T${data.desk.tier}) · ${t("msgBrokerKey")} <code>${key.slice(0, 18)}…</code></span><button type="button" class="chip chip-green" id="btnCopyBrokerKey">${t("btnCopyKey")}</button>`;
      const copyBtn = $("btnCopyBrokerKey");
      if (copyBtn) {
        copyBtn.onclick = () => {
          navigator.clipboard?.writeText(key);
          copyBtn.textContent = t("btnCopied");
        };
      }
      $("trName").value = nextCustomTraderName();
      $("trApiKey").value = "";
    } else {
      fb.classList.add("err");
      fb.textContent = `⚠ ${data.error || "Failed to add trader"}`;
    }
    return;
  }

  if (type === "book_l2") {
    const mark = data.mark_price || data.mid_price || 0;
    kline.onMarkPrice(data.sim_ts_ns, mark);
    depthCurve.onBookSnapshot(data);
    heatmap.onBookSnapshot(data);
    if (!isFastForward) renderBook(data);

    $("kpiMark").textContent = `$${mark.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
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
      $("ohlcReadout").textContent = `O ${c.open.toFixed(1)} H ${c.high.toFixed(1)} L ${c.low.toFixed(1)} C ${c.close.toFixed(1)}`;
    }
    $("tradeCountBadge").textContent = `${state.tradeCount} ${t("fillsSuffix")}`;
    if (!isFastForward) {
      const row = document.createElement("div");
      const cls = data.side === "buy" ? "up" : "down";
      row.className = "tape-row";
      row.innerHTML = `<span class="muted">${formatSimTime(data.sim_ts_ns)}</span><span class="${cls}">${data.price.toFixed(2)}</span><span>${data.qty.toFixed(2)}</span><span class="${cls}">${data.side === "buy" ? t("sideBuy") : t("sideSell")}</span>`;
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
    row.innerHTML = `<span>${formatSimTime(data.sim_ts_ns)}</span><span>LIQ ${data.agent_id} ${data.qty.toFixed(1)} @ $${data.exec_price.toFixed(1)} (BS +$${(data.backstop_absorbed_usd || 0).toFixed(0)})</span>`;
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
    row.innerHTML = `<span>${formatSimTime(data.sim_ts_ns)}</span><span>GUARD ${data.agent_id} (${data.reason}) ${(data.latency_us || 0).toFixed(2)}μs</span>`;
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
    card.innerHTML = `<div class="card-meta"><span class="card-author">${data.author}</span><span class="${sCls}">${sent >= 0 ? "+" : ""}${sent.toFixed(2)} · ${formatSimTime(data.sim_ts_ns)}</span></div><div class="card-body"></div>`;
    card.querySelector(".card-body").textContent = data.social_post || "";
    prependLimited($("squareFeed"), card, 50);
    return;
  }

  if (type === "agent_thought") {
    state.thoughtCount += 1;
    $("thoughtCount").textContent = String(state.thoughtCount);
    const card = document.createElement("div");
    card.className = "feed-card thought-card";
    const actTag = `${(data.action_type || "hold").toUpperCase()} ${(data.side || "").toUpperCase()}`.trim();
    card.innerHTML = `<div class="card-meta"><span class="card-author">${data.agent_id} <span class="violet">[${actTag}]</span></span><span>${data.trigger || ""} · ${formatSimTime(data.sim_ts_ns)}</span></div><div class="card-body"></div>`;
    card.querySelector(".card-body").textContent = data.thought || "";
    prependLimited($("thoughtFeed"), card, 50);
    return;
  }

  if (type === "deception_highlight") {
    state.deceptionCount += 1;
    $("deceptionBadge").textContent = `${state.deceptionCount} ${t("deceptionsSuffix")}`;
    const card = document.createElement("div");
    card.className = "feed-card deception-card";
    card.innerHTML = `<div class="card-meta"><span class="card-author warn">⚡ TWO-FACED DECEPTION: ${data.agent_id}</span><span>ACTUAL ${(data.actual_side || "").toUpperCase()}</span></div><div class="card-body"></div>`;
    card.querySelector(".card-body").textContent = `THOUGHT: ${data.private_thought}  |  PUBLIC POST: "${data.public_post}"`;
    prependLimited($("thoughtFeed"), card, 50);
    return;
  }

  if (type === "telemetry") {
    const bs = data.backstop_total_usd || 0;
    $("kpiBackstop").textContent = `$${bs.toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
    if (data.llm_cost) {
      const actual = Number(data.llm_cost.actual_cost_usd || 0);
      const proj = Number(data.llm_cost.projected_deepseek_usd || 0);
      if (actual > 0) {
        const rmb = Number(data.llm_cost.actual_cost_rmb || actual * 7.2);
        $("kpiCost").textContent = getLang() === "zh" ? `¥${rmb.toFixed(3)}` : `$${actual.toFixed(4)}`;
      } else {
        $("kpiCost").textContent = `$${proj.toFixed(4)}`;
      }
    }
    return;
  }

  if (type === "autopsy") {
    showAutopsyModal(data.markdown || JSON.stringify(data, null, 2));
  }
}

// ---------------- WebSocket Connection ----------------

function connectLiveWS() {
  if (state.mode !== "live") return;
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const url = `${proto}//${location.host}/ws`;
  const ws = new WebSocket(url);
  state.ws = ws;

  ws.onopen = async () => {
    const wasReconnecting = state.connState === "reconnecting";
    state.connState = "live";
    const pill = $("connPill");
    pill.textContent = t("connLive");
    pill.className = "pill pill-live";
    if (wasReconnecting) {
      try {
        const h = await (await fetch("/api/health", { cache: "no-store" })).json();
        if (h.session_id && state.serverSessionId && h.session_id !== state.serverSessionId) {
          state.serverSessionId = h.session_id;
          resetVisualState();
        } else if (h.session_id) {
          state.serverSessionId = h.session_id;
        }
      } catch (_) {}
    }
  };

  ws.onmessage = (evt) => {
    if (state.mode !== "live") return;
    try {
      const msg = JSON.parse(evt.data);
      ingestEvent(msg.type, msg.data !== undefined ? msg.data : msg, false);
    } catch (_) {}
  };

  ws.onclose = () => {
    if (state.mode === "live") {
      state.connState = "reconnecting";
      const pill = $("connPill");
      pill.textContent = t("connReconnecting");
      pill.className = "pill pill-warn";
      setTimeout(() => {
        if (state.mode === "live") connectLiveWS();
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
  onReset: () => resetVisualState(),
  onEvent: (type, data, isFF) => ingestEvent(type, data, isFF),
  onStatus: ({ playing, ratio, elapsedSec, durationSec }) => {
    state.replayPlaying = playing;
    $("btnReplayPlay").textContent = t(playing ? "btnPause" : "btnPlay");
    $("replayScrubber").value = String(Math.round(ratio * 1000));
    $("replayTimeLabel").textContent = `${elapsedSec.toFixed(1)}s / ${durationSec.toFixed(1)}s`;
    if (replayCtrl.bundle && replayCtrl.bundle.events.length) {
      // Refresh latest visible book after scrubbing
      for (let i = Math.min(replayCtrl.cursor - 1, replayCtrl.bundle.events.length - 1); i >= 0; i--) {
        if (replayCtrl.bundle.events[i].type === "book_l2") {
          renderBook(replayCtrl.bundle.events[i].data);
          break;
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
        `<option value="${r.id}">${r.id} (${(r.size_bytes / 1024).toFixed(0)} KB${r.has_cognitive_track ? " + AI" : ""})</option>`
    )
    .join("");
  if (autoLoadFirst) {
    await loadSelectedReplay(true);
  }
}

async function loadSelectedReplay(autoPlay = false) {
  const file = $("selReplayFile").value;
  if (!file) return;
  const bundle = await replayCtrl.loadReplay(file);
  state.latestReplayAutopsy = bundle.autopsy || null;
  $("replayHashPill").textContent = `CFG ${bundle.header.config_hash.slice(0, 10)}`;

  // Render timeline event markers
  const markersEl = $("scrubberMarkers");
  const base = bundle.base_ts_ns;
  const span = Math.max(1, bundle.end_ts_ns - base);
  markersEl.innerHTML = (bundle.markers || [])
    .map((m) => {
      const pct = Math.max(0, Math.min(100, ((m.sim_ts_ns - base) / span) * 100));
      return `<span class="scrub-pin ${m.kind}" style="left:${pct.toFixed(2)}%" title="${m.label}"></span>`;
    })
    .join("");

  if (autoPlay) replayCtrl.play();
}

function switchMode(newMode) {
  state.mode = newMode;
  $("btnModeLive").classList.toggle("active", newMode === "live");
  $("btnModeReplay").classList.toggle("active", newMode === "replay");
  $("liveConsoleView").classList.toggle("hidden", newMode !== "live");
  $("replayConsoleView").classList.toggle("hidden", newMode !== "replay");
  if ($("btnAddTrader")) $("btnAddTrader").classList.toggle("hidden", newMode !== "live");

  if (newMode === "replay") {
    if (state.ws) {
      state.ws.close();
      state.ws = null;
    }
    state.connState = "replay";
    $("connPill").textContent = t("connReplay");
    $("connPill").className = "pill pill-neutral";
    $("clockModePill").textContent = t("clockDeterministic");
    resetVisualState();
    populateReplaySelector(true);
  } else {
    state.connState = "connecting";
    replayCtrl.pause();
    resetVisualState();
    connectLiveWS();
  }
}

// ---------------- Add Live AI Trader Modal ----------------

function nextCustomTraderName() {
  const existing = new Set(Array.from(state.desks.values()).map((d) => d.agent_id));
  let idx = 1;
  while (existing.has(`Custom-AI-${idx}`)) idx += 1;
  return `Custom-AI-${idx}`;
}

function applyTraderPreset(styleKey, resetName = false) {
  const p = TRADER_STYLE_PRESETS[styleKey] || TRADER_STYLE_PRESETS.balanced;
  document.querySelectorAll("[data-style-preset]").forEach((b) => {
    b.classList.toggle("active", b.dataset.stylePreset === styleKey);
    b.classList.toggle("chip-mm", b.dataset.stylePreset === styleKey);
  });
  if (resetName) $("trName").value = nextCustomTraderName();
  $("trCapital").value = String(p.capital);
  $("trLeverage").value = String(p.leverage);
  $("trTier").value = p.tier;
  $("trStyle").value = p.style;
  $("trBio").value = getLang() === "zh" ? p.bioZh : p.bioEn;
  $("trAllowSquare").checked = p.allowSquare;
}

function resetAddTraderForm() {
  $("trName").value = nextCustomTraderName();
  $("trProvider").value = "demo";
  $("trModel").value = PROVIDER_DEFAULT_MODELS.demo;
  $("trApiKey").value = "";
  $("trBaseUrl").value = "";
  if ($("trBudgetRmb")) $("trBudgetRmb").value = "20";
  applyTraderPreset("balanced", false);
  const fb = $("addTraderFeedback");
  if (fb) fb.classList.add("hidden");
}

function defaultBatchTemplate(provider = "demo") {
  const isDs = provider === "deepseek";
  return JSON.stringify(
    {
      defaults: {
        model_provider: isDs ? "deepseek" : "demo",
        model_name: isDs ? "deepseek-chat" : "demo-v1",
        budget_rmb: 20,
        lang: getLang(),
        allow_square_posts: true,
      },
      bots: [
        {
          agent_id: isDs ? "DS-波段猎手" : "波段猎手",
          initial_balance_usd: 600000,
          max_leverage: 5,
          tier: 2,
          strategy_style: "balanced",
          personality_bio:
            "纪律严明的波段交易员，不要长期空仓观望；只要 |OFI| > 0.35 或有突发黑天鹅/利好快讯，就按 25%~40% 仓位主动开仓并配微秒止损。",
        },
        {
          agent_id: isDs ? "DS-逆势抄底王" : "逆势抄底王",
          initial_balance_usd: 1000000,
          max_leverage: 4,
          tier: 1,
          strategy_style: "contrarian",
          personality_bio: "逆势抄底基金，专在盘口深度蒸发超过 30% 或恐慌踩踏时在下方分批限价接血筹。",
        },
        {
          agent_id: isDs ? "DS-顺势追风" : "顺势追风",
          initial_balance_usd: 350000,
          max_leverage: 10,
          tier: 2,
          strategy_style: "momentum",
          personality_bio: "激进短线追涨杀跌交易员，顺着强 OFI 与突发快讯重仓追单并在广场喊单。",
        },
        {
          agent_id: isDs ? "DS-15x散户" : "情绪15x散户",
          initial_balance_usd: 150000,
          max_leverage: 15,
          tier: 3,
          strategy_style: "momentum",
          personality_bio: "无电报的高杠杆情绪散户，只看交易大厅广场和盘口，极易受喊单情绪带动。",
        },
      ],
    },
    null,
    2
  );
}

function switchTraderModalTab(tab) {
  document.querySelectorAll("[data-trader-tab]").forEach((b) => {
    b.classList.toggle("active", b.dataset.traderTab === tab);
  });
  $("addTraderForm").classList.toggle("hidden", tab !== "single");
  $("batchTradersPane").classList.toggle("hidden", tab !== "batch");
  if ($("btnResetTraderForm")) $("btnResetTraderForm").classList.toggle("hidden", tab !== "single");
}

function openAddTraderModal() {
  resetAddTraderForm();
  if ($("trBatchJson") && !$("trBatchJson").value.trim()) {
    $("trBatchJson").value = defaultBatchTemplate("demo");
  }
  if ($("batchFeedback")) $("batchFeedback").classList.add("hidden");
  switchTraderModalTab("single");
  $("addTraderModal").classList.remove("hidden");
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
  $("btnModeReplay").onclick = () => switchMode("replay");

  document.querySelectorAll(".tf-btn[data-tf]").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll(".tf-btn[data-tf]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      kline.setTimeframe(Number(btn.dataset.tf));
      const c = kline.latestCandle();
      if (c) {
        $("ohlcReadout").textContent = `O ${c.open.toFixed(1)} H ${c.high.toFixed(1)} L ${c.low.toFixed(1)} C ${c.close.toFixed(1)}`;
      }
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
    $("btnClockPause").textContent = t(state.paused ? "btnResume" : "btnPause");
    sendGodCmd({ cmd: "clock_control", action: state.paused ? "pause" : "resume" });
  };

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

  // Add Live AI Trader Modal wiring
  if ($("btnAddTrader")) {
    $("btnAddTrader").onclick = () => {
      if (state.mode !== "live") return;
      openAddTraderModal();
    };
  }
  if ($("btnCloseAddTrader")) {
    $("btnCloseAddTrader").onclick = () => $("addTraderModal").classList.add("hidden");
  }
  if ($("btnCancelAddTrader")) {
    $("btnCancelAddTrader").onclick = () => $("addTraderModal").classList.add("hidden");
  }
  if ($("btnCancelBatch")) {
    $("btnCancelBatch").onclick = () => $("addTraderModal").classList.add("hidden");
  }
  document.querySelectorAll("[data-trader-tab]").forEach((btn) => {
    btn.onclick = () => switchTraderModalTab(btn.dataset.traderTab);
  });
  if ($("btnLoadDsSquad")) {
    $("btnLoadDsSquad").onclick = () => {
      $("trBatchJson").value = defaultBatchTemplate("deepseek");
    };
  }
  if ($("trBatchFile")) {
    $("trBatchFile").onchange = async (e) => {
      const f = e.target.files?.[0];
      if (!f) return;
      try {
        $("trBatchJson").value = await f.text();
      } catch (_) {}
      e.target.value = "";
    };
  }
  if ($("btnDownloadTemplate")) {
    $("btnDownloadTemplate").onclick = () => {
      const txt = $("trBatchJson").value.trim() || defaultBatchTemplate("deepseek");
      const blob = new Blob([txt], { type: "application/json;charset=utf-8" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = "bots.local.json";
      a.click();
    };
  }
  if ($("btnLaunchBatch")) {
    $("btnLaunchBatch").onclick = () => {
      const fb = $("batchFeedback");
      if (state.mode !== "live" || !state.ws || state.ws.readyState !== WebSocket.OPEN) {
        fb.classList.remove("hidden", "ok");
        fb.classList.add("err");
        fb.textContent = t("msgLiveOnly");
        return;
      }
      const rawJson = $("trBatchJson").value.trim();
      try {
        JSON.parse(rawJson);
      } catch (err) {
        fb.classList.remove("hidden", "ok");
        fb.classList.add("err");
        fb.textContent = `⚠ JSON 格式错误: ${err.message}`;
        return;
      }
      sendGodCmd({
        cmd: "add_ai_traders_batch",
        config_json: rawJson,
        shared_api_key: $("trBatchApiKey")?.value.trim() || "",
      });
    };
  }
  if ($("btnResetTraderForm")) {
    $("btnResetTraderForm").onclick = () => resetAddTraderForm();
  }
  document.querySelectorAll("[data-style-preset]").forEach((btn) => {
    btn.onclick = () => applyTraderPreset(btn.dataset.stylePreset, false);
  });
  if ($("trStyle")) {
    $("trStyle").onchange = (e) => {
      const p = TRADER_STYLE_PRESETS[e.target.value];
      if (p) {
        $("trBio").value = getLang() === "zh" ? p.bioZh : p.bioEn;
        document.querySelectorAll("[data-style-preset]").forEach((b) => {
          const hit = b.dataset.stylePreset === e.target.value;
          b.classList.toggle("active", hit);
          b.classList.toggle("chip-mm", hit);
        });
      }
    };
  }
  if ($("trProvider")) {
    $("trProvider").onchange = (e) => {
      const prov = e.target.value;
      $("trModel").value = PROVIDER_DEFAULT_MODELS[prov] || "demo-v1";
    };
  }
  if ($("addTraderForm")) {
    $("addTraderForm").onsubmit = (e) => {
      e.preventDefault();
      if (state.mode !== "live" || !state.ws || state.ws.readyState !== WebSocket.OPEN) {
        const fb = $("addTraderFeedback");
        fb.classList.remove("hidden", "ok");
        fb.classList.add("err");
        fb.textContent = t("msgLiveOnly");
        return;
      }
      sendGodCmd({
        cmd: "add_ai_trader",
        agent_id: $("trName").value.trim(),
        initial_balance_usd: Number($("trCapital").value) || 500000,
        max_leverage: Number($("trLeverage").value) || 5,
        tier: Number($("trTier").value) || 2,
        strategy_style: $("trStyle").value || "balanced",
        model_provider: $("trProvider").value || "demo",
        model_name: $("trModel").value.trim(),
        api_key: $("trApiKey").value.trim(),
        base_url: $("trBaseUrl").value.trim(),
        budget_rmb: Number($("trBudgetRmb")?.value) || 20,
        lang: getLang(),
        personality_bio: $("trBio").value.trim(),
        allow_square_posts: $("trAllowSquare").checked,
      });
    };
  }

  // Autopsy Modal
  $("btnAutopsy").onclick = () => {
    if (state.mode === "live" && state.ws && state.ws.readyState === WebSocket.OPEN) {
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
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "swanpit_crash_autopsy.md";
    a.click();
  };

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
      switchMode("replay");
      return;
    }
  } catch (_) {}

  connectLiveWS();
  populateReplaySelector(false);
}

boot();

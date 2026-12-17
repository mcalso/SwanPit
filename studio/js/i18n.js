/**
 * SwanPit Studio Bilingual Localization (EN / 中文)
 * Zero-dependency reactive i18n with localStorage persistence.
 */

const STORAGE_KEY = "swanpit_studio_lang";

const DICT = {
  en: {
    pageTitle: "SwanPit Studio — Black Swan Microstructure & Cognitive Swarm Theatre",
    modeLive: "LIVE THEATRE",
    modeReplay: "REPLAY PLAYER",
    connConnecting: "CONNECTING",
    connLive: "LIVE IPC",
    connReconnecting: "RECONNECTING",
    connReplay: "REPLAY MODE",
    clockRealtime: "REALTIME",
    clockBarrier: "ELASTIC BARRIER",
    clockDeterministic: "DETERMINISTIC",

    kpiMark: "MARK PRICE",
    kpiSpread: "SPREAD",
    kpiOfi: "OFI (1S)",
    kpiEvap: "LIQ EVAP",
    kpiBackstop: "BACKSTOP",
    kpiClock: "SIM CLOCK",
    kpiCost: "LLM COST",
    btnAddTrader: "+ ADD AI",
    btnAutopsy: "CRASH AUTOPSY",

    hdrBook: "L2 ORDER BOOK",
    colPrice: "PRICE",
    colSize: "SIZE",
    colTotal: "TOTAL",
    spreadLabel: "SPREAD",
    hdrTape: "EXECUTION & LIQUIDATION TAPE",
    fillsSuffix: "FILLS",
    sideBuy: "BUY",
    sideSell: "SELL",

    hdrKline: "K-LINE",
    btnFit: "FIT",
    zoomTooltip: "Scroll wheel to zoom at cursor · Drag chart to pan · Drag right price axis to scale Y · Double-click to fit",
    legendTooltip: "Click any badge to toggle overlay on/off",
    legMark: "■ MARK",
    legWire: "│ WIRE",
    legLiq: "▼ LIQ",
    legGuard: "◆ GUARD",
    btnJumpLive: "→ LIVE",

    hdrDepth: "MARKET DEPTH",
    btnDepthCurve: "DEPTH CURVE",
    btnHeatmap: "HEATMAP",
    peakEvapPrefix: "PEAK EVAP",

    hdrInjector: "BLACK SWAN WIRE INJECTOR",
    hdrInjectorSub: "(TRUMAN ANONYMIZED · STAGED ARCS)",
    arcCustodianHalt: "Custodian Halt",
    arcCustodianHaltTip: "Stage 1: Halt → Stage 2: Audit (12s) → Stage 3: Withdrawals Resumed (24s)",
    arcStablecoinDepeg: "Stablecoin Depeg",
    arcStablecoinDepegTip: "Stage 1: Depeg $0.91 → Stage 2: Backstop (12s) → Stage 3: Peg Restored (24s)",
    arcBridgeExploit: "Bridge Exploit",
    arcBridgeExploitTip: "Stage 1: Exploit → Stage 2: Contained (12s) → Stage 3: Funds Recovered (24s)",
    presetWithdrawalsResumed: "Withdrawals Resumed",
    presetWithdrawalsResumedTip: "Immediately announce withdrawals resumed",
    presetEtfApproved: "ETF Approved",
    shockPlaceholder: "Type custom breaking financial wire headline...",
    btnInjectWire: "INJECT WIRE",
    arcStage: "STAGE",
    arcHold: "HOLD ×",
    arcClose: "CLOSE ×",

    hdrControls: "HUMAN WHALE & ENGINE CONTROL",
    btnDump80: "DUMP 200",
    btnNuke180: "NUKE 500",
    btnPump80: "PUMP 200",
    btnPause: "PAUSE",
    btnResume: "RESUME",
    btnBarrier: "BARRIER",
    btnRealtime: "REALTIME",
    btnBarrierTip: "Toggle Realtime vs Elastic Barrier clock mode",
    mmOverrideLabel: "MM OVERRIDE:",
    mmNormal: "NORMAL",
    mmWiden: "WIDEN",
    mmPullBids: "PULL BIDS",
    mmPullAll: "PULL ALL",

    hdrReplayBar: "DETERMINISTIC .SWANREPLAY",
    btnLoad: "LOAD",
    btnPlay: "PLAY",
    btnReset: "RESET",

    hdrLeaderboard: "DESK SURVIVAL & PNL LEADERBOARD",
    liqsSuffix: "LIQS",
    thDesk: "DESK",
    thTier: "T",
    thPos: "POS",
    thEquity: "EQUITY",
    thPnl: "PNL",
    thStatus: "ST",
    stAlive: "LIVE",
    stDead: "LIQ",

    tabTrumanSplit: "TRUMAN SPLIT",
    tabWireLog: "WIRE & RISK LOG",
    deceptionsSuffix: "DECEPTIONS",
    hdrSquare: "MARKET SQUARE",
    hdrSquareSub: "(PUBLIC FLOOR CHAT)",
    sentPrefix: "SENT",
    hdrMonologue: "PRIVATE INNER MONOLOGUE",
    hdrMonologueSub: "(GOD VIEW — ISOLATED)",

    modalAutopsyTitle: "CRASH AUTOPSY REPORT",
    btnCopyMd: "COPY MD",
    btnCopied: "COPIED ✓",
    btnDownloadMd: "DOWNLOAD .MD",
    btnClose: "CLOSE",

    // Add Live AI Trader Modal
    modalAddTraderTitle: "ADD LIVE AI TRADER TO MARKET",
    btnResetDefaults: "RESET DEFAULTS",
    lblQuickPreset: "STYLE PRESET:",
    styleBalanced: "Balanced (Default)",
    styleMomentum: "Momentum",
    styleContrarian: "Contrarian",
    stylePredator: "Predator",
    styleCautious: "Cautious",
    lblAgentName: "TRADER NAME",
    lblCapital: "INITIAL CAPITAL (USD)",
    lblLeverage: "MAX LEVERAGE (1x–15x)",
    lblTier: "INFO ACCESS TIER",
    optTier1: "T1 · Institutional (0ms Real-Time Wire)",
    optTier2: "T2 · Active Desk (1.5s Delayed Wire)",
    optTier3: "T3 · Retail (No Wire · Floor Chat & Book Only)",
    lblStyle: "TRADING PERSONALITY",
    optStyleBalanced: "Balanced Swing (Discipline + Guardrails)",
    optStyleMomentum: "Momentum Chaser (Trend & Catalysts)",
    optStyleContrarian: "Contrarian Dip-Buyer (Fade Panic/Euphoria)",
    optStylePredator: "Aggressive Predator (Hunt Stops & Vacuum)",
    optStyleCautious: "Cautious Risk Manager (Low Drawdown)",
    lblProvider: "AI MODEL PROVIDER",
    optProvDemo: "Built-in Cognitive Engine (Free · 0ms)",
    lblModelName: "MODEL NAME",
    lblApiKey: "LLM API KEY (OPTIONAL · MEMORY ONLY)",
    phApiKey: "Leave blank for built-in / server env key...",
    lblBaseUrl: "CUSTOM BASE URL (OPTIONAL)",
    phBaseUrl: "Default endpoint (e.g. https://api.deepseek.com)",
    lblBudgetRmb: "PER-BOT BUDGET CAP (¥ RMB)",
    lblBio: "INVESTMENT PERSONALITY & STRATEGY BIO",
    lblAllowSquare: "Allow posting public messages to Market Square floor chat",
    lblBrokerNote: "Auto-issues an isolated Broker API_KEY & live exchange account.",
    btnCancel: "CANCEL",
    btnJoinMarket: "JOIN LIVE MARKET",
    msgJoinedPrefix: "Joined live market:",
    msgBrokerKey: "Broker Key:",
    btnCopyKey: "COPY KEY",
    msgLiveOnly: "Switch to LIVE THEATRE mode to add live AI traders.",
    tabSingleBot: "SINGLE",
    tabBatchBots: "BATCH JSON",
    btnImportJson: "IMPORT .JSON",
    btnDownloadTpl: "DOWNLOAD TEMPLATE",
    btnPresetDsSquad: "4-Bot DeepSeek Squad",
    lblAutoConfigHint: "Auto-load on start: config/bots.local.json",
    lblSharedApiKey: "SHARED LLM API KEY (OPTIONAL · APPLIED TO ALL BOTS)",
    phSharedApiKey: "Paste DeepSeek / OpenAI key once for all bots (memory only)...",
    lblBatchJson: "BOT ROSTER JSON (DEFAULTS + BOTS ARRAY)",
    lblBatchIsolationNote: "Same API key = zero shared chat; each bot runs isolated with its own ¥20 cap.",
    btnLaunchBatch: "LAUNCH ALL BOTS",
    msgBatchLaunched: "Batch launched:",

    // Canvas labels
    canvasWaitFills: "Waiting for endogenous fills from swanpit-exchange...",
    canvasWaitDepth: "Waiting for L2 order book depth...",
    canvasBidVacuum: "⚠ BID VACUUM (0 DEPTH)",
    canvasAskVacuum: "⚠ ASK VACUUM (0 DEPTH)",
    canvasBids: "BIDS",
    canvasAsks: "ASKS",
    canvasLots: "lots",
    canvasMid: "MID",
    canvasLiqEvap: "⚡ LIQUIDITY EVAPORATED",
    canvasBid: "BID",
    canvasAsk: "ASK",
    canvasCum: "Cum",
    wireShockTag: "SHOCK",
    wireAuditTag: "AUDIT",
    wireResumeTag: "RESUME",
    wireTag: "WIRE",
  },

  zh: {
    pageTitle: "SwanPit Studio — 黑天鹅微结构与认知蜂群剧场",
    modeLive: "实时剧场",
    modeReplay: "录像回放",
    connConnecting: "连接中",
    connLive: "实时直连",
    connReconnecting: "重连中",
    connReplay: "回放模式",
    clockRealtime: "实时时钟",
    clockBarrier: "弹性屏障",
    clockDeterministic: "确定性回放",

    kpiMark: "标记价格",
    kpiSpread: "买卖点差",
    kpiOfi: "订单流失衡",
    kpiEvap: "深度蒸发",
    kpiBackstop: "兜底池损",
    kpiClock: "模拟时钟",
    kpiCost: "模型花费",
    btnAddTrader: "+ 加入 AI",
    btnAutopsy: "闪崩复盘",

    hdrBook: "L2 盘口深度",
    colPrice: "价格",
    colSize: "挂单量",
    colTotal: "累计",
    spreadLabel: "点差",
    hdrTape: "成交与强平流水",
    fillsSuffix: "笔成交",
    sideBuy: "买",
    sideSell: "卖",

    hdrKline: "K 线",
    btnFit: "自适应",
    zoomTooltip: "滚轮以鼠标位置为中心缩放 · 左键拖拽平移 · 拖动右侧价格轴缩放纵轴 · 双击重置自适应",
    legendTooltip: "点击任意图例可一键显示/隐藏对应叠加层",
    legMark: "■ 标记价",
    legWire: "│ 电讯",
    legLiq: "▼ 强平",
    legGuard: "◆ 哨兵",
    btnJumpLive: "→ 回到最新",

    hdrDepth: "盘口深度图",
    btnDepthCurve: "深度曲线",
    btnHeatmap: "热力图",
    peakEvapPrefix: "峰值蒸发",

    hdrInjector: "黑天鹅快讯注入",
    hdrInjectorSub: "(楚门匿名 · 三阶段剧本)",
    arcCustodianHalt: "托管商暂停提币",
    arcCustodianHaltTip: "阶段1 暂停提币 → 阶段2 审计进展(12s) → 阶段3 恢复提币(24s)",
    arcStablecoinDepeg: "稳定币脱锚",
    arcStablecoinDepegTip: "阶段1 脱锚 $0.91 → 阶段2 流动性托底(12s) → 阶段3 恢复锚定(24s)",
    arcBridgeExploit: "跨链桥被盗",
    arcBridgeExploitTip: "阶段1 黑客攻击 → 阶段2 路由冻结(12s) → 阶段3 资金追回(24s)",
    presetWithdrawalsResumed: "恢复提币",
    presetWithdrawalsResumedTip: "立即宣布托管商正式恢复全部提币",
    presetEtfApproved: "ETF 获批",
    shockPlaceholder: "输入自定义突发金融快讯标题（中英文均可）...",
    btnInjectWire: "注入快讯",
    arcStage: "阶段",
    arcHold: "保持现状 ×",
    arcClose: "关闭 ×",

    hdrControls: "巨鲸下场与引擎控制",
    btnDump80: "砸盘 200",
    btnNuke180: "核弹砸 500",
    btnPump80: "拉盘 200",
    btnPause: "暂停",
    btnResume: "继续",
    btnBarrier: "屏障模式",
    btnRealtime: "实时模式",
    btnBarrierTip: "切换实时剧场时钟 vs 弹性屏障时钟（等 AI 思考完再推进撮合）",
    mmOverrideLabel: "做市商接管:",
    mmNormal: "正常",
    mmWiden: "拉宽",
    mmPullBids: "撤买单",
    mmPullAll: "全撤",

    hdrReplayBar: "确定性录像回放",
    btnLoad: "加载",
    btnPlay: "播放",
    btnReset: "重置",

    hdrLeaderboard: "交易台存活与盈亏榜",
    liqsSuffix: "次强平",
    thDesk: "交易台",
    thTier: "级",
    thPos: "持仓",
    thEquity: "权益",
    thPnl: "盈亏",
    thStatus: "状态",
    stAlive: "存活",
    stDead: "爆仓",

    tabTrumanSplit: "楚门双视角",
    tabWireLog: "电讯与风控日志",
    deceptionsSuffix: "次诱多/诱空",
    hdrSquare: "交易大厅广场",
    hdrSquareSub: "(全员可见喊单)",
    sentPrefix: "情绪",
    hdrMonologue: "AI 私密内心独白",
    hdrMonologueSub: "(上帝视角 · 严格隔离)",

    modalAutopsyTitle: "闪崩尸检复盘报告",
    btnCopyMd: "复制 MD",
    btnCopied: "已复制 ✓",
    btnDownloadMd: "下载 .MD",
    btnClose: "关闭",

    // Add Live AI Trader Modal
    modalAddTraderTitle: "在线加入新 AI 交易员参与实时撮合",
    btnResetDefaults: "恢复默认值",
    lblQuickPreset: "快捷性格模板:",
    styleBalanced: "理性波段 (默认)",
    styleMomentum: "顺势追击",
    styleContrarian: "逆势抄底",
    stylePredator: "激进猎杀",
    styleCautious: "稳健风控",
    lblAgentName: "交易员名称",
    lblCapital: "初始资金 (USD)",
    lblLeverage: "最大杠杆 (1x–15x)",
    lblTier: "信息权限层级",
    optTier1: "T1 · 顶级机构（0ms 实时电报）",
    optTier2: "T2 · 活跃交易员（1.5s 延迟电报）",
    optTier3: "T3 · 高杠杆散户（无电报 · 仅看广场与盘口）",
    lblStyle: "投资性格 / 交易风格",
    optStyleBalanced: "理性波段（顺势与止损平衡）",
    optStyleMomentum: "顺势追击（强动能突破 & 喊单）",
    optStyleContrarian: "逆势抄底（专吃恐慌踩踏与过热溢价）",
    optStylePredator: "激进猎杀（捕捉盘口断层与止损单）",
    optStyleCautious: "稳健风控（低回撤 · 极紧哨兵止损）",
    lblProvider: "AI 模型引擎",
    optProvDemo: "内置认知引擎（免费 · 零延迟 · 无需 Key）",
    lblModelName: "模型名称",
    lblApiKey: "大模型 API Key（选填 · 仅存内存绝不外泄）",
    phApiKey: "内置引擎直接留空；外接模型留空则读取服务端环境变量...",
    lblBaseUrl: "自定义 Base URL（选填）",
    phBaseUrl: "默认官方地址（如 https://api.deepseek.com）",
    lblBudgetRmb: "单 Bot 预算上限（¥ 人民币）",
    lblBio: "投资性格与策略人设描述",
    lblAllowSquare: "允许在交易大厅广场公开喊单发言",
    lblBrokerNote: "加入后自动分配独立撮合账户与物理隔离的 Broker API_KEY。",
    btnCancel: "取消",
    btnJoinMarket: "立即加入市场",
    msgJoinedPrefix: "已成功加入实时撮合：",
    msgBrokerKey: "独立隔离 Key:",
    btnCopyKey: "复制 Key",
    msgLiveOnly: "请先切换到「实时剧场」模式再添加实时 AI 交易员。",
    tabSingleBot: "单个添加",
    tabBatchBots: "批量配置 JSON",
    btnImportJson: "导入 .json 文件",
    btnDownloadTpl: "下载模板",
    btnPresetDsSquad: "填入 4 人 DeepSeek 战队",
    lblAutoConfigHint: "启动自动加载: config/bots.local.json",
    lblSharedApiKey: "统一大模型 API Key（选填 · 填一次即可供下方全部 Bot 独立使用）",
    phSharedApiKey: "粘贴一次 DeepSeek / OpenAI Key，所有未单独填 Key 的 Bot 共用扣费且对话完全独立...",
    lblBatchJson: "批量 Bot 配置 JSON（defaults 默认参数 + bots 战队列表）",
    lblBatchIsolationNote: "同 Key 不共享对话；每个 Bot 独立账户、独立 Broker Key、独立 ¥20 预算上限。",
    btnLaunchBatch: "一键批量上线",
    msgBatchLaunched: "已成功批量上线：",

    // Canvas labels
    canvasWaitFills: "等待 C++ 撮合引擎推送实时成交...",
    canvasWaitDepth: "等待 L2 盘口深度快照...",
    canvasBidVacuum: "⚠ 买盘真空 (0 深度)",
    canvasAskVacuum: "⚠ 卖盘真空 (0 深度)",
    canvasBids: "买盘",
    canvasAsks: "卖盘",
    canvasLots: "张",
    canvasMid: "中间价",
    canvasLiqEvap: "⚡ 流动性已蒸发",
    canvasBid: "买盘",
    canvasAsk: "卖盘",
    canvasCum: "累计",
    wireShockTag: "冲击",
    wireAuditTag: "审计",
    wireResumeTag: "恢复",
    wireTag: "电讯",
  },
};

const ARC_NAME_ZH = {
  custodian_halt: "暂停提币",
  stablecoin_depeg: "稳定币脱锚",
  bridge_exploit: "跨链桥被盗",
};

const ARC_NAME_EN = {
  custodian_halt: "Custodian",
  stablecoin_depeg: "Stablecoin",
  bridge_exploit: "Bridge",
};

const STAGE_LABEL_ZH = {
  HALTED: "暂停提币",
  "AUDIT UPDATE": "审计进展",
  "WITHDRAWALS RESUMED": "恢复提币",
  "DEPEG $0.91": "脱锚 $0.91",
  BACKSTOP: "流动性托底",
  "PEG RESTORED": "恢复锚定",
  EXPLOIT: "黑客攻击",
  CONTAINED: "路由冻结",
  "FUNDS RECOVERED": "资金追回",
};

function detectInitialLang() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    if (saved === "zh" || saved === "en") return saved;
  } catch (_) {}
  const nav = (navigator.language || "en").toLowerCase();
  return nav.startsWith("zh") ? "zh" : "en";
}

let currentLang = detectInitialLang();
const listeners = new Set();

export function getLang() {
  return currentLang;
}

export function t(key) {
  return (DICT[currentLang] && DICT[currentLang][key]) || DICT.en[key] || key;
}

export function trStageLabel(label) {
  if (currentLang !== "zh") return label;
  return STAGE_LABEL_ZH[String(label || "").toUpperCase()] || label;
}

export function trArcName(arcId, fallbackName = "") {
  const map = currentLang === "zh" ? ARC_NAME_ZH : ARC_NAME_EN;
  return map[String(arcId || "").toLowerCase()] || fallbackName || arcId;
}

export function onLangChange(cb) {
  listeners.add(cb);
}

export function applyDomI18n() {
  document.documentElement.lang = currentLang === "zh" ? "zh-CN" : "en";
  document.title = t("pageTitle");

  document.querySelectorAll("[data-i18n]").forEach((el) => {
    const key = el.dataset.i18n;
    if (key) el.textContent = t(key);
  });
  document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
    const key = el.dataset.i18nPlaceholder;
    if (key) el.placeholder = t(key);
  });
  document.querySelectorAll("[data-i18n-title]").forEach((el) => {
    const key = el.dataset.i18nTitle;
    if (key) el.title = t(key);
  });

  document.querySelectorAll(".lang-btn[data-lang]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.lang === currentLang);
  });
}

export function setLang(lang) {
  const next = lang === "zh" ? "zh" : "en";
  if (next === currentLang) return;
  currentLang = next;
  try {
    localStorage.setItem(STORAGE_KEY, next);
  } catch (_) {}
  applyDomI18n();
  for (const cb of listeners) {
    try {
      cb(next);
    } catch (_) {}
  }
}

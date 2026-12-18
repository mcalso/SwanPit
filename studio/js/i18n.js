/**
 * SwanPit Studio Bilingual Localization (EN / 中文)
 * Zero-dependency reactive i18n with localStorage persistence.
 */

const STORAGE_KEY = "swanpit_studio_lang";

const DICT = {
  en: {
    pageTitle: "SwanPit Studio — Black Swan Microstructure & Cognitive Swarm Theatre",
    modeLive: "LIVE THEATRE",
    modeHistorical: "HISTORICAL",
    modeReplay: "REPLAY PLAYER",
    connConnecting: "CONNECTING",
    connLive: "LIVE IPC",
    connReconnecting: "RECONNECTING",
    connReplay: "REPLAY MODE",
    clockRealtime: "REALTIME",
    clockBarrier: "ELASTIC BARRIER",
    clockDeterministic: "DETERMINISTIC",
    pillPaused: "⏸ PAUSED",
    pillPausedTip: "Engine is paused — click here or RESUME to continue matching",
    pausedActionTip: "Paused: click RESUME before submitting whale orders or injecting shocks",
    msgPausedBlocked: "Market is paused — click RESUME before submitting orders or shocks.",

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

    // Historical Black Swan Arena
    hdrHistArena: "HISTORICAL ARENA (SCHEME B)",
    histStartPreShock: "2h Pre-Shock",
    histStartFull: "2d Before (Full)",
    histStartPeak: "Crisis Peak",
    histStartTip: "Choose entry point in the archived historical timeline",
    histAnchorTip: "Scheme B: External Spot Index weight for arbitrage MM (lower = deeper AI basis wicks)",
    histBlindTip: "Hide real historical event name in UI until Crash Autopsy reveal (AI agents are ALWAYS blind)",
    anchorStrong: "Anchor 90% (Strict)",
    anchorBalanced: "Anchor 85% (Scheme B)",
    anchorLoose: "Anchor 55% (Deep Wicks)",
    anchorFork: "0% Fork Universe",
    lblHistBlind: "Blind Test",
    btnHistStart: "▶ START EXAM",
    btnHistStop: "STOP",
    histReady: "READY",
    histPhasePre: "PRE-EVENT",
    histPhasePeak: "CRISIS PEAK",
    histPhaseAfter: "AFTERMATH",
    histPhaseForked: "FORKED UNIVERSE",
    histPhaseDone: "DONE · OPEN AUTOPSY",
    lblAutoSlowmo: "Auto Slow-Mo",
    jmpFull: "-2D",
    jmpPreShock: "PRE",
    jmpPeak: "PEAK",
    btnHistFork: "FORK",
    histSpotLbl: "SPOT",
    histBasisLbl: "BASIS",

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

    // Visual 2-Level API Key & AI Squad Studio Modal
    modalStudioTitle: "AI SQUAD & API KEY STUDIO",
    vaultUnsaved: "UNSAVED",
    vaultUnsavedChanges: "UNSAVED CHANGES",
    vaultSavedDisk: "SAVED LOCALLY",
    vaultSavedWithKeys: "SAVED + KEYS",
    msgKeyCleared: "API Key secret cleared.",
    step1Keys: "1. API KEYS",
    btnNewKey: "+ ADD KEY",
    hdrNewKey: "NEW API KEY",
    hdrEditKey: "EDIT API KEY",
    lblKeyLabel: "KEY NAME",
    phKeyLabel: "e.g. My DeepSeek",
    lblProvider: "PROVIDER",
    lblModelName: "DEFAULT MODEL",
    lblKeySecret: "API KEY",
    phKeySecret: "Paste sk-... key",
    phKeyKeep: "Leave blank to keep existing key, or paste new...",
    lblBaseUrl: "BASE URL (OPTIONAL)",
    phBaseUrl: "Default endpoint (e.g. https://api.deepseek.com)",
    btnClearKey: "CLEAR KEY",
    btnConfirmKey: "SAVE KEY",
    noteKeyMenu: "Click any API Key above to configure bots on the right. Multiple bots sharing one Key never share chat context.",
    keyBadgeFree: "FREE · NO KEY",
    keyBadgeDisk: "SAVED ON DISK",
    keyBadgeRam: "SESSION ONLY",
    keyBadgeEnv: "SERVER ENV",
    keyBadgeMissing: "⚠ KEY NEEDED",
    step2Bot: "2. BOT CONFIG",
    btnCancelEdit: "CANCEL EDIT",
    lblQuickPreset: "PERSONALITY:",
    styleBalanced: "Balanced",
    styleMomentum: "Momentum",
    styleContrarian: "Contrarian",
    stylePredator: "Predator",
    styleCautious: "Cautious",
    lblAgentName: "BOT NAME",
    lblCapital: "CAPITAL (USD)",
    lblLeverage: "LEVERAGE (1–15x)",
    lblTier: "INFO TIER",
    optTier1Short: "T1 · Inst (0ms Wire)",
    optTier2Short: "T2 · Desk (1.5s Wire)",
    optTier3Short: "T3 · Retail (No Wire)",
    lblBudgetRmb: "BUDGET CAP (¥)",
    lblStyle: "STYLE",
    lblBio: "PERSONALITY & STRATEGY BIO",
    lblAllowSquareShort: "Post in Floor Chat",
    btnLaunchSingle: "⚡ LAUNCH THIS BOT ONLY",
    btnAddToGroup: "+ ADD TO AI GROUP",
    btnUpdateInGroup: "✓ UPDATE BOT IN GROUP",
    step3Group: "3. AI GROUP",
    btnNewGroup: "+ GROUP",
    btnRenameGroup: "RENAME",
    btnDeleteGroup: "DELETE",
    btnApplyKeyToGroup: "Bind All to Selected Key",
    phGroupName: "Enter AI Group name...",
    btnConfirm: "OK",
    btnCancel: "CANCEL",
    squadEmptyHint: "No bots in this AI group yet. Configure a bot above and click \"+ ADD TO AI GROUP\".",
    botLiveBadge: "● LIVE",
    lblSaveKeysLocal: "Also save API Keys to local disk (ready on next restart)",
    btnSaveLocal: "SAVE GROUP LOCALLY",
    btnLaunchGroup: "🚀 LAUNCH AI GROUP",
    msgJoinedPrefix: "Joined live market:",
    msgBrokerKey: "Broker Key:",
    btnCopyKey: "COPY KEY",
    msgLiveOnly: "Switch to LIVE THEATRE mode to launch AI bots.",
    msgGroupLaunched: "Launched AI group:",
    msgSavedWithKeys: "Saved AI groups + API Keys to",
    msgSavedNoKeys: "Saved AI groups locally (API Keys stripped on disk) to",
    msgKeySavedRam: "Key updated for this session. Click \"SAVE GROUP LOCALLY\" to keep it after restart.",
    msgKeyAutoBound: "Key saved & auto-bound to all demo bots in current group! Click \"SAVE GROUP LOCALLY\" to keep after restart.",
    msgAppliedKeyPrefix: "Bound all bots in group to:",
    msgEditingPrefix: "EDITING:",
    msgBotNameRequired: "Please enter a bot name.",
    msgKeyLabelRequired: "Please enter a name for this API Key.",
    msgBuiltinDemoLabel: "Built-in Free Engine (Demo)",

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
    modeHistorical: "历史大考",
    modeReplay: "录像回放",
    connConnecting: "连接中",
    connLive: "实时直连",
    connReconnecting: "重连中",
    connReplay: "回放模式",
    clockRealtime: "实时时钟",
    clockBarrier: "弹性屏障",
    clockDeterministic: "确定性回放",
    pillPaused: "⏸ 已暂停",
    pillPausedTip: "撮合引擎已暂停 — 点击此处或「继续」按钮恢复行情",
    pausedActionTip: "引擎已暂停：请先点击「继续」再执行巨鲸下单或注入黑天鹅快讯",
    msgPausedBlocked: "当前引擎处于暂停状态，请先点击「继续」恢复撮合后再操作。",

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

    // Historical Black Swan Arena
    hdrHistArena: "历史黑天鹅大考 (方案B)",
    histStartPreShock: "爆发前 2 小时",
    histStartFull: "事件前 2 天全程",
    histStartPeak: "危机高潮切入",
    histStartTip: "选择从归档历史时间轴的哪个阶段切入实战",
    histAnchorTip: "方案B：外部现货指数对套利做市商的锚定权重（越低越容易被 AI 砸出大插针基差）",
    histBlindTip: "界面隐藏真实历史事件名直到复盘揭晓（注意：发给 AI 的行情与电报始终 100% 盲测脱敏）",
    anchorStrong: "强锚定 90% (贴合历史)",
    anchorBalanced: "均衡 85% (方案B默认)",
    anchorLoose: "弱锚定 55% (大插针)",
    anchorFork: "0% 断开分叉 (平行宇宙)",
    lblHistBlind: "盲测隐藏真名",
    btnHistStart: "▶ 启动历史大考",
    btnHistStop: "停止",
    histReady: "待启动",
    histPhasePre: "事件前蓄势",
    histPhasePeak: "危机爆发窗口",
    histPhaseAfter: "事后余波修复",
    histPhaseForked: "平行宇宙分叉",
    histPhaseDone: "大考结束·点复盘揭晓",
    lblAutoSlowmo: "暴跌自动慢放",
    jmpFull: "前2天",
    jmpPreShock: "爆发前",
    jmpPeak: "高潮",
    btnHistFork: "断开分叉",
    histSpotLbl: "现货锚",
    histBasisLbl: "基差",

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

    // Visual 2-Level API Key & AI Squad Studio Modal
    modalStudioTitle: "AI 战队组与 API Key 工作室",
    vaultUnsaved: "未存本地",
    vaultUnsavedChanges: "有未保存修改",
    vaultSavedDisk: "已存本地（不含Key）",
    vaultSavedWithKeys: "已存本地（含Key）",
    msgKeyCleared: "已清除该 API Key 密钥。",
    step1Keys: "① API KEY 菜单",
    btnNewKey: "+ 新增 Key",
    hdrNewKey: "添加 API Key",
    hdrEditKey: "编辑 API Key",
    lblKeyLabel: "Key 备注名",
    phKeyLabel: "例如：我的 DeepSeek",
    lblProvider: "模型厂商",
    lblModelName: "默认模型",
    lblKeySecret: "API Key 密钥",
    phKeySecret: "粘贴 sk-... 密钥",
    phKeyKeep: "留空保留当前 Key，或粘贴新 Key 覆盖...",
    lblBaseUrl: "自定义 Base URL（选填）",
    phBaseUrl: "默认官方地址（如 https://api.deepseek.com）",
    btnClearKey: "清空密钥",
    btnConfirmKey: "确认保存 Key",
    noteKeyMenu: "点击上方任意 API Key，右侧即可为它挑选性格并加入 AI 组。同 Key 的多个 Bot 对话严格隔离，互不串话。",
    keyBadgeFree: "免费 · 无需 Key",
    keyBadgeDisk: "已存本地",
    keyBadgeRam: "仅本次有效",
    keyBadgeEnv: "环境变量",
    keyBadgeMissing: "⚠ 未填 Key",
    step2Bot: "② 配置 Bot 性格",
    btnCancelEdit: "取消编辑",
    lblQuickPreset: "快捷性格:",
    styleBalanced: "理性波段",
    styleMomentum: "顺势追击",
    styleContrarian: "逆势抄底",
    stylePredator: "激进猎杀",
    styleCautious: "稳健风控",
    lblAgentName: "Bot 名称",
    lblCapital: "初始资金 ($)",
    lblLeverage: "杠杆 (1–15x)",
    lblTier: "信息层级",
    optTier1Short: "T1 · 机构 (0ms电报)",
    optTier2Short: "T2 · 活跃 (1.5s电报)",
    optTier3Short: "T3 · 散户 (无电报)",
    lblBudgetRmb: "预算上限 (¥)",
    lblStyle: "交易风格",
    lblBio: "投资性格与策略人设描述",
    lblAllowSquareShort: "允许在交易大厅广场公开喊单",
    btnLaunchSingle: "⚡ 仅上线这 1 个",
    btnAddToGroup: "+ 加入当前 AI 组",
    btnUpdateInGroup: "✓ 更新组内 Bot",
    step3Group: "③ 可视化 AI 组",
    btnNewGroup: "+ 新建组",
    btnRenameGroup: "重命名",
    btnDeleteGroup: "删除组",
    btnApplyKeyToGroup: "全组改用左侧当前 Key",
    phGroupName: "输入新 AI 组名称...",
    btnConfirm: "确定",
    btnCancel: "取消",
    squadEmptyHint: "当前 AI 组还没有 Bot，在上方选好性格点击「+ 加入当前 AI 组」即可。",
    botLiveBadge: "● 已在场",
    lblSaveKeysLocal: "保存时连同 API Key 一起存到本地（重启后可直接一键上线）",
    btnSaveLocal: "💾 保存 AI 组到本地",
    btnLaunchGroup: "🚀 一键上线整组 AI",
    msgJoinedPrefix: "已成功加入实时撮合：",
    msgBrokerKey: "隔离 Key:",
    btnCopyKey: "复制 Key",
    msgLiveOnly: "请先切换到「实时剧场」模式再上线 AI 交易员。",
    msgGroupLaunched: "已一键上线 AI 组：",
    msgSavedWithKeys: "已将 AI 组与 API Key 加密权限(600)保存到本地：",
    msgSavedNoKeys: "已将 AI 组保存到本地（磁盘已剥离 API Key）：",
    msgKeySavedRam: "Key 已加入本次会话。如需重启保留，请勾选下方开关并点击「保存 AI 组到本地」。",
    msgKeyAutoBound: "Key 已保存并自动绑定到当前组内全部默认 Bot！如需重启保留，请勾选下方开关并点击「保存 AI 组到本地」。",
    msgAppliedKeyPrefix: "已将当前组内全部 Bot 切换绑定到：",
    msgEditingPrefix: "正在编辑：",
    msgBotNameRequired: "请填写 Bot 名称。",
    msgKeyLabelRequired: "请为该 API Key 填写一个备注名。",
    msgBuiltinDemoLabel: "内置免费引擎 (Demo)",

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

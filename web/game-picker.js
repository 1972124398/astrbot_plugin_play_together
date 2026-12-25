import { button, el } from "./ui.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const FAVORITES_FILTER = "__favorites__";
const FAVORITES_LIMIT = 200;
const RECENT_LIMIT = 5;
const RECENT_TITLE_ID = "library-recent-title";
const RANDOM_REVEAL_MS = 280;
const currentLabels = { invite: "已邀请", paused: "继续对局" };
const emptyCopy = {
  none: ["暂无开放的游戏。", "等小屋开启新的玩法，这里就会热闹起来。"],
  search: ["没有找到符合条件的游戏。", "换个关键词或分类看看，也可以清除筛选后再逛。"],
  favorite: ["收藏里暂时没有可玩的游戏。", "点游戏卡片上的星标，把常玩的先收进来；也可以清除筛选继续逛。"],
  pvp: ["没有找到可开双人对战的游戏。", "换个关键词或分类，或者切回单人 / 多人同乐再看看。"],
  pvpFavorite: ["收藏里暂时没有可开双人对战的游戏。", "把支持对战的玩法收藏起来，或者清除筛选看看全部可对战的游戏。"],
  pvpNone: ["暂无可开双人对战的游戏。", "目前上架的游戏都只支持单人玩或多人同乐。"],
};
// 0.33.0 "开桌方式": solo keeps the original picker; pvp / party open a shared
// table through options.createTable(mode, key). Labels intentionally stay in
// one vocabulary: 单人 / 双人对战 / 多人同乐.
const TABLE_MODES = [
  { id: "solo", label: "单人", glyph: "单", title: "单人 · 按原来的方式直接开始，不用组桌" },
  { id: "pvp", label: "双人对战", glyph: "双", title: "双人对战 · 开一桌，生成共享邀请链接等好友入座（仅支持对战的玩法）" },
  { id: "party", label: "多人同乐", glyph: "众", title: "多人同乐 · 开一桌（2–4 席），生成共享邀请链接等朋友入座" },
];
const RECORD_FIELDS = ["wins", "losses", "draws", "completed"];
const RECORD_LABELS = { wins: "胜", losses: "负", draws: "和", completed: "完成" };
// Optional per-mode counters added with the multiplayer tables (v0.32.0). They
// are subsets of the totals above: PvP and party endings also increment
// played/wins/losses/draws/completed, so the classic achievements keep reading
// the total fields while the six social badges read only these mode counters.
const MULTI_RECORD_FIELDS = [
  "pvp_played", "pvp_wins", "pvp_losses", "pvp_draws",
  "party_played", "party_wins", "party_losses", "party_draws", "party_completed",
];
const RECORD_MAX = 1_000_000_000;
const ACHIEVEMENT_PANEL_ID = "library-achievements-panel";
const ACHIEVEMENT_TITLE_ID = "library-achievements-title";
const ACHIEVEMENT_DEFAULT_DETAIL = "点选一枚徽章，查看解锁条件与进度。";

// Achievements are a pure, read-only projection of this player's footprint:
// every measure comes from the counters already present in `records`
// (played / wins / losses / draws / completed) plus each game's `category_id`
// from the catalog. No streak, timer or server field that is not recorded is
// invented, and nothing is stored or sent. Totals, distinct games and the
// most-played game follow the whole (already sanitised) footprint, so hiding
// or removing a game from the catalog never erases history. Category badges
// need the catalog to map a game key to its `category_id`; a record for a key
// outside the catalog still counts toward totals but never toward a category.
// The six multiplayer badges (v0.32.0) read only the `pvp_*` / `party_*`
// counters, which older records and older servers simply omit (they read as 0).
// 0.37.0 appends six collection / long-haul badges that re-use the existing
// footprint (distinct games, wins by category, total wins, party wins or
// completions, PvP wins): no new record field, storage or request is involved.
const ACHIEVEMENTS = [
  {
    id: "first-visit",
    name: "初来乍到",
    icon: "启",
    target: 1,
    description: "完成第一局游戏，在游戏小屋里留下第一个脚印。",
    measure: footprint => footprint.played,
  },
  {
    id: "first-win",
    name: "首胜时刻",
    icon: "胜",
    target: 1,
    description: "第一次赢下一局游戏，尝到胜利的滋味。",
    measure: footprint => footprint.wins,
  },
  {
    id: "explorer",
    name: "博闻强记",
    icon: "览",
    target: 5,
    description: "玩过至少 5 款不同的游戏，把书架逛了个遍。",
    measure: footprint => footprint.distinctGames,
  },
  {
    id: "board-rookie",
    name: "对弈新星",
    icon: "弈",
    target: 3,
    description: "在棋类对弈中累计赢下 3 局。",
    measure: footprint => footprint.winsByCategory.get("board") || 0,
  },
  {
    id: "puzzle-solver",
    name: "解谜好手",
    icon: "解",
    target: 3,
    description: "在益智挑战中累计赢下 3 局。",
    measure: footprint => footprint.winsByCategory.get("puzzle") || 0,
  },
  {
    id: "story-traveler",
    name: "故事旅人",
    icon: "章",
    target: 1,
    description: "在故事创作中完成至少 1 篇故事。",
    measure: footprint => footprint.completedByCategory.get("story") || 0,
  },
  {
    id: "ten-rounds",
    name: "十局磨砺",
    icon: "十",
    target: 10,
    description: "累计玩满 10 局游戏，手感越磨越稳。",
    measure: footprint => footprint.played,
  },
  {
    id: "win-master",
    name: "常胜将军",
    icon: "将",
    target: 10,
    description: "累计赢下 10 局游戏。",
    measure: footprint => footprint.wins,
  },
  {
    id: "never-give-up",
    name: "百折不挠",
    icon: "韧",
    target: 5,
    description: "累计经历 5 次落败，仍愿意再来一局。",
    measure: footprint => footprint.losses,
  },
  {
    id: "devoted",
    name: "情有独钟",
    icon: "钟",
    target: 10,
    description: "同一款游戏累计玩满 10 局。",
    measure: footprint => footprint.maxPlayed,
  },
  {
    id: "multi-talent",
    name: "多面开花",
    icon: "彩",
    target: 3,
    description: "在至少 3 个不同分类的游戏中都取得过胜利。",
    measure: footprint => footprint.winCategories,
  },
  {
    id: "full-house",
    name: "满堂彩",
    icon: "满",
    target: 20,
    description: "累计赢下或完成 20 局游戏；故事与占卜的完成也计入。",
    measure: footprint => footprint.wins + footprint.completed,
  },
  // Multiplayer (v0.32.0): PvP = 多人大桌, party = 多人同乐. Both modes are
  // already part of the total counters above, so these only read the mode
  // counters and never add the same round twice.
  {
    id: "first-duel",
    name: "初登大桌",
    icon: "桌",
    target: 1,
    description: "第一次在多人大桌完成一场对局，不论胜负都算数。",
    measure: footprint => footprint.pvpPlayed,
  },
  {
    id: "duel-ace",
    name: "对弈好手",
    icon: "擂",
    target: 3,
    description: "在多人大桌累计赢下 3 场对局。",
    measure: footprint => footprint.pvpWins,
  },
  {
    id: "first-party",
    name: "结伴同行",
    icon: "伴",
    target: 1,
    description: "第一次和伙伴们完成一场多人同乐。",
    measure: footprint => footprint.partyPlayed,
  },
  {
    id: "team-spirit",
    name: "默契搭档",
    icon: "契",
    target: 5,
    description: "在多人同乐中累计获胜或通关 5 场。",
    measure: footprint => footprint.partyWins + footprint.partyCompleted,
  },
  {
    id: "social-ten",
    name: "常来常往",
    icon: "客",
    target: 10,
    description: "参加多人大桌或多人同乐合计 10 场，两种模式都算。",
    measure: footprint => footprint.pvpPlayed + footprint.partyPlayed,
  },
  {
    id: "multi-versatile",
    name: "多面好友",
    icon: "友",
    target: 3,
    description: "在至少 3 款不同游戏的多人模式中留下足迹（多人大桌或多人同乐均可）。",
    measure: footprint => footprint.multiGames,
  },
  // Collection / long-haul badges (v0.37.0): appended after the original 18 so
  // their ids, order, thresholds and copy stay untouched. The list, the
  // "已解锁 N / 24" counter and the meter all follow the array automatically.
  {
    id: "curator",
    name: "如数家珍",
    icon: "珍",
    target: 15,
    description: "玩过至少 15 款不同的游戏，收藏夹越来越有分量。",
    measure: footprint => footprint.distinctGames,
  },
  {
    id: "board-master",
    name: "棋高一着",
    icon: "匠",
    target: 10,
    description: "在棋类对弈中累计赢下 10 局，棋盘上见真章。",
    measure: footprint => footprint.winsByCategory.get("board") || 0,
  },
  {
    id: "puzzle-master",
    name: "解谜宗师",
    icon: "慧",
    target: 10,
    description: "在益智挑战中累计赢下 10 局，难题也拦不住你。",
    measure: footprint => footprint.winsByCategory.get("puzzle") || 0,
  },
  {
    id: "win-legend",
    name: "百战成钢",
    icon: "钢",
    target: 25,
    description: "累计赢下 25 局游戏，胜利已成了习惯。",
    measure: footprint => footprint.wins,
  },
  {
    id: "party-devotee",
    name: "小队中坚",
    icon: "队",
    target: 10,
    description: "在多人同乐中累计获胜或通关 10 场，是队伍里的定心丸。",
    measure: footprint => footprint.partyWins + footprint.partyCompleted,
  },
  {
    id: "duel-master",
    name: "大桌王者",
    icon: "冠",
    target: 8,
    description: "在多人大桌累计赢下 8 场对局，牌面十足。",
    measure: footprint => footprint.pvpWins,
  },
];

function recordCount(value) {
  return Number.isInteger(value) && value > 0 ? Math.min(value, RECORD_MAX) : 0;
}

// Snapshots only carry the signed-in player's own counters. The payload is
// still treated defensively so an older server or a partial response can never
// break the library; records are display-only and never affect filters.
function readRecords(raw) {
  const records = new Map();
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return records;
  for (const key of Object.keys(raw).sort()) {
    const value = raw[key];
    if (!value || typeof value !== "object" || Array.isArray(value)) continue;
    const stats = {};
    let total = 0;
    for (const field of RECORD_FIELDS) {
      stats[field] = recordCount(value[field]);
      total += stats[field];
    }
    stats.played = Math.max(recordCount(value.played), total);
    // Multiplayer counters are optional: old records and older servers omit
    // them (they read as 0). A record that only carries mode counters still
    // participates in the social badges, while the total counters stay exactly
    // as provided, so the classic badges never count a multiplayer round twice.
    let multiplayer = 0;
    for (const field of MULTI_RECORD_FIELDS) {
      stats[field] = recordCount(value[field]);
      multiplayer += stats[field];
    }
    if (stats.played > 0 || multiplayer > 0) records.set(key, stats);
  }
  return records;
}

function footprintStats(games, records) {
  const catalog = new Map();
  for (const game of Array.isArray(games) ? games : []) {
    if (game && typeof game.key === "string" && game.key) catalog.set(game.key, game);
  }
  const footprint = {
    played: 0, wins: 0, losses: 0, draws: 0, completed: 0,
    distinctGames: 0, maxPlayed: 0, winCategories: 0,
    pvpPlayed: 0, pvpWins: 0, partyPlayed: 0, partyWins: 0, partyCompleted: 0,
    multiGames: 0,
    winsByCategory: new Map(), completedByCategory: new Map(),
  };
  const winningCategories = new Set();
  for (const [key, stats] of records) {
    if (!stats) continue;
    footprint.played += stats.played;
    footprint.wins += stats.wins;
    footprint.losses += stats.losses;
    footprint.draws += stats.draws;
    footprint.completed += stats.completed;
    if (stats.played > 0) footprint.distinctGames += 1;
    if (stats.played > footprint.maxPlayed) footprint.maxPlayed = stats.played;
    footprint.pvpPlayed += stats.pvp_played;
    footprint.pvpWins += stats.pvp_wins;
    footprint.partyPlayed += stats.party_played;
    footprint.partyWins += stats.party_wins;
    footprint.partyCompleted += stats.party_completed;
    if (stats.pvp_played + stats.party_played > 0) footprint.multiGames += 1;
    const game = catalog.get(key);
    const category = typeof game?.category_id === "string" ? game.category_id : "";
    if (!category) continue;
    if (stats.wins > 0) {
      footprint.winsByCategory.set(category, (footprint.winsByCategory.get(category) || 0) + stats.wins);
      winningCategories.add(category);
    }
    if (stats.completed > 0) {
      footprint.completedByCategory.set(category, (footprint.completedByCategory.get(category) || 0) + stats.completed);
    }
  }
  footprint.winCategories = winningCategories.size;
  return footprint;
}

function evaluateAchievements(games, records) {
  const footprint = footprintStats(games, records);
  return ACHIEVEMENTS.map(achievement => {
    const measured = achievement.measure(footprint);
    const current = Number.isFinite(measured) ? Math.max(0, Math.floor(measured)) : 0;
    const shown = Math.min(current, achievement.target);
    return {
      ...achievement,
      current,
      shown,
      unlocked: current >= achievement.target,
      percent: Math.round((shown / achievement.target) * 100),
    };
  });
}

// Personal shelves live in the browser only. The pathname keeps deployments with
// different URL prefixes (or several cabins on one origin) from sharing lists.
function storageKey(kind) {
  return `play-together-library:${kind}:${location.pathname}`;
}

function readList(key, limit) {
  try {
    const raw = JSON.parse(localStorage.getItem(key) ?? "[]");
    if (!Array.isArray(raw)) return [];
    const seen = new Set();
    for (const value of raw) {
      if (typeof value !== "string" || !value || seen.has(value)) continue;
      seen.add(value);
      if (seen.size >= limit) break;
    }
    return [...seen];
  } catch {
    return [];
  }
}

function writeList(key, values) {
  try {
    localStorage.setItem(key, JSON.stringify(values));
  } catch {
    // Some embedded browsers disable storage; favorites still work for this visit.
  }
}

function arrowIcon() {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  const path = document.createElementNS(SVG_NS, "path");
  path.setAttribute("d", "M5 12h13M12.5 6.5 18 12l-5.5 5.5");
  svg.append(path);
  return svg;
}

function starIcon() {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  const path = document.createElementNS(SVG_NS, "path");
  path.setAttribute("d", "M12 3.4l2.68 5.43 6 .87-4.34 4.23 1.02 5.97L12 17.08 6.64 19.9l1.02-5.97L3.32 9.7l6-.87z");
  svg.append(path);
  return svg;
}

function clockIcon() {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  const circle = document.createElementNS(SVG_NS, "circle");
  circle.setAttribute("cx", "12");
  circle.setAttribute("cy", "12");
  circle.setAttribute("r", "8.4");
  const hands = document.createElementNS(SVG_NS, "path");
  hands.setAttribute("d", "M12 7.2V12l3.2 1.9");
  svg.append(circle, hands);
  return svg;
}

function trashIcon() {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  const path = document.createElementNS(SVG_NS, "path");
  path.setAttribute("d", "M5 7h14M10 7V5.5A1.5 1.5 0 0 1 11.5 4h1A1.5 1.5 0 0 1 14 5.5V7m-7 0 .7 11a1.6 1.6 0 0 0 1.6 1.5h5.4a1.6 1.6 0 0 0 1.6-1.5L17 7M10 11v5M14 11v5");
  svg.append(path);
  return svg;
}

function diceIcon() {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  const die = document.createElementNS(SVG_NS, "rect");
  die.setAttribute("x", "4");
  die.setAttribute("y", "4");
  die.setAttribute("width", "16");
  die.setAttribute("height", "16");
  die.setAttribute("rx", "4.5");
  svg.append(die);
  for (const [cx, cy] of [[8.6, 8.6], [15.4, 8.6], [12, 12], [8.6, 15.4], [15.4, 15.4]]) {
    const pip = document.createElementNS(SVG_NS, "circle");
    pip.setAttribute("cx", String(cx));
    pip.setAttribute("cy", String(cy));
    pip.setAttribute("r", "1.15");
    svg.append(pip);
  }
  return svg;
}

function medalIcon() {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  const ring = document.createElementNS(SVG_NS, "circle");
  ring.setAttribute("cx", "12");
  ring.setAttribute("cy", "9.2");
  ring.setAttribute("r", "5.6");
  const ribbon = document.createElementNS(SVG_NS, "path");
  ribbon.setAttribute("d", "M8.8 13.8 7.2 21l4.8-2.6L16.8 21l-1.6-7.2");
  const check = document.createElementNS(SVG_NS, "path");
  check.setAttribute("d", "m9.7 9.2 1.7 1.7 3.1-3.3");
  svg.append(ring, ribbon, check);
  return svg;
}

function chevronDownIcon() {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  const path = document.createElementNS(SVG_NS, "path");
  path.setAttribute("d", "m6.5 9.5 5.5 5.5 5.5-5.5");
  svg.append(path);
  return svg;
}

export function gamePicker(get, onSelect, canChoose, options = {}) {
  const dialog = get("library-dialog");
  const content = get("library-content");
  const results = get("library-results");
  const count = get("library-count");
  const clear = get("library-clear");
  const status = get("library-status");
  const category = get("library-category");
  const chips = get("library-categories");
  const search = get("library-search");
  const searchClear = get("library-search-clear");
  const hint = get("library-hint");
  const empty = get("library-empty");
  const launchers = [get("open-library"), get("welcome-library")];
  // 0.33.0: app.js hands over createTable(mode, key) => Promise<boolean>.  When
  // it is absent (older harnesses, older app bundles) the mode switch is not
  // even rendered and the whole picker keeps the 0.32 solo behaviour.
  const createTable = typeof options?.createTable === "function" ? options.createTable : null;
  const favoriteKey = storageKey("favorites");
  const recentKey = storageKey("recent");
  const favorites = new Set(readList(favoriteKey, FAVORITES_LIMIT));
  let recent = readList(recentKey, RECENT_LIMIT);
  let games = [];
  let categories = [];
  let room = null;
  let recommended = "";
  let records = new Map();
  let recordsSignature = "[]";
  let history = [];
  let historySignature = "[]";
  let availability = "";
  let catalogSignature;
  let singleMatch = false;
  let favoritesOnly = false;
  // 0.34.0: PvP opens with only PvP-capable cards by default; a concise
  // summary-row toggle brings the grey "single/party only" cards back on
  // demand.  Party has no ineligible games, so the state is inert there.
  let mode = "solo";
  let onlyEligible = true;
  if (chips) chips.setAttribute("aria-label", "游戏分类与收藏");

  // The random picker lives in the result summary next to the existing hint and
  // clear controls. Grouping the actions keeps them aligned on narrow screens.
  let randomTimer = null;
  let lastRandomKey = "";
  const randomButton = button("", "library-random", rollRandom);
  randomButton.id = "library-random";
  randomButton.hidden = true;
  randomButton.setAttribute("aria-label", "随机挑一款");
  randomButton.title = "从当前结果里随机挑一款";
  const randomLabel = el("span", "library-random-label", "随机挑一款");
  const randomDie = el("span", "library-random-icon");
  randomDie.setAttribute("aria-hidden", "true");
  randomDie.append(diceIcon());
  randomButton.append(randomDie, randomLabel);
  // "Clear my records" is a deliberately quiet secondary action: it only shows
  // when this player has a footprint, sits before the filter/random controls,
  // and always asks for confirmation in its own dialog.
  let clearingRecords = false;
  let feedbackTimer = null;
  const clearRecords = typeof options?.clearRecords === "function" ? options.clearRecords : null;
  const recordsClear = button("", "library-records-clear", openRecordsConfirm);
  recordsClear.id = "library-records-clear";
  recordsClear.hidden = true;
  recordsClear.setAttribute("aria-label", "清空我的战绩");
  recordsClear.title = "清空我的战绩（清空当前会话中你的对局统计与对局手账，不影响最佳成绩）";
  recordsClear.append(trashIcon(), el("span", "library-records-clear-label", "清空战绩"));
  const eligibleToggle = button("", "library-eligible-toggle", () => setEligible(!onlyEligible));
  eligibleToggle.id = "library-eligible-toggle";
  eligibleToggle.type = "button";
  eligibleToggle.hidden = true;
  if (count.parentElement) {
    const actions = el("div", "library-summary-actions");
    count.parentElement.append(actions);
    for (const node of [recordsClear, hint, clear, eligibleToggle, randomButton]) if (node) actions.append(node);
  }
  const recordsFeedback = el("p", "library-records-feedback");
  recordsFeedback.id = "library-records-feedback";
  recordsFeedback.setAttribute("role", "status");
  recordsFeedback.setAttribute("aria-live", "polite");
  recordsFeedback.hidden = true;
  if (status?.parentElement) status.parentElement.insertBefore(recordsFeedback, status);

  // 0.35.0: 对局手账 — a small read-only ledger opened from the library header.
  // The server returns only this player's newest rows; this layer sanitizes
  // them again so an older server or a partial response can never break the
  // library.  Opening the sheet never sends a game action.
  const historyOpen = get("library-history");
  const historyDialog = get("history-dialog");
  const historyList = get("history-list");
  const historyEmpty = get("history-empty");
  const historySummary = get("history-summary");
  const historyScroll = get("history-scroll");
  const historyBadge = get("library-history-count");
  const HISTORY_LIMIT = 30;
  const HISTORY_RESULTS = { win: "胜", loss: "负", draw: "和", completed: "完成" };
  const HISTORY_MODES = { solo: "单人", pvp: "双人对战", party: "多人同乐" };

  // ---------- Table modes: 单人 / 双人对战 / 多人同乐 (0.33.0) ----------
  // The segmented control is static once built (so aria/tabindex and focus are
  // never rebuilt mid-interaction); only its attributes and the cards below it
  // are re-synced. `mode` lives only in memory and returns to solo every time
  // the library is opened or closed.
  let tableBusy = false;
  let modes = null;
  let modeGroup = null;
  let modeNote = null;
  let modeStatus = null;
  let modeLive = null;
  const modeButtons = [];
  const modeEmpty = createTable ? el("div", "library-mode-empty") : null;
  // Read by render()/syncModeUI(); set once the mode controls exist.
  function modeAllows(game, which = mode) {
    if (which === "pvp") return game?.pvp === true;
    return true;
  }

  if (createTable) {
    modes = el("div", "library-modes");
    modes.id = "library-modes";
    modes.hidden = true;
    modes.dataset.mode = "solo";
    const row = el("div", "library-modes-row");
    const label = el("span", "library-modes-label", "开桌方式");
    label.id = "library-modes-label";
    modeGroup = el("div", "library-mode-group");
    modeGroup.id = "library-mode-group";
    modeGroup.setAttribute("role", "radiogroup");
    modeGroup.setAttribute("aria-labelledby", "library-modes-label");
    modeGroup.setAttribute("aria-describedby", "library-mode-note");
    for (const item of TABLE_MODES) {
      const node = button("", "library-mode", () => chooseMode(item.id));
      node.id = `library-mode-${item.id}`;
      node.dataset.mode = item.id;
      node.setAttribute("role", "radio");
      node.setAttribute("aria-checked", "false");
      node.tabIndex = -1;
      node.title = item.title;
      const glyph = el("span", "library-mode-glyph", item.glyph);
      glyph.setAttribute("aria-hidden", "true");
      node.append(glyph, el("span", "library-mode-label", item.label));
      modeButtons.push(node);
      modeGroup.append(node);
    }
    modeNote = el("span", "library-modes-note");
    modeNote.id = "library-mode-note";
    row.append(label, modeGroup, modeNote);
    modeStatus = el("p", "library-mode-status");
    modeStatus.id = "library-mode-status";
    modeStatus.setAttribute("role", "status");
    modeStatus.setAttribute("aria-live", "polite");
    modeStatus.hidden = true;
    modeLive = el("span", "sr-only");
    modeLive.id = "library-mode-live";
    modeLive.setAttribute("role", "status");
    modeLive.setAttribute("aria-live", "polite");
    modes.append(row, modeStatus, modeLive);
    const filterBar = dialog.querySelector(".library-filters");
    if (filterBar?.parentElement) filterBar.parentElement.insertBefore(modes, filterBar);
    else dialog.querySelector(".library-body")?.prepend(modes);
    modeGroup.addEventListener("keydown", event => {
      const node = event.target.closest?.(".library-mode");
      if (!node) return;
      const index = modeButtons.indexOf(node);
      let next = null;
      if (event.key === "ArrowRight" || event.key === "ArrowDown") next = modeButtons[(index + 1) % modeButtons.length];
      else if (event.key === "ArrowLeft" || event.key === "ArrowUp") next = modeButtons[(index - 1 + modeButtons.length) % modeButtons.length];
      else if (event.key === "Home") next = modeButtons[0];
      else if (event.key === "End") next = modeButtons[modeButtons.length - 1];
      else if (event.key === " " || event.key === "Enter") {
        event.preventDefault();
        chooseMode(node.dataset.mode);
        return;
      }
      if (!next) return;
      event.preventDefault();
      chooseMode(next.dataset.mode, true);
    });
    modeEmpty.id = "library-mode-empty";
    results.parentElement.insertBefore(modeEmpty, results);
  }

  function modeLabel(which = mode) {
    return TABLE_MODES.find(item => item.id === which)?.label || "单人";
  }

  function modeEligibleCount() {
    return baseFilteredGames().filter(game => modeAllows(game)).length;
  }

  function clearTableStatus() {
    if (!modeStatus) return;
    modeStatus.hidden = true;
    modeStatus.textContent = "";
    modeStatus.removeAttribute("data-tone");
  }

  function setTableStatus(text, tone = "busy") {
    if (!modeStatus) return;
    modeStatus.textContent = text;
    modeStatus.dataset.tone = tone;
    modeStatus.hidden = !text;
  }

  function syncModeUI() {
    if (!modes) return;
    modes.hidden = !games.length;
    modes.dataset.mode = mode;
    const enabled = canChoose() && !tableBusy;
    for (const node of modeButtons) {
      const active = node.dataset.mode === mode;
      node.setAttribute("aria-checked", String(active));
      node.tabIndex = active ? 0 : -1;
      node.disabled = !enabled;
    }
    const hintLabel = hint?.querySelector("span");
    if (hintLabel) {
      const text = mode === "solo" ? "直接进入" : "开一桌";
      if (hintLabel.textContent !== text) hintLabel.textContent = text;
    }
    if (!modeNote) return;
    let text = "按原来的方式直接开始，不用组桌。";
    let tone = "";
    if (mode === "pvp") {
      if (games.length && modeEligibleCount() === 0) {
        text = "当前筛选里没有可开双人对战的游戏。";
        tone = "warn";
      } else {
        text = "开共享桌，生成邀请链接，等好友入座后开局。";
      }
    } else if (mode === "party") {
      text = "开共享桌（2–4 席），生成邀请链接，等朋友入座后开局。";
    }
    if (modeNote.textContent !== text) modeNote.textContent = text;
    modeNote.dataset.tone = tone;
    // Keep the live announcement in step with the current mode AND filters, so
    // "8 款可开桌" can never linger after a search / category / favourites
    // narrows the shelves to zero eligible games.
    if (modeLive) {
      let live = `已选择${modeLabel()}，按原来的方式直接开始。`;
      if (mode === "pvp") live = `已选择${modeLabel()}，当前筛选有 ${modeEligibleCount()} 款可开桌。`;
      else if (mode === "party") live = `已选择${modeLabel()}，当前筛选的 ${filteredGames().length} 款游戏都可开桌。`;
      if (modeLive.textContent !== live) modeLive.textContent = live;
    }
  }

  function focusModeButton(id) {
    modeButtons.find(node => node.dataset.mode === id)?.focus({ preventScroll: true });
  }

  function syncEligibleToggle() {
    if (!eligibleToggle) return;
    const pvpTotal = games.filter(game => modeAllows(game, "pvp")).length;
    const show = mode === "pvp" && games.length > 0;
    eligibleToggle.hidden = !show;
    if (!show) return;
    eligibleToggle.textContent = onlyEligible ? `显示全部 ${games.length} 款` : `仅看可开桌 ${pvpTotal} 款`;
    eligibleToggle.setAttribute("aria-label", onlyEligible
      ? `显示全部 ${games.length} 款游戏，包括仅支持单人玩或多人同乐的玩法`
      : `只显示 ${pvpTotal} 款可开双人对战的游戏`);
    eligibleToggle.title = onlyEligible
      ? "当前只列出可开双人对战的玩法；点这里查看全部玩法"
      : "当前显示全部玩法，其中灰色卡片暂不能开双人桌；点这里只看可开桌的";
  }

  function setEligible(next) {
    if (mode !== "pvp") return;
    const value = Boolean(next);
    if (onlyEligible === value) return;
    stopRandomFeedback();
    onlyEligible = value;
    renderChips();
    render(true);
  }

  function toggleEligible() {
    setEligible(!onlyEligible);
  }

  function chooseMode(next, moveFocus = false) {
    if (!createTable || tableBusy) return;
    if (!TABLE_MODES.some(item => item.id === next)) return;
    if (mode === next) {
      if (moveFocus) focusModeButton(next);
      return;
    }
    stopRandomFeedback();
    clearTableStatus();
    mode = next;
    onlyEligible = true;
    renderChips();
    render(true);
    syncModeUI();
    if (moveFocus) focusModeButton(next);
  }

  // The only path that opens a shared table.  The dialog is intentionally NOT
  // closed here: app.js applies the returned lobby snapshot and closes the
  // library itself (and a failure keeps the library open for another attempt).
  async function openTable(nextMode, key) {
    if (!createTable || tableBusy || !dialog.open) return false;
    const game = games.find(item => item.key === key);
    if (!game || !canChoose() || !modeAllows(game, nextMode)) return false;
    stopRandomFeedback();
    tableBusy = true;
    clearTableStatus();
    syncTableState();
    setTableStatus(`正在为「${game.name}」开${modeLabel(nextMode)}桌…`, "busy");
    let ok = false;
    try {
      const result = await createTable(nextMode, key);
      ok = result !== false;
    } catch {
      ok = false;
    } finally {
      tableBusy = false;
      if (dialog.open) {
        if (ok) clearTableStatus();
        else setTableStatus("开桌没有成功，可以再试一次。", "error");
        syncTableState();
        // Disabling the focused card drops focus to <body>; after a failure put
        // it back on the same card (or the search field) so keyboard users can
        // retry without losing their place.
        if (!ok && !dialog.contains(document.activeElement)) {
          const target = [...results.querySelectorAll(".library-game")].find(node => node.dataset.key === key && !node.disabled);
          (target || search).focus({ preventScroll: true });
        }
      } else {
        clearTableStatus();
        dialog.removeAttribute("aria-busy");
      }
    }
    return ok;
  }

  // A non-blocking notice shown above the shelves when the current filters only
  // contain games that cannot open a PvP table.  Cards stay visible (disabled,
  // with their own "仅单人 / 多人同乐" note) so the reason is easy to see.
  function renderModeEmpty(show) {
    if (!modeEmpty) return;
    modeEmpty.hidden = !show;
    if (!show) {
      if (modeEmpty.childElementCount) modeEmpty.replaceChildren();
      return;
    }
    const filtering = Boolean(search.value.trim() || category.value || favoritesOnly);
    const pvpTotal = games.filter(game => game.pvp === true).length;
    const title = el("p", "library-mode-empty-title", "当前筛选下没有可开双人对战的游戏。");
    title.setAttribute("role", "status");
    const note = el("p", "library-mode-empty-note");
    if (filtering && pvpTotal > 0) note.textContent = `这里的玩法只支持单人玩或多人同乐；可以清除筛选，看看全部 ${pvpTotal} 款可开双人对战的游戏。`;
    else if (pvpTotal > 0) note.textContent = "当前结果里只有单人玩或多人同乐的玩法。";
    else note.textContent = "目前上架的游戏都只支持单人玩或多人同乐。";
    modeEmpty.replaceChildren(title, note);
    const actions = el("div", "library-mode-empty-actions");
    if (filtering) actions.append(button(pvpTotal > 0 ? "看全部可对战" : "清除筛选", "library-mode-empty-action", () => {
      if (pvpTotal > 0) setEligible(true);
      resetFilters();
    }));
    else if (pvpTotal === 0) actions.append(button("切回单人玩", "library-mode-empty-action", () => chooseMode("solo")));
    if (actions.childElementCount) modeEmpty.append(actions);
  }

  function saveFavorites() {
    writeList(favoriteKey, [...favorites]);
  }

  // "Recently played" is committed by app.js only after a new room is actually
  // active. Opening the library or cancelling a switch never reaches this, and
  // a key that is not in the loaded catalog is ignored instead of being stored.
  function remember(key) {
    if (typeof key !== "string" || !games.some(game => game.key === key)) return false;
    const next = [key, ...recent.filter(item => item !== key)].slice(0, RECENT_LIMIT);
    if (next.length === recent.length && next.every((item, index) => item === recent[index])) return true;
    recent = next;
    writeList(recentKey, recent);
    if (dialog.open) render();
    return true;
  }

  function clearRecent() {
    if (!recent.length) return false;
    recent = [];
    writeList(recentKey, recent);
    if (dialog.open) {
      render(true);
      search.focus({ preventScroll: true });
    }
    return true;
  }

  function hideRecordsFeedback() {
    if (feedbackTimer !== null) {
      clearTimeout(feedbackTimer);
      feedbackTimer = null;
    }
    recordsFeedback.hidden = true;
    recordsFeedback.textContent = "";
    recordsFeedback.classList.remove("is-error");
  }

  function showRecordsFeedback(text, error = false) {
    hideRecordsFeedback();
    if (!text) return;
    recordsFeedback.textContent = text;
    recordsFeedback.classList.toggle("is-error", error);
    recordsFeedback.hidden = false;
    feedbackTimer = setTimeout(() => {
      feedbackTimer = null;
      recordsFeedback.hidden = true;
      recordsFeedback.textContent = "";
    }, error ? 9000 : 6000);
  }

  // Confirmation lives in its own modal dialog so Escape cancels it before the
  // library closes, and a failed request can keep the dialog open for a retry
  // without dropping the records already shown on the cards.
  const recordsDialog = document.createElement("dialog");
  recordsDialog.id = "records-dialog";
  recordsDialog.className = "library-records-dialog";
  recordsDialog.setAttribute("aria-labelledby", "records-dialog-title");
  recordsDialog.setAttribute("aria-describedby", "records-dialog-note");
  const recordsForm = el("form", "dialog-body library-records-form");
  recordsForm.method = "dialog";
  const recordsTitle = el("h2", "", "清空我的战绩？");
  recordsTitle.id = "records-dialog-title";
  const recordsNote = el("p", "library-records-note", "只会清空你在当前小屋会话里所有游戏的“已玩 / 胜 / 负 / 和 / 完成”统计（含多人大桌与多人同乐的场次）以及最近对局手账；各玩法最佳成绩、收藏、最近玩过和进行中的对局都不受影响。清空后无法恢复。");
  recordsNote.id = "records-dialog-note";
  const recordsError = el("p", "library-records-error");
  recordsError.setAttribute("role", "alert");
  recordsError.hidden = true;
  const recordsActions = el("div", "dialog-actions library-records-actions");
  const recordsCancel = button("保留战绩", "secondary library-records-cancel", () => recordsDialog.close("cancel"));
  const recordsConfirm = button("清空战绩", "library-records-confirm", confirmClearRecords);
  recordsCancel.id = "records-cancel";
  recordsConfirm.id = "records-confirm";
  recordsActions.append(recordsCancel, recordsConfirm);
  recordsForm.append(recordsTitle, recordsNote, recordsError, recordsActions);
  recordsDialog.append(recordsForm);
  document.body.append(recordsDialog);
  recordsDialog.addEventListener("click", event => {
    if (event.target === recordsDialog) recordsDialog.close("cancel");
  });
  recordsDialog.addEventListener("close", () => {
    recordsError.hidden = true;
    recordsError.textContent = "";
    // A successful clear moves focus into the library in the success handler;
    // cancelling (button or Escape) returns it to the quiet trigger.
    if (recordsDialog.returnValue !== "confirm" && dialog.open) {
      (recordsClear.hidden ? search : recordsClear).focus({ preventScroll: true });
    }
  });

  function openRecordsConfirm() {
    if (!clearRecords || (!records.size && !history.length) || clearingRecords) return;
    recordsError.hidden = true;
    recordsError.textContent = "";
    recordsConfirm.disabled = false;
    recordsConfirm.textContent = "清空战绩";
    recordsDialog.returnValue = "";
    if (!recordsDialog.open) recordsDialog.showModal();
    recordsCancel.focus({ preventScroll: true });
  }

  async function confirmClearRecords() {
    if (!clearRecords || clearingRecords) return;
    clearingRecords = true;
    recordsConfirm.disabled = true;
    recordsConfirm.textContent = "正在清空…";
    recordsError.hidden = true;
    recordsError.textContent = "";
    recordsDialog.setAttribute("aria-busy", "true");
    try {
      await clearRecords();
      showRecordsFeedback("已清空我的战绩。");
      if (recordsDialog.open) recordsDialog.close("confirm");
      if (dialog.open) ((records.size || history.length) ? recordsClear : search).focus({ preventScroll: true });
    } catch (error) {
      const message = error?.message || "清空没有成功，请再试一次。";
      if (recordsDialog.open) {
        recordsError.textContent = `${message} 你的战绩还在，可以再试一次。`;
        recordsError.hidden = false;
        recordsConfirm.textContent = "再试一次";
      } else {
        showRecordsFeedback(`清空没有成功：${message} 战绩还保留着。`, true);
      }
    } finally {
      clearingRecords = false;
      recordsDialog.removeAttribute("aria-busy");
      recordsConfirm.disabled = false;
      recordsConfirm.textContent = recordsDialog.open && !recordsError.hidden ? "再试一次" : "清空战绩";
      // The confirm button was disabled during the request (which drops focus);
      // after a failure, hand focus back to the enabled retry button.
      if (recordsDialog.open && !recordsError.hidden) recordsConfirm.focus({ preventScroll: true });
    }
  }

  // ---------- 对局手账 ----------
  function readHistory(raw) {
    if (!Array.isArray(raw)) return [];
    const cleaned = [];
    for (const item of raw) {
      if (!item || typeof item !== "object" || Array.isArray(item)) continue;
      const game = typeof item.game === "string" ? item.game.trim() : "";
      const mode = typeof item.mode === "string" && Object.hasOwn(HISTORY_MODES, item.mode) ? item.mode : "";
      const result = typeof item.result === "string" && Object.hasOwn(HISTORY_RESULTS, item.result) ? item.result : "";
      if (!game || !mode || !result) continue;
      const rawTime = Number(item.time);
      const time = Number.isFinite(rawTime) && rawTime > 0 ? Math.min(Math.floor(rawTime), 10 ** 12) : 0;
      const rawPlayers = Number(item.players);
      const players = Number.isInteger(rawPlayers) && rawPlayers >= 1 && rawPlayers <= 4
        ? rawPlayers : (mode === "solo" ? 1 : 2);
      cleaned.push({ game, mode, result, time, players });
      if (cleaned.length >= HISTORY_LIMIT) break;
    }
    return cleaned;
  }

  function historyTimeText(stamp) {
    const date = new Date(stamp * 1000);
    if (!stamp || Number.isNaN(date.getTime())) return "时间未知";
    const now = new Date();
    const dayNumber = value => new Date(value.getFullYear(), value.getMonth(), value.getDate()).getTime();
    const delta = Math.round((dayNumber(now) - dayNumber(date)) / 86400000);
    const hh = String(date.getHours()).padStart(2, "0");
    const mm = String(date.getMinutes()).padStart(2, "0");
    if (delta === 0) return `今天 ${hh}:${mm}`;
    if (delta === 1) return `昨天 ${hh}:${mm}`;
    if (date.getFullYear() === now.getFullYear()) return `${date.getMonth() + 1}月${date.getDate()}日 ${hh}:${mm}`;
    return `${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日`;
  }

  function historyModeText(entry) {
    const base = HISTORY_MODES[entry.mode] || "对局";
    return entry.mode === "party" ? `${base} · ${entry.players} 人` : base;
  }

  function syncHistoryBadge() {
    if (!historyOpen) return;
    const count = history.length;
    if (historyBadge) {
      historyBadge.hidden = count === 0;
      historyBadge.textContent = count > 99 ? "99+" : String(count);
    }
    historyOpen.setAttribute("aria-label", count ? `对局手账（${count} 场）` : "对局手账");
    historyOpen.title = count ? `对局手账 · 最近 ${count} 场` : "对局手账";
  }

  function renderHistory() {
    if (!historyList) return;
    const catalog = new Map((Array.isArray(games) ? games : []).map(game => [game.key, game]));
    const rows = history.map(entry => {
      const game = catalog.get(entry.game);
      const gameName = game?.name || entry.game || "对局";
      const modeText = historyModeText(entry);
      const resultText = HISTORY_RESULTS[entry.result] || "对局";
      const timeText = historyTimeText(entry.time);
      const row = el("li", "history-row");
      row.dataset.result = entry.result;
      row.dataset.mode = entry.mode;
      row.dataset.category = typeof game?.category_id === "string" ? game.category_id : "";
      row.setAttribute("aria-label", `${gameName}，${modeText}，${resultText}，${timeText}`);
      const art = el("span", "history-art", game?.icon || "✦");
      art.setAttribute("aria-hidden", "true");
      const main = el("div", "history-main");
      const name = el("span", "history-game", gameName);
      const meta = el("div", "history-meta");
      const mode = el("span", "history-mode", modeText);
      mode.dataset.mode = entry.mode;
      const time = el("time", "history-time", timeText);
      if (entry.time) {
        try { time.dateTime = new Date(entry.time * 1000).toISOString(); } catch { /* keep text */ }
      }
      meta.append(mode, time);
      main.append(name, meta);
      const result = el("span", "history-result", resultText);
      row.append(art, main, result);
      return row;
    });
    historyList.replaceChildren(...rows);
    if (historyEmpty) historyEmpty.hidden = history.length > 0;
    if (historySummary) {
      if (!history.length) {
        historySummary.textContent = "";
      } else {
        const counts = { win: 0, loss: 0, draw: 0, completed: 0 };
        for (const entry of history) counts[entry.result] = (counts[entry.result] || 0) + 1;
        const parts = [`最近 ${history.length} 场`, `胜 ${counts.win}`, `负 ${counts.loss}`, `和 ${counts.draw}`];
        if (counts.completed) parts.push(`完成 ${counts.completed}`);
        historySummary.textContent = `${parts.join(" · ")} · 只显示当前会话里你自己的对局`;
      }
    }
  }

  function openHistory() {
    if (!historyDialog) return;
    renderHistory();
    if (!historyDialog.open) {
      historyDialog.returnValue = "";
      historyDialog.showModal();
    }
    if (historyScroll) historyScroll.scrollTop = 0;
  }

  // ---------- Achievements shelf ----------
  // The section is created once from JS (no static index.html markup) and
  // placed at the top of the scrollable result area, so it never competes with
  // search, category chips, the random picker or the clear actions for fixed
  // space. Only the badge list is rebuilt, and only when the catalog or the
  // records actually change; toggling and selecting only touch attributes and
  // text, which keeps keyboard focus and scroll position stable.
  let achievementsExpanded = false;
  let selectedAchievement = "";
  let achievementSignature = "";
  let achievementItems = [];
  let achievementSeen = new Set();
  let achievementNode = null;
  let achievementToggle = null;
  let achievementPanel = null;
  let achievementList = null;
  let achievementDetail = null;
  let achievementCount = null;
  let achievementMeterFill = null;
  let achievementAction = null;
  let achievementStatus = null;

  function ensureAchievements() {
    if (achievementNode) return;
    const section = el("section", "library-achievements");
    section.id = "library-achievements";
    section.setAttribute("aria-labelledby", ACHIEVEMENT_TITLE_ID);
    section.hidden = true;

    const heading = el("h3", "library-achievements-heading");
    achievementToggle = button("", "library-achievements-toggle", toggleAchievements);
    achievementToggle.id = "library-achievements-toggle";
    achievementToggle.setAttribute("aria-controls", ACHIEVEMENT_PANEL_ID);
    achievementToggle.setAttribute("aria-expanded", "false");

    const mark = el("span", "library-achievements-mark");
    mark.setAttribute("aria-hidden", "true");
    mark.append(medalIcon());
    const brand = el("span", "library-achievements-brand");
    const title = el("span", "library-achievements-title", "成就徽章");
    title.id = ACHIEVEMENT_TITLE_ID;
    achievementCount = el("span", "library-achievements-count");
    achievementCount.id = "library-achievements-count";
    brand.append(title, achievementCount);

    const meter = el("span", "library-achievements-meter");
    meter.setAttribute("aria-hidden", "true");
    achievementMeterFill = el("span", "library-achievements-meter-fill");
    meter.append(achievementMeterFill);

    // The visible word mirrors aria-expanded for sighted users; screen readers
    // already get the state from the native disclosure button.
    achievementAction = el("span", "library-achievements-action", "展开");
    achievementAction.setAttribute("aria-hidden", "true");
    const chevron = el("span", "library-achievements-chevron");
    chevron.setAttribute("aria-hidden", "true");
    chevron.append(chevronDownIcon());
    achievementToggle.append(mark, brand, meter, achievementAction, chevron);
    heading.append(achievementToggle);

    achievementPanel = el("div", "library-achievements-panel");
    achievementPanel.id = ACHIEVEMENT_PANEL_ID;
    achievementPanel.hidden = true;
    achievementList = el("ul", "library-achievements-list");
    // Explicit role keeps list semantics in Safari, where list-style: none
    // otherwise strips them from the accessibility tree.
    achievementList.setAttribute("role", "list");
    achievementList.setAttribute("aria-label", "成就徽章列表");
    achievementDetail = el("p", "library-achievements-detail");
    achievementDetail.id = "library-achievements-detail";
    achievementDetail.setAttribute("role", "status");
    achievementDetail.setAttribute("aria-live", "polite");
    achievementDetail.textContent = ACHIEVEMENT_DEFAULT_DETAIL;
    achievementPanel.append(achievementList, achievementDetail);

    // Count changes are announced once through a dedicated live region so the
    // disclosure button itself stays a stable, simply-labelled control.
    achievementStatus = el("span", "sr-only");
    achievementStatus.id = "library-achievements-status";
    achievementStatus.setAttribute("role", "status");
    achievementStatus.setAttribute("aria-live", "polite");

    section.append(heading, achievementPanel, achievementStatus);
    const anchor = get("library-empty");
    if (anchor?.parentElement === content) content.insertBefore(section, anchor);
    else content.prepend(section);
    achievementNode = section;
  }

  function toggleAchievements() {
    if (!achievementToggle || !achievementPanel) return;
    achievementsExpanded = !achievementsExpanded;
    achievementToggle.setAttribute("aria-expanded", String(achievementsExpanded));
    achievementPanel.hidden = !achievementsExpanded;
    achievementAction.textContent = achievementsExpanded ? "收起" : "展开";
    achievementNode.classList.toggle("is-expanded", achievementsExpanded);
  }

  function achievementSummary(item) {
    return `${item.name}（${item.unlocked ? "已解锁" : "未解锁"}）：${item.description} 进度 ${item.shown}/${item.target}。`;
  }

  function writeAchievementDetail(item) {
    if (!achievementDetail) return;
    achievementDetail.replaceChildren();
    achievementDetail.classList.toggle("is-hint", !item);
    achievementDetail.dataset.state = item ? (item.unlocked ? "unlocked" : "locked") : "";
    if (!item) {
      achievementDetail.textContent = ACHIEVEMENT_DEFAULT_DETAIL;
      return;
    }
    const note = item.unlocked
      ? `进度 ${item.shown}/${item.target}`
      : `进度 ${item.shown}/${item.target}，还差 ${item.target - item.current}`;
    achievementDetail.append(
      el("strong", "library-achievement-detail-name", item.name),
      el("span", "library-achievement-detail-state", item.unlocked ? " · 已解锁" : " · 未解锁"),
      document.createTextNode(`：${item.description}（${note}）`),
    );
  }

  function selectAchievement(id) {
    if (!achievementList) return;
    selectedAchievement = id;
    for (const node of achievementList.querySelectorAll(".library-achievement")) {
      node.setAttribute("aria-pressed", String(node.dataset.achievement === id));
    }
    writeAchievementDetail(achievementItems.find(item => item.id === id) || null);
  }

  function achievementBadge(item, isNew) {
    const entry = el("li", "library-achievement-item");
    const node = button("", "library-achievement", () => selectAchievement(item.id));
    node.dataset.achievement = item.id;
    node.dataset.state = item.unlocked ? "unlocked" : "locked";
    if (isNew) node.classList.add("is-new");
    node.setAttribute("aria-pressed", String(selectedAchievement === item.id));
    const label = achievementSummary(item);
    node.title = label;
    node.setAttribute("aria-label", label);

    const seal = el("span", "library-achievement-seal");
    seal.setAttribute("aria-hidden", "true");
    seal.append(el("span", "library-achievement-glyph", item.icon));
    const body = el("span", "library-achievement-body");
    const head = el("span", "library-achievement-head");
    head.append(el("span", "library-achievement-name", item.name));
    const progress = el("span", "library-achievement-progress", `${item.shown}/${item.target}`);
    progress.setAttribute("aria-hidden", "true");
    head.append(progress);
    const track = el("span", "library-achievement-track");
    track.setAttribute("aria-hidden", "true");
    const fill = el("span", "library-achievement-fill");
    fill.style.width = `${item.percent}%`;
    track.append(fill);
    body.append(head, track);
    node.append(seal, body);
    entry.append(node);
    return entry;
  }

  function syncAchievements() {
    ensureAchievements();
    const signature = `${catalogSignature ?? ""}::${recordsSignature}`;
    if (signature === achievementSignature && achievementItems.length) return;
    const previousSeen = achievementSeen;
    const hadPrevious = achievementSignature !== "";
    achievementSignature = signature;
    achievementItems = evaluateAchievements(games, records);
    const focused = achievementList.contains(document.activeElement)
      ? document.activeElement.dataset.achievement || ""
      : "";
    const total = achievementItems.length;
    const unlocked = achievementItems.filter(item => item.unlocked).length;
    const nextSeen = new Set(achievementItems.filter(item => item.unlocked).map(item => item.id));

    achievementCount.replaceChildren(
      document.createTextNode("已解锁 "),
      el("strong", "library-achievements-count-number", String(unlocked)),
      document.createTextNode(` / ${total}`),
    );
    achievementMeterFill.style.width = `${total ? Math.round((unlocked / total) * 100) : 0}%`;
    achievementNode.classList.toggle("is-complete", total > 0 && unlocked === total);
    achievementNode.hidden = !games.length || !total;
    if (selectedAchievement && !achievementItems.some(item => item.id === selectedAchievement)) {
      selectedAchievement = "";
    }
    achievementList.replaceChildren(...achievementItems.map(item =>
      achievementBadge(item, hadPrevious && item.unlocked && !previousSeen.has(item.id))));
    achievementSeen = nextSeen;
    writeAchievementDetail(achievementItems.find(item => item.id === selectedAchievement) || null);
    const status = `成就徽章：已解锁 ${unlocked} / ${total} 枚。`;
    if (achievementStatus.textContent !== status) achievementStatus.textContent = status;

    // Records can change while a badge has focus (e.g. a background poll
    // finishes after a confirmation). Re-rendering replaces those buttons, so
    // hand focus back to the same badge; if the shelf had to disappear, fall
    // back to the search field rather than dropping focus on <body>.
    if (focused) {
      const target = [...achievementList.querySelectorAll(".library-achievement")]
        .find(node => node.dataset.achievement === focused);
      if (target && !achievementNode.hidden) target.focus({ preventScroll: true });
      else if (dialog.open) search.focus({ preventScroll: true });
    }
  }

  function gameState(game) {
    if (room?.game === game.key) return room.phase === "invite" ? "invite" : room.phase === "paused" ? "paused" : "active";
    return !room && recommended === game.key ? "recommended" : "idle";
  }

  function baseFilteredGames() {
    const query = search.value.trim().toLocaleLowerCase();
    return games.filter(game => (!category.value || game.category_id === category.value) &&
      (!favoritesOnly || favorites.has(game.key)) &&
      (!query || [game.name, game.short_name, game.category, ...(game.aliases || [])]
        .some(value => String(value || "").toLocaleLowerCase().includes(query))));
  }

  function filteredGames() {
    const base = baseFilteredGames();
    return mode === "pvp" && onlyEligible ? base.filter(game => modeAllows(game)) : base;
  }

  function makeChip(value, label, amount, favorite = false) {
    const node = button("", "library-chip", () => chooseChip(value));
    node.type = "button";
    node.setAttribute("role", "radio");
    node.dataset.value = value;
    if (favorite) {
      node.classList.add("library-chip-favorite");
      node.dataset.filter = "favorites";
    } else {
      node.dataset.category = value;
    }
    const marker = el("span", favorite || !value ? "library-chip-mark" : "library-chip-dot", favorite ? "★" : value ? "" : "✦");
    marker.setAttribute("aria-hidden", "true");
    node.append(marker, el("span", "library-chip-label", label), el("span", "library-chip-count", String(amount)));
    return node;
  }

  function syncChips() {
    if (!chips) return;
    const selected = favoritesOnly ? FAVORITES_FILTER : category.value || "";
    for (const node of chips.querySelectorAll(".library-chip")) {
      const active = node.dataset.value === selected;
      node.setAttribute("aria-checked", String(active));
      node.tabIndex = active ? 0 : -1;
    }
  }

  function renderChips() {
    if (!chips) return;
    const focusedChip = chips.contains(document.activeElement) ? (document.activeElement.dataset.value ?? null) : null;
    // In PvP's focused view every count follows the same pool the cards use;
    // otherwise "全部 27" would sit over a list of only 8 clickable cards.
    const pool = mode === "pvp" && onlyEligible ? games.filter(game => modeAllows(game, "pvp")) : games;
    const totals = new Map();
    for (const game of pool) totals.set(game.category_id, (totals.get(game.category_id) || 0) + 1);
    const favoriteTotal = pool.filter(game => favorites.has(game.key)).length;
    const nodes = [makeChip("", "全部", pool.length)];
    if (categories.length >= 2 || favoriteTotal || favoritesOnly) nodes.push(makeChip(FAVORITES_FILTER, "收藏", favoriteTotal, true));
    // In PvP's focused view, categories with no playable table only add noise
    // (and zero-count chips that lead nowhere). Keep the selected one visible
    // so an active filter still has a checked control after switching modes.
    const shownCategories = mode === "pvp" && onlyEligible
      ? categories.filter(entry => (totals.get(entry.category_id) || 0) > 0 || entry.category_id === category.value)
      : categories;
    nodes.push(...shownCategories.map(entry => makeChip(entry.category_id, entry.category, totals.get(entry.category_id) || 0)));
    chips.replaceChildren(...nodes);
    chips.hidden = !games.length || (categories.length < 2 && favoriteTotal === 0 && !favoritesOnly);
    syncChips();
    if (focusedChip !== null && !chips.hidden) {
      const target = [...chips.querySelectorAll(".library-chip")].find(node => node.dataset.value === focusedChip) ||
        chips.querySelector('.library-chip[aria-checked="true"]');
      target?.focus({ preventScroll: true });
    }
  }

  function updateCategories() {
    const current = category.value;
    const byId = new Map(games.map(game => [game.category_id, game]));
    categories = [...byId.values()].sort((a, b) =>
      a.category_order - b.category_order || a.category.localeCompare(b.category, "zh-CN"));
    category.replaceChildren(new Option("全部分类", ""), ...categories.map(game => new Option(game.category, game.category_id)));
    category.value = byId.has(current) ? current : "";
    category.hidden = true;
    renderChips();
  }

  function chooseChip(value, moveFocus = false) {
    if (value === FAVORITES_FILTER) {
      favoritesOnly = true;
      category.value = "";
    } else {
      favoritesOnly = false;
      if (![...category.options].some(option => option.value === value)) value = "";
      category.value = value;
    }
    syncChips();
    render(true);
    if (moveFocus && chips) {
      const selected = favoritesOnly ? FAVORITES_FILTER : category.value;
      [...chips.querySelectorAll(".library-chip")].find(node => node.dataset.value === selected)?.focus({ preventScroll: true });
    }
  }

  function resetFilters(focusSearch = true) {
    search.value = "";
    category.value = "";
    favoritesOnly = false;
    syncChips();
    if (focusSearch) search.focus({ preventScroll: true });
    render(true);
  }

  function resetSearch() {
    search.value = "";
    search.focus({ preventScroll: true });
    render(true);
  }

  function launch(game) {
    if (!canChoose() || tableBusy) return;
    if (mode === "solo") {
      dialog.close();
      onSelect(game.key);
      return;
    }
    if (!modeAllows(game)) return;
    // PvP / party: never selectGame.  openTable awaits createTable and leaves
    // closing/switching the library to app.js after the lobby snapshot arrives.
    openTable(mode, game.key);
  }

  function favoriteButton(game, extra = "") {
    const pressed = favorites.has(game.key);
    const node = button("", `library-favorite${extra ? ` ${extra}` : ""}`, event => {
      event.stopPropagation();
      toggleFavorite(game.key);
    });
    node.dataset.favoriteKey = game.key;
    node.setAttribute("aria-pressed", String(pressed));
    // The label names the action, aria-pressed carries the current state.
    const label = `${pressed ? "取消收藏" : "收藏"} ${game.name}`;
    node.setAttribute("aria-label", label);
    node.title = label;
    node.append(starIcon());
    return node;
  }

  function toggleFavorite(key) {
    if (favorites.has(key)) favorites.delete(key);
    else favorites.add(key);
    saveFavorites();
    renderChips();
    render();
  }

  function card(game) {
    const active = room?.game === game.key;
    const recommendedGame = !room && recommended === game.key;
    const state = gameState(game);
    const tableMode = mode !== "solo";
    const tableEligible = modeAllows(game);
    const item = button("", "library-game", () => launch(game));
    item.dataset.key = game.key;
    item.dataset.category = game.category_id;
    item.dataset.state = state;
    if (active) item.setAttribute("aria-current", "true");
    if (tableMode) {
      item.dataset.tableEligible = String(tableEligible);
      if (!tableEligible) {
        item.dataset.tableBlocked = "true";
        item.title = `${game.name}：仅支持单人玩或多人同乐，不能开双人对战桌`;
      }
    }

    const art = el("span", "library-art");
    art.setAttribute("aria-hidden", "true");
    art.append(el("span", "library-icon", game.icon || "✦"));

    const copy = el("span", "library-game-copy");
    const head = el("span", "library-game-head");
    head.append(el("strong", "library-game-title", game.name));
    if (active) head.append(el("span", "library-current", currentLabels[room.phase] || "当前对局"));
    else if (recommendedGame) head.append(el("span", "library-current", "邀请推荐"));
    if (tableMode && tableEligible) {
      const badge = el("span", "library-table-badge", "开一桌");
      badge.dataset.mode = mode;
      head.append(badge);
    }
    copy.append(head);
    if (game.description) copy.append(el("span", "library-description", game.description));
    if (tableMode && !tableEligible) copy.append(el("span", "library-table-blocked", "仅单人 / 多人同乐"));
    if (game.release_note) {
      const release = el("span", "library-release");
      release.append(el("span", "library-release-tag", "更新"), el("span", "library-release-text", game.release_note));
      copy.append(release);
    }
    const stats = records.get(game.key);
    // A record may only carry multiplayer counters (no total rounds yet, e.g.
    // while an older server is being upgraded). Those still feed the social
    // badges but must never render a misleading "已玩 0 局" on the card.
    const recordStats = stats && stats.played > 0 ? stats : null;
    if (game.duration || game.edition || recordStats) {
      const foot = el("span", "library-foot");
      if (recordStats) {
        const record = el("span", "library-record");
        record.title = `已玩 ${recordStats.played} 局 · 胜 ${recordStats.wins} · 负 ${recordStats.losses} · 和 ${recordStats.draws} · 完成 ${recordStats.completed}`;
        record.append(el("span", "library-record-total", `已玩 ${recordStats.played} 局`));
        const detail = el("span", "library-record-detail");
        for (const field of RECORD_FIELDS) {
          if (recordStats[field]) detail.append(el("span", `library-record-item library-record-${field}`, `${RECORD_LABELS[field]} ${recordStats[field]}`));
        }
        if (detail.childElementCount) record.append(detail);
        foot.append(record);
      }
      if (game.duration) foot.append(el("span", "library-meta library-meta-time", game.duration));
      if (game.edition) foot.append(el("span", "library-meta library-meta-edition", `第 ${game.edition} 版`));
      copy.append(foot);
    }
    const arrow = el("span", "library-arrow");
    arrow.setAttribute("aria-hidden", "true");
    arrow.append(arrowIcon());
    item.append(art, copy, arrow);

    const wrap = el("div", "library-card");
    wrap.append(item, favoriteButton(game));
    return wrap;
  }

  function recentCard(game) {
    const active = room?.game === game.key;
    const recommendedGame = !room && recommended === game.key;
    const state = gameState(game);
    const tableMode = mode !== "solo";
    const tableEligible = modeAllows(game);
    const wrap = el("div", "library-recent-item");
    const open = button("", "library-recent-game", () => launch(game));
    open.dataset.recentKey = game.key;
    open.dataset.category = game.category_id;
    open.title = game.name;
    if (tableMode) {
      open.dataset.tableEligible = String(tableEligible);
      if (!tableEligible) {
        open.dataset.tableBlocked = "true";
        open.title = `${game.name}：仅支持单人玩或多人同乐，不能开双人对战桌`;
      }
    }
    // Keep the existing .library-game state / aria-current names unique to the
    // regular shelves; the compact strip mirrors state with its own attribute.
    open.dataset.recentState = state;
    const icon = el("span", "library-recent-icon", game.icon || "✦");
    icon.setAttribute("aria-hidden", "true");
    const copy = el("span", "library-recent-copy");
    copy.append(el("strong", "library-recent-name", game.name));
    const baseNote = active ? (currentLabels[room.phase] || "当前对局") : recommendedGame ? "邀请推荐" : game.category;
    let note = baseNote;
    if (tableMode) {
      // In PvP mode the visible meta must say why a card is blocked even when
      // that card is also the current solo game ("当前对局 · 仅单人/多人同乐").
      if (!tableEligible) note = `${baseNote} · 仅单人/多人同乐`;
      else if (!active && !recommendedGame) note = `${game.category} · 可开桌`;
    }
    if (note) copy.append(el("span", "library-recent-meta", note));
    open.append(icon, copy);
    wrap.append(open, favoriteButton(game, "library-favorite-recent"));
    return wrap;
  }

  function recentSection(entries) {
    const section = el("section", "library-recent");
    section.setAttribute("aria-labelledby", RECENT_TITLE_ID);
    const head = el("div", "library-recent-head");
    const title = el("h3", "library-recent-title");
    title.id = RECENT_TITLE_ID;
    const mark = clockIcon();
    mark.classList.add("library-recent-mark");
    title.append(mark, el("span", "", "最近玩过"));
    const clearButton = button("", "library-recent-clear", clearRecent);
    clearButton.setAttribute("aria-label", "清空最近玩过记录");
    clearButton.title = "清空最近玩过记录";
    clearButton.append(trashIcon(), el("span", "library-recent-clear-label", "清空"));
    head.append(title, el("span", "library-recent-note", "接着上次的玩法"), clearButton);
    const track = el("div", "library-recent-track");
    track.append(...entries.map(recentCard));
    section.append(head, track);
    return section;
  }

  function renderEmpty() {
    const query = search.value.trim();
    let kind = !games.length ? "none" : favoritesOnly && !query ? "favorite" : "search";
    if (mode === "pvp" && games.length) {
      kind = favoritesOnly && !query ? "pvpFavorite" : (query || category.value ? "pvp" : "pvpNone");
    }
    const [title, note] = emptyCopy[kind];
    empty.dataset.kind = kind;
    empty.replaceChildren(el("p", "library-empty-title", title), el("p", "library-empty-note", note));
    const matchesOnlyOtherModes = mode === "pvp" && onlyEligible && baseFilteredGames().length > 0;
    if (matchesOnlyOtherModes) {
      // These cards exist, just not for PvP: let the player reveal them rather
      // than making the catalogue feel like it lost a game.
      empty.append(button("查看全部玩法", "library-empty-action", () => setEligible(false)));
      empty.append(button("清除筛选，重新逛逛", "library-empty-action", () => resetFilters()));
    } else if (games.length && (query || category.value || favoritesOnly)) {
      empty.append(button("清除筛选，重新逛逛", "library-empty-action", () => resetFilters()));
    } else if (mode === "pvp" && games.length && !games.some(game => game.pvp === true)) {
      empty.append(button("切回单人玩", "library-empty-action", () => chooseMode("solo")));
    }
  }

  function setRandomLabel(text) {
    randomLabel.textContent = text;
  }

  function stopRandomFeedback() {
    if (randomTimer !== null) {
      clearTimeout(randomTimer);
      randomTimer = null;
    }
    randomButton.classList.remove("is-rolling");
    randomButton.removeAttribute("aria-busy");
    randomButton.removeAttribute("aria-disabled");
  }

  function syncRandomButton() {
    const hasGames = games.length > 0;
    const hasResults = hasGames && filteredGames().some(game => modeAllows(game));
    randomButton.hidden = !hasGames;
    // While the dice is rolling, keep the button focusable and its "就它了！"
    // label intact even if a background render/availability update arrives.
    if (randomTimer !== null) {
      randomButton.disabled = false;
      return;
    }
    const enabled = canChoose() && !tableBusy;
    randomButton.disabled = !hasResults || !enabled;
    randomButton.classList.remove("is-rolling");
    randomButton.removeAttribute("aria-busy");
    randomButton.removeAttribute("aria-disabled");
    setRandomLabel(mode === "solo" ? "随机挑一款" : "随机开一桌");
    randomButton.setAttribute("aria-label", mode === "solo" ? "随机挑一款" : "随机开一桌");
    randomButton.title = !hasResults
      ? (hasGames ? (mode === "pvp" ? "当前筛选里没有可开双人对战的游戏" : "当前筛选里没有可选的游戏") : "暂无可选的游戏")
      : !enabled ? (tableBusy ? "正在开桌，稍等一下…" : (availability || "现在还不能开始新游戏"))
      : mode === "solo" ? "从当前结果里随机挑一款" : `从当前结果里随机挑开一桌${mode === "pvp" ? "双人对战" : "多人同乐"}`;
  }

  function rollRandom() {
    if (!dialog.open || randomTimer !== null || !canChoose() || tableBusy) return;
    // Work from the canonical cards currently rendered for the active filters
    // (never the compact recents duplicates) and exclude any disabled card —
    // in PvP mode that means only eligible PvP cards can be drawn.
    const displayed = new Map([...results.querySelectorAll(".library-game")].map(node => [node.dataset.key, !node.disabled]));
    const candidates = filteredGames().filter(game => displayed.get(game.key) === true);
    if (!candidates.length) {
      syncRandomButton();
      return;
    }
    // Avoid repeating the previous random pick while there is any alternative.
    const pool = candidates.length > 1 ? candidates.filter(game => game.key !== lastRandomKey) : candidates;
    const choices = pool.length ? pool : candidates;
    const pick = choices[Math.floor(Math.random() * choices.length)];
    lastRandomKey = pick.key;
    randomButton.classList.add("is-rolling");
    randomButton.setAttribute("aria-busy", "true");
    randomButton.setAttribute("aria-disabled", "true");
    randomButton.setAttribute("aria-label", `就它了：${pick.name}`);
    randomButton.title = `随机选中：${pick.name}`;
    setRandomLabel("就它了！");
    randomTimer = setTimeout(() => {
      randomTimer = null;
      stopRandomFeedback();
      syncRandomButton();
      // Re-check at launch time: availability or the rendered result set may
      // have changed during the short dice reveal.
      const card = [...results.querySelectorAll(".library-game")].find(node => node.dataset.key === pick.key);
      if (dialog.open && canChoose() && !tableBusy && card && !card.disabled) launch(pick);
    }, RANDOM_REVEAL_MS);
  }

  // Single source of truth for "what can be clicked right now": mode eligibility
  // (PvP), canChooseGame(), an in-flight createTable, and the availability note.
  // Cards, recent buttons, random, mode buttons and the Enter hint all read it.
  function syncTableState() {
    const enabled = canChoose();
    const interactive = enabled && !tableBusy;
    const byKey = new Map(games.map(game => [game.key, game]));
    for (const item of results.querySelectorAll(".library-game")) {
      item.disabled = !interactive || !modeAllows(byKey.get(item.dataset.key));
    }
    for (const item of results.querySelectorAll(".library-recent-game")) {
      item.disabled = !interactive || !modeAllows(byKey.get(item.dataset.recentKey));
    }
    if (tableBusy) dialog.setAttribute("aria-busy", "true");
    else dialog.removeAttribute("aria-busy");
    const message = enabled ? "" : availability;
    if (status.textContent !== message) status.textContent = message;
    status.hidden = !message;
    if (hint) hint.hidden = !(singleMatch && interactive);
    syncRandomButton();
    syncModeUI();
  }

  function syncAvailability(reason = availability) {
    availability = reason;
    if (!dialog.open) {
      syncRandomButton();
      syncModeUI();
      return;
    }
    syncTableState();
  }

  function focusedControl() {
    const node = document.activeElement;
    if (!node || !results.contains(node)) return null;
    const key = node.dataset.key || node.dataset.recentKey || node.dataset.favoriteKey;
    if (!key) return null;
    const recent = Boolean(node.closest(".library-recent"));
    const favorite = node.classList.contains("library-favorite");
    const pool = favorite
      ? [...results.querySelectorAll(".library-favorite")].filter(item => Boolean(item.closest(".library-recent")) === recent)
      : [];
    return {
      key,
      region: recent ? "recent" : "main",
      favorite,
      index: pool.indexOf(node),
    };
  }

  function restoreFocus(target) {
    let node = null;
    if (target.region === "recent") {
      const scope = results.querySelector(".library-recent");
      const selector = target.favorite ? ".library-favorite" : ".library-recent-game";
      node = scope && [...scope.querySelectorAll(selector)]
        .find(item => (target.favorite ? item.dataset.favoriteKey : item.dataset.recentKey) === target.key);
    } else if (target.favorite) {
      const pool = [...results.querySelectorAll(".library-favorite")].filter(item => !item.closest(".library-recent"));
      node = pool.find(item => item.dataset.favoriteKey === target.key);
      // Removing a favorite from the "收藏" view deletes its card: continue at
      // the nearest remaining star so keyboard users can keep pruning the list.
      if (!node && favoritesOnly && pool.length) node = pool[Math.min(Math.max(target.index, 0), pool.length - 1)];
    } else {
      node = [...results.querySelectorAll(".library-game")].find(item => item.dataset.key === target.key);
    }
    if (node?.disabled) node = null;
    // Un-starring the last favorite removes its card from the "收藏" view: keep focus on the filter.
    if (!node && target.favorite && favoritesOnly) {
      node = [...(chips?.querySelectorAll(".library-chip") || [])].find(item => item.dataset.value === FAVORITES_FILTER);
    }
    (node || search).focus({ preventScroll: true });
  }

  function render(resetScroll = false) {
    if (!dialog.open) return;
    const query = search.value.trim().toLocaleLowerCase();
    const filtered = filteredGames();
    const focused = focusedControl();
    const scroll = resetScroll ? 0 : content.scrollTop;
    const recentGames = !query && !category.value && !favoritesOnly
      ? recent.map(key => games.find(game => game.key === key))
        .filter(game => Boolean(game) && (mode !== "pvp" || !onlyEligible || modeAllows(game)))
      : [];
    const grouped = new Map();
    for (const game of filtered) {
      if (!grouped.has(game.category_id)) grouped.set(game.category_id, []);
      grouped.get(game.category_id).push(game);
    }
    const sections = [];
    if (recentGames.length) sections.push(recentSection(recentGames));
    for (const definition of categories) {
      const entries = grouped.get(definition.category_id);
      if (!entries) continue;
      const section = el("div", "library-group");
      section.dataset.category = definition.category_id;
      if (!category.value && categories.length > 1) {
        const heading = el("h3", "library-group-title");
        heading.append(el("span", "library-group-dot"), el("span", "library-group-name", definition.category), el("span", "library-group-count", `${entries.length} 款`));
        section.append(heading);
      }
      const grid = el("div", "library-grid");
      grid.append(...entries.map(card));
      section.append(grid);
      sections.push(section);
    }
    results.replaceChildren(...sections);
    const filtering = Boolean(query || category.value || favoritesOnly);
    const eligibleCount = baseFilteredGames().filter(game => modeAllows(game)).length;
    if (filtered.length) {
      const summary = [
        el("span", "library-count-lead", filtering ? "找到 " : "共 "),
        el("strong", "library-count-number", String(filtered.length)),
        el("span", "library-count-unit", mode === "pvp" && onlyEligible ? " 款可开双人桌" : " 款游戏"),
      ];
      if (filtering && games.length) summary.push(el("span", "library-count-total", ` · 全库 ${games.length} 款`));
      if (mode === "pvp" && !onlyEligible) summary.push(el("span", "library-count-mode", ` · 可开双人桌 ${eligibleCount} 款`));
      if (recentGames.length) summary.push(el("span", "library-count-recent", ` · 最近玩过 ${recentGames.length} 款`));
      count.replaceChildren(...summary);
      count.hidden = false;
    } else {
      count.replaceChildren();
      count.hidden = true;
    }
    if (searchClear) searchClear.hidden = !search.value;
    clear.hidden = !filtering;
    recordsClear.hidden = !clearRecords || (!records.size && !history.length);
    empty.hidden = Boolean(filtered.length);
    if (!filtered.length) renderEmpty();
    renderModeEmpty(mode === "pvp" && filtered.length > 0 && eligibleCount === 0);
    syncAchievements();
    singleMatch = filtered.length === 1 && modeAllows(filtered[0]);
    syncEligibleToggle();
    syncAvailability();
    if (focused) restoreFocus(focused);
    content.scrollTop = scroll;
  }

  function openLibrary() {
    stopRandomFeedback();
    // 开桌方式只活在这一次打开期间：默认回到单人；若上一张开桌请求还没结束
    // （例如用户提前关闭了库），先保持 busy 与当前模式直到它 settle。
    if (!tableBusy) {
      mode = "solo";
      onlyEligible = true;
      clearTableStatus();
    }
    if (!dialog.open) dialog.showModal();
    renderChips();
    render();
    content.scrollTop = 0;
    revealCurrent();
    if (window.matchMedia?.("(hover: hover) and (pointer: fine)").matches) search.focus({ preventScroll: true });
  }

  function revealCurrent() {
    const target = results.querySelector('.library-game[aria-current="true"], .library-game[data-state="recommended"]');
    if (!target) return;
    const offset = node => {
      let top = 0;
      for (let current = node; current && current !== document.body; current = current.offsetParent) top += current.offsetTop;
      return top;
    };
    const base = offset(content);
    const anchor = target.closest(".library-group")?.querySelector(".library-group-title") || target;
    const anchorTop = offset(anchor) - base;
    let scroll = content.scrollTop;
    if (anchorTop - scroll < 0 || anchorTop - scroll + 140 > content.clientHeight) scroll = Math.max(0, anchorTop - 8);
    const targetTop = offset(target) - base;
    if (targetTop - scroll < 0 || targetTop - scroll + target.offsetHeight > content.clientHeight) {
      scroll = Math.max(0, targetTop - Math.max(0, Math.floor((content.clientHeight - target.offsetHeight) / 2)));
    }
    content.scrollTop = scroll;
  }

  for (const launcher of launchers) {
    launcher.addEventListener("click", openLibrary);
  }
  category.addEventListener("change", () => {
    favoritesOnly = false;
    syncChips();
    render(true);
  });
  search.addEventListener("input", () => render(true));
  searchClear?.addEventListener("click", resetSearch);
  clear.addEventListener("click", () => resetFilters());
  dialog.addEventListener("click", event => {
    if (event.target === dialog) dialog.close();
  });
  dialog.addEventListener("close", () => {
    // Escape, backdrop, close button or a launch all land here: never let a
    // pending dice roll fire after the dialog is gone or leave stale feedback.
    if (historyDialog?.open) historyDialog.close("library-closed");
    stopRandomFeedback();
    if (!tableBusy) {
      mode = "solo";
      onlyEligible = true;
      clearTableStatus();
    }
    dialog.removeAttribute("aria-busy");
    syncRandomButton();
    syncModeUI();
    hideRecordsFeedback();
  });
  if (chips) {
    chips.addEventListener("keydown", event => {
      const node = event.target.closest?.(".library-chip");
      if (!node) return;
      const list = [...chips.querySelectorAll(".library-chip")];
      const index = list.indexOf(node);
      let next = null;
      if (event.key === "ArrowRight" || event.key === "ArrowDown") next = list[(index + 1) % list.length];
      else if (event.key === "ArrowLeft" || event.key === "ArrowUp") next = list[(index - 1 + list.length) % list.length];
      else if (event.key === "Home") next = list[0];
      else if (event.key === "End") next = list[list.length - 1];
      else if (event.key === " " || event.key === "Enter") {
        event.preventDefault();
        chooseChip(node.dataset.value);
        return;
      }
      if (!next) return;
      event.preventDefault();
      chooseChip(next.dataset.value, true);
    });
  }
  search.addEventListener("keydown", event => {
    if (event.isComposing) return;
    if (event.key === "Enter") {
      event.preventDefault();
      const matches = results.querySelectorAll(".library-game");
      if (matches.length === 1 && !matches[0].disabled) matches[0].click();
      else if (matches.length) matches[0].focus();
    }
    if (event.key === "Escape") {
      event.preventDefault();
      dialog.close();
    }
  });

  // ---------- 对局手账 wiring ----------
  historyOpen?.addEventListener("click", openHistory);
  get("history-close")?.addEventListener("click", () => historyDialog?.close("done"));
  get("history-done")?.addEventListener("click", () => historyDialog?.close("done"));
  historyDialog?.addEventListener("click", event => {
    if (event.target === historyDialog) historyDialog.close("done");
  });
  historyDialog?.addEventListener("close", () => {
    if (!dialog.open || !historyOpen) return;
    if (historyDialog.returnValue === "pick") {
      content.scrollTop = 0;
      search.focus({ preventScroll: true });
      return;
    }
    if (historyDialog.returnValue !== "library-closed") historyOpen.focus({ preventScroll: true });
  });
  get("history-pick")?.addEventListener("click", () => {
    historyDialog?.close("pick");
  });

  return {
    update(nextGames, nextRoom, suggestion = "", nextRecords = {}, nextHistory = []) {
      const signature = JSON.stringify(nextGames);
      const catalogChanged = signature !== catalogSignature;
      const cleanRecords = readRecords(nextRecords);
      const nextRecordsSignature = JSON.stringify([...cleanRecords]);
      const recordsChanged = nextRecordsSignature !== recordsSignature;
      const cleanHistory = readHistory(nextHistory);
      const nextHistorySignature = JSON.stringify(cleanHistory);
      const historyChanged = nextHistorySignature !== historySignature;
      const selectionChanged = room?.game !== nextRoom?.game || room?.phase !== nextRoom?.phase || recommended !== suggestion;
      if (catalogChanged) {
        catalogSignature = signature;
        games = nextGames;
        updateCategories();
      }
      room = nextRoom;
      recommended = suggestion;
      if (recordsChanged) {
        records = cleanRecords;
        recordsSignature = nextRecordsSignature;
      }
      if (historyChanged) {
        history = cleanHistory;
        historySignature = nextHistorySignature;
        syncHistoryBadge();
        if (historyDialog?.open) renderHistory();
      }
      if (catalogChanged || selectionChanged || recordsChanged || historyChanged) render();
    },
    syncAvailability,
    remember,
    clearRecent,
  };
}

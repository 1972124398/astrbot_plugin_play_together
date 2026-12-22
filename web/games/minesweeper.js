// 扫雷 renderer: 9x9 board, three mine-count levels, per-level best times,
// touch-friendly flagging and chording.  The server owns every rule.  This
// module only draws the public view and submits through api.move:
//   {"action": "reveal" | "flag" | "chord", "index": 0-80}
//   {"action": "level", "value": "easy" | "standard" | "expert"}
import { el } from "../ui.js";

const ROWS = 9;
const COLS = 9;
const CELL_COUNT = ROWS * COLS;
const MINES = 10;
const SAFE_TOTAL = 71;

const DIFFICULTY_IDS = ["easy", "standard", "expert"];
const DEFAULT_DIFFICULTY = "standard";
const FALLBACK_DIFFICULTIES = [
  { id: "easy", name: "轻松", mines: 8 },
  { id: "standard", name: "标准", mines: 10 },
  { id: "expert", name: "挑战", mines: 13 },
];
const MAX_BEST_TIME = 24 * 60 * 60;

const LONG_PRESS_MS = 460;
const MOVE_CANCEL_PX = 12;
const TICK_MS = 250;
const FRESH_MS = 780;
const SHAKE_MS = 480;
const CELEBRATE_MS = 1100;

const STATUSES = new Set(["ready", "playing", "won", "lost", "stopped"]);
const TERMINAL_STATUSES = new Set(["won", "lost", "stopped"]);
const EVENT_TYPES = new Set([
  "start", "reveal", "flag", "unflag", "chord", "hint", "win", "hit_mine", "stopped",
]);

let renderCount = 0;

const NEIGHBORS = Array.from({ length: CELL_COUNT }, (_, index) => {
  const row = Math.floor(index / COLS);
  const col = index % COLS;
  const list = [];
  for (let dr = -1; dr <= 1; dr += 1) {
    for (let dc = -1; dc <= 1; dc += 1) {
      if (dr === 0 && dc === 0) continue;
      const r = row + dr;
      const c = col + dc;
      if (r >= 0 && r < ROWS && c >= 0 && c < COLS) list.push(r * COLS + c);
    }
  }
  return list;
});

function isInt(value) {
  return typeof value === "number" && Number.isInteger(value);
}

function isIndex(value) {
  return isInt(value) && value >= 0 && value < CELL_COUNT;
}

function clampInt(value, low, high, fallback = low) {
  if (typeof value !== "number" || !Number.isFinite(value)) return fallback;
  return Math.min(high, Math.max(low, Math.round(value)));
}

function positionText(index) {
  return `第 ${Math.floor(index / COLS) + 1} 行第 ${(index % COLS) + 1} 列`;
}

function formatTime(seconds) {
  const total = Math.max(0, isInt(seconds) ? seconds : 0);
  const minutes = Math.floor(total / 60);
  return `${String(minutes).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
}

function nowMs() {
  // Wall-clock milliseconds are compared with the server's started_at epoch
  // seconds, so a page refresh can resume the timer without drifting.
  return Date.now();
}

function validBestTime(value) {
  return isInt(value) && value >= 1 && value <= MAX_BEST_TIME;
}

function prefersReducedMotion() {
  try {
    return typeof globalThis.matchMedia === "function"
      && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

function normalizeEvent(raw) {
  if (!raw || typeof raw !== "object") return { seq: 0, type: "start" };
  const event = {
    seq: isInt(raw.seq) ? raw.seq : 0,
    type: EVENT_TYPES.has(raw.type) ? raw.type : "start",
  };
  if (isIndex(raw.index)) event.index = raw.index;
  if (Array.isArray(raw.indices)) {
    event.indices = raw.indices.filter(isIndex);
  }
  if (raw.cause === "reveal" || raw.cause === "chord") event.cause = raw.cause;
  if (typeof raw.flagged === "boolean") event.flagged = raw.flagged;
  if (typeof raw.first === "boolean") event.first = raw.first;
  if (isIndex(raw.from)) event.from = raw.from;
  if (typeof raw.new_best === "boolean") event.newBest = raw.new_best;
  return event;
}

function normalizeView(source, room) {
  const view = source && typeof source === "object" ? source : {};
  const phase = typeof room?.phase === "string" ? room.phase : "playing";
  const ended = view.ended === true;
  const rawGrid = Array.isArray(view.grid) ? view.grid : [];
  const grid = Array.from({ length: CELL_COUNT }, (_, index) => {
    const raw = rawGrid[index] && typeof rawGrid[index] === "object" ? rawGrid[index] : {};
    const revealed = raw.revealed === true;
    const flag = raw.flag === true;
    const count = revealed && isInt(raw.count) && raw.count >= 0 && raw.count <= 8 ? raw.count : null;
    // The server only sends mine data once the round truly ended.  Even if a
    // future projection were careless, never render a mine before that gate.
    const mine = ended ? (raw.mine === true ? true : raw.mine === false ? false : null) : null;
    return { index, row: Math.floor(index / COLS), col: index % COLS, revealed, flag, count, mine };
  });

  let status = STATUSES.has(view.status)
    ? view.status
    : (phase === "finished" ? "stopped" : "playing");
  let finished = view.finished === true || TERMINAL_STATUSES.has(status) || phase === "finished";
  if (phase === "finished" && !TERMINAL_STATUSES.has(status)) {
    status = ended ? status : "stopped";
    finished = true;
  }

  // Difficulty + per-level best times.  Anything missing or malformed (for
  // example a view cached by 0.23.0 before levels existed) falls back to the
  // standard ten-mine board with no records rather than breaking the renderer.
  const rawMetrics = Array.isArray(view.difficulties) ? view.difficulties : [];
  const metricMap = new Map();
  for (const entry of rawMetrics) {
    if (entry && typeof entry === "object" && DIFFICULTY_IDS.includes(entry.id)) {
      metricMap.set(entry.id, entry);
    }
  }
  const rawBest = view.best_times && typeof view.best_times === "object" && !Array.isArray(view.best_times)
    ? view.best_times : {};
  const difficulties = FALLBACK_DIFFICULTIES.map(fallback => {
    const entry = metricMap.get(fallback.id) || {};
    const entryMines = isInt(entry.mines) && entry.mines > 0 && entry.mines < CELL_COUNT
      ? entry.mines : fallback.mines;
    const entrySafe = isInt(entry.safe_total) && entry.safe_total >= 0 && entry.safe_total <= CELL_COUNT
      ? entry.safe_total : CELL_COUNT - entryMines;
    let bestTime = validBestTime(entry.best_time) ? entry.best_time : null;
    if (bestTime === null && validBestTime(rawBest[fallback.id])) bestTime = rawBest[fallback.id];
    return {
      id: fallback.id,
      name: typeof entry.name === "string" && entry.name.trim() ? entry.name : fallback.name,
      mines: entryMines,
      safeTotal: entrySafe,
      bestTime,
    };
  });
  const difficulty = typeof view.difficulty === "string" && DIFFICULTY_IDS.includes(view.difficulty)
    ? view.difficulty : DEFAULT_DIFFICULTY;
  const selected = difficulties.find(item => item.id === difficulty) || difficulties[1];
  const mines = isInt(view.mines) && view.mines > 0 && view.mines < CELL_COUNT
    ? view.mines : selected.mines;
  const safeTotal = isInt(view.safe_total) && view.safe_total >= 0
    ? view.safe_total : Math.max(0, CELL_COUNT - mines);
  let bestTime = null;
  if (validBestTime(view.best_time)) bestTime = view.best_time;
  else if (selected.bestTime !== null) bestTime = selected.bestTime;
  else if (validBestTime(rawBest[selected.id])) bestTime = rawBest[selected.id];
  const newBest = status === "won" && view.new_best === true;
  const startedAt = typeof view.started_at === "number"
    && Number.isFinite(view.started_at) && view.started_at > 0 ? view.started_at : null;
  const flagsUsed = isInt(view.flags_used)
    ? clampInt(view.flags_used, 0, mines, 0) : grid.filter(cell => cell.flag).length;
  const flagsLeft = isInt(view.flags_left)
    ? clampInt(view.flags_left, 0, mines, 0) : Math.max(0, mines - flagsUsed);
  const revealedCount = isInt(view.revealed_count)
    ? clampInt(view.revealed_count, 0, safeTotal, 0) : grid.filter(cell => cell.revealed).length;
  const rawHint = isIndex(view.hint) ? view.hint : null;
  const hint = rawHint !== null && !TERMINAL_STATUSES.has(status)
    && !grid[rawHint].revealed && !grid[rawHint].flag ? rawHint : null;
  const allMines = ended && Array.isArray(view.all_mines)
    ? view.all_mines.filter(isIndex) : [];
  return {
    difficulty: selected.id,
    difficultyName: selected.name,
    difficulties,
    mines,
    safeTotal,
    bestTime,
    newBest,
    flagsUsed,
    flagsLeft,
    revealedCount,
    moves: isInt(view.moves) && view.moves >= 0 ? view.moves : 0,
    elapsed: isInt(view.elapsed) && view.elapsed >= 0 ? view.elapsed : 0,
    started: view.started === true,
    startedAt,
    status,
    ended,
    finished,
    outcome: typeof view.outcome === "string" ? view.outcome : "",
    exploded: ended && isIndex(view.exploded) ? view.exploded : null,
    hint,
    grid,
    allMines,
    lastEvent: normalizeEvent(view.last_event),
  };
}

function buildStatus(model, phase, localNote) {
  if (localNote) return localNote;
  const { status, lastEvent: event, revealedCount, safeTotal, elapsed, moves, flagsLeft, hint, mines } = model;
  if (phase === "paused" && !model.finished) {
    return "对局已暂停，点“继续游戏”回来接着排雷。";
  }
  if (status === "won") {
    const base = `清场成功！${revealedCount}/${safeTotal} 个安全格全部排完，用时 ${formatTime(elapsed)}、${moves} 步，${mines} 颗雷都标出来了。`;
    if (model.newBest && model.bestTime !== null) {
      return `${base}新纪录！「${model.difficultyName}」最佳用时刷新为 ${formatTime(model.bestTime)}。点“再来一局”可以继续挑战。`;
    }
    if (model.bestTime !== null) {
      return `${base}本局没有刷新纪录，「${model.difficultyName}」最佳用时仍是 ${formatTime(model.bestTime)}。点“再来一局”再快一点。`;
    }
    return `${base}点“再来一局”重新布雷。`;
  }
  if (status === "lost") {
    const bestNote = model.bestTime !== null
      ? `「${model.difficultyName}」最佳用时 ${formatTime(model.bestTime)} 保持不变。` : "";
    if (event.type === "hit_mine" && isIndex(event.index)) {
      const lead = event.cause === "chord" ? "和值展开时踩到雷了" : "踩到雷了";
      return `${lead}：${positionText(event.index)}。本局排查 ${revealedCount}/${safeTotal} 个安全格，用时 ${formatTime(elapsed)}、${moves} 步。${bestNote}点“再来一局”重新布雷。`;
    }
    return `这一局踩到雷了：已排查 ${revealedCount}/${safeTotal} 个安全格，用时 ${formatTime(elapsed)}。${bestNote}点“再来一局”重新布雷。`;
  }
  if (status === "stopped") {
    return `这一局先收在这里：已排查 ${revealedCount}/${safeTotal} 个安全格，用时 ${formatTime(elapsed)}。点“再来一局”重新布雷。`;
  }
  if (model.finished || phase === "finished") return "这一局已经结束，点“再来一局”重新布雷。";
  if (hint !== null) {
    return "提示已标出：金色高亮的那一格一定安全，翻牌或插旗后提示会收起。";
  }
  switch (event.type) {
    case "reveal": {
      const opened = Array.isArray(event.indices) ? event.indices.length : 1;
      const where = isIndex(event.index) ? positionText(event.index) : "一格";
      if (event.first) {
        return `首击安全，雷区已经布好：翻开${where}，展开 ${opened} 格。已排查 ${revealedCount}/${safeTotal} 个安全格。`;
      }
      return `翻开${where}，展开 ${opened} 格。已排查 ${revealedCount}/${safeTotal} 个安全格。`;
    }
    case "chord": {
      const opened = Array.isArray(event.indices) ? event.indices.length : 0;
      const where = isIndex(event.index) ? positionText(event.index) : "数字格";
      return `对${where}执行和值展开，翻开 ${opened} 格。已排查 ${revealedCount}/${safeTotal} 个安全格。`;
    }
    case "flag":
      return isIndex(event.index)
        ? `在${positionText(event.index)}插上一面小旗，剩余雷数 ${flagsLeft}。`
        : `插上一面小旗，剩余雷数 ${flagsLeft}。`;
    case "unflag":
      return isIndex(event.index)
        ? `取下${positionText(event.index)}的小旗，剩余雷数 ${flagsLeft}。`
        : `取下小旗，剩余雷数 ${flagsLeft}。`;
    case "hint":
      return isIndex(event.index)
        ? `提示：${positionText(event.index)}一定安全，可以放心翻开。`
        : "提示已更新，看看标出的安全格。";
    case "stopped":
      return `这一局先收在这里：已排查 ${revealedCount}/${safeTotal} 个安全格。点“再来一局”重新布雷。`;
    case "start":
    default: {
      const bestLine = model.bestTime !== null
        ? `最佳 ${formatTime(model.bestTime)}，等你刷新；`
        : `尚无最佳，首胜即纪录；`;
      return `首击必安全：当前「${model.difficultyName}」${mines} 雷，${bestLine}点开任意一格开始；首击前可切换难度，长按/右键可插旗，数字格再点一次可和值展开。`;
    }
  }
}

export function render(root, room, api) {
  const uid = ++renderCount;
  const boardId = `minesweeper-board-${uid}`;
  const statusId = `minesweeper-status-${uid}`;

  // ------------------------------------------------------------- shell / side
  const stage = el("section", "minesweeper-stage");
  stage.dataset.phase = "playing";
  stage.dataset.status = "ready";
  stage.setAttribute("aria-label", "扫雷");

  const side = el("aside", "ms-side");

  const brand = el("header", "ms-brand");
  const brandMark = el("span", "ms-brand-mark", "✹");
  brandMark.setAttribute("aria-hidden", "true");
  const brandCopy = el("div", "ms-brand-copy");
  brandCopy.append(
    el("p", "ms-eyebrow", "MINEFIELD · 9 × 9"),
    el("h2", "ms-title", "松庭雷区"),
  );
  brand.append(brandMark, brandCopy);

  function makeStat(kind, label, mark, initial) {
    const card = el("div", `ms-stat ms-stat-${kind}`);
    const head = el("span", "ms-stat-label");
    const icon = el("span", "ms-stat-mark", mark);
    icon.setAttribute("aria-hidden", "true");
    head.append(icon, document.createTextNode(label));
    const value = el("strong", "ms-stat-value", initial);
    card.append(head, value);
    return { card, value };
  }

  const hud = el("div", "ms-hud");
  hud.setAttribute("role", "group");
  hud.setAttribute("aria-label", "扫雷统计");
  const minesStat = makeStat("mines", "剩余雷数", "⚑", String(MINES));
  const timeStat = makeStat("time", "用时", "◷", "00:00");
  const progressStat = makeStat("progress", "排查进度", "◇", "");
  const progressStrong = el("span", "ms-progress-value", "0");
  const progressTotal = el("span", "ms-progress-total", ` / ${SAFE_TOTAL}`);
  progressStat.value.append(progressStrong, progressTotal);
  hud.append(minesStat.card, timeStat.card, progressStat.card);

  const track = el("div", "ms-progress-track");
  track.setAttribute("role", "progressbar");
  track.setAttribute("aria-valuemin", "0");
  track.setAttribute("aria-valuemax", String(SAFE_TOTAL));
  track.setAttribute("aria-valuenow", "0");
  track.setAttribute("aria-label", `已排查 0 / ${SAFE_TOTAL} 个安全格`);
  const fill = el("span", "ms-progress-fill");
  track.append(fill);

  // Difficulty selector: three radio-like pills, unlocked before the first
  // reveal and shown locked (but still informative) for the rest of the round.
  const levels = el("div", "ms-levels");
  levels.setAttribute("role", "radiogroup");
  levels.setAttribute("aria-label", "难度选择：首击前可切换，首击后锁定");
  const levelsHead = el("div", "ms-levels-head");
  const levelsTitle = el("span", "ms-levels-title", "难度");
  const levelsNote = el("span", "ms-levels-note", "首击前可切换");
  levelsHead.append(levelsTitle, levelsNote);
  const levelsList = el("div", "ms-levels-list");
  const levelButtons = new Map();
  FALLBACK_DIFFICULTIES.forEach((fallback, order) => {
    const button = el("button", "ms-level");
    button.type = "button";
    button.dataset.level = fallback.id;
    button.setAttribute("role", "radio");
    button.setAttribute("aria-checked", "false");
    button.setAttribute("aria-pressed", "false");
    button.setAttribute("aria-keyshortcuts", String(order + 1));
    const top = el("span", "ms-level-top");
    const name = el("span", "ms-level-name", fallback.name);
    const mineText = el("span", "ms-level-mines", `${fallback.mines} 雷`);
    top.append(name, mineText);
    const best = el("span", "ms-level-best");
    const bestLabel = el("span", "ms-level-best-label", "最佳");
    const bestTime = el("span", "ms-level-best-time", "—");
    best.append(bestLabel, bestTime);
    const mark = el("span", "ms-level-mark", "✦");
    mark.setAttribute("aria-hidden", "true");
    button.append(top, best, mark);
    button.addEventListener("click", event => onLevelClick(event, fallback.id));
    button.addEventListener("keydown", event => onLevelKeyDown(event, fallback.id));
    levelsList.append(button);
    levelButtons.set(fallback.id, { id: fallback.id, button, name, mineText, bestTime, mark });
  });
  levels.append(levelsHead, levelsList);

  // Current-level best time + lightweight "new record" emphasis at the end.
  const record = el("div", "ms-record");
  record.setAttribute("role", "group");
  record.setAttribute("aria-label", "当前难度最佳用时");
  const recordIcon = el("span", "ms-record-icon", "✦");
  recordIcon.setAttribute("aria-hidden", "true");
  const recordLabel = el("span", "ms-record-label", "最佳用时");
  const recordValue = el("strong", "ms-record-value", "尚无纪录");
  const recordBadge = el("span", "ms-record-badge", "新纪录");
  recordBadge.hidden = true;
  record.append(recordIcon, recordLabel, recordValue, recordBadge);

  const controls = el("div", "ms-controls");
  const flagToggle = el("button", "ms-flag-toggle");
  flagToggle.type = "button";
  flagToggle.setAttribute("aria-pressed", "false");
  flagToggle.setAttribute("aria-keyshortcuts", "F");
  const toggleIcon = el("span", "ms-toggle-icon", "⚑");
  toggleIcon.setAttribute("aria-hidden", "true");
  const toggleCopy = el("span", "ms-toggle-copy");
  const toggleTitle = el("strong", "ms-toggle-title", "插旗模式");
  const toggleHint = el("small", "ms-toggle-hint", "已关闭 · 点击翻开格子");
  toggleCopy.append(toggleTitle, toggleHint);
  const toggleState = el("span", "ms-toggle-state", "关");
  flagToggle.append(toggleIcon, toggleCopy, toggleState);
  flagToggle.addEventListener("click", () => setFlagMode(!flagMode));
  controls.append(flagToggle);

  const tip = el("p", "ms-tip", "点格翻开 · 长按或右键插旗 · 再点数字可和值展开 · F 切换插旗模式 · 首击前 1/2/3 换难度");

  side.append(brand, hud, track, levels, record, controls, tip);

  // ---------------------------------------------------------------- board
  const main = el("div", "ms-main");
  const boardArea = el("div", "ms-board-area");
  const boardFrame = el("div", "ms-board-frame");
  const board = el("div", "ms-board");
  board.id = boardId;
  board.setAttribute("role", "group");
  board.setAttribute("aria-label", `扫雷棋盘：${ROWS} 行 ${COLS} 列，共 ${CELL_COUNT} 格，${MINES} 颗雷`);
  board.setAttribute("aria-describedby", statusId);

  const cells = Array.from({ length: CELL_COUNT }, (_, index) => {
    const node = el("button", "ms-cell");
    node.type = "button";
    node.dataset.index = String(index);
    const glyph = el("span", "ms-cell-glyph");
    glyph.setAttribute("aria-hidden", "true");
    const mark = el("span", "ms-cell-mark");
    mark.setAttribute("aria-hidden", "true");
    const spark = el("span", "ms-cell-spark", "✦");
    spark.setAttribute("aria-hidden", "true");
    node.append(glyph, mark, spark);
    node.addEventListener("click", event => onCellClick(event, index));
    node.addEventListener("pointerdown", event => onPointerDown(event, index));
    node.addEventListener("pointermove", event => onPointerMove(event, index));
    node.addEventListener("pointerup", clearLongPress);
    node.addEventListener("pointercancel", clearLongPress);
    node.addEventListener("pointerleave", clearLongPress);
    node.addEventListener("contextmenu", event => onContextMenu(event, index));
    board.append(node);
    return { node, glyph, mark };
  });
  boardFrame.append(board);
  boardArea.append(boardFrame);

  const foot = el("div", "ms-foot");
  const hintBox = el("p", "ms-hint");
  hintBox.hidden = true;
  const hintIcon = el("span", "ms-hint-icon", "✦");
  hintIcon.setAttribute("aria-hidden", "true");
  const hintText = el("span", "ms-hint-text");
  hintBox.append(hintIcon, hintText);
  const status = el("p", "ms-status");
  status.id = statusId;
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  status.setAttribute("aria-atomic", "true");
  status.tabIndex = -1;
  foot.append(hintBox, status);

  main.append(boardArea, foot);
  stage.append(side, main);
  root.append(stage);

  stage.addEventListener("keydown", event => {
    if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === "f" || event.key === "F") {
      event.preventDefault();
      if (event.repeat) return;
      setFlagMode(!flagMode);
      return;
    }
    if (event.key === "1" || event.key === "2" || event.key === "3") {
      if (!isLevelPlayable()) return;
      const target = DIFFICULTY_IDS[Number(event.key) - 1];
      if (!target) return;
      event.preventDefault();
      if (event.repeat) return;
      focusLevel(target);
      selectLevel(target, true);
    }
  });

  // ---------------------------------------------------------------- state
  let destroyed = false;
  let currentRoom = null;
  let currentModel = null;
  let lastRoomId = "";
  let lastRevision = null;
  let lastEventSeq = -1;
  let submitting = false;
  let awaiting = null;
  let flagMode = false;
  let localNote = "";
  let timerBase = { elapsed: 0, at: 0, running: false, startedAt: null };
  let freshTimer = 0;
  let shakeTimer = 0;
  let celebrateTimer = 0;
  let longPress = null;
  let longPressAt = 0;
  let longPressIndex = -1;

  function isPlayable() {
    return Boolean(
      !destroyed && currentRoom && currentModel && !submitting
      && currentRoom.phase === "playing"
      && !currentModel.finished && !TERMINAL_STATUSES.has(currentModel.status),
    );
  }

  function isLevelPlayable() {
    return Boolean(
      !destroyed && currentRoom && currentModel && !submitting
      && currentRoom.phase === "playing"
      && currentModel.status === "ready" && !currentModel.started
      && !currentModel.finished && DIFFICULTY_IDS.includes(currentModel.difficulty),
    );
  }

  function clearLongPress() {
    if (!longPress) return;
    clearTimeout(longPress.timer);
    longPress = null;
  }

  function resetTransientDom() {
    clearTimeout(freshTimer);
    clearTimeout(shakeTimer);
    clearTimeout(celebrateTimer);
    freshTimer = 0;
    shakeTimer = 0;
    celebrateTimer = 0;
    boardFrame.classList.remove("is-shaking", "is-celebrating");
    for (const node of board.querySelectorAll(".is-fresh")) {
      node.classList.remove("is-fresh");
      node.style.removeProperty("--ms-order");
    }
  }

  function resetForRoom() {
    resetTransientDom();
    clearLongPress();
    longPressAt = 0;
    longPressIndex = -1;
    lastRevision = null;
    lastEventSeq = -1;
    submitting = false;
    awaiting = null;
    flagMode = false;
    localNote = "";
    timerBase = { elapsed: 0, at: 0, running: false, startedAt: null };
  }

  function currentElapsed() {
    if (!timerBase.running) return timerBase.elapsed;
    // Server elapsed + local wall-clock delta keeps ticking between updates;
    // the started_at anchor re-derives the value after a re-render/refresh and
    // only joins in when it agrees with the server snapshot (guards clock skew).
    const localDelta = Math.max(0, (nowMs() - timerBase.at) / 1000);
    let value = timerBase.elapsed + localDelta;
    if (typeof timerBase.startedAt === "number" && timerBase.startedAt > 0) {
      const anchored = nowMs() / 1000 - timerBase.startedAt;
      if (anchored >= 0 && Math.abs(anchored - value) <= 3) value = Math.max(value, anchored);
    }
    return Math.floor(value);
  }

  function paintTime() {
    if (destroyed) return;
    const text = formatTime(currentElapsed());
    if (timeStat.value.textContent !== text) timeStat.value.textContent = text;
  }

  const ticker = setInterval(paintTime, TICK_MS);

  function setFlagMode(next) {
    if (!isPlayable()) return;
    flagMode = Boolean(next);
    localNote = flagMode
      ? "插旗模式已开启：点未翻开的格子会插旗或取旗；再按一次关闭后，点击才是翻开。"
      : "插旗模式已关闭：点击未翻开的格子会翻开，长按或右键仍可插旗。";
    paint();
  }

  function focusCell(index) {
    const record = cells[index];
    if (!record || destroyed || !record.node.isConnected) return;
    try {
      record.node.focus({ preventScroll: true });
    } catch {
      record.node.focus();
    }
  }

  function focusStatus() {
    if (destroyed || !status.isConnected) return;
    try {
      status.focus({ preventScroll: true });
    } catch {
      status.focus();
    }
  }

  function focusLevel(id) {
    const record = levelButtons.get(id);
    if (!record || destroyed || !record.button.isConnected || record.button.disabled) return;
    try {
      record.button.focus({ preventScroll: true });
    } catch {
      record.button.focus();
    }
  }

  function dispatchPayload(payload, meta = {}) {
    if (!isPlayable()) return;
    const activeRoom = currentRoom;
    awaiting = {
      action: payload.action,
      index: isInt(payload.index) ? payload.index : null,
      value: typeof payload.value === "string" ? payload.value : null,
      origin: meta.origin || "board",
      keyboard: Boolean(meta.keyboard),
      revision: isInt(activeRoom.revision) ? activeRoom.revision : null,
      roomId: activeRoom.id ?? "",
    };
    submitting = true;
    localNote = "";
    paint();
    let outcome;
    try {
      outcome = api.move(payload);
    } catch {
      const failed = awaiting;
      awaiting = null;
      submitting = false;
      localNote = "这一步没有提交成功，请再试一次。";
      paint();
      if (failed && failed.origin === "level" && currentModel) focusLevel(currentModel.difficulty);
      return;
    }
    Promise.resolve(outcome).then(ok => {
      if (destroyed || ok || !awaiting) return;
      const failed = awaiting;
      awaiting = null;
      submitting = false;
      localNote = "这一步没有提交成功，请再试一次。";
      paint();
      if (failed.origin === "level" && currentModel) focusLevel(currentModel.difficulty);
    }).catch(() => {
      if (destroyed || !awaiting) return;
      const failed = awaiting;
      awaiting = null;
      submitting = false;
      localNote = "这一步没有提交成功，请再试一次。";
      paint();
      if (failed.origin === "level" && currentModel) focusLevel(currentModel.difficulty);
    });
  }

  function submit(action, index, meta = {}) {
    dispatchPayload({ action, index }, meta);
  }

  function selectLevel(id, keyboard = false) {
    if (!isLevelPlayable()) return;
    if (!DIFFICULTY_IDS.includes(id)) return;
    if (currentModel && currentModel.difficulty === id) return;
    dispatchPayload({ action: "level", value: id }, { keyboard, origin: "level" });
  }

  function onLevelClick(event, id) {
    if (destroyed) return;
    selectLevel(id, event.detail === 0);
  }

  function onLevelKeyDown(event, id) {
    if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
    const navigation = ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"];
    if (!navigation.includes(event.key)) return;
    if (!isLevelPlayable()) return;
    const current = currentModel ? currentModel.difficulty : DEFAULT_DIFFICULTY;
    const currentIndex = Math.max(0, DIFFICULTY_IDS.indexOf(current));
    let nextIndex = currentIndex;
    if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
      nextIndex = (currentIndex + DIFFICULTY_IDS.length - 1) % DIFFICULTY_IDS.length;
    } else if (event.key === "ArrowRight" || event.key === "ArrowDown") {
      nextIndex = (currentIndex + 1) % DIFFICULTY_IDS.length;
    } else if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = DIFFICULTY_IDS.length - 1;
    event.preventDefault();
    event.stopPropagation();
    const nextId = DIFFICULTY_IDS[nextIndex];
    if (!nextId) return;
    focusLevel(nextId);
    if (nextId !== current) selectLevel(nextId, true);
  }

  function actOnCell(index, keyboard) {
    if (!isPlayable()) return;
    const model = currentModel;
    const cell = model.grid[index];
    if (!cell) return;
    if (cell.revealed) {
      // Revealed numbers chord on a second activation (click again / Enter).
      if (!isInt(cell.count) || cell.count <= 0) {
        localNote = "这个空格周围没有雷，不需要和值展开。";
        paint();
        return;
      }
      const neighbors = NEIGHBORS[index];
      const flagsAround = neighbors.filter(neighbor => model.grid[neighbor].flag).length;
      if (flagsAround !== cell.count) {
        localNote = `这里是数字 ${cell.count}，周围现在有 ${flagsAround} 面小旗；旗数等于数字时才能和值展开。`;
        paint();
        return;
      }
      const targets = neighbors.filter(neighbor => !model.grid[neighbor].revealed && !model.grid[neighbor].flag);
      if (!targets.length) {
        localNote = "周围已经没有可展开的格子了。";
        paint();
        return;
      }
      submit("chord", index, { keyboard });
      return;
    }
    if (cell.flag || flagMode) {
      submit("flag", index, { keyboard });
      return;
    }
    submit("reveal", index, { keyboard });
  }

  function onCellClick(event, index) {
    if (destroyed) return;
    if (event.detail > 0 && longPressAt && Date.now() - longPressAt < 750 && longPressIndex === index) {
      longPressAt = 0;
      longPressIndex = -1;
      return;
    }
    if (event.detail > 0) {
      longPressAt = 0;
      longPressIndex = -1;
    }
    actOnCell(index, event.detail === 0);
  }

  function onPointerDown(event, index) {
    if (destroyed || !isPlayable()) return;
    if (event.pointerType === "mouse" && event.button !== 0) return;
    const cell = currentModel.grid[index];
    if (!cell || cell.revealed) return;
    clearLongPress();
    const pointerId = event.pointerId;
    longPress = {
      index,
      pointerId,
      x: typeof event.clientX === "number" ? event.clientX : 0,
      y: typeof event.clientY === "number" ? event.clientY : 0,
      timer: setTimeout(() => {
        longPress = null;
        if (destroyed || !isPlayable()) return;
        longPressAt = Date.now();
        longPressIndex = index;
        try {
          if (typeof navigator !== "undefined" && typeof navigator.vibrate === "function") navigator.vibrate(8);
        } catch {
          /* Haptics are optional. */
        }
        submit("flag", index, { keyboard: false });
      }, LONG_PRESS_MS),
    };
  }

  function onPointerMove(event, index) {
    if (!longPress || longPress.index !== index || event.pointerId !== longPress.pointerId) return;
    const dx = (typeof event.clientX === "number" ? event.clientX : longPress.x) - longPress.x;
    const dy = (typeof event.clientY === "number" ? event.clientY : longPress.y) - longPress.y;
    if (Math.hypot(dx, dy) > MOVE_CANCEL_PX) clearLongPress();
  }

  function onContextMenu(event, index) {
    event.preventDefault();
    if (destroyed) return;
    if (longPressAt && Date.now() - longPressAt < 750 && longPressIndex === index) {
      longPressAt = 0;
      longPressIndex = -1;
      return;
    }
    if (!isPlayable()) return;
    const cell = currentModel.grid[index];
    if (!cell || cell.revealed) return;
    submit("flag", index, { keyboard: false });
  }

  function animateEvent(event, model) {
    if (prefersReducedMotion()) return;
    if (!event || event.seq <= 0) return;
    if (event.type === "reveal" || event.type === "chord" || event.type === "win") {
      clearTimeout(freshTimer);
      for (const node of board.querySelectorAll(".is-fresh")) {
        node.classList.remove("is-fresh");
        node.style.removeProperty("--ms-order");
      }
      const indices = Array.isArray(event.indices) ? event.indices : [];
      let longest = 0;
      indices.forEach((index, order) => {
        const record = cells[index];
        if (!record) return;
        const capped = Math.min(order, 22);
        record.node.style.setProperty("--ms-order", String(capped));
        record.node.classList.add("is-fresh");
        longest = Math.max(longest, capped);
      });
      const total = FRESH_MS + longest * 14;
      freshTimer = setTimeout(() => {
        freshTimer = 0;
        if (destroyed) return;
        for (const node of board.querySelectorAll(".is-fresh")) {
          node.classList.remove("is-fresh");
          node.style.removeProperty("--ms-order");
        }
      }, total);
    }
    if (event.type === "hit_mine") {
      clearTimeout(shakeTimer);
      boardFrame.classList.remove("is-shaking");
      // Force a reflow so a new explosion can restart the shake.
      void boardFrame.offsetWidth;
      boardFrame.classList.add("is-shaking");
      shakeTimer = setTimeout(() => {
        shakeTimer = 0;
        if (destroyed) return;
        boardFrame.classList.remove("is-shaking");
      }, SHAKE_MS);
    }
    if (event.type === "win" || model.status === "won") {
      clearTimeout(celebrateTimer);
      boardFrame.classList.remove("is-celebrating");
      void boardFrame.offsetWidth;
      boardFrame.classList.add("is-celebrating");
      celebrateTimer = setTimeout(() => {
        celebrateTimer = 0;
        if (destroyed) return;
        boardFrame.classList.remove("is-celebrating");
      }, CELEBRATE_MS);
    }
  }

  // ---------------------------------------------------------------- paint
  function paint() {
    if (destroyed || !currentRoom) return;
    const room = currentRoom;
    const model = normalizeView(room.view, room);
    currentModel = model;
    const phase = typeof room.phase === "string" ? room.phase : "playing";
    const terminal = Boolean(model.finished || phase === "finished");
    const paused = !terminal && phase === "paused";
    const playing = !terminal && !paused;
    const ended = model.ended;
    const reduced = prefersReducedMotion();
    const activeNode = typeof document !== "undefined" ? document.activeElement : null;
    // Native disabled is reserved for a genuinely locked board.  While a move
    // is in flight we only set aria-disabled, so the focused control is not
    // blurred by the optimistic repaint; handlers already guard !submitting.
    const levelUnlocked = playing && model.status === "ready" && !model.started && !model.finished;
    const levelLocked = !levelUnlocked;
    const showNewBest = model.newBest && model.status === "won" && model.bestTime !== null;

    stage.dataset.phase = terminal ? "finished" : paused ? "paused" : "playing";
    stage.dataset.status = model.status;
    stage.classList.toggle("is-won", model.status === "won");
    stage.classList.toggle("is-lost", model.status === "lost");
    stage.classList.toggle("is-stopped", model.status === "stopped");
    stage.classList.toggle("is-ready", model.status === "ready");
    stage.classList.toggle("is-flag-mode", flagMode);
    stage.classList.toggle("is-locked", !playing || submitting);
    stage.classList.toggle("is-level-locked", levelLocked);
    stage.classList.toggle("is-new-best", showNewBest);
    board.setAttribute("aria-label", `扫雷棋盘：${ROWS} 行 ${COLS} 列，共 ${CELL_COUNT} 格，${model.mines} 颗雷，「${model.difficultyName}」难度`);

    // HUD ------------------------------------------------------------------
    const minesText = String(model.flagsLeft);
    if (minesStat.value.textContent !== minesText) minesStat.value.textContent = minesText;
    minesStat.card.classList.toggle("is-empty", model.flagsLeft === 0);
    progressStrong.textContent = String(model.revealedCount);
    progressTotal.textContent = ` / ${model.safeTotal}`;
    const percent = model.safeTotal > 0
      ? Math.max(0, Math.min(100, Math.round((model.revealedCount / model.safeTotal) * 100)))
      : 0;
    fill.style.width = `${percent}%`;
    track.setAttribute("aria-valuemax", String(model.safeTotal));
    track.setAttribute("aria-valuenow", String(Math.min(model.revealedCount, model.safeTotal)));
    track.setAttribute("aria-label", `已排查 ${model.revealedCount} / ${model.safeTotal} 个安全格`);
    progressStat.card.classList.toggle("is-complete", model.safeTotal > 0 && model.revealedCount >= model.safeTotal);
    paintTime();

    // Difficulty pills ------------------------------------------------------
    for (const item of model.difficulties) {
      const entry = levelButtons.get(item.id);
      if (!entry) continue;
      const selected = item.id === model.difficulty;
      entry.button.classList.toggle("is-selected", selected);
      entry.button.classList.toggle("is-locked", levelLocked && selected);
      entry.button.setAttribute("aria-checked", String(selected));
      entry.button.setAttribute("aria-pressed", String(selected));
      entry.button.tabIndex = selected ? 0 : -1;
      if (entry.name.textContent !== item.name) entry.name.textContent = item.name;
      const mineText = `${item.mines} 雷`;
      if (entry.mineText.textContent !== mineText) entry.mineText.textContent = mineText;
      const timeText = item.bestTime === null ? "—" : formatTime(item.bestTime);
      if (entry.bestTime.textContent !== timeText) entry.bestTime.textContent = timeText;
      entry.bestTime.classList.toggle("is-empty", item.bestTime === null);
      const bestLabel = item.bestTime === null ? "暂无最佳" : `最佳 ${formatTime(item.bestTime)}`;
      entry.mark.textContent = selected ? (levelLocked ? "◆" : "✦") : "";
      let label;
      if (selected && levelLocked) {
        label = `${item.name}难度，${item.mines} 颗雷，${bestLabel}，当前难度，本局已锁定`;
      } else if (levelLocked) {
        label = `${item.name}难度，${item.mines} 颗雷，${bestLabel}，本局不可切换`;
      } else {
        label = `${item.name}难度，${item.mines} 颗雷，${bestLabel}${selected ? "，当前已选" : ""}`;
      }
      if (entry.button.getAttribute("aria-label") !== label) entry.button.setAttribute("aria-label", label);
      entry.button.disabled = levelLocked;
      entry.button.setAttribute("aria-disabled", String(levelLocked || submitting));
      if (levelLocked || submitting) entry.button.dataset.gameDisabled = "true";
      else delete entry.button.dataset.gameDisabled;
    }
    levels.classList.toggle("is-locked", levelLocked);
    levelsNote.classList.toggle("is-locked", levelLocked);
    levelsNote.textContent = levelLocked ? "难度已锁定" : submitting ? "正在切换…" : "首击前可切换";
    levels.setAttribute("aria-label", levelLocked
      ? "难度选择：本局已锁定" : "难度选择：首击前可切换，首击后锁定");

    // Best time + new-record emphasis --------------------------------------
    const bestText = model.bestTime === null ? "尚无纪录" : formatTime(model.bestTime);
    if (recordValue.textContent !== bestText) recordValue.textContent = bestText;
    recordValue.classList.toggle("is-empty", model.bestTime === null);
    record.classList.toggle("is-empty", model.bestTime === null);
    record.classList.toggle("is-new-best", showNewBest);
    recordBadge.hidden = !showNewBest;
    const recordText = `最佳用时 · ${model.difficultyName}`;
    if (recordLabel.textContent !== recordText) recordLabel.textContent = recordText;
    record.setAttribute("aria-label", model.bestTime === null
      ? `${model.difficultyName}难度尚无最佳纪录`
      : `${model.difficultyName}难度最佳用时 ${formatTime(model.bestTime)}${showNewBest ? "，本局刷新新纪录" : ""}`);

    // Flag mode toggle ------------------------------------------------------
    flagToggle.classList.toggle("is-on", flagMode);
    flagToggle.setAttribute("aria-pressed", String(flagMode));
    toggleState.textContent = flagMode ? "开" : "关";
    toggleHint.textContent = flagMode ? "已开启 · 点击格子插旗或取旗" : "已关闭 · 点击翻开格子";
    flagToggle.setAttribute("aria-label", flagMode
      ? "插旗模式：已开启，点击未翻开的格子插旗或取旗（快捷键 F）"
      : "插旗模式：已关闭，点击未翻开的格子翻开（快捷键 F）");
    flagToggle.disabled = !playing;
    flagToggle.setAttribute("aria-disabled", String(!playing || submitting));
    if (!playing || submitting) flagToggle.dataset.gameDisabled = "true";
    else delete flagToggle.dataset.gameDisabled;

    // Hint + status ---------------------------------------------------------
    const showHint = model.hint !== null && !terminal;
    hintBox.hidden = !showHint;
    if (showHint) {
      const text = `提示：${positionText(model.hint)}一定安全，可以放心翻开。`;
      if (hintText.textContent !== text) hintText.textContent = text;
    } else if (hintText.textContent) {
      hintText.textContent = "";
    }

    const statusText = buildStatus(model, phase, localNote);
    if (status.textContent !== statusText) status.textContent = statusText;

    // Cells -----------------------------------------------------------------
    const hintIndex = model.hint;
    for (let index = 0; index < CELL_COUNT; index += 1) {
      const cell = model.grid[index];
      const record = cells[index];
      const node = record.node;
      const pos = positionText(index);
      const mine = ended && cell.mine === true;
      const exploded = model.status === "lost" && model.exploded === index;
      const correctFlag = ended && mine && cell.flag;
      const wrongFlag = ended && !mine && cell.flag;
      const missedMine = ended && mine && !cell.flag && !exploded;
      const hinted = hintIndex === index && !cell.revealed && !cell.flag;
      const count = cell.revealed && isInt(cell.count) ? cell.count : 0;
      const hasCount = cell.revealed && count > 0;

      node.classList.toggle("is-revealed", cell.revealed);
      node.classList.toggle("is-flagged", cell.flag);
      node.classList.toggle("is-hint", hinted);
      node.classList.toggle("is-mine", mine);
      node.classList.toggle("is-exploded", exploded);
      node.classList.toggle("is-correct", correctFlag);
      node.classList.toggle("is-wrong", wrongFlag);
      node.classList.toggle("is-missed", missedMine);
      node.classList.toggle("is-blank", cell.revealed && !hasCount);
      node.classList.toggle("has-count", hasCount);
      if (hasCount) node.dataset.count = String(count);
      else delete node.dataset.count;

      let glyph = "";
      let mark = "";
      if (mine) {
        glyph = "✹";
        if (correctFlag) mark = "✓";
      } else if (cell.flag) {
        glyph = "⚑";
        if (wrongFlag) mark = "×";
      } else if (hasCount) {
        glyph = String(count);
      }
      if (record.glyph.textContent !== glyph) record.glyph.textContent = glyph;
      if (record.mark.textContent !== mark) record.mark.textContent = mark;

      let label;
      if (ended) {
        if (exploded) label = `${pos}，地雷，踩中了`;
        else if (mine && cell.flag) label = `${pos}，地雷，已插旗标对`;
        else if (mine) label = `${pos}，地雷，未插旗漏标`;
        else if (cell.flag) label = `${pos}，插错了小旗，这里安全`;
        else if (cell.revealed) label = `${pos}，已翻开，${hasCount ? `数字 ${count}` : "空格"}`;
        else label = `${pos}，未翻开，安全格`;
      } else if (cell.flag) {
        label = `${pos}，已插旗，未翻开`;
      } else if (cell.revealed) {
        if (hasCount) {
          const flagsAround = NEIGHBORS[index].filter(neighbor => model.grid[neighbor].flag).length;
          label = `${pos}，已翻开，数字 ${count}`;
          if (playing) label += `；周围有 ${flagsAround} 面小旗，再按回车或点一次可和值展开`;
        } else {
          label = `${pos}，已翻开，空格`;
        }
      } else if (hinted) {
        label = `${pos}，提示安全格，未翻开`;
      } else {
        label = `${pos}，未翻开`;
      }
      if (paused) label += "，对局已暂停";
      if (submitting) label += "，正在提交";
      if (node.getAttribute("aria-label") !== label) node.setAttribute("aria-label", label);

      const nodeLocked = !playing;
      node.disabled = nodeLocked;
      node.setAttribute("aria-disabled", String(nodeLocked || submitting));
      if (nodeLocked || submitting) node.dataset.gameDisabled = "true";
      else delete node.dataset.gameDisabled;
    }

    // Keep keyboard focus alive: control that just became disabled (round
    // ended, paused, or level locked elsewhere) hands focus to the status line.
    if (activeNode && activeNode.isConnected && activeNode.disabled === true) focusStatus();

    // One-shot event animation ---------------------------------------------
    if (model.lastEvent.seq !== lastEventSeq) {
      const fresh = model.lastEvent.seq > lastEventSeq;
      lastEventSeq = model.lastEvent.seq;
      if (fresh && !reduced) animateEvent(model.lastEvent, model);
    }
  }

  // ---------------------------------------------------------------- update
  function update(nextRoom) {
    if (destroyed || !nextRoom || typeof nextRoom !== "object") return;
    if (!nextRoom.view || typeof nextRoom.view !== "object") return;
    const sameRoom = (nextRoom.id ?? "") === lastRoomId;
    const revision = isInt(nextRoom.revision) ? nextRoom.revision : null;
    if (sameRoom && revision !== null && lastRevision !== null && revision < lastRevision) return;
    const previousModel = currentModel;

    let arrived = null;
    if (!sameRoom) {
      resetForRoom();
    } else if (awaiting) {
      const changedRevision = revision === null || awaiting.revision === null || revision !== awaiting.revision;
      if (changedRevision || awaiting.roomId !== (nextRoom.id ?? "")) arrived = awaiting;
    }
    if (!sameRoom) {
      arrived = awaiting;
    }

    lastRoomId = nextRoom.id ?? "";
    if (revision !== null) lastRevision = revision;
    currentRoom = nextRoom;
    localNote = "";
    if (arrived && awaiting === arrived) {
      awaiting = null;
      submitting = false;
    }

    const model = normalizeView(nextRoom.view, nextRoom);
    const phase = typeof nextRoom.phase === "string" ? nextRoom.phase : "playing";
    const switchedLevel = Boolean(
      sameRoom && previousModel && previousModel.difficulty !== model.difficulty,
    );
    timerBase = {
      elapsed: model.elapsed,
      at: nowMs(),
      startedAt: model.startedAt,
      running: model.started && !model.finished && !TERMINAL_STATUSES.has(model.status) && phase === "playing",
    };
    if (switchedLevel) resetTransientDom();
    currentModel = model;
    localNote = "";
    if (switchedLevel) {
      localNote = `已切换到「${model.difficultyName}」难度：${model.mines} 颗雷、${model.safeTotal} 个安全格，首击前还可以继续切换。`;
    }
    paint();

    const finishedNow = Boolean(model.finished) || phase === "finished";
    if (arrived && arrived.action === "level" && arrived.keyboard) {
      const targetDifficulty = arrived.value;
      queueMicrotask(() => {
        if (destroyed) return;
        if (finishedNow) focusStatus();
        else if (model.status === "ready" && !model.started && model.difficulty === targetDifficulty) {
          focusLevel(targetDifficulty);
        } else {
          // The server refused the switch (for example the level was locked
          // in another tab): surface the explanation and the new state.
          focusStatus();
        }
      });
    } else if (arrived && arrived.keyboard) {
      const target = arrived.index;
      queueMicrotask(() => {
        if (destroyed) return;
        if (finishedNow) focusStatus();
        else focusCell(target);
      });
    }
  }

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    clearInterval(ticker);
    resetTransientDom();
    clearLongPress();
    awaiting = null;
    submitting = false;
    currentRoom = null;
    currentModel = null;
  }

  // Initial paint.  ``update`` also sets up the local clock.
  update(room);
  return { update, destroy };
}

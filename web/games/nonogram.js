// 数织 / Nonogram renderer.  All rules, the clock, records, undo history and
// hints live on the server; this module only draws the public view and submits
// allowlisted JSON through `api.move`:
//
//   {action:"fill"|"cross"|"clear", row, col}   toggle / overwrite / erase
//   {action:"undo"} {action:"reset"} {action:"hint"}
//   {action:"level", value:"easy"|"classic"}    only while ready & untouched
//
// Interaction summary
//   * tap / click a cell to apply the current mode (填色 / 标 ×); applying the
//     same mark again removes it, the other mark is overwritten;
//   * right-click, a long press on touch, or X on a focused cell marks ×;
//   * arrow keys move the roving focus across the board, Home / End jump to
//     the edges, Enter / Space act like a click, F / C switch mode, U or Z undo;
//   * the difficulty capsules are radios; before the first mark, choosing the
//     other tier switches, choosing the current tier asks the server for a new
//     picture of the same tier;
//   * 撤销 / 重来 / 提示 are real buttons; the shared “更多” menu also offers
//     hint / pause / concede, and pause freezes both the board and the clock.
//
// The DOM is built once; updates only patch attributes, text and classes so
// focus and scroll survive every server round-trip.  Cells, clues, buttons and
// a hidden textual clue summary are rebuilt only when a new picture arrives.
// No external assets, fonts or libraries are used.

import { el } from "../ui.js";

const DIFFICULTY_IDS = ["easy", "classic"];
const LEVELS = {
  easy: { name: "轻松", size: 5, count: 6, tagline: "5×5 · 一眼能望到底" },
  classic: { name: "经典", size: 10, count: 8, tagline: "10×10 · 慢慢描成画" },
};
const DEFAULT_DIFFICULTY = "classic";
const STATUSES = ["ready", "playing", "finished", "stopped"];
const TERMINAL = new Set(["finished", "stopped"]);
const EVENT_TYPES = new Set([
  "start", "fill", "cross", "clear", "undo", "reset", "level", "hint", "win", "stopped",
]);
const CELL_EVENTS = new Set(["fill", "cross", "clear", "undo", "hint", "win"]);
const MODES = ["fill", "cross"];
const MAX_BEST_TIME = 24 * 60 * 60;
const MAX_CLUE_PARTS = 12;
const NOTE_MS = 2600;
const LONG_PRESS_MS = 480;
const TICK_MS = 250;
const DEAL_MS = 460;
const CELEBRATE_MS = 1400;

let renderCount = 0;

const isInt = (value) => typeof value === "number" && Number.isInteger(value);
const isFiniteNumber = (value) => typeof value === "number" && Number.isFinite(value);
const clampInt = (value, min, max, fallback = min) => (
  isInt(value) ? Math.min(max, Math.max(min, value)) : fallback
);
const toInt = (value, fallback = 0) => (isInt(value) ? value : fallback);

function prefersReducedMotion() {
  try {
    return typeof globalThis.matchMedia === "function"
      && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

function canHover() {
  try {
    return typeof globalThis.matchMedia === "function"
      && globalThis.matchMedia("(hover: hover) and (pointer: fine)").matches;
  } catch {
    return false;
  }
}

function nowMs() {
  return Date.now();
}

function formatTime(seconds) {
  const total = Math.max(0, isInt(seconds) ? seconds : 0);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = total % 60;
  if (hours) return `${hours}:${String(minutes).padStart(2, "0")}:${String(rest).padStart(2, "0")}`;
  return `${String(minutes).padStart(2, "0")}:${String(rest).padStart(2, "0")}`;
}

function validBestTime(value) {
  return isInt(value) && value >= 1 && value <= MAX_BEST_TIME;
}

function cleanText(value, fallback, max) {
  if (typeof value !== "string") return fallback;
  const text = value.replace(/\s+/g, " ").trim();
  if (!text) return fallback;
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

function markWord(value) {
  if (value === 1) return "涂色";
  if (value === 2) return "×";
  return "空白";
}

// --------------------------------------------------------------------------- model
function normalizeClue(raw) {
  if (!Array.isArray(raw)) return [0];
  const parts = [];
  for (const value of raw) {
    if (isInt(value) && value >= 0 && value <= 30 && parts.length < MAX_CLUE_PARTS) parts.push(value);
  }
  if (!parts.length) return [0];
  const cleaned = parts.filter(value => value > 0);
  return cleaned.length ? cleaned : [0];
}

function normalizeClues(raw, size) {
  const source = raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {};
  const rows = Array.isArray(source.rows) ? source.rows : [];
  const cols = Array.isArray(source.cols) ? source.cols : [];
  const out = { rows: [], cols: [] };
  for (let index = 0; index < size; index++) {
    out.rows.push(normalizeClue(rows[index]));
    out.cols.push(normalizeClue(cols[index]));
  }
  return out;
}

function normalizeCells(raw, size) {
  const cells = [];
  for (let row = 0; row < size; row++) {
    const line = Array.isArray(raw) && Array.isArray(raw[row]) ? raw[row] : [];
    const out = [];
    for (let col = 0; col < size; col++) {
      const value = line[col];
      out.push(value === 1 || value === 2 ? value : 0);
    }
    cells.push(out);
  }
  return cells;
}

function filledRuns(line) {
  const runs = [];
  let current = 0;
  for (const value of line) {
    if (value === 1) current += 1;
    else if (current) {
      runs.push(current);
      current = 0;
    }
  }
  if (current) runs.push(current);
  return runs.length ? runs : [0];
}

function sameClue(left, right) {
  if (!Array.isArray(left) || !Array.isArray(right) || left.length !== right.length) return false;
  for (let index = 0; index < left.length; index++) {
    if (left[index] !== right[index]) return false;
  }
  return true;
}

function normalizeEvent(raw) {
  const event = { seq: -1, type: "start" };
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return event;
  if (isInt(raw.seq) && raw.seq >= 0) event.seq = raw.seq;
  if (EVENT_TYPES.has(raw.type)) event.type = raw.type;
  if (CELL_EVENTS.has(event.type)) {
    if (isInt(raw.row) && raw.row >= 0 && isInt(raw.col) && raw.col >= 0) {
      event.row = raw.row;
      event.col = raw.col;
      if (raw.mark === 0 || raw.mark === 1 || raw.mark === 2) event.mark = raw.mark;
    }
    if (event.type === "undo" && ["fill", "cross", "clear", "hint"].includes(raw.source)) event.source = raw.source;
    if (event.type === "win") {
      if (typeof raw.new_best_time === "boolean") event.new_best_time = raw.new_best_time;
      if (typeof raw.via_hint === "boolean") event.via_hint = raw.via_hint;
      for (const key of ["moves", "elapsed", "hints_used"]) {
        if (isInt(raw[key]) && raw[key] >= 0) event[key] = raw[key];
      }
    }
  }
  if ((event.type === "level" || event.type === "reset") && DIFFICULTY_IDS.includes(raw.difficulty)) {
    event.difficulty = raw.difficulty;
  }
  return event;
}

function normalizeDifficulties(raw) {
  const byId = new Map();
  if (Array.isArray(raw)) {
    for (const entry of raw) {
      if (entry && typeof entry === "object" && DIFFICULTY_IDS.includes(entry.id)) byId.set(entry.id, entry);
    }
  }
  return DIFFICULTY_IDS.map(id => {
    const spec = LEVELS[id];
    const source = byId.get(id) || {};
    return {
      id,
      name: cleanText(source.name, spec.name, 8),
      size: spec.size,
      tagline: cleanText(source.tagline, spec.tagline, 30),
      count: isInt(source.count) && source.count > 0 && source.count < 100 ? source.count : spec.count,
      bestTime: validBestTime(source.best_time) ? source.best_time : null,
    };
  });
}

function normalizeModel(view, room) {
  const source = view && typeof view === "object" && !Array.isArray(view) ? view : {};
  const difficulty = DIFFICULTY_IDS.includes(source.difficulty) ? source.difficulty : DEFAULT_DIFFICULTY;
  const spec = LEVELS[difficulty];
  const size = isInt(source.size) && source.size >= 2 && source.size <= 12 ? source.size : spec.size;
  const clues = normalizeClues(source.clues, size);
  const cells = normalizeCells(source.cells, size);
  const status = STATUSES.includes(source.status) ? source.status : "ready";
  const terminal = TERMINAL.has(status);
  const lastEvent = normalizeEvent(source.last_event);
  const lastCell = (
    CELL_EVENTS.has(lastEvent.type)
    && isInt(lastEvent.row) && lastEvent.row < size
    && isInt(lastEvent.col) && lastEvent.col < size
  ) ? { row: lastEvent.row, col: lastEvent.col } : null;

  const difficulties = normalizeDifficulties(source.difficulties);
  const bestTimes = { easy: null, classic: null };
  for (const entry of difficulties) bestTimes[entry.id] = entry.bestTime;
  if (source.best_times && typeof source.best_times === "object" && !Array.isArray(source.best_times)) {
    for (const id of DIFFICULTY_IDS) {
      if (validBestTime(source.best_times[id])) bestTimes[id] = source.best_times[id];
    }
  }
  const scalarBest = validBestTime(source.best_time) ? source.best_time : null;
  if (bestTimes[difficulty] === null && scalarBest !== null) bestTimes[difficulty] = scalarBest;
  for (const entry of difficulties) entry.bestTime = bestTimes[entry.id];
  const bestTime = bestTimes[difficulty];
  const newBestTime = status === "finished" && source.new_best_time === true && bestTime !== null;

  let marked = 0;
  let filled = 0;
  let crossed = 0;
  for (const line of cells) {
    for (const value of line) {
      if (value === 1) {
        marked += 1;
        filled += 1;
      } else if (value === 2) {
        marked += 1;
        crossed += 1;
      }
    }
  }
  const total = size * size;
  const fillTarget = clues.rows.reduce((sum, clue) => sum + clue.reduce((a, b) => a + b, 0), 0);
  const rowsDone = clues.rows.map((clue, row) => sameClue(filledRuns(cells[row]), clue));
  const colsDone = clues.cols.map((clue, col) => (
    sameClue(filledRuns(cells.map(line => line[col])), clue)
  ));
  const completedRows = rowsDone.filter(Boolean).length;
  const completedCols = colsDone.filter(Boolean).length;
  const percent = total ? Math.round((marked * 100) / total) : 0;

  const moves = isInt(source.moves) && source.moves >= 0 ? source.moves : 0;
  const hintsUsed = isInt(source.hints_used) && source.hints_used >= 0 ? source.hints_used : 0;
  const elapsed = isInt(source.elapsed) && source.elapsed >= 0 ? source.elapsed : 0;
  const startedAt = isFiniteNumber(source.started_at) ? source.started_at : null;
  const started = source.started === true || startedAt !== null;
  const puzzleId = typeof source.puzzle_id === "string" ? source.puzzle_id : "";
  const title = cleanText(source.title, "数织", 24);
  const subtitle = cleanText(source.subtitle, "", 40);
  const puzzleIndex = isInt(source.puzzle_index) && source.puzzle_index > 0 ? source.puzzle_index : 1;
  const puzzleCount = isInt(source.puzzle_count) && source.puzzle_count > 0 ? source.puzzle_count : spec.count;
  const levelLocked = status !== "ready" || started || moves > 0 || cells.some(line => line.some(value => value !== 0));
  const undoAvailable = !terminal && source.undo_available === true;
  const hintAvailable = !terminal && source.hint_available === true;
  const outcome = status === "finished" ? "puzzle_win" : status === "stopped" ? "stopped" : "";

  return {
    difficulty,
    difficultyName: cleanText(source.difficulty_name, spec.name, 8),
    size,
    clues,
    cells,
    status,
    finished: terminal,
    win: status === "finished",
    stopped: status === "stopped",
    outcome,
    next: terminal ? "finished" : "human",
    title,
    subtitle,
    puzzleId,
    puzzleIndex,
    puzzleCount,
    moves,
    hintsUsed,
    elapsed,
    startedAt,
    started,
    bestTime,
    bestTimes,
    newBestTime,
    undoAvailable,
    hintAvailable,
    lastEvent,
    lastCell,
    levelLocked,
    marked,
    filled,
    crossed,
    total,
    fillTarget,
    percent,
    rowsDone,
    colsDone,
    completedRows,
    completedCols,
    difficulties,
    phase: typeof room?.phase === "string" ? room.phase : "playing",
  };
}

// --------------------------------------------------------------------------- icons
const ICON_PATHS = {
  undo: ["M9 14 4 9l5-5", "M4 9h9a7 7 0 0 1 7 7v1"],
  reset: ["M4 12a8 8 0 1 0 2.34-5.66", "M4 4.5V9h4.5"],
  hint: ["M9 18h6", "M10 21h4", "M12 3a6 6 0 0 0-3.6 10.8c.7.55 1.1 1.35 1.1 2.2h5c0-.85.4-1.65 1.1-2.2A6 6 0 0 0 12 3z"],
  clock: ["M12 7v5l3 2", "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z"],
};

function svgIcon(name, className = "nonogram-icon") {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  svg.setAttribute("class", className);
  for (const d of ICON_PATHS[name] || []) {
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", d);
    svg.append(path);
  }
  return svg;
}

// --------------------------------------------------------------------------- renderer
export function render(root, room, api) {
  const uid = ++renderCount;
  const statusId = `nonogram-status-${uid}`;
  const clueSummaryId = `nonogram-clues-${uid}`;
  const apiMove = api && typeof api.move === "function" ? api.move.bind(api) : null;

  let currentRoom = room && typeof room === "object" ? room : {};
  let phase = typeof currentRoom.phase === "string" ? currentRoom.phase : "playing";
  let spectator = Boolean(currentRoom.spectator);
  let party = Boolean(currentRoom.party);
  let model = normalizeModel(currentRoom.view, currentRoom);
  let destroyed = false;
  let hasPainted = false;
  let pending = false;
  let mode = "fill";
  let localNote = "";
  let noteTimer = 0;
  let celebrateTimer = 0;
  let dealTimer = 0;
  let longPress = null;
  let suppressClickUntil = 0;
  let cursor = { row: 0, col: 0 };
  let focusCell = null;
  let hoverCell = null;
  let renderedPuzzleKey = "";
  let lastPaintedSeq = model.lastEvent.seq;
  let lastPaintedType = model.lastEvent.type;
  const timers = new Set();
  const listeners = [];
  const cellNodes = [];
  const rowClueNodes = [];
  const colClueNodes = [];
  const levelButtons = new Map();
  const modeButtons = new Map();
  const timerBase = { elapsed: 0, at: 0, running: false };

  // ------------------------------------------------------------------ DOM
  root.classList.add("nonogram");
  root.dataset.game = "nonogram";
  const stage = root;

  const layout = el("div", "nonogram-layout");

  // Hero: mark, brand eyebrow, the picture title, and tier/picture chips.
  const hero = el("header", "nonogram-hero");
  const mark = el("span", "nonogram-mark", "织");
  mark.setAttribute("aria-hidden", "true");
  const markPixels = el("span", "nonogram-mark-pixels");
  markPixels.setAttribute("aria-hidden", "true");
  for (let index = 0; index < 9; index++) markPixels.append(el("i"));
  mark.append(markPixels);
  const heading = el("div", "nonogram-heading");
  const eyebrow = el("p", "nonogram-eyebrow");
  eyebrow.append(el("span", "nonogram-eyebrow-en", "NONOGRAM"), el("span", "nonogram-eyebrow-dot", "·"), el("span", "nonogram-eyebrow-cn", "数织"));
  const title = el("h2", "nonogram-title");
  title.append(el("span", "nonogram-title-quote", "《"));
  const puzzleTitle = el("span", "nonogram-title-text", "数织");
  puzzleTitle.dataset.role = "puzzle-title";
  title.append(puzzleTitle, el("span", "nonogram-title-quote", "》"));
  const subtitle = el("p", "nonogram-subtitle", "");
  subtitle.dataset.role = "puzzle-subtitle";
  heading.append(eyebrow, title, subtitle);
  const meta = el("div", "nonogram-meta");
  const levelBadge = el("span", "nonogram-badge", "经典 · 10×10");
  levelBadge.dataset.role = "level-badge";
  const indexBadge = el("span", "nonogram-index", "第 1 / 8 幅");
  indexBadge.dataset.role = "puzzle-index";
  meta.append(levelBadge, indexBadge);
  hero.append(mark, heading, meta);

  // Grid: levels / board / side.
  const grid = el("div", "nonogram-grid");

  const levels = el("section", "nonogram-levels");
  levels.setAttribute("aria-label", "难度与各档最佳用时");
  const levelsHead = el("div", "nonogram-levels-head");
  const levelsTitle = el("span", "nonogram-levels-title", "难度与最佳");
  const levelsNote = el("span", "nonogram-levels-note", "首步前可换题");
  const levelsPuzzle = el("span", "nonogram-levels-puzzle", "《数织》");
  levelsPuzzle.dataset.role = "levels-title";
  levelsHead.append(levelsTitle, levelsPuzzle, levelsNote);
  const levelList = el("div", "nonogram-level-list");
  levelList.setAttribute("role", "radiogroup");
  levelList.setAttribute("aria-label", "难度选择：第一步之前可以切换，点当前难度换一道同档新题");
  for (const id of DIFFICULTY_IDS) {
    const spec = LEVELS[id];
    const button = el("button", "nonogram-level");
    button.type = "button";
    button.setAttribute("role", "radio");
    button.setAttribute("aria-checked", "false");
    button.setAttribute("aria-pressed", "false");
    button.dataset.level = id;
    const top = el("span", "nonogram-level-top");
    const name = el("span", "nonogram-level-name", spec.name);
    const sizeLabel = el("span", "nonogram-level-size", `${spec.size}×${spec.size}`);
    top.append(name, sizeLabel);
    const best = el("span", "nonogram-level-best");
    const bestLabel = el("span", "nonogram-level-best-label", "最佳");
    const bestValue = el("span", "nonogram-level-best-value", "尚无");
    const swap = el("span", "nonogram-level-swap", "↻");
    swap.setAttribute("aria-hidden", "true");
    swap.hidden = true;
    best.append(bestLabel, bestValue, swap);
    button.append(top, best);
    levelList.append(button);
    levelButtons.set(id, { button, name, size: sizeLabel, bestValue, swap });
  }
  levels.append(levelsHead, levelList);

  // Board column: clue strips + board + pause veil + live status.
  const boardCol = el("div", "nonogram-board-col");
  const boardWrap = el("div", "nonogram-board-wrap");
  const frame = el("div", "nonogram-frame");
  const puzzle = el("div", "nonogram-puzzle");
  puzzle.setAttribute("role", "group");
  const corner = el("div", "nonogram-corner");
  corner.setAttribute("aria-hidden", "true");
  const cornerSeal = el("span", "nonogram-corner-seal", "织");
  corner.append(cornerSeal);
  const colClues = el("div", "nonogram-col-clues");
  colClues.setAttribute("aria-hidden", "true");
  const rowClues = el("div", "nonogram-row-clues");
  rowClues.setAttribute("aria-hidden", "true");
  const board = el("div", "nonogram-board");
  board.setAttribute("role", "grid");
  board.setAttribute("aria-describedby", `${statusId} ${clueSummaryId}`);
  puzzle.append(corner, colClues, rowClues, board);
  const veil = el("div", "nonogram-veil");
  veil.dataset.role = "paused";
  veil.hidden = true;
  veil.setAttribute("aria-hidden", "true");
  const veilMark = el("span", "nonogram-veil-mark");
  veilMark.setAttribute("aria-hidden", "true");
  veilMark.append(el("i"), el("i"));
  const veilText = el("span", "nonogram-veil-copy");
  veilText.append(el("strong", "nonogram-veil-title", "已暂停"), el("span", "nonogram-veil-note", "计时冻结，点下方「继续游戏」接着织"));
  veil.append(veilMark, veilText);
  frame.append(puzzle, veil);
  boardWrap.append(frame);
  const status = el("p", "nonogram-status");
  status.id = statusId;
  status.dataset.role = "status";
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  status.setAttribute("aria-atomic", "true");
  const clueSummary = el("p", "nonogram-sr-only");
  clueSummary.id = clueSummaryId;
  clueSummary.dataset.role = "clue-summary";
  boardCol.append(boardWrap, status, clueSummary);

  // Side: finish panel, stats, controls, tip.
  const side = el("aside", "nonogram-side");

  const finish = el("section", "nonogram-finish");
  finish.dataset.role = "finish";
  finish.hidden = true;
  finish.setAttribute("aria-live", "polite");
  const finishSeal = el("span", "nonogram-finish-seal");
  finishSeal.setAttribute("aria-hidden", "true");
  finishSeal.append(el("span", "nonogram-finish-seal-mark", "织"));
  const finishCopy = el("div", "nonogram-finish-copy");
  const finishEyebrow = el("p", "nonogram-finish-eyebrow", "PICTURE COMPLETE");
  const finishTitle = el("h3", "nonogram-finish-title", "织好啦");
  finishTitle.tabIndex = -1;
  finishTitle.dataset.role = "finish-title";
  const finishMeta = el("p", "nonogram-finish-meta");
  finishMeta.dataset.role = "finish-meta";
  const finishRecordLine = el("p", "nonogram-finish-record");
  finishRecordLine.dataset.role = "finish-record";
  finishCopy.append(finishEyebrow, finishTitle, finishMeta, finishRecordLine);
  const finishStamp = el("span", "nonogram-finish-stamp", "新纪录");
  finishStamp.dataset.role = "finish-stamp";
  finishStamp.hidden = true;
  finish.append(finishSeal, finishCopy, finishStamp);

  const hud = el("div", "nonogram-hud");
  hud.setAttribute("role", "group");
  hud.setAttribute("aria-label", "对局数据");

  const timeTile = el("div", "nonogram-stat nonogram-stat-time");
  const timeLabel = el("span", "nonogram-stat-label");
  timeLabel.append(svgIcon("clock", "nonogram-stat-icon"), document.createTextNode("用时"));
  const timerValue = el("strong", "nonogram-stat-value", "00:00");
  timerValue.dataset.role = "timer";
  const movesValue = el("span", "nonogram-stat-num", "0");
  movesValue.dataset.role = "moves";
  const timeSub = el("span", "nonogram-stat-sub");
  timeSub.append(document.createTextNode("步数 "), movesValue, document.createTextNode(" 步"));
  timeTile.append(timeLabel, timerValue, timeSub);

  const progressTile = el("div", "nonogram-stat nonogram-stat-progress");
  const progressLabel = el("span", "nonogram-stat-label", "已填进度");
  const progressValue = el("strong", "nonogram-stat-value", "0/0");
  progressValue.dataset.role = "progress";
  const bar = el("div", "nonogram-bar");
  bar.setAttribute("role", "progressbar");
  bar.setAttribute("aria-label", "数织标记进度");
  bar.setAttribute("aria-valuemin", "0");
  const barFill = el("span", "nonogram-bar-fill");
  barFill.setAttribute("aria-hidden", "true");
  bar.append(barFill);
  const filledValue = el("span", "nonogram-stat-num", "0");
  filledValue.dataset.role = "filled";
  const fillTargetValue = el("span", "nonogram-stat-num", "0");
  fillTargetValue.dataset.role = "fill-target";
  const progressSub = el("span", "nonogram-stat-sub");
  progressSub.append(document.createTextNode("涂色 "), filledValue, document.createTextNode("/"), fillTargetValue);
  progressTile.append(progressLabel, progressValue, bar, progressSub);

  const hintTile = el("div", "nonogram-stat nonogram-stat-hints");
  const hintLabel = el("span", "nonogram-stat-label", "提示");
  const hintsValue = el("strong", "nonogram-stat-value", "0");
  hintsValue.dataset.role = "hints";
  const hintSub = el("span", "nonogram-stat-sub", "已用次数");
  hintTile.append(hintLabel, hintsValue, hintSub);

  const bestTile = el("div", "nonogram-stat nonogram-stat-best");
  const bestLabel = el("span", "nonogram-stat-label", "本档最佳");
  const newBestFlag = el("em", "nonogram-stat-flag", "新纪录");
  newBestFlag.dataset.role = "new-best";
  newBestFlag.hidden = true;
  bestLabel.append(newBestFlag);
  const bestValue = el("strong", "nonogram-stat-value", "—");
  bestValue.dataset.role = "best";
  const bestNote = el("span", "nonogram-stat-sub", "尚无纪录");
  bestNote.dataset.role = "best-note";
  bestTile.append(bestLabel, bestValue, bestNote);

  hud.append(timeTile, progressTile, hintTile, bestTile);

  const controls = el("div", "nonogram-controls");
  const modeGroup = el("div", "nonogram-control-group nonogram-mode-group");
  const modeLegend = el("span", "nonogram-control-label", "落笔模式");
  const modes = el("div", "nonogram-modes");
  modes.setAttribute("role", "group");
  modes.setAttribute("aria-label", "落笔模式：填色或标 ×");
  for (const id of MODES) {
    const button = el("button", "nonogram-mode");
    button.type = "button";
    button.dataset.mode = id;
    button.setAttribute("aria-pressed", "false");
    const icon = el("span", `nonogram-mode-icon nonogram-mode-icon-${id}`);
    icon.setAttribute("aria-hidden", "true");
    const text = el("span", "nonogram-mode-label", id === "fill" ? "填色" : "标 ×");
    const key = el("kbd", "nonogram-key", id === "fill" ? "F" : "C");
    key.setAttribute("aria-hidden", "true");
    button.append(icon, text, key);
    modes.append(button);
    modeButtons.set(id, button);
  }
  modeGroup.append(modeLegend, modes);

  const toolGroup = el("div", "nonogram-control-group nonogram-tool-group");
  const toolLegend = el("span", "nonogram-control-label", "这一步");
  const tools = el("div", "nonogram-tools");
  const toolSpecs = [
    { id: "undo", label: "撤销", icon: "undo", key: "U", aria: "撤销上一步（快捷键 U 或 Z）" },
    { id: "reset", label: "重来", icon: "reset", key: "", aria: "重来本题：清空盘面与计时，保留同一幅图和最佳成绩" },
    { id: "hint", label: "提示", icon: "hint", key: "", aria: "要一个提示：点亮一个还没标对的格子，算一步、可撤销" },
  ];
  const toolButtons = {};
  for (const spec of toolSpecs) {
    const button = el("button", "nonogram-tool");
    button.type = "button";
    button.dataset.tool = spec.id;
    button.setAttribute("aria-label", spec.aria);
    if (spec.key) button.setAttribute("aria-keyshortcuts", spec.key);
    const iconWrap = el("span", "nonogram-tool-icon");
    iconWrap.setAttribute("aria-hidden", "true");
    iconWrap.append(svgIcon(spec.icon));
    const text = el("span", "nonogram-tool-label", spec.label);
    button.append(iconWrap, text);
    if (spec.key) {
      const key = el("kbd", "nonogram-key nonogram-tool-key", spec.key);
      key.setAttribute("aria-hidden", "true");
      button.append(key);
    }
    tools.append(button);
    toolButtons[spec.id] = button;
  }
  toolGroup.append(toolLegend, tools);
  controls.append(modeGroup, toolGroup);

  const tip = el("p", "nonogram-tip");
  tip.append(
    el("span", "nonogram-tip-line", "点格落笔 · 再点取消 · 右键 / 长按标 ×"),
    el("span", "nonogram-tip-line nonogram-tip-keys", "方向键移动 · Enter 落笔 · X 标 × · U 撤销"),
  );

  side.append(finish, hud, controls, tip);
  grid.append(levels, boardCol, side);
  layout.append(hero, grid);
  stage.append(layout);

  // --------------------------------------------------------------- helpers
  function later(callback, delay) {
    const timer = setTimeout(() => {
      timers.delete(timer);
      if (!destroyed) callback();
    }, delay);
    timers.add(timer);
    return timer;
  }

  function cancelTimer(timer) {
    if (!timer) return;
    clearTimeout(timer);
    timers.delete(timer);
  }

  function setText(node, text) {
    const value = String(text);
    if (node.textContent !== value) node.textContent = value;
  }

  function setButtonDisabled(button, disabled) {
    const value = Boolean(disabled);
    if (button.dataset.gameDisabled !== String(value)) button.dataset.gameDisabled = String(value);
    if (button.disabled !== value) button.disabled = value;
  }

  function setHidden(node, hidden) {
    if (node.hidden !== Boolean(hidden)) node.hidden = Boolean(hidden);
  }

  function focusSafely(node) {
    if (destroyed || !node || !node.isConnected) return;
    try {
      node.focus({ preventScroll: true });
    } catch {
      try { node.focus(); } catch { /* ignore */ }
    }
  }

  function isPlayable() {
    return phase === "playing" && !spectator && (model.status === "ready" || model.status === "playing");
  }

  function canEdit() {
    return isPlayable() && !pending;
  }

  function blockedNote() {
    if (spectator) return "旁观中：这桌的数织只读，等好友们把画织出来吧。";
    if (phase === "paused" && !TERMINAL.has(model.status)) return "已暂停：点下方「继续游戏」回来再落笔。";
    if (model.status === "finished") return "这一幅已经织好啦，点「再来一局」换一幅新图吧。";
    if (model.status === "stopped") return "这一局已经收起来了，点「再来一局」重新开始吧。";
    return "这一局现在不能操作，等一等再试试。";
  }

  // --------------------------------------------------------------- timer
  function syncTimer() {
    timerBase.elapsed = model.elapsed;
    timerBase.at = nowMs();
    timerBase.running = phase === "playing" && model.status === "playing" && model.startedAt !== null;
  }

  function currentSeconds() {
    if (!timerBase.running) return timerBase.elapsed;
    return Math.max(0, Math.floor(timerBase.elapsed + Math.max(0, (nowMs() - timerBase.at) / 1000)));
  }

  function paintTime() {
    if (destroyed) return;
    setText(timerValue, formatTime(currentSeconds()));
  }

  const ticker = setInterval(paintTime, TICK_MS);

  // --------------------------------------------------------------- board DOM
  function buildClueSummary() {
    const rows = model.clues.rows.map((clue, index) => `第${index + 1}行 ${clue.join(" ")}`).join("；");
    const cols = model.clues.cols.map((clue, index) => `第${index + 1}列 ${clue.join(" ")}`).join("；");
    return `行线索（从上到下）：${rows}。列线索（从左到右）：${cols}。`;
  }

  function rebuildBoard() {
    const size = model.size;
    puzzle.style.setProperty("--n", String(size));
    puzzle.dataset.size = String(size);
    colClues.replaceChildren();
    rowClues.replaceChildren();
    board.replaceChildren();
    cellNodes.length = 0;
    rowClueNodes.length = 0;
    colClueNodes.length = 0;
    for (let col = 0; col < size; col++) {
      const node = el("div", "nonogram-col-clue");
      node.dataset.col = String(col);
      const numbers = model.clues.cols[col].map(value => el("span", "nonogram-clue-num", String(value)));
      node.append(...numbers);
      colClues.append(node);
      colClueNodes.push({ root: node, numbers });
    }
    for (let row = 0; row < size; row++) {
      const node = el("div", "nonogram-row-clue");
      node.dataset.row = String(row);
      node.dataset.count = String(model.clues.rows[row].length);
      const numbers = model.clues.rows[row].map(value => el("span", "nonogram-clue-num", String(value)));
      node.append(...numbers);
      rowClues.append(node);
      rowClueNodes.push({ root: node, numbers });
    }
    for (let row = 0; row < size; row++) {
      const rowNodes = [];
      for (let col = 0; col < size; col++) {
        const cell = el("button", "nonogram-cell");
        cell.type = "button";
        cell.dataset.row = String(row);
        cell.dataset.col = String(col);
        cell.setAttribute("role", "gridcell");
        board.append(cell);
        rowNodes.push(cell);
      }
      cellNodes.push(rowNodes);
    }
    board.setAttribute("aria-rowcount", String(size));
    board.setAttribute("aria-colcount", String(size));
    clueSummary.textContent = buildClueSummary();
    clueSummary.dataset.size = String(size);
    renderedPuzzleKey = `${model.puzzleId}:${model.size}:${model.difficulty}`;
    cursor = { row: clampInt(cursor.row, 0, size - 1, 0), col: clampInt(cursor.col, 0, size - 1, 0) };
    if (model.lastCell) cursor = { ...model.lastCell };
    focusCell = null;
    hoverCell = null;
    puzzle.dataset.puzzleId = model.puzzleId;
    puzzle.dataset.difficulty = model.difficulty;
  }

  // --------------------------------------------------------------- painting
  function paintHeader() {
    setText(puzzleTitle, model.title);
    setText(subtitle, model.subtitle);
    subtitle.hidden = !model.subtitle;
    setText(levelBadge, `${model.difficultyName} · ${model.size}×${model.size}`);
    setText(indexBadge, `第 ${model.puzzleIndex} / ${model.puzzleCount} 幅`);
    setText(levelsPuzzle, `《${model.title}》`);
    stage.dataset.puzzleId = model.puzzleId;
    stage.dataset.difficulty = model.difficulty;
    stage.dataset.difficultyName = model.difficultyName;
    stage.dataset.size = String(model.size);
    stage.dataset.title = model.title;
    stage.setAttribute("aria-label", `数织：${model.difficultyName} ${model.size}×${model.size}《${model.title}》`);
  }

  function paintLevels() {
    const editable = canEdit() && model.status === "ready" && !model.levelLocked;
    for (const id of DIFFICULTY_IDS) {
      const record = levelButtons.get(id);
      if (!record) continue;
      const entry = model.difficulties.find(item => item.id === id) || {
        id, name: LEVELS[id].name, size: LEVELS[id].size, bestTime: null, count: LEVELS[id].count,
      };
      const selected = model.difficulty === id;
      const bestText = entry.bestTime !== null ? formatTime(entry.bestTime) : "尚无";
      record.button.setAttribute("aria-checked", String(selected));
      record.button.setAttribute("aria-pressed", String(selected));
      record.button.tabIndex = selected ? 0 : -1;
      record.button.classList.toggle("is-selected", selected);
      record.button.classList.toggle("is-locked", !editable);
      record.button.dataset.best = entry.bestTime !== null ? String(entry.bestTime) : "";
      record.button.dataset.selected = String(selected);
      setButtonDisabled(record.button, !editable);
      setText(record.name, entry.name || LEVELS[id].name);
      setText(record.size, `${entry.size || LEVELS[id].size}×${entry.size || LEVELS[id].size}`);
      setText(record.bestValue, bestText);
      setHidden(record.swap, !(selected && editable));
      const bestAria = entry.bestTime !== null ? `最佳用时 ${formatTime(entry.bestTime)}` : "尚无最佳用时";
      const action = selected
        ? (editable ? "当前难度，点击换一道同档新题" : "当前难度")
        : (editable ? "点击切换" : "已锁定");
      record.button.setAttribute("aria-label", `${entry.name || LEVELS[id].name}难度，${entry.size || LEVELS[id].size}×${entry.size || LEVELS[id].size}，${bestAria}，${action}`);
    }
    let note = "首步前可换题";
    if (spectator) note = "旁观 · 只读";
    else if (phase === "paused" && !TERMINAL.has(model.status)) note = "已暂停 · 已锁定";
    else if (TERMINAL.has(model.status) || phase === "finished" || phase !== "playing") note = "本局已定";
    else if (model.levelLocked || model.status !== "ready") note = "落笔后已锁定";
    else if (pending) note = "正在换题…";
    setText(levelsNote, note);
    levels.dataset.locked = String(!editable);
    levels.dataset.editable = String(editable);
  }

  function paintHud() {
    setText(movesValue, String(model.moves));
    setText(progressValue, `${model.marked}/${model.total}`);
    setText(filledValue, String(model.filled));
    setText(fillTargetValue, String(model.fillTarget));
    setText(hintsValue, String(model.hintsUsed));
    setText(bestValue, model.bestTime !== null ? formatTime(model.bestTime) : "—");
    setText(bestNote, model.newBestTime ? "刷新纪录啦" : model.bestTime !== null ? "本档纪录" : "尚无纪录");
    setHidden(newBestFlag, !model.newBestTime);
    bestTile.classList.toggle("is-record", model.newBestTime);
    bestTile.dataset.best = model.bestTime !== null ? String(model.bestTime) : "";
    const percent = Math.max(0, Math.min(100, model.percent));
    const width = `${percent}%`;
    if (barFill.style.width !== width) barFill.style.width = width;
    bar.setAttribute("aria-valuemax", String(model.total));
    bar.setAttribute("aria-valuenow", String(model.marked));
    bar.setAttribute("aria-valuetext", `已标记 ${model.marked}/${model.total} 格，完成 ${model.completedRows} 行、${model.completedCols} 列线索`);
    progressTile.dataset.complete = String(model.status === "finished");
    progressTile.classList.toggle("is-complete", model.status === "finished");
  }

  function paintModes() {
    const editable = canEdit();
    for (const id of MODES) {
      const button = modeButtons.get(id);
      if (!button) continue;
      const active = mode === id;
      button.setAttribute("aria-pressed", String(active));
      button.classList.toggle("is-active", active);
      button.classList.toggle("is-locked", !editable);
      button.dataset.active = String(active);
      setButtonDisabled(button, !editable);
    }
    modes.dataset.mode = mode;
  }

  function paintTools() {
    const editable = canEdit();
    // The very first ready screen exposes all three tools (a click on undo then
    // explains that there is nothing to take back yet); after any edit, reset,
    // undo or level change the undo button reflects the real history again.
    const pristine = model.status === "ready" && model.lastEvent.type === "start" && model.moves === 0;
    const undoEnabled = editable && (model.undoAvailable || pristine);
    setButtonDisabled(toolButtons.undo, !undoEnabled);
    setButtonDisabled(toolButtons.reset, !editable);
    setButtonDisabled(toolButtons.hint, !(editable && model.hintAvailable));
    tools.dataset.undo = String(Boolean(editable && model.undoAvailable));
    tools.dataset.hint = String(Boolean(editable && model.hintAvailable));
    board.dataset.interactive = String(editable);
  }

  function paintFlags() {
    const paused = phase === "paused" && !TERMINAL.has(model.status);
    stage.dataset.phase = phase;
    stage.dataset.status = model.status;
    stage.dataset.spectator = String(spectator);
    stage.dataset.party = String(party);
    stage.dataset.pending = String(pending);
    stage.classList.toggle("is-ready", model.status === "ready");
    stage.classList.toggle("is-playing", model.status === "playing");
    stage.classList.toggle("is-finished", model.status === "finished");
    stage.classList.toggle("is-stopped", model.status === "stopped");
    stage.classList.toggle("is-paused", paused);
    stage.classList.toggle("is-watching", spectator);
    stage.classList.toggle("is-party", party);
    puzzle.classList.toggle("is-complete", model.status === "finished");
    puzzle.classList.toggle("is-stopped", model.status === "stopped");
    puzzle.classList.toggle("is-paused", paused);
    frame.classList.toggle("is-complete", model.status === "finished");
    frame.classList.toggle("is-paused", paused);
    veil.hidden = !paused;
    board.dataset.paused = String(paused);
    board.dataset.finished = String(TERMINAL.has(model.status));
  }

  function cellStateText(value) {
    if (value === 1) return "已涂色";
    if (value === 2) return "已标叉";
    return "空白";
  }

  function paintCells() {
    const interactive = canEdit();
    const last = model.lastCell;
    const hintEvent = model.lastEvent.type === "hint" && last ? last : null;
    const activeElement = typeof document !== "undefined" ? document.activeElement : null;
    for (let row = 0; row < model.size; row++) {
      for (let col = 0; col < model.size; col++) {
        const cell = cellNodes[row]?.[col];
        if (!cell) continue;
        const value = model.cells[row][col];
        const mark = String(value);
        if (cell.dataset.mark !== mark) cell.dataset.mark = mark;
        const stateName = value === 1 ? "filled" : value === 2 ? "crossed" : "empty";
        if (cell.dataset.state !== stateName) cell.dataset.state = stateName;
        cell.classList.toggle("is-last", Boolean(last && last.row === row && last.col === col));
        cell.classList.toggle("is-hint", Boolean(hintEvent && hintEvent.row === row && hintEvent.col === col));
        cell.classList.toggle("is-focus", Boolean(focusCell && focusCell.row === row && focusCell.col === col));
        cell.tabIndex = cursor.row === row && cursor.col === col ? 0 : -1;
        let label = `第 ${row + 1} 行第 ${col + 1} 列，${cellStateText(value)}`;
        if (interactive) {
          label += mode === "fill" ? "。按 Enter 或空格填色或取消，按 X 标 ×" : "。按 Enter 或空格标 × 或取消，按 X 标 ×";
        } else if (phase === "paused" && !TERMINAL.has(model.status)) label += "，本局已暂停";
        else if (model.status === "finished") label += "，已完成";
        else if (model.status === "stopped") label += "，本局已结束";
        if (cell.getAttribute("aria-label") !== label) cell.setAttribute("aria-label", label);
        setButtonDisabled(cell, !interactive);
        if (activeElement === cell) {
          // keep the roving cursor on the cell the user is actually on
          if (cursor.row !== row || cursor.col !== col) cursor = { row, col };
        }
      }
    }
    if (interactive) {
      const current = cellNodes[cursor.row]?.[cursor.col];
      if (current) current.tabIndex = 0;
    }
    let boardLabel = `数织棋盘，${model.size} 行 ${model.size} 列`;
    if (model.status === "finished") boardLabel += "，整幅画已经完成";
    else if (model.status === "stopped") boardLabel += "，本局已结束";
    else if (phase === "paused") boardLabel += "，本局已暂停";
    else if (interactive) boardLabel += "。方向键移动，Enter 或空格按当前模式落笔，X 标 ×";
    board.setAttribute("aria-label", boardLabel);
  }

  function paintClues() {
    const activeRows = new Set();
    const activeCols = new Set();
    for (const cell of [focusCell, hoverCell, model.lastCell]) {
      if (!cell) continue;
      activeRows.add(cell.row);
      activeCols.add(cell.col);
    }
    for (let row = 0; row < model.size; row++) {
      const record = rowClueNodes[row];
      if (!record) continue;
      const done = Boolean(model.rowsDone[row]);
      const active = activeRows.has(row);
      record.root.classList.toggle("is-done", done);
      record.root.classList.toggle("is-active", active);
      record.root.dataset.done = String(done);
      record.root.dataset.active = String(active);
    }
    for (let col = 0; col < model.size; col++) {
      const record = colClueNodes[col];
      if (!record) continue;
      const done = Boolean(model.colsDone[col]);
      const active = activeCols.has(col);
      record.root.classList.toggle("is-done", done);
      record.root.classList.toggle("is-active", active);
      record.root.dataset.done = String(done);
      record.root.dataset.active = String(active);
    }
    puzzle.dataset.rowsDone = String(model.completedRows);
    puzzle.dataset.colsDone = String(model.completedCols);
  }

  function paintFinish() {
    const show = model.status === "finished" || model.status === "stopped";
    finish.hidden = !show;
    if (!show) {
      finish.dataset.outcome = "";
      return;
    }
    if (model.status === "finished") {
      finish.dataset.outcome = "puzzle_win";
      setText(finishEyebrow, "PICTURE COMPLETE");
      setText(finishTitle, `《${model.title}》织好啦`);
      setText(finishMeta, `用时 ${formatTime(model.elapsed)} · ${model.moves} 步 · 提示 ${model.hintsUsed} 次`);
      let record;
      if (model.newBestTime && model.bestTime !== null) {
        record = `刷新了「${model.difficultyName}」最佳用时 ${formatTime(model.bestTime)}！`;
      } else if (model.bestTime !== null) {
        record = `「${model.difficultyName}」最佳用时仍是 ${formatTime(model.bestTime)}，下次再快一点就能刷新。`;
      } else {
        record = `用时 ${formatTime(model.elapsed)}，已记入本档成绩。`;
      }
      setText(finishRecordLine, record);
      finishStamp.hidden = !model.newBestTime;
      finishStamp.textContent = "新纪录";
      finish.dataset.newBest = String(model.newBestTime);
    } else {
      finish.dataset.outcome = "stopped";
      setText(finishEyebrow, "ROUND STOPPED");
      setText(finishTitle, `《${model.title}》先收在这里`);
      setText(finishMeta, `已标记 ${model.marked}/${model.total} 格 · 用时 ${formatTime(model.elapsed)} · 提示 ${model.hintsUsed} 次`);
      setText(finishRecordLine, "点「再来一局」会沿用当前难度，并保留各档最佳用时。");
      finishStamp.hidden = true;
      finish.dataset.newBest = "false";
    }
  }

  function eventSentence(event) {
    const spot = (isInt(event.row) && isInt(event.col) && event.row >= 0 && event.col >= 0
      && event.row < model.size && event.col < model.size)
      ? `第 ${event.row + 1} 行第 ${event.col + 1} 列`
      : "";
    if (event.type === "hint") {
      const tells = event.mark === 1 ? "这一格应该涂色" : "这一格应该留白、标 ×";
      return `${spot || "一个格子"}被提示点亮了：${tells}。已用提示 ${model.hintsUsed} 次，可撤销，计时不会停。`;
    }
    if (event.type === "undo") {
      if (event.source === "hint") return `已撤销刚才的提示，${spot || "那一格"}恢复成${markWord(event.mark)}（计时不会倒退）。`;
      return `已撤销上一步，${spot || "那一格"}恢复成${markWord(event.mark)}（计时不会倒退）。`;
    }
    if (event.type === "reset") {
      return `已重来本题：《${model.title}》回到空盘面，计时、步数与提示都已清零，最佳用时保留。`;
    }
    if (event.type === "level") {
      return `现在是「${model.difficultyName}」${model.size}×${model.size}《${model.title}》，点格开始织吧；第一步之前还能换题。`;
    }
    if (event.type === "fill") return `${spot}涂上了颜色，再点一下可以取消。`;
    if (event.type === "cross") return `${spot}标上了 ×，再点一下可以取消。`;
    if (event.type === "clear") return `${spot}恢复成了空白。`;
    return "";
  }

  function statusText() {
    if (localNote) return localNote;
    const paused = phase === "paused" && !TERMINAL.has(model.status);
    const finished = model.status === "finished";
    const stopped = model.status === "stopped";
    if (paused) return "已暂停：计时和棋盘都停在这里，点下方「继续游戏」接着织。";
    if (finished) {
      const tail = model.newBestTime && model.bestTime !== null
        ? `刷新了「${model.difficultyName}」最佳用时 ${formatTime(model.bestTime)}！`
        : model.bestTime !== null
          ? `本档最佳用时 ${formatTime(model.bestTime)} 还在前面等你。`
          : "已记入本档成绩，再织一幅会更有感觉。";
      return `《${model.title}》织好啦！用时 ${formatTime(model.elapsed)}、${model.moves} 步、提示 ${model.hintsUsed} 次，${tail}`;
    }
    if (stopped) {
      return `这一局先收在这里：已标记 ${model.marked}/${model.total} 格，用时 ${formatTime(model.elapsed)}。点「再来一局」会沿用当前难度并保留最佳用时。`;
    }
    if (spectator) return "旁观中：这桌的数织只读，看好友们把画织出来吧。";
    if (phase !== "playing") return "这一局已经结束啦，点「再来一局」重新开始吧。";
    if (model.status === "ready") {
      return "读一读行与列的数字，点格开始织；第一步或提示后才开始计时，落笔前可以换难度。";
    }
    const sentence = eventSentence(model.lastEvent);
    if (sentence) return sentence;
    if (mode === "cross") return "当前是标 × 模式：点格打叉，再点一次取消；也可以切回填色。";
    return "当前是填色模式：点格涂色，再点一次取消；右键或长按可以快速标 ×。";
  }

  function paintStatus() {
    setText(status, statusText());
    let tone = "playing";
    if (localNote) tone = "note";
    else if (phase === "paused" && !TERMINAL.has(model.status)) tone = "paused";
    else if (model.status === "finished") tone = "won";
    else if (model.status === "stopped") tone = "stopped";
    else if (spectator) tone = "watching";
    else if (model.status === "ready") tone = "ready";
    else if (model.lastEvent.type === "hint") tone = "hint";
    else if (model.lastEvent.type === "undo" || model.lastEvent.type === "reset" || model.lastEvent.type === "level") tone = "note";
    if (status.dataset.tone !== tone) status.dataset.tone = tone;
  }

  function pulseDeal() {
    stage.classList.remove("is-dealing");
    void stage.offsetWidth;
    stage.classList.add("is-dealing");
    if (dealTimer) cancelTimer(dealTimer);
    dealTimer = later(() => {
      dealTimer = 0;
      stage.classList.remove("is-dealing");
    }, DEAL_MS);
  }

  function celebrate() {
    if (prefersReducedMotion()) return;
    stage.classList.remove("is-celebrating");
    void stage.offsetWidth;
    stage.classList.add("is-celebrating");
    if (celebrateTimer) cancelTimer(celebrateTimer);
    celebrateTimer = later(() => {
      celebrateTimer = 0;
      stage.classList.remove("is-celebrating");
    }, CELEBRATE_MS);
  }

  function paintEverything(previousStatus, eventChanged, puzzleChanged) {
    paintFlags();
    paintHeader();
    paintLevels();
    paintHud();
    paintModes();
    paintTools();
    paintCells();
    paintClues();
    paintFinish();
    paintStatus();
    paintTime();
    if ((eventChanged || puzzleChanged)
      && (model.lastEvent.type === "reset" || model.lastEvent.type === "level")) pulseDeal();
    if (hasPainted && model.status === "finished" && previousStatus !== "finished") celebrate();
  }

  function repaintLocal() {
    paintFlags();
    paintLevels();
    paintModes();
    paintTools();
    paintCells();
    paintClues();
    paintFinish();
    paintStatus();
    paintTime();
  }

  function clearNote() {
    if (!localNote && !noteTimer) return;
    localNote = "";
    if (noteTimer) {
      cancelTimer(noteTimer);
      noteTimer = 0;
    }
  }

  function showNote(text, duration = NOTE_MS) {
    localNote = text || "";
    if (noteTimer) {
      cancelTimer(noteTimer);
      noteTimer = 0;
    }
    if (localNote) {
      noteTimer = later(() => {
        noteTimer = 0;
        localNote = "";
        if (!destroyed) paintStatus();
      }, duration);
    }
    paintStatus();
  }

  // --------------------------------------------------------------- submits
  function settleFocus(target) {
    if (destroyed) return;
    const activeElement = document.activeElement;
    const lost = !activeElement || activeElement === document.body || activeElement === document.documentElement;
    if (!lost) return;
    if (target && target.isConnected && !target.disabled) {
      focusSafely(target);
      return;
    }
    if (TERMINAL.has(model.status) && !finish.hidden) {
      focusSafely(finishTitle);
      return;
    }
    const current = cellNodes[cursor.row]?.[cursor.col];
    if (current && !current.disabled) focusSafely(current);
  }

  function dispatch(value, focusTarget) {
    if (destroyed || pending) return false;
    if (!apiMove) {
      showNote("当前连接不能提交这一步，请刷新页面后再试。");
      return false;
    }
    pending = true;
    const activeElement = document.activeElement;
    const focusReturn = focusTarget || (
      activeElement && activeElement !== document.body && activeElement !== document.documentElement
        ? activeElement : null
    );
    clearNote();
    repaintLocal();
    let outcome;
    try {
      outcome = apiMove(value);
    } catch {
      pending = false;
      showNote("这一步没有提交成功，请再试一次。");
      repaintLocal();
      settleFocus(focusReturn);
      return false;
    }
    Promise.resolve(outcome).then(ok => {
      if (destroyed) return;
      pending = false;
      if (ok === false) showNote("这一步没有提交成功，请再试一次。");
      repaintLocal();
      settleFocus(focusReturn);
    }).catch(() => {
      if (destroyed) return;
      pending = false;
      showNote("这一步没有提交成功，请再试一次。");
      repaintLocal();
      settleFocus(focusReturn);
    });
    return true;
  }

  function setMode(next) {
    if (destroyed || !MODES.includes(next) || next === mode) return;
    mode = next;
    clearNote();
    paintFlags();
    paintModes();
    paintCells();
    paintStatus();
    showNote(next === "fill"
      ? "已切到填色模式：点格涂色，再点一次取消；右键或长按仍可标 ×。"
      : "已切到标 × 模式：点格打叉，再点一次取消；再点「填色」切回去。");
  }

  function activateCell(row, col, action, focusTarget) {
    if (destroyed || pending) return false;
    if (!isInt(row) || !isInt(col) || row < 0 || col < 0 || row >= model.size || col >= model.size) return false;
    if (!isPlayable()) {
      showNote(blockedNote());
      return false;
    }
    const kind = action === "cross" ? "cross" : mode;
    return dispatch({ action: kind, row, col }, focusTarget || null);
  }

  function submitUndo(focusTarget) {
    if (destroyed || pending) return false;
    if (!isPlayable()) {
      showNote(blockedNote());
      return false;
    }
    if (!model.undoAvailable) {
      showNote(model.status === "ready" ? "还没有落笔，现在没有可以撤销的步骤。" : "现在没有可以撤销的步骤了。");
      return false;
    }
    return dispatch({ action: "undo" }, focusTarget || toolButtons.undo);
  }

  function submitReset(focusTarget) {
    if (destroyed || pending) return false;
    if (!isPlayable()) {
      showNote(blockedNote());
      return false;
    }
    return dispatch({ action: "reset" }, focusTarget || toolButtons.reset);
  }

  function submitHint(focusTarget) {
    if (destroyed || pending) return false;
    if (!isPlayable()) {
      showNote(blockedNote());
      return false;
    }
    if (!model.hintAvailable) {
      showNote("没有需要提示的格子了，继续按自己的节奏织吧。");
      return false;
    }
    return dispatch({ action: "hint" }, focusTarget || toolButtons.hint);
  }

  function selectLevel(id, focusTarget) {
    if (destroyed || pending) return false;
    if (!DIFFICULTY_IDS.includes(id)) return false;
    if (!isPlayable()) {
      showNote(blockedNote());
      return false;
    }
    if (model.status !== "ready" || model.levelLocked) {
      showNote("难度已经锁定：第一步之后不能再换，可以点「重来」回到空盘面，或等这局结束再来。");
      return false;
    }
    return dispatch({ action: "level", value: id }, focusTarget || levelButtons.get(id)?.button || board);
  }

  function moveFocus(row, col) {
    if (destroyed) return;
    const nextRow = clampInt(row, 0, model.size - 1, 0);
    const nextCol = clampInt(col, 0, model.size - 1, 0);
    const target = cellNodes[nextRow]?.[nextCol];
    if (!target || target.disabled) return;
    cursor = { row: nextRow, col: nextCol };
    focusSafely(target);
  }

  // --------------------------------------------------------------- events
  function cellFromEvent(event) {
    const target = event.target;
    if (!target || typeof target.closest !== "function") return null;
    const cell = target.closest(".nonogram-cell");
    if (!cell || !board.contains(cell)) return null;
    return cell;
  }

  function onBoardClick(event) {
    if (destroyed || event.defaultPrevented) return;
    if (nowMs() < suppressClickUntil) {
      event.preventDefault();
      return;
    }
    const cell = cellFromEvent(event);
    if (!cell || pending) return;
    const row = Number(cell.dataset.row);
    const col = Number(cell.dataset.col);
    if (!isInt(row) || !isInt(col)) return;
    if (!isPlayable()) {
      showNote(blockedNote());
      return;
    }
    clearNote();
    activateCell(row, col, mode, cell);
  }

  function onBoardContextMenu(event) {
    if (destroyed) return;
    const cell = cellFromEvent(event);
    if (!cell) return;
    event.preventDefault();
    if (pending) return;
    const row = Number(cell.dataset.row);
    const col = Number(cell.dataset.col);
    if (!isInt(row) || !isInt(col)) return;
    if (!isPlayable()) {
      showNote(blockedNote());
      return;
    }
    clearNote();
    activateCell(row, col, "cross", cell);
  }

  function cancelLongPress() {
    if (!longPress) return;
    if (longPress.timer) cancelTimer(longPress.timer);
    longPress = null;
  }

  function onBoardPointerDown(event) {
    if (destroyed || pending || event.button !== 0 || event.isPrimary === false) return;
    if (event.pointerType === "mouse") return;
    const cell = cellFromEvent(event);
    if (!cell) return;
    cancelLongPress();
    const row = Number(cell.dataset.row);
    const col = Number(cell.dataset.col);
    if (!isInt(row) || !isInt(col)) return;
    const pointerId = event.pointerId;
    const x = event.clientX;
    const y = event.clientY;
    longPress = {
      pointerId, row, col, x, y,
      timer: later(() => {
        if (destroyed || !longPress || longPress.pointerId !== pointerId) return;
        const pressed = longPress;
        longPress = null;
        if (pending || !isPlayable()) return;
        suppressClickUntil = nowMs() + 800;
        clearNote();
        activateCell(pressed.row, pressed.col, "cross", cellsTarget(pressed.row, pressed.col));
      }, LONG_PRESS_MS),
    };
  }

  function cellsTarget(row, col) {
    return cellNodes[row]?.[col] || null;
  }

  function onBoardPointerMove(event) {
    if (!longPress || event.pointerId !== longPress.pointerId) return;
    if (Math.abs(event.clientX - longPress.x) > 12 || Math.abs(event.clientY - longPress.y) > 12) cancelLongPress();
  }

  function onBoardPointerEnd(event) {
    if (!longPress) return;
    if (event && event.pointerId !== longPress.pointerId) return;
    cancelLongPress();
  }

  function onBoardKeyDown(event) {
    if (destroyed || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
    const cell = cellFromEvent(event);
    if (!cell || cell.disabled) return;
    const raw = event.key;
    if (typeof raw !== "string") return;
    const row = Number(cell.dataset.row);
    const col = Number(cell.dataset.col);
    if (!isInt(row) || !isInt(col)) return;
    let nextRow = row;
    let nextCol = col;
    let handled = true;
    if (raw === "ArrowUp") nextRow = Math.max(0, row - 1);
    else if (raw === "ArrowDown") nextRow = Math.min(model.size - 1, row + 1);
    else if (raw === "ArrowLeft") nextCol = Math.max(0, col - 1);
    else if (raw === "ArrowRight") nextCol = Math.min(model.size - 1, col + 1);
    else if (raw === "Home") nextCol = 0;
    else if (raw === "End") nextCol = model.size - 1;
    else handled = false;
    if (!handled) return;
    event.preventDefault();
    event.stopPropagation();
    if (nextRow === row && nextCol === col) return;
    moveFocus(nextRow, nextCol);
  }

  function onBoardFocusIn(event) {
    if (destroyed) return;
    const cell = cellFromEvent(event);
    if (!cell) return;
    const row = Number(cell.dataset.row);
    const col = Number(cell.dataset.col);
    if (!isInt(row) || !isInt(col)) return;
    cursor = { row, col };
    focusCell = { row, col };
    paintCells();
    paintClues();
  }

  function onBoardFocusOut(event) {
    if (destroyed) return;
    const next = event.relatedTarget;
    if (next && typeof next.closest === "function" && next.closest(".nonogram-cell") && board.contains(next)) return;
    focusCell = null;
    paintClues();
  }

  function onBoardPointerOver(event) {
    if (destroyed || !canHover() || event.pointerType === "touch") return;
    const cell = cellFromEvent(event);
    if (!cell) return;
    const row = Number(cell.dataset.row);
    const col = Number(cell.dataset.col);
    if (!isInt(row) || !isInt(col) || (hoverCell && hoverCell.row === row && hoverCell.col === col)) return;
    hoverCell = { row, col };
    paintClues();
  }

  function onBoardPointerLeave() {
    if (destroyed || !hoverCell) return;
    hoverCell = null;
    paintClues();
  }

  function onLevelClick(id) {
    if (destroyed) return;
    if (pending) return;
    if (!isPlayable()) {
      showNote(blockedNote());
      return;
    }
    if (model.status !== "ready" || model.levelLocked) {
      showNote("难度已经锁定：第一步之后不能再换，可以点「重来」回到空盘面，或等这局结束再来。");
      return;
    }
    clearNote();
    selectLevel(id, levelButtons.get(id)?.button || board);
  }

  function onLevelKeyDown(event, id) {
    if (destroyed || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
    const navigation = ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"];
    if (!navigation.includes(event.key)) return;
    event.preventDefault();
    event.stopPropagation();
    if (pending || !isPlayable() || model.status !== "ready" || model.levelLocked) return;
    const currentIndex = Math.max(0, DIFFICULTY_IDS.indexOf(id));
    let nextIndex = currentIndex;
    if (event.key === "ArrowLeft" || event.key === "ArrowUp") nextIndex = (currentIndex + DIFFICULTY_IDS.length - 1) % DIFFICULTY_IDS.length;
    else if (event.key === "ArrowRight" || event.key === "ArrowDown") nextIndex = (currentIndex + 1) % DIFFICULTY_IDS.length;
    else if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = DIFFICULTY_IDS.length - 1;
    const nextId = DIFFICULTY_IDS[nextIndex];
    if (!nextId || nextId === id) return;
    focusSafely(levelButtons.get(nextId)?.button);
    selectLevel(nextId, levelButtons.get(nextId)?.button);
  }

  function onDocumentKeyDown(event) {
    if (destroyed || event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.isComposing) return;
    const target = event.target;
    if (target && typeof target.closest === "function" && target.closest(
      "input, textarea, select, [contenteditable='true'], [contenteditable=''], dialog, #chat-pane",
    )) return;
    if (typeof document.querySelector === "function" && document.querySelector("dialog[open]")) return;
    if (!root.isConnected) return;
    if (typeof root.getClientRects === "function" && root.getClientRects().length === 0) return;
    if (event.repeat) return;
    const raw = typeof event.key === "string" ? event.key : "";
    if (!raw) return;
    const active = document.activeElement;
    const inRoot = Boolean(active && root.contains(active));
    const onBody = !active || active === document.body || active === document.documentElement;
    if (raw === "Escape") {
      if (localNote) {
        event.preventDefault();
        clearNote();
        paintStatus();
      }
      return;
    }
    const key = raw.length === 1 ? raw.toLowerCase() : raw;
    if (key === "f") {
      event.preventDefault();
      setMode("fill");
      return;
    }
    if (key === "c") {
      event.preventDefault();
      setMode("cross");
      return;
    }
    if (key === "u" || key === "z") {
      if (!inRoot && !onBody) return;
      event.preventDefault();
      const focusTarget = active && active.classList && active.classList.contains("nonogram-cell") ? active : toolButtons.undo;
      submitUndo(focusTarget);
      return;
    }
    if (key === "x") {
      const onCell = active && active.classList && active.classList.contains("nonogram-cell") && board.contains(active);
      if (!onCell && !onBody) return;
      event.preventDefault();
      const point = onCell ? { row: Number(active.dataset.row), col: Number(active.dataset.col) } : cursor;
      activateCell(point.row, point.col, "cross", onCell ? active : cellsTarget(point.row, point.col));
    }
  }

  function listen(target, type, handler, options) {
    target.addEventListener(type, handler, options);
    listeners.push([target, type, handler, options]);
  }

  listen(board, "click", onBoardClick);
  listen(board, "contextmenu", onBoardContextMenu);
  listen(board, "pointerdown", onBoardPointerDown);
  listen(board, "pointermove", onBoardPointerMove);
  listen(board, "pointerup", onBoardPointerEnd);
  listen(board, "pointercancel", onBoardPointerEnd);
  listen(board, "pointerleave", onBoardPointerEnd);
  listen(board, "pointerleave", onBoardPointerLeave);
  listen(board, "pointerover", onBoardPointerOver);
  listen(board, "keydown", onBoardKeyDown);
  listen(board, "focusin", onBoardFocusIn);
  listen(board, "focusout", onBoardFocusOut);
  listen(document, "keydown", onDocumentKeyDown);
  for (const id of MODES) {
    const button = modeButtons.get(id);
    listen(button, "click", () => setMode(id));
  }
  listen(toolButtons.undo, "click", () => {
    if (!isPlayable()) showNote(blockedNote());
    else if (pending) return;
    else if (!model.undoAvailable) showNote(model.status === "ready" ? "还没有落笔，现在没有可以撤销的步骤。" : "现在没有可以撤销的步骤了。");
    else submitUndo(toolButtons.undo);
  });
  listen(toolButtons.reset, "click", () => submitReset(toolButtons.reset));
  listen(toolButtons.hint, "click", () => {
    if (!isPlayable()) showNote(blockedNote());
    else submitHint(toolButtons.hint);
  });
  for (const id of DIFFICULTY_IDS) {
    const button = levelButtons.get(id)?.button;
    if (!button) continue;
    listen(button, "click", () => onLevelClick(id));
    listen(button, "keydown", event => onLevelKeyDown(event, id));
  }

  // --------------------------------------------------------------- update
  function update(nextRoom) {
    if (destroyed) return;
    if (nextRoom && typeof nextRoom === "object") currentRoom = nextRoom;
    const nextPhase = typeof currentRoom.phase === "string" ? currentRoom.phase : "playing";
    const nextSpectator = Boolean(currentRoom.spectator);
    const nextParty = Boolean(currentRoom.party);
    const previousStatus = model.status;
    const previousPhase = phase;
    const previousPuzzle = model.puzzleId;
    const nextModel = normalizeModel(currentRoom.view, currentRoom);
    const activeElement = typeof document !== "undefined" ? document.activeElement : null;
    const hadCellFocus = Boolean(activeElement && activeElement.classList && activeElement.classList.contains("nonogram-cell"));
    const puzzleKey = `${nextModel.puzzleId}:${nextModel.size}:${nextModel.difficulty}`;
    const previousEventKey = `${lastPaintedSeq}:${lastPaintedType}`;
    const nextEventKey = `${nextModel.lastEvent.seq}:${nextModel.lastEvent.type}`;
    const puzzleChanged = Boolean(renderedPuzzleKey) && renderedPuzzleKey !== puzzleKey;
    const firstPaint = !hasPainted;
    const eventChanged = !firstPaint && !puzzleChanged && previousEventKey !== nextEventKey;
    const phaseChanged = nextPhase !== previousPhase;

    phase = nextPhase;
    spectator = nextSpectator;
    party = nextParty;
    model = nextModel;

    if (puzzleChanged || !renderedPuzzleKey || cellNodes.length !== model.size) {
      if (model.lastCell) cursor = { ...model.lastCell };
      rebuildBoard();
    } else if (firstPaint && model.lastCell) {
      cursor = { ...model.lastCell };
    }

    if (eventChanged || phaseChanged) clearNote();
    if (eventChanged && model.lastCell) cursor = { ...model.lastCell };
    if (puzzleChanged && previousPuzzle !== model.puzzleId) {
      // Focus stays on the difficulty capsule / tool the player used; only
      // hand focus back to the board when it was inside a removed cell.
      focusCell = null;
      hoverCell = null;
    }
    if (!isPlayable()) {
      focusCell = null;
      hoverCell = null;
    } else if (hadCellFocus && activeElement && board.contains(activeElement)) {
      const row = Number(activeElement.dataset.row);
      const col = Number(activeElement.dataset.col);
      if (isInt(row) && isInt(col)) {
        cursor = { row, col };
        focusCell = { row, col };
      }
    }
    syncTimer();
    paintEverything(previousStatus, eventChanged, puzzleChanged);
    if (hadCellFocus && puzzleChanged && !document.activeElement?.classList?.contains("nonogram-cell")) {
      const target = cellNodes[cursor.row]?.[cursor.col];
      if (target && !target.disabled) focusSafely(target);
    }
    lastPaintedSeq = model.lastEvent.seq;
    lastPaintedType = model.lastEvent.type;
    hasPainted = true;
  }

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    clearInterval(ticker);
    if (longPress) cancelLongPress();
    for (const timer of timers) clearTimeout(timer);
    timers.clear();
    noteTimer = 0;
    celebrateTimer = 0;
    dealTimer = 0;
    for (const [target, type, handler, options] of listeners) target.removeEventListener(type, handler, options);
    listeners.length = 0;
    cellNodes.length = 0;
    rowClueNodes.length = 0;
    colClueNodes.length = 0;
    levelButtons.clear();
    modeButtons.clear();
    focusCell = null;
    hoverCell = null;
    localNote = "";
  }

  // Initial paint (also registers the timer baseline).
  update(room);
  return { update, destroy };
}

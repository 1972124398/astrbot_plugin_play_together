// 数字华容道 renderer.  Rules, the shuffle, records and the clock all live on
// the server; this module only draws the public view and submits allowlisted
// JSON through `api.move`:
//
//   {"row": r, "col": c}                         slide the tile on a cell
//   {"tile": value}                              slide a particular tile
//   {"action": "undo"} / {"action": "reset"}     revert / reshuffle
//   {"action": "level", "value": "easy" | "classic" | "expert"}
//
// Interaction summary:
//   * tap / click a tile that touches the blank (tiles are real buttons);
//   * Arrow keys / WASD move the adjacent tile ON THAT SIDE of the blank into
//     the blank (ArrowLeft = the tile left of the blank slides right);
//   * swipe the board in the direction a tile should travel (swipe left = the
//     tile on the right of the blank slides left);
//   * U / Z undo the last slide when possible.
//
// Tiles are keyed by their value and diff-patched in place: a legal slide is
// animated with a FLIP transform (no tile is rebuilt), so focus stays on the
// element the player is using.  Board / level / status changes are rendered
// only when the public state actually differs.

import { el } from "../ui.js";

const DIFFICULTY_IDS = ["easy", "classic", "expert"];
const DEFAULT_DIFFICULTY = "classic";
const SIZE_BY_ID = { easy: 3, classic: 4, expert: 5 };
const NAME_BY_ID = { easy: "轻松", classic: "经典", expert: "挑战" };
const FALLBACK_DIFFICULTIES = [
  { id: "easy", name: "轻松", size: 3 },
  { id: "classic", name: "经典", size: 4 },
  { id: "expert", name: "挑战", size: 5 },
];
const STATUSES = ["ready", "playing", "won", "stopped"];
const TERMINAL = new Set(["won", "stopped"]);
const EVENT_TYPES = new Set(["start", "move", "undo", "reset", "level", "hint", "win", "stopped"]);
const SLIDE_EVENTS = new Set(["move", "undo", "win"]);
const MAX_BEST_TIME = 24 * 60 * 60;
const MAX_BEST_MOVES = 100000;

// Arrow keys / WASD: the adjacent tile on that side of the blank moves in.
const KEY_DELTAS = {
  ArrowUp: [-1, 0], w: [-1, 0],
  ArrowDown: [1, 0], s: [1, 0],
  ArrowLeft: [0, -1], a: [0, -1],
  ArrowRight: [0, 1], d: [0, 1],
};
// Swipe: the tile nearest the swipe origin travels in the swipe direction.
const SWIPE_VECTORS = {
  left: [0, -1], right: [0, 1], up: [-1, 0], down: [1, 0],
};
const NOTE_MS = 2800;
const SLIDE_MS = 165;
const SWIPE_MIN = 24;
const SWIPE_SUPPRESS_MS = 320;
const TICK_MS = 250;
const CELEBRATE_MS = 950;
const DEAL_MS = 520;

let renderCount = 0;

const isInt = (value) => typeof value === "number" && Number.isInteger(value);

function validBestTime(value) {
  return isInt(value) && value >= 1 && value <= MAX_BEST_TIME;
}

function validBestMoves(value) {
  return isInt(value) && value >= 1 && value <= MAX_BEST_MOVES;
}

function formatTime(seconds) {
  const total = Math.max(0, isInt(seconds) ? seconds : 0);
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  return `${String(minutes).padStart(2, "0")}:${String(rest).padStart(2, "0")}`;
}

function nowMs() {
  return Date.now();
}

function prefersReducedMotion() {
  try {
    return typeof globalThis.matchMedia === "function"
      && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

function solvedFlat(size) {
  const flat = [];
  for (let value = 1; value < size * size; value++) flat.push(value);
  flat.push(0);
  return flat;
}

function neighborsOf(index, size) {
  const row = Math.floor(index / size);
  const col = index % size;
  const cells = [];
  if (row > 0) cells.push(index - size);
  if (row + 1 < size) cells.push(index + size);
  if (col > 0) cells.push(index - 1);
  if (col + 1 < size) cells.push(index + 1);
  return cells;
}

function sameFlat(left, right) {
  if (!Array.isArray(left) || !Array.isArray(right) || left.length !== right.length) return false;
  for (let index = 0; index < left.length; index++) {
    if (left[index] !== right[index]) return false;
  }
  return true;
}

function bandFor(value, size) {
  const total = size * size - 1;
  if (total <= 0) return 0;
  return Math.min(4, Math.max(0, Math.floor(((value - 1) * 5) / total)));
}

function sanitizeCoord(raw, size) {
  if (!raw || typeof raw !== "object") return null;
  const { row, col } = raw;
  if (!isInt(row) || !isInt(col) || row < 0 || col < 0 || row >= size || col >= size) return null;
  return { row, col };
}

function directionWord(from, to) {
  if (!from || !to) return "";
  if (to.row < from.row) return "上";
  if (to.row > from.row) return "下";
  if (to.col < from.col) return "左";
  if (to.col > from.col) return "右";
  return "";
}

function normalizeBoard(raw, size) {
  const total = size * size;
  let flat = null;
  if (Array.isArray(raw)) {
    if (raw.length === size && raw.every(row => Array.isArray(row) && row.length === size)) {
      flat = raw.flat();
    } else if (raw.length === total && raw.every(isInt)) {
      flat = raw.slice();
    }
  }
  if (!flat || flat.length !== total) return solvedFlat(size);
  const seen = new Set();
  for (const value of flat) {
    if (!isInt(value) || value < 0 || value >= total || seen.has(value)) return solvedFlat(size);
    seen.add(value);
  }
  return flat;
}

function normalizeDifficulties(raw, difficultyId) {
  const byId = new Map();
  if (Array.isArray(raw)) {
    for (const entry of raw) {
      if (!entry || typeof entry !== "object") continue;
      const id = typeof entry.id === "string" && SIZE_BY_ID[entry.id] ? entry.id : null;
      if (id) byId.set(id, entry);
    }
  }
  const list = FALLBACK_DIFFICULTIES.map(spec => {
    const entry = byId.get(spec.id) || {};
    const name = typeof entry.name === "string" && entry.name.trim()
      ? entry.name.trim().slice(0, 8) : spec.name;
    return {
      id: spec.id,
      name,
      size: spec.size,
      bestTime: validBestTime(entry.best_time) ? entry.best_time : null,
      bestMoves: validBestMoves(entry.best_moves) ? entry.best_moves : null,
    };
  });
  return { list, current: list.find(item => item.id === difficultyId) || list[1] };
}

function normalizeEvent(raw, size) {
  const value = raw && typeof raw === "object" ? raw : {};
  const event = {
    seq: isInt(value.seq) && value.seq >= 0 ? value.seq : 0,
    type: EVENT_TYPES.has(value.type) ? value.type : "start",
  };
  const total = size * size;
  if (isInt(value.tile) && value.tile >= 1 && value.tile < total) event.tile = value.tile;
  const from = sanitizeCoord(value.from, size);
  const to = sanitizeCoord(value.to, size);
  if (from) event.from = from;
  if (to) event.to = to;
  if (event.type === "level") {
    if (typeof value.difficulty === "string" && SIZE_BY_ID[value.difficulty]) {
      event.difficulty = value.difficulty;
    }
  }
  for (const flag of ["new_best", "new_best_time", "new_best_moves"]) {
    if (typeof value[flag] === "boolean") event[flag] = value[flag];
  }
  for (const key of ["moves", "elapsed"]) {
    if (isInt(value[key]) && value[key] >= 0) event[key] = value[key];
  }
  return event;
}

function normalizeModel(source, room) {
  const view = source && typeof source === "object" ? source : {};
  const difficultyId = typeof view.difficulty === "string" && SIZE_BY_ID[view.difficulty]
    ? view.difficulty : DEFAULT_DIFFICULTY;
  const fallbackSize = SIZE_BY_ID[difficultyId];
  const size = isInt(view.size) && view.size >= 2 && view.size <= 8 ? view.size : fallbackSize;
  const total = size * size - 1;
  const flat = normalizeBoard(view.board, size);
  const blankIndex = flat.indexOf(0);
  const blankRow = Math.floor(blankIndex / size);
  const blankCol = blankIndex % size;
  const legal = neighborsOf(blankIndex, size).map(index => ({
    row: Math.floor(index / size), col: index % size, tile: flat[index],
  }));
  let correct = 0;
  for (let index = 0; index < flat.length; index++) {
    const tile = flat[index];
    if (tile > 0 && tile === index + 1) correct += 1;
  }
  const status = STATUSES.includes(view.status) ? view.status : "ready";
  const phase = typeof room?.phase === "string" ? room.phase : "playing";
  const moves = isInt(view.moves) && view.moves >= 0 ? view.moves : 0;
  const elapsed = isInt(view.elapsed) && view.elapsed >= 0 ? view.elapsed : 0;
  const started = view.started === true;
  const startedAt = typeof view.started_at === "number" && Number.isFinite(view.started_at)
    && view.started_at > 0 ? view.started_at : null;

  const { list: difficulties, current } = normalizeDifficulties(view.difficulties, difficultyId);
  const difficultyName = typeof view.difficulty_name === "string" && view.difficulty_name.trim()
    ? view.difficulty_name.trim().slice(0, 8) : current.name;
  const bestTime = validBestTime(view.best_time) ? view.best_time : current.bestTime;
  const bestMoves = validBestMoves(view.best_moves) ? view.best_moves : current.bestMoves;

  const lastEvent = normalizeEvent(view.last_event, size);
  let lastMove = null;
  if (SLIDE_EVENTS.has(lastEvent.type) && lastEvent.tile !== undefined
      && lastEvent.from && lastEvent.to) {
    lastMove = { type: lastEvent.type, tile: lastEvent.tile, from: lastEvent.from, to: lastEvent.to };
  }

  let hint = null;
  if (!TERMINAL.has(status) && view.hint && typeof view.hint === "object") {
    const tile = view.hint.tile;
    if (isInt(tile) && tile >= 1 && tile < size * size) {
      const index = flat.indexOf(tile);
      if (index >= 0 && Math.abs(Math.floor(index / size) - blankRow)
          + Math.abs((index % size) - blankCol) === 1) {
        hint = {
          tile,
          row: Math.floor(index / size),
          col: index % size,
          text: typeof view.hint.text === "string" ? view.hint.text.trim().slice(0, 200) : "",
        };
      }
    }
  }

  let newBestTime = status === "won" && view.new_best_time === true;
  let newBestMoves = status === "won" && view.new_best_moves === true;
  if (status === "won" && view.new_best === true && !newBestTime && !newBestMoves) {
    // Legacy views without the per-record flags: fall back to the combined flag.
    newBestTime = bestTime !== null;
    newBestMoves = bestMoves !== null;
  }
  const newBest = newBestTime || newBestMoves;

  return {
    size,
    total,
    difficulty: difficultyId,
    difficultyName,
    flat,
    blankIndex,
    blankRow,
    blankCol,
    legal,
    correct,
    moves,
    elapsed,
    started,
    startedAt,
    status,
    phase,
    outcome: typeof view.outcome === "string" ? view.outcome : "",
    undoAvailable: view.undo_available === true && status === "playing",
    hint,
    lastEvent,
    lastMove,
    bestTime,
    bestMoves,
    difficulties,
    newBest,
    newBestTime,
    newBestMoves,
  };
}

function bestLine(entry) {
  const parts = [];
  if (entry.bestTime !== null) parts.push(formatTime(entry.bestTime));
  if (entry.bestMoves !== null) parts.push(`${entry.bestMoves}步`);
  return parts.length ? `最佳 ${parts.join(" · ")}` : "尚无最佳";
}

function statusText(model, phase, localNote) {
  if (localNote) return localNote;
  if (phase === "paused" && !TERMINAL.has(model.status)) {
    return "已暂停：棋盘和计时都停在这里，点下方「继续游戏」就能接着来。";
  }
  if (model.status === "won") {
    let record = "下次再快一点就能刷新纪录。";
    if (model.newBestTime && model.newBestMoves) record = "用时和步数都刷新了本档纪录！";
    else if (model.newBestTime) record = "刷新了本档最佳用时！";
    else if (model.newBestMoves) record = "刷新了本档最佳步数！";
    return `全部归位，漂亮！用时 ${formatTime(model.elapsed)}、${model.moves} 步，${record}点「再来一局」可以继续挑战。`;
  }
  if (model.status === "stopped") {
    return `这一局先收在这里：已归位 ${model.correct}/${model.total}，用时 ${formatTime(model.elapsed)}。点「再来一局」重新洗牌。`;
  }
  if (phase !== "playing") return "这一局已经结束啦，想再玩可以点「再来一局」。";
  if (model.hint && model.hint.text) return `提示 · ${model.hint.text}`;
  const event = model.lastEvent;
  if (model.status === "ready") {
    if (event.type === "level") {
      return `已换成「${model.difficultyName}」${model.size}×${model.size}，第一步滑动后开始计时并锁定难度。`;
    }
    if (event.type === "reset") {
      return `重新洗好了「${model.difficultyName}」${model.size}×${model.size}，点按空格旁边的数字开始吧。`;
    }
    return "点按空格旁边相邻的数字开始；首步前可以换难度，计时还没开始。";
  }
  if (event.type === "undo") return "已撤销上一步，步数也退了回去（用时还在走）。";
  if (event.type === "reset") {
    return `重新洗好了「${model.difficultyName}」${model.size}×${model.size}，步数和计时都清零。`;
  }
  if ((event.type === "move" || event.type === "win") && event.tile !== undefined) {
    const word = directionWord(event.from, event.to);
    return `把数字 ${event.tile}${word ? ` 向${word}` : ""}滑入空格，已归位 ${model.correct}/${model.total}。`;
  }
  return "点按空格旁边相邻的数字，或用方向键 / WASD 滑动；也可以在棋盘上轻扫。";
}

export function render(root, room, api) {
  const uid = ++renderCount;
  const boardId = `slide-board-${uid}`;
  const statusId = `slide-status-${uid}`;

  let currentRoom = room;
  let phase = typeof room?.phase === "string" ? room.phase : "playing";
  let model = normalizeModel(room?.view, room);
  let destroyed = false;
  let hasPainted = false;
  let pending = false;
  let localNote = "";
  let noteTimer = 0;
  let dealTimer = 0;
  let celebrateTimer = 0;
  let lastPaintedSeq = null;
  let lastPaintedType = "";
  let animation = null;
  let swipe = null;
  let touchStart = null;
  let lastSwipeAt = 0;
  let renderedSize = 0;
  let displayedFlat = [];
  let tiles = new Map();
  let slots = [];
  let blankSlotIndex = -1;
  const timers = new Set();
  const listeners = [];
  const levelButtons = new Map();
  const timerBase = { elapsed: 0, at: 0, running: false, startedAt: null };

  // ------------------------------------------------------------------ DOM
  const stage = el("section", "slide-stage");
  const layout = el("div", "slide-layout");

  // Header: mark + dynamic "put 1..N in order" title + current level badge.
  const head = el("header", "slide-head");
  const mark = el("span", "slide-mark", "▦");
  mark.setAttribute("aria-hidden", "true");
  const heading = el("div", "slide-heading");
  const eyebrow = el("p", "slide-eyebrow", "SLIDE PUZZLE · 木匣拼图");
  const title = el("h2", "slide-title", "把数字排整齐");
  heading.append(eyebrow, title);
  const levelBadge = el("span", "slide-badge", "经典 · 4×4");
  head.append(mark, heading, levelBadge);

  // HUD: moves, clock, current-level bests, progress.
  const hud = el("div", "slide-hud");
  hud.setAttribute("role", "group");
  hud.setAttribute("aria-label", "对局数据");
  function makeStat(kind, label, markText) {
    const box = el("div", `slide-stat slide-stat-${kind}`);
    const labelRow = el("span", "slide-stat-label");
    const glyph = el("span", "slide-stat-mark", markText);
    glyph.setAttribute("aria-hidden", "true");
    labelRow.append(glyph, document.createTextNode(label));
    const value = el("strong", "slide-stat-value", "0");
    box.append(labelRow, value);
    return { box, value };
  }
  const movesStat = makeStat("moves", "步数", "⇄");
  const timeStat = makeStat("time", "用时", "◷");
  const bestStat = makeStat("best", "本档最佳", "✦");
  bestStat.value.textContent = "—";
  const bestMovesLine = el("span", "slide-stat-sub", "步数 —");
  const newBestBadge = el("em", "slide-new-best", "✦");
  newBestBadge.setAttribute("aria-hidden", "true");
  newBestBadge.hidden = true;
  bestStat.box.append(bestMovesLine, newBestBadge);

  const progressStat = el("div", "slide-stat slide-stat-progress");
  const progressLabel = el("span", "slide-stat-label");
  const progressGlyph = el("span", "slide-stat-mark", "◇");
  progressGlyph.setAttribute("aria-hidden", "true");
  progressLabel.append(progressGlyph, document.createTextNode("已归位"));
  const progressValue = el("strong", "slide-stat-value");
  const correctValue = el("span", "", "0");
  const totalValue = el("span", "slide-stat-total", "/15");
  progressValue.append(correctValue, totalValue);
  const progressTrack = el("div", "slide-progress-track");
  progressTrack.setAttribute("role", "progressbar");
  progressTrack.setAttribute("aria-label", "归位进度");
  progressTrack.setAttribute("aria-valuemin", "0");
  const progressFill = el("span", "slide-progress-fill");
  progressFill.setAttribute("aria-hidden", "true");
  progressTrack.append(progressFill);
  progressStat.append(progressLabel, progressValue, progressTrack);
  hud.append(movesStat.box, timeStat.box, bestStat.box, progressStat);

  // Difficulty capsules (radio group while ready, locked afterwards).
  const levels = el("div", "slide-levels");
  const levelsHead = el("div", "slide-levels-head");
  const levelsTitle = el("span", "slide-levels-title", "难度与最佳");
  const levelsNote = el("span", "slide-levels-note", "首步前可切换");
  levelsHead.append(levelsTitle, levelsNote);
  const levelsList = el("div", "slide-levels-list");
  levelsList.setAttribute("role", "radiogroup");
  levelsList.setAttribute("aria-label", "难度选择：首步前可切换，首步后锁定");
  for (const spec of FALLBACK_DIFFICULTIES) {
    const button = el("button", "slide-level");
    button.type = "button";
    button.setAttribute("role", "radio");
    button.setAttribute("aria-checked", "false");
    button.dataset.level = spec.id;
    button.tabIndex = -1;
    const top = el("span", "slide-level-top");
    const name = el("span", "slide-level-name", spec.name);
    const size = el("span", "slide-level-size", `${spec.size}×${spec.size}`);
    top.append(name, size);
    const best = el("span", "slide-level-best", "尚无最佳");
    button.append(top, best);
    levelsList.append(button);
    levelButtons.set(spec.id, { button, name, size, best });
  }
  levels.append(levelsHead, levelsList);

  // Main column: square wooden board + live status line.
  const main = el("div", "slide-main");
  const boardArea = el("div", "slide-board-area");
  const frame = el("div", "slide-board-frame");
  const board = el("div", "slide-board");
  board.id = boardId;
  board.tabIndex = 0;
  board.setAttribute("role", "group");
  board.setAttribute("aria-label", "数字华容道棋盘");
  const finish = el("div", "slide-finish");
  finish.hidden = true;
  finish.setAttribute("aria-hidden", "true");
  const finishMark = el("span", "slide-finish-mark", "✦");
  const finishCopy = el("span", "slide-finish-copy");
  const finishTitle = el("strong", "slide-finish-title", "过关");
  const finishMeta = el("span", "slide-finish-meta", "");
  finishCopy.append(finishTitle, finishMeta);
  const finishRecord = el("span", "slide-finish-record", "");
  finishRecord.hidden = true;
  finish.append(finishMark, finishCopy, finishRecord);
  frame.append(board, finish);
  boardArea.append(frame);
  const status = el("p", "slide-status");
  status.id = statusId;
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  main.append(boardArea, status);

  // Controls: undo + reshuffle; a keyboard/swipe cheat sheet on wide layouts.
  const controls = el("div", "slide-controls");
  const undoButton = el("button", "slide-action slide-undo");
  undoButton.type = "button";
  undoButton.setAttribute("aria-label", "撤销上一步");
  undoButton.setAttribute("aria-keyshortcuts", "U");
  const undoIcon = el("span", "slide-action-icon", "↶");
  undoIcon.setAttribute("aria-hidden", "true");
  undoButton.append(undoIcon, el("span", "slide-action-text", "撤销"));
  const resetButton = el("button", "slide-action slide-reset");
  resetButton.type = "button";
  resetButton.setAttribute("aria-label", "重新洗牌当前难度");
  const resetIcon = el("span", "slide-action-icon", "⟳");
  resetIcon.setAttribute("aria-hidden", "true");
  resetButton.append(resetIcon, el("span", "slide-action-text", "重新洗牌"));
  const keysTip = el("p", "slide-keys");
  const keysMain = el("span", "slide-keys-line");
  const arrowKeys = el("kbd", "slide-kbd-wide", "↑↓←→");
  arrowKeys.setAttribute("aria-hidden", "true");
  keysMain.append(arrowKeys);
  keysMain.append(document.createTextNode(" / "));
  const wasdKeys = el("kbd", "slide-kbd-wide", "WASD");
  wasdKeys.setAttribute("aria-hidden", "true");
  keysMain.append(wasdKeys, document.createTextNode(" 把对应方向的数字移入空格"));
  const keysSub = el("span", "slide-keys-sub", "也可在棋盘上朝数字要滑动的方向轻扫");
  keysTip.append(keysMain, keysSub);
  controls.append(undoButton, resetButton, keysTip);

  layout.append(head, hud, levels, main, controls);
  stage.append(layout);
  root.append(stage);

  // --------------------------------------------------------------- helpers
  function later(callback, delay) {
    const timer = setTimeout(() => {
      timers.delete(timer);
      if (!destroyed) callback();
    }, delay);
    timers.add(timer);
    return timer;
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

  function focusBoard() {
    if (destroyed || !board.isConnected) return;
    try {
      board.focus({ preventScroll: true });
    } catch {
      board.focus();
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

  function isPlayable() {
    return phase === "playing" && (model.status === "ready" || model.status === "playing");
  }

  // --------------------------------------------------------------- timer
  function syncTimer() {
    timerBase.elapsed = model.elapsed;
    timerBase.at = nowMs();
    timerBase.startedAt = model.startedAt;
    timerBase.running = phase === "playing" && model.status === "playing"
      && model.started === true && model.elapsed !== null;
  }

  function currentElapsed() {
    if (!timerBase.running) return timerBase.elapsed;
    // Server elapsed + local wall-clock delta keeps ticking between updates;
    // the started_at anchor re-derives the value after a refresh and only
    // joins in when it agrees with the server snapshot (guards clock skew).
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
    setText(timeStat.value, formatTime(currentElapsed()));
  }

  const ticker = setInterval(paintTime, TICK_MS);

  // --------------------------------------------------------------- board DOM
  function createTile(value, size) {
    const node = el("button", "slide-tile", String(value));
    node.type = "button";
    node.dataset.tile = String(value);
    node.dataset.digits = String(String(value).length);
    node.dataset.band = String(bandFor(value, size));
    node.dataset.deal = String(value % 10);
    node.setAttribute("aria-label", `数字 ${value}`);
    return { el: node, value, row: -1, col: -1, home: false, movable: false, hint: false };
  }

  function positionTile(tile, row, col) {
    if (tile.row === row && tile.col === col) return;
    tile.row = row;
    tile.col = col;
    tile.el.style.gridRow = String(row + 1);
    tile.el.style.gridColumn = String(col + 1);
    tile.el.dataset.row = String(row);
    tile.el.dataset.col = String(col);
  }

  function rebuildBoard(nextModel) {
    const size = nextModel.size;
    board.style.setProperty("--slide-n", String(size));
    const slotNodes = [];
    for (let index = 0; index < size * size; index++) {
      const slot = el("div", "slide-slot");
      slot.setAttribute("aria-hidden", "true");
      slot.dataset.index = String(index);
      slot.style.gridRow = String(Math.floor(index / size) + 1);
      slot.style.gridColumn = String((index % size) + 1);
      slotNodes.push(slot);
    }
    board.replaceChildren(...slotNodes);
    slots = slotNodes;
    blankSlotIndex = -1;
    tiles = new Map();
    for (let value = 1; value < size * size; value++) {
      const tile = createTile(value, size);
      tiles.set(value, tile);
      board.append(tile.el);
    }
    renderedSize = size;
    displayedFlat = nextModel.flat.slice();
    for (let index = 0; index < displayedFlat.length; index++) {
      const value = displayedFlat[index];
      if (value > 0) {
        const tile = tiles.get(value);
        if (tile) positionTile(tile, Math.floor(index / size), index % size);
      }
    }
  }

  function finishAnimation() {
    if (!animation) return;
    clearTimeout(animation.timer);
    timers.delete(animation.timer);
    const node = animation.el;
    if (node) {
      node.classList.remove("is-sliding");
      node.style.transition = "";
      node.style.transform = "";
    }
    animation = null;
  }

  // FLIP: move the tile's grid cell, then slide it from its old box to the new
  // one with a transform transition.  The tile element itself is never rebuilt.
  function animateSlide(nextModel) {
    const move = nextModel.lastMove;
    if (!move) return false;
    const size = nextModel.size;
    const fromIndex = move.from.row * size + move.from.col;
    const toIndex = move.to.row * size + move.to.col;
    if (displayedFlat[fromIndex] !== move.tile || displayedFlat[toIndex] !== 0) return false;
    const expected = displayedFlat.slice();
    expected[fromIndex] = 0;
    expected[toIndex] = move.tile;
    if (!sameFlat(expected, nextModel.flat)) return false;
    const tile = tiles.get(move.tile);
    if (!tile || !tile.el.isConnected) return false;
    const oldRect = tile.el.getBoundingClientRect();
    positionTile(tile, move.to.row, move.to.col);
    const newRect = tile.el.getBoundingClientRect();
    const dx = oldRect.left - newRect.left;
    const dy = oldRect.top - newRect.top;
    displayedFlat = nextModel.flat.slice();
    if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5) return false;
    tile.el.classList.add("is-sliding");
    tile.el.style.transition = "none";
    tile.el.style.transform = `translate(${dx}px, ${dy}px)`;
    void tile.el.offsetWidth;
    tile.el.style.transition = "";
    tile.el.style.transform = "";
    const timer = setTimeout(() => {
      timers.delete(timer);
      if (animation && animation.timer === timer) animation = null;
      tile.el.classList.remove("is-sliding");
    }, SLIDE_MS);
    timers.add(timer);
    animation = { timer, el: tile.el };
    return true;
  }

  function updateBlankSlot(blankIndex) {
    if (blankSlotIndex === blankIndex) return;
    if (blankSlotIndex >= 0 && slots[blankSlotIndex]) slots[blankSlotIndex].classList.remove("is-blank");
    if (slots[blankIndex]) slots[blankIndex].classList.add("is-blank");
    blankSlotIndex = blankIndex;
  }

  function applyTileStates(nextModel) {
    const size = nextModel.size;
    const flat = nextModel.flat;
    const blank = nextModel.blankIndex;
    const indexByValue = new Map();
    for (let index = 0; index < flat.length; index++) {
      if (flat[index] > 0) indexByValue.set(flat[index], index);
    }
    const hintTile = nextModel.hint ? nextModel.hint.tile : 0;
    for (let value = 1; value < size * size; value++) {
      const tile = tiles.get(value);
      if (!tile) continue;
      const index = indexByValue.has(value) ? indexByValue.get(value) : value - 1;
      const row = Math.floor(index / size);
      const col = index % size;
      const home = index === value - 1;
      const movable = Math.abs(row - nextModel.blankRow) + Math.abs(col - nextModel.blankCol) === 1;
      const hinted = hintTile === value;
      tile.home = home;
      tile.movable = movable;
      tile.hint = hinted;
      tile.el.classList.toggle("is-home", home);
      tile.el.classList.toggle("is-movable", movable && isPlayable());
      tile.el.classList.toggle("is-hint", hinted);
      tile.el.dataset.home = String(home);
      const bits = [`数字 ${value}`, `第 ${row + 1} 行第 ${col + 1} 列`];
      if (home) bits.push("已归位");
      if (hinted) bits.push("提示可滑入空格");
      else if (movable && isPlayable()) bits.push("可滑入空格");
      else if (movable) bits.push("与空格相邻");
      const label = bits.join("，");
      if (tile.el.getAttribute("aria-label") !== label) tile.el.setAttribute("aria-label", label);
    }
  }

  function syncBoard(nextModel, animate) {
    const size = nextModel.size;
    const needsRebuild = renderedSize !== size || tiles.size !== size * size - 1;
    if (needsRebuild) {
      rebuildBoard(nextModel);
      applyTileStates(nextModel);
      updateBlankSlot(nextModel.blankIndex);
      return;
    }
    const animated = animate && animateSlide(nextModel);
    if (!animated) {
      const indexByValue = new Map();
      for (let index = 0; index < nextModel.flat.length; index++) {
        if (nextModel.flat[index] > 0) indexByValue.set(nextModel.flat[index], index);
      }
      for (const [value, tile] of tiles) {
        const index = indexByValue.has(value) ? indexByValue.get(value) : value - 1;
        positionTile(tile, Math.floor(index / size), index % size);
      }
      displayedFlat = nextModel.flat.slice();
    }
    applyTileStates(nextModel);
    updateBlankSlot(nextModel.blankIndex);
  }

  // --------------------------------------------------------------- painting
  function paintHeader() {
    setText(title, `把 1–${model.total} 排整齐`);
    setText(levelBadge, `${model.difficultyName} · ${model.size}×${model.size}`);
  }

  function paintHud() {
    setText(movesStat.value, String(model.moves));
    setText(bestStat.value, model.bestTime !== null ? formatTime(model.bestTime) : "—");
    setText(bestMovesLine, model.bestMoves !== null ? `步数 ${model.bestMoves}` : "步数 —");
    bestStat.box.classList.toggle("is-new-best", model.newBest);
    newBestBadge.hidden = !model.newBest;
    setText(correctValue, String(model.correct));
    setText(totalValue, `/${model.total}`);
    progressStat.dataset.complete = String(model.status === "won");
    const percent = model.total > 0 ? Math.round((model.correct / model.total) * 100) : 0;
    const width = `${percent}%`;
    if (progressFill.style.width !== width) progressFill.style.width = width;
    progressTrack.setAttribute("aria-valuemax", String(model.total));
    progressTrack.setAttribute("aria-valuenow", String(model.correct));
    progressTrack.setAttribute("aria-valuetext", `已归位 ${model.correct}/${model.total}`);
  }

  function paintLevels() {
    const editable = phase === "playing" && model.status === "ready";
    for (const spec of FALLBACK_DIFFICULTIES) {
      const record = levelButtons.get(spec.id);
      if (!record) continue;
      const entry = model.difficulties.find(item => item.id === spec.id) || spec;
      const selected = model.difficulty === spec.id;
      record.button.setAttribute("aria-checked", String(selected));
      record.button.tabIndex = selected ? 0 : -1;
      record.button.classList.toggle("is-selected", selected);
      record.button.classList.toggle("is-locked", !editable);
      setButtonDisabled(record.button, !editable);
      setText(record.name, entry.name || spec.name);
      setText(record.size, `${entry.size || spec.size}×${entry.size || spec.size}`);
      setText(record.best, bestLine({
        bestTime: entry.bestTime === undefined ? null : entry.bestTime,
        bestMoves: entry.bestMoves === undefined ? null : entry.bestMoves,
      }));
    }
    let note = "首步前可切换";
    if (phase === "paused" && !TERMINAL.has(model.status)) note = "已暂停 · 锁定";
    else if (TERMINAL.has(model.status) || phase !== "playing") note = "本局已定";
    else if (model.status !== "ready") note = "首步后已锁定";
    setText(levelsNote, note);
    levels.dataset.locked = String(!editable);
  }

  function paintControls() {
    const playable = isPlayable();
    setButtonDisabled(undoButton, !(playable && model.undoAvailable));
    setButtonDisabled(resetButton, !playable);
    board.dataset.interactive = String(playable);
  }

  function paintFlags() {
    stage.dataset.phase = phase;
    stage.dataset.status = model.status;
    stage.dataset.difficulty = model.difficulty;
    const paused = phase === "paused" && !TERMINAL.has(model.status);
    frame.classList.toggle("is-won", model.status === "won");
    frame.classList.toggle("is-stopped", model.status === "stopped");
    frame.classList.toggle("is-paused", paused);
    board.classList.toggle("is-paused", paused);
  }

  function paintFinish() {
    const won = model.status === "won";
    finish.hidden = !won;
    if (!won) {
      finishRecord.hidden = true;
      return;
    }
    setText(finishMeta, `用时 ${formatTime(model.elapsed)} · ${model.moves} 步`);
    const recordBits = [];
    if (model.newBestTime) recordBits.push("最佳用时");
    if (model.newBestMoves) recordBits.push("最佳步数");
    finishRecord.hidden = !model.newBest;
    if (model.newBest) {
      setText(finishRecord, recordBits.length >= 2
        ? `刷新${recordBits[0]}与${recordBits[1]}` : `刷新${recordBits[0] || "纪录"}`);
    }
  }

  function paintStatus() {
    const text = statusText(model, phase, localNote);
    setText(status, text);
    let tone = "normal";
    if (localNote) tone = "note";
    else if (phase === "paused" && !TERMINAL.has(model.status)) tone = "paused";
    else if (model.status === "won") tone = "won";
    else if (model.status === "stopped") tone = "stopped";
    else if (model.hint && model.hint.text) tone = "hint";
    if (status.dataset.tone !== tone) status.dataset.tone = tone;
  }

  function paintBoardA11y() {
    const blankRow = model.blankRow + 1;
    const blankCol = model.blankCol + 1;
    const label = `数字华容道 ${model.size}×${model.size} 棋盘，空格在第 ${blankRow} 行第 ${blankCol} 列。`
      + "点按相邻数字，或用方向键、WASD 把对应方向相邻的数字移入空格，也可以在棋盘上轻扫。";
    if (board.getAttribute("aria-label") !== label) board.setAttribute("aria-label", label);
    if (board.getAttribute("aria-describedby") !== statusId) board.setAttribute("aria-describedby", statusId);
  }

  function pulseDeal() {
    stage.classList.remove("is-dealing");
    void stage.offsetWidth;
    stage.classList.add("is-dealing");
    if (dealTimer) {
      clearTimeout(dealTimer);
      timers.delete(dealTimer);
    }
    dealTimer = later(() => {
      dealTimer = 0;
      stage.classList.remove("is-dealing");
    }, DEAL_MS);
  }

  function celebrate() {
    stage.classList.add("is-celebrating");
    if (celebrateTimer) {
      clearTimeout(celebrateTimer);
      timers.delete(celebrateTimer);
    }
    celebrateTimer = later(() => {
      celebrateTimer = 0;
      stage.classList.remove("is-celebrating");
    }, CELEBRATE_MS);
  }

  function paintEverything(previousStatus, eventChanged) {
    paintHeader();
    paintHud();
    paintLevels();
    paintControls();
    paintFlags();
    paintFinish();
    paintStatus();
    paintBoardA11y();
    paintTime();
    if (eventChanged && (model.lastEvent.type === "reset" || model.lastEvent.type === "level")) {
      pulseDeal();
    }
    if (hasPainted && model.status === "won" && previousStatus !== "won") celebrate();
  }

  // A lighter repaint used for local notes and after a submission settles.
  function repaintLocal() {
    paintStatus();
    paintControls();
    applyTileStates(model);
  }

  function showNote(text) {
    localNote = text;
    if (noteTimer) {
      clearTimeout(noteTimer);
      timers.delete(noteTimer);
      noteTimer = 0;
    }
    noteTimer = later(() => {
      noteTimer = 0;
      localNote = "";
      paintStatus();
    }, NOTE_MS);
    paintStatus();
  }

  // --------------------------------------------------------------- submits
  // The shared page disables every button in the game view while a move is in
  // flight, which drops focus from a focused tile / button to <body>.  We
  // remember where focus belonged and hand it back once the move settles.
  function settleFocus(target) {
    if (destroyed || !target || !target.isConnected) return;
    const active = document.activeElement;
    const lost = !active || active === document.body || active === document.documentElement;
    if (!lost) return;
    if (!target.disabled) {
      try {
        target.focus({ preventScroll: true });
      } catch {
        try { target.focus(); } catch { /* ignore */ }
      }
    } else if (target !== board) {
      focusBoard();
    }
  }

  function dispatch(value, focusTarget) {
    if (destroyed || pending) return false;
    pending = true;
    const focusReturn = focusTarget
      || (document.activeElement && document.activeElement !== document.body
        ? document.activeElement : board);
    if (localNote) {
      localNote = "";
      if (noteTimer) {
        clearTimeout(noteTimer);
        timers.delete(noteTimer);
        noteTimer = 0;
      }
    }
    paintStatus();
    let outcome;
    try {
      outcome = api.move(value);
    } catch {
      pending = false;
      showNote("这一步没有提交成功，请再试一次。");
      settleFocus(focusReturn);
      return false;
    }
    Promise.resolve(outcome).then(ok => {
      if (destroyed) return;
      pending = false;
      if (ok === false) showNote("这一步没有提交成功，请再试一次。");
      else repaintLocal();
      settleFocus(focusReturn);
    }).catch(() => {
      if (destroyed) return;
      pending = false;
      showNote("这一步没有提交成功，请再试一次。");
      settleFocus(focusReturn);
    });
    return true;
  }

  function submitCell(row, col, focusTarget) {
    if (destroyed || pending || !isPlayable()) return false;
    const size = model.size;
    if (!isInt(row) || !isInt(col) || row < 0 || col < 0 || row >= size || col >= size) return false;
    const index = row * size + col;
    const tile = model.flat[index];
    if (tile === 0) {
      showNote("空格本身不用点：点它上下左右紧挨着的数字，就能把数字滑进来。");
      return false;
    }
    if (Math.abs(row - model.blankRow) + Math.abs(col - model.blankCol) !== 1) {
      showNote(`数字 ${tile} 现在还不挨着空格，只能滑动空格上下左右紧挨着的数字。`);
      return false;
    }
    return dispatch({ row, col }, focusTarget);
  }

  function submitUndo(focusTarget) {
    if (destroyed || pending || !isPlayable() || !model.undoAvailable) return false;
    return dispatch({ action: "undo" }, focusTarget);
  }

  function submitReset(focusTarget) {
    if (destroyed || pending || !isPlayable()) return false;
    return dispatch({ action: "reset" }, focusTarget);
  }

  function selectLevel(id, keyboard) {
    if (destroyed || pending || !isPlayable() || model.status !== "ready") return false;
    if (!SIZE_BY_ID[id] || id === model.difficulty) return false;
    const sent = dispatch({ action: "level", value: id }, keyboard ? document.activeElement : board);
    if (sent && !keyboard) focusBoard();
    return sent;
  }

  // --------------------------------------------------------------- events
  function onBoardClick(event) {
    if (destroyed || event.defaultPrevented) return;
    if (nowMs() - lastSwipeAt < SWIPE_SUPPRESS_MS) return;
    const node = event.target && typeof event.target.closest === "function"
      ? event.target.closest(".slide-tile") : null;
    if (!node || !board.contains(node)) return;
    if (!isPlayable()) {
      if (phase === "paused") showNote("已暂停：点下方「继续游戏」回来再滑。");
      return;
    }
    const row = Number(node.dataset.row);
    const col = Number(node.dataset.col);
    if (!isInt(row) || !isInt(col)) return;
    submitCell(row, col, node);
  }

  function onUndoClick() {
    if (destroyed) return;
    if (!isPlayable()) return;
    if (!model.undoAvailable) {
      showNote(model.status === "ready" ? "还没走过第一步，现在没有可以撤销的操作。" : "现在没有可以撤销的步骤了。");
      return;
    }
    submitUndo(undoButton);
  }

  function onResetClick() {
    if (destroyed || !isPlayable()) return;
    submitReset(resetButton);
  }

  function onLevelClick(event, id) {
    if (destroyed) return;
    const keyboard = event.detail === 0;
    if (!isPlayable() || model.status !== "ready" || pending) {
      if (!keyboard && id === model.difficulty) focusBoard();
      return;
    }
    if (id === model.difficulty) {
      if (!keyboard) focusBoard();
      return;
    }
    selectLevel(id, keyboard);
  }

  function onLevelKeyDown(event, id) {
    if (destroyed || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
    const navigation = ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"];
    if (!navigation.includes(event.key)) return;
    event.preventDefault();
    event.stopPropagation();
    if (pending || !isPlayable() || model.status !== "ready") return;
    const currentIndex = Math.max(0, DIFFICULTY_IDS.indexOf(model.difficulty));
    let nextIndex = currentIndex;
    if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
      nextIndex = (currentIndex + DIFFICULTY_IDS.length - 1) % DIFFICULTY_IDS.length;
    } else if (event.key === "ArrowRight" || event.key === "ArrowDown") {
      nextIndex = (currentIndex + 1) % DIFFICULTY_IDS.length;
    } else if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = DIFFICULTY_IDS.length - 1;
    const nextId = DIFFICULTY_IDS[nextIndex];
    if (!nextId || nextId === id) return;
    focusLevel(nextId);
    selectLevel(nextId, true);
  }

  function onKeydown(event) {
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
    const key = raw.length === 1 ? raw.toLowerCase() : raw;
    if (key === "u" || key === "z") {
      const active = document.activeElement;
      if (submitUndo(active && active !== document.body ? active : board)) event.preventDefault();
      return;
    }
    const delta = KEY_DELTAS[key];
    if (!delta) return;
    if (!isPlayable() || pending) return;
    const row = model.blankRow + delta[0];
    const col = model.blankCol + delta[1];
    const size = model.size;
    event.preventDefault();
    if (row < 0 || col < 0 || row >= size || col >= size) {
      const side = delta[0] < 0 ? "上方" : delta[0] > 0 ? "下方" : delta[1] < 0 ? "左侧" : "右侧";
      showNote(`空格${side}已经没有数字了，换一个方向，或点按空格旁边的数字。`);
      return;
    }
    const active = document.activeElement;
    submitCell(row, col, active && active !== document.body ? active : board);
  }

  // Swipe: a tile travels in the direction the finger moved, into the blank.
  function beginSwipe(clientX, clientY, id) {
    if (destroyed || pending || !isPlayable()) {
      swipe = null;
      return;
    }
    swipe = { x: clientX, y: clientY, id };
  }

  function endSwipe(clientX, clientY, id) {
    if (!swipe) return;
    if (id !== undefined && swipe.id !== undefined && id !== swipe.id) return;
    const start = swipe;
    swipe = null;
    if (destroyed || pending || !isPlayable()) return;
    const dx = clientX - start.x;
    const dy = clientY - start.y;
    if (Math.max(Math.abs(dx), Math.abs(dy)) < SWIPE_MIN) return;
    lastSwipeAt = nowMs();
    const direction = Math.abs(dx) >= Math.abs(dy) ? (dx > 0 ? "right" : "left") : (dy > 0 ? "down" : "up");
    const vector = SWIPE_VECTORS[direction];
    const row = model.blankRow - vector[0];
    const col = model.blankCol - vector[1];
    const size = model.size;
    if (row < 0 || col < 0 || row >= size || col >= size) {
      const side = vector[0] < 0 ? "下方" : vector[0] > 0 ? "上方" : vector[1] < 0 ? "右侧" : "左侧";
      showNote(`空格${side}没有数字，往别的方向轻扫，或直接点按空格旁边的数字。`);
      return;
    }
    submitCell(row, col, board);
  }

  function onPointerDown(event) {
    if (destroyed) return;
    if (event.pointerType === "mouse" && event.button !== 0) return;
    if (event.isPrimary === false) return;
    beginSwipe(event.clientX, event.clientY, event.pointerId);
  }

  function onPointerUp(event) {
    endSwipe(event.clientX, event.clientY, event.pointerId);
  }

  function onPointerCancel() {
    swipe = null;
  }

  function onTouchStart(event) {
    const touch = event.touches && event.touches.length === 1 ? event.touches[0] : null;
    if (!touch || destroyed || pending || !isPlayable()) {
      touchStart = null;
      return;
    }
    touchStart = { x: touch.clientX, y: touch.clientY };
  }

  function onTouchEnd(event) {
    if (!touchStart) return;
    const touch = event.changedTouches && event.changedTouches[0];
    const start = touchStart;
    touchStart = null;
    if (!touch || destroyed || pending || !isPlayable()) return;
    const dx = touch.clientX - start.x;
    const dy = touch.clientY - start.y;
    if (Math.max(Math.abs(dx), Math.abs(dy)) < SWIPE_MIN) return;
    lastSwipeAt = nowMs();
    const direction = Math.abs(dx) >= Math.abs(dy) ? (dx > 0 ? "right" : "left") : (dy > 0 ? "down" : "up");
    const vector = SWIPE_VECTORS[direction];
    const row = model.blankRow - vector[0];
    const col = model.blankCol - vector[1];
    const size = model.size;
    if (row < 0 || col < 0 || row >= size || col >= size) {
      showNote("这个方向没有可以滑入空格的数字，换个方向轻扫试试。");
      return;
    }
    submitCell(row, col, board);
  }

  function onTouchCancel() {
    touchStart = null;
  }

  function listen(target, type, handler) {
    target.addEventListener(type, handler);
    listeners.push([target, type, handler]);
  }

  // Registered once: clicks are delegated to the persistent board element and
  // pointer events are observed at document level so no capture is needed.
  listen(board, "click", onBoardClick);
  listen(undoButton, "click", onUndoClick);
  listen(resetButton, "click", onResetClick);
  for (const id of DIFFICULTY_IDS) {
    const record = levelButtons.get(id);
    listen(record.button, "click", event => onLevelClick(event, id));
    listen(record.button, "keydown", event => onLevelKeyDown(event, id));
  }
  listen(document, "keydown", onKeydown);
  if (typeof globalThis.PointerEvent === "function") {
    listen(board, "pointerdown", onPointerDown);
    listen(document, "pointerup", onPointerUp);
    listen(document, "pointercancel", onPointerCancel);
  } else {
    listen(board, "touchstart", onTouchStart);
    listen(document, "touchend", onTouchEnd);
    listen(document, "touchcancel", onTouchCancel);
  }

  // --------------------------------------------------------------- update
  function update(nextRoom) {
    if (destroyed) return;
    finishAnimation();
    const previousStatus = model ? model.status : "";
    currentRoom = nextRoom || currentRoom;
    phase = typeof currentRoom?.phase === "string" ? currentRoom.phase : "playing";
    const nextModel = normalizeModel(currentRoom?.view, currentRoom);
    const eventChanged = nextModel.lastEvent.seq !== lastPaintedSeq
      || nextModel.lastEvent.type !== lastPaintedType;
    model = nextModel;
    if (eventChanged) {
      if (noteTimer) {
        clearTimeout(noteTimer);
        timers.delete(noteTimer);
        noteTimer = 0;
      }
      localNote = "";
    }
    syncTimer();
    const animate = eventChanged && Boolean(model.lastMove) && SLIDE_EVENTS.has(model.lastEvent.type);
    syncBoard(model, animate && !prefersReducedMotion());
    paintEverything(previousStatus, eventChanged);
    lastPaintedSeq = model.lastEvent.seq;
    lastPaintedType = model.lastEvent.type;
    hasPainted = true;
  }

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    finishAnimation();
    clearInterval(ticker);
    for (const timer of timers) clearTimeout(timer);
    timers.clear();
    noteTimer = 0;
    dealTimer = 0;
    celebrateTimer = 0;
    for (const [target, type, handler] of listeners) target.removeEventListener(type, handler);
    listeners.length = 0;
    tiles.clear();
    slots = [];
    swipe = null;
    touchStart = null;
  }

  // Initial paint (also registers the timer baseline).
  update(room);
  return { update, destroy };
}

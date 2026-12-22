// 汉诺塔 renderer.  Rules, levels, the clock, records, undo history and the
// optimal BFS hint all live on the server; this module only draws the public
// view and submits allowlisted JSON through `api.move`:
//
//   {"action": "move", "from": 0, "to": 2}     from/to: 0=A, 1=B, 2=C
//   {"action": "undo"}                          undo the last move
//   {"action": "reset"}                         reset the current level
//   {"action": "level", "value": "easy" | "classic" | "expert"}
//
// Interaction summary:
//   * click / tap a peg to pick up its top disc, then click a highlighted peg
//     to drop it; clicking the selected peg again (or Esc) cancels;
//   * press 1 / 2 / 3 or A / B / C to pick up / drop with the keyboard;
//   * U / Z undo the last move when possible;
//   * the three level capsules are radios: click, or use the arrow keys / Home
//     / End while the round is still ready (before the first legal move).
//   * hint text and highlights come from `view.hint` (the public "更多 → 提示"
//     menu owns the hint action; this renderer never sends one).
//
// Discs are keyed by their number and patched in place: a move moves one disc
// node to the destination stack and animates it with a FLIP transform, so the
// peg buttons keep their focus.  Board / level / status changes are painted
// only when the public state actually differs.  Everything is drawn with CSS
// gradients and tiny inline text; there are no external assets.

import { el } from "../ui.js";

const DIFFICULTY_IDS = ["easy", "classic", "expert"];
const DEFAULT_DIFFICULTY = "classic";
const DISCS_BY_ID = { easy: 3, classic: 4, expert: 5 };
const NAME_BY_ID = { easy: "轻松", classic: "经典", expert: "挑战" };
const FALLBACK_DIFFICULTIES = [
  { id: "easy", name: "轻松", discs: 3 },
  { id: "classic", name: "经典", discs: 4 },
  { id: "expert", name: "挑战", discs: 5 },
];
const STATUSES = ["ready", "playing", "won", "stopped"];
const TERMINAL = new Set(["won", "stopped"]);
const EVENT_TYPES = new Set(["start", "move", "undo", "reset", "level", "hint", "win", "stopped"]);
const MOVE_EVENTS = new Set(["move", "undo", "win"]);
const PEG_COUNT = 3;
const PEG_NAMES = ["A 柱", "B 柱", "C 柱"];
const PEG_LETTERS = ["A", "B", "C"];
const KEY_TO_PEG = { "1": 0, "2": 1, "3": 2, a: 0, b: 1, c: 2 };
const MAX_BEST_TIME = 24 * 60 * 60;
const MAX_BEST_MOVES = 100000;
const MAX_DISCS = 9;
const NOTE_MS = 2800;
const FLIP_MS = 260;
const TICK_MS = 250;
const CELEBRATE_MS = 1000;
const DEAL_MS = 460;

let renderCount = 0;

const isInt = (value) => typeof value === "number" && Number.isInteger(value);
const isFiniteNumber = (value) => typeof value === "number" && Number.isFinite(value);

function prefersReducedMotion() {
  try {
    return typeof globalThis.matchMedia === "function"
      && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

function formatTime(seconds) {
  const total = Math.max(0, isInt(seconds) ? seconds : 0);
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  return `${String(minutes).padStart(2, "0")}:${String(rest).padStart(2, "0")}`;
}

function validBestTime(value) {
  return isInt(value) && value >= 1 && value <= MAX_BEST_TIME;
}

function validBestMoves(value, discs) {
  return isInt(value) && value >= (1 << discs) - 1 && value <= MAX_BEST_MOVES;
}

function defaultPegs(discs) {
  const tower = [];
  for (let disc = discs; disc >= 1; disc--) tower.push(disc);
  return [tower, [], []];
}

function normalizePegs(raw, discs) {
  if (!Array.isArray(raw) || raw.length !== PEG_COUNT) return defaultPegs(discs);
  const pegs = [];
  const seen = new Set();
  for (const source of raw) {
    if (!Array.isArray(source)) return defaultPegs(discs);
    const peg = [];
    for (let index = 0; index < source.length; index++) {
      const disc = source[index];
      if (!isInt(disc) || disc < 1 || disc > discs || seen.has(disc)) return defaultPegs(discs);
      if (index < source.length - 1 && disc <= source[index + 1]) return defaultPegs(discs);
      seen.add(disc);
      peg.push(disc);
    }
    pegs.push(peg);
  }
  if (seen.size !== discs) return defaultPegs(discs);
  return pegs;
}

function samePegs(left, right) {
  if (!Array.isArray(left) || !Array.isArray(right) || left.length !== right.length) return false;
  for (let peg = 0; peg < left.length; peg++) {
    if (!Array.isArray(left[peg]) || !Array.isArray(right[peg]) || left[peg].length !== right[peg].length) {
      return false;
    }
    for (let index = 0; index < left[peg].length; index++) {
      if (left[peg][index] !== right[peg][index]) return false;
    }
  }
  return true;
}

function settledCount(pegs, discs) {
  const goal = pegs[2];
  let count = 0;
  while (count < goal.length && count < discs && goal[count] === discs - count) count += 1;
  return count;
}

function targetsFor(pegs, source) {
  const result = [];
  if (!isInt(source) || source < 0 || source >= PEG_COUNT) return result;
  const stack = pegs[source];
  if (!Array.isArray(stack) || !stack.length) return result;
  const disc = stack[stack.length - 1];
  for (let target = 0; target < PEG_COUNT; target++) {
    if (target === source) continue;
    const top = pegs[target].length ? pegs[target][pegs[target].length - 1] : 0;
    if (!top || top > disc) result.push(target);
  }
  return result;
}

function bestLine(entry) {
  const bits = [];
  if (entry.bestMoves !== null) bits.push(`${entry.bestMoves}步`);
  if (entry.bestTime !== null) bits.push(formatTime(entry.bestTime));
  return bits.length ? `最佳 ${bits.join("·")}` : "尚无最佳";
}

function bestAria(entry) {
  const bits = [];
  if (entry.bestMoves !== null) bits.push(`最佳步数 ${entry.bestMoves} 步`);
  if (entry.bestTime !== null) bits.push(`最佳用时 ${formatTime(entry.bestTime)}`);
  return bits.length ? bits.join("、") : "暂无最佳纪录";
}

function normalizeDifficulties(raw) {
  const byId = new Map();
  if (Array.isArray(raw)) {
    for (const entry of raw) {
      if (entry && typeof entry === "object" && DISCS_BY_ID[entry.id]) byId.set(entry.id, entry);
    }
  }
  return FALLBACK_DIFFICULTIES.map(spec => {
    const source = byId.get(spec.id) || {};
    const name = typeof source.name === "string" && source.name.trim()
      ? source.name.trim().slice(0, 8) : spec.name;
    return {
      id: spec.id,
      name,
      discs: spec.discs,
      bestMoves: validBestMoves(source.best_moves, spec.discs) ? source.best_moves : null,
      bestTime: validBestTime(source.best_time) ? source.best_time : null,
    };
  });
}

function normalizeHint(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const { from, to, disc, text } = raw;
  if (!isInt(from) || from < 0 || from >= PEG_COUNT) return null;
  if (!isInt(to) || to < 0 || to >= PEG_COUNT || to === from) return null;
  if (!isInt(disc) || disc < 1 || disc > MAX_DISCS) return null;
  if (typeof text !== "string" || !text.trim() || text.length > 240) return null;
  return { from, to, disc, text };
}

function normalizeEvent(raw) {
  const event = { seq: 0, type: "start" };
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return event;
  if (isInt(raw.seq) && raw.seq >= 0) event.seq = raw.seq;
  if (EVENT_TYPES.has(raw.type)) event.type = raw.type;
  if (["move", "undo", "hint", "win"].includes(event.type)) {
    if (isInt(raw.from) && raw.from >= 0 && raw.from < PEG_COUNT) event.from = raw.from;
    if (isInt(raw.to) && raw.to >= 0 && raw.to < PEG_COUNT) event.to = raw.to;
    if (isInt(raw.disc) && raw.disc >= 1 && raw.disc <= MAX_DISCS) event.disc = raw.disc;
    if (event.from === event.to) {
      delete event.from;
      delete event.to;
    }
  }
  if (event.type === "level" || event.type === "reset") {
    if (DIFFICULTY_IDS.includes(raw.difficulty)) event.difficulty = raw.difficulty;
    if (isInt(raw.discs) && raw.discs > 0) event.discs = raw.discs;
  }
  for (const flag of ["new_best", "new_best_moves", "new_best_time"]) {
    if (typeof raw[flag] === "boolean") event[flag] = raw[flag];
  }
  for (const key of ["moves", "elapsed"]) {
    if (isInt(raw[key]) && raw[key] >= 0) event[key] = raw[key];
  }
  return event;
}

function normalizeModel(view, room) {
  const source = view && typeof view === "object" && !Array.isArray(view) ? view : {};
  const difficulty = DIFFICULTY_IDS.includes(source.difficulty) ? source.difficulty : DEFAULT_DIFFICULTY;
  const expectedDiscs = DISCS_BY_ID[difficulty];
  const discs = isInt(source.discs) && source.discs >= 2 && source.discs <= 6 ? source.discs : expectedDiscs;
  const pegs = normalizePegs(source.pegs, discs);
  const difficulties = normalizeDifficulties(source.difficulties);
  const bestMovesAll = { easy: null, classic: null, expert: null };
  const bestTimes = { easy: null, classic: null, expert: null };
  for (const entry of difficulties) {
    bestMovesAll[entry.id] = entry.bestMoves;
    bestTimes[entry.id] = entry.bestTime;
  }
  if (source.best_moves_all && typeof source.best_moves_all === "object") {
    for (const id of DIFFICULTY_IDS) {
      if (validBestMoves(source.best_moves_all[id], DISCS_BY_ID[id])) {
        bestMovesAll[id] = source.best_moves_all[id];
      }
    }
  }
  if (source.best_times && typeof source.best_times === "object") {
    for (const id of DIFFICULTY_IDS) {
      if (validBestTime(source.best_times[id])) bestTimes[id] = source.best_times[id];
    }
  }
  for (const entry of difficulties) {
    entry.bestMoves = bestMovesAll[entry.id];
    entry.bestTime = bestTimes[entry.id];
  }
  const keptMoves = validBestMoves(source.best_moves, discs) ? source.best_moves : null;
  const keptTime = validBestTime(source.best_time) ? source.best_time : null;
  const status = STATUSES.includes(source.status) ? source.status : "ready";
  const lastEvent = normalizeEvent(source.last_event);
  const lastMove = MOVE_EVENTS.has(lastEvent.type)
    && isInt(lastEvent.from) && isInt(lastEvent.to) && isInt(lastEvent.disc)
    && lastEvent.from !== lastEvent.to
    ? { type: lastEvent.type, from: lastEvent.from, to: lastEvent.to, disc: lastEvent.disc }
    : null;
  const phase = typeof room?.phase === "string" ? room.phase : "playing";
  return {
    difficulty,
    difficultyName: (difficulties.find(entry => entry.id === difficulty) || { name: NAME_BY_ID[difficulty] }).name,
    discs,
    pegs,
    moves: isInt(source.moves) && source.moves >= 0 ? source.moves : 0,
    minMoves: (1 << discs) - 1,
    elapsed: isInt(source.elapsed) && source.elapsed >= 0 ? source.elapsed : 0,
    startedAt: isFiniteNumber(source.started_at) ? source.started_at : null,
    status,
    finished: TERMINAL.has(status),
    outcome: typeof source.outcome === "string" ? source.outcome : "",
    bestMoves: keptMoves !== null ? keptMoves : bestMovesAll[difficulty],
    bestTime: keptTime !== null ? keptTime : bestTimes[difficulty],
    bestMovesAll,
    bestTimes,
    difficulties,
    hint: status === "ready" || status === "playing" ? normalizeHint(source.hint) : null,
    undoAvailable: status === "playing" && source.undo_available === true,
    lastEvent,
    lastMove,
    progress: pegs[2].length,
    settled: settledCount(pegs, discs),
    newBest: status === "won" && source.new_best === true,
    newBestMoves: status === "won" && source.new_best_moves === true,
    newBestTime: status === "won" && source.new_best_time === true,
    phase,
  };
}

function statusText(model, phase, localNote, selected) {
  if (localNote) return localNote;
  if (phase === "paused" && !TERMINAL.has(model.status)) {
    return "已暂停：柱子和计时都停在这里，点下方「继续游戏」就能接着来。";
  }
  if (model.status === "won") {
    let record = "下次再快一点就能刷新纪录。";
    if (model.newBestMoves && model.newBestTime) record = "步数和用时都刷新了本档纪录！";
    else if (model.newBestTime) record = "刷新了本档最佳用时！";
    else if (model.newBestMoves) record = "刷新了本档最佳步数！";
    return `全部圆盘都到 C 柱啦！用时 ${formatTime(model.elapsed)}、${model.moves} 步，${record}点「再来一局」继续挑战。`;
  }
  if (model.status === "stopped") {
    return `这一局先收在这里：已到 C 柱 ${model.progress}/${model.discs}，用时 ${formatTime(model.elapsed)}。点「再来一局」重新开始。`;
  }
  if (phase !== "playing") return "这一局已经结束啦，想再玩可以点「再来一局」。";
  if (selected !== null) {
    const stack = model.pegs[selected];
    const disc = stack[stack.length - 1];
    const targets = targetsFor(model.pegs, selected);
    if (!targets.length) {
      return `已选中 ${PEG_NAMES[selected]}的 ${disc} 号盘；另外两根柱子的柱顶都比它小，暂时没处放，按 Esc 取消或换一根柱子。`;
    }
    return `已选中 ${PEG_NAMES[selected]}的 ${disc} 号盘，点高亮的 ${targets.map(peg => PEG_NAMES[peg]).join("或")}放下；按 Esc 取消。`;
  }
  if (model.hint) return `提示 · ${model.hint.text}`;
  const event = model.lastEvent;
  if (model.status === "ready") {
    if (event.type === "level") {
      return `已换成「${model.difficultyName}」${model.discs} 盘，第一步移动后开始计时并锁定难度。`;
    }
    if (event.type === "reset") {
      return `已把「${model.difficultyName}」${model.discs} 盘重置回初始盘面，点一根柱子开始吧。`;
    }
    return "点一根柱子选住柱顶盘，再点另一根柱子放下；首步前可换难度，计时还没开始。";
  }
  if (event.type === "undo") return "已撤销上一步，步数和盘面都退了回去（用时还在走）。";
  if (event.type === "reset") {
    return `已重置「${model.difficultyName}」${model.discs} 盘，步数、历史和计时都清零。`;
  }
  if ((event.type === "move" || event.type === "win") && event.disc !== undefined) {
    return `把 ${event.disc} 号盘从 ${PEG_NAMES[event.from]}移到 ${PEG_NAMES[event.to]}，已走 ${model.moves} 步。`;
  }
  return "点一根柱子选柱顶盘，再点另一根柱子放下；也可以按 1/2/3 或 A/B/C。";
}

export function render(root, room, api) {
  const uid = ++renderCount;
  const statusId = `hn-status-${uid}`;
  let currentRoom = room;
  let phase = typeof room?.phase === "string" ? room.phase : "playing";
  let model = normalizeModel(room?.view, room);
  let destroyed = false;
  let hasPainted = false;
  let pending = false;
  let selected = null;
  let localNote = "";
  let noteTimer = 0;
  let celebrateTimer = 0;
  let dealTimer = 0;
  let activeAnimation = null;
  let renderedDiscs = 0;
  let displayedPegs = defaultPegs(model.discs);
  let lastPaintedSeq = null;
  let lastPaintedType = "";
  const timers = new Set();
  const listeners = [];
  const levelButtons = new Map();
  const discNodes = new Map();
  const pegNodes = [];
  const timerBase = { elapsed: 0, at: 0, running: false };

  // ------------------------------------------------------------------ DOM
  const stage = el("section", "hn-stage");
  const layout = el("div", "hn-layout");

  const head = el("header", "hn-head");
  const mark = el("span", "hn-mark", "塔");
  mark.setAttribute("aria-hidden", "true");
  const heading = el("div", "hn-heading");
  const eyebrow = el("p", "hn-eyebrow", "TOWER OF HANOI · 三柱木牌");
  const title = el("h2", "hn-title", "把整座塔搬到 C 柱");
  heading.append(eyebrow, title);
  const tags = el("div", "hn-tags");
  const goalTag = el("span", "hn-goal-tag", "终点 C 柱");
  goalTag.setAttribute("aria-hidden", "true");
  const levelBadge = el("span", "hn-badge", "经典 · 4 盘");
  tags.append(goalTag, levelBadge);
  head.append(mark, heading, tags);

  // HUD: moves (with the minimum), clock, bests, progress.
  const hud = el("div", "hn-hud");
  hud.setAttribute("role", "group");
  hud.setAttribute("aria-label", "对局数据");
  function makeStat(kind, label, markText) {
    const box = el("div", `hn-stat hn-stat-${kind}`);
    const labelRow = el("span", "hn-stat-label");
    const glyph = el("span", "hn-stat-mark", markText);
    glyph.setAttribute("aria-hidden", "true");
    labelRow.append(glyph, document.createTextNode(label));
    const value = el("strong", "hn-stat-value", "0");
    box.append(labelRow, value);
    return { box, value };
  }
  const movesStat = makeStat("moves", "步数", "⇄");
  movesStat.value.textContent = "0";
  const movesSub = el("span", "hn-stat-sub", "最少 15 步");
  movesStat.box.append(movesSub);

  const timeStat = makeStat("time", "用时", "◷");
  timeStat.value.textContent = "00:00";
  const timeSub = el("span", "hn-stat-sub", "暂停即冻结");
  timeStat.box.append(timeSub);

  const bestStat = makeStat("best", "最佳", "✦");
  bestStat.value.textContent = "—";
  const bestSub = el("span", "hn-stat-sub", "步数 —");
  const newBestBadge = el("em", "hn-new-best", "✦");
  newBestBadge.setAttribute("aria-hidden", "true");
  newBestBadge.hidden = true;
  bestStat.box.append(bestSub, newBestBadge);

  const progressStat = el("div", "hn-stat hn-stat-progress");
  const progressLabel = el("span", "hn-stat-label");
  const progressGlyph = el("span", "hn-stat-mark", "◎");
  progressGlyph.setAttribute("aria-hidden", "true");
  progressLabel.append(progressGlyph, document.createTextNode("进度"));
  const progressValue = el("strong", "hn-stat-value");
  const progressNow = el("span", "", "0");
  const progressTotal = el("span", "hn-stat-total", "/4");
  progressValue.append(progressNow, progressTotal);
  const progressTrack = el("div", "hn-progress-track");
  progressTrack.setAttribute("role", "progressbar");
  progressTrack.setAttribute("aria-label", "圆盘到达 C 柱的进度");
  progressTrack.setAttribute("aria-valuemin", "0");
  const progressFill = el("span", "hn-progress-fill");
  progressFill.setAttribute("aria-hidden", "true");
  progressTrack.append(progressFill);
  const progressSub = el("span", "hn-stat-sub", "就位 0");
  progressStat.append(progressLabel, progressValue, progressTrack, progressSub);
  hud.append(movesStat.box, timeStat.box, bestStat.box, progressStat);

  // Difficulty radios: editable only before the first legal move.
  const levels = el("div", "hn-levels");
  const levelsHead = el("div", "hn-levels-head");
  const levelsTitle = el("span", "hn-levels-title", "难度与最佳");
  const levelsNote = el("span", "hn-levels-note", "首步前可切换");
  levelsHead.append(levelsTitle, levelsNote);
  const levelsList = el("div", "hn-levels-list");
  levelsList.setAttribute("role", "radiogroup");
  levelsList.setAttribute("aria-label", "难度选择：首步前可切换，首步后锁定");
  for (const spec of FALLBACK_DIFFICULTIES) {
    const button = el("button", "hn-level");
    button.type = "button";
    button.setAttribute("role", "radio");
    button.setAttribute("aria-checked", "false");
    button.dataset.level = spec.id;
    button.tabIndex = -1;
    const top = el("span", "hn-level-top");
    const name = el("span", "hn-level-name", spec.name);
    const discsLabel = el("span", "hn-level-discs", `${spec.discs} 盘`);
    top.append(name, discsLabel);
    const best = el("span", "hn-level-best", "尚无最佳");
    button.append(top, best);
    levelsList.append(button);
    levelButtons.set(spec.id, { button, name, discs: discsLabel, best });
  }
  levels.append(levelsHead, levelsList);

  // Main column: carved walnut board + live status line.
  const main = el("div", "hn-main");
  const boardArea = el("div", "hn-board-area");
  const board = el("div", "hn-board");
  board.tabIndex = 0;
  board.setAttribute("role", "group");
  board.setAttribute("aria-label", "汉诺塔棋盘：三根柱子 A、B、C");
  board.setAttribute("aria-describedby", statusId);
  for (let peg = 0; peg < PEG_COUNT; peg++) {
    const button = el("button", "hn-peg");
    button.type = "button";
    button.dataset.peg = String(peg);
    if (peg === 2) button.dataset.goal = "true";
    button.setAttribute("aria-label", `${PEG_NAMES[peg]}，空柱。`);
    const pole = el("span", "hn-pole");
    pole.setAttribute("aria-hidden", "true");
    const stack = el("span", "hn-stack");
    stack.setAttribute("aria-hidden", "true");
    const label = el("span", "hn-peg-label", PEG_LETTERS[peg]);
    label.setAttribute("aria-hidden", "true");
    button.append(pole, stack, label);
    board.append(button);
    pegNodes.push({ button, stack });
  }
  const base = el("span", "hn-base");
  base.setAttribute("aria-hidden", "true");
  const pausedTag = el("span", "hn-paused-tag", "已暂停");
  pausedTag.hidden = true;
  pausedTag.setAttribute("aria-hidden", "true");
  const finish = el("div", "hn-finish");
  finish.hidden = true;
  finish.setAttribute("aria-hidden", "true");
  const finishMark = el("span", "hn-finish-mark", "✦");
  const finishCopy = el("span", "hn-finish-copy");
  const finishTitle = el("strong", "hn-finish-title", "通关");
  const finishMeta = el("span", "hn-finish-meta", "");
  finishCopy.append(finishTitle, finishMeta);
  const finishRecord = el("span", "hn-finish-record", "新纪录");
  finishRecord.hidden = true;
  finish.append(finishMark, finishCopy, finishRecord);
  board.append(base, pausedTag, finish);
  boardArea.append(board);

  const status = el("p", "hn-status");
  status.id = statusId;
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  main.append(boardArea, status);

  // Controls: undo + reset, plus a keyboard cheat sheet on wide layouts.
  const controls = el("div", "hn-controls");
  const undoButton = el("button", "hn-action hn-undo");
  undoButton.type = "button";
  undoButton.setAttribute("aria-label", "撤销上一步（快捷键 U）");
  undoButton.setAttribute("aria-keyshortcuts", "U");
  const undoIcon = el("span", "hn-action-icon", "↶");
  undoIcon.setAttribute("aria-hidden", "true");
  undoButton.append(undoIcon, el("span", "hn-action-text", "撤销"));
  const resetButton = el("button", "hn-action hn-reset");
  resetButton.type = "button";
  resetButton.setAttribute("aria-label", "重置本关，回到初始盘面并保留最佳成绩");
  const resetIcon = el("span", "hn-action-icon", "⟳");
  resetIcon.setAttribute("aria-hidden", "true");
  resetButton.append(resetIcon, el("span", "hn-action-text", "重置本关"));
  const keysTip = el("p", "hn-keys");
  const keysMain = el("span", "hn-keys-line");
  const digitKey = el("kbd", "hn-kbd", "1/2/3");
  digitKey.setAttribute("aria-hidden", "true");
  const letterKey = el("kbd", "hn-kbd", "A/B/C");
  letterKey.setAttribute("aria-hidden", "true");
  keysMain.append(digitKey, document.createTextNode(" 或 "), letterKey,
    document.createTextNode(" 选柱落盘 · "));
  const escKey = el("kbd", "hn-kbd", "Esc");
  escKey.setAttribute("aria-hidden", "true");
  const undoKey = el("kbd", "hn-kbd", "U");
  undoKey.setAttribute("aria-hidden", "true");
  keysMain.append(escKey, document.createTextNode(" 取消 · "), undoKey, document.createTextNode(" 撤销"));
  const keysSub = el("span", "hn-keys-sub", "也可以 Tab 聚焦某根柱子后按 Enter / 空格");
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
    timerBase.running = phase === "playing" && model.status === "playing"
      && model.startedAt !== null && model.elapsed !== null;
  }

  function currentElapsed() {
    if (!timerBase.running) return timerBase.elapsed;
    return Math.max(0, Math.floor(timerBase.elapsed + Math.max(0, (nowMs() - timerBase.at) / 1000)));
  }

  function paintTime() {
    if (destroyed) return;
    setText(timeStat.value, formatTime(currentElapsed()));
  }

  const ticker = setInterval(paintTime, TICK_MS);

  // --------------------------------------------------------------- board DOM
  function createDisc(disc, discs) {
    const node = el("span", "hn-disc");
    node.dataset.disc = String(disc);
    node.dataset.tone = String((disc - 1) % 5);
    const fraction = discs > 1 ? (disc - 1) / (discs - 1) : 1;
    node.style.width = `${Math.round(38 + 62 * fraction)}%`;
    const numeral = el("span", "hn-disc-num", String(disc));
    numeral.setAttribute("aria-hidden", "true");
    node.append(numeral);
    return node;
  }

  function buildBoard(nextModel) {
    const discs = nextModel.discs;
    for (const { stack } of pegNodes) stack.replaceChildren();
    discNodes.clear();
    for (let disc = 1; disc <= discs; disc++) {
      const node = createDisc(disc, discs);
      node.style.setProperty("--hn-order", String(disc - 1));
      discNodes.set(disc, node);
    }
    for (let peg = 0; peg < PEG_COUNT; peg++) {
      for (const disc of nextModel.pegs[peg]) {
        const node = discNodes.get(disc);
        if (node) pegNodes[peg].stack.append(node);
      }
    }
    renderedDiscs = discs;
    displayedPegs = nextModel.pegs.map(peg => peg.slice());
  }

  function finishAnimation() {
    if (!activeAnimation) return;
    clearTimeout(activeAnimation.timer);
    timers.delete(activeAnimation.timer);
    const node = activeAnimation.node;
    if (node) {
      node.classList.remove("is-flying");
      node.style.transition = "";
      node.style.transform = "";
    }
    activeAnimation = null;
  }

  // FLIP: move the disc node into its new stack, then translate it from its
  // old box to the new one.  The disc is never rebuilt for a normal move.
  function syncBoard(nextModel, animate) {
    if (renderedDiscs !== nextModel.discs) {
      finishAnimation();
      buildBoard(nextModel);
      return;
    }
    if (samePegs(displayedPegs, nextModel.pegs)) {
      displayedPegs = nextModel.pegs.map(peg => peg.slice());
      return;
    }
    finishAnimation();
    const moved = animate ? nextModel.lastMove : null;
    let flying = null;
    if (moved) {
      const node = discNodes.get(moved.disc);
      if (node) flying = { node, before: node.getBoundingClientRect() };
    }
    // Appending in bottom-to-top order keeps each stack exact.  A pure reorder
    // (e.g. reset) moves the existing nodes without changing the disc count.
    for (let peg = 0; peg < PEG_COUNT; peg++) {
      const stack = pegNodes[peg].stack;
      for (const disc of nextModel.pegs[peg]) {
        const node = discNodes.get(disc);
        if (node) stack.append(node);
      }
    }
    displayedPegs = nextModel.pegs.map(peg => peg.slice());
    if (!flying) return;
    const after = flying.node.getBoundingClientRect();
    const dx = flying.before.left - after.left;
    const dy = flying.before.top - after.top;
    if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5) return;
    const node = flying.node;
    node.classList.add("is-flying");
    node.style.transition = "none";
    node.style.transform = `translate(${dx}px, ${dy}px)`;
    void node.offsetWidth;
    node.style.transition = `transform ${FLIP_MS}ms cubic-bezier(0.2, 0.74, 0.24, 1)`;
    node.style.transform = "";
    const timer = later(() => {
      node.classList.remove("is-flying");
      node.style.transition = "";
      node.style.transform = "";
      if (activeAnimation && activeAnimation.node === node) activeAnimation = null;
    }, FLIP_MS + 60);
    activeAnimation = { node, timer };
  }

  // --------------------------------------------------------------- painting
  function paintHeader() {
    setText(levelBadge, `${model.difficultyName} · ${model.discs} 盘`);
    setText(title, `把整座塔搬到 C 柱`);
  }

  function paintHud() {
    setText(movesStat.value, String(model.moves));
    setText(movesSub, `最少 ${model.minMoves} 步`);
    setText(bestStat.value, model.bestTime !== null ? formatTime(model.bestTime) : "—");
    setText(bestSub, model.bestMoves !== null ? `步数 ${model.bestMoves}` : "步数 —");
    bestStat.box.classList.toggle("is-new-best", model.newBest);
    newBestBadge.hidden = !model.newBest;
    setText(progressNow, String(model.progress));
    setText(progressTotal, `/${model.discs}`);
    setText(progressSub, `就位 ${model.settled}`);
    progressStat.dataset.complete = String(model.status === "won");
    const percent = model.discs > 0 ? Math.round((model.progress / model.discs) * 100) : 0;
    const width = `${percent}%`;
    if (progressFill.style.width !== width) progressFill.style.width = width;
    progressTrack.setAttribute("aria-valuemax", String(model.discs));
    progressTrack.setAttribute("aria-valuenow", String(model.progress));
    progressTrack.setAttribute("aria-valuetext", `C 柱有 ${model.progress}/${model.discs} 个圆盘，底部就位 ${model.settled} 个`);
  }

  function paintLevels() {
    const editable = phase === "playing" && model.status === "ready";
    for (const spec of FALLBACK_DIFFICULTIES) {
      const record = levelButtons.get(spec.id);
      if (!record) continue;
      const entry = model.difficulties.find(item => item.id === spec.id) || {
        id: spec.id, name: spec.name, discs: spec.discs, bestMoves: null, bestTime: null,
      };
      const isSelected = model.difficulty === spec.id;
      record.button.setAttribute("aria-checked", String(isSelected));
      record.button.tabIndex = isSelected ? 0 : -1;
      record.button.classList.toggle("is-selected", isSelected);
      record.button.classList.toggle("is-locked", !editable);
      setButtonDisabled(record.button, !editable);
      setText(record.name, entry.name || spec.name);
      setText(record.discs, `${entry.discs || spec.discs} 盘`);
      setText(record.best, bestLine(entry));
      record.button.setAttribute("aria-label", `${entry.name || spec.name}难度，${entry.discs || spec.discs} 盘，${bestAria(entry)}${editable ? "" : "，已锁定"}`);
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
    setButtonDisabled(undoButton, !(playable && model.undoAvailable && !pending));
    setButtonDisabled(resetButton, !(playable && !pending));
    board.dataset.interactive = String(playable && !pending);
  }

  function paintFlags() {
    stage.dataset.phase = phase;
    stage.dataset.status = model.status;
    stage.dataset.difficulty = model.difficulty;
    const paused = phase === "paused" && !TERMINAL.has(model.status);
    board.classList.toggle("is-won", model.status === "won");
    board.classList.toggle("is-stopped", model.status === "stopped");
    board.classList.toggle("is-paused", paused);
    pausedTag.hidden = !paused;
    pausedTag.textContent = "已暂停 · 计时冻结";
  }

  function paintPegs() {
    const playable = isPlayable();
    const targets = selected !== null && playable ? new Set(targetsFor(model.pegs, selected)) : new Set();
    const hint = model.hint && !TERMINAL.has(model.status) ? model.hint : null;
    const lastDisc = model.lastMove ? model.lastMove.disc : null;
    for (let peg = 0; peg < PEG_COUNT; peg++) {
      const node = pegNodes[peg].button;
      const stack = model.pegs[peg];
      const top = stack.length ? stack[stack.length - 1] : null;
      const isSelected = selected === peg;
      const isTarget = targets.has(peg);
      const hintFrom = Boolean(hint && hint.from === peg);
      const hintTo = Boolean(hint && hint.to === peg);
      node.classList.toggle("is-selected", isSelected);
      node.classList.toggle("is-target", isTarget);
      node.classList.toggle("is-hint-from", hintFrom);
      node.classList.toggle("is-hint-to", hintTo);
      node.dataset.selected = String(isSelected);
      node.dataset.target = String(isTarget);
      node.dataset.hintFrom = String(hintFrom);
      node.dataset.hintTo = String(hintTo);
      setButtonDisabled(node, !playable || pending);
      let label = top === null
        ? `${PEG_NAMES[peg]}，空柱`
        : `${PEG_NAMES[peg]}，有 ${stack.length} 个圆盘，柱顶是 ${top} 号盘`;
      if (isSelected) label += "，已选中";
      else if (selected !== null && isTarget) label += "，可以放下";
      else if (selected !== null) label += "，不能放下";
      if (hintFrom) label += `，提示从这里拿 ${hint.disc} 号盘`;
      if (hintTo) label += `，提示把 ${hint.disc} 号盘放这里`;
      if (!playable) label += phase === "paused" ? "，本局已暂停" : "，本局已结束";
      node.setAttribute("aria-label", `${label}。`);
      for (const disc of stack) {
        const discNode = discNodes.get(disc);
        if (!discNode) continue;
        discNode.classList.toggle("is-hint", Boolean(hint && hint.from === peg && hint.disc === disc));
        discNode.classList.toggle("is-last", lastDisc === disc);
      }
    }
    board.setAttribute("aria-label",
      selected !== null
        ? `汉诺塔棋盘：已选中 ${PEG_NAMES[selected]} 的 ${model.pegs[selected][model.pegs[selected].length - 1]} 号盘，点高亮的柱子放下，按 Esc 取消。`
        : "汉诺塔棋盘：三根柱子 A、B、C。点一根柱子选住柱顶盘，再点另一根柱子放下；也可以按 1/2/3 或 A/B/C。");
  }

  function paintFinish() {
    const won = model.status === "won";
    finish.hidden = !won;
    if (!won) {
      finishRecord.hidden = true;
      return;
    }
    setText(finishMeta, `${model.moves} 步 · ${formatTime(model.elapsed)}`);
    const bits = [];
    if (model.newBestMoves) bits.push("最佳步数");
    if (model.newBestTime) bits.push("最佳用时");
    finishRecord.hidden = !model.newBest;
    if (model.newBest) {
      setText(finishRecord, bits.length >= 2 ? `刷新${bits[0]}与${bits[1]}` : `刷新${bits[0] || "纪录"}`);
    }
  }

  function paintStatus() {
    const text = statusText(model, phase, localNote, selected);
    setText(status, text);
    let tone = "normal";
    if (localNote) tone = "note";
    else if (phase === "paused" && !TERMINAL.has(model.status)) tone = "paused";
    else if (model.status === "won") tone = "won";
    else if (model.status === "stopped") tone = "stopped";
    else if (selected !== null) tone = "selected";
    else if (model.hint) tone = "hint";
    if (status.dataset.tone !== tone) status.dataset.tone = tone;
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
    paintPegs();
    paintFinish();
    paintStatus();
    paintTime();
    if (eventChanged && (model.lastEvent.type === "reset" || model.lastEvent.type === "level")) {
      pulseDeal();
    }
    if (hasPainted && model.status === "won" && previousStatus !== "won") celebrate();
  }

  function repaintLocal() {
    paintPegs();
    paintControls();
    paintStatus();
  }

  function clearNote() {
    if (!localNote && !noteTimer) return;
    localNote = "";
    if (noteTimer) {
      clearTimeout(noteTimer);
      timers.delete(noteTimer);
      noteTimer = 0;
    }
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
      if (!destroyed) paintStatus();
    }, NOTE_MS);
    paintStatus();
  }

  // --------------------------------------------------------------- submits
  // The shared page disables every button in the game view while a move is in
  // flight, which can drop focus to <body>.  We remember where focus belonged
  // and hand it back once the move settles.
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
    clearNote();
    paintStatus();
    paintControls();
    let outcome;
    try {
      outcome = api.move(value);
    } catch {
      pending = false;
      showNote("这一步没有提交成功，请再试一次。");
      paintControls();
      settleFocus(focusReturn);
      return false;
    }
    Promise.resolve(outcome).then(ok => {
      if (destroyed) return;
      pending = false;
      if (ok === false) showNote("这一步没有提交成功，请再试一次。");
      else repaintLocal();
      paintControls();
      settleFocus(focusReturn);
    }).catch(() => {
      if (destroyed) return;
      pending = false;
      showNote("这一步没有提交成功，请再试一次。");
      paintControls();
      settleFocus(focusReturn);
    });
    return true;
  }

  function activatePeg(peg) {
    if (destroyed || pending) return;
    if (!isInt(peg) || peg < 0 || peg >= PEG_COUNT) return;
    if (!isPlayable()) {
      if (phase === "paused") showNote("已暂停：点下方「继续游戏」回来再移动圆盘。");
      else if (TERMINAL.has(model.status)) showNote("这一局已经结束啦，点「再来一局」重新开始。");
      return;
    }
    clearNote();
    if (selected === null) {
      if (!model.pegs[peg].length) {
        showNote(`${PEG_NAMES[peg]}是空的，先选一根有圆盘的柱子。`);
        return;
      }
      selected = peg;
      const disc = model.pegs[peg][model.pegs[peg].length - 1];
      if (!targetsFor(model.pegs, peg).length) {
        showNote(`已选中 ${PEG_NAMES[peg]}的 ${disc} 号盘；另外两根柱子的柱顶都比它小，暂时没处放，按 Esc 取消或换一根柱子。`);
      }
      repaintLocal();
      return;
    }
    if (selected === peg) {
      selected = null;
      repaintLocal();
      return;
    }
    const source = selected;
    const disc = model.pegs[source][model.pegs[source].length - 1];
    const targetStack = model.pegs[peg];
    const top = targetStack.length ? targetStack[targetStack.length - 1] : 0;
    if (top && top < disc) {
      showNote(`放不下：${disc} 号盘比 ${PEG_NAMES[peg]}顶上的 ${top} 号盘大，大盘不能压在小盘上。请另选一根柱子，或按 Esc 取消。`);
      return;
    }
    selected = null;
    dispatch({ action: "move", from: source, to: peg }, null);
  }

  function submitUndo(focusTarget) {
    if (destroyed || pending || !isPlayable()) return false;
    if (!model.undoAvailable) {
      showNote(model.status === "ready" ? "还没走过第一步，现在没有可以撤销的操作。" : "现在没有可以撤销的步骤了。");
      return false;
    }
    selected = null;
    clearNote();
    return dispatch({ action: "undo" }, focusTarget || undoButton);
  }

  function submitReset(focusTarget) {
    if (destroyed || pending || !isPlayable()) return false;
    selected = null;
    clearNote();
    return dispatch({ action: "reset" }, focusTarget || resetButton);
  }

  function selectLevel(id, keyboard) {
    if (destroyed || pending || !isPlayable() || model.status !== "ready") return false;
    if (!DISCS_BY_ID[id] || id === model.difficulty) return false;
    selected = null;
    clearNote();
    const target = keyboard ? document.activeElement : levelButtons.get(id)?.button;
    return dispatch({ action: "level", value: id }, target || board);
  }

  // --------------------------------------------------------------- events
  function onBoardClick(event) {
    if (destroyed || event.defaultPrevented) return;
    const node = event.target && typeof event.target.closest === "function"
      ? event.target.closest(".hn-peg") : null;
    if (!node || !board.contains(node)) return;
    const peg = Number(node.dataset.peg);
    if (!isInt(peg)) return;
    activatePeg(peg);
  }

  function onUndoClick() {
    if (destroyed || pending) return;
    if (!isPlayable()) {
      if (TERMINAL.has(model.status)) showNote("这一局已经结束啦，点「再来一局」重新开始。");
      return;
    }
    if (!model.undoAvailable) {
      showNote(model.status === "ready" ? "还没走过第一步，现在没有可以撤销的操作。" : "现在没有可以撤销的步骤了。");
      return;
    }
    submitUndo(undoButton);
  }

  function onResetClick() {
    if (destroyed || pending || !isPlayable()) return;
    submitReset(resetButton);
  }

  function onLevelClick(id, event) {
    if (destroyed) return;
    const keyboard = event.detail === 0;
    if (pending || !isPlayable() || model.status !== "ready") return;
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
    if (raw === "Escape") {
      if (selected !== null) {
        event.preventDefault();
        selected = null;
        clearNote();
        repaintLocal();
      } else if (localNote) {
        clearNote();
        paintStatus();
      }
      return;
    }
    const key = raw.length === 1 ? raw.toLowerCase() : raw;
    if (key === "u" || key === "z") {
      event.preventDefault();
      const active = document.activeElement;
      submitUndo(active && active !== document.body ? active : board);
      return;
    }
    if (!(key in KEY_TO_PEG)) return;
    event.preventDefault();
    activatePeg(KEY_TO_PEG[key]);
  }

  function listen(target, type, handler) {
    target.addEventListener(type, handler);
    listeners.push([target, type, handler]);
  }

  listen(board, "click", onBoardClick);
  listen(undoButton, "click", onUndoClick);
  listen(resetButton, "click", onResetClick);
  for (const id of DIFFICULTY_IDS) {
    const record = levelButtons.get(id);
    listen(record.button, "click", event => onLevelClick(id, event));
    listen(record.button, "keydown", event => onLevelKeyDown(event, id));
  }
  listen(document, "keydown", onKeydown);

  // --------------------------------------------------------------- update
  function update(nextRoom) {
    if (destroyed) return;
    finishAnimation();
    const previousStatus = model ? model.status : "";
    if (nextRoom) currentRoom = nextRoom;
    phase = typeof currentRoom?.phase === "string" ? currentRoom.phase : "playing";
    const nextModel = normalizeModel(currentRoom?.view, currentRoom);
    const eventChanged = nextModel.lastEvent.seq !== lastPaintedSeq
      || nextModel.lastEvent.type !== lastPaintedType;
    model = nextModel;
    if (eventChanged) {
      clearNote();
      if (model.lastEvent.type !== "hint") selected = null;
    }
    if (!isPlayable()) selected = null;
    if (selected !== null && !(model.pegs[selected] && model.pegs[selected].length)) selected = null;
    syncTimer();
    const animate = eventChanged && Boolean(model.lastMove) && MOVE_EVENTS.has(model.lastEvent.type)
      && !prefersReducedMotion();
    syncBoard(model, animate);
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
    discNodes.clear();
    selected = null;
  }

  // Initial paint (also registers the timer baseline).
  update(room);
  return { update, destroy };
}

function nowMs() {
  return Date.now();
}

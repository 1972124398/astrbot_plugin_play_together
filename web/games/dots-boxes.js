// 点格棋 (Dots and Boxes) board renderer.  Rules, scoring, difficulty locking
// and the local opponent all live on the server; this module only paints the
// public projection and submits `{row, col, dir}` / `{action:"level", value}`
// through `api.move`.  The board is rebuilt only when the grid size changes
// (classic 3×3 boxes / expert 4×4 boxes); everything else is patched in place
// so keyboard focus survives the 1.8s state poll.
import { el } from "../ui.js";

const HUMAN = 1;
const AI = 2;
const SIDES = new Set(["human", "ai"]);
const STATUSES = new Set(["ready", "playing", "user_won", "bot_won", "draw", "stopped"]);
const TERMINAL = new Set(["user_won", "bot_won", "draw", "stopped"]);
const ORDER = ["human", "ai"];
const FALLBACK_LEVELS = [
  { key: "classic", name: "经典 3×3", blurb: "3×3 方框 · 4×4 点阵", size: 3 },
  { key: "expert", name: "挑战 4×4", blurb: "4×4 方框 · 5×5 点阵", size: 4 },
];
const SOLO_INTRO = "双方轮流在相邻两点之间画线；围成一个方框得 1 分并继续走，没围成换手。方框多者胜，同分和棋。";

const isInt = value => typeof value === "number" && Number.isInteger(value);

function prefersReducedMotion() {
  try {
    return typeof globalThis.matchMedia === "function"
      && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

function setText(node, text) {
  const value = String(text);
  if (node.textContent !== value) node.textContent = value;
}

function setAttr(node, name, value) {
  const text = String(value);
  if (node.getAttribute(name) !== text) node.setAttribute(name, text);
}

function normGrid(raw, rows, cols) {
  const grid = Array.from({ length: rows }, () => Array(cols).fill(0));
  if (!Array.isArray(raw)) return grid;
  for (let r = 0; r < Math.min(rows, raw.length); r++) {
    const line = raw[r];
    if (!Array.isArray(line)) continue;
    for (let c = 0; c < Math.min(cols, line.length); c++) {
      const value = line[c];
      if (value === 1 || value === 2) grid[r][c] = value;
    }
  }
  return grid;
}

function normalizeLevels(raw) {
  const levels = [];
  if (Array.isArray(raw)) {
    for (const item of raw.slice(0, 4)) {
      if (!item || typeof item !== "object") continue;
      const key = item.key;
      if ((key !== "classic" && key !== "expert") || levels.some(level => level.key === key)) continue;
      const size = item.size === 4 || key === "expert" ? 4 : 3;
      levels.push({
        key,
        size,
        name: typeof item.name === "string" && item.name.trim()
          ? item.name.trim() : (key === "expert" ? "挑战 4×4" : "经典 3×3"),
        blurb: typeof item.blurb === "string" && item.blurb.trim()
          ? item.blurb.trim()
          : `${size}×${size} 方框 · ${size + 1}×${size + 1} 点阵`,
      });
    }
  }
  for (const fallback of FALLBACK_LEVELS) {
    if (!levels.some(level => level.key === fallback.key)) levels.push({ ...fallback });
  }
  levels.sort((a, b) => ORDER.indexOf(a.key === "expert" ? "ai" : "human")
    - ORDER.indexOf(b.key === "expert" ? "ai" : "human"));
  return levels;
}

function normalizeMove(raw, size) {
  if (!raw || typeof raw !== "object") return null;
  const row = raw.row;
  const col = raw.col;
  const dir = raw.dir;
  if (!isInt(row) || !isInt(col) || (dir !== "h" && dir !== "v")) return null;
  if (dir === "h" && !(row >= 0 && row <= size && col >= 0 && col < size)) return null;
  if (dir === "v" && !(row >= 0 && row < size && col >= 0 && col <= size)) return null;
  const player = raw.player === AI ? AI : HUMAN;
  const boxes = [];
  if (Array.isArray(raw.boxes)) {
    for (const box of raw.boxes) {
      if (Array.isArray(box) && isInt(box[0]) && isInt(box[1])
          && box[0] >= 0 && box[0] < size && box[1] >= 0 && box[1] < size) {
        boxes.push([box[0], box[1]]);
      }
    }
  }
  return {
    row, col, dir, player,
    seat: player === AI ? 1 : 0,
    boxes,
    scored: isInt(raw.scored) ? Math.max(0, raw.scored) : boxes.length,
  };
}

function normalizeView(raw) {
  const source = raw && typeof raw === "object" ? raw : {};
  const levels = normalizeLevels(source.difficulties);
  let difficulty = source.difficulty === "expert" ? "expert" : "classic";
  let size = source.size === 4 || source.size === 3 ? source.size : 0;
  if (!size) {
    const level = levels.find(item => item.key === difficulty);
    size = level ? level.size : 3;
  }
  if (source.size === 4 && source.difficulty !== "classic") difficulty = "expert";
  if (source.size === 3 && source.difficulty !== "expert") difficulty = "classic";
  const h = normGrid(source.h != null ? source.h : source.h_edges, size + 1, size);
  const v = normGrid(source.v != null ? source.v : source.v_edges, size, size + 1);
  const owners = normGrid(source.owners, size, size);
  let human = 0;
  let ai = 0;
  for (const line of owners) for (const value of line) {
    if (value === HUMAN) human++;
    else if (value === AI) ai++;
  }
  if (source.scores && typeof source.scores === "object") {
    if (isInt(source.scores.human) && source.scores.human >= 0) human = source.scores.human;
    if (isInt(source.scores.ai) && source.scores.ai >= 0) ai = source.scores.ai;
  }
  let status = STATUSES.has(source.status) ? source.status : (source.finished === true ? "stopped" : "playing");
  const finished = TERMINAL.has(status) || source.finished === true;
  const next = source.next === "ai" ? "ai" : "human";
  const moves = [];
  if (Array.isArray(source.moves)) {
    for (const item of source.moves.slice(-60)) {
      const move = normalizeMove(item, size);
      if (move) moves.push(move);
    }
  }
  let lastMove = normalizeMove(source.last_move, size);
  if (!lastMove && moves.length) lastMove = moves[moves.length - 1];
  let moveCount = isInt(source.move_count) && source.move_count >= 0 ? source.move_count : moves.length;
  const level = levels.find(item => item.key === difficulty);
  const difficultyName = typeof source.difficulty_name === "string" && source.difficulty_name.trim()
    ? source.difficulty_name.trim()
    : (level ? level.name : (difficulty === "expert" ? "挑战 4×4" : "经典 3×3"));
  return {
    size, difficulty, difficultyName, levels,
    h, v, owners,
    scores: { human, ai },
    boxTotal: size * size,
    claimed: human + ai,
    status, finished, next,
    moveCount, moves, lastMove,
    pvp: source.pvp === true,
    seatNames: Array.isArray(source.seat_names)
      ? [0, 1].map(seat => typeof source.seat_names[seat] === "string" && source.seat_names[seat].trim()
        ? source.seat_names[seat].trim() : `玩家 ${seat + 1}`)
      : ["玩家 1", "玩家 2"],
  };
}

// PvP rooms carry seat metadata; party rooms deliberately stay on the solo
// branch (room.pvp === false / room.party === true) so every seated member can
// operate the shared human side.
function roomIsPvp(room) {
  if (!room || typeof room !== "object") return false;
  if (room.party === true || room.mode === "party") return false;
  return room.pvp === true || room.mode === "pvp" || Boolean(room.view && room.view.pvp === true);
}

function readSeatNames(room, view) {
  const names = ["", ""];
  if (room && Array.isArray(room.seats)) {
    for (const entry of room.seats) {
      if (!entry || typeof entry !== "object") continue;
      const seat = entry.seat;
      if ((seat === 0 || seat === 1) && typeof entry.name === "string" && entry.name.trim()) {
        names[seat] = entry.name.trim();
      }
    }
  }
  const fromView = view && Array.isArray(view.seatNames) ? view.seatNames : [];
  for (let seat = 0; seat < 2; seat++) {
    if (!names[seat] && typeof fromView[seat] === "string" && fromView[seat].trim()) {
      names[seat] = fromView[seat].trim();
    }
  }
  return [names[0] || "玩家 1", names[1] || "玩家 2"];
}

function readMySeat(room) {
  if (!room) return null;
  if (room.my_seat === 0 || room.my_seat === 1) return room.my_seat;
  if (room.spectator === true) return null;
  if (Array.isArray(room.seats) && room.player_id) {
    const mine = room.seats.find(entry => entry && (entry.player_id || entry.id) === room.player_id);
    if (mine && (mine.seat === 0 || mine.seat === 1)) return mine.seat;
  }
  return null;
}

export function render(root, room, api) {
  let currentRoom = room || null;
  let phase = currentRoom && typeof currentRoom.phase === "string" ? currentRoom.phase : "playing";
  let view = normalizeView(currentRoom && currentRoom.view);
  let pvp = false;
  let spectator = false;
  let mySeat = null;
  let names = ["你", "伙伴"];
  let pending = false;
  let destroyed = false;
  let boardSize = 0;
  let previewKey = "";
  let lastRoomId = "";
  let lastRevision = null;
  let initialized = false;
  let previous = null;
  let edgeNodes = new Map();
  let boxNodes = new Map();

  function listen(target, type, handler, options) {
    target.addEventListener(type, handler, options);
    return () => target.removeEventListener(type, handler, options);
  }
  const cleanups = [];
  function on(target, type, handler, options) {
    cleanups.push(listen(target, type, handler, options));
  }

  // -------------------------------------------------------------------- DOM
  const stage = el("section", "db-stage");
  stage.setAttribute("aria-label", "点格棋对局");
  const layout = el("div", "db-layout");

  const side = el("aside", "db-side");
  side.setAttribute("aria-label", "点格棋对局信息");

  const head = el("header", "db-head");
  const eyebrow = el("p", "db-eyebrow", "点格棋 · Dots and Boxes");
  const title = el("h2", "db-title", "画线围格，步步生金");
  const intro = el("p", "db-intro", SOLO_INTRO);
  head.append(eyebrow, title, intro);

  function makePlayer(seat) {
    const item = el("div", "db-player");
    item.dataset.seat = String(seat);
    item.setAttribute("role", "group");
    const swatch = el("span", "db-swatch");
    swatch.setAttribute("aria-hidden", "true");
    const copy = el("span", "db-player-copy");
    const nameRow = el("span", "db-player-name-row");
    const name = el("strong", "db-player-name", seat === 0 ? "你" : "伙伴");
    const self = el("span", "db-player-self", "你");
    self.hidden = true;
    const order = el("span", "db-player-order", seat === 0 ? "先手" : "后手");
    nameRow.append(name, self);
    const metaRow = el("span", "db-player-meta");
    const tag = el("span", "db-player-tag");
    metaRow.append(order, tag);
    copy.append(nameRow, metaRow);
    const score = el("span", "db-player-score");
    const number = el("strong", "db-player-number", "0");
    const unit = el("span", "db-player-unit", "格");
    score.append(number, unit);
    item.append(swatch, copy, score);
    return { item, name, self, order, tag, number };
  }

  const players = el("div", "db-players");
  players.setAttribute("aria-label", "对局双方");
  const card0 = makePlayer(0);
  const card1 = makePlayer(1);
  players.append(card0.item, card1.item);

  const status = el("p", "db-status", "轮到你画线。");
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  status.setAttribute("aria-atomic", "true");

  const banner = el("p", "db-banner");
  banner.hidden = true;
  banner.setAttribute("aria-hidden", "true");

  // ---- difficulty pills + progress -----------------------------------------
  const tools = el("div", "db-tools");
  const levelGroup = el("div", "db-levels");
  levelGroup.setAttribute("role", "group");
  levelGroup.setAttribute("aria-label", "难度（首条线落下前可切换）");
  const levelButtons = new Map();
  for (const level of view.levels) {
    const button = el("button", "db-level");
    button.type = "button";
    button.dataset.level = level.key;
    button.setAttribute("aria-pressed", "false");
    const nameNode = el("span", "db-level-name", level.name);
    const blurbNode = el("span", "db-level-blurb", level.blurb);
    button.append(nameNode, blurbNode);
    on(button, "click", () => selectLevel(level.key));
    levelButtons.set(level.key, button);
    levelGroup.append(button);
  }
  const progress = el("div", "db-progress");
  const progressTop = el("div", "db-progress-top");
  const progressTitle = el("span", "db-progress-title", "围格进度");
  const progressCount = el("span", "db-progress-count");
  const progressStrong = el("strong", "", "0");
  const progressTotal = el("span", "db-progress-total", ` / ${view.boxTotal}`);
  progressCount.append(progressStrong, progressTotal);
  progressTop.append(progressTitle, progressCount);
  const track = el("div", "db-progress-track");
  track.setAttribute("role", "progressbar");
  track.setAttribute("aria-valuemin", "0");
  track.setAttribute("aria-valuemax", String(view.boxTotal));
  track.setAttribute("aria-valuenow", "0");
  track.setAttribute("aria-label", `已围好 0 / ${view.boxTotal} 个方框`);
  const fill = el("span", "db-progress-fill");
  track.append(fill);
  progress.append(progressTop, track);
  tools.append(levelGroup, progress);

  const meta = el("p", "db-meta");
  const lastNote = el("p", "db-last");
  const tip = el("p", "db-tip", "点击任意一条边画线；也可以按 Tab 依次选边，再按 Enter 或空格确认。");

  side.append(head, players, status, banner, tools, meta, lastNote, tip);

  // ---- board -----------------------------------------------------------------
  const boardWrap = el("div", "db-board-wrap");
  const frame = el("div", "db-board-frame");
  const board = el("div", "db-board");
  board.setAttribute("role", "group");
  board.setAttribute("aria-label", "点格棋棋盘");
  frame.append(board);
  boardWrap.append(frame);
  layout.append(side, boardWrap);
  stage.append(layout);
  root.append(stage);

  // ------------------------------------------------------------------- state
  function refreshMode() {
    pvp = roomIsPvp(currentRoom);
    spectator = pvp && Boolean(currentRoom && currentRoom.spectator === true);
    mySeat = pvp ? readMySeat(currentRoom) : null;
    names = pvp ? readSeatNames(currentRoom, view) : ["你", "伙伴"];
  }

  function finishedNow() {
    return phase === "finished" || phase === "ending" || view.finished || TERMINAL.has(view.status);
  }

  function turnSeatNow() {
    if (pvp && currentRoom) {
      const seat = currentRoom.turn_seat;
      if (seat === 0 || seat === 1) return seat;
    }
    return view.next === "ai" ? 1 : 0;
  }

  // PvP trusts the server's per-view ``room.my_turn``; solo/party keep the
  // original "human side on next == human" rule (any seated party member may
  // operate the shared human side).
  function myTurnNow() {
    if (destroyed || !currentRoom) return false;
    if (phase !== "playing" || finishedNow()) return false;
    if (pvp) {
      if (spectator || mySeat === null) return false;
      if (typeof currentRoom.my_turn === "boolean") return currentRoom.my_turn;
      return turnSeatNow() === mySeat;
    }
    return view.next === "human";
  }

  function playableNow() {
    return !destroyed && !pending && !spectator && myTurnNow();
  }

  function canLevelNow() {
    return playableNow() && view.status === "ready" && view.moveCount === 0;
  }

  function edgeValueAt(row, col, direction) {
    if (direction === "h") return view.h[row] ? view.h[row][col] || 0 : 0;
    return view.v[row] ? view.v[row][col] || 0 : 0;
  }

  function ownerAt(row, col) {
    return view.owners[row] ? view.owners[row][col] || 0 : 0;
  }

  function ownerGlyph(seat) {
    if (!pvp) return seat === 0 ? "你" : "伙";
    const name = names[seat] || "";
    const chars = Array.from(name);
    return chars.length ? chars[0] : (seat === 0 ? "金" : "绿");
  }

  function edgeLineName(row, col, direction) {
    if (direction === "h") {
      return `第 ${row + 1} 行第 ${col + 1} 列的点向右连到第 ${row + 1} 行第 ${col + 2} 列的点`;
    }
    return `第 ${row + 1} 行第 ${col + 1} 列的点向下连到第 ${row + 2} 行第 ${col + 1} 列的点`;
  }

  function edgeShortName(row, col, direction) {
    return `第 ${row + 1} 行第 ${col + 1} 列的点${direction === "h" ? "向右" : "向下"}`;
  }

  function adjacentBoxes(row, col, direction) {
    const size = view.size;
    const boxes = [];
    if (direction === "h") {
      if (row > 0) boxes.push(`${row - 1}:${col}`);
      if (row < size) boxes.push(`${row}:${col}`);
    } else {
      if (col > 0) boxes.push(`${row}:${col - 1}`);
      if (col < size) boxes.push(`${row}:${col}`);
    }
    return boxes;
  }

  // ------------------------------------------------------------ board build
  function rebuildBoard(size) {
    boardSize = size;
    previewKey = "";
    edgeNodes = new Map();
    boxNodes = new Map();
    board.replaceChildren();
    const tracks = [];
    for (let index = 0; index < 2 * size + 1; index++) {
      tracks.push(index % 2 === 0 ? "var(--db-dot, 10px)" : "minmax(0, 1fr)");
    }
    board.style.gridTemplateColumns = tracks.join(" ");
    board.style.gridTemplateRows = tracks.join(" ");
    board.dataset.size = String(size);
    board.setAttribute("aria-label",
      `点格棋棋盘：${size} 行 ${size} 列方框、${size + 1} 行 ${size + 1} 列点；点击相邻两点之间的边画线`);
    const fragment = document.createDocumentFragment();
    for (let gr = 0; gr < 2 * size + 1; gr++) {
      for (let gc = 0; gc < 2 * size + 1; gc++) {
        const dotRow = gr % 2 === 0;
        const dotCol = gc % 2 === 0;
        if (dotRow && dotCol) {
          const dot = el("span", "db-dot");
          dot.setAttribute("aria-hidden", "true");
          fragment.append(dot);
        } else if (dotRow && !dotCol) {
          const row = gr / 2;
          const col = (gc - 1) / 2;
          const button = el("button", "db-edge db-edge-h");
          button.type = "button";
          button.dataset.row = String(row);
          button.dataset.col = String(col);
          button.dataset.dir = "h";
          button.dataset.player = "0";
          const key = `h:${row}:${col}`;
          on(button, "click", () => submitLine(row, col, "h"));
          on(button, "pointerenter", () => setPreview(key, row, col, "h"));
          on(button, "pointerleave", () => clearPreview(key));
          on(button, "focus", () => setPreview(key, row, col, "h"));
          on(button, "blur", () => clearPreview(key));
          edgeNodes.set(key, button);
          fragment.append(button);
        } else if (!dotRow && dotCol) {
          const row = (gr - 1) / 2;
          const col = gc / 2;
          const button = el("button", "db-edge db-edge-v");
          button.type = "button";
          button.dataset.row = String(row);
          button.dataset.col = String(col);
          button.dataset.dir = "v";
          button.dataset.player = "0";
          const key = `v:${row}:${col}`;
          on(button, "click", () => submitLine(row, col, "v"));
          on(button, "pointerenter", () => setPreview(key, row, col, "v"));
          on(button, "pointerleave", () => clearPreview(key));
          on(button, "focus", () => setPreview(key, row, col, "v"));
          on(button, "blur", () => clearPreview(key));
          edgeNodes.set(key, button);
          fragment.append(button);
        } else {
          const row = (gr - 1) / 2;
          const col = (gc - 1) / 2;
          const box = el("div", "db-box");
          box.dataset.row = String(row);
          box.dataset.col = String(col);
          box.dataset.owner = "0";
          box.setAttribute("role", "img");
          const mark = el("span", "db-box-mark");
          mark.setAttribute("aria-hidden", "true");
          box.append(mark);
          boxNodes.set(`${row}:${col}`, { node: box, mark });
          fragment.append(box);
        }
      }
    }
    board.append(fragment);
  }

  // ---------------------------------------------------------------- preview
  function clearPreview(key) {
    if (key === undefined || previewKey === key) {
      if (previewKey) {
        const old = edgeNodes.get(previewKey);
        if (old) old.classList.remove("is-preview");
        for (const boxKey of previewBoxes(previewKey)) {
          const box = boxNodes.get(boxKey);
          if (box) box.node.classList.remove("is-preview");
        }
      }
      previewKey = "";
    }
  }

  function previewBoxes(key) {
    if (!key) return [];
    const [direction, rowText, colText] = key.split(":");
    return adjacentBoxes(Number(rowText), Number(colText), direction);
  }

  function setPreview(key, row, col, direction) {
    if (destroyed || !playableNow()) return;
    if (edgeValueAt(row, col, direction) !== 0) return;
    if (previewKey === key) return;
    clearPreview();
    previewKey = key;
    const button = edgeNodes.get(key);
    if (button) button.classList.add("is-preview");
    for (const boxKey of adjacentBoxes(row, col, direction)) {
      const box = boxNodes.get(boxKey);
      if (box) box.node.classList.add("is-preview");
    }
  }

  // ---------------------------------------------------------------- text bits
  function actorName(seat) {
    return pvp ? names[seat] : (seat === 0 ? "你" : "伙伴");
  }

  function statusLine() {
    if (phase === "paused") return "对局已暂停，点“继续游戏”接着画线。";
    if (phase === "invite") return pvp ? "等待另一位朋友加入，人齐后即可开始。" : "等待游戏开始。";
    const score = view.scores;
    if (finishedNow()) {
      if (pvp) {
        if (view.status === "user_won") return `${names[0]} 以 ${score.human} : ${score.ai} 拿下这局。`;
        if (view.status === "bot_won") return `${names[1]} 以 ${score.ai} : ${score.human} 拿下这局。`;
        if (view.status === "draw") return `双方 ${score.human} : ${score.ai} 打成平手。`;
        if (view.status === "stopped") return "这局先收在这里，想再玩就点“再来一局”。";
        return "这局已经结束。";
      }
      if (view.status === "user_won") return `你以 ${score.human} : ${score.ai} 赢下这局！`;
      if (view.status === "bot_won") return `伙伴以 ${score.ai} : ${score.human} 赢下这局。`;
      if (view.status === "draw") return `双方 ${score.human} : ${score.ai} 打成平手。`;
      if (view.status === "stopped") return "这局先收在这里，想再玩就点“再来一局”。";
      return "这局已经结束。";
    }
    if (pending) return "正在画线……";
    if (pvp) {
      const current = names[turnSeatNow()];
      if (spectator) return `观战中，轮到 ${current} 画线。`;
      if (!myTurnNow()) return `等待 ${current} 画线…`;
      if (view.status === "ready") return "轮到你了：先选难度，或直接画下第一条线。";
      const last = view.lastMove;
      if (last && last.seat === mySeat && last.scored > 0) return "围成方框，继续画线！";
      return "轮到你画线。";
    }
    if (view.status === "ready") return "轮到你画线：可以先换难度，再画下第一条线。";
    if (view.next === "ai") return "伙伴正在想下一步……";
    const last = view.lastMove;
    if (last && last.player === HUMAN && last.scored > 0) return "围成方框，继续画线！";
    return "轮到你画线。";
  }

  function statusTone() {
    if (phase === "paused") return "paused";
    if (phase === "invite") return "waiting";
    if (finishedNow()) return "result";
    if (pending) return "pending";
    if (pvp) {
      if (spectator) return "spectating";
      return myTurnNow() ? "playing" : "waiting";
    }
    if (view.next === "ai") return "thinking";
    return "playing";
  }

  function edgeAria(row, col, direction, value, enabled) {
    let text = edgeLineName(row, col, direction);
    if (value) {
      const owner = pvp ? `${names[value === 1 ? 0 : 1]}的${value === 1 ? "金线" : "墨绿线"}`
        : (value === 1 ? "你的金线" : "伙伴的墨绿线");
      return `${text}，已画下（${owner}）`;
    }
    if (enabled) return `${text}，可以画线；点击或按 Enter`;
    if (spectator) return `${text}，观战中只读`;
    if (phase === "paused") return `${text}，对局已暂停，现在不能画线`;
    if (finishedNow()) return `${text}，本局已结束`;
    if (pending) return `${text}，正在等待落子结果`;
    if (pvp) return `${text}，等待 ${names[turnSeatNow()]} 画线`;
    return `${text}，等待伙伴画线`;
  }

  function boxAria(row, col, owner) {
    const where = `第 ${row + 1} 行第 ${col + 1} 列`;
    if (owner === HUMAN) {
      return pvp ? `${where}方框，${names[0]} 已围下（金框）` : `${where}方框，是你的金框`;
    }
    if (owner === AI) {
      return pvp ? `${where}方框，${names[1]} 已围下（墨绿框）` : `${where}方框，是伙伴的墨绿框`;
    }
    return `${where}方框，还没有归属`;
  }

  function bannerText() {
    if (!finishedNow()) return "";
    const score = view.scores;
    if (view.status === "user_won") {
      return pvp ? `金线胜 · ${names[0]} ${score.human} : ${score.ai} ${names[1]}` : `金线胜 · 你赢了 ${score.human} : ${score.ai}`;
    }
    if (view.status === "bot_won") {
      return pvp ? `墨绿线胜 · ${names[1]} ${score.ai} : ${score.human} ${names[0]}` : `墨绿线胜 · 伙伴赢了 ${score.ai} : ${score.human}`;
    }
    if (view.status === "draw") return `平分秋色 · 和棋 ${score.human} : ${score.ai}`;
    if (view.status === "stopped") return "本局已收起";
    if (phase === "finished") return "本局已结束";
    return "";
  }

  // ---------------------------------------------------------------- paint
  function paint() {
    if (destroyed) return;
    if (view.size !== boardSize) rebuildBoard(view.size);
    const finished = finishedNow();
    const activeTurn = phase === "playing" && !finished;
    const myTurn = myTurnNow();
    const canAct = playableNow();
    const canLevel = canLevelNow();
    const turnSeat = turnSeatNow();
    const last = view.lastMove;
    const winnerSeat = finished ? (view.status === "user_won" ? 0 : view.status === "bot_won" ? 1 : null) : null;
    const drawn = view.status === "draw";
    const scoringKeys = new Set();

    // ---- edges
    for (const [key, button] of edgeNodes) {
      const [direction, rowText, colText] = key.split(":");
      const row = Number(rowText);
      const col = Number(colText);
      const value = edgeValueAt(row, col, direction);
      const enabled = canAct && value === 0;
      const isLast = Boolean(last && last.row === row && last.col === col && last.dir === direction);
      if (isLast && last.scored > 0) scoringKeys.add(key);
      if (button.disabled !== !enabled) button.disabled = !enabled;
      setAttr(button, "data-game-disabled", enabled ? "false" : "true");
      button.dataset.player = value ? String(value) : "0";
      button.classList.toggle("is-drawn", value !== 0);
      button.classList.toggle("is-last", isLast);
      button.classList.toggle("is-scoring", isLast && last.scored > 0);
      setAttr(button, "aria-label", edgeAria(row, col, direction, value, enabled));
    }

    // ---- boxes
    for (const [key, record] of boxNodes) {
      const [rowText, colText] = key.split(":");
      const row = Number(rowText);
      const col = Number(colText);
      const owner = ownerAt(row, col);
      const isLast = Boolean(last && last.boxes.some(box => box[0] === row && box[1] === col));
      record.node.dataset.owner = String(owner);
      record.node.classList.toggle("is-claimed", owner !== 0);
      record.node.classList.toggle("is-last", isLast);
      const glyph = owner ? ownerGlyph(owner === HUMAN ? 0 : 1) : "";
      if (record.mark.textContent !== glyph) record.mark.textContent = glyph;
      setAttr(record.node, "aria-label", boxAria(row, col, owner));
    }

    // ---- players
    for (const seat of [0, 1]) {
      const card = seat === 0 ? card0 : card1;
      const name = names[seat];
      const mine = pvp ? mySeat === seat : seat === 0;
      const activeSeat = activeTurn && turnSeat === seat;
      const winner = winnerSeat === seat;
      let tag = "";
      if (finished) tag = drawn ? "平局" : winner ? "获胜" : "";
      else if (phase === "paused") tag = "";
      else if (activeSeat) tag = mine ? (pending ? "画线中" : "该你了") : (pvp ? "画线中" : "思考中");
      else if (mine) tag = "等待中";
      setText(card.name, name);
      if (card.name.title !== name) card.name.title = name;
      card.self.hidden = !(pvp && mine);
      setText(card.order, seat === 0 ? "先手" : "后手");
      setText(card.tag, tag);
      setText(card.number, String(seat === 0 ? view.scores.human : view.scores.ai));
      card.item.classList.toggle("is-turn", activeSeat);
      card.item.classList.toggle("is-mine", mine);
      card.item.classList.toggle("is-winner", winner);
      const seatInfo = pvp ? `（席 ${seat}${mine ? "，你" : ""}）` : "";
      setAttr(card.item, "aria-label",
        `${name}${seatInfo}，${card.order.textContent}，${card.number.textContent} 格，${tag || (finished ? "已结束" : "等待")}`);
    }

    // ---- difficulty pills
    for (const [key, button] of levelButtons) {
      const active = view.difficulty === key;
      setAttr(button, "aria-pressed", String(active));
      button.classList.toggle("is-active", active);
      const enabled = canLevel && !active;
      if (button.disabled !== !enabled) button.disabled = !enabled;
      setAttr(button, "data-game-disabled", enabled ? "false" : "true");
      const level = view.levels.find(item => item.key === key);
      setAttr(button, "aria-label",
        `${level ? level.name : key}，${level ? level.blurb : ""}${active ? "，当前难度" : (enabled ? "，点击切换" : "，现在不能切换")}`);
    }

    // ---- progress
    const claimed = Math.max(0, Math.min(view.boxTotal, view.claimed));
    setText(progressStrong, String(claimed));
    setText(progressTotal, ` / ${view.boxTotal}`);
    fill.style.width = `${view.boxTotal ? Math.round((claimed / view.boxTotal) * 100) : 0}%`;
    setAttr(track, "aria-valuemax", view.boxTotal);
    setAttr(track, "aria-valuenow", claimed);
    setAttr(track, "aria-label", `已围好 ${claimed} / ${view.boxTotal} 个方框`);
    setText(meta, `已画 ${view.moveCount} 条线 · 难度 ${view.difficultyName}`);

    // ---- intro / tip / last note
    setText(intro, pvp
      ? `${names[0]} 先手，${names[1]} 后手。${SOLO_INTRO}`
      : SOLO_INTRO);
    setText(tip, spectator
      ? "观战中：可以看两位玩家轮流画线，棋盘只读。"
      : (pvp
        ? "轮到你时点击任意一条边，或按 Tab 选边后按 Enter；画过的边不能重复。"
        : "点击任意一条边画线，也可以用 Tab 选边后按 Enter。围满的方框归画下最后一条边的人。"));
    let lastText = "";
    if (last) {
      const who = actorName(last.seat);
      lastText = `最近一手：${who} · ${edgeShortName(last.row, last.col, last.dir)}`
        + (last.scored > 0 ? ` · 围成 ${last.scored} 格` : "");
    } else if (pvp) {
      lastText = view.status === "ready" ? `还没有画线，${names[0]} 先请。` : "本局还没有画线。";
    } else {
      lastText = "还没有画线，你先请。";
    }
    setText(lastNote, lastText);

    // ---- status + banner
    setText(status, statusLine());
    status.dataset.tone = statusTone();
    const ribbon = bannerText();
    banner.hidden = !ribbon;
    if (ribbon) {
      setText(banner, ribbon);
      banner.dataset.status = view.status === "playing" ? "finished" : view.status;
    }

    // ---- machine-readable state (tests / QA / CSS hooks)
    stage.dataset.phase = phase;
    stage.dataset.status = view.status;
    stage.dataset.next = view.next;
    stage.dataset.pvp = String(pvp);
    stage.dataset.party = String(Boolean(currentRoom && currentRoom.party === true));
    stage.dataset.myTurn = String(activeTurn && (pvp ? myTurn : view.next === "human"));
    stage.dataset.mySeat = pvp && mySeat !== null ? String(mySeat) : "";
    stage.dataset.spectator = String(Boolean(spectator));
    stage.dataset.difficulty = view.difficulty;
    stage.dataset.size = String(view.size);
    stage.dataset.started = String(view.status !== "ready");
    stage.dataset.pending = String(pending);
    stage.dataset.turnSeat = activeTurn ? String(turnSeat) : "";
    stage.dataset.moveCount = String(view.moveCount);
    stage.dataset.claimed = String(claimed);
    stage.dataset.total = String(view.boxTotal);
    stage.dataset.humanScore = String(view.scores.human);
    stage.dataset.aiScore = String(view.scores.ai);
    stage.dataset.lastMove = last ? `${last.row},${last.col},${last.dir}` : "";
    stage.classList.toggle("is-finished", finished);
    stage.classList.toggle("is-paused", phase === "paused");
    stage.classList.toggle("is-pending", pending);
    stage.classList.toggle("is-opponent-turn", Boolean(activeTurn && !myTurn && !spectator));
    stage.classList.toggle("is-spectating", Boolean(spectator));
    board.dataset.playing = String(canAct);
    if (previewKey) {
      const [direction, rowText, colText] = previewKey.split(":");
      if (!canAct || edgeValueAt(Number(rowText), Number(colText), direction) !== 0) clearPreview();
    }

    initialized = true;
  }

  // ------------------------------------------------------------- submissions
  function submitLine(row, col, direction) {
    if (destroyed || pending || !playableNow()) return false;
    if (edgeValueAt(row, col, direction) !== 0) return false;
    if (direction !== "h" && direction !== "v") return false;
    pending = true;
    clearPreview();
    paint();
    let request;
    try {
      request = api.move({ row, col, dir: direction });
    } catch {
      pending = false;
      paint();
      return false;
    }
    Promise.resolve(request).catch(() => {}).finally(() => {
      if (destroyed) return;
      pending = false;
      paint();
    });
    return true;
  }

  function selectLevel(key) {
    if (destroyed || pending || !canLevelNow()) return false;
    if (key !== "classic" && key !== "expert") return false;
    if (key === view.difficulty) return false;
    pending = true;
    paint();
    let request;
    try {
      request = api.move({ action: "level", value: key });
    } catch {
      pending = false;
      paint();
      return false;
    }
    Promise.resolve(request).catch(() => {}).finally(() => {
      if (destroyed) return;
      pending = false;
      paint();
    });
    return true;
  }

  // ----------------------------------------------------------------- update
  function update(nextRoom) {
    if (destroyed || !nextRoom || typeof nextRoom !== "object") return;
    const nextId = typeof nextRoom.id === "string" ? nextRoom.id : "";
    const revision = isInt(nextRoom.revision) ? nextRoom.revision : null;
    if (nextId && lastRoomId === nextId && revision !== null && lastRevision !== null && revision < lastRevision) return;
    if (nextId && lastRoomId !== nextId) {
      previewKey = "";
      pending = false;
      boardSize = 0; // force a fresh grid for a brand-new room
    }
    lastRoomId = nextId;
    if (revision !== null) lastRevision = revision;
    previous = view;
    currentRoom = nextRoom;
    phase = typeof nextRoom.phase === "string" ? nextRoom.phase : "playing";
    view = normalizeView(nextRoom.view);
    refreshMode();
    paint();
  }

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    for (const cleanup of cleanups) {
      try { cleanup(); } catch { /* already detached */ }
    }
    cleanups.length = 0;
    previewKey = "";
    pending = false;
    currentRoom = null;
    edgeNodes = new Map();
    boxNodes = new Map();
  }

  refreshMode();
  update(room);
  return { update, destroy };
}

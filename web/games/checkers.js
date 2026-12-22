// 西洋跳棋（English draughts / 美式跳棋，短王）前端渲染器。
//
// 规则、必吃、连跳、升王、和棋计数与本地 AI 都在服务端 checkers.py 里；
// 本模块只绘制 public 视图，并把玩家点选的 `{ action: "move", from, to }`
// 通过 `api.move(...)` 提交（每次一跳；连跳时下一跳保持同一席位/同一枚棋子）。
//
// 视觉/交互要点：
//   * 8×8 木棋盘、红/黑棋子与 inline SVG 王冠，全部纯 CSS，无外部资源；
//   * 红方永远在下方（席 0 / 单人玩家 / party 全队），黑方永远在上方（席 1 / 伙伴）；
//   * solo 与 party 走 human 分支；PvP 依据 room.my_seat / room.my_turn 判定操作权；
//   * 所有格子都是原生 <button>，深色格可聚焦；Enter / Space 触发 click；
//   * DOM 只建一次，update 只做差分补丁，因此输入焦点不会因状态轮询而丢失。
import { el } from "../ui.js";

const SIZE = 8;
const RED = 1;
const BLACK = 2;
const STATUSES = new Set(["playing", "user_won", "bot_won", "draw", "stopped"]);
const FILES = "abcdefgh";
const PIECE_NAMES = { 1: "红兵", 2: "红王", 3: "黑兵", 4: "黑王" };
const REASON_TEXT = {
  captured_all: "对方的棋子已经被吃光。",
  no_moves: "对方已经没有合法着法。",
  forty_moves: "连续 40 个半回合没有吃子也没有升王。",
  resigned: "一方认输。",
};
const CROWN_SVG = '<svg viewBox="0 0 28 20" aria-hidden="true" focusable="false">'
  + '<path d="M3.2 15.4 1.7 5.6l6.2 4.2L14 2.2l6.1 7.6 6.2-4.2-1.5 9.8Z"/>'
  + '<rect x="3.2" y="16.2" width="21.6" height="2.6" rx="1.3"/></svg>';

const integer = value => typeof value === "number" && Number.isInteger(value);
const keyOf = (row, col) => `${row},${col}`;
const coordText = cell => `${FILES[cell[1]]}${cell[0] + 1}`;
const cellText = (row, col) => `第 ${row + 1} 行第 ${col + 1} 列`;

function prefersReducedMotion() {
  try {
    return typeof globalThis.matchMedia === "function"
      && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

function sideOfPiece(piece) {
  if (piece === 1 || piece === 2) return RED;
  if (piece === 3 || piece === 4) return BLACK;
  return 0;
}

// ------------------------------------------------------------------ normalize
function normalizeCoord(value) {
  if (!Array.isArray(value) || value.length !== 2) return null;
  const [row, col] = value;
  if (!integer(row) || !integer(col) || row < 0 || row >= SIZE || col < 0 || col >= SIZE) return null;
  return [row, col];
}

function normalizeCoords(value) {
  const out = [];
  if (!Array.isArray(value)) return out;
  for (const item of value) {
    const coord = normalizeCoord(item);
    if (coord) out.push(coord);
  }
  return out;
}

function normalizeLegal(value) {
  if (!value || typeof value !== "object") return null;
  const from = normalizeCoord(value.from);
  const to = normalizeCoord(value.to);
  if (!from || !to) return null;
  const captured = normalizeCoords(value.captured);
  return {
    from,
    to,
    capture: value.capture === true || captured.length > 0,
    captured,
    promoted: value.promoted === true,
  };
}

function normalizeMove(value) {
  if (!value || typeof value !== "object") return null;
  const from = normalizeCoord(value.from);
  const to = normalizeCoord(value.to);
  const seat = value.seat === 0 || value.seat === 1 ? value.seat : null;
  if (!from || !to || seat === null) return null;
  const captured = normalizeCoords(value.captured);
  let path = normalizeCoords(value.path);
  if (path.length < 2 || path[0][0] !== from[0] || path[0][1] !== from[1]
      || path[path.length - 1][0] !== to[0] || path[path.length - 1][1] !== to[1]) {
    path = [from, to];
  }
  const jumps = integer(value.jumps) && value.jumps >= 0 ? value.jumps : captured.length;
  return {
    seat,
    from,
    to,
    path,
    captured,
    promoted: value.promoted === true,
    jumps,
    chain: value.chain === true || path.length > 2 || jumps > 1,
  };
}

function normalizeChain(value) {
  if (!value || typeof value !== "object") return null;
  const at = normalizeCoord(value.at);
  const seat = value.seat === 0 || value.seat === 1 ? value.seat : null;
  if (!at || seat === null) return null;
  const from = normalizeCoord(value.from) || at;
  const path = normalizeCoords(value.path);
  const captured = normalizeCoords(value.captured);
  return {
    seat,
    at,
    from,
    path: path.length ? path : [at],
    captured,
    jumps: integer(value.jumps) && value.jumps > 0 ? value.jumps : captured.length || 1,
  };
}

function countPieces(board) {
  const pieces = {
    red: { men: 0, kings: 0, total: 0 },
    black: { men: 0, kings: 0, total: 0 },
  };
  for (const row of board) {
    for (const piece of row) {
      if (piece === 1) pieces.red.men += 1;
      else if (piece === 2) pieces.red.kings += 1;
      else if (piece === 3) pieces.black.men += 1;
      else if (piece === 4) pieces.black.kings += 1;
    }
  }
  pieces.red.total = pieces.red.men + pieces.red.kings;
  pieces.black.total = pieces.black.men + pieces.black.kings;
  return pieces;
}

function normalizeView(value) {
  const source = value && typeof value === "object" ? value : {};
  const board = Array.from({ length: SIZE }, () => Array(SIZE).fill(0));
  if (Array.isArray(source.board)) {
    for (let row = 0; row < SIZE; row++) {
      const line = source.board[row];
      if (!Array.isArray(line)) continue;
      for (let col = 0; col < SIZE; col++) {
        const piece = line[col];
        if (integer(piece) && piece >= 1 && piece <= 4 && (row + col) % 2 === 1) {
          board[row][col] = piece;
        }
      }
    }
  }
  let status = STATUSES.has(source.status) ? source.status : "playing";
  const finished = source.finished === true || status !== "playing";
  if (finished && status === "playing") status = "stopped";
  let next = source.next === "ai" ? "ai" : "human";
  if (finished) next = "finished";

  const legal = [];
  if (!finished && Array.isArray(source.legal_moves)) {
    for (const raw of source.legal_moves) {
      const move = normalizeLegal(raw);
      if (move) legal.push(move);
    }
  }
  const chain = finished ? null : normalizeChain(source.chain);
  const recent = [];
  if (Array.isArray(source.recent_moves)) {
    for (const raw of source.recent_moves.slice(-12)) {
      const move = normalizeMove(raw);
      if (move) recent.push(move);
    }
  }
  let last = finished || source.last_move ? normalizeMove(source.last_move) : null;
  if (!last && recent.length) last = recent[recent.length - 1];

  const pvp = source.pvp === true;
  let seatNames = null;
  if (pvp) {
    seatNames = ["玩家 1", "玩家 2"];
    if (Array.isArray(source.seat_names)) {
      for (let i = 0; i < 2; i++) {
        if (typeof source.seat_names[i] === "string" && source.seat_names[i].trim()) {
          seatNames[i] = source.seat_names[i].trim();
        }
      }
    }
  }
  return {
    board,
    status,
    finished,
    next,
    legal,
    chain,
    last,
    recent,
    moveCount: integer(source.move_count) && source.move_count >= 0 ? source.move_count : 0,
    captureCount: integer(source.capture_count) && source.capture_count >= 0 ? source.capture_count : 0,
    noProgress: integer(source.no_progress) && source.no_progress >= 0 ? Math.min(source.no_progress, 40) : 0,
    pieces: countPieces(board),
    pvp,
    seatNames,
    outcome: typeof source.outcome === "string" ? source.outcome : "",
    endReason: typeof source.end_reason === "string" ? source.end_reason : "",
    rules: typeof source.rules === "string" ? source.rules : "",
  };
}

function stateSignature(phase, view) {
  return [
    phase, view.status, view.next, view.finished ? "1" : "0", view.moveCount, view.captureCount,
    view.noProgress, view.chain ? `${view.chain.at[0]},${view.chain.at[1]}:${view.chain.jumps}` : "",
    view.last ? `${view.last.seat}:${view.last.to[0]},${view.last.to[1]}:${view.last.jumps}${view.last.promoted ? "p" : ""}` : "",
    view.legal.length,
  ].join("|");
}

// ------------------------------------------------------------------ renderer
export function render(root, room, api) {
  let currentRoom = room;
  let phase = room?.phase || "playing";
  let view = normalizeView(room?.view);
  let destroyed = false;
  let pending = false;
  let selected = null;           // [row, col] of the piece chosen by the viewer
  let focusIndex = -1;           // last focused cell index (row * 8 + col)
  let notice = "";
  let noticeTimer = 0;
  let lastSignature = "";
  let movesByFrom = new Map();   // "r,c" -> [{ to, capture, captured, promoted }]
  let initialized = false;
  const listeners = [];

  function listen(target, type, handler, options) {
    target.addEventListener(type, handler, options);
    listeners.push([target, type, handler, options]);
  }

  const setText = (node, text) => {
    const value = String(text);
    if (node.textContent !== value) node.textContent = value;
  };
  const setAttr = (node, name, value) => {
    if (node.getAttribute(name) !== value) node.setAttribute(name, value);
  };
  const setData = (node, name, value) => {
    if (node.dataset[name] !== value) node.dataset[name] = value;
  };

  // ------------------------------------------------------------- room helpers
  function isPvpRoom() {
    return Boolean(currentRoom) && (currentRoom.pvp === true || currentRoom.mode === "pvp");
  }
  function isParty() {
    return Boolean(currentRoom) && currentRoom.party === true;
  }
  function isSpectator() {
    return Boolean(currentRoom) && currentRoom.spectator === true;
  }
  function mySeat() {
    // PvP seats 0/1 and party seats 0..3 are both exposed as room.my_seat; the
    // renderer's play logic stays on the solo side for party, but the seat
    // number is still useful for QA hooks (data-my-seat) and seat styling.
    if (!isPvpRoom() && !isParty()) return null;
    const seat = currentRoom?.my_seat;
    const limit = isPvpRoom() ? 2 : 4;
    return integer(seat) && seat >= 0 && seat < limit ? seat : null;
  }
  function sideOfSeat(seat) {
    return seat === 0 ? RED : BLACK;
  }
  function mySide() {
    if (isPvpRoom()) {
      const seat = mySeat();
      return seat === null ? 0 : sideOfSeat(seat);
    }
    return RED;
  }
  function seatNames() {
    if (!isPvpRoom()) {
      return isParty() ? ["红方小队", "伙伴"] : ["你", "伙伴"];
    }
    const names = (view.seatNames || ["玩家 1", "玩家 2"]).slice(0, 2);
    const seats = Array.isArray(currentRoom?.seats) ? currentRoom.seats : [];
    for (const entry of seats) {
      if (!entry || typeof entry !== "object") continue;
      if (entry.seat !== 0 && entry.seat !== 1) continue;
      if (typeof entry.name === "string" && entry.name.trim()) names[entry.seat] = entry.name.trim();
    }
    return names;
  }
  function actorName(seat) {
    if (isPvpRoom()) return seatNames()[seat];
    if (seat === 0) return isParty() ? "红方小队" : "你";
    return "伙伴";
  }
  function myActiveTurn() {
    if (destroyed || phase !== "playing" || view.status !== "playing" || view.finished) return false;
    if (isSpectator()) return false;
    if (isPvpRoom()) {
      if (typeof currentRoom?.my_turn === "boolean") return currentRoom.my_turn;
      const seat = mySeat();
      return seat !== null && seat === (view.next === "human" ? 0 : 1);
    }
    return view.next === "human";
  }
  function canPlay() {
    return !pending && myActiveTurn();
  }
  function myChain() {
    // The chain that belongs to the viewer's side (only while it is their turn).
    const chain = view.chain;
    if (!chain) return null;
    if (!myActiveTurn()) return null;
    if (isPvpRoom()) return mySeat() !== null && chain.seat === mySeat() ? chain : null;
    return chain.seat === 0 ? chain : null;
  }
  function chainForSeat(seat) {
    return view.chain && view.chain.seat === seat ? view.chain : null;
  }

  // --------------------------------------------------------------- DOM: static
  const stage = el("div", "checkers");
  stage.setAttribute("aria-label", "西洋跳棋对局");
  const layout = el("div", "checkers-layout");

  const side = el("aside", "checkers-side");
  side.setAttribute("aria-label", "西洋跳棋对局信息");

  const head = el("div", "checkers-head");
  const eyebrow = el("p", "checkers-eyebrow", "西洋跳棋 · English Draughts");
  const title = el("h2", "checkers-title", "落子有声，连跳成势");
  const intro = el("p", "checkers-intro");
  head.append(eyebrow, title, intro);

  const playersNode = el("div", "checkers-players");
  playersNode.setAttribute("aria-label", "对局双方");

  function buildPlayer(seat) {
    const card = el("div", "checkers-player");
    card.dataset.seat = String(seat);
    card.dataset.side = seat === 0 ? "red" : "black";
    card.setAttribute("role", "group");
    const disc = el("span", `checkers-player-disc is-${seat === 0 ? "red" : "black"}`);
    disc.setAttribute("aria-hidden", "true");
    const copy = el("span", "checkers-player-copy");
    const nameRow = el("span", "checkers-player-name-row");
    const name = el("strong", "checkers-player-name");
    const you = el("span", "checkers-player-you", "你");
    you.hidden = true;
    const tag = el("span", "checkers-player-tag");
    nameRow.append(name, you, tag);
    const metaRow = el("span", "checkers-player-meta-row");
    const sub = el("span", "checkers-player-sub");
    sub.append(
      el("span", "checkers-player-color", seat === 0 ? "红方" : "黑方"),
      el("span", "checkers-player-order", seat === 0 ? " · 先手" : " · 后手"),
    );
    const stats = el("span", "checkers-player-stats");
    const count = el("span", "checkers-player-count");
    const countNum = el("strong", "", "12");
    const countUnit = el("small", "", "子");
    count.append(countNum, countUnit);
    const kings = el("span", "checkers-player-kings");
    const kingNum = el("strong", "", "0");
    const kingUnit = el("small", "", "王");
    kings.append(kingNum, kingUnit);
    stats.append(count, kings);
    metaRow.append(sub, stats);
    copy.append(nameRow, metaRow);
    card.append(disc, copy);
    playersNode.append(card);
    return { card, name, you, sub, countNum, kingNum, tag };
  }
  const playerCards = [buildPlayer(0), buildPlayer(1)];

  const statusRow = el("div", "checkers-status-row");
  const status = el("p", "checkers-status", "轮到你走红方。");
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  status.setAttribute("aria-atomic", "true");
  const meta = el("p", "checkers-meta");
  const metaMoves = el("strong", "", "0");
  const metaCaptures = el("strong", "", "0");
  const metaProgress = el("strong", "", "0");
  meta.append("已走 ", metaMoves, " 步", el("span", "checkers-dot", "·"),
    "吃 ", metaCaptures, " 子", el("span", "checkers-dot", "·"),
    "无进展 ", metaProgress, " / 40");
  const meter = el("span", "checkers-meter");
  meter.setAttribute("aria-hidden", "true");
  const meterFill = el("i", "checkers-meter-fill");
  meter.append(meterFill);
  statusRow.append(status, meta, meter);

  const chainNote = el("p", "checkers-chain-note");
  chainNote.setAttribute("aria-live", "off");
  const lastNote = el("p", "checkers-last");
  const tip = el("p", "checkers-tip",
    "先点自己的棋子，再点发亮的落点；连跳时棋子会被锁定，按提示走完。键盘：Tab 移动，Enter / 空格 选子；选中后按方向键在落点间切换，再按 Enter / 空格 落子。");
  const announceNode = el("p", "checkers-sr-only");
  announceNode.setAttribute("role", "status");
  announceNode.setAttribute("aria-live", "polite");
  announceNode.setAttribute("aria-atomic", "true");

  side.append(head, playersNode, statusRow, chainNote, lastNote, tip, announceNode);

  // ---------------------------------------------------------------- DOM: board
  const boardArea = el("div", "checkers-board-area");
  const frame = el("div", "checkers-board-frame");
  const board = el("div", "checkers-board");
  board.setAttribute("role", "group");
  board.setAttribute("aria-label", "西洋跳棋棋盘：8 行 8 列，行 1 到 8 从上到下，列 a 到 h 从左到右；Tab 切换格子，Enter 或空格选子、落子");
  const cells = [];
  const pieces = [];
  const darkKeys = [];
  for (let row = 0; row < SIZE; row++) {
    for (let col = 0; col < SIZE; col++) {
      const dark = (row + col) % 2 === 1;
      const cell = el("button", "checkers-cell");
      cell.type = "button";
      cell.dataset.row = String(row);
      cell.dataset.col = String(col);
      cell.dataset.shade = dark ? "dark" : "light";
      cell.dataset.playable = dark ? "true" : "false";
      const coord = el("span", "checkers-coord", dark ? coordText([row, col]) : "");
      coord.setAttribute("aria-hidden", "true");
      let pieceNode = null;
      if (dark) {
        pieceNode = el("span", "checkers-piece");
        pieceNode.setAttribute("aria-hidden", "true");
        const rim = el("span", "checkers-piece-rim");
        const face = el("span", "checkers-piece-face");
        const crown = el("span", "checkers-piece-crown");
        crown.innerHTML = CROWN_SVG;
        pieceNode.append(rim, face, crown);
        pieceNode.hidden = true;
        cell.append(coord, pieceNode);
        darkKeys.push(keyOf(row, col));
      } else {
        cell.tabIndex = -1;
        cell.setAttribute("aria-hidden", "true");
        cell.append(coord);
      }
      cells.push(cell);
      pieces.push(pieceNode);
      board.append(cell);
    }
  }
  frame.append(board);
  const banner = el("p", "checkers-banner");
  banner.setAttribute("aria-hidden", "true");
  banner.hidden = true;
  boardArea.append(frame, banner);
  layout.append(side, boardArea);
  stage.append(layout);
  root.append(stage);

  // ------------------------------------------------------------------ helpers
  const cellAt = (row, col) => cells[row * SIZE + col];
  const pieceAt = (row, col) => pieces[row * SIZE + col];
  const insideBoard = (row, col) => row >= 0 && row < SIZE && col >= 0 && col < SIZE;

  function closestCell(target) {
    return target && typeof target.closest === "function" ? target.closest(".checkers-cell") : null;
  }

  function indexFromCell(cell) {
    if (!cell) return -1;
    const row = Number(cell.dataset.row);
    const col = Number(cell.dataset.col);
    if (!integer(row) || !integer(col) || !insideBoard(row, col)) return -1;
    return row * SIZE + col;
  }

  function rebuildMoves() {
    movesByFrom = new Map();
    for (const move of view.legal) {
      const target = view.board[move.to[0]][move.to[1]];
      if (target !== 0) continue;
      const fromKey = keyOf(move.from[0], move.from[1]);
      if (!movesByFrom.has(fromKey)) movesByFrom.set(fromKey, []);
      movesByFrom.get(fromKey).push(move);
    }
  }

  function hasMandatoryCapture() {
    return view.legal.some(move => move.capture);
  }

  function clearNotice() {
    notice = "";
    if (noticeTimer) {
      clearTimeout(noticeTimer);
      noticeTimer = 0;
    }
  }

  function flash(message) {
    if (destroyed) return;
    notice = message;
    if (noticeTimer) clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => {
      if (destroyed) return;
      noticeTimer = 0;
      notice = "";
      paint();
    }, 2800);
    paint();
  }

  function announce(text) {
    if (destroyed) return;
    announceNode.textContent = "";
    if (text) announceNode.textContent = text;
  }

  // Keep the selection consistent with the new state:
  //  * a chain locks the selection to the chaining piece while it is our turn;
  //  * selection is dropped when the turn passes, the piece disappears, or it
  //    no longer has any legal move (e.g. after a rejected/updated state).
  function syncSelection() {
    const chain = myChain();
    if (chain) {
      selected = [chain.at[0], chain.at[1]];
      return;
    }
    if (!myActiveTurn()) {
      selected = null;
      return;
    }
    if (!selected) return;
    if (!insideBoard(selected[0], selected[1]) || !movesByFrom.has(keyOf(selected[0], selected[1]))) {
      selected = null;
      return;
    }
    const piece = view.board[selected[0]][selected[1]];
    if (sideOfPiece(piece) !== mySide()) selected = null;
  }

  function targetMapFor() {
    const targets = new Map();
    if (!canPlay()) return targets;
    const chain = myChain();
    if (chain) {
      for (const move of movesByFrom.get(keyOf(chain.at[0], chain.at[1])) || []) {
        targets.set(keyOf(move.to[0], move.to[1]), move);
      }
      return targets;
    }
    if (selected) {
      for (const move of movesByFrom.get(keyOf(selected[0], selected[1])) || []) {
        targets.set(keyOf(move.to[0], move.to[1]), move);
      }
    }
    return targets;
  }

  // ------------------------------------------------------------------ labels
  function pieceOwnerText(piece) {
    const side = sideOfPiece(piece);
    if (!side) return "空位";
    if (isPvpRoom()) return `${seatNames()[side === RED ? 0 : 1]}的${PIECE_NAMES[piece]}`;
    if (isParty()) {
      return side === RED ? `红方小队的${PIECE_NAMES[piece]}` : `伙伴的${PIECE_NAMES[piece]}`;
    }
    return side === RED ? `你的${PIECE_NAMES[piece]}` : `伙伴的${PIECE_NAMES[piece]}`;
  }

  function moveText(move, withActor = true) {
    const actor = withActor ? actorName(move.seat) : "";
    const path = move.path.map(coordText).join(" → ");
    let text = `${actor ? `${actor} · ` : ""}${path}`;
    if (move.captured.length) text += ` · 吃 ${move.captured.length} 子`;
    if (move.chain) text += " · 连跳";
    if (move.promoted) text += " · 升王";
    return text;
  }

  function cellLabel(row, col, dark, piece, state) {
    if (!dark) return `第 ${row + 1} 行第 ${col + 1} 列，棋盘格（不可走）`;
    const where = `${cellText(row, col)}（${coordText([row, col])}）`;
    const marks = [];
    if (piece !== 0) marks.push(pieceOwnerText(piece));
    if (state.selected) marks.push("已选中");
    if (state.isChain) marks.push("正在连跳的棋子");
    if (state.target) {
      const what = state.target.capture ? "跳吃" : "走子";
      let text = `合法落点，可以${what}`;
      if (state.target.capture) {
        const over = state.target.captured[0];
        if (over) text += `，吃掉${pieceOwnerText(view.board[over[0]][over[1]])}`;
      }
      if (state.target.promoted) text += "并升王";
      text += "；按 Enter 或空格落子";
      marks.push(text);
    } else if (state.movable) {
      marks.push("可选中；按 Enter 或空格选择");
    }
    if (state.lastFrom) marks.push("最后一手的起点");
    if (state.lastTo) marks.push("最后一手的落点");
    if (state.lastPath) marks.push("最后一手连跳经过");
    if (state.capturedHere) marks.push("上一手在这里吃掉了棋子");
    if (!state.target && !state.selected && !state.movable && !view.finished && view.status === "playing") {
      marks.push("现在不能操作");
    }
    return `${where}，${marks.length ? marks.join("，") : "空位"}`;
  }

  // ------------------------------------------------------------- DOM patching
  function paintPlayers(finished) {
    const names = seatNames();
    const mySeatValue = mySeat();
    const spectator = isSpectator();
    const pvp = isPvpRoom();
    const party = isParty();
    const currentSeat = view.next === "ai" ? 1 : view.next === "human" ? 0 : -1;
    for (let seat = 0; seat < 2; seat++) {
      const card = playerCards[seat];
      const isRed = seat === 0;
      const piecesInfo = isRed ? view.pieces.red : view.pieces.black;
      const isTurn = !finished && currentSeat === seat;
      const chainHere = !finished && chainForSeat(seat) !== null;
      const isWinner = finished && ((view.status === "user_won" && isRed) || (view.status === "bot_won" && !isRed));
      const isLoser = finished && ((view.status === "user_won" && !isRed) || (view.status === "bot_won" && isRed));
      const member = !spectator && ((pvp && mySeatValue === seat) || (party && seat === 0));
      let tag = "";
      if (finished) {
        if (view.status === "draw") tag = "和";
        else if (isWinner) tag = "胜";
        else if (isLoser) tag = "负";
      } else if (chainHere) {
        tag = "连跳中";
      } else if (isTurn) {
        if (pvp) {
          if (mySeatValue === seat) tag = "该你了";
          else if (spectator) tag = "行动中";
          else tag = "落子中";
        } else if (seat === 0) {
          tag = spectator ? "行动中" : "该你了";
        } else {
          tag = "思考中";
        }
      } else if (seat === (pvp ? 1 - Math.max(0, currentSeat) : 1)) {
        tag = pvp && spectator ? "等待中" : "等待中";
      }
      setText(card.name, names[seat]);
      card.you.hidden = !(member && names[seat] !== "你");
      setText(card.countNum, String(piecesInfo.total));
      setText(card.kingNum, String(piecesInfo.kings));
      setText(card.tag, tag);
      card.card.classList.toggle("is-turn", isTurn);
      card.card.classList.toggle("is-chain", chainHere);
      card.card.classList.toggle("is-winner", isWinner);
      card.card.classList.toggle("is-loser", isLoser);
      card.card.classList.toggle("is-draw", finished && view.status === "draw");
      card.card.classList.toggle("is-me", member);
      setData(card.card, "turn", String(isTurn));
      setData(card.card, "tag", tag);
      setData(card.card, "winner", String(isWinner));
      setAttr(card.card, "aria-label",
        `${isRed ? "红方" : "黑方"}，${names[seat]}，${piecesInfo.total} 子，${piecesInfo.kings} 王${tag ? `，${tag}` : ""}`);
    }
  }

  function bannerText(finished) {
    if (phase === "paused" && !finished) return { text: "对局已暂停", status: "paused" };
    if (!finished && phase !== "finished" && phase !== "ending") return { text: "", status: "" };
    if (view.status === "user_won") {
      return isPvpRoom()
        ? { text: `红方胜 · ${seatNames()[0]}`, status: "user_won" }
        : { text: isParty() ? "红方小队获胜" : "你赢了", status: "user_won" };
    }
    if (view.status === "bot_won") {
      return isPvpRoom()
        ? { text: `黑方胜 · ${seatNames()[1]}`, status: "bot_won" }
        : { text: "伙伴获胜", status: "bot_won" };
    }
    if (view.status === "draw") return { text: "和棋", status: "draw" };
    if (view.status === "stopped") return { text: "本局已放弃", status: "stopped" };
    return { text: "本局已结束", status: "finished" };
  }

  function resultLine() {
    const names = seatNames();
    let core;
    if (view.status === "user_won") {
      core = isPvpRoom() ? `${names[0]}（红方）赢下这局。` : (isParty() ? "红方小队赢下这局！" : "你赢下这局！");
    } else if (view.status === "bot_won") {
      core = isPvpRoom() ? `${names[1]}（黑方）赢下这局。` : "伙伴赢下这局。";
    } else if (view.status === "draw") {
      core = "连续 40 个半回合没有吃子也没有升王，双方和棋。";
    } else if (view.status === "stopped") {
      core = "这局已放弃，未计入胜负。想再玩时点“再来一局”。";
    } else {
      core = "这局已经结束。";
    }
    const reason = view.status === "draw" ? "" : (REASON_TEXT[view.endReason] || "");
    return core + reason;
  }

  function statusLine(finished) {
    if (notice) return notice;
    if (finished || phase === "finished" || phase === "ending" || view.status !== "playing") return resultLine();
    if (phase === "paused") return "对局已暂停，点“继续游戏”接着下。";
    if (pending) return "正在落子……";
    const names = seatNames();
    const seatTurn = view.next === "ai" ? 1 : 0;
    const chainSeat = view.chain ? view.chain.seat : null;
    if (isSpectator()) {
      if (view.next === "ai") {
        return chainSeat === 1 ? "观战中 · 伙伴正在连跳……" : "观战中 · 伙伴正在思考下一步……";
      }
      if (view.chain) return `观战中 · ${names[0]} 正在连跳……`;
      return `观战中 · 轮到${names[0]}走子。`;
    }
    if (isPvpRoom()) {
      if (myActiveTurn()) {
        if (myChain()) return "连跳中：这枚棋子还要继续跳，点发亮的落点把连跳走完。";
        return `轮到你走${mySeat() === 0 ? "红方" : "黑方"}：先点自己的棋子，再点发亮的落点。`;
      }
      return `等待 ${names[seatTurn]} 走子${chainSeat === seatTurn ? "（连跳中）" : ""}……`;
    }
    if (view.next === "ai") {
      return view.chain ? "伙伴正在连跳……" : "伙伴正在思考下一步……";
    }
    if (view.chain) return "连跳中：这枚棋子还要继续跳，点发亮的落点把连跳走完。";
    if (!view.legal.length) return "现在没有可以走的着法了……";
    if (isParty()) return "轮到你们走红方：先点一枚红棋，再点发亮的落点。";
    return "轮到你走红方：先点一枚自己的棋子，再点发亮的落点。";
  }

  function statusTone(finished) {
    if (notice) return "notice";
    if (finished || view.status !== "playing") return "result";
    if (phase === "paused") return "paused";
    if (pending) return "pending";
    if (isSpectator()) return "spectating";
    if (isPvpRoom()) {
      if (myActiveTurn()) return myChain() ? "chain" : "playing";
      return "waiting";
    }
    if (view.next === "ai") return view.chain ? "chain" : "thinking";
    return view.chain ? "chain" : "playing";
  }

  function paint() {
    if (destroyed) return;
    rebuildMoves();
    syncSelection();
    const finished = view.finished || view.status !== "playing" || phase === "finished" || phase === "ending";
    const active = myActiveTurn();
    const playable = canPlay();
    const targets = targetMapFor();
    const chainMine = myChain();
    const chainPieceKey = view.chain ? keyOf(view.chain.at[0], view.chain.at[1]) : "";
    const selectedKey = chainMine ? chainPieceKey : (playable && selected ? keyOf(selected[0], selected[1]) : "");
    const last = view.last;
    const lastFrom = last ? keyOf(last.from[0], last.from[1]) : "";
    const lastTo = last ? keyOf(last.to[0], last.to[1]) : "";
    const lastPath = new Set();
    if (last && last.path.length > 2) {
      for (let i = 1; i < last.path.length - 1; i++) lastPath.add(keyOf(last.path[i][0], last.path[i][1]));
    }
    const capturedSet = new Set();
    if (last) for (const cell of last.captured) capturedSet.add(keyOf(cell[0], cell[1]));

    for (let index = 0; index < cells.length; index++) {
      const cell = cells[index];
      const row = Math.floor(index / SIZE);
      const col = index % SIZE;
      const dark = (row + col) % 2 === 1;
      const key = keyOf(row, col);
      const piece = view.board[row][col];
      const side = sideOfPiece(piece);
      const isOwn = side !== 0 && side === mySide() && !isSpectator();
      const isChain = dark && key === chainPieceKey;
      const isSelected = dark && key === selectedKey;
      const target = targets.get(key) || null;
      const movable = playable && dark && isOwn && !chainMine && movesByFrom.has(key);
      const isOwnForSide = side !== 0 && side === (view.next === "ai" ? BLACK : RED);
      const isLastFrom = dark && key === lastFrom;
      const isLastTo = dark && key === lastTo;
      const isLastPath = dark && lastPath.has(key);
      const capturedHere = dark && capturedSet.has(key);

      cell.classList.toggle("is-light", !dark);
      cell.classList.toggle("is-dark", dark);
      cell.classList.toggle("is-own", dark && isOwn);
      cell.classList.toggle("is-enemy", dark && side !== 0 && !isOwn);
      cell.classList.toggle("is-movable", movable);
      cell.classList.toggle("is-chain", isChain);
      cell.classList.toggle("is-selected", isSelected);
      cell.classList.toggle("is-legal", Boolean(target));
      cell.classList.toggle("is-target", Boolean(target));
      cell.classList.toggle("is-chain-target", Boolean(target) && Boolean(chainMine || (view.chain && view.chain.seat === (view.next === "ai" ? 1 : 0) && playable)));
      cell.classList.toggle("is-capture-target", Boolean(target) && target.capture);
      cell.classList.toggle("is-promotion-target", Boolean(target) && target.promoted);
      cell.classList.toggle("is-last-from", isLastFrom);
      cell.classList.toggle("is-last-to", isLastTo);
      cell.classList.toggle("is-last-path", isLastPath);
      cell.classList.toggle("is-captured", capturedHere);
      if (dark) {
        setData(cell, "piece", String(piece));
        setData(cell, "side", side === RED ? "red" : side === BLACK ? "black" : "");
        setData(cell, "king", String(piece === 2 || piece === 4));
        setData(cell, "selected", String(isSelected));
        setData(cell, "target", String(Boolean(target)));
        setData(cell, "legal", String(Boolean(target)));
        setData(cell, "capture", String(Boolean(target) && target.capture));
        setData(cell, "promoted", String(Boolean(target) && target.promoted));
        setData(cell, "chain", String(isChain));
        setData(cell, "movable", String(movable));
        setData(cell, "last", isLastTo ? "to" : isLastFrom ? "from" : isLastPath ? "path" : capturedHere ? "captured" : "");
        setData(cell, "owner", side === 0 ? "" : side === RED ? "red" : "black");
        const actionable = playable && (Boolean(target) || movable || (Boolean(chainMine) && isChain));
        setAttr(cell, "aria-disabled", actionable ? "false" : "true");
        setData(cell, "actionable", String(actionable));
        setAttr(cell, "aria-label", cellLabel(row, col, dark, piece, {
          selected: isSelected, isChain, target, movable, lastFrom: isLastFrom, lastTo: isLastTo,
          lastPath: isLastPath, capturedHere,
        }));
        setAttr(cell, "aria-pressed", String(isSelected));
      }
      const pieceNode = pieces[index];
      if (pieceNode) {
        const show = piece !== 0;
        if (pieceNode.hidden === show) pieceNode.hidden = !show;
        if (show) {
          setData(pieceNode, "side", side === RED ? "red" : "black");
          setData(pieceNode, "king", String(piece === 2 || piece === 4));
          pieceNode.classList.toggle("is-king", piece === 2 || piece === 4);
        }
      }
    }

    // Roving tabindex: keep Tab useful without 32 stops. The selected cell, the
    // last focused cell and the first movable piece (or first dark cell) are tabbable.
    const tabbable = new Set();
    if (selectedKey) tabbable.add(selectedKey);
    if (focusIndex >= 0) {
      const fr = Math.floor(focusIndex / SIZE);
      const fc = focusIndex % SIZE;
      if ((fr + fc) % 2 === 1) tabbable.add(keyOf(fr, fc));
    }
    if (playable) {
      let firstKey = "";
      if (chainMine) firstKey = keyOf(chainMine.at[0], chainMine.at[1]);
      else if (selected && movesByFrom.has(keyOf(selected[0], selected[1]))) firstKey = keyOf(selected[0], selected[1]);
      else {
        for (const fromKey of movesByFrom.keys()) { firstKey = fromKey; break; }
      }
      if (firstKey) tabbable.add(firstKey);
      // Legal destinations are reachable with Tab as well as the arrow keys, so
      // a keyboard-only player can pick a piece, then move to a highlighted target.
      for (const targetKey of targets.keys()) tabbable.add(targetKey);
    }
    if (!tabbable.size) {
      for (let index = 0; index < cells.length; index++) {
        const row = Math.floor(index / SIZE);
        const col = index % SIZE;
        if ((row + col) % 2 === 1) { tabbable.add(keyOf(row, col)); break; }
      }
    }
    for (let index = 0; index < cells.length; index++) {
      const row = Math.floor(index / SIZE);
      const col = index % SIZE;
      if ((row + col) % 2 !== 1) continue;
      const want = tabbable.has(keyOf(row, col)) ? 0 : -1;
      if (cells[index].tabIndex !== want) cells[index].tabIndex = want;
    }

    // HUD
    paintPlayers(finished);
    const names = seatNames();
    if (isPvpRoom()) {
      setText(intro, `${names[0]} 执红方（下方）先手，${names[1]} 执黑方（上方）后手。有吃必吃、连跳要走完；兵到底线升王，升王这一步就结束。`);
    } else if (isParty()) {
      setText(intro, "红方小队执红方（下方）先手，伙伴执黑方（上方）后手。有吃必吃、连跳要走完；兵到底线升王，升王这一步就结束。");
    } else {
      setText(intro, "你执红方（下方）先手，伙伴执黑方（上方）后手。有吃必吃、连跳要走完；兵到底线升王，升王这一步就结束。");
    }
    setText(status, statusLine(finished));
    status.dataset.tone = statusTone(finished);
    setText(metaMoves, String(view.moveCount));
    setText(metaCaptures, String(view.captureCount));
    setText(metaProgress, String(view.noProgress));
    meterFill.style.width = `${Math.max(0, Math.min(100, (view.noProgress / 40) * 100))}%`;
    setAttr(meter, "aria-label", `无进展 ${view.noProgress} / 40`);

    // Reserved chain / last-move lines (kept in flow so text changes never shift the board).
    let chainText = "";
    let chainTone = "";
    if (view.chain && !finished) {
      const chain = view.chain;
      const owner = actorName(chain.seat);
      const mine = chainMine !== null;
      const at = cellText(chain.at[0], chain.at[1]);
      if (mine) {
        chainText = `连跳中：${at} 的棋子还要继续跳，先吃掉 ${chain.jumps} 子，点发亮的落点走完。`;
        chainTone = "mine";
      } else {
        chainText = `${owner} 的棋子还要继续跳（已吃 ${chain.jumps} 子，位于 ${at}）……`;
        chainTone = "other";
      }
    }
    setText(chainNote, chainText || "\u00a0");
    chainNote.classList.toggle("is-empty", !chainText);
    chainNote.dataset.tone = chainTone;

    if (last) {
      const extra = [];
      if (last.captured.length) extra.push(`吃 ${last.captured.length} 子`);
      if (last.promoted) extra.push("升王");
      if (last.chain) extra.push("连跳");
      setText(lastNote, `最近一手：${actorName(last.seat)} · ${last.path.map(coordText).join(" → ")}${extra.length ? ` · ${extra.join(" · ")}` : ""}`);
    } else {
      setText(lastNote, isPvpRoom()
        ? `${names[0]} 执红先手，${names[1]} 执黑后手；红方 12 子对黑方 12 子。`
        : "红方 12 子对黑方 12 子，红方先手。");
    }

    const info = bannerText(finished);
    banner.hidden = !info.text;
    if (info.text) {
      setText(banner, info.text);
      banner.dataset.status = info.status;
    } else {
      delete banner.dataset.status;
    }

    // Stage / board state attributes for QA, CSS and assistive tooling.
    stage.dataset.phase = phase;
    stage.dataset.status = view.status;
    stage.dataset.turn = view.next;
    stage.dataset.outcome = view.outcome || (finished ? view.status : "");
    stage.dataset.pvp = String(isPvpRoom());
    stage.dataset.party = String(isParty());
    stage.dataset.myTurn = String(active && !isSpectator());
    stage.dataset.mySeat = (isPvpRoom() || isParty()) && mySeat() !== null && !isSpectator() ? String(mySeat()) : "";
    stage.dataset.spectator = String(isSpectator());
    stage.dataset.pending = String(pending);
    stage.dataset.chain = String(Boolean(view.chain));
    stage.dataset.selected = selectedKey;
    stage.dataset.checkersReady = "true";
    stage.classList.toggle("is-pending", pending);
    stage.classList.toggle("is-finished", finished);
    stage.classList.toggle("is-paused", phase === "paused");
    stage.classList.toggle("is-pvp", isPvpRoom());
    stage.classList.toggle("is-party", isParty());
    stage.classList.toggle("is-my-turn", active && !isSpectator());
    stage.classList.toggle("is-opponent-turn", !finished && !active && !isSpectator() && phase === "playing");
    stage.classList.toggle("is-chain", Boolean(view.chain));
    board.dataset.playing = String(playable);
    board.dataset.turn = view.next;
    board.dataset.status = view.status;
    board.dataset.pending = String(pending);
    board.dataset.chain = String(Boolean(view.chain));
    frame.dataset.turn = view.next;
    frame.dataset.status = view.status;
    frame.dataset.pending = String(pending);

    initialized = true;
  }

  // ------------------------------------------------------------- interactions
  function submit(from, to) {
    if (destroyed || !canPlay()) return false;
    if (!insideBoard(from[0], from[1]) || !insideBoard(to[0], to[1])) return false;
    const step = (movesByFrom.get(keyOf(from[0], from[1])) || [])
      .find(move => move.to[0] === to[0] && move.to[1] === to[1]);
    if (!step) return false;
    pending = true;
    clearNotice();
    paint();
    let request;
    try {
      request = api.move({ action: "move", from: [from[0], from[1]], to: [to[0], to[1]] });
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

  function selectionAnnouncement() {
    if (!selected) return "";
    const piece = view.board[selected[0]][selected[1]];
    const targets = movesByFrom.get(keyOf(selected[0], selected[1])) || [];
    const where = cellText(selected[0], selected[1]);
    if (!targets.length) return `已选中${where}的${PIECE_NAMES[piece] || "棋子"}，但现在没有可以走的落点。`;
    const spots = targets.map(move => `${coordText(move.to)}${move.capture ? "（吃子）" : ""}${move.promoted ? "（升王）" : ""}`).join("、");
    return `已选中${where}的${PIECE_NAMES[piece] || "棋子"}，可以走到：${spots}。按方向键或 Tab 选择落点，再按 Enter 或空格落子。`;
  }

  function onCellActivate(row, col) {
    if (destroyed || !insideBoard(row, col)) return;
    if ((row + col) % 2 !== 1) return;
    focusIndex = row * SIZE + col;
    if (pending) return;
    if (phase === "paused") {
      flash("对局已暂停，点“继续游戏”后再落子。");
      return;
    }
    if (view.status !== "playing" || phase !== "playing") return; // result is already announced
    if (isSpectator()) return;
    const piece = view.board[row][col];
    const side = sideOfPiece(piece);
    const key = keyOf(row, col);
    if (!myActiveTurn()) {
      if (isPvpRoom()) {
        const seat = view.next === "ai" ? 1 : 0;
        flash(`还没轮到你，等 ${seatNames()[seat]} 走完这一手。`);
      } else {
        flash("伙伴正在思考，稍等一下。");
      }
      return;
    }
    const chain = myChain();
    const moves = movesByFrom.get(key) || [];
    if (chain) {
      if (row === chain.at[0] && col === chain.at[1]) {
        selected = [row, col];
        paint();
        return;
      }
      // The clicked square is a (usually empty) destination, so its own
      // ``movesByFrom`` entry is empty: look the destination up in the chaining
      // piece's continuation list instead.
      const chainMoves = movesByFrom.get(keyOf(chain.at[0], chain.at[1])) || [];
      const step = chainMoves.find(move => move.to[0] === row && move.to[1] === col);
      if (step) {
        selected = [chain.at[0], chain.at[1]];
        submit([chain.at[0], chain.at[1]], [row, col]);
        return;
      }
      if (side === mySide() && piece !== 0) {
        flash("这枚棋子还能继续跳，先把连跳走完，不能换别的棋子。");
      } else if (side === mySide()) {
        flash("接下来只能继续跳吃，点发亮的落点把连跳走完。");
      } else if (piece !== 0) {
        flash("连跳还没走完：对方的这枚棋子不能动，先走完自己的连跳。");
      } else {
        flash("连跳还没走完：点发亮的落点继续跳吃。");
      }
      return;
    }
    if (piece !== 0 && side === mySide()) {
      if (moves.length) {
        const switching = !selected || selected[0] !== row || selected[1] !== col;
        selected = [row, col];
        clearNotice();
        paint();
        if (switching) announce(selectionAnnouncement());
      } else {
        selected = null;
        if (hasMandatoryCapture()) {
          flash("有吃子机会，必须吃子：这枚棋子现在不能动，换一枚能跳吃的棋子。");
        } else {
          flash("这枚棋子现在动不了，换一枚棋子试试。");
        }
      }
      return;
    }
    if (selected) {
      // ``moves`` above belongs to the *clicked* cell (empty when clicking a
      // destination), so look the destination up in the selected piece's own
      // move list instead.
      const selectedMoves = movesByFrom.get(keyOf(selected[0], selected[1])) || [];
      const step = selectedMoves.find(move => move.to[0] === row && move.to[1] === col);
      if (step) {
        submit(selected, [row, col]);
        return;
      }
      if (piece === 0) {
        if (hasMandatoryCapture()) flash("有吃子机会，必须吃子：点一个发亮的落点。");
        else flash("这一步走不了，点发亮的落点试试。");
        return;
      }
      flash("那是对方的棋子，不能走。");
      return;
    }
    if (piece === 0) {
      if (hasMandatoryCapture()) flash("有吃子机会，必须吃子：先选一枚能跳吃的棋子。");
      else flash("先点一枚自己的棋子选中，再点发亮的落点。");
    } else if (side !== mySide()) {
      flash("那是对方的棋子，不能走。");
    }
  }

  function focusCell(row, col) {
    if (!insideBoard(row, col)) return;
    const cell = cellAt(row, col);
    if (!cell || typeof cell.focus !== "function") return;
    focusIndex = row * SIZE + col;
    cell.focus({ preventScroll: true });
    paint();
  }

  function onBoardClick(event) {
    if (destroyed) return;
    const cell = closestCell(event.target);
    if (!cell || !board.contains(cell)) return;
    const row = Number(cell.dataset.row);
    const col = Number(cell.dataset.col);
    onCellActivate(row, col);
  }

  function onBoardFocusIn(event) {
    const cell = closestCell(event.target);
    if (!cell || !board.contains(cell)) return;
    const index = indexFromCell(cell);
    if (index < 0) return;
    focusIndex = index;
    paint();
  }

  function onBoardKeyDown(event) {
    if (destroyed || event.defaultPrevented) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const active = typeof document !== "undefined" ? document.activeElement : null;
    if (!active || !board.contains(active)) return;
    const cell = closestCell(active);
    if (!cell) return;
    if (event.repeat) return;
    // Buttons normally turn Enter / Space into click events.  Handling them
    // here (and preventing the native click) keeps keyboard activation working
    // even when the page receives synthetic key events, and guarantees the
    // same code path as a real click.  On a cell that is not actionable it
    // simply produces the same explanatory notice as a click would.
    if (event.key === "Enter" || event.key === " " || event.key === "Spacebar") {
      event.preventDefault();
      onCellActivate(Number(cell.dataset.row), Number(cell.dataset.col));
      return;
    }
    if (event.key === "Escape") {
      if (selected && !myChain()) {
        selected = null;
        clearNotice();
        paint();
        announce("已取消选择。");
        event.preventDefault();
      }
      return;
    }
    let row = Number(cell.dataset.row);
    let col = Number(cell.dataset.col);
    const direction = {
      ArrowLeft: [0, -1], ArrowRight: [0, 1], ArrowUp: [-1, 0], ArrowDown: [1, 0],
    }[event.key];
    if (!direction) return;
    // With a piece selected (or a chain locked), arrows walk through its legal
    // destinations: the diagonal target squares are not reachable by the 2-step
    // dark-square grid below, so this is the keyboard route from piece to target.
    const anchor = myChain() ? myChain().at : selected;
    if (anchor && myActiveTurn()) {
      const moveList = movesByFrom.get(keyOf(anchor[0], anchor[1])) || [];
      const targetKeys = moveList.map(move => keyOf(move.to[0], move.to[1]));
      const anchorKey = keyOf(anchor[0], anchor[1]);
      const activeKey = keyOf(row, col);
      if (moveList.length && (activeKey === anchorKey || targetKeys.includes(activeKey))) {
        const onAnchor = activeKey === anchorKey;
        const baseRow = onAnchor ? anchor[0] : row;
        const baseCol = onAnchor ? anchor[1] : col;
        let choice = moveList.find(move => {
          const dr = move.to[0] - baseRow;
          const dc = move.to[1] - baseCol;
          return (direction[0] < 0 && dr < 0) || (direction[0] > 0 && dr > 0)
            || (direction[1] < 0 && dc < 0) || (direction[1] > 0 && dc > 0);
        });
        if (!choice) {
          const current = targetKeys.indexOf(activeKey);
          choice = moveList[(current + 1) % moveList.length];
        }
        if (choice) {
          event.preventDefault();
          focusCell(choice.to[0], choice.to[1]);
          announce(`落点 ${cellText(choice.to[0], choice.to[1])}${choice.capture ? "，吃子" : ""}${choice.promoted ? "，升王" : ""}；按 Enter 或空格落子。`);
          return;
        }
      }
    }
    if (event.key === "ArrowLeft") col -= 2;
    else if (event.key === "ArrowRight") col += 2;
    else if (event.key === "ArrowUp") row -= 2;
    else if (event.key === "ArrowDown") row += 2;
    if (!insideBoard(row, col)) return;
    event.preventDefault();
    focusCell(row, col);
  }

  function typingTarget(target) {
    return Boolean(target && typeof target.closest === "function" && target.closest(
      "input, textarea, select, [contenteditable='true'], [contenteditable=''], dialog, #chat-pane"
    ));
  }

  function onDocumentKeyDown(event) {
    if (destroyed || event.defaultPrevented) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (typingTarget(event.target)) return;
    if (event.key !== "Escape") return;
    if (selected && !myChain() && !pending && root.contains(document.activeElement)) {
      selected = null;
      clearNotice();
      paint();
    }
  }

  listen(board, "click", onBoardClick);
  listen(board, "keydown", onBoardKeyDown);
  listen(board, "focusin", onBoardFocusIn);
  listen(document, "keydown", onDocumentKeyDown);

  // Re-paint on reduced-motion changes so any in-flight CSS state settles cleanly.
  let motionQuery = null;
  try {
    motionQuery = typeof globalThis.matchMedia === "function"
      ? globalThis.matchMedia("(prefers-reduced-motion: reduce)") : null;
  } catch {
    motionQuery = null;
  }
  if (motionQuery && typeof motionQuery.addEventListener === "function") {
    listen(motionQuery, "change", () => paint());
  }

  // -------------------------------------------------------------------- update
  function update(nextRoom) {
    if (destroyed) return;
    if (nextRoom && typeof nextRoom === "object") currentRoom = nextRoom;
    const nextPhase = currentRoom?.phase || "playing";
    const nextView = normalizeView(currentRoom?.view);
    const signature = stateSignature(nextPhase, nextView);
    if (lastSignature && signature !== lastSignature) {
      clearNotice();
      if (selected) announce(""); // state moved on; avoid stale selection narration
    }
    phase = nextPhase;
    view = nextView;
    lastSignature = signature;
    paint();
  }

  // ------------------------------------------------------------------ teardown
  function destroy() {
    if (destroyed) return;
    destroyed = true;
    if (noticeTimer) clearTimeout(noticeTimer);
    noticeTimer = 0;
    for (const [target, type, handler, options] of listeners) {
      target.removeEventListener(type, handler, options);
    }
    listeners.length = 0;
    selected = null;
    focusIndex = -1;
    pending = false;
    notice = "";
    if (stage.parentNode) stage.parentNode.removeChild(stage);
  }

  // First paint. ``initialized`` is kept for symmetry with sibling renderers and
  // for future animation gating (unused by CSS-only motion today).
  lastSignature = "";
  update(room);
  void initialized;
  return { update, destroy };
}

// 斗兽棋（Jungle / Animal Chess）board renderer.
//
// Rules, legality, turn resolution and the local AI all live in jungle_chess.py
// (rule version jc-1.0).  This module only draws the public projection and
// submits `{ from: [row, col], to: [row, col] }` through `api.move`.
//
// The 63 cell buttons are created once and patched on every room update, so
// keyboard focus, hover and animations survive the 1.8s state poll.  The board
// geometry below mirrors the backend: row 0 is the AI (blue) baseline at the
// top, row 8 is the human (red) baseline at the bottom, columns are A–G.
import { el } from "../ui.js";

const ROWS = 9;
const COLS = 7;
const FILES = "ABCDEFG";
const HUMAN = "human";
const AI = "ai";
const KINDS = {
  elephant: "象", lion: "狮", tiger: "虎", leopard: "豹",
  wolf: "狼", dog: "狗", cat: "猫", rat: "鼠",
};
const STATUSES = new Set(["playing", "user_won", "bot_won", "draw", "stopped"]);
const REASON_LABELS = {
  den: "踏入对方兽穴",
  capture_all: "吃光对方棋子",
  no_moves: "对方无合法走法",
  concede: "主动结束本局",
};

const keyOf = (row, col) => `${row},${col}`;
const isInt = value => typeof value === "number" && Number.isInteger(value);
const inBounds = (row, col) => isInt(row) && isInt(col) && row >= 0 && row < ROWS && col >= 0 && col < COLS;

// Static board layout (jc-1.0).  These sets mirror WATER / TRAPS / DEN in
// jungle_chess.py and are only used for drawing and accessible descriptions.
const WATER = new Set();
for (const row of [3, 4, 5]) for (const col of [1, 2, 4, 5]) WATER.add(keyOf(row, col));
const TRAP = {
  human: new Set([keyOf(8, 2), keyOf(8, 4), keyOf(7, 3)]),
  ai: new Set([keyOf(0, 2), keyOf(0, 4), keyOf(1, 3)]),
};
const DEN = { human: [8, 3], ai: [0, 3] };
const ZONE = Array.from({ length: ROWS }, (_, row) => Array.from({ length: COLS }, (_, col) => {
  const key = keyOf(row, col);
  if (row === DEN.human[0] && col === DEN.human[1]) return { type: "den", owner: HUMAN, label: "你的兽穴" };
  if (row === DEN.ai[0] && col === DEN.ai[1]) return { type: "den", owner: AI, label: "伙伴的兽穴" };
  if (TRAP.human.has(key)) return { type: "trap", owner: HUMAN, label: "你的陷阱" };
  if (TRAP.ai.has(key)) return { type: "trap", owner: AI, label: "伙伴的陷阱" };
  if (WATER.has(key)) return { type: "water", owner: "", label: "河流" };
  return { type: "land", owner: "", label: "" };
}));

function coord(row, col) {
  return `${FILES[col]}${row + 1}`;
}

function prefersReducedMotion() {
  try {
    return typeof globalThis.matchMedia === "function"
      && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

// --------------------------------------------------------------- projection
function normalizePoint(value) {
  if (Array.isArray(value) && value.length === 2 && inBounds(value[0], value[1])) return [value[0], value[1]];
  if (value && typeof value === "object" && inBounds(value.row, value.col)) return [value.row, value.col];
  return null;
}

function normalizeMove(value) {
  if (!value || typeof value !== "object") return null;
  const from = normalizePoint(value.from);
  const to = normalizePoint(value.to);
  if (!from || !to) return null;
  if (from[0] === to[0] && from[1] === to[1]) return null;
  return {
    from,
    to,
    side: value.side === AI ? AI : HUMAN,
    kind: KINDS[value.kind] ? value.kind : "",
    captured: KINDS[value.captured] ? value.captured : "",
    jump: value.jump === true,
    text: typeof value.text === "string" ? value.text : "",
  };
}

function normalizeView(value, mySide = HUMAN) {
  const source = value && typeof value === "object" ? value : {};
  const board = Array.from({ length: ROWS }, (_, row) => Array.from({ length: COLS }, (_, col) => {
    const cell = Array.isArray(source.board) && Array.isArray(source.board[row]) ? source.board[row][col] : null;
    if (cell && typeof cell === "object" && (cell.side === HUMAN || cell.side === AI) && KINDS[cell.kind]) {
      return { side: cell.side, kind: cell.kind };
    }
    return null;
  }));

  const destinations = new Map();
  if (Array.isArray(source.legal_moves)) {
    for (const item of source.legal_moves) {
      if (!item || typeof item !== "object") continue;
      const from = normalizePoint(item.from);
      const to = normalizePoint(item.to);
      if (!from || !to) continue;
      const fromKey = keyOf(from[0], from[1]);
      const toKey = keyOf(to[0], to[1]);
      // Only the viewer's own pieces may ever be selected as a source.  In a
      // PvP room the server advertises the moves of whichever seat is to move,
      // so when it is not our turn this drops the opponent's moves entirely.
      if (!board[from[0]][from[1]] || board[from[0]][from[1]].side !== mySide) continue;
      if (!destinations.has(fromKey)) destinations.set(fromKey, new Set());
      destinations.get(fromKey).add(toKey);
    }
  }

  const inTrap = new Set();
  const counts = { human: 0, ai: 0 };
  for (let row = 0; row < ROWS; row++) {
    for (let col = 0; col < COLS; col++) {
      const piece = board[row][col];
      if (!piece) continue;
      counts[piece.side] += 1;
      if (ZONE[row][col].type === "trap" && ZONE[row][col].owner !== piece.side) inTrap.add(keyOf(row, col));
    }
  }

  const history = [];
  if (Array.isArray(source.history)) {
    for (const item of source.history.slice(-6)) {
      const move = normalizeMove(item);
      if (move) history.push(move);
    }
  }
  const lastMove = normalizeMove(source.last_move) || (history.length ? history[history.length - 1] : null);
  const moveCount = isInt(source.move_count) && source.move_count >= 0 ? source.move_count : history.length;
  const status = STATUSES.has(source.status) ? source.status : "playing";
  const next = source.next === AI ? AI : HUMAN;
  const winningReason = typeof source.winning_reason === "string" && REASON_LABELS[source.winning_reason]
    ? source.winning_reason : "";

  return { board, destinations, inTrap, history, lastMove, moveCount, status, next, winningReason, counts };
}

// --------------------------------------------------------------------- render
export function render(root, room, api) {
  let currentRoom = room;
  let phase = currentRoom?.phase || "playing";
  let view = normalizeView(currentRoom?.view, mySideValue());
  let selected = "";
  let pending = false;
  let flash = "";
  let restoreFocus = false;
  let wantBoardFocus = false;
  let lastFocusedKey = "";
  let pendingFrom = "";
  let pendingTo = "";
  let submitMoveCount = -1;
  let captureLog = [];
  let captureBase = 0;
  let firstPaint = true;
  let destroyed = false;
  const listeners = [];

  function listen(target, type, handler, options) {
    target.addEventListener(type, handler, options);
    listeners.push([target, type, handler, options]);
  }

  function setText(node, text) {
    const value = String(text);
    if (node.textContent !== value) node.textContent = value;
  }

  function setAttribute(node, name, value) {
    if (node.getAttribute(name) !== value) node.setAttribute(name, value);
  }

  // ------------------------------------------------------------------ pvp info
  // A PvP room carries per-access fields from the server snapshot: pvp,
  // spectator, my_seat (0 red / 1 blue), my_turn, seats [{seat, name}].
  // Solo rooms lack them and keep the original "you vs companion" flow.
  function pvpActive() {
    return Boolean(currentRoom && (currentRoom.pvp === true || currentRoom.mode === "pvp"));
  }

  function spectatorMode() {
    return pvpActive() && currentRoom.spectator === true;
  }

  function mySeatValue() {
    if (!pvpActive() || spectatorMode()) return null;
    const seat = currentRoom.my_seat;
    return seat === 0 || seat === 1 ? seat : null;
  }

  function mySideValue() {
    if (!pvpActive()) return HUMAN;
    const seat = mySeatValue();
    return seat === 0 ? HUMAN : seat === 1 ? AI : null;
  }

  function seatName(seat) {
    const seats = currentRoom && Array.isArray(currentRoom.seats) ? currentRoom.seats : [];
    let entry = seats.find(item => item && item.seat === seat);
    if (!entry && seats[seat] && typeof seats[seat].name === "string") entry = seats[seat];
    const name = entry && typeof entry.name === "string" ? entry.name.trim() : "";
    return name || (seat === 0 ? "红方" : "蓝方");
  }

  function sideLabel(side) {
    return side === HUMAN ? "红方" : "蓝方";
  }

  // "你的狼" / "伙伴的狼" in solo; "红方的狼" / "蓝方的狼" in PvP.
  function ownerPrefix(side) {
    if (!pvpActive()) return side === HUMAN ? "你的" : "伙伴的";
    return `${sideLabel(side)}的`;
  }

  // Neutral zone names in PvP; solo keeps its original second-person labels.
  function zoneText(zone) {
    if (!zone || zone.type === "land") return "";
    if (zone.type === "water") return "河流";
    if (pvpActive()) return `${zone.owner === HUMAN ? "红方" : "蓝方"}${zone.type === "den" ? "兽穴" : "陷阱"}`;
    return zone.label;
  }

  function introText() {
    if (!pvpActive()) {
      return "你执红方先手，伙伴执蓝方后手。点自己的棋子，再点亮起的落点；先踏入对方兽穴者胜。";
    }
    const first = seatName(0);
    const second = seatName(1);
    if (spectatorMode() || mySeatValue() === null) {
      return `${first}执红方（下方）先手，${second}执蓝方（上方）后手。你正在观战，一起看这局兽林对弈。`;
    }
    if (mySideValue() === AI) {
      return `你执蓝方（上方）后手，${first}执红方（下方）先手。点自己的棋子，再点亮起的落点；先踏入对方兽穴者胜。`;
    }
    return `你执红方（下方）先手，${second}执蓝方（上方）后手。点自己的棋子，再点亮起的落点；先踏入对方兽穴者胜。`;
  }

  const isFinished = () => view.status !== "playing" || phase === "finished" || phase === "ending";
  const isPaused = () => phase === "paused" && view.status === "playing";
  const isMyTurn = () => {
    if (pvpActive()) return currentRoom.my_turn === true;
    return phase === "playing" && view.next === HUMAN;
  };
  const isPlayable = () => !destroyed && !pending && phase === "playing" && view.status === "playing"
    && !spectatorMode() && isMyTurn();

  // ------------------------------------------------------------------ DOM
  const stage = el("div", "jc-stage");
  stage.setAttribute("aria-label", "斗兽棋对局");
  const layout = el("div", "jc-layout");

  const hud = el("aside", "jc-hud");
  hud.setAttribute("aria-label", "斗兽棋对局信息");
  const heading = el("div", "jc-heading");
  const introNode = el("p", "jc-intro", "你执红方先手，伙伴执蓝方后手。点自己的棋子，再点亮起的落点；先踏入对方兽穴者胜。");
  heading.append(
    el("p", "jc-eyebrow", "斗兽棋 · JUNGLE"),
    el("h2", "jc-title", "兽林对弈"),
    introNode,
  );

  function playerCard(role) {
    const card = el("div", "jc-player");
    card.dataset.role = role;
    const swatch = el("span", `jc-swatch is-${role}`, role === HUMAN ? "红" : "蓝");
    swatch.setAttribute("aria-hidden", "true");
    const copy = el("span", "jc-player-copy");
    const title = el("span", "jc-player-title");
    const name = el("strong", "jc-player-name", role === HUMAN ? "你" : "伙伴");
    const tag = el("span", "jc-player-tag");
    title.append(name, tag);
    const sub = el("small", "jc-player-sub", role === HUMAN ? "红方 · 先手 · 下方" : "蓝方 · 后手 · 上方");
    copy.append(title, sub);
    const count = el("span", "jc-player-count");
    const countNum = el("strong", "", "8");
    count.append(countNum, el("small", "", "子"));
    card.append(swatch, copy, count);
    return { card, tag, countNum, name };
  }

  const players = el("div", "jc-players");
  players.setAttribute("aria-label", "对局双方");
  const humanCard = playerCard(HUMAN);
  const aiCard = playerCard(AI);
  players.append(humanCard.card, aiCard.card);

  const statusRow = el("div", "jc-status-row");
  const statusNode = el("p", "jc-status", "轮到你走棋。");
  statusNode.setAttribute("role", "status");
  statusNode.setAttribute("aria-live", "polite");
  const meta = el("p", "jc-meta");
  const metaNum = el("strong", "", "0");
  meta.append("步数 ", metaNum);
  statusRow.append(statusNode, meta);

  const lastNode = el("p", "jc-last", "还没落子，你先请。");
  const eatenNode = el("p", "jc-eaten");
  eatenNode.setAttribute("aria-label", "吃子记录");

  const legend = el("div", "jc-legend");
  legend.setAttribute("aria-label", "规则速览");
  for (const text of ["鼠吃象", "仅鼠入水", "狮虎跳河", "陷阱降为 0", "入穴即胜"]) {
    legend.append(el("span", "jc-chip", text));
  }

  hud.append(heading, players, statusRow, lastNode, eatenNode, legend);

  // ---- board ----------------------------------------------------------------
  const boardWrap = el("div", "jc-board-wrap");
  const shell = el("div", "jc-board-shell");
  const board = el("div", "jc-board");
  board.setAttribute("role", "group");
  board.setAttribute("aria-label", "斗兽棋棋盘：7 列 9 行，列 A 到 G 从左到右，行 1 到 9 从上到下；你执红方在下方。");

  const cells = [];
  const cellByKey = {};

  for (let row = 0; row < ROWS; row++) {
    for (let col = 0; col < COLS; col++) {
      const key = keyOf(row, col);
      const zone = ZONE[row][col];
      const button = el("button", "jc-cell");
      button.type = "button";
      button.tabIndex = -1;
      button.dataset.r = String(row);
      button.dataset.c = String(col);
      button.dataset.zone = zone.type;
      if (zone.owner) button.dataset.owner = zone.owner;
      if ((row + col) % 2 === 1) button.classList.add("is-alt");

      // Coordinates: files A–G on the top row, ranks 1–9 on the left column.
      if (row === 0) {
        const file = el("span", "jc-file", FILES[col]);
        file.setAttribute("aria-hidden", "true");
        button.append(file);
      }
      if (col === 0) {
        const rank = el("span", "jc-rank", String(row + 1));
        rank.setAttribute("aria-hidden", "true");
        button.append(rank);
      }
      if (zone.type !== "land") {
        const mark = el("span", `jc-mark is-${zone.type}`, zone.type === "water" ? "水" : zone.type === "trap" ? "陷" : "穴");
        mark.setAttribute("aria-hidden", "true");
        button.append(mark);
      }

      const cell = { row, col, key, button, piece: null, pieceCode: "" };
      cells.push(cell);
      cellByKey[key] = button;
      listen(button, "click", () => onCell(row, col));
      board.append(button);
    }
  }

  listen(board, "focusin", event => {
    const target = event.target;
    const button = target && typeof target.closest === "function" ? target.closest(".jc-cell") : null;
    if (button && board.contains(button)) {
      lastFocusedKey = keyOf(Number(button.dataset.r), Number(button.dataset.c));
      wantBoardFocus = true;
    }
  });
  listen(board, "keydown", onBoardKeydown);

  shell.append(board);
  boardWrap.append(shell);
  layout.append(hud, boardWrap);
  stage.append(layout);
  root.append(stage);

  // ------------------------------------------------------------ focus helpers
  function focusCell(key) {
    const button = cellByKey[key];
    if (!button || button.disabled || button.tabIndex < 0) return false;
    try {
      button.focus({ preventScroll: true });
    } catch {
      button.focus();
    }
    return document.activeElement === button;
  }

  function focusIsLost() {
    const active = document.activeElement;
    return !active || active === document.body || active === document.documentElement;
  }

  function restoreBoardFocus() {
    if (destroyed || pending || !isPlayable()) return;
    if (restoreFocus && view.moveCount !== submitMoveCount) {
      // The submitted move has landed in the new view: continue from its target
      // when that piece can move again, otherwise from its origin / first source.
      if (focusCell(pendingTo) || focusCell(pendingFrom)) {
        restoreFocus = false;
        return;
      }
      restoreFocus = false;
    }
    if (!wantBoardFocus || !focusIsLost()) return;
    if (restoreFocus && (focusCell(pendingTo) || focusCell(pendingFrom))) return;
    for (const cell of cells) {
      if (cell.button.tabIndex === 0 && !cell.button.disabled) {
        try {
          cell.button.focus({ preventScroll: true });
        } catch {
          cell.button.focus();
        }
        return;
      }
    }
  }

  // ------------------------------------------------------------- interactions
  function onCell(row, col) {
    if (destroyed) return;
    wantBoardFocus = true;
    const key = keyOf(row, col);
    if (!isPlayable()) return;
    const mine = mySideValue();

    if (selected) {
      const targets = view.destinations.get(selected);
      if (targets && targets.has(key)) {
        submit(selected, key);
        return;
      }
    }

    const piece = view.board[row][col];
    if (piece && piece.side === mine) {
      if (view.destinations.has(key)) {
        selected = selected === key ? "" : key;
        flash = "";
        paint();
        focusCell(key);
        return;
      }
      selected = "";
      flash = `这只${KINDS[piece.kind]}现在没有可走的落点。`;
      paint();
      return;
    }
    if (selected) {
      selected = "";
      flash = "";
      paint();
      return;
    }
    if (piece && piece.side !== mine) {
      if (pvpActive()) {
        flash = mine === null
          ? "你正在观战，不能落子。"
          : `那是${sideLabel(piece.side)}的棋子，请选自己的${sideLabel(mine)}棋子。`;
      } else {
        flash = "那是伙伴的蓝方棋子，先选自己的红方棋子。";
      }
      paint();
    }
  }

  function submit(fromKey, toKey) {
    if (!isPlayable()) return false;
    const targets = view.destinations.get(fromKey);
    if (!targets || !targets.has(toKey)) return false;
    const [fromRow, fromCol] = fromKey.split(",").map(Number);
    const [toRow, toCol] = toKey.split(",").map(Number);
    selected = "";
    flash = "";
    pending = true;
    pendingFrom = fromKey;
    pendingTo = toKey;
    submitMoveCount = view.moveCount;
    restoreFocus = true;
    paint();

    let request;
    try {
      request = api.move({ from: [fromRow, fromCol], to: [toRow, toCol] });
    } catch {
      pending = false;
      restoreFocus = false;
      flash = "这一步没能送出去，请再试一次。";
      paint();
      return false;
    }
    Promise.resolve(request).then(value => {
      if (destroyed) return;
      if (value === false) {
        restoreFocus = false;
        flash = "这一步没能送出去，请再试一次。";
        pending = false;
        paint();
      }
    }).catch(() => {
      if (destroyed) return;
      restoreFocus = false;
      flash = "这一步没能送出去，请再试一次。";
      pending = false;
      paint();
    }).finally(() => {
      if (destroyed) return;
      if (pending) {
        pending = false;
        paint();
      }
    });
    return true;
  }

  function onBoardKeydown(event) {
    if (destroyed || event.defaultPrevented) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const raw = typeof event.key === "string" ? event.key : "";
    const active = document.activeElement;
    if (!active || !board.contains(active)) return;
    const activeCell = typeof active.closest === "function" ? active.closest(".jc-cell") : null;
    if (!activeCell) return;

    if (raw === "Escape") {
      if (selected) {
        const key = selected;
        selected = "";
        flash = "";
        paint();
        focusCell(key);
        event.preventDefault();
      }
      return;
    }

    const delta = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] }[raw];
    if (!delta) return;
    event.preventDefault();
    let row = Number(activeCell.dataset.r) + delta[0];
    let col = Number(activeCell.dataset.c) + delta[1];
    while (inBounds(row, col)) {
      const button = cellByKey[keyOf(row, col)];
      if (button && !button.disabled && button.tabIndex === 0) {
        try {
          button.focus({ preventScroll: true });
        } catch {
          button.focus();
        }
        return;
      }
      row += delta[0];
      col += delta[1];
    }
  }

  // ------------------------------------------------------------------ painting
  function trackCaptures(next) {
    // Remember captures from the last six public moves so a capture stays
    // visible ("战果：你吃狼 · 伙伴吃猫") even after the companion's reply.
    if (next.moveCount === 0) {
      captureLog = [];
      captureBase = 0;
      return;
    }
    const start = next.moveCount - next.history.length;
    if (next.moveCount < captureBase) {
      captureLog = [];
      captureBase = start;
    }
    if (captureBase < start) captureBase = start;
    for (let index = Math.max(0, captureBase - start); index < next.history.length; index++) {
      const item = next.history[index];
      if (item && item.captured) {
        captureLog.push({ side: item.side, kind: item.kind, captured: item.captured });
      }
    }
    captureBase = next.moveCount;
    if (captureLog.length > 12) captureLog = captureLog.slice(-12);
  }

  function eatenLine() {
    if (!captureLog.length) return "";
    const recent = captureLog.slice(-4);
    const prefix = captureLog.length > recent.length ? "…" : "";
    const who = side => pvpActive()
      ? seatName(side === HUMAN ? 0 : 1)
      : (side === HUMAN ? "你" : "伙伴");
    return `战果：${prefix}${recent.map(item => `${who(item.side)}吃${KINDS[item.captured] || "子"}`).join(" · ")}`;
  }

  function syncPiece(cell, piece, debuffed) {
    const code = piece ? `${piece.side}:${piece.kind}` : "";
    if (code === cell.pieceCode) {
      if (cell.piece) cell.piece.classList.toggle("is-debuffed", debuffed);
      return;
    }
    const oldCode = cell.pieceCode;
    cell.pieceCode = code;
    if (cell.piece) {
      cell.piece.remove();
      cell.piece = null;
    }
    if (!piece) return;
    const node = el("span", `jc-piece is-${piece.side}${debuffed ? " is-debuffed" : ""}`);
    node.setAttribute("aria-hidden", "true");
    node.append(el("span", "jc-piece-char", KINDS[piece.kind]));
    if (!firstPaint && code !== oldCode && !prefersReducedMotion()) {
      node.classList.add("is-arriving");
      node.addEventListener("animationend", () => node.classList.remove("is-arriving"), { once: true });
    }
    cell.button.append(node);
    cell.piece = node;
  }

  function lastPathKeys(last) {
    const keys = new Set();
    if (!last || !last.jump) return keys;
    const [fromRow, fromCol] = last.from;
    const [toRow, toCol] = last.to;
    const dr = Math.sign(toRow - fromRow);
    const dc = Math.sign(toCol - fromCol);
    if ((dr !== 0) === (dc !== 0) || (dr === 0 && dc === 0)) return keys;
    let row = fromRow + dr;
    let col = fromCol + dc;
    for (let guard = 0; guard < ROWS + COLS && (row !== toRow || col !== toCol); guard++) {
      if (inBounds(row, col) && ZONE[row][col].type === "water") keys.add(keyOf(row, col));
      row += dr;
      col += dc;
    }
    return keys;
  }

  // PvP status copy never mentions the companion AI and never tells the
  // viewer they won/lost; the server's result bar handles the final verdict.
  function pvpStatusInfo() {
    const first = seatName(0);
    const second = seatName(1);
    if (view.status === "user_won") return { tone: "win", text: `${first}（红方）赢了这局。${reasonSuffix()}` };
    if (view.status === "bot_won") return { tone: "loss", text: `${second}（蓝方）赢了这局。${reasonSuffix()}` };
    if (view.status === "draw") return { tone: "draw", text: "这局和棋。" };
    if (view.status === "stopped") return { tone: "stopped", text: "这局先收在这里。" };
    if (isFinished()) return { tone: "done", text: "本局已结束。" };
    if (isPaused()) return { tone: "paused", text: "对局已暂停，点“继续游戏”接着下。" };
    if (pending) return { tone: "pending", text: "正在落子……" };
    const turnSide = view.next === AI ? AI : HUMAN;
    const turnActor = turnSide === HUMAN ? `${first}（红方）` : `${second}（蓝方）`;
    const mine = mySideValue();
    if (spectatorMode() || mine === null) {
      return { tone: "idle", text: `观战中 · 轮到 ${turnActor}落子。` };
    }
    if (turnSide === mine && currentRoom.my_turn === true) {
      return { tone: "playing", text: "轮到你落子：点自己的棋子，再点亮起的落点。" };
    }
    if (turnSide === mine) {
      // The server's my_turn flag is authoritative: without it we only watch.
      return { tone: "idle", text: "等待下一步。" };
    }
    return { tone: "idle", text: `等待 ${turnSide === HUMAN ? first : second} 落子…` };
  }

  function statusInfo(playable) {
    if (pvpActive()) return pvpStatusInfo();
    if (view.status === "user_won") return { tone: "win", text: `你赢了！${reasonSuffix()}` };
    if (view.status === "bot_won") return { tone: "loss", text: `伙伴赢了这局。${reasonSuffix()}` };
    if (view.status === "draw") return { tone: "draw", text: "这局和棋。" };
    if (view.status === "stopped") return { tone: "stopped", text: "这局先收在这里。" };
    if (isFinished()) return { tone: "done", text: "本局已结束。" };
    if (isPaused()) return { tone: "paused", text: "对局已暂停，点“继续游戏”接着下。" };
    if (pending) return { tone: "pending", text: "正在落子……" };
    if (view.next === AI) return { tone: "thinking", text: "伙伴正在思考下一步…" };
    if (playable) return { tone: "playing", text: "轮到你了：点自己的棋子，再点亮起的落点。" };
    return { tone: "idle", text: "等待下一步。" };
  }

  function reasonSuffix() {
    const label = REASON_LABELS[view.winningReason];
    return label ? ` · ${label}` : "";
  }

  function lastLine() {
    if (flash) return flash;
    const last = view.lastMove;
    if (pvpActive()) {
      if (!last) {
        return view.moveCount > 0 ? "最近一手已记录。" : `${seatName(0)} 执红方先手，还没落子。`;
      }
      const who = last.side === AI ? `${seatName(1)}（蓝方）` : `${seatName(0)}（红方）`;
      const kind = last.kind ? KINDS[last.kind] : "棋子";
      let text = `最近一手：${who}的${kind} ${coord(last.from[0], last.from[1])} → ${coord(last.to[0], last.to[1])}`;
      if (last.captured) text += ` · 吃${KINDS[last.captured]}`;
      if (last.jump) text += " · 跳河";
      return text;
    }
    if (!last) return view.moveCount > 0 ? "最近一手已记录。" : "还没落子，你先请。";
    const who = last.side === AI ? "伙伴" : "你";
    const kind = last.kind ? KINDS[last.kind] : "棋子";
    let text = `最近一手：${who}的${kind} ${coord(last.from[0], last.from[1])} → ${coord(last.to[0], last.to[1])}`;
    if (last.captured) text += ` · 吃${KINDS[last.captured]}`;
    if (last.jump) text += " · 跳河";
    return text;
  }

  function cellDescription(cell, isTarget, isCapture, isJump, lastFrom, lastTo) {
    const { row, col, key } = cell;
    const zone = ZONE[row][col];
    const piece = view.board[row][col];
    const parts = [coord(row, col)];
    if (zone.type !== "land") parts.push(zoneText(zone));
    if (piece) parts.push(`${ownerPrefix(piece.side)}${KINDS[piece.kind]}`);
    else parts.push("空位");
    if (piece && view.inTrap.has(key)) parts.push("踩在对方陷阱中，等级视为 0");
    if (selected === key) parts.push("已选中");
    if (isTarget) {
      let text = isCapture ? `可吃掉${ownerPrefix(piece.side)}${KINDS[piece.kind]}` : "可走到这里";
      if (isJump) text += "，跳河";
      parts.push(text);
    }
    if (key === lastFrom) parts.push("最近一手的起点");
    if (key === lastTo) parts.push("最近一手的落点");
    return parts.join("，");
  }

  function paint() {
    if (destroyed) return;
    const pvp = pvpActive();
    const spectator = spectatorMode();
    const mine = mySideValue();
    const playable = isPlayable();
    if (selected && (!playable || !view.destinations.has(selected))) selected = "";
    const selectedTargets = selected ? view.destinations.get(selected) || null : null;
    const selectedRow = selected ? Number(selected.split(",")[0]) : -1;
    const selectedCol = selected ? Number(selected.split(",")[1]) : -1;
    const last = view.lastMove;
    const lastFrom = last ? keyOf(last.from[0], last.from[1]) : "";
    const lastTo = last ? keyOf(last.to[0], last.to[1]) : "";
    const lastPath = lastPathKeys(last);

    for (const cell of cells) {
      const { row, col, key, button } = cell;
      const piece = view.board[row][col];
      const debuffed = Boolean(piece) && view.inTrap.has(key);
      const isTarget = Boolean(selectedTargets && selectedTargets.has(key));
      const isCapture = isTarget && Boolean(piece && mine !== null && piece.side !== mine);
      const isJump = isTarget && (Math.abs(row - selectedRow) + Math.abs(col - selectedCol) > 1);
      const isSource = playable && Boolean(piece && piece.side === mine) && view.destinations.has(key);
      const isSelected = selected === key;
      const enabled = playable && (isSource || isTarget);

      button.classList.toggle("is-selected", isSelected);
      button.classList.toggle("is-target", isTarget);
      button.classList.toggle("is-capture-target", isCapture);
      button.classList.toggle("is-jump-target", isJump);
      button.classList.toggle("is-last-from", key === lastFrom);
      button.classList.toggle("is-last-to", key === lastTo);
      button.classList.toggle("is-last-path", lastPath.has(key));
      button.classList.toggle("is-debuffed", debuffed);
      button.classList.toggle("is-source", isSource);
      button.classList.toggle("has-piece", Boolean(piece));

      if (button.disabled === enabled) button.disabled = !enabled;
      button.dataset.gameDisabled = String(!enabled);
      button.tabIndex = enabled ? 0 : -1;

      const canSelect = playable && Boolean(piece && piece.side === mine) && view.destinations.has(key);
      if (canSelect) setAttribute(button, "aria-pressed", String(isSelected));
      else button.removeAttribute("aria-pressed");

      syncPiece(cell, piece, debuffed);

      const label = cellDescription(cell, isTarget, isCapture, isJump, lastFrom, lastTo);
      if (button.getAttribute("aria-label") !== label) button.setAttribute("aria-label", label);
    }

    // --------------------------------------------------------------- HUD text
    const info = statusInfo(playable);
    setText(statusNode, info.text);
    if (statusNode.dataset.tone !== info.tone) statusNode.dataset.tone = info.tone;
    setText(metaNum, String(view.moveCount));
    setText(lastNode, lastLine());
    lastNode.classList.toggle("is-flash", Boolean(flash));
    lastNode.classList.toggle("has-capture", Boolean(view.lastMove && view.lastMove.captured));
    setText(eatenNode, eatenLine());

    // PvP labels: seat names (never "你/伙伴"), grammar of the current viewer.
    setText(introNode, introText());
    setText(humanCard.name, pvp ? seatName(0) : "你");
    setText(aiCard.name, pvp ? seatName(1) : "伙伴");
    setAttribute(board, "aria-label", pvp
      ? "斗兽棋棋盘：7 列 9 行，列 A 到 G 从左到右，行 1 到 9 从上到下；"
        + (spectator ? "观战中。" : mine === AI ? "你执蓝方在上方。" : "你执红方在下方。")
      : "斗兽棋棋盘：7 列 9 行，列 A 到 G 从左到右，行 1 到 9 从上到下；你执红方在下方。");

    const playing = view.status === "playing" && !isFinished() && !isPaused();
    const turnSide = view.next === AI ? AI : HUMAN;
    let humanTag = "";
    let aiTag = "";
    if (pvp) {
      // Never "思考中": there is no local AI in a PvP room.
      if (playing) {
        if (pending) {
          if (mine === AI) aiTag = "落子中";
          else humanTag = "落子中";
        } else if (spectator || mine === null) {
          if (turnSide === HUMAN) humanTag = "走棋中";
          else aiTag = "走棋中";
        } else if (mine === HUMAN) {
          if (turnSide === HUMAN) humanTag = "该你了";
          else { humanTag = "等待"; aiTag = "走棋中"; }
        } else {
          if (turnSide === AI) aiTag = "该你了";
          else { aiTag = "等待"; humanTag = "走棋中"; }
        }
      } else if (view.status === "user_won") { humanTag = "胜"; aiTag = "负"; }
      else if (view.status === "bot_won") { aiTag = "胜"; humanTag = "负"; }
      else if (view.status === "draw") { humanTag = "和"; aiTag = "和"; }
    } else {
      if (playing) {
        if (pending) humanTag = "落子中";
        else if (view.next === HUMAN) humanTag = "该你了";
        else aiTag = "思考中";
      } else if (view.status === "user_won") humanTag = "胜";
      else if (view.status === "bot_won") aiTag = "胜";
    }

    setText(humanCard.tag, humanTag);
    setText(aiCard.tag, aiTag);
    setText(humanCard.countNum, String(view.counts.human));
    setText(aiCard.countNum, String(view.counts.ai));
    if (pvp) {
      humanCard.card.classList.toggle("is-turn", playing && turnSide === HUMAN);
      aiCard.card.classList.toggle("is-turn", playing && turnSide === AI);
    } else {
      humanCard.card.classList.toggle("is-turn", playing && !pending && view.next === HUMAN);
      aiCard.card.classList.toggle("is-turn", playing && view.next === AI);
    }
    humanCard.card.classList.toggle("is-winner", view.status === "user_won");
    aiCard.card.classList.toggle("is-winner", view.status === "bot_won");
    humanCard.card.classList.toggle("is-loser", view.status === "bot_won");
    aiCard.card.classList.toggle("is-loser", view.status === "user_won");

    const waiting = pvp && playing && !pending && !spectator && mine !== null && turnSide !== mine;
    const myTurnNow = pvp
      ? playing && !pending && !spectator && mine !== null && turnSide === mine && currentRoom.my_turn === true
      : playing && !pending && view.next === HUMAN;
    board.setAttribute("aria-busy", String(pending || (!pvp && playing && view.next === AI)));
    stage.dataset.phase = phase;
    stage.dataset.status = view.status;
    stage.dataset.turn = view.next;
    stage.dataset.pending = String(pending);
    stage.dataset.pvp = String(pvp);
    stage.dataset.spectator = String(spectator);
    stage.dataset.mySide = mine || "";
    stage.dataset.myTurn = String(myTurnNow);
    stage.classList.toggle("is-pending", pending);
    stage.classList.toggle("is-finished", isFinished());
    stage.classList.toggle("is-paused", isPaused());
    stage.classList.toggle("is-opponent-turn", pvp ? waiting : (playing && view.next === AI));
    stage.classList.toggle("is-your-turn", myTurnNow);

    firstPaint = false;
    restoreBoardFocus();
  }

  function update(nextRoom) {
    if (destroyed) return;
    const previous = view;
    currentRoom = nextRoom || currentRoom;
    phase = currentRoom?.phase || "playing";
    view = normalizeView(currentRoom?.view, mySideValue());
    trackCaptures(view);
    if (view.moveCount !== previous.moveCount || view.next !== previous.next || view.status !== previous.status) {
      selected = "";
      flash = "";
    }
    if (view.moveCount !== previous.moveCount) restoreFocus = restoreFocus || Boolean(pendingFrom);
    paint();
  }

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    for (const [target, type, handler, options] of listeners) target.removeEventListener(type, handler, options);
    listeners.length = 0;
    selected = "";
    pending = false;
    restoreFocus = false;
    flash = "";
  }

  captureBase = Math.max(0, view.moveCount - view.history.length);
  trackCaptures(view);
  paint();
  return { update, destroy };
}

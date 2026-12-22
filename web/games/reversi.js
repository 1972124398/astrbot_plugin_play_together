// 黑白棋（Reversi / Othello）board renderer.  Rules, flipping, automatic
// passes and the local AI all live on the server; this module only draws the
// public projection and submits `{ row, col }` through `api.move`.
//
// The 8x8 grid, every disc (with its two faces) and all markers are built once
// at mount time.  Updates are diff-patched: only cells whose piece actually
// changed are touched, so keyboard focus and in-flight flip animations survive
// the room's periodic state polls.  A flip / placement animation only runs
// when the new view is provably exactly one legal move ahead of the old one.
import { el } from "../ui.js";

const SIZE = 8;
const HUMAN = 1;
const AI = 2;
const STATUSES = new Set(["playing", "user_won", "bot_won", "draw", "stopped"]);

const integer = value => typeof value === "number" && Number.isInteger(value);
const keyOf = (row, col) => `${row},${col}`;
const cellName = (row, col) => `第 ${row + 1} 行第 ${col + 1} 列`;

function prefersReducedMotion() {
  try {
    return typeof globalThis.matchMedia === "function"
      && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

function emptyBoard() {
  return Array.from({ length: SIZE }, () => Array(SIZE).fill(0));
}

function normalizeBoard(value) {
  const board = emptyBoard();
  if (!Array.isArray(value)) return board;
  for (let row = 0; row < SIZE; row++) {
    const source = value[row];
    if (!Array.isArray(source)) continue;
    for (let col = 0; col < SIZE; col++) {
      const piece = source[col];
      if (piece === HUMAN || piece === AI) board[row][col] = piece;
    }
  }
  return board;
}

function normalizeCell(value) {
  if (!value || typeof value !== "object") return null;
  const { row, col } = value;
  if (!integer(row) || row < 0 || row >= SIZE || !integer(col) || col < 0 || col >= SIZE) return null;
  return { row, col };
}

function normalizeCells(value) {
  const cells = [];
  const seen = new Set();
  if (!Array.isArray(value)) return cells;
  for (const item of value) {
    let cell = normalizeCell(item);
    if (!cell && Array.isArray(item) && item.length === 2) cell = normalizeCell({ row: item[0], col: item[1] });
    if (!cell) continue;
    const key = keyOf(cell.row, cell.col);
    if (seen.has(key)) continue;
    seen.add(key);
    cells.push(cell);
  }
  return cells;
}

function normalizeLast(value) {
  if (!value || typeof value !== "object") return null;
  const { player } = value;
  if (!integer(player) || (player !== HUMAN && player !== AI)) return null;
  const cell = normalizeCell(value);
  if (!cell) return null;
  const flipped = normalizeCells(value.flipped);
  return { player, row: cell.row, col: cell.col, flipped };
}

function normalizeView(value) {
  const source = value && typeof value === "object" ? value : {};
  const board = normalizeBoard(source.board);
  const status = STATUSES.has(source.status) ? source.status : "playing";
  const next = source.next === "ai" ? "ai" : "human";
  const legal = normalizeCells(source.legal_moves).filter(cell => board[cell.row][cell.col] === 0);
  const last = normalizeLast(source.last_move);
  if (last && board[last.row][last.col] !== last.player) {
    // A last-move marker must always point at a stone that is actually there.
    // Keep the coordinate, but drop bogus flip metadata.
    last.flipped = last.flipped.filter(cell => board[cell.row][cell.col] === last.player);
  }
  let moveCount = integer(source.move_count) && source.move_count >= 0 ? source.move_count : -1;
  if (moveCount < 0) {
    let stones = 0;
    for (const row of board) for (const piece of row) if (piece) stones++;
    moveCount = Math.max(0, stones - 4);
  }
  const counts = { black: 0, white: 0 };
  for (const row of board) {
    for (const piece of row) {
      if (piece === HUMAN) counts.black++;
      else if (piece === AI) counts.white++;
    }
  }
  const lastPass = source.last_pass === "human" || source.last_pass === "ai" ? source.last_pass : null;
  return { board, status, next, legal, last, moveCount, counts, lastPass };
}

// Is `next` provably exactly one legal stone placement after `previous`?
// This guards the animation so a reconnect, restart or skipped poll never
// plays a flip effect, and a poll with an unchanged board never repeats one.
function detectSingleMove(previous, next) {
  if (!previous || previous.status !== "playing") return null;
  if (next.moveCount !== previous.moveCount + 1) return null;
  const last = next.last;
  if (!last) return null;
  if (previous.next !== (last.player === HUMAN ? "human" : "ai")) return null;
  const { row, col } = last;
  if (previous.board[row][col] !== 0 || next.board[row][col] !== last.player) return null;
  const expected = new Set([keyOf(row, col)]);
  for (const cell of last.flipped) expected.add(keyOf(cell.row, cell.col));
  if (last.flipped.length !== expected.size - 1) return null;
  const changed = [];
  for (let r = 0; r < SIZE; r++) {
    for (let c = 0; c < SIZE; c++) {
      if (previous.board[r][c] !== next.board[r][c]) changed.push(keyOf(r, c));
    }
  }
  if (changed.length !== expected.size) return null;
  for (const key of changed) if (!expected.has(key)) return null;
  const opponent = last.player === HUMAN ? AI : HUMAN;
  for (const cell of last.flipped) {
    if (previous.board[cell.row][cell.col] !== opponent) return null;
    if (next.board[cell.row][cell.col] !== last.player) return null;
  }
  return { row, col, player: last.player, flipped: last.flipped };
}

export function render(root, room, api) {
  let currentRoom = room;
  let phase = room?.phase || "playing";
  let view = normalizeView(room?.view);
  let initialized = false;
  let destroyed = false;
  let pending = false;
  let previewIndex = -1;
  let cursorIndex = -1;
  let focusPending = false;
  let keyboardIntent = false;
  let legalSet = new Set();
  const listeners = [];
  const discAnims = new Map();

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

  // -------------------------------------------------------------------- DOM
  const stage = el("div", "rv-stage");
  stage.setAttribute("aria-label", "黑白棋对局");
  const layout = el("div", "rv-layout");

  const side = el("aside", "rv-side");
  side.setAttribute("aria-label", "黑白棋对局信息");
  const eyebrow = el("p", "rv-eyebrow", "黑白棋 · Reversi");
  const title = el("h2", "rv-title", "落子翻转，步步为营");
  const intro = el("p", "rv-intro",
    "你执黑子先手，伙伴执白子后手。在 8×8 棋盘上夹住并翻转对方棋子；角位最稳，落子前先看看会不会把角让给对手。");
  const SOLO_INTRO = intro.textContent;

  const banner = el("p", "rv-banner");
  banner.setAttribute("aria-hidden", "true");
  banner.hidden = true;

  function playerCard(role, name, piece, order, swatchClass) {
    const item = el("div", "rv-player");
    item.dataset.role = role;
    const swatch = el("span", `rv-swatch ${swatchClass}`);
    swatch.setAttribute("aria-hidden", "true");
    const copy = el("span", "rv-player-copy");
    const nameRow = el("span", "rv-player-name");
    const strong = el("strong", "", name);
    const tag = el("span", "rv-player-tag");
    nameRow.append(strong, tag);
    const small = el("small", "", `${piece} · ${order}`);
    copy.append(nameRow, small);
    const score = el("span", "rv-score");
    const number = el("strong", "", "0");
    const unit = el("small", "", "枚");
    score.append(number, unit);
    item.append(swatch, copy, score);
    return { item, tag, number, name: strong };
  }

  const players = el("div", "rv-players");
  players.setAttribute("aria-label", "对局双方");
  const humanCard = playerCard("human", "你", "黑子", "先手", "is-black");
  const aiCard = playerCard("ai", "伙伴", "白子", "后手", "is-white");
  players.append(humanCard.item, aiCard.item);

  const statusRow = el("div", "rv-status-row");
  const status = el("p", "rv-status", "轮到你落子。");
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  const meta = el("p", "rv-meta");
  const moveCountValue = el("strong", "", "0");
  meta.append("已落 ", moveCountValue, " 手");
  statusRow.append(status, meta);

  const lastNote = el("p", "rv-last", "中央四子已摆好，你先请。");
  const tip = el("p", "rv-tip", "点击带金环的空位落子；方向键移动，Enter 落子，Tab 在可落点间切换。");

  side.append(eyebrow, title, intro, banner, players, statusRow, lastNote, tip);

  // ---- board ---------------------------------------------------------------
  const boardWrap = el("div", "rv-board-wrap");
  const frame = el("div", "rv-board-frame");
  const board = el("div", "rv-board");
  board.setAttribute("role", "group");
  board.setAttribute("aria-label", "黑白棋棋盘，8 行 8 列；方向键移动焦点，Enter 落子");
  const cells = [];
  const discs = [];
  for (let row = 0; row < SIZE; row++) {
    for (let col = 0; col < SIZE; col++) {
      const cell = el("button", "rv-cell");
      cell.type = "button";
      cell.dataset.row = String(row);
      cell.dataset.col = String(col);
      cell.dataset.piece = "0";
      cell.dataset.shade = String((row + col) % 2);
      cell.dataset.gameDisabled = "true";
      cell.disabled = true;
      const disc = el("span", "rv-disc");
      disc.setAttribute("aria-hidden", "true");
      const black = el("span", "rv-face rv-face-black");
      const white = el("span", "rv-face rv-face-white");
      disc.append(black, white);
      cell.append(disc);
      cells.push(cell);
      discs.push(disc);
      board.append(cell);
    }
  }
  frame.append(board);
  boardWrap.append(frame);
  layout.append(side, boardWrap);
  stage.append(layout);
  root.append(stage);

  // ----------------------------------------------------------------- helpers
  function closestCell(target) {
    return target && typeof target.closest === "function" ? target.closest(".rv-cell") : null;
  }

  function indexFromCell(cell) {
    if (!cell) return -1;
    const row = Number(cell.dataset.row);
    const col = Number(cell.dataset.col);
    if (!integer(row) || !integer(col) || row < 0 || row >= SIZE || col < 0 || col >= SIZE) return -1;
    return row * SIZE + col;
  }

  function canPlayIndex(index) {
    if (destroyed || pending) return false;
    if (!myTurnNow()) return false;
    if (isPvpRoom() && pvpSpectator()) return false;
    if (!integer(index) || index < 0 || index >= SIZE * SIZE) return false;
    if (!legalSet.has(index)) return false;
    const row = Math.floor(index / SIZE);
    const col = index % SIZE;
    return view.board[row][col] === 0;
  }

  // ------------------------------------------------------------------ PvP
  // Solo rooms keep their original "human vs companion" presentation.  In a
  // PvP room the server tells each viewer which seat they hold (or that they
  // are a read-only spectator) and whether it is their turn; the board only
  // becomes interactive on the viewer's own turn.
  function isPvpRoom() {
    return Boolean(currentRoom) && (currentRoom.pvp === true || currentRoom.mode === "pvp");
  }

  function pvpMySeat() {
    const seat = currentRoom?.my_seat;
    return integer(seat) && (seat === 0 || seat === 1) ? seat : null;
  }

  function pvpSpectator() {
    if (!isPvpRoom()) return false;
    if (currentRoom?.spectator === true) return true;
    return pvpMySeat() === null;
  }

  function seatNames() {
    const fallback = ["玩家 1", "玩家 2"];
    const names = fallback.slice();
    const seats = Array.isArray(currentRoom?.seats) ? currentRoom.seats : [];
    for (const entry of seats) {
      if (!entry || typeof entry !== "object") continue;
      const seat = entry.seat;
      if (!integer(seat) || seat < 0 || seat > 1) continue;
      if (typeof entry.name === "string" && entry.name.trim()) names[seat] = entry.name.trim();
    }
    // ``view.seat_names`` is only a fallback for older snapshots that omit
    // ``room.seats``; seat names from ``room.seats`` always win.
    const viewNames = currentRoom?.view && Array.isArray(currentRoom.view.seat_names)
      ? currentRoom.view.seat_names : null;
    if (viewNames) {
      for (let index = 0; index < 2; index++) {
        if (names[index] === fallback[index] && typeof viewNames[index] === "string" && viewNames[index].trim()) {
          names[index] = viewNames[index].trim();
        }
      }
    }
    return names;
  }

  // PvP: trust the server's ``room.my_turn`` (false when not playing or when
  // the viewer is a spectator).  Solo: unchanged existing rule.
  function myTurnNow() {
    if (isPvpRoom()) {
      if (phase !== "playing" || view.status !== "playing" || pvpSpectator()) return false;
      if (currentRoom && typeof currentRoom.my_turn === "boolean") return currentRoom.my_turn;
      const seat = pvpMySeat();
      return seat !== null && seat === (view.next === "human" ? 0 : 1);
    }
    return phase === "playing" && view.status === "playing" && view.next === "human";
  }

  function reducedMotionNow() {
    return prefersReducedMotion();
  }

  function cancelDiscAnimation(index) {
    const animation = discAnims.get(index);
    if (!animation) return;
    discAnims.delete(index);
    try {
      animation.cancel();
    } catch {
      // A finished or already-cancelled animation is harmless to ignore.
    }
  }

  function cancelAllAnimations() {
    for (const index of Array.from(discAnims.keys())) cancelDiscAnimation(index);
  }

  function trackAnimation(index, animation) {
    discAnims.set(index, animation);
    const cleanup = () => {
      if (discAnims.get(index) === animation) discAnims.delete(index);
    };
    if (animation.finished && typeof animation.finished.then === "function") {
      animation.finished.then(cleanup, cleanup);
    } else {
      setTimeout(cleanup, 1200);
    }
  }

  function playPlacement(index, player) {
    const disc = discs[index];
    if (!disc || typeof disc.animate !== "function") return;
    cancelDiscAnimation(index);
    const from = player === HUMAN ? 180 : 0;
    const to = player === HUMAN ? 0 : 180;
    const mid = from + (to - from) * 0.56;
    const overshoot = to + (player === HUMAN ? 13 : -13);
    const frames = [
      { transform: `rotateY(${from}deg) scale(0.24)`, opacity: 0, filter: "brightness(1.18)" },
      { transform: `rotateY(${mid}deg) scale(0.95)`, opacity: 1, filter: "brightness(1.14)", offset: 0.5 },
      { transform: `rotateY(${overshoot}deg) scale(1.08)`, opacity: 1, filter: "brightness(1.04)", offset: 0.83 },
      { transform: `rotateY(${to}deg) scale(1)`, opacity: 1, filter: "brightness(1)" },
    ];
    const animation = disc.animate(frames, {
      duration: 460,
      easing: "cubic-bezier(0.22, 0.72, 0.28, 1)",
      fill: "backwards",
    });
    trackAnimation(index, animation);
  }

  function playFlip(index, order) {
    const disc = discs[index];
    if (!disc || typeof disc.animate !== "function") return;
    const row = Math.floor(index / SIZE);
    const col = index % SIZE;
    const finalPlayer = view.board[row][col];
    const to = finalPlayer === HUMAN ? 0 : 180;
    const from = to === 0 ? 180 : 0;
    cancelDiscAnimation(index);
    const frames = [
      { transform: `rotateY(${from}deg) scale(1)`, filter: "brightness(1)" },
      { transform: `rotateY(${from + (to - from) * 0.5}deg) scale(1.17)`, filter: "brightness(1.24)", offset: 0.5 },
      { transform: `rotateY(${to}deg) scale(1)`, filter: "brightness(1)" },
    ];
    const animation = disc.animate(frames, {
      duration: 430,
      delay: 120 + order * 55,
      easing: "cubic-bezier(0.37, 0.06, 0.3, 1)",
      fill: "backwards",
    });
    trackAnimation(index, animation);
  }

  // ----------------------------------------------------------------- state
  function applyBoard(animateInfo) {
    const animate = Boolean(animateInfo) && !reducedMotionNow();
    const placedKey = animate ? keyOf(animateInfo.row, animateInfo.col) : "";
    const flipOrder = new Map();
    if (animate) animateInfo.flipped.forEach((cell, order) => flipOrder.set(keyOf(cell.row, cell.col), order));
    const pendingFlips = new Set();
    let placedIndex = -1;

    for (let row = 0; row < SIZE; row++) {
      for (let col = 0; col < SIZE; col++) {
        const index = row * SIZE + col;
        const cell = cells[index];
        const piece = view.board[row][col];
        if (Number(cell.dataset.piece || "0") === piece) continue;
        cell.dataset.piece = String(piece);
        const key = keyOf(row, col);
        if (piece === 0) {
          cancelDiscAnimation(index);
          continue;
        }
        if (animate && key === placedKey) {
          cancelDiscAnimation(index);
          placedIndex = index;
        } else if (animate && flipOrder.has(key)) {
          cancelDiscAnimation(index);
          pendingFlips.add(key);
        } else {
          // Board jumped without a provably single legal move: snap instantly.
          cancelDiscAnimation(index);
        }
      }
    }

    if (animate) {
      if (placedIndex >= 0) playPlacement(placedIndex, animateInfo.player);
      for (let order = 0; order < animateInfo.flipped.length; order++) {
        const cell = animateInfo.flipped[order];
        const key = keyOf(cell.row, cell.col);
        if (pendingFlips.has(key)) playFlip(cell.row * SIZE + cell.col, order);
      }
    }
  }

  function statusLine(playable) {
    if (phase === "paused") return "对局已暂停，点“继续游戏”接着下。";
    if (phase === "finished" || view.status !== "playing") {
      if (isPvpRoom()) {
        const names = seatNames();
        if (view.status === "user_won") return `黑子 ${view.counts.black} 比白子 ${view.counts.white}，${names[0]} 获胜。`;
        if (view.status === "bot_won") return `白子 ${view.counts.white} 比黑子 ${view.counts.black}，${names[1]} 获胜。`;
        if (view.status === "draw") return `双方各 ${view.counts.black} 枚，和棋。`;
        if (view.status === "stopped") return "这局先收在这里，想再玩就点“再来一局”。";
        return "这局已经结束。";
      }
      if (view.status === "user_won") return `黑子 ${view.counts.black} 比白子 ${view.counts.white}，你赢了！`;
      if (view.status === "bot_won") return `白子 ${view.counts.white} 比黑子 ${view.counts.black}，伙伴赢了。`;
      if (view.status === "draw") return `双方各 ${view.counts.black} 枚，和棋。`;
      if (view.status === "stopped") return "这局先收在这里，想再玩就点“再来一局”。";
      return "这局已经结束。";
    }
    if (pending) return "正在落子……";
    if (isPvpRoom()) {
      const names = seatNames();
      const spectator = pvpSpectator();
      const mySeat = pvpMySeat();
      const nextSeat = view.next === "human" ? 0 : 1;
      const nextName = names[nextSeat];
      const otherName = mySeat === null ? "" : names[mySeat === 0 ? 1 : 0];
      const passedSeat = view.lastPass === "human" ? 0 : view.lastPass === "ai" ? 1 : null;
      const passedName = passedSeat === null ? "" : names[passedSeat];
      if (spectator) {
        if (passedSeat !== null && passedSeat !== nextSeat) {
          return `观战中 · ${passedName}没有合法落点，已自动跳过；轮到 ${nextName} 落子。`;
        }
        return `观战中 · 轮到 ${nextName} 落子。`;
      }
      if (myTurnNow()) {
        if (passedSeat !== null && passedSeat !== mySeat) {
          return `${passedName}没有合法落点，已自动跳过；轮到你落子。`;
        }
        if (!playable) return "现在还不能落子。";
        return "轮到你落子。";
      }
      if (passedSeat !== null && passedSeat === mySeat) {
        return `你没有合法落点，已自动跳过；等待 ${otherName} 落子…`;
      }
      return `等待 ${otherName} 落子…`;
    }
    if (view.next === "ai") {
      if (view.lastPass === "human") return "你没有合法落点，已自动跳过；伙伴继续落子……";
      return "伙伴正在思考下一步……";
    }
    if (view.lastPass === "ai") return "伙伴没有合法落点，已自动跳过；轮到你继续落子。";
    if (!playable) return "现在还不能落子。";
    return "轮到你落子。";
  }

  function statusTone() {
    if (phase === "paused") return "paused";
    if (phase === "finished" || view.status !== "playing") return "result";
    if (pending) return "pending";
    if (isPvpRoom()) {
      if (pvpSpectator()) return "spectating";
      return myTurnNow() ? "playing" : "waiting";
    }
    if (view.next === "ai") return "thinking";
    return "playing";
  }

  function cellLabel(row, col, piece, enabled, isLast) {
    const where = cellName(row, col);
    const pvp = isPvpRoom();
    const names = pvp ? seatNames() : null;
    const owner = piece === HUMAN
      ? (pvp ? `${names[0]}的黑子` : "你的黑子")
      : piece === AI
        ? (pvp ? `${names[1]}的白子` : "伙伴的白子")
        : "空位";
    const marks = [];
    if (isLast) {
      marks.push("最后一手");
      if (view.last && view.last.flipped.length) marks.push(`翻转 ${view.last.flipped.length} 枚`);
    }
    const suffix = marks.length ? `，${marks.join("，")}` : "";
    if (enabled) return `${where}，空位${suffix}，可以落子；按 Enter 落子`;
    if (piece === 0 && !(phase === "finished" || view.status !== "playing")) {
      return `${where}，空位${suffix}，现在不能落子`;
    }
    return `${where}，${owner}${suffix}`;
  }

  function bannerInfo() {
    if (isPvpRoom()) {
      const names = seatNames();
      if (view.status === "user_won") {
        return { text: `黑子 ${view.counts.black} : ${view.counts.white} 白子 · ${names[0]} 获胜`, status: "user_won", role: "none" };
      }
      if (view.status === "bot_won") {
        return { text: `白子 ${view.counts.white} : ${view.counts.black} 黑子 · ${names[1]} 获胜`, status: "bot_won", role: "none" };
      }
      if (view.status === "draw") {
        return { text: `黑子 ${view.counts.black} : ${view.counts.white} 白子 · 和棋`, status: "draw", role: "none" };
      }
      if (view.status === "stopped") return { text: "本局已收在这里", status: "stopped", role: "none" };
      if (phase === "finished") return { text: "本局已结束", status: "finished", role: "none" };
      if (phase === "paused") return { text: "对局已暂停", status: "paused", role: "none" };
      return { text: "", status: "", role: "none" };
    }
    if (view.status === "user_won") {
      return { text: `黑子 ${view.counts.black} : ${view.counts.white} 白子 · 你赢了`, status: "user_won", role: "user" };
    }
    if (view.status === "bot_won") {
      return { text: `白子 ${view.counts.white} : ${view.counts.black} 黑子 · 伙伴赢了`, status: "bot_won", role: "ai" };
    }
    if (view.status === "draw") {
      return { text: `黑子 ${view.counts.black} : ${view.counts.white} 白子 · 和棋`, status: "draw", role: "none" };
    }
    if (view.status === "stopped") return { text: "本局已收在这里", status: "stopped", role: "none" };
    if (phase === "finished") return { text: "本局已结束", status: "finished", role: "none" };
    if (phase === "paused") return { text: "对局已暂停", status: "paused", role: "none" };
    return { text: "", status: "", role: "none" };
  }

  function refreshInteractive() {
    if (destroyed) return;
    const pvp = isPvpRoom();
    const spectator = pvp && pvpSpectator();
    const names = pvp ? seatNames() : ["你", "伙伴"];
    const finished = phase === "finished" || view.status !== "playing";
    const myTurn = myTurnNow();
    const playable = myTurn && !pending;
    legalSet = new Set();
    if (playable) {
      for (const cell of view.legal) {
        if (view.board[cell.row][cell.col] === 0) legalSet.add(cell.row * SIZE + cell.col);
      }
    }
    if (previewIndex >= 0 && !legalSet.has(previewIndex)) previewIndex = -1;

    const active = typeof document !== "undefined" ? document.activeElement : null;
    const activeIndex = cells.indexOf(active);
    const last = view.last;
    const lastIndex = last ? last.row * SIZE + last.col : -1;

    for (let index = 0; index < cells.length; index++) {
      const cell = cells[index];
      const row = Math.floor(index / SIZE);
      const col = index % SIZE;
      const piece = view.board[row][col];
      const enabled = legalSet.has(index);
      if (cell.disabled !== !enabled) cell.disabled = !enabled;
      const disabledFlag = String(!enabled);
      if (cell.dataset.gameDisabled !== disabledFlag) cell.dataset.gameDisabled = disabledFlag;
      cell.classList.toggle("is-legal", enabled);
      cell.classList.toggle("is-last", index === lastIndex);
      cell.classList.toggle("is-preview", index === previewIndex);
      setAttribute(cell, "aria-label", cellLabel(row, col, piece, enabled, index === lastIndex));
    }

    // If the keyboard user's focused cell just became a stone (or was disabled
    // while waiting for the AI), bring focus back to a legal cell once it is
    // their turn again.  Mouse / touch users never get their focus stolen.
    if (activeIndex >= 0 && !legalSet.has(activeIndex) && keyboardIntent) focusPending = true;
    if (finished) focusPending = false;
    if (focusPending && playable && legalSet.size) {
      const focused = document.activeElement;
      const dropped = !focused || focused === document.body || focused === document.documentElement;
      const stuckOnDisabledCell = Boolean(focused && focused.classList && focused.classList.contains("rv-cell")
        && focused.disabled);
      if (dropped || stuckOnDisabledCell) {
        let target = -1;
        if (cursorIndex >= 0 && legalSet.has(cursorIndex)) target = cursorIndex;
        if (target < 0) target = Math.min(...legalSet);
        if (target >= 0) {
          focusPending = false;
          focusCell(target);
        }
      } else if (focused && focused !== document.body && !(focused.closest && focused.closest(".rv-stage"))) {
        focusPending = false;
      }
    }

    const humanTurn = phase === "playing" && view.status === "playing" && view.next === "human";
    const aiTurn = phase === "playing" && view.status === "playing" && view.next === "ai";
    if (pvp) {
      setText(humanCard.name, names[0]);
      setText(aiCard.name, names[1]);
      setText(intro, `${names[0]} 执黑子先手，${names[1]} 执白子后手。`
        + "在 8×8 棋盘上夹住并翻转对方棋子；角位最稳，落子前先看看会不会把角让给对手。");
    } else {
      setText(humanCard.name, "你");
      setText(aiCard.name, "伙伴");
      setText(intro, SOLO_INTRO);
    }
    humanCard.item.classList.toggle("is-turn", humanTurn);
    aiCard.item.classList.toggle("is-turn", aiTurn);
    humanCard.item.classList.toggle("is-winner", view.status === "user_won");
    aiCard.item.classList.toggle("is-winner", view.status === "bot_won");
    if (pvp) {
      // PvP never claims the companion is thinking: the side to move is simply
      // the other human seat.  Only my own active seat gets "该你了".
      for (const [card, active] of [[humanCard, humanTurn], [aiCard, aiTurn]]) {
        let tag = "";
        if (active && !finished) {
          if (myTurn) tag = pending ? "落子中" : "该你了";
          else tag = "落子中";
        }
        setText(card.tag, tag);
      }
    } else {
      setText(humanCard.tag, humanTurn ? (pending ? "落子中" : "该你了") : "");
      setText(aiCard.tag, aiTurn ? "思考中" : "");
    }
    setText(humanCard.number, String(view.counts.black));
    setText(aiCard.number, String(view.counts.white));
    setText(moveCountValue, String(view.moveCount));

    if (last) {
      const who = pvp ? names[last.player === HUMAN ? 0 : 1] : (last.player === HUMAN ? "你" : "伙伴");
      setText(lastNote, `最近一手：${who} · ${cellName(last.row, last.col)} · 翻 ${last.flipped.length} 枚`);
    } else {
      setText(lastNote, pvp ? `中央四子已摆好，${names[0]} 执黑先手。` : "中央四子已摆好，你先请。");
    }

    setText(status, statusLine(playable));
    status.dataset.tone = statusTone();

    const info = bannerInfo();
    banner.hidden = !info.text;
    if (info.text) {
      setText(banner, info.text);
      banner.dataset.status = info.status;
      banner.dataset.role = info.role;
    } else {
      delete banner.dataset.status;
      delete banner.dataset.role;
    }

    board.dataset.playing = String(playable);
    stage.dataset.phase = phase;
    stage.dataset.status = view.status;
    stage.dataset.turn = view.next;
    stage.dataset.pending = String(pending);
    stage.dataset.black = String(view.counts.black);
    stage.dataset.white = String(view.counts.white);
    stage.dataset.pvp = String(pvp);
    stage.dataset.myTurn = String(pvp ? myTurn : humanTurn);
    stage.dataset.mySeat = pvp && pvpMySeat() !== null ? String(pvpMySeat()) : "";
    stage.dataset.spectator = String(pvp && spectator);
    stage.dataset.seatTurn = pvp ? String(view.next === "human" ? 0 : 1) : "";
    stage.classList.toggle("is-pending", pending);
    stage.classList.toggle("is-finished", finished);
    stage.classList.toggle("is-paused", phase === "paused");
    stage.classList.toggle("is-opponent-turn", pvp ? (!myTurn && !spectator && !finished) : aiTurn);
    frame.dataset.turn = view.next;
    frame.dataset.status = view.status;
  }

  function paintPreview() {
    for (let index = 0; index < cells.length; index++) {
      cells[index].classList.toggle("is-preview", index === previewIndex);
    }
  }

  function setPreview(index) {
    if (destroyed) return;
    const next = integer(index) && canPlayIndex(index) ? index : -1;
    if (next === previewIndex) return;
    previewIndex = next;
    paintPreview();
  }

  function focusCell(index) {
    const cell = cells[index];
    if (!cell || typeof cell.focus !== "function") return;
    cursorIndex = index;
    cell.focus({ preventScroll: true });
    if (canPlayIndex(index)) setPreview(index);
  }

  function update(nextRoom) {
    if (destroyed) return;
    const previous = view;
    const wasInitialized = initialized;
    currentRoom = nextRoom || currentRoom;
    phase = currentRoom?.phase || "playing";
    view = normalizeView(currentRoom?.view);
    const animateInfo = wasInitialized ? detectSingleMove(previous, view) : null;
    applyBoard(animateInfo);
    refreshInteractive();
    initialized = true;
  }

  // ------------------------------------------------------------- submissions
  function submit(row, col) {
    if (destroyed || pending) return false;
    if (!integer(row) || !integer(col) || row < 0 || row >= SIZE || col < 0 || col >= SIZE) return false;
    const index = row * SIZE + col;
    if (!canPlayIndex(index)) return false;
    const cell = cells[index];
    if (!cell || cell.disabled || cell.dataset.gameDisabled === "true") return false;
    pending = true;
    previewIndex = -1;
    refreshInteractive();
    let request;
    try {
      request = api.move({ row, col });
    } catch {
      pending = false;
      refreshInteractive();
      return false;
    }
    Promise.resolve(request).catch(() => {}).finally(() => {
      if (destroyed) return;
      pending = false;
      refreshInteractive();
    });
    return true;
  }

  // ------------------------------------------------------------------- events
  function onBoardClick(event) {
    const cell = closestCell(event.target);
    if (!cell || !board.contains(cell)) return;
    if (destroyed || pending) return;
    submit(Number(cell.dataset.row), Number(cell.dataset.col));
  }

  function onBoardPointerOver(event) {
    if (destroyed || pending) return;
    const cell = closestCell(event.target);
    setPreview(indexFromCell(cell));
  }

  function onBoardPointerLeave() {
    setPreview(-1);
  }

  function onBoardFocusIn(event) {
    const cell = closestCell(event.target);
    const index = indexFromCell(cell);
    if (index < 0 || !board.contains(cell)) return;
    cursorIndex = index;
    if (canPlayIndex(index)) setPreview(index);
  }

  function onBoardFocusOut(event) {
    const next = event.relatedTarget;
    if (next && board.contains(next)) return;
    setPreview(-1);
  }

  listen(board, "click", onBoardClick);
  listen(board, "pointerover", onBoardPointerOver);
  listen(board, "pointerleave", onBoardPointerLeave);
  listen(board, "focusin", onBoardFocusIn);
  listen(board, "focusout", onBoardFocusOut);
  listen(root, "pointerdown", () => {
    keyboardIntent = false;
  });

  function typingTarget(target) {
    return Boolean(target && typeof target.closest === "function" && target.closest(
      "input, textarea, select, [contenteditable='true'], [contenteditable=''], dialog, #chat-pane"
    ));
  }

  function onKeydown(event) {
    if (destroyed || event.defaultPrevented) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (typingTarget(event.target)) return;
    if (typeof document.querySelector === "function" && document.querySelector("dialog[open]")) return;
    if (!root.isConnected) return;
    if (typeof root.getClientRects === "function" && root.getClientRects().length === 0) return;
    const raw = typeof event.key === "string" ? event.key : "";
    const arrow = raw === "ArrowUp" || raw === "ArrowDown" || raw === "ArrowLeft" || raw === "ArrowRight";
    if (!arrow) {
      if (raw === "Enter" || raw === " " || raw === "Spacebar" || raw === "Tab") keyboardIntent = true;
      return;
    }
    // Only take over arrow keys when the user is on the board / page body;
    // arrow keys inside menus, chat or other controls keep their own meaning.
    const focused = document.activeElement;
    if (focused && focused !== document.body && focused !== document.documentElement
        && !(focused.closest && focused.closest(".rv-stage"))) return;
    if (event.repeat) return;
    const legal = Array.from(legalSet).sort((a, b) => a - b);
    if (!legal.length) return;
    event.preventDefault();
    keyboardIntent = true;
    const forward = raw === "ArrowRight" || raw === "ArrowDown";
    let target;
    if (forward) {
      target = legal.find(index => index > cursorIndex);
      if (target === undefined) target = legal[0];
    } else {
      const earlier = legal.filter(index => index < cursorIndex);
      target = earlier.length ? earlier[earlier.length - 1] : legal[legal.length - 1];
    }
    focusCell(target);
  }

  listen(document, "keydown", onKeydown);

  let motionQuery = null;
  try {
    motionQuery = typeof globalThis.matchMedia === "function"
      ? globalThis.matchMedia("(prefers-reduced-motion: reduce)") : null;
  } catch {
    motionQuery = null;
  }
  if (motionQuery && typeof motionQuery.addEventListener === "function") {
    listen(motionQuery, "change", event => {
      if (event.matches) cancelAllAnimations();
    });
  }

  // ------------------------------------------------------------------ teardown
  function destroy() {
    if (destroyed) return;
    destroyed = true;
    cancelAllAnimations();
    for (const [target, type, handler, options] of listeners) target.removeEventListener(type, handler, options);
    listeners.length = 0;
    previewIndex = -1;
    cursorIndex = -1;
    pending = false;
    focusPending = false;
    if (stage.parentNode) stage.parentNode.removeChild(stage);
  }

  update(room);
  return { update, destroy };
}

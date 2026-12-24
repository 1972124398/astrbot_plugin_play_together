// 终极井字棋（Ultimate Tic-Tac-Toe）前端渲染器。
//
// 规则、送子/自由选盘、小盘封盘、大局三连、AI 与提示都在服务端
// ultimate_ttt.py 里；本模块只绘制 public 视图，并把玩家点选的
// `{ action: "move", board, cell }` 通过 `api.move(...)` 提交。
//
// 设计要点：
//   * 9 个 3×3 小盘排成 3×3 战术沙盘；X = 墨青（交叉笔划），O = 暖金（圆环），
//     形状 + 文字 + 颜色三重区分，不靠颜色单独表意；
//   * active=-1 时所有开放小盘与空格高亮（自由选盘）；active>=0 时只有目标宫
//     与宫内空格是合法目标，其余小盘淡化但仍可读；
//   * 只让合法格进入 Tab 顺序（roving tabindex），方向键/Home/End 在合法格间
//     移动，Enter/空格落子；非法点击只给本地提示，绝不发送 /api/action；
//   * 所有数值以服务端公开视图为准，同时用 boards 再推导一遍 macro/合法格，
//     因此即使注入的 fixture 不带 macro，UI 也能正确显示。
import { el } from "../ui.js";

const BOARD_COUNT = 9;
const CELL_COUNT = 9;
const STATUSES = new Set(["playing", "user_won", "bot_won", "draw", "stopped"]);
const LINES = [
  [0, 1, 2], [3, 4, 5], [6, 7, 8],
  [0, 3, 6], [1, 4, 7], [2, 5, 8],
  [0, 4, 8], [2, 4, 6],
];
const REASON_TEXT = {
  macro_line: "三宫连成一线，大局已定。",
  all_closed: "九个小盘全部结束，无人连成大线。",
  resigned: "一方认输。",
  abandoned: "本局已放弃，未计入胜负。",
};
const BOARD_IN_WORDS = ["一", "二", "三", "四", "五", "六", "七", "八", "九"];

const integer = value => typeof value === "number" && Number.isInteger(value);
const keyOf = (b, c) => `${b},${c}`;
const boardRow = b => Math.floor(b / 3);
const boardCol = b => b % 3;
const cellRow = c => Math.floor(c / 3);
const cellCol = c => c % 3;
const whereText = (b, c) => `第 ${b + 1} 宫第 ${c + 1} 格`;
const boardPosText = b => `第 ${boardRow(b) + 1} 行第 ${boardCol(b) + 1} 列`;

function prefersReducedMotion() {
  try {
    return typeof globalThis.matchMedia === "function"
      && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

// ------------------------------------------------------------------ normalize
function normalizeBoards(value) {
  const boards = Array.from({ length: BOARD_COUNT }, () => Array(CELL_COUNT).fill(0));
  if (Array.isArray(value)) {
    for (let b = 0; b < BOARD_COUNT; b++) {
      const line = value[b];
      if (!Array.isArray(line)) continue;
      for (let c = 0; c < CELL_COUNT; c++) {
        const piece = line[c];
        if (piece === 1 || piece === 2) boards[b][c] = piece;
      }
    }
  }
  return boards;
}

function localOutcome(boards, b) {
  for (const piece of [1, 2]) {
    for (const line of LINES) {
      if (boards[b][line[0]] === piece && boards[b][line[1]] === piece && boards[b][line[2]] === piece) {
        return { result: piece, line: line.slice() };
      }
    }
  }
  if (boards[b].every(value => value !== 0)) return { result: 3, line: null };
  return { result: 0, line: null };
}

function deriveMacro(boards) {
  const macro = [];
  const localLines = [];
  for (let b = 0; b < BOARD_COUNT; b++) {
    const info = localOutcome(boards, b);
    macro.push(info.result);
    if (info.line) localLines.push({ board: b, piece: info.result, line: info.line });
  }
  return { macro, localLines };
}

function macroWinner(macro) {
  for (const line of LINES) {
    const value = macro[line[0]];
    if ((value === 1 || value === 2) && macro[line[1]] === value && macro[line[2]] === value) {
      return { winner: value, line: line.slice() };
    }
  }
  return { winner: 0, line: [] };
}

function normalizeMove(value) {
  if (!value || typeof value !== "object") return null;
  const board = value.board;
  const cell = value.cell;
  if (!integer(board) || !integer(cell) || board < 0 || board > 8 || cell < 0 || cell > 8) return null;
  let seat = value.seat === 0 || value.seat === 1 ? value.seat : null;
  if (seat === null) {
    if (value.piece === 1 || value.piece === 2) seat = value.piece - 1;
    else return null;
  }
  return { board, cell, seat, piece: seat === 0 ? 1 : 2 };
}

function normalizeView(value) {
  const source = value && typeof value === "object" ? value : {};
  const boards = normalizeBoards(source.boards);
  const { macro, localLines } = deriveMacro(boards);
  const win = macroWinner(macro);

  let status = STATUSES.has(source.status) ? source.status : "playing";
  if (status === "playing") {
    if (win.winner === 1) status = "user_won";
    else if (win.winner === 2) status = "bot_won";
    else if (macro.every(v => v !== 0)) status = "draw";
  }
  const finished = status !== "playing";
  let next = source.next === "ai" ? "ai" : "human";
  if (finished) next = "finished";

  let active = integer(source.active) && source.active >= 0 && source.active < 9 ? source.active : -1;
  if (active >= 0) {
    if (macro[active] !== 0 || !boards[active].some(v => v === 0)) active = -1;
  }
  if (finished) active = -1;

  const legal = [];
  if (!finished) {
    const openBoards = [];
    if (active >= 0) openBoards.push(active);
    else {
      for (let b = 0; b < 9; b++) if (macro[b] === 0) openBoards.push(b);
    }
    for (const b of openBoards) {
      for (let c = 0; c < 9; c++) if (boards[b][c] === 0) legal.push([b, c]);
    }
  }

  const recent = [];
  if (Array.isArray(source.recent_moves)) {
    for (const raw of source.recent_moves.slice(-12)) {
      const move = normalizeMove(raw);
      if (move) recent.push(move);
    }
  }
  let last = normalizeMove(source.last_move);
  if (!last && recent.length) last = recent[recent.length - 1];

  let macroLine = [];
  if (finished && win.winner) macroLine = win.line;
  else if (!finished && win.winner) macroLine = win.line;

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
    boards,
    macro,
    localLines,
    active,
    next,
    status,
    finished,
    outcome: typeof source.outcome === "string" ? source.outcome : "",
    endReason: typeof source.end_reason === "string" ? source.end_reason : "",
    moveCount: integer(source.move_count) && source.move_count >= 0 ? source.move_count : 0,
    last,
    recent,
    legal,
    macroLine,
    pvp,
    seatNames,
  };
}

function stateSignature(phase, view) {
  return [
    phase, view.status, view.next, view.active, view.moveCount,
    view.boards.map(row => row.join("")).join("|"),
    view.macro.join(""),
    view.last ? `${view.last.board},${view.last.cell},${view.last.seat}` : "",
    view.legal.length,
  ].join("~");
}

// ------------------------------------------------------------------ renderer
export function render(root, room, api) {
  let currentRoom = room;
  let phase = room?.phase || "playing";
  let view = normalizeView(room?.view);
  let destroyed = false;
  let pending = false;
  let notice = "";
  let noticeTimer = 0;
  let focusIndex = -1;
  let lastSignature = "";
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
  const toggle = (node, name, on) => node.classList.toggle(name, Boolean(on));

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
    if (!isPvpRoom() && !isParty()) return null;
    const seat = currentRoom?.my_seat;
    const limit = isPvpRoom() ? 2 : 4;
    return integer(seat) && seat >= 0 && seat < limit ? seat : null;
  }
  function seatNames() {
    if (!isPvpRoom()) return isParty() ? ["X 小队", "伙伴"] : ["你", "伙伴"];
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
    if (seat === 0) return isParty() ? "X 小队" : (seat === 0 ? "你" : "伙伴");
    return "伙伴";
  }
  function turnSeat() {
    if (view.next === "human") return 0;
    if (view.next === "ai") return 1;
    return null;
  }
  function myActiveTurn() {
    if (destroyed || phase !== "playing" || view.status !== "playing" || view.finished) return false;
    if (isSpectator()) return false;
    const ts = turnSeat();
    if (ts === null) return false;
    if (isPvpRoom()) {
      const seat = mySeat();
      return seat !== null && seat === ts;
    }
    return ts === 0;
  }
  function canAct() {
    return !pending && myActiveTurn();
  }
  function resolvedState() {
    const isPvp = isPvpRoom();
    const top = typeof currentRoom?.outcome === "string" ? currentRoom.outcome : "";
    const live = phase === "playing";
    if (!isPvp) {
      if (view.status !== "playing") return view.status;
      if (!live && top === "draw") return "draw";
      if (!live && (top === "stopped" || view.status === "stopped")) return "stopped";
      if (!live && top && top !== "playing") return top;
      return view.status;
    }
    if (live && view.status === "playing") return "playing";
    if (top === "stopped" || view.status === "stopped") return "stopped";
    if (top === "draw" || view.status === "draw") return "draw";
    let winnerSeat = integer(currentRoom?.winner_seat) ? currentRoom.winner_seat : null;
    if (winnerSeat === null) {
      // A live view keeps the seat-0 convention.
      if (view.status === "user_won") winnerSeat = 0;
      else if (view.status === "bot_won") winnerSeat = 1;
    }
    if (winnerSeat === null) return "draw";
    const seat = mySeat();
    if (isSpectator() || seat === null) return winnerSeat === 0 ? "user_won" : "bot_won";
    return seat === winnerSeat ? "user_won" : "bot_won";
  }

  // --------------------------------------------------------------- DOM: static
  const stage = el("div", "ultimate-ttt");
  stage.setAttribute("aria-label", "终极井字棋对局");
  const layout = el("div", "ultimate-ttt-layout");

  const side = el("aside", "ultimate-side");
  side.setAttribute("aria-label", "终极井字棋对局信息");

  const head = el("div", "ultimate-head");
  const eyebrow = el("p", "ultimate-eyebrow", "终极井字棋 · ULTIMATE TIC-TAC-TOE");
  const title = el("h2", "ultimate-title", "九宫为局，三线成势");
  const intro = el("p", "ultimate-intro");
  head.append(eyebrow, title, intro);

  const scores = el("div", "ultimate-scores ultimate-players");
  scores.setAttribute("aria-label", "对局双方");
  const players = [];
  for (let seat = 0; seat < 2; seat++) {
    const card = el("div", "ultimate-player");
    card.dataset.seat = String(seat);
    card.dataset.piece = seat === 0 ? "x" : "o";
    card.setAttribute("role", "group");
    const emblem = el("span", `ultimate-emblem is-${seat === 0 ? "x" : "o"}`);
    emblem.setAttribute("aria-hidden", "true");
    const copy = el("span", "ultimate-player-copy");
    const nameRow = el("span", "ultimate-player-name-row");
    const name = el("strong", "ultimate-player-name");
    const you = el("span", "ultimate-player-you", "你");
    you.hidden = true;
    const tag = el("span", "ultimate-player-tag");
    nameRow.append(name, you, tag);
    const meta = el("span", "ultimate-player-meta");
    const sideLabel = el("span", "ultimate-player-side", seat === 0 ? "X · 先手" : "O · 后手");
    const count = el("span", "ultimate-player-count");
    const countNum = el("strong", "", "0");
    count.append(countNum, " 宫");
    meta.append(sideLabel, count);
    copy.append(nameRow, meta);
    card.append(emblem, copy);
    scores.append(card);
    players.push({ card, name, you, tag, countNum, sideLabel });
  }

  const turnBox = el("div", "ultimate-turnbox");
  const statusNode = el("p", "ultimate-status", "轮到你落子。");
  statusNode.setAttribute("role", "status");
  statusNode.setAttribute("aria-live", "polite");
  statusNode.setAttribute("aria-atomic", "true");
  const activeLabel = el("p", "ultimate-active-label", "");
  const lastLine = el("p", "ultimate-last", "");
  turnBox.append(statusNode, activeLabel, lastLine);

  const legend = el("div", "ultimate-legend");
  legend.setAttribute("aria-label", "图例");
  const legendItems = [
    ["x", "X", "墨青 · 先手"],
    ["o", "O", "暖金 · 后手"],
    ["target", "●", "可落子"],
    ["closed", "■", "已封盘"],
  ];
  for (const [kind, mark, label] of legendItems) {
    const item = el("span", "ultimate-legend-item");
    const glyph = el("span", `ultimate-legend-mark is-${kind}`, mark);
    glyph.setAttribute("aria-hidden", "true");
    item.append(glyph, el("span", "ultimate-legend-text", label));
    legend.append(item);
  }

  const tip = el("p", "ultimate-tip",
    "点发亮的空格落子；落入的格子编号会把对手送去对应编号的小宫。方向键在合法格间移动，Enter / 空格落子，Home / End 跳首尾。");
  const srNode = el("p", "ultimate-sr-only", "");
  srNode.setAttribute("role", "status");
  srNode.setAttribute("aria-live", "polite");
  srNode.setAttribute("aria-atomic", "true");

  side.append(head, scores, turnBox, legend, tip, srNode);

  // ------------------------------------------------------------------ board
  const boardArea = el("div", "ultimate-board-area");
  const macro = el("div", "ultimate-macro");
  macro.setAttribute("role", "group");
  macro.setAttribute("aria-label", "九宫棋盘：3 行 3 列共 9 个小盘，每盘 3 行 3 列共 9 格；第 1 宫在左上，第 9 宫在右下");
  const boardNodes = [];
  const cellNodes = [];

  for (let b = 0; b < BOARD_COUNT; b++) {
    const board = el("section", "ultimate-board");
    board.dataset.board = String(b);
    board.dataset.state = "open";
    board.dataset.owner = "";
    board.setAttribute("role", "group");
    const headNode = el("div", "ultimate-board-head");
    const idx = el("span", "ultimate-board-index", `${b + 1}`);
    idx.setAttribute("aria-hidden", "true");
    const stateText = el("span", "ultimate-board-state", "");
    headNode.append(idx, stateText);
    const owner = el("span", "ultimate-board-owner", "");
    owner.setAttribute("aria-hidden", "true");
    const cellsNode = el("div", "ultimate-board-cells");
    const cells = [];
    for (let c = 0; c < CELL_COUNT; c++) {
      const cell = el("button", "ultimate-cell");
      cell.type = "button";
      cell.dataset.board = String(b);
      cell.dataset.cell = String(c);
      cell.dataset.state = "empty";
      cell.dataset.legal = "false";
      cell.tabIndex = -1;
      cell.setAttribute("aria-label", whereText(b, c));
      const glyph = el("span", "ultimate-glyph");
      glyph.setAttribute("aria-hidden", "true");
      const dot = el("span", "ultimate-target-dot");
      dot.setAttribute("aria-hidden", "true");
      cell.append(glyph, dot);
      cells.push(cell);
      cellNodes.push(cell);
      cellsNode.append(cell);
    }
    board.append(headNode, owner, cellsNode);
    macro.append(board);
    boardNodes.push({ board, stateText, owner, cells });
  }

  const banner = el("div", "ultimate-banner");
  banner.setAttribute("role", "status");
  banner.setAttribute("aria-live", "assertive");
  banner.hidden = true;
  const bannerTitle = el("strong", "ultimate-banner-title", "");
  const bannerSub = el("span", "ultimate-banner-sub", "");
  banner.append(bannerTitle, bannerSub);

  boardArea.append(macro, banner);
  layout.append(side, boardArea);
  stage.append(layout);
  root.append(stage);

  const cellAt = index => cellNodes[index];

  function clearNotice() {
    notice = "";
    if (noticeTimer) {
      clearTimeout(noticeTimer);
      noticeTimer = 0;
    }
  }
  function announce(text) {
    if (destroyed) return;
    if (srNode.textContent !== String(text)) srNode.textContent = String(text);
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
    }, 3200);
    paint();
    announce(message);
  }

  function findOwnerBoards(piece) {
    return view.macro.map((value, index) => (value === piece ? index : -1)).filter(i => i >= 0);
  }

  // ------------------------------------------------------------------ texts
  function resultCore() {
    const state = resolvedState();
    const names = seatNames();
    const pvp = isPvpRoom();
    const party = isParty();
    if (state === "user_won") {
      if (pvp) {
        if (isSpectator()) return `${names[0]}（X 方）赢下这局。`;
        return mySeat() === 0 ? "你赢下这局！" : `${names[0]}（X 方）赢下这局。`;
      }
      return party ? "X 小队赢下这局！" : "你赢下这局！";
    }
    if (state === "bot_won") {
      if (pvp) {
        if (isSpectator()) return `${names[1]}（O 方）赢下这局。`;
        return mySeat() === 1 ? "你赢下这局！" : `${names[1]}（O 方）赢下这局。`;
      }
      return "伙伴赢下这局。";
    }
    if (state === "draw") return "九个小盘全部结束，大盘和棋。";
    if (state === "stopped") return "这局已放弃，未计入胜负。想再玩时点“再来一局”。";
    return "这局已经结束。";
  }

  function resultLine() {
    const state = resolvedState();
    let core = resultCore();
    if (state === "draw" && view.endReason === "all_closed") core += "九宫尽墨，谁也没能连成三线。";
    if (state === "user_won" || state === "bot_won") {
      if (view.endReason === "macro_line") {
        core += view.macroLine.length === 3
          ? `第 ${view.macroLine.map(i => i + 1).join("、")} 宫连成一线。`
          : "三宫连成一线，大局已定。";
      } else if (view.endReason === "resigned") {
        core += "一方认输。";
      }
    }
    return core;
  }

  function bannerInfo() {
    const state = resolvedState();
    const names = seatNames();
    const pvp = isPvpRoom();
    const party = isParty();
    const spectator = isSpectator();
    if (state === "playing") return null;
    if (state === "stopped") return { title: "本局已放弃", sub: "未计入胜负 · 想玩可以点“再来一局”", status: "stopped" };
    if (state === "draw") {
      return { title: "和棋", sub: "九宫尽墨，三线未成", status: "draw" };
    }
    if (state === "user_won") {
      if (pvp) {
        if (spectator) return { title: `${names[0]} 获胜`, sub: "X 方 · 三宫连成一线", status: "user_won" };
        return { title: "你赢了", sub: "三宫连成一线 · 漂亮", status: "user_won" };
      }
      return { title: party ? "X 小队获胜" : "你赢了", sub: "九宫三线连成，漂亮！", status: "user_won" };
    }
    if (state === "bot_won") {
      if (pvp) {
        if (spectator) return { title: `${names[1]} 获胜`, sub: "O 方 · 三宫连成一线", status: "bot_won" };
        return { title: "惜败", sub: "对手三宫连成一线，再来一局讨回来", status: "bot_won" };
      }
      return { title: "伙伴获胜", sub: "三线连成，棋高一着", status: "bot_won" };
    }
    return { title: "本局已结束", sub: "", status: "finished" };
  }

  function statusLine(finished) {
    if (notice) return notice;
    if (phase === "paused" && !finished) return "对局已暂停，点“继续游戏”接着下。";
    if (finished || phase === "finished" || phase === "ending" || view.status !== "playing") return resultLine();
    if (pending) return "正在落子……";
    const names = seatNames();
    const ts = turnSeat();
    if (isSpectator()) {
      if (!ts && view.next !== "human" && view.next !== "ai") return "观战中 · 等待对局继续。";
      return `观战中 · 轮到 ${ts === 0 ? names[0] : names[1]} 落子。`;
    }
    if (myActiveTurn()) {
      if (view.active >= 0) {
        return `轮到你落子：必须下第 ${view.active + 1} 宫（${boardPosText(view.active)}）。`;
      }
      return "轮到你落子：可以自由选择任意未结束的小宫。";
    }
    if (view.next === "ai") return "伙伴正在思考下一步……";
    if (isPvpRoom()) return `等待 ${names[ts === 1 ? 1 : 0]} 落子……`;
    return "等待对手落子……";
  }

  function activeLabelText(finished) {
    if (finished) return "本局已结束 · 点击“再来一局”重新摆盘";
    if (view.active >= 0) {
      const b = view.active;
      return `下一手必须下 第 ${b + 1} 宫（${boardPosText(b)}）`;
    }
    const open = view.macro.filter(v => v === 0).length;
    return `自由选盘 · 任选 ${open} 个未结束的小宫`;
  }

  function lastText() {
    if (view.last) {
      const m = view.last;
      const who = actorName(m.seat);
      const piece = m.piece === 1 ? "X" : "O";
      return `最近一手：${who} · ${piece} 落 ${whereText(m.board, m.cell)}`;
    }
    if (view.recent.length) {
      const m = view.recent[view.recent.length - 1];
      return `最近一手：${actorName(m.seat)} 落 ${whereText(m.board, m.cell)}`;
    }
    if (view.moveCount > 0) return "新局开始 · X 先手，第一步自由选盘";
    return "新局开始 · X 先手，第一步可自由选择任意小宫";
  }

  function cellAria(b, c, piece, state) {
    const parts = [whereText(b, c)];
    if (piece === 0) parts.push("空");
    else if (isPvpRoom()) parts.push(`${seatNames()[piece === 1 ? 0 : 1]}已占 ${piece === 1 ? "X" : "O"}`);
    else if (isParty()) parts.push(piece === 1 ? "X 小队已占 X" : "伙伴已占 O");
    else parts.push(piece === 1 ? "你已占 X" : "伙伴已占 O");
    if (state.legal) parts.push("可落子");
    if (!state.legal && view.macro[b] === 0 && view.active >= 0 && b !== view.active) {
      parts.push(`这一手不能下这一宫，请下第 ${view.active + 1} 宫`);
    }
    if (view.macro[b] === 3) parts.push("该宫已平局封盘");
    else if (view.macro[b] !== 0) parts.push(`该宫已结束，${view.macro[b] === 1 ? "X" : "O"} 已赢下`);
    if (state.isLast) parts.push("最后一手");
    if (state.winning) parts.push("小盘胜利线");
    if (state.macroWin) parts.push("大局胜利线");
    if (state.legal) parts.push("按 Enter 或空格落子");
    if (!state.legal && !state.isLast && view.macro[b] === 0) parts.push("现在不能落子");
    return parts.join("，");
  }

  // ------------------------------------------------------------------ paint
  function paint() {
    if (destroyed) return;
    const finished = view.finished || view.status !== "playing" || phase === "finished" || phase === "ending";
    const active = myActiveTurn();
    const seat = mySeat();
    const spectator = isSpectator();
    const pvp = isPvpRoom();
    const party = isParty();
    const state = resolvedState();
    const names = seatNames();
    const ts = turnSeat();

    const legalSet = new Set();
    const legalIndexes = [];
    for (const [b, c] of view.legal) {
      const idx = b * 9 + c;
      legalSet.add(idx);
      legalIndexes.push(idx);
    }

    const lastIdx = view.last ? view.last.board * 9 + view.last.cell : -1;
    const winningCells = new Set();
    for (const item of view.localLines) {
      for (const cell of item.line) winningCells.add(item.board * 9 + cell);
    }
    const macroBoards = new Set(view.macroLine);

    // Roving tabindex: keep exactly one legal cell in the Tab order (first legal
    // by default, or the last focused legal cell).
    let tabbable = -1;
    if (legalIndexes.length) {
      tabbable = legalSet.has(focusIndex) ? focusIndex : legalIndexes[0];
      focusIndex = tabbable;
    } else {
      focusIndex = -1;
    }

    for (let b = 0; b < 9; b++) {
      const node = boardNodes[b];
      const value = view.macro[b];
      const isOpen = value === 0;
      const isActive = !finished && (view.active === b || (view.active === -1 && isOpen));
      const isClosed = !isOpen;
      const isWon = value === 1 || value === 2;
      const isDraw = value === 3;
      toggle(node.board, "is-active", isActive);
      toggle(node.board, "is-closed", isClosed);
      toggle(node.board, "is-won", isWon);
      toggle(node.board, "is-draw", isDraw);
      toggle(node.board, "is-open", isOpen);
      toggle(node.board, "is-macro-win", macroBoards.has(b));
      setData(node.board, "state", isOpen ? "open" : isWon ? "won" : "draw");
      setData(node.board, "owner", value === 1 ? "x" : value === 2 ? "o" : "");
      setData(node.board, "active", String(isActive));
      setData(node.board, "boardState", isOpen ? "open" : isWon ? "won" : "draw");
      setText(node.stateText, value === 1 ? "X 胜" : value === 2 ? "O 胜" : value === 3 ? "平局" : "");
      setText(node.owner, value === 1 ? "X" : value === 2 ? "O" : value === 3 ? "平" : "");
      node.board.setAttribute("aria-label",
        `第 ${b + 1} 宫，${isOpen ? (isActive ? "开放，当前可选" : "开放，暂不可选") : value === 3 ? "已平局封盘" : `${value === 1 ? "X" : "O"} 已赢下，已封盘`}`);
      node.board.setAttribute("aria-disabled", "false");
      for (let c = 0; c < 9; c++) {
        const index = b * 9 + c;
        const cell = node.cells[c];
        const piece = view.boards[b][c];
        const legal = legalSet.has(index);
        const isLast = index === lastIdx;
        const winning = winningCells.has(index);
        toggle(cell, "is-target", legal);
        toggle(cell, "is-last", isLast);
        toggle(cell, "is-winning", winning);
        toggle(cell, "is-macro-win-cell", macroBoards.has(b));
        toggle(cell, "is-empty", piece === 0);
        setData(cell, "state", piece === 1 ? "x" : piece === 2 ? "o" : "empty");
        setData(cell, "legal", String(legal));
        setData(cell, "last", String(isLast));
        setData(cell, "winning", String(winning));
        cell.tabIndex = index === tabbable ? 0 : -1;
        setAttr(cell, "aria-disabled", legal ? "false" : "true");
        setAttr(cell, "aria-label", cellAria(b, c, piece, {
          legal, isLast, winning, macroWin: macroBoards.has(b),
        }));
        if (legal) setAttr(cell, "aria-describedby", "ultimate-active-note");
      }
    }

    // Player cards
    const myTagSeat = pvp ? seat : (party ? 0 : 0);
    for (let i = 0; i < 2; i++) {
      const card = players[i];
      const isTurn = !finished && ts === i;
      const won = view.macro.filter(v => v === (i === 0 ? 1 : 2)).length;
      const isMember = !spectator && (pvp ? seat === i : (party ? i === 0 : true));
      const winner = state === "user_won" || state === "bot_won";
      const winnerSeat = winner && pvp
        ? (integer(currentRoom?.winner_seat) ? currentRoom.winner_seat
          : (state === "user_won" ? (seat ?? 0) : 1))
        : null;
      void winnerSeat;
      let tag = "";
      if (finished) {
        if (state === "draw") tag = "和";
        else if (pvp) {
          const ws = integer(currentRoom?.winner_seat) ? currentRoom.winner_seat
            : (state === "user_won" && seat === null ? 0 : state === "bot_won" && seat === null ? 1
              : (state === "user_won" ? (seat === 0 ? 0 : 1) : (seat === 1 ? 1 : 0)));
          if (pvp && seat === null) tag = ws === i ? "胜" : "负";
          else if (pvp) tag = ws === i ? "胜" : "负";
        } else {
          tag = (state === "user_won" && i === 0) || (state === "bot_won" && i === 1) ? "胜" : "负";
        }
      } else if (isTurn) {
        if (pvp) tag = isMember ? "该你了" : (spectator ? "行动中" : "落子中");
        else if (i === 0) tag = spectator ? "行动中" : "该你了";
        else tag = "思考中";
      } else if (i === (ts === 0 ? 1 : 0)) {
        tag = spectator ? "等待中" : "等待中";
      } else if (i === 1 && view.next === "ai" && !pvp) {
        tag = "思考中";
      }
      setText(card.name, names[i]);
      card.you.hidden = !(isMember && names[i] !== "你");
      setText(card.countNum, String(won));
      setText(card.tag, tag);
      card.tag.dataset.tag = tag;
      toggle(card.card, "is-turn", isTurn);
      toggle(card.card, "is-me", isMember);
      toggle(card.card, "is-winner", finished && tag === "胜");
      toggle(card.card, "is-loser", finished && tag === "负");
      setData(card.card, "turn", String(isTurn));
      setData(card.card, "tag", tag);
      setAttr(card.card, "aria-label",
        `${seatLabel(i)}，${names[i]}，${i === 0 ? "X 先手" : "O 后手"}，已拿下 ${won} 宫${tag ? `，${tag}` : ""}`);
    }
    function seatLabel(i) {
      if (!pvp) return i === 0 ? (party ? "好友队" : "玩家") : "伙伴";
      return i === 0 ? "席 0 · X 方" : "席 1 · O 方";
    }

    // Intro / status / labels
    if (pvp) {
      setText(intro, `${names[0]} 执 X 先手，${names[1]} 执 O 后手。落在哪个格，就把对手送去对应编号的小棋盘；目标宫已封盘时可自由选盘。`);
    } else if (party) {
      setText(intro, "X 小队执 X 先手，伙伴执 O 后手。落在哪个格，就把伙伴送去对应编号的小棋盘；目标宫已封盘时可自由选盘。");
    } else {
      setText(intro, "你执 X 先手，伙伴执 O 后手。落在哪个格，就把伙伴送去对应编号的小棋盘；目标宫已封盘时可自由选盘。");
    }
    setText(statusNode, statusLine(finished));
    statusNode.dataset.tone = notice ? "notice" : finished ? "result" : phase === "paused" ? "paused"
      : pending ? "pending" : spectator ? "spectating" : active ? "playing" : "waiting";
    setText(activeLabel, activeLabelText(finished));
    activeLabel.dataset.free = String(!finished && view.active === -1);
    activeLabel.dataset.mode = finished ? "finished" : view.active === -1 ? "free" : "forced";
    setText(lastLine, lastText());

    const info = bannerInfo();
    if (info) {
      banner.hidden = false;
      banner.dataset.status = info.status;
      setText(bannerTitle, info.title);
      setText(bannerSub, info.sub);
      bannerSub.hidden = !info.sub;
    } else {
      banner.hidden = true;
      delete banner.dataset.status;
    }

    // Stage attributes for QA / CSS / assistive tooling.
    stage.dataset.state = state;
    stage.dataset.status = state;
    stage.dataset.next = view.next;
    stage.dataset.active = String(view.active);
    stage.dataset.myTurn = String(active && !spectator);
    stage.dataset.pending = String(pending);
    stage.dataset.phase = phase;
    stage.dataset.spectator = String(spectator);
    stage.dataset.pvp = String(pvp);
    stage.dataset.party = String(party);
    stage.dataset.mySeat = seat !== null && !spectator ? String(seat) : "";
    stage.dataset.finished = String(finished);
    stage.dataset.moveCount = String(view.moveCount);
    stage.dataset.ready = "true";
    toggle(stage, "is-pending", pending);
    toggle(stage, "is-finished", finished);
    toggle(stage, "is-paused", phase === "paused");
    toggle(stage, "is-pvp", pvp);
    toggle(stage, "is-party", party);
    toggle(stage, "is-spectator", spectator);
    toggle(stage, "is-free", !finished && view.active === -1);
    toggle(stage, "is-forced", !finished && view.active >= 0);
    toggle(stage, "is-my-turn", active && !spectator);
    toggle(stage, "is-opponent-turn", !finished && !active && !spectator && phase === "playing");
    if (statusNode.dataset.tone) stage.dataset.tone = statusNode.dataset.tone;
    macro.dataset.active = String(view.active);
    macro.dataset.playing = String(canAct());
    boardArea.dataset.state = state;
    boardArea.dataset.playing = String(canAct());

    // If focus was on a cell that just stopped being legal, move it to the
    // roving cell so keyboard play never lands on a dead square.
    if (typeof document !== "undefined" && legalIndexes.length) {
      const ae = document.activeElement;
      const aeIdx = ae && ae.classList && ae.classList.contains("ultimate-cell")
        ? Number(ae.dataset.board) * 9 + Number(ae.dataset.cell) : -1;
      if (aeIdx >= 0 && boardArea.contains(ae) && !legalSet.has(aeIdx)) {
        const target = cellAt(tabbable);
        if (target && typeof target.focus === "function") target.focus({ preventScroll: true });
      }
    }
  }

  // ------------------------------------------------------------- interactions
  function submit(b, c) {
    if (destroyed || !canAct()) return false;
    const idx = b * 9 + c;
    if (!legalSetHas(idx)) return false;
    pending = true;
    clearNotice();
    paint();
    announce(`已落子：${whereText(b, c)}。`);
    let request;
    try {
      request = api.move({ action: "move", board: b, cell: c });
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

  function legalSetHas(index) {
    return view.legal.some(([b, c]) => b * 9 + c === index);
  }

  function onCellActivate(b, c) {
    if (destroyed || !integer(b) || !integer(c) || b < 0 || b > 8 || c < 0 || c > 8) return;
    focusIndex = b * 9 + c;
    if (pending) return;
    if (phase === "paused") {
      flash("对局已暂停，点“继续游戏”后再落子。");
      return;
    }
    if (view.status !== "playing" || phase !== "playing") return; // the result is already announced
    if (isSpectator()) return;
    if (!myActiveTurn()) {
      if (view.next === "ai") flash("伙伴正在思考，稍等一下。");
      else if (isPvpRoom()) {
        const ts = turnSeat();
        flash(`还没轮到你，等 ${ts === 0 ? seatNames()[0] : seatNames()[1]} 落完这一手。`);
      } else flash("还没轮到你。");
      return;
    }
    if (legalSetHas(b * 9 + c)) {
      submit(b, c);
      return;
    }
    // Illegal target: explain locally, never call the API.
    if (view.macro[b] !== 0) {
      flash(view.macro[b] === 3
        ? `第 ${b + 1} 宫已经平局封盘，不能再落子。`
        : `第 ${b + 1} 宫已经被 ${view.macro[b] === 1 ? "X" : "O"} 赢下，不能再落子。`);
    } else if (view.boards[b][c] !== 0) {
      flash(`${whereText(b, c)}已经有棋子了，换一个空格吧。`);
    } else if (view.active >= 0 && b !== view.active) {
      flash(`这一手必须下第 ${view.active + 1} 宫（${boardPosText(view.active)}），不能下第 ${b + 1} 宫。`);
    } else {
      flash("这一格现在不能落子，点发亮的空格试试。");
    }
  }

  function focusCell(index) {
    const cell = cellAt(index);
    if (!cell || typeof cell.focus !== "function") return;
    focusIndex = index;
    cell.focus({ preventScroll: true });
    paint();
  }

  function closestCell(target) {
    return target && typeof target.closest === "function" ? target.closest(".ultimate-cell") : null;
  }

  function legalIndexesNow() {
    return view.legal.map(([b, c]) => b * 9 + c);
  }

  function moveFocusByKey(key) {
    const moves = legalIndexesNow();
    if (!moves.length) return false;
    const current = focusIndex >= 0 ? focusIndex : moves[0];
    const fromRow = Math.floor(current / 27) * 3 + Math.floor((current % 9) / 3);
    const fromCol = Math.floor((current % 27) / 9) * 3 + (current % 3);
    // global 9x9 coordinates: board (3x3) x cell (3x3)
    const globalRow = i => Math.floor(Math.floor(i / 9) / 3) * 3 + Math.floor((i % 9) / 3);
    const globalCol = i => Math.floor((Math.floor(i / 9) % 3)) * 3 + ((i % 9) % 3);
    void fromRow; void fromCol;
    if (key === "Home") { focusCell(moves[0]); return true; }
    if (key === "End") { focusCell(moves[moves.length - 1]); return true; }
    const dir = {
      ArrowLeft: [0, -1], ArrowRight: [0, 1], ArrowUp: [-1, 0], ArrowDown: [1, 0],
    }[key];
    if (!dir) return false;
    const curRow = globalRow(current);
    const curCol = globalCol(current);
    let best = -1;
    let bestKey = null;
    for (const i of moves) {
      if (i === current) continue;
      const gr = globalRow(i);
      const gc = globalCol(i);
      const dr = gr - curRow;
      const dc = gc - curCol;
      let primary;
      let secondary;
      if (dir[0] === 1) {
        if (dr <= 0) continue;
        primary = dr; secondary = Math.abs(dc);
      } else if (dir[0] === -1) {
        if (dr >= 0) continue;
        primary = -dr; secondary = Math.abs(dc);
      } else if (dir[1] === 1) {
        if (dc <= 0) continue;
        primary = dc; secondary = Math.abs(dr);
      } else {
        if (dc >= 0) continue;
        primary = -dc; secondary = Math.abs(dr);
      }
      const rank = [primary, secondary, gr, gc];
      if (bestKey === null || rank.some((v, k) => v !== bestKey[k] && (rank.slice(0, k).every((x, j) => x === bestKey[j])) && v < bestKey[k])) {
        // simple lexicographic compare
        let better = false;
        if (bestKey === null) better = true;
        else {
          for (let k = 0; k < rank.length; k++) {
            if (rank[k] !== bestKey[k]) { better = rank[k] < bestKey[k]; break; }
          }
        }
        if (better) { best = i; bestKey = rank; }
      }
    }
    if (best < 0) {
      // Wrap around the edges so keyboard players can always reach every target.
      const sorted = moves.slice().sort((a, b2) => {
        const ar = globalRow(a), ac = globalCol(a), br = globalRow(b2), bc = globalCol(b2);
        if (dir[0] === 1) return ar - br || ac - bc;
        if (dir[0] === -1) return br - ar || ac - bc;
        if (dir[1] === 1) return ac - bc || ar - br;
        return bc - ac || ar - br;
      });
      best = sorted[0];
    }
    if (best >= 0) {
      focusCell(best);
      announce(`焦点：${whereText(Math.floor(best / 9), best % 9)}。`);
      return true;
    }
    return false;
  }

  function onBoardClick(event) {
    if (destroyed) return;
    const cell = closestCell(event.target);
    if (!cell || !macro.contains(cell)) return;
    onCellActivate(Number(cell.dataset.board), Number(cell.dataset.cell));
  }

  function onBoardFocusIn(event) {
    const cell = closestCell(event.target);
    if (!cell || !macro.contains(cell)) return;
    const b = Number(cell.dataset.board);
    const c = Number(cell.dataset.cell);
    if (!integer(b) || !integer(c)) return;
    focusIndex = b * 9 + c;
    paint();
  }

  function onBoardKeyDown(event) {
    if (destroyed || event.defaultPrevented) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const activeEl = typeof document !== "undefined" ? document.activeElement : null;
    if (!activeEl || !macro.contains(activeEl)) return;
    const cell = closestCell(activeEl);
    if (!cell) return;
    if (event.repeat) return;
    if (event.key === "Enter" || event.key === " " || event.key === "Spacebar") {
      event.preventDefault();
      onCellActivate(Number(cell.dataset.board), Number(cell.dataset.cell));
      return;
    }
    if (event.key === "Escape") {
      if (notice) {
        clearNotice();
        paint();
        event.preventDefault();
      }
      return;
    }
    if (["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) {
      if (moveFocusByKey(event.key)) event.preventDefault();
    }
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
    if (notice && root.contains(document.activeElement)) {
      clearNotice();
      paint();
    }
  }

  listen(macro, "click", onBoardClick);
  listen(macro, "keydown", onBoardKeyDown);
  listen(macro, "focusin", onBoardFocusIn);
  listen(document, "keydown", onDocumentKeyDown);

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
      if (pending) pending = false;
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
    pending = false;
    notice = "";
    focusIndex = -1;
    if (stage.parentNode) stage.parentNode.removeChild(stage);
  }

  // First paint.
  lastSignature = "";
  update(room);
  return { update, destroy };
}

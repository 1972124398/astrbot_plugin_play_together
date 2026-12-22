// 四子棋 board renderer. Rules, gravity, wins and the AI all live on the
// server; this module only draws the public projection and submits `{ col }`
// through `api.move`.  Buttons are built once and patched on every update so
// keyboard focus and running drop animations survive the 1.8s state poll.
import { el } from "../ui.js";

const WIDTH = 7;
const HEIGHT = 6;
const HUMAN = 1;
const AI = 2;
const STATUSES = new Set(["playing", "user_won", "bot_won", "draw", "stopped"]);

const integer = value => typeof value === "number" && Number.isInteger(value);
const cellName = (col, row) => `第 ${col + 1} 列第 ${row + 1} 行`;

function prefersReducedMotion() {
  try {
    return typeof globalThis.matchMedia === "function"
      && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

function emptyBoard() {
  return Array.from({ length: HEIGHT }, () => Array(WIDTH).fill(0));
}

function normalizeBoard(value) {
  const board = emptyBoard();
  if (!Array.isArray(value)) return board;
  for (let row = 0; row < HEIGHT; row++) {
    const source = value[row];
    if (!Array.isArray(source)) continue;
    for (let col = 0; col < WIDTH; col++) {
      const piece = source[col];
      if (piece === 1 || piece === 2) board[row][col] = piece;
    }
  }
  return board;
}

function landingRow(board, col) {
  if (!integer(col) || col < 0 || col >= WIDTH) return -1;
  for (let row = HEIGHT - 1; row >= 0; row--) {
    if (board[row][col] === 0) return row;
  }
  return -1;
}

function normalizeMove(value) {
  if (!value || typeof value !== "object") return null;
  const { player, col, row } = value;
  if (!integer(player) || (player !== HUMAN && player !== AI)) return null;
  if (!integer(col) || col < 0 || col >= WIDTH) return null;
  if (!integer(row) || row < 0 || row >= HEIGHT) return null;
  return { player, col, row };
}

function normalizeWinning(value) {
  const cells = [];
  const seen = new Set();
  if (!Array.isArray(value)) return cells;
  for (const item of value) {
    let col;
    let row;
    if (Array.isArray(item) && item.length === 2) {
      [col, row] = item;
    } else if (item && typeof item === "object") {
      col = item.col;
      row = item.row;
    } else {
      continue;
    }
    if (!integer(col) || col < 0 || col >= WIDTH || !integer(row) || row < 0 || row >= HEIGHT) continue;
    const key = `${col},${row}`;
    if (seen.has(key)) continue;
    seen.add(key);
    cells.push([col, row]);
  }
  return cells;
}

function normalizeView(value) {
  const source = value && typeof value === "object" ? value : {};
  const board = normalizeBoard(source.board);
  const status = STATUSES.has(source.status) ? source.status : "playing";
  const next = source.next === "ai" ? "ai" : "human";
  const legal = [];
  if (Array.isArray(source.legal_columns)) {
    for (const col of source.legal_columns) {
      if (integer(col) && col >= 0 && col < WIDTH && !legal.includes(col)) legal.push(col);
    }
  }
  let moveCount = integer(source.move_count) && source.move_count >= 0 ? source.move_count : -1;
  if (moveCount < 0) {
    moveCount = 0;
    for (const row of board) for (const piece of row) if (piece) moveCount++;
  }
  return {
    board,
    status,
    next,
    legal,
    last: normalizeMove(source.last_move),
    winning: normalizeWinning(source.winning_cells),
    moveCount,
  };
}

// PvP rooms carry seat metadata from the shared room snapshot.  Solo rooms
// never set ``pvp`` and keep the original "你 / 伙伴" wording and turn logic.
function roomIsPvp(room) {
  return Boolean(room && (room.pvp === true || room?.view?.pvp === true));
}

function normalizeSeatNames(room) {
  const names = ["", ""];
  if (Array.isArray(room?.seats)) {
    for (const entry of room.seats) {
      if (!entry || typeof entry !== "object") continue;
      const seat = entry.seat;
      if ((seat === 0 || seat === 1) && typeof entry.name === "string" && entry.name.trim()) {
        names[seat] = entry.name.trim();
      }
    }
  }
  const fromView = room?.view?.seat_names;
  if (Array.isArray(fromView)) {
    for (let seat = 0; seat < 2; seat++) {
      if (!names[seat] && typeof fromView[seat] === "string" && fromView[seat].trim()) {
        names[seat] = fromView[seat].trim();
      }
    }
  }
  return [names[0] || "玩家 1", names[1] || "玩家 2"];
}

function normalizeMySeat(room) {
  if (room?.my_seat === 0 || room?.my_seat === 1) return room.my_seat;
  if (room?.spectator === true) return null;
  if (Array.isArray(room?.seats) && room?.player_id) {
    const mine = room.seats.find(entry => entry && (entry.player_id || entry.id) === room.player_id);
    if (mine && (mine.seat === 0 || mine.seat === 1)) return mine.seat;
  }
  return null;
}

export function render(root, room, api) {
  let currentRoom = room;
  let phase = room?.phase || "playing";
  let view = normalizeView(room?.view);
  let pvp = roomIsPvp(room);
  let spectator = pvp && room?.spectator === true;
  let seatNames = normalizeSeatNames(room);
  let mySeat = pvp ? normalizeMySeat(room) : null;
  let pending = false;
  let previewCol = -1;
  let initialized = false;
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

  // -------------------------------------------------------------------- DOM
  const stage = el("div", "c4-stage");
  stage.setAttribute("aria-label", "四子棋对局");
  const layout = el("div", "c4-layout");

  const side = el("aside", "c4-side");
  side.setAttribute("aria-label", "四子棋对局信息");
  const eyebrow = el("p", "c4-eyebrow", "四子棋 · Connect Four");
  const title = el("h2", "c4-title", "四子连珠，落子有声");
  const intro = el("p", "c4-intro", "点任意一列，棋子会顺着重力落到最低的空位。横、竖或斜线先连成四子就赢，下满则为和棋。");

  const banner = el("p", "c4-banner");
  banner.setAttribute("aria-hidden", "true");
  banner.hidden = true;

  function playerCard(role, name, piece, order) {
    const item = el("div", "c4-player");
    item.dataset.role = role;
    const swatch = el("span", `c4-swatch ${role === "human" ? "is-you" : "is-ai"}`);
    swatch.setAttribute("aria-hidden", "true");
    const copy = el("span", "c4-player-copy");
    const nameNode = el("strong", "", name);
    copy.append(nameNode, el("small", "", `${piece} · ${order}`));
    const tag = el("span", "c4-player-tag");
    item.append(swatch, copy, tag);
    return { item, tag, name: nameNode };
  }

  const players = el("div", "c4-players");
  players.setAttribute("aria-label", "对局双方");
  const humanCard = playerCard("human", "你", "琥珀子", "先手");
  const aiCard = playerCard("ai", "伙伴", "月白子", "后手");
  players.append(humanCard.item, aiCard.item);

  const statusRow = el("div", "c4-status-row");
  const status = el("p", "c4-status", "轮到你落子。");
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  const meta = el("p", "c4-meta");
  const countValue = el("strong", "", "0");
  meta.append("已落 ", countValue, " 手");
  statusRow.append(status, meta);

  const lastNote = el("p", "c4-last", "还没有落子，你先请。");
  const tip = el("p", "c4-tip", "点击任意一列，或按数字键 1–7 落子；← → 切换列，Enter 确认。");
  side.append(eyebrow, title, intro, banner, players, statusRow, lastNote, tip);

  // ---- board ----------------------------------------------------------------
  const boardWrap = el("div", "c4-board-wrap");
  const frame = el("div", "c4-board-frame");
  const columnsBar = el("div", "c4-columns");
  columnsBar.setAttribute("role", "group");
  columnsBar.setAttribute("aria-label", "选择落子列");
  const columnButtons = [];
  const columnUnits = [];
  for (let col = 0; col < WIDTH; col++) {
    const button = el("button", "c4-col-button");
    button.type = "button";
    button.dataset.col = String(col);
    button.setAttribute("aria-keyshortcuts", String(col + 1));
    // Narrow columns show a big numeral with a small unit; the full
    // "第 N 列，落子到第 M 行" wording lives in the button's aria-label.
    const digit = el("span", "c4-col-digit", String(col + 1));
    digit.setAttribute("aria-hidden", "true");
    const unit = el("span", "c4-col-unit", "列");
    unit.setAttribute("aria-hidden", "true");
    button.append(digit, unit);
    listen(button, "click", () => submit(col));
    listen(button, "pointerenter", () => setPreview(col));
    listen(button, "pointerleave", () => {
      if (previewCol === col) setPreview(-1);
    });
    listen(button, "focus", () => setPreview(col));
    listen(button, "blur", () => {
      if (previewCol === col) setPreview(-1);
    });
    columnButtons.push(button);
    columnUnits.push(unit);
    columnsBar.append(button);
  }

  const board = el("div", "c4-board");
  board.setAttribute("role", "group");
  board.setAttribute("aria-label", "四子棋盘，7 列 6 行；点击任意一列落子");
  const cells = [];
  for (let row = 0; row < HEIGHT; row++) {
    for (let col = 0; col < WIDTH; col++) {
      const cell = el("button", "c4-cell");
      cell.type = "button";
      cell.tabIndex = -1;
      cell.dataset.col = String(col);
      cell.dataset.row = String(row);
      cell.dataset.piece = "0";
      listen(cell, "click", () => submit(col));
      cells.push(cell);
      board.append(cell);
    }
  }

  function onBoardPointer(event) {
    const target = event.target;
    const cell = target && typeof target.closest === "function" ? target.closest(".c4-cell") : null;
    if (!cell || !board.contains(cell)) return;
    setPreview(Number(cell.dataset.col));
  }
  listen(board, "pointerover", onBoardPointer);
  listen(board, "pointerleave", () => setPreview(-1));

  frame.append(columnsBar, board);
  boardWrap.append(frame);
  layout.append(side, boardWrap);
  stage.append(layout);
  root.append(stage);

  // ----------------------------------------------------------------- state
  function refreshMode() {
    pvp = roomIsPvp(currentRoom);
    spectator = pvp && currentRoom?.spectator === true;
    seatNames = normalizeSeatNames(currentRoom);
    mySeat = pvp ? normalizeMySeat(currentRoom) : null;
  }

  function seatName(seat) {
    return seatNames[seat === 1 ? 1 : 0];
  }

  function moverName(player) {
    return seatName(player === AI ? 1 : 0);
  }

  function currentTurnSeat() {
    if (pvp) {
      const turn = currentRoom?.turn_seat;
      if (turn === 0 || turn === 1) return turn;
    }
    return view.next === "ai" ? 1 : 0;
  }

  function myTurnNow() {
    if (phase !== "playing" || view.status !== "playing") return false;
    if (pvp) {
      if (spectator) return false;
      if (currentRoom?.my_turn === true) return true;
      if (currentRoom?.my_turn === false) return false;
      // Older/partial snapshots may omit my_turn; fall back to seat identity.
      return mySeat !== null && currentTurnSeat() === mySeat;
    }
    return view.next === "human";
  }

  function playableNow() {
    return !destroyed && !pending && myTurnNow();
  }

  function legalNow(col) {
    if (!playableNow()) return false;
    if (!integer(col) || col < 0 || col >= WIDTH || !view.legal.includes(col)) return false;
    return landingRow(view.board, col) !== -1;
  }

  function paintPreview() {
    for (let col = 0; col < WIDTH; col++) {
      const active = previewCol === col;
      columnButtons[col].classList.toggle("is-preview", active);
      const landing = active ? landingRow(view.board, col) : -1;
      for (let row = 0; row < HEIGHT; row++) {
        const cell = cells[row * WIDTH + col];
        cell.classList.toggle("is-preview-col", active);
        cell.classList.toggle("is-preview", active && row === landing);
      }
    }
  }

  function setPreview(col) {
    if (destroyed) return;
    const next = integer(col) && legalNow(col) ? col : -1;
    if (next === previewCol) return;
    previewCol = next;
    paintPreview();
  }

  function columnLabel(col, landing, enabled) {
    if (enabled) return `第 ${col + 1} 列，落子到第 ${landing + 1} 行`;
    if (landing === -1) return `第 ${col + 1} 列已满，不能落子`;
    if (phase === "paused") return `第 ${col + 1} 列，对局已暂停`;
    if (phase === "invite") return pvp ? `第 ${col + 1} 列，等待另一位朋友加入` : `第 ${col + 1} 列，等待开局`;
    if (phase === "finished" || view.status !== "playing") return `第 ${col + 1} 列，本局已结束`;
    if (pending) return `第 ${col + 1} 列，正在落子，请稍候`;
    if (pvp) {
      if (spectator) return `第 ${col + 1} 列，观战中`;
      if (myTurnNow()) return `第 ${col + 1} 列，现在还不能落子`;
      return `第 ${col + 1} 列，等待 ${seatName(currentTurnSeat())} 落子`;
    }
    return `第 ${col + 1} 列，等待伙伴落子`;
  }

  function cellLabel(col, row, piece, enabled, landing, isLast, isWinning) {
    const where = `第 ${col + 1} 列第 ${row + 1} 行`;
    let owner = "空位";
    if (piece === HUMAN) owner = pvp ? `${seatName(0)}的琥珀子` : "你的琥珀子";
    else if (piece === AI) owner = pvp ? `${seatName(1)}的月白子` : "伙伴的月白子";
    const marks = [];
    if (isLast) marks.push("最后一手");
    if (isWinning) marks.push("四连之一");
    const suffix = marks.length ? `，${marks.join("，")}` : "";
    if (enabled) return `${where}，${owner}${suffix}；点击在第 ${col + 1} 列落子，落在第 ${landing + 1} 行`;
    return `${where}，${owner}${suffix}`;
  }

  function statusLine(playable) {
    if (phase === "paused") return "对局已暂停，点“继续游戏”接着下。";
    if (phase === "invite") return pvp ? "等待另一位朋友加入，人齐后即可开始。" : "等待游戏开始。";
    if (phase === "finished" || view.status !== "playing") {
      if (pvp) {
        if (view.status === "user_won") {
          return view.winning.length ? `${seatName(0)} 连成四子，拿下这局！` : `${seatName(0)} 拿下这局。`;
        }
        if (view.status === "bot_won") {
          return view.winning.length ? `${seatName(1)} 连成四子，拿下这局！` : `${seatName(1)} 拿下这局。`;
        }
        if (view.status === "draw") return "棋盘下满，这局和棋。";
        if (view.status === "stopped") return "这局先收在这里，想再玩就点“再来一局”。";
        return "这局已经结束。";
      }
      if (view.status === "user_won") return "四子连成一线，这局你赢了！";
      if (view.status === "bot_won") return "伙伴连成四子，这局伙伴赢了。";
      if (view.status === "draw") return "棋盘下满，这局和棋。";
      if (view.status === "stopped") return "这局先收在这里，想再玩就点“再来一局”。";
      return "这局已经结束。";
    }
    if (pending) return "正在落子……";
    if (pvp) {
      const current = seatName(currentTurnSeat());
      if (spectator) return `观战中，静候 ${current} 落子。`;
      if (!myTurnNow()) return `等待 ${current} 落子…`;
      if (!playable) return "现在还不能落子。";
      return "轮到你落子。";
    }
    if (view.next === "ai") return "伙伴正在想下一步……";
    if (!playable) return "现在还不能落子。";
    return "轮到你落子。";
  }

  function statusTone() {
    if (phase === "paused") return "paused";
    if (phase === "invite") return "waiting";
    if (phase === "finished" || view.status !== "playing") return "result";
    if (pending) return "pending";
    if (pvp) {
      if (spectator) return "spectating";
      return myTurnNow() ? "playing" : "waiting";
    }
    if (view.next === "ai") return "thinking";
    return "playing";
  }

  function refreshInteractive() {
    if (destroyed) return;
    const playable = playableNow();
    const legal = new Set();
    for (const col of view.legal) {
      if (landingRow(view.board, col) !== -1) legal.add(col);
    }
    const landings = Array.from({ length: WIDTH }, (_, col) => landingRow(view.board, col));
    const winning = new Set(view.winning.map(([col, row]) => `${col},${row}`));
    const last = view.last;

    for (let col = 0; col < WIDTH; col++) {
      const button = columnButtons[col];
      const landing = landings[col];
      const enabled = playable && legal.has(col);
      if (button.disabled !== !enabled) button.disabled = !enabled;
      button.dataset.gameDisabled = String(!enabled);
      button.classList.toggle("is-full", landing === -1);
      button.classList.toggle("is-last-col", Boolean(last && last.col === col));
      setText(columnUnits[col], landing === -1 ? "满" : "列");
      setAttribute(button, "aria-label", columnLabel(col, landing, enabled));
    }

    for (let row = 0; row < HEIGHT; row++) {
      for (let col = 0; col < WIDTH; col++) {
        const cell = cells[row * WIDTH + col];
        const piece = view.board[row][col];
        const colEnabled = playable && legal.has(col);
        if (cell.disabled !== !colEnabled) cell.disabled = !colEnabled;
        cell.dataset.gameDisabled = String(!colEnabled);
        const isLanding = colEnabled && row === landings[col];
        const isLast = Boolean(last && last.col === col && last.row === row);
        const isWinning = winning.has(`${col},${row}`);
        cell.classList.toggle("is-landing", isLanding);
        cell.classList.toggle("is-last", isLast);
        cell.classList.toggle("is-winning", isWinning);
        setAttribute(cell, "aria-label", cellLabel(col, row, piece, colEnabled, landings[col], isLast, isWinning));
      }
    }

    const activeTurn = phase === "playing" && view.status === "playing";
    const turnSeat = activeTurn ? currentTurnSeat() : null;
    const humanTurn = turnSeat === 0;
    const aiTurn = turnSeat === 1;

    board.dataset.playing = String(playable);
    stage.dataset.phase = phase;
    stage.dataset.status = view.status;
    stage.dataset.turn = view.next;
    stage.dataset.pending = String(pending);
    stage.dataset.mode = pvp ? "pvp" : "solo";
    stage.dataset.mySeat = mySeat === null ? "" : String(mySeat);
    stage.dataset.spectator = String(spectator);
    stage.dataset.turnSeat = turnSeat === null ? "" : String(turnSeat);
    stage.classList.toggle("is-pending", pending);
    stage.classList.toggle("is-finished", phase === "finished" || view.status !== "playing");
    const opponentTurn = activeTurn && (pvp
      ? (!spectator && mySeat !== null && turnSeat !== mySeat)
      : view.next === "ai");
    stage.classList.toggle("is-opponent-turn", opponentTurn);

    humanCard.item.classList.toggle("is-turn", humanTurn);
    aiCard.item.classList.toggle("is-turn", aiTurn);
    humanCard.item.classList.toggle("is-winner", view.status === "user_won");
    aiCard.item.classList.toggle("is-winner", view.status === "bot_won");
    if (pvp) {
      setText(humanCard.name, seatName(0));
      setText(aiCard.name, seatName(1));
      humanCard.name.title = seatName(0);
      aiCard.name.title = seatName(1);
      for (const card of [humanCard, aiCard]) {
        card.name.style.overflow = "hidden";
        card.name.style.textOverflow = "ellipsis";
        card.name.style.maxWidth = "100%";
      }
      const seatTag = seat => {
        if (turnSeat === seat) return !spectator && mySeat === seat && !pending ? "该你了" : "落子中";
        return !spectator && mySeat === seat ? "你" : "";
      };
      setText(humanCard.tag, seatTag(0));
      setText(aiCard.tag, seatTag(1));
      setText(tip, spectator
        ? "观战中：你可以看两位玩家轮流落子，棋盘只读。"
        : "轮到你时，点击任意一列或按数字键 1–7 落子；← → 切换列，Enter 确认。");
      setAttribute(players, "aria-label",
        `对局双方：${seatName(0)}（琥珀子，先手）、${seatName(1)}（月白子，后手）`);
      // The ribbon is nowrap by default; long player names may wrap inside the rail.
      banner.style.maxWidth = "100%";
      banner.style.whiteSpace = "normal";
      banner.style.overflowWrap = "anywhere";
    } else {
      setText(humanCard.tag, humanTurn ? (pending ? "落子中" : "该你了") : "");
      setText(aiCard.tag, aiTurn ? "思考中" : "");
      setText(humanCard.name, "你");
      setText(aiCard.name, "伙伴");
      humanCard.name.removeAttribute("title");
      aiCard.name.removeAttribute("title");
      for (const card of [humanCard, aiCard]) {
        card.name.style.removeProperty("overflow");
        card.name.style.removeProperty("text-overflow");
        card.name.style.removeProperty("max-width");
      }
      setText(tip, "点击任意一列，或按数字键 1–7 落子；← → 切换列，Enter 确认。");
      setAttribute(players, "aria-label", "对局双方");
      banner.style.removeProperty("max-width");
      banner.style.removeProperty("white-space");
      banner.style.removeProperty("overflow-wrap");
    }

    setText(countValue, String(view.moveCount));
    setText(lastNote, pvp
      ? (last
        ? `最近一手：${moverName(last.player)} · ${cellName(last.col, last.row)}`
        : (phase === "playing" && view.status === "playing"
          ? `还没有落子，${seatName(0)} 先请。`
          : "本局还没有落子。"))
      : (last
        ? `最近一手：${last.player === HUMAN ? "你" : "伙伴"} · ${cellName(last.col, last.row)}`
        : "还没有落子，你先请。"));

    setText(status, statusLine(playable));
    status.dataset.tone = statusTone();

    let bannerText = "";
    if (pvp) {
      // PvP never speaks as "你 / 伙伴"; show the winning seat's name instead.
      const four = view.winning.length > 0;
      if (view.status === "user_won") bannerText = `${four ? "四子连珠" : "本局结束"} · ${seatName(0)} 胜`;
      else if (view.status === "bot_won") bannerText = `${four ? "四子连珠" : "本局结束"} · ${seatName(1)} 胜`;
      else if (view.status === "draw") bannerText = "棋盘下满 · 和棋";
      else if (view.status === "stopped") bannerText = "本局已收在这里";
      else if (phase === "finished") bannerText = "本局已结束";
    } else {
      if (view.status === "user_won") bannerText = "四子连珠 · 你赢了";
      else if (view.status === "bot_won") bannerText = "四子连珠 · 伙伴赢了";
      else if (view.status === "draw") bannerText = "棋盘下满 · 和棋";
      else if (view.status === "stopped") bannerText = "本局已收在这里";
      else if (phase === "finished") bannerText = "本局已结束";
    }
    banner.hidden = !bannerText;
    if (bannerText) {
      setText(banner, bannerText);
      banner.dataset.status = view.status === "playing" ? "finished" : view.status;
      banner.dataset.role = view.status === "user_won" ? "user" : view.status === "bot_won" ? "ai" : "none";
    }

    if (previewCol >= 0 && !(playable && legal.has(previewCol))) previewCol = -1;
    paintPreview();
  }

  function syncPieces(previous, sameSession) {
    const newlyPlaced = new Set();
    if (sameSession && view.last && view.moveCount === previous.moveCount + 1) {
      let changes = 0;
      let changed = null;
      for (let row = 0; row < HEIGHT; row++) {
        for (let col = 0; col < WIDTH; col++) {
          if (previous.board[row][col] !== view.board[row][col]) {
            changes++;
            changed = [col, row];
          }
        }
      }
      const last = view.last;
      if (changes === 1 && changed && changed[0] === last.col && changed[1] === last.row
          && previous.board[last.row][last.col] === 0 && view.board[last.row][last.col] === last.player) {
        newlyPlaced.add(`${last.col},${last.row}`);
      }
    }
    const reduced = prefersReducedMotion();
    for (let row = 0; row < HEIGHT; row++) {
      for (let col = 0; col < WIDTH; col++) {
        const cell = cells[row * WIDTH + col];
        const piece = view.board[row][col];
        if (Number(cell.dataset.piece || "0") === piece) continue;
        cell.dataset.piece = String(piece);
        cell.replaceChildren();
        if (!piece) continue;
        const node = el("span", `c4-piece ${piece === HUMAN ? "is-you" : "is-ai"}`);
        node.setAttribute("aria-hidden", "true");
        if (newlyPlaced.has(`${col},${row}`) && !reduced) {
          node.style.setProperty("--c4-fall", String((row + 1) * 1.3));
          node.style.setProperty("--c4-drop-duration", `${390 + (row + 1) * 28}ms`);
          node.classList.add("is-dropping");
          node.addEventListener("animationend", () => node.classList.remove("is-dropping"), { once: true });
        }
        cell.append(node);
      }
    }
  }

  function update(nextRoom) {
    if (destroyed) return;
    const previous = view;
    const wasInitialized = initialized;
    currentRoom = nextRoom || currentRoom;
    phase = currentRoom?.phase || "playing";
    view = normalizeView(currentRoom?.view);
    refreshMode();
    syncPieces(previous, wasInitialized);
    refreshInteractive();
    initialized = true;
  }

  // ------------------------------------------------------------- submissions
  function submit(col) {
    if (destroyed || pending) return false;
    if (!legalNow(col)) return false;
    const button = columnButtons[col];
    if (!button || button.disabled || button.dataset.gameDisabled === "true") return false;
    pending = true;
    previewCol = -1;
    refreshInteractive();
    let request;
    try {
      request = api.move({ col });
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

  // ---------------------------------------------------------------- keyboard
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
    if (event.repeat) return;
    const raw = typeof event.key === "string" ? event.key : "";
    if (raw.length === 1 && raw >= "1" && raw <= "7") {
      if (submit(Number(raw) - 1)) event.preventDefault();
      return;
    }
    if (raw !== "ArrowLeft" && raw !== "ArrowRight") return;
    const enabled = [];
    for (let col = 0; col < WIDTH; col++) {
      const button = columnButtons[col];
      if (!button.disabled && button.dataset.gameDisabled !== "true") enabled.push(col);
    }
    if (!enabled.length) return;
    event.preventDefault();
    const active = columnButtons.indexOf(document.activeElement);
    const direction = raw === "ArrowRight" ? 1 : -1;
    let pick;
    if (active === -1) {
      pick = enabled[direction > 0 ? 0 : enabled.length - 1];
    } else {
      const current = enabled.indexOf(active);
      if (current === -1) {
        pick = enabled.find(col => (direction > 0 ? col > active : col < active));
        if (pick === undefined) pick = enabled[direction > 0 ? 0 : enabled.length - 1];
      } else {
        pick = enabled[(current + direction + enabled.length) % enabled.length];
      }
    }
    const button = columnButtons[pick];
    if (button && typeof button.focus === "function") button.focus({ preventScroll: true });
    setPreview(pick);
  }

  listen(document, "keydown", onKeydown);

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    for (const [target, type, handler, options] of listeners) target.removeEventListener(type, handler, options);
    listeners.length = 0;
    previewCol = -1;
    pending = false;
  }

  update(room);
  return { update, destroy };
}

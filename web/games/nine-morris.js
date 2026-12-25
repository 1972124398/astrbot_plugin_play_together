// 九子棋（Nine Men's Morris）前端渲染器。
//
// 规则、成三/提子、飞子、40 手和棋、AI 与提示都在服务端 nine_morris.py 里；
// 本模块只绘制 public 视图，并把玩家点选的
//   { action: "place", point } / { action: "move", from, to } / { action: "remove", point }
// 通过 `api.move(...)` 提交。
//
// 设计要点：
//   * 7×7 网格上的 24 个落点（data-row/data-col = 网格坐标 0..6），三层方环 +
//     四条辐条用内联 SVG 金线画出；深色漆木/织锦底 + 青瓷青子 + 朱砂朱子，
//     圆环（青）/ 菱形切面（朱）+「青」「朱」小字 + 颜色三重区分；
//   * 落子阶段：空点 .is-target 直接发 place（点已占点只给本地提示）；
//   * 行棋阶段：先点/Enter 自己可动的 .is-movable 子选中（.is-selected），
//     再点其合法目标 .is-target 发 move from→to；点另一枚己子可切换选中；
//     在盘恰 3 子时任意空点都是目标（飞子）；
//   * 提子阶段（must_remove）：只有 .is-removable 的对方子可点，发 remove；
//     被禁的成三子、己子、空点都只给本地提示，不发请求；
//   * 可操作点（data-legal="true"）全部 tabIndex=0，其余 -1；方向键 / Home /
//     End 在可操作点间移动焦点，Enter / 空格执行，Esc 取消选中/提示；
//   * 只让服务端视图决定结果：当前视角的状态、PvP 席 0/席 1 的胜负镜像、
//     旁观只读、paused / stopped / finished 的全部处理都在这里；
//   * 同时从 points/stage/unplaced/next/must_remove/quiet_moves 再推导一遍
//     mills / removable / legal / flying / 终局，fixture 缺字段也能正确显示。
import { el } from "../ui.js";

const POINT_COUNT = 24;
const QING = 1;
const ZHU = 2;
const QUIET_LIMIT = 40;
const RECENT_LIMIT = 12;
const STATUSES = new Set(["playing", "user_won", "bot_won", "draw", "stopped"]);
const TERMINAL = new Set(["user_won", "bot_won", "draw", "stopped"]);
const RESULT_STATUSES = new Set(["user_won", "bot_won", "draw"]);
const END_REASONS = new Set(["fewer_than_three", "no_moves", "move_limit", "resigned", "abandoned"]);

// Point -> (row, col) on the 7x7 grid (0-based); clockwise on each ring.
const COORDS = [
  [0, 0], [0, 3], [0, 6], [3, 6], [6, 6], [6, 3], [6, 0], [3, 0],
  [1, 1], [1, 3], [1, 5], [3, 5], [5, 5], [5, 3], [5, 1], [3, 1],
  [2, 2], [2, 3], [2, 4], [3, 4], [4, 4], [4, 3], [4, 2], [3, 2],
];

// The 16 mill lines: four per ring + the four spoke lines.
const MILLS = [
  [0, 1, 2], [2, 3, 4], [4, 5, 6], [6, 7, 0],
  [8, 9, 10], [10, 11, 12], [12, 13, 14], [14, 15, 8],
  [16, 17, 18], [18, 19, 20], [20, 21, 22], [22, 23, 16],
  [1, 9, 17], [3, 11, 19], [5, 13, 21], [7, 15, 23],
];

const NEIGHBORS = (() => {
  const adjacency = Array.from({ length: POINT_COUNT }, () => new Set());
  const rings = [
    [0, 1, 2, 3, 4, 5, 6, 7], [8, 9, 10, 11, 12, 13, 14, 15],
    [16, 17, 18, 19, 20, 21, 22, 23],
  ];
  const link = (a, b) => { adjacency[a].add(b); adjacency[b].add(a); };
  for (const ring of rings) for (let i = 0; i < 8; i++) link(ring[i], ring[(i + 1) % 8]);
  for (const spoke of [[1, 9, 17], [3, 11, 19], [5, 13, 21], [7, 15, 23]]) {
    link(spoke[0], spoke[1]);
    link(spoke[1], spoke[2]);
  }
  return adjacency.map(set => [...set].sort((a, b) => a - b));
})();

const integer = value => typeof value === "number" && Number.isInteger(value);
const isQing = piece => piece === QING;
const pieceName = piece => (piece === QING ? "青子" : piece === ZHU ? "朱子" : "空位");
const rowColText = point => `第 ${COORDS[point][0] + 1} 行第 ${COORDS[point][1] + 1} 列`;
const pointText = point => `第 ${point} 点（${rowColText(point)}）`;
const clampInt = (value, low, high, fallback) => {
  if (!integer(value)) return fallback;
  return Math.max(low, Math.min(high, value));
};

function prefersReducedMotion() {
  try {
    return typeof globalThis.matchMedia === "function"
      && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

// ------------------------------------------------------------------ normalize
function normalizePoints(raw) {
  const points = new Array(POINT_COUNT).fill(0);
  if (Array.isArray(raw)) {
    for (let i = 0; i < Math.min(POINT_COUNT, raw.length); i++) {
      const value = raw[i];
      if (value === QING || value === ZHU) points[i] = value;
    }
  }
  return points;
}

function millLinesFor(points, side) {
  const lines = [];
  for (const line of MILLS) {
    if (points[line[0]] === side && points[line[1]] === side && points[line[2]] === side) {
      lines.push(line.slice());
    }
  }
  return lines;
}

function validSupply(value) {
  return integer(value) && value >= 0 && value <= 9 ? value : null;
}

function normalizeAction(raw) {
  if (!raw || typeof raw !== "object") return null;
  const action = raw.action;
  if (action !== "place" && action !== "move" && action !== "remove") return null;
  let seat = raw.seat === 0 || raw.seat === 1 ? raw.seat : null;
  const rawPiece = raw.piece === QING || raw.piece === ZHU ? raw.piece : null;
  if (seat === null && rawPiece !== null) seat = rawPiece - 1;
  if (seat === null) return null;
  const piece = seat + 1;
  const point = integer(raw.point) && raw.point >= 0 && raw.point < POINT_COUNT ? raw.point : null;
  if (action === "move") {
    const from = integer(raw.from) && raw.from >= 0 && raw.from < POINT_COUNT ? raw.from : null;
    const to = integer(raw.to) && raw.to >= 0 && raw.to < POINT_COUNT ? raw.to : null;
    if (from === null || to === null) return null;
    return { action, seat, piece, from, to };
  }
  if (point === null) return null;
  const record = { action, seat, piece, point };
  if (action === "remove") {
    record.removed = 3 - piece;
    record.removed_seat = 1 - seat;
  }
  return record;
}

function sanitizeEndReason(status, rawReason) {
  if (status === "stopped") return "abandoned";
  if (status === "draw") return "move_limit";
  if (status === "user_won" || status === "bot_won") {
    return rawReason === "fewer_than_three" || rawReason === "no_moves" || rawReason === "resigned"
      ? rawReason : "";
  }
  return "";
}

function normalActions(points, stage, unplaced, next, flying) {
  const actions = [];
  const side = next === "human" ? QING : ZHU;
  const other = side === QING ? ZHU : QING;
  const seat = side - 1;
  if (stage === "placing") {
    if (unplaced[next] > 0) {
      for (let p = 0; p < POINT_COUNT; p++) {
        if (points[p] === 0) actions.push({ action: "place", point: p, seat, piece: side });
      }
    }
    return actions;
  }
  for (let from = 0; from < POINT_COUNT; from++) {
    if (points[from] !== side) continue;
    const targets = flying ? Array.from({ length: POINT_COUNT }, (_, i) => i) : NEIGHBORS[from];
    for (const to of targets) {
      if (points[to] === 0) actions.push({ action: "move", from, to, seat, piece: side });
    }
  }
  void other;
  return actions;
}

function normalizeView(room) {
  const source = room && room.view && typeof room.view === "object" ? room.view : {};
  const points = normalizePoints(source.points);
  const onBoard = { human: 0, ai: 0 };
  for (const value of points) {
    if (value === QING) onBoard.human += 1;
    else if (value === ZHU) onBoard.ai += 1;
  }
  const rawStage = source.stage === "moving" || source.stage === "placing" ? source.stage : "";
  const rawUnplaced = source.unplaced !== undefined ? source.unplaced : source.pieces_to_place;
  const supplyFallback = {
    human: Math.max(0, 9 - onBoard.human),
    ai: Math.max(0, 9 - onBoard.ai),
  };
  let unplaced = { ...supplyFallback };
  let hasUnplaced = false;
  if (Array.isArray(rawUnplaced) && rawUnplaced.length >= 2) {
    const human = validSupply(rawUnplaced[0]);
    const ai = validSupply(rawUnplaced[1]);
    if (human !== null && ai !== null) {
      unplaced = { human, ai };
      hasUnplaced = true;
    }
  } else if (rawUnplaced && typeof rawUnplaced === "object") {
    const human = validSupply(rawUnplaced.human);
    const ai = validSupply(rawUnplaced.ai);
    if (human !== null || ai !== null) {
      const base = rawStage === "moving" ? { human: 0, ai: 0 } : supplyFallback;
      unplaced = { human: human !== null ? human : base.human, ai: ai !== null ? ai : base.ai };
      hasUnplaced = true;
    }
  }
  if (!hasUnplaced) {
    unplaced = rawStage === "moving" ? { human: 0, ai: 0 } : { ...supplyFallback };
  }
  // unplaced is authoritative: anything left to place means "placing".
  const stage = (unplaced.human > 0 || unplaced.ai > 0) ? "placing" : "moving";
  const totals = {
    human: onBoard.human + unplaced.human,
    ai: onBoard.ai + unplaced.ai,
  };
  const flying = {
    human: stage === "moving" && onBoard.human === 3,
    ai: stage === "moving" && onBoard.ai === 3,
  };
  const mills = { human: millLinesFor(points, QING), ai: millLinesFor(points, ZHU) };
  const millBySide = {
    human: new Set(mills.human.flat()),
    ai: new Set(mills.ai.flat()),
  };
  const millPoints = new Set([...millBySide.human, ...millBySide.ai]);

  let status = STATUSES.has(source.status) ? source.status : "playing";
  let finished = TERMINAL.has(status);
  let endReason = finished ? sanitizeEndReason(status, source.end_reason) : "";
  let winner = status === "user_won" ? "human" : status === "bot_won" ? "ai" : "";
  let next = source.next === "ai" ? "ai" : "human";
  const quietMoves = clampInt(source.quiet_moves, 0, QUIET_LIMIT, 0);
  const otherName = next === "human" ? "ai" : "human";
  let mustRemove = source.must_remove === true && !finished;
  if (mustRemove && onBoard[otherName] === 0) mustRemove = false;
  let removable = [];
  if (mustRemove && onBoard[otherName] > 0) {
    const oppPieces = [];
    for (let p = 0; p < POINT_COUNT; p++) if (points[p] === (next === "human" ? ZHU : QING)) oppPieces.push(p);
    const free = oppPieces.filter(p => !millBySide[otherName].has(p));
    removable = free.length ? free : oppPieces;
    if (!removable.length) mustRemove = false;
  }
  let legal = [];
  if (!finished) {
    if (totals.human < 3 || totals.ai < 3) {
      if (totals.human < 3 && totals.ai < 3) winner = totals.human >= totals.ai ? "human" : "ai";
      else winner = totals.human < 3 ? "ai" : "human";
      status = winner === "human" ? "user_won" : "bot_won";
      endReason = "fewer_than_three";
      finished = true;
    } else if (mustRemove) {
      const side = next === "human" ? QING : ZHU;
      const seat = side - 1;
      legal = removable.map(point => ({
        action: "remove", point, seat, piece: side, removed: 3 - side, removed_seat: 1 - seat,
      }));
    } else {
      legal = normalActions(points, stage, unplaced, next, flying[next]);
      if (stage === "moving" && quietMoves >= QUIET_LIMIT) {
        status = "draw";
        endReason = "move_limit";
        finished = true;
      } else if (stage === "moving" && legal.length === 0) {
        winner = next === "human" ? "ai" : "human";
        status = winner === "human" ? "user_won" : "bot_won";
        endReason = "no_moves";
        finished = true;
      }
    }
  }
  if (finished) {
    if (!winner) winner = status === "user_won" ? "human" : status === "bot_won" ? "ai" : "";
    if (!endReason) endReason = sanitizeEndReason(status, "");
    legal = [];
    mustRemove = false;
    removable = [];
    next = "finished";
  }

  const recent = [];
  if (Array.isArray(source.recent_actions)) {
    for (const item of source.recent_actions.slice(-RECENT_LIMIT)) {
      const record = normalizeAction(item);
      if (record) recent.push(record);
    }
  }
  let lastAction = normalizeAction(source.last_action);
  if (!lastAction && recent.length) lastAction = { ...recent[recent.length - 1] };

  const pvp = source.pvp === true;
  let seatNames = ["你", "伙伴"];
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
    points,
    stage,
    next,
    mustRemove,
    removable,
    legal,
    mills,
    millBySide,
    millPoints,
    unplaced,
    onBoard,
    totals,
    flying,
    quietMoves,
    quietLimit: QUIET_LIMIT,
    moveCount: clampInt(source.move_count, 0, 10000000, 0),
    status,
    outcome: finished ? status : "",
    finished,
    endReason,
    winner,
    lastAction,
    recent,
    pvp,
    seatNames,
  };
}

function stateSignature(phase, view) {
  return [
    phase, view.status, view.next, view.stage, view.mustRemove ? 1 : 0, view.moveCount,
    view.quietMoves, view.points.join(""), view.unplaced.human, view.unplaced.ai,
    view.removable.join(","), view.legal.length,
    view.lastAction ? `${view.lastAction.action}:${view.lastAction.seat}:${view.lastAction.point ?? ""}:${view.lastAction.from ?? ""}:${view.lastAction.to ?? ""}` : "",
  ].join("~");
}

// ------------------------------------------------------------------ renderer
export function render(root, room, api) {
  let currentRoom = room;
  let phase = room?.phase || "playing";
  let view = normalizeView(room);
  let destroyed = false;
  let pending = false;
  let notice = "";
  let noticeTimer = 0;
  let selected = null;
  let lastSignature = "";
  let keyboardNav = false;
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
  const toggle = (node, name, on) => {
    if (node.classList.contains(name) !== Boolean(on)) node.classList.toggle(name, Boolean(on));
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
    if (!isPvpRoom() && !isParty()) return null;
    const seat = currentRoom?.my_seat;
    const limit = isPvpRoom() ? 2 : 4;
    return integer(seat) && seat >= 0 && seat < limit ? seat : null;
  }
  function seatNames() {
    if (!isPvpRoom()) return isParty() ? ["青方小队", "伙伴"] : ["你", "伙伴"];
    const names = (view.seatNames || ["玩家 1", "玩家 2"]).slice(0, 2);
    if (Array.isArray(currentRoom?.seats)) {
      for (const entry of currentRoom.seats) {
        if (!entry || typeof entry !== "object") continue;
        if (entry.seat !== 0 && entry.seat !== 1) continue;
        if (typeof entry.name === "string" && entry.name.trim()) names[entry.seat] = entry.name.trim();
      }
    }
    return names;
  }
  function actorName(seat) {
    const names = seatNames();
    if (isPvpRoom()) return names[seat === 1 ? 1 : 0];
    if (seat === 0) return isParty() ? "青方小队" : "你";
    return "伙伴";
  }
  function turnSeat() {
    if (view.next === "human") return 0;
    if (view.next === "ai") return 1;
    return null;
  }
  function mySideName() {
    return isPvpRoom() && mySeat() === 1 ? "ai" : "human";
  }
  function myPiece() {
    return mySideName() === "ai" ? ZHU : QING;
  }
  function myColorWord() {
    return mySideName() === "ai" ? "朱子" : "青子";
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
  function canActNow() {
    return !pending && !destroyed && phase === "playing" && myActiveTurn();
  }
  function resolvedState() {
    const top = typeof currentRoom?.outcome === "string" ? currentRoom.outcome : "";
    const live = phase === "playing";
    if (!isPvpRoom()) {
      if (view.status !== "playing") return view.status;
      if (!live && top === "draw") return "draw";
      if (!live && (top === "stopped" || view.status === "stopped")) return "stopped";
      if (!live && top && top !== "playing") return top;
      return view.status;
    }
    if (live && view.status === "playing" && !top) return "playing";
    if (top === "stopped" || view.status === "stopped") return "stopped";
    if (top === "draw" || view.status === "draw") return "draw";
    let winnerSeat = integer(currentRoom?.winner_seat) ? currentRoom.winner_seat : null;
    if (winnerSeat === null) {
      if (view.status === "user_won") winnerSeat = 0;
      else if (view.status === "bot_won") winnerSeat = 1;
    }
    if (winnerSeat === null) return live ? "playing" : (RESULT_STATUSES.has(view.status) ? view.status : "draw");
    const seat = mySeat();
    if (isSpectator() || seat === null) return winnerSeat === 0 ? "user_won" : "bot_won";
    return seat === winnerSeat ? "user_won" : "bot_won";
  }

  // --------------------------------------------------------------- DOM: static
  const stage = el("div", "nine-morris");
  stage.setAttribute("aria-label", "九子棋对局");
  const layout = el("div", "nm-layout");

  const side = el("aside", "nm-side");
  side.setAttribute("aria-label", "九子棋对局信息");

  const head = el("div", "nm-head");
  const eyebrowRow = el("div", "nm-eyebrow-row");
  const eyebrow = el("p", "nm-eyebrow", "九子棋 · NINE MEN'S MORRIS");
  const seal = el("span", "nm-seal", "九");
  seal.setAttribute("aria-hidden", "true");
  eyebrowRow.append(eyebrow, seal);
  const title = el("h2", "nm-title", "落子成三，提子成势");
  const intro = el("p", "nm-intro");
  head.append(eyebrowRow, title, intro);

  const playersBox = el("div", "nm-players morris-players");
  playersBox.setAttribute("aria-label", "对局双方");
  const players = [];
  for (let seat = 0; seat < 2; seat++) {
    const card = el("div", "morris-player");
    card.dataset.seat = String(seat);
    card.dataset.piece = seat === 0 ? "qing" : "zhu";
    card.setAttribute("role", "group");
    const emblem = el("span", `morris-emblem is-${seat === 0 ? "qing" : "zhu"}`);
    emblem.setAttribute("aria-hidden", "true");
    const emblemStone = el("span", "morris-emblem-stone");
    emblemStone.textContent = seat === 0 ? "青" : "朱";
    emblem.append(emblemStone);
    const copy = el("span", "morris-player-copy");
    const nameRow = el("span", "morris-player-name-row");
    const name = el("strong", "morris-player-name");
    const you = el("span", "morris-player-you", "你");
    you.hidden = true;
    const tag = el("span", "morris-player-tag");
    nameRow.append(name, you, tag);
    const meta = el("span", "morris-player-meta");
    const sideLabel = el("span", "morris-player-side", seat === 0 ? "青瓷 · 先手" : "朱砂 · 后手");
    const metaText = el("span", "morris-player-counts");
    const remaining = el("span", "morris-remaining");
    const remainingNum = el("strong", "morris-remaining-unplaced", "9");
    remaining.append("待放 ", remainingNum);
    const onBoard = el("span", "morris-onboard");
    const onBoardNum = el("strong", "morris-onboard-num", "0");
    onBoard.append("在盘 ", onBoardNum);
    metaText.append(remaining, el("span", "morris-count-dot", "·"), onBoard);
    meta.append(sideLabel, metaText);
    copy.append(nameRow, meta);
    card.append(emblem, copy);
    playersBox.append(card);
    players.push({ card, name, you, tag, remainingNum, onBoardNum, sideLabel });
  }

  const turnBox = el("div", "nm-turnbox");
  const turnHead = el("div", "nm-turnhead");
  const phaseChip = el("span", "morris-phase", "落子");
  phaseChip.dataset.phase = "placing";
  const phaseDetail = el("span", "nm-phase-detail", "");
  const quietBox = el("span", "morris-quiet");
  quietBox.title = "行棋阶段连续 40 手没有提子即和棋；提子后清零";
  const quietText = el("span", "morris-quiet-text", "无提子 0/40");
  const quietTrack = el("span", "morris-quiet-track");
  quietTrack.setAttribute("aria-hidden", "true");
  const quietBar = el("i", "morris-quiet-bar");
  quietTrack.append(quietBar);
  quietBox.append(quietText, quietTrack);
  turnHead.append(phaseChip, phaseDetail, quietBox);

  const activeLabel = el("p", "morris-active-label", "");
  activeLabel.id = "morris-active-note";
  const statusNode = el("p", "morris-status", "轮到你落子。");
  statusNode.setAttribute("role", "status");
  statusNode.setAttribute("aria-live", "polite");
  statusNode.setAttribute("aria-atomic", "true");
  const lastLine = el("p", "nm-last", "");
  turnBox.append(turnHead, activeLabel, statusNode, lastLine);

  const legend = el("div", "morris-legend");
  legend.setAttribute("aria-label", "图例");
  const legendItems = [
    ["qing", "青", "青子 · 先手"],
    ["zhu", "朱", "朱子 · 后手"],
    ["target", "○", "可落 / 可走"],
    ["removable", "×", "可提子"],
    ["mill", "✦", "成三"],
  ];
  for (const [kind, mark, label] of legendItems) {
    const item = el("span", "morris-legend-item");
    const glyph = el("span", `morris-legend-mark is-${kind}`, mark);
    glyph.setAttribute("aria-hidden", "true");
    item.append(glyph, el("span", "morris-legend-text", label));
    legend.append(item);
  }

  const tip = el("p", "nm-tip",
    "落子阶段点空点；行棋先选自己的棋子再点目标空点，在盘恰剩三子可飞任意空位；成三后点带朱红环的对方棋子提走。方向键移动焦点，Enter / 空格执行，Esc 取消选中。");
  const srNode = el("p", "nm-sr-only", "");
  srNode.setAttribute("role", "status");
  srNode.setAttribute("aria-live", "polite");
  srNode.setAttribute("aria-atomic", "true");

  side.append(head, playersBox, turnBox, legend, tip, srNode);

  // ------------------------------------------------------------------ board
  const boardArea = el("div", "nm-board-area");
  const boardStage = el("div", "nm-board-stage");
  const board = el("div", "morris-board");
  board.setAttribute("role", "group");
  board.setAttribute("aria-label", "九子棋棋盘：7 行 7 列网格上的 24 个落点，三层方环与四条辐条相连；点号 0–23");
  board.setAttribute("aria-describedby", "morris-active-note");

  const SVG_NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("class", "morris-lines");
  svg.setAttribute("viewBox", "0 0 700 700");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  // Decorative inner frame + four corner studs.
  const frame = document.createElementNS(SVG_NS, "rect");
  for (const [key, value] of Object.entries({
    x: 16, y: 16, width: 668, height: 668, rx: 26, class: "morris-frame",
  })) frame.setAttribute(key, value);
  svg.append(frame);
  const edgeNodes = [];
  for (let a = 0; a < POINT_COUNT; a++) {
    for (const b of NEIGHBORS[a]) {
      if (b <= a) continue;
      const line = document.createElementNS(SVG_NS, "line");
      line.setAttribute("x1", String(COORDS[a][1] * 100 + 50));
      line.setAttribute("y1", String(COORDS[a][0] * 100 + 50));
      line.setAttribute("x2", String(COORDS[b][1] * 100 + 50));
      line.setAttribute("y2", String(COORDS[b][0] * 100 + 50));
      line.setAttribute("class", a < 8 && b < 8 ? "morris-edge is-outer" : "morris-edge");
      line.dataset.a = String(a);
      line.dataset.b = String(b);
      svg.append(line);
      edgeNodes.push({ a, b, line });
    }
  }
  const watermark = el("span", "morris-watermark", "九");
  watermark.setAttribute("aria-hidden", "true");

  const pointNodes = [];
  for (let point = 0; point < POINT_COUNT; point++) {
    const [row, col] = COORDS[point];
    const node = el("button", "morris-point");
    node.type = "button";
    node.dataset.point = String(point);
    node.dataset.row = String(row);
    node.dataset.col = String(col);
    node.dataset.state = "empty";
    node.dataset.legal = "false";
    node.style.left = `${((col + 0.5) / 7) * 100}%`;
    node.style.top = `${((row + 0.5) / 7) * 100}%`;
    node.tabIndex = -1;
    const socket = el("span", "morris-socket");
    socket.setAttribute("aria-hidden", "true");
    const stone = el("span", "morris-stone");
    stone.setAttribute("aria-hidden", "true");
    const glyph = el("span", "morris-glyph", point % 2 === 0 ? "青" : "朱");
    stone.append(glyph);
    const lastMark = el("span", "morris-lastmark");
    lastMark.setAttribute("aria-hidden", "true");
    node.append(socket, stone, lastMark);
    board.append(node);
    pointNodes.push(node);
  }

  const banner = el("div", "morris-banner");
  banner.setAttribute("role", "status");
  banner.setAttribute("aria-live", "assertive");
  banner.hidden = true;
  const bannerTitle = el("strong", "morris-banner-title", "");
  const bannerSub = el("span", "morris-banner-sub", "");
  banner.append(bannerTitle, bannerSub);

  board.prepend(watermark, svg);
  boardStage.append(board, banner);
  boardArea.append(boardStage);
  layout.append(side, boardArea);
  stage.append(layout);
  root.append(stage);

  function announce(text) {
    if (destroyed) return;
    if (srNode.textContent !== String(text)) srNode.textContent = String(text);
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
    notice = String(message);
    if (noticeTimer) clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => {
      if (destroyed) return;
      noticeTimer = 0;
      notice = "";
      paint();
    }, 3600);
    paint();
    announce(notice);
  }
  function cancelSelection() {
    const hadSelection = selected !== null;
    const hadNotice = Boolean(notice);
    selected = null;
    clearNotice();
    paint();
    if (hadSelection || hadNotice) announce("已取消选择。");
  }

  // ------------------------------------------------------------- action model
  function actionState() {
    const targets = new Set();
    const removable = new Set();
    const movable = new Set();
    const actionable = new Set();
    const byPoint = new Map();
    if (!canActNow()) return { targets, removable, movable, actionable, byPoint };
    if (view.mustRemove) {
      for (const action of view.legal) {
        if (action.action !== "remove") continue;
        removable.add(action.point);
        targets.add(action.point);
        actionable.add(action.point);
        byPoint.set(action.point, { action: "remove", point: action.point });
      }
      return { targets, removable, movable, actionable, byPoint };
    }
    if (view.stage === "placing") {
      for (const action of view.legal) {
        if (action.action !== "place") continue;
        targets.add(action.point);
        actionable.add(action.point);
        byPoint.set(action.point, { action: "place", point: action.point });
      }
      return { targets, removable, movable, actionable, byPoint };
    }
    const movesByFrom = new Map();
    for (const action of view.legal) {
      if (action.action !== "move") continue;
      if (!movesByFrom.has(action.from)) movesByFrom.set(action.from, []);
      movesByFrom.get(action.from).push(action.to);
    }
    for (const from of movesByFrom.keys()) {
      movable.add(from);
      actionable.add(from);
    }
    if (selected !== null && movesByFrom.has(selected)) {
      for (const to of movesByFrom.get(selected)) {
        targets.add(to);
        actionable.add(to);
        byPoint.set(to, { action: "move", from: selected, to });
      }
    }
    return { targets, removable, movable, actionable, byPoint };
  }

  // ------------------------------------------------------------------ texts
  function resultCore(state) {
    const names = seatNames();
    const pvp = isPvpRoom();
    const party = isParty();
    const spectator = isSpectator();
    if (state === "user_won") {
      if (pvp) {
        if (spectator) return `${names[0]}（青子）赢下这局。`;
        return "你赢下这局！";
      }
      return party ? "青方小队赢下这局！" : "你赢下这局！";
    }
    if (state === "bot_won") {
      if (pvp) {
        if (spectator) return `${names[1]}（朱子）赢下这局。`;
        return "惜败，对手拿下了这一局。";
      }
      return "伙伴赢下这局。";
    }
    if (state === "draw") return "行棋阶段连续 40 手没有提子，双方和棋。";
    if (state === "stopped") return "这局已放弃，未计入胜负。想再玩时点“再来一局”。";
    return "这一局已经结束。";
  }
  function resultLine() {
    const state = resolvedState();
    let core = resultCore(state);
    if (state === "user_won" || state === "bot_won") {
      if (view.endReason === "fewer_than_three") core += "对方在盘与待放的棋子不足三枚。";
      else if (view.endReason === "no_moves") core += "对方在行棋阶段无子可动。";
      else if (view.endReason === "resigned") core += "一方认输。";
      core += "点“再来一局”可以重新开始。";
    } else if (state === "draw") {
      core += "四十手无提子，握手言和。点“再来一局”重新摆一盘。";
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
    if (state === "draw") return { title: "和棋", sub: "四十手无提子，握手言和", status: "draw" };
    if (state === "user_won") {
      if (pvp) {
        if (spectator) return { title: `${names[0]} 获胜`, sub: "青子 · 成三提子，步步为营", status: "user_won" };
        return { title: "你赢了", sub: "成三提子，九子归位 · 漂亮", status: "user_won" };
      }
      return { title: party ? "青方小队获胜" : "你赢了", sub: "成三提子，九子归位 · 漂亮", status: "user_won" };
    }
    if (state === "bot_won") {
      if (pvp) {
        if (spectator) return { title: `${names[1]} 获胜`, sub: "朱子 · 后手翻盘", status: "bot_won" };
        return { title: "惜败", sub: "对手成三提子，再来一局讨回来", status: "bot_won" };
      }
      return { title: "伙伴获胜", sub: "朱子占了上风，再来一局讨回来", status: "bot_won" };
    }
    return { title: "本局已结束", sub: "", status: "finished" };
  }
  function statusLine() {
    if (notice) return notice;
    const state = resolvedState();
    const finished = view.finished || view.status !== "playing" || phase === "finished" || phase === "ending" || state !== "playing";
    if (phase === "paused" && !finished) return "对局已暂停，点“继续游戏”接着下。";
    if (finished) return resultLine();
    if (pending) return "正在落子……";
    const names = seatNames();
    const ts = turnSeat();
    const actor = ts === null ? "" : (ts === 0 ? names[0] : names[1]);
    if (isSpectator()) {
      if (ts === null) return "观战中 · 等待对局继续。";
      if (view.mustRemove) return `观战中 · ${actor}成三，正在选择要提走的棋子。`;
      return `观战中 · 轮到 ${actor}${view.stage === "placing" ? "落子" : "行棋"}。`;
    }
    if (myActiveTurn()) {
      if (view.mustRemove) return `成三！请提走一枚${mySideName() === "human" ? "朱子" : "青子"}。`;
      if (view.stage === "placing") return `轮到你落子：把${myColorWord()}放到任意空点。`;
      if (selected !== null) return `已选中第 ${selected} 点的${myColorWord()}，请点亮的目标空点。`;
      return `轮到你行棋：先选一枚自己的${myColorWord()}。`;
    }
    if (view.next === "ai" && !isPvpRoom()) return "伙伴正在思考下一步……";
    if (isPvpRoom()) return `等待 ${ts === 0 ? names[0] : names[1]}${view.mustRemove ? "提子" : (view.stage === "placing" ? "落子" : "行棋")}……`;
    return "等待对手落子……";
  }
  function activeLabelText() {
    const state = resolvedState();
    const finished = view.finished || view.status !== "playing" || phase === "finished" || phase === "ending" || state !== "playing";
    if (finished && phase !== "paused") return "本局已结束 · 点击“再来一局”重新摆盘";
    const names = seatNames();
    const ts = turnSeat();
    const actor = ts === null ? "" : (ts === 0 ? names[0] : names[1]);
    const stageWord = view.mustRemove ? "提子" : view.stage === "placing" ? "落子" : "行棋";
    if (phase === "paused") return `已暂停 · ${stageWord}阶段`;
    if (view.mustRemove) {
      if (myActiveTurn()) return `成三！请提走一枚${mySideName() === "human" ? "朱子" : "青子"}`;
      return `成三 · 等待 ${actor} 提子`;
    }
    if (isSpectator()) return `观战 · ${actor}${stageWord}`;
    if (myActiveTurn()) {
      if (view.stage === "placing") return `落子阶段 · 还可放 ${view.unplaced[mySideName()]} 枚${myColorWord()}`;
      if (selected !== null) return `已选中第 ${selected} 点 · 点亮的目标空点可走`;
      if (view.flying[mySideName()]) return "行棋阶段 · 三子飞子，可落任意空点";
      return "行棋阶段 · 先选一枚自己的棋子";
    }
    if (view.next === "ai" && !isPvpRoom()) return "伙伴思考中 · 稍候片刻";
    return `等待 ${actor}${stageWord}`;
  }
  function lastText() {
    const action = view.lastAction;
    if (action) {
      const who = actorName(action.seat);
      const color = action.piece === QING ? "青子" : "朱子";
      if (action.action === "place") return `最近一手：${who} 把${color}落在第 ${action.point} 点`;
      if (action.action === "move") return `最近一手：${who} 把${color}从第 ${action.from} 点移到第 ${action.to} 点`;
      const removed = action.removed === ZHU ? "朱子" : "青子";
      return `最近一手：${who} 提走第 ${action.point} 点的${removed}`;
    }
    if (view.moveCount > 0) return "新局进行中 · 青子先手";
    return "新局开始 · 青子先手，九子归位后沿金线行棋";
  }
  function lastPointOf() {
    const action = view.lastAction;
    if (!action) return -1;
    if (action.action === "move") return action.to;
    return action.point;
  }
  function pointAria(point, snapshot) {
    const where = pointText(point);
    const piece = snapshot.piece;
    const parts = [where];
    if (piece === 0) parts.push("空位");
    else parts.push(pieceName(piece));
    if (snapshot.isRemovable) parts.push("可提走");
    else if (snapshot.isSelected) parts.push("已选中");
    else if (snapshot.isMovable) parts.push("可移动");
    else if (snapshot.isTarget) parts.push(piece === 0 ? (view.stage === "moving" ? "可移动到这里" : "可落子") : "可提走");
    if (snapshot.isMill) parts.push("位于成三线");
    if (snapshot.isLast) parts.push("最后一手");
    if (snapshot.legal) parts.push(piece === 0 && view.stage === "placing" && !view.mustRemove ? "可落子" : "可操作");
    else if (!view.finished) parts.push("现在不可操作");
    if (snapshot.legal) parts.push("按 Enter 或空格执行");
    return parts.join("，");
  }

  // ------------------------------------------------------------------ paint
  function paint() {
    if (destroyed) return;
    const state = resolvedState();
    const finished = view.finished || view.status !== "playing" || phase === "finished" || phase === "ending" || state !== "playing";
    const paused = phase === "paused";
    const active = myActiveTurn();
    const spectator = isSpectator();
    const pvp = isPvpRoom();
    const party = isParty();
    const names = seatNames();
    const ts = turnSeat();
    if (selected !== null && !(myActiveTurn() && view.stage === "moving" && !view.mustRemove
        && view.legal.some(action => action.action === "move" && action.from === selected))) {
      selected = null;
    }
    const act = actionState();
    const lastPoint = lastPointOf();
    const flagship = isPvpRoom() && mySeat() === 1 && !spectator;

    // ---- 24 points
    for (let point = 0; point < POINT_COUNT; point++) {
      const node = pointNodes[point];
      const piece = view.points[point];
      const isTarget = act.targets.has(point);
      const isMovable = act.movable.has(point);
      const isRemovable = act.removable.has(point);
      const isSelected = selected === point;
      const isMill = view.millPoints.has(point);
      const isLast = lastPoint === point;
      const legal = act.actionable.has(point);
      toggle(node, "is-target", isTarget);
      toggle(node, "is-movable", isMovable);
      toggle(node, "is-selected", isSelected);
      toggle(node, "is-removable", isRemovable);
      toggle(node, "is-mill", isMill);
      toggle(node, "is-last", isLast);
      toggle(node, "is-own", piece === QING && !flagship || piece === ZHU && flagship);
      toggle(node, "is-empty", piece === 0);
      setData(node, "state", piece === QING ? "qing" : piece === ZHU ? "zhu" : "empty");
      setData(node, "legal", String(legal));
      setData(node, "target", String(isTarget));
      setData(node, "movable", String(isMovable));
      setData(node, "selected", String(isSelected));
      setData(node, "removable", String(isRemovable));
      setData(node, "mill", String(isMill));
      setData(node, "last", String(isLast));
      node.tabIndex = legal ? 0 : -1;
      setAttr(node, "aria-disabled", legal ? "false" : "true");
      setAttr(node, "aria-label", pointAria(point, {
        piece, isTarget, isMovable, isRemovable, isSelected, isMill, isLast, legal,
      }));
    }

    // ---- lines: highlight completed mill edges for either side
    for (const edge of edgeNodes) {
      const qingMill = view.millBySide.human.has(edge.a) && view.millBySide.human.has(edge.b);
      const zhuMill = view.millBySide.ai.has(edge.a) && view.millBySide.ai.has(edge.b);
      toggle(edge.line, "is-mill-qing", qingMill);
      toggle(edge.line, "is-mill-zhu", zhuMill);
    }

    // ---- player cards
    const winnerSeat = (() => {
      if (state !== "user_won" && state !== "bot_won") return null;
      if (pvp) {
        if (integer(currentRoom?.winner_seat)) return currentRoom.winner_seat;
        if (spectator) return state === "user_won" ? 0 : 1;
        const seat = mySeat();
        if (seat === null) return state === "user_won" ? 0 : 1;
        return state === "user_won" ? seat : 1 - seat;
      }
      return state === "user_won" ? 0 : 1;
    })();
    for (let seat = 0; seat < 2; seat++) {
      const card = players[seat];
      const sideKey = seat === 0 ? "human" : "ai";
      const isMember = !spectator && (pvp ? mySeat() === seat : seat === 0);
      const isTurn = !finished && ts === seat;
      let tag = "";
      if (finished) {
        if (state === "draw") tag = "和";
        else if (state === "stopped") tag = "—";
        else if (winnerSeat !== null) tag = winnerSeat === seat ? "胜" : "负";
      } else if (isTurn) {
        if (pvp) tag = isMember ? "该你了" : (spectator ? "行动中" : "落子中");
        else if (seat === 0) tag = spectator ? "行动中" : "该你了";
        else tag = "思考中";
      } else if (ts !== null && seat !== ts) {
        tag = "等待中";
      }
      const totalSpan = seat === 0 ? "青子 · 先手" : "朱子 · 后手";
      setText(card.name, names[seat]);
      card.you.hidden = !(isMember && pvp && names[seat] !== "你");
      setText(card.remainingNum, String(view.unplaced[sideKey]));
      setText(card.onBoardNum, String(view.onBoard[sideKey]));
      setText(card.tag, tag);
      card.tag.dataset.tag = tag || "idle";
      card.tag.hidden = !tag;
      toggle(card.card, "is-turn", isTurn);
      toggle(card.card, "is-me", isMember);
      toggle(card.card, "is-winner", finished && tag === "胜");
      toggle(card.card, "is-loser", finished && tag === "负");
      setData(card.card, "turn", String(isTurn));
      setData(card.card, "tag", tag);
      setData(card.card, "state", finished ? (tag === "胜" ? "winner" : tag === "负" ? "loser" : "done") : isTurn ? "active" : "idle");
      setAttr(card.card, "aria-label",
        `${totalSpan}，${names[seat]}，待放 ${view.unplaced[sideKey]} 子，在盘 ${view.onBoard[sideKey]} 子${tag ? `，${tag}` : ""}`);
    }

    // ---- intro
    if (pvp) {
      setText(intro, `${names[0]} 执青子先手，${names[1]} 执朱子后手。落子成三、提走一子；九子归位后沿金线步步为营。`);
    } else if (party) {
      setText(intro, "全队执青子先手，伙伴执朱子后手。落子成三、提走一子；九子归位后沿金线步步为营。");
    } else {
      setText(intro, "你执青子先手，伙伴执朱子后手。落子成三、提走一子；九子归位后沿金线步步为营。");
    }

    // ---- turnbox
    const phaseWord = view.mustRemove ? "提子" : view.stage === "placing" ? "落子" : "行棋";
    const phaseKey = view.mustRemove ? "remove" : view.stage;
    setText(phaseChip, phaseWord);
    setData(phaseChip, "phase", phaseKey);
    let phaseDetailText = view.stage === "placing" && !view.mustRemove ? "九子归位前" : "沿金线一步";
    if (view.mustRemove) phaseDetailText = "成三！提走对手一子";
    else if (view.stage === "moving") phaseDetailText = (view.flying.human || view.flying.ai) ? "三子可飞" : "沿金线一步";
    setText(phaseDetail, phaseDetailText);
    const quietNow = Math.min(view.quietMoves, view.quietLimit);
    setText(quietText, `无提子 ${quietNow}/${view.quietLimit}`);
    quietBar.style.width = `${Math.round((quietNow / view.quietLimit) * 100)}%`;
    quietBox.dataset.near = quietNow >= 35 ? "true" : "false";
    quietBox.hidden = finished || view.stage === "placing";
    quietBox.title = "行棋阶段连续 40 手没有提子即和棋；提子后清零";

    setText(statusNode, statusLine());
    statusNode.dataset.tone = notice ? "notice" : finished ? "result" : paused ? "paused"
      : pending ? "pending" : spectator ? "spectating" : active ? "playing" : "waiting";
    setText(activeLabel, activeLabelText());
    setText(lastLine, lastText());

    // ---- banner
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

    // ---- root dataset for CSS / QA / assistive tooling
    setData(stage, "state", state);
    setData(stage, "status", state);
    setData(stage, "next", view.next);
    setData(stage, "myTurn", String(active && !spectator));
    setData(stage, "pending", String(pending));
    setData(stage, "stage", view.stage);
    setData(stage, "mustRemove", String(view.mustRemove));
    setData(stage, "selected", selected === null ? "" : String(selected));
    setData(stage, "spectator", String(spectator));
    setData(stage, "pvp", String(pvp));
    setData(stage, "party", String(party));
    setData(stage, "mySeat", mySeat() !== null && !spectator ? String(mySeat()) : "");
    setData(stage, "phase", phase);
    setData(stage, "finished", String(finished));
    setData(stage, "moveCount", String(view.moveCount));
    setData(stage, "quiet", String(quietNow));
    setData(stage, "ready", "true");
    if (statusNode.dataset.tone) setData(stage, "tone", statusNode.dataset.tone);
    toggle(stage, "is-pending", pending);
    toggle(stage, "is-finished", finished);
    toggle(stage, "is-paused", paused);
    toggle(stage, "is-pvp", pvp);
    toggle(stage, "is-party", party);
    toggle(stage, "is-spectator", spectator);
    toggle(stage, "is-my-turn", active && !spectator);
    toggle(stage, "is-opponent-turn", !finished && !active && !spectator && phase === "playing");
    toggle(stage, "is-placing", view.stage === "placing" && !finished);
    toggle(stage, "is-moving", view.stage === "moving" && !finished);
    toggle(stage, "is-must-remove", view.mustRemove);
    setData(board, "selected", selected === null ? "" : String(selected));
    setData(board, "playing", String(canActNow()));
    setData(board, "stage", view.stage);
    setData(board, "state", state);

    // If the focused point stopped being actionable after a state change (AI
    // reply, capture, terminal, …) move keyboard focus to the first available
    // action.  Only in keyboard mode so mouse clicks never steal focus.
    if (keyboardNav && typeof document !== "undefined") {
      const focused = document.activeElement;
      if (focused && focused.classList && focused.classList.contains("morris-point")
          && board.contains(focused) && focused.tabIndex < 0) {
        let first = -1;
        for (let point = 0; point < POINT_COUNT; point++) if (act.actionable.has(point)) { first = point; break; }
        if (first >= 0 && pointNodes[first] !== focused) {
          try { pointNodes[first].focus({ preventScroll: true }); } catch { /* ignore */ }
        }
      }
    }
  }

  // ------------------------------------------------------------- interactions
  function submit(action) {
    if (destroyed || !canActNow()) return false;
    pending = true;
    selected = null;
    clearNotice();
    paint();
    announce("已提交这一步。");
    let request;
    try {
      request = api.move(action);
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

  function onPointActivate(rawPoint) {
    if (destroyed) return;
    const point = Number(rawPoint);
    if (!integer(point) || point < 0 || point >= POINT_COUNT) return;
    if (pending) return;
    if (phase === "paused") {
      flash("对局已暂停，点“继续游戏”后再落子。");
      return;
    }
    if (phase !== "playing" || view.status !== "playing" || view.finished) return;
    if (isSpectator()) {
      flash("旁观中只能观战，不能落子。");
      return;
    }
    if (!myActiveTurn()) {
      if (view.next === "ai" && !isPvpRoom()) flash("伙伴正在思考，稍等一下。");
      else {
        const ts = turnSeat();
        const names = seatNames();
        flash(`还没轮到你，等 ${ts === 0 ? names[0] : names[1]} 走完这一手。`);
      }
      return;
    }
    const piece = view.points[point];
    const act = actionState();
    const target = act.byPoint.get(point);

    if (view.mustRemove) {
      if (target) {
        submit(target);
        return;
      }
      if (piece === (mySideName() === "human" ? ZHU : QING)) {
        flash(`第 ${point} 点的${piece === ZHU ? "朱子" : "青子"}正在成三，不能提走；请点带朱红警示环的对方棋子。`);
      } else if (piece === 0) {
        flash("成三了！请点一枚带朱红警示环的对方棋子提走。");
      } else {
        flash("成三了！这一手必须先提走对方一枚棋子，不能动自己的棋子。");
      }
      return;
    }

    if (view.stage === "placing") {
      if (target) {
        submit(target);
        return;
      }
      if (piece !== 0) flash(`第 ${point} 点已经有棋子了，换一个空点吧。`);
      else flash(`第 ${point} 点现在不能落子，点发亮的空点试试。`);
      return;
    }

    // Moving stage: first click selects a movable own stone, second click a target.
    if (piece === myPiece()) {
      if (act.movable.has(point)) {
        clearNotice();
        if (selected === point) {
          selected = null;
          paint();
          announce(`已取消选中第 ${point} 点。`);
        } else {
          selected = point;
          paint();
          announce(`已选中第 ${point} 点的${myColorWord()}，请选择发亮的目标空点。`);
        }
        return;
      }
      flash("这枚棋子现在被堵住了，没有可走的相邻空点。");
      return;
    }
    if (selected !== null) {
      if (target) {
        submit(target);
        return;
      }
      if (piece === 0) {
        const from = selected;
        selected = null;
        flash(`第 ${point} 点不是第 ${from} 点棋子的合法目标，只能沿线路走一步。`);
        return;
      }
      flash("不能走到对方棋子上，请点发亮的空点。");
      return;
    }
    if (piece === 0) flash("先点一枚自己的棋子选中，再点发亮的空点移动。");
    else flash("那是对方的棋子；先点一枚自己的棋子选中。");
  }

  function closestPoint(target) {
    return target && typeof target.closest === "function" ? target.closest(".morris-point") : null;
  }
  function onBoardClick(event) {
    if (destroyed) return;
    if (event.detail > 0) keyboardNav = false;
    const node = closestPoint(event.target);
    if (!node || !board.contains(node)) return;
    onPointActivate(node.dataset.point);
  }
  function actionablePoints() {
    const out = [];
    for (let point = 0; point < POINT_COUNT; point++) if (pointNodes[point].tabIndex >= 0) out.push(point);
    return out;
  }
  function focusPoint(point) {
    const node = pointNodes[point];
    if (!node || typeof node.focus !== "function") return;
    keyboardNav = true;
    try { node.focus({ preventScroll: true }); } catch { /* ignore */ }
    paint();
    announce(`焦点：${pointText(point)}。`);
  }
  function moveFocusByKey(key, current) {
    const moves = actionablePoints();
    if (!moves.length) return false;
    if (moves.length === 1) { focusPoint(moves[0]); return true; }
    if (key === "Home") { focusPoint(moves[0]); return true; }
    if (key === "End") { focusPoint(moves[moves.length - 1]); return true; }
    const dir = {
      ArrowLeft: [0, -1], ArrowRight: [0, 1], ArrowUp: [-1, 0], ArrowDown: [1, 0],
    }[key];
    if (!dir) return false;
    const cur = moves.includes(current) ? current : moves[0];
    const [cr, cc] = COORDS[cur];
    let best = -1;
    let bestKey = null;
    for (const point of moves) {
      if (point === cur) continue;
      const [r, c] = COORDS[point];
      const dr = r - cr;
      const dc = c - cc;
      let primary;
      let secondary;
      if (dir[0] === 1) { if (dr <= 0) continue; primary = dr; secondary = Math.abs(dc); }
      else if (dir[0] === -1) { if (dr >= 0) continue; primary = -dr; secondary = Math.abs(dc); }
      else if (dir[1] === 1) { if (dc <= 0) continue; primary = dc; secondary = Math.abs(dr); }
      else { if (dc >= 0) continue; primary = -dc; secondary = Math.abs(dr); }
      const rank = [primary, secondary, r, c];
      if (bestKey === null) { best = point; bestKey = rank; continue; }
      for (let k = 0; k < rank.length; k++) {
        if (rank[k] !== bestKey[k]) {
          if (rank[k] < bestKey[k]) { best = point; bestKey = rank; }
          break;
        }
      }
    }
    if (best < 0) {
      // Wrap around: pick the actionable point furthest in the opposite direction.
      const sorted = moves.slice().sort((a, b) => {
        const [ar, ac] = COORDS[a];
        const [br, bc] = COORDS[b];
        if (dir[0] === 1) return (br - ar) || Math.abs(bc - cc) - Math.abs(ac - cc) || bc - ac;
        if (dir[0] === -1) return (ar - br) || Math.abs(bc - cc) - Math.abs(ac - cc) || ac - bc;
        if (dir[1] === 1) return (bc - ac) || Math.abs(br - cr) - Math.abs(ar - cr) || br - ar;
        return (ac - bc) || Math.abs(br - cr) - Math.abs(ar - cr) || ar - br;
      });
      best = sorted[0];
    }
    if (best >= 0) {
      focusPoint(best);
      return true;
    }
    return false;
  }
  function onBoardKeyDown(event) {
    if (destroyed || event.defaultPrevented) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const node = closestPoint(event.target);
    if (!node || !board.contains(node)) return;
    if (event.repeat) return;
    const key = event.key;
    keyboardNav = true;
    if (key === "Enter" || key === " " || key === "Spacebar") {
      event.preventDefault();
      onPointActivate(node.dataset.point);
      return;
    }
    if (key === "Escape") {
      event.preventDefault();
      cancelSelection();
      return;
    }
    if (["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(key)) {
      if (moveFocusByKey(key, Number(node.dataset.point))) event.preventDefault();
    }
  }
  function typingTarget(target) {
    return Boolean(target && typeof target.closest === "function" && target.closest(
      "input, textarea, select, [contenteditable='true'], [contenteditable=''], dialog, #chat-pane"
    ));
  }
  function onStageKeyDown(event) {
    if (destroyed || event.defaultPrevented) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key !== "Escape") return;
    if (typingTarget(event.target)) return;
    if (selected !== null || notice) {
      event.preventDefault();
      cancelSelection();
    }
  }

  listen(board, "click", onBoardClick);
  listen(board, "keydown", onBoardKeyDown);
  listen(stage, "keydown", onStageKeyDown);

  let motionQuery = null;
  try {
    motionQuery = typeof globalThis.matchMedia === "function"
      ? globalThis.matchMedia("(prefers-reduced-motion: reduce)") : null;
  } catch {
    motionQuery = null;
  }
  let onMotionChange = null;
  if (motionQuery && typeof motionQuery.addEventListener === "function") {
    onMotionChange = () => paint();
    listen(motionQuery, "change", onMotionChange);
  }
  void prefersReducedMotion;

  // -------------------------------------------------------------------- update
  function update(nextRoom) {
    if (destroyed) return;
    if (nextRoom && typeof nextRoom === "object") currentRoom = nextRoom;
    const nextPhase = currentRoom?.phase || "playing";
    const nextView = normalizeView(currentRoom);
    const signature = stateSignature(nextPhase, nextView);
    if (lastSignature && signature !== lastSignature) {
      clearNotice();
      pending = false;
      selected = null;
    }
    phase = nextPhase;
    view = nextView;
    lastSignature = signature;
    if (!(myActiveTurn() && view.stage === "moving" && !view.mustRemove)) selected = null;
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
    selected = null;
    keyboardNav = false;
    if (stage.parentNode) stage.parentNode.removeChild(stage);
  }

  lastSignature = "";
  update(room);
  return { update, destroy };
}

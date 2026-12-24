// 海战棋 / Battleship renderer — a chart-room board inside the warm cabin shell.
//
// Everything about the rules lives on the server (`battleship.py`); this module
// only draws the public view and submits allowlisted JSON through `api.move`:
//
//   {action:"reroll"}                        placing only
//   {action:"start"}                         placing only
//   {action:"fire", row:0..7, col:0..7}      battle, next==="human"
//   (hint / concede / pause / stop / again are owned by the shared shell)
//
// Public board codes (shared with the backend constants):
//   my_board     0 untouched water · 1 own ship · 2 own ship hit · 3 own water miss
//   enemy_board  0 unknown · 1 miss · 2 hit (afloat) · 3 sunk ship cell
//
// Interaction summary
//   * placing: the own sea is shown first on narrow screens; 「重新布阵」 re-rolls
//     the own fleet, 「开始作战」 enters battle and switches to the enemy sea;
//   * battle: tap/click any untried enemy cell to fire.  A hit keeps the turn,
//     a miss hands it to the companion (the shell then schedules ai_turn);
//   * enemy cells are real buttons with aria-labels; a roving tabindex keeps
//     one Tab stop on the board, arrow keys move between untried cells and
//     Enter / Space fire (native button activation);
//   * narrow layouts use role=tab buttons to switch enemy / own charts; wide
//     charts sit side by side.  Own charts are disabled, informational buttons;
//   * paused / spectator / finished / pending states disable the boards; the
//     shell result bar owns the "again" control, so no duplicate is rendered;
//   * stopped (abandoned) games freeze the board with NO win/loss banner, no
//     celebration and no win/loss wording; only the neutral "本局已放下" line;
//   * destroy() removes every listener/timer and the root classes/datasets.
//
// DOM was built once; update(room) only patches attributes, text and classes so
// focus survives every server round-trip.  No external fonts/images/libraries.

import { el, button } from "../ui.js";

const SIZE = 8;
const FILES = "ABCDEFGH";
const SIDES = ["enemy", "own"];
const TERMINAL = new Set(["user_won", "bot_won", "stopped"]);
const WIN = "user_won";
const LOSS = "bot_won";
const STOPPED = "stopped";
const FLEET_FALLBACK = [
  { id: 0, name: "旗舰", length: 4 },
  { id: 1, name: "巡洋舰", length: 3 },
  { id: 2, name: "驱逐舰", length: 3 },
  { id: 3, name: "护卫舰", length: 2 },
  { id: 4, name: "潜艇", length: 2 },
];
const MY = { UNKNOWN: 0, SHIP: 1, HIT: 2, MISS: 3 };
const ENEMY = { UNKNOWN: 0, MISS: 1, HIT: 2, SUNK: 3 };
const EL = {
  unknown: "未探测", miss: "未命中", hit: "命中", sunk: "已击沉",
};
const NOTE_MS = 2600;
const COMPASS_SVG = [
  '<svg viewBox="0 0 48 48" aria-hidden="true" focusable="false">',
  '<circle cx="24" cy="24" r="21" fill="none" stroke="currentColor" stroke-opacity=".38" stroke-width="1.2"/>',
  '<circle cx="24" cy="24" r="16.5" fill="none" stroke="currentColor" stroke-opacity=".24" stroke-dasharray="1.5 3.4" stroke-width="1"/>',
  '<path d="M24 3.5 27.4 20.6 44.5 24 27.4 27.4 24 44.5 20.6 27.4 3.5 24 20.6 20.6Z" fill="currentColor" fill-opacity=".14" stroke="currentColor" stroke-width="1.1" stroke-linejoin="round"/>',
  '<path d="M24 7.5 26.2 21.8 40.5 24 26.2 26.2 24 40.5 21.8 26.2 7.5 24 21.8 21.8Z" fill="currentColor" fill-opacity=".82"/>',
  '<circle cx="24" cy="24" r="2.4" fill="#0a2434"/>',
  '<path d="M24 11v6M24 31v6M11 24h6M31 24h6" stroke="#0a2434" stroke-opacity=".55" stroke-width="1.1" stroke-linecap="round"/>',
  "</svg>",
].join("");

const isInt = (value) => typeof value === "number" && Number.isInteger(value);
const inBounds = (row, col) => isInt(row) && isInt(col) && row >= 0 && row < SIZE && col >= 0 && col < SIZE;
const coordText = (row, col) => `${FILES[col] || "?"}${row + 1}`;
const clampInt = (value, min, max, fallback = min) => (isInt(value) ? Math.min(max, Math.max(min, value)) : fallback);

function safeString(value, fallback = "") {
  return typeof value === "string" ? value : fallback;
}

function firstInt(...values) {
  for (const value of values) if (isInt(value) && value >= 0) return value;
  return 0;
}

function normalizeBoard(raw) {
  const board = [];
  for (let row = 0; row < SIZE; row++) {
    const line = [];
    for (let col = 0; col < SIZE; col++) {
      const value = Array.isArray(raw) && Array.isArray(raw[row]) ? raw[row][col] : 0;
      line.push(isInt(value) && value >= 0 && value <= 3 ? value : 0);
    }
    board.push(line);
  }
  return board;
}

function normalizeFleet(raw, side) {
  const out = [];
  if (!Array.isArray(raw)) return out;
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const length = isInt(item.length) && item.length >= 1 && item.length <= SIZE ? item.length : 0;
    if (!length) continue;
    const cells = [];
    if (Array.isArray(item.cells)) {
      for (const cell of item.cells) {
        if (Array.isArray(cell) && inBounds(cell[0], cell[1])) cells.push([cell[0], cell[1]]);
      }
    }
    const hits = clampInt(item.hits, 0, length, 0);
    const sunk = item.sunk === true;
    out.push({
      id: isInt(item.id) ? item.id : out.length,
      name: safeString(item.name, "战舰") || "战舰",
      length,
      hits: sunk ? length : hits,
      sunk,
      remaining: sunk ? 0 : Math.max(0, isInt(item.remaining) ? Math.min(length, item.remaining) : length - hits),
      cells,
    });
  }
  return out;
}

function normalizeShot(raw) {
  if (!raw || typeof raw !== "object") return null;
  const row = raw.row;
  const col = raw.col;
  if (!inBounds(row, col)) return null;
  return {
    row, col,
    coord: coordText(row, col),
    hit: raw.hit === true,
    sunk: raw.sunk === true,
    ship: safeString(raw.ship, ""),
    shipId: isInt(raw.ship_id) ? raw.ship_id : null,
    shipLength: isInt(raw.ship_length) ? raw.ship_length : null,
    shipHits: firstInt(raw.ship_hits),
  };
}

function normalizeView(raw) {
  const source = raw && typeof raw === "object" ? raw : {};
  const status = safeString(source.status, "placing");
  const stage = source.stage === "battle" ? "battle" : "placing";
  const finished = source.finished === true || TERMINAL.has(status);
  let outcome = "";
  if (finished) {
    if (status === WIN || status === LOSS || status === STOPPED) outcome = status;
    else if (source.outcome === WIN || source.outcome === LOSS || source.outcome === STOPPED) outcome = source.outcome;
  }
  let next = "human";
  if (finished) next = "finished";
  else if (source.next === "ai") next = "ai";
  else if (source.next === "finished") next = stage === "battle" ? "ai" : "human";
  const myFleet = normalizeFleet(source.my_fleet, "own");
  const enemyFleet = normalizeFleet(source.enemy_fleet, "enemy");
  const fallbackFleet = (side) => FLEET_FALLBACK.map((spec) => ({
    id: spec.id, name: spec.name, length: spec.length, hits: 0, sunk: false, remaining: spec.length, cells: [],
  }));
  const enemyBoard = normalizeBoard(source.enemy_board);
  const myBoard = normalizeBoard(source.my_board);
  const shots = firstInt(source.shots);
  return {
    size: SIZE,
    stage,
    status,
    next,
    finished,
    outcome,
    endReason: finished ? safeString(source.end_reason, "") : "",
    myBoard,
    enemyBoard,
    myFleet: myFleet.length ? myFleet : fallbackFleet("own"),
    enemyFleet: enemyFleet.length ? enemyFleet : fallbackFleet("enemy"),
    myRemainingShips: firstInt(source.my_remaining_ships, 5),
    myRemainingCells: firstInt(source.my_remaining_cells, 14),
    enemyRemainingShips: firstInt(source.enemy_remaining_ships, 5),
    enemyRemainingCells: firstInt(source.enemy_remaining_cells, 14),
    shots,
    hits: firstInt(source.hits),
    accuracy: clampInt(source.accuracy, 0, 100, 0),
    aiShots: firstInt(source.ai_shots),
    aiHits: firstInt(source.ai_hits),
    aiAccuracy: clampInt(source.ai_accuracy, 0, 100, 0),
    streak: firstInt(source.streak),
    aiStreak: firstInt(source.ai_streak),
    lastShot: normalizeShot(source.last_shot),
    lastAiShot: normalizeShot(source.last_ai_shot),
    lastEvent: source.last_event && typeof source.last_event === "object" ? source.last_event : {},
    eventSeq: firstInt(source.event_seq),
    bestShots: isInt(source.best_shots) && source.best_shots >= 14 && source.best_shots <= 64 ? source.best_shots : null,
    newBestShots: source.new_best_shots === true,
    hint: safeString(source.hint, ""),
    rules: safeString(source.rules, ""),
    raw: source,
  };
}

function teamWord(spectator, party) {
  if (spectator) return "好友队";
  return party ? "你们" : "你";
}

export function render(root, room, api) {
  if (typeof globalThis.__battleshipRenderSeed !== "number") globalThis.__battleshipRenderSeed = 0;
  const uid = ++globalThis.__battleshipRenderSeed;
  const apiMove = api && typeof api.move === "function" ? api.move.bind(api) : null;

  let currentRoom = room && typeof room === "object" ? room : {};
  let phase = safeString(currentRoom.phase, "playing") || "playing";
  let spectator = currentRoom.spectator === true;
  let party = currentRoom.party === true;
  let view = normalizeView(currentRoom.view);
  let destroyed = false;
  let pending = false;
  let activeSide = view.stage === "battle" ? "enemy" : "own";
  let cursor = { row: 3, col: 3 };
  let noteText = "";
  let noteTimer = 0;
  let renderedFleetSig = "";
  let lastEventSeq = view.eventSeq;
  let lastStage = view.stage;
  let hasPainted = false;
  let resumeBoardFocus = false;
  const timers = new Set();
  const listeners = [];

  // ------------------------------------------------------------------ helpers
  const listen = (target, type, handler, options) => {
    target.addEventListener(type, handler, options);
    listeners.push([target, type, handler, options]);
  };
  const later = (fn, ms) => {
    const id = setTimeout(() => {
      timers.delete(id);
      if (!destroyed) fn();
    }, ms);
    timers.add(id);
    return id;
  };
  const setText = (node, text) => {
    const value = String(text);
    if (node && node.textContent !== value) node.textContent = value;
  };
  const setAttr = (node, name, value) => {
    if (node && node.getAttribute(name) !== value) node.setAttribute(name, value);
  };
  const setData = (node, name, value) => {
    if (node && node.dataset[name] !== value) node.dataset[name] = value;
  };

  function isFinished() {
    return view.finished || TERMINAL.has(view.status);
  }
  function isPaused() {
    return phase === "paused" && !isFinished();
  }
  function canPlace() {
    return !destroyed && !pending && phase === "playing" && !spectator
      && view.stage === "placing" && view.status === "placing" && !view.finished;
  }
  function canFire() {
    return !destroyed && !pending && phase === "playing" && !spectator
      && view.stage === "battle" && view.status === "playing" && view.next === "human" && !view.finished;
  }
  function isUnknownEnemy(row, col) {
    return inBounds(row, col) && view.enemyBoard[row][col] === ENEMY.UNKNOWN;
  }
  function shipAt(row, col) {
    for (const ship of view.myFleet) {
      for (const cell of ship.cells) {
        if (cell[0] === row && cell[1] === col) return ship;
      }
    }
    return null;
  }

  // ------------------------------------------------------------------ static DOM
  root.classList.add("battleship");
  setData(root, "game", "battleship");
  root.setAttribute("aria-label", "海战棋对局");
  const stage = root;
  // The root is the size container; the deck below carries the grid / flex
  // layout so container queries can restyle the deck itself (a container
  // cannot style its own box).
  const deck = el("div", "battleship-deck");

  const top = el("header", "battleship-top");
  const crest = el("span", "battleship-crest");
  crest.setAttribute("aria-hidden", "true");
  crest.innerHTML = COMPASS_SVG;
  const heading = el("div", "battleship-heading");
  const eyebrow = el("p", "battleship-eyebrow", "BATTLESHIP · 海图作战室");
  const title = el("h2", "battleship-title", "海战棋");
  const subtitle = el("p", "battleship-subtitle", "8×8 舰队对决 · 命中继续开炮");
  heading.append(eyebrow, title, subtitle);
  const turnPill = el("span", "battleship-turn");
  const turnDot = el("i", "battleship-turn-dot");
  turnDot.setAttribute("aria-hidden", "true");
  const turnLabel = el("span", "battleship-turn-label", "布阵中");
  turnPill.append(turnDot, turnLabel);

  const status = el("p", "battleship-status");
  status.id = `battleship-status-${uid}`;
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  status.setAttribute("aria-atomic", "true");
  const statusKicker = el("span", "battleship-status-kicker", "");
  const statusText = el("span", "battleship-status-text", "");
  const statusMini = el("span", "battleship-mini", "");
  status.append(statusKicker, statusText, statusMini);

  const hud = el("div", "battleship-hud");
  hud.setAttribute("aria-label", "对局数据");
  function makeStat(key, label) {
    const card = el("div", "battleship-stat");
    card.dataset.stat = key;
    const labelNode = el("span", "battleship-stat-label", label);
    const value = el("span", "battleship-stat-value", "—");
    const sub = el("span", "battleship-stat-sub", "");
    card.append(labelNode, value, sub);
    hud.append(card);
    return { card, label: labelNode, value, sub };
  }
  const stats = {
    mine: makeStat("my-ships", "我方舰队"),
    enemy: makeStat("enemy-ships", "敌方舰队"),
    fire: makeStat("fire", "开炮 / 命中"),
    best: makeStat("best", "最少炮击"),
  };
  top.append(crest, heading, hud, turnPill);

  const lastLine = el("p", "battleship-last");
  lastLine.dataset.role = "last-shot";

  const tabs = el("div", "battleship-tabs");
  tabs.setAttribute("role", "tablist");
  tabs.setAttribute("aria-label", "切换海域");
  const tabButtons = {};
  for (const side of SIDES) {
    const tab = button("", "battleship-tab");
    tab.dataset.side = side;
    tab.setAttribute("role", "tab");
    tab.setAttribute("aria-controls", `battleship-grid-${side}-${uid}`);
    tab.id = `battleship-tab-${side}-${uid}`;
    const icon = el("span", "battleship-tab-icon", side === "enemy" ? "◎" : "⚓");
    icon.setAttribute("aria-hidden", "true");
    const label = el("span", "battleship-tab-label", side === "enemy" ? "敌方海域" : "我方海域");
    const badge = el("span", "battleship-tab-badge", "");
    tab.append(icon, label, badge);
    tabButtons[side] = tab;
    tabs.append(tab);
  }
  tabs.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight" && event.key !== "Home" && event.key !== "End") return;
    event.preventDefault();
    let next = activeSide === "enemy" ? "own" : "enemy";
    if (event.key === "Home") next = "enemy";
    if (event.key === "End") next = "own";
    setSide(next, true);
  });

  const boardsWrap = el("div", "battleship-boards");
  const boardEls = {};
  const cells = { enemy: [], own: [] };
  const fleetLists = {};
  const remain = {};
  const boardSub = {};
  const ownAiLine = {};

  function makeCell(side, row, col) {
    const cell = el("button", "battleship-cell");
    cell.type = "button";
    cell.dataset.side = side;
    cell.dataset.row = String(row);
    cell.dataset.col = String(col);
    cell.dataset.coord = coordText(row, col);
    cell.dataset.state = "unknown";
    cell.tabIndex = -1;
    const glyph = el("span", "battleship-cell-glyph");
    glyph.setAttribute("aria-hidden", "true");
    cell.append(glyph);
    return cell;
  }

  function buildFleet(side, fleet) {
    const list = fleetLists[side];
    list.replaceChildren();
    for (const ship of fleet) {
      const item = el("li", "battleship-ship");
      item.dataset.side = side;
      item.dataset.shipId = String(ship.id);
      item.dataset.sunk = String(ship.sunk);
      item.dataset.length = String(ship.length);
      const hull = el("span", "battleship-ship-hull");
      hull.setAttribute("aria-hidden", "true");
      for (let i = 0; i < ship.length; i++) hull.append(el("i", "battleship-ship-seg"));
      const copy = el("span", "battleship-ship-copy");
      const name = el("span", "battleship-ship-name", ship.name);
      const state = el("span", "battleship-ship-state", "");
      copy.append(name, state);
      item.append(hull, copy);
      list.append(item);
    }
    renderedFleetSig = fleetSignature();
  }

  function fleetSignature() {
    return SIDES.map((side) => view[side === "enemy" ? "enemyFleet" : "myFleet"]
      .map((ship) => `${ship.id}:${ship.length}:${ship.name}`).join(",")).join("|");
  }

  function buildBoard(side) {
    const board = el("section", "battleship-board");
    board.dataset.side = side;
    board.setAttribute("aria-label", side === "enemy" ? "敌方海域" : "我方海域");
    const titleId = `battleship-title-${side}-${uid}`;

    const head = el("div", "battleship-board-head");
    const headCopy = el("div", "battleship-board-copy");
    const kicker = el("p", "battleship-board-kicker", side === "enemy" ? "TARGET WATERS" : "HOME WATERS");
    const boardTitle = el("h3", "battleship-board-title", side === "enemy" ? "敌方海域" : "我方海域");
    boardTitle.id = titleId;
    board.setAttribute("aria-labelledby", titleId);
    const sub = el("p", "battleship-board-sub", "");
    sub.dataset.role = `${side}-sub`;
    if (side === "enemy") sub.textContent = "○ 未中 · ✦ 命中 · ✕ 已击沉";
    else sub.textContent = "◆ 舰体 · ✦ 中弹 · ○ 被击空";
    boardSub[side] = sub;
    headCopy.append(kicker, boardTitle, sub);
    const remainBox = el("div", "battleship-remain");
    remainBox.dataset.role = `${side}-remaining`;
    const remainMain = el("span", "battleship-remain-main", "");
    const remainSub = el("span", "battleship-remain-sub", "");
    remainBox.append(remainMain, remainSub);
    remain[side] = { main: remainMain, sub: remainSub };
    head.append(headCopy, remainBox);

    const chart = el("div", "battleship-chart");
    const frame = el("div", "battleship-frame");
    const colRuler = el("div", "battleship-col-ruler");
    colRuler.setAttribute("aria-hidden", "true");
    for (let col = 0; col < SIZE; col++) colRuler.append(el("span", "", FILES[col]));
    const rowRuler = el("div", "battleship-row-ruler");
    rowRuler.setAttribute("aria-hidden", "true");
    for (let row = 0; row < SIZE; row++) rowRuler.append(el("span", "", String(row + 1)));
    const grid = el("div", "battleship-grid");
    grid.id = `battleship-grid-${side}-${uid}`;
    grid.dataset.side = side;
    grid.setAttribute("role", "grid");
    grid.setAttribute("aria-rowcount", String(SIZE));
    grid.setAttribute("aria-colcount", String(SIZE));
    grid.setAttribute("aria-label", side === "enemy" ? "敌方海域 8×8 海图" : "我方海域 8×8 海图");
    for (let row = 0; row < SIZE; row++) {
      for (let col = 0; col < SIZE; col++) {
        const cell = makeCell(side, row, col);
        cells[side].push(cell);
        grid.append(cell);
      }
    }
    frame.append(colRuler, rowRuler, grid);
    chart.append(frame);

    const fleetList = el("ul", "battleship-fleet");
    fleetList.dataset.side = side;
    fleetList.setAttribute("aria-label", side === "enemy" ? "敌方舰队状态" : "我方舰队状态");
    fleetLists[side] = fleetList;

    board.append(head, chart, fleetList);
    boardEls[side] = board;
    return board;
  }

  boardsWrap.append(buildBoard("enemy"), buildBoard("own"));

  const actions = el("div", "battleship-actions");
  const rerollBtn = button("", "secondary battleship-reroll");
  rerollBtn.append(el("span", "battleship-btn-icon", "↻"), el("span", "battleship-btn-label", "重新布阵"));
  rerollBtn.setAttribute("aria-label", "重新布阵：随机重排我方 5 艘战舰");
  const startBtn = button("", "primary battleship-start");
  startBtn.append(el("span", "battleship-btn-icon", "▶"), el("span", "battleship-btn-label", "开始作战"));
  startBtn.setAttribute("aria-label", "开始作战：进入炮击阶段，你先开炮");
  actions.append(rerollBtn, startBtn);

  const banner = el("div", "battleship-banner");
  banner.hidden = true;
  banner.setAttribute("aria-hidden", "true");
  const bannerKicker = el("span", "battleship-banner-kicker", "");
  const bannerTitle = el("strong", "battleship-banner-title", "");
  const bannerText = el("span", "battleship-banner-text", "");
  const bannerRecord = el("span", "battleship-banner-record", "");
  banner.append(bannerKicker, bannerTitle, bannerText, bannerRecord);

  const veil = el("div", "battleship-veil");
  veil.hidden = true;
  veil.setAttribute("aria-hidden", "true");
  const veilCard = el("div", "battleship-veil-card");
  veilCard.append(el("strong", "battleship-veil-title", "对局已暂停"),
    el("span", "battleship-veil-text", "点下方「继续游戏」接着打，棋盘和伙伴都在等你。"));
  veil.append(veilCard);

  const note = el("p", "battleship-note");
  note.hidden = true;
  note.setAttribute("role", "status");
  note.setAttribute("aria-live", "polite");

  const body = el("div", "battleship-body");
  body.append(tabs, boardsWrap, actions);
  deck.append(top, status, lastLine, body, banner, veil, note);
  stage.append(deck);

  // ---------------------------------------------------------------- cell setup
  // Index the buttons created inside each grid for O(1) paint.
  cells.enemy.length = 0;
  cells.own.length = 0;
  for (const side of SIDES) {
    const grid = boardEls[side].querySelector(".battleship-grid");
    const list = [];
    for (let row = 0; row < SIZE; row++) list.push([]);
    for (const node of grid.children) {
      const row = Number(node.dataset.row);
      const col = Number(node.dataset.col);
      if (inBounds(row, col)) list[row][col] = node;
    }
    cells[side] = list;
  }

  // ------------------------------------------------------------------- state
  function findNearestUnknown(fromRow, fromCol) {
    if (isUnknownEnemy(fromRow, fromCol)) return { row: fromRow, col: fromCol };
    for (let radius = 1; radius < SIZE * 2; radius++) {
      let best = null;
      let bestDistance = Infinity;
      for (let row = 0; row < SIZE; row++) {
        for (let col = 0; col < SIZE; col++) {
          if (!isUnknownEnemy(row, col)) continue;
          const distance = Math.abs(row - fromRow) + Math.abs(col - fromCol);
          if (distance > radius || distance >= bestDistance) continue;
          // Prefer staying on the same row/column, then reading order.
          const offAxis = row !== fromRow && col !== fromCol ? 1 : 0;
          if (distance < bestDistance || (best === null)
            || (distance === bestDistance && offAxis < (best.row !== fromRow && best.col !== fromCol ? 1 : 0))
            || (distance === bestDistance
              && (row !== fromRow && col !== fromCol) === (best.row !== fromRow && best.col !== fromCol)
              && (row < best.row || (row === best.row && col < best.col)))) {
            best = { row, col };
            bestDistance = distance;
          }
        }
      }
      if (best) return best;
    }
    return null;
  }

  function ensureCursor() {
    cursor = { row: clampInt(cursor.row, 0, SIZE - 1, 3), col: clampInt(cursor.col, 0, SIZE - 1, 3) };
    if (!canFire()) return;
    if (!isUnknownEnemy(cursor.row, cursor.col)) {
      const best = findNearestUnknown(cursor.row, cursor.col);
      if (best) cursor = best;
    }
  }

  function focusCell(row, col) {
    const node = cells.enemy[row]?.[col];
    if (node && !node.disabled && typeof node.focus === "function") {
      try { node.focus({ preventScroll: true }); } catch { node.focus(); }
    }
  }

  function setSide(side, focusTab = false) {
    if (side !== "enemy" && side !== "own") return;
    if (activeSide === side) {
      if (focusTab) tabButtons[side].focus({ preventScroll: true });
      return;
    }
    activeSide = side;
    paint();
    if (focusTab) tabButtons[side].focus({ preventScroll: true });
  }

  // -------------------------------------------------------------------- notes
  function clearNote() {
    if (noteTimer) {
      clearTimeout(noteTimer);
      timers.delete(noteTimer);
      noteTimer = 0;
    }
    noteText = "";
    note.hidden = true;
    note.textContent = "";
  }
  function showNote(message) {
    if (destroyed) return;
    const text = safeString(message, "").trim();
    if (!text) return;
    clearNote();
    noteText = text;
    note.textContent = text;
    note.hidden = false;
    noteTimer = later(() => {
      noteTimer = 0;
      noteText = "";
      note.hidden = true;
    }, NOTE_MS);
  }

  // ------------------------------------------------------------- submit actions
  function dispatch(payload, focusAfter) {
    if (destroyed || pending) return false;
    if (!apiMove) {
      showNote("当前连接不能提交这一步，请刷新页面后再试。");
      return false;
    }
    const action = payload && payload.action;
    pending = true;
    clearNote();
    paint();
    let outcome;
    try {
      outcome = apiMove(payload);
    } catch {
      pending = false;
      showNote("这一步没有提交成功，请再试一次。");
      paint();
      return false;
    }
    Promise.resolve(outcome).then((ok) => {
      if (destroyed) return;
      pending = false;
      if (ok === false) showNote("这一步没有提交成功，请再试一次。");
      paint();
      if (ok !== false && focusAfter === "cell") resumeBoardFocus = true;
      if (ok !== false && action === "start" && canFire()) {
        ensureCursor();
        paint();
        focusCell(cursor.row, cursor.col);
        resumeBoardFocus = false;
      } else if (ok !== false && action === "reroll" && canPlace()) {
        rerollBtn.focus({ preventScroll: true });
      } else if (focusAfter === "cell" && canFire()) {
        ensureCursor();
        paint();
        focusCell(cursor.row, cursor.col);
        resumeBoardFocus = false;
      }
    }).catch(() => {
      if (destroyed) return;
      pending = false;
      showNote("这一步没有提交成功，请再试一次。");
      paint();
    });
    return true;
  }

  function fireAt(row, col) {
    if (destroyed || pending) return false;
    if (!inBounds(row, col)) return false;
    if (!canFire()) return false;
    if (!isUnknownEnemy(row, col)) {
      showNote(`${coordText(row, col)} 已经打过了，换一个还没探测的格子吧。`);
      return false;
    }
    cursor = { row, col };
    return dispatch({ action: "fire", row, col }, "cell");
  }

  rerollBtn.addEventListener("click", () => {
    if (destroyed || pending) return;
    if (!canPlace()) {
      if (isPaused()) showNote("对局已暂停，点下方「继续游戏」后再布阵。");
      return;
    }
    dispatch({ action: "reroll" });
  });
  startBtn.addEventListener("click", () => {
    if (destroyed || pending) return;
    if (!canPlace()) {
      if (isPaused()) showNote("对局已暂停，点下方「继续游戏」后再开始作战。");
      return;
    }
    dispatch({ action: "start" });
  });

  // ------------------------------------------------------------ board listeners
  const enemyGrid = boardEls.enemy.querySelector(".battleship-grid");
  listen(enemyGrid, "click", (event) => {
    const node = event.target && event.target.closest ? event.target.closest(".battleship-cell") : null;
    if (!node || !enemyGrid.contains(node) || node.dataset.side !== "enemy") return;
    const row = Number(node.dataset.row);
    const col = Number(node.dataset.col);
    if (!inBounds(row, col)) return;
    cursor = { row, col };
    fireAt(row, col);
  });
  listen(enemyGrid, "keydown", (event) => {
    const keys = ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End"];
    if (!keys.includes(event.key)) return;
    const node = event.target && event.target.closest ? event.target.closest(".battleship-cell") : null;
    if (!node || node.dataset.side !== "enemy") return;
    if (!canFire()) return;
    event.preventDefault();
    let row = cursor.row;
    let col = cursor.col;
    let found = null;
    if (event.key === "Home" || event.key === "End") {
      const start = event.key === "Home" ? 0 : SIZE - 1;
      const step = event.key === "Home" ? 1 : -1;
      for (let c = start; c >= 0 && c < SIZE; c += step) {
        if (isUnknownEnemy(row, c)) { found = { row, col: c }; break; }
      }
      if (!found) {
        for (let r = 0; r < SIZE && !found; r++) {
          for (let c = 0; c < SIZE; c++) if (isUnknownEnemy(r, c)) { found = { row: r, col: c }; break; }
        }
      }
    } else {
      const dr = event.key === "ArrowUp" ? -1 : event.key === "ArrowDown" ? 1 : 0;
      const dc = event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : 0;
      let r = row + dr;
      let c = col + dc;
      while (inBounds(r, c)) {
        if (isUnknownEnemy(r, c)) { found = { row: r, col: c }; break; }
        r += dr;
        c += dc;
      }
    }
    if (found) {
      cursor = found;
      paint();
      focusCell(found.row, found.col);
    }
  });
  for (const side of SIDES) {
    for (const tab of [tabButtons[side]]) {
      listen(tab, "click", () => setSide(side, true));
    }
  }

  // ----------------------------------------------------------------- painting
  function turnInfo() {
    if (isPaused()) return { label: "已暂停", tone: "paused" };
    if (pending) return { label: "提交中", tone: "pending" };
    if (spectator && !isFinished()) return { label: "观战中", tone: "watch" };
    if (view.finished) {
      if (view.outcome === WIN) return { label: "胜利", tone: "win" };
      if (view.outcome === LOSS) {
        return view.endReason === "conceded" ? { label: "已认输", tone: "loss" } : { label: "败北", tone: "loss" };
      }
      if (view.outcome === STOPPED) return { label: "已放下", tone: "stopped" };
      return { label: "已结束", tone: "stopped" };
    }
    if (view.stage === "placing") return { label: "布阵中", tone: "placing" };
    if (view.next === "ai") return { label: "伙伴瞄准中", tone: "ai" };
    return { label: "轮到你", tone: "human" };
  }

  function statusInfo() {
    const team = teamWord(spectator, party);
    if (isPaused()) {
      return { kicker: "已暂停", tone: "paused", text: "对局已暂停 · 点下方「继续游戏」接着打。" };
    }
    if (pending) return { kicker: "提交中", tone: "pending", text: "正在提交这一炮…" };
    if (view.outcome === WIN) {
      return {
        kicker: "胜利", tone: "win",
        text: `${team}击沉了敌方全部 5 艘战舰，用了 ${view.shots} 炮${view.newBestShots ? "，刷新最少炮击纪录" : ""}。`,
      };
    }
    if (view.outcome === LOSS) {
      if (view.endReason === "conceded") {
        return { kicker: "认输", tone: "loss", text: `${team}认输了，这局算伙伴获胜。` };
      }
      return { kicker: "败北", tone: "loss", text: `${team === "你" ? "你的" : team + "的"}舰队被击沉了，伙伴用了 ${view.aiShots} 炮。` };
    }
    if (view.outcome === STOPPED || view.finished) {
      return { kicker: "已放下", tone: "stopped", text: "本局已放下，不算胜负。" };
    }
    if (spectator) {
      if (view.stage === "placing") return { kicker: "观战", tone: "watch", text: "观战中 · 队友正在布阵。" };
      if (view.next === "ai") return { kicker: "观战", tone: "watch", text: "观战中 · 伙伴正在瞄准…" };
      return { kicker: "观战", tone: "watch", text: "观战中 · 等待队友开炮。" };
    }
    if (view.stage === "placing") {
      return { kicker: "布阵", tone: "placing", text: "布阵阶段：看看自己的 5 艘战舰，可「重新布阵」，满意就「开始作战」。" };
    }
    if (view.next === "ai") {
      return { kicker: "伙伴瞄准中", tone: "ai", text: "伙伴正在瞄准… 等这一炮打完就轮到你。" };
    }
    const near = view.lastShot;
    const streakLine = view.streak >= 2 ? `已连中 ${view.streak} 炮，继续！` : "";
    if (near && near.hit && view.lastEvent && view.lastEvent.type === "fire") {
      const sunkLine = near.sunk && near.ship ? `击沉了敌方${near.ship}！` : "命中！";
      return { kicker: "轮到你", tone: "human", text: `${sunkLine}${streakLine || "还能继续开炮，再选一格。"}` };
    }
    return { kicker: "轮到你", tone: "human", text: `轮到你开炮 · 点敌方海域未探测的格子。${streakLine}` };
  }

  function paintTop() {
    const turn = turnInfo();
    turnLabel.textContent = turn.label;
    turnPill.dataset.tone = turn.tone;
    setData(root, "turn", turn.tone);
    const info = statusInfo();
    status.dataset.tone = info.tone;
    setText(statusKicker, info.kicker);
    setText(statusText, info.text);
    const bestText = view.bestShots === null ? "—" : `${view.bestShots} 炮`;
    setText(statusMini, `开炮 ${view.shots} · 命中 ${view.hits} · 准确率 ${view.accuracy}% · 最少 ${bestText}`);
    setData(root, "tone", info.tone);
  }

  function paintStats() {
    const best = view.bestShots;
    setText(stats.mine.value, `${view.myRemainingShips}/${view.myFleet.length || 5} 艘`);
    setText(stats.mine.sub, `${view.myRemainingCells}/14 格`);
    setText(stats.enemy.value, `${view.enemyRemainingShips}/${view.enemyFleet.length || 5} 艘`);
    setText(stats.enemy.sub, `${view.enemyRemainingCells}/14 格`);
    setText(stats.fire.value, `${view.shots} 炮 · ${view.hits} 中`);
    const streakText = view.streak >= 2 ? ` · 连击 ${view.streak}` : "";
    setText(stats.fire.sub, `准确率 ${view.accuracy}%${streakText}`);
    setText(stats.best.value, best === null ? "—" : `${best} 炮`);
    setText(stats.best.sub, view.newBestShots && view.outcome === WIN ? "新纪录！" : best === null ? "尚无纪录" : "获胜最少炮击");
    stats.best.card.classList.toggle("is-record", view.newBestShots && view.outcome === WIN);
    stats.mine.card.classList.toggle("is-danger", view.myRemainingShips <= 1 && !view.finished);
    stats.enemy.card.classList.toggle("is-danger", view.enemyRemainingShips <= 1 && !view.finished);
    stats.fire.card.classList.toggle("is-hot", view.streak >= 2 && view.next === "human" && !view.finished);
  }

  function paintTabs() {
    for (const side of SIDES) {
      const tab = tabButtons[side];
      const active = side === activeSide;
      setAttr(tab, "aria-selected", active ? "true" : "false");
      tab.tabIndex = active ? 0 : -1;
      tab.classList.toggle("is-active", active);
      const left = side === "enemy" ? view.enemyRemainingShips : view.myRemainingShips;
      const badgeNode = tab.querySelector(".battleship-tab-badge");
      setText(badgeNode, `${left} 艘`);
      tab.setAttribute("aria-label", `${side === "enemy" ? "敌方海域" : "我方海域"}，还剩 ${left} 艘`);
      boardEls[side].dataset.active = active ? "true" : "false";
      boardEls[side].classList.toggle("is-active", active);
    }
  }

  function paintBoards() {
    const enemyRemain = remain.enemy;
    setText(enemyRemain.main, `还剩 ${view.enemyRemainingShips} 艘`);
    setText(enemyRemain.sub, `${view.enemyRemainingCells} 格未打`);
    const ownRemain = remain.own;
    setText(ownRemain.main, `还剩 ${view.myRemainingShips} 艘`);
    setText(ownRemain.sub, `${view.myRemainingCells} 格未伤`);
    setText(boardSub.enemy, "○ 未中 · ✦ 命中 · ✕ 已击沉");
    setText(boardSub.own, `伙伴已开炮 ${view.aiShots} 次、命中 ${view.aiHits} 次`);
    const listening = view.outcome === "user_won" || view.outcome === "bot_won";
    boardEls.enemy.classList.toggle("is-aiming", !pending && !view.finished && view.stage === "battle" && view.next === "ai" && !spectator);
    boardEls.enemy.classList.toggle("is-listening", !pending && canFire());
    boardEls.own.classList.toggle("is-listening", listening && !view.finished);
  }

  function shipMeta(ship, row, col) {
    if (!ship || !ship.cells.length) return { orient: "h", part: "single" };
    const first = ship.cells[0];
    const last = ship.cells[ship.cells.length - 1];
    const horizontal = first[0] === last[0];
    let index = ship.cells.findIndex((cell) => cell[0] === row && cell[1] === col);
    if (index < 0) index = 0;
    const part = ship.cells.length === 1 ? "single" : index === 0 ? "bow" : index === ship.cells.length - 1 ? "stern" : "mid";
    return { orient: horizontal ? "h" : "v", part };
  }

  function paintEnemyCell(row, col) {
    const node = cells.enemy[row][col];
    if (!node) return;
    const code = view.enemyBoard[row][col];
    const state = code === ENEMY.MISS ? "miss" : code === ENEMY.HIT ? "hit" : code === ENEMY.SUNK ? "sunk" : "unknown";
    const coord = coordText(row, col);
    const actionable = canFire() && state === "unknown";
    // The shared shell's syncAvailability() re-enables every button in
    // #game-view on each refresh unless it carries data-game-disabled="true".
    // Mark locked cells so tried / off-turn / paused cells stay natively
    // disabled (not merely aria-disabled) between our paints.
    if (actionable) node.removeAttribute("data-game-disabled");
    else node.dataset.gameDisabled = "true";
    node.disabled = !actionable;
    node.tabIndex = actionable && cursor.row === row && cursor.col === col ? 0 : -1;
    node.dataset.state = state;
    node.setAttribute("aria-disabled", actionable ? "false" : "true");
    node.setAttribute("aria-label", `敌方海域 ${coord}：${EL[state]}${actionable ? "，可开炮" : ""}`);
    node.classList.toggle("is-unknown", state === "unknown");
    node.classList.toggle("is-miss", state === "miss");
    node.classList.toggle("is-hit", state === "hit");
    node.classList.toggle("is-sunk", state === "sunk");
    node.classList.toggle("is-actionable", actionable);
    const glyph = node.firstElementChild;
    if (glyph) setText(glyph, state === "miss" ? "○" : state === "hit" ? "✦" : state === "sunk" ? "✕" : "");
    const fresh = Boolean(view.lastShot && !view.finished && view.lastEvent
      && view.lastEvent.type === "fire" && view.lastShot.row === row && view.lastShot.col === col);
    node.classList.toggle("is-fresh", fresh);
    node.classList.toggle("is-target", actionable && cursor.row === row && cursor.col === col);
  }

  function paintOwnCell(row, col) {
    const node = cells.own[row][col];
    if (!node) return;
    const code = view.myBoard[row][col];
    const ship = shipAt(row, col);
    const state = code === MY.SHIP ? "ship" : code === MY.HIT ? "ship-hit" : code === MY.MISS ? "miss" : "unknown";
    const coord = coordText(row, col);
    node.dataset.gameDisabled = "true";
    node.disabled = true;
    node.tabIndex = -1;
    node.dataset.state = state;
    node.setAttribute("aria-disabled", "true");
    node.classList.toggle("is-unknown", state === "unknown");
    node.classList.toggle("is-ship", state === "ship" || state === "ship-hit");
    node.classList.toggle("is-hit", state === "ship-hit");
    node.classList.toggle("is-miss", state === "miss");
    node.classList.toggle("is-sunk", Boolean(ship && ship.sunk && state === "ship-hit"));
    node.classList.toggle("is-actionable", false);
    let label;
    if (state === "unknown") label = "未挨打的空海";
    else if (state === "miss") label = "被击空（未命中）";
    else if (state === "ship") label = `${ship ? ship.name : "舰船"}舰体，未受损`;
    else label = `${ship ? ship.name : "舰船"}被击中${ship && ship.sunk ? "，已沉没" : ""}`;
    node.setAttribute("aria-label", `我方海域 ${coord}：${label}`);
    if (ship) {
      const meta = shipMeta(ship, row, col);
      node.dataset.shipId = String(ship.id);
      node.dataset.shipOrient = meta.orient;
      node.dataset.shipPart = meta.part;
    } else {
      delete node.dataset.shipId;
      delete node.dataset.shipOrient;
      delete node.dataset.shipPart;
    }
    const glyph = node.firstElementChild;
    const sunkNow = Boolean(ship && ship.sunk);
    if (glyph) setText(glyph, state === "ship-hit" ? (sunkNow ? "✕" : "✦") : state === "miss" ? "○" : "");
    const fresh = Boolean(view.lastAiShot && !view.finished && view.lastEvent
      && view.lastEvent.type === "ai_fire" && view.lastAiShot.row === row && view.lastAiShot.col === col);
    node.classList.toggle("is-fresh", fresh);
  }

  function paintCells() {
    for (let row = 0; row < SIZE; row++) {
      for (let col = 0; col < SIZE; col++) {
        paintEnemyCell(row, col);
        paintOwnCell(row, col);
      }
    }
  }

  function paintFleet(side) {
    const list = fleetLists[side];
    const fleet = side === "enemy" ? view.enemyFleet : view.myFleet;
    let items = [...list.children];
    if (items.length !== fleet.length) {
      buildFleet(side, fleet);
      items = [...list.children];
    }
    fleet.forEach((ship, index) => {
      const item = items[index];
      if (!item) return;
      setData(item, "shipId", String(ship.id));
      setData(item, "sunk", String(ship.sunk));
      setData(item, "length", String(ship.length));
      item.classList.toggle("is-sunk", ship.sunk);
      item.classList.toggle("is-damaged", !ship.sunk && ship.hits > 0);
      const nameNode = item.querySelector(".battleship-ship-name");
      setText(nameNode, ship.name);
      const stateNode = item.querySelector(".battleship-ship-state");
      setText(stateNode, ship.sunk ? "已击沉" : `${ship.hits}/${ship.length}`);
      const segs = item.querySelectorAll(".battleship-ship-seg");
      segs.forEach((seg, i) => {
        seg.classList.toggle("is-filled", i < ship.hits);
        seg.classList.toggle("is-scorched", ship.sunk);
      });
      const word = side === "enemy" ? "敌方" : "我方";
      let detail;
      if (ship.sunk) detail = "已击沉";
      else if (ship.hits > 0) detail = `中弹 ${ship.hits}/${ship.length} 格`;
      else detail = "未受损";
      item.setAttribute("aria-label", `${word}${ship.name}，${ship.length} 格，${detail}`);
    });
  }

  function paintActions() {
    const show = view.stage === "placing" && !view.finished && !isPaused() && !spectator;
    actions.hidden = !show;
    actions.classList.toggle("is-pending", pending);
    rerollBtn.disabled = !show || pending;
    startBtn.disabled = !show || pending;
    setAttr(rerollBtn, "aria-disabled", rerollBtn.disabled ? "true" : "false");
    setAttr(startBtn, "aria-disabled", startBtn.disabled ? "true" : "false");
    setText(startBtn.querySelector(".battleship-btn-label"), pending ? "提交中…" : "开始作战");
    setText(rerollBtn.querySelector(".battleship-btn-label"), pending ? "提交中…" : "重新布阵");
  }

  function shotBrief(shot, who) {
    if (!shot) return "";
    const target = who === "ai" ? "你的" : "敌方";
    let result;
    if (!shot.hit) result = "落空";
    else if (shot.sunk) result = `击沉${target}${shot.ship || "战舰"}`;
    else result = `命中${target}${shot.ship || "战舰"}`;
    return `${who === "ai" ? "伙伴" : "你"} ${shot.coord} ${result}`;
  }

  function paintLast() {
    if (view.outcome === STOPPED) {
      lastLine.textContent = "最新战报：本局已放下，不计胜负。";
      lastLine.dataset.tone = "stopped";
      return;
    }
    const parts = [];
    if (view.lastAiShot) parts.push(shotBrief(view.lastAiShot, "ai"));
    if (view.lastShot) parts.push(shotBrief(view.lastShot, "human"));
    let text;
    if (parts.length) text = `最新战报：${parts.join(" · ")}`;
    else if (view.stage === "placing") text = "最新战报：舰队正在布阵，海面还很安静。";
    else text = "最新战报：海面平静，等你打响第一炮。";
    setText(lastLine, text);
    lastLine.dataset.tone = view.outcome === "user_won" ? "win" : view.outcome === "bot_won" ? "loss" : "";
  }

  function paintBanner() {
    const spectatorWord = teamWord(spectator, party);
    let tone = "";
    let kicker = "";
    let title = "";
    let text = "";
    let record = "";
    if (view.outcome === WIN) {
      tone = "win";
      kicker = spectator ? "TEAM VICTORY" : "VICTORY";
      title = spectator ? "好友队凯旋" : party ? "全队凯旋" : "全歼敌舰";
      text = `${spectatorWord}用 ${view.shots} 炮击沉了敌方 5 艘战舰，准确率 ${view.accuracy}%。`;
      if (view.newBestShots) record = `新纪录 · 最少炮击 ${view.shots} 炮`;
      else if (view.bestShots !== null) record = `最少炮击纪录 ${view.bestShots} 炮`;
    } else if (view.outcome === LOSS) {
      tone = view.endReason === "conceded" ? "concede" : "loss";
      kicker = tone === "concede" ? "FORFEIT" : "FLEET LOST";
      title = tone === "concede" ? (spectator ? "好友队认输了" : "你认输了") : (spectator ? "好友队舰队沉没" : party ? "全队舰队沉没" : "舰队沉没");
      if (tone === "concede") {
        text = `这局算伙伴获胜——${spectatorWord}认输，计入负场。`;
      } else {
        text = `伙伴用 ${view.aiShots} 炮击沉了${spectator ? "好友队" : party ? "你们" : "你"}的 5 艘战舰。`;
        if (view.bestShots !== null) record = `最少炮击纪录仍是 ${view.bestShots} 炮`;
      }
    }
    // stopped / abandoned: no banner, no celebration, no win/loss wording.
    if (!tone) {
      banner.hidden = true;
      banner.removeAttribute("data-tone");
      banner.dataset.tone = "";
      bannerKicker.textContent = "";
      bannerTitle.textContent = "";
      bannerText.textContent = "";
      bannerRecord.textContent = "";
      record = "";
      stage.classList.remove("is-celebrating");
      setData(root, "banner", "");
      return;
    }
    banner.dataset.tone = tone;
    setText(bannerKicker, kicker);
    setText(bannerTitle, title);
    setText(bannerText, text);
    setText(bannerRecord, record);
    bannerRecord.hidden = !record;
    banner.hidden = false;
    stage.classList.toggle("is-celebrating", tone === "win");
    setData(root, "banner", tone);
  }

  function paintChrome() {
    const paused = isPaused();
    const finished = isFinished();
    root.dataset.phase = phase;
    root.dataset.stage = view.stage;
    root.dataset.status = view.status;
    root.dataset.next = view.next;
    root.dataset.outcome = view.outcome;
    root.dataset.endReason = view.endReason;
    root.dataset.pending = String(pending);
    root.dataset.paused = String(paused);
    root.dataset.spectator = String(spectator);
    root.dataset.party = String(party);
    root.dataset.activeSide = activeSide;
    root.classList.toggle("is-paused", paused);
    root.classList.toggle("is-finished", finished);
    root.classList.toggle("is-stopped", view.outcome === STOPPED);
    root.classList.toggle("is-placing", view.stage === "placing" && !finished);
    root.classList.toggle("is-battle", view.stage === "battle" && !finished);
    root.classList.toggle("is-aiming", !pending && !finished && view.stage === "battle" && view.next === "ai" && !spectator);
    root.classList.toggle("is-my-turn", canFire());
    veil.hidden = !paused;
    for (const side of SIDES) {
      const board = boardEls[side];
      board.dataset.active = side === activeSide ? "true" : "false";
    }
  }

  function paint() {
    if (destroyed) return;
    ensureCursor();
    paintChrome();
    paintTop();
    paintStats();
    paintLast();
    paintTabs();
    paintBoards();
    paintCells();
    paintFleet("enemy");
    paintFleet("own");
    paintActions();
    paintBanner();
  }

  // ------------------------------------------------------------------- update
  function update(nextRoom) {
    if (destroyed) return;
    if (nextRoom && typeof nextRoom === "object") currentRoom = nextRoom;
    const previousPhase = phase;
    const previousStage = view.stage;
    const previousEventSeq = lastEventSeq;
    const activeElement = typeof document !== "undefined" ? document.activeElement : null;
    const focusedEnemyCell = Boolean(activeElement && activeElement.classList
      && activeElement.classList.contains("battleship-cell") && activeElement.dataset.side === "enemy");

    phase = safeString(currentRoom.phase, "playing") || "playing";
    spectator = currentRoom.spectator === true;
    party = currentRoom.party === true;
    const nextView = normalizeView(currentRoom.view);
    const nextEventSeq = nextView.eventSeq;

    // The table moved from placing into battle (possibly while another tab was
    // active): bring the target sea forward on narrow layouts.
    if (nextView.stage === "battle" && previousStage !== "battle") activeSide = "enemy";
    if (nextView.stage === "placing" && !hasPainted) activeSide = "own";

    // A brand new round resets the cursor; an unchanged position keeps it.
    if (nextView.stage === "placing" && nextEventSeq === 0 && hasPainted) {
      cursor = { row: 3, col: 3 };
    }
    view = nextView;
    lastEventSeq = nextEventSeq;

    if (phase !== previousPhase) clearNote();
    const fleetNow = fleetSignature();
    if (fleetNow !== renderedFleetSig || !fleetLists.enemy.children.length || !fleetLists.own.children.length) {
      buildFleet("enemy", view.enemyFleet);
      buildFleet("own", view.myFleet);
    }

    ensureCursor();
    paint();

    // Keep keyboard focus useful: after a shot the fired cell becomes disabled,
    // so hand focus to the new cursor cell when the human may still fire.
    if (focusedEnemyCell && canFire()) {
      focusCell(cursor.row, cursor.col);
    } else if (canFire() && nextEventSeq !== previousEventSeq && activeElement
      && activeElement.classList && activeElement.classList.contains("battleship-cell")) {
      focusCell(cursor.row, cursor.col);
    }
    if (resumeBoardFocus) {
      if (canFire()) {
        ensureCursor();
        focusCell(cursor.row, cursor.col);
      }
      if (!canFire() || view.finished) resumeBoardFocus = false;
    }
    hasPainted = true;
    lastStage = view.stage;
  }

  // ------------------------------------------------------------------ destroy
  function destroy() {
    if (destroyed) return;
    destroyed = true;
    for (const timer of timers) clearTimeout(timer);
    timers.clear();
    noteTimer = 0;
    for (const [target, type, handler, options] of listeners) {
      target.removeEventListener(type, handler, options);
    }
    listeners.length = 0;
    root.classList.remove("battleship", "is-paused", "is-finished", "is-stopped", "is-placing",
      "is-battle", "is-aiming", "is-my-turn", "is-celebrating");
    for (const key of ["game", "phase", "stage", "status", "next", "outcome", "endReason", "pending",
      "paused", "spectator", "party", "activeSide", "turn", "tone", "banner"]) {
      delete root.dataset[key];
    }
    root.removeAttribute("aria-label");
    root.replaceChildren();
  }

  update(room);
  return { update, destroy };
}

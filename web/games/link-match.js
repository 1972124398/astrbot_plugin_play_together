// 连连看 renderer: a warm-paper / deep-forest tile board driven entirely by
// the server's public view.  This module never decides whether a pair may be
// removed: it only submits small JSON commands through `api.move(...)`
// ({"action":"pick","row":r,"col":c}, {"action":"shuffle"},
// {"action":"level","value":"easy"|"classic"}), paints `room.view`, draws the
// server-returned `last_event.path` as a short SVG connection line, and shows
// `view.hint` (produced by the shared “更多 → 提示” menu) without adding a
// second hint button of its own.
import { el } from "../ui.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const SEND_TIMEOUT_MS = 15000;
const PATH_SHOW_MS = 780;
const GHOST_MS = 470;
const DEAL_MS = 620;
const TICK_MS = 250;
const DEFAULT_ROWS = 8;
const DEFAULT_COLS = 8;
const DIFFICULTY_SPECS = [
  { id: "easy", name: "轻松", detail: "6×6", rows: 6, cols: 6, totalPairs: 18 },
  { id: "classic", name: "经典", detail: "8×8", rows: 8, cols: 8, totalPairs: 32 },
];
const KNOWN_STATUS = new Set(["playing", "won", "stopped"]);
const HINT_FALLBACK = "这两张牌现在可以连起来。";

let renderSequence = 0;

// ------------------------------------------------------------------ helpers
function isInt(value) {
  return typeof value === "number" && Number.isInteger(value);
}

function clampInt(value, low, high, fallback = low) {
  if (typeof value !== "number" || !Number.isFinite(value)) return fallback;
  return Math.min(high, Math.max(low, Math.round(value)));
}

function cleanText(value) {
  return typeof value === "string" ? value.trim() : "";
}

function formatTime(seconds) {
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) return "--:--";
  const total = Math.floor(seconds);
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  return `${String(minutes).padStart(2, "0")}:${String(rest).padStart(2, "0")}`;
}

function positionText(row, col) {
  return `第 ${row + 1} 行第 ${col + 1} 列`;
}

function prefersReducedMotion() {
  return typeof window.matchMedia === "function"
    && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function nextFrame(callback) {
  if (typeof requestAnimationFrame === "function") requestAnimationFrame(callback);
  else setTimeout(callback, 16);
}

function svgNode(tag, className) {
  const node = document.createElementNS(SVG_NS, tag);
  node.setAttribute("class", className);
  return node;
}

// ------------------------------------------------------------- view cleanup
function normalizeCoords(raw, rows, cols, allowBorder = false) {
  if (!Array.isArray(raw)) return [];
  const lowRow = allowBorder ? -1 : 0;
  const highRow = allowBorder ? rows : rows - 1;
  const lowCol = allowBorder ? -1 : 0;
  const highCol = allowBorder ? cols : cols - 1;
  const points = [];
  for (const item of raw) {
    if (!Array.isArray(item) || item.length !== 2) continue;
    const [row, col] = item;
    if (!isInt(row) || !isInt(col)) continue;
    if (row < lowRow || row > highRow || col < lowCol || col > highCol) continue;
    points.push([row, col]);
  }
  return points;
}

function normalizeSelected(raw, rows, cols) {
  if (!raw || typeof raw !== "object") return null;
  const { row, col } = raw;
  if (!isInt(row) || !isInt(col)) return null;
  if (row < 0 || col < 0 || row >= rows || col >= cols) return null;
  return { row, col };
}

function normalizeHint(raw, rows, cols) {
  if (!raw || typeof raw !== "object") return null;
  const coordinates = normalizeCoords(raw.coordinates, rows, cols);
  if (coordinates.length !== 2) return null;
  if (coordinates[0][0] === coordinates[1][0] && coordinates[0][1] === coordinates[1][1]) return null;
  const text = cleanText(raw.text);
  return {
    coordinates,
    symbol: typeof raw.symbol === "string" ? raw.symbol : "",
    text: text || HINT_FALLBACK,
  };
}

function normalizeEvent(raw, rows, cols) {
  const event = raw && typeof raw === "object" ? raw : {};
  return {
    seq: isInt(event.seq) ? event.seq : 0,
    type: typeof event.type === "string" ? event.type : "start",
    coordinates: normalizeCoords(event.coordinates, rows, cols, false),
    path: normalizeCoords(event.path, rows, cols, true),
    turns: isInt(event.turns) ? event.turns : null,
    symbol: typeof event.symbol === "string" ? event.symbol : "",
    symbols: Array.isArray(event.symbols)
      ? event.symbols.filter(item => typeof item === "string").slice(0, 2) : [],
    reason: typeof event.reason === "string" ? event.reason : "",
    newBest: event.new_best === true,
  };
}

function normalizeBestTimes(raw) {
  const source = raw && typeof raw === "object" ? raw : {};
  const result = {};
  for (const spec of DIFFICULTY_SPECS) {
    const value = source[spec.id];
    result[spec.id] = isInt(value) && value >= 1 ? value : null;
  }
  return result;
}

function normalizeView(raw, phase, roomOutcome) {
  const view = raw && typeof raw === "object" ? raw : {};
  const rows = clampInt(view.rows, 4, 12, DEFAULT_ROWS);
  const cols = clampInt(view.cols, 4, 12, DEFAULT_COLS);
  const grid = [];
  for (let row = 0; row < rows; row += 1) {
    const source = Array.isArray(view.grid) && Array.isArray(view.grid[row]) ? view.grid[row] : [];
    const line = [];
    for (let col = 0; col < cols; col += 1) {
      const cell = source[col];
      line.push(typeof cell === "string" && cell.length > 0 && cell.length <= 4 ? cell : 0);
    }
    grid.push(line);
  }
  let status = KNOWN_STATUS.has(view.status) ? view.status : "playing";
  let outcome = typeof view.outcome === "string" ? view.outcome : "";
  if (phase === "finished") {
    if (status === "playing") status = roomOutcome === "puzzle_win" ? "won" : "stopped";
    if (!outcome) outcome = status === "won" ? "puzzle_win" : "stopped";
  }
  let difficulty = view.difficulty === "easy" || view.difficulty === "classic" ? view.difficulty : "classic";
  const spec = DIFFICULTY_SPECS.find(item => item.id === difficulty) || DIFFICULTY_SPECS[1];
  const bestTimes = normalizeBestTimes(view.best_times);
  const bestTime = isInt(view.best_time) && view.best_time >= 1
    ? view.best_time : bestTimes[difficulty];
  const remaining = clampInt(view.remaining, 0, rows * cols, 0);
  const totalPairs = isInt(view.total_pairs) && view.total_pairs > 0
    ? view.total_pairs : rows * cols / 2;
  const pairsLeft = clampInt(view.pairs_left, 0, totalPairs,
    Math.floor(remaining / 2));
  return {
    rows,
    cols,
    grid,
    difficulty,
    difficultyName: typeof view.difficulty_name === "string" && view.difficulty_name
      ? view.difficulty_name : spec.name,
    selected: normalizeSelected(view.selected, rows, cols),
    hint: normalizeHint(view.hint, rows, cols),
    event: normalizeEvent(view.last_event, rows, cols),
    remaining,
    totalPairs,
    pairsLeft,
    matchedPairs: clampInt(view.matched_pairs, 0, totalPairs, totalPairs - pairsLeft),
    moves: clampInt(view.moves, 0, 1e9, 0),
    elapsed: clampInt(view.elapsed, 0, 1e9, 0),
    started: view.started === true,
    startedAt: typeof view.started_at === "number" && Number.isFinite(view.started_at)
      ? view.started_at : null,
    bestTime: isInt(bestTime) && bestTime >= 1 ? bestTime : null,
    bestTimes,
    newBest: view.new_best === true,
    status,
    outcome,
    finished: status !== "playing" || phase === "finished",
    shuffleCount: clampInt(view.shuffle_count, 0, 1e9, 0),
    autoShuffleCount: clampInt(view.auto_shuffle_count, 0, 1e9, 0),
  };
}

// ----------------------------------------------------------- local feedback
function eventMessage(model) {
  const event = model.event;
  const coords = event.coordinates;
  const symbol = event.symbol || "图案";
  const turns = isInt(event.turns) ? `${event.turns} 个转角` : "";
  const first = coords[0];
  const second = coords[1];
  switch (event.type) {
    case "start":
      return {
        tone: "info",
        text: "点两张相同的牌，用不超过两个转角的空路把它们连起来消掉。",
      };
    case "select":
      return first && {
        tone: "info",
        text: `选中了${positionText(first[0], first[1])}的「${symbol}」，再点一张相同的牌来连接。`,
      };
    case "deselect":
      return first && {
        tone: "info",
        text: `已取消${positionText(first[0], first[1])}的选择。`,
      };
    case "mismatch": {
      if (!first || !second) break;
      if (event.reason === "blocked" || (event.symbols.length === 2 && event.symbols[0] === event.symbols[1])) {
        return {
          tone: "warn",
          text: `两张「${symbol}」之间没有不超过两个转角的空路（可以绕棋盘外圈），已改选${positionText(second[0], second[1])}。`,
        };
      }
      const left = event.symbols[0] || "?";
      const right = event.symbols[1] || "?";
      return {
        tone: "warn",
        text: `图案不同：「${left}」和「${right}」不是一对，已改选${positionText(second[0], second[1])}。`,
      };
    }
    case "remove":
      return {
        tone: "good",
        text: `消去一对「${symbol}」${turns ? `（${turns}）` : ""}！还剩 ${model.pairsLeft} 对。`,
      };
    case "auto_shuffle":
      return {
        tone: "info",
        text: `消去一对「${symbol}」后没有能连的对子，已自动重排剩余牌，继续找下一对吧。`,
      };
    case "win":
      return {
        tone: "win",
        text: `消去最后一对「${symbol}」${turns ? `（${turns}）` : ""}，全部 ${model.totalPairs} 对都消完啦！`,
      };
    case "shuffle":
      return {
        tone: "info",
        text: `已重排剩余 ${model.remaining} 张牌（手动第 ${model.shuffleCount} 次），不计步、不停表。`,
      };
    case "hint":
      return {
        tone: "info",
        text: "提示已标出两张能连的牌，按提示把它们连起来吧。",
      };
    case "level":
      return {
        tone: "info",
        text: `已切换到「${model.difficultyName}」难度：${model.rows}×${model.cols}，共 ${model.totalPairs} 对。`,
      };
    case "stopped":
      return { tone: "info", text: "这一局先收在这里。" };
    default:
      break;
  }
  return { tone: "info", text: "点两张相同的牌，用不超过两个转角的空路把它们连起来消掉。" };
}

// ===========================================================================
// renderer
// ===========================================================================
export function render(root, room, api) {
  const uid = ++renderSequence;
  const stage = el("section", "lk-stage");
  stage.setAttribute("aria-label", "连连看");
  stage.dataset.room = typeof room?.id === "string" ? room.id : "";

  // ------------------------------------------------------------------ header
  const layout = el("div", "lk-layout");
  const top = el("div", "lk-top");
  const heading = el("div", "lk-heading");
  const titleId = `lk-title-${uid}`;
  const title = el("h2", "lk-title", "连而消之");
  title.id = titleId;
  heading.append(
    el("p", "lk-eyebrow", "LINK MATCH · 连 连 看"),
    title,
    el("p", "lk-rule", "两张相同图案，不超过两个转角，就能一起消掉。"),
  );

  const stats = el("div", "lk-stats");
  stats.setAttribute("role", "group");
  stats.setAttribute("aria-label", "本局数据");
  function makeStat(label, extra = "", hint = "") {
    const wrap = el("div", `lk-stat${extra ? ` ${extra}` : ""}`);
    const value = el("strong", "lk-stat-value", "0");
    value.setAttribute("aria-hidden", "true");
    const labelNode = el("span", "lk-stat-label", label);
    if (hint) wrap.title = hint;
    wrap.append(labelNode, value);
    stats.append(wrap);
    return value;
  }
  const remainingValue = makeStat("剩牌", "lk-stat-remaining", "棋盘上剩余的牌数");
  const movesValue = makeStat("步数", "lk-stat-moves", "尝试配对的次数（点下第二张牌才计一步）");
  const timeValue = makeStat("用时", "lk-stat-time", "从第一次落子开始计时，暂停时冻结");
  const bestValue = makeStat("最佳", "lk-stat-best", "当前难度通关的最快用时");
  top.append(heading, stats);

  // ----------------------------------------------------------------- toolbar
  const toolbar = el("div", "lk-toolbar");
  const levels = el("div", "lk-levels");
  levels.setAttribute("role", "group");
  levels.setAttribute("aria-label", "难度（第一张牌落下前可切换）");
  const levelButtons = new Map();
  for (const spec of DIFFICULTY_SPECS) {
    const node = el("button", "lk-level");
    node.type = "button";
    node.dataset.level = spec.id;
    node.append(el("span", "lk-level-name", spec.name), el("span", "lk-level-size", spec.detail));
    node.setAttribute("aria-label", `${spec.name}难度，${spec.detail}`);
    node.addEventListener("click", () => onLevel(spec.id));
    levels.append(node);
    levelButtons.set(spec.id, node);
  }
  const tools = el("div", "lk-tools");
  const autoChip = el("span", "lk-auto");
  autoChip.hidden = true;
  const shuffleButton = el("button", "lk-shuffle");
  shuffleButton.type = "button";
  shuffleButton.title = "重新打乱剩余图案（不计步，不停表）";
  shuffleButton.setAttribute("aria-label", "重排剩余图案");
  const shuffleIcon = el("span", "lk-shuffle-icon", "↻");
  shuffleIcon.setAttribute("aria-hidden", "true");
  shuffleButton.append(shuffleIcon, el("span", "lk-shuffle-text", "重排"));
  shuffleButton.addEventListener("click", onShuffle);
  tools.append(autoChip, shuffleButton);
  toolbar.append(levels, tools);

  // ------------------------------------------------------------------- board
  const boardArea = el("div", "lk-board-area");
  const frame = el("div", "lk-board-frame");
  const board = el("div", "lk-board");
  board.setAttribute("role", "group");
  board.setAttribute("aria-label", "连连看棋盘");
  board.setAttribute("aria-describedby", titleId);

  const pathLayer = svgNode("svg", "lk-path-layer");
  pathLayer.setAttribute("aria-hidden", "true");
  pathLayer.setAttribute("focusable", "false");
  const pathGlow = svgNode("polyline", "lk-path-glow");
  const pathLine = svgNode("polyline", "lk-path-line");
  const pathDotA = svgNode("circle", "lk-path-dot");
  const pathDotB = svgNode("circle", "lk-path-dot");
  for (const node of [pathGlow, pathLine]) {
    node.setAttribute("fill", "none");
    node.setAttribute("stroke-linecap", "round");
    node.setAttribute("stroke-linejoin", "round");
  }
  pathLayer.append(pathGlow, pathLine, pathDotA, pathDotB);

  const ghostLayer = el("div", "lk-ghost-layer");
  ghostLayer.setAttribute("aria-hidden", "true");

  const finishOverlay = el("div", "lk-finish");
  finishOverlay.hidden = true;
  finishOverlay.setAttribute("aria-hidden", "true");
  const finishCard = el("div", "lk-finish-card");
  const finishSeal = el("span", "lk-finish-seal", "✓");
  const finishTitle = el("strong", "lk-finish-title", "清盘完成");
  const finishSub = el("span", "lk-finish-sub", "");
  finishCard.append(finishSeal, finishTitle, finishSub);
  finishOverlay.append(finishCard);

  const pauseOverlay = el("div", "lk-pause");
  pauseOverlay.hidden = true;
  pauseOverlay.setAttribute("aria-hidden", "true");
  const pauseCard = el("div", "lk-pause-card");
  pauseCard.append(el("span", "lk-pause-mark", "❚❚"), el("strong", "lk-pause-title", "已暂停"),
    el("span", "lk-pause-sub", "用时已冻结，点下方“继续游戏”回来接着连"));
  pauseOverlay.append(pauseCard);

  frame.append(board, pathLayer, ghostLayer, finishOverlay, pauseOverlay);
  boardArea.append(frame);

  // -------------------------------------------------------------------- foot
  const foot = el("div", "lk-foot");
  const feedback = el("p", "lk-feedback");
  feedback.setAttribute("role", "status");
  feedback.setAttribute("aria-live", "polite");
  feedback.setAttribute("aria-atomic", "true");
  feedback.tabIndex = -1;
  feedback.dataset.tone = "info";
  const feedbackMark = el("span", "lk-feedback-mark");
  feedbackMark.setAttribute("aria-hidden", "true");
  const feedbackText = el("span", "lk-feedback-text", "");
  feedback.append(feedbackMark, feedbackText);
  const hintBox = el("p", "lk-hint");
  hintBox.hidden = true;
  hintBox.setAttribute("role", "note");
  const hintMark = el("span", "lk-hint-mark", "✦");
  hintMark.setAttribute("aria-hidden", "true");
  const hintText = el("span", "lk-hint-text", "");
  hintBox.append(hintMark, el("span", "lk-hint-label", "提示"), hintText);
  foot.append(feedback, hintBox);

  layout.append(top, toolbar, boardArea, foot);
  stage.append(layout);
  root.append(stage);

  // ------------------------------------------------------------------- state
  let destroyed = false;
  let currentRoom = null;
  let model = null;
  let rows = 0;
  let cols = 0;
  let cards = [];
  let lastRoomId = "";
  let lastRevision = null;
  let lastSignature = "";
  let lastReply = "";
  let lastEventKey = "";
  let localNote = "";
  let pending = null;
  let tabStop = 0;
  let lastFocused = null;
  let ticker = null;
  let pathTimer = 0;
  let dealTimer = 0;
  let resizeFrame = 0;
  const ghostTimers = new Set();
  const elapsedAnchor = { base: 0, at: 0, running: false };

  // -------------------------------------------------------------- pending/api
  function interactive() {
    if (destroyed || !currentRoom || pending) return false;
    const phase = typeof currentRoom.phase === "string" ? currentRoom.phase : "playing";
    return phase === "playing" && model && model.status === "playing";
  }

  function roomFlags() {
    const phase = currentRoom && typeof currentRoom.phase === "string" ? currentRoom.phase : "playing";
    const outcome = currentRoom && typeof currentRoom.outcome === "string" ? currentRoom.outcome : "";
    const won = model.status === "won" || (phase === "finished" && outcome === "puzzle_win");
    const stopped = model.status === "stopped" || (phase === "finished" && !won);
    const finished = won || stopped || phase === "finished" || model.status !== "playing";
    const paused = phase === "paused" && !finished;
    return { phase, outcome, won, stopped, finished, paused };
  }

  function clearPending() {
    if (!pending) return;
    if (pending.timer) clearTimeout(pending.timer);
    pending = null;
  }

  function failPending(message) {
    if (!pending || destroyed) return;
    clearPending();
    localNote = message;
    paint();
  }

  function sendMove(payload) {
    if (!interactive()) return;
    localNote = "";
    const baseRevision = isInt(currentRoom.revision) ? currentRoom.revision : null;
    pending = {
      roomId: lastRoomId,
      revision: baseRevision,
      reply: lastReply,
      timer: setTimeout(() => {
        if (destroyed || !pending) return;
        pending = null;
        localNote = "等了一会儿还没收到回应，可以再试一次。";
        paint();
      }, SEND_TIMEOUT_MS),
    };
    paint();
    let result;
    try {
      result = typeof api?.move === "function" ? api.move(payload) : false;
    } catch {
      failPending("这一步没有发出去，请再试一次。");
      return;
    }
    Promise.resolve(result).then(ok => {
      if (destroyed) return;
      if (ok === false) {
        failPending("这一步没有发出去，检查一下连接再试一次。");
        return;
      }
      if (pending) {
        clearPending();
        paint();
      }
    }).catch(() => {
      if (!destroyed) failPending("这一步没有发出去，检查一下连接再试一次。");
    });
  }

  // ----------------------------------------------------------------- actions
  function onCard(row, col) {
    if (destroyed || !currentRoom || !interactive()) return;
    const record = cards[row * cols + col];
    if (!record || !record.symbol) return;
    lastFocused = row * cols + col;
    tabStop = lastFocused;
    syncTabStops();
    sendMove({ action: "pick", row, col });
  }

  function onShuffle() {
    if (!interactive()) return;
    sendMove({ action: "shuffle" });
  }

  function onLevel(id) {
    if (!interactive() || !model) return;
    if (model.difficulty === id) return;
    if (model.started || model.moves > 0 || model.selected) return;
    sendMove({ action: "level", value: id });
  }

  function handleBoardKey(event) {
    const key = event.key;
    if (!["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End"].includes(key)) return;
    const active = document.activeElement;
    if (!active || !board.contains(active)) return;
    const index = cards.findIndex(record => record.card === active);
    if (index < 0 || !cards.length) return;
    event.preventDefault();
    let row = Math.floor(index / cols);
    let col = index % cols;
    let targetRow = row;
    let targetCol = col;
    if (key === "ArrowUp") targetRow = (row - 1 + rows) % rows;
    else if (key === "ArrowDown") targetRow = (row + 1) % rows;
    else if (key === "ArrowLeft") targetCol = (col - 1 + cols) % cols;
    else if (key === "ArrowRight") targetCol = (col + 1) % cols;
    else if (key === "Home") targetCol = 0;
    else targetCol = cols - 1;
    let target = -1;
    let tryRow = targetRow;
    let tryCol = targetCol;
    for (let step = 0; step < rows * cols; step += 1) {
      const candidate = tryRow * cols + tryCol;
      if (cards[candidate].symbol) {
        target = candidate;
        break;
      }
      if (key === "ArrowUp") tryRow = (tryRow - 1 + rows) % rows;
      else if (key === "ArrowDown") tryRow = (tryRow + 1) % rows;
      else if (key === "ArrowLeft" || key === "Home") tryCol = (tryCol - 1 + cols) % cols;
      else tryCol = (tryCol + 1) % cols;
    }
    if (target >= 0) {
      tabStop = target;
      lastFocused = target;
      syncTabStops();
      try {
        cards[target].card.focus({ preventScroll: true });
      } catch {
        cards[target].card.focus();
      }
    }
  }

  // -------------------------------------------------------------- board build
  function syncTabStops() {
    cards.forEach((record, index) => {
      record.card.tabIndex = index === tabStop ? 0 : -1;
    });
  }

  function buildBoard(nextRows, nextCols) {
    rows = nextRows;
    cols = nextCols;
    cards = [];
    tabStop = 0;
    lastFocused = null;
    hidePath();
    clearGhosts();
    clearDealTimer();
    const fragment = document.createDocumentFragment();
    for (let row = 0; row < rows; row += 1) {
      for (let col = 0; col < cols; col += 1) {
        const card = el("button", "lk-card");
        card.type = "button";
        card.dataset.row = String(row);
        card.dataset.col = String(col);
        const glyph = el("span", "lk-glyph");
        glyph.setAttribute("aria-hidden", "true");
        const mark = el("span", "lk-card-mark");
        mark.setAttribute("aria-hidden", "true");
        card.append(glyph, mark);
        card.addEventListener("click", () => onCard(row, col));
        card.addEventListener("focus", () => {
          const index = row * cols + col;
          if (tabStop !== index) {
            tabStop = index;
            syncTabStops();
          }
          if (cards[index] && cards[index].symbol) lastFocused = index;
        });
        fragment.append(card);
        cards.push({ card, glyph, mark, row, col, symbol: 0 });
      }
    }
    board.replaceChildren(fragment);
    board.style.setProperty("--lk-cols", String(cols));
    board.dataset.cols = String(cols);
    board.setAttribute("aria-label", `连连看棋盘，${rows} 行 ${cols} 列，共 ${rows * cols} 张牌`);
    syncTabStops();
    fitBoard();
  }

  // --------------------------------------------------------------- animations
  function clearDealTimer() {
    if (dealTimer) {
      clearTimeout(dealTimer);
      dealTimer = 0;
    }
  }

  function markDealing(indices, stagger = 0) {
    if (destroyed || prefersReducedMotion() || !indices.length) return;
    clearDealTimer();
    for (const index of indices) {
      const record = cards[index];
      if (!record || !record.symbol) continue;
      record.card.classList.remove("is-dealing");
      if (stagger) record.card.style.setProperty("--lk-i", String(index % 20));
    }
    void board.offsetWidth;
    for (const index of indices) {
      const record = cards[index];
      if (record && record.symbol) record.card.classList.add("is-dealing");
    }
    dealTimer = setTimeout(() => {
      dealTimer = 0;
      for (const record of cards) record.card.classList.remove("is-dealing");
    }, DEAL_MS + Math.min(20, cards.length) * 14);
  }

  function animateEntrance() {
    if (prefersReducedMotion()) return;
    const all = [];
    for (let index = 0; index < cards.length; index += 1) {
      if (cards[index].symbol) all.push(index);
    }
    markDealing(all, 1);
  }

  function animateChanged(previousGrid, nextGrid) {
    if (!previousGrid || !nextGrid || prefersReducedMotion()) return;
    if (previousGrid.length !== nextGrid.length) return;
    const changed = [];
    for (let row = 0; row < nextGrid.length; row += 1) {
      for (let col = 0; col < nextGrid[row].length; col += 1) {
        const before = previousGrid[row]?.[col] || 0;
        const after = nextGrid[row][col] || 0;
        if (after && before !== after) changed.push(row * cols + col);
      }
    }
    markDealing(changed, 0);
  }

  function clearGhosts() {
    for (const timer of ghostTimers) clearTimeout(timer);
    ghostTimers.clear();
    ghostLayer.replaceChildren();
  }

  function hidePath() {
    if (pathTimer) {
      clearTimeout(pathTimer);
      pathTimer = 0;
    }
    pathLayer.classList.remove("is-showing");
  }

  function mapPoint(row, col) {
    const frameRect = frame.getBoundingClientRect();
    const boardRect = board.getBoundingClientRect();
    if (frameRect.width <= 0 || boardRect.width <= 0 || !cols || !rows) return [0, 0];
    const cellWidth = boardRect.width / cols;
    const cellHeight = boardRect.height / rows;
    let x = (boardRect.left - frameRect.left) + (col + 0.5) * cellWidth;
    let y = (boardRect.top - frameRect.top) + (row + 0.5) * cellHeight;
    // Outside-ring waypoints (row -1 / rows, col -1 / cols) are clamped to the
    // narrow frame padding just outside the grid, never onto the tiles and
    // never outside the tray.  Tying the margin to the real padding keeps the
    // route visibly outside the board on both phones and wide screens.
    const padding = parseFloat(getComputedStyle(frame).paddingTop) || 6;
    const margin = Math.max(1.6, Math.min(padding * 0.45, 6));
    x = Math.max(margin, Math.min(frameRect.width - margin, x));
    y = Math.max(margin, Math.min(frameRect.height - margin, y));
    return [x, y];
  }

  function showPath(points) {
    if (destroyed || !Array.isArray(points) || points.length < 2) return;
    if (prefersReducedMotion() && !points.length) return;
    const frameRect = frame.getBoundingClientRect();
    if (frameRect.width < 10 || frameRect.height < 10) return;
    const mapped = points.map(([row, col]) => mapPoint(row, col));
    const rounded = (value) => Math.round(value * 10) / 10;
    const attribute = mapped.map(([x, y]) => `${rounded(x)},${rounded(y)}`).join(" ");
    pathGlow.setAttribute("points", attribute);
    pathLine.setAttribute("points", attribute);
    let length = 0;
    for (let index = 1; index < mapped.length; index += 1) {
      length += Math.abs(mapped[index][0] - mapped[index - 1][0]) + Math.abs(mapped[index][1] - mapped[index - 1][1]);
    }
    pathLayer.setAttribute("viewBox", `0 0 ${rounded(frameRect.width)} ${rounded(frameRect.height)}`);
    pathLayer.style.setProperty("--lk-len", String(Math.max(1, rounded(length))));
    const radius = Math.max(3.2, Math.min(5.2, Math.min(frameRect.width, frameRect.height) * 0.012));
    const first = mapped[0];
    const last = mapped[mapped.length - 1];
    pathDotA.setAttribute("cx", rounded(first[0]));
    pathDotA.setAttribute("cy", rounded(first[1]));
    pathDotA.setAttribute("r", String(rounded(radius)));
    pathDotB.setAttribute("cx", rounded(last[0]));
    pathDotB.setAttribute("cy", rounded(last[1]));
    pathDotB.setAttribute("r", String(rounded(radius)));
    hidePath();
    void pathLayer.getBoundingClientRect();
    pathLayer.classList.add("is-showing");
    pathTimer = setTimeout(() => {
      pathTimer = 0;
      pathLayer.classList.remove("is-showing");
    }, prefersReducedMotion() ? 460 : PATH_SHOW_MS);
  }

  function spawnGhosts(coordinates, symbol) {
    if (destroyed || prefersReducedMotion() || !Array.isArray(coordinates) || !coordinates.length) return;
    const frameRect = frame.getBoundingClientRect();
    const boardRect = board.getBoundingClientRect();
    if (frameRect.width <= 0 || boardRect.width <= 0) return;
    const cellWidth = boardRect.width / cols;
    const cellHeight = boardRect.height / rows;
    for (const [row, col] of coordinates) {
      if (row < 0 || col < 0 || row >= rows || col >= cols) continue;
      const [x, y] = mapPoint(row, col);
      const pad = Math.max(1.5, Math.min(cellWidth, cellHeight) * 0.035);
      const ghost = el("span", "lk-ghost", symbol || "");
      if (symbol) ghost.dataset.symbol = symbol;
      ghost.style.left = `${x - cellWidth / 2 + pad}px`;
      ghost.style.top = `${y - cellHeight / 2 + pad}px`;
      ghost.style.width = `${cellWidth - pad * 2}px`;
      ghost.style.height = `${cellHeight - pad * 2}px`;
      ghost.style.fontSize = `${Math.max(12, Math.min(cellWidth, cellHeight) * 0.58)}px`;
      ghostLayer.append(ghost);
      const timer = setTimeout(() => {
        ghostTimers.delete(timer);
        ghost.remove();
      }, GHOST_MS);
      ghostTimers.add(timer);
    }
  }

  // ------------------------------------------------------------------ fitting
  function fitBoard() {
    if (destroyed) return;
    const width = boardArea.clientWidth;
    const height = boardArea.clientHeight;
    if (width <= 0 || height <= 0) return;
    const side = Math.max(96, Math.floor(Math.min(width, height)));
    if (frame.dataset.side === String(side)) return;
    frame.dataset.side = String(side);
    frame.style.width = `${side}px`;
    frame.style.height = `${side}px`;
  }

  function scheduleFit() {
    if (destroyed || resizeFrame) return;
    resizeFrame = nextFrame(() => {
      resizeFrame = 0;
      fitBoard();
    });
  }

  // ------------------------------------------------------------------- ticker
  function displayElapsed() {
    if (!model) return 0;
    if (!model.started) return 0;
    if (!elapsedAnchor.running) return model.elapsed;
    const extra = (performance.now() - elapsedAnchor.at) / 1000;
    return Math.max(model.elapsed, Math.floor(model.elapsed + extra));
  }

  function paintClock() {
    if (!model) return;
    const next = formatTime(displayElapsed());
    if (timeValue.textContent !== next) timeValue.textContent = next;
  }

  function syncTicker() {
    if (destroyed || !model) return;
    const flags = roomFlags();
    elapsedAnchor.base = model.elapsed;
    elapsedAnchor.at = performance.now();
    elapsedAnchor.running = model.started && !flags.finished && !flags.paused && model.status === "playing";
    if (elapsedAnchor.running) {
      if (!ticker) ticker = setInterval(paintClock, TICK_MS);
    } else if (ticker) {
      clearInterval(ticker);
      ticker = null;
    }
    paintClock();
  }

  // ---------------------------------------------------------------- focus UX
  function focusCard(index) {
    if (index < 0 || index >= cards.length) return;
    tabStop = index;
    lastFocused = index;
    syncTabStops();
    try {
      cards[index].card.focus({ preventScroll: true });
    } catch {
      cards[index].card.focus();
    }
  }

  function ensureFocus() {
    if (destroyed || !currentRoom || lastFocused === null) return;
    const flags = roomFlags();
    const active = document.activeElement;
    const activeRecord = active ? cards.find(record => record.card === active) : null;
    if (activeRecord && !activeRecord.card.disabled) return;
    if (active && active !== document.body && active !== activeRecord?.card) {
      if (activeRecord === null) return; // never steal focus from menus/buttons
    }
    if (flags.finished || model.finished) {
      lastFocused = null;
      try {
        feedback.focus({ preventScroll: true });
      } catch {
        /* engines without focus options */
      }
      return;
    }
    if (!interactive()) return;
    for (let step = 0; step < cards.length; step += 1) {
      const index = (lastFocused + step) % cards.length;
      if (cards[index].symbol) {
        focusCard(index);
        return;
      }
    }
  }

  // -------------------------------------------------------------------- paint
  function paint() {
    if (destroyed || !currentRoom || !model) return;
    const flags = roomFlags();
    const editable = interactive();
    let focusedIndex = cards.findIndex(record => record.card === document.activeElement);

    stage.dataset.phase = flags.finished ? "finished" : flags.phase;
    stage.dataset.state = flags.won ? "won" : flags.stopped ? "stopped"
      : flags.paused ? "paused" : pending ? "busy" : "playing";
    stage.classList.toggle("is-won", flags.won);
    stage.classList.toggle("is-stopped", flags.stopped);
    stage.classList.toggle("is-finished", flags.finished);
    stage.classList.toggle("is-paused", flags.paused);
    stage.classList.toggle("is-busy", Boolean(pending));
    stage.classList.toggle("is-record", flags.won && model.newBest);
    stage.setAttribute("aria-busy", String(Boolean(pending)));

    // ---- cards
    const selected = model.selected;
    const hintSet = new Set();
    if (model.hint) {
      for (const [row, col] of model.hint.coordinates) hintSet.add(`${row}:${col}`);
    }
    const hintVisible = Boolean(model.hint) && !flags.finished;
    for (let index = 0; index < cards.length; index += 1) {
      const record = cards[index];
      const { row, col } = record;
      const symbol = model.grid[row]?.[col] || 0;
      record.symbol = symbol;
      const isSelected = Boolean(selected && selected.row === row && selected.col === col);
      const isHint = hintVisible && hintSet.has(`${row}:${col}`);
      const filled = Boolean(symbol);
      if (record.glyph.textContent !== (symbol || "")) record.glyph.textContent = symbol || "";
      if (symbol) record.card.dataset.symbol = symbol;
      else delete record.card.dataset.symbol;
      record.card.classList.toggle("is-empty", !filled);
      record.card.classList.toggle("is-selected", filled && isSelected);
      record.card.classList.toggle("is-hint", filled && isHint);
      record.card.classList.toggle("is-matched-hint", filled && isHint && isSelected);
      record.card.setAttribute("aria-pressed", String(filled && isSelected));
      let label;
      if (!filled) label = `${positionText(row, col)}，空位`;
      else {
        label = `${positionText(row, col)}，图案「${symbol}」`;
        if (isSelected) label += "，已选中";
        if (isHint) label += "，提示可连";
      }
      if (record.card.getAttribute("aria-label") !== label) record.card.setAttribute("aria-label", label);
      if (filled && isHint) record.card.title = model.hint?.text || "提示：这两张牌可以连起来";
      else if (filled) record.card.title = `第 ${row + 1} 行第 ${col + 1} 列 ·「${symbol}」`;
      else record.card.removeAttribute("title");
      const locked = !editable || !filled;
      if (record.card.disabled !== locked) record.card.disabled = locked;
      if (locked) record.card.dataset.gameDisabled = "true";
      else delete record.card.dataset.gameDisabled;
    }
    if (!cards[tabStop] || !cards[tabStop].symbol) {
      let fallback = -1;
      for (let step = 0; step < cards.length; step += 1) {
        const index = (tabStop + step) % cards.length;
        if (cards[index].symbol) {
          fallback = index;
          break;
        }
      }
      tabStop = fallback >= 0 ? fallback : 0;
    }
    syncTabStops();
    if (focusedIndex >= 0 && cards[focusedIndex] && !cards[focusedIndex].symbol) {
      // The focused tile was just removed: let ensureFocus pick the next one.
      lastFocused = focusedIndex;
    }

    // ---- stats
    remainingValue.textContent = String(model.remaining);
    movesValue.textContent = String(model.moves);
    const clock = formatTime(displayElapsed());
    if (timeValue.textContent !== clock) timeValue.textContent = clock;
    const bestText = model.bestTime === null ? "--:--" : formatTime(model.bestTime);
    if (bestValue.textContent !== bestText) bestValue.textContent = bestText;
    bestValue.classList.toggle("is-record", flags.won && model.newBest);

    // ---- toolbar
    for (const spec of DIFFICULTY_SPECS) {
      const node = levelButtons.get(spec.id);
      const active = model.difficulty === spec.id;
      node.classList.toggle("is-active", active);
      node.setAttribute("aria-pressed", String(active));
      const levelLocked = !editable || model.started || model.moves > 0 || Boolean(model.selected) || active;
      if (node.disabled !== levelLocked) node.disabled = levelLocked;
      if (levelLocked) node.dataset.gameDisabled = "true";
      else delete node.dataset.gameDisabled;
      node.title = active ? `当前难度：${spec.name} ${spec.detail}`
        : levelLocked ? "第一张牌落下后难度锁定；点“再开一局”可在新一局开始前切换"
          : `切换到${spec.name} ${spec.detail}`;
    }
    if (model.autoShuffleCount > 0) {
      autoChip.hidden = false;
      autoChip.textContent = `自动重排 ×${model.autoShuffleCount}`;
    } else {
      autoChip.hidden = true;
      autoChip.textContent = "";
    }
    const shuffleLocked = !editable;
    if (shuffleButton.disabled !== shuffleLocked) shuffleButton.disabled = shuffleLocked;
    if (shuffleLocked) shuffleButton.dataset.gameDisabled = "true";
    else delete shuffleButton.dataset.gameDisabled;
    shuffleButton.title = shuffleLocked ? "现在不能重排" : "重新打乱剩余图案（不计步，不停表）";

    // ---- hint line
    const showHint = Boolean(model.hint) && !flags.finished;
    hintBox.hidden = !showHint;
    if (showHint) {
      const text = model.hint.text;
      if (hintText.textContent !== text) hintText.textContent = text;
    } else if (hintText.textContent) {
      hintText.textContent = "";
    }

    // ---- feedback line
    let note;
    if (localNote) {
      note = { tone: "warn", text: localNote };
    } else if (pending) {
      note = { tone: "info", text: "正在落子，稍等片刻…" };
    } else if (flags.finished) {
      if (flags.won) {
        const record = model.newBest
          ? `刷新「${model.difficultyName}」最佳用时 ${formatTime(model.bestTime)}！`
          : (model.bestTime !== null ? `「${model.difficultyName}」最佳用时 ${formatTime(model.bestTime)}。` : "");
        note = {
          tone: "win",
          text: `全部 ${model.totalPairs} 对都消完啦！用时 ${formatTime(model.elapsed)}、${model.moves} 步。${record}`,
        };
      } else {
        note = {
          tone: "info",
          text: `这一局先收在这里：还剩 ${model.pairsLeft} 对未消，用时 ${formatTime(model.elapsed)}、${model.moves} 步。`,
        };
      }
    } else if (flags.paused) {
      note = { tone: "info", text: "已暂停，用时已冻结；点下方“继续游戏”回来接着连。" };
    } else {
      note = eventMessage(model);
    }
    if (feedback.dataset.tone !== note.tone) feedback.dataset.tone = note.tone;
    if (feedbackText.textContent !== note.text) feedbackText.textContent = note.text;

    // ---- overlays
    finishOverlay.hidden = !flags.finished;
    if (flags.finished) {
      finishSeal.textContent = flags.won ? "✓" : "收";
      finishSeal.classList.toggle("is-stopped", flags.stopped);
      finishTitle.textContent = flags.won ? "清盘完成" : "本局暂收";
      if (flags.won) {
        let sub = `${formatTime(model.elapsed)} · ${model.moves} 步`;
        if (model.newBest) sub += " · 新纪录";
        else if (model.bestTime !== null) sub += ` · 最佳 ${formatTime(model.bestTime)}`;
        finishSub.textContent = sub;
      } else {
        finishSub.textContent = `还剩 ${model.pairsLeft} 对未消`;
      }
    }
    pauseOverlay.hidden = !flags.paused;
  }

  // ------------------------------------------------------------------- update
  function update(nextRoom) {
    if (destroyed || !nextRoom || typeof nextRoom !== "object") return;
    const nextId = typeof nextRoom.id === "string" ? nextRoom.id : "";
    const nextRevision = isInt(nextRoom.revision) ? nextRoom.revision : null;
    const reply = cleanText(nextRoom.last_reply);
    const nextPhase = typeof nextRoom.phase === "string" ? nextRoom.phase : "playing";
    const nextOutcome = typeof nextRoom.outcome === "string" ? nextRoom.outcome : "";
    const nextModel = normalizeView(nextRoom.view, nextPhase, nextOutcome);

    const sameRoom = Boolean(currentRoom) && nextId === lastRoomId;
    if (sameRoom && nextRevision !== null && lastRevision !== null && nextRevision < lastRevision) return;

    const signature = JSON.stringify([
      nextId, nextRevision, nextPhase, nextOutcome, reply,
      nextModel.rows, nextModel.cols, nextModel.grid, nextModel.selected, nextModel.hint,
      nextModel.event, nextModel.remaining, nextModel.pairsLeft, nextModel.moves,
      nextModel.elapsed, nextModel.status, nextModel.outcome, nextModel.difficulty,
      nextModel.bestTime, nextModel.bestTimes, nextModel.newBest,
      nextModel.shuffleCount, nextModel.autoShuffleCount, nextModel.started,
    ]);
    if (sameRoom && signature === lastSignature) return;

    const firstPaint = !currentRoom;
    const roomChanged = firstPaint || nextId !== lastRoomId;
    const previousModel = model;
    const previousGrid = previousModel ? previousModel.grid : null;
    const mustRebuild = roomChanged || nextModel.rows !== rows || nextModel.cols !== cols;

    if (pending && (roomChanged || nextRevision !== pending.revision
      || (reply && reply !== pending.reply) || nextPhase !== "playing")) {
      clearPending();
    }
    if (reply !== lastReply || roomChanged || !pending) {
      // Any fresh server snapshot supersedes an older local error note.
      localNote = "";
    }

    const previousEventKey = lastEventKey;
    currentRoom = nextRoom;
    lastRoomId = nextId;
    lastRevision = nextRevision === null ? lastRevision : nextRevision;
    lastReply = reply;
    lastSignature = signature;
    model = nextModel;

    if (mustRebuild) {
      buildBoard(nextModel.rows, nextModel.cols);
      lastEventKey = "";
    }

    paint();
    const event = nextModel.event;
    const eventKey = `${event.seq}:${event.type}`;
    if (mustRebuild) {
      animateEntrance();
    } else if (eventKey !== previousEventKey) {
      if (event.type === "remove" || event.type === "auto_shuffle" || event.type === "win") {
        showPath(event.path);
        spawnGhosts(event.coordinates, event.symbol);
      }
      if (event.type === "shuffle" || event.type === "auto_shuffle") {
        animateChanged(previousGrid, nextModel.grid);
      }
    }
    lastEventKey = eventKey;

    ensureFocus();
    fitBoard();
    syncTicker();
  }

  // ------------------------------------------------------------------ teardown
  function destroy() {
    if (destroyed) return;
    destroyed = true;
    clearPending();
    if (ticker) {
      clearInterval(ticker);
      ticker = null;
    }
    if (pathTimer) {
      clearTimeout(pathTimer);
      pathTimer = 0;
    }
    if (resizeFrame && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(resizeFrame);
      resizeFrame = 0;
    }
    clearDealTimer();
    clearGhosts();
    if (resizeObserver) {
      try {
        resizeObserver.disconnect();
      } catch {
        /* no-op */
      }
    }
    window.removeEventListener("resize", scheduleFit);
    window.removeEventListener("orientationchange", scheduleFit);
    currentRoom = null;
    model = null;
    cards = [];
  }

  // ------------------------------------------------------------------- wiring
  board.addEventListener("keydown", handleBoardKey);

  let resizeObserver = null;
  if (typeof ResizeObserver === "function") {
    resizeObserver = new ResizeObserver(scheduleFit);
    resizeObserver.observe(stage);
    resizeObserver.observe(boardArea);
  }
  window.addEventListener("resize", scheduleFit);
  window.addEventListener("orientationchange", scheduleFit);

  // Initial paint.  A room may arrive with an empty placeholder view while the
  // first snapshot is still loading; normalizeView turns that into a safe board.
  update(room);
  scheduleFit();
  return { update, destroy };
}

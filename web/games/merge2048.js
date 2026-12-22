// 2048 board renderer. Rules live on the server: this module only draws the
// public projection and submits slide/undo requests through `api.move`.
import { el } from "../ui.js";

const SIZE = 4;
const DIRECTIONS = ["up", "left", "down", "right"];
const LABELS = { up: "向上", down: "向下", left: "向左", right: "向右" };
const ARROWS = { up: "↑", left: "←", down: "↓", right: "→" };
const SHORTCUTS = { up: "ArrowUp W", left: "ArrowLeft A", down: "ArrowDown S", right: "ArrowRight D" };
const KEY_DIRECTIONS = {
  ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
  w: "up", s: "down", a: "left", d: "right",
};
const SLIDE_MS = 135;
const SWIPE_MIN = 24;
const DEFAULT_TARGET = 2048;

const isInt = (value) => typeof value === "number" && Number.isInteger(value);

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

function cloneBoard(board) {
  return board.map(row => row.slice());
}

function normalizeBoard(value) {
  const board = emptyBoard();
  if (!Array.isArray(value)) return board;
  for (let row = 0; row < SIZE; row++) {
    const source = value[row];
    if (!Array.isArray(source)) continue;
    for (let col = 0; col < SIZE; col++) {
      const tile = source[col];
      if (isInt(tile) && tile > 0) board[row][col] = tile;
    }
  }
  return board;
}

function sameBoard(left, right) {
  for (let row = 0; row < SIZE; row++) {
    for (let col = 0; col < SIZE; col++) {
      if (left[row][col] !== right[row][col]) return false;
    }
  }
  return true;
}

function maxTileOf(board) {
  let max = 0;
  for (const row of board) for (const tile of row) if (tile > max) max = tile;
  return max;
}

function normalizeSpawn(spawn) {
  if (!spawn || typeof spawn !== "object") return null;
  const { row, col, value } = spawn;
  if (!isInt(row) || !isInt(col) || !isInt(value)) return null;
  if (row < 0 || row >= SIZE || col < 0 || col >= SIZE) return null;
  if (value !== 2 && value !== 4) return null;
  return { row, col, value };
}

function normalizeView(view) {
  const source = view && typeof view === "object" ? view : {};
  const board = normalizeBoard(source.board);
  const rawTarget = isInt(source.target) && source.target > 1 ? source.target : DEFAULT_TARGET;
  const declaredMax = isInt(source.max_tile) && source.max_tile > 0 ? source.max_tile : 0;
  const legal = Array.isArray(source.legal_actions)
    ? DIRECTIONS.filter(direction => source.legal_actions.includes(direction))
    : [];
  const lastMove = source.last_move && typeof source.last_move === "object" ? source.last_move : null;
  const score = isInt(source.score) && source.score > 0 ? source.score : 0;
  const best = isInt(source.best_score) && source.best_score > 0 ? source.best_score : 0;
  return {
    board,
    score,
    moves: isInt(source.moves) && source.moves > 0 ? source.moves : 0,
    target: rawTarget,
    maxTile: Math.max(declaredMax, maxTileOf(board)),
    best: Math.max(score, best),
    legal,
    undoAvailable: Boolean(source.undo_available),
    lastMove,
    status: typeof source.status === "string" && source.status ? source.status : "playing",
  };
}

// Rebuild the token movement of one slide so tile elements can FLIP-animate
// from their old cells to their new cells. The server board stays authoritative:
// this result is only used when it matches the incoming public board exactly.
function slideTokens(board, direction) {
  const result = emptyBoard();
  const tokens = [];
  const horizontal = direction === "left" || direction === "right";
  const ascending = direction === "left" || direction === "up";
  for (let line = 0; line < SIZE; line++) {
    const coords = [];
    for (let step = 0; step < SIZE; step++) {
      const index = ascending ? step : SIZE - 1 - step;
      coords.push(horizontal ? [line, index] : [index, line]);
    }
    const items = coords
      .map(([row, col]) => ({ row, col, value: board[row][col] }))
      .filter(item => item.value > 0);
    let write = 0;
    for (let index = 0; index < items.length; index++) {
      const item = items[index];
      const next = items[index + 1];
      const [row, col] = coords[write];
      write += 1;
      if (next && next.value === item.value) {
        const value = item.value * 2;
        tokens.push({ value, row, col, merged: true,
          sources: [[item.row, item.col], [next.row, next.col]] });
        result[row][col] = value;
        index += 1;
      } else {
        tokens.push({ value: item.value, row, col, merged: false,
          sources: [[item.row, item.col]] });
        result[row][col] = item.value;
      }
    }
  }
  return { board: result, tokens };
}

function statusLine(view, phase, room) {
  if (phase === "paused") return "对局已暂停，点「继续游戏」回来接着滑。";
  if (view.status === "won" || room?.outcome === "puzzle_win") return `合出了 ${view.target}，方阵达成目标！`;
  if (view.status === "lost" || room?.outcome === "puzzle_over") return "没有可移动的方向了，这局到这里。";
  if (view.status === "stopped" || room?.outcome === "stopped") return "这局已收起，想玩时再来一局。";
  if (phase !== "playing") return "这局已结束。";
  const last = view.lastMove;
  if (!last) return "滑动方阵，把相同数字合在一起。";
  if (last.action === "undo") return "已撤销上一步，棋盘和分数恢复原样。";
  const label = LABELS[last.direction];
  if (!label) return "滑动方阵，把相同数字合在一起。";
  const parts = [`${label}滑动`];
  if (isInt(last.gained) && last.gained > 0) parts.push(`合并 +${last.gained}`);
  const spawn = normalizeSpawn(last.spawned);
  if (spawn) parts.push(`新出现 ${spawn.value}`);
  return `${parts.join("，")}。`;
}

function bannerLine(view, phase, room) {
  if (phase === "paused") return "已暂停 · 点「继续游戏」回来";
  if (view.status === "won" || room?.outcome === "puzzle_win") return `达成 ${view.target} · 漂亮！`;
  if (view.status === "lost" || room?.outcome === "puzzle_over") return "方阵停住了，再来一局？";
  if (view.status === "stopped" || room?.outcome === "stopped") return "这局已收起";
  if (phase !== "playing") return "这局已结束";
  return "";
}

export function render(root, room, api) {
  let currentRoom = room;
  let phase = room?.phase || "playing";
  let view = normalizeView(room?.view);
  let destroyed = false;
  let pending = false;
  let animation = null;
  const timers = new Set();
  const listeners = [];

  function later(callback, delay) {
    const timer = setTimeout(() => {
      timers.delete(timer);
      if (!destroyed) callback();
    }, delay);
    timers.add(timer);
    return timer;
  }

  const stage = el("div", "merge-stage");
  const layout = el("div", "merge-layout");

  // ---- score board ---------------------------------------------------------
  const hud = el("div", "merge-hud");
  hud.setAttribute("aria-label", "方阵数据");
  function stat(className, label, key) {
    const box = el("div", `merge-stat ${className}`);
    box.append(el("span", "merge-stat-label", label));
    const value = el("strong", "merge-stat-value", "0");
    value.dataset.merge = key;
    box.append(value);
    return { box, value };
  }
  const scoreStat = stat("merge-stat-score", "分数", "score");
  const bestStat = stat("merge-stat-best", "最高", "best");
  const moveStat = stat("merge-stat-moves", "步数", "moves");
  const progress = el("div", "merge-progress");
  const progressHead = el("div", "merge-progress-head");
  const maxWrap = el("span", "merge-progress-item");
  maxWrap.append("最大块 ");
  const maxValue = el("strong", "", "0");
  maxValue.dataset.merge = "max-tile";
  maxWrap.append(maxValue);
  const goalWrap = el("span", "merge-progress-item");
  goalWrap.append("目标 ");
  const goalValue = el("strong", "", String(DEFAULT_TARGET));
  goalValue.dataset.merge = "target";
  goalWrap.append(goalValue);
  progressHead.append(maxWrap, goalWrap);
  const track = el("div", "merge-progress-track");
  track.setAttribute("role", "progressbar");
  track.setAttribute("aria-label", "2048 目标进度");
  track.setAttribute("aria-valuemin", "0");
  const fill = el("span", "merge-progress-fill");
  fill.setAttribute("aria-hidden", "true");
  track.append(fill);
  progress.append(progressHead, track);
  hud.append(scoreStat.box, bestStat.box, moveStat.box, progress);

  // ---- board ---------------------------------------------------------------
  const boardWrap = el("div", "merge-board-wrap");
  const board = el("div", "merge-board");
  board.setAttribute("role", "group");
  board.setAttribute("aria-label", "2048 方阵，使用方向键、WASD 或下方按钮滑动");
  const grid = el("div", "merge-grid");
  grid.setAttribute("aria-hidden", "true");
  for (let index = 0; index < SIZE * SIZE; index++) grid.append(el("div", "merge-cell"));
  const tileLayer = el("div", "merge-tiles");
  tileLayer.setAttribute("aria-hidden", "true");
  const summary = el("p", "merge-summary");
  const banner = el("p", "merge-banner");
  banner.hidden = true;
  board.append(grid, tileLayer);
  boardWrap.append(board, summary, banner);

  // ---- controls ------------------------------------------------------------
  const controls = el("div", "merge-controls");
  const dpad = el("div", "merge-dpad");
  dpad.setAttribute("role", "group");
  dpad.setAttribute("aria-label", "滑动方向");
  const dpadMark = el("span", "merge-dpad-mark", "⊞");
  dpadMark.setAttribute("aria-hidden", "true");
  const dirButtons = {};
  for (const direction of DIRECTIONS) {
    const button = el("button", `merge-dir merge-dir-${direction}`);
    button.type = "button";
    button.dataset.direction = direction;
    button.setAttribute("aria-label", `${LABELS[direction]}滑动`);
    button.setAttribute("aria-keyshortcuts", SHORTCUTS[direction]);
    const icon = el("span", "merge-dir-icon", ARROWS[direction]);
    icon.setAttribute("aria-hidden", "true");
    button.append(icon);
    button.addEventListener("click", () => submit(direction));
    dirButtons[direction] = button;
  }
  dpad.append(dirButtons.up, dirButtons.left, dpadMark, dirButtons.right, dirButtons.down);

  const side = el("div", "merge-side");
  const undoButton = el("button", "merge-undo");
  undoButton.type = "button";
  undoButton.dataset.action = "undo";
  undoButton.setAttribute("aria-label", "撤销上一步");
  undoButton.setAttribute("aria-keyshortcuts", "U");
  const undoIcon = el("span", "merge-undo-icon", "↶");
  undoIcon.setAttribute("aria-hidden", "true");
  undoButton.append(undoIcon, el("span", "merge-undo-text", "撤销"));
  undoButton.addEventListener("click", () => submit("undo"));
  const status = el("p", "merge-status");
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  const keysTip = el("p", "merge-keys", "方向键 / WASD 也可滑动");
  keysTip.setAttribute("aria-hidden", "true");
  side.append(undoButton, status, keysTip);
  controls.append(dpad, side);

  layout.append(hud, boardWrap, controls);
  stage.append(layout);
  root.append(stage);

  // ---- tile layer ----------------------------------------------------------
  let tiles = new Map();
  let nextTileId = 0;
  let displayedBoard = emptyBoard();

  function position(node, row, col) {
    node.style.gridRow = String(row + 1);
    node.style.gridColumn = String(col + 1);
  }

  function createTile(value, row, col, extra = "") {
    const node = el("div", `merge-tile${extra ? ` ${extra}` : ""}`);
    node.dataset.value = String(value);
    node.dataset.digits = String(String(value).length);
    node.setAttribute("aria-hidden", "true");
    node.textContent = String(value);
    position(node, row, col);
    const tile = { id: ++nextTileId, el: node, value, row, col };
    tileLayer.append(node);
    return tile;
  }

  function clearTiles() {
    tileLayer.replaceChildren();
    tiles = new Map();
  }

  function renderInstant(boardState) {
    clearTiles();
    for (let row = 0; row < SIZE; row++) {
      for (let col = 0; col < SIZE; col++) {
        const value = boardState[row][col];
        if (value > 0) {
          const tile = createTile(value, row, col);
          tiles.set(tile.id, tile);
        }
      }
    }
    displayedBoard = cloneBoard(boardState);
  }

  function finishAnimation() {
    if (!animation) return;
    clearTimeout(animation.timer);
    timers.delete(animation.timer);
    animation = null;
    renderInstant(displayedBoard);
  }

  function startAnimation(nextBoard, lastMove) {
    const direction = lastMove?.direction;
    if (!LABELS[direction]) return false;
    const { tokens, board: mergedBoard } = slideTokens(displayedBoard, direction);
    const spawn = normalizeSpawn(lastMove?.spawned);
    const expected = cloneBoard(mergedBoard);
    if (spawn) expected[spawn.row][spawn.col] = spawn.value;
    if (!sameBoard(expected, nextBoard)) return false;

    const byCoord = new Map();
    for (const tile of tiles.values()) byCoord.set(`${tile.row},${tile.col}`, tile);
    if (byCoord.size !== tiles.size) return false;
    const used = new Set();
    for (const token of tokens) {
      for (const [row, col] of token.sources) {
        const key = `${row},${col}`;
        if (!byCoord.has(key) || used.has(key)) return false;
        used.add(key);
      }
    }
    if (used.size !== byCoord.size) return false;

    const oldRects = new Map();
    for (const tile of tiles.values()) oldRects.set(tile, tile.el.getBoundingClientRect());
    const moving = [];
    const mergedJobs = [];
    for (const token of tokens) {
      if (token.merged) {
        mergedJobs.push({ value: token.value, row: token.row, col: token.col,
          sources: token.sources.map(([row, col]) => byCoord.get(`${row},${col}`)) });
      }
      for (const [row, col] of token.sources) {
        const tile = byCoord.get(`${row},${col}`);
        const moved = row !== token.row || col !== token.col;
        tile.row = token.row;
        tile.col = token.col;
        position(tile.el, token.row, token.col);
        if (token.merged) tile.el.classList.add("is-merge-source");
        if (moved) {
          tile.el.classList.add("is-moving");
          moving.push({ tile, old: oldRects.get(tile) });
        }
      }
    }
    // FLIP: place moving tiles at their old visual position, force a layout,
    // then release them so the CSS transition slides them to the new cell.
    let moved = false;
    for (const { tile, old } of moving) {
      const rect = tile.el.getBoundingClientRect();
      const dx = old.left - rect.left;
      const dy = old.top - rect.top;
      if (Math.abs(dx) > 0.5 || Math.abs(dy) > 0.5) {
        tile.el.style.transition = "none";
        tile.el.style.transform = `translate(${dx}px, ${dy}px)`;
        moved = true;
      }
    }
    if (moved) {
      void tileLayer.offsetWidth;
      for (const { tile } of moving) {
        if (tile.el.style.transform) {
          tile.el.style.transition = "";
          tile.el.style.transform = "";
        }
      }
    }

    displayedBoard = cloneBoard(nextBoard);
    const timer = setTimeout(() => {
      timers.delete(timer);
      if (destroyed) {
        animation = null;
        return;
      }
      try {
        for (const job of mergedJobs) {
          for (const tile of job.sources) {
            if (!tile) continue;
            tile.el.remove();
            tiles.delete(tile.id);
          }
          const mergedTile = createTile(job.value, job.row, job.col, "is-merged");
          tiles.set(mergedTile.id, mergedTile);
        }
        if (spawn) {
          const spawnedTile = createTile(spawn.value, spawn.row, spawn.col, "is-spawned");
          tiles.set(spawnedTile.id, spawnedTile);
        }
        for (const tile of tiles.values()) tile.el.classList.remove("is-moving", "is-merge-source");
        animation = null;
      } catch {
        animation = null;
        renderInstant(nextBoard);
      }
    }, SLIDE_MS);
    timers.add(timer);
    animation = { timer };
    return true;
  }

  // ---- updates -------------------------------------------------------------
  function setText(node, text) {
    const value = String(text);
    if (node.textContent !== value) node.textContent = value;
  }

  function bump(node) {
    if (prefersReducedMotion()) return;
    node.classList.remove("is-bumped");
    void node.offsetWidth;
    node.classList.add("is-bumped");
    later(() => node.classList.remove("is-bumped"), 320);
  }

  function setButtonDisabled(button, disabled) {
    button.dataset.gameDisabled = String(disabled);
    button.disabled = disabled;
  }

  function describeBoard(boardState) {
    return `方阵：${boardState.map((row, index) =>
      `第 ${index + 1} 行 ${row.map(value => value || "空").join("、")}`).join("；")}。`;
  }

  function update(nextRoom) {
    if (destroyed) return;
    const previousScore = view.score;
    const previousBest = view.best;
    finishAnimation();
    currentRoom = nextRoom;
    phase = nextRoom?.phase || "playing";
    view = normalizeView(nextRoom?.view);
    const nextBoard = view.board;
    const lastMove = view.lastMove;
    const boardChanged = !sameBoard(displayedBoard, nextBoard);
    if (boardChanged) {
      const normalMove = Boolean(lastMove && lastMove.action !== "undo" && LABELS[lastMove.direction]);
      let animated = false;
      if (normalMove && !prefersReducedMotion()) {
        try {
          animated = startAnimation(nextBoard, lastMove);
        } catch {
          animated = false;
        }
      }
      if (!animated) renderInstant(nextBoard);
    } else if (!tiles.size && nextBoard.some(row => row.some(Boolean))) {
      renderInstant(nextBoard);
    }

    setText(scoreStat.value, view.score);
    setText(bestStat.value, view.best);
    setText(moveStat.value, view.moves);
    setText(maxValue, view.maxTile);
    setText(goalValue, view.target);
    if (view.score > previousScore) bump(scoreStat.value);
    if (view.best > previousBest) bump(bestStat.value);

    const steps = Math.max(1, Math.log2(Math.max(2, view.target)));
    const reached = view.maxTile >= view.target
      ? steps
      : Math.log2(Math.max(1, view.maxTile));
    const percent = view.maxTile >= view.target
      ? 100
      : Math.max(4, Math.min(100, Math.round((Math.max(0, reached) / steps) * 100)));
    fill.style.width = `${percent}%`;
    progress.dataset.complete = String(view.maxTile >= view.target);
    track.setAttribute("aria-valuemax", String(view.target));
    track.setAttribute("aria-valuenow", String(Math.min(view.maxTile, view.target)));
    track.setAttribute("aria-valuetext", `最大块 ${view.maxTile}，目标 ${view.target}`);

    const playing = phase === "playing" && view.status === "playing";
    for (const direction of DIRECTIONS) {
      setButtonDisabled(dirButtons[direction], !(playing && view.legal.includes(direction)));
    }
    setButtonDisabled(undoButton, !(playing && view.undoAvailable));
    layout.dataset.phase = phase;
    layout.dataset.status = view.status;
    board.dataset.playing = String(playing);

    const bannerText = bannerLine(view, phase, currentRoom);
    banner.hidden = !bannerText;
    if (bannerText) setText(banner, bannerText);
    setText(status, statusLine(view, phase, currentRoom));
    setText(summary, describeBoard(nextBoard));
  }

  // ---- submissions ---------------------------------------------------------
  function canPlay() {
    return phase === "playing" && view.status === "playing";
  }

  function submit(action) {
    if (destroyed || pending) return false;
    let button;
    let value;
    if (action === "undo") {
      if (!canPlay() || !view.undoAvailable) return false;
      button = undoButton;
      value = { action: "undo" };
    } else {
      if (!LABELS[action] || !canPlay() || !view.legal.includes(action)) return false;
      button = dirButtons[action];
      value = { direction: action };
    }
    if (!button || button.disabled || button.dataset.gameDisabled === "true") return false;
    pending = true;
    let result;
    try {
      result = api.move(value);
    } catch {
      pending = false;
      return false;
    }
    Promise.resolve(result).catch(() => {}).finally(() => {
      pending = false;
    });
    return true;
  }

  // ---- keyboard ------------------------------------------------------------
  function onKeydown(event) {
    if (destroyed || event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
    const target = event.target;
    if (target && typeof target.closest === "function"
        && target.closest("input, textarea, select, [contenteditable='true'], [contenteditable=''], dialog, #chat-pane")) return;
    if (typeof document.querySelector === "function" && document.querySelector("dialog[open]")) return;
    if (!root.isConnected) return;
    if (typeof root.getClientRects === "function" && root.getClientRects().length === 0) return;
    const raw = typeof event.key === "string" ? event.key : "";
    const key = raw.length === 1 ? raw.toLowerCase() : raw;
    if (event.repeat) return;
    if (key === "u") {
      if (submit("undo")) event.preventDefault();
      return;
    }
    const direction = KEY_DIRECTIONS[key];
    if (!direction) return;
    if (submit(direction)) event.preventDefault();
  }

  // ---- swipe ---------------------------------------------------------------
  let swipe = null;
  function beginSwipe(clientX, clientY, id) {
    if (destroyed || pending || !canPlay()) {
      swipe = null;
      return;
    }
    swipe = { x: clientX, y: clientY, id };
  }
  function endSwipe(clientX, clientY, id) {
    if (!swipe) return;
    if (id !== undefined && swipe.id !== undefined && id !== swipe.id) return;
    const start = swipe;
    swipe = null;
    const dx = clientX - start.x;
    const dy = clientY - start.y;
    if (Math.max(Math.abs(dx), Math.abs(dy)) < SWIPE_MIN) return;
    const direction = Math.abs(dx) >= Math.abs(dy) ? (dx > 0 ? "right" : "left") : (dy > 0 ? "down" : "up");
    submit(direction);
  }
  function onPointerDown(event) {
    if (event.pointerType === "mouse" && event.button !== 0) return;
    if (event.isPrimary === false) return;
    beginSwipe(event.clientX, event.clientY, event.pointerId);
    if (swipe && typeof boardWrap.setPointerCapture === "function") {
      try {
        boardWrap.setPointerCapture(event.pointerId);
      } catch {
        // Synthetic pointers and older engines have no active pointer to capture.
      }
    }
  }
  function onPointerUp(event) {
    endSwipe(event.clientX, event.clientY, event.pointerId);
  }
  function onPointerCancel() {
    swipe = null;
  }
  let touchStart = null;
  function onTouchStart(event) {
    const touch = event.touches && event.touches.length === 1 ? event.touches[0] : null;
    if (!touch || destroyed || pending || !canPlay()) {
      touchStart = null;
      return;
    }
    touchStart = { x: touch.clientX, y: touch.clientY };
  }
  function onTouchEnd(event) {
    if (!touchStart) return;
    const touch = event.changedTouches && event.changedTouches[0];
    const start = touchStart;
    touchStart = null;
    if (!touch) return;
    const dx = touch.clientX - start.x;
    const dy = touch.clientY - start.y;
    if (Math.max(Math.abs(dx), Math.abs(dy)) < SWIPE_MIN) return;
    submit(Math.abs(dx) >= Math.abs(dy) ? (dx > 0 ? "right" : "left") : (dy > 0 ? "down" : "up"));
  }
  function onTouchCancel() {
    touchStart = null;
  }

  function listen(target, type, handler) {
    target.addEventListener(type, handler);
    listeners.push([target, type, handler]);
  }
  listen(document, "keydown", onKeydown);
  if (typeof globalThis.PointerEvent === "function") {
    listen(boardWrap, "pointerdown", onPointerDown);
    listen(boardWrap, "pointerup", onPointerUp);
    listen(boardWrap, "pointercancel", onPointerCancel);
  } else {
    listen(boardWrap, "touchstart", onTouchStart);
    listen(boardWrap, "touchend", onTouchEnd);
    listen(boardWrap, "touchcancel", onTouchCancel);
  }

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    for (const timer of timers) clearTimeout(timer);
    timers.clear();
    animation = null;
    for (const [target, type, handler] of listeners) target.removeEventListener(type, handler);
    listeners.length = 0;
    tiles.clear();
  }

  update(room);
  return { update, destroy };
}

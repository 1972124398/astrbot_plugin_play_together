// 推箱子 (Sokoban) renderer. Rules live entirely on the server: this module
// only draws the public projection and submits moves through `api.move`.
//
// Inputs accepted by the server (all whitelisted): plain directions and their
// WASD / arrow aliases, {"direction": "up"} and {"action": "undo" | "reset" |
// "next"}.  No external image, font or CDN is used: the gardener, crates,
// mossy walls and flower targets are pure CSS plus one inline SVG.
import { el } from "../ui.js";

const DIRECTIONS = ["up", "left", "down", "right"];
const LABELS = { up: "上", left: "左", down: "下", right: "右" };
const ARROWS = { up: "↑", left: "←", down: "↓", right: "→" };
const SHORTCUTS = { up: "ArrowUp W", left: "ArrowLeft A", down: "ArrowDown S", right: "ArrowRight D" };
const KEY_DIRECTIONS = {
  ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right",
  w: "up", a: "left", s: "down", d: "right",
};
const SWIPE_MIN = 20;
const BUMP_MS = 240;
const CELEBRATE_MS = 950;
const FALLBACK_ROWS = 7;
const FALLBACK_COLS = 7;

const isInt = (value) => typeof value === "number" && Number.isInteger(value);

function prefersReducedMotion() {
  try {
    return typeof globalThis.matchMedia === "function"
      && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

function coord(value, rows, cols) {
  if (!Array.isArray(value) || value.length !== 2) return null;
  const [r, c] = value;
  if (!isInt(r) || !isInt(c) || r < 0 || c < 0 || r >= rows || c >= cols) return null;
  return [r, c];
}

function cellKey(r, c) {
  return `${r},${c}`;
}

function shortLevelName(name) {
  const text = typeof name === "string" ? name.trim() : "";
  if (!text) return "";
  const parts = text.split(" · ");
  return parts.length > 1 ? parts.slice(1).join(" · ") : text;
}

// Defensive normaliser: the server projection is authoritative, but polling and
// old snapshots can briefly omit fields, so everything gets a sane default.
function normalizeView(raw) {
  const source = raw && typeof raw === "object" ? raw : {};
  const rows = isInt(source.rows) && source.rows >= 2 && source.rows <= 14 ? source.rows : FALLBACK_ROWS;
  const cols = isInt(source.cols) && source.cols >= 2 && source.cols <= 14 ? source.cols : FALLBACK_COLS;
  const totalLevels = isInt(source.total_levels) && source.total_levels > 0 ? source.total_levels : 7;
  const level = isInt(source.level) && source.level >= 1 ? Math.min(source.level, totalLevels) : 1;
  const walls = new Set();
  if (Array.isArray(source.walls)) {
    for (const item of source.walls) {
      const point = coord(item, rows, cols);
      if (point) walls.add(cellKey(point[0], point[1]));
    }
  }
  const targets = new Set();
  if (Array.isArray(source.targets)) {
    for (const item of source.targets) {
      const point = coord(item, rows, cols);
      if (point) targets.add(cellKey(point[0], point[1]));
    }
  }
  const floor = new Set();
  if (Array.isArray(source.floor)) {
    for (const item of source.floor) {
      const point = coord(item, rows, cols);
      if (point && !walls.has(cellKey(point[0], point[1]))) floor.add(cellKey(point[0], point[1]));
    }
  }
  if (!floor.size) {
    for (let r = 0; r < rows; r++) {
      for (let c = 0; c < cols; c++) {
        if (!walls.has(cellKey(r, c))) floor.add(cellKey(r, c));
      }
    }
  }
  const boxes = [];
  if (Array.isArray(source.boxes)) {
    for (const item of source.boxes) {
      const point = coord(item, rows, cols);
      if (point) boxes.push(point);
    }
  }
  boxes.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const player = coord(source.player, rows, cols) || [0, 0];
  const goalCount = targets.size;
  const boxesOnGoal = boxes.reduce((count, [r, c]) => count + (targets.has(cellKey(r, c)) ? 1 : 0), 0);
  const status = ["playing", "level_complete", "won", "stopped"].includes(source.status)
    ? source.status : "playing";
  const hint = source.hint && typeof source.hint === "object"
    && DIRECTIONS.includes(source.hint.direction)
    ? { direction: source.hint.direction, kind: source.hint.kind === "push" ? "push" : "move" }
    : null;
  const rawEvent = source.last_move && typeof source.last_move === "object" ? source.last_move : null;
  const lastMove = rawEvent ? {
    seq: isInt(rawEvent.seq) ? rawEvent.seq : 0,
    type: typeof rawEvent.type === "string" ? rawEvent.type : "",
    direction: DIRECTIONS.includes(rawEvent.direction) ? rawEvent.direction : "",
    pushed: rawEvent.pushed === true,
    reason: rawEvent.reason === "box" ? "box" : rawEvent.reason === "wall" ? "wall" : "",
    from: coord(rawEvent.from, rows, cols),
    to: coord(rawEvent.to, rows, cols),
    level: isInt(rawEvent.level) ? rawEvent.level : 0,
  } : null;
  return {
    rows,
    cols,
    level,
    totalLevels,
    levelName: typeof source.level_name === "string" ? source.level_name : "",
    walls,
    floor,
    targets,
    boxes,
    player,
    moves: isInt(source.moves) && source.moves >= 0 ? source.moves : 0,
    pushes: isInt(source.pushes) && source.pushes >= 0 ? source.pushes : 0,
    totalMoves: isInt(source.total_moves) && source.total_moves >= 0 ? source.total_moves : 0,
    totalPushes: isInt(source.total_pushes) && source.total_pushes >= 0 ? source.total_pushes : 0,
    undoAvailable: source.undo_available === true,
    levelComplete: source.level_complete === true || (goalCount > 0 && boxesOnGoal >= goalCount),
    status,
    goalCount,
    boxesOnGoal,
    levelsCleared: isInt(source.levels_cleared) && source.levels_cleared >= 0 ? source.levels_cleared : 0,
    hint,
    lastMove,
    wallSignature: [...walls].sort().join(";"),
    targetSignature: [...targets].sort().join(";"),
    floorSignature: [...floor].sort().join(";"),
  };
}

const PLAYER_SVG = [
  '<svg class="soko-player-svg" viewBox="0 0 64 64" aria-hidden="true" focusable="false">',
  '<ellipse cx="32" cy="59" rx="16" ry="4.2" fill="#263229" opacity=".2"/>',
  '<path d="M22 35c-3 2-6 6-7 11l7 2 4-10z" fill="#3f6b52"/>',
  '<path d="M42 35c3 2 6 6 7 11l-7 2-4-10z" fill="#3f6b52"/>',
  '<circle cx="14.4" cy="48.4" r="3.3" fill="#f0c39b"/>',
  '<circle cx="49.6" cy="48.4" r="3.3" fill="#f0c39b"/>',
  '<rect x="22" y="32" width="20" height="23" rx="7.5" fill="#3d6b52"/>',
  '<path d="M25 35h14l-1 16h-12z" fill="#f0e1b9"/>',
  '<path d="M27 36v5m10-5v5" stroke="#b58a52" stroke-width="1.6" stroke-linecap="round"/>',
  '<rect x="24.5" y="44" width="15" height="6.5" rx="2.2" fill="#d9b26a" opacity=".85"/>',
  '<circle cx="32" cy="23.5" r="10.3" fill="#f4cba4"/>',
  '<circle cx="24.2" cy="26" r="1.7" fill="#e8a07c" opacity=".55"/>',
  '<circle cx="39.8" cy="26" r="1.7" fill="#e8a07c" opacity=".55"/>',
  '<circle cx="28" cy="24" r="1.35" fill="#2e2a20"/>',
  '<circle cx="36" cy="24" r="1.35" fill="#2e2a20"/>',
  '<path d="M29.4 28.2c1.6 1.5 3.6 1.5 5.2 0" fill="none" stroke="#9a5d42" stroke-width="1.4" stroke-linecap="round"/>',
  '<ellipse cx="32" cy="17.1" rx="16.2" ry="4.5" fill="#d9b36a"/>',
  '<path d="M23.2 16.4c0-5.2 3.6-8.6 8.8-8.6s8.8 3.4 8.8 8.6c-2.7 1.8-5.7 2.5-8.8 2.5s-6.1-.7-8.8-2.5z" fill="#edcf8c"/>',
  '<path d="M23.8 14.7c5.6 1.6 10.9 1.6 16.4 0l.4 2.3c-5.7 1.7-11.5 1.7-17.2 0z" fill="#a86b41"/>',
  '<path d="M40.6 9.8c2.8-2.4 5.5-2.6 7.2-1.1-1.1 2.9-3.4 4.5-6.9 4.5z" fill="#79a66d"/>',
  '</svg>',
].join("");

export function render(root, room, api) {
  let currentRoom = room;
  let phase = typeof room?.phase === "string" ? room.phase : "playing";
  let outcome = typeof room?.outcome === "string" ? room.outcome : "";
  let view = normalizeView(room?.view);
  let destroyed = false;
  let pending = false;
  let initialized = false;
  let lastSeq = view.lastMove?.seq ?? 0;
  let swipe = null;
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

  // ---- static skeleton -----------------------------------------------------
  const stage = el("div", "soko-stage");
  const layout = el("div", "soko-layout");

  const hud = el("header", "soko-hud");
  hud.setAttribute("aria-label", "推箱子进度");
  const levelBlock = el("div", "soko-level");
  const levelIndex = el("span", "soko-level-index", "第 1 / 7 关");
  const levelNameRow = el("div", "soko-level-row");
  const levelName = el("span", "soko-level-name", "仓库");
  const pips = el("span", "soko-pips");
  pips.setAttribute("aria-hidden", "true");
  levelNameRow.append(levelName, pips);
  const keysTip = el("span", "soko-keys", "方向键 · WASD · 滑动 / 按钮都能移动");
  keysTip.setAttribute("aria-hidden", "true");
  levelBlock.append(levelIndex, levelNameRow, keysTip);

  const stats = el("div", "soko-stats");
  stats.setAttribute("aria-label", "本关数据");
  function stat(className, label, key, suffix = "") {
    const box = el("div", `soko-stat ${className}`);
    box.append(el("span", "soko-stat-label", label));
    const line = el("div", "soko-stat-line");
    const value = el("strong", "soko-stat-value", "0");
    value.dataset.soko = key;
    line.append(value);
    let tail = null;
    if (suffix) {
      tail = el("span", "soko-stat-tail", suffix);
      tail.dataset.soko = `${key}-tail`;
      line.append(tail);
    }
    box.append(line);
    return { box, value, tail };
  }
  const goalStat = stat("soko-stat-goal", "木箱就位", "on-goal", "/1");
  const moveStat = stat("soko-stat-moves", "步数", "moves");
  const pushStat = stat("soko-stat-pushes", "推箱", "pushes");
  stats.append(goalStat.box, moveStat.box, pushStat.box);
  hud.append(levelBlock, stats);

  // ---- board ---------------------------------------------------------------
  const boardWrap = el("div", "soko-board-wrap");
  const frame = el("div", "soko-frame");
  const board = el("div", "soko-board");
  board.setAttribute("role", "group");
  board.setAttribute("aria-label", "推箱子棋盘");
  const cellsLayer = el("div", "soko-cells");
  cellsLayer.setAttribute("aria-hidden", "true");
  const piecesLayer = el("div", "soko-pieces");
  piecesLayer.setAttribute("aria-hidden", "true");
  board.append(cellsLayer, piecesLayer);
  frame.append(board);
  boardWrap.append(frame);

  // ---- controls ------------------------------------------------------------
  const controls = el("div", "soko-controls");
  const dpad = el("div", "soko-dpad");
  dpad.setAttribute("role", "group");
  dpad.setAttribute("aria-label", "移动方向");
  const dpadCore = el("span", "soko-dpad-core", "▣");
  dpadCore.setAttribute("aria-hidden", "true");
  const dirButtons = {};
  for (const direction of DIRECTIONS) {
    const button = el("button", `soko-dir soko-dir-${direction}`);
    button.type = "button";
    button.dataset.direction = direction;
    button.setAttribute("aria-label", `向${LABELS[direction]}移动`);
    button.setAttribute("aria-keyshortcuts", SHORTCUTS[direction]);
    button.title = `向${LABELS[direction]}移动（${SHORTCUTS[direction].replace(/ (.)$/, " / $1")}）`;
    const icon = el("span", "soko-dir-icon", ARROWS[direction]);
    icon.setAttribute("aria-hidden", "true");
    button.append(icon);
    button.addEventListener("click", () => submit(direction));
    dirButtons[direction] = button;
  }
  dpad.append(dirButtons.up, dirButtons.left, dpadCore, dirButtons.right, dirButtons.down);

  const side = el("div", "soko-side");
  const status = el("p", "soko-status");
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  status.setAttribute("aria-atomic", "true");
  const actions = el("div", "soko-actions");

  const undoButton = el("button", "soko-action soko-action-undo");
  undoButton.type = "button";
  undoButton.dataset.action = "undo";
  undoButton.setAttribute("aria-label", "撤销上一步");
  undoButton.setAttribute("aria-keyshortcuts", "U");
  const undoIcon = el("span", "soko-action-icon", "↶");
  undoIcon.setAttribute("aria-hidden", "true");
  undoButton.append(undoIcon, el("span", "soko-action-text", "撤销"));
  undoButton.addEventListener("click", () => submit("undo"));

  const resetButton = el("button", "soko-action soko-action-reset");
  resetButton.type = "button";
  resetButton.dataset.action = "reset";
  resetButton.setAttribute("aria-label", "重置本关");
  const resetIcon = el("span", "soko-action-icon", "⟲");
  resetIcon.setAttribute("aria-hidden", "true");
  resetButton.append(resetIcon, el("span", "soko-action-text", "重置"));
  resetButton.addEventListener("click", () => submit("reset"));

  const nextButton = el("button", "soko-action soko-action-next");
  nextButton.type = "button";
  nextButton.dataset.action = "next";
  nextButton.setAttribute("aria-label", "进入下一关");
  nextButton.hidden = true;
  const nextIcon = el("span", "soko-action-icon", "→");
  nextIcon.setAttribute("aria-hidden", "true");
  nextButton.append(el("span", "soko-action-text", "下一关"), nextIcon);
  nextButton.addEventListener("click", () => submit("next"));

  actions.append(undoButton, resetButton, nextButton);
  side.append(status, actions);
  controls.append(dpad, side);

  layout.append(hud, boardWrap, controls);
  stage.append(layout);
  root.append(stage);

  // ---- cells / pieces -------------------------------------------------------
  let cellNodes = new Map();
  let boardShape = "";
  let boxNodes = [];
  let playerNode = null;
  let bumpDirection = "";

  function cellClassFor(r, c) {
    const key = cellKey(r, c);
    if (view.walls.has(key)) return "soko-cell is-wall";
    let name = "soko-cell is-floor";
    if ((r + c) % 2 === 1) name += " is-alt";
    if (view.targets.has(key)) name += " is-target";
    return name;
  }

  function buildCells() {
    cellsLayer.replaceChildren();
    cellNodes = new Map();
    board.style.setProperty("--soko-cols", String(view.cols));
    board.style.setProperty("--soko-rows", String(view.rows));
    board.style.setProperty("--soko-ratio", String(view.cols / view.rows));
    frame.style.setProperty("--soko-ratio", String(view.cols / view.rows));
    cellsLayer.style.setProperty("--soko-cols", String(view.cols));
    cellsLayer.style.setProperty("--soko-rows", String(view.rows));
    cellsLayer.style.gridTemplateColumns = `repeat(${view.cols}, minmax(0, 1fr))`;
    cellsLayer.style.gridTemplateRows = `repeat(${view.rows}, minmax(0, 1fr))`;
    for (let r = 0; r < view.rows; r++) {
      for (let c = 0; c < view.cols; c++) {
        const cell = el("div", cellClassFor(r, c));
        cell.style.gridRow = String(r + 1);
        cell.style.gridColumn = String(c + 1);
        cell.dataset.row = String(r);
        cell.dataset.col = String(c);
        cellsLayer.append(cell);
        cellNodes.set(cellKey(r, c), cell);
      }
    }
    boardShape = `${view.rows}x${view.cols}`;
  }

  function refreshCellClasses() {
    for (const [key, node] of cellNodes) {
      const [r, c] = key.split(",").map(Number);
      const next = cellClassFor(r, c);
      if (node.className !== next) node.className = next;
    }
  }

  function placePiece(node, r, c) {
    node.style.setProperty("--r", String(r));
    node.style.setProperty("--c", String(c));
    node.dataset.row = String(r);
    node.dataset.col = String(c);
  }

  function styleBox(node, r, c) {
    const onGoal = view.targets.has(cellKey(r, c));
    node.classList.toggle("is-on-goal", onGoal);
    placePiece(node, r, c);
  }

  function createBoxNode(r, c) {
    const node = el("div", "soko-box");
    node.setAttribute("aria-hidden", "true");
    const art = el("div", "soko-box-art");
    const slats = el("span", "soko-box-slats");
    slats.setAttribute("aria-hidden", "true");
    const brace = el("span", "soko-box-brace");
    brace.setAttribute("aria-hidden", "true");
    const star = el("span", "soko-box-star");
    star.setAttribute("aria-hidden", "true");
    art.append(slats, brace, star);
    node.append(art);
    styleBox(node, r, c);
    return node;
  }

  function createPlayerNode(r, c) {
    const node = el("div", "soko-player");
    node.setAttribute("aria-hidden", "true");
    const holder = el("div", "soko-player-art");
    // Static, local inline SVG only; there is no external resource.
    holder.innerHTML = PLAYER_SVG;
    node.append(holder);
    placePiece(node, r, c);
    return node;
  }

  function rebuildPieces() {
    piecesLayer.replaceChildren();
    boxNodes = [];
    for (const [r, c] of view.boxes) {
      const node = createBoxNode(r, c);
      boxNodes.push({ node, r, c });
      piecesLayer.append(node);
    }
    playerNode = createPlayerNode(view.player[0], view.player[1]);
    piecesLayer.append(playerNode);
    bumpDirection = "";
    board.classList.remove("is-bumped");
  }

  // Animate one authoritative transition by updating the stable piece nodes in
  // place: CSS transitions slide them to their new cells.  If the difference is
  // not a plain single-step change (reset, next level, undo, reload), rebuild
  // instantly instead of guessing.
  function syncPieces(animate) {
    if (!animate || boardShape !== `${view.rows}x${view.cols}` || boxNodes.length !== view.boxes.length) {
      rebuildPieces();
      return;
    }
    const previous = new Map();
    for (const entry of boxNodes) previous.set(cellKey(entry.r, entry.c), entry);
    const used = new Set();
    const next = [];
    const missing = [];
    for (const [r, c] of view.boxes) {
      const key = cellKey(r, c);
      const existing = previous.get(key);
      if (existing && !used.has(existing)) {
        used.add(existing);
        existing.r = r;
        existing.c = c;
        styleBox(existing.node, r, c);
        next.push(existing);
      } else {
        missing.push([r, c]);
      }
    }
    const leftovers = boxNodes.filter(entry => !used.has(entry));
    if (missing.length === leftovers.length) {
      for (let i = 0; i < missing.length; i++) {
        const [r, c] = missing[i];
        const entry = leftovers[i];
        entry.r = r;
        entry.c = c;
        styleBox(entry.node, r, c);
        next.push(entry);
      }
    } else {
      rebuildPieces();
      return;
    }
    boxNodes = next;
    if (playerNode) placePiece(playerNode, view.player[0], view.player[1]);
    else rebuildPieces();
  }

  // ---- HUD / status / controls ----------------------------------------------
  function setText(node, text) {
    const value = String(text);
    if (node.textContent !== value) node.textContent = value;
  }

  function updateHud() {
    setText(levelIndex, `第 ${view.level} / ${view.totalLevels} 关`);
    const name = shortLevelName(view.levelName) || "小仓库";
    setText(levelName, name);
    setText(goalStat.value, String(view.boxesOnGoal));
    setText(goalStat.tail, `/${view.goalCount}`);
    setText(moveStat.value, String(view.moves));
    setText(pushStat.value, String(view.pushes));
    // Goal pips: one small blossom per crate, filled when that crate is home.
    const pipCount = Math.max(1, view.goalCount);
    if (pips.childElementCount !== pipCount) {
      pips.replaceChildren();
      for (let i = 0; i < pipCount; i++) pips.append(el("span", "soko-pip"));
    }
    Array.from(pips.children).forEach((pip, index) => {
      pip.classList.toggle("is-filled", index < view.boxesOnGoal);
    });
    pips.dataset.done = String(view.boxesOnGoal);
    board.setAttribute("aria-label",
      `推箱子棋盘：第 ${view.level} 关「${name}」，${view.rows} 行 ${view.cols} 列；`
      + `木箱 ${view.boxesOnGoal}/${view.goalCount} 只已在目标上。`
      + "用方向键、WASD、下方方向按钮或在棋盘上滑动来移动。");
    layout.dataset.level = String(view.level);
    layout.dataset.phase = phase;
    layout.dataset.status = view.status;
    layout.dataset.complete = String(view.levelComplete);
  }

  function canPlay() {
    return !destroyed && phase === "playing" && view.status === "playing";
  }

  function canUndo() {
    return canPlay() && view.undoAvailable;
  }

  function canReset() {
    return canPlay();
  }

  function canNext() {
    return phase === "playing" && view.status === "level_complete" && view.level < view.totalLevels;
  }

  function statusCopy() {
    if (phase === "paused") {
      return { tone: "paused", text: "已暂停 · 点「继续游戏」回来接着推。" };
    }
    if (view.status === "won" || outcome === "puzzle_win") {
      return {
        tone: "win",
        text: `七关全部通关！全程 ${view.totalMoves} 步、推箱 ${view.totalPushes} 次。`
          + "想再挑战可以点「再来一局」。",
      };
    }
    if (view.status === "stopped" || outcome === "stopped") {
      return { tone: "stopped", text: "这局已收起 · 想继续时点「再来一局」。" };
    }
    if (phase === "finished") return { tone: "stopped", text: "这局已结束。" };
    if (view.status === "level_complete") {
      return {
        tone: "complete",
        text: `第 ${view.level} 关完成！本关 ${view.moves} 步、推箱 ${view.pushes} 次；点「下一关」继续。`,
      };
    }
    if (view.hint && view.hint.direction) {
      const label = LABELS[view.hint.direction];
      return {
        tone: "hint",
        text: `提示：下一步向${label}走${view.hint.kind === "push" ? "，并推动木箱" : ""}（不会改动棋盘）。`,
      };
    }
    const event = view.lastMove;
    if (event) {
      if (event.type === "blocked") {
        return {
          tone: "blocked",
          text: event.reason === "box" ? "两只木箱叠在一起，推不动；换个方向试试。" : "前面被墙挡住了，换个方向试试。",
        };
      }
      if (event.type === "undo") return { tone: "info", text: "已撤销上一步，棋盘回到之前的位置。" };
      if (event.type === "reset") return { tone: "info", text: "已重置本关，木箱和步数回到开局。" };
      if (event.type === "push") {
        return {
          tone: "info",
          text: `向${LABELS[event.direction] || ""}推动了一只木箱`
            + (view.boxesOnGoal > 0 ? ` · 已就位 ${view.boxesOnGoal}/${view.goalCount}。` : "。"),
        };
      }
      if (event.type === "move") return { tone: "info", text: `向${LABELS[event.direction] || ""}走了一步。` };
    }
    return { tone: "info", text: "把木箱全部推到花纹上就过关。" };
  }

  function updateStatus() {
    const copy = statusCopy();
    setText(status, copy.text);
    if (status.dataset.tone !== copy.tone) status.dataset.tone = copy.tone;
  }

  function setButton(button, disabled) {
    const flag = String(Boolean(disabled));
    if (button.dataset.gameDisabled !== flag) button.dataset.gameDisabled = flag;
    const blocked = Boolean(disabled) || pending;
    if (button.disabled !== blocked) button.disabled = blocked;
  }

  function applyControls() {
    const playing = canPlay();
    for (const direction of DIRECTIONS) {
      const button = dirButtons[direction];
      setButton(button, !playing);
      const hinted = playing && Boolean(view.hint) && view.hint.direction === direction;
      button.classList.toggle("is-hinted", hinted);
      const label = hinted ? `向${LABELS[direction]}移动（提示方向）` : `向${LABELS[direction]}移动`;
      if (button.getAttribute("aria-label") !== label) button.setAttribute("aria-label", label);
    }
    setButton(undoButton, !canUndo());
    setButton(resetButton, !canReset());
    const showNext = view.status === "level_complete" && view.level < view.totalLevels;
    if (nextButton.hidden === showNext) nextButton.hidden = !showNext;
    setButton(nextButton, !(showNext && canNext()));
    layout.dataset.interactive = String(playing && !pending);
  }

  // ---- transitions / feedback ------------------------------------------------
  function triggerBump(direction) {
    if (!DIRECTIONS.includes(direction)) return;
    bumpDirection = direction;
    const vector = { up: [0, -16], left: [-16, 0], down: [0, 16], right: [16, 0] }[direction];
    board.style.setProperty("--soko-bump-x", `${vector[0]}%`);
    board.style.setProperty("--soko-bump-y", `${vector[1]}%`);
    board.classList.remove("is-bumped");
    void board.offsetWidth;
    board.classList.add("is-bumped");
    later(() => {
      if (!destroyed && bumpDirection === direction) board.classList.remove("is-bumped");
    }, BUMP_MS);
  }

  function celebrate() {
    layout.classList.remove("is-celebrating");
    void layout.offsetWidth;
    layout.classList.add("is-celebrating");
    later(() => {
      if (!destroyed) layout.classList.remove("is-celebrating");
    }, CELEBRATE_MS);
  }

  // ---- public update ---------------------------------------------------------
  function update(nextRoom) {
    if (destroyed) return;
    currentRoom = nextRoom;
    const nextPhase = typeof nextRoom?.phase === "string" ? nextRoom.phase : "playing";
    const nextOutcome = typeof nextRoom?.outcome === "string" ? nextRoom.outcome : "";
    const previous = view;
    const nextView = normalizeView(nextRoom?.view);
    const previousSeq = lastSeq;
    const event = nextView.lastMove;
    const freshEvent = initialized && event && event.seq !== previousSeq && event.seq > 0 ? event : null;
    const levelChanged = previous.level !== nextView.level
      || previous.wallSignature !== nextView.wallSignature
      || previous.targetSignature !== nextView.targetSignature
      || previous.floorSignature !== nextView.floorSignature;
    const shapeChanged = boardShape !== `${nextView.rows}x${nextView.cols}`;
    const boxesChanged = previous.boxes.length !== nextView.boxes.length
      || previous.boxes.some(([r, c], index) => r !== nextView.boxes[index][0] || c !== nextView.boxes[index][1]);
    const playerChanged = previous.player[0] !== nextView.player[0] || previous.player[1] !== nextView.player[1];
    const eventType = freshEvent?.type || "";
    const instant = levelChanged || shapeChanged
      || eventType === "reset" || eventType === "next" || eventType === "start";
    const animate = initialized && !instant && !prefersReducedMotion() && (boxesChanged || playerChanged);

    phase = nextPhase;
    outcome = nextOutcome;
    view = nextView;

    if (levelChanged || shapeChanged) {
      buildCells();
      rebuildPieces();
    } else {
      refreshCellClasses();
      syncPieces(animate);
    }
    lastSeq = event ? event.seq : previousSeq;

    updateHud();
    applyControls();
    updateStatus();

    if (freshEvent && !prefersReducedMotion()) {
      if (eventType === "blocked") triggerBump(freshEvent.direction);
      if (eventType === "level_clear" || eventType === "win") celebrate();
    }
    initialized = true;
  }

  // ---- submissions -----------------------------------------------------------
  function submit(action) {
    if (destroyed || pending) return false;
    let button;
    let value;
    if (action === "undo") {
      if (!canUndo()) return false;
      button = undoButton;
      value = { action: "undo" };
    } else if (action === "reset") {
      if (!canReset()) return false;
      button = resetButton;
      value = { action: "reset" };
    } else if (action === "next") {
      if (!canNext()) return false;
      button = nextButton;
      value = { action: "next" };
    } else if (DIRECTIONS.includes(action)) {
      if (!canPlay()) return false;
      button = dirButtons[action];
      value = { direction: action };
    } else {
      return false;
    }
    if (!button || button.hidden || button.disabled || button.dataset.gameDisabled === "true") return false;
    pending = true;
    applyControls();
    let result;
    try {
      result = api.move(value);
    } catch {
      pending = false;
      if (!destroyed) applyControls();
      return false;
    }
    Promise.resolve(result).catch(() => {}).finally(() => {
      pending = false;
      if (!destroyed) applyControls();
    });
    return true;
  }

  // ---- keyboard --------------------------------------------------------------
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

  // ---- swipe (PointerEvent, with touch fallback) -------------------------------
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
    submit(Math.abs(dx) >= Math.abs(dy) ? (dx > 0 ? "right" : "left") : (dy > 0 ? "down" : "up"));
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
    swipe = null;
    touchStart = null;
    for (const [target, type, handler] of listeners) target.removeEventListener(type, handler);
    listeners.length = 0;
    boxNodes = [];
    cellNodes.clear();
    playerNode = null;
    board.classList.remove("is-bumped");
    layout.classList.remove("is-celebrating");
  }

  update(room);
  return { update, destroy };
}

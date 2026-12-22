// Sudoku renderer — draws the explicit public view of SudokuGame and submits
// every rule change through `api.move`.  Hint / pause / resume / concede stay
// in the shared "更多" menu (this module never sends a hint action), and the
// shared "再来一局" control restarts a finished round.
//
// Move shapes sent (see sudoku.py):
//   {action:"set", row, col, value}   {action:"erase", row, col}
//   {action:"undo"}                   {action:"reset"}
//   {action:"level", value:"easy"|"classic"|"expert"}
//
// The board is mostly DOM-patched instead of rebuilt on every update so the
// focused cell (keyboard flow) survives normal moves; it is rebuilt only when
// the puzzle or its size changes.

const FALLBACK_DIFFICULTIES = [
  { id: "easy", name: "轻松", size: 4, boxRows: 2, boxCols: 2, clues: [11, 12] },
  { id: "classic", name: "经典", size: 6, boxRows: 2, boxCols: 3, clues: [16, 16] },
  { id: "expert", name: "挑战", size: 9, boxRows: 3, boxCols: 3, clues: [25, 25] },
];
const DIFFICULTY_IDS = FALLBACK_DIFFICULTIES.map(item => item.id);
const STATUSES = new Set(["ready", "playing", "finished", "stopped"]);

let renderCount = 0;

// ------------------------------------------------------------------ helpers

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function isInt(value) {
  return typeof value === "number" && Number.isFinite(value) && Number.isInteger(value);
}

function toInt(value, fallback = 0) {
  return isInt(value) ? value : fallback;
}

function clampInt(value, min, max, fallback = min) {
  const number = toInt(value, fallback);
  return Math.min(max, Math.max(min, number));
}

function formatTime(totalSeconds) {
  const value = Math.max(0, Math.floor(Number(totalSeconds) || 0));
  const hours = Math.floor(value / 3600);
  const minutes = Math.floor((value % 3600) / 60);
  const seconds = value % 60;
  const mm = String(minutes).padStart(2, "0");
  const ss = String(seconds).padStart(2, "0");
  return hours > 0 ? `${hours}:${mm}:${ss}` : `${mm}:${ss}`;
}

function svgIcon(name) {
  const shapes = {
    undo: ["M9 7 5 11l4 4", "M5 11h8a5 5 0 0 1 5 5v1"],
    erase: ["M9 6h10a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H9l-5-6z", "m11 9 5 6", "m16 9-5 6"],
    reset: ["M4.5 12a7.5 7.5 0 1 0 2.2-5.3", "M4.5 4.5V9H9"],
  };
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  for (const d of shapes[name] || []) {
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", d);
    svg.appendChild(path);
  }
  return svg;
}

function normalizeModel(view, roomRef) {
  const raw = view && typeof view === "object" ? view : {};
  const phase = typeof roomRef?.phase === "string" ? roomRef.phase : "playing";
  const roomOutcome = typeof roomRef?.outcome === "string" ? roomRef.outcome : "";
  const fallbackSpec = FALLBACK_DIFFICULTIES.find(item => item.id === raw.difficulty)
    || FALLBACK_DIFFICULTIES[1];
  const difficulty = fallbackSpec.id;
  const difficultyName = typeof raw.difficulty_name === "string" && raw.difficulty_name.trim()
    ? raw.difficulty_name
    : fallbackSpec.name;
  const size = clampInt(raw.size, 4, 9, fallbackSpec.size);
  const boxRows = clampInt(raw.box_rows, 1, size, Math.min(fallbackSpec.boxRows, size));
  const boxCols = clampInt(raw.box_cols, 1, size, Math.min(fallbackSpec.boxCols, size));
  const total = size * size;
  const numberGrid = (source, fallback) => Array.from({ length: total }, (_, index) => {
    const value = Array.isArray(source) ? source[index] : undefined;
    if (isInt(value) && value >= 0 && value <= size) return value;
    const base = Array.isArray(fallback) ? fallback[index] : undefined;
    return isInt(base) && base >= 0 && base <= size ? base : 0;
  });
  const puzzle = numberGrid(raw.puzzle, null);
  const board = numberGrid(raw.board, puzzle);
  const given = Array.from({ length: total }, (_, index) => {
    const flag = Array.isArray(raw.given) ? raw.given[index] : undefined;
    return typeof flag === "boolean" ? flag : puzzle[index] !== 0;
  });
  // `view.status` is the primary source; the shared room envelope
  // (phase "finished" / outcome) is the safety net.  Old saves or a stopped /
  // expired room whose rule state still says "playing"/"ready" must never show
  // "进行中 / 未开始" or stay interactive: the envelope wins for terminal states.
  const rawOutcome = typeof raw.outcome === "string" ? raw.outcome : "";
  let outcome = rawOutcome || roomOutcome;
  const rawStartedAt = typeof raw.started_at === "number" && Number.isFinite(raw.started_at);
  let status = STATUSES.has(raw.status)
    ? raw.status
    : (rawStartedAt || toInt(raw.attempts, 0) > 0 ? "playing" : "ready");
  const terminalOutcome = outcome === "puzzle_win" || outcome === "puzzle_over" || outcome === "stopped";
  if ((phase === "finished" || terminalOutcome) && status !== "finished" && status !== "stopped") {
    status = outcome === "puzzle_win" || outcome === "puzzle_over" ? "finished" : "stopped";
  }
  // Keep the displayed outcome consistent with the settled status: this game
  // only finishes as puzzle_win and only stops as stopped.
  if (status === "stopped") outcome = "stopped";
  else if (status === "finished" && (!outcome || outcome === "stopped")) outcome = "puzzle_win";
  const finished = status === "finished" || status === "stopped";
  const startedAt = rawStartedAt ? raw.started_at : null;
  const elapsed = Math.max(0, toInt(raw.elapsed, 0));
  const filled = board.reduce((count, value) => count + (value ? 1 : 0), 0);
  const attempts = Math.max(0, toInt(raw.attempts, 0));
  const mistakes = Math.max(0, toInt(raw.mistakes, 0));
  const clues = clampInt(raw.clues, 1, total, puzzle.filter(Boolean).length || fallbackSpec.clues[0]);
  const boxOf = (row, col) => Math.floor(row / boxRows) * Math.ceil(size / boxCols) + Math.floor(col / boxCols);
  // Wrong entries are supplied by the server (indices only).  Duplicate peers
  // are also computed locally as a defensive "conflict" highlight; the server
  // refuses clashing moves, so this normally stays empty.
  const wrong = new Set();
  if (Array.isArray(raw.wrong)) {
    for (const index of raw.wrong) {
      if (isInt(index) && index >= 0 && index < total && !given[index]) wrong.add(index);
    }
  }
  const conflicts = new Set();
  for (let i = 0; i < total; i += 1) {
    const value = board[i];
    if (!value) continue;
    const row = Math.floor(i / size);
    const col = i % size;
    for (let j = i + 1; j < total; j += 1) {
      if (board[j] !== value) continue;
      const otherRow = Math.floor(j / size);
      const otherCol = j % size;
      if (row === otherRow || col === otherCol || boxOf(row, col) === boxOf(otherRow, otherCol)) {
        if (!given[i]) conflicts.add(i);
        if (!given[j]) conflicts.add(j);
      }
    }
  }
  const bad = new Set([...wrong, ...conflicts]);
  let hint = null;
  const hintRaw = raw.hint && typeof raw.hint === "object" ? raw.hint : null;
  if (hintRaw && isInt(hintRaw.row) && isInt(hintRaw.col) && isInt(hintRaw.value)
      && hintRaw.row >= 0 && hintRaw.row < size && hintRaw.col >= 0 && hintRaw.col < size
      && hintRaw.value >= 1 && hintRaw.value <= size) {
    const text = typeof hintRaw.text === "string" && hintRaw.text.trim()
      ? hintRaw.text
      : `第 ${hintRaw.row + 1} 行第 ${hintRaw.col + 1} 列可以填 ${hintRaw.value}。`;
    hint = { row: hintRaw.row, col: hintRaw.col, value: hintRaw.value, text };
  }
  const rawDifficulties = Array.isArray(raw.difficulties) ? raw.difficulties : [];
  const difficulties = FALLBACK_DIFFICULTIES.map((fallback) => {
    const found = rawDifficulties.find(item => item && item.id === fallback.id) || {};
    const cluesRaw = Array.isArray(found.clues) && found.clues.length === 2 ? found.clues : fallback.clues;
    const low = Math.min(toInt(cluesRaw[0], fallback.clues[0]), toInt(cluesRaw[1], fallback.clues[1]));
    const high = Math.max(toInt(cluesRaw[0], fallback.clues[0]), toInt(cluesRaw[1], fallback.clues[1]));
    const best = isInt(found.best_time) && found.best_time > 0 ? found.best_time : null;
    return {
      id: fallback.id,
      name: typeof found.name === "string" && found.name.trim() ? found.name : fallback.name,
      size: clampInt(found.size, 4, 9, fallback.size),
      clueMin: Math.max(0, low),
      clueMax: Math.max(0, high),
      bestTime: best,
    };
  });
  const bestTimesRaw = raw.best_times && typeof raw.best_times === "object" ? raw.best_times : {};
  const bestTimes = {};
  for (const id of DIFFICULTY_IDS) {
    const value = bestTimesRaw[id];
    bestTimes[id] = isInt(value) && value > 0 ? value : null;
  }
  let bestTime = isInt(raw.best_time) && raw.best_time > 0 ? raw.best_time : bestTimes[difficulty];
  if (bestTime === undefined || bestTime === null) bestTime = bestTimes[difficulty] ?? null;
  const lastEventRaw = raw.last_event && typeof raw.last_event === "object" ? raw.last_event : {};
  const lastEvent = {
    seq: Math.max(0, toInt(lastEventRaw.seq, 0)),
    type: typeof lastEventRaw.type === "string" ? lastEventRaw.type : "start",
    row: isInt(lastEventRaw.row) && lastEventRaw.row >= 0 && lastEventRaw.row < size ? lastEventRaw.row : null,
    col: isInt(lastEventRaw.col) && lastEventRaw.col >= 0 && lastEventRaw.col < size ? lastEventRaw.col : null,
    value: isInt(lastEventRaw.value) ? lastEventRaw.value : null,
    correct: typeof lastEventRaw.correct === "boolean" ? lastEventRaw.correct : null,
    newBest: lastEventRaw.new_best === true,
    difficulty: DIFFICULTY_IDS.includes(lastEventRaw.difficulty) ? lastEventRaw.difficulty : null,
  };
  const lastMoveRaw = raw.last_move && typeof raw.last_move === "object" ? raw.last_move : null;
  let lastMove = null;
  if (lastMoveRaw && isInt(lastMoveRaw.row) && isInt(lastMoveRaw.col)
      && ["set", "erase", "undo"].includes(lastMoveRaw.kind)) {
    lastMove = {
      kind: lastMoveRaw.kind,
      row: clampInt(lastMoveRaw.row, 0, size - 1, 0),
      col: clampInt(lastMoveRaw.col, 0, size - 1, 0),
      value: clampInt(lastMoveRaw.value, 0, size, 0),
    };
  }
  const undoAvailable = raw.undo_available === true && !finished;
  const difficultyLocked = raw.difficulty_locked === true
    || status !== "ready" || startedAt !== null || attempts > 0;
  return {
    phase,
    difficulty,
    difficultyName,
    size,
    boxRows,
    boxCols,
    total,
    puzzle,
    board,
    given,
    status,
    finished,
    completed: status === "finished",
    startedAt,
    elapsed,
    filled,
    empty: total - filled,
    clues,
    wrong,
    conflicts,
    bad,
    hint,
    difficulties,
    bestTimes,
    bestTime,
    attempts,
    mistakes,
    undoAvailable,
    difficultyLocked,
    lastEvent,
    lastMove,
    newBest: status === "finished" && raw.new_best === true,
    outcome,
  };
}

// ------------------------------------------------------------------- render

export function render(root, room, api) {
  if (!root || typeof root.replaceChildren !== "function") {
    return { update() {}, destroy() {} };
  }
  const uid = ++renderCount;

  let destroyed = false;
  let submitting = false;
  let awaiting = null;
  let currentRoom = null;
  let currentModel = null;
  let selected = null;
  let lastHintKey = "";
  let localNote = "";
  let timerBase = null;
  let timerText = "";
  let renderedBoardKey = "";
  let cellEls = [];
  let boardKey = "";
  let lastRoomId = "";
  let lastRevision = null;
  let lastReplyText = "";
  let lastEventSeq = -1;
  let lastStatus = "";
  let lastPhase = "";

  const controller = new AbortController();
  const nowMs = () => (typeof performance !== "undefined" && typeof performance.now === "function"
    ? performance.now()
    : Date.now());

  // ------------------------------------------------------------- DOM shell
  const rootEl = el("div", "sd-root");
  const stage = el("section", "sd-stage");
  stage.dataset.phase = "playing";
  stage.dataset.status = "ready";
  stage.dataset.size = "6";
  stage.dataset.difficulty = "classic";
  stage.setAttribute("aria-label", "数独");

  const side = el("div", "sd-side");

  const brand = el("header", "sd-brand");
  const brandMark = el("span", "sd-brand-mark", "⊡");
  brandMark.setAttribute("aria-hidden", "true");
  const brandCopy = el("div", "sd-brand-copy");
  brandCopy.append(
    el("p", "sd-eyebrow", "SUDOKU · 三档宫格"),
    el("h2", "sd-title", "松庭数独"),
  );
  const stateChip = el("span", "sd-state", "未开始");
  stateChip.dataset.state = "ready";
  stateChip.setAttribute("role", "status");
  brand.append(brandMark, brandCopy, stateChip);

  function makeStat(kind, labelText) {
    const box = el("div", `sd-stat sd-stat-${kind}`);
    const label = el("span", "sd-stat-label", labelText);
    const value = el("strong", "sd-stat-value", "");
    box.append(label, value);
    return { box, label, value };
  }

  const diffStat = makeStat("difficulty", "难度");
  diffStat.box.setAttribute("title", "当前难度与棋盘尺寸");
  const timeStat = makeStat("time", "用时");
  timeStat.value.setAttribute("role", "timer");
  timeStat.value.setAttribute("aria-label", "用时");
  timeStat.box.setAttribute("title", "开始填数后计时；暂停时冻结");
  const progressStat = makeStat("progress", "进度");
  progressStat.box.classList.add("has-meter");
  const meter = el("span", "sd-meter");
  meter.setAttribute("aria-hidden", "true");
  const meterFill = el("span", "sd-meter-fill");
  meter.append(meterFill);
  progressStat.box.append(meter);
  progressStat.box.setAttribute("title", "已填格数 / 总格数");
  const bestStat = makeStat("best", "最佳");
  bestStat.box.setAttribute("title", "本档最佳用时");
  const hud = el("div", "sd-hud");
  hud.setAttribute("role", "group");
  hud.setAttribute("aria-label", "数独对局信息");
  hud.append(diffStat.box, timeStat.box, progressStat.box, bestStat.box);

  const levels = el("div", "sd-levels");
  levels.setAttribute("role", "radiogroup");
  levels.setAttribute("aria-label", "难度：开始前可切换，首次填入后锁定");
  const levelRecords = FALLBACK_DIFFICULTIES.map((spec, order) => {
    const button = el("button", "sd-level");
    button.type = "button";
    button.dataset.level = spec.id;
    button.setAttribute("role", "radio");
    button.setAttribute("aria-checked", "false");
    button.setAttribute("aria-pressed", "false");
    button.setAttribute("aria-keyshortcuts", String(order + 1));
    const top = el("span", "sd-level-top");
    top.append(el("span", "sd-level-name", spec.name), el("span", "sd-level-meta", `${spec.size}×${spec.size}`));
    const bestRow = el("span", "sd-level-best");
    bestRow.append(el("span", "sd-level-best-label", "最佳"), el("span", "sd-level-best-time", "—"));
    button.append(top, bestRow);
    button.addEventListener("click", () => chooseLevel(spec.id, button));
    button.addEventListener("keydown", event => onLevelKeyDown(event, spec.id));
    levels.append(button);
    return { id: spec.id, name: spec.name, size: spec.size, button, bestTimeEl: bestRow.lastElementChild };
  });

  const pad = el("div", "sd-pad");
  pad.setAttribute("role", "group");
  pad.setAttribute("aria-label", "数字键盘：点数字填入选中的格子");
  let padButtons = [];
  let renderedPadSize = 0;

  const actions = el("div", "sd-actions");
  actions.setAttribute("role", "group");
  actions.setAttribute("aria-label", "棋盘操作");

  const undoBtn = el("button", "sd-tool sd-tool-undo");
  undoBtn.type = "button";
  undoBtn.setAttribute("aria-label", "撤销上一步");
  undoBtn.setAttribute("aria-keyshortcuts", "Control+Z");
  const undoIcon = el("span", "sd-tool-icon");
  undoIcon.setAttribute("aria-hidden", "true");
  undoIcon.append(svgIcon("undo"));
  undoBtn.append(undoIcon, el("span", "sd-tool-label", "撤销"));

  const eraseBtn = el("button", "sd-tool sd-tool-erase");
  eraseBtn.type = "button";
  eraseBtn.setAttribute("aria-label", "擦除选中格");
  eraseBtn.setAttribute("aria-keyshortcuts", "Backspace");
  const eraseIcon = el("span", "sd-tool-icon");
  eraseIcon.setAttribute("aria-hidden", "true");
  eraseIcon.append(svgIcon("erase"));
  eraseBtn.append(eraseIcon, el("span", "sd-tool-label", "擦除"));

  const resetBtn = el("button", "sd-tool sd-tool-reset");
  resetBtn.type = "button";
  resetBtn.setAttribute("aria-label", "重置本题");
  const resetIcon = el("span", "sd-tool-icon");
  resetIcon.setAttribute("aria-hidden", "true");
  resetIcon.append(svgIcon("reset"));
  resetBtn.append(resetIcon, el("span", "sd-tool-label", "重置"));

  undoBtn.addEventListener("click", () => {
    if (destroyed || !currentModel || !canEditNow()) return;
    if (!currentModel.undoAvailable) {
      localNote = "现在没有可以撤销的步骤；填入或擦除数字之后才能撤销。";
      paint();
      return;
    }
    submitPayload({ action: "undo" }, { restore: undoBtn, wantsBoard: false });
  });
  eraseBtn.addEventListener("click", () => attemptErase({ restore: eraseBtn }));
  resetBtn.addEventListener("click", () => {
    if (destroyed || !currentModel || !canEditNow()) return;
    if (!canResetNow()) {
      localNote = "现在还没有可以重置的内容；填入第一个数字后即可重置本题。";
      paint();
      return;
    }
    submitPayload({ action: "reset" }, { restore: resetBtn, wantsBoard: true });
  });
  actions.append(undoBtn, eraseBtn, resetBtn);

  const tip = el("p", "sd-tip",
    "点格选中，再点数字或直接按 1–N 填入；方向键 / Tab 移动，Backspace 擦除，Ctrl+Z 撤销。提示、暂停和结束在右上角“更多”里。");

  side.append(brand, hud, levels, pad, actions, tip);

  const main = el("div", "sd-main");
  const boardArea = el("div", "sd-board-area");
  const shell = el("div", "sd-board-shell");
  const boardEl = el("div", "sd-board");
  boardEl.setAttribute("role", "grid");
  const helpId = `sd-help-${uid}`;
  const help = el("p", "sd-sr",
    "方向键或 Tab 移动选中的格子，数字键 1 到 N 填入，Backspace 或 Delete 擦除；工具栏可以撤销、擦除和重置。");
  help.id = helpId;
  boardEl.setAttribute("aria-describedby", helpId);
  shell.append(boardEl);
  boardArea.append(shell);
  const feedback = el("p", "sd-feedback");
  feedback.setAttribute("role", "status");
  feedback.setAttribute("aria-live", "polite");
  main.append(boardArea, feedback);

  stage.append(side, main, help);
  rootEl.append(stage);
  root.replaceChildren(rootEl);
  root.addEventListener("keydown", onRootKeyDown, { signal: controller.signal });

  // ------------------------------------------------------------- model helpers
  function phaseNow() {
    return currentRoom && typeof currentRoom.phase === "string" ? currentRoom.phase : "playing";
  }

  function canEditNow() {
    return !destroyed && !!currentModel && !!currentRoom
      && currentRoom.phase === "playing" && !currentModel.finished && !submitting;
  }

  function canPickLevel() {
    return canEditNow() && currentModel.status === "ready" && !currentModel.difficultyLocked;
  }

  function canResetNow() {
    if (!currentModel) return false;
    if (currentModel.status === "playing") return true;
    if (currentModel.hint) return true;
    return currentModel.board.some((value, index) => value !== 0 && !currentModel.given[index]);
  }

  function firstEmptyIndex(model) {
    const index = model.board.findIndex(value => value === 0);
    return index >= 0 ? index : 0;
  }

  function setDisabled(node, disabled) {
    if (!node) return;
    node.disabled = Boolean(disabled);
    if (disabled) node.dataset.gameDisabled = "true";
    else delete node.dataset.gameDisabled;
  }

  // ------------------------------------------------------------------- timer
  function timerKeyFor(model) {
    return `${model.size}:${model.difficulty}:${model.startedAt}:${model.status}`;
  }

  function timerRunning(model) {
    return model.status === "playing" && phaseNow() === "playing" && model.startedAt !== null && !model.finished;
  }

  function displayedElapsed() {
    if (!timerBase) return 0;
    if (!timerBase.running) return timerBase.elapsed;
    return timerBase.elapsed + Math.max(0, Math.floor((nowMs() - timerBase.at) / 1000));
  }

  function calibrateTimer(model) {
    const running = timerRunning(model);
    const key = timerKeyFor(model);
    const shown = displayedElapsed();
    if (!timerBase || timerBase.key !== key || timerBase.running !== running) {
      timerBase = { elapsed: model.elapsed, at: nowMs(), running, key };
    } else if (running && model.elapsed > shown) {
      // Anchor to the server value only when it is ahead of the local estimate;
      // a stale update (server value behind by <1s) must not make the clock jump back.
      timerBase = { elapsed: model.elapsed, at: nowMs(), running: true, key };
    } else if (!running) {
      timerBase.elapsed = model.elapsed;
      timerBase.at = nowMs();
    }
  }

  function paintClock() {
    if (!currentModel || destroyed) return;
    const text = formatTime(displayedElapsed());
    if (text !== timerText) {
      timerText = text;
      timeStat.value.textContent = text;
    }
  }

  // ------------------------------------------------------------- feedback text
  const eventPosition = event => (event && isInt(event.row) && isInt(event.col)
    ? `第 ${event.row + 1} 行第 ${event.col + 1} 列`
    : "所选格");

  function feedbackFor(model, phase) {
    if (phase === "paused") {
      return { text: "已暂停 · 计时冻结中，点“继续游戏”回来接着填。", tone: "paused" };
    }
    if (localNote) return { text: localNote, tone: "warn" };
    if (model.status === "finished") {
      // A sub-second win is recorded as the 1s minimum, so show the same value
      // the HUD best-time uses instead of a confusing "00:00".
      let text = `完成！用时 ${formatTime(Math.max(1, model.elapsed))} · 失误 ${model.mistakes} 次`;
      if (model.newBest) text += " · 新纪录";
      return { text, tone: "win" };
    }
    if (model.status === "stopped") return { text: "本局已结束 · 点“再来一局”换一道同档题。", tone: "end" };
    if (model.hint) return { text: `提示：${model.hint.text}`, tone: "hint" };
    const event = model.lastEvent || { type: "start" };
    switch (event.type) {
      case "set": {
        const where = eventPosition(event);
        if (event.correct === false) {
          return { text: `${where}填入 ${event.value} 不对，已计失误（共 ${model.mistakes} 次）`, tone: "warn" };
        }
        return { text: `${where}填入 ${event.value} · 已填 ${model.filled}/${model.total}`, tone: "ok" };
      }
      case "erase":
        return { text: `擦除${eventPosition(event)} · 已填 ${model.filled}/${model.total}`, tone: "ok" };
      case "undo":
        return {
          text: event.value === 0
            ? `撤销上一步 · ${eventPosition(event)}已清空`
            : `撤销上一步 · ${eventPosition(event)}恢复为 ${event.value}`,
          tone: "ok",
        };
      case "reset":
        return { text: "已重置本题 · 计时与计数归零，最佳用时保留", tone: "ok" };
      case "level": {
        const target = FALLBACK_DIFFICULTIES.find(item => item.id === event.difficulty);
        return {
          text: target
            ? `已切换到「${target.name}」${target.size}×${target.size} · 开始前可继续换档`
            : "已切换难度",
          tone: "ok",
        };
      }
      case "hint":
        return isInt(event.value) && isInt(event.row) && isInt(event.col)
          ? { text: `提示：${eventPosition(event)}可以填 ${event.value}`, tone: "hint" }
          : { text: "提示已标出可以填的格子。", tone: "hint" };
      case "win":
        return { text: `完成！用时 ${formatTime(Math.max(1, model.elapsed))} · 失误 ${model.mistakes} 次`, tone: "win" };
      case "start":
        return {
          text: model.status === "ready"
            ? "选一格开始 · 首次填入后计时并锁定难度"
            : "",
          tone: "idle",
        };
      default:
        return { text: "", tone: "idle" };
    }
  }

  // -------------------------------------------------------------------- paint
  function paintBoard(model) {
    if (renderedBoardKey !== boardKey) buildBoard(model);
    const size = model.size;
    const selectedRow = selected === null ? -1 : Math.floor(selected / size);
    const selectedCol = selected === null ? -1 : selected % size;
    const selectedBox = selectedRow >= 0
      ? Math.floor(selectedRow / model.boxRows) * Math.ceil(size / model.boxCols) + Math.floor(selectedCol / model.boxCols)
      : -1;
    const selectedValue = selected !== null && selected >= 0 && selected < model.total ? model.board[selected] : 0;
    const hint = model.hint;
    const hintIndex = hint ? hint.row * size + hint.col : -1;
    const editable = phaseNow() === "playing" && !model.finished;
    const locked = !editable || submitting;
    for (let index = 0; index < model.total; index += 1) {
      const cell = cellEls[index];
      if (!cell) continue;
      const row = Math.floor(index / size);
      const col = index % size;
      const value = model.board[index];
      const given = model.given[index];
      const isSelected = index === selected;
      let peer = false;
      if (selected !== null && !isSelected) {
        const box = Math.floor(row / model.boxRows) * Math.ceil(size / model.boxCols) + Math.floor(col / model.boxCols);
        peer = row === selectedRow || col === selectedCol || box === selectedBox;
      }
      cell.classList.toggle("is-given", given);
      cell.classList.toggle("is-selected", isSelected);
      cell.classList.toggle("is-peer", peer && !isSelected);
      cell.classList.toggle("is-same", value !== 0 && selectedValue !== 0 && value === selectedValue && !isSelected);
      cell.classList.toggle("is-wrong", model.wrong.has(index));
      cell.classList.toggle("is-conflict", model.conflicts.has(index));
      cell.classList.toggle("is-hint", index === hintIndex);
      cell.classList.toggle("is-box-right", (col + 1) % model.boxCols === 0 && col !== size - 1);
      cell.classList.toggle("is-box-bottom", (row + 1) % model.boxRows === 0 && row !== size - 1);
      const text = value ? String(value) : "";
      if (cell.textContent !== text) cell.textContent = text;
      const position = `第 ${row + 1} 行第 ${col + 1} 列`;
      let description;
      if (given) description = `给定数字 ${value}`;
      else if (value) {
        if (model.conflicts.has(index)) description = `已填 ${value}，与其他数字冲突`;
        else if (model.wrong.has(index)) description = `已填 ${value}，不正确`;
        else description = `已填 ${value}`;
      } else {
        description = "空格";
      }
      if (index === hintIndex) description += `，提示可填 ${hint.value}`;
      if (isSelected) description += "，已选中";
      const label = `${position}，${description}`;
      if (cell.getAttribute("aria-label") !== label) cell.setAttribute("aria-label", label);
      const ariaSelected = isSelected ? "true" : "false";
      if (cell.getAttribute("aria-selected") !== ariaSelected) cell.setAttribute("aria-selected", ariaSelected);
      const tabIndex = isSelected ? 0 : -1;
      if (cell.tabIndex !== tabIndex) cell.tabIndex = tabIndex;
      const readonly = given ? "true" : "false";
      if (cell.getAttribute("aria-readonly") !== readonly) cell.setAttribute("aria-readonly", readonly);
      if (cell.disabled !== locked) cell.disabled = locked;
      if (locked) {
        if (cell.dataset.gameDisabled !== "true") cell.dataset.gameDisabled = "true";
      } else if ("gameDisabled" in cell.dataset) {
        delete cell.dataset.gameDisabled;
      }
    }
  }

  function buildBoard(model) {
    boardEl.replaceChildren();
    cellEls = [];
    boardEl.style.setProperty("--sd-size", String(model.size));
    boardEl.setAttribute("aria-label",
      `数独棋盘：${model.size} 行 ${model.size} 列，每宫 ${model.boxRows} 行 × ${model.boxCols} 列`);
    boardEl.setAttribute("aria-rowcount", String(model.size));
    boardEl.setAttribute("aria-colcount", String(model.size));
    const fragment = document.createDocumentFragment();
    for (let row = 0; row < model.size; row += 1) {
      const rowEl = el("div", "sd-row");
      rowEl.setAttribute("role", "row");
      for (let col = 0; col < model.size; col += 1) {
        const index = row * model.size + col;
        const cell = el("button", "sd-cell");
        cell.type = "button";
        cell.dataset.index = String(index);
        cell.setAttribute("role", "gridcell");
        cell.setAttribute("aria-selected", "false");
        cell.setAttribute("tabindex", "-1");
        cell.addEventListener("click", onCellClick);
        cell.addEventListener("keydown", onCellKeyDown);
        cellEls.push(cell);
        rowEl.append(cell);
      }
      fragment.append(rowEl);
    }
    boardEl.append(fragment);
    renderedBoardKey = boardKey;
  }

  function paint() {
    if (destroyed || !currentModel || !currentRoom) return;
    const model = currentModel;
    const phase = phaseNow();
    const editable = phase === "playing" && !model.finished;
    const busy = submitting;

    stage.dataset.phase = phase;
    stage.dataset.status = model.status;
    stage.dataset.size = String(model.size);
    stage.dataset.difficulty = model.difficulty;
    stage.setAttribute("aria-busy", busy ? "true" : "false");
    stage.classList.toggle("is-ready", model.status === "ready");
    stage.classList.toggle("is-playing", model.status === "playing");
    stage.classList.toggle("is-finished", model.status === "finished");
    stage.classList.toggle("is-stopped", model.status === "stopped");
    stage.classList.toggle("is-paused", phase === "paused");

    let chip = "未开始";
    let chipState = "ready";
    if (model.status === "finished") { chip = "已完成"; chipState = "finished"; }
    else if (model.status === "stopped") { chip = "已结束"; chipState = "stopped"; }
    else if (phase === "paused") { chip = "已暂停"; chipState = "paused"; }
    else if (phase === "playing" && model.status === "playing") { chip = "进行中"; chipState = "playing"; }
    if (stateChip.textContent !== chip) stateChip.textContent = chip;
    stateChip.dataset.state = chipState;

    diffStat.value.textContent = `${model.difficultyName} ${model.size}×${model.size}`;
    progressStat.value.textContent = `${model.filled} / ${model.total}`;
    const percent = model.total ? Math.round((model.filled / model.total) * 100) : 0;
    meterFill.style.width = `${percent}%`;
    bestStat.value.textContent = model.bestTime === null ? "—" : formatTime(model.bestTime);
    bestStat.box.setAttribute("aria-label",
      `本档最佳用时 ${model.bestTime === null ? "尚无纪录" : formatTime(model.bestTime)}`);
    paintClock();

    for (const record of levelRecords) {
      const active = record.id === model.difficulty;
      record.button.setAttribute("aria-checked", active ? "true" : "false");
      record.button.setAttribute("aria-pressed", active ? "true" : "false");
      record.button.classList.toggle("is-current", active);
      const info = model.difficulties.find(item => item.id === record.id);
      const best = info ? info.bestTime : null;
      const bestText = best === null ? "—" : formatTime(best);
      if (record.bestTimeEl.textContent !== bestText) record.bestTimeEl.textContent = bestText;
      const bestLabel = best === null ? "尚无最佳用时" : `最佳用时 ${formatTime(best)}`;
      const aria = `${record.name}，${record.size}×${record.size}，${bestLabel}${active ? "，当前难度" : ""}`;
      if (record.button.getAttribute("aria-label") !== aria) record.button.setAttribute("aria-label", aria);
      const pickable = editable && !busy && model.status === "ready" && !model.difficultyLocked;
      setDisabled(record.button, !pickable);
      record.button.title = active
        ? `当前难度：${record.name} ${record.size}×${record.size}`
        : (pickable
          ? `切换到「${record.name}」${record.size}×${record.size}（开始计时前可换档）`
          : `难度已锁定在「${model.difficultyName}」；本局结束或重置后再切换`);
    }

    if (renderedPadSize !== model.size) {
      pad.replaceChildren();
      padButtons = [];
      for (let digit = 1; digit <= model.size; digit += 1) {
        const button = el("button", "sd-key");
        button.type = "button";
        button.dataset.value = String(digit);
        button.setAttribute("aria-label", `填入数字 ${digit}`);
        button.setAttribute("aria-keyshortcuts", String(digit));
        button.append(el("span", "sd-key-num", String(digit)));
        button.addEventListener("click", () => attemptFill(digit, { restore: button }));
        pad.append(button);
        padButtons.push(button);
      }
      renderedPadSize = model.size;
    }
    for (const button of padButtons) setDisabled(button, !editable || busy);

    const selectedUsable = selected !== null && selected >= 0 && selected < model.total;
    const selectedGiven = selectedUsable ? model.given[selected] : false;
    const selectedValue = selectedUsable ? model.board[selected] : 0;
    setDisabled(undoBtn, !(editable && !busy && model.undoAvailable));
    setDisabled(eraseBtn, !(editable && !busy && !selectedGiven && selectedValue !== 0));
    setDisabled(resetBtn, !(editable && !busy && canResetNow()));

    paintBoard(model);
    paintFeedback(model, phase);
  }

  function paintFeedback(model, phase) {
    const detail = feedbackFor(model, phase);
    if (feedback.textContent !== detail.text) feedback.textContent = detail.text;
    feedback.dataset.tone = detail.tone;
    feedback.title = detail.text;
    feedback.hidden = false;
  }

  // ------------------------------------------------------------------- focus
  function focusCell(index) {
    const cell = cellEls[index];
    if (!cell || cell.disabled) return;
    try {
      cell.focus({ preventScroll: true });
    } catch {
      try { cell.focus(); } catch { /* ignore */ }
    }
  }

  function focusSelectedCell() {
    if (selected === null || !currentModel) return;
    if (!canEditNow()) return;
    focusCell(selected);
  }

  // ---------------------------------------------------------------- selection
  function selectCell(index, { focus = false, clearNote = true } = {}) {
    if (destroyed || !currentModel) return;
    if (!isInt(index) || index < 0 || index >= currentModel.total) return;
    const changed = selected !== index;
    selected = index;
    if (clearNote) localNote = "";
    paint();
    if (focus) focusCell(index);
    if (changed) {
      // Nothing else to do: paint() already moved aria-selected/tabindex.
    }
  }

  function onCellClick(event) {
    if (destroyed || !currentModel) return;
    if (!canEditNow()) return;
    const index = Number(event.currentTarget.dataset.index);
    if (!isInt(index)) return;
    selectCell(index, { focus: false, clearNote: true });
  }

  function onCellKeyDown(event) {
    if (destroyed || !currentModel || event.defaultPrevented || event.isComposing) return;
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const index = Number(event.currentTarget.dataset.index);
    if (!isInt(index)) return;
    const size = currentModel.size;
    const key = event.key;
    if (key === "Tab") {
      const next = index + (event.shiftKey ? -1 : 1);
      if (next >= 0 && next < currentModel.total) {
        event.preventDefault();
        selectCell(next, { focus: true, clearNote: true });
      }
      return;
    }
    let next = null;
    if (key === "ArrowLeft") next = index % size > 0 ? index - 1 : index;
    else if (key === "ArrowRight") next = index % size < size - 1 ? index + 1 : index;
    else if (key === "ArrowUp") next = index - size >= 0 ? index - size : index;
    else if (key === "ArrowDown") next = index + size < currentModel.total ? index + size : index;
    else if (key === "Home") next = index - (index % size);
    else if (key === "End") next = index - (index % size) + size - 1;
    if (next !== null) {
      event.preventDefault();
      if (next !== index) selectCell(next, { focus: true, clearNote: true });
      return;
    }
    if (/^[1-9]$/.test(key)) {
      const digit = Number(key);
      if (digit > size) return;
      event.preventDefault();
      if (selected !== index) selected = index;
      attemptFill(digit, { restore: event.currentTarget });
      return;
    }
    if (key === "Backspace" || key === "Delete" || key === "0") {
      event.preventDefault();
      if (selected !== index) selected = index;
      attemptErase({ restore: event.currentTarget });
    }
  }

  function onRootKeyDown(event) {
    if (destroyed || !currentModel || event.defaultPrevented || event.isComposing) return;
    const target = event.target;
    if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable)) return;
    const modifier = event.ctrlKey || event.metaKey;
    if (modifier && !event.altKey && typeof event.key === "string" && event.key.toLowerCase() === "z") {
      event.preventDefault();
      if (!canEditNow() || !currentModel.undoAvailable) return;
      submitPayload({ action: "undo" }, { restore: document.activeElement, wantsBoard: false });
      return;
    }
    if (!modifier && !event.altKey && target instanceof Element && stage.contains(target)
        && !target.closest(".sd-cell") && !target.closest(".sd-pad")) {
      if (/^[1-3]$/.test(event.key) && canPickLevel()) {
        const id = DIFFICULTY_IDS[Number(event.key) - 1];
        if (id && id !== currentModel.difficulty) {
          event.preventDefault();
          const record = levelRecords.find(item => item.id === id);
          if (record) chooseLevel(id, record.button);
        }
      }
    }
  }

  // ------------------------------------------------------------------- moves
  function attemptFill(digit, { restore = null } = {}) {
    if (destroyed || !currentModel || !canEditNow()) return;
    if (!isInt(selected) || selected < 0 || selected >= currentModel.total) {
      localNote = "先点一个格子选中，再填数字。";
      paint();
      return;
    }
    if (currentModel.given[selected]) {
      localNote = "这是题目给定的数字，不能修改；先选一个空格再填。";
      paint();
      return;
    }
    if (currentModel.board[selected] === digit) {
      localNote = `这一格已经是 ${digit} 了；要改就选别的数字，或先擦除。`;
      paint();
      return;
    }
    const size = currentModel.size;
    submitPayload({
      action: "set",
      row: Math.floor(selected / size),
      col: selected % size,
      value: digit,
    }, { restore, wantsBoard: false });
  }

  function attemptErase({ restore = null } = {}) {
    if (destroyed || !currentModel || !canEditNow()) return;
    if (!isInt(selected) || selected < 0 || selected >= currentModel.total) return;
    if (currentModel.given[selected]) {
      localNote = "题目给定的数字不能擦除；只能擦除自己填入的数字。";
      paint();
      return;
    }
    if (!currentModel.board[selected]) {
      localNote = "这一格本来就是空的；选中自己填过的格子再擦除。";
      paint();
      return;
    }
    const size = currentModel.size;
    submitPayload({
      action: "erase",
      row: Math.floor(selected / size),
      col: selected % size,
    }, { restore, wantsBoard: false });
  }

  function chooseLevel(id, button) {
    if (destroyed || !currentModel || !currentRoom) return;
    if (!canEditNow()) return;
    if (currentModel.status !== "ready" || currentModel.difficultyLocked) {
      localNote = `难度已锁定在「${currentModel.difficultyName}」；本局结束或重置后再切换。`;
      paint();
      return;
    }
    if (id === currentModel.difficulty) {
      localNote = `当前已经是「${currentModel.difficultyName}」难度了；开始前可以换到另一档。`;
      paint();
      return;
    }
    submitPayload({ action: "level", value: id }, { restore: button, wantsBoard: true });
  }

  function onLevelKeyDown(event, id) {
    if (destroyed || !currentModel || event.defaultPrevented || event.isComposing) return;
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const navigation = ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"];
    if (!navigation.includes(event.key)) return;
    if (!canPickLevel()) return;
    const currentIndex = Math.max(0, DIFFICULTY_IDS.indexOf(currentModel.difficulty));
    let nextIndex = currentIndex;
    if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
      nextIndex = (currentIndex + DIFFICULTY_IDS.length - 1) % DIFFICULTY_IDS.length;
    } else if (event.key === "ArrowRight" || event.key === "ArrowDown") {
      nextIndex = (currentIndex + 1) % DIFFICULTY_IDS.length;
    } else if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = DIFFICULTY_IDS.length - 1;
    event.preventDefault();
    const nextId = DIFFICULTY_IDS[nextIndex];
    if (!nextId) return;
    const record = levelRecords.find(item => item.id === nextId);
    if (!record) return;
    try { record.button.focus({ preventScroll: true }); } catch { record.button.focus(); }
    if (nextId !== currentModel.difficulty) chooseLevel(nextId, record.button);
    else if (id !== nextId) localNote = `当前已经是「${currentModel.difficultyName}」难度了。`, paint();
  }

  function submitPayload(payload, { restore = null, wantsBoard = false } = {}) {
    if (destroyed || submitting || !currentRoom || !currentModel) return false;
    if (!api || typeof api.move !== "function") {
      localNote = "当前无法提交这一步，请刷新页面后再试。";
      paint();
      return false;
    }
    const token = {
      revision: isInt(currentRoom.revision) ? currentRoom.revision : null,
      roomId: currentRoom.id ?? "",
      action: payload.action,
    };
    awaiting = token;
    submitting = true;
    localNote = "";
    paint();
    let outcome;
    try {
      outcome = api.move(payload);
    } catch {
      finishSubmission(token, restore, wantsBoard, false);
      return false;
    }
    Promise.resolve(outcome).then(
      result => finishSubmission(token, restore, wantsBoard, result),
      () => finishSubmission(token, restore, wantsBoard, false),
    );
    return true;
  }

  function finishSubmission(token, restore, wantsBoard, result) {
    if (destroyed) return;
    const wasAwaiting = awaiting === token;
    if (wasAwaiting) {
      awaiting = null;
      submitting = false;
    }
    // `true` is the shared api.move convention.  If the state update already
    // arrived while awaiting, an absent/falsey result is not treated as failure.
    const ok = result === true || (!wasAwaiting && result !== false);
    if (!ok) localNote = "这一步没有提交成功，请再试一次。";
    paint();
    queueMicrotask(() => {
      if (destroyed) return;
      const active = document.activeElement;
      const lost = !active || active === document.body || active === document.documentElement;
      if (!lost) return;
      if (ok && wantsBoard && canEditNow()) {
        focusSelectedCell();
        return;
      }
      if (restore && restore.isConnected && !restore.disabled) {
        try { restore.focus({ preventScroll: true }); } catch { /* ignore */ }
        return;
      }
      if (canEditNow()) focusSelectedCell();
    });
  }

  // ------------------------------------------------------------------ update
  function update(nextRoom) {
    if (destroyed || !nextRoom || typeof nextRoom !== "object") return;
    const nextView = nextRoom.view && typeof nextRoom.view === "object" ? nextRoom.view : {};
    const model = normalizeModel(nextView, nextRoom);
    const phase = model.phase;
    const roomId = nextRoom.id ?? "";
    const revision = isInt(nextRoom.revision) ? nextRoom.revision : null;
    const reply = typeof nextRoom.last_reply === "string" ? nextRoom.last_reply : "";
    const sameRoom = lastRoomId === roomId;

    // A pending move settles when the room revision advances — including when
    // the server refused it and no public event changed at all.
    const pendingSettled = Boolean(
      sameRoom && awaiting && revision !== null && awaiting.revision !== null
      && revision !== awaiting.revision,
    );
    const revisionChanged = Boolean(
      sameRoom && revision !== null && lastRevision !== null && revision !== lastRevision,
    );
    if (pendingSettled) {
      awaiting = null;
      submitting = false;
    }

    const previousBoardKey = currentModel ? `${currentModel.size}:${currentModel.puzzle.join("")}` : "";
    const nextBoardKey = `${model.size}:${model.puzzle.join("")}`;
    const eventChanged = !sameRoom || !currentModel
      || model.lastEvent.seq !== lastEventSeq || model.status !== lastStatus;
    const phaseChanged = !sameRoom || phase !== lastPhase;
    const stateChanged = eventChanged || phaseChanged;

    // A rejected / no-op action advances the room revision and replaces
    // last_reply but leaves the public event untouched.  Mirror the server's
    // explanation in the feedback line.  `pendingSettled` / `revisionChanged`
    // are checked independently of `lastReplyText` so that submitting the
    // *same* refused move twice in a row still shows its reason (the reply is
    // byte-identical to the previous one, yet it is a fresh answer).
    if (stateChanged) {
      localNote = "";
    } else if (reply && (pendingSettled || revisionChanged || reply !== lastReplyText)) {
      localNote = reply;
    }

    if (!sameRoom) {
      selected = null;
      lastHintKey = "";
      timerBase = null;
      timerText = "";
    }

    const hintKey = model.hint ? `${model.hint.row}:${model.hint.col}:${model.hint.value}` : "";
    if (nextBoardKey !== previousBoardKey) {
      selected = model.hint ? model.hint.row * model.size + model.hint.col : firstEmptyIndex(model);
      lastHintKey = hintKey;
    } else if (eventChanged && model.lastEvent.type === "reset") {
      selected = firstEmptyIndex(model);
      lastHintKey = hintKey;
    } else if (hintKey && hintKey !== lastHintKey) {
      selected = model.hint.row * model.size + model.hint.col;
      lastHintKey = hintKey;
    } else if (!isInt(selected) || selected < 0 || selected >= model.total) {
      selected = firstEmptyIndex(model);
    }
    if (!hintKey) lastHintKey = "";

    lastRoomId = roomId;
    lastRevision = revision === null ? lastRevision : revision;
    lastReplyText = reply;
    lastEventSeq = model.lastEvent.seq;
    lastStatus = model.status;
    lastPhase = phase;
    boardKey = nextBoardKey;
    currentRoom = nextRoom;
    currentModel = model;
    calibrateTimer(model);
    paint();
  }

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    clearInterval(ticker);
    controller.abort();
    awaiting = null;
    submitting = false;
    currentRoom = null;
    currentModel = null;
    cellEls = [];
    padButtons = [];
    timerBase = null;
    rootEl.remove();
  }

  const ticker = setInterval(() => {
    if (destroyed || !currentModel) return;
    paintClock();
  }, 250);

  // Initial paint, then let the caller drive with room snapshots.
  update(room);

  return { update, destroy };
}

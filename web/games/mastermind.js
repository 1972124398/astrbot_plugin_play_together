// 猜珠 (Mastermind) renderer — 4 slots × 6 beads, 8 guesses, black/white pegs.
//
// The server stays authoritative: this module only draws the allowlisted
// `room.view`, keeps a local draft of the current row and sends
// `api.move(JSON.stringify({ action: "submit", colors: [...] }))`.  The shared
// room shell owns the "更多" menu (位置提示 / 暂停 / 结束本局) and the result
// bar's "再来一局"; this renderer deliberately adds none of those buttons.
//
// Visual theme: a warm ivory paper cabin with a lacquered plum-velvet jewel
// tray.  Six beads are distinguished by colour *and* engraved symbol *and*
// name (♥ 绯红, ▲ 琥珀, ★ 蜜黄, ◆ 翠绿, ● 湖蓝, ■ 紫晶) so the palette is
// colour-blind friendly.  Feedback rows use black lacquer pegs / ivory pearl
// pegs plus explicit "黑 n / 白 n" counts and a full aria-label sentence.
import { button, el } from "../ui.js";

const SLOTS = 4;
const COLORS = 6;
const MAX_GUESSES = 8;
const MAX_HINTS = 2;
const SEND_TIMEOUT_MS = 15000;

const PALETTE = [
  { id: 0, name: "绯红", symbol: "♥" },
  { id: 1, name: "琥珀", symbol: "▲" },
  { id: 2, name: "蜜黄", symbol: "★" },
  { id: 3, name: "翠绿", symbol: "◆" },
  { id: 4, name: "湖蓝", symbol: "●" },
  { id: 5, name: "紫晶", symbol: "■" },
];

const DEFAULT_HELP = "点彩珠填色；满 4 颗后按“提交”或 Enter。再点已填的槽可以撤回那一颗。";
const PAUSED_HELP = "已暂停，回来点“继续游戏”再接着破译。";
const STOPPED_HELP = "本局已收起，答案彩珠已揭晓；本局不计入战绩和最佳。";
const WIN_FALLBACK = "破译成功！想再玩可以点“再来一局”。";
const LOSE_FALLBACK = "八次机会用完啦，想再玩可以点“再来一局”。";
const SPECTATOR_HELP = "旁观中，可以看朋友们破译，但不能替他们摆彩珠。";

let renderSequence = 0;

function isInt(value) {
  return typeof value === "number" && Number.isInteger(value);
}

function clampInt(value, low, high, fallback) {
  if (!isInt(value)) return fallback;
  return Math.min(high, Math.max(low, value));
}

function cleanText(value) {
  return typeof value === "string" ? value.trim() : "";
}

function colorName(color) {
  return PALETTE[color] ? PALETTE[color].name : "彩珠";
}

function colorSymbol(color) {
  return PALETTE[color] ? PALETTE[color].symbol : "?";
}

function colorLabel(color) {
  return `${colorName(color)}${colorSymbol(color)}`;
}

function normalizeColors(raw) {
  if (!Array.isArray(raw) || raw.length !== SLOTS) return null;
  if (!raw.every(value => isInt(value) && value >= 0 && value < COLORS)) return null;
  return raw.slice();
}

function normalizeGuesses(raw) {
  const source = Array.isArray(raw) ? raw : [];
  const guesses = [];
  for (const item of source) {
    if (guesses.length >= MAX_GUESSES) break;
    if (!item || typeof item !== "object") continue;
    const colors = normalizeColors(item.colors);
    if (!colors) continue;
    const exact = clampInt(item.exact, 0, SLOTS, 0);
    let misplaced = clampInt(item.misplaced, 0, SLOTS, 0);
    if (exact + misplaced > SLOTS) misplaced = Math.max(0, SLOTS - exact);
    guesses.push({ colors, exact, misplaced });
  }
  return guesses;
}

function normalizeRevealed(raw) {
  const source = Array.isArray(raw) ? raw : [];
  const revealed = [];
  const seen = new Set();
  for (const item of source) {
    if (revealed.length >= MAX_HINTS) break;
    if (!item || typeof item !== "object") continue;
    const index = item.index;
    const color = item.color;
    if (!isInt(index) || index < 0 || index >= SLOTS) continue;
    if (!isInt(color) || color < 0 || color >= COLORS) continue;
    if (seen.has(index)) continue;
    seen.add(index);
    revealed.push({ index, color });
  }
  revealed.sort((a, b) => a.index - b.index);
  return revealed;
}

function summarize(room) {
  const view = room && typeof room.view === "object" && room.view ? room.view : {};
  const phase = room && typeof room.phase === "string" ? room.phase : "playing";
  const guesses = normalizeGuesses(view.guesses);
  const answer = normalizeColors(view.answer);
  let revealed = normalizeRevealed(view.revealed);
  if (answer) revealed = revealed.map(item => ({ index: item.index, color: answer[item.index] }));
  const attempts = clampInt(view.attempts, 0, MAX_GUESSES, guesses.length);
  const hintsUsed = clampInt(view.hints_used, 0, MAX_HINTS, revealed.length);
  const status = cleanText(view.status);
  const finished = phase === "finished" || view.finished === true
    || status === "won" || status === "lost" || status === "stopped";
  let outcome = cleanText(view.outcome) || cleanText(room && room.outcome);
  if (!outcome && finished) {
    outcome = status === "won" ? "puzzle_win" : status === "lost" ? "puzzle_over"
      : status === "stopped" ? "stopped" : "";
  }
  const won = finished && outcome === "puzzle_win";
  const lost = finished && outcome === "puzzle_over";
  const stopped = finished && outcome === "stopped";
  const best = isInt(view.best_attempts) && view.best_attempts >= 1 && view.best_attempts <= MAX_GUESSES
    ? view.best_attempts : null;
  const newBest = view.new_best_attempts === true && won && best === attempts && hintsUsed === 0;
  const revealedByIndex = new Map(revealed.map(item => [item.index, item.color]));
  return {
    view, phase, guesses, answer, revealed, revealedByIndex,
    locked: new Set(revealed.map(item => item.index)),
    attempts, left: Math.max(0, MAX_GUESSES - attempts),
    hintsUsed, hintsLeft: Math.max(0, MAX_HINTS - hintsUsed),
    status, outcome, finished, won, lost, stopped, best, newBest,
    paused: phase === "paused" && !finished,
    spectator: Boolean(room && room.spectator),
    busy: Boolean(room && room.busy),
  };
}

function feedbackLabel(exact, misplaced, attempt) {
  const prefix = attempt ? `第 ${attempt} 次猜测：` : "";
  const tail = exact === SLOTS ? "，全部猜中" : "";
  return `${prefix}${exact} 个位置正确，${misplaced} 个颜色正确但位置不对${tail}`;
}

function feedbackTitle(exact, misplaced) {
  return `${exact} 个位置和颜色都对，${misplaced} 个颜色对但位置不对`;
}

// A luscious bead: colour + shine are CSS, the symbol is real text so it
// survives high-contrast modes, greyscale printing and colour-blind eyes.
function makeBead(color, extraClass = "") {
  const node = el("span", `mastermind-bead ${extraClass}`.trim());
  // Beads use data-bead, not data-color, so that the QA selectors
  // `.mastermind-palette [data-color="n"]` and `.mastermind-slot[data-index]`
  // match exactly one interactive control (the palette key / slot button).
  node.dataset.bead = String(color);
  const symbol = el("span", "mastermind-bead-symbol", colorSymbol(color));
  symbol.setAttribute("aria-hidden", "true");
  node.append(symbol);
  return node;
}

function makePeg(kind) {
  const peg = el("i", `mastermind-peg is-${kind}`);
  peg.setAttribute("aria-hidden", "true");
  return peg;
}

export function render(root, room, api) {
  const uid = ++renderSequence;
  const titleId = `mm-history-title-${uid}`;
  const helpId = `mm-help-${uid}`;

  // ------------------------------------------------------------------ stage
  const stage = el("section", "mastermind");
  stage.setAttribute("role", "region");
  stage.setAttribute("aria-label", "猜珠：四颗彩珠，八次破译");
  stage.setAttribute("aria-describedby", helpId);
  stage.tabIndex = 0;

  const layout = el("div", "mastermind-layout");

  // ------------------------------------------------------------------- head
  const head = el("header", "mastermind-head");
  const heading = el("div", "mastermind-heading");
  const eyebrow = el("p", "mastermind-eyebrow");
  eyebrow.append(
    el("span", "mastermind-eyebrow-cn", "猜珠"),
    el("span", "mastermind-eyebrow-dot", "·"),
    el("span", "mastermind-eyebrow-en", "MASTERMIND"),
  );
  const titleRow = el("div", "mastermind-title-row");
  const title = el("h2", "mastermind-title", "四颗彩珠，八次破译");
  const charms = el("span", "mastermind-charms");
  charms.setAttribute("aria-hidden", "true");
  for (const color of [0, 2, 4, 5]) charms.append(makeBead(color, "mastermind-bead-charm"));
  titleRow.append(title, charms);
  const ruleLine = el("p", "mastermind-rule", "黑豆 = 颜色和位置都对 · 白豆 = 颜色对但位置不对 · 重复颜色按两边数量取小计");
  heading.append(eyebrow, titleRow, ruleLine);

  const stats = el("div", "mastermind-stats");
  stats.setAttribute("role", "group");
  stats.setAttribute("aria-label", "本局数据");
  function makeStat(key, label, value, unit, title) {
    const box = el("div", `mastermind-stat mastermind-stat-${key}`);
    if (title) box.title = title;
    const labelNode = el("span", "mastermind-stat-label", label);
    const line = el("span", "mastermind-stat-line");
    const valueNode = el("strong", "mastermind-stat-value", value);
    const unitNode = el("span", "mastermind-stat-unit", unit);
    line.append(valueNode, unitNode);
    box.append(labelNode, line);
    stats.append(box);
    return { box, valueNode, unitNode };
  }
  const attemptsStat = makeStat("attempts", "已猜", "0", `/ ${MAX_GUESSES}`, "本局已经提交的猜测次数");
  const leftStat = makeStat("left", "剩余", String(MAX_GUESSES), "次", "本局还剩多少次猜测机会");
  const hintsStat = makeStat("hints", "提示", String(MAX_HINTS), `/ ${MAX_HINTS}`, "本局还剩多少次位置提示");
  const bestStat = makeStat("best", "最佳", "—", "次", "不用位置提示猜中时的最少猜测次数");
  head.append(heading, stats);

  // ------------------------------------------------------------------- body
  const body = el("div", "mastermind-body");

  // ------------------------------------------------------------------- play
  const play = el("section", "mastermind-play");
  play.setAttribute("aria-label", "当前猜测");

  const statusBox = el("p", "mastermind-status");
  statusBox.setAttribute("role", "status");
  statusBox.setAttribute("aria-live", "polite");
  statusBox.setAttribute("aria-atomic", "true");

  // Only revealed on very short stages (party bar + wrapped shell heading at
  // 320×568), where the four ledger cards would otherwise crowd out the board.
  const compactStats = el("p", "mastermind-compact-stats");
  compactStats.setAttribute("aria-hidden", "true");

  const slots = el("div", "mastermind-slots");
  slots.setAttribute("role", "group");
  slots.setAttribute("aria-label", "当前猜测的四个位置；点击空槽可以选中，点击已填的槽可以撤回");
  const slotButtons = [];
  for (let index = 0; index < SLOTS; index += 1) {
    const slot = button("", "mastermind-slot");
    slot.dataset.index = String(index);
    slot.dataset.position = String(index + 1);
    slot.dataset.state = "empty";
    slot.dataset.color = "";
    slot.setAttribute("aria-label", `第 ${index + 1} 位：空`);
    slot.addEventListener("click", () => onSlotClick(index));
    slots.append(slot);
    slotButtons.push(slot);
  }

  const hintNote = el("p", "mastermind-hint-note");
  hintNote.hidden = true;
  hintNote.setAttribute("role", "note");

  const guessControls = el("div", "mastermind-guess-controls");

  const palette = el("div", "mastermind-palette");
  palette.setAttribute("role", "group");
  palette.setAttribute("aria-label", "六种彩珠：选一颗放进当前槽");
  const paletteKeys = [];
  for (const item of PALETTE) {
    const key = button("", "mastermind-palette-key");
    key.dataset.color = String(item.id);
    key.setAttribute("aria-label", `选择${item.name}（${item.symbol}）`);
    key.title = `${item.name} ${item.symbol} — 放进当前槽`;
    key.append(makeBead(item.id, "mastermind-bead-palette"), el("span", "mastermind-palette-name", item.name));
    key.addEventListener("click", () => placeColor(item.id));
    palette.append(key);
    paletteKeys.push(key);
  }

  const actions = el("div", "mastermind-actions");
  const backspaceBtn = button("撤销", "mastermind-backspace");
  backspaceBtn.setAttribute("aria-label", "撤销最后填入的一颗彩珠");
  backspaceBtn.title = "撤回最后放进去的一颗（Backspace）";
  backspaceBtn.addEventListener("click", () => backspace());
  const clearBtn = button("清空", "mastermind-clear");
  clearBtn.setAttribute("aria-label", "清空当前这一行猜测，保留提示揭示的彩珠");
  clearBtn.title = "清空这一行（C）";
  clearBtn.addEventListener("click", () => clearDraft());
  const submitBtn = button("提交", "mastermind-submit");
  submitBtn.setAttribute("aria-label", "提交这一行彩珠猜测");
  submitBtn.title = "提交猜测（Enter）";
  submitBtn.addEventListener("click", () => submitGuess());
  actions.append(backspaceBtn, clearBtn, submitBtn);

  guessControls.append(palette, actions);

  const messages = el("div", "mastermind-messages");
  const messageBox = el("p", "mastermind-message");
  messageBox.setAttribute("role", "status");
  messageBox.setAttribute("aria-live", "polite");
  messageBox.setAttribute("aria-atomic", "true");
  const errorBox = el("p", "mastermind-error");
  errorBox.hidden = true;
  errorBox.setAttribute("role", "alert");
  errorBox.setAttribute("aria-live", "assertive");
  errorBox.setAttribute("aria-atomic", "true");
  messages.append(messageBox, errorBox);

  const legend = el("div", "mastermind-legend");
  legend.setAttribute("role", "note");
  legend.setAttribute("aria-label", "反馈图例：黑豆表示位置和颜色都对，白豆表示颜色对但位置不对，金环星标表示位置提示揭示的彩珠");
  const legendBlack = el("span", "mastermind-legend-item");
  legendBlack.append(makePeg("black"), el("span", "mastermind-legend-text", "位置和颜色都对"));
  const legendWhite = el("span", "mastermind-legend-item");
  legendWhite.append(makePeg("white"), el("span", "mastermind-legend-text", "颜色对，位置不对"));
  const legendHint = el("span", "mastermind-legend-item is-hint");
  legendHint.append(el("span", "mastermind-legend-star", "✦"), el("span", "mastermind-legend-text", "提示揭示"));
  legend.append(legendBlack, legendWhite, legendHint);

  const help = el("p", "mastermind-help");
  help.id = helpId;
  help.textContent = "数字键 1–6 填色 · Enter 提交 · Backspace 撤回最后一位 · C 清空 · 方向键切换槽位。";

  play.append(statusBox, compactStats, slots, hintNote, guessControls, messages, legend, help);

  // ---------------------------------------------------------------- history
  const historyPanel = el("section", "mastermind-history-panel");
  historyPanel.setAttribute("aria-labelledby", titleId);
  const historyHead = el("div", "mastermind-history-head");
  const historyTitle = el("h3", "mastermind-history-title", "破译手记");
  historyTitle.id = titleId;
  const historyCount = el("span", "mastermind-history-count", `0 / ${MAX_GUESSES}`);
  historyHead.append(historyTitle, historyCount);
  const historyBox = el("div", "mastermind-history");
  const emptyNote = el("p", "mastermind-history-empty", "手记还空着。每提交一行，这里会留下彩珠和黑白豆的线索；用过的位置提示也会记在这里。");
  const rowsList = el("ol", "mastermind-rows");
  rowsList.setAttribute("role", "log");
  rowsList.setAttribute("aria-label", "已提交的猜测与提示");
  rowsList.setAttribute("aria-live", "off");
  historyBox.append(emptyNote, rowsList);
  historyPanel.append(historyHead, historyBox);

  body.append(play, historyPanel);
  layout.append(head, body);
  stage.append(layout);
  root.append(stage);

  // ------------------------------------------------------------------ state
  let destroyed = false;
  let currentRoom = null;
  let lastRoomId = "";
  let lastRevision = null;
  let lastReply = "";
  let pending = null; // { roomId, revision, colors, timer }
  let draft = [null, null, null, null];
  let activeIndex = 0;
  let localError = "";
  let serverError = "";
  let notice = "";
  let freshRow = -1;
  let freshTimer = 0;

  function clearFreshTimer() {
    if (freshTimer) {
      clearTimeout(freshTimer);
      freshTimer = 0;
    }
  }

  function clearPending() {
    if (!pending) return;
    if (pending.timer) clearTimeout(pending.timer);
    pending = null;
  }

  function currentState() {
    return summarize(currentRoom);
  }

  function canEdit() {
    if (destroyed || !currentRoom || pending) return false;
    const state = currentState();
    return state.phase === "playing" && !state.finished && !state.spectator && !state.paused;
  }

  function resetDraftFor(state, { preserveRevealed = true } = {}) {
    draft = [null, null, null, null];
    if (preserveRevealed) {
      for (const item of state.revealed) draft[item.index] = item.color;
    }
    const editable = editableIndexes(state);
    activeIndex = editable.length ? editable[0] : null;
  }

  function syncRevealed(state) {
    for (const item of state.revealed) {
      if (draft[item.index] !== item.color) draft[item.index] = item.color;
    }
    if (activeIndex !== null && !editableIndexes(state).includes(activeIndex)) {
      const editable = editableIndexes(state);
      activeIndex = editable.length ? editable[0] : null;
    }
  }

  function editableIndexes(state) {
    return [0, 1, 2, 3].filter(index => !state.locked.has(index));
  }

  function clearTransient() {
    localError = "";
    serverError = "";
    notice = "";
  }

  function focusStage() {
    try {
      stage.focus({ preventScroll: true });
    } catch {
      /* older engines: focusing without options is fine */
    }
  }

  function failPending(message) {
    if (!pending || destroyed) return;
    clearPending();
    localError = message;
    serverError = "";
    paint();
  }

  // -------------------------------------------------------------- draft moves
  function placeColor(color) {
    if (destroyed || !canEdit()) return;
    const state = currentState();
    const editable = editableIndexes(state);
    if (!editable.length) return;
    if (activeIndex === null || !editable.includes(activeIndex)) activeIndex = editable[0];
    draft[activeIndex] = color;
    // Next: first empty slot to the right, otherwise the first empty slot,
    // otherwise keep the last editable slot (so a full row can be corrected
    // by simply picking another bead — it replaces the last editable slot).
    let next = null;
    for (const index of editable) {
      if (index > activeIndex && draft[index] === null) { next = index; break; }
    }
    if (next === null) {
      for (const index of editable) {
        if (draft[index] === null) { next = index; break; }
      }
    }
    activeIndex = next === null ? editable[editable.length - 1] : next;
    clearTransient();
    paint();
  }

  function onSlotClick(index) {
    if (destroyed || !canEdit()) return;
    const state = currentState();
    if (state.locked.has(index)) return;
    if (draft[index] !== null) {
      // A filled slot is a one-click undo for that bead; it also becomes the
      // active target so the next palette click can refill it immediately.
      draft[index] = null;
    }
    activeIndex = index;
    clearTransient();
    paint();
  }

  function backspace() {
    if (destroyed || !canEdit()) return;
    const state = currentState();
    const editable = editableIndexes(state);
    let target = null;
    for (let position = editable.length - 1; position >= 0; position -= 1) {
      const index = editable[position];
      if (draft[index] !== null) { target = index; break; }
    }
    clearTransient();
    if (target === null) {
      notice = "当前猜测还是空的：点一颗彩珠或按数字键 1–6 就能放进去。";
      paint();
      return;
    }
    draft[target] = null;
    activeIndex = target;
    paint();
  }

  function clearDraft() {
    if (destroyed || !canEdit()) return;
    const state = currentState();
    for (const index of editableIndexes(state)) draft[index] = null;
    const editable = editableIndexes(state);
    activeIndex = editable.length ? editable[0] : null;
    clearTransient();
    paint();
  }

  function moveActive(delta) {
    if (destroyed || !canEdit()) return;
    const state = currentState();
    const editable = editableIndexes(state);
    if (!editable.length) return;
    let position = editable.indexOf(activeIndex);
    if (position < 0) position = 0;
    activeIndex = editable[(position + delta + editable.length) % editable.length];
    clearTransient();
    paint();
  }

  // ------------------------------------------------------------------ submit
  function submitGuess() {
    if (destroyed || !currentRoom || pending || !canEdit()) return;
    const state = currentState();
    syncRevealed(state);
    const missing = [];
    for (let index = 0; index < SLOTS; index += 1) {
      if (!isInt(draft[index])) missing.push(index + 1);
    }
    if (missing.length) {
      localError = `还差 ${missing.length} 位：第 ${missing.join("、")} 位还没有彩珠。补齐 4 颗再提交。`;
      serverError = "";
      notice = "";
      paint();
      return;
    }
    const colors = draft.slice();
    if (!colors.every(value => isInt(value) && value >= 0 && value < COLORS)) {
      localError = "当前这一行彩珠有点问题，点“清空”重新摆一次吧。";
      serverError = "";
      paint();
      return;
    }
    const duplicate = state.guesses.some(guess => guess.colors.every((value, index) => value === colors[index]));
    if (duplicate) {
      localError = `这一行（${colors.map(colorLabel).join("、")}）已经猜过了，换一种排列再提交；这次不计次数。`;
      serverError = "";
      notice = "";
      paint();
      return;
    }
    localError = "";
    serverError = "";
    notice = "";
    const roomId = typeof currentRoom.id === "string" ? currentRoom.id : "";
    pending = {
      roomId,
      revision: isInt(currentRoom.revision) ? currentRoom.revision : null,
      colors,
      timer: setTimeout(() => {
        if (destroyed || !pending) return;
        pending = null;
        localError = "等了一会儿还没收到回应，可以再点一次“提交”试试。";
        paint();
      }, SEND_TIMEOUT_MS),
    };
    paint();
    let result;
    try {
      result = typeof api?.move === "function"
        ? api.move(JSON.stringify({ action: "submit", colors }))
        : false;
    } catch {
      failPending("这一步没有发出去，请再试一次。");
      return;
    }
    Promise.resolve(result).then(ok => {
      if (destroyed || pending === null) return;
      if (ok === false) failPending("这一步没有发出去，检查一下连接再试一次。");
    }).catch(() => {
      if (destroyed || pending === null) return;
      failPending("这一步没有发出去，检查一下连接再试一次。");
    });
  }

  // ---------------------------------------------------------------- painting
  function paint() {
    if (destroyed || !currentRoom) return;
    const state = summarize(currentRoom);
    syncRevealed(state);
    const busy = Boolean(pending);
    const interactive = state.phase === "playing" && !state.finished && !state.spectator
      && !state.paused && !busy;
    const left = state.left;
    const showAnswer = state.finished && state.answer !== null;
    const wasFilled = draft.every(value => isInt(value));
    const activeColor = interactive && activeIndex !== null ? draft[activeIndex] : null;

    stage.dataset.state = state.won ? "won" : state.lost ? "lost" : state.stopped ? "stopped"
      : state.finished ? "finished" : state.paused ? "paused" : busy ? "busy"
        : state.spectator ? "spectator" : "playing";
    stage.dataset.phase = state.finished ? "finished" : state.phase;
    stage.dataset.spectator = String(state.spectator);
    stage.dataset.attempts = String(state.attempts);
    stage.dataset.hintsUsed = String(state.hintsUsed);
    stage.classList.toggle("is-won", state.won);
    stage.classList.toggle("is-lost", state.lost);
    stage.classList.toggle("is-stopped", state.stopped);
    stage.classList.toggle("is-finished", state.finished);
    stage.classList.toggle("is-paused", state.paused);
    stage.classList.toggle("is-busy", busy);
    stage.classList.toggle("is-new-best", state.newBest);
    stage.setAttribute("aria-busy", String(busy));

    // ---- status line
    let statusText;
    if (state.won) {
      statusText = `已猜中 · 第 ${state.attempts} 次破译成功${state.newBest ? " · 新纪录" : ""}`;
    } else if (state.lost) {
      statusText = "八次机会用完 · 本局结束";
    } else if (state.stopped) {
      statusText = "本局已收起来 · 不计战绩";
    } else if (state.finished) {
      statusText = "本局已结束";
    } else if (state.paused) {
      statusText = "已暂停 · 回来再接着破译";
    } else if (state.spectator) {
      statusText = `旁观中 · 朋友们已猜 ${state.attempts} 次 · 还剩 ${left} 次机会`;
    } else if (busy) {
      statusText = `正在核对第 ${Math.min(state.attempts + 1, MAX_GUESSES)} 次猜测…`;
    } else {
      statusText = `第 ${Math.min(state.attempts + 1, MAX_GUESSES)} 次猜测 · 还剩 ${left} 次机会`;
    }
    if (statusBox.textContent !== statusText) statusBox.textContent = statusText;
    statusBox.dataset.tone = state.won ? "win" : state.lost ? "lose" : state.stopped ? "stop"
      : state.finished ? "done" : busy ? "busy" : "info";
    statusBox.dataset.result = state.won ? "won" : state.lost ? "lost" : state.stopped ? "stopped" : "";
    compactStats.textContent = state.finished
      ? `已猜 ${state.attempts}/${MAX_GUESSES} · 提示 ${state.hintsUsed}/${MAX_HINTS} · 最佳 ${state.best !== null ? state.best : "—"}`
      : `已猜 ${state.attempts}/${MAX_GUESSES} · 剩 ${left} 次 · 提示 ${state.hintsLeft}/${MAX_HINTS} · 最佳 ${state.best !== null ? state.best : "—"}`;

    // ---- stats
    attemptsStat.valueNode.textContent = String(state.attempts);
    leftStat.valueNode.textContent = String(left);
    hintsStat.valueNode.textContent = String(state.hintsLeft);
    bestStat.valueNode.textContent = state.best !== null ? String(state.best) : "—";
    bestStat.unitNode.textContent = state.best !== null ? "次" : "";
    attemptsStat.box.classList.toggle("is-done", state.attempts >= MAX_GUESSES);
    leftStat.box.classList.toggle("is-low", left <= 2 && !state.finished && !state.spectator);
    hintsStat.box.classList.toggle("is-empty", state.hintsLeft === 0);
    bestStat.box.classList.toggle("is-record", state.newBest);
    attemptsStat.box.title = `已猜 ${state.attempts} 次 / 最多 ${MAX_GUESSES} 次`;
    leftStat.box.title = `还剩 ${left} 次猜测机会`;
    hintsStat.box.title = `还剩 ${state.hintsLeft} 次位置提示`;

    // ---- slots (current guess, revealed hints, or the answer once finished)
    slotButtons.forEach((slot, index) => {
      const revealedColor = state.revealedByIndex.has(index) ? state.revealedByIndex.get(index) : null;
      const locked = state.locked.has(index);
      let color = null;
      let kind = "empty";
      if (state.finished) {
        if (showAnswer) {
          color = state.answer[index];
          kind = "answer";
        } else if (revealedColor !== null) {
          color = revealedColor;
          kind = "revealed";
        }
      } else if (isInt(draft[index])) {
        color = draft[index];
        kind = locked && revealedColor === color ? "revealed" : "draft";
      } else if (revealedColor !== null) {
        color = revealedColor;
        kind = "revealed";
      }
      const isActive = interactive && !locked && activeIndex === index;
      slot.disabled = !interactive || locked;
      // The shared shell re-derives button.disabled from dataset.gameDisabled
      // on every availability sync; mirror our own lock state for it.
      if (slot.disabled) slot.dataset.gameDisabled = "true";
      else delete slot.dataset.gameDisabled;
      slot.dataset.state = kind;
      slot.dataset.color = color === null ? "" : String(color);
      slot.dataset.revealed = String(kind === "revealed");
      slot.classList.toggle("is-filled", color !== null);
      slot.classList.toggle("is-empty", color === null);
      slot.classList.toggle("is-active", isActive);
      slot.classList.toggle("is-revealed", kind === "revealed");
      slot.classList.toggle("is-answer", kind === "answer");
      slot.classList.toggle("is-locked", locked && !state.finished);

      let label;
      if (kind === "answer") label = `答案第 ${index + 1} 位：${colorLabel(color)}`;
      else if (kind === "revealed") label = `第 ${index + 1} 位：已由提示揭示，${colorLabel(color)}`;
      else if (kind === "draft") label = `第 ${index + 1} 位：${colorLabel(color)}，点击可以撤回`;
      else label = interactive ? `第 ${index + 1} 位：空，点击选中这一位` : `第 ${index + 1} 位：空`;
      slot.setAttribute("aria-label", label);
      slot.title = kind === "revealed" ? "这一位由位置提示揭示并锁定，不能修改"
        : kind === "answer" ? "本局答案" : kind === "draft" ? "点击撤回这一颗" : "";

      const children = [el("span", "mastermind-slot-index", String(index + 1))];
      if (color === null) {
        children.push(el("span", "mastermind-slot-hollow"));
      } else {
        children.push(makeBead(color, "mastermind-bead-slot"));
      }
      if (kind === "revealed") {
        const badge = el("span", "mastermind-revealed", "✦");
        badge.setAttribute("aria-hidden", "true");
        children.push(badge);
      }
      slot.replaceChildren(...children);
    });

    // ---- palette + action buttons
    stage.classList.toggle("is-ready", interactive && wasFilled);
    paletteKeys.forEach((key, color) => {
      key.disabled = !interactive;
      if (interactive) delete key.dataset.gameDisabled;
      else key.dataset.gameDisabled = "true";
      const pressed = activeColor === color;
      key.setAttribute("aria-pressed", String(pressed));
      key.classList.toggle("is-pressed", pressed);
    });
    backspaceBtn.disabled = !interactive;
    clearBtn.disabled = !interactive;
    submitBtn.disabled = !interactive;
    for (const node of [backspaceBtn, clearBtn, submitBtn]) {
      if (interactive) delete node.dataset.gameDisabled;
      else node.dataset.gameDisabled = "true";
    }
    submitBtn.textContent = busy ? "核对中…" : "提交";
    submitBtn.classList.toggle("is-ready", interactive && wasFilled);
    submitBtn.classList.toggle("is-busy", busy);
    guessControls.hidden = state.finished;

    // ---- hint note
    const showHintNote = state.hintsUsed > 0 && !state.finished;
    hintNote.hidden = !showHintNote;
    if (showHintNote) {
      hintNote.textContent = `已用 ${state.hintsUsed} 次位置提示 · 猜中也不计最佳`;
    } else {
      hintNote.textContent = "";
    }

    // ---- messages
    const errorText = localError || serverError;
    let messageText = "";
    if (!errorText) {
      if (state.finished) {
        if (state.won) {
          if (state.newBest) messageText = `第 ${state.attempts} 次破译成功！新的最佳纪录：${state.best} 次。`;
          else if (state.hintsUsed > 0) {
            messageText = `第 ${state.attempts} 次破译成功。本局用过 ${state.hintsUsed} 次位置提示，不计入最佳`
              + (state.best !== null ? `（最佳仍是 ${state.best} 次）。` : "。");
          } else if (state.best !== null) messageText = `第 ${state.attempts} 次破译成功。最佳纪录仍是 ${state.best} 次。`;
          else messageText = WIN_FALLBACK;
        } else if (state.lost) {
          messageText = state.answer !== null
            ? `八次机会用完，答案彩珠已揭晓。${state.best !== null ? `最佳纪录仍是 ${state.best} 次。` : "下次不用提示猜中就能留下纪录。"}`
            : LOSE_FALLBACK;
        } else if (state.stopped) {
          messageText = STOPPED_HELP;
        } else {
          messageText = "本局已结束。";
        }
      } else if (state.spectator) {
        messageText = SPECTATOR_HELP;
      } else if (state.paused) {
        messageText = PAUSED_HELP;
      } else if (busy) {
        messageText = `正在核对第 ${Math.min(state.attempts + 1, MAX_GUESSES)} 次猜测…`;
      } else if (notice) {
        messageText = notice;
      } else {
        messageText = DEFAULT_HELP;
      }
    }
    errorBox.hidden = !errorText;
    errorBox.textContent = errorText;
    messageBox.hidden = Boolean(errorText) || !messageText;
    messageBox.textContent = messageText;
    messageBox.dataset.tone = state.finished ? (state.won ? "win" : state.lost ? "lose" : "stop")
      : state.paused ? "paused" : state.spectator ? "spectator" : notice ? "notice" : "info";
    stage.classList.toggle("has-error", Boolean(errorText));

    // ---- history (hint rows first, then guesses in submission order)
    const items = [];
    for (const item of state.revealed) {
      const row = el("li", "mastermind-hint-row");
      row.setAttribute("role", "note");
      row.setAttribute("aria-label", `位置提示：第 ${item.index + 1} 位是${colorLabel(item.color)}`);
      row.dataset.index = String(item.index);
      row.dataset.color = String(item.color);
      const mark = el("span", "mastermind-hint-mark", "✦");
      mark.setAttribute("aria-hidden", "true");
      const copy = el("span", "mastermind-hint-copy");
      copy.setAttribute("aria-hidden", "true");
      copy.append(
        el("span", "mastermind-hint-title", "位置提示"),
        el("span", "mastermind-hint-where", `第 ${item.index + 1} 位`),
        makeBead(item.color, "mastermind-bead-hint"),
        el("span", "mastermind-hint-name", colorLabel(item.color)),
        el("span", "mastermind-hint-tag", "猜中不计最佳"),
      );
      row.append(mark, copy);
      items.push(row);
    }
    state.guesses.forEach((guess, index) => {
      const row = el("li", "mastermind-row");
      row.setAttribute("role", "listitem");
      row.dataset.attempt = String(index + 1);
      row.dataset.exact = String(guess.exact);
      row.dataset.misplaced = String(guess.misplaced);
      row.classList.toggle("is-new", index === freshRow);
      row.classList.toggle("is-perfect", guess.exact === SLOTS);
      const order = el("span", "mastermind-row-index", String(index + 1).padStart(2, "0"));
      order.setAttribute("aria-hidden", "true");
      const beads = el("span", "mastermind-row-beads");
      beads.setAttribute("role", "img");
      beads.setAttribute("aria-label", `彩珠：${guess.colors.map(colorName).join("、")}`);
      for (const color of guess.colors) beads.append(makeBead(color, "mastermind-bead-row"));
      const fb = el("span", "mastermind-feedback");
      fb.dataset.exact = String(guess.exact);
      fb.dataset.misplaced = String(guess.misplaced);
      fb.setAttribute("role", "img");
      fb.setAttribute("aria-label", feedbackLabel(guess.exact, guess.misplaced, index + 1));
      fb.title = feedbackTitle(guess.exact, guess.misplaced);
      const pegs = el("span", "mastermind-pegs");
      pegs.setAttribute("aria-hidden", "true");
      for (let peg = 0; peg < SLOTS; peg += 1) {
        if (peg < guess.exact) pegs.append(makePeg("black"));
        else if (peg < guess.exact + guess.misplaced) pegs.append(makePeg("white"));
        else pegs.append(makePeg("empty"));
      }
      const counts = el("span", "mastermind-counts");
      counts.setAttribute("aria-hidden", "true");
      const blackCount = el("span", "mastermind-count is-black");
      blackCount.append(el("span", "mastermind-count-text", `黑 ${guess.exact}`));
      const whiteCount = el("span", "mastermind-count is-white");
      whiteCount.append(el("span", "mastermind-count-text", `白 ${guess.misplaced}`));
      counts.append(blackCount, whiteCount);
      fb.append(pegs, counts);
      row.append(order, beads, fb);
      items.push(row);
    });
    rowsList.replaceChildren(...items);
    emptyNote.hidden = items.length > 0;
    rowsList.hidden = items.length === 0;
    historyCount.textContent = `${state.attempts} / ${MAX_GUESSES}`;
    historyPanel.dataset.count = String(state.attempts);
  }

  // ------------------------------------------------------------------ update
  function update(nextRoom) {
    if (destroyed || !nextRoom || typeof nextRoom !== "object") return;
    const nextId = typeof nextRoom.id === "string" ? nextRoom.id : "";
    const revision = isInt(nextRoom.revision) ? nextRoom.revision : null;
    const prev = currentRoom ? summarize(currentRoom) : null;
    const next = summarize(nextRoom);
    const reply = cleanText(nextRoom.last_reply);
    const replyChanged = reply !== "" && reply !== lastReply;
    const sameRoom = Boolean(prev) && lastRoomId === nextId;
    const advanced = !sameRoom || revision === null || lastRevision === null || revision !== lastRevision;
    const hadPending = Boolean(pending);
    const hadFocusInside = stage.contains(document.activeElement)
      || (document.activeElement && document.activeElement !== document.body && stage.contains(document.activeElement));
    const newAttempt = Boolean(prev) && sameRoom
      && (next.attempts > prev.attempts || next.guesses.length > prev.guesses.length);
    const hintGrew = Boolean(prev) && sameRoom
      && (next.hintsUsed > prev.hintsUsed || next.revealed.length > prev.revealed.length);

    // Ignore a late projection older than the one already painted.
    if (sameRoom && revision !== null && lastRevision !== null && revision < lastRevision) return;

    if (!sameRoom && prev) {
      // A brand new room (again / switch): never carry a draft or stale error.
      clearPending();
      clearFreshTimer();
      clearTransient();
      resetDraftFor(next);
      freshRow = -1;
      lastRevision = null;
      lastReply = "";
    }

    if (newAttempt) {
      // Accepted guess: reset the local row, keep revealed beads, and show the
      // server's summary as a notice (terminal states use the message logic).
      clearTransient();
      resetDraftFor(next);
      clearFreshTimer();
      freshRow = next.guesses.length - 1;
      const fresh = freshRow;
      freshTimer = setTimeout(() => {
        if (destroyed || freshRow !== fresh) return;
        freshRow = -1;
        freshTimer = 0;
        paint();
      }, 1100);
      if (!next.finished) {
        const last = next.guesses[next.guesses.length - 1];
        notice = last
          ? `第 ${next.attempts} 次已记下：位置对 ${last.exact} 个，颜色对但位置错 ${last.misplaced} 个。`
          : "这一行已经记进破译手记，看看黑白豆的线索。";
      }
    } else if (hintGrew) {
      // A positional hint arrived through the shared "更多" menu: light the
      // revealed slot(s), keep the current draft otherwise, and say clearly
      // that a hinted win will not count towards the best record.
      clearTransient();
      for (const item of next.revealed) draft[item.index] = item.color;
      const editable = editableIndexes(next);
      const empty = editable.filter(index => draft[index] === null);
      activeIndex = empty.length ? empty[0] : (editable.length ? editable[editable.length - 1] : null);
      if (!next.finished) {
        const fresh = next.revealed[next.revealed.length - 1];
        notice = fresh
          ? `位置提示已点亮第 ${fresh.index + 1} 位：${colorLabel(fresh.color)}。本局用过提示，即使猜中也不计入最佳。`
          : "位置提示已更新；本局用过提示，猜中也不计入最佳。";
      }
    } else if (hadPending && !next.finished) {
      // The server rejected the submitted row (duplicate / illegal / stale):
      // keep the local draft editable and show the server's reason.
      if (reply) {
        serverError = reply;
        localError = "";
        notice = "";
      }
    } else if (hadPending && next.finished) {
      clearTransient();
    } else if (next.finished && !(prev && prev.finished)) {
      clearTransient();
    } else if (next.finished && !replyChanged) {
      // Terminal snapshots are authoritative; drop any stale local error.
      if (serverError || localError) clearTransient();
    } else if (next.paused && !(prev && prev.paused)) {
      clearTransient();
    } else if (replyChanged && !hadPending && !newAttempt && !hintGrew && !next.finished) {
      // Pause / resume / other shell notices: do not keep an old error.
      clearTransient();
    }

    // The server has answered once the revision (or the reply) moved on.
    if (pending && (advanced || replyChanged || !sameRoom || pending.roomId !== nextId)) {
      clearPending();
    }

    currentRoom = nextRoom;
    lastRoomId = nextId;
    lastRevision = revision === null ? lastRevision : revision;
    lastReply = reply;

    paint();

    if (newAttempt) {
      // Keep the latest row in view inside the scrollable notebook.
      try {
        historyBox.scrollTop = historyBox.scrollHeight;
      } catch {
        /* ignore */
      }
    }

    const interactiveNow = canEdit();
    if (interactiveNow && (hadPending || hintGrew || newAttempt) && !stage.contains(document.activeElement)) {
      // Submitting disabled the focused button for a moment; return keyboard
      // focus to the stage so 1–6 / Enter / Backspace keep working.
      queueMicrotask(() => {
        if (destroyed || !canEdit()) return;
        focusStage();
      });
    } else if (next.finished && !(prev && prev.finished) && hadFocusInside) {
      queueMicrotask(() => {
        if (destroyed) return;
        focusStage();
      });
    }
  }

  function destroy() {
    destroyed = true;
    clearPending();
    clearFreshTimer();
    stage.removeEventListener("keydown", onKeyDown);
    currentRoom = null;
    lastRoomId = "";
    lastRevision = null;
    lastReply = "";
    draft = [null, null, null, null];
    activeIndex = null;
    localError = "";
    serverError = "";
    notice = "";
    freshRow = -1;
  }

  // ------------------------------------------------------------------ events
  function onKeyDown(event) {
    if (destroyed || event.defaultPrevented || event.isComposing) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key === "Enter") {
      // Enter is the game-level "submit" shortcut even while a slot or
      // palette button has focus (Space still activates the focused button).
      event.preventDefault();
      if (!event.repeat) submitGuess();
      return;
    }
    if (!canEdit()) return;
    if (event.key === "Backspace") {
      event.preventDefault();
      backspace();
    } else if (event.key === "c" || event.key === "C") {
      event.preventDefault();
      clearDraft();
    } else if (event.key === "ArrowLeft") {
      event.preventDefault();
      moveActive(-1);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      moveActive(1);
    } else if (event.key.length === 1 && event.key >= "1" && event.key <= "6") {
      event.preventDefault();
      placeColor(Number(event.key) - 1);
    }
  }
  stage.addEventListener("keydown", onKeyDown);

  update(room);
  return { update, destroy };
}

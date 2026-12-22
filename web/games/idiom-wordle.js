// 成语密语 (Idiom Wordle) renderer: one real text field, one submit button and
// a 6×4 Wordle board.  The server stays authoritative: this module only calls
// `api.move(...)` with the four-character guess string, draws `room.view`
// (allowlisted guesses/marks, hint, and the answer only once the server has
// revealed it), and shows the server's `room.last_reply` feedback.
//
// The shared room shell owns 提示 / 暂停 / 结束本局 ("更多") and 再来一局 (result
// bar); this renderer deliberately adds no such buttons of its own.
import { el } from "../ui.js";

const LENGTH = 4;
const MAX_ATTEMPTS = 6;
const SEND_TIMEOUT_MS = 15000;
const MARK_LABELS = {
  exact: "位置和字都正确",
  present: "字对但位置不对",
  absent: "答案里没有这个字",
};
const MARK_SHORT = { exact: "位置正确", present: "位置不对", absent: "不在答案" };
const DEFAULT_HELP = "先想一个四字成语，输入后按 Enter 或点“提交”。";
const PAUSED_HELP = "已暂停，点“继续游戏”后接着猜。";
const STOPPED_HELP = "这一局收起来了，想继续时点“再来一局”。";
const WIN_FALLBACK = "猜中了！想再玩可以点“再来一局”。";
const LOSE_FALLBACK = "六次机会用完啦。想再玩可以点“再来一局”。";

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

// Count Unicode code points so a four-character limit never splits a surrogate
// pair (emoji count as one character, exactly like the server's len()).
function characters(value) {
  return Array.from(typeof value === "string" ? value : "");
}

function stripSpaces(value) {
  return characters(value).filter(char => !/\s/u.test(char)).join("");
}

function normalizeGuesses(raw) {
  const source = Array.isArray(raw) ? raw : [];
  const guesses = [];
  for (const item of source) {
    if (guesses.length >= MAX_ATTEMPTS) break;
    if (!item || typeof item !== "object") continue;
    const guess = typeof item.guess === "string" ? item.guess : "";
    const chars = characters(guess);
    const rawMarks = Array.isArray(item.marks) ? item.marks
      : Array.isArray(item.result) ? item.result : [];
    if (chars.length !== LENGTH || rawMarks.length !== LENGTH) continue;
    if (!rawMarks.every(mark => typeof mark === "string" && Object.hasOwn(MARK_LABELS, mark))) continue;
    guesses.push({ guess, chars, marks: rawMarks.slice() });
  }
  return guesses;
}

function summarize(room) {
  const view = room && typeof room.view === "object" && room.view ? room.view : {};
  const phase = room && typeof room.phase === "string" ? room.phase : "playing";
  const guesses = normalizeGuesses(view.guesses);
  const attempts = clampInt(view.attempts, 0, MAX_ATTEMPTS, guesses.length);
  const outcome = cleanText(view.outcome) || cleanText(room && room.outcome);
  const finished = phase === "finished" || view.finished === true || view.status === "finished";
  return {
    view,
    phase,
    guesses,
    attempts,
    outcome,
    finished,
    won: finished && outcome === "puzzle_win",
    lost: finished && outcome === "puzzle_over",
    stopped: finished && outcome === "stopped",
    paused: phase === "paused" && !finished,
    spectator: Boolean(room && room.spectator),
    hint: cleanText(view.hint),
    answer: cleanText(view.answer),
  };
}

export function render(root, room, api) {
  const stage = el("section", "iw-stage");
  stage.setAttribute("aria-label", "成语密语");
  stage.tabIndex = -1;

  const layout = el("div", "iw-layout");

  // ------------------------------------------------------------------ hero
  const hero = el("header", "iw-hero");
  const heading = el("div", "iw-heading");
  const eyebrow = el("p", "iw-eyebrow");
  eyebrow.append(el("span", "iw-eyebrow-cn", "成语密语"), el("span", "iw-eyebrow-dot", "·"),
    el("span", "iw-eyebrow-en", "IDIOM WORDLE"));
  const title = el("h2", "iw-title", "六次破译，四字成章");
  const ruleLine = el("p", "iw-rule", "绿格=位置和字都对，黄格=字对但位置不对，灰格=答案里没有。");
  heading.append(eyebrow, title, ruleLine);

  const stats = el("div", "iw-stats");
  stats.setAttribute("role", "group");
  stats.setAttribute("aria-label", "本局数据");
  const attemptsStat = el("div", "iw-stat iw-stat-attempts");
  const attemptsLabel = el("span", "iw-stat-label", "已猜");
  const attemptsValue = el("strong", "iw-stat-value", "0");
  const attemptsMax = el("span", "iw-stat-unit", `/ ${MAX_ATTEMPTS}`);
  attemptsStat.append(attemptsLabel, attemptsValue, attemptsMax);
  const leftStat = el("div", "iw-stat iw-stat-left");
  const leftLabel = el("span", "iw-stat-label", "剩余");
  const leftValue = el("strong", "iw-stat-value", String(MAX_ATTEMPTS));
  const leftUnit = el("span", "iw-stat-unit", "次");
  leftStat.append(leftLabel, leftValue, leftUnit);
  stats.append(attemptsStat, leftStat);
  hero.append(heading, stats);

  // ----------------------------------------------------------------- board
  const main = el("div", "iw-main");
  const boardCol = el("div", "iw-board-col");
  const grid = el("div", "iw-grid");
  grid.setAttribute("role", "grid");
  grid.setAttribute("aria-label", "成语密语棋盘：6 行 4 列");
  grid.setAttribute("aria-rowcount", String(MAX_ATTEMPTS));
  grid.setAttribute("aria-colcount", String(LENGTH));

  const rows = [];
  for (let rowIndex = 0; rowIndex < MAX_ATTEMPTS; rowIndex += 1) {
    const row = el("div", "iw-row");
    row.setAttribute("role", "row");
    row.dataset.row = String(rowIndex);
    row.setAttribute("aria-rowindex", String(rowIndex + 1));
    const cells = [];
    for (let colIndex = 0; colIndex < LENGTH; colIndex += 1) {
      const cell = el("div", "iw-cell");
      cell.setAttribute("role", "gridcell");
      cell.setAttribute("aria-colindex", String(colIndex + 1));
      cell.dataset.row = String(rowIndex);
      cell.dataset.col = String(colIndex);
      cell.dataset.state = "empty";
      cell.style.setProperty("--iw-col", String(colIndex));
      row.append(cell);
      cells.push(cell);
    }
    grid.append(row);
    rows.push({ row, cells });
  }
  boardCol.append(grid);
  const historyList = el("ol", "iw-history");
  historyList.setAttribute("aria-label", "猜测记录");
  boardCol.append(historyList);

  // ------------------------------------------------------------------ side
  const side = el("div", "iw-side");
  const progress = el("p", "iw-progress");
  progress.setAttribute("role", "status");
  progress.setAttribute("aria-live", "polite");
  progress.setAttribute("aria-atomic", "true");

  const feedbackBox = el("p", "iw-feedback");
  feedbackBox.setAttribute("role", "status");
  feedbackBox.setAttribute("aria-live", "polite");
  feedbackBox.setAttribute("aria-atomic", "true");

  const hintBox = el("p", "iw-hint");
  hintBox.hidden = true;
  hintBox.setAttribute("role", "note");
  hintBox.setAttribute("aria-live", "polite");

  const errorBox = el("p", "iw-error");
  errorBox.hidden = true;
  errorBox.setAttribute("role", "alert");
  errorBox.setAttribute("aria-live", "assertive");

  const answerBox = el("div", "iw-answer");
  answerBox.hidden = true;
  answerBox.tabIndex = -1;
  answerBox.setAttribute("role", "group");
  answerBox.setAttribute("aria-label", "本局答案");
  const answerLabel = el("span", "iw-answer-label", "答案");
  const answerWord = el("strong", "iw-answer-word");
  const answerNote = el("span", "iw-answer-note");
  answerBox.append(answerLabel, answerWord, answerNote);

  const form = el("form", "iw-form");
  form.noValidate = true;
  form.setAttribute("aria-label", "提交成语猜测");
  const inputId = `iw-input-${++renderSequence}`;
  const helpId = `iw-help-${renderSequence}`;
  const label = el("label", "iw-label", "写下你的猜测");
  label.htmlFor = inputId;
  const field = el("div", "iw-field");
  const input = el("input", "iw-input");
  input.type = "text";
  input.id = inputId;
  input.name = "guess";
  input.placeholder = "输入四字成语";
  input.autocomplete = "off";
  input.autocapitalize = "off";
  input.autocorrect = "off";
  input.spellcheck = false;
  input.enterKeyHint = "done";
  input.inputMode = "text";
  // A generous UTF-16 guard only (long pinyin IME buffers must fit); the real
  // four-character limit is applied below in Unicode code points.
  input.maxLength = 64;
  input.setAttribute("aria-label", "输入四字成语");
  input.setAttribute("aria-describedby", helpId);
  const submit = el("button", "iw-submit", "提交");
  submit.type = "submit";
  submit.title = "提交猜测（在输入框里按 Enter 也可以）";
  field.append(input, submit);
  form.append(label, field);

  const legend = el("div", "iw-legend");
  legend.setAttribute("role", "group");
  legend.setAttribute("aria-label", "格子颜色说明");
  for (const state of ["exact", "present", "absent"]) {
    const item = el("span", "iw-legend-item");
    item.dataset.state = state;
    item.title = MARK_LABELS[state];
    item.setAttribute("aria-label", MARK_LABELS[state]);
    const swatch = el("i", "iw-swatch");
    swatch.setAttribute("aria-hidden", "true");
    item.append(swatch, el("span", "iw-legend-text", MARK_SHORT[state]));
    legend.append(item);
  }

  const help = el("p", "iw-help");
  help.id = helpId;
  help.textContent = "支持中文输入法；按 Enter 或点“提交”。重复猜、非法词与不在词库的词都不扣次数。";

  side.append(progress, historyList, feedbackBox, hintBox, errorBox, answerBox, form, legend, help);
  main.append(boardCol, side);
  layout.append(hero, main);
  stage.append(layout);
  root.append(stage);

  // ----------------------------------------------------------------- state
  let destroyed = false;
  let currentRoom = null;
  let lastRoomId = "";
  let lastRevision = null;
  let lastReply = "";
  let localError = "";
  let serverError = "";
  let feedback = "";
  let freshRow = -1;
  let freshTimer = 0;
  let pending = null; // { roomId, revision, timer, guess }
  let composing = false;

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

  function failPending(message) {
    if (!pending || destroyed) return;
    clearPending();
    localError = message;
    paint();
  }

  function canEdit() {
    if (destroyed || !currentRoom || pending) return false;
    const state = summarize(currentRoom);
    return state.phase === "playing" && !state.finished && !state.spectator;
  }

  function inputGuessText() {
    return stripSpaces(input.value);
  }

  function syncInputLimit() {
    const raw = characters(input.value);
    const compact = [];
    for (const char of raw) {
      if (!/\s/u.test(char)) compact.push(char);
    }
    if (compact.length > LENGTH) {
      input.value = compact.slice(0, LENGTH).join("");
      localError = `最多输入 ${LENGTH} 个字，超出的部分已经帮你去掉了。`;
    }
  }

  function submitGuess() {
    if (destroyed || !currentRoom || pending || !canEdit()) return;
    const guess = inputGuessText();
    const chars = characters(guess);
    if (!chars.length) {
      localError = "还没有输入成语：先填一个四字成语，再按 Enter 或点“提交”。";
      serverError = "";
      paint();
      focusInput();
      return;
    }
    if (chars.length !== LENGTH) {
      localError = chars.length < LENGTH
        ? `还差一点：一个成语正好四个汉字，现在只有 ${chars.length} 个字。补齐再提交，这次不计次数。`
        : `一个成语正好四个汉字，现在有 ${chars.length} 个字。删到四个字再提交，这次不计次数。`;
      serverError = "";
      paint();
      focusInput();
      return;
    }
    localError = "";
    serverError = "";
    feedback = "";
    const roomId = typeof currentRoom.id === "string" ? currentRoom.id : "";
    pending = {
      roomId,
      revision: isInt(currentRoom.revision) ? currentRoom.revision : null,
      guess,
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
      result = typeof api?.move === "function" ? api.move(guess) : false;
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

  function focusInput() {
    try {
      input.focus({ preventScroll: true });
    } catch {
      /* older engines: focusing without options is fine */
    }
  }

  // ---------------------------------------------------------------- painting
  function paint() {
    if (destroyed || !currentRoom) return;
    const state = summarize(currentRoom);
    const { view, guesses } = state;
    const attempts = state.attempts;
    const left = Math.max(0, MAX_ATTEMPTS - attempts);
    const busy = Boolean(pending);
    const interactive = state.phase === "playing" && !state.finished && !busy && !state.spectator;
    // While our own submission is in flight keep showing the typed row so the
    // board does not blink empty; paused/spectating/finished rows stay blank.
    const showTyping = !state.finished && !state.spectator && !state.paused && (interactive || busy);
    const typing = showTyping ? characters(inputGuessText()) : [];
    const showAnswer = (state.won || state.lost) && characters(state.answer).length === LENGTH;

    stage.dataset.phase = state.finished ? "finished" : state.phase;
    stage.dataset.state = state.won ? "won" : state.lost ? "lost" : state.stopped ? "stopped"
      : state.paused ? "paused" : busy ? "busy" : state.spectator ? "spectator" : "playing";
    stage.dataset.spectator = String(state.spectator);
    stage.classList.toggle("is-won", state.won);
    stage.classList.toggle("is-finished", state.finished);
    stage.classList.toggle("is-paused", state.paused);
    stage.classList.toggle("is-busy", busy);
    stage.setAttribute("aria-busy", String(busy));

    // Board: committed rows first, the current typing row next, then blanks.
    rows.forEach(({ row, cells }, rowIndex) => {
      const committed = guesses[rowIndex];
      const isTypingRow = !committed && rowIndex === guesses.length && !state.finished;
      row.classList.toggle("is-filled", Boolean(committed));
      row.classList.toggle("is-typing", isTypingRow);
      // Boolean(...) is required: classList.toggle(name, undefined) would
      // toggle the class like a one-argument call, making every empty row
      // re-flip on each paint.
      row.classList.toggle("is-new", Boolean(committed) && rowIndex === freshRow);
      row.dataset.state = committed ? "guessed" : isTypingRow ? "typing" : "empty";
      cells.forEach((cell, colIndex) => {
        let char = "";
        let cellState = "empty";
        let spoken = "空";
        if (committed) {
          char = committed.chars[colIndex];
          cellState = committed.marks[colIndex];
          spoken = `${char}，${MARK_LABELS[cellState]}`;
        } else if (isTypingRow && colIndex < typing.length) {
          char = typing[colIndex];
          cellState = "typing";
          spoken = `${char}，待提交`;
        }
        cell.textContent = char;
        cell.dataset.state = cellState;
        cell.setAttribute("aria-label", `第 ${rowIndex + 1} 行第 ${colIndex + 1} 格：${spoken}`);
      });
    });

    // Accessible textual history (visually hidden; the board stays primary).
    historyList.replaceChildren(...guesses.map((entry, index) => {
      const marksText = entry.marks.map(mark => MARK_SHORT[mark]).join("、");
      return el("li", "iw-history-item", `第 ${index + 1} 次：${entry.guess} —— ${marksText}`);
    }));
    historyList.hidden = guesses.length === 0;

    attemptsValue.textContent = String(attempts);
    leftValue.textContent = String(left);
    attemptsStat.classList.toggle("is-done", attempts >= MAX_ATTEMPTS);
    leftStat.classList.toggle("is-low", left <= 1 && !state.finished);

    // Answer block: only when the server revealed an answer after win/lose.
    // Stopped games never display it (the clue stays hidden).
    answerBox.hidden = !showAnswer;
    answerBox.dataset.state = state.won ? "won" : "lost";
    answerWord.textContent = showAnswer ? state.answer : "";
    answerNote.textContent = showAnswer ? (state.won ? `第 ${attempts} 次猜中` : "六次机会用完") : "";

    // Hint block: only while the puzzle is open; one fixed position only.
    const showHint = !state.finished && Boolean(state.hint);
    hintBox.hidden = !showHint;
    hintBox.textContent = showHint ? `提示 · ${state.hint}` : "";

    // Error: local validation first, then a server rejection for our pending
    // guess.  Errors never replace a finished state or reveal anything.
    const errorText = localError || serverError;
    errorBox.hidden = !errorText;
    errorBox.textContent = errorText;
    input.setAttribute("aria-invalid", String(Boolean(errorText)));

    form.hidden = state.finished;
    input.disabled = !interactive;
    submit.disabled = !interactive;
    if (interactive) {
      delete input.dataset.gameDisabled;
      delete submit.dataset.gameDisabled;
    } else {
      input.dataset.gameDisabled = "true";
      submit.dataset.gameDisabled = "true";
    }
    if (state.finished) input.placeholder = "本局已结束";
    else if (state.spectator) input.placeholder = "旁观中 · 只读";
    else if (state.paused) input.placeholder = "已暂停";
    else if (busy) input.placeholder = "正在核对猜测…";
    else input.placeholder = "输入四字成语";

    // Progress line.
    let progressText;
    if (state.spectator) progressText = `观战中 · 朋友们已猜 ${attempts} 次，还剩 ${left} 次机会`;
    else if (state.won) progressText = `猜中了 · 第 ${attempts} 次破译成功`;
    else if (state.lost) progressText = "六次机会用完 · 本局结束";
    else if (state.stopped) progressText = "已结束 · 这一局收起来了";
    else if (state.paused) progressText = "已暂停 · 回来再接着猜";
    else if (busy) progressText = `正在核对「${pending.guess}」…`;
    else progressText = `第 ${Math.min(attempts + 1, MAX_ATTEMPTS)} 次猜测 · 还剩 ${left} 次机会`;
    if (progress.textContent !== progressText) progress.textContent = progressText;

    // Feedback line: accepted wrong guesses (server reply), pending/paused
    // guidance, or a quiet default help.  Terminal states rely on the answer
    // block and the shared result bar instead.
    let feedbackText = "";
    if (state.finished) feedbackText = "";
    else if (state.spectator) feedbackText = "旁观中，只能看朋友们猜，不能提交。";
    else if (state.paused) feedbackText = PAUSED_HELP;
    else if (busy) feedbackText = "正在核对你的猜测…";
    else if (feedback) feedbackText = feedback;
    else feedbackText = DEFAULT_HELP;
    feedbackBox.hidden = !feedbackText;
    feedbackBox.textContent = feedbackText;
    feedbackBox.dataset.tone = feedback && !busy ? "reply" : "info";

    // The input value is not rewritten while the player edits; only the local
    // error/notice state changes above.  Keep the field focused for keyboard
    // flow after a rejected server guess (update() handles re-focus).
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
    const hadFocusInForm = form.contains(document.activeElement);
    const newAttempt = Boolean(prev) && sameRoom
      && (next.attempts > prev.attempts || next.guesses.length > prev.guesses.length);

    // Ignore a late projection older than the one already painted.
    if (sameRoom && revision !== null && lastRevision !== null && revision < lastRevision) return;
    if (!sameRoom && prev) {
      // A brand new room (again / switch): never carry a draft or stale error.
      clearPending();
      clearFreshTimer();
      input.value = "";
      localError = "";
      serverError = "";
      feedback = "";
      freshRow = -1;
      lastRevision = null;
      lastReply = "";
    }

    if (newAttempt) {
      // Accepted guess: the row moved into the board, so clear the field and
      // show the server's mark summary as feedback (terminal states hide it).
      input.value = "";
      localError = "";
      serverError = "";
      feedback = next.finished ? "" : (reply || "这次没猜中，看看格子里的线索再试试。");
      clearFreshTimer();
      freshRow = Math.max(0, next.guesses.length - 1);
      const fresh = freshRow;
      freshTimer = setTimeout(() => {
        if (destroyed || freshRow !== fresh) return;
        freshRow = -1;
        freshTimer = 0;
        paint();
      }, 1100);
    } else if (hadPending && !next.finished && reply && !(next.hint && next.hint !== (prev ? prev.hint : ""))) {
      // The server rejected the submitted guess (unknown word, duplicate, ...)
      // and left attempts unchanged.  Keep the text so it can be edited.
      serverError = reply;
      localError = "";
      feedback = "";
    } else if (next.finished && !(prev && prev.finished)) {
      localError = "";
      serverError = "";
      feedback = "";
    } else if (replyChanged && hadPending === false && !next.finished) {
      // A hint / resume / pause reply arrived with no guess in flight: the
      // hint box or lifecycle line explains it; do not keep an old error.
      localError = "";
      serverError = "";
      feedback = "";
    } else if (next.paused && !(prev && prev.paused)) {
      localError = "";
      serverError = "";
      feedback = "";
    }

    // The server has answered once the revision (or reply) moved on.
    if (pending && (advanced || replyChanged || !sameRoom || pending.roomId !== nextId)) {
      // start a local error from a failed send only when the server did not
      // pick up the move; accepted/rejected snapshots are handled above.
      clearPending();
    }

    currentRoom = nextRoom;
    lastRoomId = nextId;
    lastRevision = revision === null ? lastRevision : revision;
    lastReply = reply;

    paint();

    if (next.finished && !(prev && prev.finished) && hadFocusInForm) {
      // The form disappears on finish: keep keyboard users in the game area.
      queueMicrotask(() => {
        if (destroyed) return;
        const target = answerBox.hidden ? stage : answerBox;
        try {
          target.focus({ preventScroll: true });
        } catch {
          /* no-op on engines without focus options */
        }
      });
    }
  }

  function destroy() {
    destroyed = true;
    clearPending();
    clearFreshTimer();
    currentRoom = null;
    feedback = "";
    localError = "";
    serverError = "";
  }

  // ---------------------------------------------------------------- events
  input.addEventListener("compositionstart", () => {
    composing = true;
  });
  input.addEventListener("compositionend", () => {
    composing = false;
    const before = input.value;
    syncInputLimit();
    localError = before === input.value ? "" : localError;
    serverError = "";
    paint();
  });
  input.addEventListener("input", event => {
    // Never truncate during an IME composition: pinyin/intermediate text can
    // temporarily exceed the four-character limit and must stay intact.
    if (composing || event.isComposing) {
      paint();
      return;
    }
    const before = input.value;
    syncInputLimit();
    localError = before === input.value ? "" : localError;
    serverError = "";
    feedback = "";
    paint();
  });
  input.addEventListener("keydown", event => {
    if (event.key !== "Enter") return;
    if (event.isComposing || composing || event.keyCode === 229) {
      // Enter confirms an IME candidate; it must not submit the form.
      event.preventDefault();
    }
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    submitGuess();
  });

  update(room);
  return { update, destroy };
}

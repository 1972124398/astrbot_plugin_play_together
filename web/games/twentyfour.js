// 24 点 renderer: four big cards, a phone-friendly operator pad and one
// expression field.  The server stays authoritative: this module only submits
// the expression string through `api.move(...)`, draws `room.view`, and shows
// the server's `room.last_reply` feedback.  It never sends "hint" itself: the
// shared “更多 → 提示” menu does that, and this view only reads `view.hint`.
import { el } from "../ui.js";

const CARD_COUNT = 4;
const DEFAULT_MAX_LENGTH = 64;
const SEND_TIMEOUT_MS = 15000;
const SUITS = [
  { glyph: "♠", key: "spade" },
  { glyph: "♥", key: "heart" },
  { glyph: "♦", key: "diamond" },
  { glyph: "♣", key: "club" },
];
// `label` is what the thumb sees; `insert` is what lands in the expression
// field (the server accepts + - * / as well as × ÷, and the typed symbols
// match the labels so the field reads like the buttons).
const KEYS = [
  { action: "+", label: "+", insert: "+", name: "加号", kind: "op" },
  { action: "-", label: "−", insert: "-", name: "减号", kind: "op" },
  { action: "*", label: "×", insert: "×", name: "乘号", kind: "op" },
  { action: "/", label: "÷", insert: "÷", name: "除号", kind: "op" },
  { action: "(", label: "(", insert: "(", name: "左括号", kind: "paren" },
  { action: ")", label: ")", insert: ")", name: "右括号", kind: "paren" },
  { action: "backspace", label: "⌫", insert: "", name: "退格，删除最后一个字符", kind: "edit" },
  { action: "clear", label: "清空", insert: "", name: "清空算式", kind: "edit" },
];
const DEFAULT_HELP = "把四张牌各用一次，算出 24。点牌面和运算符，或直接输入算式。";
const PAUSED_HELP = "已暂停，继续游戏后接着算。";
const STOPPED_HELP = "这一局收起来了，想继续时点“再来一局”。";
const WIN_FALLBACK = "解出来啦！想再玩可以点“再来一局”。";

let renderSequence = 0;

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

function normalizeCards(raw) {
  const source = Array.isArray(raw) ? raw : [];
  return Array.from({ length: CARD_COUNT }, (_, index) => {
    const value = source[index];
    return isInt(value) && value >= 1 && value <= 13 ? value : null;
  });
}

// Count whole-number tokens in the expression field, so the card indicators
// follow manual edits too ("6", "13" ...).  "12" never lights cards 1 and 2.
function numberCounts(expression) {
  const counts = new Map();
  for (const token of String(expression).match(/\d+/g) || []) {
    const value = Number(token);
    if (!Number.isSafeInteger(value)) continue;
    counts.set(value, (counts.get(value) || 0) + 1);
  }
  return counts;
}

export function render(root, room, api) {
  const stage = el("section", "tf-stage");
  stage.setAttribute("aria-label", "24 点");

  const layout = el("div", "tf-layout");

  // ------------------------------------------------------------------ header
  const top = el("div", "tf-top");
  const heading = el("div", "tf-heading");
  heading.append(
    el("p", "tf-eyebrow", "24 GAME · 凑 24"),
    el("h2", "tf-title", "四张牌，凑出 24"),
    el("p", "tf-rule", "四张牌各用一次，只用 + − × ÷ 和括号。"),
  );
  const stats = el("div", "tf-stats");
  stats.setAttribute("role", "group");
  stats.setAttribute("aria-label", "本局数据");
  const attemptsStat = el("div", "tf-stat tf-stat-attempts");
  const attemptsLabel = el("span", "tf-stat-label", "尝试");
  attemptsLabel.title = "尝试次数：只统计算式合法但没有算出 24 的次数，非法输入不计。";
  const attemptsValue = el("strong", "tf-stat-value", "0");
  attemptsStat.append(attemptsLabel, attemptsValue);
  const bestStat = el("div", "tf-stat tf-stat-best");
  const bestLabel = el("span", "tf-stat-label", "最佳");
  bestLabel.title = "跨局最佳：解出 24 时最少的试错次数。";
  const bestValue = el("strong", "tf-stat-value", "—");
  bestStat.append(bestLabel, bestValue);
  stats.append(attemptsStat, bestStat);
  top.append(heading, stats);

  // ------------------------------------------------------------------- cards
  const table = el("div", "tf-table");
  const cardsWrap = el("div", "tf-cards");
  cardsWrap.setAttribute("role", "group");
  cardsWrap.setAttribute("aria-label", "四张数字牌，点击把数字加入算式");
  const cardRecords = SUITS.map((suit, index) => {
    const card = el("button", "tf-card");
    card.type = "button";
    card.dataset.index = String(index);
    card.dataset.suit = suit.key;
    const band = el("span", "tf-card-band");
    band.setAttribute("aria-hidden", "true");
    const corner = el("span", "tf-card-corner");
    corner.setAttribute("aria-hidden", "true");
    const cornerValue = el("span", "tf-card-corner-value");
    const cornerSuit = el("span", "tf-card-corner-suit", suit.glyph);
    corner.append(cornerValue, cornerSuit);
    const valueNode = el("span", "tf-card-number");
    valueNode.setAttribute("aria-hidden", "true");
    const suitNode = el("span", "tf-card-suit", suit.glyph);
    suitNode.setAttribute("aria-hidden", "true");
    const usedBadge = el("span", "tf-card-used", "已用");
    usedBadge.setAttribute("aria-hidden", "true");
    card.append(band, corner, valueNode, suitNode, usedBadge);
    card.addEventListener("click", () => onCard(index));
    cardsWrap.append(card);
    return { card, cornerValue, valueNode, usedBadge, index, value: null, used: false };
  });
  table.append(cardsWrap);

  // -------------------------------------------------------------- celebration
  const banner = el("div", "tf-banner");
  banner.hidden = true;
  banner.setAttribute("aria-hidden", "true");
  const bannerBig = el("span", "tf-banner-big", "= 24！");
  const bannerExpr = el("span", "tf-banner-expr");
  banner.append(bannerBig, bannerExpr);

  // ---------------------------------------------------------------- feedback
  const feedbackBox = el("p", "tf-feedback");
  feedbackBox.setAttribute("role", "status");
  feedbackBox.setAttribute("aria-live", "polite");
  feedbackBox.setAttribute("aria-atomic", "true");
  feedbackBox.tabIndex = -1;
  feedbackBox.dataset.tone = "info";
  const feedbackText = el("span", "tf-feedback-text", DEFAULT_HELP);
  feedbackBox.append(feedbackText);

  // -------------------------------------------------------------------- hint
  const hintBox = el("p", "tf-hint");
  hintBox.hidden = true;
  hintBox.setAttribute("role", "note");
  hintBox.setAttribute("aria-live", "polite");
  const hintMark = el("span", "tf-hint-mark", "✦");
  hintMark.setAttribute("aria-hidden", "true");
  const hintLabel = el("span", "tf-hint-label", "提示");
  const hintText = el("span", "tf-hint-text");
  hintBox.append(hintMark, hintLabel, hintText);

  // -------------------------------------------------------------------- form
  const form = el("form", "tf-form");
  form.noValidate = true;
  form.setAttribute("aria-label", "提交 24 点算式");
  const inputId = `tf-expression-${++renderSequence}`;
  const inputLabel = el("label", "sr-only", "24 点算式");
  inputLabel.htmlFor = inputId;
  const input = el("input", "tf-input");
  input.type = "text";
  input.id = inputId;
  input.name = "expression";
  input.placeholder = "例如 6*4*(3-2)";
  input.autocomplete = "off";
  input.autocapitalize = "off";
  input.spellcheck = false;
  input.enterKeyHint = "done";
  input.inputMode = "text";
  input.maxLength = DEFAULT_MAX_LENGTH;
  input.setAttribute("aria-label", "24 点算式");
  const submit = el("button", "tf-submit", "算 24");
  submit.type = "submit";
  submit.title = "提交算式（在输入框里按 Enter 也可以）";
  form.append(inputLabel, input, submit);

  // -------------------------------------------------------------- operator pad
  const pad = el("div", "tf-pad");
  pad.setAttribute("role", "group");
  pad.setAttribute("aria-label", "运算符快捷按钮");
  const keyRecords = KEYS.map(key => {
    const node = el("button", `tf-key tf-key-${key.kind}`, key.label);
    node.type = "button";
    node.dataset.key = key.action;
    node.setAttribute("aria-label", key.name);
    node.title = key.name;
    node.addEventListener("click", () => onKey(key.action));
    pad.append(node);
    return { node, key };
  });

  layout.append(top, table, banner, feedbackBox, hintBox, form, pad);
  stage.append(layout);
  root.append(stage);

  // ------------------------------------------------------------------- state
  let destroyed = false;
  let currentRoom = null;
  let lastRoomId = "";
  let lastRevision = null;
  let lastReply = "";
  let lastCardsKey = "";
  let feedback = null; // { tone, text } from the server (or a lifecycle fallback)
  let localNote = ""; // immediate local validation / used-card note
  let pending = null; // { roomId, revision, timer } while a move is in flight

  // ---------------------------------------------------------------- helpers
  function isWon(roomValue) {
    if (!roomValue || typeof roomValue !== "object") return false;
    const view = roomValue.view && typeof roomValue.view === "object" ? roomValue.view : {};
    const phase = typeof roomValue.phase === "string" ? roomValue.phase : "playing";
    const outcome = typeof roomValue.outcome === "string" ? roomValue.outcome : "";
    return view.status === "won" || view.solved === true
      || (phase === "finished" && outcome === "puzzle_win");
  }

  function canEdit() {
    if (destroyed || !currentRoom || pending) return false;
    const phase = typeof currentRoom.phase === "string" ? currentRoom.phase : "playing";
    if (phase !== "playing") return false;
    const view = currentRoom.view && typeof currentRoom.view === "object" ? currentRoom.view : {};
    return view.status !== "won" && view.status !== "stopped" && view.solved !== true;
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

  function winText(view) {
    const expression = cleanText(view?.expression);
    return expression ? `解出来啦！${expression} = 24。想再玩可以点“再来一局”。` : WIN_FALLBACK;
  }

  function initialFeedback(reply, won, stopped, view) {
    if (won) return { tone: "win", text: reply || winText(view) };
    if (stopped) return { tone: "info", text: reply || STOPPED_HELP };
    return null;
  }

  function defaultFeedback({ won, stopped, paused, busy }) {
    if (won) return { tone: "win", text: WIN_FALLBACK };
    if (stopped) return { tone: "info", text: STOPPED_HELP };
    if (paused) return { tone: "info", text: PAUSED_HELP };
    if (busy) return { tone: "info", text: "正在核对算式…" };
    return { tone: "info", text: DEFAULT_HELP };
  }

  // ----------------------------------------------------------------- actions
  function onCard(index) {
    if (!canEdit()) return;
    const record = cardRecords[index];
    if (!record || record.value === null || record.value === undefined) return;
    if (record.used) {
      localNote = `这张 ${record.value} 已经用在算式里了，每张牌只用一次。`;
      paint();
      return;
    }
    appendText(String(record.value));
  }

  function onKey(action) {
    if (!canEdit()) return;
    if (action === "clear") {
      input.value = "";
      localNote = "";
      feedback = null;
      paint();
      return;
    }
    if (action === "backspace") {
      if (!input.value) {
        localNote = "算式还是空的，没有可以删的字符。";
        paint();
        return;
      }
      input.value = input.value.slice(0, -1);
      localNote = "";
      paint();
      return;
    }
    const record = keyRecords.find(item => item.key.action === action);
    appendText(record ? record.key.insert : action);
  }

  function appendText(token) {
    if (!canEdit()) return;
    const limit = input.maxLength > 0 ? input.maxLength : DEFAULT_MAX_LENGTH;
    if (input.value.length + token.length > limit) {
      localNote = `算式最多 ${limit} 个字符，先删掉一些再继续吧。`;
      paint();
      return;
    }
    input.value += token;
    localNote = "";
    feedback = null;
    paint();
  }

  function submitExpression() {
    if (destroyed || !currentRoom || pending || !canEdit()) return;
    const value = input.value.trim();
    if (!value) {
      localNote = "算式还是空的：点数字牌和运算符，或直接输入一个算式，再来算 24。";
      paint();
      try {
        input.focus({ preventScroll: true });
      } catch {
        /* older engines: focusing without options is fine */
      }
      return;
    }
    const limit = input.maxLength > 0 ? input.maxLength : DEFAULT_MAX_LENGTH;
    if (value.length > limit) {
      localNote = `算式太长了，最多 ${limit} 个字符，精简一下再试。`;
      paint();
      return;
    }
    localNote = "";
    feedback = null;
    const roomId = typeof currentRoom.id === "string" ? currentRoom.id : "";
    pending = {
      roomId,
      revision: isInt(currentRoom.revision) ? currentRoom.revision : null,
      timer: setTimeout(() => {
        if (destroyed || !pending) return;
        pending = null;
        localNote = "等了一会儿还没收到回应，可以再点一次“算 24”试试。";
        paint();
      }, SEND_TIMEOUT_MS),
    };
    paint();
    let outcome;
    try {
      outcome = typeof api?.move === "function" ? api.move(value) : false;
    } catch {
      failPending("这一步没有发出去，请再试一次。");
      return;
    }
    Promise.resolve(outcome).then(ok => {
      if (destroyed) return;
      if (ok === false) failPending("这一步没有发出去，检查一下连接再试一次。");
    }).catch(() => {
      if (!destroyed) failPending("这一步没有发出去，检查一下连接再试一次。");
    });
  }

  // ------------------------------------------------------------------- paint
  function paint() {
    if (destroyed || !currentRoom) return;
    const room = currentRoom;
    const view = room.view && typeof room.view === "object" ? room.view : {};
    const phase = typeof room.phase === "string" ? room.phase : "playing";
    const cards = normalizeCards(view.cards);
    const attempts = clampInt(view.attempts, 0, Number.MAX_SAFE_INTEGER, 0);
    const best = isInt(view.best_attempts) && view.best_attempts >= 0 ? view.best_attempts : null;
    const maxLength = isInt(view.max_length) && view.max_length >= 8 && view.max_length <= 512
      ? view.max_length : DEFAULT_MAX_LENGTH;
    const status = typeof view.status === "string" ? view.status : "";
    const outcome = typeof room.outcome === "string" ? room.outcome : "";
    const won = status === "won" || view.solved === true
      || (phase === "finished" && outcome === "puzzle_win");
    const stopped = status === "stopped" || (phase === "finished" && outcome === "stopped");
    const finished = phase === "finished" || won || stopped;
    const paused = phase === "paused" && !finished;
    const busy = Boolean(pending);
    const interactive = phase === "playing" && !finished && !busy;
    const expression = cleanText(view.expression);
    const hint = cleanText(view.hint);

    // A win shows the verified expression in the field once; the user's own
    // draft is never overwritten while the game is still running.
    if (won && expression && input.value !== expression) input.value = expression;
    if (input.maxLength !== maxLength) input.maxLength = maxLength;

    stage.dataset.phase = finished ? "finished" : phase;
    stage.dataset.state = won ? "won" : stopped ? "stopped" : busy ? "busy" : paused ? "paused" : "playing";
    stage.classList.toggle("is-won", won);
    stage.classList.toggle("is-finished", finished);
    stage.classList.toggle("is-paused", paused);
    stage.classList.toggle("is-busy", busy);
    stage.setAttribute("aria-busy", String(busy));

    // Card usage is derived from whole-number tokens in the field, so it stays
    // accurate when the expression is edited by hand or built with the pad.
    const counts = numberCounts(input.value);
    cardRecords.forEach((record, index) => {
      const value = cards[index];
      let used = false;
      if (value !== null) {
        const left = counts.get(value) || 0;
        if (left > 0) {
          used = true;
          counts.set(value, left - 1);
        }
      }
      record.value = value;
      record.used = used;
      record.card.classList.toggle("is-used", used);
      record.card.classList.toggle("is-blank", value === null);
      const shown = value === null ? "?" : String(value);
      if (record.cornerValue.textContent !== shown) record.cornerValue.textContent = shown;
      if (record.valueNode.textContent !== shown) record.valueNode.textContent = shown;
      const spoken = value === null ? "牌面还在载入" : `第 ${index + 1} 张牌，数字 ${value}`;
      const label = value === null ? spoken : used
        ? `${spoken}，已加入算式` : `${spoken}，未使用，点击加入算式`;
      if (record.card.getAttribute("aria-label") !== label) record.card.setAttribute("aria-label", label);
      // Used cards remain real, focusable buttons while playing: activating
      // one explains why it cannot be reused instead of silently doing nothing.
      // Only terminal / paused / busy states (or an unreadable face) are marked
      // disabled for assistive tech.
      record.card.setAttribute("aria-disabled", String(!interactive || value === null));
      const locked = !interactive;
      record.card.disabled = locked;
      if (locked) record.card.dataset.gameDisabled = "true";
      else delete record.card.dataset.gameDisabled;
    });

    // Form and pad are disabled while waiting or paused, and hidden entirely
    // once the puzzle is over (the shared result area then offers 再来一局).
    form.hidden = finished;
    pad.hidden = finished;
    input.disabled = !interactive;
    submit.disabled = !interactive;
    if (interactive) {
      delete input.dataset.gameDisabled;
      delete submit.dataset.gameDisabled;
      keyRecords.forEach(({ node }) => {
        node.disabled = false;
        delete node.dataset.gameDisabled;
      });
    } else {
      input.dataset.gameDisabled = "true";
      submit.dataset.gameDisabled = "true";
      keyRecords.forEach(({ node }) => {
        node.disabled = true;
        node.dataset.gameDisabled = "true";
      });
    }

    attemptsValue.textContent = String(attempts);
    attemptsValue.classList.toggle("is-clean", attempts === 0);
    bestValue.textContent = best === null ? "—" : String(best);
    bestValue.classList.toggle("is-record", best !== null);

    banner.hidden = !won;
    bannerExpr.hidden = !(won && expression);
    bannerExpr.textContent = won && expression ? expression : "";

    hintBox.hidden = !hint || finished;
    hintText.textContent = !finished ? hint : "";

    const note = localNote
      ? { tone: "warn", text: localNote }
      : (feedback && feedback.text
        ? feedback
        : defaultFeedback({ won, stopped, paused, busy }));
    feedbackBox.dataset.tone = note.tone || "info";
    if (feedbackText.textContent !== note.text) feedbackText.textContent = note.text;
  }

  // ------------------------------------------------------------------ update
  function update(nextRoom) {
    if (destroyed || !nextRoom || typeof nextRoom !== "object") return;
    const nextId = typeof nextRoom.id === "string" ? nextRoom.id : "";
    const revision = isInt(nextRoom.revision) ? nextRoom.revision : null;
    const nextView = nextRoom.view && typeof nextRoom.view === "object" ? nextRoom.view : {};
    const cardsKey = normalizeCards(nextView.cards).map(value => (value === null ? "?" : String(value))).join(",");
    const firstPaint = !currentRoom;
    const sameRoom = !firstPaint && nextId === lastRoomId && cardsKey === lastCardsKey;

    // Ignore a late projection that is older than what is already painted.
    if (sameRoom && revision !== null && lastRevision !== null && revision < lastRevision) return;

    const previousView = currentRoom && currentRoom.view && typeof currentRoom.view === "object"
      ? currentRoom.view : {};
    const previousAttempts = clampInt(previousView.attempts, 0, Number.MAX_SAFE_INTEGER, 0);
    const previousHint = cleanText(previousView.hint);
    const nextAttempts = clampInt(nextView.attempts, 0, Number.MAX_SAFE_INTEGER, 0);
    const nextHint = cleanText(nextView.hint);
    const nextPhase = typeof nextRoom.phase === "string" ? nextRoom.phase : "playing";
    const nextStatus = typeof nextView.status === "string" ? nextView.status : "";
    const outcome = typeof nextRoom.outcome === "string" ? nextRoom.outcome : "";
    const won = nextStatus === "won" || nextView.solved === true
      || (nextPhase === "finished" && outcome === "puzzle_win");
    const stopped = nextStatus === "stopped" || (nextPhase === "finished" && outcome === "stopped");
    const reply = typeof nextRoom.last_reply === "string" ? nextRoom.last_reply.trim() : "";
    const advanced = !sameRoom || revision === null || lastRevision === null || revision !== lastRevision;
    const replyChanged = reply !== "" && reply !== lastReply;
    const hadPending = Boolean(pending);
    const wasWon = isWon(currentRoom);

    if (!sameRoom) {
      // A fresh room / fresh hand: never carry an old draft or stale notice.
      clearPending();
      localNote = "";
      feedback = null;
      input.value = "";
      lastRevision = null;
    }

    if (firstPaint || !sameRoom) {
      feedback = initialFeedback(reply, won, stopped, nextView);
    } else if (advanced || replyChanged) {
      if (won) {
        feedback = { tone: "win", text: reply || winText(nextView) };
      } else if (stopped) {
        feedback = { tone: "info", text: reply || STOPPED_HELP };
      } else if (nextAttempts > previousAttempts) {
        // Legal expression, wrong value: the server counted one attempt.
        feedback = { tone: "wrong", text: reply || `算式合法，但结果不是 24。第 ${nextAttempts} 次试错，继续试试。` };
        localNote = "";
      } else if (nextHint !== previousHint) {
        // The hint lives in its own box (view.hint); its chat facts are not an
        // error, so drop any stale notice instead of showing it as one.
        feedback = null;
        localNote = "";
      } else if (nextPhase === "paused") {
        // Pausing should show the paused note, not an older error message.
        feedback = null;
        localNote = "";
      } else if (pending && reply) {
        // Invalid input: the server explains why and leaves the state alone.
        // A repeated illegal expression gets the exact same reply text as the
        // previous try, so requiring `replyChanged` hid it on the second
        // submit.  Only a still-pending submission may become an error reply:
        // replies to other actions (resume, a repeated hint, ...) keep their
        // existing lifecycle display.
        feedback = { tone: "error", text: reply };
        localNote = "";
      }
    }

    // The server has answered once the revision (or the reply) moves on.
    if (pending && (advanced || replyChanged || !sameRoom || pending.roomId !== nextId)) clearPending();

    if (won && !wasWon && reply) {
      // Keep the winning facts visible even if the view had no expression.
      feedback = { tone: "win", text: reply };
    } else if (won && !wasWon && !feedback) {
      feedback = { tone: "win", text: winText(nextView) };
    }

    currentRoom = nextRoom;
    lastRoomId = nextId;
    lastCardsKey = cardsKey;
    lastRevision = revision === null ? lastRevision : revision;
    lastReply = reply;
    paint();

    if (won && hadPending && !wasWon) {
      // The form disappears on a win; hand keyboard focus to the result text
      // so Enter/Space on 再来一局 stays reachable without hunting for it.
      queueMicrotask(() => {
        if (destroyed || !feedbackBox.isConnected) return;
        try {
          feedbackBox.focus({ preventScroll: true });
        } catch {
          /* no-op on engines without focus options */
        }
      });
    }
  }

  function destroy() {
    destroyed = true;
    clearPending();
    currentRoom = null;
    feedback = null;
    localNote = "";
  }

  // Wire events after the helper functions exist.
  input.addEventListener("input", () => {
    localNote = "";
    paint();
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    submitExpression();
  });

  update(room);
  return { update, destroy };
}

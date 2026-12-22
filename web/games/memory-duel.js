// 记忆对决 (Memory Duel) renderer: a 4×4 memory board for solo-vs-AI and
// two-seat PvP rooms.  Rules, scores, seat permissions and the clock are
// authoritative on the server; this module only paints the public projection
// and submits `{ index }` through `api.move`.
//
// In PvP rooms the two seats share one board.  Seat 0 is the game's "human"
// side (first mover) and seat 1 is its "ai" side (second mover); the room
// snapshot tells each browser whether it is a seat or a read-only spectator and
// whether it is currently `my_turn`.  A successful pair keeps the same seat on
// turn; a mismatch is shown locally for ~0.9s (HOLD_MS) and then covered while
// the next seat moves.  Solo rooms keep the original "你 / 伙伴" wording.
import { el } from "../ui.js";

const HOLD_MS = 900; // mismatch faces stay visible locally for about 0.9s
const COVER_MS = 520; // matches the flip-back transition before clearing a glyph
const COLS = 4;
const CARD_COUNT = 16;
const TOTAL_PAIRS = 8;
const STATES = new Set(["hidden", "open", "mismatch", "matched"]);
const DEFAULT_TONE = {
  tint: "#3e7c62",
  ink: "#1e5040",
  soft: "#eef4e6",
  edge: "rgba(62, 124, 98, 0.42)",
  glow: "rgba(62, 124, 98, 0.30)",
};
const TONES = {
  春: { tint: "#6f9f5a", ink: "#2f5a3a", soft: "#eff6e5", edge: "rgba(111, 159, 90, 0.42)", glow: "rgba(111, 159, 90, 0.30)" },
  夏: { tint: "#c96247", ink: "#8a2f1f", soft: "#fdeee7", edge: "rgba(201, 98, 71, 0.42)", glow: "rgba(201, 98, 71, 0.30)" },
  秋: { tint: "#c48a3a", ink: "#7a5016", soft: "#fbf1dd", edge: "rgba(196, 138, 58, 0.42)", glow: "rgba(196, 138, 58, 0.30)" },
  冬: { tint: "#6293bb", ink: "#2a5377", soft: "#eaf4fb", edge: "rgba(98, 147, 187, 0.42)", glow: "rgba(98, 147, 187, 0.30)" },
  梅: { tint: "#c5667d", ink: "#853149", soft: "#fcebf0", edge: "rgba(197, 102, 125, 0.42)", glow: "rgba(197, 102, 125, 0.30)" },
  兰: { tint: "#8a76bf", ink: "#4f3c80", soft: "#f0ecfa", edge: "rgba(138, 118, 191, 0.42)", glow: "rgba(138, 118, 191, 0.30)" },
  竹: { tint: "#4b9b82", ink: "#1c5d50", soft: "#e7f5ee", edge: "rgba(75, 155, 130, 0.42)", glow: "rgba(75, 155, 130, 0.30)" },
  菊: { tint: "#b99a3f", ink: "#725c18", soft: "#f9f2dd", edge: "rgba(185, 154, 63, 0.42)", glow: "rgba(185, 154, 63, 0.30)" },
};
const SOLO_INTRO = "你与伙伴轮流翻开两张牌：配对成功得 1 分并继续翻，配错就换对方。八对翻完，分数高者获胜。";

const isInt = value => typeof value === "number" && Number.isInteger(value);

function clampInt(value, low, high, fallback = low) {
  if (typeof value !== "number" || !Number.isFinite(value)) return fallback;
  return Math.min(high, Math.max(low, Math.round(value)));
}

function positionText(index) {
  return `第 ${Math.floor(index / COLS) + 1} 行第 ${index % COLS + 1} 列`;
}

function setText(node, text) {
  const value = String(text);
  if (node.textContent !== value) node.textContent = value;
}

function applyTone(node, symbol) {
  const tone = TONES[symbol] || DEFAULT_TONE;
  node.style.setProperty("--face-tint", tone.tint);
  node.style.setProperty("--face-ink", tone.ink);
  node.style.setProperty("--face-soft", tone.soft);
  node.style.setProperty("--face-edge", tone.edge);
  node.style.setProperty("--face-glow", tone.glow);
}

function normalizeCards(view) {
  const source = Array.isArray(view?.cards) ? view.cards : [];
  return Array.from({ length: CARD_COUNT }, (_, index) => {
    const raw = source[index] && typeof source[index] === "object" ? source[index] : null;
    const state = raw && STATES.has(raw.state) ? raw.state : "hidden";
    const symbol = raw && typeof raw.symbol === "string" ? raw.symbol : "";
    return { index, state, symbol };
  });
}

function normalizeMismatch(raw, cards) {
  if (!raw || typeof raw !== "object") return null;
  const indices = raw.indices;
  const symbols = raw.symbols;
  if (!Array.isArray(indices) || indices.length !== 2 || !isInt(indices[0]) || !isInt(indices[1])) return null;
  const [first, second] = indices;
  if (first === second || first < 0 || second < 0 || first >= CARD_COUNT || second >= CARD_COUNT) return null;
  const one = Array.isArray(symbols) && typeof symbols[0] === "string" ? symbols[0] : "";
  const two = Array.isArray(symbols) && typeof symbols[1] === "string" ? symbols[1] : "";
  const left = one || cards[first]?.symbol || "";
  const right = two || cards[second]?.symbol || "";
  if (!left || !right) return null;
  return {
    seq: isInt(raw.seq) ? raw.seq : 0,
    indices: [first, second],
    symbols: [left, right],
    actor: raw.actor === "ai" ? "ai" : "human",
  };
}

function normalizeHint(raw) {
  if (!raw || typeof raw !== "object") return null;
  const indices = raw.indices;
  const text = typeof raw.text === "string" ? raw.text.trim() : "";
  if (!Array.isArray(indices) || !indices.length || indices.length > 2) return null;
  if (!indices.every(value => isInt(value) && value >= 0 && value < CARD_COUNT)) return null;
  if (new Set(indices).size !== indices.length) return null;
  if (!text) return null;
  return { indices: indices.slice(), symbol: typeof raw.symbol === "string" ? raw.symbol : "", text };
}

function normalizeEvent(raw) {
  const source = raw && typeof raw === "object" ? raw : {};
  const indices = Array.isArray(source.indices) ? source.indices.filter(isInt).filter(value => value >= 0 && value < CARD_COUNT) : [];
  const symbols = Array.isArray(source.symbols) ? source.symbols.filter(value => typeof value === "string") : [];
  const event = {
    seq: isInt(source.seq) ? source.seq : 0,
    type: typeof source.type === "string" ? source.type : "start",
    indices,
    symbols,
    actor: source.actor === "ai" ? "ai" : "human",
    outcome: typeof source.outcome === "string" ? source.outcome : "",
    symbol: typeof source.symbol === "string" ? source.symbol : "",
  };
  if (isInt(source.index) && source.index >= 0 && source.index < CARD_COUNT) event.index = source.index;
  return event;
}

function normalizeView(value) {
  const source = value && typeof value === "object" ? value : {};
  const cards = normalizeCards(source);
  const status = typeof source.status === "string" ? source.status : "playing";
  const scores = {
    human: clampInt(source.scores?.human, 0, TOTAL_PAIRS, 0),
    ai: clampInt(source.scores?.ai, 0, TOTAL_PAIRS, 0),
  };
  const totalPairs = isInt(source.total_pairs) && source.total_pairs > 0 ? Math.min(TOTAL_PAIRS, source.total_pairs) : TOTAL_PAIRS;
  const pairsFound = clampInt(source.pairs_found, 0, TOTAL_PAIRS, 0);
  const open = Array.isArray(source.open) ? source.open.filter(value => isInt(value) && value >= 0 && value < CARD_COUNT) : [];
  const openIndex = isInt(source.open_index) && source.open_index >= 0 && source.open_index < CARD_COUNT
    ? source.open_index : null;
  return {
    pvp: source.pvp === true,
    status,
    next: source.next === "ai" ? "ai" : "human",
    scores,
    pairsFound,
    totalPairs,
    moves: clampInt(source.moves, 0, Number.MAX_SAFE_INTEGER, 0),
    flips: clampInt(source.flips, 0, Number.MAX_SAFE_INTEGER, 0),
    cards,
    mismatch: normalizeMismatch(source.last_mismatch, cards),
    hint: normalizeHint(source.hint),
    event: normalizeEvent(source.last_event),
    open,
    openIndex,
    finished: source.finished === true || status !== "playing",
    outcome: typeof source.outcome === "string" ? source.outcome : "",
  };
}

export function render(root, room, api) {
  // -------------------------------------------------------------------- DOM
  const stage = el("section", "md-stage");
  stage.setAttribute("aria-label", "记忆对决");

  const side = el("aside", "md-side");
  side.setAttribute("aria-label", "记忆对决对局信息");

  const head = el("header", "md-head");
  const eyebrow = el("p", "md-eyebrow", "记忆对决 · Memory Duel");
  const title = el("h2", "md-title", "记住牌面，连对得分");
  const intro = el("p", "md-intro", SOLO_INTRO);
  head.append(eyebrow, title, intro);

  const players = el("div", "md-players");
  players.setAttribute("aria-label", "对局双方");

  function makePlayer(seat) {
    const item = el("div", "md-player");
    item.dataset.seat = String(seat);
    item.setAttribute("role", "group");
    const swatch = el("span", "md-player-swatch");
    swatch.setAttribute("aria-hidden", "true");
    const copy = el("span", "md-player-copy");
    const nameRow = el("span", "md-player-name-row");
    const name = el("strong", "md-player-name", seat === 0 ? "你" : "伙伴");
    const self = el("span", "md-player-self", "你");
    self.hidden = true;
    const order = el("span", "md-player-order", seat === 0 ? "先手" : "后手");
    nameRow.append(name, self, order);
    const tag = el("span", "md-player-tag");
    copy.append(nameRow, tag);
    const score = el("span", "md-player-score");
    const number = el("strong", "md-player-number", "0");
    const unit = el("span", "md-player-unit", "分");
    score.append(number, unit);
    item.append(swatch, copy, score);
    return { item, name, self, order, tag, number };
  }

  const humanCard = makePlayer(0);
  const aiCard = makePlayer(1);
  players.append(humanCard.item, aiCard.item);

  const status = el("p", "md-status", "轮到你翻牌。");
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  status.setAttribute("aria-atomic", "true");
  status.tabIndex = -1;

  const hintBox = el("p", "md-hint");
  hintBox.hidden = true;
  const hintLabel = el("span", "md-hint-label", "提示");
  const hintText = el("span", "md-hint-text");
  hintBox.append(hintLabel, hintText);

  const progress = el("div", "md-progress");
  const progressTop = el("div", "md-progress-top");
  const progressTitle = el("span", "md-progress-title", "配对进度");
  const progressCount = el("span", "md-progress-count");
  const progressStrong = el("strong", "", "0");
  const progressTotal = el("span", "md-progress-total", ` / ${TOTAL_PAIRS}`);
  progressCount.append(progressStrong, progressTotal);
  progressTop.append(progressTitle, progressCount);
  const track = el("div", "md-progress-track");
  track.setAttribute("role", "progressbar");
  track.setAttribute("aria-valuemin", "0");
  track.setAttribute("aria-valuemax", String(TOTAL_PAIRS));
  track.setAttribute("aria-valuenow", "0");
  track.setAttribute("aria-label", `已找到 0 / ${TOTAL_PAIRS} 对`);
  const fill = el("span", "md-progress-fill");
  track.append(fill);
  const pips = el("ol", "md-pips");
  pips.setAttribute("aria-hidden", "true");
  const pipNodes = Array.from({ length: TOTAL_PAIRS }, () => {
    const item = el("li", "md-pip");
    const glyph = el("span", "md-pip-glyph");
    item.append(glyph);
    pips.append(item);
    return { item, glyph };
  });
  progress.append(progressTop, track, pips);

  const meta = el("p", "md-meta", "翻牌 0 次 · 尝试配对 0 次");
  const tip = el("p", "md-tip", "点击卡牌翻开两张：配对成功继续翻，配错换对方。也可以用 Tab 选择、Enter 或空格翻牌。");

  side.append(head, players, status, hintBox, progress, meta, tip);

  const boardWrap = el("div", "md-board-wrap");
  const board = el("div", "md-board");
  board.setAttribute("role", "group");
  board.setAttribute("aria-label", "记忆对决棋盘，4 行 4 列，共 16 张牌");

  // ------------------------------------------------------------------ state
  let destroyed = false;
  let currentRoom = null;
  let currentPhase = "playing";
  let currentView = normalizeView(null);
  let hold = null; // { seq, indices, symbols, focusIndex, timer }
  let handledMismatchSeq = 0; // never replay an expired mismatch for this room
  let lastRoomId = "";
  let lastRevision = null;
  let submitting = false;
  let awaiting = null; // { index, keyboard, revision, roomId }
  let keyboardIntent = false;
  const coverTimers = new Map();

  const cards = Array.from({ length: CARD_COUNT }, (_, index) => {
    const card = el("button", "md-card");
    card.type = "button";
    card.dataset.index = String(index);
    card.dataset.state = "hidden";
    const inner = el("span", "md-card-inner");
    const back = el("span", "md-card-face md-card-back");
    back.setAttribute("aria-hidden", "true");
    const backFrame = el("span", "md-back-frame");
    const backMark = el("span", "md-back-mark", "◈");
    back.append(backFrame, backMark);
    const front = el("span", "md-card-face md-card-front");
    front.setAttribute("aria-hidden", "true");
    const frontFrame = el("span", "md-front-frame");
    const glyph = el("span", "md-face-glyph");
    front.append(frontFrame, glyph);
    const seal = el("span", "md-match-seal", "✓");
    seal.setAttribute("aria-hidden", "true");
    inner.append(back, front);
    card.append(inner, seal);
    card.addEventListener("click", event => onCardClick(event, index));
    board.append(card);
    return { card, glyph };
  });

  boardWrap.append(board);
  const layout = el("div", "md-layout");
  layout.append(side, boardWrap);
  stage.append(layout);
  root.append(stage);

  // ---------------------------------------------------------------- helpers
  function phaseNow() {
    return typeof currentPhase === "string" ? currentPhase : "playing";
  }

  function isPvpRoom() {
    return Boolean(currentRoom) && (currentRoom.pvp === true || currentRoom.mode === "pvp" || currentView.pvp === true);
  }

  function pvpMySeat() {
    const seat = currentRoom?.my_seat;
    return isInt(seat) && (seat === 0 || seat === 1) ? seat : null;
  }

  function pvpSpectator() {
    if (!isPvpRoom()) return false;
    if (currentRoom?.spectator === true) return true;
    return pvpMySeat() === null;
  }

  function seatNames() {
    const fallback = ["玩家 1", "玩家 2"];
    const names = fallback.slice();
    const seats = Array.isArray(currentRoom?.seats) ? currentRoom.seats : [];
    for (const entry of seats) {
      if (!entry || typeof entry !== "object") continue;
      const seat = entry.seat;
      if (!isInt(seat) || seat < 0 || seat > 1) continue;
      if (typeof entry.name === "string" && entry.name.trim()) names[seat] = entry.name.trim();
    }
    // ``view.seat_names`` is only a fallback for older snapshots without
    // ``room.seats``; the room's seat list always wins.
    const viewNames = currentRoom?.view && Array.isArray(currentRoom.view.seat_names) ? currentRoom.view.seat_names : [];
    for (let index = 0; index < 2; index += 1) {
      if (names[index] === fallback[index] && typeof viewNames[index] === "string" && viewNames[index].trim()) {
        names[index] = viewNames[index].trim();
      }
    }
    return names;
  }

  function isFinishedNow() {
    return phaseNow() === "finished" || phaseNow() === "ending" || currentView.finished || currentView.status !== "playing";
  }

  // PvP: trust the server's ``room.my_turn`` (false while paused/finished or
  // for a spectator).  Solo: the original rule, the human moves on "human".
  function myTurnNow() {
    if (destroyed || !currentRoom) return false;
    if (phaseNow() !== "playing" || currentView.finished || currentView.status !== "playing") return false;
    if (isPvpRoom()) {
      if (pvpSpectator()) return false;
      if (typeof currentRoom.my_turn === "boolean") return currentRoom.my_turn;
      const seat = pvpMySeat();
      return seat !== null && seat === (currentView.next === "human" ? 0 : 1);
    }
    return currentView.next === "human";
  }

  function actorName(actor, pvp, names) {
    if (pvp) return actor === "ai" ? names[1] : names[0];
    return actor === "ai" ? "伙伴" : "你";
  }

  function canPlayIndex(index) {
    if (destroyed || submitting || hold || !currentRoom) return false;
    if (!isInt(index) || index < 0 || index >= CARD_COUNT) return false;
    if (!myTurnNow()) return false;
    if (isPvpRoom() && pvpSpectator()) return false;
    if (phaseNow() !== "playing" || currentView.finished || currentView.status !== "playing") return false;
    const card = currentView.cards[index];
    if (!card || card.state === "matched" || card.state === "open") return false;
    return true;
  }

  // ------------------------------------------------------------ status text
  function statusLine() {
    const pvp = isPvpRoom();
    const view = currentView;
    const names = pvp ? seatNames() : ["你", "伙伴"];
    const pairsFound = view.pairsFound;
    if (phaseNow() === "invite") return "等待两位玩家到齐后开始对局。";
    if (phaseNow() === "paused") return `对局已暂停，点“继续游戏”接着翻牌。已配对 ${pairsFound}/${TOTAL_PAIRS} 对。`;
    if (isFinishedNow()) {
      if (pvp) {
        const first = names[0];
        const second = names[1];
        const human = view.scores.human;
        const ai = view.scores.ai;
        if (view.status === "user_won") return `${first} ${human} : ${ai} ${second}，${first} 获胜！`;
        if (view.status === "bot_won") return `${first} ${human} : ${ai} ${second}，${second} 获胜！`;
        if (view.status === "draw") return `${first} ${human} : ${ai} ${second}，双方打成平手！`;
        if (view.status === "stopped") return "这局先收在这里，未分胜负。";
        return "本局已结束。";
      }
      if (view.status === "user_won") return `八对全部配对完成，你以 ${view.scores.human} : ${view.scores.ai} 赢了伙伴！`;
      if (view.status === "bot_won") return `八对全部配对完成，伙伴以 ${view.scores.ai} : ${view.scores.human} 赢了这局。`;
      if (view.status === "draw") return `八对全部配对完成，双方 ${view.scores.human} : ${view.scores.ai} 打平。`;
      if (view.status === "stopped") return `这一局先收在这里：已配对 ${pairsFound}/${TOTAL_PAIRS} 对。点“再翻一局”重新洗牌。`;
      return "本局已结束。";
    }
    if (hold) return `不是一对：${hold.symbols[0]} 和 ${hold.symbols[1]}。记住它们的位置，牌马上盖回去。`;
    if (submitting) return "正在翻牌……";
    const event = view.event;
    const openIndex = view.openIndex;
    if (pvp) {
      const nextSeat = view.next === "ai" ? 1 : 0;
      const nextName = names[nextSeat];
      if (pvpSpectator()) {
        if (openIndex !== null) return `观战中 · ${nextName} 正在翻第二张牌…`;
        if (event.type === "match" && event.actor === view.next) return `观战中 · ${nextName} 配对成功，继续翻牌。`;
        return `观战中 · 轮到 ${nextName} 翻牌。`;
      }
      if (myTurnNow()) {
        if (openIndex !== null) return "再翻一张牌，看看能不能配上。";
        if (event.type === "mismatch" && event.actor !== view.next) {
          return `轮到你了：${actorName(event.actor, true, names)} 没配上，记住牌面再翻两张。`;
        }
        if (event.type === "match" && event.actor === view.next) return "配对成功，继续翻下一对。";
        return "轮到你翻牌。";
      }
      if (openIndex !== null) return `等待 ${nextName} 翻第二张牌…`;
      if (event.type === "match" && event.actor === view.next) return `${nextName} 配对成功，继续翻牌…`;
      return `等待 ${nextName} 翻牌…`;
    }
    if (view.next === "ai") {
      if (openIndex !== null) return "伙伴正在翻第二张牌……";
      if (event.type === "match" && event.actor === "ai") return "伙伴配对成功，继续翻牌……";
      return "伙伴正在思考，准备翻牌……";
    }
    if (openIndex !== null) return "再翻一张牌，看看能不能配上。";
    if (event.type === "match" && event.actor === "human") return "配对成功，继续翻下一对。";
    if (event.type === "mismatch" && event.actor === "ai") return "伙伴没配上，轮到你翻牌。";
    return "轮到你翻牌。";
  }

  function statusTone() {
    if (phaseNow() === "paused") return "paused";
    if (isFinishedNow()) return "result";
    if (hold) return "hold";
    if (submitting) return "pending";
    if (isPvpRoom()) {
      if (pvpSpectator()) return "spectating";
      return myTurnNow() ? "playing" : "waiting";
    }
    return currentView.next === "ai" ? "thinking" : "playing";
  }

  // ---------------------------------------------------------------- timers
  function clearCoverTimer(index) {
    const timer = coverTimers.get(index);
    if (timer) {
      clearTimeout(timer);
      coverTimers.delete(index);
    }
  }

  function clearCoverTimers() {
    for (const timer of coverTimers.values()) clearTimeout(timer);
    coverTimers.clear();
  }

  function scheduleGlyphClear(index) {
    if (coverTimers.has(index)) return;
    const timer = setTimeout(() => {
      coverTimers.delete(index);
      if (destroyed) return;
      const record = cards[index];
      if (!record.card.classList.contains("is-face-up")) record.glyph.textContent = "";
    }, COVER_MS);
    coverTimers.set(index, timer);
  }

  function cancelHold() {
    if (!hold) return;
    if (hold.timer) clearTimeout(hold.timer);
    if (hold.seq > handledMismatchSeq) handledMismatchSeq = hold.seq;
    hold = null;
  }

  function beginHold(mismatch, focusIndex) {
    cancelHold();
    handledMismatchSeq = mismatch.seq;
    hold = {
      seq: mismatch.seq,
      indices: mismatch.indices.slice(),
      symbols: mismatch.symbols.slice(),
      focusIndex: typeof focusIndex === "number" ? focusIndex : null,
      timer: 0,
    };
    hold.timer = setTimeout(() => {
      if (destroyed || !hold || hold.seq !== mismatch.seq) return;
      const restoreIndex = hold.focusIndex;
      hold = null;
      paint();
      if (!keyboardIntent) return;
      const active = typeof document !== "undefined" ? document.activeElement : null;
      const lost = !active || active === document.body || active === document.documentElement || active === status
        || (active.classList && active.classList.contains("md-card")
          && (active.disabled || active.getAttribute("aria-disabled") === "true"));
      if (!lost) return;
      if (myTurnNow() && !submitting) {
        if (restoreIndex !== null && canPlayIndex(restoreIndex) && focusCard(restoreIndex)) return;
        if (focusFirstActionable()) return;
      }
      focusStatus();
    }, HOLD_MS);
  }

  // ----------------------------------------------------------------- focus
  function focusCard(index) {
    const record = cards[index];
    if (!record || destroyed || record.card.isConnected === false || record.card.disabled) return false;
    try {
      record.card.focus({ preventScroll: true });
    } catch {
      try {
        record.card.focus();
      } catch {
        return false;
      }
    }
    return true;
  }

  function focusStatus() {
    if (destroyed || status.isConnected === false) return false;
    try {
      status.focus({ preventScroll: true });
    } catch {
      try {
        status.focus();
      } catch {
        return false;
      }
    }
    return true;
  }

  function focusFirstActionable() {
    for (let index = 0; index < CARD_COUNT; index += 1) {
      const record = cards[index];
      if (!record.card.disabled && record.card.getAttribute("aria-disabled") !== "true" && canPlayIndex(index)) {
        return focusCard(index);
      }
    }
    return false;
  }

  function restoreKeyboardFocus() {
    if (destroyed || !myTurnNow() || hold || submitting) return;
    const active = typeof document !== "undefined" ? document.activeElement : null;
    const lost = !active || active === document.body || active === document.documentElement || active === status
      || (active.classList && active.classList.contains("md-card")
        && (active.disabled || active.getAttribute("aria-disabled") === "true"));
    if (!lost) return;
    focusFirstActionable();
  }

  function focusTargetFor(index) {
    if (destroyed) return "status";
    if (hold && hold.indices.includes(index)) return index;
    if (canPlayIndex(index)) return index;
    for (let offset = 1; offset <= CARD_COUNT; offset += 1) {
      const candidate = (index + offset) % CARD_COUNT;
      if (canPlayIndex(candidate)) return candidate;
    }
    return "status";
  }

  // ------------------------------------------------------------- submission
  function onCardClick(event, index) {
    if (destroyed || !currentRoom) return;
    const record = cards[index];
    const playable = canPlayIndex(index) && record && !record.card.disabled;
    if (!playable) {
      if (event && typeof event.preventDefault === "function") event.preventDefault();
      return;
    }
    awaiting = {
      index,
      keyboard: event?.detail === 0,
      revision: isInt(currentRoom.revision) ? currentRoom.revision : null,
      roomId: currentRoom.id ?? "",
    };
    submitting = true;
    paint(); // lock the board immediately; api.move may resolve synchronously
    let outcome;
    try {
      outcome = api.move({ index });
    } catch {
      awaiting = null;
      submitting = false;
      paint();
      return;
    }
    Promise.resolve(outcome).then(ok => {
      if (destroyed || ok || !awaiting) return;
      awaiting = null;
      submitting = false;
      paint();
    }).catch(() => {
      if (destroyed || !awaiting) return;
      awaiting = null;
      submitting = false;
      paint();
    });
  }

  // ---------------------------------------------------------------- paint
  function paint() {
    if (destroyed || !currentRoom) return;
    const phase = phaseNow();
    const view = currentView;
    const pvp = isPvpRoom();
    const spectator = pvp && pvpSpectator();
    const mySeat = pvpMySeat();
    const names = pvp ? seatNames() : ["你", "伙伴"];
    const finished = isFinishedNow();
    const playing = phase === "playing" && view.status === "playing" && !finished;
    const myTurn = playing && myTurnNow();
    const blocked = Boolean(hold) || submitting;
    const totalPairs = view.totalPairs;
    const pairsFound = Math.max(0, Math.min(totalPairs, view.pairsFound));

    stage.classList.toggle("is-complete", finished);
    stage.classList.toggle("is-paused", phase === "paused");
    stage.classList.toggle("is-hold", Boolean(hold));
    stage.classList.toggle("is-finished", finished);

    cards.forEach((record, index) => {
      const card = view.cards[index];
      const matched = card.state === "matched" && Boolean(card.symbol);
      const isOpen = card.state === "open" && Boolean(card.symbol);
      const holdPos = hold ? hold.indices.indexOf(index) : -1;
      const inHold = holdPos >= 0;
      const symbol = matched || isOpen ? card.symbol : (inHold ? hold.symbols[holdPos] : "");
      const faceUp = Boolean(symbol) && (matched || isOpen || inHold);
      const mismatchShown = inHold && !matched && !isOpen;
      const hintedHere = Boolean(view.hint) && view.hint.indices.includes(index) && !faceUp;
      const actionable = playing && myTurn && !spectator && !blocked && !matched && !isOpen;

      record.card.classList.toggle("is-face-up", faceUp);
      record.card.classList.toggle("is-matched", matched);
      record.card.classList.toggle("is-open", isOpen);
      record.card.classList.toggle("is-mismatch", mismatchShown);
      record.card.classList.toggle("is-hinted", hintedHere);
      record.card.classList.toggle("is-locked", !actionable);
      record.card.dataset.state = faceUp ? (matched ? "matched" : isOpen ? "open" : "mismatch") : "hidden";
      record.card.dataset.symbol = faceUp ? symbol : "";

      if (faceUp) {
        clearCoverTimer(index);
        if (record.glyph.textContent !== symbol) record.glyph.textContent = symbol;
        applyTone(record.card, symbol);
      } else if (record.glyph.textContent) {
        scheduleGlyphClear(index);
      }

      let label;
      if (matched) label = `${positionText(index)}，已配对，图案「${symbol}」`;
      else if (isOpen) label = `${positionText(index)}，已翻开，图案「${symbol}」`;
      else if (mismatchShown) label = `${positionText(index)}，翻开了，图案「${symbol}」，不是一对`;
      else if (actionable) label = `${positionText(index)}，未翻开${hintedHere ? "，提示位置" : ""}，可以翻牌；按 Enter 翻牌`;
      else if (hintedHere) label = `${positionText(index)}，未翻开，提示位置，现在不能翻牌`;
      else label = `${positionText(index)}，未翻开，现在不能翻牌`;
      if (record.card.getAttribute("aria-label") !== label) record.card.setAttribute("aria-label", label);
      record.card.setAttribute("aria-disabled", String(!actionable));

      // The host re-applies disabled state from data-game-disabled on every
      // availability sync, so keep that attribute accurate for non-actionable
      // cards.  Mismatch cards stay focusable during the short local hold.
      if (actionable) {
        if (record.card.disabled !== submitting) record.card.disabled = submitting;
        if (record.card.dataset.gameDisabled !== undefined) delete record.card.dataset.gameDisabled;
      } else if (inHold) {
        if (record.card.disabled !== false) record.card.disabled = false;
        if (record.card.dataset.gameDisabled !== undefined) delete record.card.dataset.gameDisabled;
      } else {
        if (record.card.disabled !== true) record.card.disabled = true;
        if (record.card.dataset.gameDisabled !== "true") record.card.dataset.gameDisabled = "true";
      }
    });

    // ---- progress + pips
    progressStrong.textContent = String(pairsFound);
    progressTotal.textContent = ` / ${totalPairs}`;
    fill.style.width = `${totalPairs ? Math.round((pairsFound / totalPairs) * 100) : 0}%`;
    track.setAttribute("aria-valuemax", String(totalPairs));
    track.setAttribute("aria-valuenow", String(pairsFound));
    track.setAttribute("aria-label", `已找到 ${pairsFound} / ${totalPairs} 对`);
    const matchedSymbols = [];
    const seenSymbols = new Set();
    view.cards.forEach(item => {
      if (item.state === "matched" && item.symbol && !seenSymbols.has(item.symbol)) {
        seenSymbols.add(item.symbol);
        matchedSymbols.push(item.symbol);
      }
    });
    pipNodes.forEach((pip, index) => {
      const symbol = matchedSymbols[index] || "";
      pip.item.classList.toggle("is-filled", Boolean(symbol));
      if (symbol) applyTone(pip.item, symbol);
      if (pip.glyph.textContent !== symbol) pip.glyph.textContent = symbol;
    });
    setText(meta, `翻牌 ${view.flips} 次 · 尝试配对 ${view.moves} 次`);

    // ---- players
    const activePlay = playing;
    const turnSeat = activePlay ? (view.next === "ai" ? 1 : 0) : null;
    const winnerSeat = finished ? (view.status === "user_won" ? 0 : view.status === "bot_won" ? 1 : null) : null;
    const drawn = finished && view.status === "draw";
    for (const seat of [0, 1]) {
      const record = seat === 0 ? humanCard : aiCard;
      const name = names[seat];
      const mine = pvp ? mySeat === seat : seat === 0;
      const active = activePlay && turnSeat === seat;
      const winner = winnerSeat === seat;
      let tag = "";
      if (finished) tag = drawn ? "平局" : winner ? "获胜" : "";
      else if (phase === "paused") tag = "";
      else if (active) tag = mine ? (submitting ? "翻牌中" : "该你了") : "翻牌中";
      else if (mine) tag = "等待中";
      setText(record.name, name);
      // Long seat names are ellipsized by CSS on narrow cards; keep the full
      // name available as a native tooltip (the group aria-label also has it).
      if (record.name.title !== name) record.name.title = name;
      record.self.hidden = !(pvp && mine);
      setText(record.order, pvp ? (seat === 0 ? "先手 · 席 0" : "后手 · 席 1") : (seat === 0 ? "先手" : "后手"));
      setText(record.tag, tag);
      const score = seat === 0 ? view.scores.human : view.scores.ai;
      setText(record.number, String(score));
      record.item.classList.toggle("is-turn", active);
      record.item.classList.toggle("is-mine", mine);
      record.item.classList.toggle("is-winner", winner);
      record.item.setAttribute("aria-label",
        `${name}${pvp && mine ? "（你）" : ""}，${record.order.textContent}，${score} 分，${tag || (finished ? "已结束" : "等待")}`);
    }

    setText(intro, pvp
      ? `${names[0]} 先手，${names[1]} 后手。配对成功得 1 分并继续翻，配错就换对方；八对翻完，分数高者获胜。`
      : SOLO_INTRO);

    // ---- status + hint
    setText(status, statusLine());
    status.dataset.tone = statusTone();
    const showHint = Boolean(view.hint) && phase === "playing" && !finished;
    hintBox.hidden = !showHint;
    setText(hintText, showHint ? view.hint.text : "");

    // ---- machine-readable state for tests / CSS hooks
    stage.dataset.phase = phase;
    stage.dataset.status = view.status;
    stage.dataset.next = view.next;
    stage.dataset.pvp = String(pvp);
    stage.dataset.myTurn = String(pvp ? myTurn : (phase === "playing" && view.status === "playing" && view.next === "human"));
    stage.dataset.mySeat = pvp && mySeat !== null ? String(mySeat) : "";
    stage.dataset.spectator = String(Boolean(spectator));
    stage.dataset.hold = String(Boolean(hold));
    stage.dataset.pending = String(Boolean(submitting));
    stage.dataset.humanScore = String(view.scores.human);
    stage.dataset.aiScore = String(view.scores.ai);
    stage.dataset.turnSeat = pvp && activePlay ? String(turnSeat) : "";
    board.dataset.playing = String(Boolean(myTurn && !blocked && !spectator));
  }

  // ---------------------------------------------------------------- update
  function update(nextRoom) {
    if (destroyed || !nextRoom || typeof nextRoom !== "object") return;
    const nextId = typeof nextRoom.id === "string" ? nextRoom.id : "";
    const sameRoom = lastRoomId !== "" && nextId === lastRoomId;
    const revision = isInt(nextRoom.revision) ? nextRoom.revision : null;
    // Ignore a late projection older than the state already painted.
    if (sameRoom && revision !== null && lastRevision !== null && revision < lastRevision) return;

    if (!sameRoom) {
      cancelHold();
      clearCoverTimers();
      handledMismatchSeq = 0;
      lastRevision = null;
      submitting = false;
      awaiting = null;
      cards.forEach(record => { record.glyph.textContent = ""; });
    }

    // A response to our own submission is recognised by a new revision; a poll
    // still showing the pre-move revision must not consume it.
    const arrived = awaiting && (
      !sameRoom || revision === null || awaiting.revision === null
      || revision !== awaiting.revision || awaiting.roomId !== nextId
    ) ? awaiting : null;

    lastRoomId = nextId;
    if (revision !== null) lastRevision = revision;
    currentRoom = nextRoom;
    currentPhase = typeof nextRoom.phase === "string" ? nextRoom.phase : "playing";
    const view = normalizeView(nextRoom.view);
    currentView = view;

    const playing = currentPhase === "playing" && view.status === "playing" && !view.finished;
    if (!playing || view.mismatch === null) {
      if (hold) cancelHold();
    } else {
      const mismatch = view.mismatch;
      if (hold && hold.seq === mismatch.seq) {
        // Same mismatch seen again by polling: keep the original timer rather
        // than extending or replaying the 0.9s preview.
      } else if (mismatch.seq > handledMismatchSeq) {
        const focusIndex = arrived && arrived.keyboard ? arrived.index : null;
        beginHold(mismatch, focusIndex);
      } else if (hold && hold.seq !== mismatch.seq) {
        cancelHold();
      }
    }

    if (arrived && awaiting === arrived) {
      awaiting = null;
      submitting = false;
    }

    paint();

    if (arrived && arrived.keyboard) {
      const target = focusTargetFor(arrived.index);
      queueMicrotask(() => {
        if (destroyed) return;
        if (typeof target === "number") focusCard(target);
        else if (target === "status") focusStatus();
      });
    } else if (keyboardIntent && myTurnNow() && !hold && !submitting) {
      restoreKeyboardFocus();
    }
  }

  // ---------------------------------------------------------------- events
  function onDocumentKeydown(event) {
    if (destroyed || !event) return;
    const key = event.key;
    if (key === "Tab" || key === "Enter" || key === " " || key === "Spacebar") {
      const target = event.target;
      const inStage = target === undefined || target === null
        || target === document.body || target === document.documentElement
        || (typeof stage.contains === "function" && stage.contains(target));
      if (inStage) keyboardIntent = true;
    }
  }

  function onDocumentPointerDown() {
    keyboardIntent = false;
  }

  if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
    document.addEventListener("keydown", onDocumentKeydown);
    document.addEventListener("pointerdown", onDocumentPointerDown, true);
  }

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    cancelHold();
    clearCoverTimers();
    awaiting = null;
    submitting = false;
    currentRoom = null;
    if (typeof document !== "undefined" && typeof document.removeEventListener === "function") {
      document.removeEventListener("keydown", onDocumentKeydown);
      document.removeEventListener("pointerdown", onDocumentPointerDown, true);
    }
  }

  update(room);
  return { update, destroy };
}

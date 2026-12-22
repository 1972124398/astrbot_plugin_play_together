// 记忆翻牌 renderer: 4x4 cards, 3D flips and a short local mismatch preview.
// The server remains authoritative; this module only submits {"flip": index}.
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

function isInt(value) {
  return typeof value === "number" && Number.isInteger(value);
}

function clampInt(value, low, high, fallback = low) {
  if (typeof value !== "number" || !Number.isFinite(value)) return fallback;
  return Math.min(high, Math.max(low, Math.round(value)));
}

function positionText(index) {
  return `第 ${Math.floor(index / COLS) + 1} 行第 ${index % COLS + 1} 列`;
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
  const fallbackOne = cards[first]?.symbol || "";
  const fallbackTwo = cards[second]?.symbol || "";
  const left = one || fallbackOne;
  const right = two || fallbackTwo;
  if (!left || !right) return null;
  return { seq: isInt(raw.seq) ? raw.seq : 0, indices: [first, second], symbols: [left, right] };
}

function normalizeHint(raw) {
  if (!raw || typeof raw !== "object") return null;
  const indices = raw.indices;
  const text = typeof raw.text === "string" ? raw.text.trim() : "";
  if (!Array.isArray(indices) || indices.length !== 2 || !isInt(indices[0]) || !isInt(indices[1])) return null;
  const [first, second] = indices;
  if (first === second || first < 0 || second < 0 || first >= CARD_COUNT || second >= CARD_COUNT) return null;
  if (!text) return null;
  return { indices: [first, second], symbol: typeof raw.symbol === "string" ? raw.symbol : "", text };
}

function buildStatus(model) {
  const { phase, event, hint, hold, pairsFound, totalPairs, moves, flips, best } = model;
  const indices = Array.isArray(event.indices) ? event.indices.filter(isInt) : [];
  const winText = () => {
    const record = event.new_best ? "刷新了最佳纪录！" : (best !== null ? `最佳纪录 ${best} 步。` : "");
    return `八对全部配对成功！用了 ${moves} 步、翻牌 ${flips} 次。${record}`;
  };
  if (phase === "finished") {
    if (event.type === "win" || pairsFound >= totalPairs) return winText();
    return `这一局先收在这里：已配对 ${pairsFound}/${totalPairs} 对，用了 ${moves} 步。点“再翻一局”可以重新洗牌。`;
  }
  if (phase === "paused") {
    return `已暂停。已配对 ${pairsFound}/${totalPairs} 对，用了 ${moves} 步，继续游戏后接着翻牌。`;
  }
  if (event.type === "mismatch" && indices.length === 2) {
    const symbols = Array.isArray(event.symbols) ? event.symbols : [];
    const pair = `${symbols[0] || "?"} 和 ${symbols[1] || "?"}`;
    if (hold && hold.seq === event.seq) return `不是一对：${pair}。记住它们的位置，牌马上盖回去。`;
    return `两张牌已经盖回去了：${pair}不是一对。记住它们的位置，再翻一张开始新的一对。`;
  }
  if (event.type === "first_flip" && indices.length === 1) {
    return `翻开了${positionText(indices[0])}的「${event.symbol || "?"}」，再翻一张看看能不能配上。`;
  }
  if (event.type === "match" && indices.length === 2) {
    return `配对成功：${positionText(indices[0])}和${positionText(indices[1])}都是「${event.symbol || "?"}」。已找到 ${pairsFound}/${totalPairs} 对。`;
  }
  if (event.type === "win" && indices.length === 2) {
    const record = event.new_best ? "刷新了最佳纪录！" : (best !== null ? `最佳纪录 ${best} 步。` : "");
    return `配对成功！${positionText(indices[0])}和${positionText(indices[1])}都是「${event.symbol || "?"}」。八对全部找齐，用了 ${moves} 步、翻牌 ${flips} 次。${record}`;
  }
  if (event.type === "hint") {
    return hint ? `提示：${hint.text}` : "提示已更新，看看标出的两张牌。";
  }
  if (pairsFound >= totalPairs) return `八对全部配对完成，用了 ${moves} 步。点“再翻一局”可以重新洗牌。`;
  return "翻开两张牌，找出藏起来的八对图案。翻第二张才算一步。";
}

export function render(root, room, api) {
  const stage = el("section", "memory-stage");
  stage.setAttribute("aria-label", "记忆翻牌");

  // ------------------------------------------------------------------ HUD
  const side = el("div", "memory-side");
  const progress = el("div", "memory-progress");
  const progressTop = el("div", "memory-progress-top");
  const progressTitle = el("span", "memory-progress-title", "配对进度");
  const progressCount = el("span", "memory-progress-count");
  const progressStrong = el("strong", "", "0");
  const progressTotal = el("span", "memory-progress-total", ` / ${TOTAL_PAIRS}`);
  progressCount.append(progressStrong, progressTotal);
  progressTop.append(progressTitle, progressCount);

  const track = el("div", "memory-progress-track");
  track.setAttribute("role", "progressbar");
  track.setAttribute("aria-valuemin", "0");
  track.setAttribute("aria-valuemax", String(TOTAL_PAIRS));
  track.setAttribute("aria-valuenow", "0");
  track.setAttribute("aria-label", `已找到 0 / ${TOTAL_PAIRS} 对`);
  const fill = el("span", "memory-progress-fill");
  track.append(fill);

  const pips = el("ol", "memory-pips");
  pips.setAttribute("aria-hidden", "true");
  const pipNodes = Array.from({ length: TOTAL_PAIRS }, () => {
    const item = el("li", "memory-pip");
    const glyph = el("span", "memory-pip-glyph");
    item.append(glyph);
    pips.append(item);
    return { item, glyph };
  });
  progress.append(progressTop, track, pips);

  const stats = el("dl", "memory-stats");
  const makeStat = (label, extra = "") => {
    const wrap = el("div", `memory-stat${extra ? ` ${extra}` : ""}`);
    const value = el("dd", "", "0");
    wrap.append(el("dt", "", label), value);
    stats.append(wrap);
    return value;
  };
  const movesValue = makeStat("步数");
  const flipsValue = makeStat("翻牌");
  const bestValue = makeStat("最佳", "memory-stat-best");

  const foot = el("div", "memory-foot");
  const status = el("p", "memory-status");
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  status.setAttribute("aria-atomic", "true");
  status.tabIndex = -1;
  const hintBox = el("p", "memory-hint");
  hintBox.hidden = true;
  const hintLabel = el("span", "memory-hint-label", "提示");
  const hintText = el("span", "memory-hint-text");
  hintBox.append(hintLabel, hintText);
  foot.append(status, hintBox);
  side.append(progress, stats, foot);

  // ---------------------------------------------------------------- board
  const boardWrap = el("div", "memory-board-wrap");
  const board = el("div", "memory-board");
  board.setAttribute("role", "group");
  board.setAttribute("aria-label", "记忆翻牌棋盘，4 行 4 列，共 16 张牌");

  const cards = Array.from({ length: CARD_COUNT }, (_, index) => {
    const card = el("button", "memory-card");
    card.type = "button";
    card.dataset.index = String(index);
    const inner = el("span", "memory-card-inner");
    const back = el("span", "memory-card-face memory-card-back");
    back.setAttribute("aria-hidden", "true");
    const backFrame = el("span", "memory-back-frame");
    const backMark = el("span", "memory-back-mark", "❖");
    back.append(backFrame, backMark);
    const front = el("span", "memory-card-face memory-card-front");
    front.setAttribute("aria-hidden", "true");
    const frontFrame = el("span", "memory-front-frame");
    const glyph = el("span", "memory-face-glyph");
    front.append(frontFrame, glyph);
    const seal = el("span", "memory-match-seal", "✓");
    seal.setAttribute("aria-hidden", "true");
    inner.append(back, front);
    card.append(inner, seal);
    card.addEventListener("click", event => onCardClick(event, index));
    board.append(card);
    return { card, glyph };
  });
  boardWrap.append(board);
  stage.append(side, boardWrap);
  root.append(stage);

  // ---------------------------------------------------------------- state
  let destroyed = false;
  let currentRoom = null;
  let hold = null; // { seq, indices, symbols, timer, focusIndex }
  let handledMismatchSeq = 0; // never replay an expired mismatch for this room
  let lastRoomId = "";
  let lastRevision = null;
  let submitting = false;
  let awaiting = null; // { index, keyboard, revision, roomId }
  const coverTimers = new Map();

  function focusCard(index) {
    const record = cards[index];
    if (!record || destroyed || !record.card.isConnected || record.card.disabled) return;
    try {
      record.card.focus({ preventScroll: true });
    } catch {
      record.card.focus();
    }
  }

  function focusStatus() {
    if (destroyed || !status.isConnected) return;
    try {
      status.focus({ preventScroll: true });
    } catch {
      status.focus();
    }
  }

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
      const active = document.activeElement;
      if (restoreIndex !== null && (active === document.body || !board.contains(active))) focusCard(restoreIndex);
    }, HOLD_MS);
  }

  function focusTargetFor(index) {
    const record = cards[index];
    if (hold && hold.indices.includes(index) && record && !record.card.disabled) return index;
    if (record && !record.card.disabled && record.card.getAttribute("aria-disabled") !== "true") return index;
    for (let offset = 1; offset <= CARD_COUNT; offset += 1) {
      const candidate = (index + offset) % CARD_COUNT;
      const node = cards[candidate].card;
      if (!node.disabled && node.getAttribute("aria-disabled") !== "true") return candidate;
    }
    return "status";
  }

  function onCardClick(event, index) {
    if (destroyed || !currentRoom) return;
    const node = cards[index].card;
    const playable = currentRoom.phase === "playing" && !hold && !submitting
      && !node.disabled && node.getAttribute("aria-disabled") !== "true";
    if (!playable) {
      event.preventDefault();
      return;
    }
    awaiting = {
      index,
      keyboard: event.detail === 0,
      revision: isInt(currentRoom.revision) ? currentRoom.revision : null,
      roomId: currentRoom.id ?? "",
    };
    submitting = true;
    paint(); // lock the board immediately; the shared send() also disables controls
    let outcome;
    try {
      outcome = api.move({ flip: index });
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
    const room = currentRoom;
    const view = room.view && typeof room.view === "object" ? room.view : {};
    const phase = typeof room.phase === "string" ? room.phase : "playing";
    const playing = phase === "playing";
    const normalized = normalizeCards(view);
    const totalPairs = isInt(view.total_pairs) && view.total_pairs > 0 ? view.total_pairs : TOTAL_PAIRS;
    const pairsFound = clampInt(view.pairs_found, 0, totalPairs, 0);
    const moves = clampInt(view.moves, 0, Number.MAX_SAFE_INTEGER, 0);
    const flips = clampInt(view.flips, 0, Number.MAX_SAFE_INTEGER, 0);
    const best = isInt(view.best_moves) && view.best_moves >= 0 ? view.best_moves : null;
    const hint = normalizeHint(view.hint);
    const event = view.last_event && typeof view.last_event === "object" ? view.last_event : {};
    const hinted = hint ? new Set(hint.indices) : new Set();
    const blocked = Boolean(hold) || submitting;

    stage.dataset.phase = phase;
    stage.classList.toggle("is-complete", pairsFound >= totalPairs);
    stage.classList.toggle("is-locked", blocked);

    cards.forEach((record, index) => {
      const card = normalized[index];
      const serverSymbol = card.state === "matched" || card.state === "open" ? card.symbol : "";
      const matched = card.state === "matched" && Boolean(serverSymbol);
      const isOpen = card.state === "open" && Boolean(serverSymbol);
      const holdPos = hold ? hold.indices.indexOf(index) : -1;
      const inHold = holdPos >= 0;
      const symbol = matched || isOpen ? serverSymbol : (inHold ? hold.symbols[holdPos] : "");
      const faceUp = Boolean(symbol) && (matched || isOpen || inHold);
      const mismatchShown = inHold && !matched && !isOpen;
      const hintedHere = Boolean(hint) && hinted.has(index) && !matched && !isOpen;
      const actionable = playing && !blocked && !matched && !isOpen;

      record.card.classList.toggle("is-face-up", faceUp);
      record.card.classList.toggle("is-matched", matched);
      record.card.classList.toggle("is-open", isOpen);
      record.card.classList.toggle("is-mismatch", mismatchShown);
      record.card.classList.toggle("is-hinted", hintedHere && !faceUp);
      record.card.classList.toggle("is-locked", !actionable);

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
      else if (hintedHere) label = `${positionText(index)}，未翻开，提示位置`;
      else label = `${positionText(index)}，未翻开`;
      if (record.card.getAttribute("aria-label") !== label) record.card.setAttribute("aria-label", label);
      record.card.setAttribute("aria-disabled", String(!actionable));

      if (matched || isOpen || !playing) {
        record.card.disabled = true;
        record.card.dataset.gameDisabled = "true";
      } else if (hold) {
        // Keep the mismatch cards focusable while they are held so keyboard
        // users do not lose their place. The click guard blocks every card
        // during the hold, and the public page may still disable them while a
        // request is in flight.
        record.card.disabled = false;
        delete record.card.dataset.gameDisabled;
      } else {
        record.card.disabled = submitting;
        delete record.card.dataset.gameDisabled;
      }
    });

    progressStrong.textContent = String(pairsFound);
    progressTotal.textContent = ` / ${totalPairs}`;
    fill.style.width = `${totalPairs ? Math.round((pairsFound / totalPairs) * 100) : 0}%`;
    track.setAttribute("aria-valuemax", String(totalPairs));
    track.setAttribute("aria-valuenow", String(pairsFound));
    track.setAttribute("aria-label", `已找到 ${pairsFound} / ${totalPairs} 对`);

    const matchedSymbols = [];
    const seenSymbols = new Set();
    normalized.forEach(card => {
      if (card.state === "matched" && card.symbol && !seenSymbols.has(card.symbol)) {
        seenSymbols.add(card.symbol);
        matchedSymbols.push(card.symbol);
      }
    });
    pipNodes.forEach((pip, index) => {
      const symbol = matchedSymbols[index] || "";
      pip.item.classList.toggle("is-filled", Boolean(symbol));
      if (symbol) applyTone(pip.item, symbol);
      if (pip.glyph.textContent !== symbol) pip.glyph.textContent = symbol;
    });

    movesValue.textContent = String(moves);
    flipsValue.textContent = String(flips);
    bestValue.textContent = best === null ? "—" : String(best);
    bestValue.classList.toggle("is-record", best !== null);

    if (hint && phase !== "finished") {
      hintBox.hidden = false;
      if (hintText.textContent !== hint.text) hintText.textContent = hint.text;
    } else {
      hintBox.hidden = true;
      hintText.textContent = "";
    }

    const text = buildStatus({ phase, event, hint, hold, pairsFound, totalPairs, moves, flips, best });
    if (status.textContent !== text) status.textContent = text;
  }

  // ---------------------------------------------------------------- update
  function update(nextRoom) {
    if (destroyed || !nextRoom || typeof nextRoom !== "object" || !nextRoom.view) return;
    const sameRoom = nextRoom.id === lastRoomId;
    const revision = isInt(nextRoom.revision) ? nextRoom.revision : null;
    // Ignore a late projection that is older than the state already painted.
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

    // A response to our own submission is recognised by a new revision; a
    // poll that still shows the pre-move revision must not consume it.
    const arrived = awaiting && (
      !sameRoom || revision === null || awaiting.revision === null
      || revision !== awaiting.revision || awaiting.roomId !== (nextRoom.id ?? "")
    ) ? awaiting : null;

    lastRoomId = nextRoom.id ?? "";
    if (revision !== null) lastRevision = revision;
    currentRoom = nextRoom;

    const phase = typeof nextRoom.phase === "string" ? nextRoom.phase : "playing";
    const normalized = normalizeCards(nextRoom.view);
    const mismatch = normalizeMismatch(nextRoom.view.last_mismatch, normalized);

    if (phase !== "playing") {
      cancelHold();
    } else if (mismatch) {
      if (hold && hold.seq === mismatch.seq) {
        // Same mismatch seen again by polling: keep the original timer rather
        // than extending or replaying the 0.9s preview.
      } else if (mismatch.seq > handledMismatchSeq) {
        const focusIndex = arrived && arrived.keyboard ? arrived.index : null;
        beginHold(mismatch, focusIndex);
      } else if (hold && hold.seq !== mismatch.seq) {
        cancelHold();
      }
    } else if (hold) {
      // The server has moved on (or the mismatch was cleared): trust it now.
      cancelHold();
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
    }
  }

  function destroy() {
    destroyed = true;
    cancelHold();
    clearCoverTimers();
    awaiting = null;
    submitting = false;
    currentRoom = null;
  }

  update(room);
  return { update, destroy };
}

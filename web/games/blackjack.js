// 21 点 (Blackjack) table renderer.
//
// The server owns every rule: this module only draws the explicit public view
// of a room and submits {"action": "hit"} / {"action": "stand"} through
// api.move(...).  It never sees the deck or the dealer's hole card while the
// player is still acting.  Buttons live for the whole room and are patched on
// every update so keyboard focus and the shared busy-state sync stay stable;
// cards are only rebuilt when a hand actually changes, which gives new cards a
// short deal animation and the hole card a restrained reveal flip.
import { el } from "../ui.js";

const BLACKJACK = 21;
const MAX_CARDS = 52;
const DECK_POINTS_CEILING = 52 * 11;

const SUIT_SYMBOLS = { spades: "♠", hearts: "♥", diamonds: "♦", clubs: "♣" };
const SUIT_NAMES = { spades: "黑桃", hearts: "红桃", diamonds: "方块", clubs: "梅花" };
const RANK_VALUES = {
  A: 11, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6, 7: 7, 8: 8, 9: 9, 10: 10, J: 10, Q: 10, K: 10,
};
const STATUS_OUTCOMES = { won: "user_won", lost: "bot_won", draw: "draw", stopped: "stopped" };
const OUTCOMES = new Set(["user_won", "bot_won", "draw", "stopped"]);
const SERVER_STATUSES = new Set(["playing", "won", "lost", "draw", "stopped"]);
const EVENT_TYPES = new Set(["start", "hit", "stand", "natural", "bust", "concede"]);
const OUTCOME_TEXT = { user_won: "你赢了", bot_won: "庄家赢了", draw: "平局", stopped: "本局已收起" };
const CORRUPT_MESSAGE = "牌桌数据似乎不完整，这一手暂时无法操作；可以点“更多 → 结束本局”，再开一局。";
const DEFAULT_PLAYING_MESSAGE = "轮到你：要牌还是停牌？";
const PAUSED_MESSAGE = "这一局已暂停，点下方「继续游戏」接着打。";
const WAITING_MESSAGE = "正在同步牌桌…";
const AGAIN_HINT = "想再来一局？点下方「再来一局」";

const hasOwn = (object, key) => Object.prototype.hasOwnProperty.call(object, key);

function isInt(value) {
  return typeof value === "number" && Number.isInteger(value);
}

function clampInt(value, low, high, fallback) {
  if (!isInt(value) || value < low || value > high) return fallback;
  return value;
}

function cleanText(value, limit = 600) {
  if (typeof value !== "string") return "";
  const trimmed = value.trim();
  if (!trimmed) return "";
  if (trimmed.length <= limit) return trimmed;
  return `${trimmed.slice(0, Math.max(0, limit - 1)).trimEnd()}…`;
}

function prefersReducedMotion() {
  try {
    return typeof globalThis.matchMedia === "function"
      && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

function setText(node, value) {
  const text = value === null || value === undefined ? "" : String(value);
  if (node.textContent !== text) node.textContent = text;
}

function setAttr(node, name, value) {
  if (node.getAttribute(name) !== value) node.setAttribute(name, value);
}

// ------------------------------------------------------------------ normalize
function normalizeCard(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const rank = typeof raw.rank === "string" && hasOwn(RANK_VALUES, raw.rank) ? raw.rank : "";
  const suit = typeof raw.suit === "string" && hasOwn(SUIT_SYMBOLS, raw.suit) ? raw.suit : "";
  if (!rank || !suit) return null;
  const symbol = SUIT_SYMBOLS[suit];
  return {
    rank,
    suit,
    symbol,
    value: RANK_VALUES[rank],
    red: suit === "hearts" || suit === "diamonds",
    label: `${symbol}${rank}`,
    name: `${SUIT_NAMES[suit]}${rank}`,
  };
}

function normalizeHand(raw, limit = MAX_CARDS) {
  if (!Array.isArray(raw)) return [];
  const hand = [];
  for (const item of raw) {
    if (hand.length >= limit) break;
    const card = normalizeCard(item);
    if (card) hand.push(card);
  }
  return hand;
}

function totalOf(hand) {
  let total = 0;
  let aces = 0;
  for (const card of hand) {
    if (card.rank === "A") {
      aces += 1;
      total += 11;
    } else {
      total += RANK_VALUES[card.rank];
    }
  }
  while (total > BLACKJACK && aces > 0) {
    total -= 10;
    aces -= 1;
  }
  return total;
}

function softOf(hand) {
  let base = 0;
  let aces = 0;
  for (const card of hand) {
    if (card.rank === "A") {
      aces += 1;
      base += 1;
    } else {
      base += RANK_VALUES[card.rank];
    }
  }
  return aces > 0 && base + 10 <= BLACKJACK;
}

function normalizeEvent(raw) {
  const event = { seq: 0, type: "start", card: null, dealerDrew: [], winner: "", outcome: "", auto: false };
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return event;
  if (isInt(raw.seq) && raw.seq >= 0) event.seq = raw.seq;
  if (typeof raw.type === "string" && EVENT_TYPES.has(raw.type)) event.type = raw.type;
  const card = normalizeCard(raw.card);
  if (card) event.card = card;
  if (Array.isArray(raw.dealer_drew)) event.dealerDrew = normalizeHand(raw.dealer_drew, 20);
  if (raw.winner === "player" || raw.winner === "dealer" || raw.winner === "both") event.winner = raw.winner;
  if (typeof raw.outcome === "string" && OUTCOMES.has(raw.outcome)) event.outcome = raw.outcome;
  event.auto = raw.auto === true;
  return event;
}

function cardAria(card) {
  if (card.rank === "A") return `${card.name}，可算 1 或 11 点`;
  return `${card.name}，${RANK_VALUES[card.rank]} 点`;
}

function scoreLine(ended, serverEnded, playerHand, dealerHand, playerTotal, dealerTotal) {
  if (!ended) return "";
  const hasPlayer = playerHand.length > 0;
  const hasDealer = dealerHand.length > 0;
  if (hasPlayer && hasDealer) {
    return serverEnded
      ? `你 ${playerTotal} 点 · 庄家 ${dealerTotal} 点`
      : `你 ${playerTotal} 点 · 庄家明牌 ${dealerTotal} 点`;
  }
  if (hasPlayer) return `你 ${playerTotal} 点`;
  if (hasDealer) return `庄家 ${dealerTotal} 点`;
  return "";
}

function reasonLine(outcome, playerTotal, dealerTotal, lastEvent) {
  if (outcome === "stopped") return "这一手先收起来了，不计输赢。";
  if (outcome === "user_won") {
    if (lastEvent.type === "natural" || lastEvent.winner === "player") return "首两张就是自然黑杰克，漂亮！";
    if (dealerTotal > BLACKJACK) return "庄家补牌爆牌，你收下了这一手。";
    if (playerTotal === BLACKJACK) return "你正好 21 点，庄家没能追上。";
    return `你 ${playerTotal} 点，比庄家的 ${dealerTotal} 点更接近 21 点。`;
  }
  if (outcome === "bot_won") {
    if (lastEvent.type === "natural" || lastEvent.winner === "dealer") return "庄家首两张就是自然黑杰克，这手有点可惜。";
    if (playerTotal > BLACKJACK) return "你的点数超过了 21 点，爆牌了。";
    return `庄家 ${dealerTotal} 点，比你的 ${playerTotal} 点更接近 21 点。`;
  }
  if (lastEvent.type === "natural") return "双方首两张都是自然黑杰克，平分秋色。";
  return `双方都是 ${playerTotal} 点，这手平局。`;
}

function normalizeRoom(room) {
  const source = room && typeof room === "object" ? room : {};
  const rawView = source.view && typeof source.view === "object" && !Array.isArray(source.view) ? source.view : {};
  const phase = typeof source.phase === "string" && source.phase ? source.phase : "playing";
  const rawStatus = typeof rawView.status === "string" && SERVER_STATUSES.has(rawView.status) ? rawView.status : "playing";
  const serverEnded = rawStatus !== "playing";
  const roomEnded = phase === "finished";
  const ended = serverEnded || roomEnded;

  let outcome = "";
  if (ended) {
    const viewOutcome = serverEnded && typeof rawView.outcome === "string" && OUTCOMES.has(rawView.outcome)
      ? rawView.outcome : "";
    const serverOutcome = serverEnded ? (viewOutcome || STATUS_OUTCOMES[rawStatus] || "") : "";
    const roomOutcome = typeof source.outcome === "string" && OUTCOMES.has(source.outcome) ? source.outcome : "";
    outcome = viewOutcome || serverOutcome || roomOutcome || "stopped";
  }

  const playerHand = normalizeHand(rawView.player_hand);
  const dealerHand = normalizeHand(rawView.dealer_hand);
  const dealerHidden = serverEnded
    ? 0
    : clampInt(rawView.dealer_hidden, 0, MAX_CARDS, Math.max(dealerHand.length - 1, 0));
  const playerTotal = clampInt(rawView.player_total, 0, DECK_POINTS_CEILING, totalOf(playerHand));
  const dealerTotal = clampInt(rawView.dealer_total, 0, DECK_POINTS_CEILING,
    totalOf(serverEnded ? dealerHand : dealerHand.slice(0, 1)));
  const playerSoft = typeof rawView.player_soft === "boolean" ? rawView.player_soft : softOf(playerHand);
  const dealerSoft = typeof rawView.dealer_soft === "boolean"
    ? rawView.dealer_soft : softOf(serverEnded ? dealerHand : dealerHand.slice(0, 1));
  const roundCount = clampInt(rawView.round_count, 1, 9999, 1);
  const message = cleanText(rawView.message, 600);
  const lastReply = cleanText(source.last_reply, 600);
  const hintMatch = /^提示（仅供参考）：建议(要牌|停牌)/.exec(lastReply);
  const lastEvent = normalizeEvent(rawView.last_event);

  const paused = !ended && phase === "paused";
  const actionable = !ended && phase === "playing" && rawStatus === "playing";
  const canHit = Boolean(actionable && rawView.can_hit === true);
  const canStand = Boolean(actionable && rawView.can_stand === true);
  const mode = ended ? "ended" : paused ? "paused" : phase === "playing" ? "playing" : "waiting";
  const hintActive = !ended && mode === "playing" && lastReply.startsWith("提示（仅供参考）");

  let turnLabel;
  if (ended) turnLabel = OUTCOME_TEXT[outcome] || "本局已结束";
  else if (paused) turnLabel = "已暂停";
  else if (mode === "playing") turnLabel = canHit || canStand ? "轮到你" : "暂不可操作";
  else turnLabel = "结算中";

  let calloutText = "";
  if (!ended) {
    if (paused) calloutText = PAUSED_MESSAGE;
    // The full hint stays in the footer game record; the callout carries only
    // the recommendation so even a 320px screen can show it without clipping.
    else if (hintActive) calloutText = hintMatch ? `提示（仅供参考）：建议${hintMatch[1]}。` : lastReply;
    else if (message) calloutText = message;
    else if (mode === "waiting") calloutText = WAITING_MESSAGE;
    else if (canHit || canStand) calloutText = DEFAULT_PLAYING_MESSAGE;
    else calloutText = CORRUPT_MESSAGE;
  }

  const playerCardsText = playerHand.map(card => card.name).join("、");
  const dealerCardsText = dealerHand.map(card => card.name).join("、");
  const playerHandAria = playerHand.length
    ? `你的手牌：${playerCardsText}，共 ${playerTotal} 点${playerTotal > BLACKJACK ? "，爆牌" : playerSoft ? "，软牌" : ""}`
    : "你的手牌为空";
  let dealerHandAria;
  if (serverEnded) {
    dealerHandAria = dealerHand.length
      ? `庄家手牌：${dealerCardsText}，共 ${dealerTotal} 点${dealerTotal > BLACKJACK ? "，爆牌" : dealerSoft ? "，软牌" : ""}`
      : "庄家没有手牌";
  } else {
    dealerHandAria = dealerHand.length
      ? `庄家明牌：${dealerCardsText}${dealerHidden > 0 ? `，另有 ${dealerHidden} 张暗牌` : ""}`
      : "庄家没有明牌";
  }

  const resultTitle = ended ? OUTCOME_TEXT[outcome] || "本局已结束" : "";
  const resultScore = scoreLine(ended, serverEnded, playerHand, dealerHand, playerTotal, dealerTotal);
  const resultReason = ended ? reasonLine(outcome, playerTotal, dealerTotal, lastEvent) : "";
  const resultNote = ended ? (phase === "finished" ? AGAIN_HINT : "本手已结算") : "";

  return {
    phase,
    rawStatus,
    serverEnded,
    ended,
    outcome,
    mode,
    playerHand,
    dealerHand,
    dealerHidden,
    playerTotal,
    dealerTotal,
    playerSoft,
    dealerSoft,
    roundCount,
    message,
    calloutText,
    hintTitle: hintActive ? lastReply : "",
    turnLabel,
    canHit,
    canStand,
    lastEvent,
    playerHandAria,
    dealerHandAria,
    resultTitle,
    resultScore,
    resultReason,
    resultNote,
  };
}

// --------------------------------------------------------------------- render
export function render(root, room, api) {
  const stage = el("section", "bj-stage");
  stage.setAttribute("aria-label", "21 点牌桌");

  const rim = el("div", "bj-rim");
  const felt = el("div", "bj-felt");

  // ------------------------------------------------------------------ header
  const top = el("header", "bj-top");
  const brand = el("div", "bj-brand");
  const mark = el("span", "bj-mark", "♠");
  mark.setAttribute("aria-hidden", "true");
  const titles = el("div", "bj-titles");
  const kicker = el("p", "bj-kicker", "Blackjack · 21");
  const title = el("h2", "bj-title", "21 点");
  titles.append(kicker, title);
  brand.append(mark, titles);
  const topRight = el("div", "bj-top-right");
  const roundChip = el("span", "bj-round", "第 1 手");
  const turnChip = el("span", "bj-turn", "轮到你");
  turnChip.setAttribute("aria-hidden", "true");
  topRight.append(roundChip, turnChip);
  top.append(brand, topRight);

  // ------------------------------------------------------------------ badges
  function makeBadge() {
    const node = el("span", "bj-badge");
    const label = el("span", "bj-badge-label");
    const value = el("strong", "bj-badge-value");
    const tag = el("span", "bj-badge-tag");
    node.append(label, value, tag);
    return { node, label, value, tag };
  }

  const dealerBadge = makeBadge();
  const playerBadge = makeBadge();

  // -------------------------------------------------------------- hand markup
  const dealerSide = el("section", "bj-side bj-side-dealer");
  dealerSide.setAttribute("aria-label", "庄家");
  const dealerHead = el("div", "bj-side-head");
  const dealerName = el("span", "bj-side-name");
  const dealerMark = el("span", "bj-side-mark", "◆");
  dealerMark.setAttribute("aria-hidden", "true");
  dealerName.append(dealerMark, document.createTextNode("庄家"), el("small", "", "Dealer"));
  dealerHead.append(dealerName, dealerBadge.node);
  const dealerHand = el("ol", "bj-hand");
  dealerHand.dataset.role = "dealer";
  dealerHand.setAttribute("aria-label", "庄家手牌");
  dealerSide.append(dealerHead, dealerHand);

  const rail = el("div", "bj-rail");
  rail.setAttribute("aria-hidden", "true");
  rail.append(el("span", "bj-rail-diamond", "◆"), el("span", "", "庄家 17 点停牌（含软 17）"),
    el("span", "bj-rail-diamond", "◆"));

  const playerSide = el("section", "bj-side bj-side-player");
  playerSide.setAttribute("aria-label", "你");
  const playerHead = el("div", "bj-side-head");
  const playerName = el("span", "bj-side-name");
  const playerMark = el("span", "bj-side-mark", "◆");
  playerMark.setAttribute("aria-hidden", "true");
  playerName.append(playerMark, document.createTextNode("你"), el("small", "", "Player"));
  playerHead.append(playerName, playerBadge.node);
  const playerHand = el("ol", "bj-hand");
  playerHand.dataset.role = "player";
  playerHand.setAttribute("aria-label", "你的手牌");
  playerSide.append(playerHead, playerHand);

  const table = el("div", "bj-table");
  table.append(dealerSide, rail, playerSide);

  // -------------------------------------------------------------------- dock
  const dock = el("div", "bj-dock");
  const callout = el("p", "bj-callout");
  callout.setAttribute("role", "status");
  callout.setAttribute("aria-live", "polite");
  callout.setAttribute("aria-atomic", "true");

  function makeActionButton(kind, mainText, subText, ariaLabel) {
    const button = el("button", `bj-btn bj-btn-${kind}`);
    button.type = "button";
    button.setAttribute("aria-label", ariaLabel);
    const main = el("span", "bj-btn-main", mainText);
    const sub = el("span", "bj-btn-sub", subText);
    button.append(main, sub);
    return button;
  }

  const actions = el("div", "bj-actions");
  const hitButton = makeActionButton("hit", "要牌", "Hit · 再拿一张", "要牌，再拿一张牌");
  const standButton = makeActionButton("stand", "停牌", "Stand · 交给庄家", "停牌，把出牌权交给庄家");
  actions.append(hitButton, standButton);

  const result = el("div", "bj-result");
  result.hidden = true;
  result.setAttribute("role", "status");
  result.setAttribute("aria-live", "polite");
  result.setAttribute("aria-atomic", "true");
  const resultTitle = el("h3", "bj-result-title");
  const resultScore = el("p", "bj-result-score");
  const resultReason = el("p", "bj-result-reason");
  const resultNote = el("p", "bj-result-note");
  result.append(resultTitle, resultScore, resultReason, resultNote);

  dock.append(callout, actions, result);
  felt.append(top, table, dock);
  rim.append(felt);
  stage.append(rim);
  root.append(stage);

  // ------------------------------------------------------------------- state
  let destroyed = false;
  let currentRoom = room;
  let model = null;
  let pendingRequest = null;
  let lastRoomId = "";
  let lastRevision = null;
  let hasRoom = false;
  let reducedMotion = prefersReducedMotion();
  const handState = {
    dealer: { sig: "", desc: [], initial: true },
    player: { sig: "", desc: [], initial: true },
  };

  function resetHands() {
    handState.dealer = { sig: "", desc: [], initial: true };
    handState.player = { sig: "", desc: [], initial: true };
  }

  // --------------------------------------------------------------- card nodes
  function makeFaceNode(card) {
    const node = el("li", "bj-card");
    node.dataset.suit = card.suit;
    node.dataset.red = card.red ? "true" : "false";
    node.setAttribute("aria-label", cardAria(card));
    const cornerTop = el("span", "bj-card-corner bj-card-corner-top");
    cornerTop.setAttribute("aria-hidden", "true");
    cornerTop.append(el("span", "bj-card-rank", card.rank), el("span", "bj-card-suit", card.symbol));
    const pip = el("span", "bj-card-pip", card.symbol);
    pip.setAttribute("aria-hidden", "true");
    const cornerBottom = el("span", "bj-card-corner bj-card-corner-bottom");
    cornerBottom.setAttribute("aria-hidden", "true");
    cornerBottom.append(el("span", "bj-card-rank", card.rank), el("span", "bj-card-suit", card.symbol));
    node.append(cornerTop, pip, cornerBottom);
    return node;
  }

  function makeBackNode() {
    const node = el("li", "bj-card bj-card-back");
    node.setAttribute("role", "img");
    node.setAttribute("aria-label", "庄家的暗牌");
    const seal = el("span", "bj-card-back-mark", "♠");
    seal.setAttribute("aria-hidden", "true");
    node.append(seal);
    return node;
  }

  function applyAnimation(node, kind, delay) {
    if (!kind || reducedMotion) return;
    node.classList.add(kind);
    node.style.setProperty("--bj-delay", `${Math.max(0, Math.round(delay))}ms`);
  }

  // Cards are rebuilt only when the visible hand (including the count of
  // face-down cards) changes.  Newly dealt cards slide in; the deck's hole card
  // flips over when the server first reveals it after a stand or natural.
  function syncHand(role, container, next) {
    const state = handState[role];
    const cards = role === "dealer" ? next.dealerHand : next.playerHand;
    const backs = role === "dealer" ? next.dealerHidden : 0;
    const desc = [];
    for (const card of cards) desc.push(`${card.rank}|${card.suit}`);
    for (let index = 0; index < backs; index += 1) desc.push("__back__");
    const signature = desc.join(",");
    if (signature === state.sig) return;

    const previous = state.desc;
    const first = state.initial;
    const count = Math.max(desc.length, 1);
    container.style.setProperty("--bj-n", String(count));
    container.dataset.count = String(desc.length);
    const side = container.closest(".bj-side");
    if (side) side.style.setProperty("--bj-n", String(count));

    const fragment = document.createDocumentFragment();
    let faceIndex = 0;
    let faceOrder = 0;
    let revealOrder = 0;
    for (let index = 0; index < desc.length; index += 1) {
      const key = desc[index];
      let node;
      let animation = "";
      let delay = 0;
      if (key === "__back__") {
        node = makeBackNode();
        if (first) {
          animation = "is-enter";
          delay = role === "dealer" ? 280 + index * 80 : 100 + index * 80;
        }
      } else {
        const card = cards[faceIndex];
        faceIndex += 1;
        node = makeFaceNode(card);
        if (first) {
          animation = "is-enter";
          delay = role === "dealer" ? 280 + index * 80 : 60 + index * 85;
        } else if (previous[index] !== key) {
          if (role === "dealer" && previous[index] === "__back__") {
            animation = "is-reveal";
            delay = 40 + revealOrder * 90;
            revealOrder += 1;
          } else {
            animation = "is-dealt";
            delay = role === "dealer" ? 260 + faceOrder * 80 : 20 + faceOrder * 75;
            faceOrder += 1;
          }
        }
      }
      applyAnimation(node, animation, delay);
      fragment.append(node);
    }
    container.replaceChildren(fragment);
    state.sig = signature;
    state.desc = desc;
    state.initial = false;
  }

  // ------------------------------------------------------------------- paints
  function paintBadge(target, { label, value, tag, bust, soft, aria, visible }) {
    target.node.hidden = !visible;
    if (!visible) return;
    setText(target.label, label);
    setText(target.value, String(value));
    setText(target.tag, tag || "");
    target.node.classList.toggle("is-bust", Boolean(bust));
    target.node.classList.toggle("is-soft", Boolean(soft));
    setAttr(target.node, "aria-label", aria);
  }

  function paintDealerBadge(next) {
    const hidden = next.dealerHidden > 0;
    const bust = next.serverEnded && next.dealerTotal > BLACKJACK;
    const soft = next.dealerSoft;
    if (next.serverEnded) {
      paintBadge(dealerBadge, {
        label: "点数",
        value: next.dealerTotal,
        tag: bust ? "爆牌" : soft ? "软" : "",
        bust,
        soft,
        aria: `庄家 ${next.dealerTotal} 点${bust ? "，爆牌" : soft ? "，软牌" : ""}`,
        visible: next.dealerHand.length > 0,
      });
    } else {
      paintBadge(dealerBadge, {
        label: "明牌",
        value: next.dealerTotal,
        tag: soft ? "软" : "",
        bust: false,
        soft,
        aria: `庄家明牌 ${next.dealerTotal} 点${soft ? "，软牌" : ""}${hidden ? `，另有 ${next.dealerHidden} 张暗牌` : ""}`,
        visible: next.dealerHand.length > 0,
      });
    }
  }

  function paintPlayerBadge(next) {
    const bust = next.playerTotal > BLACKJACK;
    const soft = next.playerSoft;
    paintBadge(playerBadge, {
      label: "点数",
      value: next.playerTotal,
      tag: bust ? "爆牌" : soft ? "软" : "",
      bust,
      soft,
      aria: `你的点数 ${next.playerTotal} 点${bust ? "，爆牌" : soft ? "，软牌" : ""}`,
      visible: next.playerHand.length > 0,
    });
  }

  function paintButtons(next) {
    const pendingKind = pendingRequest ? pendingRequest.action : "";
    const hitEnabled = Boolean(next.canHit && !pendingRequest);
    const standEnabled = Boolean(next.canStand && !pendingRequest);
    hitButton.disabled = !hitEnabled;
    standButton.disabled = !standEnabled;
    hitButton.classList.toggle("is-pending", pendingKind === "hit");
    standButton.classList.toggle("is-pending", pendingKind === "stand");
    hitButton.setAttribute("aria-busy", pendingKind === "hit" ? "true" : "false");
    standButton.setAttribute("aria-busy", pendingKind === "stand" ? "true" : "false");
    if (hitEnabled) delete hitButton.dataset.gameDisabled;
    else hitButton.dataset.gameDisabled = "true";
    if (standEnabled) delete standButton.dataset.gameDisabled;
    else standButton.dataset.gameDisabled = "true";
  }

  function paint() {
    if (!model) return;
    const next = model;
    const pendingKind = pendingRequest ? pendingRequest.action : "";

    setAttr(stage, "data-mode", next.mode);
    setAttr(stage, "data-phase", next.phase);
    setAttr(stage, "data-outcome", next.outcome || "");
    setAttr(stage, "data-event", next.lastEvent.type || "start");
    setAttr(stage, "aria-busy", pendingRequest ? "true" : "false");
    stage.classList.toggle("is-pending", Boolean(pendingRequest));

    setText(roundChip, `第 ${next.roundCount} 手`);
    setText(turnChip, pendingRequest ? "处理中" : next.turnLabel);

    dealerHand.setAttribute("aria-label", next.dealerHandAria);
    playerHand.setAttribute("aria-label", next.playerHandAria);
    paintDealerBadge(next);
    paintPlayerBadge(next);

    syncHand("dealer", dealerHand, next);
    syncHand("player", playerHand, next);

    if (next.ended) {
      callout.hidden = true;
      setText(callout, "");
      callout.removeAttribute("title");
      actions.hidden = true;
      result.hidden = false;
      setAttr(result, "data-outcome", next.outcome || "stopped");
      setText(resultTitle, next.resultTitle);
      setText(resultScore, next.resultScore);
      setText(resultReason, next.resultReason);
      setText(resultNote, next.resultNote);
      resultScore.hidden = !next.resultScore;
      resultReason.hidden = !next.resultReason;
      resultNote.hidden = !next.resultNote;
      paintButtons({ ...next, canHit: false, canStand: false });
      return;
    }

    result.hidden = true;
    actions.hidden = false;
    callout.hidden = false;
    setText(callout, next.calloutText);
    if (next.hintTitle) callout.title = next.hintTitle;
    else callout.removeAttribute("title");
    setAttr(callout, "data-tone", next.mode === "playing" ? "playing" : next.mode);
    paintButtons(next);
    if (pendingKind) setAttr(callout, "data-pending", "true");
    else callout.removeAttribute("data-pending");
  }

  // ---------------------------------------------------------------- submission
  function submit(action) {
    if (destroyed || pendingRequest || !model) return false;
    if (action !== "hit" && action !== "stand") return false;
    if (action === "hit" ? !model.canHit : !model.canStand) return false;
    const button = action === "hit" ? hitButton : standButton;
    if (!button || button.disabled) return false;
    if (typeof api?.move !== "function") return false;

    const token = { action };
    pendingRequest = token;
    paint();

    let request;
    try {
      request = api.move({ action });
    } catch {
      pendingRequest = null;
      paint();
      return false;
    }
    Promise.resolve(request).catch(() => false).finally(() => {
      if (destroyed) return;
      // If update() already saw a newer revision it cleared the token and
      // painted the fresh table; only failed/stale requests reach this branch.
      if (pendingRequest === token) {
        pendingRequest = null;
        paint();
      }
    });
    return true;
  }

  hitButton.addEventListener("click", () => submit("hit"));
  standButton.addEventListener("click", () => submit("stand"));

  // ------------------------------------------------------------------- update
  function update(nextRoom) {
    if (destroyed) return;
    if (!nextRoom || typeof nextRoom !== "object") return;
    const nextId = typeof nextRoom.id === "string" ? nextRoom.id : "";
    const revision = isInt(nextRoom.revision) ? nextRoom.revision : null;
    const sameRoom = hasRoom && nextId === lastRoomId;
    // Ignore a late, older projection of the same room.
    if (sameRoom && revision !== null && lastRevision !== null && revision < lastRevision) return;
    const advanced = !sameRoom || (revision !== null && (lastRevision === null || revision > lastRevision));
    if (pendingRequest && advanced) pendingRequest = null;

    if (!sameRoom) {
      // A brand-new room (or first paint): cards enter with the opening deal.
      resetHands();
    }
    hasRoom = true;
    lastRoomId = nextId;
    if (revision !== null) lastRevision = revision;
    currentRoom = nextRoom;
    reducedMotion = prefersReducedMotion();
    model = normalizeRoom(nextRoom);
    paint();
  }

  function destroy() {
    destroyed = true;
    pendingRequest = null;
    currentRoom = null;
    model = null;
  }

  update(currentRoom);
  return { update, destroy };
}

// 数字炸弹 renderer.  Rules, the hidden bomb, the range, AI turns and all PvP
// bookkeeping live on the server; this module only draws the public view and
// submits `{ number }` through `api.move`.  The shared room menu owns hint,
// pause, concede and "再来一局" – the renderer never sends those itself.
//
// Interaction summary:
//   * type a number inside the safe range and press Enter / "拆弹" to submit;
//   * "填入中点" only fills the input with the public midpoint (it never
//     submits, never asks the server, and is not a hint);
//   * pressing 0–9 while the stage owns the page focus fills the input too;
//   * the input, submit button and midpoint button are disabled whenever the
//     stage is not playable: paused, waiting for the other seat, AI thinking,
//     spectator / read-only, finished, or a request is in flight;
//   * PvP turn permission follows the contract:
//     `myTurn = room.pvp ? room.my_turn === true : (phase === "playing" &&
//     view.next === "human")`, with a seat-identity fallback for partial
//     snapshots and a hard read-only rule for spectators;
//   * labels use the two seat names in PvP (never "你/伙伴"), "你/伙伴" in
//     solo, and the local ending copy is neutral in PvP (the shared result bar
//     still announces the authoritative result).
//
// Everything is drawn with DOM nodes, gradients and small inline text: no
// external fonts, images, URLs or CDNs.  The DOM is built once and patched on
// every update so input focus and typed digits survive the state poll.

import { el } from "../ui.js";

const MIN_NUMBER = 1;
const MAX_NUMBER = 100;
const STATUSES = new Set(["playing", "user_won", "bot_won", "stopped"]);
const RESULTS = new Set(["safe-high", "safe-low", "bomb"]);
const EVENT_TYPES = new Set(["start", "safe", "bomb", "concede", "stopped"]);
const MAX_HISTORY = 10;
const TICKS = [1, 25, 50, 75, 100];
const RESULT_TAG = { "safe-high": "高了", "safe-low": "低了", "bomb": "引爆" };

let instanceCount = 0;

const integer = value => typeof value === "number" && Number.isInteger(value);

function prefersReducedMotion() {
  try {
    return typeof globalThis.matchMedia === "function"
      && globalThis.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

// --------------------------------------------------------------- normalisation
function normalizeEvent(raw) {
  const event = { seq: 0, type: "start" };
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return event;
  event.seq = integer(raw.seq) && raw.seq >= 0 ? raw.seq : 0;
  event.type = EVENT_TYPES.has(raw.type) ? raw.type : "start";
  if (raw.seat === 0 || raw.seat === 1) event.seat = raw.seat;
  if (integer(raw.guess) && raw.guess >= MIN_NUMBER && raw.guess <= MAX_NUMBER) event.guess = raw.guess;
  if (RESULTS.has(raw.result)) event.result = raw.result;
  if (integer(raw.low) && integer(raw.high) && raw.low >= MIN_NUMBER
      && raw.high <= MAX_NUMBER && raw.low <= raw.high) {
    event.low = raw.low;
    event.high = raw.high;
  }
  if (raw.outcome === "user_won" || raw.outcome === "bot_won") event.outcome = raw.outcome;
  return event;
}

function normalizeHistory(raw) {
  const items = [];
  if (!Array.isArray(raw)) return items;
  for (const entry of raw) {
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) continue;
    const seat = entry.seat === 0 || entry.seat === 1 ? entry.seat : null;
    if (seat === null) continue;
    if (!integer(entry.guess) || entry.guess < MIN_NUMBER || entry.guess > MAX_NUMBER) continue;
    if (!RESULTS.has(entry.result)) continue;
    items.push({
      seq: integer(entry.seq) && entry.seq >= 0 ? entry.seq : items.length + 1,
      seat,
      guess: entry.guess,
      result: entry.result,
      low: integer(entry.low) && entry.low >= MIN_NUMBER && entry.low <= MAX_NUMBER ? entry.low : null,
      high: integer(entry.high) && entry.high >= MIN_NUMBER && entry.high <= MAX_NUMBER ? entry.high : null,
    });
  }
  return items.slice(-MAX_HISTORY);
}

function normalizeView(raw) {
  const source = raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {};
  let low = integer(source.low) ? source.low : MIN_NUMBER;
  let high = integer(source.high) ? source.high : MAX_NUMBER;
  if (low < MIN_NUMBER || high > MAX_NUMBER || low > high) {
    low = MIN_NUMBER;
    high = MAX_NUMBER;
  }
  const status = STATUSES.has(source.status) ? source.status : "playing";
  const next = source.next === "ai" ? "ai" : "human";
  const guessCount = integer(source.guess_count) && source.guess_count >= 0 ? source.guess_count : 0;
  const historyTotal = integer(source.history_total) && source.history_total >= 0 ? source.history_total : guessCount;
  return {
    low,
    high,
    size: high - low + 1,
    status,
    next,
    guessCount,
    historyTotal,
    history: normalizeHistory(source.history),
    lastEvent: normalizeEvent(source.last_event),
  };
}

// ------------------------------------------------------------- room metadata
function roomIsPvp(room) {
  return Boolean(room && (room.pvp === true || room?.view?.pvp === true));
}

function normalizeSeatNames(room) {
  const names = ["", ""];
  if (Array.isArray(room?.seats)) {
    for (const entry of room.seats) {
      if (!entry || typeof entry !== "object") continue;
      const seat = entry.seat;
      if ((seat === 0 || seat === 1) && typeof entry.name === "string" && entry.name.trim()) {
        names[seat] = entry.name.trim();
      }
    }
  }
  const fromView = room?.view?.seat_names;
  if (Array.isArray(fromView)) {
    for (let seat = 0; seat < 2; seat++) {
      if (!names[seat] && typeof fromView[seat] === "string" && fromView[seat].trim()) {
        names[seat] = fromView[seat].trim();
      }
    }
  }
  return [names[0] || "玩家 1", names[1] || "玩家 2"];
}

function normalizeMySeat(room) {
  if (room?.my_seat === 0 || room?.my_seat === 1) return room.my_seat;
  if (room?.spectator === true) return null;
  if (Array.isArray(room?.seats) && room?.player_id) {
    const mine = room.seats.find(entry => entry && (entry.player_id || entry.id) === room.player_id);
    if (mine && (mine.seat === 0 || mine.seat === 1)) return mine.seat;
  }
  return null;
}

// --------------------------------------------------------------------- render
export function render(root, room, api) {
  let currentRoom = room && typeof room === "object" ? room : {};
  let phase = currentRoom.phase || "playing";
  let view = normalizeView(currentRoom.view);
  let pvp = roomIsPvp(currentRoom);
  let spectator = pvp && currentRoom?.spectator === true;
  let seatNames = normalizeSeatNames(currentRoom);
  let mySeat = pvp ? normalizeMySeat(currentRoom) : null;
  let pending = false;
  let destroyed = false;
  let initialized = false;
  let localNote = "";
  let lastLogKey = "";
  let lastLogSeqs = [];
  let explodedSeen = false;
  let shakeTimer = 0;
  const listeners = [];
  const id = ++instanceCount;

  function listen(target, type, handler, options) {
    target.addEventListener(type, handler, options);
    listeners.push([target, type, handler, options]);
  }

  function setText(node, text) {
    const value = String(text);
    if (node.textContent !== value) node.textContent = value;
  }

  function setAttribute(node, name, value) {
    if (node.getAttribute(name) !== value) node.setAttribute(name, value);
  }

  // ------------------------------------------------------------------- DOM
  const stage = el("div", "nb-stage");
  stage.setAttribute("role", "region");
  stage.setAttribute("aria-label", "数字炸弹拆弹台");
  const shell = el("div", "nb-shell");

  // ---- header -------------------------------------------------------------
  const head = el("header", "nb-head");
  const brand = el("div", "nb-brand");
  const emblem = el("span", "nb-emblem", "炸");
  emblem.setAttribute("aria-hidden", "true");
  const headCopy = el("div", "nb-head-copy");
  const eyebrow = el("p", "nb-eyebrow", "NUMBER BOMB · 数字炸弹");
  const title = el("h2", "nb-title", "拆弹控制台");
  headCopy.append(eyebrow, title);
  brand.append(emblem, headCopy);
  const statePill = el("span", "nb-state");
  const stateDot = el("i", "nb-state-dot");
  stateDot.setAttribute("aria-hidden", "true");
  const stateText = el("span", "nb-state-text", "轮到你了");
  statePill.append(stateDot, stateText);
  head.append(brand, statePill);

  // ---- console: safe range display + gauge --------------------------------
  const consoleBox = el("section", "nb-console");
  consoleBox.setAttribute("aria-label", "安全区仪表");
  const consoleTop = el("div", "nb-console-top");
  const consoleTag = el("span", "nb-console-tag", "SAFE ZONE · 当前安全区");
  const consoleLeft = el("span", "nb-console-left");
  const leftStrong = el("strong", "nb-console-left-num", "100");
  consoleLeft.append("还剩 ", leftStrong, " 个数");
  consoleTop.append(consoleTag, consoleLeft);

  const rangeRow = el("div", "nb-range");
  rangeRow.setAttribute("aria-hidden", "true");
  const rangeLow = el("span", "nb-range-num nb-range-low", "1");
  const rangeDash = el("span", "nb-range-dash");
  rangeDash.append(el("i", "nb-range-dash-line"), el("i", "nb-range-dash-dot"), el("i", "nb-range-dash-line"));
  const rangeHigh = el("span", "nb-range-num nb-range-high", "100");
  rangeRow.append(rangeLow, rangeDash, rangeHigh);

  const gauge = el("div", "nb-gauge");
  gauge.setAttribute("role", "img");
  const gaugeTrack = el("div", "nb-gauge-track");
  const gaugeSafe = el("span", "nb-gauge-safe");
  gaugeTrack.append(gaugeSafe);
  const gaugePins = el("div", "nb-gauge-pins");
  gaugePins.setAttribute("aria-hidden", "true");
  gauge.append(gaugeTrack, gaugePins);
  const ticks = el("div", "nb-ticks");
  ticks.setAttribute("aria-hidden", "true");
  for (const value of TICKS) ticks.append(el("span", "nb-tick", String(value)));

  consoleBox.append(consoleTop, rangeRow, gauge, ticks);

  // ---- players ------------------------------------------------------------
  const players = el("div", "nb-players");
  players.setAttribute("role", "group");
  function makePlayer(seat) {
    const card = el("div", "nb-player");
    card.dataset.seat = String(seat);
    const avatar = el("span", "nb-avatar");
    avatar.setAttribute("aria-hidden", "true");
    const copy = el("span", "nb-player-copy");
    const name = el("strong", "nb-player-name");
    const role = el("small", "nb-player-role");
    copy.append(name, role);
    const tag = el("span", "nb-player-tag");
    tag.hidden = true;
    card.append(avatar, copy, tag);
    return { card, avatar, name, role, tag };
  }
  const playerCards = [makePlayer(0), makePlayer(1)];
  players.append(playerCards[0].card, playerCards[1].card);

  // ---- dock: input + submit ----------------------------------------------
  const dock = el("section", "nb-dock");
  dock.setAttribute("aria-label", "拆弹操作");
  const dockHead = el("div", "nb-dock-head");
  const inputLabel = el("label", "nb-input-label", "输入要猜的数字");
  inputLabel.htmlFor = `nb-input-${id}`;
  const midFill = el("button", "nb-mid");
  midFill.type = "button";
  midFill.textContent = "填入中点 50";
  dockHead.append(inputLabel, midFill);

  const form = el("form", "nb-form");
  form.noValidate = true;
  form.setAttribute("autocomplete", "off");
  const field = el("div", "nb-field");
  const fieldMark = el("span", "nb-field-mark", "#");
  fieldMark.setAttribute("aria-hidden", "true");
  const input = el("input", "nb-input");
  input.id = `nb-input-${id}`;
  input.type = "text";
  input.inputMode = "numeric";
  input.setAttribute("inputmode", "numeric");
  input.pattern = "[0-9]*";
  input.maxLength = 3;
  input.autocomplete = "off";
  input.autocapitalize = "off";
  input.spellcheck = false;
  input.enterKeyHint = "send";
  input.placeholder = "输入数字";
  input.setAttribute("aria-label", "输入要猜的数字");
  const submit = el("button", "nb-submit");
  submit.type = "submit";
  const submitText = el("span", "nb-submit-text", "拆弹");
  const submitKey = el("span", "nb-submit-key", "Enter");
  submit.append(submitText, submitKey);
  field.append(fieldMark, input);
  form.append(field, submit);

  const feedback = el("p", "nb-feedback");
  feedback.id = `nb-feedback-${id}`;
  feedback.setAttribute("role", "status");
  feedback.setAttribute("aria-live", "polite");
  feedback.setAttribute("aria-atomic", "true");
  input.setAttribute("aria-describedby", feedback.id);
  dock.append(dockHead, form, feedback);

  // ---- log ---------------------------------------------------------------
  const log = el("section", "nb-log");
  log.setAttribute("aria-label", "猜测记录");
  const logHead = el("div", "nb-log-head");
  const logTitle = el("span", "nb-log-title", "猜测记录");
  const logCount = el("span", "nb-log-count", "0 次");
  logHead.append(logTitle, logCount);
  const logList = el("ol", "nb-log-list");
  logList.setAttribute("aria-label", "已猜记录，最新的在最下方");
  log.append(logHead, logList);

  const foot = el("p", "nb-foot", "只能猜安全区里的整数；猜中炸弹的人出局。按 Enter 提交。");

  const burst = el("span", "nb-burst");
  burst.setAttribute("aria-hidden", "true");

  shell.append(head, consoleBox, players, dock, log, foot);
  stage.append(shell, burst);
  root.append(stage);

  // ------------------------------------------------------------- state helpers
  function refreshMode() {
    pvp = roomIsPvp(currentRoom);
    spectator = pvp && currentRoom.spectator === true;
    seatNames = normalizeSeatNames(currentRoom);
    mySeat = pvp ? normalizeMySeat(currentRoom) : null;
  }

  function seatName(seat) {
    return seatNames[seat === 1 ? 1 : 0];
  }

  function actorName(seat) {
    if (pvp) return seatName(seat);
    return seat === 0 ? "你" : "伙伴";
  }

  function avatarText(seat) {
    if (pvp) return seat === 0 ? "先" : "后";
    return seat === 0 ? "你" : "伴";
  }

  function roleText(seat) {
    if (pvp) return seat === 0 ? "先手 · 席 0" : "后手 · 席 1";
    return seat === 0 ? "先手 · 玩家" : "后手 · AI 伙伴";
  }

  function finishedNow() {
    return phase === "finished" || phase === "ending" || view.status !== "playing";
  }

  function currentTurnSeat() {
    if (pvp) {
      const turn = currentRoom.turn_seat;
      if (turn === 0 || turn === 1) return turn;
    }
    return view.next === "ai" ? 1 : 0;
  }

  function myTurnNow() {
    if (phase !== "playing" || view.status !== "playing") return false;
    if (pvp) {
      if (spectator) return false;
      if (currentRoom.my_turn === true) return true;
      if (currentRoom.my_turn === false) return false;
      // Older/partial snapshots may omit my_turn; fall back to seat identity.
      return mySeat !== null && currentTurnSeat() === mySeat;
    }
    return view.next === "human";
  }

  function playableNow() {
    return !destroyed && !pending && myTurnNow();
  }

  function winnerSeat() {
    if (view.status === "user_won") return 0;
    if (view.status === "bot_won") return 1;
    if (pvp && (currentRoom.winner_seat === 0 || currentRoom.winner_seat === 1)) {
      return currentRoom.winner_seat;
    }
    return null;
  }

  function inputPlaceholder() {
    if (phase === "paused") return "对局已暂停";
    if (phase === "invite") return "等待开始";
    if (finishedNow()) return "本局已结束";
    if (pvp) {
      if (spectator) return "观战中 · 只读";
      return myTurnNow() ? "输入数字" : "等待对手…";
    }
    return view.next === "ai" ? "伙伴拆弹中…" : "输入数字";
  }

  function historyAria(item) {
    const who = actorName(item.seat);
    if (item.result === "bomb") return `第 ${item.seq} 猜：${who}猜 ${item.guess}，正中炸弹`;
    const direction = item.result === "safe-high" ? "猜高了" : "猜低了";
    const tail = item.low !== null && item.high !== null ? `，范围缩到 ${item.low}～${item.high}` : "";
    return `第 ${item.seq} 猜：${who}猜 ${item.guess}，${direction}${tail}`;
  }

  // ------------------------------------------------------------- status copy
  function outcomeSentence() {
    const winner = winnerSeat();
    if (winner === null) {
      if (view.status === "stopped") return "这局先收在这里，想再玩就点“再来一局”。";
      return "这局已经结束。";
    }
    const loser = 1 - winner;
    const event = view.lastEvent;
    if (pvp) {
      if (event.type === "bomb") return `${seatName(loser)} 猜中了炸弹，${seatName(winner)} 拿下这局。`;
      if (event.type === "concede") return `${seatName(loser)} 认输，${seatName(winner)} 拿下这局。`;
      return `${seatName(winner)} 拿下这局。`;
    }
    if (event.type === "bomb") {
      return winner === 0 ? "伙伴猜中了炸弹，这局你赢了。" : "你猜中了炸弹，这局伙伴拿下。";
    }
    return winner === 0 ? "这局你赢了。" : "这局伙伴赢了。";
  }

  function statusMessage() {
    if (phase === "paused") return "对局已暂停，点“继续游戏”接着拆弹。";
    if (phase === "invite") return pvp ? "等待另一位朋友加入，人齐后即可开始。" : "等待游戏开始。";
    if (finishedNow()) return outcomeSentence();
    if (pending) return "正在提交猜测……";
    if (pvp) {
      const current = seatName(currentTurnSeat());
      if (spectator) return `观战中：静候 ${current} 猜数，安全区 ${view.low}～${view.high}。`;
      if (!myTurnNow()) return `等待 ${current} 猜数……`;
      if (view.low === view.high) {
        return `只剩 ${view.low} 这一个数字了——它就是炸弹，轮到你了，猜它就会出局。`;
      }
      return `轮到你猜数：在 ${view.low}～${view.high} 里猜一个整数。`;
    }
    if (view.next === "ai") return `伙伴正在拆弹……安全区 ${view.low}～${view.high}。`;
    if (view.low === view.high) {
      return `只剩 ${view.low} 这一个数字了——它就是炸弹，猜它就会出局；也可以点“认输”收尾。`;
    }
    return `轮到你猜数：在 ${view.low}～${view.high} 里猜一个整数。`;
  }

  function stateInfo() {
    if (phase === "paused") return { text: "已暂停", tone: "paused" };
    if (phase === "invite") return { text: "等待开始", tone: "wait" };
    if (finishedNow()) {
      const winner = winnerSeat();
      if (winner !== null) {
        return { text: pvp ? `${seatName(winner)} 胜出` : (winner === 0 ? "你赢了" : "伙伴赢了"), tone: "result" };
      }
      if (view.status === "stopped") return { text: "已收起", tone: "paused" };
      return { text: "已结束", tone: "result" };
    }
    if (pending) return { text: "提交中", tone: "wait" };
    if (pvp) {
      if (spectator) return { text: "观战中", tone: "spectate" };
      if (myTurnNow()) return { text: "轮到你了", tone: "turn" };
      return { text: `等待 ${seatName(currentTurnSeat())}`, tone: "wait" };
    }
    if (view.next === "ai") return { text: "伙伴拆弹中", tone: "wait" };
    return { text: "轮到你了", tone: "turn" };
  }

  // ------------------------------------------------------------- paint parts
  function refreshConsole() {
    setText(rangeLow, String(view.low));
    setText(rangeHigh, String(view.high));
    setText(leftStrong, String(view.size));
    rangeRow.dataset.size = String(view.size);
    rangeRow.dataset.tight = view.low === view.high ? "true" : "false";

    // The ideal band spans (low-1)..high on the 1..100 scale.  Tiny ranges get
    // a minimum visible plug so a single remaining number never disappears.
    const span = MAX_NUMBER - MIN_NUMBER + 1;
    const rawWidth = (view.size / span) * 100;
    const widthPct = Math.max(rawWidth, 2.4);
    const centerPct = ((view.low + view.high - 1) / 2 / span) * 100;
    const leftPct = Math.min(Math.max(centerPct - widthPct / 2, 0), 100 - widthPct);
    gaugeSafe.style.left = `${leftPct}%`;
    gaugeSafe.style.width = `${widthPct}%`;
    gaugeSafe.dataset.tight = view.low === view.high ? "true" : "false";
    gauge.setAttribute(
      "aria-label",
      `安全区从 ${view.low} 到 ${view.high}，共 ${view.size} 个数；已猜 ${view.guessCount} 次`,
    );

    gaugePins.replaceChildren();
    for (const item of view.history) {
      const pin = el("span", "nb-pin");
      pin.dataset.seat = String(item.seat);
      pin.dataset.result = item.result;
      pin.style.left = `${((item.guess - 0.5) / span) * 100}%`;
      gaugePins.append(pin);
    }
  }

  function refreshPlayers(active, turnSeat) {
    const winner = finishedNow() ? winnerSeat() : null;
    for (let seat = 0; seat < 2; seat++) {
      const card = playerCards[seat];
      setText(card.name, actorName(seat));
      setAttribute(card.name, "title", actorName(seat));
      setText(card.avatar, avatarText(seat));
      setText(card.role, roleText(seat));
      const isTurn = active && turnSeat === seat;
      const isWinner = winner === seat;
      const isLoser = winner !== null && winner !== seat;
      card.card.classList.toggle("is-turn", isTurn);
      card.card.classList.toggle("is-winner", isWinner);
      card.card.classList.toggle("is-loser", isLoser);
      card.card.classList.toggle("is-me", pvp ? mySeat === seat : seat === 0);
      card.card.classList.toggle("is-ai", !pvp && seat === 1);
      let tagText = "";
      let tagKind = "";
      if (isWinner) {
        tagText = pvp ? "胜出" : (seat === 0 ? "你赢了" : "伙伴赢了");
        tagKind = "win";
      } else if (isLoser) {
        tagText = "出局";
        tagKind = "out";
      } else if (isTurn) {
        if (pvp) tagText = spectator ? "猜数中" : (myTurnNow() ? "该你了" : "猜数中");
        else tagText = seat === 0 ? "该你了" : "拆弹中";
        tagKind = "turn";
      }
      card.tag.hidden = !tagText;
      setText(card.tag, tagText);
      card.tag.dataset.kind = tagKind;
      card.card.setAttribute(
        "aria-label",
        `${pvp ? seatName(seat) : actorName(seat)}，${roleText(seat)}${tagText ? `，${tagText}` : ""}`,
      );
    }
    setAttribute(players, "aria-label", `对局双方：${actorName(0)}（先手）、${actorName(1)}（后手）`);
  }

  function refreshDock(playable) {
    input.disabled = !playable;
    submit.disabled = !playable;
    midFill.disabled = !playable;
    input.dataset.gameDisabled = String(!playable);
    submit.dataset.gameDisabled = String(!playable);
    midFill.dataset.gameDisabled = String(!playable);
    input.placeholder = inputPlaceholder();
    const middle = Math.floor((view.low + view.high) / 2);
    setText(midFill, `填入中点 ${middle}`);
    setAttribute(midFill, "aria-label", `把中点 ${middle} 填进输入框`);
    form.classList.toggle("is-disabled", !playable);
    dock.dataset.mode = pvp ? "pvp" : "solo";
  }

  function refreshFeedback() {
    setText(feedback, localNote || statusMessage());
    const tone = localNote
      ? "error"
      : (phase === "paused" || phase === "invite")
        ? "muted"
        : finishedNow()
          ? "result"
          : pending
            ? "pending"
            : "info";
    feedback.dataset.tone = tone;
    const info = stateInfo();
    setText(stateText, info.text);
    statePill.dataset.tone = info.tone;
    statePill.title = info.text;
  }

  function refreshLog() {
    const countText = `${view.historyTotal} 次`;
    setText(logCount, countText);
    logCount.title = view.historyTotal > view.history.length
      ? `共猜 ${view.historyTotal} 次，这里显示最近 ${view.history.length} 条`
      : `共猜 ${view.historyTotal} 次`;
    const namesKey = `${actorName(0)}|${actorName(1)}`;
    const key = `${JSON.stringify(view.history)}||${namesKey}||${pvp}`;
    if (key === lastLogKey) return;
    const lastSeq = view.history.length ? view.history[view.history.length - 1].seq : null;
    const animateNew = initialized && lastSeq !== null && !lastLogSeqs.includes(lastSeq);
    lastLogKey = key;
    lastLogSeqs = view.history.map(item => item.seq);
    logList.replaceChildren();
    if (!view.history.length) {
      const empty = el("li", "nb-log-empty");
      empty.append(el("span", "nb-log-empty-mark", "○"), el("span", "", "还没有猜测记录，第一猜交给先手。"));
      logList.append(empty);
      return;
    }
    for (const item of view.history) {
      const itemNode = el("li", "nb-log-item");
      itemNode.dataset.result = item.result;
      itemNode.dataset.seat = String(item.seat);
      const aria = historyAria(item);
      itemNode.setAttribute("aria-label", aria);
      itemNode.title = aria;
      const number = el("span", "nb-log-no", `#${String(item.seq).padStart(2, "0")}`);
      const who = el("span", "nb-log-who", actorName(item.seat));
      const guess = el("span", "nb-log-num", String(item.guess));
      const tag = el("span", "nb-log-tag", RESULT_TAG[item.result] || "");
      itemNode.append(number, who, guess, tag);
      if (animateNew && item.seq === lastSeq) itemNode.classList.add("is-new");
      logList.append(itemNode);
    }
    if (typeof logList.scrollHeight === "number") logList.scrollTop = logList.scrollHeight;
  }

  function refreshBurst() {
    const exploded = finishedNow() && view.lastEvent.type === "bomb";
    if (exploded && !explodedSeen) {
      explodedSeen = true;
      if (!prefersReducedMotion()) {
        burst.classList.remove("is-on");
        if (typeof burst.offsetWidth === "number") void burst.offsetWidth;
        burst.classList.add("is-on");
      }
    } else if (!exploded) {
      explodedSeen = false;
      if (burst.classList.contains("is-on")) burst.classList.remove("is-on");
    }
    stage.classList.toggle("is-bursting", burst.classList.contains("is-on"));
  }

  function refreshInteractive() {
    if (destroyed) return;
    const playable = playableNow();
    const active = phase === "playing" && view.status === "playing";
    const turnSeat = active ? currentTurnSeat() : null;
    stage.dataset.phase = phase;
    stage.dataset.status = view.status;
    stage.dataset.mode = pvp ? "pvp" : "solo";
    stage.dataset.mySeat = mySeat === null ? "" : String(mySeat);
    stage.dataset.spectator = String(spectator);
    stage.dataset.turnSeat = turnSeat === null ? "" : String(turnSeat);
    stage.dataset.turn = view.next;
    stage.dataset.pending = String(pending);
    stage.dataset.playable = String(playable);
    stage.dataset.low = String(view.low);
    stage.dataset.high = String(view.high);
    stage.dataset.result = view.status === "playing" ? "" : view.status;
    stage.dataset.lastEvent = view.lastEvent.type;
    stage.dataset.feedback = localNote ? "error" : "info";
    stage.classList.toggle("is-finished", finishedNow());
    stage.classList.toggle("is-exploded", finishedNow() && view.lastEvent.type === "bomb");
    stage.classList.toggle("is-conceded", finishedNow() && view.lastEvent.type === "concede");
    stage.classList.toggle("is-pvp", pvp);
    stage.classList.toggle("is-spectator", spectator);
    stage.classList.toggle("is-pending", pending);
    stage.classList.toggle("is-tight", view.low === view.high && view.status === "playing");
    stage.setAttribute("aria-busy", pending ? "true" : "false");
    refreshConsole();
    refreshPlayers(active, turnSeat);
    refreshDock(playable);
    refreshFeedback();
    refreshLog();
    refreshBurst();
  }

  // ------------------------------------------------------------- submissions
  function focusInput() {
    if (typeof input.focus !== "function") return;
    try {
      input.focus({ preventScroll: true });
    } catch {
      input.focus();
    }
  }

  function nudgeInput() {
    if (prefersReducedMotion()) return;
    input.classList.remove("is-shake");
    if (typeof input.offsetWidth === "number") void input.offsetWidth;
    input.classList.add("is-shake");
    if (shakeTimer) clearTimeout(shakeTimer);
    shakeTimer = setTimeout(() => {
      shakeTimer = 0;
      input.classList.remove("is-shake");
    }, 460);
  }

  function rejectNote(message) {
    localNote = message;
    refreshInteractive();
    nudgeInput();
    focusInput();
    return false;
  }

  function submitGuess() {
    if (destroyed || pending) return false;
    if (!playableNow()) {
      refreshInteractive();
      return false;
    }
    const raw = input.value.trim();
    if (!raw) return rejectNote("先填一个数字，再按“拆弹”。");
    if (!/^[0-9]{1,3}$/.test(raw)) {
      return rejectNote("只能填纯数字，例如 37；不支持小数、负数或符号。");
    }
    const number = Number(raw);
    if (!Number.isInteger(number) || number < view.low || number > view.high) {
      return rejectNote(`只可猜安全区 ${view.low}～${view.high} 里的整数；${raw} 不在范围内。`);
    }
    localNote = "";
    pending = true;
    input.value = "";
    refreshInteractive();
    let request;
    try {
      request = api.move({ number });
    } catch {
      pending = false;
      localNote = "这次没有提交成功，请再试一次。";
      refreshInteractive();
      return false;
    }
    Promise.resolve(request).catch(() => {
      if (!destroyed) localNote = "这次没有提交成功，请再试一次。";
    }).finally(() => {
      if (destroyed) return;
      pending = false;
      refreshInteractive();
      if (playableNow()) focusInput();
    });
    return true;
  }

  function fillMidpoint() {
    if (destroyed || pending || !playableNow()) return;
    const middle = Math.floor((view.low + view.high) / 2);
    input.value = String(middle);
    localNote = "";
    refreshInteractive();
    focusInput();
  }

  // ------------------------------------------------------------------ events
  listen(form, "submit", event => {
    event.preventDefault();
    submitGuess();
  });
  listen(midFill, "click", event => {
    event.preventDefault();
    fillMidpoint();
  });
  listen(input, "input", () => {
    if (localNote) {
      localNote = "";
      refreshInteractive();
    }
  });
  listen(burst, "animationend", () => {
    burst.classList.remove("is-on");
    stage.classList.remove("is-bursting");
  });

  function typingTarget(target) {
    return Boolean(target && typeof target.closest === "function" && target.closest(
      "input, textarea, select, [contenteditable='true'], [contenteditable=''], dialog, #chat-pane"
    ));
  }

  function onKeydown(event) {
    if (destroyed || event.defaultPrevented) return;
    if (root.inert) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (typeof document.querySelector === "function" && document.querySelector("dialog[open]")) return;
    if (!root.isConnected) return;
    if (typeof root.getClientRects === "function" && root.getClientRects().length === 0) return;
    const raw = typeof event.key === "string" ? event.key : "";
    // Escape clears the field even though the input itself is a typing target.
    if (raw === "Escape" && document.activeElement === input && input.value) {
      event.preventDefault();
      input.value = "";
      return;
    }
    if (typingTarget(event.target)) return;
    if (raw.length === 1 && raw >= "0" && raw <= "9") {
      if (event.repeat || !playableNow()) return;
      event.preventDefault();
      focusInput();
      const digits = input.value.replace(/[^0-9]/g, "");
      input.value = (digits + raw).slice(0, 3);
      if (localNote) {
        localNote = "";
        refreshInteractive();
      }
      return;
    }
  }

  listen(document, "keydown", onKeydown);

  // ------------------------------------------------------------------ update
  function update(nextRoom) {
    if (destroyed) return;
    const incoming = nextRoom && typeof nextRoom === "object" ? nextRoom : currentRoom;
    if (incoming === currentRoom && initialized) {
      // Same object: still refresh in case internal flags changed.
      phase = currentRoom.phase || "playing";
      view = normalizeView(currentRoom.view);
      refreshMode();
      refreshInteractive();
      return;
    }
    const previousRevision = currentRoom.revision;
    currentRoom = incoming;
    if (currentRoom.revision !== undefined && currentRoom.revision !== previousRevision) {
      localNote = "";
    }
    phase = currentRoom.phase || "playing";
    view = normalizeView(currentRoom.view);
    refreshMode();
    refreshInteractive();
    initialized = true;
  }

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    pending = false;
    initialized = false;
    for (const [target, type, handler, options] of listeners) {
      target.removeEventListener(type, handler, options);
    }
    listeners.length = 0;
    if (shakeTimer) clearTimeout(shakeTimer);
    shakeTimer = 0;
    if (stage.parentNode) stage.parentNode.removeChild(stage);
  }

  refreshMode();
  refreshInteractive();
  initialized = true;
  return { update, destroy };
}

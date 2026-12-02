import { el, button } from "./ui.js";

const $ = (id) => document.getElementById(id);
let current = null;
let sending = false;
let connected = false;
let appliedStamp = 0;
let renderedRoom = "";
let renderedMessages = "";
let renderedControls = "";
let renderedCatalog = "";
let lastBusy = false;
let renderToken = 0;
let pending = null;
let refreshInFlight = false;
let conversationId = "";
let unreadCount = 0;
let knownMessageIds = null;
let chatSending = false;
let chatPending = null;
let speechSignature = "";
let quickGame = "";
let invitationToken = "";
const modules = new Map();
const pendingKey = `play-together-pending:${location.pathname}`;

class RequestError extends Error {
  constructor(message, status = 0) { super(message); this.status = status; }
}

async function request(path, body) {
  let response;
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), body === undefined ? 15000 : 180000);
    try { response = await fetch(new URL(`./api/${path}`, location.href), {
      method: body === undefined ? "GET" : "POST", credentials: "same-origin", cache: "no-store",
      headers: body === undefined ? {} : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
    }); } finally { clearTimeout(timer); }
  } catch {
    throw new RequestError("连接暂时断开了，进度会保留。网络恢复后再接着玩。");
  }
  let value;
  try { value = await response.json(); } catch {
    throw new RequestError("小屋暂时没有回应，过一会儿再试。", response.status);
  }
  if (!response.ok) throw new RequestError(value.error || "这一步暂时没接上，请再试一次。", response.status);
  return value;
}

function storage(action, value, lane = "game") {
  const key = lane === "chat" ? `${pendingKey}:chat` : pendingKey;
  try {
    if (action === "get") return JSON.parse(sessionStorage.getItem(key) || "null");
    if (action === "clear") sessionStorage.removeItem(key);
    if (action === "set") sessionStorage.setItem(key, JSON.stringify(value));
  } catch { /* Some embedded browsers disable storage. The server still deduplicates. */ }
  return null;
}

function notice(text, retry = false) {
  $("notice").replaceChildren();
  $("notice").hidden = !text;
  if (text) $("notice").append(document.createTextNode(text));
  if (retry && pending) $("notice").append(button("接上刚才这一步", "", () => submitPending()));
  if (retry && chatPending) $("notice").append(button("接上刚才这句话", "", () => sendChat()));
}

function status(text) { $("connection").textContent = text; }

function draftKey(kind) { return `play-together-draft:${location.pathname}:${conversationId}:${kind}`; }
function getDraft(kind) { try { return sessionStorage.getItem(draftKey(kind)) || ""; } catch { return ""; } }
function saveDraft(kind, value) {
  if (!conversationId) return;
  try { if (value) sessionStorage.setItem(draftKey(kind), value); else sessionStorage.removeItem(draftKey(kind)); } catch { /* embedded browser storage is optional */ }
}
function chatVisible() { return $("chat-pane").classList.contains("chat-expanded"); }
function scrollToLatest() {
  $("messages").scrollTop = $("messages").scrollHeight;
  $("new-messages").hidden = true;
  unreadCount = 0; $("unread").hidden = true;
}

function setDisabled() {
  const busy = sending || Boolean(current?.busy);
  document.querySelectorAll("#game-input button, #game-input input, #game-input textarea, #game-view button, #game-view input, #room-actions button, #games button").forEach((node) => {
    node.disabled = (sending || (current?.busy && node.dataset.interrupt !== "true")) || Boolean(current?.occupied) || !current?.can_start || node.dataset.gameDisabled === "true";
  });
  $("chat-text").disabled = !current?.can_chat;
  $("chat-form").querySelector("button").disabled = chatSending || !current?.can_chat;
  document.querySelectorAll('.quick-message').forEach(node => { node.disabled = chatSending || !current?.can_chat; });
  for (const id of ["game-prev", "game-next"]) $(id).disabled = busy || !current?.can_start || Boolean(current?.occupied);
  $("thinking").hidden = !busy && current?.room?.view?.next !== "ai";
  document.querySelector('.chat-presence').textContent = chatSending ? "正在回复你…" : current?.speaking ? "伙伴想说点什么…" : "想说什么，我都在听";
  $("chat-thinking").hidden = !chatSending;
}

async function selectGame(key) {
  if (!current || sending || current.busy) return;
  const room = current.room;
  if (room && room.phase !== "invite" && key !== room.game) {
    await send("switch", key);
  } else if (room && key === room.game && room.phase !== "invite") {
    if (room.phase === "paused") await send("resume");
    document.body.classList.remove("mobile-chat");
    selectPane("play");
  } else await send("start", key);
}

function renderGames() {
  const signature = JSON.stringify([current.games, current.room?.game, current.occupied, current.can_start, current.suggested_game]);
  if (signature === renderedCatalog) return;
  renderedCatalog = signature;
  $("games").replaceChildren();
  for (const game of current.games) {
    const suggested = !current.room && current.suggested_game === game.key;
    const node = button("", `game-choice${current.room?.game === game.key ? " active" : ""}${suggested ? " suggested" : ""}`, () => selectGame(game.key));
    node.setAttribute("aria-label", game.name);
    if (current.room?.game === game.key) node.setAttribute("aria-current", "true");
    const copy = el("span");
    copy.append(el("strong", "", game.name), el("small", "", `${game.category} · ${game.duration}`));
    node.append(el("span", "game-symbol", game.icon), copy);
    if (suggested) node.append(el("span", "recommendation", "为你选的"));
    $("games").append(node);
  }
  {
    const active = $("games").querySelector(".active, .suggested");
    if (active) $("games").scrollLeft = active.offsetLeft - $("games").offsetLeft - ($("games").clientWidth - active.offsetWidth) / 2;
  }
}

async function renderGame(room) {
  const token = ++renderToken;
  const root = $("game-view");
  root.replaceChildren();
  if (!room || room.phase === "invite") {
    const hero = el("div", "empty-hero");
    const suggested = current.games.find((game) => game.key === current.suggested_game);
    hero.append(el("div", "empty-orbit", current.occupied ? "☕" : suggested?.icon || "✧"), el("h3", "", current.occupied ? "先等这一局收尾" : room ? "就等你来啦" : suggested ? `一起玩${suggested.name}？` : "一小局，也是一段好时光"),
      el("p", "", current.occupied ? "这里有另一位朋友正在玩，稍后再来吧。" : room ? "点一下开始，接住这份邀请。" : suggested?.description || "选一种想玩的，剩下的交给我们。"));
    if (!room && !current.occupied && suggested) hero.append(button("好呀，开始这一局 ↗", "primary hero-start", () => send("start", suggested.key)));
    root.append(hero);
    return;
  }
  try {
    if (room.script && /^[a-zA-Z0-9_/-]+\.js$/.test(room.script) && !room.script.includes("..")) {
      let module = modules.get(room.script);
      if (!module) {
        module = await import(new URL(`./${room.script}`, import.meta.url).href);
        modules.set(room.script, module);
      }
      if (token === renderToken) {
        module.render(root, room, { move: (value) => send("move", typeof value === "string" ? value : JSON.stringify(value)), action: send });
        setDisabled();
      }
    } else {
      root.append(el("div", "generic-view", room.view?.text || room.last_reply || room.name));
    }
  } catch {
    if (token === renderToken) root.append(el("div", "generic-view", room.last_reply || "这一局的进度还在，可以继续操作。"));
  }
}

function renderControls(room, finished) {
  const signature = JSON.stringify([room?.id, room?.phase, room?.controls, finished, current.occupied]);
  if (signature === renderedControls) return;
  renderedControls = signature;
  $("game-input").replaceChildren();
  $("room-actions").replaceChildren();
  $("result").hidden = !finished;
  if (finished) {
    const titles = { user_won: "这局你赢啦，真有你的。", bot_won: "这回让我小小得意一下。", draw: "这一局握手言和，再来一盘？", story_finished: "一个只属于我们的故事，收好啦。", stopped: "这局先放好，下次再一起玩。" };
    $("result").textContent = titles[room.outcome] || "这局已经收好，要再玩一次吗？";
    $("game-input").append(button("再来一局 ↗", "primary", () => send("again", room.game)));
    $("room-actions").append(el("span", "small-note", "也可以选另一种游戏，换个心情。"));
    return;
  }
  if (!room) return;
  if (room.phase === "invite") {
    $("game-input").append(button("好呀，开始玩 ↗", "primary", () => send("start", room.game)));
    return;
  }
  if (room.phase === "paused") {
    $("game-input").append(button("回来啦，继续游戏 ↗", "primary", () => send("resume")));
  } else if (room.phase === "playing") {
    const controls = room.controls || { type: "text" };
    if (controls.type === "choices") {
      const row = el("div", "choice-row");
      for (const choice of controls.choices || []) {
        const value = typeof choice === "string" ? choice : choice.value;
        const label = typeof choice === "string" ? choice : choice.label;
        const node = button("", "move-choice", () => send("move", value));
        node.append(el("span", "", typeof choice === "object" ? choice.icon || "✦" : "✦"), document.createTextNode(label));
        row.append(node);
      }
      $("game-input").append(row);
    } else if (controls.type !== "custom") {
      const form = el("form", "game-form");
      const input = el(controls.type === "number" ? "input" : "textarea");
      input.setAttribute("aria-label", controls.placeholder || "这一步的操作");
      input.placeholder = controls.placeholder || "这一步想怎么出招？";
      input.required = true;
      input.maxLength = 4000;
      const kind = `game:${room.id}`;
      input.value = getDraft(kind);
      input.addEventListener("input", () => saveDraft(kind, input.value));
      if (controls.type === "number") {
        input.type = "number"; input.inputMode = "numeric"; input.step = "1";
        if (controls.min !== undefined) input.min = controls.min;
        if (controls.max !== undefined) input.max = controls.max;
      } else input.rows = 2;
      const submit = el("button", "primary", controls.submit || "出招");
      submit.type = "submit";
      form.append(input, submit);
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const text = input.value.trim();
        if (text && await send("move", text) && input.value.trim() === text) { input.value = ""; saveDraft(kind, ""); }
      });
      $("game-input").append(form);
    }
  }
  $("room-actions").append(button("一点提示", "", () => send("hint")));
  if (room.phase === "playing") {
    const pause = button("先歇一会儿", "", () => send("pause"));
    pause.dataset.interrupt = "true";
    $("room-actions").append(pause);
  }
  $("room-actions").append(button(room.controls?.concede_label || "结束这局", "", () => send("concede")),
    button("收起这局", "danger", () => send("stop")));
}

function renderMessages(messages = []) {
  if (chatSending && chatPending && !messages.some((message) => message.request_id === chatPending.id)) {
    messages = [...messages, { id: `pending:${chatPending.id}`, role: "human", kind: "chat", text: chatPending.value, time: Date.now() / 1000 }];
  }
  const signature = JSON.stringify(messages.map(({ time, ...message }) => ({ ...message, time: message.id?.startsWith("pending:") ? 0 : time })));
  if (signature === renderedMessages) return;
  const incoming = knownMessageIds ? messages.filter((message) => message.role === "ai" && message.kind !== "game" && !knownMessageIds.has(message.id)) : [];
  knownMessageIds = new Set(messages.map((message) => message.id));
  const box = $("messages");
  const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 70;
  const anchor = [...box.children].find(node => node.offsetTop + node.offsetHeight > box.scrollTop);
  const anchorId = anchor?.dataset.messageId;
  const anchorOffset = anchor ? anchor.offsetTop - box.scrollTop : 0;
  const oldCount = box.childElementCount;
  renderedMessages = signature;
  box.replaceChildren();
  if (!messages.length) box.append(el("div", "chat-empty", "游戏里的小得意、小脑洞，\n都可以在这里说。"));
  for (const message of messages) {
    const node = el("div", `message ${message.role} ${message.kind}`);
    node.dataset.messageId = message.id;
    if (message.role === "system" || message.kind === "game") {
      node.classList.add("game-event");
      node.textContent = `${message.role === "human" ? "你 · " : ""}${message.text}`;
    }
    else {
      const author = message.role === "human" ? current.player || "你" : "AI 伙伴";
      const time = message.time ? new Date(message.time * 1000).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" }) : "";
      node.append(el("span", "message-avatar", message.role === "human" ? "你" : "✦"),
        el("span", "message-label", `${author}${message.kind === "game" ? " · 游戏" : ""}  ${time}`), el("div", "bubble", message.text));
    }
    box.append(node);
  }
  {
    if (atEnd || oldCount <= 1) {
      const latest = [...box.children].reverse().find(node => node.classList.contains("ai"));
      box.scrollTop = chatVisible() && incoming.length && latest?.offsetHeight > box.clientHeight
        ? latest.offsetTop : box.scrollHeight;
    }
    else {
      const restored = [...box.children].find(node => node.dataset.messageId === anchorId);
      if (restored) box.scrollTop = restored.offsetTop - anchorOffset;
    }
  }
  if (incoming.length && (!chatVisible() || !atEnd)) {
    unreadCount += incoming.length;
    $("unread").textContent = ` ${unreadCount}`;
    $("unread").hidden = false;
    $("new-messages").hidden = !chatVisible();
  }
}

function renderTableSpeech() {
  let messages = current?.messages || [];
  if (chatPending && chatSending && !messages.some(message => message.request_id === chatPending.id)) {
    messages = [...messages, { id: `pending:${chatPending.id}`, role: "human", text: chatPending.value, kind: "chat" }];
  }
  const latest = [...messages].reverse();
  // Keep the conversation on the table while the rules update separately.
  const ai = latest.find(message => message.role === "ai" && message.kind !== "game")
    || latest.find(message => message.role === "ai");
  const human = [...messages].reverse().find(message => message.role === "human" && message.kind === "chat");
  const recent = ai ? [ai] : chatSending && human ? [human] : [];
  const thinking = chatSending ? "我在听，正在接你这句话…" : current?.room?.view?.next === "ai" ? "这一步让我想一想，你可以继续和我聊。" : current?.speaking ? "伙伴正想和你说点什么…" : "";
  const signature = JSON.stringify([recent.map(message => [message.id, message.text]), thinking]);
  if (signature === speechSignature) return;
  speechSignature = signature;
  const root = $("table-bubbles");
  const previousId = root.dataset.messageId;
  const previousScroll = root.querySelector(".speech-content")?.scrollTop || 0;
  root.replaceChildren();
  root.dataset.messageId = recent[0]?.id || "";
  for (const message of recent) {
    const row = el("div", `table-speech ${message.role}`);
    const content = el("div", "speech-content", message.text);
    content.tabIndex = 0;
    content.setAttribute("aria-label", "最新消息全文，可滚动阅读");
    row.append(el("span", "speech-avatar", message.role === "ai" ? "✦" : "你"), content,
      button("全文 ↗", "speech-open", () => selectPane("chat", message.id)));
    root.append(row);
  }
  if (!recent.length) {
    const row = el("div", `table-speech ${thinking ? "thinking" : "ai"}`);
    row.append(el("span", "speech-avatar", "✦"), el("div", "speech-content", thinking || "我在这儿。选个游戏，一起玩一会儿。"));
    root.append(row);
  }
  root.dataset.thinking = thinking;
  if (previousId === root.dataset.messageId && root.querySelector(".speech-content")) root.querySelector(".speech-content").scrollTop = previousScroll;
}

function apply(value) {
  if (value.stamp < appliedStamp) return;
  appliedStamp = value.stamp || appliedStamp;
  current = value;
  if (conversationId !== value.conversation_id) {
    conversationId = value.conversation_id || "";
    knownMessageIds = null; unreadCount = 0; renderedMessages = "";
    $("chat-text").value = getDraft("chat");
    $("unread").hidden = true;
  }
  connected = true;
  status(value.busy ? "正在想下一句话" : "伙伴在这里");
  $("entry").hidden = true;
  $("space").hidden = false;
  document.body.classList.add("room-ready");
  $("greeting").textContent = value.room?.phase === "paused" ? "这局先帮你留着，随时回来继续。" : "选个喜欢的游戏。想说的话，我也在听。";
  renderGames();
  const room = value.room || value.previous;
  const game = value.games.find((item) => item.key === room?.game);
  $("room-description").textContent = current.occupied ? "等这局收尾，再一起开一局。" : game?.description || "选一种想玩的，随时开始。";
  document.body.classList.toggle("board-active", Array.isArray(room?.view?.board));
  const finished = !value.room && Boolean(value.previous) && !value.occupied;
  const moment = $("game-moment");
  const event = [...(room?.messages || [])].reverse().find(item => item.kind === "game" && item.role === "ai");
  moment.hidden = !room || !event;
  moment.textContent = event?.text || "";
  moment.title = event?.text || "";
  renderQuickMessages(room);
  const signature = JSON.stringify([room?.id, room?.revision, room?.phase, room?.last_reply, finished, value.occupied, value.suggested_game]);
  if (signature !== renderedRoom) {
    renderedRoom = signature;
    $("room-name").textContent = room && !value.occupied ? room.name || value.games.find((g) => g.key === room.game)?.name || "刚才的游戏" : "想玩哪一个？";
    $("room-tag").textContent = room && !value.occupied ? "A MOMENT WE SHARE" : "JUST YOU & ME";
    $("phase").textContent = value.occupied ? "稍后再来" : finished ? "这一局已收藏" : ({ invite: "等你来玩", playing: "一起玩着呢", paused: "给你留着" }[room?.phase] || "随时开始");
    renderGame(value.occupied ? null : room);
    renderControls(value.occupied ? null : room, finished);
    $("chat-footnote").textContent = value.room ? "出招在游戏区，聊天不会扣次数。" : "不急着开局，先聊一会儿也好。";
  }
  const messages = value.messages || [];
  renderMessages(messages);
  renderTableSpeech();
  const latest = [...messages].reverse().find((message) => message.role === "ai");
  $("latest-line").textContent = value.occupied ? "这边的小桌上还有一局游戏，等他们玩完，我们再开。" : latest?.text || room?.last_reply || "我在。选一个你想玩的，我们就开始。";
  if (lastBusy && !value.busy && !sending && !pending && !chatPending) notice("");
  lastBusy = value.busy;
  setDisabled();
}

async function refresh() {
  if (refreshInFlight) return;
  refreshInFlight = true;
  try {
    const recovering = !connected;
    apply(await request("state"));
    if (recovering && !pending && !sending && !chatPending) notice("");
  } catch (error) {
    connected = false;
    status("等网络回来，再接着玩");
    if (error.status === 401 || error.status === 403) {
      current = null;
      $("space").hidden = true; $("entry").hidden = false;
      document.body.classList.remove("room-ready");
      $("entry-text").textContent = error.message;
      status("从聊天邀请回来吧");
    } else notice(error.message, Boolean(pending || chatPending));
  } finally { refreshInFlight = false; }
}

async function send(action, value = "") {
  if (action === "chat") return sendChat(value);
  if (!current || sending || (current.busy && action !== "pause")) return false;
  if (pending) { notice("刚才那一步还没有确认，接上后就能继续。", true); return false; }
  const room = current.room || current.previous;
  const id = globalThis.crypto?.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  pending = { id, action, value, room_id: room?.id || null, revision: current.room?.revision ?? null };
  storage("set", pending);
  return await submitPending();
}

async function sendChat(value = "") {
  if (!current?.can_chat || chatSending) return false;
  if (chatPending && value) { notice("刚才那句话还在等确认，先接上就好。", true); return false; }
  chatPending = chatPending || { id: globalThis.crypto?.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`, action: "chat", value };
  if (!chatPending.value.trim()) { chatPending = null; return false; }
  storage("set", chatPending, "chat");
  chatSending = true; setDisabled(); notice(""); renderMessages(current.messages || []); renderTableSpeech();
  let ok = false;
  try {
    const response = await request("action", chatPending);
    chatPending = null; storage("clear", null, "chat"); apply(response); ok = true;
  } catch (error) {
    if (error.status && error.status < 500) { chatPending = null; storage("clear", null, "chat"); }
    notice(error.message, Boolean(chatPending));
  } finally {
    chatSending = false; setDisabled(); renderMessages(current?.messages || []); renderTableSpeech();
  }
  return ok;
}

async function submitPending() {
  if (!pending || sending) return false;
  sending = true; notice(""); setDisabled(); status("正在接上这一步");
  let success = false;
  try {
    const value = await request("action", pending);
    pending = null; storage("clear"); apply(value); success = true;
  } catch (error) {
    if (error.status && error.status < 500) { pending = null; storage("clear"); }
    notice(error.message, Boolean(pending));
    if (error.status === 409) {
      try { apply(await request("state")); } catch { /* retry on the next poll */ }
    }
  } finally { sending = false; renderMessages(current?.messages || []); setDisabled(); if (connected) status(current?.busy ? "正在想下一句话" : "伙伴在这里"); }
  return success;
}

function selectPane(pane, messageId = "") {
  const expanded = pane === "chat";
  $("chat-pane").classList.toggle("chat-expanded", expanded);
  $("chat-toggle").hidden = expanded;
  $("chat-toggle").setAttribute("aria-expanded", String(expanded));
  $("chat-close").hidden = !expanded;
  document.body.classList.toggle("chat-open", expanded);
  if (pane === "chat") {
    {
      const target = [...$("messages").children].find(node => node.dataset.messageId === messageId);
      if (target) {
        $("messages").scrollTop = target.offsetTop - 8;
        target.classList.add("message-focused");
        setTimeout(() => target.classList.remove("message-focused"), 1800);
      } else {
        const latest = [...$("messages").children].reverse().find(node => node.classList.contains("ai"));
        if (latest?.offsetHeight > $("messages").clientHeight) $("messages").scrollTop = latest.offsetTop;
        else scrollToLatest();
      }
    }
  }
}

$("chat-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = $("chat-text");
  const text = input.value.trim();
  if (!text || chatSending) return;
  input.value = ""; input.style.height = "auto"; saveDraft("chat", "");
  const sent = await send("chat", text);
  if (!sent && !chatPending && !input.value) { input.value = text; saveDraft("chat", text); }
});
$("chat-text").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); $("chat-form").requestSubmit(); }
});
$("chat-text").addEventListener("input", () => {
  const input = $("chat-text");
  input.style.height = "auto";
  input.style.height = `${Math.min(input.scrollHeight, 72)}px`;
  saveDraft("chat", input.value);
});
$("new-messages").addEventListener("click", scrollToLatest);
$("messages").addEventListener("scroll", () => {
  const box = $("messages");
  if (box.scrollHeight - box.scrollTop - box.clientHeight < 50) { $("new-messages").hidden = true; unreadCount = 0; $("unread").hidden = true; }
});
document.addEventListener("keydown", (event) => { if (event.key === "Escape") selectPane("play"); });
$("chat-close").addEventListener("click", () => selectPane("play"));
$("chat-toggle").addEventListener("click", () => selectPane("chat"));
function adjacentGame(direction) {
  if (!current || sending || current.busy || current.occupied || !current.can_start) return;
  const selected = current.room?.game || current.previous?.game || current.suggested_game;
  const index = Math.max(0, current.games.findIndex(game => game.key === selected));
  const game = current.games[(index + direction + current.games.length) % current.games.length];
  if (game) selectGame(game.key);
}
$("game-prev").addEventListener("click", () => adjacentGame(-1));
$("game-next").addEventListener("click", () => adjacentGame(1));
for (const surface of [$("games"), document.querySelector(".room-heading")]) {
  let gesture = null;
  let swiped = false;
  surface.addEventListener("pointerdown", event => {
    if (event.button !== 0) return;
    gesture = { x: event.clientX, y: event.clientY, id: event.pointerId };
    swiped = false;
  });
  surface.addEventListener("pointermove", event => {
    if (!gesture || gesture.id !== event.pointerId) return;
    const dx = event.clientX - gesture.x, dy = event.clientY - gesture.y;
    if (Math.abs(dx) > 12 && Math.abs(dx) > Math.abs(dy) * 1.5) {
      surface.setPointerCapture(event.pointerId);
      swiped = true;
    }
  });
  surface.addEventListener("pointerup", event => {
    if (!gesture || gesture.id !== event.pointerId) return;
    const dx = event.clientX - gesture.x, dy = event.clientY - gesture.y;
    if (Math.abs(dx) >= 50 && Math.abs(dx) > Math.abs(dy) * 1.5) adjacentGame(dx < 0 ? 1 : -1);
    gesture = null;
  });
  surface.addEventListener("pointercancel", () => { gesture = null; swiped = false; });
  surface.addEventListener("click", event => { if (swiped) { event.preventDefault(); event.stopPropagation(); swiped = false; } }, true);
}
// Follow the visible viewport when the on-screen keyboard opens, without moving the page.
function syncViewport() {
  const viewport = window.visualViewport;
  const editing = document.activeElement?.matches("textarea, input");
  const keyboard = editing && viewport && viewport.height < window.innerHeight - 80;
  document.documentElement.style.setProperty("--app-height", keyboard ? `${viewport.height}px` : "100dvh");
}
window.visualViewport?.addEventListener("resize", syncViewport);
window.addEventListener("resize", syncViewport);
document.addEventListener("focusin", syncViewport);
document.addEventListener("focusout", () => setTimeout(syncViewport, 0));
syncViewport();
const quickMessages = [
  ["这步怎么样？", "你觉得我刚才这一步怎么样？"],
  ["教我想想", "能教我怎么分析眼前的局势吗？先聊思路，不要替我出招。"],
  ["别放水哦", "认真一点，别故意让我，我想好好和你下一局。"],
  ["慢慢来", "不着急，我们边玩边聊，慢慢来。"],
  ["夸夸你", "你刚才那步挺厉害的，我得认真想想了。"],
  ["聊点别的", "先聊点别的吧，今天有没有什么想和我分享的？"],
];
function renderQuickMessages(room) {
  const key = room?.game || "lobby";
  if (key === quickGame) return;
  quickGame = key;
  const choices = key === "story" ? [
    ["来点反转", "聊聊这个故事吧，你觉得刚才的情节能有什么有趣反转？我们先聊灵感，不要替我续写。"],
    ["最喜欢谁？", "你最喜欢我们故事里的谁，为什么？"],
    ["接住我的梗", "你注意到我刚才留的小梗了吗？想听你说说。"],
  ] : key === "number" ? [
    ["快藏不住啦", "范围越来越小了，你是不是快藏不住啦？"],
    ["教我想想", "聊聊猜数字的思路吧，不要透露答案，也别替我猜。"],
    ["来点鼓励", "给我一点鼓励吧，我再想想。"],
  ] : key === "rps" ? [
    ["心理战开始", "心理战开始了！你觉得我下一拳会怎么想？先别揭晓你的出拳。"],
    ["不服，再来", "这手我不服，我们认真再较量一下。"],
    ["猜猜我的心思", "你觉得我刚才在想什么？聊聊，不要替我出拳。"],
  ] : quickMessages.slice(0, 3);
  $("quick-messages").replaceChildren();
  for (const [label, message] of [...choices, ...quickMessages.slice(3)]) {
    $("quick-messages").append(button(label, "quick-message", () => sendChat(message)));
  }
}
renderQuickMessages(null);
$("back-chat").addEventListener("click", () => { $("back-note").hidden = !$("back-note").hidden; });
$("return-chat").addEventListener("click", () => notice("切回微信、QQ 或原来的聊天窗口就好。这一局的进度会给你留着。"));
$("reconnect").addEventListener("click", () => boot());
document.querySelectorAll("[data-pane]").forEach((node) => node.addEventListener("click", () => selectPane(node.dataset.pane)));
window.addEventListener("online", () => refresh());
window.addEventListener("hashchange", () => { if (location.hash) location.reload(); });
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });

async function boot() {
  const token = location.hash.slice(1) || invitationToken;
  if (token) {
    invitationToken = token;
    // Remove the invitation from visible history before starting network I/O.
    history.replaceState(null, "", location.pathname);
    try {
      const state = await request("session", { token });
      invitationToken = "";
      pending = null; storage("clear"); chatPending = null; storage("clear", null, "chat"); appliedStamp = 0; apply(state); notice("");
    } catch (error) {
      $("entry").hidden = false; $("entry-text").textContent = error.message; status("从聊天邀请回来吧");
    }
  } else {
    pending = storage("get");
    chatPending = storage("get", null, "chat");
    await refresh();
    if ((pending || chatPending) && current) notice("刚才的操作还在等确认，可以接着完成。", true);
  }
}

await boot();
setInterval(() => { if (!document.hidden && current) refresh(); }, 1800);

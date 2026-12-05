import { el, button } from "./ui.js";
import { gamePicker } from "./game-picker.js";
import { createReader } from "./text-reader.js";
import { voiceChat } from "./voice-chat.js";
import { novelReader } from "./novel.js";

const $ = (id) => document.getElementById(id);
const standalone = new URLSearchParams(location.search).get("mode") === "voice";
let current = null;
let sending = false;
let connected = false;
let appliedStamp = 0;
let renderedRoom = "";
let renderedMessages = "";
let renderedControls = "";
let lastBusy = false;
let renderToken = 0;
let pending = null;
let refreshInFlight = false;
let conversationId = "";
let unreadCount = 0;
let knownMessageIds = null;
let chatSending = false;
let chatPending = null;
let previewMessage = null;
let gameEvents = [];
let activeRenderer = null;
let switchRequest = null;
let quickGame = "";
let invitationToken = "";
const modules = new Map();
const pendingKey = `play-together-pending:${location.pathname}`;
const renderGames = gamePicker($, selectGame, canChooseGame);
const chatReader = createReader($("messages"), "还没有聊天消息。", clearUnread);
const feedbackReader = createReader($("feedback-reader"), "还没有对局消息。");
const voicePath = "games/chat/voice";
const voice = voiceChat($("voice-toggle"), voiceStatus, {
  capabilities: signal => request(voicePath, undefined, { signal }),
  submit: sendVoice,
  fetchReply: (id, signal) => request(voicePath, { id }, { signal, audio: true }),
  notice,
});
const novel = novelReader($, (body, options) => request("games/chat/novel", body, options), () => voice.stop());
if (standalone) {
  document.body.classList.add("voice-page");
  document.title = "陪它玩 · 语音对话";
  $("play-pane").hidden = true;
  $("voice-back").hidden = false;
  $("chat-title").textContent = "语音对话";
  $("entry-text").textContent = "在原聊天发送 /play_voice，打开伙伴发来的链接。";
}

class RequestError extends Error {
  constructor(message, status = 0) { super(message); this.status = status; }
}

async function request(path, body, { signal, chunk = false, audio = false, query, timeoutMs, keepalive = false } = {}) {
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (signal?.aborted) abort();
  signal?.addEventListener("abort", abort, { once: true });
  const timer = setTimeout(abort, timeoutMs ?? (body === undefined || chunk ? 15000 : 180000));
  try {
    const url = new URL(`./api/${path}`, location.href);
    if (standalone) url.searchParams.set("mode", "voice");
    for (const [key, value] of Object.entries(query || {})) url.searchParams.set(key, value);
    const response = await fetch(url, {
      method: body === undefined ? "GET" : chunk ? "PUT" : "POST", credentials: "same-origin", cache: "no-store",
      headers: body === undefined ? {} : { "Content-Type": chunk ? "application/octet-stream" : "application/json" },
      body: body === undefined || chunk ? body : JSON.stringify(body),
      signal: controller.signal,
      keepalive,
    });
    if (response.ok && chunk) return;
    if (response.ok && audio) return await response.arrayBuffer();
    const value = await response.json().catch(() => null);
    if (!response.ok || !value) {
      throw new RequestError(value?.error || "小屋暂时没有回应，过一会儿再试。", response.status);
    }
    return value;
  } catch (error) {
    if (error instanceof RequestError) throw error;
    throw new RequestError("连接暂时断开了，进度会保留。网络恢复后再接着玩。");
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", abort);
  }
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
  if (retry && pending) $("notice").append(button("重试操作", "secondary", () => submitPending()));
  if (retry && chatPending) $("notice").append(button("重试消息", "secondary", () => sendChat()));
}

function status(text) {
  $("connection").textContent = text;
  $("presence").dataset.connected = String(connected);
}

function voiceStatus(text) {
  $("voice-status").textContent = text;
  $("connection").hidden = Boolean(text);
}

function draftKey(kind) { return `play-together-draft:${location.pathname}:${conversationId}:${kind}`; }
function getDraft(kind) { try { return sessionStorage.getItem(draftKey(kind)) || ""; } catch { return ""; } }
function saveDraft(kind, value) {
  if (!conversationId) return;
  try { if (value) sessionStorage.setItem(draftKey(kind), value); else sessionStorage.removeItem(draftKey(kind)); } catch { /* embedded browser storage is optional */ }
}
function chatVisible() { return !$("chat-pane").hidden; }

function clearUnread() {
  unreadCount = 0;
  $("unread").hidden = true;
}

function setDisabled() {
  const unavailable = Boolean(current?.occupied) || !current?.can_start;
  document.querySelectorAll("#game-input button, #game-input input, #game-input textarea, #game-view button, #game-view input, #room-actions button, #games button, #library-results button").forEach((node) => {
    if (node.closest(".reader-controls")) return;
    node.disabled = unavailable || sending || (current?.busy && node.dataset.interrupt !== "true") || node.dataset.gameDisabled === "true";
  });
  $("chat-text").disabled = !current?.can_chat;
  $("chat-form").querySelector("button").disabled = chatSending || !current?.can_chat;
  document.querySelectorAll(".quick-message").forEach(node => { node.disabled = chatSending || !current?.can_chat; });
  $("thinking").hidden = !sending && !current?.busy;
  $("chat-thinking").hidden = !chatSending;
  voice.update(current?.can_voice, chatSending || Boolean(chatPending));
  novel.update(current?.can_novel, current?.conversation_id);
}

function canChooseGame() {
  return Boolean(current?.can_start && !current.occupied && !sending && !current.busy);
}

async function selectGame(key) {
  if (!canChooseGame()) return;
  const room = current.room;
  if (!room || room.phase === "invite") return send("start", key);
  if (key === room.game) {
    if (room.phase === "paused") return send("resume");
    return;
  }
  const game = current.games.find(item => item.key === key);
  if (game) {
    switchRequest = { roomId: room.id, key };
    $("switch-title").textContent = `切换到${game.name}？`;
    $("switch-dialog").returnValue = "cancel";
    $("switch-dialog").showModal();
  }
}

function renderGameText(root, room) {
  const reader = createReader(root, "");
  function update(next) {
    reader.update([{ id: String(next.revision), text: next.view?.text || next.last_reply || next.name || "这局已保存。" }]);
  }
  update(room);
  activeRenderer = { roomId: room.id, script: room.script, update, destroy: reader.destroy };
}

async function renderGame(room) {
  const token = ++renderToken;
  const root = $("game-view");
  if (activeRenderer && activeRenderer.roomId === room?.id && activeRenderer.script === room?.script && room?.phase !== "invite") {
    activeRenderer.update(room);
    return;
  }
  activeRenderer?.destroy?.();
  activeRenderer = null;
  root.replaceChildren();
  if (!room || room.phase === "invite") {
    const hero = el("div", "empty-hero");
    const suggested = current.games.find((game) => game.key === current.suggested_game);
    hero.append(el("div", "empty-orbit", suggested?.icon || "✦"),
      el("h2", "", current.occupied ? "这一桌正在游戏" : room ? "收到游戏邀请" : suggested ? `一起玩${suggested.name}？` : current.games.length ? "今天玩什么？" : "暂无可用游戏"),
      el("p", "", current.occupied ? "等当前对局结束后即可入座。" : room ? "准备好了就开始。" : suggested?.description || (current.games.length ? "从上方选择一种玩法。" : "可以先和伙伴聊聊。")));
    if (!room && !current.occupied && suggested) hero.append(button("开始游戏", "primary", () => send("start", suggested.key)));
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
        const renderer = module.render(root, room, { move: (value) => send("move", typeof value === "string" ? value : JSON.stringify(value)), action: send });
        if (renderer?.update) activeRenderer = { ...renderer, roomId: room.id, script: room.script };
        setDisabled();
      }
    } else {
      renderGameText(root.appendChild(el("div", "game-text")), room);
    }
  } catch {
    if (token === renderToken) renderGameText(root.appendChild(el("div", "game-text")), room);
  }
}

function renderControls(room, finished) {
  const signature = JSON.stringify([room?.id, room?.phase, room?.controls, finished, current.occupied]);
  if (signature === renderedControls) return;
  renderedControls = signature;
  $("game-input").replaceChildren();
  $("room-actions").replaceChildren();
  $("room-actions").hidden = true;
  $("game-controls").hidden = !room;
  $("result").hidden = !finished;
  if (finished) {
    const titles = { user_won: "这局你赢啦，真有你的。", bot_won: "这回让我小小得意一下。", draw: "这一局握手言和，再来一盘？", story_finished: "一个只属于我们的故事，收好啦。", stopped: "这局先放好，下次再一起玩。" };
    $("result").textContent = titles[room.outcome] || "这局已经收好，要再玩一次吗？";
    $("game-input").append(button("再来一局", "primary", () => send("again", room.game)));
    return;
  }
  if (!room) return;
  if (room.phase === "invite") {
    $("game-input").append(button("开始游戏", "primary", () => send("start", room.game)));
    return;
  }
  if (room.phase === "paused") {
    $("game-input").append(button("继续游戏", "primary", () => send("resume")));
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
      } else input.rows = 1;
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
  const actions = el("details", "room-actions");
  actions.append(el("summary", "", "更多"));
  const menu = el("div", "actions-menu");
  function addAction(label, action, className, interrupts = false) {
    const control = button(label, className, () => { actions.open = false; send(action); });
    if (interrupts) control.dataset.interrupt = "true";
    menu.append(control);
  }
  addAction("提示", "hint", "");
  if (room.phase === "playing") addAction("暂停", "pause", "", true);
  addAction(room.controls?.concede_label || "结束这局", "concede", "");
  addAction("收起这局", "stop", "danger", true);
  actions.append(menu);
  $("room-actions").append(actions);
  $("room-actions").hidden = false;
  $("game-controls").hidden = !$("game-input").childElementCount;
}

function readerEntry(message) {
  const author = message.role === "human" ? "你" : message.role === "ai" ? "伙伴" : "对局";
  const time = message.time ? new Date(message.time * 1000).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" }) : "";
  return { id: message.id, label: [author, message.voice && "语音", time].filter(Boolean).join(" · "), text: message.text };
}

function renderMessages(messages = []) {
  if (chatSending && chatPending && !messages.some(message => message.request_id === chatPending.id)) {
    messages = [...messages, { id: `pending:${chatPending.id}`, role: "human", kind: "chat", text: chatPending.value }];
  }
  const chat = messages.filter(message => message.kind !== "game" && message.role !== "system");
  const signature = JSON.stringify(chat);
  if (signature === renderedMessages) return;
  renderedMessages = signature;
  if (knownMessageIds) unreadCount += chat.filter(message => message.role === "ai" && !knownMessageIds.has(message.id)).length;
  knownMessageIds = new Set(chat.map(message => message.id));
  previewMessage = [...chat].reverse().find(message => message.role === "ai");
  $("chat-preview").hidden = !previewMessage;
  $("preview-text").textContent = previewMessage?.text || "";
  $("unread").textContent = String(unreadCount);
  $("unread").hidden = !unreadCount;
  chatReader.update(chat.map(readerEntry));
}

function apply(value) {
  if (value.stamp < appliedStamp) return;
  appliedStamp = value.stamp || appliedStamp;
  current = value;
  if (conversationId !== value.conversation_id) {
    voice.stop();
    conversationId = value.conversation_id || "";
    knownMessageIds = null; unreadCount = 0; renderedMessages = "";
    $("chat-text").value = getDraft("chat");
    $("unread").hidden = true;
  }
  connected = true;
  status(!standalone && value.busy ? "正在想下一句话" : "伙伴在这里");
  const modeAvailable = !standalone || value.can_dialogue;
  $("entry").hidden = modeAvailable;
  $("space").hidden = !modeAvailable;
  $("chat-toggle").hidden = standalone;
  $("voice-entry").hidden = standalone || !value.can_dialogue;
  if (standalone) {
    $("chat-pane").hidden = !modeAvailable;
    if (!modeAvailable) $("entry-text").textContent = "独立语音对话暂未开放，可以回到游戏小屋。";
  } else renderPlay(value);
  renderMessages(value.messages || []);
  if (lastBusy && !value.busy && !sending && !pending && !chatPending) notice("");
  lastBusy = value.busy;
  setDisabled();
}

function renderPlay(value) {
  renderGames(value.games, value.room?.game, value.room ? "" : value.suggested_game);
  const room = value.room || value.previous;
  const game = value.games.find(item => item.key === (room?.game || value.suggested_game));
  const finished = !value.room && Boolean(value.previous) && !value.occupied;
  gameEvents = (value.occupied ? [] : room?.messages || []).filter(item => item.kind === "game" || item.role === "system");
  const event = [...gameEvents].reverse().find(item => item.role !== "human");
  $("game-moment").hidden = !event;
  $("moment-text").textContent = event?.text || "";
  if ($("feedback-dialog").open) feedbackReader.update(gameEvents.map(readerEntry));
  renderQuickMessages(game);
  const signature = JSON.stringify([room?.id, room?.revision, room?.phase, room?.last_reply, finished, value.occupied, value.suggested_game]);
  if (signature !== renderedRoom) {
    renderedRoom = signature;
    $("room-name").textContent = room && !value.occupied ? room.name || game?.name || "上一局" : "游戏小屋";
    const phase = finished ? "已结束" : ({ invite: "邀请", playing: "进行中", paused: "已暂停" }[room?.phase] || "");
    $("phase").textContent = phase;
    $("phase").hidden = value.occupied || !phase;
    renderGame(value.occupied ? null : room);
    renderControls(value.occupied ? null : room, finished);
  }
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
      setDisabled();
      $("space").hidden = true; $("entry").hidden = false;
      selectPane(false);
      $("chat-toggle").hidden = true;
      if ($("library-dialog").open) $("library-dialog").close();
      $("entry-text").textContent = error.message;
      status("从聊天邀请回来吧");
    } else notice(error.message, Boolean(pending || chatPending));
  } finally { refreshInFlight = false; }
}

async function send(action, value = "") {
  if (action === "chat") return sendChat(value);
  if (!current || sending || (current.busy && action !== "pause" && action !== "stop")) return false;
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
  voice.stop();
  storage("set", chatPending, "chat");
  chatSending = true; setDisabled(); notice(""); renderMessages(current.messages || []);
  let ok = false;
  try {
    const response = await request("action", chatPending);
    chatPending = null; storage("clear", null, "chat"); apply(response); ok = true;
  } catch (error) {
    if (error.status && error.status < 500) { chatPending = null; storage("clear", null, "chat"); }
    notice(error.message, Boolean(chatPending));
  } finally {
    chatSending = false; setDisabled(); renderMessages(current?.messages || []);
  }
  return ok;
}

async function sendVoice(wav, partSize, signal, onUploaded) {
  if (!current?.can_voice || chatSending || chatPending) throw new RequestError("等这条消息接上后再说。");
  const id = globalThis.crypto?.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  chatSending = true;
  setDisabled();
  notice("");
  const upload = part => {
    const query = new URLSearchParams({ id, part, size: wav.byteLength });
    const start = part * partSize;
    return request(`${voicePath}?${query}`, wav.slice(start, start + partSize), { signal, chunk: true });
  };
  try {
    await upload(0);
    const count = Math.ceil(wav.byteLength / partSize);
    for (let start = 1; start < count; start += 4) {
      await Promise.all(Array.from({ length: Math.min(4, count - start) }, (_, i) => upload(start + i)));
    }
    onUploaded();
    apply(await request("action", { id, action: "chat", voice: true }, { signal }));
    return id;
  } finally {
    chatSending = false;
    setDisabled();
  }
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

function selectPane(expanded, messageId) {
  if (standalone) return;
  $("chat-pane").hidden = !expanded;
  $("chat-toggle").setAttribute("aria-expanded", String(expanded));
  $("chat-label").textContent = expanded ? "回到游戏" : "聊天";
  document.body.classList.toggle("chat-open", expanded);
  if (expanded && messageId) chatReader.show(messageId);
}

$("chat-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = $("chat-text");
  const text = input.value.trim();
  if (!text || chatSending) return;
  input.value = ""; saveDraft("chat", "");
  const sent = await send("chat", text);
  if (!sent && !chatPending && !input.value) { input.value = text; saveDraft("chat", text); }
});
$("chat-text").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); $("chat-form").requestSubmit(); }
});
$("chat-text").addEventListener("input", () => saveDraft("chat", $("chat-text").value));
$("chat-toggle").addEventListener("click", () => selectPane(!chatVisible()));
$("chat-preview").addEventListener("click", () => selectPane(true, previewMessage?.id));
$("game-moment").addEventListener("click", () => {
  $("feedback-dialog").showModal();
  feedbackReader.update(gameEvents.map(readerEntry));
  feedbackReader.show();
});
$("switch-dialog").addEventListener("close", () => {
  const request = switchRequest;
  switchRequest = null;
  if (request && $("switch-dialog").returnValue === "switch" && current?.room?.id === request.roomId) send("switch", request.key);
});
document.addEventListener("click", event => {
  const actions = $("room-actions").querySelector("details[open]");
  if (actions && !actions.contains(event.target)) actions.open = false;
});
document.addEventListener("keydown", event => {
  if (event.key !== "Escape" || event.defaultPrevented || document.querySelector("dialog[open]")) return;
  const actions = $("room-actions").querySelector("details[open]");
  if (actions) {
    actions.open = false;
    actions.querySelector("summary").focus();
  } else if (chatVisible()) {
    selectPane(false);
    $("chat-toggle").focus();
  }
});

function syncViewport() {
  const viewport = window.visualViewport;
  const editing = document.activeElement?.matches("textarea, input");
  const keyboard = Boolean(editing && viewport && viewport.scale <= 1 && viewport.height < document.documentElement.clientHeight - 75);
  document.body.classList.toggle("keyboard-open", keyboard);
  if (keyboard) document.documentElement.style.setProperty("--app-height", `${viewport.height}px`);
  else document.documentElement.style.removeProperty("--app-height");
}
window.visualViewport?.addEventListener("resize", syncViewport);
window.addEventListener("resize", syncViewport);
document.addEventListener("focusin", syncViewport);
document.addEventListener("focusout", () => setTimeout(syncViewport, 0));
syncViewport();

function renderQuickMessages(game) {
  const key = game?.key || "lobby";
  if (key === quickGame) return;
  quickGame = key;
  const quick = $("quick-messages");
  const choices = game?.quick_messages?.length ? game.quick_messages : [["聊点别的", "今天有没有什么想和我分享的？"]];
  quick.replaceChildren(...choices.map(([label, message]) => button(label, "quick-message", () => sendChat(message))));
  quick.hidden = false;
}
$("reconnect").addEventListener("click", () => boot());
window.addEventListener("online", () => refresh());
window.addEventListener("hashchange", () => { if (location.hash) location.reload(); });
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });

async function boot() {
  const token = location.hash.slice(1) || invitationToken;
  if (token) {
    invitationToken = token;
    // Remove the invitation from visible history before starting network I/O.
    history.replaceState(null, "", location.pathname + location.search);
    try {
      const state = await request("session", { token });
      invitationToken = "";
      if (!standalone) { pending = null; storage("clear"); }
      chatPending = null; storage("clear", null, "chat"); appliedStamp = 0; apply(state); notice("");
    } catch (error) {
      $("entry").hidden = false; $("entry-text").textContent = error.message; status("从聊天邀请回来吧");
    }
  } else {
    if (!standalone) pending = storage("get");
    chatPending = storage("get", null, "chat");
    await refresh();
    if ((pending || chatPending) && current) notice("刚才的操作还在等确认，可以接着完成。", true);
  }
}

await boot();
setInterval(() => { if (!document.hidden && current) refresh(); }, 1800);

import { button } from "./ui.js";
import { gamePicker } from "./game-picker.js";
import { gameRoom } from "./game-room.js";
import { createReader } from "./text-reader.js";
import { createChatFeed } from "./chat-feed.js";
import { voiceChat } from "./voice-chat.js";
import { novelReader } from "./novel.js";

const $ = (id) => document.getElementById(id);
const standalone = new URLSearchParams(location.search).get("mode") === "voice";
let current = null;
let sending = false;
let connected = false;
let appliedStamp = 0;
let stateId = "";
let renderedMessages = "";
let lastBusy = false;
let pending = null;
let refreshInFlight = false;
let conversationId = "";
let unreadCount = 0;
let knownMessageIds = null;
let chatSending = false;
let chatPending = null;
let previewMessage = null;
let gameEvents = [];
let switchRequest = null;
let quickGame = "";
let invitationToken = "";
let preferInvitation = false;
let resultBeforeInvitation;
const library = gamePicker($, selectGame, canChooseGame);
const gameTable = gameRoom($, { send, request, getDraft, saveDraft, afterRender: setDisabled });
const chatFeed = createChatFeed($("messages"), $("chat-messages"), $("chat-empty"), $("chat-latest"), clearUnread);
const feedbackReader = createReader($("feedback-reader"), "还没有对局消息。");
const voicePath = "games/chat/voice";
const voice = voiceChat($("voice-toggle"), voiceStatus, {
  capabilities: signal => request(voicePath, undefined, { signal }),
  submit: sendVoice,
  fetchReply: (id, signal) => request(voicePath, { id }, { signal, audio: true }),
  notice,
});
const novel = novelReader($, (body, options) => request("games/chat/novel", body, options),
  body => request("games/literary/workshop", body), () => voice.stop());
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
    if (conversationId && (path === "action" || path.startsWith("games/"))) {
      url.searchParams.set("conversation", conversationId);
    }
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
  if (!conversationId) return null;
  const key = `play-together-pending:${location.pathname}:${conversationId}:${lane}`;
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
  if ($("connection").textContent !== text) $("connection").textContent = text;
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
  gameTable.syncAvailability(current, sending);
  library.syncAvailability(current?.occupied ? "这张桌正在使用，可以先浏览游戏。" :
    current?.busy || sending ? "这一步完成后可以切换游戏。" : "");
  $("chat-text").disabled = !current?.can_chat;
  $("chat-form").querySelector("button").disabled = chatSending || !current?.can_chat;
  document.querySelectorAll(".quick-message").forEach(node => { node.disabled = chatSending || !current?.can_chat; });
  $("chat-thinking").hidden = !chatSending;
  voice.update(current?.can_voice, chatSending || Boolean(chatPending));
  novel.update(current?.can_novel, current?.conversation_id, current?.can_browse_works);
  const chatTools = $("chat-tools");
  chatTools.hidden = $("novel-entry").hidden && $("voice-entry").hidden;
  if (chatTools.hidden) chatTools.open = false;
}

function canChooseGame() {
  return Boolean(current?.can_start && !current.occupied && !sending && !current.busy);
}

async function selectGame(key) {
  if (!canChooseGame()) return;
  const room = current.room;
  if (!room || room.phase === "invite") {
    revealGame();
    return send("start", key);
  }
  if (key === room.game) {
    revealGame();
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
  chatFeed.update(chat.map(message => ({ ...readerEntry(message), own: message.role === "human" })));
}

function apply(value) {
  if (value.stamp < appliedStamp) return;
  if (value.unchanged && (!current || value.state_id !== stateId)) return;
  appliedStamp = value.stamp || appliedStamp;
  connected = true;
  status("伙伴在这里");
  if (value.unchanged) return;
  stateId = value.state_id || "";
  current = value;
  const changedConversation = conversationId !== value.conversation_id;
  if (changedConversation) {
    voice.stop();
    conversationId = value.conversation_id || "";
    knownMessageIds = null; unreadCount = 0; renderedMessages = "";
    pending = standalone ? null : storage("get");
    chatPending = storage("get", null, "chat");
    chatFeed.reset();
    $("chat-text").value = getDraft("chat");
    $("unread").hidden = true;
  }
  const modeAvailable = !standalone || value.can_dialogue;
  $("entry").hidden = modeAvailable;
  $("space").hidden = !modeAvailable;
  $("chat-toggle").hidden = standalone;
  $("open-library").hidden = standalone;
  $("voice-entry").hidden = standalone || !value.can_dialogue;
  if (standalone) {
    $("chat-pane").hidden = !modeAvailable;
    if (!modeAvailable) $("entry-text").textContent = "独立语音对话暂未开放，可以回到游戏小屋。";
  } else renderPlay(value);
  renderMessages(value.messages || []);
  if (lastBusy && !value.busy && !sending && !pending && !chatPending) notice("");
  if (changedConversation) pendingNotice();
  lastBusy = value.busy;
  setDisabled();
}

function renderPlay(value) {
  const recommended = value.games.find(item => item.key === value.suggested_game);
  const active = value.room && value.room.phase !== "invite";
  if (active || !recommended || value.previous?.id !== resultBeforeInvitation) preferInvitation = false;
  const result = !active && !preferInvitation ? value.previous : null;
  const room = result || value.room;
  library.update(value.games, value.room, recommended?.key);
  const definition = room?.phase === "invite" && recommended ? recommended :
    value.games.find(item => item.key === (room?.game || value.suggested_game));
  const finished = Boolean(result);
  const occupied = value.occupied && !finished;
  gameEvents = (occupied ? [] : room?.messages || []).filter(item => item.kind === "game" || item.role === "system");
  const event = [...gameEvents].reverse().find(item => item.role !== "human");
  $("game-moment").hidden = !event;
  $("moment-text").textContent = event?.text || "";
  if ($("feedback-dialog").open) feedbackReader.update(gameEvents.map(readerEntry));
  renderQuickMessages(definition);
  gameTable.update(room, definition, { finished, occupied, hasGames: Boolean(value.games.length) });
}

async function refresh() {
  if (refreshInFlight) return;
  refreshInFlight = true;
  try {
    const recovering = !connected;
    apply(await request("state", undefined, { query: { since: stateId } }));
    if (recovering && !pending && !sending && !chatPending) notice("");
  } catch (error) {
    connected = false;
    status("等网络回来，再接着玩");
    if (error.status === 401 || error.status === 403) {
      current = null;
      stateId = "";
      setDisabled();
      $("space").hidden = true; $("entry").hidden = false;
      selectPane(false);
      $("chat-toggle").hidden = true;
      $("open-library").hidden = true;
      for (const dialog of document.querySelectorAll("dialog[open]")) dialog.close("cancel");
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
  chatFeed.show();
  let ok = false;
  const owner = conversationId;
  try {
    const response = await request("action", chatPending);
    if (conversationId !== owner) return false;
    chatPending = null; storage("clear", null, "chat"); apply(response); ok = true;
  } catch (error) {
    if (conversationId !== owner) return false;
    if (error.status && error.status < 500) { chatPending = null; storage("clear", null, "chat"); }
    notice(error.message, Boolean(chatPending));
    if (error.status === 409) {
      try { apply(await request("state")); } catch { /* The next poll will retry. */ }
    }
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
  const owner = conversationId;
  try {
    const value = await request("action", pending);
    if (conversationId !== owner) return false;
    pending = null; storage("clear"); apply(value); success = true;
  } catch (error) {
    if (conversationId !== owner) return false;
    if (error.status && error.status < 500) { pending = null; storage("clear"); }
    notice(error.message, Boolean(pending));
    if (error.status === 409) {
      try { apply(await request("state")); } catch { /* retry on the next poll */ }
    }
  } finally { sending = false; renderMessages(current?.messages || []); setDisabled(); if (connected) status("伙伴在这里"); }
  return success;
}

function selectPane(expanded, messageId) {
  if (standalone) return;
  $("chat-pane").hidden = !expanded;
  if (!expanded) $("chat-tools").open = false;
  $("chat-toggle").setAttribute("aria-expanded", String(expanded));
  $("chat-label").textContent = expanded ? "回到游戏" : "聊天";
  document.body.classList.toggle("chat-open", expanded);
  if (expanded && messageId) chatFeed.show(messageId);
  else if (expanded) chatFeed.reveal();
}

function revealGame() {
  if (chatVisible() && !$("play-pane").getClientRects().length) selectPane(false);
}

$("chat-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = $("chat-text");
  const text = input.value.trim();
  if (!text || chatSending) return;
  input.value = ""; saveDraft("chat", "");
  const owner = conversationId;
  const sent = await send("chat", text);
  if (!sent && conversationId === owner && !chatPending && !input.value) { input.value = text; saveDraft("chat", text); }
});
$("chat-text").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); $("chat-form").requestSubmit(); }
});
$("chat-text").addEventListener("input", () => saveDraft("chat", $("chat-text").value));
$("chat-toggle").addEventListener("click", () => selectPane(!chatVisible()));
$("chat-preview").addEventListener("click", () => {
  selectPane(true, previewMessage?.id);
  $("chat-title").focus();
});
$("game-moment").addEventListener("click", () => {
  $("feedback-dialog").showModal();
  feedbackReader.update(gameEvents.map(readerEntry));
  feedbackReader.show();
});
$("switch-dialog").addEventListener("close", () => {
  const request = switchRequest;
  switchRequest = null;
  if (request && $("switch-dialog").returnValue === "switch" && current?.room?.id === request.roomId) {
    revealGame();
    send("switch", request.key);
  }
});
document.addEventListener("click", event => {
  if (event.target.closest("dialog")) return;
  for (const menu of document.querySelectorAll(".disclosure[open]")) {
    if (!menu.contains(event.target)) menu.open = false;
  }
});
$("novel-dialog").addEventListener("close", () => {
  const tools = $("chat-tools");
  if (tools.open) {
    tools.open = false;
    tools.querySelector("summary").focus();
  }
});
document.addEventListener("keydown", event => {
  if (event.key !== "Escape" || event.defaultPrevented || document.querySelector("dialog[open]")) return;
  const actions = document.querySelector(".disclosure[open]");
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

function pendingNotice() {
  notice(pending || chatPending ? "刚才的操作还在等确认，可以接着完成。" : "", true);
}

async function boot() {
  const token = location.hash.slice(1) || invitationToken;
  if (token) {
    invitationToken = token;
    // Remove the invitation from visible history before starting network I/O.
    history.replaceState(null, "", location.pathname + location.search);
    try {
      const state = await request("session", { token });
      invitationToken = "";
      preferInvitation = Boolean(state.suggested_game && (!state.room || state.room.phase === "invite"));
      resultBeforeInvitation = state.previous?.id;
      appliedStamp = 0; apply(state); pendingNotice();
    } catch (error) {
      if (error.status === 401 || error.status === 403) invitationToken = "";
      $("entry").hidden = false; $("entry-text").textContent = error.message; status("从聊天邀请回来吧");
    }
  } else {
    await refresh();
    if (current && (pending || chatPending)) pendingNotice();
  }
}

await boot();
setInterval(() => { if (!document.hidden && current) refresh(); }, 1800);

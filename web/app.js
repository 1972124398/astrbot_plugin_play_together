import { button, el } from "./ui.js";
import { gamePicker } from "./game-picker.js";
import { gameRoom } from "./game-room.js";
import { createReader } from "./text-reader.js";
import { createChatFeed } from "./chat-feed.js";
import { voiceChat } from "./voice-chat.js";
import { novelReader } from "./novel.js";
import { createFeedback } from "./feedback.js";

const $ = (id) => document.getElementById(id);
const standalone = new URLSearchParams(location.search).get("mode") === "voice";
const feedback = createFeedback({ get: $, standalone });
feedback.attachUI();
let fallbackClientId = "";

// Short, action-oriented notes for games whose rules deserve more than the
// one-line card description.  Every game still gets the full opening/rules
// message from the live room; these are the hand-written highlights.
const HELP_NOTES = {
  battleship: {
    goal: "先击沉伙伴的全部 5 艘战舰。",
    steps: [
      "开局先布阵：8×8 海图上的 5 艘战舰（4/3/3/2/2 格）随机摆好，可以点「重新布阵」换一套，满意后点「开始作战」。",
      "开战后点敌方海域的格子开炮；命中可以继续开炮，未命中就换伙伴开炮。谁先把对方 5 艘舰全部击沉谁获胜。",
      "敌方海域只显示已打过的格子和已击沉的舰；自己的海域会显示中弹情况。命中越多、用炮越少，越接近最少炮击纪录。",
    ],
    controls: "布阵阶段用「重新布阵 / 开始作战」；开战后点敌方海域的格子开炮，窄屏用「敌方海域 / 我方海域」标签切换。",
    tip: "命中后先沿着上下左右追打相邻格，更容易把同一艘舰击沉；别在空海域乱撒炮。",
  },
  mastermind: {
    goal: "在 8 次机会内猜出 4 颗彩珠的排列。",
    steps: [
      "答案由 4 颗彩珠组成，每颗有 6 种颜色可选，颜色可以重复。",
      "每次提交后：黑豆＝颜色和位置都正确；白豆＝颜色正确但位置不对。按数量计算，重复颜色也不会多算。",
      "填满 4 个槽再提交；猜中即胜。8 次都没中则本局结束，会公布答案。",
      "卡住时可以「更多 → 提示」揭示一个位置，每局最多 2 次；用过提示的局不计最少次数最佳。",
    ],
    controls: "点调色板彩珠填入空槽；再点已填的槽可撤回那颗；「提交」或 Enter 提交，Backspace 撤回，C 清空。数字键 1–6 可直接选色。",
    tip: "先用不同颜色试探哪些颜色存在，再根据黑白反馈收窄位置；重复色要留意数量。",
  },
  ultimate_ttt: {
    goal: "赢下 3 个小棋盘连成横、竖或斜线；每个小棋盘都是普通井字棋。",
    steps: [
      "你执 X 先手，伙伴执 O；开局第一手可以下在任意开放小棋盘的空格。",
      "之后你落在小格的相对位置，会把对手送到对应编号的小棋盘（例如落在左上角，就把对手送进左上小棋盘）。",
      "若被送去的小棋盘已经分出胜负或下满，对手可以自由选择任意仍开放的小棋盘。",
      "小棋盘三连即归你；先在大棋盘上赢下三连小棋盘的人获胜。9 个小棋盘都结束仍无人三连则平局。",
    ],
    controls: "点当前高亮小棋盘里的空格落子；自由选盘时点任意开放小棋盘的空格。方向键移动焦点，Enter 或空格落子。",
    tip: "别只盯着眼前的小棋盘：把对手送进对他不利的格子，同时为大棋盘的连线做准备。",
  },
  nine_morris: {
    goal: "成三提子，把对手压到少于 3 子或无路可走；先放完 9 枚子，再沿线路行棋。",
    steps: [
      "你执青子先手，伙伴执朱子；双方轮流把 9 枚子放到空点，放完后进入行棋阶段。",
      "每当你的 3 枚子在一条直线上连成「三」，就提走对手 1 枚子；但不能提对手已成三的子，除非对手所有在盘棋子都成三。",
      "行棋时每步把一枚己子沿线路移到相邻空点；如果你只剩 3 枚子，可以飞到任意空点。",
      "对手少于 3 枚子，或轮到对手时无路可走，你就获胜；行棋阶段连续 40 手没有提子则和棋。",
    ],
    controls: "落子时点空位；行棋时先点自己的青子，再点高亮的目标点；成三后点要提走的朱子。方向键移动焦点，Enter 或空格操作。",
    tip: "别只盯着眼前的三：让子互相照应，提子时优先拆掉对手的成三与关键子。",
  },
  nonogram: {
    goal: "按每行每列的数字涂出正确的格子，还原一幅像素小画。",
    steps: [
      "数字表示这一行/列里连续涂色的格数；多个数字之间至少空一格。",
      "点格子填色；切到「标 ×」或右键/长按可标记确定空白的格子。",
      "需要涂色的格子全部填对就完成；轻松 5×5 与经典 10×10 各记最佳用时。",
    ],
    controls: "在「填色 / 标 ×」间切换后点格子；右键或长按标 ×；「撤销」「重来」「提示」在棋盘旁。方向键移动，Enter 落笔，X 标 ×，U 撤销。",
    tip: "先找 0、满行满列和数字特别大的线索，它们最容易确定。",
  },
  checkers: {
    goal: "把对方棋子吃光，或让轮到的对方无子可走。",
    steps: [
      "点自己的棋子，再点高亮的落点；兵只能斜向前走一格。",
      "有吃子机会必须吃；连跳时同一枚棋子会锁定，继续点落点把路走完。",
      "兵到最底线立刻升王（这步结束）；王可向四个斜方向各走一步。",
      "连续 40 个半回合无吃子、无升王判和；红方先手。",
    ],
    controls: "先点棋子再点落点；双人对战时两席各在自己回合操作，多人同乐全队执红。",
    tip: "先数清必须吃的路线，再比较哪条路能留下更稳的阵型。",
  },
  gomoku: {
    goal: "在 15×15 棋盘上先连成横、竖或斜向的五子。",
    steps: [
      "点交叉点落子；单人时你执黑先手，伙伴执白。",
      "多人大桌两人各执一色；多人同乐全队一起执黑对伙伴。",
    ],
    controls: "点选空交叉点落子；对局中可随时在聊天栏说话。",
    tip: "多找活二、活三和双三，别只顾着连一条线。",
  },
  idiom_wordle: {
    goal: "在 6 次机会内猜出隐藏的四字成语。",
    steps: [
      "绿色＝字和位置都对；黄色＝字在答案里但位置不对；灰色＝答案里没有。",
      "重复字按剩余数量判定；非法、非词库或重复猜不扣次数。",
      "「提示」会揭示第 2 个字，不扣次数。",
    ],
    controls: "输入四字成语后点「提交」或回车；多人同乐共用输入框。",
    tip: "先用两个不重复的成语探出哪些字存在，再收窄位置。",
  },
};

// Stable random per-browser id used only to make shared-ticket joins
// idempotent: a double click or two tabs must claim the same seat instead of
// burning both seats before the httpOnly seat cookie is written. No personal
// data is involved and the server hashes it with the table's ticket lineage.
function browserClientId() {
  const key = "play-together-client";
  const make = () => globalThis.crypto?.randomUUID
    ? crypto.randomUUID()
    : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}-${Math.random().toString(36).slice(2, 12)}`;
  try {
    const stored = localStorage.getItem(key);
    if (stored && /^[A-Za-z0-9_-]{8,80}$/.test(stored)) return stored;
    const created = make();
    localStorage.setItem(key, created);
    return created;
  } catch { /* private mode / embedded browser: fall through to cookie */ }
  const match = document.cookie.match(/(?:^|;\s*)play_client=([A-Za-z0-9_-]{8,80})/);
  if (match) return match[1];
  if (!fallbackClientId) {
    fallbackClientId = make();
    try { document.cookie = `play_client=${fallbackClientId}; path=/; max-age=31536000; SameSite=Lax`; } catch { /* optional */ }
  }
  return fallbackClientId;
}
let current = null;
let sending = false;
let creatingTable = false;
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
let sharedLink = "";
let preferInvitation = false;
let resultBeforeInvitation;
let lastPlayedRoomId = "";
const library = gamePicker($, selectGame, canChooseGame, {
  clearRecords: clearGameRecords,
  createTable: (mode, key) => createTable(mode, key),
});
const gameTable = gameRoom($, {
  send, request, getDraft, saveDraft, afterRender: setDisabled,
  shareLink: () => sharedLink,
  inviteLink: () => inviteLink(),
  renameSeat: name => renameSeat(name),
  openHelp: () => openHelp(),
});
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
  $("experience-toggle").hidden = true;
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
    current?.busy || sending ? "这一步完成后可以切换游戏。" :
    (!current?.room && (current?.previous?.pvp || current?.previous?.party) && !current?.can_start)
      ? "旁观不能开始新游戏；回聊天自己开一桌吧。" : "");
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
  // Only a LIVE table (lobby/playing/paused) refuses library selection.  Once
  // a PvP/party table has finished (shown via `previous`), seat members may pick
  // any enabled game from the library: selecting it leaves the table and starts
  // a fresh solo round for that member (server: finished-table `start` with an
  // explicit game key).  Spectators keep can_start=false and stay read-only.
  const table = Boolean(current?.room?.pvp || current?.room?.party);
  return Boolean(current?.can_start && !current.occupied && !sending && !current.busy && !table);
}

function helpRuleText(room) {
  const direct = room?.view?.rules;
  if (typeof direct === "string" && direct.trim().length >= 24) return direct.trim().slice(0, 2400);
  const messages = (room?.messages || [])
    .filter(item => item && item.kind === "game" && item.role !== "human"
      && typeof item.text === "string" && item.text.trim())
    .map(item => item.text.trim());
  // The opening/rules narration is nearly always the longest game message;
  // choosing it by length avoids picking up an earlier lobby notice.
  const longest = messages.sort((a, b) => b.length - a.length)[0] || "";
  return longest.slice(0, 2400);
}

function fillHelpNotes(key) {
  const host = $("help-notes");
  if (!host) return;
  host.replaceChildren();
  const notes = HELP_NOTES[key];
  if (!notes) return;
  const grid = el("div", "help-note-grid");
  const addRow = (label, copy) => {
    if (!copy) return;
    grid.append(el("span", "help-note-label", label), copy);
  };
  if (notes.goal) addRow("目标", el("div", "help-note-copy", notes.goal));
  if (Array.isArray(notes.steps) && notes.steps.length) {
    const list = el("ol", "help-note-steps");
    for (const step of notes.steps) list.append(el("li", "", step));
    const copy = el("div", "help-note-copy");
    copy.append(list);
    addRow("玩法", copy);
  }
  if (notes.controls) addRow("操作", el("div", "help-note-copy", notes.controls));
  if (notes.tip) addRow("小贴士", el("div", "help-note-copy", notes.tip));
  if (grid.childElementCount) host.append(grid);
}

// Read-only rule sheet: it reads the current game/lobby/welcome metadata and
// the current room's public rules; it never sends an action or reveals hidden state.
let helpReturnFocus = null;
function openHelp(requestedKey = "", trigger = null) {
  const dialog = $("help-dialog");
  helpReturnFocus = trigger instanceof HTMLElement
    ? trigger
    : (document.activeElement instanceof HTMLElement ? document.activeElement : null);
  const room = current?.room;
  const liveRoom = room && room.phase !== "invite" ? room : null;
  const inviteRoom = room && room.phase === "invite" ? room : null;
  const previous = current?.previous;
  const key = (typeof requestedKey === "string" && requestedKey !== "welcome" ? requestedKey : "")
    || liveRoom?.game || inviteRoom?.game || current?.suggested_game || previous?.game || "";
  const game = current?.games?.find(item => item.key === key);
  // A lobby shows the table being prepared; a welcome screen shows the
  // suggested game.  Only an actual live/finished round has this-round rules.
  const table = liveRoom || inviteRoom || (previous?.game === key ? previous : null);
  if (!dialog || !game) return;
  $("help-icon").textContent = game.icon || "✦";
  $("help-title").textContent = `${game.name} · 玩法说明`;
  $("help-description").textContent = game.description || "一起玩一小会儿。";
  const meta = $("help-meta");
  meta.replaceChildren();
  const modeName = table?.pvp ? "双人对战" : table?.party ? "多人同乐" : "单人";
  const chips = [[modeName, "mode"]];
  if (game.category) chips.push([game.category, "category"]);
  if (game.duration) chips.push([`约 ${game.duration}`, "time"]);
  for (const [label, kind] of chips) {
    const chip = el("span", "help-chip", label);
    chip.dataset.kind = kind;
    meta.append(chip);
  }
  fillHelpNotes(game.key);
  const ruleText = table && table.phase !== "invite" ? helpRuleText(table) : "";
  $("help-rules").textContent = ruleText;
  $("help-rules-wrap").hidden = !ruleText;
  const scroll = dialog.querySelector(".help-scroll");
  dialog.showModal();
  if (scroll) scroll.scrollTop = 0;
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
    const currentName = current.games.find(item => item.key === room.game)?.name || "当前玩法";
    $("switch-title").textContent = `从「${currentName}」换到「${game.name}」？`;
    $("switch-dialog").returnValue = "cancel";
    $("switch-dialog").showModal();
  }
}

function tableMySeat() {
  const table = current?.room || current?.previous;
  return Number.isInteger(table?.my_seat) ? table.my_seat : null;
}

function readerEntry(message) {
  // PvP table chat is shared by both seats: `seat` (and the seat name) decides
  // who said it. Solo chat and companion replies keep the original labels.
  let author;
  if (Number.isInteger(message.seat)) {
    author = tableMySeat() === message.seat ? "你" : message.name || `玩家 ${message.seat + 1}`;
  } else author = message.role === "human" ? "你" : message.role === "ai" ? "伙伴" : "对局";
  const time = message.time ? new Date(message.time * 1000).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" }) : "";
  return { id: message.id, label: [author, message.voice && "语音", time].filter(Boolean).join(" · "), text: message.text };
}

function renderMessages(messages = []) {
  if (chatSending && chatPending && !messages.some(message => message.request_id === chatPending.id)) {
    messages = [...messages, { id: `pending:${chatPending.id}`, role: "human", kind: "chat", text: chatPending.value }];
  }
  const chat = messages.filter(message => message.kind !== "game" && message.role !== "system");
  const mySeat = tableMySeat();
  const signature = JSON.stringify([chat, mySeat]);
  if (signature === renderedMessages) return;
  renderedMessages = signature;
  if (knownMessageIds) unreadCount += chat.filter(message => message.role === "ai" && !knownMessageIds.has(message.id)).length;
  knownMessageIds = new Set(chat.map(message => message.id));
  previewMessage = [...chat].reverse().find(message => message.role === "ai");
  $("chat-preview").hidden = !previewMessage;
  $("preview-text").textContent = previewMessage?.text || "";
  $("unread").textContent = String(unreadCount);
  $("unread").hidden = !unreadCount;
  chatFeed.update(chat.map(message => ({
    ...readerEntry(message),
    own: Number.isInteger(message.seat) ? message.seat === mySeat : message.role === "human",
  })));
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
  // 0.32.0: the library (multi-player records, 18 achievements and the
  // clear-records UI) must stay reachable after a PvP/party table ENDS: only a
  // LIVE table hides the entry.  Finished tables are shown via `previous`.
  $("open-library").hidden = standalone || Boolean(value.room?.pvp || value.room?.party);
  $("voice-entry").hidden = standalone || !value.can_dialogue;
  if (standalone) {
    $("chat-pane").hidden = !modeAvailable;
    if (!modeAvailable) $("entry-text").textContent = "独立语音对话暂未开放，可以回到游戏小屋。";
  } else renderPlay(value);
  notePlayedRoom(value);
  renderMessages(value.messages || []);
  if (lastBusy && !value.busy && !sending && !pending && !chatPending) notice("");
  if (changedConversation) pendingNotice();
  lastBusy = value.busy;
  setDisabled();
}

// "Recently played" only follows the real room projection. A cancelled switch
// never produces a new room, polling the same room keeps its id, and `previous`
// (the finished snapshot) is intentionally ignored. Invite seats and occupied
// tables are not games played yet, so they wait for the playing room.
function notePlayedRoom(value) {
  const room = value.room;
  if (!room || value.occupied || room.phase === "invite" || room.pvp || room.party || room.spectator) return;
  if (typeof room.id !== "string" || !room.id || room.id === lastPlayedRoomId) return;
  if (!Array.isArray(value.games) || !value.games.some(game => game.key === room.game)) return;
  lastPlayedRoomId = room.id;
  library.remember(room.game);
}

function renderPlay(value) {
  const recommended = value.games.find(item => item.key === value.suggested_game);
  const active = value.room && value.room.phase !== "invite";
  // A PvP/party lobby is a live table too: always show its seats/start state
  // instead of an older finished result (a reload has no ticket hash to prefer).
  const tableLobby = Boolean(value.room && value.room.phase === "invite" && (value.room.pvp || value.room.party));
  if (active || tableLobby || !recommended || value.previous?.id !== resultBeforeInvitation) preferInvitation = false;
  const result = !active && !tableLobby && !preferInvitation ? value.previous : null;
  const room = result || value.room;
  library.update(value.games, value.room, recommended?.key, value.game_records || {}, value.game_history || []);
  const definition = room?.phase === "invite" && recommended ? recommended :
    value.games.find(item => item.key === (room?.game || value.suggested_game));
  const finished = Boolean(result);
  const occupied = value.occupied && !finished;
  if (occupied) feedback.resetRoom();
  else feedback.onRoom(room, { finished });
  const tableShown = Boolean(room?.pvp || room?.party);
  $("chat-title").textContent = tableShown ? "桌边聊天" : "与伙伴聊天";
  $("chat-text").placeholder = tableShown ? "和桌边的伙伴聊两句…" : "说点什么…";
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
  // Watchers of a table are read-only at the shared shell level too: game
  // renderers that don't know about `spectator` can't submit through us.
  if ((current?.room || current?.previous)?.spectator) return false;
  if (!current || sending || (current.busy && action !== "pause" && action !== "stop")) return false;
  if (pending) { notice("刚才那一步还没有确认，接上后就能继续。", true); return false; }
  const room = current.room || current.previous;
  const id = globalThis.crypto?.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  pending = { id, action, value, room_id: room?.id || null, revision: current.room?.revision ?? null };
  storage("set", pending);
  return await submitPending();
}

// "Clear my records" is its own confirmed action: it never enters the pending
// move queue, never carries a room revision, and applies the returned snapshot
// immediately so the library pills disappear in the same interaction.
async function clearGameRecords() {
  const owner = conversationId;
  const id = globalThis.crypto?.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  const value = await request("action", { id, action: "clear_records", value: "", room_id: null, revision: null });
  if (conversationId !== owner) throw new RequestError("会话已经切换，请重新打开游戏库。", 409);
  apply(value);
  return value;
}

function actionId() {
  return globalThis.crypto?.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

// 0.32.0: after a reload the page no longer knows the shared link (the #token
// was consumed by /api/session), so lobby members ask the server to mint a
// fresh shared ticket on the current table's lineage and return its invite_url.
async function inviteLink() {
  const owner = conversationId;
  const room = current?.room;
  if (!room || !(room.pvp || room.party) || room.spectator || !Number.isInteger(room.my_seat)) {
    throw new RequestError("只有已入座的朋友才能重新获取邀请链接。", 403);
  }
  let value;
  try {
    value = await request("action", { id: actionId(), action: "invite_link", value: "", room_id: room.id, revision: room.revision });
  } catch (error) {
    if (error.status !== 409) throw error;
    // A friend joined / renamed while the link was requested: refresh once and
    // retry with the current revision (the table is still the same).
    const fresh = await request("state");
    if (conversationId !== owner) throw new RequestError("会话已经切换，请重新打开。", 409);
    apply(fresh);
    const again = current?.room;
    if (!again || !(again.pvp || again.party) || again.spectator) throw new RequestError("这一桌已经结束了。", 409);
    value = await request("action", { id: actionId(), action: "invite_link", value: "", room_id: again.id, revision: again.revision });
  }
  if (conversationId !== owner) throw new RequestError("会话已经切换，请重新打开。", 409);
  if (value.invite_url) sharedLink = value.invite_url;
  apply(value);
  return sharedLink;
}

// 0.32.0 lobby nickname: only the caller's own seat can be renamed (the server
// resolves it from the authenticated access, never from the body).
async function renameSeat(name) {
  const owner = conversationId;
  const room = current?.room;
  if (!room || !(room.pvp || room.party) || room.spectator || !Number.isInteger(room.my_seat)) {
    throw new RequestError("这一桌现在不能改名。", 403);
  }
  let value;
  try {
    value = await request("action", { id: actionId(), action: "rename_seat", value: name, room_id: room.id, revision: room.revision });
  } catch (error) {
    if (error.status === 409) {
      try {
        const fresh = await request("state");
        if (conversationId === owner) apply(fresh);
      } catch { /* keep the original friendly error */ }
    }
    throw error;
  }
  if (conversationId !== owner) throw new RequestError("会话已经切换，请重新打开。", 409);
  apply(value);
  return value;
}

// 0.33.0: open a PvP / party lobby straight from the game library.  The server
// creates the lobby with the caller as seat 0 and returns snapshot + invite_url;
// we remember that URL (so the lobby's 复制邀请链接 and the in-table 邀请朋友
// button can copy it directly) and switch the page to the new lobby.
async function createTable(mode, key) {
  if (creatingTable) return false;
  const room = current?.room;
  if (!current || room || current.occupied || sending || pending || current.busy) {
    notice(room ? "这一桌还在，先收尾再开新桌。" : "现在还不能开新桌，稍等一下再试。", true);
    return false;
  }
  if (mode !== "pvp" && mode !== "party") return false;
  const id = actionId();
  creatingTable = true;
  try {
    const value = await request("action", {
      id, action: "create_table", value: JSON.stringify({ mode, game: key }),
      room_id: null, revision: null,
    });
    const opened = Boolean(value.room && (value.room.pvp || value.room.party));
    if (!opened) {
      notice("没有开出新桌，请再试一次。", true);
      return false;
    }
    // Always follow the new table's link: never keep a stale URL from an old
    // table if the response somehow lacked invite_url (the lobby button would
    // then call invite_link itself).
    sharedLink = value.invite_url || "";
    const dialog = $("library-dialog");
    if (dialog?.open) dialog.close("create");
    notice("");
    apply(value);
    // Like selectGame(): if the chat drawer/pane is covering the game, reveal
    // the freshly opened lobby immediately.
    revealGame();
    return true;
  } catch (error) {
    // A lost response: the lobby may already exist.  On a 409, refresh once and
    // treat an existing PvP/party room as the successful result of this click.
    if (error?.status === 409) {
      try {
        const fresh = await request("state");
        if (fresh.room && (fresh.room.pvp || fresh.room.party)) {
          sharedLink = "";
          const dialog = $("library-dialog");
          if (dialog?.open) dialog.close("create");
          notice("");
          apply(fresh);
          revealGame();
          return true;
        }
      } catch { /* fall through to the original friendly error */ }
    }
    feedback.error();
    notice(error?.message || "开桌没有成功，请稍后再试。", true);
    return false;
  } finally {
    creatingTable = false;
  }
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
    feedback.error();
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
$("help-close")?.addEventListener("click", () => $("help-dialog").close("done"));
$("help-done")?.addEventListener("click", () => $("help-dialog").close("done"));
$("help-dialog")?.addEventListener("click", event => {
  if (event.target === $("help-dialog")) $("help-dialog").close("done");
});
$("help-dialog")?.addEventListener("close", () => {
  // 0.35: the opener can be the welcome button, the persistent 说明 button or
  // an item inside the "更多" disclosure (which closes itself on click).  Give
  // focus back to the actual visible trigger; only fall back to the summary.
  const preferred = helpReturnFocus;
  helpReturnFocus = null;
  if (preferred?.isConnected && preferred.getClientRects().length && !preferred.closest("[hidden]")) {
    preferred.focus({ preventScroll: true });
    return;
  }
  const summary = $("room-actions")?.querySelector("summary");
  if (summary && !$("room-actions").hidden) summary.focus({ preventScroll: true });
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
// Generic keyboard shield for watchers of a table (PvP / party): some game
// renderers listen for keys on document/window (e.g. number-bomb's digit keys)
// and would still receive them while #game-view is inert.  Intercept in the
// capture phase so those game-level handlers never run for a spectator; Tab's
// default focus movement is kept (we only stop propagation) and dialogs are
// left alone.  `send()` and the server's 403 remain the final guards.
for (const type of ["keydown", "keyup"]) {
  document.addEventListener(type, event => {
    const table = current?.room || current?.previous;
    if (!table || !table.spectator || !(table.pvp || table.party)) return;
    if (event.target instanceof Element && event.target.closest("dialog")) return;
    event.stopImmediatePropagation();
  }, true);
}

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
    const linkWithToken = location.href;
    // Remove the invitation from visible history before starting network I/O.
    history.replaceState(null, "", location.pathname + location.search);
    try {
      const state = await request("session", { token, client: browserClientId() });
      invitationToken = "";
      // Keep the shared link in memory so a seated player can forward it to
      // another friend from the lobby; a personal /play link is never shared.
      if (state.room?.pvp || state.room?.party) sharedLink = linkWithToken;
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

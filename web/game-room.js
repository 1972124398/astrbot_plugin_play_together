import { button, el } from "./ui.js";
import { createReader } from "./text-reader.js";

const phases = { playing: "进行中", paused: "已暂停" };
const results = {
  user_won: "这局你赢了。",
  bot_won: "伙伴赢了这局。",
  draw: "这局打成平手。",
  story_finished: "故事写完了。",
  adventure_loss: "这次探索结束了。",
  adventure_end: "走到了这个故事的结局。",
  web_finished: "这局已结束。",
  puzzle_win: "挑战完成，真漂亮。",
  puzzle_over: "没有可以继续的步数了，这局到这里。",
  divination_finished: "已成卦。",
  tarot_finished: "抽牌完成。",
  chain_complete: "接龙挑战完成。",
  stopped: "这局已放弃，未计入胜负。",
};

// Only used to pick a small result badge and accent; unknown outcomes fall back gracefully.
const resultTones = {
  user_won: "win",
  puzzle_win: "win",
  chain_complete: "win",
  story_finished: "done",
  adventure_end: "done",
  web_finished: "done",
  divination_finished: "done",
  tarot_finished: "done",
  draw: "draw",
  bot_won: "loss",
  adventure_loss: "loss",
  puzzle_over: "over",
  stopped: "stopped",
};

// PvP result bar: neutral wording for spectators, own perspective for seats.
// `outcome` keeps seat 0's perspective in the stored snapshot; a viewer's
// `winner_seat` is authoritative for who won.
const pvpWinners = { user_won: 0, bot_won: 1 };

function pvpWinner(room) {
  if (Number.isInteger(room?.winner_seat)) return room.winner_seat;
  return pvpWinners[room?.outcome] ?? null;
}

function pvpResultText(room) {
  const outcome = room?.outcome || "";
  if (outcome === "draw") return "这局打成平手。";
  if (outcome === "stopped") return "这局已放弃，未计入胜负。";
  const winner = pvpWinner(room);
  const name = (room?.seats || []).find(item => item.seat === winner)?.name || "";
  if (winner === null) return outcome ? "这局已结束。" : "这一局结束了。";
  if (room?.spectator) return name ? `「${name}」拿下了这局。` : "这局已分出胜负。";
  if (room?.my_seat === winner) return "你赢了这局。";
  return name ? `「${name}」拿下了这局。` : "这局由对手拿下。";
}

function pvpResultTone(room) {
  const outcome = room?.outcome || "";
  if (outcome === "draw") return "draw";
  if (outcome === "stopped") return "stopped";
  const winner = pvpWinner(room);
  if (winner === null) return "unknown";
  if (room?.spectator) return "done";
  return room?.my_seat === winner ? "win" : "loss";
}

// Party spectator result: neutral "friend team vs AI companion" wording; the
// seated members keep the solo result text/tone (same team, same outcome).
const partySpectatorResults = {
  user_won: "这局好友队赢了。",
  bot_won: "这局 AI 伙伴赢了。",
  draw: "这局打成平手。",
  stopped: "这局已放弃，未计入胜负。",
  puzzle_win: "这局挑战完成。",
  puzzle_over: "这局挑战结束。",
  chain_complete: "这局接龙挑战完成。",
  story_finished: "故事写完了。",
  adventure_loss: "这次探索结束了。",
  adventure_end: "走到了故事的结局。",
  web_finished: "这局已结束。",
  divination_finished: "已成卦。",
  tarot_finished: "抽牌完成。",
};

function partySpectatorText(room) {
  return partySpectatorResults[room?.outcome || ""] || "这局已结束。";
}

function seatRole(seat, party = false) {
  return party ? `队友 ${seat + 1}` : seat === 0 ? "先手" : "后手";
}

// Seat strip shared by the lobby and the in-game header: 2 slots for PvP,
// 4 slots for a party table. `seats` only ever contains names ({seat, name});
// player ids stay on the server.
function renderSeatList(container, seats, { slots = 2, party = false, mySeat = null, turnSeat = null, winnerSeat = null, finished = false, spectator = false, verb = "落子", editable = false } = {}) {
  container.dataset.slots = String(slots);
  container.dataset.party = String(Boolean(party));
  const items = [];
  for (let seat = 0; seat < slots; seat += 1) {
    const entry = (Array.isArray(seats) ? seats : []).find(item => item && item.seat === seat);
    const item = el("li", "multi-seat");
    item.dataset.seat = String(seat);
    if (!entry) {
      item.classList.add("is-empty");
      item.append(el("span", "multi-seat-role", seatRole(seat, party)), el("span", "multi-seat-name", "等朋友入座…"));
      items.push(item);
      continue;
    }
    item.classList.add("is-filled");
    if (!spectator && mySeat === seat) item.classList.add("is-me");
    if (turnSeat === seat) item.classList.add("is-turn");
    if (finished && winnerSeat === seat) item.classList.add("is-winner");
    const displayName = entry.name || `玩家 ${seat + 1}`;
    const nameNode = el("span", "multi-seat-name", displayName);
    nameNode.title = displayName;
    item.append(el("span", "multi-seat-role", seatRole(seat, party)), nameNode);
    if (!spectator && mySeat === seat) item.append(el("span", "multi-seat-note", "你"));
    if (editable && !spectator && mySeat === seat) {
      const edit = el("button", "multi-seat-edit", "✎");
      edit.type = "button";
      edit.id = "multi-rename";
      edit.title = "修改我的昵称";
      edit.setAttribute("aria-label", `修改我的昵称（当前：${displayName}）`);
      item.append(edit);
    }
    if (turnSeat === seat) item.append(el("span", "multi-seat-turn", `${verb}中`));
    if (finished && winnerSeat === seat) item.append(el("span", "multi-seat-turn", "胜出"));
    items.push(item);
  }
  container.replaceChildren(...items);
}

function lobbyStatusText(room) {
  const count = Array.isArray(room?.seats) ? room.seats.length : 0;
  const spectator = Boolean(room?.spectator);
  if (room?.party) {
    if (count >= 2) {
      return spectator ? `已有 ${count} 位朋友入座，等他们开始游戏。`
        : `已有 ${count} 位朋友入座，点“开始游戏”开局吧。`;
    }
    if (count === 0) return spectator ? "正在等朋友们入座…" : "正在等朋友打开链接入座…";
    return spectator ? "还差至少一位朋友入座。" : `还差至少一位朋友（当前 ${count} 人）。把链接发到群里或转给朋友吧。`;
  }
  if (count >= 2) return spectator ? "两位都到齐了，等他们开始游戏。" : "两位都到齐了，点“开始游戏”开局吧。";
  if (count === 0) return spectator ? "正在等两位朋友入座…" : "正在等朋友打开链接入座…";
  return spectator ? "还差一位朋友入座。" : "还差一位朋友。把链接发到群里或转给朋友吧。";
}

function gameStatusText(room, finished) {
  const seats = Array.isArray(room?.seats) ? room.seats : [];
  const turnName = seats.find(item => item.seat === room?.turn_seat)?.name || "对手";
  const verb = room?.game === "number_bomb" ? "猜数" : room?.game === "memory_duel" ? "翻牌" : "落子";
  if (finished) {
    if (room?.outcome === "draw") return "本局结束 · 和棋。";
    if (room?.outcome === "stopped") return "本局已放弃，未计入胜负。";
    if (room?.party) {
      if (room.outcome === "user_won") return "本局结束 · 好友队获胜。";
      if (room.outcome === "bot_won") return "本局结束 · AI 伙伴获胜。";
      return "本局结束。";
    }
    const winner = pvpWinner(room);
    const name = seats.find(item => item.seat === winner)?.name || "";
    return name ? `本局结束 ·「${name}」胜出。` : "本局结束。";
  }
  if (room?.party) {
    if (room.phase === "paused") return "本局已暂停 · 任一位朋友都可以点“继续游戏”。";
    if (room.spectator) return "观战中 · 看朋友们一起玩。";
    return `一起玩 · 已入座 ${seats.length} 位朋友。`;
  }
  if (room?.phase === "paused") return "对局已暂停 · 任一方都可以点“继续游戏”。";
  if (room?.spectator) return room?.turn_seat === 0 || room?.turn_seat === 1 ? `观战中 · 等 ${turnName} ${verb}。` : "观战中。";
  if (room?.my_turn === true) return `轮到你${verb}。`;
  if (room?.turn_seat === 0 || room?.turn_seat === 1) return `等待 ${turnName} ${verb}…`;
  return "等待下一步…";
}

const categoryGuides = {
  casual: "不用急着分胜负，先和伙伴聊上两句。",
  word: "轮流出招，把灵感接成一条线。",
  board: "落子前，先看看棋盘上的气与势。",
  puzzle: "慢慢想，想好了再落下一步。",
  story: "故事往哪里走，由你来决定。",
  divination: "静一静心，再问出想问的事。",
  studio: "工坊新作，按自己的节奏探索。",
};

function welcomeChips(game) {
  if (!game) return [];
  const chips = [];
  const add = (kind, label, text) => {
    if (!text) return;
    const chip = el("span", "welcome-chip", text);
    chip.dataset.kind = kind;
    chip.title = label;
    chips.push(chip);
  };
  add("category", "游戏分类", game.category);
  add("duration", "大约时长", game.duration);
  if (game.edition) add("edition", "版本", `第 ${game.edition} 版`);
  return chips;
}

export function gameRoom(get, { send, request, getDraft, saveDraft, afterRender, shareLink, inviteLink, renameSeat, openHelp }) {
  const root = get("game-view");
  const inputArea = get("game-input");
  const actions = get("room-actions");
  const menu = get("room-menu");
  const start = get("welcome-start");
  const welcomeHelp = get("welcome-help");
  const topHelp = get("room-help-top");
  const browse = get("welcome-library");
  const modules = new Map();
  let startKey = "";
  let welcomeUi;
  let activeRenderer;
  let renderToken = 0;
  let viewSignature;
  let controlsSignature;
  let displayedRoom;
  let loadedPictureRoom;
  let currentLobby = null;

  start.addEventListener("click", () => {
    if (startKey) send("start", startKey);
  });
  welcomeHelp?.addEventListener("click", () => {
    if (typeof openHelp === "function") openHelp("welcome", welcomeHelp);
  });
  topHelp?.addEventListener("click", () => {
    if (typeof openHelp === "function") openHelp("", topHelp);
  });

  // ---- Invite link: lobby members can always get a copyable shared link.
  // After a reload the #token is gone, so when no in-memory link is known the
  // server mints a fresh shared ticket (action invite_link -> top-level
  // invite_url).  If automatic copying is impossible, show the URL in a visible
  // dialog (never fail silently).
  const share = get("multi-share");
  const shareError = get("multi-share-error");
  const invite = get("multi-invite");
  const inviteError = get("multi-invite-error");
  const inviteDialog = get("invite-link-dialog");
  const inviteUrl = get("invite-link-url");
  const inviteCopy = get("invite-link-copy");
  const inviteClose = get("invite-link-close");
  let shareResetTimer = null;
  let inviteResetTimer = null;
  const inviteHint = get("invite-link-hint");

  async function copyText(text) {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch { /* insecure context or denied: fall through to a selected textarea */ }
    const area = el("textarea");
    area.value = text;
    area.setAttribute("aria-hidden", "true");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.append(area);
    area.select();
    let copied = false;
    try { copied = document.execCommand("copy"); } catch { copied = false; }
    area.remove();
    return copied;
  }

  function openInviteFallback(link, message = "") {
    inviteUrl.value = link;
    inviteHint.textContent = message || "自动复制没有成功，请手动复制下面的链接发给朋友。";
    if (typeof inviteDialog.showModal === "function" && !inviteDialog.open) inviteDialog.showModal();
    else inviteDialog.setAttribute("open", "");
    inviteUrl.focus({ preventScroll: true });
    inviteUrl.select();
  }

  inviteCopy.addEventListener("click", async () => {
    const ok = await copyText(inviteUrl.value);
    inviteCopy.textContent = ok ? "已复制" : "请长按 / 全选复制";
    inviteUrl.focus({ preventScroll: true });
    inviteUrl.select();
    setTimeout(() => { inviteCopy.textContent = "复制链接"; }, 2000);
  });
  inviteClose.addEventListener("click", () => {
    if (inviteDialog.open) inviteDialog.close("close");
    else inviteDialog.removeAttribute("open");
  });
  inviteDialog.addEventListener("close", () => {
    // The dialog is shared by the lobby's 复制邀请链接 and the in-table 邀请朋友
    // button: return focus to whichever launcher is actually visible.
    if (!share.hidden && share.getClientRects().length) share.focus({ preventScroll: true });
    else if (invite && !invite.hidden && invite.getClientRects().length) invite.focus({ preventScroll: true });
  });

  share.addEventListener("click", async () => {
    if (share.disabled) return;
    clearTimeout(shareResetTimer);
    shareResetTimer = null;
    shareError.hidden = true;
    shareError.textContent = "";
    share.disabled = true;
    share.textContent = "正在获取链接…";
    try {
      let link = shareLink?.() || "";
      if (!link) link = (await inviteLink?.()) || shareLink?.() || "";
      if (!link) throw new Error("这桌现在拿不到邀请链接，请稍后再试。");
      const copied = await copyText(link);
      if (copied) {
        share.textContent = "已复制，发给朋友吧";
      } else {
        openInviteFallback(link);
        share.textContent = "请手动复制链接";
      }
    } catch (error) {
      share.textContent = "获取链接失败，请再试一次";
      shareError.textContent = error?.message || "获取邀请链接失败，请稍后再试。";
      shareError.hidden = false;
    } finally {
      share.disabled = false;
      clearTimeout(shareResetTimer);
      shareResetTimer = setTimeout(() => { share.textContent = "复制邀请链接"; }, 2600);
    }
  });

  // ---- 0.33.0: in-table "邀请朋友" for seated members while playing/paused.
  // Reuses the shared link in memory when known; otherwise asks the server for
  // a fresh shared ticket (action invite_link).  Clipboard failure opens the
  // same visible #invite-link-dialog; failures never touch the game state.
  invite.addEventListener("click", async () => {
    if (invite.disabled) return;
    clearTimeout(inviteResetTimer);
    inviteResetTimer = null;
    inviteError.hidden = true;
    inviteError.textContent = "";
    invite.disabled = true;
    invite.textContent = "正在获取链接…";
    try {
      let link = shareLink?.() || "";
      if (!link) link = (await inviteLink?.()) || shareLink?.() || "";
      if (!link) throw new Error("这桌现在拿不到邀请链接，请稍后再试。");
      const copied = await copyText(link);
      if (copied) {
        invite.textContent = "已复制";
      } else {
        openInviteFallback(link);
        invite.textContent = "请手动复制链接";
      }
    } catch (error) {
      invite.textContent = "获取链接失败";
      inviteError.textContent = error?.message || "获取邀请链接失败，请稍后再试。";
      inviteError.hidden = false;
    } finally {
      invite.disabled = false;
      clearTimeout(inviteResetTimer);
      inviteResetTimer = setTimeout(() => { invite.textContent = "邀请朋友"; }, 2600);
    }
  });

  // ---- Lobby nickname dialog.  The pencil button lives inside the member's own
  // seat slot and only while a lobby is shown; watchers never get one.
  const renameDialog = get("rename-dialog");
  const renameForm = get("rename-form");
  const renameInput = get("rename-input");
  const renameError = get("rename-error");
  const renameCancel = get("rename-cancel");
  const renameSave = get("rename-save");
  let renaming = false;

  function showRenameError(message) {
    renameError.textContent = message || "";
    renameError.hidden = !message;
    renameInput.setAttribute("aria-invalid", message ? "true" : "false");
  }

  function closeRenameDialog() {
    if (renameDialog.open) renameDialog.close("cancel");
    else renameDialog.removeAttribute("open");
  }

  function openRenameDialog() {
    const seat = currentLobby?.seats?.find(item => item.seat === currentLobby.my_seat);
    if (!currentLobby || !seat) return;
    renameInput.value = seat.name || "";
    showRenameError("");
    renameSave.disabled = false;
    if (typeof renameDialog.showModal === "function" && !renameDialog.open) renameDialog.showModal();
    else renameDialog.setAttribute("open", "");
    renameInput.focus({ preventScroll: true });
    renameInput.select();
  }

  get("multi-lobby-seats").addEventListener("click", event => {
    if (event.target.closest(".multi-seat-edit")) openRenameDialog();
  });
  renameCancel.addEventListener("click", closeRenameDialog);
  renameDialog.addEventListener("close", () => {
    const trigger = get("multi-rename");
    if (trigger && trigger.isConnected) trigger.focus({ preventScroll: true });
    else {
      const fallback = start.hidden ? get("room-name") : start;
      fallback?.focus?.({ preventScroll: true });
    }
  });
  renameInput.addEventListener("input", () => { if (!renameError.hidden) showRenameError(""); });
  renameForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (renaming) return;
    const raw = renameInput.value;
    const trimmed = raw.trim();
    if (!trimmed) {
      showRenameError("昵称不能是空的，写一个 1–16 个字的称呼吧。");
      renameInput.focus();
      return;
    }
    if (/[\u0000-\u001f\u007f]/.test(raw)) {
      showRenameError("昵称里不能有换行或控制字符。");
      renameInput.focus();
      return;
    }
    if ([...trimmed].length > 16) {
      showRenameError("昵称最长 16 个字，短一点更好记。");
      renameInput.focus();
      return;
    }
    renaming = true;
    renameSave.disabled = true;
    try {
      await renameSeat?.(trimmed);
      closeRenameDialog();
    } catch (error) {
      showRenameError(error?.message || "改名没有成功，请稍后再试。");
      renameInput.focus({ preventScroll: true });
    } finally {
      renaming = false;
      renameSave.disabled = false;
    }
  });

  function ensureWelcomeUi() {
    if (welcomeUi) return welcomeUi;
    const stage = get("welcome-stage");
    const title = get("welcome-title");
    const copy = stage.querySelector(".welcome-copy") || title.parentElement || stage;
    const eyebrow = el("p", "welcome-eyebrow");
    const meta = el("div", "welcome-meta");
    meta.setAttribute("aria-label", "游戏信息");
    const tip = el("p", "welcome-tip");
    const extra = el("div", "welcome-extra");
    extra.append(meta, tip);
    if (copy === stage) {
      const actionsBar = stage.querySelector(".welcome-actions");
      stage.insertBefore(eyebrow, title);
      if (actionsBar) actionsBar.before(extra);
      else stage.append(extra);
    } else {
      copy.prepend(eyebrow);
      copy.append(extra);
    }
    welcomeUi = { eyebrow, meta, tip };
    return welcomeUi;
  }

  function renderWelcome(invite, game, occupied, hasGames) {
    const lobby = Boolean(invite && invite.phase === "invite" && (invite.pvp || invite.party));
    const partyLobby = lobby && invite.party === true;
    const lobbySpectator = lobby && invite.spectator === true;
    startKey = occupied ? "" : game?.key || invite?.game || "";
    const name = game?.name || invite?.name;
    get("welcome-icon").textContent = occupied ? "✦" : partyLobby ? "❖" : lobby ? "⚔" : game?.icon || "✦";
    get("welcome-title").textContent = occupied ? "游戏桌暂被占用"
      : lobby ? (partyLobby ? `多人同乐 · ${name || "好友协作"}` : `多人大桌 · ${name || "好友对战"}`)
      : name ? `一起玩${name}？`
      : hasGames ? "今天玩什么？" : "暂无可用游戏";
    get("welcome-description").textContent = occupied ? "当前对局结束后即可入座。"
      : lobby ? (partyLobby
        ? (lobbySpectator
          ? "你正在旁观这桌多人同乐。至少 2 位朋友入座后，由他们开始游戏。"
          : "好友协作 · 2–4 位朋友一起操作同一方；至少 2 位入座即可开始，第 5 位起观战。")
        : (lobbySpectator
          ? "你正在旁观这桌。前两位打开链接的朋友入座，到齐后由他们开始游戏。"
          : "好友对战 · 把链接发给朋友，前两位入座，其他朋友可以旁观。两位到齐后即可开局。"))
      : game?.description || (invite ? "准备好就可以开局。" : hasGames ? "" : "可以先和伙伴聊聊。");
    start.hidden = !startKey || lobbySpectator;
    start.textContent = lobby
      ? (partyLobby ? ((invite.seats?.length || 0) >= 2 ? "开始游戏" : "等朋友入座…")
        : (invite.seats?.length === 2 ? "开始游戏" : "等朋友入座…"))
      : "开始游戏";
    if (welcomeHelp) {
      welcomeHelp.hidden = !(typeof openHelp === "function" && !occupied && !lobbySpectator
        && Boolean(game?.key || invite?.game));
    }
    browse.hidden = lobby || !hasGames;
    browse.textContent = startKey || lobby ? "其他游戏" : occupied ? "浏览游戏库" : "挑个游戏";
    browse.classList.toggle("primary", !startKey && !occupied && !lobby);
    browse.classList.toggle("secondary", Boolean(startKey || occupied || lobby));

    const stage = get("welcome-stage");
    const { eyebrow, meta, tip } = ensureWelcomeUi();
    const category = game?.category_id || "";
    stage.dataset.mode = occupied ? "occupied" : lobby ? "lobby" : startKey ? "ready" : hasGames ? "browse" : "empty";
    stage.dataset.category = occupied || lobby ? "" : category;
    eyebrow.textContent = occupied ? "游戏小屋 · 稍等片刻"
      : lobby ? (partyLobby
        ? (lobbySpectator ? "多人同乐 · 旁观席" : "多人同乐 · 好友协作")
        : (lobbySpectator ? "多人大桌 · 旁观席" : "多人大桌 · 好友对战"))
      : name ? invite ? "收到邀请 · 已备好座位" : "伙伴推荐 · 已备好座位"
      : hasGames ? "游戏小屋 · 挑一款开始" : "游戏小屋 · 先聊两句";
    const chips = occupied || lobby ? [] : welcomeChips(game);
    meta.replaceChildren(...chips);
    meta.hidden = !chips.length;
    tip.textContent = occupied ? "先逛逛其他游戏，等这局结束再入座。"
      : lobby ? (partyLobby
        ? (lobbySpectator ? "旁观席只能观看，不能操作棋盘，也不能聊天。" : "至少 2 位朋友入座就可以开始；第 5 位起进入旁观席。")
        : (lobbySpectator ? "旁观席只能观看，不能操作棋盘，也不能聊天。" : "两位都到齐就可以开始；多打开链接的朋友会进入旁观席。"))
      : name ? categoryGuides[category] || "选好了就开局，伙伴已经在等你。"
      : hasGames ? "从游戏库挑一款，或者先和伙伴聊两句。"
      : "新的游戏上架后，会出现在游戏库里。";

    const multi = get("multi-lobby");
    multi.hidden = !lobby;
    if (lobby) {
      renderSeatList(get("multi-lobby-seats"), invite.seats || [], {
        slots: partyLobby ? 4 : 2,
        party: partyLobby,
        mySeat: Number.isInteger(invite.my_seat) ? invite.my_seat : null,
        spectator: lobbySpectator,
        editable: !lobbySpectator,
      });
      get("multi-lobby-status").textContent = lobbyStatusText(invite);
      // Members always get the copy button in a lobby (after a reload the page
      // no longer knows the ticket; clicking asks the server for a fresh link).
      share.hidden = lobbySpectator;
      share.disabled = false;
    }
  }

  function renderText(room) {
    const reader = createReader(root.appendChild(el("div", "game-text")), "");
    function update(next) {
      reader.update([{ id: String(next.revision), text: next.view?.text || next.last_reply || next.name || "这局已保存。" }]);
    }
    update(room);
    return { update, destroy: reader.destroy };
  }

  async function renderView(room) {
    const token = ++renderToken;
    if (room && activeRenderer?.roomId === room.id && activeRenderer.script === room.script && activeRenderer.update) {
      try {
        activeRenderer.update(room);
        return;
      } catch {
        activeRenderer.destroy?.();
        root.replaceChildren();
        activeRenderer = { ...renderText(room), roomId: room.id, script: room.script };
        afterRender();
        return;
      }
    }
    activeRenderer?.destroy?.();
    activeRenderer = null;
    root.replaceChildren();
    if (!room) return;

    try {
      let renderer;
      if (room.script && /^[a-zA-Z0-9_/-]+\.js$/.test(room.script) && !room.script.includes("..")) {
        let module = modules.get(room.script);
        if (!module) {
          module = await import(new URL(`./${room.script}`, import.meta.url).href);
          modules.set(room.script, module);
        }
        if (token !== renderToken) return;
        renderer = module.render(root, room, {
          move: value => send("move", typeof value === "string" ? value : JSON.stringify(value)),
          action: send,
          request,
          pictureLoaded(loaded) {
            if (displayedRoom?.id !== room.id) return;
            loadedPictureRoom = loaded ? room.id : null;
            renderControls(displayedRoom, displayedRoom.phase === "finished");
            afterRender();
          },
        });
      } else renderer = renderText(room);
      activeRenderer = { ...renderer, roomId: room.id, script: room.script };
    } catch {
      if (token !== renderToken) return;
      root.replaceChildren();
      activeRenderer = { ...renderText(room), roomId: room.id, script: room.script };
    }
    afterRender();
  }

  function renderInput(room) {
    const controls = room.controls || { type: "text" };
    if (controls.type === "custom") return;
    if (controls.type === "choices") {
      const row = el("div", "choice-row");
      for (const choice of controls.choices || []) {
        const { value, label, icon } = typeof choice === "string" ? { value: choice, label: choice } : choice;
        const node = button("", "move-choice", () => send("move", value));
        const mark = el("span", "", icon || "✦");
        mark.setAttribute("aria-hidden", "true");
        node.append(mark, document.createTextNode(label));
        row.append(node);
      }
      inputArea.append(row);
      return;
    }

    const form = el("form", "game-form");
    form.dataset.room = room.id;
    const numeric = controls.type === "number";
    const input = el(numeric ? "input" : "textarea");
    input.setAttribute("aria-label", controls.placeholder || "这一步的操作");
    input.placeholder = controls.placeholder || "这一步想怎么出招？";
    input.required = true;
    input.maxLength = controls.max_length ?? 4000;
    const kind = `game:${room.id}`;
    input.value = getDraft(kind);
    input.addEventListener("input", () => saveDraft(kind, input.value));
    if (numeric) {
      input.type = "number";
      input.inputMode = "numeric";
      input.step = "1";
      if (controls.min !== undefined) input.min = controls.min;
      if (controls.max !== undefined) input.max = controls.max;
    } else input.rows = 1;
    const submit = el("button", "primary", controls.submit || "出招");
    submit.type = "submit";
    form.append(input, submit);
    form.addEventListener("submit", async event => {
      event.preventDefault();
      const text = input.value.trim();
      if (!text || !await send("move", text)) return;
      // A newly required first letter or a narrowed number range can replace the form.
      const currentForm = inputArea.querySelector(".game-form");
      const currentInput = currentForm?.dataset.room === room.id ? currentForm.elements[0] : input;
      if (currentInput.value.trim() !== text) return;
      currentInput.value = "";
      saveDraft(kind, "");
    });
    inputArea.append(form);
  }

  function renderControls(room, finished) {
    // Only the bundled picture renderer can wait for an illustration, and only
    // when a picture can actually be generated (can_illustrate is absent on
    // older servers, which keeps the original wait-until-displayed behavior).
    // Without an image backend the player guesses/hints/reveals straight away.
    const waitingForPicture = room?.game === "idiom_picture" && room?.script === "games/idiom-picture.js"
      && room?.view?.can_illustrate !== false && loadedPictureRoom !== room.id;
    const pvp = Boolean(room?.pvp);
    const party = Boolean(room?.party);
    const spectator = Boolean(room?.spectator);
    const signature = JSON.stringify([room?.id, room?.phase, room?.controls, finished, room?.outcome, waitingForPicture,
      room?.pvp, room?.party, room?.mode, room?.seats, room?.my_seat, room?.spectator, room?.turn_seat, room?.my_turn,
      room?.winner_seat, room?.view?.next]);
    if (signature === controlsSignature) return;
    controlsSignature = signature;
    const restoreFocus = actions.contains(document.activeElement);
    actions.open = false;
    menu.replaceChildren();
    inputArea.replaceChildren();
    const result = get("result");
    const controls = get("game-controls");
    const active = Boolean(room && !finished);
    actions.hidden = !active || spectator;
    if (topHelp) topHelp.hidden = !(active && !finished && !spectator && typeof openHelp === "function");
    result.hidden = !finished;
    delete result.dataset.outcome;
    delete result.dataset.tone;
    delete controls.dataset.tone;
    controls.dataset.state = finished ? "finished" : active ? "active" : "idle";
    if (finished) {
      const outcome = room.outcome || "";
      // PvP: per-view result; party members: solo team wording, spectators
      // get neutral wording (never "you won" for a watcher).
      let tone;
      let text;
      if (pvp) {
        tone = pvpResultTone(room);
        text = pvpResultText(room);
      } else if (party && spectator) {
        tone = "done";
        text = partySpectatorText(room);
      } else {
        tone = resultTones[outcome] || "unknown";
        text = results[outcome] || "这局已结束。";
      }
      result.textContent = text;
      result.dataset.outcome = outcome || "unknown";
      result.dataset.tone = tone;
      controls.dataset.tone = tone;
      // Spectators stay read-only: no rematch button for them.
      if (!spectator) {
        const againLabel = room.outcome === "stopped" ? "开新一局" : (room.controls?.again_label || "再来一局");
        inputArea.append(button(againLabel, "primary", () => send("again", room.game)));
      }
    } else if (active) {
      if (room.phase === "paused" && !spectator) inputArea.append(button("继续游戏", "primary", () => send("resume")));
      if (room.phase === "playing" && !waitingForPicture && !spectator) renderInput(room);

      if (!spectator) {
        function addAction(label, action, className = "", interrupts = false) {
          const control = button(label, className, () => {
            actions.open = false;
            actions.querySelector("summary").focus({ preventScroll: true });
            send(action);
          });
          if (interrupts) control.dataset.interrupt = "true";
          menu.append(control);
          return control;
        }
        // PvP: hint/concede belong to the seat whose turn it is.  Party: any
        // member may act for the team, but not while paused or while the AI
        // companion is taking its turn (the server rejects both as well).
        // Pause/stop stay available to every member.
        const turnLocked = pvp
          ? (room.phase === "paused" || room.my_turn !== true)
          : party && (room.phase === "paused" || room.view?.next === "ai");
        if (typeof openHelp === "function") {
          // Pure reading aid: always available while a round is live, even when
          // it is not the viewer's turn.  It never sends a game action.
          const help = button("玩法说明", "", () => {
            actions.open = false;
            actions.querySelector("summary").focus({ preventScroll: true });
            openHelp();
          });
          help.id = "room-help";
          menu.append(help);
        }
        if (!waitingForPicture && room.controls?.hint !== false) {
          const hint = addAction("提示", "hint");
          if (turnLocked) hint.dataset.gameDisabled = "true";
        }
        if (room.phase === "playing") addAction("暂停", "pause", "", true);
        if (!waitingForPicture) {
          const concede = addAction(room.controls?.concede_label || "结束这局", "concede");
          if (turnLocked) concede.dataset.gameDisabled = "true";
        }
        // Closing the round is destructive (unlike 暂停): make the wording
        // unambiguous and ask once before throwing the progress away.
        const abandon = button("放弃本局", "danger", () => {
          actions.open = false;
          actions.querySelector("summary").focus({ preventScroll: true });
          const dialog = get("abandon-dialog");
          if (!dialog) {
            send("stop");
            return;
          }
          dialog.returnValue = "cancel";
          dialog.addEventListener("close", () => {
            if (dialog.returnValue === "abandon") send("stop");
          }, { once: true });
          dialog.showModal();
        });
        abandon.id = "room-abandon";
        abandon.dataset.interrupt = "true";
        menu.append(abandon);
      }
    }
    if (restoreFocus) (active ? actions.querySelector("summary") : get(room ? "room-name" : "welcome-title")).focus({ preventScroll: true });
    controls.hidden = !inputArea.childElementCount && !finished;
  }

  return {
    update(room, game, { finished, occupied, hasGames }) {
      const liveRoom = !occupied && room && room.phase !== "invite" ? room : null;
      currentLobby = !liveRoom && room && room.phase === "invite" && (room.pvp || room.party) && !occupied ? room : null;
      const signature = JSON.stringify([liveRoom?.id, room?.id, room?.revision, room?.phase, room?.last_reply,
        room?.outcome, room?.view?.can_illustrate, room?.view?.can_archive, room?.view?.picture_ready,
        room?.view?.picture_problem, finished, occupied,
        room?.pvp, room?.party, room?.mode, room?.seats, room?.my_seat, room?.spectator, room?.turn_seat, room?.my_turn,
        room?.winner_seat,
        game?.key, game?.name, game?.icon, game?.description, game?.category, game?.category_id,
        game?.duration, game?.edition, hasGames]);
      if (signature === viewSignature) return;
      viewSignature = signature;
      if (displayedRoom?.id !== liveRoom?.id) loadedPictureRoom = null;
      displayedRoom = liveRoom;
      const welcome = get("welcome-stage");
      const leavingWelcome = Boolean(liveRoom && welcome.contains(document.activeElement));
      welcome.hidden = Boolean(liveRoom);
      if (liveRoom) {
        // 0.32.0: hide the lobby box itself (not only its hidden welcome-stage
        // ancestor) and drop the stale 改名 button while a table is live/finished.
        get("multi-lobby").hidden = true;
        const lobbySeats = get("multi-lobby-seats");
        if (lobbySeats.querySelector(".multi-seat-edit")) lobbySeats.replaceChildren();
      }
      get("room-heading").hidden = !liveRoom;
      root.hidden = !liveRoom;
      // Generic read-only shield for watchers: most game renderers don't know
      // about `spectator`, so the shared shell makes the whole board inert
      // (mouse, keyboard focus, screen reader) and `send()` refuses as well.
      root.inert = Boolean(liveRoom?.spectator);
      root.classList.toggle("is-readonly", Boolean(liveRoom?.spectator));
      if (liveRoom) {
        get("room-name").textContent = room.name || game?.name || "上一局";
        get("room-icon").textContent = game?.icon || "✦";
        const phase = get("phase");
        phase.textContent = finished ? "已结束" : phases[room.phase] || "";
        phase.dataset.phase = finished ? "finished" : room.phase;
        phase.hidden = !phase.textContent;
        get("room-heading").dataset.phase = phase.hidden ? "" : phase.dataset.phase;
      } else {
        renderWelcome(room, game, occupied, hasGames);
        get("room-heading").dataset.phase = "";
      }
      const bar = get("multi-bar");
      const showBar = Boolean(liveRoom && (liveRoom.pvp || liveRoom.party));
      bar.hidden = !showBar;
      // 0.33.0: only seated members of a live table (playing/paused) may invite;
      // watchers, lobbies (which use #multi-share) and finished previous never see it.
      const canInvite = Boolean(showBar && liveRoom && !finished && !liveRoom.spectator
        && Number.isInteger(liveRoom.my_seat) && (liveRoom.phase === "playing" || liveRoom.phase === "paused"));
      invite.hidden = !canInvite;
      if (!canInvite) {
        clearTimeout(inviteResetTimer);
        inviteResetTimer = null;
        invite.textContent = "邀请朋友";
        inviteError.hidden = true;
        inviteError.textContent = "";
      }
      if (showBar) {
        const barParty = Boolean(liveRoom.party);
        const winner = finished && !barParty ? pvpWinner(liveRoom) : null;
        renderSeatList(get("multi-bar-seats"), liveRoom.seats || [], {
          slots: barParty ? 4 : 2,
          party: barParty,
          verb: liveRoom.game === "number_bomb" ? "猜数" : liveRoom.game === "memory_duel" ? "翻牌" : "落子",
          mySeat: Number.isInteger(liveRoom.my_seat) ? liveRoom.my_seat : null,
          turnSeat: !barParty && liveRoom.phase === "playing" && !finished ? liveRoom.turn_seat : null,
          winnerSeat: winner,
          finished,
          spectator: Boolean(liveRoom.spectator),
        });
        get("multi-badge").textContent = barParty ? "多人同乐" : "多人大桌";
        get("multi-tag").textContent = barParty ? "好友协作" : "好友对战";
        get("multi-spectator").hidden = !liveRoom.spectator;
        get("multi-bar-status").textContent = gameStatusText(liveRoom, finished);
        bar.dataset.state = finished ? "finished" : liveRoom.phase || "";
        bar.dataset.mode = barParty ? "party" : "pvp";
        bar.dataset.spectator = String(Boolean(liveRoom.spectator));
      }
      renderControls(liveRoom, finished);
      if (leavingWelcome) get("room-name").focus({ preventScroll: true });
      renderView(liveRoom);
    },
    syncAvailability(state, sending) {
      const unavailable = Boolean(state?.occupied) || !state?.can_start || sending;
      const busy = Boolean(state?.busy);
      // A watcher of a table (PvP or party) gets no chat entry either: the
      // chat pane is for seated friends; server also refuses spectator chat.
      const table = state?.room || state?.previous;
      const watching = Boolean(table?.spectator && (table?.pvp || table?.party));
      if (watching) {
        get("game-moment").hidden = true;
        get("chat-preview").hidden = true;
        get("chat-toggle").hidden = true;
        if (!get("chat-pane").hidden) get("chat-pane").hidden = true;
      }
      start.disabled = unavailable || busy;
      for (const area of [inputArea, root, menu]) {
        area.querySelectorAll("button, input, textarea, select").forEach(node => {
          if (node.closest(".reader-controls")) return;
          node.disabled = unavailable || (busy && node.dataset.interrupt !== "true") || node.dataset.gameDisabled === "true";
        });
      }
      get("thinking").hidden = !sending && !busy;
    },
  };
}

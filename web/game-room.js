import { button, el } from "./ui.js";
import { createReader } from "./text-reader.js";

const phases = { playing: "进行中", paused: "已暂停" };
const results = {
  user_won: "这局你赢了。",
  bot_won: "伙伴赢了这局。",
  draw: "这局打成平手。",
  story_finished: "故事写完了。",
  divination_finished: "已成卦。",
  tarot_finished: "抽牌完成。",
  chain_complete: "接龙挑战完成。",
  stopped: "这局已收起。",
};

export function gameRoom(get, { send, request, getDraft, saveDraft, afterRender }) {
  const root = get("game-view");
  const inputArea = get("game-input");
  const actions = get("room-actions");
  const menu = get("room-menu");
  const start = get("welcome-start");
  const browse = get("welcome-library");
  const modules = new Map();
  let startKey = "";
  let activeRenderer;
  let renderToken = 0;
  let viewSignature;
  let controlsSignature;
  let displayedRoom;
  let loadedPictureRoom;

  start.addEventListener("click", () => {
    if (startKey) send("start", startKey);
  });

  function renderWelcome(invite, game, occupied, hasGames) {
    startKey = occupied ? "" : game?.key || invite?.game || "";
    const name = game?.name || invite?.name;
    get("welcome-icon").textContent = occupied ? "✦" : game?.icon || "✦";
    get("welcome-title").textContent = occupied ? "游戏桌暂被占用"
      : name ? `一起玩${name}？`
      : hasGames ? "今天玩什么？" : "暂无可用游戏";
    get("welcome-description").textContent = occupied ? "当前对局结束后即可入座。"
      : game?.description || (invite ? "准备好就可以开局。" : hasGames ? "" : "可以先和伙伴聊聊。");
    start.hidden = !startKey;
    browse.hidden = !hasGames;
    browse.textContent = startKey ? "其他游戏" : occupied ? "浏览游戏库" : "挑个游戏";
    browse.classList.toggle("primary", !startKey && !occupied);
    browse.classList.toggle("secondary", Boolean(startKey || occupied));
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
    const waitingForPicture = room?.game === "idiom_picture" && loadedPictureRoom !== room.id;
    const signature = JSON.stringify([room?.id, room?.phase, room?.controls, finished, room?.outcome, waitingForPicture]);
    if (signature === controlsSignature) return;
    controlsSignature = signature;
    const restoreFocus = actions.contains(document.activeElement);
    actions.open = false;
    menu.replaceChildren();
    inputArea.replaceChildren();
    const result = get("result");
    const active = Boolean(room && !finished);
    actions.hidden = !active;
    result.hidden = !finished;
    if (finished) {
      result.textContent = results[room.outcome] || "这局已结束。";
      inputArea.append(button(room.controls?.again_label || "再来一局", "primary", () => send("again", room.game)));
    } else if (active) {
      if (room.phase === "paused") inputArea.append(button("继续游戏", "primary", () => send("resume")));
      if (room.phase === "playing" && !waitingForPicture) renderInput(room);

      function addAction(label, action, className = "", interrupts = false) {
        const control = button(label, className, () => {
          actions.open = false;
          actions.querySelector("summary").focus({ preventScroll: true });
          send(action);
        });
        if (interrupts) control.dataset.interrupt = "true";
        menu.append(control);
      }
      if (!waitingForPicture) addAction("提示", "hint");
      if (room.phase === "playing") addAction("暂停", "pause", "", true);
      if (!waitingForPicture) addAction(room.controls?.concede_label || "结束这局", "concede");
      addAction("收起这局", "stop", "danger", true);
    }
    if (restoreFocus) (active ? actions.querySelector("summary") : get(room ? "room-name" : "welcome-title")).focus({ preventScroll: true });
    get("game-controls").hidden = !inputArea.childElementCount && !finished;
  }

  return {
    update(room, game, { finished, occupied, hasGames }) {
      const liveRoom = !occupied && room && room.phase !== "invite" ? room : null;
      const signature = JSON.stringify([liveRoom?.id, room?.id, room?.revision, room?.phase, room?.last_reply,
        room?.outcome, room?.view?.can_illustrate, room?.view?.can_archive, room?.view?.picture_ready,
        room?.view?.picture_problem, finished, occupied,
        game?.key, game?.name, game?.icon, game?.description, hasGames]);
      if (signature === viewSignature) return;
      viewSignature = signature;
      if (displayedRoom?.id !== liveRoom?.id) loadedPictureRoom = null;
      displayedRoom = liveRoom;
      const welcome = get("welcome-stage");
      const leavingWelcome = Boolean(liveRoom && welcome.contains(document.activeElement));
      welcome.hidden = Boolean(liveRoom);
      get("room-heading").hidden = !liveRoom;
      root.hidden = !liveRoom;
      if (liveRoom) {
        get("room-name").textContent = room.name || game?.name || "上一局";
        get("room-icon").textContent = game?.icon || "✦";
        const phase = get("phase");
        phase.textContent = finished ? "已结束" : phases[room.phase] || "";
        phase.dataset.phase = finished ? "finished" : room.phase;
        phase.hidden = !phase.textContent;
      } else renderWelcome(room, game, occupied, hasGames);
      renderControls(liveRoom, finished);
      if (leavingWelcome) get("room-name").focus({ preventScroll: true });
      renderView(liveRoom);
    },
    syncAvailability(state, sending) {
      const unavailable = Boolean(state?.occupied) || !state?.can_start || sending;
      const busy = Boolean(state?.busy);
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

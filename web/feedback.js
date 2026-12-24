// Small, dependency-free game feel layer: optional WebAudio tones and haptics
// for the whole cabin.  Everything is synthesized locally (no audio assets),
// stays off the network, and degrades to a silent no-op when a browser blocks
// AudioContext, Vibration or localStorage (private mode / in-app browsers).

const STORAGE_KEY = "play-together-experience";
const DEFAULTS = Object.freeze({ sound: true, haptics: true });
const HAPTICS_SUPPORTED_DESC = "支持的手机在落子与胜利时轻震动";
const HAPTICS_UNSUPPORTED_DESC = "当前浏览器或设备不支持震动，此开关已停用";
const WIN_OUTCOMES = new Set([
  "user_won", "puzzle_win", "chain_complete", "adventure_end", "story_finished",
  "web_finished", "divination_finished", "tarot_finished",
]);
const LOSE_OUTCOMES = new Set(["bot_won", "puzzle_over", "adventure_loss"]);

// A compact set of soft, wooden / bell-like voices.  Frequencies are chosen
// from a pentatonic family so even a quick tap + reply never sounds harsh.
const VOICES = {
  tap: [{ f: 520, to: 440, d: 0.045, t: "sine", g: 0.018 }],
  open: [
    { f: 392, d: 0.09, t: "sine", g: 0.026, at: 0 },
    { f: 523.25, d: 0.12, t: "sine", g: 0.024, at: 0.075 },
  ],
  move: [
    { f: 330, to: 294, d: 0.075, t: "sine", g: 0.03 },
    { f: 660, to: 587, d: 0.05, t: "triangle", g: 0.011, at: 0.012 },
  ],
  capture: [
    { f: 196, to: 130, d: 0.15, t: "triangle", g: 0.04 },
    { f: 523, to: 392, d: 0.08, t: "sine", g: 0.02, at: 0.03 },
  ],
  hint: [
    { f: 784, d: 0.1, t: "sine", g: 0.022, at: 0 },
    { f: 1046.5, d: 0.16, t: "sine", g: 0.02, at: 0.075 },
  ],
  turn: [
    { f: 587.33, d: 0.08, t: "sine", g: 0.024, at: 0 },
    { f: 880, d: 0.16, t: "sine", g: 0.022, at: 0.085 },
  ],
  win: [
    { f: 523.25, d: 0.16, t: "triangle", g: 0.035, at: 0 },
    { f: 659.25, d: 0.16, t: "triangle", g: 0.032, at: 0.11 },
    { f: 783.99, d: 0.18, t: "triangle", g: 0.032, at: 0.22 },
    { f: 1046.5, d: 0.4, t: "sine", g: 0.036, at: 0.33 },
    { f: 1318.5, d: 0.42, t: "sine", g: 0.016, at: 0.39 },
  ],
  lose: [
    { f: 329.63, to: 293.66, d: 0.18, t: "sine", g: 0.03, at: 0 },
    { f: 246.94, to: 220, d: 0.3, t: "sine", g: 0.026, at: 0.16 },
  ],
  draw: [
    { f: 440, d: 0.14, t: "sine", g: 0.027, at: 0 },
    { f: 440, d: 0.18, t: "sine", g: 0.022, at: 0.16 },
  ],
  error: [{ f: 233, to: 196, d: 0.15, t: "triangle", g: 0.03 }],
};

function readPreferences() {
  try {
    const stored = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
    if (!stored || typeof stored !== "object") return { ...DEFAULTS };
    return {
      sound: typeof stored.sound === "boolean" ? stored.sound : DEFAULTS.sound,
      haptics: typeof stored.haptics === "boolean" ? stored.haptics : DEFAULTS.haptics,
    };
  } catch {
    return { ...DEFAULTS };
  }
}

// 0.36.0 (F-08): Vibration API capability.  Safari/iOS and some desktops do
// not expose navigator.vibrate at all.  Re-checked whenever the sheet opens
// (instead of caching at boot) so a simulated/embedded browser cannot leave a
// stale "supported" state behind.  A stored preference is always preserved.
function hapticsSupported() {
  return typeof navigator !== "undefined" && typeof navigator.vibrate === "function";
}

function viewSignature(room) {
  try {
    return JSON.stringify([room?.view, room?.last_reply, room?.outcome]);
  } catch {
    return "";
  }
}

function resultSound(outcome, spectator) {
  if (spectator) return outcome === "draw" ? "draw" : "open";
  if (WIN_OUTCOMES.has(outcome)) return "win";
  if (LOSE_OUTCOMES.has(outcome)) return "lose";
  if (outcome === "draw") return "draw";
  return "";
}

export function createFeedback({ get, standalone = false } = {}) {
  let prefs = readPreferences();
  let audio = null;
  let master = null;
  let lastRoom = null;
  let uiReady = false;

  function persist() {
    try { localStorage.setItem(STORAGE_KEY, JSON.stringify(prefs)); } catch { /* optional */ }
  }

  function ensureAudio() {
    if (audio) return audio;
    try {
      const Ctor = globalThis.AudioContext || globalThis.webkitAudioContext;
      if (!Ctor) return null;
      audio = new Ctor();
      master = audio.createGain();
      master.gain.value = 0.72;
      master.connect(audio.destination);
      return audio;
    } catch {
      audio = null;
      master = null;
      return null;
    }
  }

  function unlock() {
    if (!prefs.sound) return;
    const context = ensureAudio();
    if (!context) return;
    try {
      if (context.state === "suspended") context.resume().catch(() => {});
    } catch { /* blocked or closed */ }
  }

  function tone({ f, to = f, d = 0.1, t = "sine", g = 0.025, at = 0 }) {
    if (!audio || !master) return;
    const start = audio.currentTime + at;
    try {
      const osc = audio.createOscillator();
      const gain = audio.createGain();
      osc.type = t;
      osc.frequency.setValueAtTime(f, start);
      if (to !== f) osc.frequency.exponentialRampToValueAtTime(Math.max(30, to), start + d);
      gain.gain.setValueAtTime(0.0001, start);
      gain.gain.exponentialRampToValueAtTime(g, start + Math.min(0.016, d / 3));
      gain.gain.exponentialRampToValueAtTime(0.0001, start + d);
      osc.connect(gain);
      gain.connect(master);
      osc.start(start);
      osc.stop(start + d + 0.03);
      osc.addEventListener("ended", () => { try { osc.disconnect(); gain.disconnect(); } catch { /* noop */ } });
    } catch { /* never let a blocked node break a game action */ }
  }

  function play(name) {
    if (!prefs.sound) return;
    const voice = VOICES[name];
    if (!voice) return;
    const context = ensureAudio();
    if (!context) return;
    if (context.state === "suspended") context.resume().catch(() => {});
    if (context.state !== "running") return;
    for (const note of voice) tone(note);
  }

  function vibrate(pattern) {
    if (!prefs.haptics || !hapticsSupported()) return;
    try { navigator.vibrate(pattern); } catch { /* unsupported or denied */ }
  }

  function syncUI() {
    const sound = get("experience-sound");
    const haptics = get("experience-haptics");
    if (sound) sound.checked = prefs.sound;
    const canVibrate = hapticsSupported();
    if (haptics) {
      // Never present an inert switch as "on" when this browser cannot
      // vibrate: keep the saved preference (for a capable device later) but
      // show the row disabled with an explicit, non-promising explanation.
      haptics.disabled = !canVibrate;
      haptics.checked = canVibrate ? prefs.haptics : false;
      haptics.dataset.supported = String(canVibrate);
      haptics.setAttribute("aria-disabled", String(!canVibrate));
      const row = haptics.closest(".experience-row");
      if (row) {
        row.classList.toggle("is-unsupported", !canVibrate);
        row.dataset.supported = String(canVibrate);
      }
      const desc = get("experience-haptics-desc");
      if (desc) desc.textContent = canVibrate ? HAPTICS_SUPPORTED_DESC : HAPTICS_UNSUPPORTED_DESC;
    }
    const toggle = get("experience-toggle");
    if (toggle) {
      toggle.classList.toggle("is-muted", !prefs.sound);
      toggle.setAttribute("aria-label", prefs.sound ? "声音与触感（音效已开）" : "声音与触感（音效已关）");
      toggle.title = prefs.sound ? "声音与触感 · 音效已开" : "声音与触感 · 音效已关";
    }
    const note = get("experience-note");
    if (note) {
      if (canVibrate) {
        note.textContent = prefs.sound || prefs.haptics ? "已保存，会在所有游戏里生效。" : "已全部关闭，小屋保持安静。";
      } else {
        note.textContent = prefs.sound
          ? "已保存。当前浏览器或设备不支持震动，音效会在所有游戏里生效。"
          : "音效已关闭；当前浏览器或设备不支持震动。";
      }
    }
    const bookButton = get("library-experience");
    if (bookButton) bookButton.setAttribute("aria-label", prefs.sound ? "声音与触感（音效已开）" : "声音与触感（音效已关）");
  }

  function openDialog() {
    const dialog = get("experience-dialog");
    if (!dialog) return;
    syncUI();
    if (!dialog.open) dialog.showModal();
  }

  function closeDialog() {
    const dialog = get("experience-dialog");
    if (dialog?.open) dialog.close("done");
  }

  function setPreference(name, value) {
    if (!(name in DEFAULTS)) return;
    // Keep the stored haptics preference intact on incapable devices; the
    // disabled switch must not flip its checked state or write a new value.
    if (name === "haptics" && !hapticsSupported()) return;
    prefs = { ...prefs, [name]: Boolean(value) };
    persist();
    syncUI();
    if (name === "sound" && value) {
      unlock();
      play("hint");
    }
    if (name === "haptics" && value) vibrate(12);
  }

  function onRoom(room, { finished = false } = {}) {
    if (!room || typeof room !== "object") {
      lastRoom = null;
      return;
    }
    const current = {
      id: room.id || "",
      revision: Number.isInteger(room.revision) ? room.revision : 0,
      phase: room.phase || "",
      view: viewSignature(room),
      next: room.view?.next || "",
      myTurn: room.my_turn === true,
      spectator: Boolean(room.spectator),
      finished: Boolean(finished || room.phase === "finished"),
      outcome: room.outcome || "",
    };
    const before = lastRoom;
    lastRoom = current;
    if (!before) return;

    const isTable = Boolean(room.pvp || room.party);
    if (current.id !== before.id) {
      // A new round / rematch was opened or a previously hidden room appeared.
      if (!current.spectator) play("open");
      return;
    }
    if (current.finished && !before.finished) {
      const sound = resultSound(current.outcome, current.spectator);
      if (sound) play(sound);
      if (sound === "win") vibrate([26, 38, 26, 38, 70]);
      else if (sound === "lose") vibrate(45);
      else if (sound === "draw") vibrate([18, 30, 18]);
      return;
    }
    if (current.finished || before.finished) return;

    const moved = current.view !== before.view;
    if (moved && current.phase === "playing") {
      const view = room.view || {};
      const capture = Boolean(view.last_move?.captured || view.last_move?.capture
        || (Array.isArray(view.last_move?.captures) && view.last_move.captures.length)
        || view.last_event?.type === "capture");
      if (capture) play("capture");
      else if (view.last_event?.type === "hint") play("hint");
      else play("move");
    }
    if (current.phase === "playing" && current.revision !== before.revision) {
      const myTurnNow = isTable ? current.myTurn : current.next === "human";
      const myTurnBefore = isTable ? before.myTurn : before.next === "human";
      if (!current.spectator && myTurnNow && !myTurnBefore) {
        play("turn");
        vibrate(12);
      }
    }
  }

  function resetRoom() { lastRoom = null; }

  function error() {
    play("error");
    vibrate(24);
  }

  function attachUI() {
    if (uiReady) return;
    uiReady = true;

    const toggle = get("experience-toggle");
    toggle?.addEventListener("click", openDialog);
    const libraryToggle = get("library-experience");
    libraryToggle?.addEventListener("click", openDialog);

    const dialog = get("experience-dialog");
    dialog?.addEventListener("click", event => {
      if (event.target === dialog) closeDialog();
    });
    get("experience-close")?.addEventListener("click", closeDialog);
    get("experience-done")?.addEventListener("click", closeDialog);
    get("experience-sound")?.addEventListener("change", event => setPreference("sound", event.target.checked));
    get("experience-haptics")?.addEventListener("change", event => setPreference("haptics", event.target.checked));
    syncUI();

    // AudioContext may only start inside a user gesture.  The first pointer /
    // key press unlocks it; click is the single place that plays the soft tap.
    document.addEventListener("pointerdown", () => unlock(), { capture: true, passive: true });
    document.addEventListener("keydown", event => {
      if (event.key === "Enter" || event.key === " " || event.key === "Tab") unlock();
    }, { capture: true, passive: true });
    document.addEventListener("click", event => {
      const target = event.target instanceof Element
        ? event.target.closest("button, summary, a, [role='button'], [role='radio'], [role='option']")
        : null;
      if (!target || target.disabled || target.closest("#experience-dialog")) return;
      play("tap");
      vibrate(6);
    }, { capture: true, passive: true });
  }

  return {
    attachUI,
    openDialog,
    closeDialog,
    onRoom,
    resetRoom,
    error,
    play,
    getPreferences: () => ({ ...prefs }),
    setPreference,
    isHapticsAvailable: () => hapticsSupported(),
    isAvailable: () => Boolean(globalThis.AudioContext || globalThis.webkitAudioContext),
    isStandalone: standalone,
  };
}

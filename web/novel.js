function actionId() {
  return globalThis.crypto?.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

function readLocal(key) {
  try { return JSON.parse(localStorage.getItem(key) || "null"); }
  catch { return null; }
}

function saveLocal(key, value) {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, JSON.stringify(value));
  } catch { /* Storage can be disabled in embedded browsers. */ }
}

function transient(error) {
  return error.status === 0 || [408, 429, 502, 503, 504].includes(error.status);
}

export function novelReader($, request, exchangeWorks, stopMicrophone) {
  const dialog = $("novel-dialog");
  const entry = $("novel-entry");
  const source = $("novel-source");
  const status = $("novel-status");
  const chapters = $("novel-chapters");
  const speed = $("novel-speed");
  const styleControl = $("novel-style");
  const library = $("novel-library");
  const libraryPanel = $("novel-library-panel");
  const workSelect = $("novel-library-work");
  const workButton = $("novel-library-read");
  const speedKey = "play-together-narration-speed";
  speed.value = String(readLocal(speedKey) ?? 1);
  if (!speed.value) speed.value = "1";
  let book;
  let canWrite = false;
  let personalNarration = true;
  let editing = false;
  let appending = false;
  let busy = false;
  let section = 0;
  let offset = 0;
  let offsetTake = "";
  let paused = false;
  let audio;
  let playback;
  let conversation;
  let view;
  let pendingChange;
  let pendingProgress;
  let currentScript;
  let showOriginal = false;
  let browsing = false;
  let hasLibrary = false;
  let confirmReplace = false;
  const buffers = new Map();

  function style() {
    return personalNarration ? styleControl.value : "original";
  }

  function render() {
    const player = Boolean(book && !editing && !browsing);
    $("novel-player").hidden = !player;
    $("novel-form").hidden = !editing || browsing;
    libraryPanel.hidden = !browsing;
    library.hidden = !hasLibrary;
    library.disabled = busy;
    library.setAttribute("aria-expanded", String(browsing));
    workSelect.disabled = busy || !workSelect.options.length;
    workButton.disabled = busy || !workSelect.value;
    workButton.textContent = confirmReplace ? "确认换书" : "打开朗读";
    $("novel-library-back").disabled = busy;
    const writing = !appending && source.value === "write";
    $("novel-source-label").hidden = appending;
    $("novel-name-label").hidden = writing;
    $("novel-name-text").textContent = appending ? "章名（可选）" : "书名（可选）";
    $("novel-input-label").textContent = writing ? "想听怎样的故事？" : "粘贴要朗读的正文";
    $("novel-text").maxLength = writing ? 1200 : 6000;
    $("novel-submit").textContent = appending ? "添加章节" : writing ? "写第一章" : "准备朗读";
    $("novel-submit").disabled = busy || writing && !canWrite;
    source.disabled = busy;
    $("novel-cancel").hidden = !book;
    $("novel-cancel").disabled = busy;
    if (!player) return;
    const finished = section >= book.sections.length;
    const hasDirectory = book.chapters.length > 1;
    $("novel-book-title").textContent = book.title;
    $("novel-chapter-title").textContent = book.serial
      ? `第 ${book.chapter} 章 · ${book.chapter_title}` : book.chapter_title;
    $("novel-chapter-title").hidden = hasDirectory;
    $("novel-directory").hidden = !hasDirectory;
    chapters.disabled = busy;
    const excerpt = $("novel-excerpt");
    const script = currentScript?.index === Math.min(section, book.sections.length - 1) ? currentScript : null;
    const original = book.sections[section] || book.sections.at(-1);
    const compare = script && script.style !== "original";
    const text = compare && !showOriginal ? script.story : original;
    if (excerpt.textContent !== text) {
      excerpt.textContent = text;
      excerpt.scrollTop = 0;
    }
    $("novel-aside").hidden = !(compare && !showOriginal && script.aside);
    $("novel-aside").textContent = script?.aside || "";
    $("novel-original").hidden = !compare;
    $("novel-original").textContent = showOriginal ? "回到讲述" : "看原文";
    $("novel-original").setAttribute("aria-pressed", String(showOriginal));
    $("novel-style-setting").hidden = !personalNarration;
    styleControl.disabled = busy;
    $("novel-progress").max = book.sections.length;
    $("novel-progress").value = Math.min(section, book.sections.length);
    $("novel-progress-text").textContent = finished ? `已读完 · 共 ${book.sections.length} 段`
      : `第 ${section + 1} / ${book.sections.length} 段`;
    $("novel-play").textContent = playback ? "暂停朗读" : finished ? "重听本章" : section || paused ? "继续朗读" : "开始朗读";
    $("novel-play").disabled = busy;
    $("novel-previous-section").disabled = busy || section === 0;
    $("novel-next-section").disabled = busy || section + 1 > Math.min(book.position, book.sections.length - 1);
    $("novel-next").hidden = book.id !== book.latest_id || book.position < book.sections.length;
    $("novel-next").textContent = book.serial ? "续写下一章" : "粘贴下一章";
    $("novel-next").disabled = busy || Boolean(playback);
    $("novel-new").disabled = busy;
  }

  function apply(state) {
    buffers.clear();
    book = state.book;
    browsing = confirmReplace = false;
    canWrite = state.can_write;
    personalNarration = state.personal_narration !== false;
    styleControl.value = readLocal(styleKey()) || "companion";
    if (!styleControl.value) styleControl.value = "companion";
    currentScript = null;
    showOriginal = false;
    editing = !book;
    appending = false;
    section = book?.position || 0;
    if (book && pendingProgress?.book === book.id && book.position > pendingProgress.section) pendingProgress = null;
    restoreOffset();
    paused = offset > 0;
    chapters.replaceChildren(...(book?.chapters || []).map(chapter => {
      const option = document.createElement("option");
      option.value = chapter.id;
      option.textContent = `第 ${chapter.number} 章 · ${chapter.title}`;
      return option;
    }));
    if (book) chapters.value = book.id;
    source.value = canWrite ? "write" : "paste";
    $("novel-text").value = "";
    $("novel-name").value = "";
    status.textContent = book && section === book.sections.length ? "本章已读完" : "";
    render();
  }

  function bookmarkKey(mode = style()) {
    return `play-together-bookmark:${location.pathname}:${conversation}:${book.id}:${mode}`;
  }

  function styleKey() {
    return `play-together-narration-style:${location.pathname}:${conversation}`;
  }

  function restoreOffset() {
    let saved = book && section < book.sections.length ? readLocal(bookmarkKey()) : null;
    if (!saved && book && section < book.sections.length && style() === "original") {
      const legacy = readLocal(`play-together-bookmark:${location.pathname}:${conversation}:${book.id}`);
      if (legacy) saved = { ...legacy, take: "legacy-original" };
    }
    offset = saved?.section === section && Number.isFinite(saved.offset) && saved.offset > 0 ? saved.offset : 0;
    offsetTake = offset ? saved.take : "";
  }

  function audioOffset(session) {
    return session.from + Math.max(0, audio.currentTime - session.started) * session.node.playbackRate.value;
  }

  function saveBookmark(session) {
    if (book && session.node && section === book.position && currentScript) {
      saveLocal(bookmarkKey(session.style), { section, offset: audioOffset(session), take: currentScript.take });
    }
  }

  function pause() {
    const session = playback;
    if (!session) return;
    playback = null;
    if (session.node) {
      offset = audioOffset(session);
      offsetTake = currentScript?.take;
      saveBookmark(session);
      session.node.stop();
    }
    clearInterval(session.timer);
    session.cancel.abort();
    paused = true;
    status.textContent = "已暂停";
    render();
  }

  async function play() {
    if (playback) { pause(); return; }
    if (!book || busy) return;
    if (!globalThis.AudioContext) { status.textContent = "当前浏览器无法播放音频。"; return; }
    if (section >= book.sections.length) { section = 0; offset = 0; offsetTake = ""; }
    const currentBook = book;
    const requestedStyle = style();
    paused = false;
    const session = { cancel: new AbortController(), node: null, started: 0, from: 0, style: requestedStyle };
    playback = session;
    render();
    const load = async (index, retry = true) => {
      const cacheKey = `${requestedStyle}:${index}`;
      if (buffers.has(cacheKey)) return buffers.get(cacheKey);
      const engine = audio;
      const options = { signal: session.cancel.signal };
      try {
        const target = { book: currentBook.id, section: index, style: requestedStyle };
        const script = await request({ action: "prepare", ...target }, { ...options, timeoutMs: 16000 });
        const bytes = await request({ action: "audio", ...target, style: script.style, take: script.take },
                                    { ...options, audio: true, timeoutMs: 24000 });
        const segment = { script: { ...script, index }, buffer: await engine.decodeAudioData(bytes) };
        if (playback === session && currentBook === book && dialog.open) {
          buffers.set(cacheKey, segment);
          if (buffers.size > 3) buffers.delete(buffers.keys().next().value);
        }
        return segment;
      } catch (error) {
        if (retry && transient(error) && !session.cancel.signal.aborted) return load(index, false);
        throw error;
      }
    };
    try {
      audio ??= new AudioContext();
      await audio.resume();
      if (playback !== session) return;
      if (pendingProgress?.book === currentBook.id) await saveProgress(currentBook);
      if (playback !== session) return;
      if (section >= currentBook.sections.length) {
        status.textContent = "本章已读完";
        return;
      }
      session.timer = setInterval(() => saveBookmark(session), 2000);
      let next = load(section);
      while (playback === session && section < currentBook.sections.length) {
        status.textContent = requestedStyle === "original" ? "正在准备朗读" : "伙伴在准备下一段";
        const { buffer, script } = await next || await load(section);
        if (playback !== session) return;
        currentScript = script;
        showOriginal = false;
        render();
        if (section + 1 < currentBook.sections.length) next = load(section + 1, false).catch(() => null);
        const node = audio.createBufferSource();
        node.buffer = buffer;
        node.playbackRate.value = Number(speed.value);
        node.connect(audio.destination);
        session.node = node;
        const sameTake = offsetTake === script.take || offsetTake === "legacy-original" && script.style === "original";
        const resumeAt = sameTake ? Math.min(offset, Math.max(0, buffer.duration - 0.05)) : 0;
        session.started = audio.currentTime;
        session.from = resumeAt;
        status.textContent = script.fallback ? "伙伴暂时没接上，正在朗读原文"
          : script.style === "original" ? "正在朗读" : "伙伴正在讲";
        await new Promise(resolve => {
          node.onended = resolve;
          node.start(0, resumeAt);
        });
        node.disconnect();
        session.node = null;
        if (playback !== session) return;
        pendingProgress = { action: "progress", book: currentBook.id, section, style: script.style, take: script.take };
        offset = 0;
        offsetTake = "";
        saveLocal(bookmarkKey(session.style), null);
        if (session.style === "original") {
          saveLocal(`play-together-bookmark:${location.pathname}:${conversation}:${book.id}`, null);
        }
        await saveProgress(currentBook);
        if (playback !== session) return;
        render();
      }
      if (playback === session) status.textContent = "本章已读完";
    } catch (error) {
      if (playback === session) {
        paused = true;
        status.textContent = error.message || "这段语音暂时没接上，可以继续播放。";
      }
    } finally {
      clearInterval(session.timer);
      if (playback === session) {
        playback = null;
        session.cancel.abort();
        render();
      }
    }
  }

  async function saveProgress(currentBook) {
    const progress = pendingProgress;
    const saved = await request(progress, { keepalive: true, timeoutMs: 8000 });
    currentBook.position = Math.max(currentBook.position, saved.position);
    if (pendingProgress === progress) pendingProgress = null;
    if (currentBook === book && section === progress.section) {
      section++;
      offset = 0;
      offsetTake = "";
    }
  }

  async function changeBook(action) {
    if (busy) return;
    const currentView = view;
    pause();
    busy = true;
    status.textContent = action === "paste" || action === "append" ? "正在准备原文" : "正在写这一章";
    render();
    const body = { action, book: book?.latest_id || null, text: action === "continue" ? "" : $("novel-text").value,
      title: action === "paste" || action === "append" ? $("novel-name").value : "" };
    const signature = JSON.stringify(body);
    if (pendingChange?.signature !== signature || pendingChange.conversation !== conversation) {
      pendingChange = { signature, conversation, id: actionId() };
    }
    const change = pendingChange;
    try {
      const state = await request({ ...body, id: change.id });
      if (pendingChange === change) pendingChange = null;
      if (view === currentView) apply(state);
    } catch (error) {
      if (!transient(error) && pendingChange === change) pendingChange = null;
      if (view === currentView) status.textContent = error.message;
    } finally {
      if (view === currentView) { busy = false; render(); }
    }
  }

  function changeSection(delta) {
    pause();
    section += delta;
    offset = 0;
    paused = false;
    offsetTake = "";
    currentScript = null;
    showOriginal = false;
    if (section === book.position) restoreOffset();
    status.textContent = "";
    render();
  }

  entry.addEventListener("click", async () => {
    stopMicrophone();
    dialog.showModal();
    const currentView = view = Symbol();
    book = null;
    editing = browsing = confirmReplace = false;
    busy = true;
    render();
    status.textContent = "正在查找上次的进度";
    try {
      const state = await request();
      if (view === currentView) apply(state);
    } catch (error) {
      if (view === currentView) status.textContent = error.message;
    } finally {
      if (view === currentView) { busy = false; render(); }
    }
  });
  function closeLibrary() {
    browsing = confirmReplace = false;
    status.textContent = "";
    render();
  }

  library.addEventListener("click", async () => {
    if (browsing) { closeLibrary(); return; }
    pause();
    browsing = busy = true;
    const currentView = view;
    workSelect.replaceChildren();
    status.textContent = "正在打开文学艺术作品簿…";
    render();
    try {
      const { works } = await exchangeWorks();
      if (view !== currentView) return;
      workSelect.replaceChildren(...works.map(work => new Option(
        work.chapter ? `${work.title} · 第 ${work.chapter} 章` : work.title, work.id)));
      status.textContent = works.length ? "" : "这个私聊的人格下还没有可朗读的作品。";
    } catch (error) {
      if (view === currentView) status.textContent = error.message;
    } finally {
      if (view === currentView) { busy = false; render(); }
    }
  });
  $("novel-library-back").addEventListener("click", () => { closeLibrary(); library.focus(); });
  workSelect.addEventListener("change", () => {
    confirmReplace = false;
    status.textContent = "";
    render();
  });
  workButton.addEventListener("click", async () => {
    const currentView = view;
    busy = true;
    status.textContent = "正在打开作品…";
    render();
    try {
      const state = await exchangeWorks({
        action: "read", work: workSelect.value, book: book?.latest_id || null, replace: confirmReplace,
      });
      if (view !== currentView) return;
      if (state.confirm_replace) {
        confirmReplace = true;
        status.textContent = "当前正在读另一本。确认后将换成这本，替换当前朗读进度。";
      } else apply(state);
    } catch (error) {
      if (view === currentView) status.textContent = error.message;
    } finally {
      if (view === currentView) { busy = false; render(); }
    }
  });
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    view = null;
    pause();
    audio?.close().catch(() => {});
    audio = undefined;
    buffers.clear();
  });
  window.addEventListener("pagehide", pause);
  source.addEventListener("change", () => {
    status.textContent = source.value === "write" && !canWrite ? "请先在插件配置中设置小说写作 API 或模型。" : "";
    render();
  });
  chapters.addEventListener("change", async () => {
    pause();
    busy = true;
    const currentView = view;
    const chapter = chapters.value;
    status.textContent = "正在打开章节";
    render();
    try {
      const state = await request(undefined, { query: { chapter } });
      if (view === currentView) apply(state);
    } catch (error) {
      if (view === currentView) {
        chapters.value = book.id;
        status.textContent = error.message;
      }
    } finally {
      if (view === currentView) { busy = false; render(); }
    }
  });
  speed.addEventListener("change", () => {
    const rate = Number(speed.value);
    saveLocal(speedKey, rate);
    if (playback?.node) {
      playback.from = audioOffset(playback);
      playback.started = audio.currentTime;
      playback.node.playbackRate.value = rate;
    }
  });
  styleControl.addEventListener("change", () => {
    pause();
    saveLocal(styleKey(), styleControl.value);
    currentScript = null;
    showOriginal = false;
    restoreOffset();
    paused = offset > 0;
    status.textContent = "";
    render();
  });
  $("novel-original").addEventListener("click", () => { showOriginal = !showOriginal; render(); });
  $("novel-form").addEventListener("submit", event => {
    event.preventDefault();
    changeBook(appending ? "append" : source.value);
  });
  $("novel-play").addEventListener("click", play);
  $("novel-previous-section").addEventListener("click", () => changeSection(-1));
  $("novel-next-section").addEventListener("click", () => changeSection(1));
  $("novel-next").addEventListener("click", () => {
    if (book.serial) { changeBook("continue"); return; }
    appending = editing = true;
    status.textContent = "";
    render();
  });
  $("novel-new").addEventListener("click", () => {
    pause();
    appending = false;
    editing = true;
    status.textContent = "";
    render();
  });
  $("novel-cancel").addEventListener("click", () => { editing = false; status.textContent = ""; render(); });
  return {
    update(available, id, libraryAvailable) {
      entry.hidden = !available;
      if (Boolean(libraryAvailable) !== hasLibrary) {
        hasLibrary = Boolean(libraryAvailable);
        if (!hasLibrary && browsing && !busy) closeLibrary();
        else render();
      }
      if (dialog.open && (!available || id !== conversation)) {
        pause();
        dialog.close();
      }
      if (id !== conversation) {
        pendingChange = null;
        pendingProgress = null;
      }
      conversation = id;
    },
  };
}

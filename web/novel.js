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

export function novelReader($, request, stopMicrophone) {
  const dialog = $("novel-dialog");
  const entry = $("novel-entry");
  const source = $("novel-source");
  const status = $("novel-status");
  const chapters = $("novel-chapters");
  const speed = $("novel-speed");
  const speedKey = "play-together-narration-speed";
  speed.value = String(readLocal(speedKey) ?? 1);
  if (!speed.value) speed.value = "1";
  let book;
  let canWrite = false;
  let editing = false;
  let appending = false;
  let busy = false;
  let section = 0;
  let offset = 0;
  let paused = false;
  let audio;
  let playback;
  let conversation;
  let view;
  let pendingChange;
  let pendingProgress;
  const buffers = new Map();

  function render() {
    const player = Boolean(book && !editing);
    $("novel-player").hidden = !player;
    $("novel-form").hidden = !editing;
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
    const text = book.sections[section] || book.sections.at(-1);
    if (excerpt.textContent !== text) {
      excerpt.textContent = text;
      excerpt.scrollTop = 0;
    }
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
    canWrite = state.can_write;
    editing = !book;
    appending = false;
    section = book?.position || 0;
    if (book && pendingProgress?.book === book.id && book.position > pendingProgress.section) pendingProgress = null;
    offset = book && section < book.sections.length ? restoredOffset() : 0;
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

  function bookmarkKey() {
    return `play-together-bookmark:${location.pathname}:${conversation}:${book.id}`;
  }

  function restoredOffset() {
    const saved = readLocal(bookmarkKey());
    return saved?.section === section && Number.isFinite(saved.offset) && saved.offset > 0 ? saved.offset : 0;
  }

  function audioOffset(session) {
    return session.from + Math.max(0, audio.currentTime - session.started) * session.node.playbackRate.value;
  }

  function saveBookmark(session) {
    if (book && session.node && section === book.position) {
      saveLocal(bookmarkKey(), { section, offset: audioOffset(session) });
    }
  }

  function pause() {
    const session = playback;
    if (!session) return;
    playback = null;
    if (session.node) {
      offset = audioOffset(session);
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
    if (section >= book.sections.length) { section = 0; offset = 0; }
    const currentBook = book;
    paused = false;
    const session = { cancel: new AbortController(), node: null, started: 0, from: 0 };
    playback = session;
    render();
    const load = async (index, retry = true) => {
      if (buffers.has(index)) return buffers.get(index);
      const engine = audio;
      let bytes;
      try {
        bytes = await request({ action: "audio", book: currentBook.id, section: index },
                              { signal: session.cancel.signal, audio: true, timeoutMs: 25000 });
      } catch (error) {
        if (retry && transient(error) && !session.cancel.signal.aborted) return load(index, false);
        throw error;
      }
      const buffer = await engine.decodeAudioData(bytes);
      if (currentBook === book && dialog.open) {
        buffers.set(index, buffer);
        if (buffers.size > 3) buffers.delete(buffers.keys().next().value);
      }
      return buffer;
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
        status.textContent = "正在准备朗读";
        const buffer = await next || await load(section);
        if (playback !== session) return;
        if (section + 1 < currentBook.sections.length) next = load(section + 1, false).catch(() => null);
        const node = audio.createBufferSource();
        node.buffer = buffer;
        node.playbackRate.value = Number(speed.value);
        node.connect(audio.destination);
        session.node = node;
        const resumeAt = Math.min(offset, Math.max(0, buffer.duration - 0.05));
        session.started = audio.currentTime;
        session.from = resumeAt;
        status.textContent = "正在朗读";
        await new Promise(resolve => {
          node.onended = resolve;
          node.start(0, resumeAt);
        });
        node.disconnect();
        session.node = null;
        if (playback !== session) return;
        pendingProgress = { action: "progress", book: currentBook.id, section };
        offset = 0;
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
      saveLocal(bookmarkKey(), null);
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
    if (section === book.position) offset = restoredOffset();
    status.textContent = "";
    render();
  }

  entry.addEventListener("click", async () => {
    stopMicrophone();
    dialog.showModal();
    const currentView = view = Symbol();
    book = null;
    editing = busy = false;
    render();
    status.textContent = "正在查找上次的进度";
    try {
      const state = await request();
      if (view === currentView) apply(state);
    } catch (error) {
      if (view === currentView) status.textContent = error.message;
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
    update(available, id) {
      entry.hidden = !available;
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

const SAMPLE_RATE = 16000;
const MAX_SECONDS = 12;

async function encodeWav(chunks, sampleRate) {
  const length = chunks.reduce((sum, chunk) => sum + chunk.length, 0);
  const frames = Math.min(MAX_SECONDS * SAMPLE_RATE, Math.floor(length * SAMPLE_RATE / sampleRate));
  const offline = new OfflineAudioContext(1, frames, SAMPLE_RATE);
  const source = offline.createBufferSource();
  source.buffer = offline.createBuffer(1, length, sampleRate);
  let offset = 0;
  for (const chunk of chunks) {
    source.buffer.copyToChannel(chunk, 0, offset);
    offset += chunk.length;
  }
  source.connect(offline.destination);
  source.start();
  const samples = (await offline.startRendering()).getChannelData(0);
  const wav = new ArrayBuffer(44 + 2 * frames);
  const header = new DataView(wav);
  const label = (at, text) => new Uint8Array(wav, at, text.length).set(new TextEncoder().encode(text));
  label(0, "RIFF");
  header.setUint32(4, wav.byteLength - 8, true);
  label(8, "WAVE");
  label(12, "fmt ");
  header.setUint32(16, 16, true);
  header.setUint16(20, 1, true);
  header.setUint16(22, 1, true);
  header.setUint32(24, SAMPLE_RATE, true);
  header.setUint32(28, SAMPLE_RATE * 2, true);
  header.setUint16(32, 2, true);
  header.setUint16(34, 16, true);
  label(36, "data");
  header.setUint32(40, frames * 2, true);
  for (let i = 0; i < samples.length; i++) {
    const sample = Math.max(-1, Math.min(1, samples[i]));
    header.setInt16(44 + 2 * i, sample * (sample < 0 ? 32768 : 32767), true);
  }
  return wav;
}

function listenForSentence(rate, onSpeech, onSentence) {
  const leadIn = [];
  let sentence = [];
  let length = 0;
  let voiced = 0;
  let quiet = 0;
  let noise = 0.005;

  return (samples) => {
    const rms = Math.sqrt(samples.reduce((sum, x) => sum + x * x, 0) / samples.length);
    const speaking = rms > Math.max(0.009, noise * 2.8);
    if (!sentence.length) {
      leadIn.push(samples);
      if (!speaking) {
        noise = noise * 0.95 + rms * 0.05;
        if (leadIn.length * samples.length > rate * 0.22) leadIn.shift();
        return;
      }
      sentence = leadIn.splice(0);
      length = sentence.length * samples.length;
      onSpeech(true);
    } else {
      sentence.push(samples);
      length += samples.length;
    }
    voiced += speaking ? samples.length : 0;
    quiet = speaking ? 0 : quiet + samples.length;
    if (quiet < rate * 0.68 && length < rate * MAX_SECONDS) return;
    const utterance = sentence;
    sentence = [];
    const heardSpeech = voiced >= rate * 0.18;
    const trailingChunks = Math.floor(Math.max(0, quiet - rate * 0.18) / samples.length);
    if (trailingChunks) utterance.splice(-trailingChunks);
    length = voiced = quiet = 0;
    if (heardSpeech) onSentence(utterance);
    else onSpeech(false);
  };
}

export function voiceChat(button, status, { capabilities, submit, fetchReply, notice }) {
  let active = null;
  let allowed = false;
  let busy = false;
  const supported = Boolean(isSecureContext && navigator.mediaDevices?.getUserMedia
    && globalThis.AudioContext && globalThis.OfflineAudioContext && globalThis.AudioWorkletNode);
  button.title = supported ? "开启语音对话" : "麦克风需要支持语音的浏览器和 HTTPS";

  function controls() {
    button.textContent = active ? "结束语音" : "语音";
    button.disabled = !active && busy;
    button.setAttribute("aria-pressed", String(Boolean(active)));
  }

  function stop() {
    const session = active;
    if (!session) return;
    active = null;
    session.cancel.abort();
    session.stream?.getTracks().forEach(track => track.stop());
    session.audio?.close().catch(() => {});
    status("");
    controls();
  }

  function mute(session, value) {
    session.stream.getAudioTracks().forEach(track => { track.enabled = !value; });
  }

  function resumeListening(session) {
    session.capture = listenForSentence(session.audio.sampleRate, listening => {
      status(listening ? "正在听你说" : "麦克风已开");
    }, chunks => answer(session, chunks));
    mute(session, false);
    status("麦克风已开");
  }

  async function answer(session, chunks) {
    session.capture = null;
    mute(session, true);
    status("正在识别");
    let sent = false;
    try {
      const wav = await encodeWav(chunks, session.audio.sampleRate);
      if (active !== session) return;
      const id = await submit(wav, session.partSize, session.cancel.signal, () => status("正在识别和接话"));
      sent = true;
      if (active !== session || !session.speak) return;
      status("正在准备语音");
      const encoded = await fetchReply(id, session.cancel.signal);
      const buffer = await session.audio.decodeAudioData(encoded);
      if (active !== session) return;
      if (session.audio.state !== "running") throw new Error("播放已暂停，回复已显示在聊天里。");
      const source = session.audio.createBufferSource();
      source.buffer = buffer;
      source.connect(session.audio.destination);
      status("伙伴正在说");
      const signal = session.cancel.signal;
      let finish;
      try {
        await new Promise(resolve => {
          finish = resolve;
          source.onended = resolve;
          signal.addEventListener("abort", finish, { once: true });
          source.start();
        });
      } finally {
        signal.removeEventListener("abort", finish);
        source.disconnect();
      }
    } catch (error) {
      if (active === session) {
        notice(error.message || (sent ? "语音没有播出来，回复已显示在聊天里。" : "这句没有接上，可以再说一次。"));
      }
    } finally {
      if (active === session) resumeListening(session);
    }
  }

  button.addEventListener("click", async () => {
    if (active) { stop(); return; }
    if (!allowed || busy) return;
    if (!supported) { notice("请用支持麦克风的浏览器打开 HTTPS 链接，或者用文字继续聊。"); return; }
    const session = { audio: null, cancel: new AbortController(), stream: null, capture: null };
    active = session;
    controls();
    status("正在打开语音");
    try {
      session.audio = new AudioContext();
      await session.audio.resume();
      if (active !== session) return;
      const settings = await capabilities(session.cancel.signal);
      if (active !== session) return;
      if (!settings.listen) {
        notice(settings.listen_error || "没有可用的语音识别模型，可以在插件设置选择 ASR，或继续打字。");
        stop();
        return;
      }
      if (!Number.isInteger(settings.part_size) || settings.part_size <= 0) throw new Error("语音服务暂不可用。");
      status("等待麦克风授权");
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      if (active !== session) { stream.getTracks().forEach(track => track.stop()); return; }
      session.stream = stream;
      session.partSize = settings.part_size;
      session.speak = settings.speak;
      stream.getAudioTracks().forEach(track => track.addEventListener("ended", () => {
        if (active === session) { stop(); notice("麦克风已断开，可以重新开启语音。"); }
      }));
      await session.audio.audioWorklet.addModule(new URL("./microphone.js", import.meta.url));
      if (active !== session) return;
      const microphone = session.audio.createMediaStreamSource(stream);
      const capture = new AudioWorkletNode(session.audio, "play-microphone", {
        channelCount: 1, channelCountMode: "explicit",
      });
      capture.port.onmessage = event => session.capture?.(event.data);
      microphone.connect(capture).connect(session.audio.destination);
      if (!session.speak) notice(settings.speak_error || "没有可用的语音合成模型，伙伴的回复会显示在聊天里。");
      resumeListening(session);
    } catch (error) {
      if (active !== session) return;
      stop();
      if (error.name === "NotAllowedError") notice("麦克风权限未开启，可以在浏览器里允许，或者继续打字。");
      else if (error.name === "NotFoundError") notice("这个设备没有可用的麦克风，可以继续打字。");
      else notice(error.message || "麦克风暂时无法使用，可以继续打字。");
    }
  });

  window.addEventListener("pagehide", stop);
  document.addEventListener("visibilitychange", () => { if (document.hidden) stop(); });
  return {
    stop,
    update(available, chatBusy) {
      allowed = Boolean(available);
      busy = chatBusy;
      button.hidden = !allowed;
      if (!allowed) stop();
      controls();
    },
  };
}

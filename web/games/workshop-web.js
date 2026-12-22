import { el } from "../ui.js";

export function render(root, room, { move, request }) {
  let current = room;
  let ready = false;
  let queue = Promise.resolve();
  const pending = new AbortController();
  const frame = el("iframe", "workshop-frame");
  frame.title = room.name;
  frame.setAttribute("sandbox", "allow-scripts");
  frame.referrerPolicy = "no-referrer";
  const status = el("p", "game-text", "正在载入游戏…");
  status.setAttribute("role", "status");
  frame.hidden = true;
  root.append(status, frame);

  function post(message) {
    frame.contentWindow?.postMessage({ ...message, workshop: true }, "*");
  }

  function update(next) {
    current = next;
    if (ready) post({ type: "state", state: current.view?.workshop_checkpoint ?? null, phase: current.phase });
  }

  async function receive(event) {
    if (event.source !== frame.contentWindow || event.origin !== "null" || event.data?.workshop !== true) return;
    const { type, id, event: action } = event.data;
    if (type === "error") {
      ready = false;
      frame.hidden = true;
      status.hidden = false;
      status.textContent = "游戏运行中断，刷新页面可从存档重试。";
    } else if (type === "ready") {
      ready = true;
      status.hidden = true;
      frame.hidden = false;
      update(current);
    } else if (type === "save") {
      if (!ready) {
        post({ type: "saved", id, ok: false });
        return;
      }
      const submitted = action;
      const job = queue.then(async () => {
        if (!ready || current.phase !== "playing") return false;
        try {
          const value = JSON.stringify(submitted);
          if (!value || new TextEncoder().encode(value).length > 12000) return false;
          return await move(value);
        } catch {
          return false;
        }
      });
      queue = job.then(() => undefined, () => undefined);
      job.then(ok => post({ type: "saved", id, ok }));
    }
  }

  window.addEventListener("message", receive);
  const bridge = new URL("./workshop-bridge.js", import.meta.url);
  const script = new URL(`../workshop/${room.id}.js`, import.meta.url);
  // srcdoc inherits the host policy. This policy further narrows the scripts to the two local files.
  const policy = `default-src 'none'; script-src ${bridge.href} ${script.href}; style-src 'unsafe-inline'; img-src data: blob:; font-src data: blob:; media-src data: blob:; base-uri 'none'; form-action 'none'`;
  request(`games/workshop/${room.id}`, undefined, { signal: pending.signal }).then(({ html }) => {
    if (pending.signal.aborted) return;
    frame.srcdoc = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="Content-Security-Policy" content="${policy}"><script src="${bridge.href}" defer></script>${html}<script src="${script.href}" defer></script>`;
  }).catch(() => {
    if (!pending.signal.aborted) status.textContent = "这局暂时载入失败，刷新页面后可继续。";
  });

  return {
    update,
    destroy() {
      pending.abort();
      window.removeEventListener("message", receive);
    },
  };
}

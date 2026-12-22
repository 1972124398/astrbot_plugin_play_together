(() => {
  let snapshot = { state: null, phase: "loading" };
  let sequence = 0;
  const pending = new Map();
  const callbacks = new Set();
  function post(message) {
    parent.postMessage({ ...message, workshop: true }, "*");
  }
  function send(event) {
    return new Promise(resolve => {
      const id = ++sequence;
      const timer = setTimeout(() => {
        pending.delete(id);
        resolve(false);
      }, 180000);
      pending.set(id, ok => {
        clearTimeout(timer);
        resolve(ok);
      });
      try {
        post({ type: "save", id, event });
      } catch {
        pending.get(id)(false);
        pending.delete(id);
      }
    });
  }
  addEventListener("message", event => {
    if (event.source !== parent || event.data?.workshop !== true) return;
    const { type, state, phase, id, ok } = event.data;
    if (type === "state") {
      snapshot = { state, phase };
      for (const callback of callbacks) callback(snapshot);
    } else if (type === "saved" && pending.has(id)) {
      pending.get(id)(ok);
      pending.delete(id);
    }
  });

  window.playTogether = Object.freeze({
    onState(callback) {
      callbacks.add(callback);
      if (snapshot.phase !== "loading") callback(snapshot);
      return () => callbacks.delete(callback);
    },
    save: state => send({ state }),
    finish: (state, message = "", outcome = "") => send({ state, finished: true, message, outcome }),
  });
  let failed = false;
  const fail = () => {
    if (!failed) post({ type: "error" });
    failed = true;
  };
  addEventListener("error", event => {
    // A game may intentionally probe missing images or audio; that is not a crash.
    if (!(event instanceof ErrorEvent)) return;
    fail();
  }, true);
  addEventListener("unhandledrejection", fail);
  addEventListener("DOMContentLoaded", () => {
    if (!failed) post({ type: "ready" });
  }, { once: true });
})();

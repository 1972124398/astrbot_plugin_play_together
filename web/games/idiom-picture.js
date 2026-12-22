import { button, el } from "../ui.js";

const path = "games/idiom-picture/illustration";

export function render(root, room, api) {
  const stage = el("div", "word-stage picture-stage");
  const figure = el("figure", "idiom-figure");
  const placeholder = el("div", "puzzle-placeholder");
  const placeholderLead = el("p", "puzzle-placeholder-lead");
  placeholderLead.hidden = true;
  const placeholderText = el("p", "", "题图尚未生成");
  const placeholderNote = el("p", "puzzle-placeholder-note");
  placeholderNote.hidden = true;
  placeholder.append(placeholderLead, placeholderText, placeholderNote);
  const image = el("img");
  image.alt = "本题生成的成语线索插画";
  image.hidden = true;
  const preview = el("dialog", "puzzle-preview");
  preview.setAttribute("aria-label", "成语题图大图");
  const previewForm = el("form", "puzzle-preview-body");
  previewForm.method = "dialog";
  const close = el("button", "secondary", "关闭大图");
  const previewImage = el("img");
  previewImage.alt = image.alt;
  previewForm.append(close, previewImage);
  preview.append(previewForm);
  const panel = el("div", "idiom-panel");
  const progress = el("p", "word-eyebrow");
  const headline = el("h2");
  const hint = el("p", "puzzle-hint");
  const attempts = el("p", "puzzle-attempts");
  const chances = el("div", "puzzle-chances");
  chances.setAttribute("aria-hidden", "true");
  const markers = Array.from({ length: 5 }, () => el("span"));
  chances.append(...markers);
  const mediaStatus = el("p", "puzzle-media-status");
  mediaStatus.setAttribute("role", "status");
  const makeImage = button("生成题图", "primary", () => load(!current.view.picture_ready));
  const enlarge = button("查看大图", "secondary", () => {
    previewImage.src = image.src;
    preview.showModal();
  });
  enlarge.setAttribute("aria-haspopup", "dialog");
  figure.append(placeholder, image);
  panel.append(progress, headline, chances, hint, attempts, makeImage, enlarge, mediaStatus);
  stage.append(figure, panel);
  root.append(stage, preview);

  let pending;
  let error = "";
  let loading = "";
  let current = room;
  function renderStatus() {
    const { phase, view } = current;
    const painted = !image.hidden;
    const playing = phase === "playing";
    const problem = view.picture_problem || "";
    const finished = phase === "finished";
    // Only an explicit false means there is no image backend at all. A missing
    // flag keeps the original wait-for-picture behavior, and picture_problem
    // with can_illustrate=true still shows the problem/retry path.
    const degraded = view.can_illustrate === false;
    const fallback = degraded && !painted && !finished && !loading && !error;
    const chanceText = view.chances_left === undefined || view.chances_left === null
      ? "" : `还有 ${view.chances_left} 次机会`;
    placeholder.hidden = painted;
    figure.dataset.loading = String(Boolean(loading));
    figure.dataset.state = painted ? "ready" : loading ? "loading" : error ? "error"
      : finished ? "finished" : degraded ? "no-backend" : "waiting";
    figure.setAttribute("aria-busy", String(Boolean(loading)));
    placeholderLead.hidden = !fallback;
    placeholderLead.textContent = fallback ? "先不用等图" : "";
    placeholderText.textContent = loading || (finished ? "当前没有可查看的题图"
      : fallback ? "当前未配置生图后端；可以直接猜四字成语，也可以点“更多”里的提示或揭晓答案，结束后换一题。"
      : "题图尚未生成");
    placeholderNote.textContent = fallback && problem ? `想看图？${problem}` : "";
    placeholderNote.hidden = !placeholderNote.textContent;
    progress.textContent = view.answer ? "本题答案" : phase === "paused" ? "已暂停" :
      finished ? "本题已收起" : loading ? "题图读取中" : error ? "题图暂不可用" :
      painted ? chanceText || "可以继续猜"
      : fallback ? ["没有题图也能猜", chanceText].filter(Boolean).join(" · ") : "生成后开始答题";
    headline.textContent = view.answer || "猜一个四字成语";
    chances.hidden = (!painted && !fallback) || !playing;
    markers.forEach((marker, index) => marker.classList.toggle("is-used", index >= view.chances_left));
    hint.textContent = [view.hint, view.first && `首字是「${view.first}」。`].filter(Boolean).join(" ");
    hint.hidden = !hint.textContent;
    attempts.textContent = view.guesses?.length ? `已猜过 · ${view.guesses.join("、")}` : "";
    mediaStatus.textContent = error || (!painted && playing && !loading && !degraded ? problem : "");
    makeImage.hidden = painted || (view.picture_ready ? !error : !playing || !view.can_illustrate);
    enlarge.hidden = !painted;
    makeImage.textContent = view.picture_ready ? "重新读取题图" : error ? "重新生图" : "生成题图";
    makeImage.dataset.gameDisabled = String(Boolean(loading));
    makeImage.disabled = Boolean(loading);
  }

  async function load(create) {
    if (pending) return;
    const controller = pending = new AbortController();
    loading = create ? "正在生成题图…" : "正在读取题图…";
    error = "";
    renderStatus();
    try {
      const value = await api.request(path, create ? { room: room.id } : undefined, {
        query: create ? undefined : { room: room.id }, signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      if (value.image) {
        image.src = value.image;
        await image.decode();
        if (!controller.signal.aborted) {
          image.hidden = false;
          api.pictureLoaded(true);
        }
      } else if (current.view.picture_ready) {
        error = "题图暂时无法读取，请重试。";
      }
    } catch (failure) {
      if (!controller.signal.aborted) error = failure.message || "题图无法显示，请重试。";
    } finally {
      if (!controller.signal.aborted) {
        pending = null;
        loading = "";
        renderStatus();
      }
    }
  }

  function update(next) {
    const wasReady = current.view.picture_ready;
    current = next;
    if (wasReady && !next.view.picture_ready && next.phase === "playing") {
      image.hidden = true;
      image.removeAttribute("src");
      api.pictureLoaded(false);
    }
    if (!wasReady && next.view.picture_ready && image.hidden) load(false);
    renderStatus();
  }
  update(room);
  if (room.view.picture_ready) load(false);
  return { update, destroy() { pending?.abort(); preview.close(); } };
}

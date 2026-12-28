/*
 * Trailwatch Review card: sort the photos the classifier was unsure about.
 *
 * The integration loads this file by itself. Add the card from the dashboard
 * card picker ("Trailwatch Review") or with YAML:
 * `type: custom:tactacam-review-card`. It finds the integration's review
 * entities by their translation keys, so no configuration is needed.
 *
 * The card is built once and then only changes what is different, so that
 * typing, a playing clip and the keyboard focus survive every update.
 */

import {
  BASE_STYLE,
  LabelPicker,
  PLATFORM,
  THEME,
  esc,
  findEntities,
  icon,
  messageOf,
  pretty,
  setText,
  whenText,
} from "./common.js";

const ENTITIES = {
  photo: "review_photo",
  details: "review_details",
  previous: "review_previous",
  next: "review_next",
};
// A tap this soon after the photo changed was meant for the one before.
const SETTLE_MS = 500;
const TOAST_MS = 8000;

class TactacamReviewCard extends HTMLElement {
  static getStubConfig() {
    return {};
  }

  setConfig(config) {
    this._config = { title: "Trail camera review", ...config };
    if (this._root) setText(this._part("title"), this._config.title);
  }

  getCardSize() {
    return 8;
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6, rows: "auto" };
  }

  set hass(hass) {
    // Look again whenever the entity list changes: it can arrive after the
    // dashboard, and entities can be renamed.
    if (hass.entities !== this._hass?.entities) this._ids = findEntities(hass, ENTITIES);
    this._hass = hass;
    if (!this._root) this._build();
    this._update();
    if (this._viewer) this._viewer.hass = hass;
  }

  disconnectedCallback() {
    clearTimeout(this._toastTimer);
    this._closeViewer();
  }

  _state(name) {
    return this._hass.states[this._ids[name]];
  }

  _part(name) {
    return this._root.querySelector(`[data-part="${name}"]`);
  }

  _act(name) {
    return this._root.querySelector(`[data-act="${name}"]`);
  }

  _build() {
    this._root = this.attachShadow({ mode: "open" });
    this.tabIndex = 0;
    this.setAttribute("role", "group");
    this.setAttribute("aria-label", "Trail camera review");
    const action = (name, symbol, text, title) =>
      `<button class="action" data-act="${name}" title="${title}">${icon(symbol)}<span>${text}</span></button>`;
    this._root.innerHTML = `<style>${BASE_STYLE}${STYLE}</style><ha-card>
      <div class="head">
        <div class="names"><div class="title" data-part="title"></div>
          <div class="soft line" data-part="meta"></div></div>
        <div class="soft" data-part="position"></div>
        <button class="round" data-act="gallery" title="All photos" aria-label="All photos">${icon("grid")}</button>
      </div>
      <div class="empty" data-part="empty"></div>
      <div data-part="body">
        <div class="media" data-part="media">
          <img data-part="image" alt="Photo to review. Opens it full screen.">
          <button class="over play" data-act="video"><span data-part="play-icon"></span><span data-part="play-text"></span></button>
          <div class="over wait" data-part="wait" hidden>${icon("ask")}<span>Asking AI…</span></div>
          <div class="over toast" data-part="toast"><span role="status" data-part="message"></span>
            <button data-act="undo">Undo</button></div>
        </div>
        <div class="reason" data-part="reason"></div>
        <div data-part="picker"></div>
        <div class="actions">
          ${action("previous", "left", "Previous", "Left arrow")}
          ${action("next", "right", "Skip", "Right arrow")}
          ${action("ask", "ask", "Ask AI", "A second opinion on this photo")}
          ${action("reference", "reference", "Reference", "Use this empty photo of the scene to help the AI ignore rocks and logs")}
        </div>
      </div></ha-card>`;
    setText(this._part("title"), this._config.title);
    this._picker = new LabelPicker(this._part("picker"), (label, photo) => this._sort(label, photo));
    const acts = {
      previous: () => this._step("previous"),
      next: () => this._step("next"),
      reference: () => this._sort("reference"),
      ask: () => this._askAi(),
      undo: () => this._undo(),
      video: () => this._toggleVideo(),
      gallery: () => this._openGallery(),
    };
    this._root.querySelectorAll("[data-act]").forEach((button) => {
      button.addEventListener("click", () => acts[button.dataset.act]());
    });
    this._part("image").addEventListener("click", () => this._openViewer());
    this.addEventListener("keydown", (ev) => this._onKey(ev));
  }

  _update() {
    const details = this._state("details");
    const photo = this._state("photo");
    const a = details?.attributes || {};
    const last = a.last_sorted;
    let problem = "";
    if (!details || !photo) {
      problem = "Trailwatch's review entities were not found. Is the integration set up?";
    } else if (details.state === "unavailable") {
      problem = "Trailwatch is not running right now. Look under Settings → Devices & services.";
    } else if (!a.file) {
      problem = "All done. There is nothing to review.";
    }
    this._part("body").hidden = Boolean(problem);
    this._part("empty").hidden = !problem;
    setText(this._part("position"), problem ? "" : details.state);
    setText(
      this._part("meta"),
      problem ? "" : [a.camera, whenText(this._hass, a.taken) || a.captured].filter(Boolean).join(" · "),
    );
    if (problem) this._showProblem(problem, last);
    if (last?.by === "ai" && this._seenLast !== undefined && this._seenLast !== last.file) {
      this._toast(`The AI sorted it as ${last.title}`, last.file);
    }
    if (details) this._seenLast = last?.file ?? null;
    if (problem) return;

    if (this._file !== a.file) {
      this._file = a.file;
      this._changedAt = performance.now();
      this._stopVideo();
    }
    this._camera = a.camera_folder;
    this._picker.photo = { camera: a.camera_folder, file: a.file };
    this._mediaId = a.media_content_id;
    // The access token in the link changes now and then; the photo does not.
    const shown = `${a.file} ${photo.state}`;
    if (this._shown !== shown) {
      this._shown = shown;
      this._part("image").src = imageUrl(photo);
    }
    const by = { ai: "AI", local: "Local model" }[a.decided_by];
    const reason = `<b>${esc(pretty(a.guess || "No guess"))}</b>${by ? ` <span class="by">${by}</span>` : ""}${
      a.reason ? `<br>${esc(a.reason)}` : ""
    }`;
    if (this._reasonHtml !== reason) {
      this._reasonHtml = this._part("reason").innerHTML = reason;
      this._part("reason").title = a.reason || "";
    }
    this._picker.update(a.labels || [], null, a.guess || "");
    this._act("video").hidden = !a.has_video;
    this._part("play-icon").innerHTML = icon(this._video ? "photo" : "play");
    setText(this._part("play-text"), this._video ? "Photo" : "Video");
    this._act("ask").hidden = !a.can_ask_ai;
    this._act("ask").disabled = a.asking_ai;
    this._part("wait").hidden = !a.asking_ai;
  }

  /** Nothing to show, but the last photo can still be taken back. */
  _showProblem(text, last) {
    const undo = last && this._toasted === last.file;
    const html = `<p>${undo ? `Sorted as ${esc(last.title)}. ` : ""}${esc(text)}</p>${
      undo ? `<button class="chip">Undo</button>` : ""
    }`;
    if (this._problemHtml === html) return;
    this._problemHtml = this._part("empty").innerHTML = html;
    this._part("empty").querySelector("button")?.addEventListener("click", () => this._undo());
  }

  // --------------------------------------------------------------- actions

  /** Run one action at a time; taps in between are ignored. */
  async _run(action, sorts = true) {
    if (this._busy) return;
    if (sorts && performance.now() - (this._changedAt || 0) < SETTLE_MS) return;
    this._busy = true;
    this._part("body").classList.add("busy");
    try {
      await action();
    } catch (err) {
      this._toast(messageOf(err), null, true);
    }
    this._part("body").classList.remove("busy");
    this._busy = false;
  }

  /** The photo is named, so that nothing else can be sorted by mistake. */
  _command(type, data) {
    return this._hass.callWS({
      type: `${PLATFORM}/${type}`,
      camera: this._camera,
      file: this._file,
      ...data,
    });
  }

  _step(name) {
    this._picker.clear(); // It was meant for the photo that is left now.
    return this._run(
      () => this._hass.callService("button", "press", { entity_id: this._ids[name] }),
      false,
    );
  }

  /** `photo` is given when it is not the one on the card any more. */
  _sort(label, photo) {
    return this._run(async () => {
      const { camera, file } = photo || { camera: this._camera, file: this._file };
      const result = await this._command("sort", { camera, file, label });
      this._picker.clear();
      this._toast(
        label === "reference" ? "Saved as reference photo" : `Sorted as ${result.category}`,
        file,
      );
    }, !photo);
  }

  _askAi() {
    // Does not block the other actions: it can take half a minute.
    if (this._busy) return;
    this._command("review", { action: "ask_ai" }).catch((err) =>
      this._toast(messageOf(err), null, true),
    );
  }

  async _undo() {
    const last = this._state("details")?.attributes.last_sorted;
    if (!last) return;
    this._picker.clear();
    await this._run(async () => {
      await this._command("review", {
        action: "undo",
        file: last.file,
        camera: last.camera_folder,
      });
      this._hideToast();
    }, false);
  }

  /** `file` is the photo that an Undo button belongs to. */
  _toast(text, file, isError = false) {
    clearTimeout(this._toastTimer);
    this._toasted = file;
    setText(this._part("message"), text);
    this._part("toast").classList.toggle("error", isError);
    this._part("toast").classList.add("shown");
    this._act("undo").hidden = !file;
    this._toastTimer = setTimeout(() => this._hideToast(), TOAST_MS);
  }

  _hideToast() {
    clearTimeout(this._toastTimer);
    this._toasted = null;
    this._part("toast").classList.remove("shown");
    this._update();
  }

  async _toggleVideo() {
    if (this._video) {
      this._stopVideo();
      this._update();
      return;
    }
    const file = this._file;
    try {
      const resolved = await this._hass.callWS({
        type: "media_source/resolve_media",
        media_content_id: this._mediaId.replace(/_photo\.jpg$/, "_video.mp4"),
      });
      if (this._file !== file || this._video) return; // Another photo by now.
      this._video = document.createElement("video");
      Object.assign(this._video, { src: resolved.url, controls: true, autoplay: true });
      this._video.setAttribute("playsinline", "");
      this._part("image").after(this._video);
      this._update();
    } catch (err) {
      this._toast(messageOf(err), null, true);
    }
  }

  _stopVideo() {
    this._video?.remove();
    this._video = null;
  }

  // -------------------------------------------------------------- elsewhere

  async _openViewer() {
    const item = { camera: this._camera, file: this._file };
    await import("./viewer.js");
    if (this._viewer) return;
    // In the page's own layer, above everything else on the dashboard.
    this._dialog = document.createElement("dialog");
    this._dialog.style.cssText =
      "border:none;padding:0;margin:0;width:100vw;height:100dvh;max-width:none;max-height:none";
    this._viewer = document.createElement("trailwatch-viewer");
    this._viewer.setAttribute("large", "");
    this._viewer.addEventListener("viewer-close", () => this._closeViewer());
    // Sorted there: the card has already moved on.
    this._viewer.addEventListener("viewer-moved", ({ detail }) => {
      this._closeViewer();
      this._toast(`Sorted as ${detail.category}`, item.file);
    });
    this._dialog.addEventListener("cancel", () => this._closeViewer());
    this._dialog.append(this._viewer);
    document.body.append(this._dialog);
    this._viewer.hass = this._hass;
    this._dialog.showModal();
    this._viewer.show([item]);
  }

  _closeViewer() {
    this._dialog?.remove();
    this._dialog = this._viewer = null;
  }

  _openGallery() {
    window.history.pushState(null, "", "/trailwatch?what=uncertain");
    window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
  }

  _onKey(ev) {
    if (ev.ctrlKey || ev.metaKey || ev.altKey || this._part("body").hidden) return;
    if (ev.composedPath()[0] instanceof HTMLVideoElement) return; // It seeks with them.
    const action = {
      ArrowLeft: () => this._step("previous"),
      ArrowRight: () => this._step("next"),
      e: () => this._sort("falsepositives"),
      E: () => this._sort("falsepositives"),
    }[ev.key];
    if (!action) return;
    // Home Assistant has its own meaning for E.
    ev.preventDefault();
    ev.stopPropagation();
    if (!ev.repeat) action();
  }
}

// The image entity keeps the same URL for every photo; its state (the time the
// photo changed) makes the URL unique so the browser does not show a cached one.
function imageUrl(photo) {
  const url = photo.attributes.entity_picture || "";
  return url ? `${url}${url.includes("?") ? "&" : "?"}v=${encodeURIComponent(photo.state)}` : "";
}

const STYLE = `
  :host { ${THEME} display: block; border-radius: var(--ha-card-border-radius, 12px); }
  ha-card { padding: 16px; max-width: 1000px; margin: 0 auto; box-sizing: border-box; }
  p { margin: 0; }
  .head { display: flex; align-items: center; gap: 8px; }
  .names { flex: 1; min-width: 0; }
  .title { font-size: 20px; line-height: 1.3; }
  .soft { color: var(--tw-soft); }
  .line { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-height: 1.5em; }
  .round { width: 44px; height: 44px; margin-right: -8px; border: none; border-radius: 50%;
    background: none; display: flex; align-items: center; justify-content: center; flex: none;
    padding: 0; color: var(--tw-soft); }
  .round:hover { background: rgba(127, 127, 127, 0.15); }
  /* Everything above the buttons has a fixed height (Reveal photos are 16:9),
     so that they stay under the thumb from photo to photo. */
  .media { position: relative; background: #000; overflow: hidden; aspect-ratio: 16 / 9;
    max-height: 70vh; margin-top: 12px; border-radius: 12px; }
  .media img, .media video { position: absolute; inset: 0; width: 100%; height: 100%;
    object-fit: contain; }
  .media img { cursor: zoom-in; }
  .reason { margin: 12px 0; line-height: 20px; height: 60px; overflow: hidden;
    display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 3; }
  .reason b { font-weight: 500; font-size: 16px; }
  .by { color: var(--tw-soft); font-size: 12px; border: 1px solid var(--tw-line);
    border-radius: 10px; padding: 1px 8px; margin-left: 4px; }
  .over { position: absolute; z-index: 1; color: #fff; background: rgba(0, 0, 0, 0.65);
    display: flex; align-items: center; gap: 4px; border: none; border-radius: 20px;
    font-weight: 500; }
  .over svg { width: 20px; height: 20px; }
  .play { right: 8px; top: 8px; height: 40px; padding: 0 14px 0 10px; }
  .wait { left: 8px; top: 8px; height: 40px; padding: 0 14px 0 10px; }
  .toast { left: 8px; right: 8px; bottom: 8px; padding: 6px 6px 6px 16px; min-height: 44px;
    border-radius: 22px; justify-content: space-between; box-sizing: border-box; opacity: 0;
    pointer-events: none; transition: opacity 0.15s; font-weight: 400; }
  .toast.shown { opacity: 1; pointer-events: auto; }
  .toast.error { background: var(--error-color, #b00020); }
  .toast button { min-height: 32px; padding: 0 16px; border: none; border-radius: 16px;
    background: rgba(255, 255, 255, 0.2); font-weight: 500; }
  .busy [data-part="picker"], .busy .actions { opacity: 0.6; }
  .actions { display: grid; grid-auto-flow: column; grid-auto-columns: 1fr; gap: 4px;
    margin: 12px -8px -8px; padding-top: 8px; border-top: 1px solid var(--tw-line); }
  .action { min-height: 56px; border: none; border-radius: 12px; background: none; padding: 6px 2px;
    display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 2px;
    font-size: 13px; color: var(--tw-soft); }
  .action:hover:not(:disabled) { background: rgba(127, 127, 127, 0.15);
    color: var(--primary-text-color); }
  .empty { padding: 24px 0 16px; text-align: center; color: var(--tw-soft); }
  .empty button { margin-top: 12px; color: var(--primary-text-color); }
`;

// The frontend of Home Assistant 2026.10 replaces the registry of elements while
// it starts, and forgets what was there before.
await customElements.whenDefined("home-assistant");

if (!customElements.get("tactacam-review-card")) {
  customElements.define("tactacam-review-card", TactacamReviewCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "tactacam-review-card",
    name: "Trailwatch Review",
    description: "Sort trail camera photos the classifier was unsure about.",
    documentationURL:
      "https://github.com/corgicommander/ha-trailwatch/blob/main/docs/guide.md#review-card",
    preview: false,
  });
}

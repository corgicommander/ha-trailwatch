/*
 * The "Trail cameras" page in the sidebar: every archived photo and clip, by
 * day, with filters, a viewer, and downloads of one or many.
 */

import {
  BASE_STYLE,
  PLATFORM,
  THEME,
  amount,
  canShareFiles,
  dayText,
  download,
  esc,
  fetchFile,
  findEntities,
  icon,
  messageOf,
  plural,
  pretty,
  setText,
  share,
  shareOrSave,
  timeText,
} from "./common.js";
import "./viewer.js";

const GROUPS = {
  sightings: "All sightings",
  uncertain: "Needs review",
  falsepositives: "Empty photos",
  unsorted: "Not sorted yet",
  reference: "Reference photos",
  everything: "Everything",
};
const FILTERS = { camera: "", what: "sightings", videos: false, since: "", until: "" };
// Entities that show what the integration is doing, and buttons to start more.
const ENTITIES = {
  processing: "photo_processing",
  model: "built_in_model",
  sort: "process_backlog",
  stop: "process_stop",
  older: "fetch_older",
};
// Phones can take this many files into their photo library in one go.
const SHARE_FILES = 30;
const SHARE_BYTES = 150e6;

function megabytes(bytes) {
  return bytes < 1e9 ? `${Math.max(1, Math.round(bytes / 1e6))} MB` : `${(bytes / 1e9).toFixed(1)} GB`;
}

/** The day some days ago, as 2026-12-27. */
function dayAgo(days) {
  const day = new Date();
  day.setDate(day.getDate() - days);
  const parts = [day.getFullYear(), day.getMonth() + 1, day.getDate()];
  return parts.map((part) => String(part).padStart(2, "0")).join("-");
}

function periodText(hass, since, until) {
  const day = (iso) => dayText(hass, iso, true).replace(/^(Today|Yesterday)$/, (t) => t.toLowerCase());
  if (since && (since === until || since === dayAgo(0))) return dayText(hass, since, true);
  if (since && until) return `${dayText(hass, since, true)} – ${day(until)}`;
  if (since) return `Since ${day(since)}`;
  return until ? `Up to ${day(until)}` : "Any day";
}

const PLAY_MARK = `<span class="clip">${icon("play")}</span>`;

// Home Assistant takes a page away that was hidden for five minutes, and builds it anew
// later. The place in the list, and what was chosen by hand, should survive that.
let remembered = null;

class TrailwatchGallery extends HTMLElement {
  constructor() {
    super();
    this._filter = { ...FILTERS };
    this._titles = {};
    this._items = [];
    this._top = 0;
    this._ownSteps = 0;
    // What is chosen for a download or, after "All", what is left out of it.
    this._selected = new Map();
    this._everything = false;
  }

  connectedCallback() {
    this._timer = setInterval(() => this._lookForNew(), 60000);
    this._onVisible = () => document.visibilityState === "visible" && this._lookForNew();
    document.addEventListener("visibilitychange", this._onVisible);
    this._onPop = () => this._goneBack();
    window.addEventListener("popstate", this._onPop);
    if (this._root) this._lookForNew();
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    document.removeEventListener("visibilitychange", this._onVisible);
    window.removeEventListener("popstate", this._onPop);
    if (document.visibilityState === "hidden" && this._items.length) {
      remembered = {
        filter: JSON.stringify(this._filter),
        count: this._items.length,
        top: this._top,
        selecting: this._selecting,
        everything: this._everything,
        selected: this._selected,
      };
    }
    this._closeViewer(false);
  }

  async _restore({ count, top, selecting, everything, selected }) {
    for (let i = 0; i < 100 && this._after && this._items.length < count; i += 1) {
      const { length } = this._items;
      await this._more();
      // Somebody else is loading already.
      if (this._items.length === length) await new Promise((done) => setTimeout(done, 100));
    }
    if (selecting) {
      this._select(true);
      this._everything = everything;
      this._selected = selected;
      this._root.querySelectorAll(".tile").forEach((tile) => this._mark(tile));
      this._showSelection();
    }
    this._part("scroll").scrollTop = top;
  }

  set hass(hass) {
    if (hass.entities !== this._hass?.entities) this._ids = findEntities(hass, ENTITIES);
    const back = hass.connected && this._hass && !this._hass.connected;
    this._hass = hass;
    if (!this._root) {
      this._build();
      this._readAddress();
      this._showChoice();
      const before = remembered;
      remembered = null;
      const same = before?.filter === JSON.stringify(this._filter);
      this._load().then(() => same && this._restore(before));
    } else if (back) {
      if (this._failed) this._load();
      else this._lookForNew();
    }
    if (this._viewer) this._viewer.hass = hass;
    this._part("menu").hidden = !this._narrow && hass.dockedSidebar !== "always_hidden";
    this._showStatus();
  }

  set narrow(value) {
    this._narrow = value;
    if (this._root) this._part("menu").hidden = !value;
  }

  set route(value) {}
  set panel(value) {}

  _part(name) {
    return this._root.querySelector(`[data-part="${name}"]`);
  }

  _build() {
    this._root = this.attachShadow({ mode: "open" });
    const pill = (name, symbol, control) =>
      `<label class="pill" data-part="${name}-pill">${icon(symbol)}
        <span data-part="${name}-text"></span>${control}</label>`;
    this._root.innerHTML = `<style>${BASE_STYLE}${STYLE}</style>
      <div class="bar">
        <button class="round" data-part="menu" aria-label="Menu">${icon("menu")}</button>
        <h1>Trail cameras</h1>
        <button class="text" data-part="select">Select</button>
      </div>
      <div class="bar selecting" data-part="selecting" hidden>
        <button class="round" data-part="cancel" aria-label="Cancel">${icon("close")}</button>
        <h1 data-part="chosen" role="status"></h1>
        <button class="text" data-part="all"></button>
        <button class="text main" data-part="download">${icon("save")}<span>Download</span></button>
      </div>
      <div class="scroll" data-part="scroll">
        <div class="filters">
          ${pill("what", "paw", `<select aria-label="What to show"></select>${icon("down")}`)}
          <button class="pill" data-part="videos" aria-pressed="false">${icon("video")}<span>Videos</span></button>
          ${pill("camera", "camera", `<select aria-label="Camera"></select>${icon("down")}`)}
          <button class="pill" data-part="days-pill">${icon("date")}<span data-part="days-text"></span></button>
        </div>
        <div class="status" data-part="status" role="status" hidden>
          <span data-part="status-text"></span><button class="text" data-part="status-act"></button></div>
        <div class="soft total"><span data-part="total" role="status"></span>
          <button class="text" data-part="clear">Clear filters</button></div>
        <div data-part="days"></div>
        <div class="empty" data-part="empty" hidden></div>
        <div class="soft end" data-part="end"></div>
        <div class="older" data-part="older" hidden><span>There are no older ones in the archive.</span>
          <button class="text">Look for older photos in Reveal</button></div>
      </div>`;
    const camera = this._part("camera-pill").querySelector("select");
    const what = this._part("what-pill").querySelector("select");
    camera.addEventListener("change", () => this._set({ camera: camera.value }));
    what.addEventListener("change", () => this._set({ what: what.value }));
    this._part("days-pill").addEventListener("click", () => this._askDays());
    this._part("videos").addEventListener("click", () => this._set({ videos: !this._filter.videos }));
    this._part("clear").addEventListener("click", () => this._set(FILTERS));
    this._part("menu").addEventListener("click", () =>
      this.dispatchEvent(new CustomEvent("hass-toggle-menu", { bubbles: true, composed: true })),
    );
    this._part("select").addEventListener("click", () => this._select(true));
    this._part("cancel").addEventListener("click", () => this._select(false));
    this._part("all").addEventListener("click", () => this._chooseAll());
    this._part("download").addEventListener("click", () => this._askDownload());
    // Once it is taken off the page, nothing can tell this any more.
    const scroll = this._part("scroll");
    scroll.addEventListener("scroll", () => (this._top = scroll.scrollTop), { passive: true });
    this._part("days").addEventListener("click", (ev) => this._onTap(ev));
    this._part("status-act").addEventListener("click", () => this._press(this._statusAct));
    this._part("older")
      .querySelector("button")
      .addEventListener("click", () => this._press("older"));
    this._setUpLongPress();
    new IntersectionObserver((entries) => entries[0].isIntersecting && this._more(), {
      root: this._part("scroll"),
      rootMargin: "800px",
    }).observe(this._part("end"));
    this.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && this._selecting) this._select(false);
    });
  }

  // ---------------------------------------------------------------- filters

  /** The filter is part of the address, so that going back keeps it. */
  _readAddress() {
    const params = new URLSearchParams(window.location.search);
    for (const key of ["camera", "what"]) {
      if (params.get(key)) this._filter[key] = params.get(key);
    }
    for (const key of ["since", "until"]) {
      if (/^\d{4}-\d\d-\d\d$/.test(params.get(key))) this._filter[key] = params.get(key);
    }
    this._filter.videos = params.get("videos") === "1";
  }

  _writeAddress() {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(this._filter)) {
      if (value !== FILTERS[key]) params.set(key, value === true ? "1" : value);
    }
    const query = params.toString();
    window.history.replaceState(window.history.state, "", `/trailwatch${query ? `?${query}` : ""}`);
  }

  _set(change) {
    this._filter = { ...this._filter, ...change };
    this._writeAddress();
    this._showChoice();
    this._part("scroll").scrollTop = 0;
    this._day = null;
    if (this._everything) this._select(true); // It meant everything of the old filter.
    this._load();
  }

  _query() {
    const { camera, what, videos, since, until } = this._filter;
    return { camera: camera || null, what, videos, since: since || null, until: until || null };
  }

  /** What the filters are set to; known before the photos are. */
  _showChoice() {
    const { camera, what, videos, since, until } = this._filter;
    setText(this._part("what-text"), GROUPS[what] || pretty(what));
    setText(this._part("camera-text"), camera ? this._cameraName(camera) : "All cameras");
    const days = periodText(this._hass, since, until);
    setText(this._part("days-text"), days);
    this._part("days-pill").setAttribute("aria-label", `Days: ${days}`);
    this._part("videos").setAttribute("aria-pressed", String(videos));
    for (const [name, active] of [
      ["camera-pill", camera],
      ["what-pill", what !== "sightings"],
      ["days-pill", since || until],
      ["videos", videos],
    ]) {
      this._part(name).classList.toggle("active", Boolean(active));
    }
    this._part("clear").hidden = JSON.stringify(this._filter) === JSON.stringify(FILTERS);
  }

  /** What can be chosen, with the number of photos. */
  _showFilters() {
    const { camera, what } = this._filter;
    const { labels, groups, cameras } = this._counts;
    const option = (value, text, count) =>
      `<option value="${esc(value)}">${esc(text)}${count === undefined ? "" : ` (${count})`}</option>`;
    const cameraSelect = this._part("camera-pill").querySelector("select");
    cameraSelect.innerHTML =
      option("", "All cameras") +
      Object.entries(this._titles)
        .concat(
          Object.keys(cameras)
            .filter((key) => !(key in this._titles))
            .map((key) => [key, key.replaceAll("_", " ")]),
        )
        .map(([key, title]) => option(key, title, cameras[key] || 0))
        .join("");
    cameraSelect.value = camera;
    this._part("camera-pill").hidden = cameraSelect.options.length < 3 && !camera;

    const whatSelect = this._part("what-pill").querySelector("select");
    const animals = Object.entries(labels).sort((a, b) => b[1] - a[1]);
    if (!(what in GROUPS) && !(what in labels)) animals.push([what, 0]);
    whatSelect.innerHTML =
      option("sightings", GROUPS.sightings, groups.sightings) +
      `<optgroup label="Animals">${animals.map(([l, n]) => option(l, pretty(l), n)).join("")}</optgroup>
       <optgroup label="Other">${Object.keys(GROUPS)
         .slice(1)
         .map((group) => option(group, GROUPS[group], groups[group]))
         .join("")}</optgroup>`;
    whatSelect.value = what;
    this._showChoice(); // The name of the camera is known now.
  }

  _askDays() {
    const { since, until } = this._filter;
    const periods = [
      ["Today", dayAgo(0)],
      ["Last 7 days", dayAgo(6)],
      ["Last 30 days", dayAgo(29)],
      ["Any day", ""],
    ];
    const field = (name, value) =>
      `<label>${name}<input type="date" value="${value}" max="${dayAgo(0)}"></label>`;
    const ask = this._dialog(`<h2>Which days?</h2>
      <div class="chips">${periods.map(([text]) => `<button class="chip">${text}</button>`).join("")}</div>
      <div class="range">${field("From", since)}${field("To", until)}</div>
      <div class="answers"><button class="text">Cancel</button><button class="text">Show</button></div>`);
    const show = (first, last) => {
      ask.close();
      const swap = first && last && first > last;
      this._set(swap ? { since: last, until: first } : { since: first, until: last });
    };
    ask.querySelectorAll(".chip").forEach((chip, i) => {
      chip.addEventListener("click", () => show(periods[i][1], ""));
    });
    const [from, to] = ask.querySelectorAll("input");
    const [cancel, done] = ask.querySelectorAll(".answers button");
    cancel.addEventListener("click", () => ask.close());
    done.addEventListener("click", () => show(from.value, to.value));
  }

  _cameraName(folder) {
    return this._titles[folder] || folder.replaceAll("_", " ");
  }

  // ----------------------------------------------------------------- status

  /** One line about what is going on, or what could be done. */
  _showStatus() {
    const state = (name) => this._hass.states[this._ids[name]];
    const model = state("model");
    const work = state("processing");
    const found = work?.attributes.older_photos;
    const progress = model?.attributes.download_progress;
    let text = "";
    let act = "";
    let label = "";
    if (model?.state === "failed") {
      const problem = (model.attributes.problem || "unknown problem").replace(/\.$/, "");
      text = `The wildlife model does not work yet: ${problem}. Trailwatch tries again by itself.`;
    } else if (["starting", "downloading", "preparing"].includes(model?.state)) {
      const step = { downloading: `downloading, ${progress ?? 0} %`, preparing: "nearly done" };
      text = `The wildlife model is being set up (${step[model.state] || "starting"}). New photos are sorted after that.`;
    } else if (work && !["idle", "unavailable", "unknown"].includes(work.state)) {
      const { processed, total } = work.attributes;
      text = `Sorting photos: ${processed.toLocaleString()} of ${total.toLocaleString()}`;
      [act, label] = ["stop", "Stop"];
    } else if (typeof found === "number") {
      text = `Fetching older photos from Reveal: ${found.toLocaleString()} so far`;
    } else if (this._sortable && amount(this._sortable)) {
      const one = this._sortable.photos + this._sortable.videos === 1;
      text = `${amount(this._sortable)} ${one ? "is" : "are"} not sorted yet.`;
      [act, label] = ["sort", "Sort now"];
    }
    this._part("status").hidden = !text;
    setText(this._part("status-text"), text);
    this._statusAct = act;
    this._part("status-act").hidden = !act || !this._ids[act];
    setText(this._part("status-act"), label);
    this._part("older").hidden = !this._older || Boolean(this._after) || !this._total;
    // Show the result once it is done.
    const busy = Boolean(act === "stop" || typeof found === "number");
    if (this._wasBusy && !busy) this._lookForNew(true);
    this._wasBusy = busy;
  }

  async _press(name) {
    try {
      await this._hass.callService("button", "press", { entity_id: this._ids[name] });
      if (name === "sort") this._sortable = null;
      if (name === "older") this._older = false;
      this._showStatus();
    } catch (err) {
      setText(this._part("status-text"), messageOf(err));
      this._part("status").hidden = false;
    }
  }

  // ---------------------------------------------------------------- listing

  async _load() {
    const run = (this._run = {});
    this._loading = true;
    this._failed = false;
    try {
      const result = await this._hass.callWS({ type: `${PLATFORM}/gallery`, ...this._query() });
      if (run !== this._run) return;
      if (this._viewer) {
        this._stale = true; // It counts by the list that is there.
        return;
      }
      this._counts = result.counts;
      this._titles = result.titles;
      this._sortable = result.sortable;
      this._older = result.older || false;
      this._items = [];
      this._builtOn = dayAgo(0);
      this._part("days").innerHTML = "";
      this._add(result);
      this._showFilters();
      this._showEmpty();
      this._showStatus();
    } catch (err) {
      if (run !== this._run) return;
      this._failed = true; // Tried again when the connection is back.
      this._items = [];
      this._part("days").innerHTML = "";
      this._add({ items: [], after: null, total: 0 });
      this._part("empty").hidden = false;
      this._part("empty").innerHTML = `<p>${esc(messageOf(err))}</p><button class="text">Try again</button>`;
      this._part("empty").querySelector("button").addEventListener("click", () => this._load());
    } finally {
      if (run === this._run) this._loading = false;
    }
    this._fill();
  }

  /** Load on while the end of the list is in sight, or for a whole day. */
  _fill() {
    if (!this._after || !this.isConnected) return;
    const { top } = this._part("end").getBoundingClientRect();
    if (this._day || top < window.innerHeight + 800) this._more();
  }

  async _more() {
    if (this._loading || !this._after) return;
    const run = this._run;
    this._loading = true;
    try {
      const result = await this._hass.callWS({
        type: `${PLATFORM}/gallery`,
        ...this._query(),
        after: this._after,
      });
      if (run !== this._run) return;
      this._add(result);
      this._viewer?.grow(this._items, this._total);
      this._showStatus();
    } catch {
      setTimeout(() => run === this._run && this._more(), 3000);
      return;
    } finally {
      if (run === this._run) this._loading = false;
    }
    this._fill();
  }

  /** New photos appear by themselves while the page shows the top. */
  async _lookForNew(always = false) {
    if (!this._hass || this._loading || this._selecting || this._viewer) return;
    if (document.visibilityState !== "visible" || this._part("scroll").scrollTop > 200) return;
    if (this._builtOn !== dayAgo(0)) always = true; // "Today" is another day by now.
    try {
      const result = await this._hass.callWS({
        type: `${PLATFORM}/gallery`,
        ...this._query(),
        limit: 1,
      });
      const [newest] = result.items;
      const same = result.total === this._total && newest?.file === this._items[0]?.file;
      if (always || !same) this._load();
    } catch {
      // Next time.
    }
  }

  _add({ items, after, total }) {
    this._after = after;
    this._total = total;
    setText(this._part("end"), after ? "Loading…" : "");
    const { videos } = this._filter;
    setText(this._part("total"), total ? plural(total, videos ? "video" : "photo") : "");
    const days = this._part("days");
    for (const item of items) {
      const index = this._items.push({ ...item, camera_name: this._cameraName(item.camera) }) - 1;
      const day = item.taken?.slice(0, 10) || "";
      let section = days.lastElementChild;
      if (section?.dataset.day !== day) {
        section = document.createElement("section");
        section.dataset.day = day;
        section.innerHTML = `<div class="day"><h2>${esc(dayText(this._hass, item.taken))}</h2>
          <button class="text" data-day>Select day</button></div><div class="grid"></div>`;
        days.append(section);
      }
      const tile = this._tile(index);
      section.lastElementChild.append(tile);
      if (section === this._day) this._choose(tile, this._dayOn);
      else if (this._selecting) this._mark(tile);
    }
    if (!after || this._day !== days.lastElementChild) this._day = null;
    if (this._selecting) this._showSelection();
  }

  _tile(index) {
    const item = this._items[index];
    const tile = document.createElement("button");
    tile.className = "tile";
    tile.dataset.index = index;
    const several = Object.keys(this._titles).length > 1 && !this._filter.camera;
    const time = timeText(this._hass, item.taken);
    tile.setAttribute(
      "aria-label",
      [item.category, item.camera_name, time, item.video ? "with video" : ""].filter(Boolean).join(", "),
    );
    tile.innerHTML = `<img loading="lazy" decoding="async" alt="" src="${esc(item.thumbnail)}">
      <span class="tick">${icon("check")}</span>
      ${item.video ? PLAY_MARK : ""}
      <span class="caption"><b>${esc(item.category)}</b>
        <span>${esc([time, several ? item.camera_name : ""].filter(Boolean).join(" · "))}</span></span>`;
    const image = tile.querySelector("img");
    let tries = 0;
    image.addEventListener("error", () => {
      // Without reception for a moment, for example.
      tries += 1;
      if (tries > 3) image.remove();
      else setTimeout(() => (image.src = item.thumbnail), 3000 * tries);
    });
    return tile;
  }

  _showEmpty() {
    const empty = this._part("empty");
    empty.hidden = this._total > 0;
    if (this._total) return;
    const everything = this._counts.groups.everything;
    const filtered = !this._part("clear").hidden;
    empty.innerHTML = `${icon("paw")}<p>${
      filtered
        ? "Nothing matches these filters."
        : everything
          ? "No sightings yet. There are only photos without an animal, or not sorted yet."
          : "No photos yet. New ones appear here by themselves."
    }</p>${filtered || everything ? `<button class="text">Show everything</button>` : ""}`;
    empty
      .querySelector("button")
      ?.addEventListener("click", () => this._set({ ...FILTERS, what: "everything" }));
  }

  // ----------------------------------------------------------------- viewer

  _onTap(ev) {
    if (this._pressed) return; // The end of a long press.
    const day = ev.target.closest("[data-day]");
    if (day?.tagName === "BUTTON") {
      this._chooseDay(day.closest("section"));
      return;
    }
    const tile = ev.target.closest(".tile");
    if (!tile) return;
    if (this._selecting) {
      this._choose(tile, !this._isChosen(this._items[tile.dataset.index]));
      this._showSelection();
    } else {
      this._openViewer(Number(tile.dataset.index));
    }
  }

  _openViewer(index) {
    this._viewer = document.createElement("trailwatch-viewer");
    this._viewer.addEventListener("viewer-close", () => this._closeViewer(true));
    this._viewer.addEventListener("viewer-shown", ({ detail }) => {
      // Load the next page in time, and show the same place when it is closed.
      if (detail.index > this._items.length - 5) this._more();
      this._tileAt(detail.index)?.scrollIntoView({ block: "nearest" });
      this._lastIndex = detail.index;
    });
    this._viewer.addEventListener("viewer-moved", ({ detail }) => {
      const caption = this._tileAt(detail.index)?.querySelector(".caption b");
      if (caption) setText(caption, detail.category);
      this._stale = true;
    });
    this._viewer.addEventListener("viewer-video", ({ detail }) => {
      this._tileAt(detail.index)?.insertAdjacentHTML("beforeend", PLAY_MARK);
    });
    this._viewer.hass = this._hass;
    this._root.append(this._viewer);
    window.history.pushState({ trailwatch: true }, "");
    this._viewer.show(this._items, index, this._total);
    this._viewer.focus();
  }

  _closeViewer(goBack) {
    if (!this._viewer) return;
    this._viewer.remove();
    this._viewer = null;
    if (goBack && window.history.state?.trailwatch) this._stepBack();
    this._tileAt(this._lastIndex)?.focus({ preventScroll: true });
    if (this._stale) {
      this._stale = false;
      if (this._part("scroll").scrollTop < 200) this._load();
    }
  }

  _tileAt(index) {
    return this._root.querySelector(`.tile[data-index="${index}"]`);
  }

  /** The back button closes what is open instead of leaving the page: the viewer, a
      question, and selecting each have an entry in the history. */
  _goneBack() {
    if (window.location.pathname !== "/trailwatch") return;
    const dialog = this._root?.querySelector("dialog[open]");
    if (this._ownSteps) {
      this._ownSteps -= 1;
    } else if (this._viewer) {
      this._closeViewer(false);
    } else if (dialog) {
      dialog.wentBack = true;
      dialog.close();
    } else if (this._selecting) {
      this._select(false, false);
    }
    this._writeAddress(); // The filters may have been changed meanwhile.
  }

  /** Something was closed by its own button: its entry in the history goes, too. */
  _stepBack() {
    this._ownSteps += 1;
    window.history.back();
  }

  // -------------------------------------------------------------- selecting

  _setUpLongPress() {
    const days = this._part("days");
    let timer;
    let start;
    const stop = () => clearTimeout(timer);
    days.addEventListener("pointerdown", (ev) => {
      const tile = ev.target.closest(".tile");
      this._pressed = false;
      if (!tile || ev.pointerType === "mouse" || this._selecting) return;
      start = ev;
      timer = setTimeout(() => {
        this._pressed = true;
        navigator.vibrate?.(10);
        this._select(true);
        this._choose(tile, true);
        this._showSelection();
      }, 450);
    });
    for (const name of ["pointerup", "pointercancel"]) days.addEventListener(name, stop);
    days.addEventListener("pointermove", (ev) => {
      // No finger is perfectly still.
      if (start && Math.hypot(ev.clientX - start.clientX, ev.clientY - start.clientY) > 10) stop();
    });
    days.addEventListener("contextmenu", (ev) => this._selecting && ev.preventDefault());
    // The click that follows a long press comes before this.
    days.addEventListener("pointerup", () => setTimeout(() => (this._pressed = false), 50));
  }

  _select(on, goBack = true) {
    if (on && !this._selecting) window.history.pushState({ trailwatch: true }, "");
    if (!on && this._selecting && goBack && window.history.state?.trailwatch) this._stepBack();
    this._selecting = on;
    this._everything = false;
    this._day = null;
    this._selected.clear();
    this._root.querySelectorAll(".tile").forEach((tile) => this._mark(tile));
    this.toggleAttribute("selecting", on);
    this._part("selecting").hidden = !on;
    this._showSelection();
  }

  /** By file, so that the choice outlives a change of the filters. */
  _isChosen({ camera, file }) {
    return this._selected.has(`${camera}/${file}`) !== this._everything;
  }

  _mark(tile) {
    const on = this._isChosen(this._items[tile.dataset.index]);
    tile.classList.toggle("chosen", on);
    if (this._selecting) tile.setAttribute("aria-pressed", String(on));
    else tile.removeAttribute("aria-pressed");
  }

  _choose(tile, on) {
    const item = this._items[tile.dataset.index];
    if (this._isChosen(item) !== on) {
      const key = `${item.camera}/${item.file}`;
      if (!this._selected.delete(key)) this._selected.set(key, [item.camera, item.file]);
    }
    this._mark(tile);
  }

  /** A whole day, also what of it is not loaded yet. */
  _chooseDay(section) {
    const tiles = [...section.querySelectorAll(".tile")];
    if (!this._selecting) this._select(true);
    const on = tiles.some((tile) => !this._isChosen(this._items[tile.dataset.index]));
    tiles.forEach((tile) => this._choose(tile, on));
    if (this._after && section === this._part("days").lastElementChild) {
      this._day = section;
      this._dayOn = on;
      this._more();
    }
    this._showSelection();
  }

  /** Everything the filter shows, also what is not loaded yet, or nothing. */
  _chooseAll() {
    this._day = null;
    this._everything = !this._everything || this._selected.size > 0;
    this._selected.clear();
    this._root.querySelectorAll(".tile").forEach((tile) => this._mark(tile));
    this._showSelection();
  }

  _showSelection() {
    const { size } = this._selected;
    const count = this._everything ? this._total - size : size;
    const text = count ? `${count.toLocaleString()} selected` : "Select photos";
    setText(this._part("chosen"), this._day ? "Loading the day…" : text);
    setText(this._part("all"), this._everything && !size ? "None" : "All");
    this._part("download").disabled = !count || Boolean(this._day);
  }

  // ------------------------------------------------------------ downloading

  _dialog(html) {
    const dialog = document.createElement("dialog");
    dialog.className = "ask";
    dialog.innerHTML = html;
    window.history.pushState({ trailwatch: true }, "");
    dialog.addEventListener("close", () => {
      dialog.remove();
      if (!dialog.wentBack) this._stepBack();
    });
    // Escape closes only the question.
    dialog.addEventListener("keydown", (ev) => ev.stopPropagation());
    this._root.append(dialog);
    dialog.showModal();
    return dialog;
  }

  /** What was chosen, for the server. */
  _wanted() {
    const chosen = [...this._selected.values()];
    if (!this._everything) return { items: chosen };
    const items = this._items.filter((item) => this._isChosen(item));
    if (this._after || items.length > SHARE_FILES) return { filter: this._query(), except: chosen };
    // Few enough for a phone's share sheet, which takes single files.
    return { items: items.map(({ camera, file }) => [camera, file]) };
  }

  async _askDownload() {
    const what = this._wanted();
    let count;
    try {
      count = await this._hass.callWS({ type: `${PLATFORM}/download`, ...what, dry_run: true });
    } catch (err) {
      const problem = this._dialog(
        `<p>${esc(messageOf(err))}</p><div class="answers"><button class="text">Close</button></div>`,
      );
      problem.querySelector("button").addEventListener("click", () => problem.close());
      return;
    }
    const { photos, videos } = count;
    const several = photos + videos > 1 && !this._shareable(what, count);
    const choices = [];
    if (photos && videos) choices.push(["both", "Photos and videos", true, true]);
    if (photos) choices.push(["photos", plural(photos, "photo"), true, false]);
    if (videos) choices.push(["videos", plural(videos, "video"), false, true]);
    const ask = this._dialog(`<h2>Download</h2>
      <p class="soft">${esc(amount({ photos, videos }))},
        about ${megabytes(count.bytes)}.${several ? " Several files arrive as one zip file." : ""}</p>
      <div class="choices">${choices
        .map(([key, text], i) => `<button class="${i ? "" : "main"}" data-key="${key}">${esc(text)}</button>`)
        .join("")}</div>
      <p class="soft" role="status"></p>
      <div class="answers"><button class="text" data-key="">Cancel</button></div>`);
    ask.querySelectorAll("button").forEach((button) => {
      button.addEventListener("click", async () => {
        const choice = choices.find(([key]) => key === button.dataset.key);
        if (!choice) {
          ask.close();
          return;
        }
        ask.querySelectorAll(".choices button").forEach((b) => (b.disabled = true));
        const status = ask.querySelector("[role=status]");
        setText(status, "Preparing…");
        try {
          await this._download(what, choice[2], choice[3], ask);
          if (!ask.open) return; // Cancelled meanwhile.
          ask.close();
          this._select(false);
        } catch (err) {
          setText(status, messageOf(err));
          ask.querySelectorAll(".choices button").forEach((b) => (b.disabled = false));
        }
      });
    });
  }

  async _download(what, photos, videos, ask) {
    const result = await this._hass.callWS({
      type: `${PLATFORM}/download`,
      ...what,
      photos,
      videos,
    });
    const count = result.photos + result.videos;
    if (what.items && count === 1) {
      await shareOrSave((await this._fetchAll(what.items, photos, videos))[0], "Trail cameras");
      return;
    }
    if (this._shareable(what, result)) {
      // Straight into the phone's photo library instead of a zip file.
      const status = ask.querySelector("[role=status]");
      const loaded = (n) => setText(status, `Loading ${n} of ${count}…`);
      const files = await this._fetchAll(what.items, photos, videos, loaded);
      if (!ask.open || (await share(files, "Trail cameras"))) return;
      // It only opens right after a tap, and that was too long ago.
      await this._tap(ask, "Share or save");
      if (await share(files, "Trail cameras")) return;
    }
    if (ask.open) download(result.url, result.name);
  }

  /** Whether files can go to a phone's share sheet together. */
  _shareable(what, { photos, videos, bytes }) {
    const few = photos + videos <= SHARE_FILES && bytes <= SHARE_BYTES;
    return Boolean(what.items) && few && canShareFiles();
  }

  /** Wait for a tap on a new button in place of the choices. */
  _tap(ask, text) {
    setText(ask.querySelector("[role=status]"), "");
    const choices = ask.querySelector(".choices");
    choices.innerHTML = `<button class="main">${text}</button>`;
    return new Promise((done) => choices.firstElementChild.addEventListener("click", done));
  }

  async _fetchAll(items, photos, videos, loaded) {
    const files = [];
    let done = 0;
    const get = async (url, name) => {
      const file = await fetchFile(url, name);
      loaded?.(++done);
      return file;
    };
    const load = async ([camera, file]) => {
      const photo = await this._hass.callWS({ type: `${PLATFORM}/photo`, camera, file });
      const name = photo.download_name;
      return Promise.all([
        photos && photo.photo_url && get(photo.photo_url, `${name}.jpg`),
        videos && photo.video_url && get(photo.video_url, `${name}.mp4`),
      ]);
    };
    for (let i = 0; i < items.length; i += 4) {
      files.push(...(await Promise.all(items.slice(i, i + 4).map(load))).flat());
    }
    return files.filter(Boolean);
  }
}

const STYLE = `
  :host { ${THEME} display: flex; flex-direction: column; height: 100vh; height: 100dvh;
    background: var(--primary-background-color); color: var(--primary-text-color);
    font-family: var(--ha-font-family-body, Roboto, system-ui, sans-serif); position: relative; }
  h1, h2, p { margin: 0; font-weight: 500; }
  .soft { color: var(--tw-soft); font-weight: 400; }
  .bar { display: flex; align-items: center; gap: 8px; box-sizing: border-box; flex: none;
    height: calc(var(--header-height, 56px) + var(--tw-top));
    padding: var(--tw-top) calc(12px + var(--tw-right)) 0 calc(12px + var(--tw-left));
    background: var(--app-header-background-color, var(--primary-color));
    color: var(--app-header-text-color, var(--text-primary-color, #fff));
    border-bottom: var(--app-header-border-bottom, none); }
  .bar h1 { flex: 1; font-size: 20px; font-weight: 400; padding-left: 4px; white-space: nowrap;
    overflow: hidden; text-overflow: ellipsis; }
  :host([selecting]) .bar:not(.selecting) { display: none; }
  .round { width: 44px; height: 44px; border: none; border-radius: 50%; background: none;
    display: flex; align-items: center; justify-content: center; flex: none; padding: 0; }
  .text { border: none; background: none; min-height: 40px; padding: 0 12px; border-radius: 20px;
    color: var(--primary-color); font-weight: 500; display: inline-flex; align-items: center;
    gap: 6px; }
  .bar .text { color: inherit; }
  .bar .text.main { background: var(--primary-color); color: var(--text-primary-color, #fff); }
  .text:hover { background: rgba(127, 127, 127, 0.15); }
  /* Next to a docked sidebar there is nothing to keep clear of on the left. */
  :host { --tw-left: var(--safe-area-content-inset-left, var(--safe-area-inset-left, 0px)); }
  .scroll { flex: 1; overflow-y: auto; --side: 16px; padding: 0 calc(var(--side) + var(--tw-right))
    max(24px, var(--tw-bottom)) calc(var(--side) + var(--tw-left)); }
  .filters { display: flex; flex-wrap: wrap; gap: 8px; padding: 16px 0 8px; max-width: 1600px;
    margin: 0 auto; }
  .pill { position: relative; display: inline-flex; align-items: center; gap: 6px; height: 40px;
    padding: 0 12px; border-radius: 20px; border: 1px solid var(--tw-line);
    background: var(--tw-chip); font-weight: 500; box-sizing: border-box; cursor: pointer; }
  .pill > svg { width: 20px; height: 20px; opacity: 0.8; }
  .pill select { position: absolute; inset: 0; width: 100%; height: 100%; opacity: 0;
    cursor: pointer; font-size: 16px; }
  .pill:hover { border-color: var(--primary-color); }
  .pill:focus-within { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  .pill.active { border-color: var(--primary-color); color: var(--primary-color);
    background: color-mix(in srgb, var(--primary-color) 12%, var(--tw-chip)); }
  .total, .status, .older, section, .empty { max-width: 1600px; margin: 0 auto; }
  .status { display: flex; align-items: center; gap: 8px; min-height: 48px; margin-bottom: 8px;
    padding: 0 4px 0 16px; border-radius: 12px; background: var(--tw-chip);
    border: 1px solid var(--tw-line); box-sizing: border-box; line-height: 1.35; }
  .status span { flex: 1; padding: 8px 0; }
  .status .text { flex: none; }
  .end { text-align: center; padding: 16px 0; min-height: 20px; }
  .older { text-align: center; color: var(--tw-soft); padding: 0 16px 16px; }
  .older span { display: block; margin-bottom: 4px; }
  .total { font-size: 14px; min-height: 24px; display: flex; align-items: center; gap: 4px; }
  .total .text { min-height: 24px; font-size: 14px; }
  .day { position: sticky; top: 0; z-index: 2; display: flex; align-items: center; gap: 8px;
    background: var(--primary-background-color); padding: 12px 0 8px; min-height: 40px; }
  .day h2 { font-size: 16px; flex: 1; }
  .day .text { opacity: 0; font-size: 14px; }
  :host([selecting]) .day .text, .day:hover .text, .day .text:focus-visible { opacity: 1; }
  @media (hover: none) { .day .text { opacity: 1; } }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 8px; }
  .tile { position: relative; aspect-ratio: 16 / 9; border: none; padding: 0; overflow: hidden;
    border-radius: 12px; background: var(--secondary-background-color); text-align: left;
    user-select: none; -webkit-user-select: none; -webkit-touch-callout: none; }
  .tile img { width: 100%; height: 100%; object-fit: cover; display: block;
    transition: transform 0.2s; }
  .tile:hover img { transform: scale(1.03); }
  .caption { position: absolute; inset: auto 0 0 0; padding: 24px 10px 8px; color: #fff;
    background: linear-gradient(transparent, rgba(0, 0, 0, 0.75)); font-size: 13px;
    line-height: 1.3; display: flex; justify-content: space-between; align-items: baseline;
    gap: 8px; }
  .caption b { font-size: 14px; font-weight: 500; }
  .caption > * { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .caption span { flex: none; max-width: 65%; }
  .clip { position: absolute; right: 8px; top: 8px; width: 28px; height: 28px; border-radius: 50%;
    background: rgba(0, 0, 0, 0.6); color: #fff; display: flex; align-items: center;
    justify-content: center; }
  .clip svg { width: 18px; height: 18px; }
  .tick { position: absolute; left: 8px; top: 8px; width: 26px; height: 26px; border-radius: 50%;
    border: 2px solid #fff; box-sizing: border-box; background: rgba(0, 0, 0, 0.35); color: #fff;
    display: none; align-items: center; justify-content: center; }
  .tick svg { width: 16px; height: 16px; visibility: hidden; }
  :host([selecting]) .tick { display: flex; }
  .tile.chosen { outline: 3px solid var(--primary-color); outline-offset: -3px; }
  .tile.chosen img { opacity: 0.75; }
  .tile.chosen .tick { background: var(--primary-color); }
  .tile.chosen .tick svg { visibility: visible; }
  .empty { text-align: center; padding: 15vh 24px; color: var(--tw-soft); }
  .empty svg { width: 56px; height: 56px; margin: 0 auto 16px; opacity: 0.4; }
  .empty p { font-weight: 400; margin-bottom: 12px; }
  trailwatch-viewer { position: fixed; inset: 0; z-index: 10; height: auto; }
  .ask { border: none; border-radius: 24px; padding: 24px; width: min(400px, calc(100vw - 32px));
    box-sizing: border-box; background: var(--card-background-color, #fff);
    color: var(--primary-text-color); }
  .ask::backdrop { background: rgba(0, 0, 0, 0.5); }
  .ask h2 { font-size: 20px; margin-bottom: 8px; }
  .choices { display: grid; gap: 8px; margin: 16px 0; }
  .choices button { min-height: 48px; border-radius: 24px; border: 1px solid var(--tw-line);
    background: none; font-weight: 500; }
  .choices .main { background: var(--primary-color); border-color: var(--primary-color);
    color: var(--text-primary-color, #fff); }
  .answers { display: flex; justify-content: flex-end; }
  .ask .chips { margin: 16px 0; }
  .range { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-bottom: 16px; }
  .range label { display: grid; gap: 4px; font-size: 14px; color: var(--tw-soft); }
  .range input { height: 44px; min-width: 0; width: 100%; box-sizing: border-box; padding: 0 10px;
    border: 1px solid var(--tw-line); border-radius: 12px; background: none; font-size: 16px;
    color: var(--primary-text-color); }
  @media (max-width: 600px) {
    .scroll { --side: 8px; }
    .filters { gap: 6px; padding: 12px 0 8px; }
    .pill { padding: 0 10px; gap: 5px; }
    /* All filters fit in one row; a filter in use says what it is set to. */
    [data-part="camera-pill"]:not(.active) span, [data-part="days-pill"]:not(.active) span {
      display: none; }
    .total, .day { padding-left: 4px; padding-right: 4px; }
    .grid { grid-template-columns: repeat(2, 1fr); gap: 4px; }
    .tile { border-radius: 8px; }
    .caption { flex-direction: column; gap: 0; padding: 20px 8px 6px; font-size: 12px; }
    .caption span { max-width: 100%; }
  }
`;

if (!customElements.get("trailwatch-gallery")) {
  customElements.define("trailwatch-gallery", TrailwatchGallery);
}

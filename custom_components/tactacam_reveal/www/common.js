/* Shared by the gallery, the photo viewer and the review card. */

export const PLATFORM = "tactacam_reveal";

// Material Design Icons (pictogrammers.com, Apache License 2.0).
const ICONS = {
  ask: "M9 4L11.5 9.5L17 12L11.5 14.5L9 20L6.5 14.5L1 12L6.5 9.5L9 4M9 8.83L8 11L5.83 12L8 13L9 15.17L10 13L12.17 12L10 11L9 8.83M19 9L17.74 6.26L15 5L17.74 3.75L19 1L20.25 3.75L23 5L20.25 6.26L19 9M19 23L17.74 20.26L15 19L17.74 17.75L19 15L20.25 17.75L23 19L20.25 20.26L19 23Z",
  camera: "M6.03 12.03L8.03 15.5L5.5 18.68L2 12.62L6.03 12.03M17 18V15.29C17.88 14.9 18.5 14.03 18.5 13C18.5 12.43 18.3 11.9 17.97 11.5L19.94 10.35C20.95 9.76 21.3 8.47 20.71 7.46L19.33 5.06C18.74 4.05 17.45 3.7 16.44 4.28L8.31 9C7.36 9.53 7.03 10.75 7.58 11.71L9.08 14.31C9.63 15.26 10.86 15.59 11.81 15.04L13.69 13.96C13.94 14.55 14.41 15.03 15 15.29V18C15 19.1 15.9 20 17 20H22V18H17Z",
  check: "M21,7L9,19L3.5,13.5L4.91,12.09L9,16.17L19.59,5.59L21,7Z",
  close: "M19,6.41L17.59,5L12,10.59L6.41,5L5,6.41L10.59,12L5,17.59L6.41,19L12,13.41L17.59,19L19,17.59L13.41,12L19,6.41Z",
  date: "M12 12H17V17H12V12M19 3H18V1H16V3H8V1H6V3H5C3.9 3 3 3.9 3 5V19C3 20.1 3.9 21 5 21H19C20.1 21 21 20.1 21 19V5C21 3.9 20.1 3 19 3M19 5V7H5V5H19M5 19V9H19V19H5Z",
  down: "M7,10L12,15L17,10H7Z",
  empty: "M22 20.7L3.3 2L2 3.3L3 4.3V19C3 20.1 3.9 21 5 21H19.7L20.7 22L22 20.7M5 19V6.3L12.6 13.9L11.1 15.8L9 13.1L6 17H15.7L17.7 19H5M8.8 5L6.8 3H19C20.1 3 21 3.9 21 5V17.2L19 15.2V5H8.8",
  grid: "M3 11H11V3H3M5 5H9V9H5M13 21H21V13H13M15 15H19V19H15M3 21H11V13H3M5 15H9V19H5M13 3V11H21V3M19 9H15V5H19Z",
  label: "M21.41 11.58L12.41 2.58A2 2 0 0 0 11 2H4A2 2 0 0 0 2 4V11A2 2 0 0 0 2.59 12.42L11.59 21.42A2 2 0 0 0 13 22A2 2 0 0 0 14.41 21.41L21.41 14.41A2 2 0 0 0 22 13A2 2 0 0 0 21.41 11.58M13 20L4 11V4H11L20 13M6.5 5A1.5 1.5 0 1 1 5 6.5A1.5 1.5 0 0 1 6.5 5Z",
  left: "M15.41,16.58L10.83,12L15.41,7.41L14,6L8,12L14,18L15.41,16.58Z",
  menu: "M3,6H21V8H3V6M3,11H21V13H3V11M3,16H21V18H3V16Z",
  paw: "M8.35,3C9.53,2.83 10.78,4.12 11.14,5.9C11.5,7.67 10.85,9.25 9.67,9.43C8.5,9.61 7.24,8.32 6.87,6.54C6.5,4.77 7.17,3.19 8.35,3M15.5,3C16.69,3.19 17.35,4.77 17,6.54C16.62,8.32 15.37,9.61 14.19,9.43C13,9.25 12.35,7.67 12.72,5.9C13.08,4.12 14.33,2.83 15.5,3M3,7.6C4.14,7.11 5.69,8 6.5,9.55C7.26,11.13 7,12.79 5.87,13.28C4.74,13.77 3.2,12.89 2.41,11.32C1.62,9.75 1.9,8.08 3,7.6M21,7.6C22.1,8.08 22.38,9.75 21.59,11.32C20.8,12.89 19.26,13.77 18.13,13.28C17,12.79 16.74,11.13 17.5,9.55C18.31,8 19.86,7.11 21,7.6M19.33,18.38C19.37,19.32 18.65,20.36 17.79,20.75C16,21.57 13.88,19.87 11.89,19.87C9.9,19.87 7.76,21.64 6,20.75C5,20.26 4.31,18.96 4.44,17.88C4.62,16.39 6.41,15.59 7.47,14.5C8.88,13.09 9.88,10.44 11.89,10.44C13.89,10.44 14.95,13.05 16.3,14.5C17.41,15.72 19.26,16.75 19.33,18.38Z",
  photo: "M19,19H5V5H19M19,3H5A2,2 0 0,0 3,5V19A2,2 0 0,0 5,21H19A2,2 0 0,0 21,19V5A2,2 0 0,0 19,3M13.96,12.29L11.21,15.83L9.25,13.47L6.5,17H17.5L13.96,12.29Z",
  play: "M8,5.14V19.14L19,12.14L8,5.14Z",
  reference: "M12,9A3,3 0 0,0 9,12A3,3 0 0,0 12,15A3,3 0 0,0 15,12A3,3 0 0,0 12,9M19,19H15V21H19A2,2 0 0,0 21,19V15H19M19,3H15V5H19V9H21V5A2,2 0 0,0 19,3M5,5H9V3H5A2,2 0 0,0 3,5V9H5M5,15H3V19A2,2 0 0,0 5,21H9V19H5V15Z",
  request: "M15 8V16H5V8H15M16 6H4C3.45 6 3 6.45 3 7V17C3 17.55 3.45 18 4 18H16C16.55 18 17 17.55 17 17V13.5L21 17.5V6.5L17 10.5V7C17 6.45 16.55 6 16 6M13 13H11V15H9V13H7V11H9V9H11V11H13V13Z",
  right: "M8.59,16.58L13.17,12L8.59,7.41L10,6L16,12L10,18L8.59,16.58Z",
  save: "M2 12H4V17H20V12H22V17C22 18.11 21.11 19 20 19H4C2.9 19 2 18.11 2 17V12M12 15L17.55 9.54L16.13 8.13L13 11.25V2H11V11.25L7.88 8.13L6.46 9.55L12 15Z",
  select: "M12 2C6.5 2 2 6.5 2 12S6.5 22 12 22 22 17.5 22 12 17.5 2 12 2M12 20C7.59 20 4 16.41 4 12S7.59 4 12 4 20 7.59 20 12 16.41 20 12 20M16.59 7.58L10 14.17L7.41 11.59L6 13L10 17L18 9L16.59 7.58Z",
  undo: "M12.5,8C9.85,8 7.45,9 5.6,10.6L2,7V16H11L7.38,12.38C8.77,11.22 10.54,10.5 12.5,10.5C16.04,10.5 19.05,12.81 20.1,16L22.47,15.22C21.08,11.03 17.15,8 12.5,8Z",
  video: "M15,8V16H5V8H15M16,6H4A1,1 0 0,0 3,7V17A1,1 0 0,0 4,18H16A1,1 0 0,0 17,17V13.5L21,17.5V6.5L17,10.5V7A1,1 0 0,0 16,6Z",
  wait: "M6,2H18V8H18V8L14,12L18,16V16H18V22H6V16H6V16L10,12L6,8V8H6V2M16,16.5L12,12.5L8,16.5V20H16V16.5M12,11.5L16,7.5V4H8V7.5L12,11.5M10,6H14V6.75L12,8.75L10,6.75V6Z",
};

export function icon(name) {
  return `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${ICONS[name]}"/></svg>`;
}

export function esc(value) {
  return String(value ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );
}

/** A label as shown to people: "mountain_lion" -> "Mountain lion". */
export function pretty(label) {
  const text = label.replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function messageOf(err) {
  if (err === 3) return "There is no connection to Home Assistant right now."; // ERR_CONNECTION_LOST
  return err?.message || err?.error?.message || "Something went wrong. Try again.";
}

export function setText(element, text) {
  if (element.textContent !== text) element.textContent = text;
}

export function plural(count, word) {
  return `${count.toLocaleString()} ${word}${count === 1 ? "" : "s"}`;
}

/** "3 photos and 1 video", or "" for none of both. */
export function amount({ photos, videos }) {
  const parts = [photos && plural(photos, "photo"), videos && plural(videos, "video")];
  return parts.filter(Boolean).join(" and ");
}

/** Entity IDs of the integration by translation key: {name: key} -> {name: id}. */
export function findEntities(hass, keys) {
  const ids = {};
  for (const [entityId, entry] of Object.entries(hass.entities || {})) {
    if (entry.platform !== PLATFORM || !entry.translation_key) continue;
    for (const [name, key] of Object.entries(keys)) {
      if (entry.translation_key === key) ids[name] ??= entityId;
    }
  }
  return ids;
}

// -------------------------------------------------------------------- dates

/** Photo times are the camera's local time and stay as they are. */
export function parseTime(iso) {
  if (!iso) return null;
  const [y, m, d, hour, minute, second] = iso.split(/[^0-9]/).map(Number);
  return new Date(y, m - 1, d, hour || 0, minute || 0, second || 0);
}

export function timeText(hass, iso) {
  const time = parseTime(iso);
  if (!time) return "";
  const format = hass.locale?.time_format;
  const hour12 = format === "12" ? true : format === "24" ? false : undefined;
  return time.toLocaleTimeString(hass.locale?.language, {
    hour: "numeric",
    minute: "2-digit",
    hour12,
  });
}

/** "Today", "Yesterday" or "Saturday, December 26". */
export function dayText(hass, iso, short = false) {
  const time = parseTime(iso);
  if (!time) return "No date";
  const today = new Date();
  const days = Math.round(
    (new Date(today.getFullYear(), today.getMonth(), today.getDate()) -
      new Date(time.getFullYear(), time.getMonth(), time.getDate())) /
      86400000,
  );
  if (days === 0) return "Today";
  if (days === 1) return "Yesterday";
  const options = { weekday: short ? "short" : "long", month: short ? "short" : "long", day: "numeric" };
  if (time.getFullYear() !== today.getFullYear()) options.year = "numeric";
  return time.toLocaleDateString(hass.locale?.language, options);
}

export function whenText(hass, iso) {
  return iso ? `${dayText(hass, iso, true)}, ${timeText(hass, iso)}` : "";
}

// ------------------------------------------------------------------- labels

/** Buttons for every label, and a field for one that is not there yet. */
export class LabelPicker {
  /**
   * `choose(label, photo)` files the photo. When the label was typed, `photo` is
   * what `this.photo` was at the first letter: another one can be shown by now.
   */
  constructor(root, choose) {
    this._choose = choose;
    root.innerHTML = `<div class="chips"></div><div class="new">
      <input type="text" aria-label="Another animal" placeholder="Other, or several: deer, human"
        maxlength="60" autocapitalize="none" autocomplete="off" autocorrect="off"
        spellcheck="false" enterkeyhint="done"><button>Save</button></div>`;
    this._chips = root.querySelector(".chips");
    const input = (this._input = root.querySelector("input"));
    const submit = () => {
      const label = input.value.trim();
      if (label) choose(label, this._typedFor);
    };
    input.addEventListener("input", () => {
      this._typedFor = input.value ? this._typedFor || this.photo : null;
    });
    // Keys typed here are not shortcuts, neither ours nor Home Assistant's.
    input.addEventListener("keydown", (ev) => {
      ev.stopPropagation();
      if (ev.key === "Enter") submit();
    });
    root.querySelector(".new button").addEventListener("click", submit);
  }

  /** Forget what was typed: the photo is sorted, or was left. */
  clear() {
    this._input.value = "";
    this._typedFor = null;
  }

  /**
   * `current` is the category folder that the photo is in now, `guess` what the
   * classifier made of it in its own words.
   */
  update(labels, current = null, guess = "") {
    const key = JSON.stringify([labels, current, guess]);
    if (this._key === key) return;
    this._key = key;
    const active = new Set(current ? [current, ...current.split("-")] : []);
    const words = ` ${guess.toLowerCase().replace(/[^\p{L}]+/gu, " ")} `;
    const root = this._chips.getRootNode();
    const focused = this._chips.contains(root.activeElement);
    const chip = (label, text) => {
      const suggested = words.includes(` ${text.toLowerCase()} `);
      const kind = active.has(label) ? " active" : suggested ? " suggested" : "";
      return `<button class="chip${kind}" data-label="${esc(label)}">${esc(text)}</button>`;
    };
    this._chips.innerHTML =
      chip("falsepositives", "Empty") +
      ["human", ...labels.filter((l) => l !== "human")].map((l) => chip(l, pretty(l))).join("");
    this._chips.querySelectorAll("button").forEach((button) => {
      button.addEventListener("click", () => this._choose(button.dataset.label));
    });
    // The pressed button has just been replaced. Keys go on working, but the space bar
    // must not press the same label for the next photo.
    if (focused) root.host.focus({ preventScroll: true });
  }
}

// ------------------------------------------------------------------- saving

/** Fetch a photo or clip as a file with a readable name. */
export async function fetchFile(url, name) {
  const response = await fetch(url);
  if (!response.ok) throw new Error("The file could not be loaded.");
  const type = name.endsWith(".mp4") ? "video/mp4" : "image/jpeg";
  return new File([await response.blob()], name, { type });
}

/** Hand a link to the browser's or the app's own download. */
export function download(url, name) {
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  // As in Home Assistant's own downloads; an error then does not replace this page.
  if (!url.startsWith("blob:")) link.target = "_blank";
  document.body.appendChild(link);
  link.click();
  link.remove();
}

/** Whether this is a phone whose browser has a share sheet for files. */
export function canShareFiles() {
  const files = [new File(["x"], "x.jpg", { type: "image/jpeg" })];
  return matchMedia("(pointer: coarse)").matches && Boolean(navigator.canShare?.({ files }));
}

/**
 * Open the share sheet, which can also save to the phone. Returns false if the
 * browser refuses, which it does when the last tap was more than seconds ago.
 */
export async function share(files, title) {
  try {
    await navigator.share({ files, title });
  } catch (err) {
    return err.name === "AbortError"; // Closed by the user.
  }
  return true;
}

/**
 * Share or save one file. The Home Assistant app's web view has no Web Share
 * API; there a download opens the phone's own sheet, and elsewhere it saves.
 */
export async function shareOrSave(file, title) {
  if (canShareFiles() && (await share([file], title))) return;
  const url = URL.createObjectURL(file);
  download(url, file.name);
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

// ------------------------------------------------------------------- styles

export const BASE_STYLE = `
  /* What a phone's notch, rounded corners and home bar take away. */
  :host { --tw-top: var(--safe-area-inset-top, env(safe-area-inset-top, 0px));
    --tw-bottom: var(--safe-area-inset-bottom, env(safe-area-inset-bottom, 0px));
    --tw-left: var(--safe-area-inset-left, env(safe-area-inset-left, 0px));
    --tw-right: var(--safe-area-inset-right, env(safe-area-inset-right, 0px)); }
  [hidden] { display: none !important; }
  svg { width: 24px; height: 24px; fill: currentColor; flex: none; display: block; }
  button, select, input { font: inherit; color: inherit; }
  button { cursor: pointer; touch-action: manipulation; -webkit-tap-highlight-color: transparent; }
  button:disabled { cursor: default; opacity: 0.55; }
  :focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  .chips { display: flex; flex-wrap: wrap; gap: 8px; }
  .chip, .new button { min-height: 40px; padding: 0 16px; border-radius: 20px;
    border: 1px solid var(--tw-line); background: var(--tw-chip); font-weight: 500; }
  .chip:hover, .new button:hover { border-color: var(--primary-color); }
  .chip[data-label="falsepositives"] { border-color: var(--primary-color);
    color: var(--primary-color); }
  .chip.suggested { border-color: var(--primary-color);
    background: color-mix(in srgb, var(--primary-color) 18%, var(--tw-chip)); }
  .chip.active, .chip.active[data-label="falsepositives"] { background: var(--primary-color); border-color: var(--primary-color);
    color: var(--text-primary-color, #fff); }
  .new { display: flex; gap: 8px; margin-top: 12px; }
  .new input { flex: 1; min-width: 0; height: 40px; padding: 0 16px; border-radius: 20px;
    border: 1px solid var(--tw-line); background: transparent; font-size: 16px;
    box-sizing: border-box; }
  .new input::placeholder { color: var(--tw-soft); opacity: 1; }
  @media (prefers-reduced-motion: reduce) { * { transition: none !important; animation: none !important; } }
`;

/** Follows the user's Home Assistant theme. */
export const THEME = `
  --tw-line: var(--divider-color, rgba(0, 0, 0, 0.12));
  --tw-chip: var(--card-background-color, #fff);
  --tw-soft: var(--secondary-text-color, #727272);
`;

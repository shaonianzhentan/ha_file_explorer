/**
 * UI strings come from the integration's own translations/<lang>.json files.
 *
 * The panel used to carry a second, inline copy of every string. Now the JSON
 * files under `translations/` are the single source for both the backend
 * (config flow, exceptions) and this panel (the `common` section). HA resolves
 * the active language and falls back to English for missing keys/translations.
 *
 * `loadBackendTranslation` is the official frontend API for reading an
 * integration's translation section. The generated `strings.en.js` is only an
 * offline fallback for the static preview and for HA builds without that API.
 */
import { EN } from "./strings.en.js";

const DOMAIN = "ha_file_explorer";
const CATEGORY = "common";

/** Positional arguments -> named placeholders, so call sites stay unchanged. */
const ARGS = {
  queue_title: ["count"],
  queue_added: ["added", "total"],
  queue_folder_meta: ["files", "size"],
  queue_total: ["rows", "size"],
  queue_progress: ["done", "total"],
  queue_open: ["count"],
  folder_unreadable_some: ["count"],
  upload_total: ["total", "size"],
  lint_issues_one: ["count"],
  lint_issues_other: ["count"],
  lint_line: ["line", "message"],
  lint_syntax: ["message"],
  lint_odd_indent: ["indent"],
  lint_no_colon_space: ["key"],
  lint_duplicate_key: ["key", "line"],
  new_name: ["type"],
  upload_success: ["total", "success"],
  upload_of_files: ["total"],
  upload_done: ["count"],
  upload_failed: ["count"],
  upload_remaining: ["time"],
  upload_speed: ["speed"],
  time_seconds: ["n"],
  time_minutes: ["m", "s"],
  time_hours: ["h", "m"],
  download_confirm: ["name"],
  download_confirm_folder: ["name"],
  delete_confirm: ["name"],
  items: ["count"],
};

function snake(key) {
  return key.replace(/([a-z0-9])([A-Z])/g, "$1_$2").toLowerCase();
}

function format(template, values) {
  return String(template).replace(/\{(\w+)\}/g, (match, name) =>
    Object.prototype.hasOwnProperty.call(values, name) ? String(values[name]) : match
  );
}

function languageOf(hass) {
  const raw = (hass && hass.language) || navigator.language || "en";
  return raw.toLowerCase().replace(/_/g, "-");
}

/**
 * Build a translator. Loading is asynchronous; `onReady` fires once the HA
 * translations are available (or have failed), so the panel can repaint.
 */
export function createI18n(hass, onReady) {
  const language = languageOf(hass);
  let localize = null;
  let disposed = false;

  const load = async () => {
    if (!hass) return;
    let fn = null;
    if (typeof hass.loadBackendTranslation === "function") {
      try {
        fn = await hass.loadBackendTranslation(CATEGORY, DOMAIN);
      } catch (err) {
        // eslint-disable-next-line no-console
        console.warn("[file-explorer] loadBackendTranslation failed", err);
      }
    }
    // Older HA builds: use the websocket command behind that helper directly.
    if (typeof fn !== "function" && typeof hass.callWS === "function") {
      try {
        const result = await hass.callWS({
          type: "frontend/get_translations",
          language,
          category: CATEGORY,
          integration: DOMAIN,
        });
        const resources = result && result.resources;
        if (resources) {
          fn = (key, values) => format(resources[key] || "", values || {});
        }
      } catch (err) {
        // eslint-disable-next-line no-console
        console.warn("[file-explorer] frontend/get_translations failed", err);
      }
    }
    if (disposed) return;
    localize = typeof fn === "function" ? fn : null;
    if (typeof onReady === "function") onReady();
  };

  const ready = load();

  return {
    language,
    ready,
    dispose() {
      disposed = true;
    },
    t(key, ...args) {
      let id = snake(key);
      // HA backend strings are plain {placeholders}, not ICU plurals.
      if (id === "lint_issues") {
        id = args[0] === 1 ? "lint_issues_one" : "lint_issues_other";
      }
      const names = ARGS[id] || [];
      const values = {};
      names.forEach((name, index) => {
        values[name] = args[index];
      });
      if (localize) {
        const full = `component.${DOMAIN}.${CATEGORY}.${id}`;
        const text = localize(full, values);
        // HA returns the key itself when nothing is found.
        if (text && text !== full && !text.startsWith("component.")) return text;
      }
      const template = EN[id] ?? key;
      return format(template, values);
    },
  };
}

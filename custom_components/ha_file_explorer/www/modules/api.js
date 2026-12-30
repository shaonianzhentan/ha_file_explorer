/** HTTP client for the File Explorer API, authenticated through the HA hass object. */
const API = "/api/ha_file_explorer";

/**
 * Images above this size are previewed through a signed URL instead of a blob.
 *
 * A blob only exists once the whole file has arrived, so a big image waits for
 * the last byte before the first pixel. A signed URL lets `<img>` fetch and
 * decode progressively and keeps the bytes out of JS memory. Small images are
 * not worth the extra round trip that signing costs.
 */
export const SIGNED_IMAGE_LIMIT = 4 * 1024 * 1024;

function filenameFromDisposition(disposition) {
  if (!disposition) return "download";
  const utf8 = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
  if (utf8) {
    try {
      return decodeURIComponent(utf8[1].trim());
    } catch (_err) {
      /* fall through to the plain filename */
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(disposition);
  return plain ? plain[1].trim() : "download";
}

function buildUrl(action, params = {}) {
  const query = new URLSearchParams(params).toString();
  return query ? `${API}/${action}?${query}` : `${API}/${action}`;
}

export function createApi(hass) {
  const fetchWithAuth = (path, init) => {
    if (hass && typeof hass.fetchWithAuth === "function") {
      return hass.fetchWithAuth(path, init);
    }
    const token = hass && hass.auth && hass.auth.accessToken;
    const headers = new Headers(init.headers);
    if (token) headers.set("Authorization", `Bearer ${token}`);
    return fetch(path, { credentials: "same-origin", ...init, headers });
  };

  const request = (action, params, init = {}) =>
    fetchWithAuth(buildUrl(action, params), init);

  const json = async (action, params, { method, body, headers } = {}) => {
    const response = await request(action, params, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    return response.json();
  };

  return {
    /**
     * List the contents of a config-relative directory. Folder sizes are left
     * out unless `sizes` is set, because they need a full tree walk each.
     */
    list(path, { sizes = false } = {}) {
      const params = sizes ? { path, sizes: "1", t: Date.now() } : { path, t: Date.now() };
      return json("list", params, { method: "GET" });
    },

    /** Read a UTF-8 text file. */
    content(path) {
      return json("content", { path, t: Date.now() }, { method: "GET" });
    },

    /** Recursive size of one folder, measured on demand (walks the subtree). */
    size(path) {
      return json("size", { path, t: Date.now() }, { method: "GET" });
    },

    /** Size, timestamps and permissions of one file or folder. */
    info(path) {
      return json("info", { path, t: Date.now() }, { method: "GET" });
    },

    /** Save UTF-8 text content. */
    save(path, data) {
      return json(
        "save",
        {},
        {
          method: "POST",
          body: { path, data },
          headers: { "Content-Type": "application/json" },
        }
      );
    },

    /**
     * Upload a single file as multipart/form-data.
     *
     * `fetch` has no upload progress event, so this uses XHR: only
     * `xhr.upload.onprogress` knows how many bytes have actually reached the
     * server, which is what the upload dialog draws. The bearer token is set
     * by hand because `fetchWithAuth` is fetch-only; same-origin cookies still
     * ride along, as they did before.
     */
    upload(path, file, onProgress) {
      return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", buildUrl("upload", { path }));
        const token = hass && hass.auth && hass.auth.accessToken;
        if (token) xhr.setRequestHeader("Authorization", `Bearer ${token}`);
        if (typeof onProgress === "function") {
          xhr.upload.addEventListener("progress", (event) => {
            if (event.lengthComputable) onProgress(event.loaded, event.total);
          });
        }
        xhr.addEventListener("load", () => {
          let result;
          try {
            result = JSON.parse(xhr.responseText);
          } catch (_err) {
            result = { code: xhr.status, msg: xhr.statusText };
          }
          if (xhr.status >= 200 && xhr.status < 300) {
            resolve(result);
          } else {
            reject(new Error((result && result.msg) || `Upload failed (${xhr.status})`));
          }
        });
        xhr.addEventListener("error", () => reject(new Error("Upload failed")));
        xhr.addEventListener("abort", () => reject(new Error("Upload cancelled")));
        const form = new FormData();
        form.append("file", file, file.name);
        xhr.send(form);
      });
    },

    /** Create a file ("file") or a folder ("folder"). */
    create(act, path) {
      return json(
        "create",
        {},
        {
          method: "PUT",
          body: { act, path },
          headers: { "Content-Type": "application/json" },
        }
      );
    },

    /** Rename a file or folder. */
    rename(path, newPath) {
      return json(
        "rename",
        {},
        {
          method: "PUT",
          body: { path, new_path: newPath },
          headers: { "Content-Type": "application/json" },
        }
      );
    },

    /** Delete a file or folder. */
    remove(path) {
      return json("delete", { path }, { method: "DELETE" });
    },

    /**
     * Preview media through the preview proxy.
     *
     * With `stream` the caller gets a **signed URL**: HA's `auth/sign_path`
     * puts an `authSig` in the query string, which is what lets `<video>`,
     * `<audio>` and `<img>` authenticate without a bearer header. The browser
     * then issues its own range requests, so playback starts on the first
     * chunk, seeking is instant and nothing is held in JS memory.
     *
     * Without it (small images, and the standalone preview page which has no
     * `hass` to sign with) the bytes are fetched and wrapped in an object URL,
     * which is revoked when the dialog closes.
     */
    async media(path, { stream = false } = {}) {
      if (stream && hass && typeof hass.callWS === "function") {
        const signed = await hass.callWS({
          type: "auth/sign_path",
          path: buildUrl("preview", { path }),
        });
        return {
          url: signed.path,
          // Nothing to release: the URL is not an object URL. HA expires the
          // signature on its own.
          revoke() {},
        };
      }
      const response = await fetchWithAuth(buildUrl("preview", { path }), {
        method: "GET",
      });
      if (!response.ok) {
        const result = await response.json().catch(() => ({}));
        throw new Error(result.msg || "Preview failed");
      }
      const url = URL.createObjectURL(await response.blob());
      return {
        url,
        revoke() {
          URL.revokeObjectURL(url);
        },
      };
    },

    /**
     * Local brand art of an integration (`custom_components/<domain>/brand`),
     * as a blob URL. Throws when the integration ships none.
     */
    async brand(domain, dark) {
      const response = await fetchWithAuth(
        buildUrl("brand", { domain, dark: dark ? "1" : "0" }),
        { method: "GET" }
      );
      if (!response.ok) throw new Error("No local brand icon");
      const url = URL.createObjectURL(await response.blob());
      return {
        url,
        revoke() {
          URL.revokeObjectURL(url);
        },
      };
    },

    /** Download a file (or a folder as a zip) through a temporary object URL. */
    async download(path) {
      const response = await fetchWithAuth(buildUrl("download", { path }), {
        method: "GET",
      });
      if (!response.ok) {
        const result = await response.json().catch(() => ({}));
        throw new Error(result.msg || "Download failed");
      }
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = filenameFromDisposition(
        response.headers.get("Content-Disposition")
      );
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
  };
}

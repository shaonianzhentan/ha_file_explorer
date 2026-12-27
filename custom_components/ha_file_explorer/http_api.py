"""HTTP API used by the File Explorer custom panel."""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import quote

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.helpers.translation import async_get_translations

from .file_api import (
    delete_file,
    dir_to_zip,
    format_size,
    get_dir_list,
    get_dir_size,
    get_item_info,
    load_content,
    mkdir,
    rename_file,
    save_content,
    write_file,
)
from .manifest import manifest

DOMAIN = manifest.domain
API_URL = f"/api/{DOMAIN}"
# One ceiling for every transfer. Uploads, downloads and image/video/audio
# previews all share it: if a file may be uploaded it may also be opened or
# downloaded. The value is editable from the integration options; this is only
# the fallback for entries that never changed it.
DEFAULT_MAX_FILE_SIZE = 100 * 1024 * 1024  # 100 MB
MIN_MAX_FILE_SIZE_MB = 1
MAX_MAX_FILE_SIZE_MB = 4096
# Where the running entry leaves its resolved limits for the views to read.
RUNTIME_KEY = f"{DOMAIN}_runtime"
# A HA integration domain is always lowercase snake_case; anything else is
# rejected before it ever reaches the filesystem.
BRAND_DOMAIN = re.compile(r"^[a-z0-9_]+$")
# Local brand art a custom integration may ship in custom_components/<domain>/brand/.
BRAND_FILES_DARK = ("dark_icon.png", "icon.png")
BRAND_FILES_LIGHT = ("icon.png",)

def _english_messages() -> dict[str, str]:
    """Read the English exception messages from the single translation source."""
    try:
        data = json.loads(
            (Path(__file__).parent / "translations" / "en.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return {}
    exceptions = data.get("exceptions", {})
    return {
        key: value.get("message", "")
        for key, value in exceptions.items()
        if isinstance(value, dict) and isinstance(value.get("message"), str)
    }


DEFAULT_MSGS = _english_messages()

# Image extensions the panel can preview in its dialog, mapped to the MIME type
# the proxy answers with. Keep in sync with IMAGE_MIME in www/modules/format.js.
IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".jfif": "image/jpeg",
    ".pjpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
    ".svg": "image/svg+xml",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".apng": "image/apng",
}

# Video extensions the preview dialog can play. Keep in sync with VIDEO_MIME in
# www/modules/format.js. Body is streamed, never read into memory.
VIDEO_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".ogv": "video/ogg",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".flv": "video/x-flv",
    ".mpg": "video/mpeg",
    ".mpeg": "video/mpeg",
    ".wmv": "video/x-ms-wmv",
    ".3gp": "video/3gpp",
}

# Audio extensions the preview dialog may play. Keep in sync with AUDIO_MIME in
# www/modules/format.js: that table is the widest range, and the browser decides
# at runtime (canPlayType) which of them it can actually decode. Streamed, never
# read into memory, exactly like video.
AUDIO_TYPES = {
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".m4b": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".wav": "audio/wav",
    ".wave": "audio/wav",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".wma": "audio/x-ms-wma",
    ".aiff": "audio/aiff",
    ".aif": "audio/x-aiff",
    ".amr": "audio/amr",
    ".mid": "audio/midi",
    ".midi": "audio/midi",
    ".ape": "audio/x-ape",
    ".mka": "audio/x-matroska",
}


def max_file_size(hass: object) -> int:
    """Return the configured ceiling in bytes, falling back to the default.

    The entry writes the resolved value into `hass.data` on setup and on every
    options change, so a settings edit takes effect without a restart.
    """
    runtime = getattr(hass, "data", {}).get(RUNTIME_KEY) or {}
    try:
        size = int(runtime.get("max_file_size", DEFAULT_MAX_FILE_SIZE))
    except (TypeError, ValueError):
        return DEFAULT_MAX_FILE_SIZE
    return size if size > 0 else DEFAULT_MAX_FILE_SIZE


def limit_text(size: int) -> str:
    """Render a byte limit for a message, e.g. `100 MB` instead of `100.00 MB`."""
    for unit, factor in (("GB", 1024**3), ("MB", 1024**2), ("KB", 1024)):
        if size % factor == 0 and size >= factor:
            return f"{size // factor} {unit}"
    return format_size(size)


def _config_root(request: web.Request) -> Path:
    """Return the resolved Home Assistant config directory."""
    return Path(request.app["hass"].config.config_dir).resolve()


def _resolve(request: web.Request, relative: str | None) -> Path:
    """Resolve a config-relative path, rejecting anything outside the config dir.

    Raises ValueError whose message is a translation key from DEFAULT_MSGS.
    """
    root = _config_root(request)
    target = (root / (relative or "").replace("\\", "/").lstrip("/")).resolve()
    if target != root and root not in target.parents:
        raise ValueError("path_outside_config")
    return target


class HttpApi(HomeAssistantView):
    """A small REST API for listing and editing config directory files.

    Every operation lives under /api/<domain>/<action> so the endpoints are
    predictable and do not collide with Home Assistant's own /api routes.
    """

    url = f"{API_URL}/{{action}}"
    name = f"api:{DOMAIN}"
    requires_auth = True

    def _ok(self, msg: str) -> web.Response:
        return self.json({"code": 0, "msg": msg})

    def _error(self, msg: str, status: int = 400) -> web.Response:
        return self.json({"code": 1, "msg": msg}, status_code=status)

    async def _msg(self, request: web.Request, key: str, **kwargs: object) -> str:
        """Translate a key via the user's HA language, with an English fallback.

        The fetched table is cached on the request so one call handles several
        messages without re-reading the translation files.
        """
        table = request.get("fe_translations")
        if table is None:
            hass = request.app["hass"]
            table = await async_get_translations(
                hass, hass.config.language, "exceptions", [DOMAIN]
            )
            request["fe_translations"] = table
        template = (
            table.get(f"component.{DOMAIN}.exceptions.{key}.message")
            or table.get(f"component.{DOMAIN}.exceptions.{key}")
            or DEFAULT_MSGS.get(key, key)
        )
        if kwargs:
            try:
                return template.format(**kwargs)
            except (KeyError, IndexError, ValueError):
                return template
        return template

    def _admin_required(self, request: web.Request) -> bool:
        """Whether the require_admin config option is enabled.

        Mirrors the panel visibility option: when it is on, non-admins cannot
        open the panel either, so the API enforces admin too. Defaults to
        requiring admin if the config entry cannot be found (fail closed).
        """
        hass = request.app["hass"]
        for entry in hass.config_entries.async_entries(DOMAIN):
            return bool(entry.data.get("require_admin", False))
        return True

    async def _deny_non_admin(self, request: web.Request) -> web.Response | None:
        """Reject non-admins when the require_admin option is enabled.

        When require_admin is off any authenticated user is allowed through,
        matching the panel being visible to everyone. The path is still always
        confined to the config directory by _resolve.
        """
        if not self._admin_required(request):
            return None
        user = request.get("hass_user")
        if user is None or not user.is_admin:
            return self._error(await self._msg(request, "admin_required"), 403)
        return None

    async def get(self, request: web.Request, action: str) -> web.Response:
        """List a directory, read a text file, preview media, get info or download."""
        denied = await self._deny_non_admin(request)
        if denied is not None:
            return denied
        try:
            path = _resolve(request, request.query.get("path"))
        except ValueError:
            return self._error(await self._msg(request, "path_outside_config"))

        hass = request.app["hass"]

        try:
            if action == "content":
                if not path.is_file():
                    return self._error(await self._msg(request, "file_not_found"), 404)
                data = await hass.async_add_executor_job(load_content, str(path))
                return self.json({"code": 0, "data": data})

            if action == "download":
                limit = max_file_size(hass)
                if path.is_dir():
                    name = f"{path.name or 'config'}.zip"
                    content = await hass.async_add_executor_job(dir_to_zip, str(path))
                    content_type = "application/zip"
                elif path.is_file():
                    if path.stat().st_size > limit:
                        return self._error(
                            await self._msg(
                                request, "file_too_large", limit=limit_text(limit)
                            ),
                            413,
                        )
                    # Streamed off disk below: a file at the ceiling must not be
                    # copied into memory just to be handed to the browser.
                    name = path.name
                    content = None
                    content_type = "application/octet-stream"
                else:
                    return self._error(await self._msg(request, "file_not_found"), 404)
                headers = {
                    "Content-Disposition": (
                        f"attachment; filename=\"download\"; "
                        f"filename*=UTF-8''{quote(name)}"
                    ),
                    "Content-Type": content_type,
                }
                if content is None:
                    return web.FileResponse(path, headers=headers)
                return web.Response(body=content, headers=headers)

            if action == "preview":
                # Same-origin proxy for the panel's media dialog: the browser
                # never talks to the file directly, it gets typed bytes from us
                # (HA auth is a bearer header, so an <img src=/api/...> would
                # 401 anyway).
                if not path.is_file():
                    return self._error(await self._msg(request, "file_not_found"), 404)
                suffix = path.suffix.lower()
                content_type = (
                    IMAGE_TYPES.get(suffix)
                    or VIDEO_TYPES.get(suffix)
                    or AUDIO_TYPES.get(suffix)
                )
                if not content_type:
                    return self._error(
                        await self._msg(request, "format_not_supported")
                    )
                limit = max_file_size(hass)
                if path.stat().st_size > limit:
                    return self._error(
                        await self._msg(
                            request, "file_too_large", limit=limit_text(limit)
                        ),
                        413,
                    )
                # Streamed for every media type. Images used to be read whole
                # into memory because their ceiling was small (32 MB); now that
                # one ceiling covers uploads too, they stream like the rest.
                return web.FileResponse(
                    path,
                    headers={
                        "Content-Type": content_type,
                        "Content-Disposition": (
                            f"inline; filename*=UTF-8''{quote(path.name)}"
                        ),
                        "Cache-Control": "private, max-age=300",
                        "X-Content-Type-Options": "nosniff",
                    },
                )

            if action == "brand":
                # Local brand art of another integration, so the explorer still
                # has an icon when the machine has no internet: the CDN is the
                # fast path, this is the offline one.
                domain = (request.query.get("domain") or "").strip()
                if not BRAND_DOMAIN.match(domain):
                    return self._error(await self._msg(request, "invalid_domain"))
                dark = request.query.get("dark") in ("1", "true")
                try:
                    brand_dir = _resolve(
                        request, f"custom_components/{domain}/brand"
                    )
                except ValueError:
                    return self._error(
                        await self._msg(request, "path_outside_config")
                    )
                for name in BRAND_FILES_DARK if dark else BRAND_FILES_LIGHT:
                    icon = brand_dir / name
                    if icon.is_file():
                        return web.FileResponse(
                            icon,
                            headers={
                                "Content-Type": "image/png",
                                "Cache-Control": "private, max-age=600",
                                "X-Content-Type-Options": "nosniff",
                            },
                        )
                return self._error(await self._msg(request, "no_local_brand"), 404)

            if action == "info":
                # Details for the panel's info dialog. A folder reports its
                # recursive size/counts, which can take a moment on big trees.
                if not path.exists():
                    return self._error(await self._msg(request, "file_not_found"), 404)
                data = await hass.async_add_executor_job(
                    get_item_info, str(path)
                )
                return self.json({"code": 0, "data": data})

            if action == "size":
                # One folder's recursive size, asked for lazily by the panel as
                # rows scroll into view. Never part of the listing itself.
                if not path.is_dir():
                    return self._error(await self._msg(request, "dir_not_found"), 404)
                size = await hass.async_add_executor_job(get_dir_size, str(path))
                return self.json({"size": size, "size_name": format_size(size)})

            if action == "list":
                if not path.is_dir():
                    return self._error(await self._msg(request, "dir_not_found"), 404)
                # Recursive folder sizes are opt-in: they cost one full tree
                # walk per folder and are not needed to render the list.
                with_sizes = request.query.get("sizes") in ("1", "true")
                data = await hass.async_add_executor_job(
                    get_dir_list, str(path), with_sizes
                )
                return self.json(data)

            return self._error(await self._msg(request, "unknown_action"))
        except (OSError, UnicodeDecodeError) as err:
            return self._error(await self._msg(request, "read_failed", err=err))

    async def put(self, request: web.Request, action: str) -> web.Response:
        """Create a file/folder or rename an existing one."""
        denied = await self._deny_non_admin(request)
        if denied is not None:
            return denied
        hass = request.app["hass"]
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("invalid_params")
            path = _resolve(request, body.get("path"))
        except (ValueError, TypeError):
            return self._error(await self._msg(request, "invalid_params"))

        try:
            if action == "create":
                if path == _config_root(request) or path.exists():
                    return self._error(await self._msg(request, "name_exists"))
                act = body.get("act")
                if act == "file":
                    await hass.async_add_executor_job(save_content, str(path), "")
                elif act == "folder":
                    await hass.async_add_executor_job(mkdir, str(path))
                else:
                    return self._error(await self._msg(request, "unknown_action"))
                return self._ok(await self._msg(request, "create_success"))

            if action == "rename":
                new_path = _resolve(request, body.get("new_path"))
                if not path.exists():
                    return self._error(await self._msg(request, "file_not_found"), 404)
                if new_path == _config_root(request):
                    return self._error(
                        await self._msg(request, "cannot_overwrite_root")
                    )
                if new_path.exists():
                    return self._error(await self._msg(request, "name_exists"))
                await hass.async_add_executor_job(
                    rename_file, str(path), str(new_path)
                )
                return self._ok(await self._msg(request, "operation_success"))

            return self._error(await self._msg(request, "unknown_action"))
        except (ValueError, OSError) as err:
            return self._error(await self._msg(request, "operation_failed", err=err))

    async def post(self, request: web.Request, action: str) -> web.Response:
        """Upload a file (multipart) or save text content (JSON)."""
        denied = await self._deny_non_admin(request)
        if denied is not None:
            return denied
        # aiohttp copies the application limit into the request when it is
        # created. Raise it for this upload only, before the body is read.
        request._client_max_size = max_file_size(request.app["hass"])
        hass = request.app["hass"]

        if action == "upload":
            try:
                path = _resolve(request, request.query.get("path"))
                reader = await request.multipart()
                field = await reader.next()
                if field is None:
                    return self._error(await self._msg(request, "no_file_received"))
                data = await field.read()
                await hass.async_add_executor_job(write_file, str(path), data)
                return self._ok(await self._msg(request, "upload_success"))
            except (ValueError, OSError, TypeError, web.HTTPException) as err:
                return self._error(await self._msg(request, "upload_failed", err=err))

        if action == "save":
            try:
                body = await request.json()
                if not isinstance(body, dict):
                    raise ValueError("invalid_params")
                path = _resolve(request, body.get("path"))
                await hass.async_add_executor_job(
                    save_content, str(path), body.get("data", "")
                )
                return self._ok(await self._msg(request, "save_success"))
            except (ValueError, OSError, TypeError) as err:
                return self._error(await self._msg(request, "save_failed", err=err))

        return self._error(await self._msg(request, "unknown_action"))

    async def delete(self, request: web.Request, action: str) -> web.Response:
        """Delete a file or folder."""
        denied = await self._deny_non_admin(request)
        if denied is not None:
            return denied
        hass = request.app["hass"]
        try:
            path = _resolve(request, request.query.get("path"))
            if path == _config_root(request):
                return self._error(await self._msg(request, "cannot_delete_root"))
            if not path.exists():
                return self._error(await self._msg(request, "file_not_found"), 404)
            await hass.async_add_executor_job(delete_file, str(path))
            return self._ok(await self._msg(request, "delete_success"))
        except (ValueError, OSError) as err:
            return self._error(await self._msg(request, "delete_failed", err=err))

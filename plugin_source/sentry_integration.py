from __future__ import annotations

import os
import re
import sys
import platform
import logging
import hashlib
from typing import Any, Dict, Tuple, Optional
from urllib.parse import urlparse

import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration

from .utils import get_logger

from . import config_manager

LOGGER = get_logger("ankicollab.sentry")

SENTRY_DATA_COLLECTION: Dict[str, Any] = {
    "user_info": False,
    "http_bodies": [],
    "cookies": {"mode": "off"},
    "http_headers": {"request": {"mode": "off"}},
    "url_query_params": {"mode": "off"},
    "graphql": {"document": False, "variables": False},
    "gen_ai": {"inputs": False, "outputs": False},
    "mcp": {"inputs": False, "outputs": False},
    "database_query_data": False,
    "queues": False,
    "stack_frame_variables": False,
}

# Anki
try:
    import aqt  # type: ignore
    from aqt import mw  # type: ignore
except Exception:  # pragma: no cover - allow import at build tools
    aqt = None
    mw = None


def _get_addon_root() -> str:
    # Absolute path to this add-on's root directory
    return os.path.abspath(os.path.dirname(__file__))


def _normpath(path: str) -> str:
    # Normalize for cross-platform comparisons
    try:
        return os.path.normcase(os.path.abspath(path))
    except Exception:
        return path or ""


SENSITIVE_KEYS = {
    "token",
    "access_token",
    "auth_token",
    "refresh_token",
    "user_hash",
    "authorization",
    "bearer",
    "jwt",
    "cookie",
    "set-cookie",
    "password",
    "secret",
    "api_key",
    "apikey",
    "x-api-key",
    "key",
    "session",
    "email",
    "username",
    "remote_addr",
    "ip",
    "ip_address",
    "client_ip",
}

_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*")
_URL_CREDS_RE = re.compile(r"(https?://)[^/@\s]+:[^/@\s]+@")
_WIN_USER_PATH_RE = re.compile(r"([A-Za-z]:\\Users\\)[^\\\s\"']+")
_POSIX_USER_PATH_RE = re.compile(r"(/(?:Users|home)/)[^/\s\"']+")


def _scrub_str(text: str) -> str:
    text = _BEARER_RE.sub("Bearer [redacted]", text)
    text = _URL_CREDS_RE.sub(r"\1[redacted]@", text)
    text = _WIN_USER_PATH_RE.sub(r"\1[user]", text)
    text = _POSIX_USER_PATH_RE.sub(r"\1[user]", text)
    return text


def _is_under_root(path: str, root: str) -> bool:
    norm_path = _normpath(path)
    norm_root = _normpath(root).rstrip(os.sep)
    if not norm_path or not norm_root:
        return False
    return norm_path == norm_root or norm_path.startswith(norm_root + os.sep)


def _scrub(obj: Any) -> Any:
    try:
        if isinstance(obj, str):
            return _scrub_str(obj)
        if isinstance(obj, dict):
            return {
                k: ("[redacted]" if str(k).lower() in SENSITIVE_KEYS else _scrub(v))
                for k, v in obj.items()
            }
        if isinstance(obj, list):
            return [_scrub(x) for x in obj]
        if isinstance(obj, tuple):
            return tuple(_scrub(x) for x in obj)
    except Exception:
        pass
    return obj


def _hash_identifier(value: str) -> str:
    try:
        digest = hashlib.sha256(value.encode("utf-8", errors="ignore")).hexdigest()
        return f"hash:{digest[:16]}"
    except Exception:
        return "hash:invalid"


def _sanitize_media_value(key: str, value: Any) -> Any:
    key_lower = key.lower()

    def _apply(item: Any) -> Any:
        if isinstance(item, str):
            return _hash_identifier(item)
        return "[filtered]"

    if any(
        token in key_lower
        for token in (
            "filename",
            "filepath",
            "filenames",
            "file_name",
            "destination",
            "source",
            "path",
            "directory",
            "dir",
        )
    ):
        if isinstance(value, (list, tuple, set)):
            return [_apply(v) for v in value]
        return _apply(value)

    if "hash" in key_lower and isinstance(value, str):
        return _hash_identifier(value)

    if "url" in key_lower and isinstance(value, str):
        try:
            parsed = urlparse(value)
            return {
                "scheme": parsed.scheme,
                "host": parsed.hostname,
                "port": parsed.port,
                "path_hash": _hash_identifier(parsed.path or ""),
            }
        except Exception:
            return "[filtered-url]"

    return value


def _prepare_media_context(context: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    prepared: Dict[str, Any] = {}
    if not context:
        return prepared

    for key, value in context.items():
        try:
            prepared[key] = _sanitize_media_value(key, value)
        except Exception:
            prepared[key] = "[error-preparing]"
    return prepared


def _set_scope_metadata(
    scope: "sentry_sdk.Scope", context: Dict[str, Any], tags: Optional[Dict[str, Any]]
) -> None:
    for key, value in context.items():
        try:
            scope.set_extra(key, value)
        except Exception:
            continue
    if tags:
        for key, value in tags.items():
            try:
                scope.set_tag(key, value)
            except Exception:
                continue


def capture_media_exception(
    exc: Exception,
    *,
    context: Optional[Dict[str, Any]] = None,
    tags: Optional[Dict[str, Any]] = None,
    level: str = "error",
    component: str = "media",
) -> None:
    if not is_sentry_enabled():
        return
    try:
        sentry_context = _prepare_media_context(context)
        with sentry_sdk.new_scope() as scope:
            scope.set_level(level)
            scope.set_tag("component", component)
            _set_scope_metadata(scope, sentry_context, tags)
            scope.set_extra("_raw_context_keys", list((context or {}).keys()))
            sentry_sdk.capture_exception(exc)
    except Exception:
        return


def capture_media_message(
    message: str,
    *,
    level: str = "info",
    context: Optional[Dict[str, Any]] = None,
    tags: Optional[Dict[str, Any]] = None,
    component: str = "media",
) -> None:
    if not is_sentry_enabled():
        return
    try:
        sentry_context = _prepare_media_context(context)
        with sentry_sdk.new_scope() as scope:
            scope.set_level(level)
            scope.set_tag("component", component)
            _set_scope_metadata(scope, sentry_context, tags)
            scope.set_extra("_raw_context_keys", list((context or {}).keys()))
            sentry_sdk.capture_message(message, level=level)
    except Exception:
        return


def _event_has_our_frame(event: Dict[str, Any], addon_root: str) -> bool:
    def frames_from_exc() -> Any:
        exc = event.get("exception") or {}
        values = exc.get("values") or []
        for val in values:
            st = (val or {}).get("stacktrace") or {}
            frames = st.get("frames") or []
            for fr in frames:
                yield fr

    def frames_from_threads() -> Any:
        th = event.get("threads") or {}
        values = th.get("values") or []
        for val in values:
            st = (val or {}).get("stacktrace") or {}
            frames = st.get("frames") or []
            for fr in frames:
                yield fr

    pkg_prefix = __name__.split(".")[0]
    for fr in list(frames_from_exc()) + list(frames_from_threads()):
        abs_path = fr.get("abs_path") or fr.get("filename") or ""
        if abs_path and _is_under_root(abs_path, addon_root):
            return True
        # Fallback: module heuristic
        module = fr.get("module") or ""
        if module == pkg_prefix or module.startswith(pkg_prefix + "."):
            return True
    return False


def _before_send_factory(addon_root: str):
    def before_send(event: Dict[str, Any], hint: Optional[Dict[str, Any]] = None):
        # Only send if the stack contains frames from our add-on
        try:
            if not _event_has_our_frame(event, addon_root):
                return None
            # Drop list of installed modules to avoid cross-addon leakage
            try:
                event.pop("modules", None)
            except Exception:
                pass
            # Remove any potential PII sources explicitly
            try:
                event.pop("user", None)  # avoid IP-based user attribution
                event.pop("request", None)  # no request metadata
                event.pop("server_name", None)  # avoid host/device name
                # Prune contexts that could include host/device identifiers
                ctx = event.get("contexts") or {}
                if isinstance(ctx, dict):
                    for key in ("device", "runtime", "gpu", "user"):
                        ctx.pop(key, None)
                    event["contexts"] = ctx
                # Remove any env context with REMOTE_ADDR
                for ctx_key in list(ctx.keys()):
                    ctx_val = ctx.get(ctx_key)
                    if isinstance(ctx_val, dict):
                        for ip_key in (
                            "REMOTE_ADDR",
                            "remote_addr",
                            "remote_ip",
                            "client_ip",
                            "ip",
                            "ip_address",
                        ):
                            ctx_val.pop(ip_key, None)
            except Exception:
                pass
            return _scrub(event)
        except Exception:
            # Be conservative – if scrubbing/filtering errors, drop the event
            return None

    return before_send


def _before_breadcrumb_factory(addon_root: str):
    def before_breadcrumb(crumb: Dict[str, Any], hint: Optional[Dict[str, Any]] = None):
        """Keep only breadcrumbs that originate from this add-on.

        - For logging breadcrumbs, the LoggingIntegration provides LogRecord in hint;
          we match pathname to our add-on root.
        - For other breadcrumb types, we drop by default to avoid cross-addon leakage.
        - Scrub any breadcrumb data we keep.
        """
        try:
            log_record = (hint or {}).get("log_record")
            if log_record is not None:
                path = getattr(log_record, "pathname", "") or ""
                if path and _is_under_root(path, addon_root):
                    if isinstance(crumb.get("data"), dict):
                        crumb["data"] = _scrub(crumb.get("data"))
                    if isinstance(crumb.get("message"), str):
                        crumb["message"] = _scrub_str(crumb["message"])
                    return crumb
                return None

            # Very conservative: drop non-logging breadcrumbs
            return None
        except Exception:
            return None

    return before_breadcrumb


def init_sentry() -> None:
    """Initialize Sentry with strong filtering and privacy defaults.

    - Enabled is controlled via add-on config (settings.error_reporting_enabled)
    - Events are only sent if our add-on appears in the callstack.
    - Sensitive data is scrubbed.
    """
    # Read centralized defaults
    try:
        from .var_defs import (
            SENTRY_DSN,
            SENTRY_ENVIRONMENT,
            SENTRY_SAMPLE_RATE,
            ERROR_REPORTING_DEFAULT_ENABLED,
        )
    except Exception:
        SENTRY_DSN = ""  # type: ignore
        SENTRY_ENVIRONMENT = "production"  # type: ignore
        SENTRY_SAMPLE_RATE = 1.0  # type: ignore
        ERROR_REPORTING_DEFAULT_ENABLED = False  # type: ignore

    # Read config
    enabled = bool(ERROR_REPORTING_DEFAULT_ENABLED)
    dsn = SENTRY_DSN
    environment = str(SENTRY_ENVIRONMENT)
    sample_rate = float(SENTRY_SAMPLE_RATE)

    # Smoke test: log vendored SDK version and whether we think it's obsolete
    try:
        ver = getattr(sentry_sdk, "__version__", None) or getattr(
            sentry_sdk, "VERSION", "unknown"
        )
        LOGGER.info(
            f"sentry-sdk version: {ver}; obsolete={obsolete_version_of_sentry_sdk()}"
        )
    except Exception:
        LOGGER.info("sentry-sdk version: unknown")

    try:
        cfg = config_manager.get_config()
        settings = cfg.get("settings", {})
        enabled = bool(settings.get("error_reporting_enabled", enabled))
    except Exception as e:
        LOGGER.debug(f"Sentry config read error: {e}")
        pass

    # Only proceed if enabled in settings and DSN exists
    if not enabled or not dsn:
        return

    addon_root = _get_addon_root()

    # Release/version tag
    release = None
    try:
        # Prefer explicit version constant if available
        from .var_defs import VERSION  # type: ignore

        release = f"ankicollab@{VERSION}"
    except Exception:
        # Fallback to directory mtime
        try:
            release = f"ankicollab@{int(os.path.getmtime(addon_root))}"
        except Exception:
            release = "ankicollab@unknown"

    # Configure Sentry
    try:
        sentry_sdk.init(
            dsn=dsn,
            environment=environment,
            release=release,
            data_collection=SENTRY_DATA_COLLECTION,
            traces_sample_rate=0,
            sample_rate=sample_rate,
            before_send=_before_send_factory(addon_root),
            before_breadcrumb=_before_breadcrumb_factory(addon_root),
            default_integrations=True,
            integrations=[
                LoggingIntegration(
                    level=None,
                    breadcrumb_level=logging.INFO,
                    event_level=None,
                )
            ],
            shutdown_timeout=0,
            max_request_body_size="never",
            send_client_reports=False,
            auto_session_tracking=False,
        )

        # Set useful tags/context
        try:
            import anki  # type: ignore

            anki_version = getattr(anki, "version", None) or getattr(
                aqt, "appVersion", "unknown"
            )
        except Exception:
            anki_version = getattr(aqt, "appVersion", "unknown") if aqt else "unknown"

        scope = sentry_sdk.get_global_scope()
        scope.set_tag("addon", "ankicollab")
        scope.set_tag(
            "python",
            f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        )
        scope.set_tag("platform", platform.platform())
        scope.set_tag("anki_version", anki_version)
    except Exception as e:
        # Never let Sentry break the add-on
        LOGGER.warning(f"Sentry init skipped: {e}")
        return


def _parse_version_tuple(ver: str) -> tuple[int, int, int]:
    parts = [p for p in ver.split(".") if p.isdigit()]
    while len(parts) < 3:
        parts.append("0")
    try:
        return int(parts[0]), int(parts[1]), int(parts[2])
    except Exception:
        return (0, 0, 0)


def obsolete_version_of_sentry_sdk() -> bool:
    """Disable telemetry for very old sentry-sdk versions to avoid conflicts.

    Mirrors HyperTTS’ precaution but stays minimal.
    """
    try:
        ver = getattr(sentry_sdk, "__version__", None) or getattr(
            sentry_sdk, "VERSION", "0.0.0"
        )
        return _parse_version_tuple(str(ver)) < (1, 5, 5)
    except Exception:
        return False


def is_sentry_enabled() -> bool:
    """Return True if Sentry is initialized and allowed to send events.

    Checks config flags and the active Sentry client.
    """
    try:
        # Config flag
        cfg = config_manager.get_config()
        settings = cfg.get("settings", {})
        if not bool(settings.get("error_reporting_enabled", False)):
            return False

        # SDK presence
        try:
            return bool(sentry_sdk.is_initialized())
        except Exception:
            return False
    except Exception as e:
        LOGGER.debug(f"Sentry status check failed: {e}")
        return False


def get_sentry_status() -> Tuple[bool, str]:
    """Return (enabled, reason) for UI diagnostics.

    enabled means client is present and config allows reporting.
    reason explains why disabled.
    """
    try:
        # Config
        cfg = config_manager.get_config()
        settings = cfg.get("settings", {})
        if not bool(settings.get("error_reporting_enabled", False)):
            return False, "Opt-out via settings"
        try:
            initialized = bool(sentry_sdk.is_initialized())
            return (
                initialized,
                "Enabled" if initialized else "Not initialized",
            )
        except Exception:
            return False, "SDK not available"
    except Exception as e:
        return False, f"Status error: {e}"

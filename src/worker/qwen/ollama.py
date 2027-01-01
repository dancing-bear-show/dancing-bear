"""Ollama transport seams: the only urlopen call sites, and failure classification.

Each seam is the only place its side effect happens; tests patch them with
``mock.patch("worker.qwen.ollama.<name>")``.
"""

from __future__ import annotations

import http.client
import json
import os
import re
from urllib.parse import urlsplit

from worker.qwen.contract import (
    DEFAULT_OLLAMA_HOST,
    OLLAMA_HOST_ENV,
    QwenGuardError,
    QwenTransientError,
)


def _ollama_request(url: str, body: dict[str, object], timeout: float) -> dict[str, object]:
    """POST body as JSON to url and parse the JSON response. The only urlopen call site."""
    import urllib.error
    import urllib.request

    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310 - fixed local ollama endpoint, not user-controlled
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise QwenGuardError(f"http-error-{exc.code}") from exc
    except urllib.error.URLError as exc:
        raise ConnectionError(str(exc.reason)) from exc
    return _parse_json_object(raw)


def _parse_json_object(raw: bytes) -> dict[str, object]:
    """Decode a response body that must be a JSON object.

    A truncated or non-JSON body (a proxy error page, a connection cut
    mid-response) is transient: the same request can succeed next time.
    """
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except ValueError as exc:  # JSONDecodeError and UnicodeDecodeError are both ValueError
        raise QwenTransientError("malformed response body") from exc
    if not isinstance(parsed, dict):
        raise QwenTransientError("response body is not a JSON object")
    return parsed


def _ollama_get(url: str, timeout: float) -> dict[str, object]:
    """GET url and parse the JSON response. Separate from _ollama_request

    because that seam is POST-only (matches interface.md's generate transport
    signature); the read-only endpoints below are GETs with no body.
    """
    import urllib.error
    import urllib.request

    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310 - fixed local ollama endpoint, not user-controlled
            raw = resp.read()
    except urllib.error.URLError as exc:  # HTTPError is a URLError subclass
        raise ConnectionError(str(exc.reason)) from exc
    return _parse_json_object(raw)


def ollama_host() -> str:
    """The Ollama base URL: $QWEN_OLLAMA_HOST, else DEFAULT_OLLAMA_HOST. Read at call time."""
    return os.environ.get(OLLAMA_HOST_ENV, DEFAULT_OLLAMA_HOST)


def endpoint_identity(host: str) -> str:
    """``scheme://hostname:port[/path]`` of ``host`` without credentials, query or fragment.

    Lets a job name the endpoint it was planned against so a worker started
    with a different ``$QWEN_OLLAMA_HOST`` can refuse it. Empty when ``host``
    cannot be parsed as an http(s) URL.
    """
    try:
        parts = urlsplit(host.strip())
        port = parts.port
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    port = port or (443 if parts.scheme == "https" else 80)
    return f"{parts.scheme}://{parts.hostname.lower()}:{port}{parts.path.rstrip('/')}"


def _names_match(listed: object, wanted: str) -> bool:
    """Ollama resolves an untagged name to ``:latest``; an explicit tag stays exact."""
    if not isinstance(listed, str):
        return False
    if listed == wanted:
        return True
    untagged = ":" not in wanted.rsplit("/", 1)[-1]
    return untagged and listed == f"{wanted}:latest"


def _ollama_tags(host: str, timeout: float) -> dict[str, object]:
    """GET {host}/api/tags (installed models). Its own tiny seam so tests can
    patch it independently of the generate call."""
    return _ollama_get(f"{host}/api/tags", timeout)


_OLLAMA_READ_ERRORS = (OSError, ValueError, QwenTransientError, http.client.HTTPException)


def ollama_available(
    host: str | None = None, model: str | None = None, timeout: float = 3.0
) -> bool:
    """True when Ollama answers GET {host}/api/tags and, if model is given, lists it.

    host defaults to ollama_host(). Never raises: a connection failure, a
    malformed body, a non-HTTP peer, or a tags body whose "models" is not a
    list of objects, or a host urllib cannot parse all answer False, so callers can fall back cleanly.
    """
    try:
        result = _ollama_tags(host or ollama_host(), timeout)
    except _OLLAMA_READ_ERRORS:
        # ValueError: urllib rejects a bare host such as "ollama-host" (no scheme).
        return False
    models = result.get("models")
    if not isinstance(models, list) or not all(isinstance(entry, dict) for entry in models):
        return False
    if model is None:
        return True
    return any(_names_match(entry.get("name"), model) for entry in models)


def _ollama_ps(host: str, timeout: float) -> dict[str, object]:
    """GET {host}/api/ps (models currently loaded in memory). Its own tiny seam
    so tests can patch it independently of /api/tags and the generate call."""
    return _ollama_get(f"{host}/api/ps", timeout)


def _model_digest(host: str, model: str) -> str | None:
    """Return the running model's digest via GET {host}/api/tags, or None if unreadable.

    Ollama's POST /api/show does not carry a digest field (its keys are
    license, modelfile, template, system, details, model_info, capabilities,
    modified_at — confirmed against a live install). The digest lives on the
    matching entry in GET /api/tags's models[] list, keyed by "name" ==
    model_tag, under "digest" (full sha256). This deviates from
    interface.md's original description of this seam, which named /api/show;
    recorded as a deviation in handler-impl.json.
    """
    try:
        result = _ollama_tags(host, timeout=10)
    except Exception:  # nosec B110 - digest is informational only; a lookup failure must not fail the job
        return None
    models = result.get("models")
    if not isinstance(models, list):
        return None
    for entry in models:
        if isinstance(entry, dict) and entry.get("name") == model:
            digest = entry.get("digest")
            return str(digest) if isinstance(digest, str) else None
    return None


_GIB = 1024**3
_KV_CACHE_OVERHEAD_GB = 1.0  # measured: ~9 GB on disk -> ~10 GB resident at num_ctx 16384


def _model_resident_gb(host: str, model: str) -> float | None:
    """Estimated resident GiB for ``model``: its /api/tags size plus KV-cache overhead.

    None when the size cannot be read; callers then keep the default estimate.
    """
    try:
        result = _ollama_tags(host, timeout=10)
    except _OLLAMA_READ_ERRORS:  # an unreadable size keeps the default memory estimate
        return None
    models = result.get("models")
    if not isinstance(models, list):
        return None
    for entry in models:
        if isinstance(entry, dict) and _names_match(entry.get("name"), model):
            size = entry.get("size")
            if isinstance(size, (int, float)) and not isinstance(size, bool) and size > 0:
                return size / _GIB + _KV_CACHE_OVERHEAD_GB
    return None


_OLLAMA_PS_TIMEOUT_SEC = 3.0


def _model_loaded(host: str, model: str) -> bool:
    """True only if GET {host}/api/ps lists model as loaded right now.

    Ollama keeps a model resident for keep_alive (~5 min) after a request,
    and a generation against a resident model allocates no new model memory.
    Matched on the entry's "name" exactly, as _model_digest matches /api/tags.
    Any failure (unreachable, malformed, missing list) answers False, so the
    memory guard falls back to the full model+margin requirement rather than
    to skipping the model share.
    """
    try:
        result = _ollama_ps(host, timeout=_OLLAMA_PS_TIMEOUT_SEC)
    except Exception:  # nosec B110 - not known to be loaded: the guard keeps its conservative requirement
        return False
    models = result.get("models")
    if not isinstance(models, list):
        return False
    return any(isinstance(entry, dict) and entry.get("name") == model for entry in models)


_RETRYABLE_4XX = frozenset({408, 429})


_HTTP_ERROR_RE = re.compile(r"http-error-(\d{3})\b")


def _http_status(message: str) -> int | None:
    """The status code from _ollama_request's "http-error-<code>", or None."""
    match = _HTTP_ERROR_RE.match(message)
    return int(match.group(1)) if match else None


def _call_ollama_generate(host: str, body: dict[str, object], timeout: float) -> dict[str, object]:
    """Call /api/generate and classify the failure per contract.retry_map.

    HTTP 404 -> terminal-model-not-found (a missing model stays missing on
    retry). 5xx, 408 (request timeout) and 429 (too many requests) are
    server-side or transient conditions, as is any connection-level failure
    (refused, timeout): they are re-raised as QwenTransientError so the
    caller reports a plain, retryable failure. Every other status (400, 401,
    403, ...) means the request itself was refused; re-sending the same
    request cannot fix it, so it is terminal-ollama-request-rejected rather
    than burning retry attempts.

    _ollama_request translates urlopen's errors before they reach here:
    HTTPError becomes QwenGuardError("http-error-<code>") and URLError
    becomes ConnectionError. A socket timeout during resp.read() escapes
    as a bare TimeoutError, which the OSError branch covers. A cut-off reply
    raises http.client.HTTPException (e.g. IncompleteRead), which is not an
    OSError; it is also mapped to QwenTransientError.
    """
    try:
        return _ollama_request(host, body, timeout)
    except QwenGuardError as exc:
        status = _http_status(str(exc))
        if status == 404:
            raise QwenGuardError("terminal-model-not-found") from exc
        if status is not None and (status >= 500 or status in _RETRYABLE_4XX):
            raise QwenTransientError(str(exc)) from exc
        raise QwenGuardError(f"terminal-ollama-request-rejected: {exc}") from exc
    except OSError as exc:
        # ConnectionError and TimeoutError are both OSError subclasses.
        raise QwenTransientError(str(exc)) from exc
    except http.client.HTTPException as exc:
        # IncompleteRead, BadStatusLine, RemoteDisconnected...: a cut-off or
        # garbled reply is a transport failure, retryable. Name only the type;
        # the exception text can carry partial response bytes.
        raise QwenTransientError(f"incomplete http response ({type(exc).__name__})") from exc

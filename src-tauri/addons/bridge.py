from __future__ import annotations

import base64
import json
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode

from analyzers import analyze_request, is_firebase_native_url
from mitmproxy import ctx, http

PREFIX = "APPDBG_EVENT:"
DEFAULT_BODY_LIMIT = 1_000_000
MAX_CONFIGURED_BODY_LIMIT = 100_000_000
REDACTED_VALUE = "••••••••"
_CAPTURED_METADATA_KEY = "appdbg_capture_enabled"

_SENSITIVE_HEADERS = {
    "authorization",
    "cookie",
    "proxy-authorization",
    "set-cookie",
    "x-api-key",
    "x-auth-token",
}

_SENSITIVE_KEYS = {
    "access_token",
    "api_key",
    "authorization",
    "client_secret",
    "cookie",
    "passcode",
    "passwd",
    "password",
    "refresh_token",
    "secret",
    "token",
}

_TEXT_MEDIA_TYPES = {
    "application/graphql",
    "application/javascript",
    "application/json",
    "application/sql",
    "application/x-javascript",
    "application/x-ndjson",
    "application/x-www-form-urlencoded",
    "application/xhtml+xml",
    "application/xml",
    "image/svg+xml",
}


def load(loader: Any) -> None:
    loader.add_option(
        name="appdbg_body_limit",
        typespec=int,
        default=DEFAULT_BODY_LIMIT,
        help="Maximum decoded request or response body bytes emitted by App Network Debugger.",
    )
    loader.add_option(
        name="appdbg_redact_sensitive",
        typespec=bool,
        default=True,
        help="Redact common credential headers and structured body fields.",
    )
    loader.add_option(
        name="appdbg_capture_state_file",
        typespec=str,
        default="",
        help="State file used to pause capture while keeping proxy forwarding active.",
    )
    loader.add_option(
        name="appdbg_passthrough_file",
        typespec=str,
        default="",
        help="File listing hosts whose TLS traffic is forwarded without interception.",
    )
    loader.add_option(
        name="appdbg_auto_passthrough_file",
        typespec=str,
        default="",
        help="Setting file; when enabled, hosts that reject the proxy certificate "
        "are added to the passthrough file.",
    )


def emit(payload: dict[str, Any]) -> None:
    message = PREFIX + json.dumps(
        payload,
        # Keep the stdout protocol ASCII-only. On Windows, a redirected Python
        # stdout commonly uses cp1252, which would otherwise encode characters
        # such as the redaction bullets into bytes that are not valid UTF-8.
        ensure_ascii=True,
        separators=(",", ":"),
    )
    try:
        print(message, flush=True)
    except BrokenPipeError:
        # The desktop backend may close stdout while mitmdump is shutting down.
        return


def _configured_redaction() -> bool:
    try:
        return bool(ctx.options.appdbg_redact_sensitive)
    except (AttributeError, RuntimeError):
        return True


def _capture_enabled() -> bool:
    try:
        state_file = str(ctx.options.appdbg_capture_state_file).strip()
    except (AttributeError, RuntimeError):
        return True
    if not state_file:
        return True
    try:
        return Path(state_file).read_text(encoding="ascii").strip() == "enabled"
    except OSError:
        # Keep forwarding traffic, but fail closed for capture if the desktop
        # control file becomes unavailable.
        return False


def _set_flow_capture_state(flow: http.HTTPFlow, enabled: bool) -> None:
    metadata = getattr(flow, "metadata", None)
    if metadata is None:
        metadata = {}
        flow.metadata = metadata
    metadata[_CAPTURED_METADATA_KEY] = enabled


def _flow_is_captured(flow: http.HTTPFlow) -> bool:
    metadata = getattr(flow, "metadata", None)
    if metadata is None:
        return True
    return bool(metadata.get(_CAPTURED_METADATA_KEY, True))


def serialize_headers(
    headers: http.Headers,
    redact_sensitive: bool | None = None,
) -> list[list[str]]:
    should_redact = (
        _configured_redaction() if redact_sensitive is None else redact_sensitive
    )
    return [
        [
            name,
            REDACTED_VALUE
            if should_redact and name.lower() in _SENSITIVE_HEADERS
            else value,
        ]
        for name, value in headers.items(multi=True)
    ]


def _configured_body_limit() -> int:
    try:
        configured = int(ctx.options.appdbg_body_limit)
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return DEFAULT_BODY_LIMIT

    if configured <= 0:
        return DEFAULT_BODY_LIMIT

    return min(configured, MAX_CONFIGURED_BODY_LIMIT)


def _media_type(content_type: str) -> str:
    return content_type.partition(";")[0].strip().lower()


def _is_textual(content_type: str) -> bool:
    media_type = _media_type(content_type)
    return (
        media_type.startswith("text/")
        or media_type in _TEXT_MEDIA_TYPES
        or media_type.endswith("+json")
        or media_type.endswith("+xml")
    )


def _charset(content_type: str) -> str:
    for parameter in content_type.split(";")[1:]:
        name, separator, value = parameter.partition("=")
        if separator and name.strip().lower() == "charset":
            return value.strip().strip("\"'") or "utf-8"
    return "utf-8"


def _decoded_content(message: http.Message, raw: bytes) -> bytes:
    try:
        decoded = message.get_content(strict=False)
    except (ValueError, TypeError):
        decoded = None
    return decoded if decoded is not None else raw


_BINARY_CONTROL_CHARS = frozenset(chr(code) for code in range(32) if chr(code) not in "\t\n\r")


def _decode_text(content: bytes, content_type: str) -> str | None:
    # Some SDKs (e.g. Firebase /sdk-exp) send protobuf under a text content type;
    # emit those as base64 so the bytes are not lost to replacement characters.
    try:
        text = content.decode(_charset(content_type))
    except LookupError:
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            return None
    except UnicodeDecodeError:
        return None
    if any(char in _BINARY_CONTROL_CHARS for char in text):
        return None
    return text


def _redact_json_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: (
                REDACTED_VALUE
                if str(key).lower() in _SENSITIVE_KEYS
                else _redact_json_value(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_json_value(item) for item in value]
    return value


def _redact_text(text: str, content_type: str) -> str:
    media_type = _media_type(content_type)
    if "json" in media_type or media_type.endswith("+json"):
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return "[Invalid JSON hidden because sensitive-data redaction is enabled]"
        return json.dumps(
            _redact_json_value(parsed),
            ensure_ascii=False,
            separators=(",", ":"),
        )

    if media_type == "application/x-www-form-urlencoded":
        redacted_lines: list[str] = []
        for line in text.split("\n"):
            entries = [
                (
                    key,
                    REDACTED_VALUE if key.lower() in _SENSITIVE_KEYS else value,
                )
                for key, value in parse_qsl(line, keep_blank_values=True)
            ]
            redacted_lines.append(urlencode(entries))
        return "\n".join(redacted_lines)

    return text


def serialize_body(
    message: http.Message | None,
    body_limit: int | None = None,
    redact_sensitive: bool | None = None,
) -> dict[str, Any] | None:
    if message is None or message.raw_content is None:
        return None

    raw = message.raw_content
    content_type = message.headers.get("content-type", "")
    content = _decoded_content(message, raw)
    original_size = len(content)
    limit = body_limit if body_limit is not None else _configured_body_limit()
    limit = max(1, min(limit, MAX_CONFIGURED_BODY_LIMIT))
    should_redact = (
        _configured_redaction() if redact_sensitive is None else redact_sensitive
    )
    request_url = getattr(message, "pretty_url", "")
    force_base64 = bool(request_url) and is_firebase_native_url(request_url)

    text = None
    if not force_base64 and _is_textual(content_type):
        text = _decode_text(content, content_type)

    if text is not None:

        if should_redact:
            text = _redact_text(text, content_type)

        encoded_text = text.encode("utf-8")
        limited_text = encoded_text[:limit].decode("utf-8", errors="replace")

        return {
            "format": "text",
            "contentType": content_type,
            "data": limited_text,
            "size": original_size,
            "truncated": original_size > limit or len(encoded_text) > limit,
        }

    limited = content[:limit]
    return {
        "format": "base64",
        "contentType": content_type,
        "data": base64.b64encode(limited).decode("ascii"),
        "size": original_size,
        "truncated": original_size > limit,
    }


def requestheaders(flow: http.HTTPFlow) -> None:
    enabled = _capture_enabled()
    _set_flow_capture_state(flow, enabled)
    if not enabled:
        return
    request = flow.request
    emit(
        {
            "event": "request_started",
            "flowId": flow.id,
            "method": request.method,
            "url": request.pretty_url,
            "host": request.host,
            "port": request.port,
            "scheme": request.scheme,
            "httpVersion": request.http_version,
            "headers": serialize_headers(request.headers),
            "startedAt": request.timestamp_start,
        }
    )


def request(flow: http.HTTPFlow) -> None:
    if not _flow_is_captured(flow):
        return
    captured_request = flow.request
    content = (
        _decoded_content(captured_request, captured_request.raw_content)
        if captured_request.raw_content is not None
        else b""
    )
    body_limit = _configured_body_limit()
    analysis_content = content[:body_limit]
    analysis = analyze_request(
        captured_request.pretty_url,
        analysis_content,
        redact_sensitive=_configured_redaction(),
        content_truncated=len(content) > body_limit,
    )
    payload = {
        "event": "request_completed",
        "flowId": flow.id,
        "body": serialize_body(captured_request, body_limit=body_limit),
        "endedAt": captured_request.timestamp_end,
    }
    if analysis is not None:
        payload["analysis"] = analysis
    emit(payload)


def responseheaders(flow: http.HTTPFlow) -> None:
    if not _flow_is_captured(flow):
        return
    response = flow.response
    if response is None:
        return

    emit(
        {
            "event": "response_started",
            "flowId": flow.id,
            "statusCode": response.status_code,
            "reason": response.reason,
            "httpVersion": response.http_version,
            "headers": serialize_headers(response.headers),
            "startedAt": response.timestamp_start,
        }
    )


def response(flow: http.HTTPFlow) -> None:
    if not _flow_is_captured(flow):
        return
    captured_response = flow.response
    if captured_response is None:
        return

    started_at = flow.request.timestamp_start
    ended_at = captured_response.timestamp_end
    duration_ms = None
    if started_at is not None and ended_at is not None:
        duration_ms = round((ended_at - started_at) * 1000, 2)

    emit(
        {
            "event": "response_completed",
            "flowId": flow.id,
            "statusCode": captured_response.status_code,
            "body": serialize_body(captured_response),
            "endedAt": ended_at,
            "durationMs": duration_ms,
        }
    )


def error(flow: http.HTTPFlow) -> None:
    if not _flow_is_captured(flow):
        return
    emit(
        {
            "event": "flow_error",
            "flowId": flow.id,
            "message": str(flow.error) if flow.error else "Unknown error",
        }
    )


def websocket_message(flow: http.HTTPFlow) -> None:
    if not _flow_is_captured(flow) or not _capture_enabled():
        return
    websocket = flow.websocket
    if websocket is None or not websocket.messages:
        return

    message = websocket.messages[-1]
    if message.is_text:
        data = message.content.decode("utf-8", errors="replace")
        if _configured_redaction():
            try:
                parsed_data = json.loads(data)
            except json.JSONDecodeError:
                pass
            else:
                data = json.dumps(
                    _redact_json_value(parsed_data),
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
        data_format = "text"
    else:
        data = base64.b64encode(message.content).decode("ascii")
        data_format = "base64"

    emit(
        {
            "event": "websocket_message",
            "flowId": flow.id,
            "direction": (
                "client_to_server" if message.from_client else "server_to_client"
            ),
            "format": data_format,
            "data": data,
            "size": len(message.content),
            "timestamp": message.timestamp,
        }
    )


TLS_FAILURE_PREFIX = "TLS handshake failed: "
_passthrough_cache: tuple[str, float, frozenset[str]] = ("", -1.0, frozenset())


def normalize_passthrough_host(value: str) -> str:
    host = value.strip().lower().rstrip(".")
    if host.startswith("*."):
        host = host[2:]
    return host


def _passthrough_hosts() -> frozenset[str]:
    global _passthrough_cache
    try:
        path = str(ctx.options.appdbg_passthrough_file).strip()
    except (AttributeError, RuntimeError):
        return frozenset()
    if not path:
        return frozenset()
    try:
        modified = Path(path).stat().st_mtime
    except OSError:
        return frozenset()
    cached_path, cached_modified, cached_hosts = _passthrough_cache
    if cached_path == path and cached_modified == modified:
        return cached_hosts
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return cached_hosts if cached_path == path else frozenset()
    hosts = frozenset(
        host for host in (normalize_passthrough_host(line) for line in lines) if host
    )
    _passthrough_cache = (path, modified, hosts)
    return hosts


def host_is_passthrough(host: str | None, hosts: frozenset[str]) -> bool:
    """Match a host and every subdomain of a listed host."""
    if not host or not hosts:
        return False
    candidate = normalize_passthrough_host(host)
    return any(candidate == entry or candidate.endswith("." + entry) for entry in hosts)


def _connection_host(context: Any, sni: str | None) -> tuple[str, int]:
    address = getattr(getattr(context, "server", None), "address", None) or ("", 443)
    host = sni or str(address[0] or "")
    try:
        port = int(address[1])
    except (IndexError, TypeError, ValueError):
        port = 443
    return host, port


def tls_clienthello(data: Any) -> None:
    sni = getattr(data.client_hello, "sni", None)
    host, _port = _connection_host(data.context, sni)
    if host_is_passthrough(host, _passthrough_hosts()):
        # Forward the encrypted bytes untouched so apps that pin their
        # certificate keep working; the traffic is not decrypted or captured.
        data.ignore_connection = True


AUTO_PASSTHROUGH_NOTE = " Passed through automatically; the next connection is not decrypted."


def _auto_passthrough_enabled() -> bool:
    try:
        path = str(ctx.options.appdbg_auto_passthrough_file).strip()
    except (AttributeError, RuntimeError):
        return False
    if not path:
        return False
    try:
        return Path(path).read_text(encoding="ascii").strip() != "disabled"
    except FileNotFoundError:
        return True
    except (OSError, UnicodeDecodeError):
        return False


def _add_passthrough_host(host: str) -> bool:
    """Append a host to the passthrough file; returns True when it was added."""
    global _passthrough_cache
    try:
        path = str(ctx.options.appdbg_passthrough_file).strip()
    except (AttributeError, RuntimeError):
        return False
    if not path:
        return False
    entry = normalize_passthrough_host(host)
    if not entry or host_is_passthrough(entry, _passthrough_hosts()):
        return False
    try:
        existing = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        existing = ""
    except OSError:
        return False
    separator = "" if not existing or existing.endswith("\n") else "\n"
    try:
        Path(path).write_text(f"{existing}{separator}{entry}\n", encoding="utf-8")
    except OSError:
        return False
    _passthrough_cache = ("", -1.0, frozenset())
    return True


def tls_failed_client(data: Any) -> None:
    """Surface handshakes the client rejected (typically certificate pinning).

    With auto passthrough on, the host is also added to the passthrough list
    so the app's retry goes through untouched and it stays online.
    """
    message = str(getattr(data.conn, "error", None) or "")
    if message == "connection closed early":
        return
    host, port = _connection_host(data.context, getattr(data.conn, "sni", None))
    if not host:
        return
    added = _auto_passthrough_enabled() and _add_passthrough_host(host)
    if not _capture_enabled():
        return
    if added:
        message = (message or "the client closed the connection") + AUTO_PASSTHROUGH_NOTE
    started_at = getattr(data.conn, "timestamp_start", None) or time.time()
    flow_id = f"tls-{uuid.uuid4()}"
    authority = host if port == 443 else f"{host}:{port}"
    emit(
        {
            "event": "request_started",
            "flowId": flow_id,
            "method": "CONNECT",
            "url": f"https://{authority}/",
            "host": host,
            "port": port,
            "scheme": "https",
            "httpVersion": "TLS",
            "headers": [],
            "startedAt": started_at,
        }
    )
    emit(
        {
            "event": "flow_error",
            "flowId": flow_id,
            "message": TLS_FAILURE_PREFIX + (message or "the client closed the connection"),
        }
    )

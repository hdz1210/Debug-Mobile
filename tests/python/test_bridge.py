from __future__ import annotations

import contextlib
import gzip
import io
import json
import sys
import unittest
from base64 import b64encode
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from mitmproxy import http

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ADDON_DIRECTORY = PROJECT_ROOT / "src-tauri" / "addons"
FIXTURE_DIRECTORY = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(ADDON_DIRECTORY))

import bridge  # noqa: E402


def emitted_event(callback: Any, flow: Any) -> dict[str, Any]:
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        callback(flow)

    line = output.getvalue().strip()
    if not line.startswith(bridge.PREFIX):
        raise AssertionError(f"missing bridge prefix: {line!r}")
    return json.loads(line.removeprefix(bridge.PREFIX))


class BridgeTests(unittest.TestCase):
    def test_emit_protocol_is_ascii_safe_and_preserves_unicode(self) -> None:
        payload = {
            "event": "test",
            "redacted": bridge.REDACTED_VALUE,
            "label": "Tiếng Việt",
        }
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            bridge.emit(payload)

        line = output.getvalue().strip()
        line.encode("ascii")
        self.assertEqual(
            json.loads(line.removeprefix(bridge.PREFIX)),
            payload,
        )

    def test_load_registers_configurable_body_limit(self) -> None:
        loader = SimpleNamespace(options=[])
        loader.add_option = lambda **kwargs: loader.options.append(kwargs)

        bridge.load(loader)

        self.assertEqual(loader.options[0]["name"], "appdbg_body_limit")
        self.assertEqual(loader.options[0]["default"], 1_000_000)
        self.assertEqual(loader.options[1]["name"], "appdbg_redact_sensitive")
        self.assertTrue(loader.options[1]["default"])
        self.assertEqual(loader.options[2]["name"], "appdbg_capture_state_file")
        self.assertEqual(loader.options[2]["default"], "")
        self.assertEqual(loader.options[3]["name"], "appdbg_passthrough_file")
        self.assertEqual(loader.options[4]["name"], "appdbg_auto_passthrough_file")

    def test_paused_capture_suppresses_new_flow_events(self) -> None:
        request = http.Request.make("GET", "https://api.example.com/items")
        flow = SimpleNamespace(id="paused-flow", request=request, metadata={})
        output = io.StringIO()

        with (
            mock.patch.object(bridge, "_capture_enabled", return_value=False),
            contextlib.redirect_stdout(output),
        ):
            bridge.requestheaders(flow)
            bridge.request(flow)

        self.assertEqual(output.getvalue(), "")
        self.assertFalse(flow.metadata[bridge._CAPTURED_METADATA_KEY])

    def test_request_started_preserves_duplicate_headers(self) -> None:
        headers = http.Headers(
            [
                (b"content-type", b"application/json"),
                (b"x-trace", b"first"),
                (b"x-trace", b"second"),
            ]
        )
        request = http.Request.make(
            "POST",
            "https://api.example.com/login",
            content=b'{"email":"test@example.com"}',
            headers=headers,
        )
        flow = SimpleNamespace(id="flow-1", request=request)

        event = emitted_event(bridge.requestheaders, flow)

        self.assertEqual(event["event"], "request_started")
        self.assertEqual(event["flowId"], "flow-1")
        self.assertEqual(
            [entry for entry in event["headers"] if entry[0] == "x-trace"],
            [["x-trace", "first"], ["x-trace", "second"]],
        )

    def test_json_body_is_emitted_as_text(self) -> None:
        request = http.Request.make(
            "POST",
            "https://api.example.com/login",
            content='{"password":"secret"}',
            headers={"content-type": "application/json; charset=utf-8"},
        )

        body = bridge.serialize_body(request, body_limit=1_000)

        self.assertIsNotNone(body)
        self.assertEqual(body["format"], "text")
        self.assertEqual(body["data"], '{"password":"••••••••"}')
        self.assertFalse(body["truncated"])

    def test_sensitive_headers_and_form_fields_are_redacted(self) -> None:
        headers = http.Headers(
            [
                (b"authorization", b"Bearer secret"),
                (b"x-trace", b"safe"),
            ]
        )
        self.assertEqual(
            bridge.serialize_headers(headers),
            [["authorization", "••••••••"], ["x-trace", "safe"]],
        )

        request = http.Request.make(
            "POST",
            "https://api.example.com/login",
            content="email=test%40example.com&token=secret",
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
        body = bridge.serialize_body(request, body_limit=1_000)
        self.assertEqual(
            body["data"],
            "email=test%40example.com&token=%E2%80%A2%E2%80%A2%E2%80%A2%E2%80%A2"
            "%E2%80%A2%E2%80%A2%E2%80%A2%E2%80%A2",
        )

    def test_form_batch_redaction_preserves_line_boundaries(self) -> None:
        request = http.Request.make(
            "POST",
            "https://www.google-analytics.com/batch?v=1&tid=UA-TEST",
            content="t=event&ea=first&token=one\nt=event&ea=second&token=two",
            headers={"content-type": "application/x-www-form-urlencoded"},
        )

        body = bridge.serialize_body(request, body_limit=10_000)

        self.assertEqual(body["data"].count("\n"), 1)
        first, second = body["data"].split("\n")
        self.assertIn("ea=first", first)
        self.assertIn("ea=second", second)
        self.assertNotIn("one", body["data"])
        self.assertNotIn("two", body["data"])

    def test_binary_body_is_base64_encoded(self) -> None:
        request = http.Request.make(
            "POST",
            "https://api.example.com/upload",
            content=b"\x00\x01\x02\xff",
            headers={"content-type": "application/octet-stream"},
        )

        body = bridge.serialize_body(request, body_limit=1_000)

        self.assertIsNotNone(body)
        self.assertEqual(body["format"], "base64")
        self.assertEqual(body["data"], "AAEC/w==")
        self.assertEqual(body["size"], 4)

    def test_binary_body_with_form_content_type_is_base64_encoded(self) -> None:
        payload = b"\n\x22\n\x03ios\x22\x05vi-us8\xb1N\x12\x2c"
        request = http.Request.make(
            "POST",
            "https://app-analytics-services.com/sdk-exp",
            content=payload,
            headers={"content-type": "application/x-www-form-urlencoded"},
        )

        body = bridge.serialize_body(request, body_limit=1_000)

        self.assertEqual(body["format"], "base64")
        self.assertEqual(body["data"], b64encode(payload).decode("ascii"))

    def test_native_firebase_body_preserves_exact_decoded_bytes_as_base64(self) -> None:
        decoded = bytes.fromhex(
            (FIXTURE_DIRECTORY / "firebase_native_batch.hex").read_text(encoding="ascii")
        )
        request = http.Request.make(
            "POST",
            "https://app-measurement.com/a",
            content=b"",
            headers={
                "content-type": "application/x-www-form-urlencoded",
                "content-encoding": "gzip",
            },
        )
        request.raw_content = gzip.compress(decoded)

        body = bridge.serialize_body(request, body_limit=10_000)

        self.assertEqual(body["format"], "base64")
        self.assertEqual(body["data"], b64encode(decoded).decode("ascii"))
        self.assertEqual(body["size"], len(decoded))
        self.assertFalse(body["truncated"])

    def test_request_completed_includes_canonical_analytics_shape(self) -> None:
        decoded = bytes.fromhex(
            (FIXTURE_DIRECTORY / "firebase_native_batch.hex").read_text(encoding="ascii")
        )
        request = http.Request.make(
            "POST",
            "https://app-measurement.com/a",
            content=decoded,
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
        flow = SimpleNamespace(id="firebase-flow", request=request)

        event = emitted_event(bridge.request, flow)

        analysis = event["analysis"]
        self.assertEqual(
            {
                "providerId",
                "providerLabel",
                "serviceId",
                "serviceLabel",
                "protocol",
                "platform",
                "confidence",
                "status",
                "parserVersion",
                "tags",
                "bundles",
                "warnings",
            },
            set(analysis),
        )
        self.assertIsInstance(analysis["confidence"], float)
        bundle = analysis["bundles"][0]
        self.assertIsInstance(bundle["userProperties"], dict)
        self.assertIsInstance(bundle["consent"], dict)
        self.assertIsInstance(bundle["events"], list)
        analytics_event = bundle["events"][0]
        self.assertTrue(
            {"name", "timestampMs", "origin", "parameters", "items"}.issubset(
                set(analytics_event)
            )
        )

    def test_request_analysis_respects_the_capture_body_limit(self) -> None:
        decoded = bytes.fromhex(
            (FIXTURE_DIRECTORY / "firebase_native_batch.hex").read_text(encoding="ascii")
        )
        request = http.Request.make(
            "POST",
            "https://app-measurement.com/a",
            content=decoded,
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
        flow = SimpleNamespace(id="limited-flow", request=request)

        with mock.patch.object(bridge, "_configured_body_limit", return_value=24):
            event = emitted_event(bridge.request, flow)

        self.assertTrue(event["body"]["truncated"])
        self.assertEqual(event["body"]["size"], len(decoded))
        self.assertTrue(
            any("capture limit" in warning for warning in event["analysis"]["warnings"])
        )

    def test_body_limit_is_applied_before_encoding(self) -> None:
        response = http.Response.make(
            200,
            content=b"abcdefghij",
            headers={"content-type": "text/plain"},
        )

        body = bridge.serialize_body(response, body_limit=4)

        self.assertIsNotNone(body)
        self.assertEqual(body["data"], "abcd")
        self.assertEqual(body["size"], 10)
        self.assertTrue(body["truncated"])

    def test_missing_response_does_not_emit_or_crash(self) -> None:
        flow = SimpleNamespace(id="flow-2", response=None)
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            bridge.responseheaders(flow)
            bridge.response(flow)

        self.assertEqual(output.getvalue(), "")

    def test_response_completed_has_duration(self) -> None:
        request = http.Request.make("GET", "https://api.example.com/items")
        response = http.Response.make(
            200,
            content='{"items":[]}',
            headers={"content-type": "application/json"},
        )
        request.timestamp_start = 100.0
        response.timestamp_end = 100.25
        flow = SimpleNamespace(id="flow-3", request=request, response=response)

        event = emitted_event(bridge.response, flow)

        self.assertEqual(event["durationMs"], 250.0)
        self.assertEqual(event["body"]["data"], '{"items":[]}')

    def test_passthrough_matches_listed_hosts_and_subdomains(self) -> None:
        hosts = frozenset({"vietnamairlines.com"})
        self.assertTrue(bridge.host_is_passthrough("vietnamairlines.com", hosts))
        self.assertTrue(bridge.host_is_passthrough("API.VietnamAirlines.com", hosts))
        self.assertFalse(bridge.host_is_passthrough("notvietnamairlines.com", hosts))
        self.assertFalse(bridge.host_is_passthrough(None, hosts))

    def test_passthrough_file_is_reloaded_when_it_changes(self) -> None:
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "passthrough-hosts.txt"
            path.write_text("*.Example.com\n\n", encoding="utf-8")
            options = SimpleNamespace(appdbg_passthrough_file=str(path))
            with mock.patch.object(bridge.ctx, "options", options, create=True):
                self.assertEqual(bridge._passthrough_hosts(), frozenset({"example.com"}))
                path.write_text("other.test\n", encoding="utf-8")
                stat = path.stat()
                os.utime(path, (stat.st_atime, stat.st_mtime + 5))
                self.assertEqual(bridge._passthrough_hosts(), frozenset({"other.test"}))

    def test_clienthello_ignores_passthrough_hosts(self) -> None:
        context = SimpleNamespace(server=SimpleNamespace(address=("api.example.com", 443)))
        bypassed = SimpleNamespace(
            context=context,
            client_hello=SimpleNamespace(sni="api.example.com"),
            ignore_connection=False,
        )
        intercepted = SimpleNamespace(
            context=context,
            client_hello=SimpleNamespace(sni="cdn.other.com"),
            ignore_connection=False,
        )
        with mock.patch.object(
            bridge, "_passthrough_hosts", return_value=frozenset({"example.com"})
        ):
            bridge.tls_clienthello(bypassed)
            bridge.tls_clienthello(intercepted)

        self.assertTrue(bypassed.ignore_connection)
        self.assertFalse(intercepted.ignore_connection)

    def test_rejected_client_handshake_is_emitted_as_failed_flow(self) -> None:
        data = SimpleNamespace(
            conn=SimpleNamespace(
                sni="api.example.com",
                error="The client does not trust the proxy's certificate for api.example.com",
                timestamp_start=1_700_000_000.5,
            ),
            context=SimpleNamespace(server=SimpleNamespace(address=("api.example.com", 443))),
        )
        output = io.StringIO()
        with (
            mock.patch.object(bridge, "_capture_enabled", return_value=True),
            contextlib.redirect_stdout(output),
        ):
            bridge.tls_failed_client(data)

        started, failed = [
            json.loads(line.removeprefix(bridge.PREFIX))
            for line in output.getvalue().splitlines()
        ]
        self.assertEqual(started["event"], "request_started")
        self.assertEqual(started["method"], "CONNECT")
        self.assertEqual(started["url"], "https://api.example.com/")
        self.assertEqual(started["host"], "api.example.com")
        self.assertEqual(started["startedAt"], 1_700_000_000.5)
        self.assertEqual(failed["event"], "flow_error")
        self.assertEqual(failed["flowId"], started["flowId"])
        self.assertTrue(failed["message"].startswith(bridge.TLS_FAILURE_PREFIX))
        self.assertIn("does not trust", failed["message"])

    def test_early_close_and_paused_capture_emit_nothing(self) -> None:
        data = SimpleNamespace(
            conn=SimpleNamespace(sni="a.example.com", error="connection closed early"),
            context=SimpleNamespace(server=SimpleNamespace(address=("a.example.com", 443))),
        )
        output = io.StringIO()
        with (
            mock.patch.object(bridge, "_capture_enabled", return_value=True),
            contextlib.redirect_stdout(output),
        ):
            bridge.tls_failed_client(data)
        data.conn.error = "bad certificate"
        with (
            mock.patch.object(bridge, "_capture_enabled", return_value=False),
            contextlib.redirect_stdout(output),
        ):
            bridge.tls_failed_client(data)

        self.assertEqual(output.getvalue(), "")

    def _tls_failure(self, host: str, error: str = "bad certificate") -> Any:
        return SimpleNamespace(
            conn=SimpleNamespace(sni=host, error=error, timestamp_start=1.0),
            context=SimpleNamespace(server=SimpleNamespace(address=(host, 443))),
        )

    def test_auto_passthrough_adds_rejected_host_once(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            hosts_file = Path(directory) / "passthrough-hosts.txt"
            hosts_file.write_text("example.com", encoding="utf-8")
            options = SimpleNamespace(
                appdbg_passthrough_file=str(hosts_file),
                appdbg_auto_passthrough_file=str(Path(directory) / "missing.txt"),
            )
            output = io.StringIO()
            with (
                mock.patch.object(bridge.ctx, "options", options, create=True),
                mock.patch.object(bridge, "_capture_enabled", return_value=True),
                contextlib.redirect_stdout(output),
            ):
                bridge.tls_failed_client(self._tls_failure("api.pinned.test"))
                bridge.tls_failed_client(self._tls_failure("API.pinned.test"))
                bridge.tls_failed_client(self._tls_failure("cdn.example.com"))

            self.assertEqual(
                hosts_file.read_text(encoding="utf-8"),
                "example.com\napi.pinned.test\n",
            )
            messages = [
                json.loads(line.removeprefix(bridge.PREFIX)).get("message", "")
                for line in output.getvalue().splitlines()
            ]
            noted = [m for m in messages if m.endswith(bridge.AUTO_PASSTHROUGH_NOTE)]
            self.assertEqual(len(noted), 1)

    def test_auto_passthrough_can_be_disabled_and_still_runs_while_paused(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            hosts_file = Path(directory) / "passthrough-hosts.txt"
            setting = Path(directory) / "auto-passthrough.txt"
            setting.write_text("disabled\n", encoding="ascii")
            options = SimpleNamespace(
                appdbg_passthrough_file=str(hosts_file),
                appdbg_auto_passthrough_file=str(setting),
            )
            output = io.StringIO()
            with (
                mock.patch.object(bridge.ctx, "options", options, create=True),
                mock.patch.object(bridge, "_capture_enabled", return_value=False),
                contextlib.redirect_stdout(output),
            ):
                bridge.tls_failed_client(self._tls_failure("a.pinned.test"))
                self.assertFalse(hosts_file.exists())

                setting.write_text("enabled\n", encoding="ascii")
                bridge.tls_failed_client(self._tls_failure("a.pinned.test"))

            self.assertEqual(hosts_file.read_text(encoding="utf-8"), "a.pinned.test\n")
            self.assertEqual(output.getvalue(), "")


if __name__ == "__main__":
    unittest.main()

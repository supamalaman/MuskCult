#!/usr/bin/env python3
"""Behavioral tests for the Macro Launch hub."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import app


class HubServerCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self.tools_path = self.tmp / "tools.json"
        self.tools_path.write_text("[]\n")
        self._orig_config = app.CONFIG_PATH
        self._orig_launch = app.launch_tool
        app.CONFIG_PATH = self.tools_path
        app.launch_tool = lambda tool_id: {"ok": True, "opened": f"stub:{tool_id}"}
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        app.CONFIG_PATH = self._orig_config
        app.launch_tool = self._orig_launch
        self._tmpdir.cleanup()

    def request(self, path: str, *, method: str = "GET", headers: dict | None = None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            method=method,
            headers=headers or {},
        )
        try:
            with urllib.request.urlopen(req, timeout=2) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode()
            try:
                body = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                body = {"raw": raw}
            return exc.code, body

    def test_cross_origin_launch_is_rejected(self) -> None:
        code, body = self.request(
            "/api/launch/muskcult",
            method="POST",
            headers={
                "Host": f"127.0.0.1:{self.port}",
                "Origin": "http://evil.example",
            },
        )
        self.assertEqual(code, 403)
        self.assertIn("error", body)

    def test_cross_site_fetch_without_origin_is_rejected(self) -> None:
        code, _body = self.request(
            "/api/launch/muskcult",
            method="POST",
            headers={
                "Host": f"127.0.0.1:{self.port}",
                "Sec-Fetch-Site": "cross-site",
            },
        )
        self.assertEqual(code, 403)

    def test_foreign_host_is_rejected(self) -> None:
        code, _body = self.request(
            "/api/launch/muskcult",
            method="POST",
            headers={
                "Host": "rebind.example",
                "Origin": f"http://127.0.0.1:{self.port}",
            },
        )
        self.assertEqual(code, 403)

    def test_same_origin_launch_is_allowed(self) -> None:
        code, body = self.request(
            "/api/launch/muskcult",
            method="POST",
            headers={
                "Host": f"127.0.0.1:{self.port}",
                "Origin": f"http://127.0.0.1:{self.port}",
            },
        )
        self.assertEqual(code, 200)
        self.assertEqual(body["opened"], "stub:muskcult")

    def test_localhost_origin_is_allowed(self) -> None:
        code, body = self.request(
            "/api/launch/muskcult",
            method="POST",
            headers={
                "Host": f"localhost:{self.port}",
                "Origin": f"http://localhost:{self.port}",
            },
        )
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])

    def test_local_client_without_origin_is_allowed(self) -> None:
        code, body = self.request(
            "/api/launch/muskcult",
            method="POST",
            headers={"Host": f"127.0.0.1:{self.port}"},
        )
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])

    def test_malformed_tools_json_is_an_error_response(self) -> None:
        self.tools_path.write_text("{not json")
        code, body = self.request("/api/tools")
        self.assertEqual(code, 500)
        self.assertIn("tools.json", body.get("error", ""))
        # The hub stays up and answers a later request.
        self.tools_path.write_text("[]\n")
        code, body = self.request("/api/tools")
        self.assertEqual(code, 200)
        self.assertEqual(body, [])

    def test_non_array_tools_json_is_an_error_response(self) -> None:
        self.tools_path.write_text('{"id": "muskcult"}\n')
        code, body = self.request("/api/tools")
        self.assertEqual(code, 500)
        self.assertIn("tools.json", body.get("error", ""))

    def test_launch_with_malformed_tools_json_does_not_crash(self) -> None:
        app.launch_tool = self._orig_launch
        self.tools_path.write_text("{not json")
        code, body = self.request(
            "/api/launch/muskcult",
            method="POST",
            headers={
                "Host": f"127.0.0.1:{self.port}",
                "Origin": f"http://127.0.0.1:{self.port}",
            },
        )
        self.assertEqual(code, 500)
        self.assertIn("tools.json", body.get("error", ""))


class CommandLaunchTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self.tools_path = self.tmp / "tools.json"
        self._orig_config = app.CONFIG_PATH
        self._orig_popen = app.subprocess.Popen
        app.CONFIG_PATH = self.tools_path
        self.calls: list[tuple] = []

        def fake_popen(args, **kwargs):
            self.calls.append((args, kwargs))

            class Proc:
                returncode = 0

                def poll(self):
                    return 0

            return Proc()

        app.subprocess.Popen = fake_popen

    def tearDown(self) -> None:
        app.CONFIG_PATH = self._orig_config
        app.subprocess.Popen = self._orig_popen
        self._tmpdir.cleanup()

    def _write(self, tool: dict) -> None:
        self.tools_path.write_text(json.dumps([tool]))

    def test_list_command_runs_without_a_shell(self) -> None:
        self._write(
            {
                "id": "panels",
                "name": "Panels",
                "kind": "command",
                "target": ["python3", "app.py"],
                "cwd": str(self.tmp),
            }
        )
        result = app.launch_tool("panels")
        self.assertTrue(result["ok"])
        args, kwargs = self.calls[0]
        self.assertEqual(list(args), ["python3", "app.py"])
        self.assertIs(kwargs.get("shell"), False)

    def test_string_command_still_uses_the_shell(self) -> None:
        self._write(
            {
                "id": "panels",
                "name": "Panels",
                "kind": "command",
                "target": "python3 app.py",
                "cwd": str(self.tmp),
            }
        )
        app.launch_tool("panels")
        args, kwargs = self.calls[0]
        self.assertEqual(args, "python3 app.py")
        self.assertIs(kwargs.get("shell"), True)


class MuskCultStartTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self._orig = {
            "classify": app.classify_port,
            "which": app.shutil.which,
            "popen": app.subprocess.Popen,
            "sleep": app.time.sleep,
            "log": app.MUSKCULT_LOG,
            "attempts": app.MUSKCULT_START_ATTEMPTS,
        }
        app.MUSKCULT_LOG = self.tmp / "dev.log"
        app.MUSKCULT_START_ATTEMPTS = 5
        app.time.sleep = lambda *_a, **_k: None
        app.shutil.which = lambda _name: "/usr/bin/npm"
        app.classify_port = lambda: "down"
        self.popen_kwargs: dict = {}

    def tearDown(self) -> None:
        app.classify_port = self._orig["classify"]
        app.shutil.which = self._orig["which"]
        app.subprocess.Popen = self._orig["popen"]
        app.time.sleep = self._orig["sleep"]
        app.MUSKCULT_LOG = self._orig["log"]
        app.MUSKCULT_START_ATTEMPTS = self._orig["attempts"]
        self._tmpdir.cleanup()

    def test_exited_dev_server_is_an_error_with_its_output(self) -> None:
        app.classify_port = lambda: "down"

        def fake_popen(_args, **kwargs):
            self.popen_kwargs = kwargs
            out = kwargs.get("stdout")
            if hasattr(out, "write"):
                out.write(b"npm ERR! missing dependency react\n")

            class Proc:
                returncode = 1

                def poll(self):
                    return 1

            return Proc()

        app.subprocess.Popen = fake_popen
        with self.assertRaises(RuntimeError) as raised:
            app.ensure_muskcult()
        message = str(raised.exception)
        self.assertIn("missing dependency", message)
        self.assertNotEqual(self.popen_kwargs.get("stdout"), subprocess.DEVNULL)
        self.assertNotEqual(self.popen_kwargs.get("stderr"), subprocess.DEVNULL)

    def test_dev_server_that_never_listens_is_an_error(self) -> None:
        app.classify_port = lambda: "down"

        def fake_popen(_args, **kwargs):
            out = kwargs.get("stdout")
            if hasattr(out, "write"):
                out.write(b"still booting\n")

            class Proc:
                returncode = None

                def poll(self):
                    return None

            return Proc()

        app.subprocess.Popen = fake_popen
        with self.assertRaises(RuntimeError) as raised:
            app.ensure_muskcult()
        self.assertIn("5173", str(raised.exception))

    def test_ready_dev_server_returns_its_url(self) -> None:
        state = {"kind": "down"}

        def fake_popen(_args, **kwargs):
            state["kind"] = "muskcult"

            class Proc:
                returncode = None

                def poll(self):
                    return None

            return Proc()

        app.classify_port = lambda: state["kind"]
        app.subprocess.Popen = fake_popen
        self.assertEqual(app.ensure_muskcult(), app.MUSKCULT_URL)

    def test_another_server_on_the_port_is_not_reused(self) -> None:
        app.classify_port = lambda: "other"

        def fake_popen(*_args, **_kwargs):
            raise AssertionError("dev server should not start when the port is taken")

        app.subprocess.Popen = fake_popen
        with self.assertRaises(RuntimeError) as raised:
            app.ensure_muskcult()
        message = str(raised.exception)
        self.assertIn(str(app.MUSKCULT_PORT), message)
        self.assertIn("another", message.lower())


class PortProbeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._orig = app.urllib.request.urlopen

    def tearDown(self) -> None:
        app.urllib.request.urlopen = self._orig

    def _respond(self, status: int, body: bytes):
        class Resp:
            def __init__(self) -> None:
                self.status = status

            def read(self, _limit: int = -1) -> bytes:
                return body

            def __enter__(self):
                return self

            def __exit__(self, *_args) -> bool:
                return False

        app.urllib.request.urlopen = lambda *_a, **_k: Resp()

    def test_muskcult_title_counts_as_this_app(self) -> None:
        self._respond(200, b"<title>MuskCult \xe2\x80\x94 Music Video Maker</title>")
        self.assertEqual(app.classify_port(), "muskcult")
        self.assertTrue(app.muskcult_up())

    def test_unrelated_http_200_is_another_app(self) -> None:
        self._respond(200, b"<title>Some Other Dev Server</title>")
        self.assertEqual(app.classify_port(), "other")
        self.assertFalse(app.muskcult_up())

    def test_connection_failure_is_down(self) -> None:
        def boom(*_args, **_kwargs):
            raise OSError("connection refused")

        app.urllib.request.urlopen = boom
        self.assertEqual(app.classify_port(), "down")
        self.assertFalse(app.muskcult_up())


class HubPageTests(unittest.TestCase):
    def test_tool_card_text_is_not_interpolated_as_html(self) -> None:
        html = app.INDEX_HTML
        self.assertNotIn("${t.name}", html)
        self.assertNotIn("${t.blurb", html)
        self.assertNotIn("${t.id}", html)
        self.assertIn("textContent", html)

    def test_tool_tab_is_reserved_before_the_launch_request(self) -> None:
        script = app.INDEX_HTML.split("<script>", 1)[1]
        handler = script.split("addEventListener('click'", 1)[1].split("finally", 1)[0]
        self.assertLess(handler.find("window.open"), handler.find("await fetch"))
        self.assertIn("about:blank", handler)
        self.assertIn("createElement('a')", handler)

    def test_browser_open_can_be_suppressed(self) -> None:
        opened: list[str] = []
        original = app.webbrowser.open
        app.webbrowser.open = lambda url: opened.append(url)
        previous = os.environ.get("MACRO_LAUNCH_NO_BROWSER")
        try:
            os.environ["MACRO_LAUNCH_NO_BROWSER"] = "1"
            app.maybe_open_browser("http://127.0.0.1:8765/")
            self.assertEqual(opened, [])
            os.environ["MACRO_LAUNCH_NO_BROWSER"] = "0"
            app.maybe_open_browser("http://127.0.0.1:8765/")
            self.assertEqual(opened, ["http://127.0.0.1:8765/"])
        finally:
            app.webbrowser.open = original
            if previous is None:
                os.environ.pop("MACRO_LAUNCH_NO_BROWSER", None)
            else:
                os.environ["MACRO_LAUNCH_NO_BROWSER"] = previous


if __name__ == "__main__":
    unittest.main()

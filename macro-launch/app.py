#!/usr/bin/env python3
"""Macro Launch — local hub for MuskCult and other creative tools.

Serves a small web UI on http://127.0.0.1:8765 and can start MuskCult.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
CONFIG_PATH = ROOT / "tools.json"
HOST = "127.0.0.1"
PORT = 8765
MUSKCULT_PORT = 5173
MUSKCULT_URL = f"http://{HOST}:{MUSKCULT_PORT}/"
# Distinctive title from this repo's index.html. A bare HTTP 200 on the
# dev port is not enough: another app may already be listening there.
MUSKCULT_MARKER = "MuskCult — Music Video Maker"
MUSKCULT_LOG = ROOT / "muskcult-dev.log"
MUSKCULT_START_ATTEMPTS = 50
MUSKCULT_START_DELAY = 0.2
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class ToolsConfigError(RuntimeError):
    """tools.json is unreadable or not the expected shape."""


def load_tools() -> list[dict]:
    if not CONFIG_PATH.exists():
        return []
    try:
        data = json.loads(CONFIG_PATH.read_text())
    except json.JSONDecodeError as exc:
        raise ToolsConfigError(f"tools.json is not valid JSON: {exc}") from exc
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise ToolsConfigError("tools.json must be a JSON array of objects")
    return data


def classify_port() -> str:
    """What is listening on the MuskCult port: 'muskcult', 'other', or 'down'."""
    try:
        with urllib.request.urlopen(MUSKCULT_URL, timeout=1.2) as resp:
            if resp.status != 200:
                return "down"
            body = resp.read(16384)
    except Exception:
        return "down"
    text = body.decode("utf-8", errors="replace")
    if MUSKCULT_MARKER in text:
        return "muskcult"
    return "other"


def muskcult_up() -> bool:
    return classify_port() == "muskcult"


def _port_conflict() -> RuntimeError:
    return RuntimeError(
        f"Port {MUSKCULT_PORT} is in use by another application, not MuskCult. "
        "Stop that server before launching MuskCult."
    )


def _log_tail(path: Path, limit: int = 800) -> str:
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return ""
    text = text.strip()
    if len(text) > limit:
        text = text[-limit:]
    return text


def ensure_muskcult() -> str:
    state = classify_port()
    if state == "muskcult":
        return MUSKCULT_URL
    if state == "other":
        raise _port_conflict()

    npm = shutil.which("npm")
    if not npm:
        raise RuntimeError("npm not found — install Node.js to run MuskCult")

    MUSKCULT_LOG.parent.mkdir(parents=True, exist_ok=True)
    log_file = open(MUSKCULT_LOG, "ab", buffering=0)
    try:
        proc = subprocess.Popen(
            [npm, "run", "dev", "--", "--host", HOST, "--port", str(MUSKCULT_PORT)],
            cwd=str(REPO),
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except Exception:
        log_file.close()
        raise
    log_file.close()

    for _ in range(MUSKCULT_START_ATTEMPTS):
        state = classify_port()
        if state == "muskcult":
            return MUSKCULT_URL
        if state == "other":
            raise _port_conflict()
        code = proc.poll()
        if code is not None:
            detail = _log_tail(MUSKCULT_LOG)
            message = (
                f"MuskCult dev server exited with status {code} "
                f"before {MUSKCULT_URL} was ready"
            )
            if detail:
                message = f"{message}: {detail}"
            raise RuntimeError(message)
        time.sleep(MUSKCULT_START_DELAY)

    detail = _log_tail(MUSKCULT_LOG)
    message = f"MuskCult did not start at {MUSKCULT_URL}"
    if detail:
        message = f"{message}: {detail}"
    raise RuntimeError(message)


def launch_tool(tool_id: str) -> dict:
    tools = {t.get("id"): t for t in load_tools()}
    tool = tools.get(tool_id)
    if not tool:
        raise RuntimeError(f"Unknown tool: {tool_id}")

    kind = tool.get("kind", "url")

    if tool_id == "muskcult" or kind == "muskcult":
        url = ensure_muskcult()
        return {"ok": True, "opened": url}

    if kind == "url":
        return {"ok": True, "opened": tool["target"]}

    if kind == "command":
        target = tool["target"]
        cwd = tool.get("cwd")
        if cwd:
            cwd_path = Path(cwd).expanduser()
            if not cwd_path.exists():
                raise FileNotFoundError(f"Tool path not found: {cwd_path}")
            cwd = str(cwd_path)
        _spawn_command(target, cwd)
        return {"ok": True, "opened": "command"}

    raise RuntimeError(f"Unsupported kind: {kind}")


def _spawn_command(target: object, cwd: str | None) -> None:
    """Run a tool command. A list is argv and is never passed through a shell."""
    if isinstance(target, list):
        if not target or not all(isinstance(part, str) and part != "" for part in target):
            raise RuntimeError("command target list must be non-empty strings")
        subprocess.Popen(list(target), cwd=cwd, shell=False, start_new_session=True)
        return
    if isinstance(target, str):
        if not target.strip():
            raise RuntimeError("command target is empty")
        subprocess.Popen(target, cwd=cwd, shell=True, start_new_session=True)
        return
    raise RuntimeError("command target must be a string or a list of strings")


def _split_host(value: str) -> tuple[str, int | None] | None:
    value = value.strip()
    if not value:
        return None
    if value.startswith("["):
        end = value.find("]")
        if end == -1:
            return None
        host = value[1:end].lower()
        rest = value[end + 1 :]
        if not rest:
            return host, None
        if not rest.startswith(":"):
            return None
        try:
            return host, int(rest[1:])
        except ValueError:
            return None
    if value.count(":") > 1:
        return None
    host, sep, port_text = value.partition(":")
    if not sep:
        return host.lower(), None
    try:
        return host.lower(), int(port_text)
    except ValueError:
        return None


def launch_request_allowed(headers, *, port: int) -> bool:
    """POST /api/launch is only for this hub, opened on loopback.

    A page on another origin can otherwise ask the browser to POST here,
    and the command would run on the machine. Browsers send Origin on
    those requests; non-browser clients on the machine typically do not.
    """
    host_header = headers.get("Host")
    if not host_header:
        return False
    parsed_host = _split_host(host_header)
    if parsed_host is None:
        return False
    host, host_port = parsed_host
    if host not in _LOOPBACK_HOSTS:
        return False
    if host_port is not None and host_port != port:
        return False

    origin = headers.get("Origin")
    if origin is None:
        site = (headers.get("Sec-Fetch-Site") or "").strip().lower()
        return site in {"", "none", "same-origin"}

    origin_parts = urlparse(origin)
    if origin_parts.scheme != "http":
        return False
    origin_host = (origin_parts.hostname or "").lower()
    if origin_host not in _LOOPBACK_HOSTS:
        return False
    origin_port = origin_parts.port if origin_parts.port is not None else 80
    return origin_port == port


def maybe_open_browser(url: str) -> None:
    """Open the hub unless the caller (Macro.app) is opening it itself."""
    if os.environ.get("MACRO_LAUNCH_NO_BROWSER") == "1":
        return
    webbrowser.open(url)


INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Macro Launch</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,700;12..96,800&family=Sora:wght@400;600&display=swap" rel="stylesheet" />
  <style>
    :root {
      --bg: #e6e9ee;
      --ink: #12141a;
      --muted: #6b7385;
      --surface: rgba(255,255,255,.78);
      --line: rgba(18,20,26,.12);
      --accent: #ff3b1f;
      --cyan: #0a7ea4;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0; min-height: 100vh; font-family: Sora, system-ui, sans-serif;
      color: var(--ink);
      background:
        radial-gradient(ellipse 70% 45% at 8% -5%, rgba(255,59,31,.16), transparent 55%),
        radial-gradient(ellipse 55% 40% at 100% 0%, rgba(10,126,164,.18), transparent 50%),
        linear-gradient(165deg, #eef1f5, var(--bg) 45%, #d0d6e0);
    }
    main { max-width: 720px; margin: 0 auto; padding: 2.4rem 1.25rem 3rem; }
    .brand {
      font-family: "Bricolage Grotesque", Georgia, serif;
      font-weight: 800; font-size: clamp(2.4rem, 7vw, 3.6rem);
      letter-spacing: -.04em; line-height: .95; margin: 0;
    }
    .sub { color: var(--muted); margin: .7rem 0 1.6rem; max-width: 36ch; }
    .grid { display: grid; gap: .85rem; }
    .card {
      display: grid; grid-template-columns: 1fr auto; gap: .75rem; align-items: center;
      background: var(--surface); border: 1px solid var(--line); border-radius: 14px;
      padding: 1rem 1.05rem; backdrop-filter: blur(10px);
      box-shadow: 0 14px 40px rgba(18,20,26,.07);
    }
    .card h2 {
      font-family: "Bricolage Grotesque", Georgia, serif;
      font-size: 1.15rem; margin: 0 0 .2rem; letter-spacing: -.02em;
    }
    .card p { margin: 0; color: var(--muted); font-size: .86rem; line-height: 1.4; }
    button {
      border: 0; border-radius: 10px; padding: .7rem 1rem; font: inherit; font-weight: 600;
      background: var(--ink); color: #f5f6f8; cursor: pointer;
    }
    button:hover { transform: translateY(-1px); }
    button:disabled { opacity: .5; cursor: wait; transform: none; }
    .status {
      margin-top: 1.1rem; min-height: 1.2rem; color: var(--cyan); font-size: .84rem;
    }
    .foot { margin-top: 2rem; color: var(--muted); font-size: .75rem; }
  </style>
</head>
<body>
  <main>
    <p class="brand">Macro Launch</p>
    <p class="sub">One click into your creative tools. MuskCult is ready here.</p>
    <div class="grid" id="tools"></div>
    <p class="status" id="status"></p>
    <p class="foot">Edit <code>macro-launch/tools.json</code> to add more apps.</p>
  </main>
  <script>
    const statusEl = document.getElementById('status');
    async function load() {
      const res = await fetch('/api/tools');
      const tools = await res.json();
      const root = document.getElementById('tools');
      root.replaceChildren();
      if (!res.ok) {
        statusEl.textContent = (tools && tools.error) || 'Could not load tools.';
        return;
      }
      for (const tool of tools) {
        const card = document.createElement('article');
        card.className = 'card';
        const copy = document.createElement('div');
        const title = document.createElement('h2');
        title.textContent = tool.name || '';
        const blurb = document.createElement('p');
        blurb.textContent = tool.blurb || '';
        copy.append(title, blurb);
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = 'Launch';
        button.dataset.id = String(tool.id || '');
        button.addEventListener('click', async () => {
          // Open during the click, before any await, so popup blockers still allow it.
          const tab = window.open('about:blank', '_blank');
          button.disabled = true;
          statusEl.textContent = 'Starting ' + (tool.name || tool.id || 'tool') + '…';
          try {
            const launch = await fetch('/api/launch/' + encodeURIComponent(tool.id), { method: 'POST' });
            const data = await launch.json();
            if (!launch.ok) throw new Error(data.error || 'Launch failed');
            if (data.opened && data.opened.startsWith('http')) {
              if (tab) {
                tab.location.href = data.opened;
                statusEl.textContent = 'Opened ' + data.opened;
              } else {
                statusEl.replaceChildren();
                const link = document.createElement('a');
                link.href = data.opened;
                link.target = '_blank';
                link.rel = 'noopener noreferrer';
                link.textContent = 'Open ' + data.opened;
                statusEl.append('Popup blocked. ', link);
              }
            } else {
              if (tab) tab.close();
              statusEl.textContent = 'Launched.';
            }
          } catch (err) {
            if (tab) tab.close();
            statusEl.textContent = err.message || String(err);
          } finally {
            button.disabled = false;
          }
        });
        card.append(copy, button);
        root.appendChild(card);
      }
    }
    load();
  </script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:  # quieter
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _json(self, code: int, payload: dict | list) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _html(self, code: int, html: str) -> None:
        body = html.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._html(200, INDEX_HTML)
            return
        if path == "/api/tools":
            try:
                self._json(200, load_tools())
            except ToolsConfigError as exc:
                self._json(500, {"error": str(exc)})
            return
        if path == "/api/health":
            self._json(200, {"ok": True, "muskcult": muskcult_up()})
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path.startswith("/api/launch/"):
            port = int(self.server.server_address[1])
            if not launch_request_allowed(self.headers, port=port):
                self._json(403, {"error": "launch is only allowed from this hub on localhost"})
                return
            tool_id = unquote(path.rsplit("/", 1)[-1])
            try:
                result = launch_tool(tool_id)
                self._json(200, result)
            except Exception as exc:
                self._json(500, {"error": str(exc)})
            return
        self._json(404, {"error": "not found"})


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    url = f"http://{HOST}:{PORT}/"
    print(f"Macro Launch → {url}", flush=True)
    print("MuskCult is listed in tools.json. Ctrl+C to stop.", flush=True)

    def _open() -> None:
        time.sleep(0.4)
        maybe_open_browser(url)

    threading.Thread(target=_open, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBye.")
        server.shutdown()


if __name__ == "__main__":
    main()

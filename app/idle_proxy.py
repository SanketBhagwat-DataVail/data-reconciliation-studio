"""Idle proxy for a Databricks App managed by the App Cost Controller.

It runs your app on an internal port, sits in front of it on the public
port, remembers when a user last did something, and answers the
controller's GET /__idle check.

app.yaml:

    command: ["python", "idle_proxy.py", "streamlit", "run", "app.py"]

Everything after idle_proxy.py is your normal start command. The proxy
gives your app these environment variables, all set to the internal port:
DATABRICKS_APP_PORT, PORT, STREAMLIT_SERVER_PORT, GRADIO_SERVER_PORT.
An argument written as {port} is replaced with the internal port too, e.g.
    ["python", "idle_proxy.py", "uvicorn", "main:app", "--port", "{port}"]

Closing notice
  The controller sends its stop rule with each check (X-Idle-Window, X-Hold-Until,
  X-Warn-Seconds). The proxy adds one small script to the app's HTML pages that shows
  "closing in 0:25 ... Keep running" a few seconds before the app would be stopped.
  Your app's code is not changed.

What counts as activity
  * any HTTP request except /__idle*
  * a WebSocket message sent by the browser (an open, untouched tab is idle)
  * a busy signal from your own code, for background work:
        POST http://127.0.0.1:$IDLE_PROXY_PORT/__idle/busy?seconds=900
    accepted from localhost only.

Optional environment variables
  IDLE_PROXY_INNER_PORT   internal port (default: public port + 1)
  IDLE_IGNORE_PATHS       comma-separated path prefixes that do not count
                          as activity, e.g. /healthz,/metrics
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import time

from aiohttp import ClientSession, ClientTimeout, WSMsgType, web
from yarl import URL
import aiohttp

PUBLIC_PORT = int(os.environ.get("DATABRICKS_APP_PORT", "8000"))
INNER_PORT = int(os.environ.get("IDLE_PROXY_INNER_PORT", str(PUBLIC_PORT + 1)))
IGNORE = tuple(p.strip() for p in os.environ.get("IDLE_IGNORE_PATHS", "").split(",") if p.strip())
HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "content-length",
}
INNER = f"http://127.0.0.1:{INNER_PORT}"


class Activity:
    def __init__(self) -> None:
        self.started = time.time()
        self.last = self.started  # boot counts as activity: a fresh start gets a full idle window
        self.busy_until = 0.0
        # Stop rule, as last told by the controller's check
        self.window: float | None = None
        self.hold_until = 0.0
        self.warn = 30.0

    def touch(self) -> None:
        self.last = time.time()

    def stop_in(self) -> float | None:
        """Seconds until the controller would stop the app, if nobody uses it."""
        if self.window is None or time.time() < self.busy_until:
            return None
        return max(self.last + self.window, self.hold_until) - time.time()

    def report(self) -> dict:
        now = time.time()
        stop_in = self.stop_in()
        return {
            "idle_seconds": int(now - self.last),
            "last_activity": int(self.last),
            "busy": now < self.busy_until,
            "busy_until": int(self.busy_until),
            "uptime_seconds": int(now - self.started),
            "stop_in": None if stop_in is None else round(stop_in, 1),
            "warn_seconds": self.warn,
            "window_seconds": self.window,
        }


activity = Activity()


def counts(path: str) -> bool:
    return not path.startswith("/__idle") and not path.startswith(IGNORE)


def fwd_headers(headers) -> dict:
    return {k: v for k, v in headers.items() if k.lower() not in HOP_BY_HOP and k.lower() != "host"}


def _num(v: str | None) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except ValueError:
        return None


async def idle_status(request: web.Request) -> web.Response:
    # The controller's check carries its stop rule; the page's own polling does not.
    if (w := _num(request.headers.get("X-Idle-Window"))) is not None:
        activity.window = w
        activity.hold_until = _num(request.headers.get("X-Hold-Until")) or 0.0
        activity.warn = _num(request.headers.get("X-Warn-Seconds")) or activity.warn
    data = activity.report()
    data["app_up"] = await inner_up(request.app["client"])
    return web.json_response(data)


async def keep(request: web.Request) -> web.Response:
    """"Keep running" in the closing notice: counts as use."""
    activity.touch()
    return web.json_response(activity.report())


NOTICE_JS = r"""
(() => {
  if (window.__idleNotice) return; window.__idleNotice = true;
  let stopAt = null, warn = 30, windowMin = 15, bar = null, closed = false;
  const fmt = s => `${Math.floor(s / 60)}:${String(Math.max(0, Math.floor(s % 60))).padStart(2, "0")}`;
  function el() {
    if (bar) return bar;
    bar = document.createElement("div");
    bar.setAttribute("role", "alert");
    bar.style.cssText = "position:fixed;top:0;left:0;right:0;z-index:2147483647;display:flex;gap:12px;align-items:center;"
      + "justify-content:center;flex-wrap:wrap;padding:10px 16px;font:14px/1.4 system-ui,-apple-system,Segoe UI,sans-serif;"
      + "background:#fbf0d9;color:#5c3d00;border-bottom:1px solid #8a5a00;box-shadow:0 4px 14px rgba(0,0,0,.15)";
    document.body.appendChild(bar);
    return bar;
  }
  function hide() { if (bar) bar.style.display = "none"; }
  function show(left) {
    const b = el(); b.style.display = "flex";
    if (left <= 0) {
      closed = true;
      b.innerHTML = `<span>This app was closed after ${windowMin} minutes without use, to save cost. Start it again from the App Cost Controller.</span>`;
      return;
    }
    b.innerHTML = `<span>This app hasn't been used for a while and will close in <b>${fmt(left)}</b> to save cost.</span>`
      + `<button type="button" style="font:inherit;padding:5px 12px;border-radius:6px;border:1px solid #1f4e8c;background:#1f4e8c;color:#fff;cursor:pointer">Keep running</button>`;
    b.querySelector("button").onclick = async () => {
      try { await fetch("/__idle/keep", { method: "POST", credentials: "same-origin" }); } catch (e) {}
      stopAt = null; hide(); poll();
    };
  }
  function tick() {
    if (closed) return;
    if (stopAt === null) return hide();
    const left = (stopAt - Date.now()) / 1000;
    left <= warn ? show(left) : hide();
  }
  async function poll() {
    if (closed) return;
    try {
      const r = await fetch("/__idle", { credentials: "same-origin", cache: "no-store" });
      const d = await r.json();
      warn = d.warn_seconds || warn;
      if (d.window_seconds) windowMin = Math.round(d.window_seconds / 60);
      stopAt = d.stop_in == null ? null : Date.now() + d.stop_in * 1000;
    } catch (e) { /* app closing or offline: keep the last countdown */ }
    tick();
  }
  document.addEventListener("DOMContentLoaded", poll);
  if (document.readyState !== "loading") poll();
  setInterval(poll, 5000);
  setInterval(tick, 1000);
})();
"""


async def notice_js(request: web.Request) -> web.Response:
    return web.Response(text=NOTICE_JS, content_type="application/javascript",
                        headers={"Cache-Control": "no-store"})


NOTICE_TAG = b'<script src="/__idle/notice.js" defer></script>'


def inject(html: bytes) -> bytes:
    i = html.lower().rfind(b"</body>")
    return html[:i] + NOTICE_TAG + html[i:] if i >= 0 else html + NOTICE_TAG


async def busy(request: web.Request) -> web.Response:
    # Only the app itself may claim to be busy: direct localhost calls, never via the Databricks proxy.
    if request.remote not in ("127.0.0.1", "::1") or "X-Forwarded-For" in request.headers:
        return web.json_response({"error": "localhost only"}, status=403)
    seconds = max(0, min(int(request.query.get("seconds", "600")), 24 * 3600))
    activity.busy_until = max(activity.busy_until, time.time() + seconds)
    activity.touch()
    return web.json_response(activity.report())


async def inner_up(client: ClientSession) -> bool:
    try:
        async with client.get(INNER + "/", timeout=ClientTimeout(total=3), allow_redirects=False):
            return True
    except Exception:
        return False


async def proxy(request: web.Request) -> web.StreamResponse:
    if counts(request.path):
        activity.touch()
    if request.headers.get("Upgrade", "").lower() == "websocket":
        return await proxy_ws(request)

    client: ClientSession = request.app["client"]
    body = request.content if request.body_exists else None
    headers = fwd_headers(request.headers)
    page = request.method == "GET" and "text/html" in request.headers.get("Accept", "")
    if page:  # a browser loading a page: get it uncompressed so the closing notice can be added
        headers = {k: v for k, v in headers.items() if k.lower() != "accept-encoding"}
    try:
        async with client.request(
            request.method, URL(INNER + str(request.rel_url), encoded=True),
            headers=headers, data=body, allow_redirects=False,
        ) as upstream:
            if (page and upstream.status == 200 and upstream.content_type == "text/html"
                    and "Content-Encoding" not in upstream.headers):
                html = inject(await upstream.read())
                out = web.Response(status=200, body=html)
                for k, v in upstream.headers.items():
                    if k.lower() not in HOP_BY_HOP:
                        out.headers.add(k, v)
                return out
            resp = web.StreamResponse(status=upstream.status, reason=upstream.reason)
            for k, v in upstream.headers.items():
                if k.lower() not in HOP_BY_HOP:
                    resp.headers.add(k, v)
            await resp.prepare(request)
            async for chunk in upstream.content.iter_any():
                await resp.write(chunk)
            await resp.write_eof()
            return resp
    except aiohttp.ClientConnectorError:
        return web.Response(status=502, text="App is starting, refresh in a few seconds.")
    finally:
        if counts(request.path):
            activity.touch()  # long requests (e.g. LLM calls) count until they finish


async def proxy_ws(request: web.Request) -> web.WebSocketResponse:
    client: ClientSession = request.app["client"]
    protocols = [p.strip() for p in request.headers.get("Sec-WebSocket-Protocol", "").split(",") if p.strip()]
    headers = {k: v for k, v in fwd_headers(request.headers).items()
               if not k.lower().startswith("sec-websocket")}
    async with client.ws_connect(
        URL(INNER.replace("http", "ws", 1) + str(request.rel_url), encoded=True),
        headers=headers, protocols=protocols, autoping=True, max_msg_size=0,
    ) as upstream:
        browser = web.WebSocketResponse(protocols=protocols, autoping=True, max_msg_size=0)
        await browser.prepare(request)

        async def browser_to_app():
            async for msg in browser:
                if msg.type == WSMsgType.TEXT:
                    activity.touch()
                    await upstream.send_str(msg.data)
                elif msg.type == WSMsgType.BINARY:
                    activity.touch()
                    await upstream.send_bytes(msg.data)
            await upstream.close()

        async def app_to_browser():
            async for msg in upstream:  # server pushes do not count as activity
                if msg.type == WSMsgType.TEXT:
                    await browser.send_str(msg.data)
                elif msg.type == WSMsgType.BINARY:
                    await browser.send_bytes(msg.data)
            await browser.close()

        tasks = [asyncio.create_task(browser_to_app()), asyncio.create_task(app_to_browser())]
        _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        return browser


async def run(cmd: list[str]) -> int:
    env = dict(os.environ)
    for key in ("DATABRICKS_APP_PORT", "PORT", "STREAMLIT_SERVER_PORT", "GRADIO_SERVER_PORT"):
        env[key] = str(INNER_PORT)
    env["IDLE_PROXY_PORT"] = str(PUBLIC_PORT)
    cmd = [a.replace("{port}", str(INNER_PORT)) for a in cmd]
    child = await asyncio.create_subprocess_exec(*cmd, env=env)

    app = web.Application(client_max_size=0)
    app["client"] = ClientSession(timeout=ClientTimeout(total=None, sock_connect=5), auto_decompress=False)
    app.router.add_get("/__idle", idle_status)
    app.router.add_post("/__idle/busy", busy)
    app.router.add_post("/__idle/keep", keep)
    app.router.add_get("/__idle/notice.js", notice_js)
    app.router.add_route("*", "/{tail:.*}", proxy)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PUBLIC_PORT).start()
    print(f"[idle_proxy] :{PUBLIC_PORT} -> :{INNER_PORT}  {' '.join(cmd)}", flush=True)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, child.terminate)
        except (NotImplementedError, RuntimeError):  # Windows, for local testing
            pass
    code = await child.wait()
    await app["client"].close()
    await runner.cleanup()
    return code


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: python idle_proxy.py <your app's start command...>")
    sys.exit(asyncio.run(run(sys.argv[1:])))

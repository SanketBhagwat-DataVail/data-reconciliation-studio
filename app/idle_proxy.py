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
import math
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
        n = float(v) if v not in (None, "") else None
    except ValueError:
        return None
    return n if n is not None and math.isfinite(n) else None   # "nan"/"inf" would break the page's JSON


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
  // Same look as the App Cost Controller (dark tokens, all text WCAG AA). It lives in a shadow root,
  // so the app's own CSS can't change it and it can't change the app.
  const CSS = `
    :host { all: initial; }
    .card { box-sizing: border-box; position: fixed; top: 16px; left: 50%; transform: translateX(-50%); z-index: 2147483647;
      display: flex; align-items: center; gap: 12px; flex-wrap: wrap; width: max-content; max-width: calc(100vw - 32px);
      padding: 12px 12px 12px 16px; border-radius: 12px; border: 1px solid #2E3D5C; border-left: 3px solid #F59E0B;
      background: #111A2E; color: #E6EDF7; box-shadow: 0 12px 32px rgba(0,0,0,.45), 0 2px 6px rgba(0,0,0,.35);
      font: 14px/1.45 "Inter", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; -webkit-font-smoothing: antialiased;
      animation: drop .2s cubic-bezier(.4,0,.2,1); }
    .card.closed { border-left-color: #F87171; }
    .mark { width: 28px; height: 28px; flex: none; }
    .ic { width: 18px; height: 18px; flex: none; fill: none; stroke: #F59E0B; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
    .closed .ic { stroke: #F87171; }
    .text { flex: 1 1 260px; min-width: 0; }
    .text small { display: block; color: #93A3BC; font-size: 12px; }
    b { font-weight: 650; color: #F59E0B; font-variant-numeric: tabular-nums; }
    button { font: inherit; font-size: 13px; font-weight: 600; height: 34px; padding: 0 16px; border-radius: 10px; cursor: pointer;
      border: 1px solid #F59E0B; background: #F59E0B; color: #1D1505; }
    button:hover { background: #FBBF24; border-color: #FBBF24; }
    button:focus-visible { outline: 2px solid #10B981; outline-offset: 2px; }
    @keyframes drop { from { opacity: 0; transform: translate(-50%, -8px); } to { opacity: 1; transform: translate(-50%, 0); } }
    @media (prefers-reduced-motion: reduce) { .card { animation: none; } }
    @media (max-width: 560px) { .card { top: 8px; } .ic { display: none; } button { flex: 1; height: 44px; } }`;
  const MARK = `<svg class="mark" viewBox="0 0 64 64" aria-hidden="true"><defs><linearGradient id="g" x1="0" y1="0" x2="64" y2="64" gradientUnits="userSpaceOnUse">`
    + `<stop offset="0" stop-color="#10B981"/><stop offset="1" stop-color="#06B6D4"/></linearGradient></defs><rect width="64" height="64" rx="15" fill="url(#g)"/>`
    + `<g fill="none" stroke="#fff" stroke-linecap="round" stroke-width="5.5"><path d="M19.98 46.02A17 17 0 0 1 26.19 18.02"/><path d="M37.81 18.02A17 17 0 0 1 44.02 46.02"/>`
    + `<path d="M32 12.5V23.5"/><path d="M32 34L21 38" stroke-width="4.5"/></g><circle cx="32" cy="34" r="4" fill="#fff"/></svg>`;
  const WARN = `<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg>`;
  let card = null;
  function el() {
    if (bar) return card;
    bar = document.createElement("div");
    bar.id = "app-cost-controller-notice";
    const root = bar.attachShadow({ mode: "open" });
    root.innerHTML = `<style>${CSS}</style><div class="card" role="alert"></div>`;
    card = root.querySelector(".card");
    document.body.appendChild(bar);
    return card;
  }
  function hide() { if (bar) bar.style.display = "none"; }
  function show(left) {
    const b = el(); bar.style.display = "block";
    if (left <= 0) {
      closed = true;
      b.classList.add("closed");
      b.innerHTML = MARK + WARN + `<span class="text">This app was closed after ${windowMin} minutes without use, to save cost.`
        + `<small>Start it again from the App Cost Controller.</small></span>`;
      return;
    }
    const t = b.querySelector("b");
    if (t) { t.textContent = fmt(left); return; }   // only the countdown changes: keep focus on the button
    b.innerHTML = MARK + WARN + `<span class="text">This app hasn't been used for a while and will close in <b>${fmt(left)}</b>.`
      + `<small>Closing unused apps saves cost.</small></span><button type="button">Keep running</button>`;
    b.querySelector("button").onclick = async () => {
      try { await fetch("/__idle/keep", { method: "POST", credentials: "same-origin" }); } catch (e) {}
      stopAt = null; b.innerHTML = ""; hide(); poll();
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

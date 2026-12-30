"""Reproduce a stop of the app while Home Assistant's websocket reconnects.

The real application runs in a thread, as the browser tests run it, next to a
stand-in for Home Assistant that has its REST API but no websocket: every
websocket attempt fails and the connection keeps reconnecting.  The setup from
the Energy dashboard is then driven over the API (dashboard read, sensor
check, devices added and applied, a few reads after the reload), and the app
is stopped while CPU-bound processes keep the machine busy.  The timing lines
of ``stop()`` are printed per run.

Not a test (it starts the app several times): run it by hand,

    uv run python scripts/repro_stop_ha_reconnecting.py --runs 5 --load 8
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import http.server
import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

from nornwatt.server import Application

STATES = [{
    "entity_id": "sensor.grid_power", "state": "420",
    "attributes": {"unit_of_measurement": "W", "friendly_name": "Grid power", "device_class": "power"},
    "last_changed": "2026-11-24T12:00:00+00:00", "last_updated": "2026-11-24T12:00:00+00:00",
}]


class _FakeHomeAssistant(http.server.BaseHTTPRequestHandler):
    """Home Assistant's REST API as far as the app reads it.  Its websocket
    (``WS_MODE``): ``refused`` answers 404 (as in the browser tests), ``hang``
    accepts the connection and never answers the upgrade, ``silent``
    completes the upgrade and then never sends a message."""

    WS_MODE = "refused"
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        if self.path == "/api/websocket" and self.WS_MODE != "refused":
            if self.WS_MODE == "silent":
                key = self.headers.get("Sec-WebSocket-Key", "")
                accept = base64.b64encode(hashlib.sha1(
                    (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
                self.send_response(101)
                self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade")
                self.send_header("Sec-WebSocket-Accept", accept)
                self.end_headers()
                self.wfile.flush()
            time.sleep(600)
            return
        if self.path == "/api/states":
            body: object = STATES
        elif self.path.startswith("/api/states/"):
            match = [s for s in STATES if s["entity_id"] == self.path.rsplit("/", 1)[1]]
            body = match[0] if match else None
        elif self.path == "/api/":
            body = {"message": "API running."}
        else:
            body = None
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class _StopLines(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        if msg.startswith("Stopping:") or msg.startswith("Nornwatt stopped") or record.levelno >= logging.WARNING:
            self.lines.append(f"{record.levelname} {record.name}: {msg}")


def _one_run(ha_url: str, workdir: Path, stop_limit_s: float) -> tuple[float | None, list[str], str | None]:
    config = workdir / "config.yaml"
    config.write_text(f"backends:\n  homeassistant:\n    url: {ha_url}\n    token: ha-test-token\n")
    port = _free_port()
    os.environ["NORNWATT_PORT"] = str(port)
    os.environ["NORNWATT_DRY_RUN"] = "1"
    os.environ.pop("SUPERVISOR_TOKEN", None)
    os.environ.pop("NORNWATT_API_TOKEN", None)
    handler = _StopLines()
    root = logging.getLogger("nornwatt")
    root.addHandler(handler)
    app = Application(config_path=config, db_path=workdir / "data" / "history.db")
    loop = asyncio.new_event_loop()
    started = threading.Event()

    def run() -> None:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(app.start())
        started.set()
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert started.wait(60), "the app did not start"
    base = f"http://127.0.0.1:{port}"
    with httpx.Client(base_url=base, timeout=30) as http:
        deadline = time.monotonic() + 30
        while True:
            try:
                if http.get("/health").status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            assert time.monotonic() < deadline, "the API did not come up"
            time.sleep(0.1)
        # The setup page: the dashboard (one-off websocket), the sensor check
        # (starts the websocket and waits for its first sync), then the devices.
        http.get("/api/config/energy_dashboard")
        http.get("/api/config/sensor", params={"entity": "sensor.grid_power"})
        grid = {"id": "grid_meter", "category": "meter", "type": "homeassistant_sensor",
                "capabilities": {"power_w": {"entity": "sensor.grid_power"}}}
        resp = http.post("/api/config/setup", json={"tariffs": [], "devices": [grid]})
        if resp.status_code != 200:
            print("  setup refused:", resp.text[:300])
        # Reads right after the reload, some still running at the stop.
        for path in ("/api/config/energy_dashboard", "/api/config/entities", "/api/status"):
            http.get(path)
        threading.Thread(target=lambda: _quiet_get(base + "/api/config/sensor?entity=sensor.grid_power"),
                         daemon=True).start()
        time.sleep(0.2)
    t0 = time.monotonic()
    future = asyncio.run_coroutine_threadsafe(app.stop(), loop)
    try:
        future.result(stop_limit_s)
        took: float | None = time.monotonic() - t0
        hung = None
    except TimeoutError:
        took = None
        hung = app.stopping_step
    leftover = []
    if took is not None:
        leftover = asyncio.run_coroutine_threadsafe(_tasks(), loop).result(5)
    loop.call_soon_threadsafe(loop.stop)
    thread.join(10)
    root.removeHandler(handler)
    if leftover:
        handler.lines.append(f"tasks left after stop: {', '.join(leftover)}")
    return took, handler.lines, hung


async def _tasks() -> list[str]:
    me = asyncio.current_task()
    return sorted(t.get_name() for t in asyncio.all_tasks() if t is not me and not t.done())


def _quiet_get(url: str) -> None:
    try:
        httpx.get(url, timeout=30)
    except httpx.HTTPError:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--load", type=int, default=os.cpu_count() or 4, help="busy processes")
    parser.add_argument("--ws", choices=("refused", "hang", "silent"), default="refused",
                        help="what Home Assistant's websocket does")
    parser.add_argument("--limit", type=float, default=30.0, help="seconds stop may take (as the browser tests)")
    args = parser.parse_args()
    logging.getLogger().addHandler(logging.NullHandler())  # only the lines collected per run
    logging.getLogger("nornwatt").setLevel(logging.DEBUG)
    _FakeHomeAssistant.WS_MODE = args.ws
    ha = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeHomeAssistant)
    threading.Thread(target=ha.serve_forever, daemon=True).start()
    ha_url = f"http://127.0.0.1:{ha.server_address[1]}"
    busy = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(args.load)]
    print(f"{os.cpu_count()} CPUs, {args.load} busy processes, {args.runs} runs, websocket {args.ws}")
    worst = 0.0
    try:
        for n in range(1, args.runs + 1):
            with tempfile.TemporaryDirectory() as tmp:
                took, lines, hung = _one_run(ha_url, Path(tmp), args.limit)
            print(f"run {n}: " + (f"stop took {took:.2f} s" if took is not None
                                  else f"stop did NOT finish in {args.limit:.0f} s, at step {hung!r}"))
            for line in lines:
                print("   ", line)
            worst = max(worst, took if took is not None else float("inf"))
    finally:
        for p in busy:
            p.terminate()
        ha.shutdown()
    return 0 if worst < args.limit else 1


if __name__ == "__main__":
    sys.exit(main())

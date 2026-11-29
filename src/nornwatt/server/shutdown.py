"""Ends the API's open requests when the server stops.

uvicorn waits for open requests before it exits and, when they outlast its
timeout, cancels them and logs each one as an "Exception in ASGI application"
with a full traceback.  A request that is still open at shutdown is no error:
this middleware keeps track of the open requests, so that ``Application``
can end them itself, each with a proper end of its response, and name them
in one log line.
"""

from __future__ import annotations

import asyncio
import logging

from starlette.types import ASGIApp, Message, Receive, Scope, Send

_log = logging.getLogger(__name__)


class ShutdownMiddleware:
    """Pure ASGI middleware; add it outermost."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app
        self._stopping = False
        # Open requests: their task and (method, path).
        self._open: dict[asyncio.Task, tuple[str, str]] = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        task = asyncio.current_task()
        if scope["type"] != "http" or task is None:
            await self._app(scope, receive, send)
            return

        started = finished = False

        async def tracking_send(message: Message) -> None:
            nonlocal started, finished
            if message["type"] == "http.response.start":
                started = True
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                finished = True
            await send(message)

        self._open[task] = (scope.get("method", "GET"), scope.get("path", ""))
        try:
            await self._app(scope, receive, tracking_send)
        except asyncio.CancelledError:
            if not self._stopping:
                raise
            # Ended by the shutdown: finish the response so the server sees an
            # ordinary end of the request.
            task.uncancel()
            if not started:
                await send({
                    "type": "http.response.start", "status": 503,
                    "headers": [(b"content-length", b"0"), (b"connection", b"close")],
                })
            if not finished:
                await send({"type": "http.response.body", "body": b"", "more_body": False})
        finally:
            self._open.pop(task, None)

    async def end_open_requests(self, grace_s: float, streams: tuple[str, ...] = ()) -> None:
        """Give the open requests *grace_s* to finish, then cancel the rest.

        Requests to one of the paths in *streams* are open by design (an MCP
        client holds a ``subscriptions/listen`` stream for as long as it is
        connected): they are ended at once and are nothing to report.
        """
        self._stopping = True
        for task, (_method, path) in list(self._open.items()):
            if path in streams:
                task.cancel()
        deadline = asyncio.get_running_loop().time() + grace_s
        while self._open and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.05)
        if not self._open:
            return
        _log.warning(
            "API requests still open after %.0f s, ended: %s",
            grace_s, ", ".join(sorted(f"{m} {p}" for m, p in self._open.values())),
        )
        for task in list(self._open):
            task.cancel()

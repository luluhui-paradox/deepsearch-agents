"""WebSocket event transport for agent execution."""

import asyncio
import datetime
from typing import Any

from fastapi import WebSocket


def create_monitor_payload(
    event_type: str,
    message: str,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the stable WebSocket payload consumed by the frontend."""
    return {
        "type": "monitor_event",
        "event": event_type,
        "message": message,
        "data": data or {},
        "timestamp": datetime.datetime.now().astimezone().isoformat(),
    }


class ConnectionManager:
    """Route monitor events to the WebSocket associated with a thread."""

    def __init__(self) -> None:
        self.active_connections: dict[str, WebSocket] = {}
        self.loop: asyncio.AbstractEventLoop | None = None

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Bind the event loop used to send WebSocket messages."""
        self.loop = loop
        print(f"[Monitor] ConnectionManager manually bound to loop: {id(self.loop)}")

    def publish(
        self,
        thread_id: str,
        event_type: str,
        message: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        """Publish one event to the connection for a specific thread."""
        payload = create_monitor_payload(event_type, message, data)
        print(f"\n[Monitor:{event_type}] {message}")

        manager_loop = self.loop
        if not manager_loop:
            return

        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None

        coroutine = self.send_to_thread(payload, thread_id)
        if current_loop and current_loop == manager_loop:
            current_loop.create_task(coroutine)
            return

        try:
            asyncio.run_coroutine_threadsafe(coroutine, manager_loop)
        except RuntimeError as exc:
            print(f"[Monitor] WebSocket scheduling failed: {exc}")

    async def connect(self, websocket: WebSocket, thread_id: str) -> None:
        """Accept and register a WebSocket connection."""
        await websocket.accept()
        self.active_connections[thread_id] = websocket
        print(f"Client connected: {thread_id}")

    def disconnect(self, websocket: WebSocket, thread_id: str) -> None:
        """Remove the current connection without deleting a newer replacement."""
        if self.active_connections.get(thread_id) is websocket:
            del self.active_connections[thread_id]
            print(f"Client disconnected: {thread_id}")
        else:
            print(f"Stale websocket disconnected, current connection kept: {thread_id}")

    async def send_personal_message(self, message: str, websocket: WebSocket) -> None:
        """Send a plain-text message to one WebSocket."""
        await websocket.send_text(message)

    async def send_to_thread(self, message: dict[str, Any], thread_id: str) -> None:
        """Send a JSON message to the connection for one thread."""
        if thread_id in self.active_connections:
            websocket = self.active_connections[thread_id]
            await websocket.send_json(message)


manager = ConnectionManager()

"""Thread-safe async WebSocket ConnectionManager for real-time multi-user sync."""
import asyncio
import threading
from collections import deque
from datetime import datetime, timezone
from typing import Any, Deque, Dict, Iterable, List, Optional, Set

from fastapi import WebSocket


class ConnectionManager:
    """Manages WebSocket rooms (company:{id}, retailer:{id}, admin, global) with sync-to-async bridge."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rooms: Dict[str, Set[WebSocket]] = {}
        self._ws_rooms: Dict[WebSocket, Set[str]] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._recent_events: Deque[Dict[str, Any]] = deque(maxlen=60)

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    @property
    def active_connections_count(self) -> int:
        with self._lock:
            return len(self._ws_rooms)

    def get_recent_events(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._recent_events)[-limit:]

    async def connect(self, websocket: WebSocket, rooms: Iterable[str]) -> None:
        await websocket.accept()
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        room_set = set(rooms) | {"global"}
        with self._lock:
            self._ws_rooms[websocket] = room_set
            for room in room_set:
                self._rooms.setdefault(room, set()).add(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        with self._lock:
            rooms = self._ws_rooms.pop(websocket, set())
            for room in rooms:
                conns = self._rooms.get(room)
                if conns:
                    conns.discard(websocket)
                    if not conns:
                        self._rooms.pop(room, None)

    async def broadcast(self, event_type: str, payload: Dict[str, Any], rooms: Iterable[str]) -> None:
        message = {
            "event": event_type,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "data": payload,
        }
        with self._lock:
            self._recent_events.append(message)
            targets: Set[WebSocket] = set()
            for room in rooms:
                targets.update(self._rooms.get(room, set()))

        dead: List[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)

        for ws in dead:
            self.disconnect(ws)

    def emit_sync(self, event_type: str, payload: Dict[str, Any], rooms: Iterable[str]) -> None:
        """Fire-and-forget broadcast callable safely from synchronous FastAPI endpoints & LangGraph nodes."""
        rooms_list = list(rooms)
        loop = self._loop
        if loop is None or loop.is_closed():
            # Record event even if no active WS loop yet
            with self._lock:
                self._recent_events.append(
                    {
                        "event": event_type,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "data": payload,
                    }
                )
            return

        try:
            running = asyncio.get_running_loop()
            if running is loop:
                loop.create_task(self.broadcast(event_type, payload, rooms_list))
                return
        except RuntimeError:
            pass

        try:
            asyncio.run_coroutine_threadsafe(self.broadcast(event_type, payload, rooms_list), loop)
        except Exception:
            pass


realtime_manager = ConnectionManager()

"""In-process WebSocket connection manager scoped by channel subscription.

Broadcast reliability contract (#31):

- Every broadcast gets a per-channel monotonic ``seq`` (starting at 1) and
  the process ``epoch``; the event frame is
  ``{"type": "event", "channel_id": id, "seq": n, "epoch": e,
  "event": {"kind": ..., "payload": ...}}``.
- The last ``buffer_size`` events per channel are kept in a ring buffer.
  A subscribe frame may carry the client's cursor ``last_seq``/``epoch``:
  the missing suffix is replayed in order, or — when the gap already fell
  out of the buffer, the cursor is ahead of the server, or the epoch does
  not match (server restarted) — a single
  ``{"type": "resync_required", "channel_id": id, "seq": latest,
  "epoch": e, "oldest_seq": n}`` frame is sent and the client must do a
  full refetch.  The subscription stays live either way.
- Subscribe acks carry the channel's current ``seq``/``epoch`` so a fresh
  client can baseline its cursor.
- Each connection has a bounded outbound queue drained by its own sender
  task, so a slow consumer never blocks a broadcast.  On overflow the
  connection is dropped (close code 4413); the client reconnects and
  replays from its cursor instead of silently losing events.
"""

import asyncio
import logging
import threading
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket
from fastapi.encoders import jsonable_encoder

logger = logging.getLogger("muse.realtime")

DEFAULT_BUFFER_SIZE = 512
DEFAULT_QUEUE_SIZE = 1024
OVERFLOW_CLOSE_CODE = 4413


@dataclass
class _Connection:
    channels: set[int] = field(default_factory=set)
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    sender: asyncio.Task | None = None


class ConnectionManager:
    """Track sockets, channel subscriptions, seq cursors and replay buffers."""

    def __init__(
        self,
        buffer_size: int = DEFAULT_BUFFER_SIZE,
        queue_size: int = DEFAULT_QUEUE_SIZE,
    ) -> None:
        self._buffer_size = max(1, buffer_size)
        self._queue_size = max(1, queue_size)
        self._connections: dict[WebSocket, _Connection] = {}
        self._seq: dict[int, int] = {}
        self._buffers: dict[int, deque[dict[str, Any]]] = {}
        self._lock = threading.Lock()
        # Identifies this process generation: after a restart seq restarts
        # at 1, so clients must not trust a cursor from an older epoch.
        self.epoch = uuid.uuid4().hex

    @property
    def connection_count(self) -> int:
        """Number of currently accepted sockets."""
        return len(self._connections)

    def latest_seq(self, channel_id: int) -> int:
        """Newest seq assigned on a channel (0 when nothing broadcast yet)."""
        return self._seq.get(channel_id, 0)

    async def connect(self, websocket: WebSocket) -> None:
        """Accept a socket and start its bounded outbound queue."""
        await websocket.accept()
        conn = _Connection(queue=asyncio.Queue(maxsize=self._queue_size))
        with self._lock:
            self._connections[websocket] = conn
        conn.sender = asyncio.create_task(self._pump(websocket, conn))

    def disconnect(self, websocket: WebSocket) -> None:
        """Drop a socket, its subscriptions and its sender task."""
        with self._lock:
            conn = self._connections.pop(websocket, None)
        if conn is not None and conn.sender is not None:
            try:
                current = asyncio.current_task()
            except RuntimeError:
                current = None
            if conn.sender is not current:
                conn.sender.cancel()

    async def _pump(self, websocket: WebSocket, conn: _Connection) -> None:
        """Drain one connection's queue; a send failure drops the socket."""
        try:
            while True:
                frame = await conn.queue.get()
                await websocket.send_json(frame)
        except asyncio.CancelledError:
            raise
        except Exception:
            self.disconnect(websocket)

    def _enqueue(self, websocket: WebSocket, conn: _Connection, frame: dict[str, Any]) -> bool:
        """Queue a frame without blocking; False when the queue overflowed."""
        try:
            conn.queue.put_nowait(frame)
            return True
        except asyncio.QueueFull:
            return False

    def _drop_overflowed(self, overflowed: list[WebSocket]) -> None:
        """Disconnect slow consumers so they reconnect and replay."""
        for websocket in overflowed:
            logger.warning("ws outbound queue overflow; dropping slow consumer for replay")
            self.disconnect(websocket)
            try:
                asyncio.create_task(websocket.close(code=OVERFLOW_CLOSE_CODE))
            except RuntimeError:
                pass

    def send(self, websocket: WebSocket, frame: dict[str, Any]) -> bool:
        """Queue a control frame (ack/pong/ready) on the connection's queue.

        Routing control frames through the same queue as events keeps the
        wire order deterministic (e.g. replay frames before the ack).
        """
        with self._lock:
            conn = self._connections.get(websocket)
            if conn is None:
                return False
            ok = self._enqueue(websocket, conn, frame)
        if not ok:
            self._drop_overflowed([websocket])
        return ok

    async def subscribe(
        self,
        websocket: WebSocket,
        channel_id: int,
        last_seq: int | None = None,
        epoch: str | None = None,
    ) -> dict[str, Any]:
        """Subscribe a socket, replaying events after its cursor if given.

        Returns the ack frame for the caller to send (via :meth:`send`, so
        it lands after any replay/resync frames queued here).  The whole
        critical section is synchronous, so no broadcast can interleave
        between the replay snapshot and the live subscription.
        """
        overflowed: list[WebSocket] = []
        with self._lock:
            latest = self._seq.get(channel_id, 0)
            ack = {
                "type": "ack",
                "action": "subscribe",
                "channel_id": channel_id,
                "seq": latest,
                "epoch": self.epoch,
            }
            conn = self._connections.get(websocket)
            if conn is None:
                return ack
            conn.channels.add(channel_id)
            if last_seq is None:
                return ack
            buffer = self._buffers.get(channel_id) or deque()
            oldest = buffer[0]["seq"] if buffer else latest + 1
            replay: list[dict[str, Any]] | None = None
            if epoch is not None and epoch != self.epoch:
                replay = None
            elif last_seq == latest:
                replay = []
            elif last_seq < latest and last_seq + 1 >= oldest:
                replay = [frame for frame in buffer if frame["seq"] > last_seq]
            if replay is not None and len(replay) <= conn.queue.maxsize - conn.queue.qsize():
                for frame in replay:
                    self._enqueue(websocket, conn, frame)
            elif replay:
                # Gap fits the buffer but not this connection's queue:
                # a full resync is cheaper than a disconnect/replay loop.
                self._enqueue_resync(websocket, conn, channel_id, latest, oldest, overflowed)
            elif replay is None:
                self._enqueue_resync(websocket, conn, channel_id, latest, oldest, overflowed)
        self._drop_overflowed(overflowed)
        return ack

    def _enqueue_resync(
        self,
        websocket: WebSocket,
        conn: _Connection,
        channel_id: int,
        latest: int,
        oldest: int,
        overflowed: list[WebSocket],
    ) -> None:
        frame = {
            "type": "resync_required",
            "channel_id": channel_id,
            "seq": latest,
            "epoch": self.epoch,
            "oldest_seq": oldest,
        }
        if not self._enqueue(websocket, conn, frame):
            overflowed.append(websocket)

    async def unsubscribe(self, websocket: WebSocket, channel_id: int) -> None:
        """Remove one channel subscription."""
        with self._lock:
            conn = self._connections.get(websocket)
            if conn is not None:
                conn.channels.discard(channel_id)

    async def broadcast(self, channel_id: int, kind: str, payload: dict[str, Any]) -> int:
        """Assign the next channel seq, buffer the event and fan it out.

        Never awaits a socket: frames go onto each subscriber's bounded
        queue, so one slow consumer cannot stall the broadcast (or the
        request that triggered it).  Returns the assigned seq.
        """
        overflowed: list[WebSocket] = []
        with self._lock:
            seq = self._seq.get(channel_id, 0) + 1
            self._seq[channel_id] = seq
            event = jsonable_encoder({
                "type": "event",
                "channel_id": channel_id,
                "seq": seq,
                "epoch": self.epoch,
                "event": {"kind": kind, "payload": payload},
            })
            buffer = self._buffers.get(channel_id)
            if buffer is None:
                buffer = self._buffers[channel_id] = deque(maxlen=self._buffer_size)
            buffer.append(event)
            for websocket, conn in list(self._connections.items()):
                if channel_id not in conn.channels:
                    continue
                if not self._enqueue(websocket, conn, event):
                    overflowed.append(websocket)
        self._drop_overflowed(overflowed)
        return seq

    async def broadcast_event(self, channel_id: int, kind: str, payload: dict[str, Any]) -> int:
        """Backward-compatible alias used by future bridge code."""
        return await self.broadcast(channel_id, kind, payload)


manager = ConnectionManager()

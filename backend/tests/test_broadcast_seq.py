"""Broadcast seq + ring-buffer replay + bounded per-connection queue (#31)."""

import asyncio

from app.realtime.hub import OVERFLOW_CLOSE_CODE, ConnectionManager


class FakeWebSocket:
    def __init__(self, block: bool = False) -> None:
        self.frames: list[dict] = []
        self.closed_with: int | None = None
        self.block = block
        self.release = asyncio.Event()

    async def accept(self) -> None:
        pass

    async def send_json(self, frame: dict) -> None:
        if self.block:
            await self.release.wait()
        self.frames.append(frame)

    async def close(self, code: int = 1000) -> None:
        self.closed_with = code


async def _drain() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


def _events(ws: FakeWebSocket) -> list[dict]:
    return [f for f in ws.frames if f.get("type") == "event"]


def test_seq_is_monotonic_per_channel_and_buffered_without_subscribers():
    async def run():
        manager = ConnectionManager(buffer_size=4, queue_size=8)
        assert await manager.broadcast(1, "message.created", {"id": 1}) == 1
        assert await manager.broadcast(1, "message.created", {"id": 2}) == 2
        assert await manager.broadcast(2, "message.created", {"id": 3}) == 1
        assert manager.latest_seq(1) == 2
        assert manager.latest_seq(99) == 0

    asyncio.run(run())


def test_subscribe_replays_gap_in_order_then_ack_baseline():
    async def run():
        manager = ConnectionManager(buffer_size=8, queue_size=16)
        for i in range(1, 5):
            await manager.broadcast(7, "message.created", {"id": i})
        ws = FakeWebSocket()
        await manager.connect(ws)
        ack = await manager.subscribe(ws, 7, last_seq=1, epoch=manager.epoch)
        manager.send(ws, ack)
        await _drain()
        assert [f["seq"] for f in _events(ws)] == [2, 3, 4]
        assert all(f["epoch"] == manager.epoch for f in _events(ws))
        assert ws.frames[-1] == {
            "type": "ack", "action": "subscribe", "channel_id": 7,
            "seq": 4, "epoch": manager.epoch,
        }
        # Live events continue after the replay without a gap.
        await manager.broadcast(7, "message.created", {"id": 5})
        await _drain()
        assert [f["seq"] for f in _events(ws)] == [2, 3, 4, 5]
        manager.disconnect(ws)

    asyncio.run(run())


def test_subscribe_at_head_or_without_cursor_replays_nothing():
    async def run():
        manager = ConnectionManager()
        await manager.broadcast(3, "task.updated", {"id": 1})
        for kwargs in ({"last_seq": 1, "epoch": manager.epoch}, {}):
            ws = FakeWebSocket()
            await manager.connect(ws)
            ack = await manager.subscribe(ws, 3, **kwargs)
            manager.send(ws, ack)
            await _drain()
            assert _events(ws) == []
            assert ack["seq"] == 1
            manager.disconnect(ws)

    asyncio.run(run())


def test_evicted_gap_and_stale_epoch_and_ahead_cursor_require_resync():
    async def run():
        manager = ConnectionManager(buffer_size=3, queue_size=16)
        for i in range(1, 7):
            await manager.broadcast(5, "message.created", {"id": i})
        cases = [
            {"last_seq": 1, "epoch": manager.epoch},   # 2..3 already evicted
            {"last_seq": 6, "epoch": "old-epoch"},     # server restarted
            {"last_seq": 99, "epoch": manager.epoch},  # cursor ahead
        ]
        for kwargs in cases:
            expected_latest = manager.latest_seq(5)
            ws = FakeWebSocket()
            await manager.connect(ws)
            ack = await manager.subscribe(ws, 5, **kwargs)
            manager.send(ws, ack)
            await _drain()
            resync = [f for f in ws.frames if f.get("type") == "resync_required"]
            assert len(resync) == 1, kwargs
            assert resync[0]["seq"] == expected_latest
            assert resync[0]["epoch"] == manager.epoch
            assert resync[0]["oldest_seq"] == expected_latest - 2
            assert _events(ws) == []
            # Subscription stays live after resync.
            await manager.broadcast(5, "message.created", {"id": 7})
            await _drain()
            assert [f["seq"] for f in _events(ws)] == [expected_latest + 1]
            manager.disconnect(ws)

    asyncio.run(run())


def test_slow_consumer_overflows_bounded_queue_and_is_dropped_not_blocking():
    async def run():
        manager = ConnectionManager(buffer_size=64, queue_size=2)
        slow = FakeWebSocket(block=True)
        fast = FakeWebSocket()
        await manager.connect(slow)
        await manager.connect(fast)
        await manager.subscribe(slow, 1)
        await manager.subscribe(fast, 1)
        # First frame occupies slow's sender; next two fill its queue;
        # the fourth overflows it. Broadcasts must not block on slow.
        for i in range(1, 6):
            await asyncio.wait_for(manager.broadcast(1, "agent.status", {"i": i}), timeout=1)
            await _drain()
        assert slow.closed_with == OVERFLOW_CLOSE_CODE
        assert manager.connection_count == 1
        assert [f["seq"] for f in _events(fast)] == [1, 2, 3, 4, 5]
        # Dropped client reconnects and replays exactly what it missed.
        slow.release.set()
        resumed = FakeWebSocket()
        await manager.connect(resumed)
        await manager.subscribe(resumed, 1, last_seq=3, epoch=manager.epoch)
        await _drain()
        assert [f["seq"] for f in _events(resumed)] == [4, 5]
        manager.disconnect(fast)
        manager.disconnect(resumed)

    asyncio.run(run())


def test_replay_larger_than_queue_falls_back_to_resync():
    async def run():
        manager = ConnectionManager(buffer_size=64, queue_size=2)
        for i in range(5):
            await manager.broadcast(9, "message.created", {"i": i})
        ws = FakeWebSocket()
        await manager.connect(ws)
        await manager.subscribe(ws, 9, last_seq=0, epoch=manager.epoch)
        await _drain()
        assert [f["type"] for f in ws.frames] == ["resync_required"]
        assert ws.closed_with is None
        manager.disconnect(ws)

    asyncio.run(run())


def test_unsubscribe_stops_delivery_but_seq_keeps_advancing():
    async def run():
        manager = ConnectionManager()
        ws = FakeWebSocket()
        await manager.connect(ws)
        await manager.subscribe(ws, 2)
        await manager.broadcast(2, "message.created", {"id": 1})
        await _drain()
        await manager.unsubscribe(ws, 2)
        await manager.broadcast(2, "message.created", {"id": 2})
        await _drain()
        assert [f["seq"] for f in _events(ws)] == [1]
        assert manager.latest_seq(2) == 2
        manager.disconnect(ws)

    asyncio.run(run())

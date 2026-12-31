"""Bounded dashboard update queues. REST snapshots remain authoritative."""

import asyncio
import json
from typing import AsyncGenerator


class SSEBroadcaster:
    def __init__(self):
        self.queues: set[asyncio.Queue[str]] = set()

    def subscribe(self) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=32)
        self.queues.add(queue)
        return queue

    async def broadcast(self, event_type: str, data: dict) -> None:
        payload = f"event: {event_type}\ndata: {json.dumps(data)}\n\n"
        for queue in self.queues:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(payload)

    async def event_generator(self, queue: asyncio.Queue[str]) -> AsyncGenerator[str, None]:
        try:
            while True:
                try:
                    yield await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            self.queues.discard(queue)


broadcaster = SSEBroadcaster()

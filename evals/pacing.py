"""Client-side pacing: keep eval traffic under a provider's requests-per-minute limit."""

from __future__ import annotations

import asyncio


class Pacer:
    """`await pacer()` before each provider request; calls are spaced 60/rpm seconds apart."""

    def __init__(self, rpm: float) -> None:
        if rpm <= 0:
            raise ValueError("rpm must be positive")
        self._gap = 60.0 / rpm
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def __call__(self) -> None:
        loop = asyncio.get_running_loop()
        async with self._lock:
            now = loop.time()
            if self._next > now:
                await asyncio.sleep(self._next - now)
            self._next = max(now, self._next) + self._gap

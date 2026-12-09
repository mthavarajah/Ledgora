"""Process-wide Hyperliquid weighted budget shared by Info and Explorer reads."""

import asyncio
import time
import weakref
from collections import deque
from dataclasses import dataclass


@dataclass
class Reservation:
    time: float
    weight: int


class WeightedTokenBucket:
    """Token bucket plus rolling-minute guard; reserve response costs before dispatch."""

    def __init__(self) -> None:
        self.capacity = 1200
        self.rate = 20
        self.tokens = float(self.capacity)
        self.updated = time.monotonic()
        self.entries: deque[Reservation] = deque()
        self.lock = asyncio.Lock()
        self.charged = 0

    async def reserve(self, weight: int) -> Reservation:
        if type(weight) is not int or not 1 <= weight <= self.capacity:
            raise ValueError("Hyperliquid request weight must be between 1 and 1200")
        while True:
            async with self.lock:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                while self.entries and self.entries[0].time <= now - 60:
                    self.entries.popleft()
                used = sum(entry.weight for entry in self.entries)
                if self.tokens >= weight and used + weight <= self.capacity:
                    reservation = Reservation(now, weight)
                    self.entries.append(reservation)
                    self.tokens -= weight
                    self.charged += weight
                    return reservation
                delay = max(0.001, (weight - self.tokens) / self.rate)
                if used + weight > self.capacity:
                    released = 0
                    for entry in self.entries:
                        released += entry.weight
                        if used - released + weight <= self.capacity:
                            delay = max(delay, entry.time + 60 - now)
                            break
            await asyncio.sleep(delay)

    async def settle(self, reservation: Reservation, actual: int) -> None:
        if type(actual) is not int or not 1 <= actual <= self.capacity:
            raise ValueError("Invalid actual Hyperliquid response weight")
        if actual > reservation.weight:
            await self.reserve(actual - reservation.weight)
            return
        async with self.lock:
            refund = reservation.weight - actual
            reservation.weight = actual
            self.tokens = min(self.capacity, self.tokens + refund)
            self.charged -= refund


_BUDGETS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, WeightedTokenBucket] = (
    weakref.WeakKeyDictionary()
)


def hyperliquid_budget() -> WeightedTokenBucket:
    loop = asyncio.get_running_loop()
    if loop not in _BUDGETS:
        _BUDGETS[loop] = WeightedTokenBucket()
    return _BUDGETS[loop]

"""Push instead of polling (audit plan 4.2, R3).

One LISTEN connection per process. Triggers from migration 011 NOTIFY ``challenge_job`` on any
job insert or state change, and ``challenge_event`` with the conversation id on every new event.
PostgreSQL delivers a notification when its transaction commits, so a woken reader always sees
the row that rang.

A waiter takes a ticket *before* it reads, so a notification that lands during the read still
wakes it. The wait's timeout is the fallback poll, for what no notification covers (a retry that
becomes due, a lease that lapses) and for the time the listener is reconnecting.
"""

import asyncio
import logging
from contextlib import contextmanager, suppress

from psycopg import AsyncConnection

logger = logging.getLogger(__name__)

JOBS = "challenge_job"
EVENTS = "challenge_event"
# While nothing listens, waiters poll as often as they did before push existed.
POLL_SECONDS = 0.25
# A silent listener checks its connection this often, so a dead socket is noticed.
LIVENESS_SECONDS = 30.0
RECONNECT_SECONDS = 2.0


class Polling:
    """The ticket of a store that does not listen: tests and one-shot scripts poll as before."""

    async def wait(self, timeout: float) -> bool:
        await asyncio.sleep(min(timeout, POLL_SECONDS))
        return False


POLLING = Polling()


class Ticket:
    def __init__(self, bell: "Doorbell"):
        self._bell = bell
        self.rung = asyncio.Event()

    async def wait(self, timeout: float) -> bool:
        """True when rung; False when the timeout came first and the caller should read anyway."""
        if not self._bell.listening:
            timeout = min(timeout, POLL_SECONDS)
        try:
            await asyncio.wait_for(self.rung.wait(), timeout)
        except TimeoutError:
            return False
        return True


class Doorbell:
    def __init__(self, url: str):
        self.url = url
        self.listening = False
        self._waiters: dict[str, set[asyncio.Event]] = {}
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(
                self._listen(), name="challenge-doorbell"
            )

    async def close(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    @contextmanager
    def watch(self, key: str):
        """A ticket rung by the next notification for ``key``: ``JOBS`` or a conversation id."""
        self.start()
        ticket = Ticket(self)
        waiters = self._waiters.setdefault(key, set())
        waiters.add(ticket.rung)
        try:
            yield ticket
        finally:
            waiters.discard(ticket.rung)
            if not waiters and self._waiters.get(key) is waiters:
                del self._waiters[key]

    def ring(self, key: str) -> None:
        for rung in self._waiters.get(key, ()):
            rung.set()

    def ring_all(self) -> None:
        for waiters in self._waiters.values():
            for rung in waiters:
                rung.set()

    async def _listen(self) -> None:
        while True:
            try:
                async with await AsyncConnection.connect(self.url, autocommit=True) as connection:
                    await connection.execute(f"LISTEN {JOBS}")
                    await connection.execute(f"LISTEN {EVENTS}")
                    self.listening = True
                    # Whatever committed while nothing listened rang no one: everyone reads again.
                    self.ring_all()
                    while True:
                        async for note in connection.notifies(timeout=LIVENESS_SECONDS):
                            self.ring(note.payload if note.channel == EVENTS else JOBS)
                        await connection.execute("SELECT 1")
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("Listener lost its connection; polling until it is back", exc_info=True)
            finally:
                self.listening = False
                self.ring_all()
            await asyncio.sleep(RECONNECT_SECONDS)

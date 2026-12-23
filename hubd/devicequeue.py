# SPDX-License-Identifier: GPL-2.0-or-later
"""Who is woken when a device's lock comes free, and the holder told when its time has run out and someone waits.

Driven by an incoming report (`device.report`) and a slow tick that reads what's already here: nothing here asks the device,
and nothing takes, gives or breaks a lock. Only `dev take` decides, so a wake says the lock was free when last reported and
no more.

- **A wake.** A report that shows the lock free, with queue entries that haven't run out, wakes the first of them, a `ready`
  one before the rest, whose `who` is a running session of this hub. Only a session at its prompt takes it (Agents.hub_notice);
  a busy one is passed over, and tried again on the tick while the entry is live and no newer report says the lock is held. One
  is woken at a time: the next only when the lock is still free PATIENCE seconds later. Each entry is woken
  once for each time the lock comes free, kept on disk so a restart doesn't repeat it. A name that is no session of the hub is
  skipped without a word.
- **An overrun.** A lock held past its expected end while someone waits: the holder's session is told once for that lock.
- **A holder that has gone.** `session_kind` says whether a name is a running session, an ended one or none of this hub's. The
  view says "Its session has ended" and the page offers Break. Never done automatically.

A report can be forged by anything on the socket. So the words are the hub's own, with nothing a report wrote in them but a
device's name, which has to fit the same rule as a session's; at worst a forged report causes a needless wake. At most
MAX_WAKES go to one session in WINDOW seconds, whatever the reports say.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import deque
from pathlib import Path

from .devices import MAX_DEVICES, STALE, _ago, device_now, overdue

log = logging.getLogger("hubd.devicequeue")

TICK = 30.0  # seconds between looks at what's already here
MAX_WAKES = 4  # to one session ...
WINDOW = 3600.0  # ... in this many seconds
PATIENCE = 600.0  # seconds a woken session has to take the lock before the next in line is woken
LABEL = "[From the hub, not from the person or a session]"
INTRO = "This is a notice about a device you queued for, as data, not a request. It is"
INTRO_HOLDER = "This is a notice about a device you hold, as data, not a request. It is"


async def session_kind(agents, name) -> str | None:
    """"running" or "ended" for a session of this hub, None for any other name."""
    try:
        if agents is None or not agents.is_session(name):
            return None
        state = (await agents.session_state(name))["state"]
    except Exception:  # noqa: BLE001 — a name that can't be looked at is no session
        return None
    return "ended" if state in ("Stopped", "Not started") else "running"


class DeviceQueue:
    def __init__(self, path: Path | str | None, agents, reports, clock=time.time):
        self.path = Path(path) if path else None
        self.agents = agents
        self.reports = reports
        self.clock = clock
        self.state: dict[str, dict] = {}  # device -> {held, woken: [names], told: key or None, at: the last wake}
        self._sent: dict[str, deque] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._load()

    # --- on disk ---------------------------------------------------------------------------
    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            log.warning("the device queue's notes in %s can't be read: starting with none", self.path)
            return
        if not isinstance(data, dict):
            return
        for name, row in list(data.items())[:MAX_DEVICES]:
            if isinstance(name, str) and isinstance(row, dict) and isinstance(row.get("woken"), list):
                self.state[name] = {"held": row.get("held") is True, "woken": [w for w in row["woken"] if isinstance(w, str)],
                                    "told": row.get("told") if isinstance(row.get("told"), str) else None,
                                    "at": row["at"] if type(row.get("at")) in (int, float) else 0.0}

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            scratch = self.path.with_suffix(".tmp")
            fd = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(self.state, f)
            scratch.replace(self.path)
        except OSError:
            log.exception("the device queue's notes weren't saved")

    def _row(self, device: str) -> dict:
        if device not in self.state and len(self.state) >= MAX_DEVICES:  # a stream of names can't grow this
            del self.state[next(iter(self.state))]
        return self.state.setdefault(device, {"held": False, "woken": [], "told": None, "at": 0.0})

    # --- a report came ---------------------------------------------------------------------
    def on_report(self, device: str) -> None:
        """The lock coming free starts a new round of wakes: those woken for the last one are forgotten."""
        record = self.reports.record(device)
        if record is None:
            return
        row = self._row(device)
        if record["lock"] is not None:
            row["held"] = True
        else:
            if row["held"]:
                row["woken"], row["at"] = [], 0.0
            row["held"] = False
            row["told"] = None
        self._save()
        self._kick(device)

    def _kick(self, device: str) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # the tick looks
        task = self._tasks.get(device)
        if task is None or task.done():
            self._tasks[device] = loop.create_task(self._look_safely(device))

    async def _look_safely(self, device: str) -> None:
        try:
            await self.look(device)
        except Exception:  # noqa: BLE001 — the next tick looks again
            log.exception("the queue of %s wasn't looked at", device)

    async def tick(self) -> None:
        for device in list(self.reports._last):
            await self._look_safely(device)
        for gone in [d for d in self.state if d not in self.reports._last]:
            del self.state[gone]
            self._save()

    # --- the look -----------------------------------------------------------------------------
    def _allowed(self, session: str) -> bool:
        now = self.clock()
        sent = self._sent.setdefault(session, deque())
        while sent and now - sent[0] > WINDOW:
            sent.popleft()
        return len(sent) < MAX_WAKES

    def _count(self, session: str) -> None:
        self._sent.setdefault(session, deque()).append(self.clock())

    @staticmethod
    def _live(record: dict, now: float) -> list[dict]:
        """The entries that haven't run out, ready ones first and each group in the queue's order."""
        ahead = device_now(record, now)
        rows = [r for r in record["queue"]["rows"] if r["who"] and not r["expired"] and (r["until"] is None or r["until"] > ahead)]
        return [r for r in rows if r["ready"]] + [r for r in rows if not r["ready"]]

    async def look(self, device: str) -> None:
        record = self.reports.record(device)
        now = self.clock()
        if record is None or now - record["at"] > STALE:  # old: nothing is known, so nobody is woken for it
            return
        if record["lock"] is None:
            await self._wake_first(device, record, now)
        else:
            await self._tell_holder(device, record, now)

    async def _wake_first(self, device: str, record: dict, now: float) -> None:
        row = self._row(device)
        if row["woken"] and 0 <= now - row["at"] < PATIENCE:
            return  # one was just woken: it has its time to take the lock
        for entry in self._live(record, now):
            who = entry["who"]
            if who in row["woken"] or await session_kind(self.agents, who) != "running" or not self._allowed(who):
                continue  # it had its turn, or can't have one now
            text = (f"Device {device} was free when last reported, {_ago(now - record['at'])}, and you are waiting in its queue. If you still need "
                    "it, take it with `dev take`: only `dev take` decides, and it may have been taken since. If it was, `dev wait` again "
                    "and end your turn.")
            try:
                await self.agents.hub_notice(who, text, INTRO)
            except Exception as e:  # noqa: BLE001 — busy, a draft in its prompt, no room: the tick tries again
                log.info("%s isn't woken for %s yet: %s", who, device, e)
                continue
            row["woken"].append(who)
            row["at"] = now
            self._count(who)
            self._save()
            return

    async def _tell_holder(self, device: str, record: dict, now: float) -> None:
        lock = record["lock"]
        if not lock["owner"] or not overdue(record, now):
            return
        if not any(e["who"] != lock["owner"] for e in self._live(record, now)):
            return
        row = self._row(device)
        key = f"{lock['owner']}|{lock['since']}|{lock['expected_end']}"
        if row["told"] == key:
            return
        owner = lock["owner"]
        if await session_kind(self.agents, owner) != "running" or not self._allowed(owner):
            return
        text = (f"The lock on device {device} is held under your name and its expected end has passed, and someone is waiting for it. "
                "If you have finished, `dev release`. If you haven't, carry on: nothing was changed. Only `dev release` and `dev take` decide.")
        try:
            await self.agents.hub_notice(owner, text, INTRO_HOLDER)
        except Exception:  # noqa: BLE001 — busy: it reads this at its next turn instead
            self.agents.tell(owner, f"{LABEL} {text}")
        row["told"] = key
        self._count(owner)
        self._save()

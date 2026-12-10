# SPDX-License-Identifier: GPL-2.0-or-later
"""The test environment of a session's checkout: `make test-env`, run by the hub when a session starts.

Each repository owns its setup (a `test-env` target that makes `.venv`); the hub only knows that one command. It runs on
the host, outside the sandbox, so the caller decides which trees may get it: only ones the organization wrote, never a fork's
pull request. A failed or slow setup never stops a session: it comes back as a sentence the session is told.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import signal
from pathlib import Path

log = logging.getLogger("hubd.testenv")

VENV = ".venv"  # git ignores it and it's large; it can always be built again, so it never keeps a session
TIMEOUT = 300  # seconds for the whole setup
_MAKEFILES = ("GNUmakefile", "makefile", "Makefile")
_TARGET = re.compile(r"^test-env[ \t]*:(?!=)", re.M)


def has_target(checkout: Path) -> bool:
    """Whether the checkout's own makefile defines `test-env`. Read as text: nothing of the tree runs to find out."""
    for name in _MAKEFILES:
        try:
            if _TARGET.search((checkout / name).read_text(errors="replace")):
                return True
        except OSError:
            continue
    return False


async def prepare(checkout: Path, timeout: float = TIMEOUT) -> str | None:
    """Run `make test-env` in a checkout, if it has the target. None when there was nothing to do or it worked,
    else what to tell the session. Never raises."""
    try:
        if not has_target(checkout):
            return None
        # Its own process group, so a timeout takes pip and anything it started along. A bare environment: no tokens.
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR")}
        proc = await asyncio.create_subprocess_exec(
            "make", "test-env", cwd=checkout, env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, start_new_session=True)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except TimeoutError:
            with _quiet():
                os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
            log.warning("make test-env in %s took over %d s and was stopped", checkout, timeout)
            return f"`make test-env` in {checkout.name} took over {int(timeout)} seconds and was stopped: run it yourself if tests can't find their tools."
        if proc.returncode != 0:
            tail = out[-400:].decode(errors="replace").strip()
            log.warning("make test-env in %s failed: %s", checkout, tail)
            return f"`make test-env` in {checkout.name} failed, so tests may not find their tools: {tail}"
        return None
    except Exception as e:  # noqa: BLE001: a session starts whatever happened here
        log.warning("make test-env in %s: %s", checkout, e)
        return f"`make test-env` in {checkout.name} couldn't be run: {e}"


class _quiet:
    def __enter__(self):
        return self

    def __exit__(self, kind, *_):
        return kind is not None and issubclass(kind, OSError)

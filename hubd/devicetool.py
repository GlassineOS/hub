# SPDX-License-Identifier: GPL-2.0-or-later
"""What the person can ask of a device from the page, by running the workspace's own `dev`, and what the host says about USB.

Every operation here is the person's: hubd's request handler lets only a login reach them, and no agent token has a path to
this module. `dev` owns the lock and the device's files; this only runs it, by argument list with no shell, one operation at a
time per device, with a time limit and capped output, and says what happened in words.

- refresh: `dev status`, which asks the device and sends a report as it always does. It's a press, never a timer.
- shot: the screen as a PNG, taken under the lock with `dev take`, the way anyone else would. A held lock is not gone around:
  the answer says who holds it and nothing was taken. The picture is read from a private file in hubd's state folder that is
  deleted whatever happens, and goes to the page and nowhere else: it holds what the person has on their screen.
- break: `dev break`, for a dead holder, with the person's reason.
- usb: `dev list --json`, which is the host's own list and never contacts a device, kept for a few seconds.

A device is named by the same rule as a report's, and has to be in that list. A missing tool, a failing one or a device that
isn't there is an answer in plain words (DeviceToolError), never an exception to the page.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import signal
import tempfile
import time
from pathlib import Path

from .devices import _NAME_RE, STALE, Devices, _text

log = logging.getLogger("hubd.devicetool")

AS = "you"  # the name the person's own operations take the lock under
SYSTEM = "system"  # what `dev list --json` says of a device on USB in its system mode
LIST_CACHE = 10.0  # seconds the host's list is kept
LIST_TIMEOUT, STATUS_TIMEOUT, SHOT_TIMEOUT, BREAK_TIMEOUT = 15.0, 90.0, 150.0, 60.0
STOP_GRACE = 75.0  # seconds `dev take` gets to give the lock back when it is stopped: it tries a release for a minute
MAX_OUTPUT = 64 * 1024  # bytes of a command's output kept; the rest is read and thrown away
MAX_SHOT = 4 * 1024 * 1024  # bytes of a picture
MAX_WHY = 200
MAX_LISTED = 64
STALE_SHOT = 600  # seconds after which a picture file left by a hubd that died is removed
_PNG = b"\x89PNG\r\n\x1a\n"


class DeviceToolError(Exception):
    """Said to the person as it is."""


def _tail(raw: bytes) -> str:
    """The last of what a command said, as one line of plain text."""
    text = raw.decode("utf-8", "replace")
    kept = " ".join("".join(c if c.isprintable() or c.isspace() else " " for c in text).split())
    return kept[-300:]


class DeviceTool:
    def __init__(self, workspace: Path | str, state: Path | str, reports: Devices | None = None, clock=time.time, environment: dict | None = None):
        self.tool = Path(workspace) / "tools" / "dev"
        self.shots = Path(state) / "device-shots"
        self.reports = reports
        self.clock = clock
        self.environment = environment
        self._busy: set[str] = set()
        self._stopping: set[asyncio.Task] = set()  # commands told to stop after the page went away
        self._listed: tuple[float, dict | None, str | None] | None = None  # when, the devices by id, why not
        self._listing: asyncio.Lock | None = None  # made on first use, inside a running loop

    # --- running the tool --------------------------------------------------------------------
    def _present(self) -> None:
        if not (self.tool.is_file() and os.access(self.tool, os.X_OK)):
            raise DeviceToolError("The device tool isn't there: tools/dev in the workspace is missing or not runnable, so nothing was asked.")

    def _env(self) -> dict:
        env = dict(self.environment if self.environment is not None else os.environ)
        for name in ("GLASSINE_HUB_MCP_TOKEN", "GLASSINE_HUB_SESSION"):  # not a session's, and nothing of the hub's tool token
            env.pop(name, None)
        return env

    async def _exec(self, argv: list[str], timeout: float) -> tuple[int | None, bytes, bytes]:
        """(exit code, output, errors). The code is None if it ran out of time and was killed. The output is capped."""
        self._present()
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                env=self._env(), start_new_session=True)
        except OSError as e:
            raise DeviceToolError(f"The device tool couldn't be run ({e.strerror or 'error'}), so nothing was asked.") from None

        async def read(stream) -> bytes:
            kept = b""
            while chunk := await stream.read(65536):
                if len(kept) < MAX_OUTPUT:
                    kept += chunk[:MAX_OUTPUT - len(kept)]
            return kept

        readers = asyncio.gather(read(proc.stdout), read(proc.stderr))
        try:
            await asyncio.wait_for(proc.wait(), timeout)
            out, err = await readers
            return proc.returncode, out, err
        except asyncio.TimeoutError:
            await self._stop(proc, readers)
            return None, b"", b""
        except BaseException:  # the page went away, or hubd is stopping: nothing is left running
            task = asyncio.ensure_future(self._stop(proc, readers))
            self._stopping.add(task)
            task.add_done_callback(self._stopping.discard)
            raise

    @staticmethod
    async def _stop(proc, readers) -> None:
        """Asked first, as `dev take` gives the lock back on SIGTERM and a kill would leave it held; then the whole group is killed."""
        with contextlib.suppress(ProcessLookupError, PermissionError):
            proc.terminate()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(proc.wait(), STOP_GRACE)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)  # the command if it's still there, and whatever it started
        await proc.wait()
        readers.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await readers

    @contextlib.contextmanager
    def _one_at_a_time(self, device: str):
        if device in self._busy:
            raise DeviceToolError(f"{device} is being asked something else just now. Try again when that is done.")
        self._busy.add(device)
        try:
            yield
        finally:
            self._busy.discard(device)

    # --- the host's list, for USB ---------------------------------------------------------------
    async def _list(self) -> dict:
        """The devices `dev list --json` names, by id, or DeviceToolError. A failure is kept for as long as a success is."""
        now = self.clock()
        if self._listed is not None and now - self._listed[0] < LIST_CACHE:
            if self._listed[1] is None:
                raise DeviceToolError(self._listed[2])
            return self._listed[1]
        if self._listing is None:
            self._listing = asyncio.Lock()
        async with self._listing:
            if self._listed is not None and self.clock() - self._listed[0] < LIST_CACHE:  # another call just made it
                if self._listed[1] is None:
                    raise DeviceToolError(self._listed[2])
                return self._listed[1]
            try:
                found, why = await self._read_list(), None
            except DeviceToolError as e:
                found, why = None, str(e)
            self._listed = (self.clock(), found, why)
        if found is None:
            raise DeviceToolError(why)
        return found

    async def _read_list(self) -> dict:
        code, out, err = await self._exec([str(self.tool), "list", "--json"], LIST_TIMEOUT)
        if code is None:
            raise DeviceToolError("`dev list` took too long, so the devices aren't known.")
        if code != 0:
            raise DeviceToolError(f"`dev list` failed: {_tail(err) or _tail(out) or f'exit {code}'}.")
        try:
            rows = json.loads(out)["devices"]
            if not isinstance(rows, list):
                raise TypeError
            found = {}
            for row in rows[:MAX_LISTED]:
                name = row["device"]
                if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
                    continue
                mode, error = _text(row.get("usb"), 32), _text(row.get("error"), 120)
                found[name] = {"usb": mode, "error": error}
            return found
        except (ValueError, KeyError, TypeError, AttributeError):  # whatever it printed, it isn't a list we can read
            raise DeviceToolError("`dev list` didn't answer in a form the hub can read, so the devices aren't known.") from None

    @staticmethod
    def _view(entry: dict) -> dict:
        if entry["error"]:
            return {"usb": None, "state": "unknown", "words": f"USB not known: {entry['error']}"}
        mode = entry["usb"]
        if mode is None:
            return {"usb": None, "state": "none", "words": "Not on USB"}
        if mode == SYSTEM:
            return {"usb": mode, "state": "system", "words": "On USB now, in its system mode"}
        return {"usb": mode, "state": "other", "words": f"On USB now, in {mode} mode, not its system mode"}

    async def usb_view(self) -> dict:
        """By device: {usb: mode or None, state: system, other, none or unknown, words}. Empty if the list can't be read, which
        leaves devices that reported with no USB state, and the page then treats that as not on USB in system mode."""
        try:
            return {name: self._view(entry) for name, entry in (await self._list()).items()}
        except DeviceToolError:
            return {}

    async def _ready(self, device) -> None:
        """The device is one the host lists, and is on USB in its system mode: otherwise nothing is asked."""
        if not isinstance(device, str) or not _NAME_RE.fullmatch(device):
            raise DeviceToolError("That isn't a device's name.")
        listed = await self._list()
        if device not in listed:
            raise DeviceToolError(f"{device} isn't a device this workspace knows (`dev list`), so nothing was asked.")
        view = self._view(listed[device])
        if view["state"] != "system":
            raise DeviceToolError(f"{view['words']}, so nothing was asked of {device}.")

    # --- what the person can ask --------------------------------------------------------------
    async def refresh(self, device) -> dict:
        """`dev status`: asks the device, which sends its report as usual."""
        await self._ready(device)
        with self._one_at_a_time(device):
            code, out, err = await self._exec([str(self.tool), "status", "--device", device], STATUS_TIMEOUT)
        if code is None:
            raise DeviceToolError(f"{device} didn't answer in time. Nothing changed on it.")
        if code != 0:
            raise DeviceToolError(f"`dev status` failed for {device}: {_tail(err) or _tail(out) or f'exit {code}'}.")
        return {"words": f"Asked {device}. Its report is below."}

    async def shot(self, device) -> dict:
        """The screen, as a PNG in base64. Under the lock, taken by `dev take` and released by it; if somebody holds it, nothing is taken."""
        await self._ready(device)
        with self._one_at_a_time(device):
            if (held := self.reports.holder_words(device) if self.reports else None):
                raise DeviceToolError(f"{held}. The screen isn't taken while somebody holds the lock: ask them, or wait for it to free.")
            self._sweep()
            self.shots.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, name = tempfile.mkstemp(dir=self.shots, suffix=".png")  # 0600
            os.close(fd)
            path = Path(name)
            try:
                tool = str(self.tool)
                code, out, err = await self._exec(
                    [tool, "take", "--as", AS, "--device", device, "--purpose", "a picture of the screen, asked for on the page", "--expect", "2m",
                     "--dirty", "a picture changes nothing on the device, so an unrecorded bind or setting doesn't stop it",
                     "--", tool, "shot", "--as", AS, "--device", device, "--out", str(path)], SHOT_TIMEOUT)
                if code is None:
                    raise DeviceToolError(f"The picture of {device} didn't come in time. The lock is the tool's to give back: `dev status` shows it.")
                if code != 0:
                    held = self.reports.holder_words(device) if self.reports else None
                    raise DeviceToolError(f"{held}. Nothing was taken from the screen." if held else
                                          f"The picture wasn't taken: {_tail(err) or _tail(out) or f'dev exited {code}'}.")
                return self._picture(path, device)
            finally:
                path.unlink(missing_ok=True)

    def _picture(self, path: Path, device: str) -> dict:
        try:
            with open(path, "rb") as f:
                if os.fstat(f.fileno()).st_size > MAX_SHOT:
                    raise DeviceToolError(f"The picture of {device} is bigger than {MAX_SHOT // (1024 * 1024)} MB, which the page won't take.")
                data = f.read(MAX_SHOT + 1)
        except OSError:
            raise DeviceToolError(f"`dev shot` said it was done, but there is no picture of {device}.") from None
        if len(data) > MAX_SHOT:
            raise DeviceToolError(f"The picture of {device} is bigger than {MAX_SHOT // (1024 * 1024)} MB, which the page won't take.")
        if not data.startswith(_PNG):
            raise DeviceToolError(f"`dev shot` wrote something that isn't a PNG picture of {device}.")
        return {"png": base64.b64encode(data).decode("ascii"), "at": self.clock(), "device": device,
                "words": f"The screen of {device} just now. Nothing of it is kept."}

    def _sweep(self) -> None:
        """A picture file a hubd that died left behind."""
        if not self.shots.is_dir():
            return
        for path in self.shots.glob("*.png"):
            try:
                if self.clock() - path.stat().st_mtime > STALE_SHOT:
                    path.unlink(missing_ok=True)
            except OSError:
                pass

    async def break_lock(self, device, why) -> dict:
        """`dev break`, on the person's word. The reason is required, and goes in the lock's record."""
        if not isinstance(why, str):
            raise DeviceToolError("Say why the lock is being broken: it goes in the device's record.")
        reason = _text(why, MAX_WHY)
        if not reason:
            raise DeviceToolError("Say why the lock is being broken: it goes in the device's record.")
        await self._ready(device)
        with self._one_at_a_time(device):
            code, out, err = await self._exec([str(self.tool), "break", "--device", device, "--why", reason], BREAK_TIMEOUT)
        if code is None:
            raise DeviceToolError(f"`dev break` for {device} didn't finish in time: `dev status` shows whether the lock is still there.")
        if code != 0:
            raise DeviceToolError(f"`dev break` failed for {device}: {_tail(err) or _tail(out) or f'exit {code}'}.")
        return {"words": f"The lock on {device} is broken. Its old record is kept on the device."}

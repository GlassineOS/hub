# SPDX-License-Identifier: GPL-2.0-or-later
"""What the host has to have for the hub to work, and what stops working without it.

Checked at startup and then on every `ping`: each check is one cheap look (a program on PATH, a file, a folder), none of them
blocks, spends money or reads a secret. The one that needs a network call, whether `gh` is logged in, runs in the background
and is shown as unchecked until it has an answer. A missing dependency is a warning, never a reason not to start.
Standard library only.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time
import tomllib
from pathlib import Path

from .ghrun import _env

log = logging.getLogger("hubd.health")
LOGIN_TIMEOUT = 20  # seconds for `gh auth status`
RECHECK_OK, RECHECK_BAD = 3600, 300  # seconds between asking about the login again


def _check(id: str, label: str, ok: bool | None, without: str, detail: str = "") -> dict:
    """ok is None while it hasn't been checked yet."""
    return {"id": id, "label": label, "ok": ok, "without": without, "detail": detail}


class Health:
    def __init__(self, *, tmux: str = "tmux", gh: str = "gh", claude: str = "claude", pam_service: str, apps_path: Path,
                 env_file: Path, environment: dict | None = None, pam_dir: str = "/etc/pam.d", which=shutil.which, clock=time.monotonic):
        self.tmux, self.gh, self.claude = tmux, gh, claude
        self.pam_service, self.pam_dir = pam_service, pam_dir
        self.apps_path, self.env_file = Path(apps_path), Path(env_file)
        self.environment = environment or {}
        self._which = which
        self._clock = clock
        self._login: tuple[bool, str] | None = None
        self._login_at: float | None = None
        self._running = False
        self._said: dict[str, str] = {}

    # --- the cheap ones ---------------------------------------------------------------------
    def _program(self, id: str, program: str, without: str, label: str | None = None) -> dict:
        found = self._which(program) is not None
        return _check(id, label or id, found, without, "" if found else f"{program} isn't on the host's PATH")

    def _apps(self) -> dict:
        without = "That persona's writes fail"
        try:
            table = tomllib.loads(self.apps_path.read_text())
        except FileNotFoundError:
            return _check("apps", "GitHub Apps", True, without, "none set up: writes go out as the host's login")
        except (OSError, ValueError) as e:
            return _check("apps", "GitHub Apps", False, without, f"{self.apps_path} can't be read: {type(e).__name__}")
        problems = []
        for persona, entry in sorted(table.items()):
            if not isinstance(entry, dict) or not isinstance(entry.get("app_id"), int) or not isinstance(entry.get("slug"), str) \
                    or not isinstance(entry.get("key"), str):
                problems.append(f"{persona}: needs app_id, slug and key")
            elif not os.access(entry["key"], os.R_OK):  # never opened: only whether hubd could
                problems.append(f"{persona}: key file {entry['key']} is missing or not readable")
        return _check("apps", "GitHub Apps", not problems, without, "; ".join(problems) if problems else f"{len(table)} set up")

    def _agents_env(self) -> dict:
        without = "Agents use the wrong login, or none"
        if not self.env_file.exists():
            return _check("agents_env", "agents.env", False, without, f"{self.env_file} doesn't exist")
        if not os.access(self.env_file, os.R_OK):
            return _check("agents_env", "agents.env", False, without, f"{self.env_file} isn't readable")
        config = self.environment.get("CLAUDE_CONFIG_DIR")
        if config and not Path(config).is_dir():
            return _check("agents_env", "agents.env", False, without, f"CLAUDE_CONFIG_DIR {config} doesn't exist")
        return _check("agents_env", "agents.env", True, without)

    def sync_checks(self) -> list[dict]:
        pam = Path(self.pam_dir, self.pam_service).exists()
        return [
            self._program("tmux", self.tmux, "No shells or sessions"),
            self._program("gh", self.gh, "No GitHub access"),
            self._program("git", "git", "No checkouts"),
            self._program("claude", self.claude, "No agent sessions"),
            self._program("openssl", "openssl", "Persona Apps can't get a token, so their writes fail"),
            self._program("setsid", "setsid", "The terminal can't attach"),
            _check("pam", "PAM service", pam, "No logins", "" if pam else f"no {self.pam_dir}/{self.pam_service}: install deploy/glassine-hubd.pam"),
            self._apps(),
            self._agents_env(),
        ]

    # --- gh's login: a network call, so in the background ---------------------------------------
    def _login_check(self) -> dict | None:
        if self._which(self.gh) is None:
            return None  # the gh check says it
        without = "No GitHub access"
        if self._login is None:
            return _check("gh_login", "gh login", None, without, "not checked yet")
        ok, detail = self._login
        return _check("gh_login", "gh login", ok, without, detail)

    async def check_login(self) -> None:
        """Asks gh whether it's logged in, once at a time. What it prints isn't kept: it may name an account or a token's tail."""
        if self._running or self._which(self.gh) is None:
            return
        self._running = True
        try:
            proc = await asyncio.create_subprocess_exec(
                self._which(self.gh), "auth", "status", env=_env(), stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            try:
                code = await asyncio.wait_for(proc.wait(), LOGIN_TIMEOUT)
            except TimeoutError:
                proc.kill()
                await proc.wait()
                self._login = (False, f"gh gave no answer in {LOGIN_TIMEOUT} seconds (offline?)")
            else:
                self._login = (code == 0, "" if code == 0 else "gh isn't logged in: run gh auth login on the host")
        except Exception as e:  # noqa: BLE001: a check that breaks is a result, not a crash
            self._login = (False, f"couldn't ask gh: {type(e).__name__}")
        finally:
            self._running = False
            self._login_at = self._clock()
        self.warn()

    def login_due(self) -> bool:
        if self._running or self._which(self.gh) is None:
            return False
        if self._login_at is None:
            return True
        return self._clock() - self._login_at >= (RECHECK_OK if self._login and self._login[0] else RECHECK_BAD)

    # --- what's reported ------------------------------------------------------------------------
    def report(self) -> list[dict]:
        checks = self.sync_checks()
        login = self._login_check()
        if login:
            checks.insert(2, login)
        return checks

    def warn(self) -> None:
        """One line for each check that's failing: what's missing and what stops working. Said again only if it changes."""
        for c in self.report():
            if c["ok"] is not False:
                self._said.pop(c["id"], None)
            elif self._said.get(c["id"]) != c["detail"]:
                self._said[c["id"]] = c["detail"]
                log.warning("missing: %s (%s). %s", c["label"], c["detail"] or "not found", c["without"])

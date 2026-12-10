# SPDX-License-Identifier: GPL-2.0-or-later
"""The checks of what the host has to have: each one missing and present, and that none stops the hub."""
import asyncio
import json
import logging
import os
import stat

import pytest

from hubd import auth, health as health_module
from hubd.health import Health
from hubd.server import Hubd, _watch_health, serve
from hubd.ghrun import Gh
from hubd.shells import Shells

NAMES = ("tmux", "gh", "git", "claude", "openssl", "setsid")


def make(tmp_path, present=NAMES, pam=True, env_text="", which=None, **kw):
    """A Health whose PATH lookups answer from a list, with a PAM folder and agents.env of its own."""
    pam_dir = tmp_path / "pam.d"
    pam_dir.mkdir(exist_ok=True)
    if pam:
        (pam_dir / "glassine-hubd").write_text("")
    env_file = tmp_path / "agents.env"
    if env_text is not None:
        env_file.write_text(env_text)
    return Health(pam_service="glassine-hubd", pam_dir=str(pam_dir), apps_path=tmp_path / "apps.toml", env_file=env_file,
                  which=which or (lambda name: f"/bin/{name}" if name in present else None), **kw)


def by_id(h):
    return {c["id"]: c for c in h.report()}


def test_everything_present_is_fine(tmp_path):
    assert all(c["ok"] is not False for c in make(tmp_path).report())
    assert {c["id"] for c in make(tmp_path).report()} >= set(NAMES) | {"pam", "apps", "agents_env", "gh_login"}


@pytest.mark.parametrize("name,without", [("tmux", "No shells or sessions"), ("gh", "No GitHub access"), ("git", "No checkouts"),
                                          ("claude", "No agent sessions"), ("openssl", "Persona Apps can't get a token"),
                                          ("setsid", "The terminal can't attach")])
def test_a_missing_program_says_what_stops_working(tmp_path, name, without):
    h = make(tmp_path, present=tuple(n for n in NAMES if n != name))
    check = by_id(h)[name]
    assert check["ok"] is False and without in check["without"] and name in check["detail"]
    assert all(c["ok"] is not False for c in h.report() if c["id"] not in (name, "gh_login"))


def test_the_claude_checked_is_the_one_hubd_runs(tmp_path):
    h = make(tmp_path, present=("/opt/claude",), claude="/opt/claude")
    assert by_id(h)["claude"]["ok"] is True


def test_no_pam_service_file_means_no_logins(tmp_path):
    check = by_id(make(tmp_path, pam=False))["pam"]
    assert check["ok"] is False and check["without"] == "No logins" and "glassine-hubd" in check["detail"]


def test_apps_toml_entries_and_their_key_files(tmp_path):
    h = make(tmp_path)
    assert by_id(h)["apps"]["ok"] is True  # none set up is not a problem
    key = tmp_path / "reviewer.pem"
    key.write_text("pretend key material SECRETSECRET")
    (tmp_path / "apps.toml").write_text(f'[reviewer]\napp_id = 1\nslug = "r"\nkey = "{key}"\n')
    assert by_id(h)["apps"]["ok"] is True
    key.unlink()
    check = by_id(h)["apps"]
    assert check["ok"] is False and "reviewer" in check["detail"] and "writes fail" in check["without"]
    (tmp_path / "apps.toml").write_text('[reviewer]\nslug = "r"\n')
    assert by_id(h)["apps"]["ok"] is False
    (tmp_path / "apps.toml").write_text("not [ toml")
    assert by_id(h)["apps"]["ok"] is False


def test_a_key_file_that_cant_be_read_is_found_without_reading_it(tmp_path):
    key = tmp_path / "k.pem"
    key.write_text("SECRETSECRET")
    key.chmod(0)
    (tmp_path / "apps.toml").write_text(f'[reviewer]\napp_id = 1\nslug = "r"\nkey = "{key}"\n')
    if os.access(key, os.R_OK):
        pytest.skip("running as someone who reads anything")
    check = by_id(make(tmp_path))["apps"]
    assert check["ok"] is False and "SECRET" not in json.dumps(check)


def test_agents_env_must_exist_be_readable_and_name_a_login_folder_that_exists(tmp_path):
    assert by_id(make(tmp_path, env_text=None))["agents_env"]["ok"] is False
    h = make(tmp_path, env_text="")
    assert by_id(h)["agents_env"]["ok"] is True
    h = make(tmp_path, environment={"CLAUDE_CONFIG_DIR": str(tmp_path / "nope")})
    check = by_id(h)["agents_env"]
    assert check["ok"] is False and "CLAUDE_CONFIG_DIR" in check["detail"] and "wrong login" in check["without"]
    (tmp_path / "login").mkdir()
    assert by_id(make(tmp_path, environment={"CLAUDE_CONFIG_DIR": str(tmp_path / "login")}))["agents_env"]["ok"] is True
    (tmp_path / "agents.env").chmod(0)
    if not os.access(tmp_path / "agents.env", os.R_OK):
        assert by_id(h)["agents_env"]["ok"] is False


def gh_script(tmp_path, body):
    script = tmp_path / "ghbin"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(0o755)
    return str(script)


def run_login(tmp_path, body):
    program = gh_script(tmp_path, body)
    h = make(tmp_path, gh=program, which=lambda name: program if name == program else f"/bin/{name}")
    assert by_id(h)["gh_login"]["ok"] is None  # not asked yet, and said so
    asyncio.run(h.check_login())
    return h, by_id(h)["gh_login"]


def test_gh_login_is_asked_in_words_and_its_output_is_never_kept(tmp_path):
    _h, check = run_login(tmp_path, "echo 'Logged in as someone, token gho_SECRET'; exit 0")
    assert check["ok"] is True and "SECRET" not in json.dumps(check)
    _h, check = run_login(tmp_path, "echo 'token gho_SECRET is invalid' >&2; exit 1")
    assert check["ok"] is False and "gh auth login" in check["detail"] and "SECRET" not in json.dumps(check)


def test_gh_login_that_never_answers_is_a_result(tmp_path, monkeypatch):
    monkeypatch.setattr(health_module, "LOGIN_TIMEOUT", 0.3)
    _h, check = run_login(tmp_path, "sleep 30")
    assert check["ok"] is False and "no answer" in check["detail"]


def test_the_login_is_asked_again_when_due_sooner_if_it_failed(tmp_path):
    now = [0.0]
    program = gh_script(tmp_path, "exit 1")
    h = make(tmp_path, gh=program, which=lambda name: program if name == program else f"/bin/{name}", clock=lambda: now[0])
    assert h.login_due()
    asyncio.run(h.check_login())
    assert not h.login_due()
    now[0] += health_module.RECHECK_BAD
    assert h.login_due()


def test_no_gh_means_no_login_row_and_nothing_asked(tmp_path):
    h = make(tmp_path, present=("tmux",))
    assert "gh_login" not in by_id(h) and not h.login_due()
    asyncio.run(h.check_login())


def test_each_failing_check_is_one_warning_and_not_said_twice(tmp_path, caplog):
    h = make(tmp_path, present=("tmux",), pam=False)
    with caplog.at_level(logging.WARNING, logger="hubd.health"):
        h.warn()
        first = [r.getMessage() for r in caplog.records]
        h.warn()
    assert len(caplog.records) == len(first) and len(first) >= 6
    assert any(m.startswith("missing: gh ") and "No GitHub access" in m for m in first)
    assert any("PAM" in m and "No logins" in m for m in first)


# --- in the hub -----------------------------------------------------------------------------
def test_ping_reports_every_check_and_a_hub_with_everything_missing_still_runs(tmp_path):
    h = make(tmp_path, present=(), pam=False, env_text=None)
    hubd = Hubd(Gh("gh", workdir=str(tmp_path)), Shells(), auth.Sessions(), "agent-secret", health=h)
    reply = asyncio.run(hubd.request({"op": "ping"}))
    assert reply["ok"] and not any(c["ok"] for c in reply["checks"] if c["id"] != "apps") and reply["user"]
    assert asyncio.run(Hubd(Gh("gh"), Shells(), auth.Sessions(), "x").request({"op": "ping"}))["checks"] == []


def test_a_check_that_breaks_doesnt_stop_the_hub_or_the_loop(tmp_path, monkeypatch, caplog):
    calls = []

    class Breaking(Health):
        async def check_login(self):
            calls.append(1)
            raise RuntimeError("boom")

    monkeypatch.setattr("hubd.server.HEALTH_TICK", 0.05)
    h = make(tmp_path)
    h.__class__ = Breaking
    hubd = Hubd(Gh("gh", workdir=str(tmp_path)), Shells(), auth.Sessions(), "agent-secret", health=h)
    path = tmp_path / "s" / "hubd.sock"

    async def go():
        task = asyncio.create_task(serve(hubd, path))
        while not path.exists():
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.3)
        r, w = await asyncio.open_unix_connection(str(path))
        w.write(b'{"op": "ping"}\n')
        await w.drain()
        reply = json.loads(await r.readline())
        w.close()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return reply

    with caplog.at_level(logging.ERROR):
        reply = asyncio.run(go())
    assert reply["ok"] and len(calls) >= 2  # it went on trying

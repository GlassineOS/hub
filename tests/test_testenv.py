# SPDX-License-Identifier: GPL-2.0-or-later
"""`make test-env`, run by the hub when a session starts, and only on trees the organization wrote."""
import asyncio
import subprocess
import time

import pytest

from hubd import agents as agents_module
from hubd import testenv

from tests.test_agents import FakeGh, FakeShells, agents, git, good


def makefile(recipe: str) -> str:
    return f"test-env:\n\t{recipe}\n"


def test_only_a_makefile_that_defines_the_target_counts(tmp_path):
    assert not testenv.has_target(tmp_path)
    (tmp_path / "Makefile").write_text("check:\n\ttrue\n")
    assert not testenv.has_target(tmp_path)
    (tmp_path / "Makefile").write_text("check:\n\ttrue\n\n.PHONY: test-env\n")
    assert not testenv.has_target(tmp_path)  # a .PHONY line defines nothing
    (tmp_path / "Makefile").write_text("check:\n\ttrue\ntest-env: deps\n\ttrue\n")
    assert testenv.has_target(tmp_path)


def test_no_target_means_nothing_runs_and_nothing_is_said(tmp_path):
    assert asyncio.run(testenv.prepare(tmp_path)) is None


def test_it_runs_the_target_in_the_checkout_without_tokens(tmp_path, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "secret")
    (tmp_path / "Makefile").write_text(makefile("env > seen; pwd >> seen"))
    assert asyncio.run(testenv.prepare(tmp_path)) is None
    seen = (tmp_path / "seen").read_text()
    assert str(tmp_path) in seen and "GH_TOKEN" not in seen and "secret" not in seen


def test_a_failure_comes_back_as_words_and_never_raises(tmp_path):
    (tmp_path / "Makefile").write_text(makefile("echo no network; exit 3"))
    note = asyncio.run(testenv.prepare(tmp_path))
    assert "failed" in note and "no network" in note


def test_a_slow_setup_is_stopped_with_what_it_started(tmp_path):
    (tmp_path / "Makefile").write_text(makefile("sleep 30 & echo $$! > pid; wait"))
    started = time.monotonic()
    note = asyncio.run(testenv.prepare(tmp_path, timeout=1))
    assert time.monotonic() - started < 10 and "took over 1 seconds" in note
    time.sleep(0.2)
    pid = (tmp_path / "pid").read_text().strip()
    assert subprocess.run(["ps", "-p", pid, "-o", "stat="], capture_output=True, text=True).stdout.strip() in ("", "Z")


def test_a_make_that_cant_start_is_a_note_too(tmp_path, monkeypatch):
    (tmp_path / "Makefile").write_text(makefile("true"))
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    assert "couldn't be run" in asyncio.run(testenv.prepare(tmp_path))


# --- the hub's sessions ----------------------------------------------------------------------
@pytest.fixture
def repo_with_env(tmp_path):
    """A repository whose default branch and pull request head both define test-env, writing a marker and a big .venv."""
    root = tmp_path / "remote"
    work = root / "boot"
    work.mkdir(parents=True)
    run = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=work, check=True, capture_output=True)
    run("init", "-q", "-b", "main")
    recipe = f"mkdir -p .venv && head -c 2000000 /dev/zero > .venv/big && pwd >> {tmp_path}/marker"
    (work / "Makefile").write_text(makefile(recipe))
    (work / ".gitignore").write_text("/.venv/\n")
    (work / "a").write_text("base")
    run("add", "-A"); run("commit", "-qm", "base")
    (work / "a").write_text("changed by the pr")
    run("add", "-A"); run("commit", "-qm", "pr")
    run("update-ref", "refs/pull/5/head", "HEAD")
    run("branch", "feature", "HEAD")
    run("reset", "-q", "--hard", "HEAD~1")
    return f"file://{root}/", tmp_path / "marker"


def start(tmp_path, remote, gh, **over):
    a = agents(tmp_path, clone_base=remote, gh=gh)
    a.shells = FakeShells()
    return a, asyncio.run(a.start(good(**over)))["name"]


def test_a_session_on_our_branch_gets_its_environment_and_the_venv_never_keeps_it(tmp_path, repo_with_env):
    remote, marker = repo_with_env
    a, name = start(tmp_path, remote, FakeGh(), action="issue-docs", number=5, persona="engineer", tools=[], hub_tools=[], model="opus")
    checkout = a.work / name / "boot"
    assert marker.read_text().strip() == str(checkout) and (checkout / ".venv" / "big").stat().st_size == 2000000
    assert asyncio.run(a.ignored_in(name)) == {"paths": [], "size": 0}  # it can be built again
    assert asyncio.run(a.forget(name)) is None and not checkout.exists()
    # Anything else that's ignored still counts.
    a, name = start(tmp_path, remote, FakeGh(), action="issue-docs", number=5, persona="engineer", tools=[], hub_tools=[], model="opus")
    checkout = a.work / name / "boot"
    (checkout / "out").mkdir()
    (checkout / "out" / "dump").write_bytes(b"x" * (agents_module.IGNORED_LIMIT + 1))
    git(checkout, "config", "--worktree", "core.excludesFile", str(tmp_path / "excl"))
    (tmp_path / "excl").write_text("out/\n")
    assert asyncio.run(a.forget(name)) == str(a.work / name)


def test_a_review_of_one_of_our_pull_requests_gets_it_too(tmp_path, repo_with_env):
    remote, marker = repo_with_env
    a, name = start(tmp_path, remote, FakeGh(cross=False))
    assert marker.exists() and (a.sessions / name / "checkout" / "boot" / ".venv").is_dir()


@pytest.mark.parametrize("cross", [True, None])
def test_a_forks_pull_request_never_has_its_makefile_run(tmp_path, repo_with_env, cross):
    remote, marker = repo_with_env
    a, name = start(tmp_path, remote, FakeGh(cross=cross))
    assert not marker.exists() and not (a.sessions / name / "checkout" / "boot" / ".venv").exists()
    assert "fork" in (a.sessions / name / "prompt.md").read_text()  # and the session is told there's no environment


def test_a_pull_request_nobody_could_ask_about_is_a_fork_for_this_too(tmp_path, repo_with_env):
    remote, marker = repo_with_env
    a, name = start(tmp_path, remote, None)  # no gh at all
    assert not marker.exists()


def test_a_failed_setup_starts_the_session_and_tells_it(tmp_path, repo_with_env):
    remote, marker = repo_with_env
    work = tmp_path / "remote" / "boot"
    (work / "Makefile").write_text(makefile("echo pip is offline; exit 1"))
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "break"], cwd=work, check=True, capture_output=True)
    a, name = start(tmp_path, remote, FakeGh(), action="issue-docs", number=5, persona="engineer", tools=[], hub_tools=[], model="opus")
    prompt = (a.sessions / name / "prompt.md").read_text()
    assert "make test-env" in prompt and "pip is offline" in prompt

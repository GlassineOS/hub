# SPDX-License-Identifier: GPL-2.0-or-later
"""Past sessions and cleaning up: what's removed is only what's safe, looked at again at the time."""
import asyncio
import itertools
import json
import shlex
import os
import subprocess
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from hubd.agents import _ORIGIN_REPO_RE, ENDED_FILE, AgentError, Agents, Library
from hubd.ghpolicy import check
from hubd.history import History

LIBRARY = Library(Path(__file__).parents[1] / "agents")


class FakeGh:
    """Holds the real policy to every call, as the real one does."""

    def __init__(self):
        self.prs = {}
        self.fail = False

    async def run(self, argv, *_a, **_k):
        check(argv)
        if self.fail:
            return {"code": 1, "stdout": "", "stderr": "no network"}
        query = parse_qs(urlsplit(argv[-1]).query)
        head = query["head"][0].split(":", 1)[1]
        assert query["head"][0].startswith("GlassineOS:") and query["state"] == ["all"]
        return {"code": 0, "stdout": json.dumps(self.prs.get(head, [])), "stderr": ""}


class FakeShells:
    def __init__(self):
        self.live, self.made, self.killed, self.cwds = set(), [], [], {}

    async def list(self):
        return [{"name": n, "cwd": self.cwds.get(n, "")} for n in self.live]

    async def new(self, name, cwd, command):
        self.live.add(name)
        self.made.append(name)

    async def kill(self, name):
        self.live.discard(name)
        self.killed.append(name)


def git(cwd, *a):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A workspace with a checkout of boot, its remote, and a Claude config dir for transcripts."""
    remote = tmp_path / "remote" / "boot"
    remote.mkdir(parents=True)
    git(remote, "init", "-q", "-b", "main")
    (remote / "a").write_text("a")
    git(remote, "add", "a"); git(remote, "commit", "-qm", "base")
    claude = tmp_path / "claude"
    claude.write_text("#!/bin/sh\n")
    claude.chmod(0o755)
    gh = FakeGh()
    a = Agents(LIBRARY, FakeShells(), tmp_path / "state", claude=str(claude), mcp_url="u", agent_token="t",
               clone_base=str(tmp_path / "remote") + "/", gh=gh, workspace=tmp_path / "ws",
               environment={"CLAUDE_CONFIG_DIR": str(tmp_path / "cc")})
    return a, gh, tmp_path


def transcript(tmp_path, session_id, *rows):
    folder = tmp_path / "cc" / "projects" / "x"
    folder.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"type": role, "message": {"content": text}}) for role, text in rows]
    (folder / f"{session_id}.jsonl").write_text("\n".join(lines + ["not json", '{"type": "system"}']) + "\n")


_numbers = itertools.count(1)


def full_session(a, name="s", number=None):
    """A session of its own issue: one on the same issue would find it held (012 FR-103)."""
    config = {**a.defaults("issue-docs", "boot", number or next(_numbers)), "name": name}
    return asyncio.run(a.start(config))["name"]


def run(coroutine):
    return asyncio.run(coroutine)


def test_a_session_that_ends_is_remembered_with_its_last_words(world):
    a, _gh, tmp = world
    name = full_session(a)
    record = json.loads((a.sessions / name / "session.json").read_text())
    transcript(tmp, record["session_id"], ("user", "Do it"), ("assistant", "Done it"), ("user", "Thanks"), ("assistant", "Bye"))
    a.shells.live.discard(name)
    assert run(a.forget(name)) is None
    row = run(a.past())[0]
    assert (row["name"], row["kind"], row["worktree"], row["turns"], row["last"]) == (name, "ended", "removed", 2, "Bye")


def test_the_steward_isnt_listed(world):
    a, _gh, tmp = world
    run(a.start(a.defaults("project-steward", None, None)))
    a.shells.live.clear()
    assert run(a.past()) == []
    run(a.forget("steward"))
    assert run(a.past()) == []


def test_a_running_session_isnt_past_and_a_lost_one_is_interrupted(world):
    a, _gh, _tmp = world
    name = full_session(a)
    assert run(a.past()) == []
    a.shells.live.discard(name)
    row = run(a.past())[0]
    assert (row["kind"], row["worktree"], row["transcript"]) == ("interrupted", "kept", False)
    a.shells.live.add(name)
    (a.sessions / name / ENDED_FILE).write_text("")
    assert run(a.past())[0]["kind"] == "finished"


def test_restore_and_resume_brings_the_checkout_back_at_the_same_path(world):
    a, _gh, tmp = world
    name = full_session(a)
    session_id = json.loads((a.sessions / name / "session.json").read_text())["session_id"]
    transcript(tmp, session_id, ("user", "x"))
    into = a.work / name / "boot"
    assert into.is_dir()
    a.shells.live.discard(name)
    run(a.forget(name))
    assert not into.exists()
    assert run(a.resume_past(session_id))["name"] == name
    assert (into / ".git").exists() and name in a.shells.live
    assert (a.sessions / name / "persona.md").read_text() and (a.sessions / name / "prompt.md").read_text()
    assert a.history.get(session_id) is None
    assert git(into, "rev-parse", "--abbrev-ref", "HEAD").strip() == f"agent/{name}"


def test_resume_keeps_the_record_if_it_fails_and_refuses_a_taken_name(world):
    a, _gh, tmp = world
    name = full_session(a)
    session_id = json.loads((a.sessions / name / "session.json").read_text())["session_id"]
    a.shells.live.discard(name)
    run(a.forget(name))
    with pytest.raises(AgentError, match="transcript is gone"):
        run(a.resume_past(session_id))
    assert a.history.get(session_id) and not (a.sessions / name).exists()
    transcript(tmp, session_id, ("user", "x"))
    full_session(a)
    with pytest.raises(AgentError, match="in use"):
        run(a.resume_past(session_id))
    assert a.history.get(session_id)


@pytest.mark.parametrize("bad", ["../../etc/passwd", None, 3, "x" * 100])
def test_a_transcript_is_only_for_a_session_the_hub_ran(world, bad):
    a, _gh, _tmp = world
    with pytest.raises(AgentError):
        run(a.past_transcript(bad))


def test_an_unknown_id_doesnt_read_another_transcript(world):
    a, _gh, tmp = world
    transcript(tmp, "aaaaaaaa-1111", ("user", "someone else's"))
    with pytest.raises(AgentError):
        run(a.past_transcript("aaaaaaaa-1111"))


def test_search_finds_words_and_ignores_case(world):
    a, _gh, tmp = world
    name = full_session(a)
    session_id = json.loads((a.sessions / name / "session.json").read_text())["session_id"]
    transcript(tmp, session_id, ("user", "Look at the LUT table"))
    a.shells.live.discard(name)
    assert "LUT" in run(a.past_search("lut"))["matches"][session_id]
    assert run(a.past_search("nothing like this"))["matches"] == {}
    with pytest.raises(AgentError):
        run(a.past_search("x"))


def transcripts_long(tmp_path):
    transcript(tmp_path, "b" * 12, *[("assistant", f"m{i}") for i in range(250)])
    return next((tmp_path / "cc" / "projects").glob("*/*.jsonl"))


def test_a_long_transcript_says_what_it_left_out(tmp_path):
    read = History.read(transcripts_long(tmp_path))
    assert read["cut"] == 50 and read["messages"][-1]["text"] == "m249"


def test_a_design_session_is_restored_in_ui(world):
    """011 FR-003: its worktree comes back in ui, on its own branch, though the issue is boot's."""
    a, gh, tmp = world
    ui = tmp / "remote" / "ui"
    ui.mkdir()
    git(ui, "init", "-q", "-b", "main")
    (ui / "board").write_text("b")
    git(ui, "add", "board"); git(ui, "commit", "-qm", "base")

    async def visibility(argv, *_a, **_k):
        if "/pulls?" in argv[-1]:
            return await FakeGh.run(gh, argv)
        return {"code": 0, "stdout": json.dumps({"private": False}), "stderr": ""}
    a.gh = type("Gh", (), {"run": staticmethod(visibility)})()
    name = run(a.start({**a.defaults("design", "boot", 3), "name": "d"}))["name"]
    session_id = a.session_id_of(name)
    transcript(tmp, session_id, ("user", "x"))
    into = a.work / name / "ui"
    (into / "board").write_text("changed")
    git(into, "commit", "-qam", "a board")
    a.shells.live.discard(name)
    assert run(a.past())[0]["worktree"] == "kept"
    run(a.forget(name, discard=True))
    assert not into.exists() and run(a.past())[0]["worktree"] == "removed"
    assert run(a.resume_past(session_id))["name"] == name
    assert git(into, "rev-parse", "--abbrev-ref", "HEAD").strip() == f"agent/{name}"
    assert (into / "board").read_text() == "changed" and not (a.work / name / "boot").exists()


def test_a_session_being_removed_cant_be_restored(world):
    a, _gh, tmp = world
    name = full_session(a)
    session_id = a.session_id_of(name)
    transcript(tmp, session_id, ("user", "x"))
    a.shells.live.discard(name)
    run(a.forget(name))
    a._removing.add(name)
    with pytest.raises(AgentError, match="cleaned up"):
        run(a.resume_past(session_id))


def test_restoring_keeps_commits_github_never_had(world):
    a, _gh, tmp = world
    name = full_session(a)
    session_id = a.session_id_of(name)
    transcript(tmp, session_id, ("user", "x"))
    into = a.work / name / "boot"
    (into / "local").write_text("x")
    git(into, "add", "local")
    git(into, "commit", "-qm", "local")
    a.shells.live.discard(name)
    run(a.forget(name, discard=True))
    assert not into.exists() and a.history.get(session_id)
    run(a.resume_past(session_id))
    assert (into / "local").read_text() == "x"


def test_an_older_conversation_cant_land_on_a_later_run(world):
    a, _gh, tmp = world
    first = full_session(a, "same")
    old = a.session_id_of(first)
    transcript(tmp, old, ("user", "x"))
    a.shells.live.discard(first)
    run(a.forget(first))
    second = full_session(a, "same")
    newer = a.session_id_of(second)
    transcript(tmp, newer, ("user", "y"))
    a.shells.live.discard(second)
    run(a.forget(second))
    with pytest.raises(AgentError, match="later session"):
        run(a.resume_past(old))
    assert run(a.resume_past(newer))


def test_search_skips_a_transcript_too_long_to_read(tmp_path, monkeypatch):
    monkeypatch.setattr("hubd.history.MAX_SEARCH_BYTES", 400)
    long, short = tmp_path / "long.jsonl", tmp_path / "short.jsonl"
    short.write_text(json.dumps({"type": "user", "message": {"content": "needle"}}) + "\n")
    long.write_text(json.dumps({"type": "user", "message": {"content": "needle " + "x" * 800}}) + "\n")
    os.utime(short, (1, 1))
    found = History.search({"long": long, "short": short}, "needle")
    assert list(found["matches"]) == ["short"] and found["cut"]


def test_a_full_disk_doesnt_stop_a_session_ending(world, monkeypatch):
    a, _gh, _tmp = world
    name = full_session(a)
    def full(*_a, **_k):
        raise OSError("no space")
    monkeypatch.setattr(a.history, "add", full)
    a._remember(name)


def test_restoring_a_merged_pull_request_branch_uses_the_pull_ref(world):
    a, gh, tmp = world
    remote = tmp / "remote" / "boot"
    git(remote, "switch", "-qc", "fix-foo")
    (remote / "fix").write_text("f")
    git(remote, "add", "fix")
    git(remote, "commit", "-qm", "fix")
    git(remote, "switch", "-q", "main")
    head = git(remote, "rev-parse", "fix-foo").strip()
    git(remote, "update-ref", "refs/pull/7/head", head)
    git(remote, "branch", "-qD", "fix-foo")  # merged, and deleted as usual
    plain = gh.run

    async def viewing(argv, *x, **y):
        if argv[:2] == ["pr", "view"]:
            return {"code": 0, "stdout": json.dumps({"isCrossRepository": False, "headRefName": "fix-foo"}), "stderr": ""}
        return await plain(argv, *x, **y)
    gh.run = viewing
    into = tmp / "co" / "boot"
    run(a._checkout("pr-branch", "boot", 7, "s", into, restoring=True))
    assert (into / "fix").read_text() == "f" and git(into, "rev-parse", "--abbrev-ref", "HEAD").strip() == "fix-foo"
    with pytest.raises(AgentError):  # a new session on it still needs the branch
        run(a._checkout("pr-branch", "boot", 7, "t", tmp / "co2" / "boot"))


@pytest.mark.parametrize("url, repo", [("https://github.com/GlassineOS/.github.git", ".github"), ("git@github.com:GlassineOS/boot.git", "boot"),
                                       ("https://github.com/GlassineOS/boot", "boot")])
def test_the_repository_comes_from_origin_not_the_folder(url, repo):
    assert _ORIGIN_REPO_RE.search(url).group(1) == repo


def test_past_narrows_by_persona_repository_and_outcome(world):
    """004 FR-016: hubd filters; a filter that isn't a name is refused."""
    a, _gh, _tmp = world
    first, second = full_session(a, "one"), full_session(a, "two")
    a.shells.live.discard(first)
    a.shells.live.discard(second)
    (a.sessions / second / ENDED_FILE).write_text("")
    assert {r["name"] for r in run(a.past())} == {first, second}
    assert [r["name"] for r in run(a.past(outcome="finished"))] == [second]
    assert [r["name"] for r in run(a.past(outcome="interrupted"))] == [first]
    assert {r["name"] for r in run(a.past(persona="engineer", repo="boot"))} == {first, second}
    assert run(a.past(persona="code-reviewer")) == [] and run(a.past(repo="kernel")) == []
    for bad in ({"outcome": "gone"}, {"repo": "../etc"}, {"persona": "a b"}):
        with pytest.raises(AgentError):
            run(a.past(**bad))


def test_a_plain_shell_can_start_in_a_repositorys_checkout_or_its_worktrees(world):
    """004 FR-015: the workspace's checkout first, then each session worktree of that repository."""
    a, _gh, _tmp = world
    name = full_session(a, "wt")
    places = a.worktrees("boot")
    assert places[0] == {"path": str(a.main_checkout("boot")), "label": "the workspace's checkout"}
    assert {"path": str(a.work / name / "boot"), "label": f"session {name}"} in places
    assert a.worktrees("kernel") == []
    with pytest.raises(AgentError):
        a.worktrees("../boot")


def test_running_again_is_by_the_conversation_not_the_name(world):
    """#36 review, 3 (004 FR-018): a resumed conversation's row says it's running again; an older one with the same name, while
    a later session uses it, is a different conversation and doesn't."""
    a, _gh, tmp = world
    first = full_session(a, "same")
    old = a.session_id_of(first)
    transcript(tmp, old, ("user", "x"))
    a.shells.live.discard(first)
    run(a.forget(first))
    second = full_session(a, "same")
    newer = a.session_id_of(second)
    transcript(tmp, newer, ("user", "y"))
    a.shells.live.discard(second)
    run(a.forget(second))
    assert {r["id"]: r["running_again"] for r in run(a.past())} == {old: False, newer: False}
    # While it starts again (resume_past's own steps: its folder back, the name starting, its history kept until it runs).
    record = a.history.get(newer)
    (a.sessions / "same").mkdir(mode=0o700)
    (a.sessions / "same" / "session.json").write_text(json.dumps({k: record[k] for k in record if k not in ("how", "ended")}))
    a._starting.add("same")
    assert {r["id"]: r["running_again"] for r in run(a.past())} == {old: False, newer: True}
    a._starting.discard("same")
    run(a.forget("same"))
    # Once it runs, its row goes and the older conversation still offers its own buttons.
    run(a.resume_past(newer))
    assert {r["id"]: r["running_again"] for r in run(a.past())} == {old: False}


def test_a_running_session_shows_its_conversation(world):
    """014: words and what ran between them, by the session's name; asked again with the same stamp, only that it's the same."""
    a, _gh, tmp = world
    name = full_session(a)
    assert run(a.talk(name)) == {"stamp": None, "messages": [], "cut": 0}
    record = json.loads((a.sessions / name / "session.json").read_text())
    use = lambda tool, **args: {"type": "tool_use", "name": tool, "input": args}  # noqa: E731
    transcript(tmp, record["session_id"], ("user", "Do it<system-reminder>not\nsaid</system-reminder>"),
               ("assistant", [{"type": "thinking", "thinking": "hidden"}, {"type": "text", "text": "I look."}, use("Bash", command="make  check\nls")]),
               ("user", [{"type": "tool_result", "content": "a long output"}]), ("assistant", [use("mcp__glassine-hub__get_issue", number=3)]), ("assistant", "Done"))
    got = run(a.talk(name))
    assert got["messages"] == [{"role": "user", "text": "Do it"}, {"role": "assistant", "text": "I look."},
                               {"role": "tools", "lines": ["Bash: make check ls", "get_issue"]}, {"role": "assistant", "text": "Done"}]
    assert run(a.talk(name, got["stamp"])) == {"stamp": got["stamp"], "same": True}
    for bad in ("../x", None, "nobody"):
        with pytest.raises(AgentError):
            run(a.talk(bad))


def test_a_turn_the_hub_or_a_session_typed_isnt_shown_as_yours(world):
    a, _gh, tmp = world
    name = full_session(a)
    record = json.loads((a.sessions / name / "session.json").read_text())
    transcript(tmp, record["session_id"], ("user", "From the hub, not from the person and not from a session. News."), ("user", "[From the hub, not from the person or a session] Free."),
               ("user", "From the steward session, not from the person. It's a request: look."), ("user", "From the hub, look at this"))
    assert [m.get("by") for m in run(a.talk(name))["messages"]] == ["the hub", "the hub", "steward", None]

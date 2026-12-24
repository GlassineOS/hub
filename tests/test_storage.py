# SPDX-License-Identifier: GPL-2.0-or-later
"""Storage: one list of worktrees and sessions, a policy that removes, and the undo. Real git, all under tmp_path."""
import asyncio
import json
import os
import shutil
import stat
import subprocess
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from hubd import storage as storagelib
from hubd.agents import ENDED_FILE, AgentError, Agents, Library
from hubd.ghpolicy import check
from hubd.storage import DAY, StorageError

LIBRARY = Library(Path(__file__).parents[1] / "agents")


class FakeGh:
    def __init__(self):
        self.prs = []
        self.fail = False

    async def run(self, argv, *_a, **_k):
        check(argv)
        if self.fail:
            return {"code": 1, "stdout": "", "stderr": "no network"}
        query = parse_qs(urlsplit(argv[-1]).query)
        if "head" in query:
            head = query["head"][0].split(":", 1)[1]
            found = [p for p in self.prs if p["head"]["ref"] == head]
        else:
            assert query["state"] == ["all"] and query["sort"] == ["updated"]
            page = int(query["page"][0])
            found = sorted(self.prs, key=lambda p: p["updated_at"], reverse=True)[(page - 1) * 100:page * 100]
        return {"code": 0, "stdout": json.dumps(found), "stderr": ""}

    def pr(self, number, ref, sha, state="merged", days=10):
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * DAY))
        self.prs = [p for p in self.prs if p["number"] != number] + [{
            "number": number, "state": "open" if state == "open" else "closed", "merged_at": stamp if state == "merged" else None,
            "closed_at": None if state == "open" else stamp, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "head": {"ref": ref, "sha": sha, "repo": {"full_name": "GlassineOS/boot"}}}]


class FakeShells:
    def __init__(self):
        self.live, self.cwds, self.killed = set(), {}, []

    async def list(self):
        return [{"name": n, "cwd": self.cwds.get(n, "")} for n in self.live]

    async def new(self, name, cwd, command):
        self.live.add(name)

    async def kill(self, name):
        self.live.discard(name)
        self.killed.append(name)


class Clock:
    """Time as the module sees it, so that fresh files can be old."""

    def __init__(self):
        self.offset = 0.0
        self.strftime, self.gmtime = time.strftime, time.gmtime

    def time(self):
        return time.time() + self.offset



def git(cwd, *a):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "protocol.file.allow=always", *a], cwd=cwd,
                          check=True, capture_output=True, text=True).stdout.strip()


def run(coroutine):
    return asyncio.run(coroutine)


class World:
    def __init__(self, tmp, monkeypatch):
        self.tmp = tmp
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
        self.clock = Clock()
        monkeypatch.setattr(storagelib, "time", self.clock)
        claude = tmp / "claude"
        claude.write_text("#!/bin/sh\n")
        claude.chmod(0o755)
        self.gh = FakeGh()
        self.shells = FakeShells()
        self.a = Agents(LIBRARY, self.shells, tmp / "state", claude=str(claude), mcp_url="u", agent_token="t",
                        clone_base=str(tmp / "remote") + "/", gh=self.gh, workspace=tmp / "ws",
                        environment={"CLAUDE_CONFIG_DIR": str(tmp / "cc")})
        self.s = self.a.storage
        (tmp / "ws" / "work").mkdir(parents=True)
        self.remote = self.repo("boot")
        self.main = tmp / "ws" / "boot"

    def repo(self, name):
        remote = self.tmp / "remote" / name
        remote.mkdir(parents=True)
        git(remote, "init", "-q", "-b", "main")
        (remote / "a").write_text("a")
        (remote / ".gitignore").write_text(".env\n.venv/\nbuild/\nresults/\nlink\n")
        git(remote, "add", ".")
        git(remote, "commit", "-qm", "base")
        git(self.tmp, "clone", "-q", str(remote), str(self.tmp / "ws" / name))
        return remote

    def task(self, name, repo="boot", folder=None):
        into = self.tmp / "ws" / "work" / (folder or name) / repo
        git(self.tmp / "ws" / repo, "worktree", "add", "-q", "-b", name, str(into), "origin/main")
        return into

    def commit(self, into, file="work", push=False):
        (into / file).write_text(file)
        git(into, "add", file)
        git(into, "commit", "-qm", file)
        if push:
            git(into, "push", "-q", "origin", "HEAD")
        return git(into, "rev-parse", "HEAD")

    def merged(self, name, number=7, days=10, state="merged"):
        """A branch with a pushed commit, its pull request finished and the branch deleted on GitHub, as is usual."""
        into = self.task(name)
        tip = self.commit(into, name, push=True)
        git(self.remote, "update-ref", f"refs/pull/{number}/head", tip)
        self.gh.pr(number, name, tip, state, days)
        if state != "open":
            git(self.remote, "update-ref", "-d", f"refs/heads/{name}")
        return into

    def items(self):
        run(self.s.scan())
        return {i["name"]: i for i in self.s.items(self.clock.time())}

    def item(self, name):
        return self.items()[name]

    def remove(self, name, **options):
        return run(self.s.remove([self.item(name)["id"]], **options))

    def later(self, days):
        self.clock.offset = days * DAY

    def refs(self, repo="boot"):
        return git(self.tmp / "ws" / repo, "for-each-ref", "--format=%(refname)", "refs/hub/removed")

    def session(self, name, number=1):
        config = {**self.a.defaults("issue-docs", "boot", number), "name": name}
        return run(self.a.start(config))["name"]

    def transcript(self, sid, *texts, folder="x"):
        where = self.tmp / "cc" / "projects" / folder
        where.mkdir(parents=True, exist_ok=True)
        path = where / f"{sid}.jsonl"
        path.write_text("".join(json.dumps({"type": "user", "message": {"content": t}}) + "\n" for t in texts))
        return path


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def listing(folder):
    """Everything under a folder, but git's own file: what a restore must bring back."""
    out = {}
    for path in sorted(Path(folder).rglob("*")):
        if path.name == ".git":
            continue
        rel = str(path.relative_to(folder))
        if path.is_symlink():
            out[rel] = ("link", os.readlink(path))
        elif path.is_file():
            out[rel] = ("file", path.read_text(), stat.S_IMODE(path.stat().st_mode))
        else:
            out[rel] = ("folder",)
    return out


# --- states ---------------------------------------------------------------------------------------
def test_each_state_is_said(world):
    world.merged("done-merged", 1)
    world.merged("done-closed", 2, state="closed")
    world.merged("still-open", 3, state="open")
    world.task("no-commits")
    world.commit(world.task("pushed"), "pushed", push=True)
    world.commit(world.task("committed"), "c")
    (world.task("changed") / "new").write_text("x")
    items = world.items()
    got = {n: i["state"] for n, i in items.items()}
    assert got == {"done-merged": "done", "done-closed": "done", "still-open": "open", "no-commits": "done", "pushed": "pushed",
                   "committed": "work", "changed": "work"}
    assert "#1 is merged" in items["done-merged"]["why"] and items["done-merged"]["repos"][0]["unpushed"] == 0
    assert items["committed"]["only_here"] == [{"what": "commits", "count": 1, "bytes": 0}]
    assert items["changed"]["repos"][0]["dirty"] == 1
    assert all(i["where"] == "work" and i["size"] > 0 for i in items.values())


def test_a_pull_request_at_another_commit_isnt_done(world):
    into = world.merged("after", 4)
    world.commit(into, "more")
    item = world.item("after")
    assert item["state"] == "work" and item["repos"][0]["unpushed"] == 1


def test_a_pushed_branch_that_github_no_longer_has_is_work(world):
    into = world.task("gone")
    world.commit(into, "x", push=True)
    git(world.remote, "update-ref", "-d", "refs/heads/gone")
    assert world.item("gone")["state"] == "work"


def test_if_github_cant_be_asked_it_is_unknown_and_nothing_goes_by_itself(world):
    world.merged("m", 1)
    (world.task("changed") / "new").write_text("x")
    world.gh.fail = True
    items = world.items()
    assert items["m"]["state"] == "unknown" and items["m"]["goes"] is None and "couldn't be asked" in items["m"]["why"]
    assert items["changed"]["state"] == "work"  # changes are changes, whatever GitHub says
    world.s.set_policy({"on": True, "work_days": None})
    world.later(400)
    run(world.s.run())
    assert (world.tmp / "ws" / "work" / "m").exists()


def test_a_process_a_shell_or_a_lock_keeps_it_in_use(world):
    into = world.merged("m", 1)
    process = subprocess.Popen(["sleep", "30"], cwd=into)
    try:
        assert world.item("m")["state"] == "inuse"
        assert "process" in world.remove("m")["failed"][0]["error"] and into.exists()
    finally:
        process.kill()
        process.wait()
    world.shells.live.add("shell-1")
    world.shells.cwds["shell-1"] = str(into)
    assert "shell-1" in world.item("m")["why"]
    world.shells.live.clear()
    git(world.main, "worktree", "lock", str(into))
    assert world.item("m")["state"] == "inuse"
    assert world.remove("m")["removed"] == []


def test_ignored_files_past_the_limit_are_files_and_rebuildable_ones_dont_count(world, monkeypatch):
    monkeypatch.setattr(storagelib, "SAVE_LIMIT", 1000)
    into = world.merged("m", 1)
    (into / ".venv").mkdir()
    (into / ".venv" / "big").write_text("x" * 50_000)
    item = world.item("m")
    assert item["state"] == "done" and item["rebuildable"] >= 50_000
    (into / "results").mkdir()
    (into / "results" / "run").write_text("y" * 2000)
    (into / ".env").write_text("TOKEN=1")
    item = world.item("m")
    assert item["state"] == "files" and item["goes"] is None
    assert "may be lost" in world.remove("m")["failed"][0]["error"] and into.exists()
    result = world.remove("m", lose_files=True)
    assert result["removed"] and not into.exists()
    restored = run(world.s.restore(world.s._log()[-1]["id"]))
    assert restored and (into / ".env").read_text() == "TOKEN=1" and not (into / "results" / "run").exists()


def test_large_files_go_by_the_rule_only_when_it_has_days(world, monkeypatch):
    monkeypatch.setattr(storagelib, "SAVE_LIMIT", 1000)
    into = world.merged("m", 1)
    (into / "results").mkdir()
    (into / "results" / "run").write_text("y" * 2000)
    (into / ".env").write_text("TOKEN=1")
    world.s.set_policy({"on": True, "done_days": 0, "max_gb": 1})
    world.later(400)
    run(world.s.run())
    assert into.exists() and world.item("m")["state"] == "files"
    world.s.set_policy({"files_days": 30})
    run(world.s.run())
    entry = world.s._log()[-1]
    assert not into.exists() and entry["rule"] == "files" and entry["lost"]["count"] == 1
    run(world.s.restore(entry["id"]))
    assert (into / ".env").read_text() == "TOKEN=1" and not (into / "results" / "run").exists()


def test_a_build_folder_outside_a_worktree_isnt_called_rebuildable(world):
    into = world.merged("m", 1)
    for folder in (into / "build", into.parent / "build", into.parent / ".venv"):
        folder.mkdir()
        (folder / "x").write_text("x" * 100_000)
    assert 200_000 <= world.item("m")["rebuildable"] < 300_000


# --- save, remove, restore -------------------------------------------------------------------------
def test_remove_and_restore_brings_everything_back(world):
    other = world.repo("ui")
    assert other
    boot = world.task("t", folder="t")
    ui = world.task("t", "ui", folder="t")
    (boot / "a").write_text("staged")
    git(boot, "add", "a")
    (boot / "a").write_text("staged, then more")
    tip = world.commit(ui, "kept-commit")
    (ui / "untracked").write_text("u")
    (boot / "secret-ish").write_text("s")
    (boot / "secret-ish").chmod(0o600)
    (boot / "run.sh").write_text("#!/bin/sh\n")
    (boot / "run.sh").chmod(0o755)
    (ui / ".gitignore").unlink()  # a deletion
    (ui / "untracked-link").symlink_to("/etc/hostname")
    git(ui, "config", "core.excludesFile", "/dev/null")
    (boot / ".env").write_text("TOKEN=1")
    (boot / ".env").chmod(0o600)
    (boot / "results" / "deep").mkdir(parents=True)
    (boot / "results" / "deep" / "r").write_text("r")
    (boot / "results" / "empty").mkdir()
    (boot / "link").symlink_to("a")
    (boot / ".venv").mkdir()
    (boot / ".venv" / "lib").write_text("built")
    folder = world.tmp / "ws" / "work" / "t"
    (folder / "notes.md").write_text("loose")
    (folder / "scratch").mkdir()
    (folder / "scratch" / "f").write_text("f")
    before = listing(folder)
    status = {p: git(p, "status", "--porcelain", "--untracked-files=all", "--ignored") for p in (boot, ui)}
    main_index = (world.main / ".git" / "index").read_bytes()

    result = world.remove("t")
    assert result["removed"] and not result["failed"] and result["freed"] > 0
    assert not folder.exists()
    assert git(world.main, "for-each-ref", "refs/heads/t") == "" and world.refs() and world.refs("ui")
    assert (world.main / ".git" / "index").read_bytes() == main_index
    entry = world.s._log()[-1]
    assert entry["done"] and entry["by"] == "you" and entry["repos"] == ["boot", "ui"] and len(entry["saved"]["refs"]) == 2
    assert stat.S_IMODE(os.stat(entry["tar"]).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(world.s.folder / "log.json").st_mode) == 0o600
    assert stat.S_IMODE(os.stat(world.s.folder).st_mode) == 0o700

    run(world.s.restore(entry["id"]))
    after = listing(folder)
    built = {"t/.venv", "t/.venv/lib", "boot/.venv", "boot/.venv/lib"}
    assert after == {k: v for k, v in before.items() if k not in built}
    assert {p: git(p, "status", "--porcelain", "--untracked-files=all", "--ignored") for p in (boot, ui)} == \
           {p: "\n".join(x for x in s.split("\n") if ".venv" not in x).strip() for p, s in status.items()}
    assert git(boot, "show", ":a") == "staged"
    assert git(ui, "rev-parse", "HEAD") == tip and git(ui, "rev-parse", "--abbrev-ref", "HEAD") == "t"
    assert world.refs() == "" and world.s._log() == [] and not Path(entry["tar"]).exists()


def test_a_detached_head_and_a_hidden_change_come_back(world):
    into = world.task("d")
    git(into, "switch", "-q", "--detach")
    tip = world.commit(into, "only")
    git(into, "update-index", "--assume-unchanged", "a")
    (into / "a").write_text("hidden from status")
    assert world.item("d")["repos"][0]["dirty"] == 1
    assert world.remove("d")["removed"]
    run(world.s.restore(world.s._log()[-1]["id"]))
    assert (into / "a").read_text() == "hidden from status" and git(into, "rev-parse", "HEAD") == tip
    assert git(into, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"


def test_restore_is_refused_where_something_is(world):
    into = world.merged("m", 1)
    world.remove("m")
    entry = world.s._log()[-1]
    into.mkdir(parents=True)
    with pytest.raises(StorageError, match="exists"):
        run(world.s.restore(entry["id"]))
    assert world.s._log() and world.refs()
    for bad in ("../x", None, "0" * 16 + "-1"):
        with pytest.raises(StorageError):
            run(world.s.restore(bad))


@pytest.mark.parametrize("how", ["unreadable", "pack", "changed"])
def test_a_save_that_fails_removes_nothing(world, monkeypatch, how):
    into = world.task("t")
    (into / "new").write_text("x")
    (into / ".env").write_text("TOKEN=1")
    ident = world.item("t")["id"]
    if how == "unreadable":
        (into / ".env").chmod(0)
        if os.access(into / ".env", os.R_OK):
            pytest.skip("running as root")
    elif how == "pack":
        def full(*_a):
            raise OSError("no space")
        monkeypatch.setattr(world.s, "_pack", full)
    else:
        real = world.s._save

        async def and_then(*a):
            await real(*a)
            (into / "new").write_text("written while it was saved")
        monkeypatch.setattr(world.s, "_save", and_then)
    result = run(world.s.remove([ident]))
    assert result["removed"] == [] and result["failed"][0]["error"]
    assert into.exists() and (into / "new").exists() and git(world.main, "for-each-ref", "refs/heads/t")
    assert world.refs() == "" and world.s._log() == [] and not list((world.s.folder / "saved").glob("*"))


def test_symlinks_are_never_followed(world):
    outside = world.tmp / "outside"
    outside.mkdir()
    (outside / "precious").write_text("p")
    into = world.merged("m", 1)
    (into / "results").mkdir()
    (into / "results" / "out-there").symlink_to(outside)
    (into / "link").symlink_to(outside)
    (into / ".venv").mkdir()
    (into / ".venv" / "python").symlink_to(outside / "precious")
    (world.tmp / "ws" / "work" / "m" / "loose-link").symlink_to(outside)
    (world.tmp / "ws" / "work" / "a-link").symlink_to(outside)
    assert set(world.items()) == {"m"}
    assert world.remove("m")["removed"]
    assert (outside / "precious").read_text() == "p" and (world.tmp / "ws" / "work" / "a-link").is_symlink()
    run(world.s.restore(world.s._log()[-1]["id"]))
    assert os.readlink(into / "link") == str(outside) and list(outside.iterdir()) == [outside / "precious"]


def test_a_worktree_replaced_by_a_link_stays(world):
    into = world.merged("m", 1)
    ident = world.item("m")["id"]
    moved = world.tmp / "moved"
    into.rename(moved)
    into.symlink_to(moved)
    result = run(world.s.remove([ident]))
    assert (moved / "a").exists() and into.is_symlink()
    assert result["removed"] == [] or git(world.main, "for-each-ref", "refs/heads/m")


@pytest.mark.parametrize("what", ["clone", "ignored-worktree", "untracked-repo"])
def test_a_repository_inside_blocks_removal(world, what):
    into = world.merged("m", 1)
    if what == "clone":
        git(world.tmp, "clone", "-q", str(world.remote), str(world.tmp / "ws" / "work" / "m" / "mine"))
    elif what == "ignored-worktree":
        git(world.main, "worktree", "add", "-q", "--detach", str(into / "results" / "wt"))
    else:
        git(world.tmp, "clone", "-q", str(world.remote), str(into / "inner"))
    item = world.item("m")
    assert item["state"] == "unknown" and item["blocked"] and item["goes"] is None
    assert world.remove("m")["removed"] == [] and into.exists()


def test_a_submodules_own_work_blocks_and_a_clean_one_goes_and_returns(world):
    sub = world.tmp / "remote" / "sub"
    sub.mkdir()
    git(sub, "init", "-q", "-b", "main")
    world.commit(sub, "s")
    git(world.remote, "submodule", "add", "-q", str(sub), "sub")
    git(world.remote, "commit", "-qm", "add sub")
    git(world.main, "fetch", "-q")
    into = world.task("withsub")
    git(into, "submodule", "update", "--init", "--quiet")
    (into / "sub" / "new").write_text("n")
    item = world.item("withsub")
    assert item["state"] == "work" and item["blocked"] and item["goes"] is None
    assert "submodule" in world.remove("withsub")["failed"][0]["error"]
    git(into / "sub", "add", "new")
    git(into / "sub", "commit", "-qm", "mine")
    assert world.item("withsub")["blocked"] and world.remove("withsub")["removed"] == []
    git(into / "sub", "reset", "-q", "--hard", "HEAD~1")
    git(into / "sub", "reflog", "expire", "--expire=now", "--all")
    item = world.item("withsub")
    assert not item["blocked"], item
    assert world.remove("withsub")["removed"] and not into.exists()


def test_a_submodule_with_a_broken_pointer_is_saved_as_files(world):
    sub = world.tmp / "remote" / "sub"
    sub.mkdir()
    git(sub, "init", "-q", "-b", "main")
    world.commit(sub, "s")
    git(world.remote, "submodule", "add", "-q", str(sub), "sub")
    git(world.remote, "commit", "-qm", "add sub")
    git(world.main, "fetch", "-q")
    into = world.task("withsub")
    git(into, "submodule", "update", "--init", "--quiet")
    (into / "sub" / ".git").write_text("gitdir: ../nowhere/modules/sub\n")
    (into / "sub" / "s").write_text("edited")
    (into / "new").write_text("x")
    item = world.item("withsub")
    assert not item["blocked"] and item["state"] == "work" and {"what": "files", "count": 1, "bytes": 6} in item["only_here"]
    result = world.remove("withsub")
    assert result["removed"], result
    assert not into.exists()
    run(world.s.restore(world.s._log()[-1]["id"]))
    assert (into / "sub" / "s").read_text() == "edited" and (into / "new").read_text() == "x"


def test_a_worktree_elsewhere_is_listed_and_goes_only_when_said(world):
    path = world.tmp / "boot-wt-x"
    git(world.main, "worktree", "add", "-q", "-b", "x", str(path))
    item = world.item("boot-wt-x")
    assert (item["where"], item["state"], item["goes"]) == ("elsewhere", "done", None)
    world.s.set_policy({"elsewhere": True})
    assert world.item("boot-wt-x")["goes"]["rule"] == "done"
    assert world.remove("boot-wt-x")["removed"] and not path.exists() and (world.main / "a").exists()


# --- keeping ---------------------------------------------------------------------------------------
def test_keep_wins_over_everything(world):
    into = world.merged("m", 1)
    ident = world.item("m")["id"]
    run(world.s.keep([ident], True, "bring-up notes"))
    item = world.item("m")
    assert item["state"] == "kept" and item["kept"]["why"] == "bring-up notes" and item["goes"] is None
    world.s.set_policy({"on": True, "max_gb": 1, "done_days": 0})
    world.later(100)
    run(world.s.run())
    assert "keep" in world.remove("m", forget=True, lose_files=True, stop=True)["failed"][0]["error"] and into.exists()
    (world.s.folder / "kept.json").write_text("garbage")
    with pytest.raises((StorageError, ValueError)):
        run(world.s.run())
    assert into.exists() and world.s.is_kept("anything")
    (world.s.folder / "kept.json").unlink()
    run(world.s.keep([ident], False))
    run(world.s.run())
    assert not into.exists()


# --- the policy --------------------------------------------------------------------------------------
def test_policy_off_removes_nothing(world):
    into = world.merged("m", 1)
    world.later(1000)
    run(world.s.run())
    assert into.exists() and world.item("m")["goes"]["rule"] == "done" and world.s.policy()["on"] is False


def test_each_rule_and_the_two_day_floor(world):
    world.merged("done", 1, days=10)
    world.commit(world.task("pushed"), "p", push=True)
    world.merged("open", 3, state="open")
    world.commit(world.task("work"), "w")
    items = world.items()
    now = time.time()
    for name, days in (("pushed", 14), ("open", 30), ("work", 30)):
        assert items[name]["goes"]["rule"] == name
        assert items[name]["goes"]["at"] == pytest.approx(items[name]["used"] + days * DAY)
    # Merged ten days ago, used just now: the floor decides.
    assert items["done"]["goes"]["at"] == pytest.approx(items["done"]["used"] + 2 * DAY)
    assert all(i["goes"]["at"] > now + DAY for i in items.values())
    world.s.set_policy({k: 0 for k in ("done_days", "pushed_days", "open_days", "work_days")})
    assert all(i["goes"]["at"] >= i["used"] + 2 * DAY for i in world.items().values())
    world.s.set_policy({"done_days": None, "work_days": None})
    items = world.items()
    assert items["done"]["goes"] is None and items["work"]["goes"] is None and items["open"]["goes"]


def test_a_run_removes_only_what_is_due_and_says_what_it_did(world):
    done, work = world.merged("done", 1), world.task("work")
    world.commit(work, "w")
    world.s.set_policy({"on": True})
    run(world.s.run())
    assert done.exists()
    world.later(4)
    run(world.s.run())
    assert not done.exists() and work.exists()
    last = json.loads((world.s.folder / "last_run.json").read_text())
    assert last["count"] == 1 and last["bytes"] > 0 and last["failed"] == []
    assert world.s._log()[-1]["by"] == "policy" and world.s._log()[-1]["rule"] == "done"
    world.later(31)
    run(world.s.run())
    assert not work.exists()
    view = run(world.s.view())
    assert [e["name"] for e in view["removed"]] == ["work", "done"] and view["by_day"] and view["disk"]["total"]


def test_an_item_used_again_since_the_scan_stays(world, monkeypatch):
    into = world.merged("m", 1)
    world.s.set_policy({"on": True})
    world.later(4)
    real = world.s.scan

    async def scan_then_work():
        await real()
        (into / "new").write_text("x")
    monkeypatch.setattr(world.s, "scan", scan_then_work)
    run(world.s.run())
    assert into.exists() and "isn't due" in json.loads((world.s.folder / "last_run.json").read_text())["failed"][0]["error"]


def test_over_the_size_limit_the_longest_unused_goes_first(world):
    def item(name, state, size, age, where="work", blocked=None):
        now = 1_000_000_000
        return {"name": name, "state": state, "size": size, "used": now - age * DAY, "where": where, "blocked": blocked,
                "goes": {"at": now + DAY, "rule": state}}
    gb = 1_000_000_000
    items = [item("new", "done", 5 * gb, 1), item("older", "pushed", 2 * gb, 20), item("oldest", "work", 2 * gb, 30),
             item("kept", "kept", 9 * gb, 99), item("busy", "inuse", gb, 99), item("files", "files", gb, 99),
             item("away", "done", gb, 99, where="elsewhere"), item("blocked", "work", gb, 99, blocked="x"), item("open", "open", gb, 10)]
    policy = {**storagelib.DEFAULTS, "max_gb": 20}
    world.s.over_size(items, policy, 1_000_000_000)  # 23 GB: 3 over
    assert [i["name"] for i in items if i["goes"]["rule"] == "size"] == ["older", "open"]  # work that is only here comes last
    items = [item("older", "pushed", 2 * gb, 20), item("oldest", "work", 2 * gb, 30)]
    world.s.over_size(items, {**policy, "max_gb": 1, "work_days": None}, 1_000_000_000)
    assert [i["name"] for i in items if i["goes"]["rule"] == "size"] == ["older"]


@pytest.mark.parametrize("bad", [{"on": 1}, {"done_days": -1}, {"done_days": 3651}, {"done_days": True}, {"max_gb": 0},
                                 {"max_gb": 1.5}, {"other": 1}, {"elsewhere": "yes"}])
def test_bad_settings_are_refused(world, bad):
    with pytest.raises(StorageError):
        world.s.set_policy(bad)
    assert world.s.policy() == storagelib.DEFAULTS


def test_turning_it_on_waits_a_minute_and_turning_it_off_cancels(world, monkeypatch):
    into = world.merged("m", 1)
    world.later(4)
    monkeypatch.setattr(storagelib, "AFTER_CHANGE", 0.05)

    async def go():
        world.s.set_policy({"on": True})
        assert world.s.next_run and into.exists()
        world.s.set_policy({"on": False})
        await asyncio.sleep(0.2)
        assert into.exists() and world.s.next_run is None
        world.s.set_policy({"on": True})
        for _ in range(200):
            await asyncio.sleep(0.05)
            if not into.exists() and not world.s._busy.locked():
                return
    run(go())
    assert not into.exists()


def test_what_was_saved_is_dropped_after_ninety_days(world):
    world.task("t")
    (world.tmp / "ws" / "work" / "t" / "note").write_text("n")
    world.remove("t")
    entry = world.s._log()[-1]
    world.later(89)
    run(world.s.scan())
    assert world.refs() and world.s._log()
    world.later(91)
    run(world.s.scan())
    assert world.refs() == "" and world.s._log() == [] and not Path(entry["tar"]).exists()


# --- sessions ----------------------------------------------------------------------------------------
def test_a_session_item_and_its_worktree(world):
    name = world.session("s")
    into = world.a.work / name / "boot"
    sid = world.a.session_id_of(name)
    world.transcript(sid, "do it")
    item = world.item(name)
    assert item["state"] == "inuse" and item["sessions"][0]["running"] and item["sessions"][0]["transcript"]
    assert "running" in world.remove(name)["failed"][0]["error"] and into.exists()
    (into / "new").write_text("uncommitted")
    assert world.remove(name, stop=True)["removed"] and name in world.shells.killed
    assert not into.exists() and not (world.a.sessions / name).exists()
    assert world.a.history.get(sid)["name"] == name
    item = world.item(name)
    assert (item["where"], item["state"], item["sessions"][0]["outcome"]) == ("none", "session", "interrupted")
    assert "delete the session for good" in world.remove(name)["failed"][0]["error"]
    # It resumes, and what was saved comes back first.
    assert run(world.a.resume_past(sid))["name"] == name
    assert (into / "new").read_text() == "uncommitted" and git(into, "rev-parse", "--abbrev-ref", "HEAD") == f"agent/{name}"
    assert name in world.shells.live and world.s._log() == []


def test_a_resume_that_fails_doesnt_take_what_was_put_back(world, monkeypatch):
    name = world.session("s")
    into = world.a.work / name / "boot"
    sid = world.a.session_id_of(name)
    world.transcript(sid, "x")
    (into / "new").write_text("uncommitted")
    world.shells.live.clear()
    assert world.remove(name)["removed"]

    async def broken(_name):
        raise AgentError("no terminal")
    monkeypatch.setattr(world.a, "resume", broken)
    with pytest.raises(AgentError, match="no terminal"):
        run(world.a.resume_past(sid))
    assert (into / "new").read_text() == "uncommitted" and world.a.history.get(sid)


def test_deleting_for_good_takes_only_its_own_record_and_transcripts(world):
    first, second = world.session("one", 1), world.session("two", 2)
    ids = {n: world.a.session_id_of(n) for n in (first, second)}
    paths = {n: world.transcript(i, "x") for n, i in ids.items()}
    other = world.transcript("f" * 32, "not the hub's")
    beside = paths[first].with_suffix("")
    (beside / "subagents").mkdir(parents=True)
    pi = world.a.state / "transcripts" / f"{ids[first]}.jsonl"
    pi.parent.mkdir(parents=True)
    pi.write_text("")
    raw = world.a.state / "pi-sessions" / f"2026_{ids[first]}.jsonl"
    raw.parent.mkdir(parents=True)
    raw.write_text("")
    outside = world.tmp / "outside"
    outside.mkdir()
    (outside / f"{ids[first]}.jsonl").write_text("behind a link")
    (world.tmp / "cc" / "projects" / "linked").symlink_to(outside)
    world.shells.live.clear()
    (world.a.sessions / first / ENDED_FILE).write_text("")
    assert world.remove(first, forget=True)["removed"]
    assert not paths[first].exists() and not beside.exists() and not pi.exists() and not raw.exists()
    assert world.a.history.get(ids[first]) is None
    assert paths[second].exists() and other.exists() and (outside / f"{ids[first]}.jsonl").exists()
    assert first not in world.items() and second in world.items()


def test_the_session_rule_deletes_record_and_transcript(world):
    name = world.session("s")
    sid = world.a.session_id_of(name)
    path = world.transcript(sid, "x")
    world.shells.live.clear()
    assert world.remove(name)["removed"]
    world.s.set_policy({"on": True, "session_days": 90})
    world.later(80)
    run(world.s.run())
    assert path.exists() and world.a.history.get(sid)
    world.later(95)
    run(world.s.run())
    assert not path.exists() and world.a.history.get(sid) is None and world.items() == {}


def test_the_steward_is_never_listed(world):
    run(world.a.start(world.a.defaults("project-steward", None, None)))
    world.shells.live.clear()
    assert world.items() == {}


def test_a_kept_session_keeps_its_worktree_when_it_ends_and_its_record(world, monkeypatch):
    name = world.session("s")
    run(world.s.keep([world.item(name)["id"]], True))
    world.shells.live.clear()
    assert run(world.a.forget(name)) == str(world.a.work / name) and (world.a.work / name / "boot").exists()
    monkeypatch.setattr("hubd.history.MAX_RECORDS", 0)
    record = json.loads((world.a.sessions / name / "session.json").read_text())
    world.a.history.add(record, "you")
    assert world.a.history.get(record["session_id"])


# --- restarts, many at once, the door -------------------------------------------------------------
def test_a_removal_cut_short_can_be_restored_and_keeps_the_copies(world, monkeypatch):
    world.repo("ui")
    boot, ui = world.task("t", folder="t"), world.task("t", "ui", folder="t")
    (boot / "n").write_text("b")
    (ui / "n").write_text("u")
    ident = world.item("t")["id"]
    real = world.s._git

    async def dies(cwd, *args, **kw):
        if args[:2] == ("worktree", "remove") and str(args[-1]) == str(ui):
            raise StorageError("the power went")
        return await real(cwd, *args, **kw)
    monkeypatch.setattr(world.s, "_git", dies)
    assert run(world.s.remove([ident]))["failed"]
    assert not boot.exists() and ui.exists()
    again = storagelib.Storage(world.a)  # a restart reads what was written before anything went
    entry = again._log()[-1]
    assert not entry["done"] and run(again.view())["removed"][0]["partial"]
    run(again.restore(entry["id"]))
    assert (boot / "n").read_text() == "b" and world.refs() and world.refs("ui") and again._log()


def test_many_at_once_are_a_job(world):
    for n in ("a1", "b2", "c3"):
        world.task(n)
    run(world.s.scan())
    ids = [i["id"] for i in world.s.items(time.time())]

    async def go():
        answer = await world.s.remove(ids + ["0" * 16])
        assert answer["job"] == {"done": 0, "of": 4}
        with pytest.raises(StorageError, match="already"):
            await world.s.remove(ids)
        await world.s._job_task
    run(go())
    assert world.s.job is None and len(world.s.last_job["removed"]) == 3 and len(world.s.last_job["failed"]) == 1
    assert list((world.tmp / "ws" / "work").iterdir()) == []


@pytest.mark.parametrize("ids", [None, [], "x", ["../x"], [1]])
def test_bad_ids_are_refused(world, ids):
    with pytest.raises(StorageError):
        run(world.s.remove(ids))


def test_only_a_login_reaches_any_of_it(world):
    from hubd import auth
    from hubd.server import Hubd
    hub = Hubd(world.gh, world.shells, auth.Sessions(), "agent-token", authenticate=lambda *_a: True, agents=world.a)
    into = world.merged("m", 1)
    ops = ("view", "scan", "keep", "policy", "remove", "restore")
    for op in ops:
        for extra in ({}, {"token": "agent-token"}, {"agent_token": "agent-token"}):
            reply = run(hub.request({"op": f"storage.{op}", "ids": [world.item("m")["id"]], "keep": True, "on": True, **extra}))
            assert reply == {"ok": False, "error": "login required", "denied": True}
    token = hub.sessions.create()
    view = run(hub.request({"op": "storage.view", "token": token}))
    assert view["ok"] and view["items"][0]["name"] == "m"
    assert run(hub.request({"op": "storage.policy", "token": token, "done_days": 5}))["policy"]["done_days"] == 5
    assert not run(hub.request({"op": "storage.policy", "token": token, "nope": 5}))["ok"]
    assert run(hub.request({"op": "storage.remove", "token": token, "ids": [view["items"][0]["id"]]}))["removed"] and not into.exists()
    assert run(hub.request({"op": "storage.restore", "token": token, "id": world.s._log()[-1]["id"]}))["ok"] and into.exists()


def test_the_pull_request_list_is_fetched_again_only_as_far_as_it_changed(world):
    for n in range(150):
        world.gh.pr(n + 1, f"b{n}", "0" * 40)
    first = run(world.s._pull_requests("boot"))
    assert len(first) == 150 and len(run(world.s._pull_requests("boot"))) == 150


def test_read_only_checkouts_are_items_and_return(world):
    name = "pr-review-boot-1"
    checkout = world.a.sessions / name / "checkout"
    checkout.mkdir(parents=True)
    (world.a.sessions / name / "session.json").write_text(json.dumps({"session_id": "c" * 32, "name": name, "config": world.a.defaults("pr-review", "boot", 1)}))
    clone = world.a.state / "repos" / "boot"
    git(world.tmp, "clone", "-q", "--bare", str(world.remote), str(clone))
    later = world.commit(world.remote, "later")
    git(clone, "fetch", "-q", "origin", "HEAD")  # as the hub does: no ref of the clone moves
    git(clone, "worktree", "add", "-q", "--detach", str(checkout / "boot"), later)
    git(world.remote, "commit", "--amend", "-qm", "rewritten")
    item = world.item(name)
    assert (item["where"], item["state"]) == ("sessions", "done")
    assert world.remove(name)["removed"] and not (world.a.sessions / name).exists()
    assert world.a.history.get("c" * 32)
    run(world.s.restore(world.s._log()[-1]["id"]))
    assert (checkout / "boot" / "a").read_text() == "a"
    shutil.rmtree(world.a.sessions / name)

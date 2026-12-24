# SPDX-License-Identifier: GPL-2.0-or-later
"""Worktrees and sessions as one list, a retention policy that removes, and an undo.

An item is a task folder in work/, a session's read-only checkout, a linked worktree anywhere else, or a past
session with no worktree left. Removing one is save, then remove: what's uncommitted goes into a commit under
refs/hub/removed/ in the repository it belongs to, ignored and loose files into a tar in this module's state folder,
and only then does git take the worktree. Anything that can't be saved stops the removal before it starts.

This code deletes people's work if it is wrong. It removes only paths git itself lists as linked worktrees, never a
main checkout and never through a symlink, and when it isn't sure it leaves the item where it is.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import tarfile
import tempfile
import time
from datetime import datetime
from pathlib import Path

from . import handoff, history
from .ghpolicy import ORG, Refused

log = logging.getLogger("hubd.storage")

# Folders a build makes again. Only ignored ones are dropped unsaved: the same name under version control is content.
REBUILDABLE = {"node_modules", ".venv", "venv", "target", "build", "dist", "__pycache__", ".cache", "out", ".pytest_cache"}
# Outside git there's no ignore rule to say so, and "build" or "out" may be anything: only the unambiguous names.
LOOSE_REBUILDABLE = {"node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".cache"}
SAVE_LIMIT = 50 * 1024 * 1024  # bytes of ignored and loose files saved for one item
RETAIN = 90 * 86400            # how long what was saved is kept
FLOOR = 2 * 86400              # nothing used this recently goes by itself
RUN_LIMIT = 1000
AFTER_CHANGE = 60              # seconds from turning the policy on to its first run, so a slip can be undone
STALE = 600                    # a view older than this starts a new scan
SIZE_FOR = 86400
AT_ONCE = 4
GIT_TIMEOUT = 900
DAY = 86400

DEFAULTS = {"on": False, "done_days": 3, "pushed_days": 14, "open_days": 30, "work_days": 30, "files_days": None, "session_days": 90,
            "max_gb": None, "elsewhere": False}
BY_STATE = {"done": "done_days", "pushed": "pushed_days", "open": "open_days", "work": "work_days", "files": "files_days", "session": "session_days"}
FOR_SIZE = ("done", "pushed", "open", "work")

_ID_RE = re.compile(r"[0-9a-f]{16}")
_REMOVAL_RE = re.compile(r"[0-9a-f]{16}-[0-9]{1,20}")
_SHA_RE = re.compile(r"[0-9a-f]{40,64}")
_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,34}")
_ORIGIN_RE = re.compile(rf"github\.com[/:]{ORG}/([A-Za-z0-9._-]+?)(?:\.git)?/?$", re.I)
_OVER_HTTPS = ("-c", "url.https://github.com/.insteadOf=git@github.com:")
# Where a half-done merge, rebase or pick keeps commits nothing else may point at.
_IN_PROGRESS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "REBASE_HEAD", "rebase-merge/orig-head", "rebase-apply/orig-head")
_GIT_ENV_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_NAMESPACE")


class StorageError(Exception):
    """Said to the person: why something wasn't done."""


def _read(path: Path, default):
    try:
        found = json.loads(path.read_text())
    except (OSError, ValueError):
        return default
    return found if isinstance(found, type(default)) else default


def _private(folder: Path) -> None:
    """mkdir's mode is only the last folder's: each one made here is the user's alone."""
    missing = []
    while not folder.exists():
        missing.append(folder)
        folder = folder.parent
    for made in reversed(missing):
        made.mkdir(mode=0o700, exist_ok=True)


def _write(path: Path, value) -> None:
    _private(path.parent)
    fd, scratch = tempfile.mkstemp(prefix=".w-", dir=path.parent)  # 0600
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(value, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(scratch, path)
    except BaseException:
        Path(scratch).unlink(missing_ok=True)
        raise


def _item_id(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def _lstat(path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except OSError:
        return None


def _mtime(path) -> float:
    found = _lstat(path)
    return found.st_mtime if found else 0.0


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _broken_pointer(folder: str) -> bool:
    """A submodule whose `.git` file names a git folder that isn't there, as after its main checkout was renamed."""
    try:
        text = Path(folder, ".git").read_text()
    except (OSError, ValueError):
        return False
    return text.startswith("gitdir: ") and not os.path.isdir(os.path.join(folder, text[8:].strip()))


def _rebuildable(rel: str, names=REBUILDABLE) -> bool:
    """Whether a path is in (or is) a folder a build makes again. A file of such a name isn't a folder."""
    parts = rel.rstrip("/").split("/")
    return any(p in names for p in (parts if rel.endswith("/") else parts[:-1]))


def _measure(roots: list[str], worktrees: list[str] = ()) -> dict:
    """Bytes on disk under the roots, hard links once, without following a link. Also every `.git` below a root."""
    total, rebuild, seen, gits = 0, 0, set(), []

    def count(found: os.stat_result, in_rebuildable: bool) -> None:
        nonlocal total, rebuild
        if found.st_nlink > 1 and not stat.S_ISDIR(found.st_mode):
            if (found.st_dev, found.st_ino) in seen:
                return
            seen.add((found.st_dev, found.st_ino))
        size = found.st_blocks * 512
        total += size
        if in_rebuildable:
            rebuild += size

    for root in roots:
        top = _lstat(root)
        if top is None:
            continue
        count(top, False)
        if not stat.S_ISDIR(top.st_mode):
            continue
        stack = [(root, False, REBUILDABLE if root in worktrees else LOOSE_REBUILDABLE)]
        while stack:
            folder, inside, names = stack.pop()
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            for entry in entries:
                try:
                    found = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                is_dir = stat.S_ISDIR(found.st_mode)
                deeper = inside or (is_dir and entry.name in names)
                count(found, deeper)
                if entry.name == ".git" and folder != root:
                    gits.append([folder, is_dir])
                if is_dir:
                    stack.append((entry.path, deeper, REBUILDABLE if entry.path in worktrees else names))
    return {"size": total, "rebuildable": rebuild, "gits": gits}


def _collect(top: str, names, out: list) -> None:
    """What would have to be saved of a file or folder: (path, lstat), folders before what's in them. Raises on what
    can't be read, so a save never quietly leaves something out."""
    found = os.lstat(top)
    if stat.S_ISDIR(found.st_mode):
        out.append((top, found))
        with os.scandir(top) as entries:
            for entry in sorted(entries, key=lambda e: e.name):
                if entry.name in names and entry.is_dir(follow_symlinks=False):
                    continue
                _collect(entry.path, names, out)
    elif stat.S_ISREG(found.st_mode) or stat.S_ISLNK(found.st_mode):
        out.append((top, found))
    # a socket or a pipe holds nothing to save


def _cwds() -> list[str]:
    """Where each of this user's processes is."""
    mine, found = os.getuid(), []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return found
    for pid in entries:
        if not pid.isdigit():
            continue
        try:
            if os.stat(f"/proc/{pid}").st_uid == mine:
                found.append(os.readlink(f"/proc/{pid}/cwd").removesuffix(" (deleted)"))
        except OSError:
            continue
    return found


class Storage:
    def __init__(self, agents, folder: Path | None = None):
        self.agents = agents
        self.folder = Path(folder) if folder else agents.state / "storage"
        self._pool = concurrent.futures.ThreadPoolExecutor(AT_ONCE, "storage", initializer=self._low_priority)
        self._slots = asyncio.Semaphore(AT_ONCE)
        self._busy = asyncio.Lock()  # one removal or restore at a time
        self._scan_task: asyncio.Task | None = None
        self._soon: asyncio.Task | None = None
        self._job_task: asyncio.Task | None = None
        self.job: dict | None = None
        self.last_job: dict | None = None
        self.next_run: float | None = None
        cache = _read(self.folder / "cache.json", {})
        self._items: dict[str, dict] = cache.get("items", {})
        self.scanned_at: float | None = cache.get("scanned_at")
        self._sizes: dict[str, dict] = cache.get("sizes", {})
        self._gone: set[str] = set()  # removed while a scan was under way

    @staticmethod
    def _low_priority() -> None:
        try:
            os.nice(10)  # on Linux, this thread's alone
        except OSError:
            pass

    async def _thread(self, function, *args):
        return await asyncio.get_running_loop().run_in_executor(self._pool, function, *args)

    # --- git ---------------------------------------------------------------------------------
    async def _git(self, cwd, *args: str, env: dict | None = None, stdin: bytes | None = None, raw: bool = False):
        environment = {k: v for k, v in os.environ.items() if k not in _GIT_ENV_DROP}
        environment.update(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", **(env or {}))
        proc = await asyncio.create_subprocess_exec(
            "git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "credential.helper=",
            "-c", "credential.helper=!gh auth git-credential", "-C", str(cwd), *args, cwd="/", env=environment,
            stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(stdin), GIT_TIMEOUT)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise StorageError(f"git {args[0]} gave no result in {GIT_TIMEOUT // 60} minutes") from None
        if proc.returncode != 0:
            raise StorageError(f"git {args[0]} failed: {err[-300:].decode(errors='replace').strip()}")
        return out if raw else os.fsdecode(out).strip()

    # --- what there is -----------------------------------------------------------------------
    def _mains(self) -> list[Path]:
        """The workspace's main checkouts, and the hub's own bare clones that hold sessions' read-only checkouts."""
        root = self.agents.workspace
        found = []
        if (root / ".git").is_dir():
            found.append(root)
        if root.is_dir():
            found += sorted(p for p in root.iterdir() if p.name != "work" and not p.is_symlink() and (p / ".git").is_dir())
        clones = self.agents.state / "repos"
        if clones.is_dir():
            found += sorted(p for p in clones.iterdir() if (p / "HEAD").is_file())
        return found

    async def _worktrees(self) -> dict[str, dict]:
        """Every linked worktree git lists, by its real path. The first entry of a list is the main one, never ours."""
        async def of(main: Path) -> list[dict]:
            async with self._slots:
                try:
                    out = await self._git(main, "worktree", "list", "--porcelain", "-z", raw=True)
                except (StorageError, OSError) as e:
                    log.warning("couldn't list the worktrees of %s: %s", main, e)
                    return []
            entries, entry = [], {}
            for field in os.fsdecode(out).split("\0"):
                if not field:
                    if entry:
                        entries.append(entry)
                    entry = {}
                    continue
                key, _, value = field.partition(" ")
                entry[key] = value
            return [{**e, "main": str(main)} for e in entries[1:] if "bare" not in e]

        found: dict[str, dict] = {}
        for entries in await asyncio.gather(*(of(m) for m in self._mains())):
            for e in entries:
                path = e.get("worktree", "")
                real = os.path.realpath(path)
                dot = _lstat(os.path.join(real, ".git"))
                if not dot or not stat.S_ISREG(dot.st_mode):  # gone, or not a linked worktree: git's own prune is for those
                    continue
                branch = e.get("branch", "")
                found[real] = {"path": real, "listed": path, "main": e["main"], "locked": "locked" in e,
                               "branch": branch.removeprefix("refs/heads/") or None}
        return found

    def _singletons(self) -> set[str]:
        return {a["singleton"] for a in self.agents.library.actions.values() if a.get("singleton")}

    def _records(self) -> dict[str, list[dict]]:
        """Every session the hub knows, by name: the folders first, then the history."""
        found: dict[str, list[dict]] = {}
        seen = set()
        skip = self._singletons()

        def add(record: dict, name, folder: bool) -> None:
            sid = record.get("session_id")
            if not (isinstance(name, str) and _NAME_RE.fullmatch(name) and isinstance(record.get("config"), dict)
                    and history.valid_id(sid)) or sid in seen or name in skip:
                return
            if self.agents.library.actions.get(record["config"].get("action"), {}).get("singleton"):
                skip.add(name)
                return
            seen.add(sid)
            found.setdefault(name, []).append({**record, "name": name, "_folder": folder})

        sessions = self.agents.sessions
        for directory in (sorted(sessions.iterdir()) if sessions.is_dir() else ()):
            record = _read(directory / "session.json", {})
            if record:
                add(record, directory.name, True)
        for record in self.agents.history.records():
            add(record, record.get("name"), False)
        return found

    async def _layout(self) -> dict[str, dict]:
        """The items there are now, without looking into them. Cheap, and done again before anything is removed."""
        worktrees = await self._worktrees()
        work = os.path.realpath(self.agents.work)
        sessions = os.path.realpath(self.agents.sessions)
        state = os.path.realpath(self.agents.state)
        records = self._records()
        skip = self._singletons()
        items: dict[str, dict] = {}

        def item(name: str, where: str, path: str | None, key: str | None = None) -> dict:
            id_ = _item_id(key or f"task:{name}")
            return items.setdefault(id_, {"id": id_, "name": name, "where": where, "path": path, "folder": None, "worktrees": [], "records": []})

        if os.path.isdir(work):
            for entry in sorted(os.scandir(work), key=lambda e: e.name):
                if entry.name.startswith(".") or entry.name in skip or not entry.is_dir(follow_symlinks=False):
                    continue
                item(entry.name, "work", entry.path)["folder"] = entry.path
        for real, w in sorted(worktrees.items()):
            if _within(real, work) and real != work:
                name = os.path.relpath(real, work).split("/")[0]
                if name.startswith(".") or name in skip:
                    continue
                item(name, "work", os.path.join(work, name))["worktrees"].append(w)
                continue
            if _within(real, sessions) and real != sessions:
                parts = os.path.relpath(real, sessions).split("/")
                if len(parts) >= 2 and parts[1] == "checkout" and parts[0] not in skip:
                    got = item(parts[0], "sessions", os.path.join(sessions, parts[0], "checkout"))
                    got["worktrees"].append(w)
                continue
            if _within(real, state):  # the hub's own, the copy it runs from among them
                continue
            got = item(os.path.basename(real), "elsewhere", real, f"at:{real}")
            got["worktrees"].append(w)
        by_name = {i["name"]: i for i in items.values() if i["where"] != "elsewhere"}
        for name, found in records.items():
            target = by_name.get(name) or item(name, "none", None)
            target["records"] = found
        for got in items.values():
            got["all_worktrees"] = list(worktrees)
        return items

    # --- looking at one ------------------------------------------------------------------------
    async def _context(self) -> dict:
        shells = await self.agents.shells.list()
        transcripts = await self._thread(self._transcripts)
        return {"shells": {s["name"]: s.get("cwd") or "" for s in shells}, "cwds": await self._thread(_cwds),
                "github": {}, "transcripts": transcripts}

    def _transcripts(self) -> dict[str, Path]:
        home = Path(self.agents._environment().get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        found = {p.stem: p for p in (home / "projects").glob("*/*.jsonl")}
        mine = self.agents.state / "transcripts"
        for path in mine.glob("*.jsonl") if mine.is_dir() else ():
            found.setdefault(path.stem, path)
        return found

    async def _github(self, main: str, context: dict) -> dict:
        """What GitHub has of a repository, asked once per scan."""
        if main not in context["github"]:
            context["github"][main] = asyncio.ensure_future(self._ask_github(main))
        return await context["github"][main]

    async def _ask_github(self, main: str) -> dict:
        got = {"ok": False, "error": None, "repo": Path(main).name, "heads": {}, "prs": [], "default": None, "known": []}
        async with self._slots:
            try:
                url = await self._git(main, "config", "--get", "remote.origin.url")
            except StorageError:
                return {**got, "error": "it has no origin remote"}
            match = _ORIGIN_RE.search(url)
            base = self.agents.clone_base
            if match:
                got["repo"] = match[1]
            elif url.startswith(base):
                got["repo"] = url[len(base):].removesuffix(".git").strip("/")
            else:
                return {**got, "error": "its origin isn't a repository of ours"}
            try:
                listed = await self._git(main, *_OVER_HTTPS, "ls-remote", "--heads", "origin")
                got["heads"] = {ref.removeprefix("refs/heads/"): sha for sha, ref in (line.split("\t", 1) for line in listed.splitlines())}
                # Only what was fetched from GitHub. A local main may hold commits nobody pushed; in the hub's own bare
                # clone HEAD is GitHub's default branch.
                refs = ["refs/remotes/origin/HEAD", "refs/remotes/origin/main", "refs/remotes/origin/master"]
                for ref in refs if os.path.isdir(os.path.join(main, ".git")) else [*refs, "HEAD"]:
                    try:
                        got["default"] = await self._git(main, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
                        break
                    except StorageError:
                        continue
                got["prs"] = await self._pull_requests(got["repo"])
                wanted = sorted({*got["heads"].values(), *(p["sha"] for p in got["prs"]), *([got["default"]] if got["default"] else [])})
                if wanted:  # a commit we never fetched can't be walked from, and says nothing about ours
                    checked = await self._git(main, "cat-file", "--batch-check=%(objectname) %(objecttype)",
                                              stdin="".join(f"{s}\n" for s in wanted).encode(), env={"GIT_NO_LAZY_FETCH": "1"})
                    got["known"] = [line.split()[0] for line in checked.splitlines() if line.endswith(" commit")]
            except (StorageError, Refused, ValueError, KeyError, TypeError, OSError) as e:
                return {**got, "error": f"GitHub couldn't be asked: {str(e)[:200]}"}
        got["ok"] = True
        return got

    async def _pull_requests(self, repo: str) -> list[dict]:
        """Every pull request of a repository, newest-updated first, so a later look stops where the last one ended."""
        if not re.fullmatch(r"\.?[A-Za-z0-9_][A-Za-z0-9._-]*", repo):
            raise StorageError(f"not a repository name: {repo}")
        if self.agents.gh is None:
            raise StorageError("there is no gh here")
        path = self.folder / "prs" / f"{repo}.json"
        cached = _read(path, {})
        known, newest, page = cached.get("prs", {}), cached.get("newest", ""), 1
        latest = newest
        while True:
            reply = await self.agents.gh.run(["api", f"repos/{ORG}/{repo}/pulls?state=all&sort=updated&direction=desc&per_page=100&page={page}"], timeout=60)
            if reply["code"] != 0 or reply.get("truncated"):
                raise StorageError(reply["stderr"].strip()[-200:] or "gh failed")
            found = json.loads(reply["stdout"])
            for p in found:
                head = p["head"]
                updated = p.get("updated_at") or ""
                latest = max(latest, updated)
                known[str(p["number"])] = {
                    "number": p["number"], "ref": head["ref"], "sha": head["sha"],
                    "own": ((head.get("repo") or {}).get("full_name") or f"{ORG}/{repo}").lower() == f"{ORG}/{repo}".lower(),
                    "state": "OPEN" if p["state"] == "open" else "MERGED" if p.get("merged_at") else "CLOSED",
                    "at": _epoch(p.get("merged_at") or p.get("closed_at"))}
            if len(found) < 100 or (newest and (found[-1].get("updated_at") or "") < newest):
                break
            page += 1
        _write(path, {"newest": latest, "prs": known})
        return list(known.values())

    async def _checkout_facts(self, w: dict, context: dict) -> dict:
        """One worktree, as it is now. Raises if git can't say."""
        path = w["path"]
        gitdir = await self._git(path, "rev-parse", "--absolute-git-dir")
        common = await self._git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if os.path.realpath(common) != os.path.realpath(os.path.join(w["main"], ".git") if os.path.isdir(os.path.join(w["main"], ".git")) else w["main"]):
            raise StorageError("it belongs to another repository than the one that lists it")
        tip = await self._git(path, "rev-parse", "--verify", "HEAD^{commit}")
        try:
            branch = (await self._git(path, "symbolic-ref", "--quiet", "HEAD")).removeprefix("refs/heads/")
        except StorageError:
            branch = None
        listed = os.fsdecode(await self._git(path, "ls-files", "-s", "-z", raw=True))
        submodules = [line.split("\t", 1)[1] for line in listed.split("\0") if line.startswith("160000 ")]
        broken = [s for s in submodules if _broken_pointer(os.path.join(path, s))]
        out = await self._git(path, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--ignored=matching",
                              f"--ignore-submodules={'all' if broken else 'none'}", raw=True)
        changes, ignored, nested = [], [], []
        for line in os.fsdecode(out).split("\0"):
            if not line:
                continue
            code, rel = line[:2], line[3:]
            if code == "!!":
                ignored.append(rel)
            else:
                changes.append(rel)
                if code == "??" and rel.endswith("/"):
                    nested.append(rel.rstrip("/"))
        changes += [p for p in await self._hidden_changes(path) if p not in changes]
        inside = await self._submodule_work(path, gitdir, submodules)
        used = max(_mtime(os.path.join(gitdir, n)) for n in ("index", "HEAD", "logs/HEAD"))
        change_bytes = 0
        for rel in changes:
            found = _lstat(os.path.join(path, rel))
            if found:
                used = max(used, found.st_mtime)
                change_bytes += found.st_size if stat.S_ISREG(found.st_mode) else 0
        keep = [rel for rel in ignored if not _rebuildable(rel)]
        # A submodule whose git folder is gone can't be compared with anything: all of its files are saved.
        for sub in broken:
            keep += [os.path.join(sub, n) for n in sorted(os.listdir(os.path.join(path, sub))) if n != ".git" and n not in REBUILDABLE]
        files = await self._thread(self._saveable, path, keep, REBUILDABLE)
        used = max([used, *(f.st_mtime for _p, f in files if not stat.S_ISDIR(f.st_mode))])

        github = await self._github(w["main"], context)
        branch_prs = [p for p in github["prs"] if p["sha"] == tip or (branch and p["own"] and p["ref"] == branch)]
        at_tip = sorted((p for p in branch_prs if p["sha"] == tip), key=lambda p: p["number"])
        opened = [p for p in branch_prs if p["state"] == "OPEN"]
        chosen = (opened or at_tip or sorted(branch_prs, key=lambda p: p["number"]))
        chosen = chosen[-1] if chosen else None
        # The hub's own bare clone holds only what it fetched from GitHub, and a session reads a detached checkout of
        # it: whatever it is at came from there, though no ref of the clone need say so.
        read_only = branch is None and _within(os.path.realpath(w["main"]), os.path.realpath(self.agents.state / "repos"))
        unpushed = 0 if read_only else await self._count(path, tip, github["known"] if github["ok"] else await self._tracking(path))
        on_default = read_only or bool(github["default"]) and await self._count(path, tip, [github["default"]]) == 0
        closed = [p for p in at_tip if p["state"] != "OPEN"]
        return {"path": path, "main": w["main"], "gitdir": gitdir, "repo": github["repo"], "branch": branch, "tip": tip,
                "locked": w["locked"], "changes": changes, "change_bytes": change_bytes, "ignored": ignored, "nested": nested,
                "submodules": submodules, "broken": broken, "inside": inside, "used": used, "unpushed": unpushed,
                "save": [[p, f.st_size if not stat.S_ISDIR(f.st_mode) else 0, f.st_mtime_ns, f.st_mode] for p, f in files],
                "github": github["ok"], "error": github["error"],
                "pr": {"number": chosen["number"], "state": chosen["state"], "at": chosen["at"]} if chosen else None,
                "open": bool(opened), "finished": bool(closed) or on_default,
                "finished_at": max((p["at"] or 0 for p in closed), default=0) or None}

    async def _tracking(self, path) -> list[str]:
        return (await self._git(path, "for-each-ref", "--format=%(objectname)", "refs/remotes")).split()

    async def _count(self, path, tip: str, known: list[str]) -> int:
        lines = [tip, *(f"^{s}" for s in known)]
        return int(await self._git(path, "rev-list", "--count", "--stdin", stdin="".join(f"{x}\n" for x in lines).encode()))

    async def _hidden_changes(self, path: str) -> list[str]:
        """Files git was told to stop looking at (assume-unchanged, skip-worktree): status says nothing of an edit."""
        out = await self._git(path, "ls-files", "-v", "-s", "-z", raw=True)
        flagged = []
        for line in os.fsdecode(out).split("\0"):
            if line and (line[0].islower() or line[0] == "S"):
                meta, rel = line.split("\t", 1)
                if os.path.isfile(os.path.join(path, rel)):
                    flagged.append((meta.split()[2], rel))
        changed = []
        for sha, rel in flagged:
            if await self._git(path, "hash-object", "--", rel) != sha:
                changed.append(rel)
        return changed

    async def _submodule_work(self, path: str, gitdir: str, submodules: list[str]) -> list[str]:
        """What only a submodule has. Its git folder is inside the worktree's and goes with it, and a snapshot of the
        worktree holds none of it."""
        found = []

        async def commits(*where) -> None:
            if await self._git(where[0], *where[1:], "log", "--oneline", "-1", "--all", "--not", "--remotes"):
                found.append(f"commits in {where[-1] if len(where) > 1 else where[0]}")

        for folder, folders, names in os.walk(os.path.join(gitdir, "modules")):
            if "HEAD" in names and "objects" in folders:
                await commits("/", f"--git-dir={folder}")
                folders[:] = [f for f in folders if f == "modules"]
        stack = [os.path.join(path, s) for s in submodules]
        while stack:
            sub = stack.pop()
            if _broken_pointer(sub):  # its files are saved, and its commits are in the folders walked above
                continue
            if not os.path.lexists(os.path.join(sub, ".git")):
                try:
                    if os.path.isdir(sub) and os.listdir(sub):
                        found.append(f"files in {os.path.relpath(sub, path)}, which isn't checked out")
                except OSError:
                    found.append(f"{os.path.relpath(sub, path)} can't be read")
                continue
            await commits(sub)
            status = await self._git(sub, "status", "--porcelain", "-z", "--untracked-files=all", "--ignored=matching", raw=True)
            lines = [x for x in os.fsdecode(status).split("\0") if x]
            if any(not (x.startswith("!!") and _rebuildable(x[3:])) for x in lines) or await self._hidden_changes(sub):
                found.append(f"changes or ignored files in {os.path.relpath(sub, path)}")
            listed = os.fsdecode(await self._git(sub, "ls-files", "-s", "-z", raw=True))
            stack += [os.path.join(sub, x.split("\t", 1)[1]) for x in listed.split("\0") if x.startswith("160000 ")]
        return found

    @staticmethod
    def _saveable(root: str, rels: list[str], names) -> list:
        out: list = []
        for rel in rels:
            _collect(os.path.join(root, rel.rstrip("/")), names, out)
        return out

    def _loose(self, folder: str, worktrees: list[str]) -> tuple[list[str], list[str], list[str]]:
        """What's in a task folder that no worktree holds: (to save, rebuildable, why it can't be removed)."""
        keep, rebuild, blocked = [], [], []

        def look(directory: str) -> None:
            for entry in sorted(os.scandir(directory), key=lambda e: e.name):
                if entry.path in worktrees:
                    continue
                is_dir = entry.is_dir(follow_symlinks=False)
                if entry.name == ".git":
                    blocked.append(f"a repository of its own at {directory}")
                elif is_dir and any(_within(w, entry.path) for w in worktrees):
                    look(entry.path)
                elif is_dir and entry.name in LOOSE_REBUILDABLE:
                    rebuild.append(entry.path)
                else:
                    if is_dir:
                        for below, folders, files in os.walk(entry.path):
                            folders[:] = [f for f in folders if f not in LOOSE_REBUILDABLE]
                            if ".git" in folders or ".git" in files:
                                blocked.append(f"a repository of its own at {below}")
                    keep.append(entry.path)

        if folder in worktrees:
            return keep, rebuild, blocked
        look(folder)
        return keep, rebuild, blocked

    async def _facts(self, skeleton: dict, context: dict, fresh: bool = False) -> dict:
        """Everything known about an item. `fresh`: nothing from an earlier scan, which is how removal looks."""
        name, where = skeleton["name"], skeleton["where"]
        got = {"id": skeleton["id"], "name": name, "where": where, "path": skeleton["path"], "folder": skeleton["folder"],
               "worktrees": [], "loose": [], "drop": [], "unreadable": None, "blocked": [], "inuse": None}
        mine = [w["path"] for w in skeleton["worktrees"]]
        roots = [skeleton["folder"]] if skeleton["folder"] else list(mine)
        roots += [p for p in mine if not any(_within(p, r) for r in roots)]
        directory = os.path.realpath(self.agents.sessions / name)
        has_folder = where != "elsewhere" and os.path.isdir(directory)
        measured_roots = roots + ([directory] if has_folder else [])

        got["sessions"] = [self._session(r, context) for r in skeleton["records"]]
        got["ids"] = sorted({c for r in skeleton["records"] for c in handoff.conversations(r)})
        used = max([s["ended"] or 0 for s in got["sessions"]] + [s["seen"] for s in got["sessions"]], default=0)
        try:
            for w in skeleton["worktrees"]:
                one = await self._checkout_facts(w, context)
                got["worktrees"].append(one)
                used = max(used, one["used"])
            if skeleton["folder"]:
                keep, got["drop"], blocked = await self._thread(self._loose, skeleton["folder"], mine)
                got["blocked"] += blocked
                files = await self._thread(self._saveable, skeleton["folder"], [os.path.relpath(p, skeleton["folder"]) for p in keep], LOOSE_REBUILDABLE)
                got["loose"] = [[p, f.st_size if not stat.S_ISDIR(f.st_mode) else 0, f.st_mtime_ns, f.st_mode] for p, f in files]
                used = max([used, *(f.st_mtime for _p, f in files if not stat.S_ISDIR(f.st_mode))])
                if not mine and not got["sessions"]:
                    used = max(used, _mtime(skeleton["folder"]))
        except (StorageError, OSError, ValueError) as e:
            got["unreadable"] = f"It couldn't be read: {str(e)[:200]}"
        if not used:
            used = max((_mtime(p) for p in measured_roots), default=0)
        got["used"] = used
        for w in got["worktrees"]:
            w["dirty"] = len(w["changes"])
            w["files"] = self._tally(w["save"])
        got["loose_files"] = self._tally(got["loose"])

        cached = self._sizes.get(skeleton["id"])
        key = [round(used, 3), _mtime(roots[0]) if roots else 0, sorted(mine)]
        if fresh or not cached or cached["key"] != key or time.time() - cached["at"] > SIZE_FOR:
            cached = {**await self._thread(_measure, measured_roots, [*mine, *(str(p) for p in self.agents._present(name))]), "key": key, "at": time.time()}
            self._sizes[skeleton["id"]] = cached
        got["size"] = cached["size"] + sum(context["transcripts"][i].stat().st_size for i in got["ids"]
                                           if where == "none" and i in context["transcripts"] and context["transcripts"][i].exists())
        got["rebuildable"] = cached["rebuildable"]
        got["blocked"] += self._blocked(skeleton, got, cached["gits"], roots)
        got["inuse"] = self._in_use(skeleton, got, context, roots, directory if has_folder else None)
        return got

    @staticmethod
    def _tally(save: list) -> list[int]:
        files = [s[1] for s in save if not stat.S_ISDIR(s[3])]
        return [len(files), sum(files)]

    def _blocked(self, skeleton: dict, got: dict, gits: list, roots: list[str]) -> list[str]:
        """Why removing this would take something that can't be saved."""
        found = []
        mine = [w["path"] for w in skeleton["worktrees"]]
        own = os.path.realpath(__file__)
        if any(_within(own, r) for r in roots):
            found.append("the hub is running from it")
        for other in skeleton["all_worktrees"]:
            if other not in mine and any(_within(other, r) for r in roots):
                found.append(f"another item's worktree is inside it: {other}")
        if skeleton["where"] != "elsewhere":
            for present in self.agents._present(skeleton["name"]):
                # A clone of its own is said by what looks into the folder. A linked worktree nobody lists is said here.
                if os.path.realpath(present) not in mine and os.path.isfile(present / ".git"):
                    found.append(f"a checkout git doesn't list: {present}")
        for a in mine:
            if any(b != a and _within(a, b) for b in mine):
                found.append(f"one worktree is inside another: {a}")
        for main in (str(m) for m in self._mains()):
            if any(_within(os.path.realpath(main), r) for r in roots):
                found.append(f"a main checkout is inside it: {main}")
        for w in got["worktrees"]:
            if os.path.islink(w["path"]):
                found.append("it is a symlink")
            for rel in w["nested"]:
                found.append(f"a repository of its own at {os.path.join(w['path'], rel)}")
            subs = [os.path.join(w["path"], s) for s in w["submodules"]]
            saved = [p for p, *_ in w["save"]]
            for folder, is_dir in gits:
                if not _within(folder, w["path"]) or folder == w["path"] or any(_within(folder, s) for s in subs):
                    continue
                if _rebuildable(os.path.relpath(folder, w["path"]) + "/"):
                    continue
                if is_dir and folder in saved:  # an ignored clone: the tar holds all of it
                    continue
                found.append(f"a repository of its own at {folder}")
        return found[:5]

    def _in_use(self, skeleton: dict, got: dict, context: dict, roots: list[str], directory: str | None) -> str | None:
        name = skeleton["name"]
        if skeleton["where"] != "elsewhere":
            ended = (self.agents.sessions / name / "ended").exists()
            if name in self.agents._starting or (name in context["shells"] and not ended):
                return "A session is running here."
            for record in skeleton["records"]:
                owner = (record.get("owner") or {}) if record["_folder"] else {}
                holder = owner.get("name")
                if holder and holder != name and holder in context["shells"] and not (self.agents.sessions / holder / "ended").exists():
                    return f"Its owner, the session {holder}, is running and may resume it."
        if any(w["locked"] for w in skeleton["worktrees"]):
            return "Git has the worktree locked."
        places = [*roots, *([directory] if directory else [])]
        shells = sorted(n for n, cwd in context["shells"].items()
                        if (n != name or skeleton["where"] == "elsewhere") and cwd and any(_within(os.path.realpath(cwd), r) for r in places))
        if shells:
            return f"A shell is open in it: {', '.join(shells)}."
        if any(_within(cwd, r) for cwd in context["cwds"] for r in places):
            return "A process is working in it."
        return None

    def _session(self, record: dict, context: dict) -> dict:
        name, config = record["name"], record["config"]
        directory = self.agents.sessions / name
        ended_marker = directory / "ended"
        running = record["_folder"] and (name in self.agents._starting or (name in context["shells"] and not ended_marker.exists()))
        path = context["transcripts"].get(record["session_id"])
        facts = self.agents.history.facts(path)
        seen = max(_mtime(path) if path else 0, _mtime(directory / "session.json") if record["_folder"] else 0)
        if running:
            ended, outcome = None, None
        elif record["_folder"]:
            ended = _mtime(ended_marker if ended_marker.exists() else directory / "session.json")
            outcome = "finished" if ended_marker.exists() else "interrupted"
        else:
            ended = record.get("ended") or 0
            outcome = {"you": "ended", "interrupted": "interrupted"}.get(record.get("how"), "finished")
        return {"name": name, "id": record["session_id"], "persona": config.get("persona"), "number": config.get("number"),
                "repo": config.get("repo"), "running": bool(running), "ended": ended, "outcome": outcome, "turns": facts["turns"],
                "transcript": facts["transcript"], "last": facts["last"], "seen": seen or ended or 0}

    # --- settings ------------------------------------------------------------------------------
    def policy(self) -> dict:
        saved = _read(self.folder / "policy.json", {})
        try:
            return {**DEFAULTS, **self._checked(saved)}
        except StorageError:
            return dict(DEFAULTS)  # off

    @staticmethod
    def _checked(settings: dict) -> dict:
        for key, value in settings.items():
            if key not in DEFAULTS:
                raise StorageError(f"no setting named {str(key)[:40]!r}")
            if key in ("on", "elsewhere"):
                good = isinstance(value, bool)
            else:
                low, high = (1, 100_000) if key == "max_gb" else (0, 3650)
                good = value is None or (isinstance(value, int) and not isinstance(value, bool) and low <= value <= high)
            if not good:
                raise StorageError(f"{key} can't be {str(value)[:40]!r}")
        return settings

    def set_policy(self, settings) -> dict:
        if not isinstance(settings, dict):
            raise StorageError("the settings are named values")
        before = self.policy()
        after = {**before, **self._checked(settings)}
        _write(self.folder / "policy.json", after)
        if self._soon:
            self._soon.cancel()
            self._soon = None
        if not after["on"]:
            self.next_run = None
        elif after != before:
            self.next_run = time.time() + AFTER_CHANGE
            try:
                self._soon = asyncio.get_running_loop().create_task(self._run_in(AFTER_CHANGE))
            except RuntimeError:  # set from outside the daemon: the timer's next round runs it
                pass
        return after

    async def _run_in(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
        self._soon = None  # from here on a change mustn't cancel a run half way: it reads the policy before each item
        try:
            await self.run()
        except Exception:
            log.exception("the retention run didn't finish")

    def kept(self) -> dict:
        path = self.folder / "kept.json"
        if not path.exists():
            return {}
        found = json.loads(path.read_text())  # unreadable raises: better nothing removed than a kept item
        if not isinstance(found, dict):
            raise StorageError(f"{path} isn't readable: nothing is removed until it is")
        return found

    def is_kept(self, name: str) -> bool:
        try:
            return _item_id(f"task:{name}") in self.kept()
        except (OSError, ValueError, StorageError):
            return True

    async def keep(self, ids, keep, why=None) -> dict:
        ids = self._ids(ids)
        if not isinstance(keep, bool) or not (why is None or (isinstance(why, str) and len(why) <= 500)):
            raise StorageError("keep is true or false, and why is a few words")
        layout = await self._layout()
        kept = self.kept()
        for id_ in ids:
            if keep:
                if id_ not in layout:
                    raise StorageError("no such item")
                kept[id_] = {"at": time.time(), "why": why or "", "name": layout[id_]["name"], "path": layout[id_]["path"]}
            else:
                kept.pop(id_, None)
        _write(self.folder / "kept.json", kept)
        return {"kept": ids if keep else []}

    @staticmethod
    def _ids(ids) -> list[str]:
        if not isinstance(ids, list) or not ids or len(ids) > 2000 or not all(isinstance(i, str) and _ID_RE.fullmatch(i) for i in ids):
            raise StorageError("choose what it's about")
        return list(dict.fromkeys(ids))

    # --- what the facts mean ---------------------------------------------------------------------
    def derive(self, facts: dict, policy: dict, kept: dict, now: float) -> dict:
        """One item as the page and the policy see it. No I/O: the same facts give the same answer."""
        worktrees = facts["worktrees"]
        changes = sum(w["dirty"] for w in worktrees)
        commits = sum(w["unpushed"] for w in worktrees)
        inside = [x for w in worktrees for x in w["inside"]]
        tallies = [w["files"] for w in worktrees] + [facts["loose_files"]]
        files, bytes_ = sum(t[0] for t in tallies), sum(t[1] for t in tallies)
        keep = kept.get(facts["id"])
        only = []
        if commits:
            only.append({"what": "commits", "count": commits, "bytes": 0})
        if changes or inside:
            only.append({"what": "changes", "count": changes + len(inside), "bytes": sum(w["change_bytes"] for w in worktrees)})
        if files:
            only.append({"what": "files", "count": files, "bytes": bytes_})
        blocked = "; ".join(facts["blocked"]) or ("; ".join(inside[:3]) + ": commit and push inside the submodule, or remove them there" if inside else None)
        errors = [w["error"] for w in worktrees if not w["github"]]

        if facts["inuse"]:
            state, why = "inuse", facts["inuse"]
        elif keep:
            state, why = "kept", f"You keep it{': ' + keep['why'] if keep.get('why') else ''}."
        elif facts["unreadable"]:
            state, why = "unknown", facts["unreadable"]
        elif facts["blocked"]:
            state, why = "unknown", f"It can't be removed: {blocked}."
        elif bytes_ > SAVE_LIMIT:
            state, why = "files", f"{bytes_ // 1_000_000} MB of files that aren't in git, too large to save."
        elif errors and not (changes or inside):  # without GitHub, which commits are only here isn't known
            state, why = "unknown", errors[0]
        elif changes or commits or inside:
            state = "work"
            said = [f"{commits} commits" if commits != 1 else "1 commit"] if commits else []
            said += [f"{changes} changed files" if changes != 1 else "1 changed file"] if changes else []
            said += ["work inside a submodule"] if inside else []
            why = f"{' and '.join(said)} only here."
        elif not worktrees:
            if facts["folder"] and files:
                state, why = "unknown", "No worktree in it, only files: it doesn't go by itself."
            elif facts["folder"]:
                state, why = "done", "An empty task folder."
            else:
                state, why = "session", "No worktree left: its record and transcript."
        elif any(w["open"] for w in worktrees):
            w = next(w for w in worktrees if w["open"])
            state, why = "open", f"{w['repo']} pull request #{w['pr']['number']} is open."
        elif all(w["finished"] for w in worktrees):
            state = "done"
            said = [f"{w['repo']} pull request #{w['pr']['number']} is {w['pr']['state'].lower()}" if w["pr"] and w["finished_at"]
                    else f"{w['repo']} has no commits of its own" for w in worktrees]
            why = "; ".join(said) + "."
        else:
            state, why = "pushed", "On GitHub, no finished pull request."

        item = {"id": facts["id"], "name": facts["name"], "path": facts["path"], "where": facts["where"], "size": facts["size"],
                "rebuildable": facts["rebuildable"], "used": facts["used"],
                "repos": [{"repo": w["repo"], "branch": w["branch"], "tip": w["tip"], "dirty": w["dirty"],
                           "unpushed": w["unpushed"], "pr": w["pr"]} for w in worktrees],
                "sessions": [{k: v for k, v in s.items() if k != "seen"} for s in facts["sessions"]],
                "kept": {"at": keep["at"], "why": keep.get("why", "")} if keep else None,
                "state": state, "why": why, "blocked": blocked, "only_here": only, "goes": None}
        setting = BY_STATE.get(state)
        days = policy.get(setting) if setting else None
        if days is not None and self._may_go(item, policy):
            basis = facts["used"]
            if state == "done":
                basis = max((w["finished_at"] or 0 for w in worktrees), default=0) or facts["used"]
            elif state == "session":
                basis = max((s["ended"] or 0 for s in facts["sessions"]), default=0) or facts["used"]
            item["goes"] = {"at": max(basis + days * DAY, facts["used"] + FLOOR), "rule": state}
        return item

    @staticmethod
    def _may_go(item: dict, policy: dict) -> bool:
        return not item["blocked"] and item["state"] in BY_STATE and (item["where"] != "elsewhere" or policy["elsewhere"])

    def over_size(self, items: list[dict], policy: dict, now: float) -> None:
        """Past the size limit, the longest unused of what may go anyway goes now, until under it; work that's only here last."""
        if policy["max_gb"] is None:
            return
        over = sum(i["size"] for i in items) - policy["max_gb"] * 1_000_000_000
        over -= sum(i["size"] for i in items if i["goes"] and i["goes"]["at"] <= now)
        for item in sorted(items, key=lambda i: (i["state"] == "work", i["used"])):  # work that is only here goes last
            if over <= 0:
                return
            if (item["goes"] and item["goes"]["at"] <= now) or not self._for_size(item, policy, now):
                continue
            item["goes"] = {"at": now, "rule": "size"}
            over -= item["size"]

    def _for_size(self, item: dict, policy: dict, now: float) -> bool:
        return (item["state"] in FOR_SIZE and policy[BY_STATE[item["state"]]] is not None and self._may_go(item, policy)
                and item["used"] + FLOOR <= now)

    def items(self, now: float | None = None) -> list[dict]:
        now = now or time.time()
        policy, kept = self.policy(), self.kept()
        found = [self.derive(f, policy, kept, now) for f in self._items.values()]
        self.over_size(found, policy, now)
        return sorted(found, key=lambda i: -i["size"])

    # --- scanning -----------------------------------------------------------------------------
    def start_scan(self) -> asyncio.Task:
        if self._scan_task is None or self._scan_task.done():
            self._scan_task = asyncio.ensure_future(self._scan())
        return self._scan_task

    async def scan(self) -> None:
        await asyncio.shield(self.start_scan())

    async def _scan(self) -> None:
        self._gone = set()
        try:
            await self._expire()
            layout = await self._layout()
            context = await self._context()
            limit = asyncio.Semaphore(AT_ONCE)

            async def one(skeleton):
                async with limit:
                    try:
                        return await self._facts(skeleton, context)
                    except Exception:  # one odd folder mustn't hide all the others
                        log.exception("couldn't look at %s", skeleton["path"] or skeleton["name"])
                        return None

            found = [f for f in await asyncio.gather(*(one(s) for s in layout.values())) if f]
            self._items = {f["id"]: self._compact(f) for f in found if f["id"] not in self._gone}
            self._sizes = {k: v for k, v in self._sizes.items() if k in self._items}
            self.scanned_at = time.time()
            self._save_cache()
            self._sample(0)
        except Exception:
            log.exception("the scan didn't finish")
            raise

    @staticmethod
    def _compact(facts: dict) -> dict:
        """What the view needs. The lists of files can be long, and removal collects its own."""
        drop = ("changes", "ignored", "nested", "submodules", "broken", "save", "gitdir")
        return {**{k: v for k, v in facts.items() if k not in ("loose", "drop", "ids")},
                "worktrees": [{k: v for k, v in w.items() if k not in drop} for w in facts["worktrees"]]}

    def _save_cache(self) -> None:
        _write(self.folder / "cache.json", {"scanned_at": self.scanned_at, "items": self._items, "sizes": self._sizes})

    def _sample(self, removed: int) -> None:
        samples = _read(self.folder / "samples.json", [])
        day = time.strftime("%Y-%m-%d", time.gmtime())
        total = sum(f["size"] for f in self._items.values())
        if samples and samples[-1]["day"] == day:
            samples[-1] = {"day": day, "total": total, "removed": samples[-1]["removed"] + removed}
        else:
            samples.append({"day": day, "total": total, "removed": removed})
        _write(self.folder / "samples.json", samples[-90:])

    async def view(self) -> dict:
        stale = self.scanned_at is None or time.time() - self.scanned_at > STALE
        scanning = self._scan_task is not None and not self._scan_task.done()
        if stale and not scanning:
            self.start_scan().add_done_callback(lambda t: None if t.cancelled() else t.exception())
            scanning = True
        policy = self.policy()
        items = self.items()
        try:
            disk = shutil.disk_usage(self.agents.workspace)
            disk = {"total": disk.total, "free": disk.free}
        except OSError:
            disk = {"total": 0, "free": 0}
        removed = [{**{k: e.get(k) for k in ("id", "name", "at", "by", "rule", "size", "repos", "saved", "until")},
                    "partial": not e.get("done", False)} for e in self._log()[-100:]]
        return {"items": items, "policy": policy, "removed": removed[::-1], "disk": disk, "total": sum(i["size"] for i in items),
                "by_day": _read(self.folder / "samples.json", []), "scanned_at": self.scanned_at, "scanning": scanning,
                "next_run": self.next_run if policy["on"] else None, "last_run": _read(self.folder / "last_run.json", {}) or None,
                "job": self.job, "last_job": self.last_job}

    # --- removing ------------------------------------------------------------------------------
    def _log(self) -> list[dict]:
        path = self.folder / "log.json"
        if not path.exists():
            return []
        found = json.loads(path.read_text())  # unreadable raises: it is what names the saved copies
        if not isinstance(found, list):
            raise StorageError(f"{path} isn't readable")
        return found

    def _log_put(self, entry: dict) -> None:
        entries = [e for e in self._log() if e["id"] != entry["id"]]
        _write(self.folder / "log.json", [*entries, entry])

    def _log_drop(self, id_: str) -> None:
        _write(self.folder / "log.json", [e for e in self._log() if e["id"] != id_])

    async def remove(self, ids, stop=False, forget=False, lose_files=False) -> dict:
        ids = self._ids(ids)
        if not all(isinstance(v, bool) for v in (stop, forget, lose_files)):
            raise StorageError("stop, forget and lose_files are true or false")
        if self.job or self._busy.locked():
            raise StorageError("something is being removed or restored already: try again when it's done")
        options = {"stop": stop, "forget": forget, "lose_files": lose_files}
        if len(ids) == 1:
            async with self._busy:
                return await self._remove_many(ids, options)
        self.job = {"done": 0, "of": len(ids)}

        async def job():
            result = {"removed": [], "failed": [], "freed": 0}
            try:
                async with self._busy:
                    result = await self._remove_many(ids, options)
            except Exception:
                log.exception("removing didn't finish")
            finally:
                self.last_job = {**result, "at": time.time()}
                self.job = None

        self._job_task = asyncio.ensure_future(job())
        return {"removed": [], "failed": [], "freed": 0, "job": dict(self.job)}

    async def _remove_many(self, ids: list[str], options: dict) -> dict:
        removed, failed, freed = [], [], 0
        for id_ in ids:
            try:
                size = await self._remove_one(id_, "you", None, **options)
                removed.append(id_)
                freed += size
            except (StorageError, OSError, ValueError) as e:
                failed.append({"id": id_, "error": str(e)})
            except Exception as e:  # the others still get their turn
                log.exception("removing %s", id_)
                failed.append({"id": id_, "error": f"it failed: {e}"})
            if self.job:
                self.job = {**self.job, "done": self.job["done"] + 1}
        return {"removed": removed, "failed": failed, "freed": freed}

    async def run(self) -> None:
        """The policy's own round: only when it's on, and each item looked at again right before it goes."""
        if not self.policy()["on"]:
            return
        async with self._busy:
            await self.scan()
            now = time.time()
            due = sorted((i for i in self.items(now) if i["goes"] and i["goes"]["at"] <= now), key=lambda i: i["goes"]["at"])[:RUN_LIMIT]
            count, freed, failed = 0, 0, []
            for item in due:
                if not self.policy()["on"]:
                    break
                try:
                    rule = item["goes"]["rule"]  # "files" is never set by default: whoever set its days said the large ones may be lost
                    size = await self._remove_one(item["id"], "policy", rule, lose_files=rule == "files")
                    count, freed = count + 1, freed + size
                except Exception as e:
                    log.warning("retention left %s: %s", item["name"], e)
                    failed.append({"name": item["name"], "error": str(e)[:300]})
            _write(self.folder / "last_run.json", {"at": time.time(), "count": count, "bytes": freed, "failed": failed})

    async def _remove_one(self, id_: str, by: str, rule: str | None, stop: bool = False, forget: bool = False, lose_files: bool = False) -> int:
        """Save, then remove, one item. Holds off starts and resumes: what was looked at has to stay true until done."""
        agents = self.agents
        async with agents._resuming:
            layout = await self._layout()
            skeleton = layout.get(id_)
            if skeleton is None:
                raise StorageError("it's gone already")
            name = skeleton["name"]
            named = skeleton["where"] != "elsewhere"
            if named and name in agents._removing:
                raise StorageError("it is being removed")
            if named:
                agents._removing.add(name)
            try:
                return await self._removing_it(skeleton, by, rule, stop, forget, lose_files)
            finally:
                if named:
                    agents._removing.discard(name)

    def _refuse(self, facts: dict, item: dict, lose_files: bool) -> None:
        if item["kept"]:
            raise StorageError("you keep it: stop keeping it first")
        if facts["unreadable"]:
            raise StorageError(facts["unreadable"])
        if item["blocked"]:
            raise StorageError(f"it can't be removed: {item['blocked']}")
        bytes_ = sum(o["bytes"] for o in item["only_here"] if o["what"] == "files")
        if bytes_ > SAVE_LIMIT and not lose_files:
            raise StorageError(f"it has {bytes_ >> 20} MiB of ignored or loose files, more than is saved: say that they may be lost")

    async def _removing_it(self, skeleton: dict, by: str, rule: str | None, stop: bool, forget: bool, lose_files: bool) -> int:
        agents, name = self.agents, skeleton["name"]
        named = skeleton["where"] != "elsewhere"
        context = await self._context()
        facts = await self._facts(skeleton, context, fresh=True)
        policy, kept = self.policy(), self.kept()
        item = self.derive(facts, policy, kept, time.time())
        self._refuse(facts, item, lose_files)
        if stop and by == "you" and item["state"] == "inuse" and named and name in context["shells"]:
            await agents.shells.kill(name)
            agents._drop_sends(name, "the session ended")
            for _ in range(20):  # its processes take a moment to go
                context = await self._context()
                facts = await self._facts(skeleton, context, fresh=True)
                item = self.derive(facts, policy, kept, time.time())
                if item["state"] != "inuse":
                    break
                await asyncio.sleep(0.25)
            self._refuse(facts, item, lose_files)
        if item["state"] == "inuse":
            raise StorageError(item["why"])
        if by == "policy":
            now = time.time()
            due = self._for_size(item, policy, now) if rule == "size" else bool(item["goes"] and item["goes"]["rule"] == rule and item["goes"]["at"] <= now)
            if not (policy["on"] and due):
                raise StorageError("it has changed since the run began, and isn't due any more")
            forget = rule == "session" and item["state"] == "session"
        directory = agents.sessions / name
        session_folder = named and directory.is_dir() and not directory.is_symlink()
        if not skeleton["worktrees"] and not skeleton["folder"] and not session_folder and not forget:
            raise StorageError("only its record and transcript are left: choose to delete the session for good")

        removal = f"{skeleton['id']}-{int(time.time() * 1000)}"
        entry = {"id": removal, "name": name, "at": time.time(), "by": by, "rule": rule, "size": item["size"],
                 "repos": [w["repo"] for w in facts["worktrees"]], "saved": None, "until": time.time() + RETAIN, "done": False,
                 "worktrees": [], "loose": [], "tar": None, "lost": None}
        before = self._fingerprint(facts)
        try:
            await self._save(facts, entry, lose_files)
            if named:
                await agents._before_remove(name)
            # Looked at once more: a file written while it was being saved isn't in the copy.
            again_context = await self._context()
            again = await self._facts((await self._layout()).get(skeleton["id"]) or skeleton, again_context, fresh=True)
            if self._fingerprint(again) != before or again["unreadable"] or again["blocked"] or again["inuse"] or skeleton["id"] in self.kept():
                raise StorageError(again["inuse"] or "it changed while it was being saved: nothing was removed")
            if session_folder:
                agents._remember(name, by_you=False)  # removing its worktree isn't how it ended
                sid = agents.session_id_of(name)
                if sid and agents.history.get(sid) is None and not forget and skeleton["records"]:
                    raise StorageError("its record couldn't be written to the history")
            saved_something = bool(entry["worktrees"] or entry["tar"])
            entry["saved"] = {"refs": [w["ref"] for w in entry["worktrees"]], "files": entry["file_bytes"]} if saved_something else None
            self._log_put(entry)  # before anything goes, so a restart in the middle still knows where the copies are
        except BaseException:
            await self._discard(entry)
            raise

        await self._delete(facts, entry)
        if named:
            live = await agents.shells.list()
            if any(s["name"] == name for s in live) and (directory / "ended").exists():
                await agents.shells.kill(name)
            if session_folder and agents._present(name):
                # _remove takes checkouts with --force and saves nothing: one that appeared just now stays.
                log.warning("leaving the session folder of %s: a checkout appeared in it", name)
            elif session_folder:
                await agents._remove(name)
                for main in {w["main"] for w in facts["worktrees"]}:
                    try:
                        await self._git(main, "update-ref", "-d", f"refs/remotes/origin/hub-start/{name}")
                    except StorageError:
                        pass
        if forget:
            self._forget(facts["ids"])
        entry["done"] = True
        entry["forgot"] = forget
        self._log_put(entry)
        self._gone.add(skeleton["id"])
        self._items.pop(skeleton["id"], None)
        self._save_cache()
        self._sample(item["size"])
        log.info("removed %s (%s)", name, rule or by)
        return item["size"]

    @staticmethod
    def _fingerprint(facts: dict) -> str:
        def changed(w):
            out = []
            for rel in w["changes"]:
                found = _lstat(os.path.join(w["path"], rel))
                out.append([rel, found.st_mtime_ns, found.st_size] if found else [rel])
            return out

        return json.dumps([[[w["path"], w["tip"], w["branch"], changed(w), [s[:3] for s in w["save"]], w["inside"],
                             _lstat(os.path.join(w["gitdir"], "index")) and _mtime(os.path.join(w["gitdir"], "index"))]
                            for w in facts["worktrees"]], [s[:3] for s in facts["loose"]]])

    async def _save(self, facts: dict, entry: dict, lose_files: bool) -> None:
        """Everything that's only here, kept: commits and changes as refs, other files in a tar. Raising means nothing
        may be removed."""
        _private(self.folder / "tmp")
        for n, w in enumerate(facts["worktrees"]):
            record = {"path": w["path"], "main": w["main"], "branch": w["branch"], "tip": w["tip"], "repo": w["repo"],
                      "ref": f"refs/hub/removed/{entry['id']}/{n}", "modes": {}, "upstream": None, "config": None, "index": None}
            entry["worktrees"].append(record)
            record["saved"] = await self._snapshot(w, record)
            await self._git(w["main"], "update-ref", record["ref"], record["saved"], "")  # "": it mustn't exist
            if await self._git(w["main"], "rev-parse", "--verify", f"{record['ref']}^{{commit}}") != record["saved"]:
                raise StorageError("the saved copy couldn't be verified")
            if w["branch"]:
                for key in ("remote", "merge"):
                    try:
                        value = await self._git(w["main"], "config", "--get", f"branch.{w['branch']}.{key}")
                    except StorageError:
                        continue
                    record["upstream"] = {**(record["upstream"] or {}), key: value}
            own = Path(w["gitdir"]) / "config.worktree"
            if own.is_file():
                record["config"] = own.read_text()

        members = [(f"w{n}/{os.path.relpath(s[0], w['path'])}", s) for n, w in enumerate(facts["worktrees"]) for s in w["save"]]
        if facts["folder"]:
            members += [(f"loose/{os.path.relpath(s[0], facts['folder'])}", s) for s in facts["loose"]]
        files = [m for m in members if not stat.S_ISDIR(m[1][3])]
        total = sum(m[1][1] for m in files)
        if total > SAVE_LIMIT:
            if not lose_files:
                raise StorageError("more files than are saved")
            room, fits = SAVE_LIMIT, set()
            for arcname, s in sorted(files, key=lambda m: m[1][1]):  # the small ones are the ones like .env
                if s[1] <= room:
                    room -= s[1]
                    fits.add(arcname)
            entry["lost"] = {"count": len(files) - len(fits), "bytes": total - (SAVE_LIMIT - room)}
            members = [m for m in members if stat.S_ISDIR(m[1][3]) or m[0] in fits]
        entry["file_bytes"] = sum(m[1][1] for m in members if not stat.S_ISDIR(m[1][3]))
        entry["folder"] = facts["folder"]
        if members:
            path = self.folder / "saved" / f"{entry['id']}.tar"
            _private(path.parent)
            entry["tar"] = str(path)
            await self._thread(self._pack, path, members)

    @staticmethod
    def _pack(path: Path, members: list) -> None:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            with tarfile.open(fileobj=f, mode="w", format=tarfile.PAX_FORMAT) as tar:
                for arcname, (source, *_) in members:
                    tar.add(source, arcname=arcname, recursive=False)
            f.flush()
            os.fsync(f.fileno())
        with tarfile.open(path) as tar:
            held = {m.name: m for m in tar.getmembers()}
        for arcname, (_source, size, _mtime_ns, mode) in members:
            found = held.get(arcname)
            # A second hard link to a file is stored as a link to the first.
            if found is None or (stat.S_ISREG(mode) and found.isreg() and found.size != size):
                raise StorageError(f"the saved files couldn't be verified: {arcname}")

    async def _snapshot(self, w: dict, record: dict) -> str:
        """A commit holding the worktree as it is, made with a copy of its index: the real one is never touched."""
        path, tip = w["path"], w["tip"]
        fd, scratch = tempfile.mkstemp(prefix="index-", dir=self.folder / "tmp")
        os.close(fd)
        identity = {"GIT_AUTHOR_NAME": "hub", "GIT_AUTHOR_EMAIL": "hub@localhost", "GIT_COMMITTER_NAME": "hub", "GIT_COMMITTER_EMAIL": "hub@localhost"}
        env = {"GIT_INDEX_FILE": scratch}
        try:
            real = os.path.join(w["gitdir"], "index")
            if os.path.exists(real):
                shutil.copyfile(real, scratch)
                # The copy keeps the index's time, or git would trust the stat of a file written in the same instant.
                found = os.stat(real)
                os.utime(scratch, ns=(found.st_atime_ns, found.st_mtime_ns))
            else:
                os.unlink(scratch)
            extra = []
            for name in _IN_PROGRESS:
                try:
                    extra += Path(w["gitdir"], name).read_text().split()
                except OSError:
                    pass
            extra += (await self._git(path, "for-each-ref", "--format=%(objectname)", "refs/worktree", "refs/bisect")).split()
            tree_of_tip = await self._git(path, "rev-parse", f"{tip}^{{tree}}")
            try:
                staged = await self._git(path, "write-tree", env=env)
            except StorageError:
                staged = None  # a merge with conflicts: the files hold the markers
            flagged = [line[2:] for line in os.fsdecode(await self._git(path, "ls-files", "-v", "-z", env=env, raw=True)).split("\0")
                       if line and (line[0].islower() or line[0] == "S")]
            flagged = [p for p in flagged if os.path.lexists(os.path.join(path, p))]
            for flag in ("--no-assume-unchanged", "--no-skip-worktree"):
                if flagged:
                    await self._git(path, "update-index", flag, "-z", "--stdin", env=env, stdin=b"".join(os.fsencode(p) + b"\0" for p in flagged))
            if w["changes"]:
                await self._git(path, "add", "-A", "--", ".", *(f":(exclude,literal){s}" for s in w["broken"]), env=env)
                left = os.fsdecode(await self._git(path, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=all", env=env, raw=True))
                if any(line[1] != " " for line in left.splitlines() if len(line) > 1):
                    raise StorageError("not every change could be saved")
            tree = await self._git(path, "write-tree", env=env)
        finally:
            Path(scratch).unlink(missing_ok=True)
        for rel in w["changes"]:
            found = _lstat(os.path.join(path, rel))
            if found and stat.S_ISREG(found.st_mode):
                record["modes"][rel] = stat.S_IMODE(found.st_mode)
        extra = [x for x in dict.fromkeys(extra) if _SHA_RE.fullmatch(x) and x != tip]
        if staged and staged != tree_of_tip:
            record["index"] = staged
        if tree == tree_of_tip and not record["index"] and not extra:
            return tip
        parents = ["-p", tip]
        if record["index"]:
            parents += ["-p", await self._git(path, "commit-tree", record["index"], "-p", tip, "-m", "hub: what was staged", env=identity)]
        for sha in extra:
            parents += ["-p", sha]
        return await self._git(path, "commit-tree", tree, *parents, "-m", f"hub: {os.path.basename(path)} as it was removed", env=identity)

    async def _discard(self, entry: dict) -> None:
        """A removal that didn't happen leaves no copies behind."""
        for w in entry["worktrees"]:
            if w.get("saved"):
                try:
                    await self._git(w["main"], "update-ref", "-d", w["ref"], w["saved"])
                except StorageError:
                    pass
        if entry.get("tar"):
            Path(entry["tar"]).unlink(missing_ok=True)
        try:
            self._log_drop(entry["id"])
        except (OSError, ValueError, StorageError):
            pass

    async def _delete(self, facts: dict, entry: dict) -> None:
        for w, record in zip(facts["worktrees"], entry["worktrees"]):
            path = w["path"]
            async with self.agents._repo_locks.setdefault(w["repo"], asyncio.Lock()):
                listed = (await self._worktrees()).get(path)
                if (not listed or listed["main"] != w["main"] or listed["locked"] or os.path.realpath(path) != path
                        or os.path.islink(path) or os.path.realpath(w["main"]) == path or os.path.isdir(os.path.join(path, ".git"))):
                    raise StorageError(f"{path} isn't the worktree that was looked at: it stays")
                await self._thread(self._writable, path)
                # --force: what git would refuse over is saved. Its own list says which folder this is.
                await self._git(w["main"], "worktree", "remove", "--force", path)
                if w["branch"]:
                    await self._drop_branch(w, record)
        folder = facts["folder"]
        if not folder or os.path.realpath(folder) != folder:
            return
        saved = [s for s in facts["loose"] if not stat.S_ISDIR(s[3])]
        for source, size, mtime_ns, _mode in saved:
            found = _lstat(source)
            # Only what was looked at, and only as it was then. Anything newer stays, and so does the folder.
            if found and found.st_size == size and found.st_mtime_ns == mtime_ns and _within(os.path.realpath(os.path.dirname(source)), folder):
                os.unlink(source)
        for path in facts["drop"]:
            if os.path.realpath(path) == path and _within(path, folder):
                await self._thread(self._writable, path)
                shutil.rmtree(path)
        held = {s[0] for s in facts["loose"] if stat.S_ISDIR(s[3])}
        for below, _folders, _files in os.walk(folder, topdown=False):
            # The folders that were saved, and those left empty above a removed worktree. Not one made since.
            if below == folder or below in held or any(_within(w["path"], below) for w in facts["worktrees"]):
                try:
                    os.rmdir(below)
                except OSError:
                    pass

    @staticmethod
    def _writable(path: str) -> None:
        """A build can leave folders nobody may write to, and git would stop half way through removing them."""
        for below, _folders, _files in os.walk(path):
            found = _lstat(below)
            if found and stat.S_ISDIR(found.st_mode) and found.st_mode & 0o700 != 0o700:
                try:
                    os.chmod(below, stat.S_IMODE(found.st_mode) | 0o700)
                except OSError:
                    pass

    async def _drop_branch(self, w: dict, record: dict) -> None:
        """The local branch, only if what it points at is saved by the ref and nothing else has it checked out."""
        branch, main = w["branch"], w["main"]
        try:
            tip = await self._git(main, "rev-parse", "--verify", f"refs/heads/{branch}")
            default = ""
            try:
                default = (await self._git(main, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")).removeprefix("origin/")
            except StorageError:
                pass
            if tip != record["tip"] or branch in (default, "main", "master"):
                return
            listed = await self._git(main, "worktree", "list", "--porcelain")
            if f"branch refs/heads/{branch}" in listed.splitlines():
                return
            await self._git(main, "merge-base", "--is-ancestor", tip, record["ref"])
            await self._git(main, "branch", "-q", "-D", branch)
        except StorageError as e:  # the worktree is gone, which is what was asked: the branch stays
            log.warning("leaving the branch %s: %s", branch, e)

    def _forget(self, ids: list[str]) -> None:
        """A session deleted for good: its history record and its transcripts, for exactly these conversations."""
        home = Path(self.agents._environment().get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        for sid in ids:
            if not history.valid_id(sid):
                continue
            self.agents.history.drop(sid)
            for root, patterns in ((home / "projects", (f"*/{sid}.jsonl", f"*/{sid}")),
                                   (self.agents.state / "transcripts", (f"{sid}.jsonl",)),
                                   (self.agents.state / "pi-sessions", (f"*_{sid}.jsonl", f"*/*_{sid}.jsonl"))):
                if not root.is_dir():
                    continue
                real = os.path.realpath(root)
                for pattern in patterns:
                    for found in root.glob(pattern):
                        if not _within(os.path.realpath(found.parent), real):  # a link out of the harness's folder
                            continue
                        if found.is_symlink() or found.is_file():
                            found.unlink(missing_ok=True)
                        elif found.is_dir():
                            shutil.rmtree(found)

    # --- the undo ----------------------------------------------------------------------------
    async def restore(self, id_) -> dict:
        if not isinstance(id_, str) or not _REMOVAL_RE.fullmatch(id_):
            raise StorageError("no such removal")
        if self._busy.locked():
            raise StorageError("something is being removed or restored: try again when it's done")
        async with self._busy, self.agents._resuming:
            return await self._restore(id_)

    async def restore_for(self, name: str, wanted: list[str]) -> bool:
        """For a session's resume, under its lock: puts back what was removed of it, if its branches are gone. Where
        GitHub or the workspace has a newer branch, the ordinary resume takes that instead."""
        try:
            entries = [e for e in self._log() if e["name"] == name and e["worktrees"]]
        except (OSError, ValueError, StorageError):
            return False
        for entry in reversed(entries):
            mine = [w for w in entry["worktrees"] if w["path"] in wanted and w["branch"]]
            if not mine or any(os.path.lexists(w["path"]) for w in mine):
                continue
            for w in mine:
                try:
                    if await self._git(w["main"], "for-each-ref", "--format=%(refname)", f"refs/heads/{w['branch']}"):
                        return False
                    remote = await self._git(w["main"], *_OVER_HTTPS, "ls-remote", "origin", f"refs/heads/{w['branch']}")
                except StorageError:
                    remote = ""
                if remote and remote.split()[0] != w["tip"]:
                    return False
            await self._restore(entry["id"])
            return True
        return False

    async def _restore(self, id_: str) -> dict:
        entry = next((e for e in self._log() if e["id"] == id_), None)
        if entry is None:
            raise StorageError("no such removal: what was saved is kept for 90 days")
        if not entry["worktrees"] and not entry["tar"]:
            raise StorageError("nothing was saved: a session deleted for good doesn't come back")
        done = entry.get("done", False)
        todo = [(n, w) for n, w in enumerate(entry["worktrees"]) if done or not os.path.lexists(w["path"])]
        folder = entry.get("folder")
        for _n, w in todo:
            if os.path.lexists(w["path"]):
                raise StorageError(f"{w['path']} exists: move it away first")
            if not os.path.isdir(w["main"]):
                raise StorageError(f"{w['main']} isn't there any more")
            if await self._git(w["main"], "rev-parse", "--verify", f"{w['ref']}^{{commit}}") != w["saved"]:
                raise StorageError("the saved copy isn't what was saved")
            if w["branch"]:
                have = await self._git(w["main"], "for-each-ref", "--format=%(objectname)", f"refs/heads/{w['branch']}")
                if have and have != w["tip"]:
                    raise StorageError(f"the branch {w['branch']} has moved on since: the saved copy is at {w['ref']}")
                if f"branch refs/heads/{w['branch']}" in (await self._git(w["main"], "worktree", "list", "--porcelain")).splitlines():
                    raise StorageError(f"the branch {w['branch']} is checked out elsewhere")
        members = []
        if entry["tar"]:
            if not os.path.isfile(entry["tar"]):
                raise StorageError("the saved files are gone")
            roots = {f"w{n}": w["path"] for n, w in todo}
            if folder:
                roots["loose"] = folder
            with tarfile.open(entry["tar"]) as tar:
                for member in tar.getmembers():
                    top, _, rel = member.name.partition("/")
                    if top not in roots:
                        continue
                    if not rel or os.path.isabs(rel) or ".." in rel.split("/"):
                        raise StorageError(f"a saved file has a bad name: {member.name}")
                    target = os.path.join(roots[top], rel)
                    if top == "loose" and os.path.lexists(target) and not member.isdir():
                        if not done:  # it was never removed
                            continue
                        raise StorageError(f"{target} exists: move it away first")
                    members.append((member.name, roots[top], rel))
        added = []
        try:
            for _n, w in todo:
                await self._restore_worktree(w, added)
            if members:
                await self._thread(self._unpack, entry["tar"], members)
        except BaseException:
            for w in added:  # only what this call made, and it holds only what is still saved
                try:
                    await self._git(w["main"], "worktree", "remove", "--force", w["path"])
                except StorageError:
                    log.warning("couldn't take back %s", w["path"])
            raise
        if len(todo) < len(entry["worktrees"]):
            # A removal that stopped half way left a folder behind, maybe with less in it than was saved: the copies stay.
            self.scanned_at = None
            return {"restored": [w["path"] for _n, w in todo]}
        for w in entry["worktrees"]:
            try:
                await self._git(w["main"], "update-ref", "-d", w["ref"], w["saved"])
            except StorageError:
                pass
        if entry["tar"]:
            Path(entry["tar"]).unlink(missing_ok=True)
        self._log_drop(id_)
        self.scanned_at = None  # the next view looks again
        return {"restored": [w["path"] for _n, w in todo] or ([folder] if folder else [])}

    async def _restore_worktree(self, w: dict, added: list) -> None:
        path, main = w["path"], w["main"]
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        await self._git(main, "worktree", "add", "--quiet", "--force", "--detach", path, w["saved"])
        added.append(w)
        if w["branch"]:
            if not await self._git(main, "for-each-ref", "--format=%(refname)", f"refs/heads/{w['branch']}"):
                await self._git(main, "branch", "--quiet", "--no-track", w["branch"], w["tip"])
            await self._git(path, "symbolic-ref", "HEAD", f"refs/heads/{w['branch']}")
            for key, value in (w["upstream"] or {}).items():
                if key in ("remote", "merge"):
                    await self._git(main, "config", f"branch.{w['branch']}.{key}", value)
        else:
            await self._git(path, "update-ref", "--no-deref", "HEAD", w["tip"])
        # The files stay as the snapshot checked them out; the index goes back to what was staged. So changes are
        # uncommitted again.
        await self._git(path, "read-tree", w["index"] or f"{w['tip']}^{{tree}}")
        try:
            await self._git(path, "update-index", "-q", "--refresh")
        except StorageError:
            pass  # it says so when there are changes
        if w["config"]:
            gitdir = await self._git(path, "rev-parse", "--absolute-git-dir")
            Path(gitdir, "config.worktree").write_text(w["config"])
        if os.path.isfile(os.path.join(path, ".gitmodules")):
            try:
                await self._git(path, "submodule", "update", "--init", "--quiet")
            except StorageError as e:
                log.warning("no submodules in %s: %s", path, e)
        for rel, mode in w["modes"].items():
            target = os.path.join(path, rel)
            if os.path.isfile(target) and not os.path.islink(target) and _within(os.path.realpath(target), path):
                os.chmod(target, mode)

    @staticmethod
    def _unpack(archive: str, members: list) -> None:
        folders = []
        with tarfile.open(archive) as tar:
            for name, root, rel in members:
                member = tar.getmember(name)
                target = os.path.join(root, rel)
                # Never through a link, one that was saved or one that is there now.
                walk = root
                for part in ["", *rel.split("/")[:-1]]:
                    walk = os.path.join(walk, part) if part else walk
                    if os.path.islink(walk):
                        raise StorageError(f"{walk} is a link: nothing is written through it")
                os.makedirs(os.path.dirname(target), exist_ok=True)
                if member.isdir():
                    if os.path.islink(target):
                        raise StorageError(f"{target} is a link")
                    os.makedirs(target, exist_ok=True)
                    folders.append((target, member.mode))
                    continue
                if os.path.lexists(target):
                    os.unlink(target)
                if member.issym():
                    os.symlink(member.linkname, target)
                    continue
                source = tar.extractfile(member)  # a hard link reads what it links to
                if source is None:
                    raise StorageError(f"{name} can't be read back")
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "wb") as out:
                    shutil.copyfileobj(source, out)
                os.chmod(target, member.mode & 0o777)
                os.utime(target, (member.mtime, member.mtime))
        for target, mode in reversed(folders):
            os.chmod(target, mode & 0o777)

    async def _expire(self) -> None:
        now = time.time()
        for entry in self._log():
            if entry.get("until") is None or entry["until"] > now or self._busy.locked() and not entry.get("done"):
                continue
            for w in entry["worktrees"]:
                if _REMOVAL_RE.search(w["ref"]) and w["ref"].startswith("refs/hub/removed/"):
                    try:
                        await self._git(w["main"], "update-ref", "-d", w["ref"])
                    except StorageError:
                        pass
            if entry.get("tar"):
                Path(entry["tar"]).unlink(missing_ok=True)
            self._log_drop(entry["id"])


def _epoch(stamp) -> float | None:
    if not stamp:
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError, AttributeError):
        return None

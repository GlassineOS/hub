# SPDX-License-Identifier: GPL-2.0-or-later
"""Made-up worktrees for looking at the Worktrees page: what storage.view answers, in the proportions of a real, long unattended
workspace. `python tests/example_storage.py` prints it as the board's data (ui designs/hub/data/orgstorage.js)."""
import json
import random
import time

DAY, GB = 86400, 1e9
REPOS = ["handwriting", "packages", "shell", "hub", "images", "ui", "boot", "epd", "docs", "installer", "linux"]
ABOUT = ["lock", "refresh", "calm", "pen", "voices", "seed", "reveal", "engine", "planner", "strokes", "wizard", "suspend", "tokens", "widget", "caret", "fonts", "panel", "index", "tests", "header"]
POLICY = {"on": False, "done_days": 3, "pushed_days": 14, "open_days": 30, "work_days": 30, "files_days": None, "session_days": 90, "max_gb": None, "elsewhere": False}
WHO = {"engineer": "issue-implement", "reviewer": "pr-review", "docs-writer": "issue-docs", "ci-fixer": "pr-fix-checks"}


def view(now=None, count=180, policy=None):
    now, rng, items = int(now or time.time()), random.Random(7), []
    for n in range(count):
        repo, kind = rng.choice(REPOS), rng.choices(["done", "pushed", "open", "work", "files", "session", "elsewhere"], [58, 12, 5, 9, 4, 8, 4])[0]
        used = now - rng.choice([rng.uniform(.1, 6), rng.uniform(5, 30), rng.uniform(28, 62), rng.uniform(30, 55)]) * DAY
        name, number = f"{repo}-{rng.choice(ABOUT)}-{n}", 20 + n
        where = "none" if kind == "session" else "elsewhere" if kind == "elsewhere" else "work" if n % 5 else "sessions"
        state = "done" if kind == "elsewhere" else kind
        size = 0 if kind == "session" else int(min(6.2, rng.lognormvariate(-2.4, 1.3)) * GB)
        pr = {"done": {"number": number, "state": "MERGED" if n % 6 else "CLOSED", "at": used + 3600}, "open": {"number": number, "state": "OPEN", "at": None}}.get(state)
        dirty, unpushed = (rng.randint(0, 9), rng.randint(1, 6)) if state == "work" else (0, 0)
        only = [{"what": w, "count": c, "bytes": c * 9000} for w, c in (("commits", unpushed), ("changes", dirty)) if c]
        if state == "files":
            only = [{"what": "files", "count": rng.randint(4, 60), "bytes": int(size * rng.uniform(.3, .8))}]
        why = {"done": f"Pull request #{number} is {'merged' if n % 6 else 'closed'}.", "open": f"Pull request #{number} is open.", "pushed": "On GitHub, no finished pull request.",
               "work": f"{unpushed} commit{'s' if unpushed > 1 else ''}{f' and {dirty} changed files' if dirty else ''} only here.", "session": "No worktree left, only its conversation.",
               "files": "Files that git ignores and that can't be rebuilt."}[state]
        who = rng.choice(list(WHO))
        talks = [{"name": name, "id": f"{n:08x}-0000-4000-8000-000000000000", "persona": who, "repo": repo, "number": number, "running": False, "ended": used, "outcome": rng.choice(["finished", "ended", "interrupted"]),
                  "turns": rng.randint(2, 60), "transcript": n % 9 != 0, "last": "Opened the pull request; all checks pass."}] if where in ("none", "sessions") or n % 4 == 0 else []
        items.append({"id": f"{n:016x}", "name": name, "path": None if where == "none" else f"~/{'work/' if where == 'work' else 'hub/sessions/' if where == 'sessions' else ''}{name}", "where": where, "size": size,
                      "rebuildable": int(size * rng.uniform(.1, .7)), "used": used, "repos": [] if where == "none" else [{"repo": repo, "branch": name if where != "sessions" else "HEAD", "tip": f"{n:040x}", "dirty": dirty, "unpushed": unpushed, "pr": pr}],
                      "sessions": talks, "kept": None, "state": state, "why": why, "only_here": only, "goes": None, "blocked": None})
    for x, why in zip([x for x in items if x["state"] == "work"][:3], ("The base for the next pen test", None, None)):
        x.update(kept={"at": now - 9 * DAY, "why": why}, state="kept", why="You keep it.")
    for x, session in zip([x for x in items if x["where"] == "work" and x["state"] == "pushed"][:3], ("images-147", "shell-118", "ui-96-review")):
        x.update(state="inuse", why="A session is running here.", used=now - 600, sessions=[{"name": session, "id": f"{session}-0000", "persona": "engineer", "repo": x["repos"][0]["repo"], "number": 147, "running": True, "ended": None, "outcome": None, "turns": 14, "transcript": True, "last": "The build is ready."}])
    for x in [x for x in items if x["state"] == "pushed"][3:4]:
        x.update(state="unknown", blocked=f"a repository of its own at {x['path']}/tools", why=f"It can't be removed: a repository of its own at {x['path']}/tools.")
    total = sum(x["size"] for x in items)
    gone = [("epd-calm-3", 1, "you", None, 1.4), ("review-hub-71", 2, "policy", "done", .45), ("boot-seed-2", 6, "policy", "work", .39)]
    return {"items": items, "policy": {**POLICY, **(policy or {})}, "disk": {"total": int(1000 * GB), "free": int(63 * GB)}, "total": total,
            "removed": [{"id": f"r{n}", "name": name, "at": now - d * DAY, "by": by, "rule": rule, "size": int(size * GB), "repos": [name.split("-")[0]], "saved": {"refs": ["example"], "files": 0}, "until": now + (90 - d) * DAY} for n, (name, d, by, rule, size) in enumerate(gone)],
            "by_day": [{"day": time.strftime("%Y-%m-%d", time.gmtime(now - d * DAY)), "total": int(total * (1 - d * .013)), "removed": 0} for d in range(30, 0, -1)],
            "scanned_at": now - 240, "scanning": False, "next_run": None, "last_run": None, "job": None, "last_job": None}


if __name__ == "__main__":
    print("// Made up by tests/example_storage.py of the hub, in the proportions of a real, long unattended workspace.\nwindow.ORGSTORAGE = " + json.dumps(view(1798113600, 90), separators=(",", ":")) + ";")

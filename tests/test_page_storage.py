# SPDX-License-Identifier: GPL-2.0-or-later
"""The Worktrees page (page/storage.js) and what it works out before anything is saved (page/storagecalc.js)."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import example_storage

PAGE = Path(__file__).resolve().parents[1] / "app" / "hub" / "static" / "page"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node isn't installed")
NOW, DAY, GB = 1_800_000_000, 86400, 10**9
POLICY = {**example_storage.POLICY}


def run(expr, **values):
    given = "".join(f"const {k} = {json.dumps(v)};\n" for k, v in values.items())
    script = f'import * as c from "{(PAGE / "storagecalc.js").as_uri()}";\n{given}console.log(JSON.stringify({expr}));'
    return json.loads(subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout)


def item(state="done", unused=40, size=GB, where="work", merged=None, **more):
    pr = {"number": 1, "state": "MERGED", "at": NOW - (unused if merged is None else merged) * DAY} if state == "done" else None
    return {"id": f"{state}-{unused}", "name": state, "path": "/w", "where": where, "size": size, "rebuildable": 0, "used": NOW - unused * DAY, "state": state, "why": "", "kept": None,
            "repos": [{"repo": "hub", "branch": "b", "tip": "", "dirty": 0, "unpushed": 0, "pr": pr}], "sessions": [], "only_here": [], "goes": None, **more}


def groups(items, **policy):
    return run("c.planned(items, policy, now).map((x) => x.group)", items=items, policy={**POLICY, **policy}, now=NOW)


def test_the_rules_take_what_is_old_enough_and_nothing_else():
    assert groups([item("done", 4), item("done", 2.5, merged=1), item("pushed", 15), item("pushed", 13), item("open", 31), item("work", 31), item("work", 29)]) == ["now", "later", "now", "later", "now", "now", "later"]
    assert groups([item("files", 400), item("unknown", 400), item("inuse", 400), item("done", 400, kept={"at": 1, "why": None}), item("done", 400, where="elsewhere")]) == ["look", "look", "inuse", "kept", "look"]
    assert groups([item("done", 400, where="elsewhere")], elsewhere=True) == ["now"]
    assert groups([item("files", 40), item("done", 400, blocked="a repository of its own")], files_days=30) == ["now", "look"]
    assert groups([item("work", 400), item("session", 91, 0, "none"), item("session", 89, 0, "none")], work_days=None) == ["look", "now", "later"]


def test_what_was_just_used_stays_whatever_the_days_say():
    assert groups([item("done", 1, merged=9), item("done", 3, merged=9)], done_days=0) == ["later", "now"]
    # the size limit doesn't reach it either
    assert groups([item("pushed", 1), item("pushed", 5)], max_gb=1, pushed_days=30) == ["later", "now"]


def test_over_the_limit_the_longest_unused_goes_first_and_only_until_it_fits():
    rows = [item("pushed", 5), item("pushed", 9), item("open", 7), item("work", 12), item("work", 3, kept={"at": 1, "why": None})]
    assert groups(rows, max_gb=4) == ["later", "now", "later", "later", "kept"]
    assert groups(rows, max_gb=2) == ["now", "now", "now", "later", "kept"]
    assert groups(rows, max_gb=1) == ["now", "now", "now", "now", "kept"]
    assert groups(rows, max_gb=1, work_days=None) == ["now", "now", "now", "look", "kept"]
    assert run("c.planned(items, policy, now).map((x) => x.due && x.due.by)", items=rows, policy={**POLICY, "max_gb": 4}, now=NOW)[1] == "size"


def test_the_forecast_and_the_ages_add_up():
    rows = [item("done", 40), item("pushed", 10), item("files", 100)]
    line = run("c.forecast(c.planned(items, policy, now), now)", items=rows, policy=POLICY, now=NOW)
    assert line[0] == [0, 3 * GB] and line[1][1] == 2 * GB and line[4][1] == GB and line[30][1] == GB
    ages = run("c.byAge(c.planned(items, policy, now), now)", items=rows, policy=POLICY, now=NOW)
    assert sum(a["count"] for a in ages) == 3 and sum(a["goes"] + a["later"] + a["stays"] for a in ages) == 3 * GB
    assert ages[4]["goes"] == GB and ages[2]["later"] == GB and ages[5]["stays"] == GB


def test_sizes_and_axes_read_well():
    assert run("[0, 900, 5e6, 1.04e9, 5e9, 63.4e9, 1e12, 1.5e12].map(c.gb)") == ["0", "1 KB", "5 MB", "1 GB", "5 GB", "63 GB", "1 TB", "1.5 TB"]
    for top in (3e8, 2.9e10, 5.6e10, 1.2e11):
        axis = run("c.ticks(top)", top=top)
        assert axis[0] == 0 and axis[-1] >= top and len(axis) <= 6
    assert run("c.DAYS.map(c.daysWords)")[:3] == ["At once", "1 day", "3 days"]


def test_the_example_is_whole_and_the_old_page_leads_here():
    view = example_storage.view(NOW)
    assert {"items", "policy", "removed", "disk", "total", "by_day", "scanned_at", "scanning", "next_run", "last_run", "job", "last_job"} == set(view) and view["policy"]["on"] is False
    app = (PAGE.parent / "app.js").read_text()
    assert 'q.tab === "history") return { path: "storage"' in app and "storage: StoragePage" in app and "function Cleanup" not in app and "function PastSessions" not in app


def test_the_page_says_what_cannot_be_undone_and_keeps_kept_things_out_of_reach():
    source = (PAGE / "storage.js").read_text()
    confirm = re.search(r"^function Confirm.*?^}", source, re.S | re.M).group(0)
    assert "for good" in confirm and "It’s saved first" in confirm and "lose_files: lose" in confirm and "forget" in confirm
    assert 'const goable = chosen.filter((x) => !x.kept && !x.blocked && (x.state !== "inuse" || chosen.length === 1));' in source and "onClick=${() => setAsking(goable)}" in source  # many at once never stops a session and "disabled=${act.busy || Boolean(x.kept || x.blocked)}" in source
    assert 'post("agents/resume_past", { id: s.id })' in source and "s.running ?" in source  # one running again isn't resumed twice


def test_every_setting_the_page_sends_is_one_the_hub_takes():
    from hubd.storage import DEFAULTS
    web = (PAGE.parents[1] / "web.py").read_text()
    fields = re.search(r'"policy": \(([^)]*)\)', web).group(1)
    assert set(re.findall(r'"(\w+)"', fields)) == set(DEFAULTS) == set(example_storage.POLICY)

# SPDX-License-Identifier: GPL-2.0-or-later
"""open_work: the open work by name and by what it waits for (010 FR-007, FR-008)."""
import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_workstore import CONFIG, FakeHubd, issue, pr, rest_run  # noqa: E402

from hub import openwork  # noqa: E402
from hub.github import GitHub  # noqa: E402
from hub.hubd_client import ALL_REPOS  # noqa: E402
from hub.workstore import WorkStore  # noqa: E402
from hub.worksync import WorkSync  # noqa: E402


def _pull(number, repo="boot", checks="SUCCESS", author="a", **fields):
    return {**pr(number, repo, checks), "mergeable": "MERGEABLE", "author": {"login": author}, **fields}


def _read(nodes, runs=None, private=(), whole=False, repo=None):
    hubd = FakeHubd()
    hubd.nodes, hubd.runs, hubd.private = nodes, runs or {}, set(private)
    store = WorkStore(":memory:")
    github = GitHub(hubd, CONFIG, store=store)
    github.sync = WorkSync(hubd, github, store)

    async def go():
        await github.sync.tick()
        hubd.asked.clear()
        ALL_REPOS.set(whole)
        return await github.open_work(repo)
    return asyncio.run(go()), hubd


def _items(part):
    return [r["item"] for r in part["rows"]]


def test_each_pull_request_is_under_what_it_waits_for():
    got, hubd = _read([
        _pull(1), _pull(2, isDraft=True, mergeable="CONFLICTING"), _pull(3, checks="FAILURE", mergeable="CONFLICTING"), _pull(4, checks="PENDING"),
        _pull(5, reviewDecision="CHANGES_REQUESTED"), _pull(6, checks=None, mergeable="UNKNOWN"), _pull(7, state="MERGED"),
        _pull(8, checks="PENDING", mergeable="CONFLICTING")])
    prs = got["pull_requests"]
    assert prs["count"] == 7 and sorted(_items(prs["ready"])) == ["boot#1", "boot#6"]
    ready = {r["item"]: r for r in prs["ready"]["rows"]}
    assert "note" not in ready["boot#1"]
    assert ready["boot#6"]["note"] == ["no checks reported", "GitHub hasn't said whether it conflicts"]
    assert {r["item"]: r["why"] for r in prs["blocked"]["rows"]} == {
        "boot#3": ["checks fail", "conflicts with its base"], "boot#5": ["changes were requested"], "boot#8": ["conflicts with its base"]}
    assert _items(prs["checks_running"]) == ["boot#4"]
    assert prs["drafts"]["rows"][0]["item"] == "boot#2" and prs["drafts"]["rows"][0]["why"] == ["conflicts with its base"]
    assert hubd.asked == [], "served from the work store"


def test_one_bump_in_many_repositories_is_one_row_and_only_dependabots():
    rows = [{**_pull(n, title=f"build(deps): bump .glassine/org from `{n}` to `85b17fe`", author="dependabot"), "repo": repo}
            for n, repo in ((1, "boot"), (2, "ui"), (3, "docs"))]
    rows[1]["title"] = "Bump .glassine/org from `x` to `85b17fe`"
    rows[2]["checks"] = "failing"
    rows.append({**_pull(4, title="Bump .glassine/org from a to `85b17fe`", author="someone"), "repo": "ui"})
    for row in rows:
        row["checks"] = row["checks"] if row.get("checks") else "passing"
    ready = openwork.arrange(rows, [], [])["pull_requests"]["ready"]
    assert ready["bumps"] == [{"bump": ".glassine/org to `85b17fe`", "items": ["boot#1", "ui#2"]}], "the failing one is blocked instead"
    assert ready["count"] == 3, "the bumps are counted too"
    assert _items(ready) == ["ui#4"], "a title anyone can write doesn't put a pull request among Dependabot's"


def test_failing_default_branches_are_named():
    got, _ = _read([], runs={"boot": [rest_run(id=9, conclusion="failure"), rest_run(id=8, conclusion="failure", branch="topic")]})
    assert got["failing_on_default_branch"] == {"count": 1, "rows": [{"repo": "boot", "workflow": "ci", "run": 9, "since": "2026-11-01"}]}


def test_private_work_is_only_for_a_session_that_reads_the_whole_project():
    nodes = [_pull(1), _pull(2, "secret"), issue(3), issue(4, "secret")]
    runs = {"secret": [rest_run(conclusion="failure")]}
    plain, _ = _read(nodes, runs, private=["secret"])
    assert "secret" not in json.dumps(plain)
    whole, _ = _read(nodes, runs, private=["secret"], whole=True)
    marked = {r["item"]: r.get("private", False) for r in whole["pull_requests"]["ready"]["rows"] + whole["issues"]["rows"]}
    assert marked == {"boot#1": False, "secret#2": True, "boot#3": False, "secret#4": True}
    assert whole["failing_on_default_branch"]["rows"][0]["private"] is True
    one, _ = _read(nodes, runs, private=["secret"], whole=True, repo="boot")
    assert "secret" not in json.dumps(one) and one["pull_requests"]["count"] == 1


def test_what_isnt_shown_is_counted_and_the_answer_stays_short():
    """pi cut the overview at about 20,000 characters, and the Steward didn't notice what it had lost."""
    got = openwork.arrange([{**_pull(n, title="x" * 300), "repo": "handwriting", "checks": "passing"} for n in range(40)],
                           [{**issue(n, title="y" * 300), "repo": "handwriting", "labels": [{"name": "enhancement"}], "assignees": []} for n in range(80)], [])
    assert got["issues"]["count"] == 80 and len(got["issues"]["rows"]) == openwork.MAX_ISSUES
    assert got["issues"]["left_out"] == 80 - openwork.MAX_ISSUES and "left_out" not in got["pull_requests"]["ready"]
    assert len(json.dumps(got, indent=2)) < 20000


def test_a_new_steward_starts_from_it():
    from hubd.agents import Library
    action = Library(Path(__file__).resolve().parents[1] / "agents").action("project-steward")
    assert "open_work" in action["grant"].hub_tools and "`open_work`" in action["prompt"]


@pytest.mark.parametrize("author", ["dependabot", "dependabot[bot]", "app/dependabot"])
def test_dependabot_goes_by_the_names_github_and_gh_give_it(author):
    assert openwork._author({"author": {"login": author}}) == "dependabot"

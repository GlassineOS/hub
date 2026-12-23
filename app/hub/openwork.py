# SPDX-License-Identifier: GPL-2.0-or-later
"""The open work across repositories, sorted by what each piece waits for, for an agent that briefs the person.

Only arranges rows the listings already gave: it asks nothing and decides nothing. A pull request in `ready` has nothing
recorded against it, which isn't a review of it. Rows are short on purpose: a harness cuts a long tool result, and what's
cut is lost without the reader noticing, so what's left out here is counted instead.
"""
from __future__ import annotations

import re

MAX_PRS = 40  # rows in one list of pull requests
MAX_ISSUES = 25
MAX_FAILING = 30
MAX_TITLE = 100
_BUMP_RE = re.compile(r"\bbump (\S+) from \S+ to (\S+)", re.I)


def _title(row: dict) -> str:
    words = " ".join((row.get("title") or "").split())
    return f"{words[:MAX_TITLE]}…" if len(words) > MAX_TITLE else words


def _author(row: dict) -> str:
    return ((row.get("author") or {}).get("login") or "unknown").removeprefix("app/").removesuffix("[bot]")


def _ref(row: dict) -> str:
    return f"{row['repo']}#{row['number']}"


def _capped(rows: list[dict], top: int) -> dict:
    out = {"count": len(rows), "rows": rows[:top]}
    if len(rows) > top:
        out["left_out"] = len(rows) - top
    return out


def _facts(row: dict) -> dict:
    out = {"item": _ref(row), "title": _title(row), "author": _author(row), "updated": (row.get("updatedAt") or "")[:10]}
    if row.get("private"):
        out["private"] = True
    return out


def _against(pr: dict) -> list[str]:
    """What's recorded against merging it, in words."""
    out = []
    if pr.get("checks") == "failing":
        out.append("checks fail")
    if pr.get("mergeable") == "CONFLICTING":
        out.append("conflicts with its base")
    if pr.get("reviewDecision") == "CHANGES_REQUESTED":
        out.append("changes were requested")
    return out


def _unsure(pr: dict) -> list[str]:
    """What a ready one still lacks: said, as "nothing against it" would hide it."""
    out = []
    if pr.get("checks") != "passing":
        out.append("no checks reported")
    if pr.get("mergeable") != "MERGEABLE":
        out.append("GitHub hasn't said whether it conflicts")
    if pr.get("reviewDecision") == "APPROVED":
        out.append("approved by a reviewer")
    return out


def _bumps(prs: list[dict]) -> tuple[list[dict], list[dict]]:
    """Dependabot's pull requests that move one dependency to one version, as one decision, and the rest."""
    same: dict[tuple, list[dict]] = {}
    rest = []
    for pr in prs:
        match = _BUMP_RE.search(pr.get("title") or "") if _author(pr) == "dependabot" else None
        if match:
            same.setdefault((match[1], match[2]), []).append(pr)
        else:
            rest.append(pr)
    groups = []
    for (what, to), rows in sorted(same.items(), key=lambda g: (-len(g[1]), g[0])):
        group = {"bump": f"{what} to {to}"[:MAX_TITLE], "items": [_ref(r) for r in rows]}
        if unchecked := [_ref(r) for r in rows if _unsure(r)]:
            group["checks_or_conflicts_not_known"] = unchecked
        if private := [_ref(r) for r in rows if r.get("private")]:
            group["private"] = private
        groups.append(group)
    return groups, rest


def arrange(prs: list[dict], issues: list[dict], failing: list[dict]) -> dict:
    """Open pull requests and issues, newest change first as the listings give them, and failing workflows."""
    drafts, blocked, running, ready = [], [], [], []
    for pr in prs:
        why = _against(pr)
        if pr.get("isDraft"):
            drafts.append({**_facts(pr), **({"why": why} if why else {})})
        elif why:
            blocked.append({**_facts(pr), "why": why})
        elif pr.get("checks") == "pending":
            running.append(_facts(pr))
        else:
            ready.append(pr)
    bumps, own = _bumps(ready)
    rows = []
    for issue in issues:
        labels = [x["name"] for x in issue.get("labels") or []]
        who = [x["login"] for x in issue.get("assignees") or []]
        rows.append({**_facts(issue), **({"labels": labels} if labels else {}), **({"assignees": who} if who else {})})
    return {
        "failing_on_default_branch": _capped(failing, MAX_FAILING),
        "pull_requests": {
            "count": len(prs),
            "ready": {**_capped([{**_facts(pr), **({"note": note} if (note := _unsure(pr)) else {})} for pr in own], MAX_PRS),
                      "count": len(ready), "bumps": bumps},
            "blocked": _capped(blocked, MAX_PRS), "checks_running": _capped(running, MAX_PRS), "drafts": _capped(drafts, MAX_PRS)},
        "issues": _capped(rows, MAX_ISSUES)}

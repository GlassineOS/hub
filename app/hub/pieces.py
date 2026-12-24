# SPDX-License-Identifier: GPL-2.0-or-later
"""Pieces of work: open issues, pull requests and sessions that belong together, across repositories.

Two items belong together when a pull request says it fixes the issue, when one pull request names another, when open pull
requests share a branch name in different repositories, or when a session covers or holds both. A session without an item of
its own belongs to the piece of the session that started it. "Part of" doesn't join items: a goal would swallow its parts.
Only arranges what the store and the session tree already know; it asks GitHub nothing and decides nothing.
"""
from __future__ import annotations

import time

from . import mergequeue, openwork

NEEDS, WORKED, NOBODY = "needs", "worked", "nobody"
BOTS = ("dependabot", "renovate")
MAX_LOOSE = 400


class _Sets:
    def __init__(self):
        self.up: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.up.setdefault(x, x)
        while self.up[x] != x:
            self.up[x] = self.up[self.up[x]]
            x = self.up[x]
        return x

    def join(self, a: str, b: str) -> None:
        a, b = self.find(a), self.find(b)
        if a != b:
            self.up[max(a, b)] = min(a, b)


def _key(repo, number) -> str:
    return f"{repo}#{number}".lower()


def _item(kind: str, row: dict, goal: str | None) -> dict:
    out = {"kind": kind, "repo": row["repo"], "number": row["number"], "ref": f"{row['repo']}#{row['number']}", "title": row.get("title") or "",
           "url": row.get("url"), "updated": row.get("updatedAt"), "goal": goal, "labels": [x["name"] for x in row.get("labels") or []]}
    if kind == "pr":
        out |= {"draft": bool(row.get("isDraft")), "checks": row.get("checks") or "none", "conflicts": row.get("mergeable") == "CONFLICTING",
                "review": row.get("reviewDecision") or None, "branch": row.get("headRefName")}
        out["ready"] = not out["draft"] and out["checks"] == "passing" and row.get("mergeable") == "MERGEABLE" and out["review"] != "CHANGES_REQUESTED"
    return out


def arrange(prs: list[dict], issues: list[dict], nodes: dict[str, dict], part_of) -> dict:
    """{pieces, loose, bumps}: each piece with its items, the names of its sessions and its group."""
    bot = [p for p in prs if openwork._author(p) in BOTS]
    bumps, others = openwork._bumps(bot)
    own = [p for p in prs if p not in bot] + others
    items = {_key(r["repo"], r["number"]): _item(kind, r, part_of(r.get("body"), r["repo"])) for kind, rows in (("issue", issues), ("pr", own)) for r in rows}
    sets, branches = _Sets(), {}
    for p in own:
        me = _key(p["repo"], p["number"])
        fixes = mergequeue.says_it_fixes(p.get("body"), p["repo"])
        for repo, number in mergequeue.links(p.get("body"), p["repo"]):
            other = items.get(f"{repo}#{number}")
            if other and (other["kind"] == "pr" or (repo, number) in fixes):
                sets.join(me, f"{repo}#{number}")
        if p.get("headRefName"):
            branches.setdefault(p["headRefName"], []).append(p)
    for rows in branches.values():
        if len({p["repo"] for p in rows}) == len(rows):  # the same name twice in one repository says nothing
            for p in rows[1:]:
                sets.join(_key(rows[0]["repo"], rows[0]["number"]), _key(p["repo"], p["number"]))
    shown = {name: n for name, n in nodes.items() if not n.get("plain") and not n.get("steward") and (n.get("live") != "ended" or n.get("kept"))}
    keys = {name: [_key(i["repo"], i["number"]) for i in n.get("items") or () if i.get("number") is not None] for name, n in shown.items()}
    for name, n in shown.items():
        for key in keys[name]:
            sets.join(f"session:{name}", key)
    for name, n in shown.items():
        owner = shown.get(n.get("parent") or "")
        if owner is not None and not owner.get("maintainer") and (not keys[name] or not any(k in items for k in keys[name])):
            sets.join(f"session:{name}", f"session:{n['parent']}")
    groups: dict[str, dict] = {}
    for key, item in items.items():
        groups.setdefault(sets.find(key), {"items": [], "sessions": []})["items"].append(item)
    for name in sorted(shown, key=lambda k: (shown[k].get("started") or 0, k)):
        groups.setdefault(sets.find(f"session:{name}"), {"items": [], "sessions": []})["sessions"].append(name)
    pieces, loose = [], []
    for g in groups.values():
        rows = sorted(g["items"], key=lambda i: (i["kind"] != "issue", i["updated"] or ""))
        g["items"] = rows
        lone = not g["sessions"] and len(rows) == 1
        if lone and not rows[0].get("ready"):
            loose.append(rows[0])
            continue
        pieces.append(_piece(g, shown))
    order = {NEEDS: 0, WORKED: 1, NOBODY: 2}
    pieces.sort(key=lambda p: p["updated"] or "", reverse=True)
    pieces.sort(key=lambda p: (order[p["group"]], not p["asks"]))
    loose.sort(key=lambda i: i["updated"] or "", reverse=True)
    return {"pieces": pieces, "loose": loose[:MAX_LOOSE], "loose_total": len(loose), "bumps": bumps}


def _piece(g: dict, nodes: dict[str, dict]) -> dict:
    rows, names = g["items"], g["sessions"]
    mine = [nodes[n] for n in names]
    asks = [n["name"] for n in mine if n.get("live") == "waits" or n.get("cards")]
    busy = any(n.get("live") in ("working", "waits") for n in mine)
    ready = [i["ref"] for i in rows if i.get("ready")]
    group = NEEDS if asks or (ready and not busy) else WORKED if any(n.get("live") in ("working", "idle") for n in mine) else NOBODY
    # a session's own title names a piece only when no item does: an item's title is what GitHub shows too
    head = next((i for i in rows if i["kind"] == "issue"), rows[0] if rows else None)
    lead = next((n for n in mine if n.get("parent") not in names), mine[0] if mine else None)
    covered = next((i for n in mine for i in n.get("items") or () if i.get("title")), None)
    title = head["title"] if head else (covered or {}).get("title") or (lead or {}).get("title") or (lead or {}).get("name") or ""
    started = max((n.get("started") or 0 for n in mine), default=0)
    return {"id": rows[0]["ref"] if rows else f"session:{lead['name']}", "title": title, "items": rows, "sessions": names, "lead": lead["name"] if lead else None,
            "asks": asks, "ready": ready, "group": group, "goals": list(dict.fromkeys(i["goal"] for i in rows if i["goal"])),
            "updated": max((i["updated"] or "" for i in rows), default="") or (None if not started else _stamp(started))}


def _stamp(at: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))

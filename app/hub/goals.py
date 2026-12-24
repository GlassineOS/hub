# SPDX-License-Identifier: GPL-2.0-or-later
"""A goal of the roadmap: an issue whose text says when it's done and which steps lead there.

Both live in the issue's own body, under "## Done when" and "## Plan", as Markdown a person or a session can read and
edit anywhere. This module only reads and rewrites those two sections; every other line of a body stays as it is. A goal
with no plan gets its steps from the issues that belong to it, marked as derived until someone saves them.

    ## Plan

    When: next. After: hub#2.

    1. Kernel link on its own: epd#6
    2. [x] Ask the vendor
    3. Values from the device's settings (after 1, 2)
"""
from __future__ import annotations

import re

from . import mergequeue

WHENS = ("now", "next", "later")
MAX_STEPS = 40
MAX_DONE = 30
MAX_LINE = 300
_HEAD = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t#]*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_BULLET = re.compile(r"^[ \t]{0,3}[-*+][ \t]+(?:\[([ xX])\][ \t]+)?(\S.*)$")
_REF = r"\.?[A-Za-z0-9_][A-Za-z0-9._-]{0,99}#[1-9][0-9]{0,9}"
_STEP = re.compile(rf"^[ \t]{{0,3}}[0-9]{{1,3}}[.)][ \t]+(?:\[([ xX])\][ \t]+)?(\S.*?)(?:[ \t]+\(after ([0-9, ]+)\))?(?::[ \t]+({_REF}(?:,[ \t]*{_REF})*))?[ \t]*$")
# Only when nothing but the end of the sentence follows: "When: next summer" is somebody's prose.
_WHEN = re.compile(r"\bWhen:[ \t]*(now|next|later)[ \t]*(?:[.,;]|$)", re.I | re.M)
_AFTER = re.compile(rf"\bAfter:[ \t]*({_REF}(?:,[ \t]*{_REF})*)[ \t]*(?:[.,;]|$)", re.M)
REF = re.compile(_REF)


class GoalError(ValueError):
    pass


def _sections(body: str) -> list[tuple[str | None, int, int]]:
    """(heading in lower case, first line, line after the last) of a body; the part before any heading has none."""
    out, name, start, fence = [], None, 0, None
    lines = body.split("\n")
    for i, line in enumerate(lines):
        mark = _FENCE.match(line)
        if fence:
            if mark and mark[1][0] == fence[0] and len(mark[1]) >= len(fence):
                fence = None
            continue
        if mark:
            fence = mark[1]
            continue
        head = _HEAD.match(line.rstrip("\r"))
        if head:
            out.append((name, start, i))
            name, start = head[1].strip().lower().rstrip(":"), i
    return [*out, (name, start, len(lines))]


def _find(body: str, name: str) -> tuple[int, int] | None:
    return next(((a, b) for n, a, b in _sections(body) if n == name), None)


def _split(lines: list[str], pattern: re.Pattern) -> tuple[list[str], list[dict], list[str]]:
    """A section as what stands before its list, the items, each with the lines that go on with it, and the rest. Every line is in one
    of the three, so a section can be written again without losing what isn't understood here."""
    head, items, foot = [], [], []
    into, fence, blank = head, None, True
    for line in lines:
        line = line.rstrip("\r")
        mark = _FENCE.match(line.lstrip() if items else line)
        if fence:
            into.append(line)
            if mark and mark[1][0] == fence[0] and len(mark[1]) >= len(fence):
                fence = None
            continue
        m = None if mark else pattern.match(line)
        if m:
            items.append({"m": m, "line": line, "more": []})
            into, blank = items[-1]["more"], False
            continue
        if items and into is not foot and line.strip() and line[:1] not in " \t" and (blank or mark):
            into = foot  # words of their own after the list, not the item's
        into.append(line)
        blank = not line.strip()
        if mark:
            fence = mark[1]
    return head, items, foot


def _trim(lines: list[str]) -> list[str]:
    while lines and not lines[0].strip():
        lines = lines[1:]
    while lines and not lines[-1].strip():
        lines = lines[:-1]
    return lines


def _sign(item: dict) -> dict:
    """A sign that it's done. Lines that go on with it are part of its words, unless one is code: then they stay lines."""
    more = _trim(item["more"])
    code = any(_FENCE.match(x.lstrip()) for x in more)
    words = " ".join([item["m"][2].strip(), *([] if code else [x.strip() for x in more if x.strip()])])
    return {"text": words, "met": (item["m"][1] or " ") in "xX", "more": more if code else []}


def read(body: str | None) -> dict:
    """What the body says about the goal: why, done, when, after and steps."""
    body = (body or "").replace("\r\n", "\n")
    lines = body.split("\n")
    first = _sections(body)[0]
    paragraphs = [p for p in re.split(r"\n\s*\n", "\n".join(lines[first[1]:first[2]]).strip()) if p.strip()]
    why = next((" ".join(p.split()) for p in paragraphs if not re.match(r"\s*(Part of\b|[-*+] |\||```|~~~|!\[|<)", p)), "")
    done = []
    if at := _find(body, "done when"):
        done = [{k: x[k] for k in ("text", "met")} for x in map(_sign, _split(lines[at[0] + 1:at[1]], _BULLET)[1])]
    when, after, steps, planned = None, [], [], False
    if at := _find(body, "plan"):
        head, items, foot = _split(lines[at[0] + 1:at[1]], _STEP)
        rows = [x["m"] for x in items]
        planned = bool(rows)
        told = "\n".join([*head, *foot])
        when = m[1].lower() if (m := _WHEN.search(told)) else None
        after = REF.findall(m[1]) if (m := _AFTER.search(told)) else []
        for i, m in enumerate(rows, 1):
            before = sorted({int(x) for x in re.findall(r"[0-9]+", m[3] or "")} - {i})
            steps.append({"title": m[2].strip(), "ticked": (m[1] or " ") in "xX", "after": [n for n in before if 1 <= n <= len(rows)],
                          "parts": REF.findall(m[4] or "")})
    return {"why": why, "done": done, "when": when, "after": after, "steps": steps, "planned": planned or when is not None or bool(after)}


def _line(value, what: str) -> str:
    text = " ".join(value.split()) if isinstance(value, str) else ""
    if not text or len(text) > MAX_LINE:
        raise GoalError(f"{what} is one line of 1 to {MAX_LINE} characters")
    return text


def _refs(values, what: str) -> list[str]:
    if not isinstance(values, list) or any(not (isinstance(v, str) and REF.fullmatch(v)) for v in values):
        raise GoalError(f"{what} are references such as epd#6")
    return list(dict.fromkeys(values))


def checked(plan: dict) -> dict:
    """What a page sent as a plan, or a GoalError that says what's wrong with it."""
    if not isinstance(plan, dict):
        raise GoalError("a plan is an object")
    done, steps, when = plan.get("done", []), plan.get("steps", []), plan.get("when")
    if when not in (None, *WHENS):
        raise GoalError("when is now, next or later")
    if not isinstance(done, list) or len(done) > MAX_DONE or not isinstance(steps, list) or len(steps) > MAX_STEPS:
        raise GoalError(f"a goal has at most {MAX_DONE} signs and {MAX_STEPS} steps")
    if any(not isinstance(x, dict) for x in [*done, *steps]):
        raise GoalError("a sign or a step is an object")
    out = []
    for i, s in enumerate(steps, 1):
        after = s.get("after") or []
        if not isinstance(after, list) or any(isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= len(steps) or n == i for n in after):
            raise GoalError(f"step {i} comes after steps by their number")
        file = s.get("file")
        if file is not None and not (isinstance(file, str) and re.fullmatch(r"\.?[A-Za-z0-9_][A-Za-z0-9._-]{0,99}", file)):
            raise GoalError(f"step {i} names a repository to file its issue in")
        title = _line(s.get("title"), f"the title of step {i}")
        out.append({"title": title, "ticked": s.get("ticked") is True, "after": sorted(set(after)), "parts": _refs(s.get("parts") or [], f"the parts of step {i}"),
                    "file": file, "words": s["words"].strip()[:2000] if isinstance(s.get("words"), str) else ""})
    seen: dict[int, int] = {}

    def loops(n: int) -> bool:
        if seen.get(n) == 1:
            return True
        if seen.get(n) == 2:
            return False
        seen[n] = 1
        found = any(loops(a) for a in out[n - 1]["after"])
        seen[n] = 2
        return found
    if any(loops(n) for n in range(1, len(out) + 1)):
        raise GoalError("two steps come after each other")
    return {"done": [{"text": _line(d.get("text"), "a sign that it's done"), "met": d.get("met") is True} for d in done],
            "when": when, "after": _refs(plan.get("after") or [], "what the goal comes after"), "steps": out}


def _step_line(i: int, s: dict) -> str:
    # a title that would read back as an order or as parts keeps its words, not their meaning
    title = re.sub(r"\(after (?=[0-9, ]+\)$)", "(following ", s["title"])
    if re.search(rf": *{_REF}(?:, *{_REF})*$", title):
        title += "."
    after = f" (after {', '.join(map(str, s['after']))})" if s["after"] else ""
    tick = "[x] " if s["ticked"] else ""
    return f"{i}. {tick}{title}{after}{': ' + ', '.join(s['parts']) if s['parts'] else ''}"


def _replaced(body: str, name: str, heading: str, lines: list[str]) -> str:
    at = _find(body, name)
    rows = body.split("\n")
    if at is None:
        if not lines:
            return body
        return "\n".join([*body.rstrip().split("\n"), "", f"## {heading}", "", *lines, ""]).lstrip("\n")
    if not lines:
        return "\n".join([*rows[:at[0]], *rows[at[1]:]])
    tail = rows[at[1]:]
    return "\n".join([*rows[:at[0]], rows[at[0]].rstrip("\r"), "", *lines, *([""] if tail else []), *tail])


def _untold(lines: list[str]) -> list[str]:
    """Lines without their When and After, which are written anew. A line that said nothing else goes."""
    out = []
    for line in lines:
        rest = _AFTER.sub("", _WHEN.sub("", line))
        if rest == line or rest.strip():
            out.append(line if rest == line else " ".join(rest.split()))
    return _trim(out)


def _keep(old: list[dict], new: list[str]) -> tuple[dict[int, dict], list[str]]:
    """Which old item each new one is: by its words, else by its place. And the lines of old items that could be any of the new
    ones, which then stay under the list. An item that was taken away takes its lines with it."""
    found, left = {}, list(range(len(old)))
    for n, title in enumerate(new):
        if (k := next((k for k in left if old[k]["title"] == title), None)) is not None:
            found[n] = old[k]
            left.remove(k)
    for n in range(len(new)):
        if n not in found and n in left and len(new) == len(old):
            found[n] = old[n]
            left.remove(n)
    unsure = len(found) < len(new)
    return found, [x for k in left if unsure for x in old[k]["more"]]


def _block(*parts: list[str]) -> list[str]:
    out: list[str] = []
    for part in parts:
        if part:
            out += [*([""] if out else []), *part]
    return out


def written(body: str | None, plan: dict) -> str:
    """The body with its two sections as `plan` (from `checked`) has them. A section that says the same already isn't touched. In one
    that changes, what isn't a sign, a step or their order stays: words before and after the list, and the lines under an item."""
    body = (body or "").replace("\r\n", "\n")
    now = read(body)

    def inside(name: str, pattern: re.Pattern):
        at = _find(body, name)
        return _split(body.split("\n")[at[0] + 1:at[1]], pattern) if at else ([], [], [])

    if plan["done"] != now["done"]:
        head, items, foot = inside("done when", _BULLET)
        old = [{"title": x["text"], "more": x["more"]} for x in map(_sign, items)]
        kept, loose = _keep(old, [d["text"] for d in plan["done"]])
        rows = [x for n, d in enumerate(plan["done"]) for x in (f"- [{'x' if d['met'] else ' '}] {d['text']}", *kept.get(n, {"more": []})["more"])]
        body = _replaced(body, "done when", "Done when", _block(_trim(head), rows, _trim(loose), _trim(foot)))
    steps = [{k: s[k] for k in ("title", "ticked", "after", "parts")} for s in plan["steps"]]
    if (steps, plan["when"], plan["after"]) != (now["steps"], now["when"], now["after"]):
        said = " ".join([*([f"When: {plan['when']}."] if plan["when"] else []), *([f"After: {', '.join(plan['after'])}."] if plan["after"] else [])])
        head, items, foot = inside("plan", _STEP)
        old = [{"title": s["title"], "more": _trim(x["more"])} for s, x in zip(now["steps"], items)]
        kept, loose = _keep(old, [s["title"] for s in steps])
        rows = [x for n, s in enumerate(steps) for x in (_step_line(n + 1, s), *kept.get(n, {"more": []})["more"])]
        body = _replaced(body, "plan", "Plan", _block([said] if said else [], _untold(head), rows, _trim(loose), _untold(foot)))
    return body


def _part(kind: str, row: dict) -> dict:
    state = str(row.get("state") or "").upper()
    words = {"MERGED": "merged", "CLOSED": "closed"}.get(state) or ("draft" if row.get("isDraft") else "checks fail" if row.get("checks") == "failing" else "open")
    return {"ref": f"{row['repo']}#{row['number']}", "kind": kind, "state": words, "title": row.get("title") or "", "url": row.get("url"),
            "done": state in ("MERGED", "CLOSED") and not (kind == "pr" and state == "CLOSED") and row.get("stateReason") != "NOT_PLANNED"}


class Index:
    """The store's issues and pull requests by reference, and which belong to which goal. Built once for a read."""

    def __init__(self, issues: list[dict], prs: list[dict], part_of):
        self.rows = {f"{r['repo']}#{r['number']}".lower(): _part(kind, r) for kind, rows in (("issue", issues), ("pr", prs)) for r in rows}
        self.of: dict[str, list[str]] = {}
        self.fixing: dict[str, list[str]] = {}  # issue -> the pull requests that say they fix it
        for kind, rows in (("issue", issues), ("pr", prs)):
            for r in rows:
                me = f"{r['repo']}#{r['number']}".lower()
                if goal := part_of(r.get("body"), r["repo"]):
                    self.of.setdefault(goal.lower(), []).append(me)
                if kind == "pr" and r.get("state") != "CLOSED":
                    for repo, number in mergequeue.says_it_fixes(r.get("body"), r["repo"]):
                        self.fixing.setdefault(f"{repo}#{number}", []).append(me)

    def part(self, ref: str) -> dict:
        return self.rows.get(ref.lower()) or {"ref": ref, "kind": None, "state": "not seen", "title": "", "url": None, "done": False}

    def belonging(self, ref: str, subs: list[str]) -> list[str]:
        return list(dict.fromkeys([*(s.lower() for s in subs), *self.of.get(ref.lower(), ())]))


def goal(row: dict, index: Index, subs: list[str] = ()) -> dict:
    """One goal for the page: its text's own plan, or steps derived from what belongs to it."""
    said = read(row.get("body"))
    ref = f"{row['repo']}#{row['number']}"
    belongs = index.belonging(ref, list(subs))
    if said["steps"]:
        steps = [{**s, "parts": [index.part(p) for p in s["parts"]]} for s in said["steps"]]
        named = {p.lower() for s in said["steps"] for p in s["parts"]}
        # what belongs to the goal and no step names: shown as steps of their own, so nothing gets lost
        extra = [b for b in belongs if b not in named]
    else:
        steps, extra = [], belongs
    extra.sort(key=lambda b: (not index.part(b)["done"], b.split("#")[0], int(b.split("#")[1])))  # what's done first, then by number
    taken = {pr for b in extra for pr in index.fixing.get(b, ())}
    for b in extra:
        if b in taken:
            continue
        parts = [index.part(b), *(index.part(pr) for pr in index.fixing.get(b, ()))]
        steps.append({"title": parts[0]["title"] or b, "ticked": False, "after": [], "parts": parts, "derived": True})
    for s in steps:
        s["done"] = s["ticked"] or (bool(s["parts"]) and all(p["done"] for p in s["parts"]))
        s["moving"] = not s["done"] and any(p["kind"] == "pr" and not p["done"] and p["state"] != "closed" for p in s["parts"])
    return {"ref": ref, "repo": row["repo"], "number": row["number"], "title": row.get("title") or "", "url": row.get("url"), "closed": row.get("state") == "CLOSED",
            "why": said["why"], "done": said["done"], "when": said["when"], "after": said["after"], "planned": said["planned"], "steps": steps}

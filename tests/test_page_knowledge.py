# SPDX-License-Identifier: GPL-2.0-or-later
"""The Knowledge page: its pure functions in node, the docs pages it lists, and its notes routes."""
import asyncio
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from hub import knowledge  # noqa: E402
from hub.github import BadRequest  # noqa: E402

PAGE = Path(__file__).resolve().parents[1] / "app" / "hub" / "static" / "page" / "knowledge.js"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node isn't installed")


def function(name: str) -> str:
    text = PAGE.read_text()
    start = re.search(rf"^export function {name}\(.*$", text, re.M)
    assert start, f"no top-level function {name} in knowledge.js"
    line = start.group(0)
    if line.endswith("}"):
        return line.removeprefix("export ")
    return text[start.start():].split("\n}\n")[0].removeprefix("export ") + "\n}"


def run(names, body, extra=""):
    script = extra + "\n".join(function(n) for n in names) + f"\nconsole.log(JSON.stringify((() => {{ {body} }})()));"
    return json.loads(subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout)


@needs_node
def test_provenance_is_said_in_the_tools_words_and_a_gone_note_says_why():
    got = run(["claimHow", "foundHow"], """return [claimHow({state:"current",kind:"user"})[1], claimHow({state:"open",kind:"guess"})[1],
        claimHow({state:"retracted",kind:"seen"})[1], claimHow({state:"log",kind:null})[1], foundHow("something new")[1]];""")
    assert got == ["You decided", "Guess", "Retracted", "Log line", "No status"]


@needs_node
def test_a_topic_and_a_docs_page_go_together_only_when_one_name_is_clearly_the_same():
    slug = next(l for l in PAGE.read_text().splitlines() if l.startswith("const slug")) + "\n"
    got = run(["matchTopics"], """const pages = [{url:"architecture/boot-flow/", title:"Boot flow"}, {url:"decisions/0006-data-encryption/", title:"0006: Data encryption"},
        {url:"guides/storage/", title:"Storage"}, {url:"devices/storage/", title:"Storage"}];
      return matchTopics([{topic:"boot/boot-flow",name:"boot-flow"},{topic:"a/data-encryption",name:"data-encryption"},{topic:"a/storage",name:"storage"},{topic:"b/other",name:"other"}], pages);""", slug)
    assert got == {"boot/boot-flow": "architecture/boot-flow/", "a/data-encryption": "decisions/0006-data-encryption/"}


@needs_node
def test_the_command_to_copy_quotes_what_it_must():
    got = run(["shellWord", "writeCommand"], """return writeCommand("a/b", {kind:"seen", value:"base=b1, cmd=x", text:"it's on", section:"Open", rests:[]});""")
    assert got == "tools/notes set a/b 'it'\\''s on' --seen 'base=b1, cmd=x' --open"


@needs_node
def test_a_guess_is_not_filed_as_known_and_a_seen_note_needs_its_evidence():
    note = 'const n = (o) => ({words:"w", topic:"a/b", under:"known", how:"user", base:"", cmd:"", rests:[], ...o});'
    got = run(["addProblem"], note + """return [addProblem(n({how:"guess"})).bad !== undefined, addProblem(n({how:"seen", base:"b"})).need !== undefined,
        addProblem(n({how:"inferred"})).need !== undefined, addProblem(n({topic:"a"})).need !== undefined, addProblem(n({}))];""")
    assert got == [True, True, True, True, {}]


@needs_node
def test_matched_words_are_marked_as_text_not_html():
    got = run(["markParts"], """return markParts("Panel <b> panel", "panel a(b");""")
    assert got == [["Panel", True], [" <b> ", False], ["panel", True]]


@needs_node
def test_a_pinned_note_carries_the_mark_hubd_refuses_for_a_session_that_can_post():
    from hubd.agents import NOTE_PIN
    const = next(l for l in PAGE.read_text().splitlines() if l.startswith("const NOTE_PIN")) + "\n"
    got = run(["notePin", "hasNote"], """const p = notePin("a/b", "c1", "w".repeat(2000)); return [p, hasNote([p]), hasNote([{kind:"docs",label:"x"}])];""", const)
    assert got[0]["label"].startswith(NOTE_PIN) and len(got[0]["label"]) == 1000 and got[1:] == [True, False]


def test_search_words_never_go_into_an_address():
    for call in re.findall(r"hash\([^;]*", PAGE.read_text()):
        assert not re.search(r"\bq\b\s*[:,}]", call.replace('q: ""', "")), call


class Docs:
    async def chunks(self):
        rows = [{"url": "guides/a/", "title": "A", "heading": "A", "text": "one, verified 2026-01-02"},
                {"url": "guides/a/#b", "title": "A", "heading": "B", "text": "two, verified 2026-03-04"},
                {"url": "guides/a/#b", "title": "A", "heading": "B", "text": "three"},
                {"url": "devices/x/", "title": "X", "heading": "X", "text": "nothing"}]
        return "c0ffee", [(r, "https://docs.example/" + r["url"]) for r in rows]


def test_the_docs_pages_are_grouped_as_the_site_groups_them_with_the_newest_date_the_text_gives():
    got = asyncio.run(knowledge.pages(Docs()))
    assert [(p["group"], p["url"], p["sections"], p["verified"]) for p in got["pages"]] == [
        ("Devices", "devices/x/", 1, None), ("Guides", "guides/a/", 2, "2026-03-04")]


def test_one_pages_sections_join_their_parts_and_an_unknown_page_is_refused():
    got = asyncio.run(knowledge.page(Docs(), "guides/a/"))
    assert got["link"] == "https://docs.example/guides/a/" and got["sections"][1] == {
        "heading": "B", "link": "https://docs.example/guides/a/#b", "text": "two, verified 2026-03-04\nthree", "verified": "2026-03-04"}
    for url in ("guides/none/", "", None, "x" * 600):
        with pytest.raises(BadRequest):
            asyncio.run(knowledge.page(Docs(), url))


def test_the_notes_routes_pass_to_hubd_behind_the_login():
    from starlette.testclient import TestClient

    from hub import web
    from test_app import FakeDocs

    calls = []

    class Hubd:
        async def call(self, **req):
            calls.append(req)
            return {"ok": True, "here": True, "says": None, "topics": [], "cut": False, "topic": "a/b", "claims": [], "unread": [], "said": "done"}

    client = TestClient(web.build(Hubd(), None, FakeDocs(), secure_cookie=False, allowed_hosts={"testserver"}))
    for method, path in (("get", "/api/notes/topics"), ("post", "/api/notes/topic"), ("post", "/api/notes/write")):
        assert getattr(client, method)(path, **({"json": {}} if method == "post" else {})).status_code == 401
    assert not calls

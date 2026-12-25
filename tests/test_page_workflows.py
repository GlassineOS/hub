# SPDX-License-Identifier: GPL-2.0-or-later
"""The workflow pages' own logic, run in node over the real definitions: the browser reads a workflow as hubd does, and each
change to the text is the change that was meant, with every other byte as it was."""
import copy
import difflib
import json
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from hubd import machine, machinestore

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "app" / "hub" / "static" / "page"
FILES = sorted((ROOT / "agents" / "workflows").glob("*.toml"))
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node isn't installed")


def node(body: str, data) -> object:
    script = "".join(f'import * as {name} from "{(PAGE / f"flow{name}.js").as_uri()}";\n' for name in ("toml", "def", "edit"))
    script += f'import fs from "node:fs";\nconst data = JSON.parse(fs.readFileSync(0, "utf8"));\nconsole.log(JSON.stringify((() => {{ {body} }})()));'
    out = subprocess.run([NODE, "--input-type=module", "-e", script], input=json.dumps(data), capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


TEXTS = {f.stem: f.read_text() for f in FILES}


def test_the_page_reads_every_workflow_as_python_does():
    got = node("return Object.fromEntries(Object.entries(data).map(([n, t]) => [n, toml.parse(t).data]));", TEXTS)
    assert got == {n: tomllib.loads(t) for n, t in TEXTS.items()}


def test_values_the_page_writes_read_back():
    values = ["plain", "", 'a "quote"', "back\\slash", "two\nlines", "ends with quote'", "three ''' quotes\nand a line", "tab\there", "uni é ✓",
              'multi\n"""\nquotes', True, False, 3, -4, ["a", "b"], ["x" * 60, "y" * 60, "z"], {"status": ["done", "blocked"], "summary": "text-list"}, {}, []]
    olds = ["", "''", "'''\nx'''", '"""x"""', '["a",\n "b"]']
    got = node("return data.values.map((v) => data.olds.map((o) => (typeof v === 'object' && Array.isArray(v) && o.includes('\\n') ? toml.writeValue(v, o) : toml.writeValue(v, typeof v === 'string' && !o.startsWith('[') ? o : ''))));",
               {"values": values, "olds": olds})
    for value, written in zip(values, got):
        for text in written:
            assert tomllib.loads("x = " + text)["x"] == value, (value, text)


def outside(before: str, after: str) -> tuple[list[str], list[str]]:
    """The lines a change took and put."""
    a, b = before.splitlines(), after.splitlines()
    taken, put = [], []
    for tag, i, j, k, m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "equal":
            taken += a[i:j]
            put += b[k:m]
    return taken, put


def every_row() -> list[dict]:
    """Each row of each file with what it holds, as tomllib sees it."""
    rows = []
    for name, text in TEXTS.items():
        d = tomllib.loads(text)
        for i, s in enumerate(d.get("start", [])):
            rows.append({"name": name, "row": f"start:{i}", "path": ["start", i], "values": s})
        for sid, s in d["state"].items():
            rows.append({"name": name, "row": f"state:{sid}", "path": ["state", sid], "values": {k: v for k, v in s.items() if k not in ("grant", "exit", "manages")}})
            if "grant" in s:
                rows.append({"name": name, "row": f"grant:{sid}", "path": ["state", sid, "grant"], "values": s["grant"]})
            for key, kind in (("exit", "exit"), ("manages", "ses")):
                for i, x in enumerate(s.get(key, [])):
                    rows.append({"name": name, "row": f"{kind}:{sid}:{i}", "path": ["state", sid, key, i], "values": x})
    return rows


def at(d, path):
    for p in path:
        d = d[p]
    return d


def changed(value):
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return value + 1
    if isinstance(value, str):
        return value + " more"
    if isinstance(value, list):
        return [*value, "added_item"]
    return {**value, "extra": ["yes", "no"]}


def test_setting_a_field_changes_that_field_and_nothing_else():
    jobs = [{"name": r["name"], "row": r["row"], "path": r["path"], "key": k, "value": changed(v)} for r in every_row() for k, v in r["values"].items()]
    got = node("""return data.jobs.map((j) => { try { return edit.setField(data.texts[j.name], j.row, j.key, j.value).text; } catch (e) { return { error: e.message }; } });""",
               {"texts": TEXTS, "jobs": jobs})
    refused = []
    for job, out in zip(jobs, got):
        if isinstance(out, dict):
            refused.append((job["name"], job["row"], job["key"], out["error"]))
            continue
        want = copy.deepcopy(tomllib.loads(TEXTS[job["name"]]))
        at(want, job["path"])[job["key"]] = job["value"]
        assert tomllib.loads(out) == want, job
        taken, put = outside(TEXTS[job["name"]], out)
        assert not [line for line in taken if line.startswith("#")], (job, taken)
    # a list with comments inside it isn't rewritten: the page says so and offers the TOML
    assert all("comments" in r[3] for r in refused), refused
    assert len(refused) < 5 and len(jobs) > 700


def test_setting_a_field_to_what_it_is_leaves_every_byte():
    jobs = [{"name": r["name"], "row": r["row"], "key": k, "value": v} for r in every_row() for k, v in r["values"].items() if v not in ("", [])]
    got = node("return data.jobs.filter((j) => edit.setField(data.texts[j.name], j.row, j.key, j.value).text !== data.texts[j.name]);", {"texts": TEXTS, "jobs": jobs})
    assert got == []


def test_adding_and_removing_a_key_round_trips():
    jobs = [{"name": r["name"], "row": r["row"], "path": r["path"], "key": k, "value": v} for r in every_row()
            for k, v in (("approve", "me"), ("max", 3), ("summary", "words"), ("context", "fresh"), ("access", "locked"))
            if k not in r["values"] and r["row"].split(":")[0] == {"approve": "exit", "max": "ses", "summary": "start", "context": "state", "access": "grant"}[k]]
    got = node("""return data.jobs.map((j) => { const one = edit.setField(data.texts[j.name], j.row, j.key, j.value).text; return [one, edit.setField(one, j.row, j.key, "").text]; });""",
               {"texts": TEXTS, "jobs": jobs})
    for job, (added, gone) in zip(jobs, got):
        want = copy.deepcopy(tomllib.loads(TEXTS[job["name"]]))
        at(want, job["path"])[job["key"]] = job["value"]
        assert tomllib.loads(added) == want, job
        assert outside(TEXTS[job["name"]], added) == ([], [f'{job["key"]} = ' + ('3' if job["value"] == 3 else f'"{job["value"]}"')]), job
        assert gone == TEXTS[job["name"]], job


def test_deleting_copying_and_disabling_a_row():
    jobs = [r for r in every_row() if r["row"].split(":")[0] in ("start", "exit", "ses", "state")]
    got = node("""return data.jobs.map((j) => {
      const text = data.texts[j.name];
      const off = edit.toggle(text, j.row).text, on = edit.toggle(off, j.row).text;
      return { gone: edit.remove(text, j.row).text, two: edit.duplicate(text, j.row).text, off, back: on === text };
    });""", {"texts": TEXTS, "jobs": jobs})
    for job, out in zip(jobs, got):
        base = tomllib.loads(TEXTS[job["name"]])
        label = (job["name"], job["row"])
        assert out["back"], label
        gone, off, two = tomllib.loads(out["gone"]), tomllib.loads(out["off"]), tomllib.loads(out["two"])
        want = copy.deepcopy(base)
        parent, last = at(want, job["path"][:-1]), job["path"][-1]
        del parent[last]
        for d in (gone, off):
            trimmed = copy.deepcopy(want)
            # an emptied list has no tables left to say so
            if len(job["path"]) == 4 and not trimmed["state"][job["path"][1]][job["path"][2]]:
                del trimmed["state"][job["path"][1]][job["path"][2]]
            if job["path"][0] == "start" and not trimmed["start"]:
                del trimmed["start"]
            if not trimmed["state"]:
                del trimmed["state"]
            assert d == trimmed, label
        _taken, put = outside(TEXTS[job["name"]], out["gone"])
        assert put == [] or all(not line.strip() for line in put), (label, put)
        if len(job["path"]) == 4:
            assert len(two["state"][job["path"][1]][job["path"][2]]) == len(base["state"][job["path"][1]][job["path"][2]]) + 1, label
        elif job["path"][0] == "state":
            assert len(two["state"]) == len(base["state"]) + 1, label
        else:
            assert len(two["start"]) == len(base["start"]) + 1, label


def test_reordering_keeps_every_row_and_its_words():
    jobs = [r for r in every_row() if r["row"].split(":")[0] in ("start", "exit", "ses")]
    got = node("return data.jobs.map((j) => { const t = data.texts[j.name], m = def.load(t); if (!edit.canMove(m, j.row, 1)) return null; const one = edit.move(t, j.row, 1); return [one.text, one.sel, edit.move(one.text, one.sel, -1).text]; });",
               {"texts": TEXTS, "jobs": jobs})
    moved = 0
    for job, out in zip(jobs, got):
        if out is None:
            continue
        moved += 1
        text, sel, back = out
        want = tomllib.loads(TEXTS[job["name"]])
        items, i = at(want, job["path"][:-1]), job["path"][-1]
        items[i], items[i + 1] = items[i + 1], items[i]
        assert tomllib.loads(text) == want, job
        assert sorted(text.splitlines()) == sorted(TEXTS[job["name"]].splitlines()), job
        assert back == TEXTS[job["name"]], job
    assert moved > 20


def test_adding_rows():
    got = node("""const out = {};
      for (const [n, t] of Object.entries(data)) { const s = def.load(t).states.at(-1).id;
        out[n] = [edit.addStart(t).text, edit.addState(t).text, edit.addExit(t, s, s).text, edit.addSession(t, s, "engineer", "engineer").text]; }
      return out;""", TEXTS)
    for name, (start, state, exit_, ses) in got.items():
        base = tomllib.loads(TEXTS[name])
        last = list(base["state"])[-1]
        for out in (start, state, exit_, ses):
            assert outside(TEXTS[name], out)[0] == [], name
        assert len(tomllib.loads(start)["start"]) == len(base.get("start", [])) + 1
        assert len(tomllib.loads(state)["state"]) == len(base["state"]) + 1
        assert tomllib.loads(exit_)["state"][last]["exit"][-1] == {"to": last, "decided_by": "hand"}
        assert tomllib.loads(ses)["state"][last]["manages"][-1]["persona"] == "engineer"


def test_renaming_a_state_and_a_session_takes_what_names_them_along():
    text = TEXTS["implementor"]
    out = node("""const a = edit.renameState(data, "fix", "repair").text;
      const i = def.load(a).byId.get("implement").manages.findIndex((x) => x.obj.name === "engineer");
      return edit.renameSession(a, `ses:implement:${i}`, "builder").text;""", text)
    d = machine.parse(out)
    assert not [f for f in machine.check(d) if f.kind == "problem"]
    requires = json.dumps([e.requires for s in d.states.values() for e in s.exits])
    assert "rounds.repair" in requires and "rounds.fix" not in requires and "managed.builder.status" in requires
    # fix (now repair) runs its own engineer, so what its exits say about it stays
    assert "managed.engineer." in json.dumps([e.requires for e in d.states["repair"].exits])
    assert "managed.engineer." not in json.dumps([e.requires for e in d.states["implement"].exits])
    assert "repair" in d.states and "fix" not in d.states and all(e.to != "fix" for s in d.states.values() for e in s.exits)


def test_a_change_is_counted_and_taken_back_row_by_row():
    text = TEXTS["implementor"]
    got = node("""const base = data;
      let cur = edit.setField(base, "exit:review:2", "move", "on-request").text;
      cur = edit.addExit(cur, "review", "escalated").text;
      cur = edit.remove(cur, "ses:implement:1").text;
      cur = edit.move(cur, "exit:qa:0", 1).text;
      const list = def.changes(def.load(base), def.load(cur));
      let back = cur;
      for (let c; (c = def.changes(def.load(base), def.load(back))[0]); ) back = def.revertUnit(def.load(back), def.load(base), c.key);
      return { words: list.map((c) => c.word), back };""", text)
    assert sorted(got["words"]) == ["Added", "Changed", "Moved", "Removed"]
    assert tomllib.loads(got["back"]) == tomllib.loads(text)


def test_what_a_deletion_leaves_broken_is_said_and_repaired():
    got = node("""const t = edit.remove(data, "ses:review:0").text, m = def.load(t), list = def.notices(m);
      let out = t;
      for (const n of list) out = edit.applyFix(out, n.fix).text;
      return { said: list.map((n) => n.label), left: def.notices(def.load(out)), out };""", TEXTS["implementor"])
    assert got["said"] == ["Clean them up"] and got["left"] == []
    assert not [f for f in machine.check(machine.parse(got["out"])) if f.kind == "problem"]


def test_the_words_of_conditions():
    got = node("""return data.map((r) => def.terms(r).map(def.say).join(" or "));""",
               ["pr.open", "not started.design-spike", "managed.reviewer.verdict == fail or pr.checks == fail", "rounds.fix >= 3"])
    assert got == ["The pull request is open", "design-spike wasn’t started", "reviewer returned verdict fail or The checks fail", "Rounds of fix reached 3"]
    held = node("""return def.terms("pr.checks == pass or not pr.open or rounds.fix < 3").map((t) => def.holds(t, { "pr.open": false, "rounds.fix": 3 }));""", None)
    assert held == [None, True, False]


# ---- hubd's part: what the page needs beyond the editor's ops ----

def test_hubd_tells_the_page_the_choices_the_shapes_the_authors_and_the_runs(tmp_path, monkeypatch):
    import asyncio

    from hubd import agents as agents_module, auth
    from hubd.agents import Agents, Library
    from hubd.decisions import Decisions
    from hubd.server import Hubd

    monkeypatch.setattr(agents_module, "SANDBOX_TOOLS", ())
    claude = tmp_path / "claude"
    claude.write_text("#!/bin/sh\n")
    claude.chmod(0o755)
    a = Agents(Library(ROOT / "agents"), None, tmp_path / "state", claude=str(claude), mcp_url="u", agent_token="t", workspace=tmp_path / "ws")
    sessions = auth.Sessions()
    hub = Hubd(None, None, sessions, "general-token", agents=a, decision_store=Decisions(tmp_path / "decisions"))
    token = sessions.create()

    def call(op, login=True, **req):
        return asyncio.run(hub.request({"op": op, **({"token": token} if login else {}), **req}))

    for op in ("workflow.authors", "workflow.run"):
        assert not call(op, login=False, name="run-explain", session="x")["ok"]

    row = next(w for w in call("workflow.list")["workflows"] if w["name"] == "implementor")
    assert row["about"] and row["result"] == "pr" and {"id": "review", "parent": "work", "initial": None, "final": False,
                                                       "exits": ["fix", "escalated", "qa", "fix"]} in row["shape"] or "review" in [s["id"] for s in row["shape"]]
    vocab = call("workflow.get", name="run-explain")["vocab"]
    assert "Bash" in vocab["tools"] and "merge" in vocab["github"] and vocab["facts"]["pr.open"] == "bool" and vocab["sensitive"]["merge"]
    assert {"id": "reviewer"}.items() <= next(p for p in vocab["personas"] if p["id"] == "reviewer").items()

    # an author's session: named by what it was asked about until it drafts, then by its draft
    folder = a.sessions / "wf-1"
    folder.mkdir(parents=True)
    (folder / "session.json").write_text(json.dumps({"session_id": "s-1", "config": {"action": "workflow-change", "notes": "The workflow: run-explain, for the organisation.\n\nThe change I ask for:\nshorter"}}))
    assert call("workflow.authors")["authors"] == [{"name": "wf-1", "workflow": "run-explain", "draft": None}]
    text = TEXTS["run-explain"].replace(', "work_search"]', "]")
    hub.drafts.read_workflow("run-explain", sid="s-1")
    hub.drafts.make({"session": "wf-1", "instance": "s-1"}, "run-explain", None, text, "without work_search")
    (got,) = call("workflow.authors")["authors"]
    assert got["draft"]["text"] == text and got["draft"]["ok"] and got["draft"]["base_version"] == 0

    version = a.workflow_store.known_versions("run-explain")
    a.machines.log.evaluation("s-2", "old", "turn.end", "explain", next(iter(version)), evidence="a quote from a transcript",
                              checks={"exits": [{"exit": 0, "to": "done", "decided_by": "facts", "holds": True,
                                                 "checks": [{"requires": "report.answered", "holds": True, "terms": []}]}], "move": {"moved": True, "to": "done"}})
    ran = call("workflow.run", name="run-explain", session="s-2")
    assert ran["evaluations"][0]["moved"] == "done" and ran["evaluations"][0]["exits"][0]["checks"] == [{"requires": "report.answered", "holds": True}]
    assert "quote" not in json.dumps(ran)
    assert not call("workflow.run", name="implementor", session="s-2")["ok"]


TRIGGERS = [{"on": ["pr.opened", "pr.updated"], "start": "pr-review"}, {"on": ["pr.opened"]}, {"on": ["run.failed"]}, {"on": ["issue.opened", "pr.opened"]},
            {"on": ["agent"]}, {"on": ["issue.labelled"], "labels": ["bug"], "repos": ["hub"]}, {"on": ["pr.merged"], "start": "nosuch"}]


def test_the_page_names_every_event_and_finds_the_start_a_trigger_uses_as_hubd_does():
    events = [{"id": e, "kind": k} for e, (k, _what, _new) in machine.EVENTS.items()]
    got = node("return {words: data.events.map((e) => def.eventWords(e.id)), used: Object.fromEntries(Object.entries(data.texts).map(([n, t]) => [n, data.triggers.map((x) => "
               "{ const m = def.load(t), s = def.startOf(m, x, data.events); return s && (s.obj.id || m.name); })]))};", {"texts": TEXTS, "triggers": TRIGGERS, "events": events})
    assert not [e["id"] for e, w in zip(events, got["words"]) if w == e["id"]], "an event the page has no words for"
    for name, text in TEXTS.items():
        d = machine.parse(text)
        for t, used in zip(TRIGGERS, got["used"][name]):
            st = machine.trigger_start(d, machine.Trigger(tuple(t["on"]), t.get("start", ""), tuple(t.get("repos", ())), tuple(t.get("labels", ()))), d.starts or ())
            assert used == (machine.start_id(d, st) if st else None), (name, t)


def test_a_trigger_is_added_changed_moved_and_taken_back():
    got = node("""const base = data.implementor, a = edit.addTrigger(base, "issue.opened", undefined), b = edit.addTrigger(a.text, "agent", undefined);
      const c = edit.setField(b.text, "trigger:0", "repos", ["hub", "ui"]), moved = edit.move(c.text, "trigger:0", 1), off = edit.toggle(c.text, "trigger:1");
      const marks = def.changes(def.load(base), def.load(c.text));
      return {sel: b.sel, c: c.text, moved: moved.text, off: off.text, marks: marks.map((m) => [m.word, m.row]), copy: edit.duplicate(c.text, "trigger:0").text,
        back: marks.reduce((t, m) => def.revertUnit(def.load(t), def.load(base), m.key), c.text), gone: edit.remove(edit.remove(b.text, "trigger:1").text, "trigger:0").text,
        where: def.rowOfWhere(def.load(c.text), "trigger.2.on"), words: def.looking(def.load(c.text), "trigger:0").text};""", TEXTS)
    base = TEXTS["implementor"]
    assert got["sel"] == "trigger:1" and got["where"] == "trigger:1" and got["marks"] == [["Added", "trigger:0"], ["Added", "trigger:1"]]
    read = [(t.on, t.repos) for t in machine.parse(got["c"]).triggers]
    assert read == [(("issue.opened",), ("hub", "ui")), (("agent",), ())]
    assert [t.on for t in machine.parse(got["moved"]).triggers] == [("agent",), ("issue.opened",)]
    assert [t.on for t in machine.parse(got["off"]).triggers] == [("issue.opened",)]
    assert len(machine.parse(got["copy"]).triggers) == 3
    assert tomllib.loads(got["back"]) == tomllib.loads(got["gone"]) == tomllib.loads(base)
    assert "in hub and ui" in got["words"]
    assert outside(base, got["c"])[0] == [], "nothing that was there is touched"


def test_a_step_takes_the_workflow_first_and_a_new_workflows_launch_can_change():
    got = node("""const a = edit.addSession(data.implementor, "review", undefined, "pr-review");
      return {step: a.text, launch: edit.setField(edit.setField(data.blank, "wf", "launch.personas", ["reviewer"]), "wf", "launch.result", "comment").text};""".replace(
        'edit.setField(edit.setField(data.blank, "wf", "launch.personas", ["reviewer"]), "wf"', 'edit.setField(edit.setField(data.blank, "wf", "launch.personas", ["reviewer"]).text, "wf"'),
        {**TEXTS, "blank": machinestore.blank("mine")})
    added = machine.parse(got["step"]).states["review"].manages[-1]
    assert (added.workflow, added.persona, added.name) == ("pr-review", "", "pr-review")
    launch = machine.parse(got["launch"]).launch
    assert (launch.personas, launch.result) == (("reviewer",), "comment")


def test_the_authors_panel_says_an_error_before_any_hint():
    source = (PAGE / "flowauthor.js").read_text()
    line = next(x for x in source.splitlines() if "fr-writenote" in x)
    said = line[line.index("${s.error ||") + 2:line.index("}</p>")]
    js = "const out = []; for (const isNew of [true, false]) for (const s of [{error: 'E', note: ''}, {error: '', note: 'N'}, {error: '', note: ''}]) out.push(%s); return out;" % said
    got = node(js, {})
    assert got[:2] == ["E", "N"] and got[3:5] == ["E", "N"] and "create" in got[2] and "saved version" in got[5]

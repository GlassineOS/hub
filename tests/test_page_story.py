# SPDX-License-Identifier: GPL-2.0-or-later
"""A session's workflow told as a story (page/flowstory.js), run in node on the run it comes from: implement, review, QA,
three tries to go to fix that the hub took back, merge-ready, and then a move to fix by hand."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parents[1] / "app" / "hub" / "static" / "page"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node isn't installed")
NOW = 1_000_000
MIN = 60
WHY = "a GitHub token is for a session with a shell"


def run(body: str):
    script = f'import * as S from "{(PAGE / "flowstory.js").as_uri()}";\nconsole.log(JSON.stringify((() => {{ {body} }})()));'
    out = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def call(fn, *args):
    return run(f"return S.{fn}({', '.join(json.dumps(a) for a in args)});")


def exit_(to, source, *requires, by="facts", move="auto", when=""):
    return {"to": to, "from": source, "decided_by": by, "requires": list(requires), "move": move, "when": when, "enter": "first"}


ENGINEER = {"name": "engineer", "persona": "engineer", "start": "auto", "on_exit": "stop"}
STATES = [{"id": "work", "parent": None, "initial": "implement", "final": False, "manages": []},
          *({"id": i, "parent": "work", "initial": None, "final": False, "manages": m} for i, m in
            [("implement", [ENGINEER]), ("review", [{**ENGINEER, "name": "reviewer", "persona": "reviewer"}]), ("qa", []), ("fix", [ENGINEER])]),
          {"id": "merge-ready", "parent": None, "initial": None, "final": False, "manages": []},
          *({"id": i, "parent": None, "initial": None, "final": True, "manages": []} for i in ("merged", "closed", "escalated"))]
EXITS = [exit_("merged", "merge-ready", "pr.merged"), exit_("closed", "merge-ready", "not pr.open", "not pr.merged"),
         exit_("escalated", "merge-ready", "rounds.fix >= 3", "pr.checks == fail", by="counter"),
         exit_("fix", "merge-ready", "pr.open", "pr.checks == fail"), exit_("fix", "merge-ready", "pr.open", "rounds.fix < 3", move="on-request")]


def view(state="merge-ready", **more):
    base = {"instance": {"state": state, "paused": False, "pending": None, "history": {}, "counters": {"rounds": {}}, "created": NOW - 44 * MIN,
                         "entered": NOW - 12 * MIN},
            "states": STATES, "exits": EXITS if state == "merge-ready" else [], "facts": {"rounds.fix": 3}, "managed": [], "stalled": None}
    inst = more.pop("instance", {})
    return {**base, **more, "instance": {**base["instance"], **inst}}


def history():
    moves, evaluations = [], []

    def log(minutes, source, to, by, who=None, **change):
        moves.append({"seq": len(moves) + 1, "at": NOW - minutes * MIN, "from": source, "to": to, "by": by, "who": who, "change": change})

    def tried(minutes, source, to, *held, move="machine"):
        rows = [{"requires": f"{f} == {v}", "holds": True, "terms": [{"fact": f, "op": "==", "want": v, "value": v, "holds": True}]} for f, v in held]
        log(minutes, source, to, move)
        evaluations.append({"at": NOW - minutes * MIN, "signal": "turn.end", "state": source,
                            "checks": {"exits": [{"exit": 0, "to": to, "decided_by": "facts", "holds": True, "checks": rows}]}})

    tried(34, "implement", "review", ("managed.engineer.status", "done"), ("pr.checks", "pass"))
    tried(29, "review", "qa", ("managed.reviewer.verdict", "pass"), ("pr.checks", "pass"))
    for minutes in (28, 27, 24):
        tried(minutes, "qa", "fix", ("managed.qa.verdict", "fail"))
        log(minutes - .05, "fix", "qa", "rollback", "hub")
        evaluations.append({"at": NOW - (minutes - .05) * MIN, "signal": "hub:relaunch", "state": "fix",
                            "checks": [{"check": "the session can run under the new grant", "value": WHY, "holds": False}]})
    tried(12, "qa", "merge-ready", ("managed.qa.verdict", "pass"), ("pr.checks", "pass"))
    return {"moves": moves, "evaluations": evaluations}


def test_the_run_reads_as_five_stays_with_the_tries_folded():
    hist = history()
    hist["moves"].append({"seq": 20, "at": NOW - 2 * MIN, "from": "merge-ready", "to": "fix", "by": "hand", "who": "you", "change": {}})
    rows = call("pathOf", view("fix"), hist, NOW)
    assert [(r["state"], r["why"]) for r in rows] == [
        ("implement", "The engineer finished and the checks passed."), ("review", "The reviewer passed it and the checks passed."),
        ("qa", "QA passed it and the checks passed."), ("merge-ready", "You moved it."), ("fix", None)]
    assert rows[2]["tries"] == [{"to": "fix", "count": 3, "why": WHY}] and not any(r["tries"] for r in rows if r["state"] != "qa")
    assert call("triesWords", rows[2]["tries"][0]) == f"The hub tried to go on to Fix 3 times and took it back, as the session couldn’t be restarted there (“{WHY}”)."
    assert [r["took"] for r in rows] == ["10 min", "5 min", "17 min", "10 min", "2 min"] and rows[-1]["now"]


def test_a_move_the_session_asked_for_keeps_its_words():
    asked = {"by": "session", "reasons": "Two findings are worth it.", "handover": None}
    hist = {"moves": [{"seq": 1, "at": NOW - MIN, "from": "qa", "to": "fix", "by": "machine", "who": None, "change": {"asked": asked}}], "evaluations": []}
    row = call("pathOf", view("fix"), hist, NOW)[0]
    assert row["why"] == "It was asked for." and row["asked"] == asked


def test_an_empty_history_is_the_stay_it_is_in():
    for hist in (None, {"moves": [], "evaluations": []}):
        rows = call("pathOf", view(), hist, NOW)
        assert [(r["state"], r["took"], r["why"], r["now"]) for r in rows] == [("merge-ready", "12 min", None, True)]


def test_where_it_stands_says_the_one_thing_that_matters():
    hist = history()
    got = call("nowOf", view(), hist, NOW)
    assert got == {"title": "Waiting until the pull request is merged", "tone": "go",
                   "detail": "That is your decision. In Merge ready for 12 min"}
    said = lambda v: (call("nowOf", v, hist, NOW)["title"], call("nowOf", v, hist, NOW)["tone"])
    child = {"name": "e-1", "entry": "engineer", "persona": "engineer", "state": "Working"}
    stalled = {"since": NOW - 60, "why": []}
    everything = {"instance": {"pending": {"to": "fix", "kind": "hand"}, "paused": True}, "stalled": stalled, "managed": [child]}
    assert said(view(**everything)) == ("Waits for your yes to go on to Fix", "back")
    assert said(view(**{**everything, "instance": {"paused": True}})) == ("Paused: it won’t move until you resume", "back")
    assert said(view("merged", stalled=stalled, managed=[child])) == ("Finished: Merged", "pass")
    assert said(view("escalated")) == ("Ended: Escalated", "fail")
    assert said(view(stalled=stalled))[0] == "Waiting until the pull request is merged", "the merge is yours, so it isn't stuck"
    stuck = view(stalled=stalled, exits=[exit_("fix", "merge-ready", "pr.checks == fail")])
    assert call("nowOf", stuck, hist, NOW) == {"title": "Stuck in Merge ready", "tone": "fail",
                                               "detail": "Nothing that could move it on is under way. In Merge ready for 12 min"}
    idle = view("fix", exits=[exit_("review", "fix", "managed.engineer.status == done", "pr.checks == pass")])
    assert call("nowOf", idle, None, NOW)["title"] == "Waiting for its engineer"
    assert said(view(managed=[child])) == ("Its engineer is working", "go")
    assert said(view(managed=[{**child, "state": "Idle"}]))[0] == "Waiting until the pull request is merged"
    assert call("nowOf", view("fix", facts={"rounds.fix": 4}), None, NOW) == {"title": "In Fix", "tone": "go", "detail": "In Fix for 12 min, round 4"}


def test_a_way_that_needs_a_waiver_you_havent_given_isnt_what_it_waits_for():
    v = view("fix", exits=[exit_("merge-ready", "fix", "pr.open", "waived.review"), exit_("review", "fix", "not pr.reviewed")], facts={"waived.review": False})
    assert call("nowOf", v, None, NOW)["title"] == "Waiting until the change isn’t reviewed yet"
    v["facts"] = {"waived.review": True}
    assert call("nowOf", v, None, NOW)["title"] == "Waiting until the pull request is open"


def test_what_happens_next_is_one_row_a_place():
    rows = call("nextOf", view(), history())
    assert [(r["to"], r["word"], r["asked"]) for r in rows] == [("merged", "ends well", False), ("closed", "closed", False), ("escalated", "stuck", False),
                                                                ("fix", "back", True)]
    assert [(r["when"], r["waits"]) for r in rows] == [
        ("when the pull request is merged", ""),
        ("when the pull request is closed without merging", ""),
        ("when fix has had 3 rounds and the checks fail", "Still missing: the checks fail."),
        ("when the checks fail, or when the session asks for it (not any more: its 3 rounds of fix are used up)", "")]
    low = call("nextOf", view(facts={"rounds.fix": 1}), history())[3]
    assert low["when"].endswith("or when the session asks for it")
    hist = history()
    hist["evaluations"].append({"at": NOW, "state": "merge-ready", "checks": {"exits": [{"to": "merged", "holds": True, "checks": [
        {"requires": "pr.merged", "holds": True, "terms": [{"fact": "pr.merged", "value": True, "holds": True}]}]}]}})
    assert call("nextOf", view(), hist)[0]["waits"] == "Everything it needs holds."
    judged = view(exits=[exit_("merged", "merge-ready", by="judge", when="Is it done?")])
    assert call("nextOf", judged, None)[0]["when"] == "when the judge answers yes to “Is it done?”"


def test_what_a_session_returned_in_an_earlier_round_doesnt_count_now():
    """The log keeps the last round's return; the hub's facts have only this round's."""
    v = view("fix", exits=[exit_("review", "fix", "managed.engineer.status == done")])
    assert call("nextOf", v, history())[0]["when"] == "when the engineer is done" and call("nextOf", v, history())[0]["waits"] == ""
    v["facts"] = {"managed.engineer.status": "done"}
    assert call("nextOf", v, history())[0]["waits"] == "Everything it needs holds."


def test_a_one_state_workflow_has_nowhere_to_go():
    v = {"instance": {"state": "working", "paused": False, "pending": None, "entered": NOW - MIN, "counters": {}},
         "states": [{"id": "working", "parent": None, "final": False, "manages": []}], "exits": [], "facts": {}, "managed": [], "stalled": None}
    assert call("nowOf", v, None, NOW) == {"title": "In Working", "tone": "go", "detail": "In Working for 1 min"}
    assert call("nextOf", v, None) == [] and len(call("pathOf", v, None, NOW)) == 1


def test_a_move_says_what_it_will_start_and_stop_before_it_is_made():
    assert call("confirmWords", view(), "fix", "first") == ["An engineer starts by itself."]
    child = {"name": "e-1", "entry": "engineer", "persona": "engineer", "state": "Working"}
    assert call("confirmWords", view("fix", managed=[child]), "review", "first") == ["A reviewer starts by itself.", "Its engineer stops."]
    assert call("confirmWords", view("fix"), "merged", "first") == ["This only marks the work as merged: it doesn’t merge anything."]
    assert call("confirmWords", view(), "qa", "first") == ["No session starts or stops."]


def test_after_a_move_the_lines_fill_in():
    hist = history()
    did = {"kind": "move", "to": "fix", "from": "merge-ready", "at": NOW, "seq": max(m["seq"] for m in hist["moves"]),
           "starts": [{"entry": "engineer", "persona": "engineer"}]}
    hist["moves"].append({"seq": 30, "at": NOW, "from": "merge-ready", "to": "fix", "by": "hand", "who": "you", "change": {}})
    first = call("afterOf", view("fix"), hist, did, NOW + 1)
    assert first == {"lines": [{"text": "You moved it to Fix", "state": "done"}, {"text": "The engineer starts", "state": "pending"}], "failed": False, "settled": False}
    child = {"name": "e-1", "entry": "engineer", "persona": "engineer", "state": "Working"}
    then = call("afterOf", view("fix", managed=[child]), hist, did, NOW + 70)
    assert then["lines"][1] == {"text": "The engineer started", "state": "done", "session": "e-1"} and then["settled"]


def test_after_a_move_the_hub_took_back_it_says_so_and_why():
    hist = history()
    did = {"kind": "move", "to": "fix", "from": "qa", "at": NOW, "seq": 40, "starts": [{"entry": "engineer", "persona": "engineer"}]}
    hist["moves"] += [{"seq": 41, "at": NOW, "from": "qa", "to": "fix", "by": "hand", "who": "you", "change": {}},
                      {"seq": 42, "at": NOW + 3, "from": "fix", "to": "qa", "by": "rollback", "who": "hub", "change": {}}]
    hist["evaluations"].append({"at": NOW + 3, "signal": "hub:relaunch", "state": "fix", "checks": [{"value": WHY, "holds": False}]})
    got = call("afterOf", view("qa"), hist, did, NOW + 5)
    assert got["failed"] and got["lines"] == [{"text": "You moved it to Fix", "state": "done"},
                                             {"text": f"The hub took the move back, as the session couldn’t be restarted there (“{WHY}”). It is in QA again.", "state": "fail"}]


def test_the_roll_back_names_the_move_it_undoes():
    assert call("backOf", view(), history()) == "Roll back: Merge ready → QA"
    assert call("backOf", view(), None) == "Roll back the last move"

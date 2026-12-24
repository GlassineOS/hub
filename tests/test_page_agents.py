# SPDX-License-Identifier: GPL-2.0-or-later
"""The Agents page (014 FR-030 to FR-033): what each agent runs on is hubd's answer, and nothing of the two screens it replaces is lost."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from hubd import harness
from test_harness import FABLE, LOCAL, hub  # noqa: F401: the fixture

STATIC = Path(__file__).resolve().parents[1] / "app" / "hub" / "static"
AGENTS = (STATIC / "page" / "agents.js").read_text()
node = pytest.mark.skipif(not shutil.which("node"), reason="node isn't installed")


def run(body: str):
    parts = [AGENTS[AGENTS.index("const HARNESS ="):].split("\n", 1)[0]]
    parts += [re.search(rf"^export const {n} = .*?;$", AGENTS, re.S | re.M)[0] for n in ("shortModel", "runWords", "runWhy")]
    parts += [re.search(rf"^export function {n}\(.*?^}}$", AGENTS, re.S | re.M)[0] for n in ("profileEdited", "modelLine", "submitManifest")]
    script = "\n".join(p.removeprefix("export ") for p in parts) + f"\nconsole.log(JSON.stringify((() => {{ {body} }})()));"
    return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout)


@node
def test_editing_a_setting_keeps_its_place_and_its_defaults():
    """specs/013 FR-013: a rename carries the defaults; a new level drops the old level's default."""
    renamed, moved = run("""
        const list = [{ name: "A", level: "standard" }, { name: "B", level: "deep" }];
        const edit = (next) => profileEdited(list, { reviewer: "A", steward: "B" }, { standard: "A", deep: "B" }, "A", next);
        return [edit({ name: "C", level: "standard" }), edit({ name: "A", level: "light" })];""")
    assert [p["name"] for p in renamed["profiles"]] == ["C", "B"]
    assert renamed["personas"] == {"reviewer": "C", "steward": "B"} and renamed["levels"] == {"standard": "C", "deep": "B"}
    assert moved["personas"] == {"reviewer": "A", "steward": "B"} and moved["levels"] == {"deep": "B"}


@node
def test_an_agents_line_says_whose_choice_its_model_is():
    got = run("""
        const r = (from, model = "x/muse", effort = "medium") => ({ from, model, effort, harness: "pi", level: "standard", passed: null });
        return [modelLine([r("agent"), r("level")], "Mine"), modelLine([r("level")], undefined), modelLine([r("level"), r("workflow", "opus")], undefined),
                modelLine([r("level")], "Mine"), modelLine([r("workflow", "sonnet")], undefined)];""")
    assert [g["words"] for g in got] == ["Mine", "muse", "Depends on the work", "muse", "sonnet"]
    assert got[0]["why"] == "its own choice, for 1 of 2 workflows" and [g["own"] for g in got] == [True, False, False, False, False]


@node
def test_the_app_form_goes_to_github_only():
    assert run("""try { submitManifest("https://github.com.evil.example/x", {}); return "sent"; } catch (e) { return e.message; }""") == "the manifest doesn't go to GitHub"


def test_hubd_says_what_each_agent_starts_with_and_why(hub):  # noqa: F811
    hub.profiles.save({"profiles": [LOCAL, FABLE], "personas": {"reviewer": "Local"}, "levels": {"deep": "Deep Claude"}})
    agents = {a["id"]: a for a in hub.profiles_view()["agents"]}
    assert set(agents) == set(hub.library.families) and all(a["text"] and a["initials"] and a["family"] for a in agents.values())
    for a in agents.values():
        for r in a["runs"]:
            action = hub.library.actions[r["action"]]
            profile, passed = hub.profiles.choose(action, a["id"])
            assert (r["profile"], r["passed"]) == (profile and profile["name"], passed) and r["workflow"] == action["workflow"]
    reviewer = agents["reviewer"]["runs"]
    assert {r["from"] for r in reviewer if r["profile"] == "Local"} == {"agent"} and all(r["model"] == LOCAL["model"] for r in reviewer if r["from"] == "agent")
    who, action, other = next((p, a["id"], level) for a in hub.library.actions.values() for p in a["personas"] for level in harness.LEVELS if level not in harness.levels_of(a))
    hub.profiles.save({"profiles": [{**LOCAL, "level": other}, FABLE], "personas": {who: "Local"}, "levels": {"deep": "Deep Claude"}})
    passed = next(r for a in hub.profiles_view()["agents"] if a["id"] == who for r in a["runs"] if r["action"] == action)
    assert passed["from"] != "agent" and f"Local is {other}" in passed["passed"], "its own choice doesn't fit, and the page can say so"


def test_the_old_addresses_and_githubs_way_back_lead_here():
    app = (STATIC / "app.js").read_text()
    assert 'if (route.path === "apps") return { path: "agents"' in app and 'q.tab === "profiles") return { path: "agents"' in app
    assert 'history.replaceState(null, "", hash("agents"));' in AGENTS, "GitHub's code doesn't stay in the address"
    for call in ('post("agents/profiles", { settings:', 'post("agents/steward", { model })', 'post("apps/manifest", { persona, replace })', 'post("apps/convert", { code, state })'):
        assert call in AGENTS

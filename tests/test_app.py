# SPDX-License-Identifier: GPL-2.0-or-later
"""The app against a stand-in for hubd that records what it is asked."""
import asyncio
import json
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import tomllib
import types
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

pytest.importorskip("starlette")
from starlette.testclient import TestClient  # noqa: E402
import uvicorn  # noqa: E402
from mcp_types import CLIENT_CAPABILITIES_META_KEY, CLIENT_INFO_META_KEY, PROTOCOL_VERSION_META_KEY  # noqa: E402

from hub import hubd_client
from hub import main, tools, web  # noqa: E402
from hub.docsearch import STALE_GRACE, DocSearch  # noqa: E402
from hub.github import BadRequest, GitHub  # noqa: E402
from hub.hubd_client import SEES, GhError, Hubd, HubdError  # noqa: E402
from hub.workstore import WorkStore  # noqa: E402

CONFIG = Path(__file__).resolve().parents[1] / "config" / "repos.toml"
HEAD = "a" * 40
ORIGIN = {"origin": "http://testserver"}


def node(name, issues=1, prs=0, state="SUCCESS"):
    return {"name": name, "description": "", "isPrivate": False, "isArchived": False, "url": f"https://x/{name}",
            "pushedAt": None, "issues": {"totalCount": issues}, "pullRequests": {"totalCount": prs},
            "latestRelease": None,
            "defaultBranchRef": {"name": "main", "target": {"oid": "a", "committedDate": None, "messageHeadline": "m",
                                                            "statusCheckRollup": {"state": state},
                                                            "history": {"totalCount": 3}}}}


class FakeHubd(Hubd):
    def __init__(self):
        super().__init__("/nonexistent")
        self.commands = []
        self.logins = []
        self.answers = {}
        self.nodes = [node("hub"), node("boot", prs=2, state="FAILURE"), node("newrepo")]
        self.project_error = None

    async def call(self, **request):
        op = request["op"]
        if op == "auth.check":
            return {"ok": True} if request.get("token") == "good" else {"ok": False}
        if op == "auth.login":
            if request["password"] != "right":
                raise HubdError("login failed")
            return {"ok": True, "token": "good", "user": request["user"]}
        if op == "auth.logout":
            return {"ok": True}
        if op == "auth.check_agent":
            if request.get("token") == "scoped":
                return {"ok": True, "scope": {"session": "s", "tools": ["overview"], "persona": "reviewer"}}
            return {"ok": request.get("token") == "agent", "scope": {"session": None, "tools": None, "persona": None}}
        if op == "ping":
            return {"ok": True, "user": "u", "gh": True, "tmux": False, "socket": "/run/user/1000/glassine-hub/hubd.sock",
                    "checks": [{"id": "tmux", "label": "tmux", "ok": False, "without": "No shells or sessions", "detail": "tmux isn't on the host's PATH"}]}
        if op == "shell.list":
            return {"ok": True, "sessions": [{"name": "a"}]}
        if op == "shell.tree":
            return {"ok": True, "sessions": [{"name": "a"}], "tree": {"nodes": {"a": {"name": "a", "items": [
                {"kind": "issue", "repo": "boot", "number": 1, "role": "covers"}, {"kind": "pr", "repo": "boot", "number": 2, "role": "holds", "state": "OPEN"},
                {"kind": "pr", "repo": "boot", "number": 9, "role": "holds", "state": "MERGED"}, {"kind": "repo", "repo": "hub", "number": None, "role": "covers"}]}},
                "roots": ["a"], "quick": [], "shells": [], "verdicts": {"boot#2": "fail"}}}
        if op.startswith("decision."):
            self.commands.append((op, request))
            if op == "decision.list":
                return {"ok": True, "decisions": [], "holding": {"holding": False, "words": "words"}}
            if op in ("decision.check", "decision.request", "decision.end_go"):
                return {"ok": True, "answer": "no", "id": "d-1", "words": "No: words"}
            if op in ("decision.have_device", "decision.done"):
                return {"ok": True, "ended": 2, "holding": {"holding": op == "decision.have_device", "words": "words"}}
            return {"ok": True, "decision": {"id": "d-1"}}
        if op.startswith("notes."):
            self.commands.append((op, request))
            if op == "notes.status":
                return {"ok": True, "here": False, "says": "There are no notes yet."}
            if op == "notes.totals":
                return {"ok": True, "here": True, "says": None, "by_label": {"current": 2}, "by_topic": {"gpu/hang": 2}, "source": "last-search", "rows": 2}
            if request["words"] == "broken":
                raise HubdError("the index can't be used")
            return {"ok": True, "here": True, "says": "1 row from notes", "rows": [{"state": "retracted", "where": "a/b:3", "label": "c1", "text": "t"}], "total": 1, "warnings": [], "extra": "not passed on"}
        if op.startswith("machine."):
            self.commands.append((op, request))
            if request.get("token") != "good":
                return {"ok": False, "error": "login required", "denied": True}
            if op == "machine.get":
                return {"ok": True, "instance": {"state": "review", "pending": None}, "exits": [], "states": [], "path": ["work", "review"]}
            if op == "machine.history":
                return {"ok": True, "evaluations": [], "moves": [{"by": "hand"}]}
            if op == "machine.costs":
                return {"ok": True, "sessions": [], "at_once": 0, "workflows": []}
            if op == "machine.move" and request.get("to") == "merge-ready":
                return {"ok": True, "moved": False, "needs_confirm": True, "pending": "p1", "to": "merge-ready",
                        "change": {"adds": {"github": ["merge"]}, "removes": {}, "keeps": {}}, "adds": {"github": ["merge"]},
                        "widening": True, "state": "review", "version": "v", "paused": False}
            if op == "machine.confirm":
                if request.get("accept") is False:
                    return {"ok": True, "moved": False, "declined": True, "state": "review", "version": "v", "paused": False}
                return {"ok": True, "moved": True, "from": "review", "to": "merge-ready", "state": "merge-ready", "version": "v", "paused": False}
            return {"ok": True, "moved": True, "state": "x", "version": "v", "paused": False}
        if op.startswith("apps."):
            self.commands.append((op, request))
            if request.get("token") != "good":
                return {"ok": False, "error": "login required", "denied": True}
            if op == "apps.list":
                return {"ok": True, "apps": [{"persona": "reviewer", "app": False}]}
            if op == "apps.manifest":
                return {"ok": True, "persona": request["persona"], "manifest": {"name": "glassine-reviewer"}, "expires_in": 900,
                        "url": getattr(self, "manifest_url", "https://github.com/organizations/GlassineOS/settings/apps/new?state=s"), "nonce": "kept"}
            if op == "apps.convert":
                return {"ok": True, "persona": "reviewer", "app_id": 7, "slug": "glassine-reviewer", "replaced": False,
                        "install_url": "https://github.com/apps/glassine-reviewer/installations/new", "pem": "never passed on"}
        if op in ("device.refresh", "device.shot", "device.break"):
            self.commands.append((op, request))
            if request.get("token") != "good":
                raise HubdError("login required", denied=True)
            if request.get("device") == "held":
                raise HubdError("Held by a6: bench. The screen isn't taken while somebody holds the lock")
            return {"ok": True, "words": "w", "png": "iVBO", "at": 5.0, "device": request["device"], "secret": "not passed on"}
        if op == "device.status":
            self.commands.append((op, request))
            return {"ok": True, "devices": [{"device": "na1", "reported": 1.0, "lines": ["Free when last reported, just now"]}],
                    "only": "Only `mkdir` on the device decides.", "says": "na1: Free when last reported, just now."}
        raise AssertionError(op)

    async def gh(self, *argv, stdin=None, timeout=None, login=None):
        self.commands.append((list(argv), stdin))
        self.logins.append(login)
        for prefix, answer in self.answers.items():
            if " ".join(argv).startswith(prefix):
                if isinstance(answer, Exception):
                    raise answer
                return answer
        return "[]"

    async def graphql(self, name, **variables):
        self.commands.append(([name], variables))
        if name == "org_overview":
            return {"organization": {"repositories": {"nodes": self.nodes}}}
        if name == "org_projects":
            if self.project_error:
                raise self.project_error
            return {"organization": {"projectsV2": {"nodes": [
                {"id": "P", "number": 1, "title": "GlassineOS roadmap", "closed": False, "url": "u"}]}}}
        if name == "content_id":
            return {"repository": {"issueOrPullRequest": {"id": "NODE"}}}
        if name == "project_add_item":
            return {"addProjectV2ItemById": {"item": {"id": "ITEM"}}}
        if name == "project_items":
            return {"organization": {"projectV2": {
                "id": "P", "title": "t", "url": "u",
                "fields": {"nodes": [{}, {"id": "F", "name": "Status", "options": [{"id": "todo", "name": "Todo"},
                                                                                     {"id": "done", "name": "Done"}]}]},
                "items": {"nodes": [
                    {"id": "I1", "content": {"__typename": "Issue", "number": 1, "title": "a", "url": "x", "state": "OPEN",
                                             "repository": {"name": "hub"}, "labels": {"nodes": [{"name": "epic"}]}},
                     "fieldValues": {"nodes": [{}, {"name": "Done", "optionId": "done", "field": {"name": "Status"}}]}},
                    {"id": "I2", "content": {"__typename": "DraftIssue", "title": "b"}, "fieldValues": {"nodes": []}},
                ]}}}}
        return {}


class FakeDocs:
    async def search(self, q, k=5):
        return {"query": q, "results": []}

    async def status(self):
        return {"state": "current"}

    async def reindex(self):
        return {"started": False}


@pytest.fixture
def hubd():
    return FakeHubd()


@pytest.fixture
def github(hubd):
    return GitHub(hubd, CONFIG)


@pytest.fixture
def client(hubd, github):
    c = TestClient(web.build(hubd, github, FakeDocs(), secure_cookie=False, allowed_hosts={"testserver"}))
    return c


def signed_in(client):
    r = client.post("/api/login", json={"user": "u", "password": "right"}, headers=ORIGIN)
    assert r.status_code == 200
    return client


def test_overview_groups_and_totals(github):
    view = asyncio.run(github.overview())
    groups = {g["key"]: g for g in view["groups"]}
    assert [r["name"] for r in groups["strategy"]["repos"]] == ["hub"]
    assert groups["system"]["totals"] == {"repos": 1, "issues": 1, "prs": 2, "failing": 1}
    # a repository nobody placed is shown, not lost
    assert [r["name"] for r in groups["unplaced"]["repos"]] == ["newrepo"]
    assert view["totals"]["repos"] == 3 and view["totals"]["failing"] == 1


def test_overview_is_cached_until_fresh(github, hubd):
    asyncio.run(github.overview())
    asyncio.run(github.overview())
    assert len(hubd.commands) == 1
    asyncio.run(github.overview(fresh=True))
    assert len(hubd.commands) == 2


def test_issue_body_goes_through_stdin(github, hubd):
    hubd.answers["issue create"] = "https://github.com/GlassineOS/hub/issues/7\n"
    result = asyncio.run(github.create_issue("hub", "t", "--body-file /etc/passwd", ["epic"]))
    assert result["number"] == 7
    argv, stdin = hubd.commands[-1]
    assert stdin == "--body-file /etc/passwd" and "/etc/passwd" not in argv
    assert argv[argv.index("-R") + 1] == "GlassineOS/hub" and "--label" in argv


@pytest.mark.parametrize("repo", ["../evil", "a/b", "", None, "x y"])
def test_bad_repo_names(github, repo):
    with pytest.raises(BadRequest):
        asyncio.run(github.issue(repo, 1))


@pytest.mark.parametrize("number", ["1; rm", "-1", "--web", None, 0])
def test_bad_numbers(github, number):
    with pytest.raises(BadRequest):
        asyncio.run(github.issue("boot", number))


def test_merge_validates_the_method(github, hubd):
    with pytest.raises(BadRequest):
        asyncio.run(github.merge_pr("boot", 1, "--admin"))
    asyncio.run(github.merge_pr("boot", 1, "rebase", delete_branch=True, head=HEAD))
    argv = hubd.commands[-1][0]
    assert argv[:3] == ["pr", "merge", "1"] and "--rebase" in argv and "--delete-branch" in argv


def test_across_repositories_survives_one_failure(github, hubd):
    hubd.answers["issue list -R GlassineOS/boot"] = GhError("issues are disabled")
    hubd.answers["issue list -R GlassineOS/hub"] = json.dumps([{"number": 1, "updatedAt": "2", "comments": [1, 2]}])
    rows = asyncio.run(github.issues())
    assert rows == [{"number": 1, "updatedAt": "2", "comments": 2, "repo": "hub"}]
    with pytest.raises(GhError):  # asked for that repository by name: say so
        asyncio.run(github.issues("boot"))


def test_pr_rollup_words(github, hubd):
    hubd.answers["pr list"] = json.dumps([
        {"number": 1, "updatedAt": "1", "statusCheckRollup": [{"conclusion": "SUCCESS"}, {"conclusion": "FAILURE"}]},
        {"number": 2, "updatedAt": "2", "statusCheckRollup": [{"status": "IN_PROGRESS"}]},
        {"number": 3, "updatedAt": "3", "statusCheckRollup": [{"conclusion": "SUCCESS"}, {"state": "SUCCESS"}]},
        {"number": 4, "updatedAt": "4", "statusCheckRollup": []},
    ])
    rows = {r["number"]: r["checks"] for r in asyncio.run(github.prs("boot"))}
    assert rows == {1: "failing", 2: "pending", 3: "passing", 4: "none"}


def test_add_to_roadmap_resolves_the_issue_itself(github, hubd):
    result = asyncio.run(github.add_to_project("hub", 4))
    assert result == {"item": "ITEM"}
    assert (["content_id"], {"repo": "hub", "number": 4}) in hubd.commands
    assert hubd.commands[-1] == (["project_add_item"], {"projectId": "P", "contentId": "NODE"})


def test_new_issue_on_the_roadmap(github, hubd):
    hubd.answers["issue create"] = "https://github.com/GlassineOS/hub/issues/7\n"
    assert asyncio.run(github.create_issue("hub", "t", roadmap=True))["roadmap"] is True
    hubd.project_error = GhError("no scope")
    result = asyncio.run(github.create_issue("hub", "t", roadmap=True))
    assert "no scope" in result["roadmap_error"]  # the issue still exists, and it says so


def test_board_columns(github):
    board = asyncio.run(github.project())
    assert [(c["name"], [i["id"] for i in c["items"]]) for c in board["columns"]] == [
        ("Planned", ["I2"]), ("In progress", []), ("In review", []), ("Done", ["I1"])]
    assert board["status_field"] == "F" and board["unmapped"] == []
    planned, done = board["columns"][0], board["columns"][3]
    assert planned["options"] == [{"id": "todo", "name": "Todo", "mapped": True}] and done["options"][0]["id"] == "done"
    assert planned["items"][0]["note"] == "No status: shown under Planned." and "note" not in done["items"][0]


def test_board_says_when_the_scope_is_missing(github, hubd):
    hubd.project_error = GhError("requires one of the following scopes: ['read:project']")
    assert asyncio.run(github.project())["needs_scope"] is True


# --- the web layer -------------------------------------------------------------------
def test_api_needs_login(client):
    for path in ("overview", "issues", "prs", "runs", "project", "shells", "docs/status", "host"):
        assert client.get(f"/api/{path}").status_code == 401, path
    assert client.get("/").status_code == 200  # the login page itself


def test_login_needs_same_origin_and_sets_a_strict_cookie(client):
    assert client.post("/api/login", json={"user": "u", "password": "right"},
                       headers={"origin": "http://evil.example"}).status_code == 403
    assert client.post("/api/login", json={"user": "u", "password": "right"}).status_code == 403
    assert client.post("/api/login", json={"user": "u", "password": "no"}, headers=ORIGIN).status_code == 401
    r = client.post("/api/login", json={"user": "u", "password": "right"}, headers=ORIGIN)
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie


def test_writes_need_same_origin(client, hubd):
    signed_in(client)
    before = len(hubd.commands)
    for headers in ({}, {"origin": "http://evil.example"}):
        r = client.post("/api/prs/boot/1/merge", json={}, headers=headers)
        assert r.status_code == 403
    assert len(hubd.commands) == before


def test_read_and_write_through_the_api(client, hubd):
    signed_in(client)
    assert client.get("/api/overview").json()["totals"]["repos"] == 3
    r = client.post("/api/issues/boot/3/comment", json={"body": "hello"}, headers=ORIGIN)
    assert r.status_code == 200 and hubd.commands[-1] == (
        ["issue", "comment", "3", "-R", "GlassineOS/boot", "--body-file", "-"], "hello")
    assert client.post("/api/issues/boot/3/comment", json={"body": " "}, headers=ORIGIN).status_code == 400
    assert client.post("/api/issues/boot/3/nonsense", json={}, headers=ORIGIN).status_code == 400
    assert client.post("/api/prs/boot/3/merge", content="[]", headers=ORIGIN).status_code == 400


def test_errors_keep_their_meaning(client, hubd):
    signed_in(client)
    hubd.answers["run list"] = HubdError("not allowed", refused=True)
    assert client.get("/api/runs?repo=boot").status_code == 403
    hubd.answers["run list"] = GhError("gh broke")
    r = client.get("/api/runs?repo=boot")
    assert r.status_code == 502 and r.json()["error"] == "gh broke"


def test_other_hosts_are_refused(hubd, github):
    app = web.build(hubd, github, FakeDocs(), secure_cookie=False, allowed_hosts={"hub.example:9094"})
    rebound = TestClient(app, base_url="http://evil.example:9094")
    assert rebound.get("/").status_code == 421
    assert rebound.post("/api/login", json={"user": "u", "password": "right"},
                        headers={"origin": "http://evil.example:9094"}).status_code == 421
    assert TestClient(app, base_url="http://hub.example:9094").get("/").status_code == 200


def test_login_rejects_a_non_object(client):
    assert client.post("/api/login", content="[]", headers=ORIGIN).status_code == 400


def test_security_headers(client):
    headers = client.get("/").headers
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert "unsafe-eval" not in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"


def test_terminal_refuses_other_origins(client):
    signed_in(client)
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect("/api/shells/a/attach", headers={"origin": "http://evil.example"}):
            pass
    assert e.value.code == 4403


# --- the docs index ---------------------------------------------------------------------
class FakeSearcher:
    profile = "static"

    class site:
        manifest = {"commit": "old", "chunks": {"count": 3}}


class Docs(DocSearch):
    def __init__(self, hubd, github, now):
        super().__init__(github, clock=lambda: now[0], loader=lambda: FakeSearcher())
        hubd.answers["api repos/GlassineOS/docs/commits/main"] = '{"sha": "new"}'


def runs(status="completed", conclusion="success", sha="old"):
    return json.dumps([{"status": status, "conclusion": conclusion, "headSha": sha, "createdAt": "1"}])


@pytest.mark.parametrize("answer,state", [
    (runs(), "stale"),
    (runs("in_progress", None, "new"), "building"),
    (runs("completed", "failure", "new"), "failed"),
])
def test_index_states(hubd, github, answer, state):
    hubd.answers["run list"] = answer
    assert asyncio.run(Docs(hubd, github, [0.0]).status())["state"] == state


def test_index_current(hubd, github):
    docs = Docs(hubd, github, [0.0])
    hubd.answers["api repos/GlassineOS/docs/commits/main"] = '{"sha": "old"}'
    assert asyncio.run(docs.status())["state"] == "current"
    assert asyncio.run(docs.reindex())["started"] is False


def dispatches(hubd):
    return [c for c, _ in hubd.commands if c[:2] == ["workflow", "run"]]


def test_reindex_starts_ci_only_when_needed(hubd, github):
    docs = Docs(hubd, github, [0.0])
    hubd.answers["run list"] = runs("in_progress", None, "new")
    assert asyncio.run(docs.reindex())["started"] is False and not dispatches(hubd)
    hubd.answers["run list"] = runs()
    assert asyncio.run(docs.reindex())["started"] is True
    assert dispatches(hubd) == [["workflow", "run", "docs.yml", "-R", "GlassineOS/docs", "--ref", "main"]]


def test_watcher_waits_then_starts_ci_once_per_commit(hubd, github):
    now = [0.0]
    docs = Docs(hubd, github, now)
    hubd.answers["run list"] = runs()
    asyncio.run(docs.tick())
    assert not dispatches(hubd)  # a push just happened, maybe: give its CI time
    now[0] += STALE_GRACE + 1
    asyncio.run(docs.tick())
    assert len(dispatches(hubd)) == 1
    now[0] += STALE_GRACE + 1
    asyncio.run(docs.tick())
    assert len(dispatches(hubd)) == 1  # it didn't help: don't keep trying


# --- the tool server ----------------------------------------------------------------------
def test_tool_list_and_hints(github):
    mcp = tools.build(github, FakeDocs())
    listed = {t.name: t for t in asyncio.run(mcp.list_tools())}
    for name in ("overview", "roadmap", "list_issues", "merge_pr", "dispatch_workflow", "docs_search", "docs_reindex", "work_search", "work_status"):
        assert name in listed
    assert not any("shell" in name for name in listed)
    assert listed["merge_pr"].annotations.destructive_hint is True
    assert listed["review_pr"].annotations.destructive_hint is True
    assert listed["list_prs"].annotations.read_only_hint is True


def test_tool_server_needs_the_token(hubd, github):
    app = main.agent_app(hubd, github, FakeDocs(), 9095)
    client = TestClient(app, base_url="http://127.0.0.1:9095")
    assert client.post("/mcp", json={}).status_code == 401
    assert client.post("/mcp", json={}, headers={"authorization": "Bearer nope"}).status_code == 401


def _tool_call(client, name, token="scoped"):
    return client.post("/mcp", json={"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": name, "arguments": {}}},
                       headers={"authorization": f"Bearer {token}", "accept": "application/json, text/event-stream"})


def test_a_session_token_only_reaches_its_tools(hubd, github):
    with TestClient(main.agent_app(hubd, github, FakeDocs(), 9095), base_url="http://127.0.0.1:9095") as client:
        refused = _tool_call(client, "merge_pr")
        assert refused.status_code == 200 and "doesn't have the tool merge_pr" in refused.json()["error"]["message"]
        assert refused.json()["id"] == 7
        batch = client.post("/mcp", json=[{"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "merge_pr"}}],
                            headers={"authorization": "Bearer scoped"})
        assert "merge_pr" in batch.json()["error"]["message"]
        odd = client.post("/mcp", content=b"{not json", headers={"authorization": "Bearer scoped"})
        assert odd.status_code == 400
        # what it does have gets through, and so does anything for the unscoped token
        assert "error" not in _tool_call(client, "overview").json()
        assert "doesn't have the tool" not in _tool_call(client, "merge_pr", token="agent").text


def test_a_scoped_call_waits_for_the_real_disconnect():
    """The tool server loops on receive() until a disconnect. An answer every time froze the whole app."""
    async def go():
        disconnect = asyncio.Event()

        async def receive():
            await disconnect.wait()
            return {"type": "http.disconnect"}
        replay = main._replaying(b"body", receive)
        assert await replay() == {"type": "http.request", "body": b"body", "more_body": False}
        waiting = asyncio.create_task(replay())
        await asyncio.sleep(0.01)
        assert not waiting.done()
        disconnect.set()
        assert (await waiting)["type"] == "http.disconnect"
    asyncio.run(go())


def _real_tool_server(hubd_call, live):
    """The tool server on a real socket, in a daemon thread: if the bug this tests comes back, it can't be stopped."""
    plain = Hubd("/nonexistent")
    plain.call = hubd_call.__get__(plain)
    live.hubd = plain
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(main.agent_app(plain, live, FakeDocs(), port), host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    until = time.monotonic() + 5
    while not server.started and time.monotonic() < until:
        time.sleep(0.01)
    return server, port


def _post(port, body, timeout, **headers):
    return urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/mcp", data=json.dumps(body).encode(), headers={
        "authorization": "Bearer session-token", "accept": "application/json, text/event-stream", "content-type": "application/json", **headers}),
        timeout=timeout)


def test_an_open_subscription_leaves_the_event_loop_running():
    """Claude Code keeps this stream open. It's the one request the tool server waits on for a disconnect,
    and with a scoped token that froze every page and tool."""
    async def call(self, **request):
        return {"ok": True, "scope": {"session": "s", "tools": ["rate_limit"], "persona": "x", "all_repos": False}}
    live = GitHub(Hubd("/nonexistent"), CONFIG)

    async def rate_limit():
        await asyncio.sleep(0.05)
        return {"remaining": 1}
    live.rate_limit = rate_limit
    server, port = _real_tool_server(call, live)
    version = "2026-07-28"
    envelope = {PROTOCOL_VERSION_META_KEY: version, CLIENT_INFO_META_KEY: {"name": "t", "version": "1"}, CLIENT_CAPABILITIES_META_KEY: {}}
    streams = []
    threading.Thread(target=lambda: streams.append(_post(port, {
        "jsonrpc": "2.0", "id": 1, "method": "subscriptions/listen", "params": {"_meta": envelope, "notifications": {"toolsListChanged": True}}},
        5, **{"mcp-protocol-version": version, "mcp-method": "subscriptions/listen"})), daemon=True).start()
    time.sleep(0.3)
    with _post(port, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "rate_limit", "arguments": {}}}, 3) as reply:
        assert b"remaining" in reply.read()
    assert streams and streams[0].status == 200 and "event-stream" in streams[0].headers["content-type"]
    server.should_exit = True


def test_a_write_from_a_tool_carries_its_callers_token(hubd):
    """Through the real server: hubd takes who is posting from this, so it has to arrive."""
    asked = []

    async def gh_op(**request):
        asked.append(request)
        return {"ok": True, "code": 0, "stdout": "https://x/1\n", "stderr": ""}
    real = Hubd.call

    async def call(self, **request):
        if request.get("op") == "gh":
            return await gh_op(**request)
        if request.get("op") == "auth.check_agent":
            return {"ok": True, "scope": {"session": "s", "tools": ["comment_pr"], "persona": "reviewer"}}
        if request.get("op") == "gh.graphql":
            return {"ok": True, "code": 0, "stdout": "{}", "stderr": ""}
        return await real(self, **request)
    plain = Hubd("/nonexistent")
    plain.call = call.__get__(plain)
    live = GitHub(plain, CONFIG)
    with TestClient(main.agent_app(plain, live, FakeDocs(), 9095), base_url="http://127.0.0.1:9095") as client:
        reply = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "comment_pr", "arguments": {"repo": "boot", "number": 1, "body": "text"}}},
            headers={"authorization": "Bearer session-token", "accept": "application/json, text/event-stream"})
    assert "error" not in reply.json() and not reply.json()["result"].get("isError"), reply.text
    assert [r["agent_token"] for r in asked] == ["session-token"]


@pytest.mark.parametrize("all_repos,seen", [(True, {"boot", "secret"}), (False, {"boot"}), (None, {"boot"}), ("yes", {"boot"})])
@pytest.mark.parametrize("tool", ["list_issues", "list_prs", "list_runs"])
def test_listing_all_repositories_comes_from_the_token_scope(hubd, tool, all_repos, seen):
    """Through the real server: only a session whose scope says so sees private repositories unasked."""
    real = Hubd.call

    async def call(self, **request):
        if request.get("op") == "auth.check_agent":
            return {"ok": True, "scope": {"session": "s", "tools": [tool], "persona": "x", "all_repos": all_repos}}
        return await real(self, **request)
    plain = Hubd("/nonexistent")
    plain.call = call.__get__(plain)
    live = GitHub(plain, CONFIG)

    async def rows(repo=None, *_args):
        names = [repo] if repo else ["boot", "secret"]
        return [{"repo": n, "updatedAt": "2026-01-01T00:00:00Z"} for n in names]

    async def public():
        return {"boot"}
    live.issues = live.prs = live.runs = rows
    live._public_repos = public
    with TestClient(main.agent_app(plain, live, FakeDocs(), 9095), base_url="http://127.0.0.1:9095") as client:
        reply = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": {}}},
                            headers={"authorization": "Bearer session-token", "accept": "application/json, text/event-stream"})
    result = reply.json()["result"]
    assert not result.get("isError"), reply.text
    assert {r["repo"] for r in result["structuredContent"]["result"]} == seen


def test_the_stewards_tools_only_read(hubd, github):
    """Its writes ask you first: on its allowed list, it has no write tool at all."""
    from hubd.agents import Library
    action = Library(Path(__file__).parents[1] / "agents").action("project-steward")
    listed = {t.name: t for t in asyncio.run(tools.build(github, FakeDocs()).list_tools())}
    # These write only a suggestion, or a message to a session of its own that can't write. hubd checks that part.
    for name in set(action["grant"].hub_tools) - {"plan_work", "suggest_session", "message_started_session"}:
        assert listed[name].annotations.read_only_hint is True, name
    for name in action["grant"].asks_first:
        assert listed[name].annotations.read_only_hint is False and name not in action["grant"].hub_tools, name


def test_suggest_session_hands_covers_to_hubd(github, hubd):
    """005 contract: covers as repo#N go to hubd, which checks them; leaving them out sends none, as before."""
    calls = []

    async def call(**request):
        calls.append(request)
        return {"ok": True, "id": "w1"}
    hubd.call = call
    asyncio.run(github.suggest_session("issue-docs", "epd", 9, "why", covers=["kernel#204"]))
    asyncio.run(github.suggest_session("issue-docs", "epd", 9, "why", also_numbers=[11]))
    assert calls[0]["op"] == "work.suggest" and calls[0]["covers"] == ["kernel#204"]
    assert "covers" not in calls[1] and calls[1]["also_numbers"] == [11]


def test_review_pr_checks_its_event_and_uses_stdin(github, hubd):
    asyncio.run(github.review_pr("boot", 1, "approve", ""))
    argv, stdin = hubd.commands[-1]
    assert argv[:2] == ["pr", "review"] and "--approve" in argv and stdin == ""
    asyncio.run(github.review_pr("boot", 1, "request-changes", "fix this"))
    assert hubd.commands[-1][1] == "fix this" and "fix this" not in hubd.commands[-1][0]
    with pytest.raises(BadRequest):
        asyncio.run(github.review_pr("boot", 1, "dismiss", "x"))
    with pytest.raises(BadRequest):
        asyncio.run(github.review_pr("boot", 1, "comment", "  "))


def test_tool_errors_say_why(hubd, github):
    mcp = tools.build(github, FakeDocs())
    from mcp.server.mcpserver.exceptions import ToolError
    with pytest.raises(ToolError, match="not a repository name"):
        asyncio.run(mcp._tool_manager.call_tool("list_issues", {"repo": "../evil"}, None))


@pytest.mark.parametrize("name", ["boot", "GlassineOS/boot"])
def test_tools_take_a_repository_with_or_without_the_organization(hubd, github, name):
    mcp = tools.build(github, FakeDocs())
    asyncio.run(mcp._tool_manager.call_tool("list_issues", {"repo": name}, None))
    assert "GlassineOS/boot" in hubd.commands[-1][0]
    assert "GlassineOS/GlassineOS/boot" not in " ".join(hubd.commands[-1][0])


@pytest.mark.parametrize("name", ["Other/boot", "GlassineOS/../boot", "GlassineOS/GlassineOS/boot", "glassineos/boot"])
def test_only_the_organizations_own_prefix_comes_off(hubd, github, name):
    from mcp.server.mcpserver.exceptions import ToolError
    mcp = tools.build(github, FakeDocs())
    with pytest.raises(ToolError, match="not a repository name"):
        asyncio.run(mcp._tool_manager.call_tool("list_issues", {"repo": name}, None))


def test_resume_goes_through_with_the_login(client, hubd):
    signed_in(client)
    calls = []
    real = hubd.call

    async def call(**request):
        if request["op"] in ("agent.stopped", "agent.resume"):
            calls.append(request)
            return {"ok": True, "sessions": [{"name": "x"}], "name": "x"}
        return await real(**request)
    hubd.call = call
    assert client.get("/api/agents/stopped").json() == [{"name": "x"}]
    assert client.post("/api/agents/resume", json={"name": "x"}, headers=ORIGIN).json()["name"] == "x"
    assert calls[-1]["op"] == "agent.resume" and calls[-1]["name"] == "x" and calls[-1]["token"] == "good"


def test_listing_tools_take_the_agents_view(hubd, github, monkeypatch):
    """Without a repository, a tool lists what an agent may see, not what the dashboard shows you."""
    seen = []

    async def agent_issues(*args):
        seen.append("issues")
        return []

    async def agent_prs(*args):
        seen.append("prs")
        return []
    monkeypatch.setattr(github, "agent_issues", agent_issues)
    monkeypatch.setattr(github, "agent_prs", agent_prs)
    mcp = tools.build(github, FakeDocs())
    asyncio.run(mcp._tool_manager.call_tool("list_issues", {}, None))
    asyncio.run(mcp._tool_manager.call_tool("list_prs", {}, None))
    assert seen == ["issues", "prs"]


def test_lan_without_tls_is_refused(monkeypatch, capsys):
    monkeypatch.setenv("HUB_BIND", "192.168.1.5")
    monkeypatch.delenv("HUB_TLS_CERT", raising=False)
    monkeypatch.delenv("HUB_TLS_KEY", raising=False)
    assert asyncio.run(main.run()) == 2
    assert "without TLS" in capsys.readouterr().err


def test_rollup_of_sub_issues():
    from hub.github import _rollup_subs, _run_mark
    rows = _rollup_subs([{"state": "CLOSED", "repository": {"name": "boot"}}, {"state": "OPEN", "repository": {"name": "boot"}},
                         {"state": "OPEN", "repository": {"name": "docs"}}])
    assert rows == [{"repo": "boot", "done": 1, "total": 2}, {"repo": "docs", "done": 0, "total": 1}]
    assert _run_mark({"status": "in_progress"}) == "run"
    assert _run_mark({"status": "completed", "conclusion": "success"}) == "pass"
    assert _run_mark({"status": "completed", "conclusion": "failure"}) == "fail"
    assert _run_mark({"status": "completed", "conclusion": "cancelled"}) == "fail"


# --- review threads ------------------------------------------------------------------------------
THREADS = {"repository": {"pullRequest": {"reviewThreads": {"nodes": [{
    "id": "PRRT_1", "isResolved": False, "isOutdated": True, "path": "a.c", "line": 88, "diffSide": "RIGHT",
    "comments": {"nodes": [{"author": None, "body": "Fix", "createdAt": "2026-01-01T00:00:00Z", "url": "u", "diffHunk": "@@"}]}}]}}}}


def thread_hubd():
    h = FakeHubd()
    seen = []

    async def graphql(name, **variables):
        seen.append((name, variables))
        return THREADS if name == "pr_threads" else {"addPullRequestReviewThreadReply": {"comment": {"url": "posted"}}}
    h.graphql = graphql
    return h, seen


def test_threads_are_read_from_github_and_shaped():
    h, seen = thread_hubd()
    rows = asyncio.run(GitHub(h, CONFIG).pr_threads("hub", 5))
    assert seen == [("pr_threads", {"repo": "hub", "number": 5})]
    assert rows == [{"id": "PRRT_1", "resolved": False, "outdated": True, "path": "a.c", "line": 88, "side": "RIGHT",
                     "comments": [{"author": None, "body": "Fix", "createdAt": "2026-01-01T00:00:00Z", "url": "u", "hunk": "@@"}]}]


def test_a_pull_request_that_isnt_there_has_no_threads():
    h, _ = thread_hubd()

    async def nothing(name, **variables):
        return {"repository": {"pullRequest": None}}
    h.graphql = nothing
    assert asyncio.run(GitHub(h, CONFIG).pr_threads("hub", 5)) == []


def test_resolving_and_replying_go_through_named_documents():
    h, seen = thread_hubd()
    g = GitHub(h, CONFIG)
    assert asyncio.run(g.resolve_thread("hub", 5, "PRRT_1"))["resolved"] is True
    asyncio.run(g.resolve_thread("hub", 5, "PRRT_1", False))
    assert asyncio.run(g.reply_thread("hub", 5, "PRRT_1", "done"))["url"] == "posted"
    assert [s[0] for s in seen] == ["thread_resolve", "thread_unresolve", "thread_reply"]
    assert seen[2][1] == {"threadId": "PRRT_1", "body": "done"}


@pytest.mark.parametrize("thread,body", [("a b", "x"), (None, "x"), ("T" * 201, "x"), ("T", ""), ("T", "   "), ("T", None)])
def test_a_bad_thread_or_empty_reply_is_refused(thread, body):
    h, seen = thread_hubd()
    with pytest.raises(BadRequest):
        asyncio.run(GitHub(h, CONFIG).reply_thread("hub", 5, thread, body))
    assert seen == []


def test_agents_can_read_threads_and_not_change_them(hubd, github):
    listed = {t.name: t for t in asyncio.run(tools.build(github, FakeDocs()).list_tools())}
    assert listed["get_pr_threads"].annotations.read_only_hint is True
    assert not {"resolve_thread", "reply_thread"} & set(listed)


# --- what a session sees -----------------------------------------------------------------------
def listed_for(scope):
    plain = Hubd("/nonexistent")

    async def call(**request):
        return {"ok": True, "scope": scope}
    plain.call = call
    headers = {"authorization": "Bearer session-token", "accept": "application/json, text/event-stream"}
    with TestClient(main.agent_app(plain, GitHub(plain, CONFIG), FakeDocs(), 9095), base_url="http://127.0.0.1:9095") as client:
        reply = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=headers)
    return {t["name"]: t for t in reply.json()["result"]["tools"]}


def test_a_session_sees_only_the_tools_it_can_call():
    assert set(listed_for({"session": "s", "tools": ["get_pr", "docs_search"], "persona": "x"})) == {"get_pr", "docs_search"}
    assert listed_for({"session": "s", "tools": [], "persona": "x"}) == {}


def test_a_general_token_sees_every_tool():
    assert {"merge_pr", "overview"} <= set(listed_for({"session": None, "tools": None, "persona": None}))
    assert {"merge_pr", "overview"} <= set(listed_for(None))


@pytest.mark.parametrize("step", ["plan", "run"])
def test_notes_and_pins_go_through_to_hubd(client, hubd, step):
    signed_in(client)
    calls = []
    real = hubd.call

    async def call(**request):
        if request["op"] == f"agent.{step}":
            calls.append(request)
            return {"ok": True}
        return await real(**request)
    hubd.call = call
    pins = [{"kind": "ref", "label": "hub#1"}]
    client.post(f"/api/agents/{step}", json={"action": "pr-review", "repo": "hub", "number": 1, "notes": "n", "pins": pins}, headers=ORIGIN)
    assert calls[-1]["notes"] == "n" and calls[-1]["pins"] == pins


def test_spawn_session_goes_to_hubd_under_the_sessions_token(github, hubd):
    async def go():
        hubd_client.CALLER.set("session-token")
        return await github.spawn_session("pr-review", "boot", 5)
    original = hubd.call

    async def call(**request):
        assert request == {"op": "started.spawn", "agent_token": "session-token", "action": "pr-review", "repo": "boot", "number": 5}
        return {"name": "pr-review-boot-5"}
    hubd.call = call
    assert asyncio.run(go()) == {"started": "pr-review-boot-5"}
    hubd.call = original


def test_typed_words_go_only_to_say_and_a_button_says_its_own():
    seen = []

    class Hubd(FakeHubd):
        async def call(self, **request):
            if not request["op"].startswith("agent."):
                return await super().call(**request)
            seen.append(request)
            return {"ok": True, "sent": True}
    client = TestClient(web.build(Hubd(), None, FakeDocs(), secure_cookie=False, allowed_hosts={"testserver"}))
    signed_in(client)
    body = {"name": "steward", "button": "status", "kind": "run", "selection": "hub#1", "text": "my own words"}
    assert client.post("/api/agents/press", json=body, headers=ORIGIN).status_code == 200
    press = next(r for r in seen if r["op"] == "agent.press")
    assert (press["name"], press["button"], press["kind"], press["selection"]) == ("steward", "status", "run", "hub#1")
    assert "text" not in press
    # Typed words have their own route (004 FR-008), and carry only the name, the words and where.
    assert client.post("/api/agents/say", json={**body, "where": "Work"}, headers=ORIGIN).status_code == 200
    say = next(r for r in seen if r["op"] == "agent.say")
    assert (say["name"], say["text"], say["where"]) == ("steward", "my own words", "Work")
    assert not {"button", "kind", "selection"} & set(say)
    assert client.post("/api/agents/send", json=body, headers=ORIGIN).status_code == 400


def test_the_page_says_where_it_shows_a_session():
    seen = []

    class Hubd(FakeHubd):
        async def call(self, **request):
            if not request["op"].startswith("agent."):
                return await super().call(**request)
            seen.append(request)
            return {"ok": True, "view": {"mode": request["mode"], "where": request["where"], "ref": request.get("ref")}}
    client = TestClient(web.build(Hubd(), None, FakeDocs(), secure_cookie=False, allowed_hosts={"testserver"}))
    body = {"name": "s1", "mode": "embedded", "where": "Work", "ref": "boot#5", "text": "not this"}
    assert client.post("/api/agents/view", json=body, headers=ORIGIN).status_code == 401
    signed_in(client)
    assert client.post("/api/agents/view", json=body).status_code == 403  # same origin only
    reply = client.post("/api/agents/view", json=body, headers=ORIGIN)
    assert reply.status_code == 200 and reply.json()["view"]["mode"] == "embedded"
    view = next(r for r in seen if r["op"] == "agent.view")
    assert (view["name"], view["mode"], view["where"], view["ref"]) == ("s1", "embedded", "Work", "boot#5") and "text" not in view


def test_a_graphql_call_says_which_session_made_it():
    seen = []

    class Client(hubd_client.Hubd):
        def __init__(self):
            pass

        async def call(self, **request):
            seen.append(request)
            return {"code": 0, "stdout": '{"data": {}}', "stderr": ""}

    async def go():
        hubd_client.CALLER.set("the-session")
        await Client().graphql("project_move", itemId="x")
    asyncio.run(go())
    assert seen[0]["agent_token"] == "the-session"


def test_what_sessions_ask_goes_to_hubd_with_a_login():
    seen = []

    class Hubd(FakeHubd):
        async def call(self, **request):
            if not request["op"].startswith("ask."):
                return await super().call(**request)
            seen.append(request)
            return {"ok": True, "ask": {"id": 3}} if request["op"] == "ask.answer" else {"ok": True, "open": [], "answered": []}
    client = TestClient(web.build(Hubd(), None, FakeDocs(), secure_cookie=False, allowed_hosts={"testserver"}))
    assert client.get("/api/asks").status_code == 401
    assert client.post("/api/asks/a3/answer", json={"verdict": "allow"}, headers=ORIGIN).status_code == 401
    signed_in(client)
    assert client.get("/api/asks").json() == {"open": [], "answered": []}
    body = {"verdict": "deny", "reason": "later", "answers": None, "extra": "x"}
    assert client.post("/api/asks/a3/answer", json=body, headers=ORIGIN).json() == {"id": 3}
    answer = seen[-1]
    assert (answer["op"], answer["id"], answer["verdict"], answer["reason"], answer["token"]) == ("ask.answer", "a3", "deny", "later", "good")
    assert "extra" not in answer


ran = []


def tool_server_replies(granted, body=None):
    """granted: how many calls have your yes."""
    plain = Hubd("/nonexistent")
    asked = []
    left = [int(granted)]

    async def call(**request):
        if request["op"] == "ask.grant_use":
            asked.append(request)
            if left[0] > 0:
                left[0] -= 1
                return {"ok": True}
            return {"ok": False, "refused": True, "error": "you weren't allowed"}
        if request["op"] != "auth.check_agent":
            ran.append(request)
            return {"ok": True, "code": 0, "stdout": "https://github.com/GlassineOS/boot/issues/1#issuecomment-1\n", "stderr": ""}
        return {"ok": True, "scope": {"session": "steward", "tools": ["comment_issue"], "persona": "steward", "asks_first": ["comment_issue"]}}
    plain.call = call
    headers = {"authorization": "Bearer session-token", "accept": "application/json, text/event-stream"}
    arguments = {"repo": "boot", "number": 1, "body": "x"}
    with TestClient(main.agent_app(plain, GitHub(plain, CONFIG), FakeDocs(), 9095), base_url="http://127.0.0.1:9095") as client:
        reply = client.post("/mcp", json=body or {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "comment_issue", "arguments": arguments}}, headers=headers)
    return reply, asked, arguments, ran


def test_the_tool_server_refuses_a_write_without_your_yes():
    ran.clear()
    reply, asked, arguments, done = tool_server_replies(False)
    assert "you weren't allowed" in reply.json()["error"]["message"]
    assert asked == [{"op": "ask.grant_use", "agent_token": "session-token", "tool": "comment_issue", "arguments": arguments}]
    assert done == []


def test_the_tool_server_runs_a_write_you_allowed_with_its_arguments():
    ran.clear()
    reply, asked, _arguments, done = tool_server_replies(1)
    assert "error" not in reply.json() and len(asked) == 1
    assert [r for r in done if r["op"] == "gh" and "comment" in r["argv"] and "boot" in " ".join(r["argv"])], done


def test_a_batch_cant_stretch_one_yes_to_two_calls():
    ran.clear()
    arguments = {"repo": "boot", "number": 1, "body": "x"}
    one = lambda i: {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": "comment_issue", "arguments": arguments}}
    reply, asked, _arguments, done = tool_server_replies(1, body=[one(1), one(2)])
    assert "you weren't allowed" in reply.json()["error"]["message"] and len(asked) == 2
    assert done == []


def test_merge_pr_passes_on_the_head_it_names(github, hubd):
    asyncio.run(github.merge_pr("boot", 1, "squash", False, HEAD))
    assert "--match-head-commit" in hubd.commands[-1][0] and HEAD in hubd.commands[-1][0]
    assert hubd.logins[-1] is None, "a tool call has no login"


@pytest.mark.parametrize("head", [None, "", "abc", "--admin", HEAD.upper(), HEAD + "0", 7])
def test_merge_pr_wont_go_without_a_full_head(github, hubd, head):
    with pytest.raises(BadRequest):
        asyncio.run(github.merge_pr("boot", 1, "squash", False, head))
    assert not hubd.commands


def test_a_merge_from_the_page_carries_the_head_and_the_login(client, hubd):
    signed_in(client)
    assert client.post("/api/prs/boot/1/merge", json={"method": "squash", "head": HEAD}, headers=ORIGIN).status_code == 200
    argv = hubd.commands[-1][0]
    assert argv[argv.index("--match-head-commit") + 1] == HEAD and hubd.logins[-1] == "good"


def test_a_page_from_before_the_change_is_refused_a_merge(client, hubd):
    signed_in(client)
    r = client.post("/api/prs/boot/1/merge", json={"method": "squash"}, headers=ORIGIN)
    assert r.status_code == 400 and "reload the page" in r.json()["error"]
    assert not hubd.commands


@pytest.mark.parametrize("pr, threads, words", [
    ({"checks": "passing", "reviewDecision": "APPROVED"}, 0, []),
    ({"checks": "pending", "reviewDecision": "APPROVED"}, 0, ["checks are still running"]),
    ({"checks": "failing", "reviewDecision": "APPROVED"}, 0, ["checks have failed"]),
    ({"checks": "failing", "reviewDecision": None}, 1, ["checks have failed", "not approved yet", "1 review thread open"]),
    ({"checks": "none", "reviewDecision": "APPROVED"}, 0, []),
    ({"checks": "passing", "reviewDecision": "REVIEW_REQUIRED"}, 0, ["not approved yet"]),
    ({"checks": "passing", "reviewDecision": ""}, None, ["not approved yet"]),
    ({"checks": "passing", "reviewDecision": "CHANGES_REQUESTED"}, 0, ["changes were requested"]),
    ({"checks": "passing", "reviewDecision": "APPROVED"}, 1, ["1 review thread open"]),
    ({"checks": "pending", "reviewDecision": None}, 3, ["checks are still running", "not approved yet", "3 review threads open"]),
])
def test_merge_blockers_name_each_reason(pr, threads, words):
    from hub.github import merge_blockers
    assert [b["why"] for b in merge_blockers(pr, threads)] == words


def _open_pr(**extra):
    return json.dumps({"number": 4, "title": "t", "state": "OPEN", "headRefOid": HEAD, "baseRefName": "main", "statusCheckRollup": [],
                       "reviewDecision": "APPROVED", "files": [], "labels": [], **extra})


def test_an_open_pr_says_how_far_behind_it_is_from_compare(github, hubd):
    hubd.answers["pr view 4"] = _open_pr()
    hubd.answers["api repos/GlassineOS/boot/compare/main..."] = json.dumps({"behind_by": 3, "ahead_by": 1})
    row = asyncio.run(github.pr_page("boot", 4))
    assert row["behind_by"] == 3 and row["open_threads"] == 0
    assert ["api", f"repos/GlassineOS/boot/compare/main...{HEAD}"] in [c[0] for c in hubd.commands]
    assert [b["why"] for b in row["merge_blockers"]] == [], "no checks, approved, no threads: nothing stops the merge"


def test_a_failed_compare_leaves_behind_unknown(github, hubd):
    hubd.answers["pr view 4"] = _open_pr()
    hubd.answers["api repos/GlassineOS/boot/compare"] = GhError("Not Found")
    assert asyncio.run(github.pr_page("boot", 4))["behind_by"] is None


def test_a_closed_pr_asks_nothing_more(github, hubd):
    hubd.answers["pr view 4"] = _open_pr(state="MERGED", mergedBy={"login": "moritz"})
    row = asyncio.run(github.pr_page("boot", 4))
    assert "behind_by" not in row and row["mergedBy"]["login"] == "moritz"
    assert not any(c[0][0] == "api" for c in hubd.commands)


def test_pr_files_marks_large_files_and_doesnt_guess_at_binary_ones(github, hubd):
    hubd.answers["pr view 4"] = _open_pr(files=[{"path": "a.py", "additions": 10, "deletions": 2},
                                                  {"path": "big.json", "additions": 390, "deletions": 11},
                                                  {"path": "moved.py", "additions": 0, "deletions": 0}])
    files = asyncio.run(github.pr_files("boot", 4))
    # #37 review 5: a rename or a mode change has no counted lines either, so it is not "binary", and its diff can be shown
    assert [(f["path"], f["large"]) for f in files] == [("a.py", False), ("big.json", True), ("moved.py", False)]


def test_labels_reopen_and_assign_me_go_out_with_the_login(client, hubd):
    signed_in(client)
    hubd.answers["pr view 4"] = json.dumps({"labels": [{"name": "bug"}]})
    hubd.answers["api repos/GlassineOS/boot/issues/7"] = json.dumps({"title": "t", "body": "", "assignees": [{"login": "moritz"}]})
    r = client.post("/api/prs/boot/4/labels", json={"add": ["bug"], "remove": ["wip"]}, headers=ORIGIN)
    assert r.status_code == 200 and r.json() == {"labels": ["bug"]}
    edit = next(c[0] for c in hubd.commands if c[0][:2] == ["pr", "edit"])
    assert edit == ["pr", "edit", "4", "-R", "GlassineOS/boot", "--add-label", "bug", "--remove-label", "wip"]
    assert client.post("/api/prs/boot/4/reopen", json={}, headers=ORIGIN).status_code == 200
    assert client.post("/api/issues/boot/7/labels", json={"add": ["x"]}, headers=ORIGIN).status_code == 200
    r = client.post("/api/issues/boot/7/assign-me", json={}, headers=ORIGIN)
    assert r.status_code == 200 and r.json() == {"assignees": ["moritz"]}
    assert ["issue", "edit", "7", "-R", "GlassineOS/boot", "--add-assignee", "@me"] in [c[0] for c in hubd.commands]
    writes = [login for (argv, _), login in zip(hubd.commands, hubd.logins) if argv[:2] in (["pr", "edit"], ["pr", "reopen"], ["issue", "edit"])]
    assert writes == ["good"] * 4, "every write the work item makes carries the page's login"


def test_the_repository_labels_are_read_from_the_api(client, hubd):
    signed_in(client)
    # gh --paginate prints one array per page, run together
    page = lambda *names: json.dumps([{"name": n, "color": "d73a4a", "description": None, "id": 1} for n in names])
    hubd.answers["api --paginate repos/GlassineOS/boot/labels?per_page=100"] = page("bug") + page("later") + "\n"
    assert client.get("/api/labels/boot").json() == [{"name": n, "color": "d73a4a", "description": ""} for n in ("bug", "later")]


def test_the_failed_step_marks_its_error_lines(client, hubd):
    signed_in(client)
    hubd.answers["api repos/GlassineOS/boot/actions/runs/9/jobs"] = json.dumps({"jobs": [
        {"name": "lint", "conclusion": "success", "steps": []},
        {"name": "test", "conclusion": "failure", "html_url": "https://github.com/GlassineOS/boot/actions/runs/9/job/1",
         "steps": [{"name": "Set up", "conclusion": "success"}, {"name": "Run tests", "conclusion": "failure"}]}]})
    hubd.answers["run view 9"] = ("test\tSet up\t2026-11-06T10:00:00.0000000Z ok\n"
                                  "test\tRun tests\t\ufeff2026-11-06T10:00:01.0000000Z ^[[36;1mcollected 3 items^[[0m\n"
                                  "test\tRun tests\t2026-11-06T10:00:02.0000000Z FAILED tests/test_a.py::test_x\n"
                                  "test\tRun tests\t2026-11-06T10:00:03.0000000Z ##[error]Process completed with exit code 1.\n")
    r = client.get("/api/runs/boot/9/failed-step").json()
    assert r["job"] == "test" and r["step"] == "Run tests" and r["log_url"].endswith("/job/1")
    assert [(l["n"], l["text"], l["error"]) for l in r["lines"]] == [
        (1, "collected 3 items", False), (2, "FAILED tests/test_a.py::test_x", True), (3, "##[error]Process completed with exit code 1.", True)]


def test_a_run_with_no_failed_job_has_no_step(client, hubd):
    signed_in(client)
    hubd.answers["api repos/GlassineOS/boot/actions/runs/9/jobs"] = json.dumps({"jobs": [{"name": "lint", "conclusion": "success"}]})
    assert client.get("/api/runs/boot/9/failed-step").json() == {"job": None, "step": None, "lines": [], "log_url": None}


def test_the_merge_button_sends_the_head_it_showed():
    script = (Path(__file__).resolve().parents[1] / "app" / "hub" / "static" / "app.js").read_text()
    assert "/merge`, { method, head: data.headRefOid })" in script


def _app_js():
    return (Path(__file__).resolve().parents[1] / "app" / "hub" / "static" / "app.js").read_text()


def test_needs_you_is_one_modal_with_decisions_go_and_grants_in_it():
    """A static check: the page isn't run here. Asks, decisions and new work are one Feed in a modal; the Go and
    "I've got the device" are in it, and the old pages are gone, their addresses opening it with the matching filter."""
    script = _app_js()
    nav = re.search(r"const NAV = \[(.*?)\];", script)[1]
    assert '"decisions"' not in nav and '"shells", "Sessions"' in nav
    for gone in ("function DecisionsPage(", "function Inbox(", "function ActiveDecisions(", "decisions: DecisionsPage", "ASK_FILTERS", 'tab: "needs"', 'tab: "active"'):
        assert gone not in script, gone
    modal = _component(script, "NeedsYouModal")
    assert "<${GoPanel} asks=${asks} />" in modal and "<${Feed} " in modal and "useModal(ref);" in modal
    assert '["grants", "Active grants"]' in script and '["decisions", "Decisions"]' in script and '["settled", "Settled"]' in script
    assert "handled in this view" in modal and "<select value=${session}" in modal
    feed = _component(script, "Feed")
    assert feed.index("Blocking") < feed.index("Decisions asked for") < feed.index("Results ready")
    assert '["all", "All"], ["steward", "The Steward"], ["others", "Other sessions"]' in script
    # The old addresses open it: the Decisions page with every decision, Active with the grants.
    assert 'route.path === "decisions" ? "decisions"' in script and 'route.query.tab === "active" ? "grants"' in script
    assert 'api("interactions")' in script and 'api("asks")' not in script and 'api("decisions")' not in script, "one poll"
    assert 'api("new-work")' in script, "LaunchModal and SetAside read the Launch records"
    assert 'post("device/holding"' in script and 'post("decisions", { kind: "go"' in script, "the same login-checked routes"
    for card in ("Ask", "DecisionRow", "SuggestedSession", "WorkWaiting"):
        assert "answerAt(" in _component(script, card), f"{card} answers through interaction.answer, saying where"
    assert "GoPanel" not in _component(script, "DeviceCard") and 'needsYou({ filter: "grants" })' in _component(script, "DeviceCard")


def test_the_header_has_its_views_needs_you_new_work_and_the_meter():
    """A static check: the page isn't run here. FR-082-FR-086a, 007 FR-003, and the old addresses still land somewhere."""
    script = _app_js()
    nav = re.search(r"const NAV = \[(.*?)\];", script)[1]
    assert re.findall(r'\["(\w+)", "([^"]+)"\]', nav) == [("overview", "Overview"), ("roadmap", "Roadmap"), ("work", "Work"),
                                                       ("knowledge", "Knowledge"), ("notes", "Notes"), ("shells", "Sessions"),
                                                       ("workflows", "Workflows"), ("apps", "Apps")]
    views = re.search(r"const views = \{(.*?)\};", script)[1]
    assert "knowledge: Knowledge" in views and "notes: NotesPage" in views and "device" not in views and "docs" not in views
    for gone in ("function DeviceView(", "function DocsTabs(", "function Docs(", "function Budget(", "nav-count"):
        assert gone not in script, gone
    # Old addresses: the Work pages are tabs, Docs is Knowledge (its notes tab is Notes), Device is Overview's card.
    moved = _component(script, "movedRoute")
    assert 'route.path === "docs") return { path: q.tab === "notes" ? "notes" : "knowledge"' in moved
    assert 'route.path === "device") return { path: "overview"' in moved
    assert 'const OLD_WORK_PAGES = new Set(["issues", "prs", "actions", "queue"])' in script
    assert '["queue", "Queue"]' in script and 'query.tab === "queue" ? html`<${WorkQueue} />`' in script
    # Needs you: yellow (data-waits) only when something blocks, outlined while anything waits, plain at none.
    button = _component(script, "NeedsButton")
    assert 'c.blocking > 0 ? "blocking" : c.pending > 0 ? "pending" : "none"' in script and "const state = needsState(c);" in button
    assert 'data-waits=${state === "blocking" ? "" : undefined}' in button and "aria-label=${needsLabel(asks)}" in button
    css = (Path(__file__).resolve().parents[1] / "app" / "hub" / "static" / "style.css").read_text()
    assert '.needs-open[data-waits]' in css and '.top .needs-open[data-state="none"]' in css
    assert ".top nav a[aria-current] { background: var(--highlight)" not in css, "yellow is only for what waits for you"
    hub = _component(script, "Hub")
    assert "<${NeedsButton} asks=${asks} />" in hub and 'const newWork = () => launch({ from: { view: SEEN_SCREEN[here] || "Overview" } });' in hub
    assert 'class="primary new-work" onClick=${newWork}>＋ New work</button>' in hub
    assert "<${UsageMeter} />" in hub and "host.hubd" in hub and "hubd can't be reached" in hub and 'api("host"), [], 15000' in hub
    overview = _component(script, "Overview")
    assert "<${NeedsYouCard} asks=${asks} />" in overview and "<${BudgetStat} />" in overview and "<${DeviceCard} asks=${asks} />" in overview
    assert "ApiBudget" not in script and "function NeedsYou(" not in script, "the budget is a stat now, and Needs you is a card"
    meter = _component(script, "UsageMeter")
    assert 'api("usage")' in meter and '" · low"' in meter and '"not known"' in meter and "aria-label=${label}" in meter
    # The Steward is told where the person is, in the screens hubd knows.
    seen = re.search(r"const SEEN_SCREEN = \{(.*?)\};", script)[1]
    assert 'knowledge: "Knowledge"' in seen and 'notes: "Notes"' in seen and "Device" not in seen and "Decisions" not in seen
    assert 'tab === "queue") return { screen: "Queue"' in _component(script, "seenFrom")


def test_the_header_reads_the_hubd_address_and_the_usage(monkeypatch):
    class Hubd(FakeHubd):
        async def call(self, **request):
            if request["op"] == "usage.status":
                self.commands.append(("usage.status", request))
                return {"ok": True, "known": True, "used": 0.85, "low": True, "says": "85% of the rate limit used, low", "resets": 1, "source": "rate limit", "extra": "x"}
            return await super().call(**request)
    hubd = Hubd()
    client = TestClient(web.build(hubd, None, FakeDocs(), secure_cookie=False, allowed_hosts={"testserver"}))
    assert client.get("/api/usage").status_code == 401
    signed_in(client)
    # the one answer that needs no login, for deploy/update.sh: that it's up, and which commit it was built from
    assert client.get("/healthz").json() == {"ok": True, "commit": None}
    monkeypatch.setenv("HUB_COMMIT", "abc123")
    assert client.get("/healthz").json() == {"ok": True, "commit": "abc123"}
    host = client.get("/api/host").json()
    assert host["hubd"] == "/run/user/1000/glassine-hub/hubd.sock"
    # hubd's checks, then the app's own
    assert [c["id"] for c in host["checks"]][:1] == ["tmux"] and {"hubd_link", "onnxruntime"} <= {c["id"] for c in host["checks"]}
    usage = client.get("/api/usage").json()
    assert usage["low"] is True and "extra" not in usage and hubd.commands[-1][1]["token"] == "good"


def test_interactions_need_a_login_and_answers_the_same_origin():
    seen = []

    class Hubd(FakeHubd):
        async def call(self, **request):
            if request["op"].startswith("interaction."):
                seen.append(request)
                if request["op"] == "interaction.list":
                    return {"ok": True, "items": [], "grants": [], "counts": {"pending": 0, "blocking": 0, "by_kind": {}, "longest_wait": 0}, "holding": None}
                return {"ok": True, "item": {"id": request["id"], "status": "allowed"}}
            return await super().call(**request)
    client = TestClient(web.build(Hubd(), None, FakeDocs(), secure_cookie=False, allowed_hosts={"testserver"}))
    assert client.get("/api/interactions").status_code == 401
    assert client.post("/api/interactions/a:x/answer", json={"verdict": "allow"}, headers=ORIGIN).status_code == 401
    signed_in(client)
    listed = client.get("/api/interactions?session=steward")
    assert listed.status_code == 200 and set(listed.json()) == {"items", "grants", "counts", "holding"}
    assert seen[-1]["session"] == "steward"
    assert client.post("/api/interactions/a:x/answer", json={"verdict": "allow"}).status_code == 403, "same origin only"
    before = len(seen)
    other = client.post("/api/interactions/a:x/answer", json={"verdict": "allow"}, headers={"origin": "http://evil.example"})
    assert other.status_code == 403 and len(seen) == before, "another origin is refused before hubd"
    body = {"verdict": "approve", "words": "go on", "scope": {"actions": ["reboot"]}, "ends": {"runs": 1}, "where": "Needs you", "token": "not this"}
    reply = client.post("/api/interactions/d-0123456789ab/answer", json=body, headers=ORIGIN)
    assert reply.status_code == 200 and reply.json() == {"item": {"id": "d-0123456789ab", "status": "allowed"}}
    sent = seen[-1]
    assert (sent["op"], sent["id"], sent["verdict"], sent["where"], sent["ends"]) == ("interaction.answer", "d-0123456789ab", "approve", "Needs you", {"runs": 1})
    assert sent["token"] == "good", "the login's token, never one from the body"


def test_the_merge_tool_makes_the_head_required(github):
    mcp = tools.build(github, FakeDocs())
    merge = next(t for t in asyncio.run(mcp.list_tools()) if t.name == "merge_pr")
    assert "head" in merge.input_schema["required"]


def test_the_device_view_goes_through_a_login_and_the_tool_through_a_token(client, hubd, github):
    assert client.get("/api/device").status_code == 401
    signed_in(client)
    reply = client.get("/api/device").json()
    assert reply["devices"][0]["lines"] and reply["only"].startswith("Only `mkdir`") and "says" not in reply
    assert hubd.commands[-1][1]["token"] == "good"
    token = hubd_client.CALLER.set("session")
    try:
        assert asyncio.run(github.device_status("na1")) == {"says": "na1: Free when last reported, just now."}
    finally:
        hubd_client.CALLER.reset(token)
    assert hubd.commands[-1][1]["agent_token"] == "session" and hubd.commands[-1][1]["device"] == "na1" and "token" not in hubd.commands[-1][1]


def test_what_you_ask_of_a_device_goes_with_the_login_and_the_picture_is_not_cached(client, hubd):
    for move in ("refresh", "shot", "break"):
        assert client.post(f"/api/device/{move}", json={"device": "na1"}, headers=ORIGIN).status_code == 401
    signed_in(client)
    assert client.post("/api/device/shot", json={"device": "na1"}).status_code == 403, "same origin"
    reply = client.post("/api/device/shot", json={"device": "na1"}, headers=ORIGIN)
    assert reply.status_code == 200 and reply.headers["cache-control"] == "no-store"
    assert reply.json() == {"words": "w", "png": "iVBO", "at": 5.0, "device": "na1"}
    assert hubd.commands[-1] == ("device.shot", {"op": "device.shot", "token": "good", "device": "na1"})
    assert client.post("/api/device/break", json={"device": "na1", "why": "gone"}, headers=ORIGIN).status_code == 200
    assert hubd.commands[-1][1]["why"] == "gone" and "agent_token" not in hubd.commands[-1][1]
    assert client.post("/api/device/refresh", json={"device": "na1", "why": "x"}, headers=ORIGIN).status_code == 200
    assert "why" not in hubd.commands[-1][1]
    held = client.post("/api/device/shot", json={"device": "held"}, headers=ORIGIN)
    assert held.status_code >= 400 and "Held by a6" in held.json()["error"]
    before = len(hubd.commands)
    for body in ({}, {"device": 5}, {"device": None}):
        assert client.post("/api/device/refresh", json=body, headers=ORIGIN).status_code == 400
    assert client.post("/api/device/format", json={"device": "na1"}, headers=ORIGIN).status_code == 400
    assert len(hubd.commands) == before
    assert client.get("/api/device/shot").status_code in (404, 405), "a picture is never fetched by a link"


def test_device_status_is_read_only_and_only_a_full_session_sees_it():
    assert listed_for({"session": None, "tools": None, "persona": None})["device_status"]["annotations"]["readOnlyHint"] is True
    assert "device_status" not in listed_for({"session": "s", "tools": ["get_pr"], "persona": "x"})


def test_decisions_on_the_page_go_with_the_login(client, hubd):
    assert client.get("/api/decisions").status_code == 401
    assert client.post("/api/decisions", json={}, headers=ORIGIN).status_code == 401
    signed_in(client)
    assert client.post("/api/decisions", json={"kind": "go"}).status_code == 403, "same origin"
    assert client.get("/api/decisions").json()["holding"]["words"] == "words"
    assert client.post("/api/decisions", json={"kind": "go", "words": "w", "scope": {"actions": ["reboot"]}, "ends": {"runs": 1}}, headers=ORIGIN).status_code == 200
    assert hubd.commands[-1][0] == "decision.add" and hubd.commands[-1][1]["token"] == "good"
    assert client.post("/api/decisions/d-1/approve", json={"words": "yes"}, headers=ORIGIN).status_code == 200
    assert hubd.commands[-1][0] == "decision.approve" and hubd.commands[-1][1]["id"] == "d-1" and hubd.commands[-1][1]["token"] == "good"
    assert client.post("/api/decisions/d-1/nonsense", json={}, headers=ORIGIN).status_code == 400
    assert client.post("/api/device/holding", json={"holding": True}, headers=ORIGIN).json() == {"holding": {"holding": True, "words": "words"}, "ended": 2}
    assert client.post("/api/device/holding", json={"holding": False}, headers=ORIGIN).json()["holding"]["holding"] is False
    before = len(hubd.commands)
    for body in ({}, {"holding": "true"}, {"holding": None}, {"holding": 0}):
        assert client.post("/api/device/holding", json=body, headers=ORIGIN).status_code == 400, body
    assert len(hubd.commands) == before, "a body that says nothing doesn't press Done"


def queue_store():
    store = WorkStore(":memory:")
    author = {"login": "a"}
    store.upsert({"__typename": "PullRequest", "id": "P1", "number": 7, "title": "A PR", "body": "Set: fix, 1 of 1\nTested: host\nSee #2", "state": "OPEN", "isDraft": False, "url": "u",
                  "createdAt": "2026-01-01T00:00:00Z", "updatedAt": "2026-01-01T00:00:00Z", "headRefName": "fix", "baseRefName": "main", "headRefOid": "a" * 40, "reviewDecision": "APPROVED",
                  "mergeable": "MERGEABLE", "author": author, "repository": {"name": "hub"}, "labels": {"nodes": []}, "assignees": {"nodes": []}, "comments": {"totalCount": 0, "nodes": []},
                  "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "SUCCESS"}}}]}})
    for number, label in ((2, "blocks-merge"), (3, "bug")):
        store.upsert({"__typename": "Issue", "id": f"I{number}", "number": number, "title": f"Issue {number}", "body": "Why", "state": "OPEN", "url": "u", "createdAt": "2026-01-01T00:00:00Z",
                      "updatedAt": "2026-01-01T00:00:00Z", "author": author, "repository": {"name": "hub"}, "labels": {"nodes": [{"name": label, "color": "", "description": ""}]},
                      "assignees": {"nodes": []}, "comments": {"totalCount": 0, "nodes": []}})
    store.put("synced_at", "100.0")
    return store


def test_the_queue_goes_with_the_login_and_says_so_before_a_sync(client, hubd, github):
    assert client.get("/api/queue").status_code == 401
    client.post("/api/login", json={"user": "u", "password": "right"}, headers=ORIGIN)
    answer = client.get("/api/queue").json()
    assert answer["ready"] is False and "hasn't synced" in answer["says"]
    assert hubd.commands[-1][1]["token"] == "good", "your decisions, by your login"


def test_the_queue_reads_the_store_and_asks_github_nothing(client, hubd, github):
    client.post("/api/login", json={"user": "u", "password": "right"}, headers=ORIGIN)
    github.store = queue_store()
    github.sync = type("Sync", (), {"ready": lambda self: True, "status": lambda self: {"synced_at": 100.0}, "wake": lambda self: None})()
    hubd.commands.clear()
    answer = client.get("/api/queue").json()
    assert [c[0] for c in hubd.commands] == ["decision.list"], "no gh, and nothing else"
    row = answer["sets"][0]["rows"][0]
    assert answer["ready"] and answer["synced_at"] == 100.0 and answer["sets"][0]["name"] == "fix"
    assert (row["repo"], row["number"], row["head"], row["next"], row["tested"]) == ("hub", 7, "a" * 40, True, "It says: host")
    assert row["reviews"] == "Approved by a reviewer" and row["approval"]["state"] == "none", "GitHub's review isn't yours"
    assert [b["number"] for b in row["blockers"]] == [2]
    assert [b["number"] for b in answer["blockers"]] == [2], "only what carries the label"
    assert client.post("/api/queue", json={}, headers=ORIGIN).status_code == 405, "it only reads"


def test_approving_from_the_queue_is_a_decision_for_the_head_shown(client, hubd):
    client.post("/api/login", json={"user": "u", "password": "right"}, headers=ORIGIN)
    scope = {"repo": "hub", "number": 7, "head": "a" * 40}
    assert client.post("/api/decisions", json={"kind": "merge", "words": "Approved on the queue page.", "scope": scope}, headers=ORIGIN).status_code == 200
    assert hubd.commands[-1][0] == "decision.add" and hubd.commands[-1][1]["scope"] == scope and hubd.commands[-1][1]["token"] == "good"


def test_no_tool_has_the_queue():
    assert "merge_queue" not in Path(tools.__file__).read_text()


def test_notes_on_the_page_go_with_the_login(client, hubd):
    assert client.get("/api/notes").status_code == 401
    assert client.post("/api/notes/find", json={"words": "x"}, headers=ORIGIN).status_code == 401
    assert not hubd.commands, "nothing reached hubd without a login"
    client.post("/api/login", json={"user": "u", "password": "right"}, headers=ORIGIN)
    assert client.get("/api/notes").json() == {"here": False, "says": "There are no notes yet.", "indexing": False}
    assert client.post("/api/notes/find", json={"words": "x"}).status_code == 403, "same origin"
    found = client.post("/api/notes/find", json={"words": "fault", "limit": 5}, headers=ORIGIN).json()
    assert found == {"here": True, "says": "1 row from notes", "rows": [{"state": "retracted", "where": "a/b:3", "label": "c1", "text": "t"}], "total": 1, "warnings": []}
    assert hubd.commands[-1] == ("notes.find", {"op": "notes.find", "token": "good", "words": "fault", "limit": 5})
    answer = client.post("/api/notes/find", json={"words": "broken"}, headers=ORIGIN)
    assert answer.status_code == 502 and answer.json()["error"] == "the index can't be used", "said in words"


def test_the_one_tool_that_reaches_notes_goes_by_the_sessions_token():
    """notes_find goes by the calling session's own token; hubd decides (tests/test_notes.py). No other op."""
    source = Path(tools.__file__).read_text() + Path(sys.modules["hub.github"].__file__).read_text()
    assert re.findall(r'op="notes[^"]*"', source) == ['op="notes_tool.find"'] and "/api/notes" not in source
    assert 'op="notes_tool.find", agent_token=CALLER.get()' in source


def test_notes_totals_go_with_the_login(client, hubd):
    assert client.get("/api/notes/totals").status_code == 401
    client.post("/api/login", json={"user": "u", "password": "right"}, headers=ORIGIN)
    totals = client.get("/api/notes/totals").json()
    assert totals == {"here": True, "says": None, "by_label": {"current": 2}, "by_topic": {"gpu/hang": 2}, "source": "last-search", "rows": 2}


def test_notes_page_in_the_page():
    script = _app_js()
    page = _component(script, "NotesPage")
    for text in ("Keep notes useful…", "indexing", "Show ${", "That's as many as this page shows", "notesCommand(", "The notes tool failed.",
                 "The notes tool isn't here.", "<${TrustLegend} />", "Nothing matches", "Warning:"):
        assert text in page, text
    assert "location" not in page and "hash(" not in page, "what you look for stays out of the address"
    for word in ("CURRENT", "OPEN QUESTION", "HISTORY", "RETRACTED", "ARCHIVE·UNREVIEWED", "NO STATUS"):
        assert f'"{word}"' in script
    assert "Show the whole note" in _component(script, "NoteRow")
    keep = _component(script, "KeepNotesUseful")
    assert '"notes-compact"' in keep and '"notes-sweep"' in keep and "Compact…" in keep and "Sweep…" in keep
    assert 'NO_REPO = ["knowledge", "notes"]' in script
    view = _component(script, "ResultView")
    assert 'r.type === "notes"' in view and "o.command" in view and "Apply this one" in view and "Nothing is deleted" in view
    # one that may be in already runs again only once you've said it isn't there
    assert 'answer("resolve", { index: n, found: true })' in view and 'answer("resolve", { index: n, found: false })' in view
    assert 'o.state === "pending" || o.state === "failed"' in view


def test_decision_tools_send_only_the_sessions_token(hubd, github):
    token = hubd_client.CALLER.set("session")
    try:
        assert asyncio.run(github.decision_check("go", "reboot", "na1")) == {"answer": "no", "words": "No: words"}
        assert hubd.commands[-1] == ("decision.check", {"op": "decision.check", "agent_token": "session", "kind": "go", "actions": "reboot", "target": "na1"})
        assert asyncio.run(github.decision_request("go", {"actions": ["reboot"]}, "why"))["id"] == "d-1"
        assert asyncio.run(github.decision_end("d-1", "done"))["words"]
    finally:
        hubd_client.CALLER.reset(token)
    assert not any(c[0] in ("decision.add", "decision.approve") for c in hubd.commands)


def test_the_merge_tools_name_one_route_for_each_kind_of_session():
    """A tool's text is the same for every session, so it says which route is whose."""
    listed = listed_for({"session": None, "tools": None, "persona": None})
    merge, ask = listed["merge_pr"]["description"], listed["decision_request"]["description"]
    assert "card" in merge and "decision_request" in merge and "decision_check" in merge
    assert "merge_pr" in ask and "cards" in ask


def test_decision_tools_are_annotated_and_held_to_a_list():
    listed = listed_for({"session": None, "tools": None, "persona": None})
    assert listed["decision_check"]["annotations"]["readOnlyHint"] is True
    assert listed["decision_request"]["annotations"]["readOnlyHint"] is False and listed["decision_end"]["annotations"]["readOnlyHint"] is False
    held = listed_for({"session": "s", "tools": ["get_pr"], "persona": "x"})
    assert not {"decision_check", "decision_request", "decision_end", "device_status"} & set(held)


def test_every_running_session_row_says_whether_its_repository_is_private(hubd, github):
    """hubd lists the sessions and the app adds `private`, as the Steward's persona says every row has."""
    real = hubd.call

    async def call(**request):
        if request["op"] == "started.running":
            return {"ok": True, "sessions": [{"name": "a", "repo": "boot"}, {"name": "b", "repo": "secret"}]}
        return await real(**request)

    async def public():
        return {"boot"}
    hubd.call = call
    github._public_repos = public
    rows = asyncio.run(github.running_sessions())
    assert {r["name"]: r["private"] for r in rows} == {"a": False, "b": True}


def test_the_session_tools_give_what_a_session_covers_as_refs(hubd, github):
    """hubd's rows name covered items as repo#N: an item's title is an outsider's text, and these rows reach any session."""
    real = hubd.call
    rows = [{"name": "a", "title": "Implement an issue", "repo": "boot", "number": 9, "also_numbers": [11],
             "covers": ["boot#9", "boot#11", "kernel#2"], "state": "Working"}]

    async def call(**request):
        if request["op"] in ("started.running", "started.list"):
            return {"ok": True, "sessions": [dict(r) for r in rows]}
        return await real(**request)

    async def public():
        return {"boot"}
    hubd.call = call
    github._public_repos = public
    # #29 review: a session on a public repository that covers a private one's item is private.
    assert asyncio.run(github.running_sessions())[0]["private"] is True
    rows[0]["covers"] = ["boot#9", "boot#11"]
    assert asyncio.run(github.running_sessions())[0]["private"] is False
    rows[0]["covers"] = ["boot#9", "boot#11", "kernel#2"]
    for found in (asyncio.run(github.running_sessions()), asyncio.run(github.started_sessions())):
        assert found[0]["covers"] == ["boot#9", "boot#11", "kernel#2"]
        assert all(isinstance(c, str) and re.fullmatch(r"[A-Za-z0-9._-]+#[0-9]+", c) for c in found[0]["covers"])
        assert not {"titles", "items"} & set(found[0])


def test_an_attribute_takes_one_value():
    """Two in a row make a string: the item panel once showed "[object Object][object Object],"."""
    from pathlib import Path
    text = (Path(__file__).parents[1] / "app/hub/static/app.js").read_text()
    assert "</button>`}${open && spawn(" not in text


def _style_css():
    return (Path(__file__).resolve().parents[1] / "app" / "hub" / "static" / "style.css").read_text()


def _component(script, name):
    """The source of one function in app.js, up to the next top-level function."""
    start = script.index(f"function {name}(")
    following = re.search(r"\n(?:function |const |let |// ---)", script[start + 1:])
    return script[start:start + 1 + following.start()] if following else script[start:]


HUB_COLOURS = {"#d6e2ff", "#eadcff", "#d4efdc", "#22355f", "#3d2c5c", "#1f4630", "#1a7f37"}


def test_the_look_comes_from_the_pinned_web_form():
    """A static check (002 FR-012, 001 FR-011, 001 FR-013, 001 FR-014): Interleaf's web form, at the version in app/ui.ref,
    gives every colour, font and grey; the hub defines only the colours it has no token for, each once."""
    root = Path(__file__).resolve().parents[1]
    static = root / "app" / "hub" / "static"
    assert re.fullmatch(r"v\d+\.\d+\.\d+\n", (root / "app" / "ui.ref").read_text()), "a release tag of GlassineOS/ui"
    assert "app/ui.ref" in (root / "app" / "fetch-ui.sh").read_text() and "app/fetch-ui.sh" in (root / "Dockerfile").read_text()
    page = (static / "index.html").read_text()
    head = page[:page.index("</head>")]
    # The theme is chosen before the first paint: a classic script (no module, no defer) before the styles.
    order = [head.index(x) for x in ('<script src="theme.js"></script>', 'href="vendor/interleaf/tokens.css"',
                                     'href="vendor/interleaf/bundle.css"', 'href="style.css"')]
    assert order == sorted(order)
    css = _style_css()
    assert "@font-face" not in css and "@import" not in css and "prefers-color-scheme" not in css
    assert not (static / "fonts").exists(), "the fonts come with the web form"
    # No Interleaf token is defined here (a later definition would override the web form's), only the hub's own.
    assert set(re.findall(r"(--[a-z0-9-]+)\s*:", css)) == {
        "--family-build", "--family-review", "--family-investigate", "--family-write", "--family-organise", "--added",
        "--page-ink", "--page-paper"}
    # Resolved once, on :root: a toast from inside a night terminal keeps the page's colours.
    assert ":root { --page-ink: var(--ink); --page-paper: var(--paper); }" in css
    assert "background: var(--page-ink); color: var(--page-paper)" in re.search(r"\n\.term-copied \{[^}]*\}", css).group(0)
    hexes = re.findall(r"#[0-9a-f]{3,8}\b", css.lower())
    assert set(hexes) == HUB_COLOURS and len(hexes) == len(HUB_COLOURS), "each hub colour once, no copy of a web form value"
    script = _app_js().lower()
    assert not any(value in script for value in HUB_COLOURS) and not re.search(r"#[0-9a-f]{6}\b", script)
    for family in ("investigate", "organise"):
        assert re.search(rf"--family-{family}:\s*var\(--highlight-[23]\)", css)
    for family in ("build", "review", "investigate", "write", "organise"):
        assert f".pbadge.{family} {{ background: var(--family-{family}); }}" in css
    # The hub's tokens sit on every themed element, so a nested theme (night paper) gets its own values.
    assert ":root, [data-theme] {\n  --family-build: #d6e2ff;" in css
    night = re.search(r'\n\[data-theme="white-night"\] \{ --family-[^}]*\}', css).group(0)
    assert all(f"--family-{f}:" in night for f in ("build", "review", "write"))


def test_night_surfaces_carry_the_night_theme():
    """001 FR-014: terminals, logs and tool calls are on night paper in both schemes, by the web form's White Night
    on the element itself; their rules use the ordinary tokens."""
    script, css = _app_js(), _style_css()
    for cls in ("term", "svterm", "log", "steplog", "ask-code", "ask-diff"):
        assert "background: var(--paper)" in re.search(rf"\n\.{cls} \{{[^}}]*\}}", css).group(0), cls
    assert script.count('<pre class="ask-code" data-theme="white-night"') == script.count('<pre class="ask-code"') == 4
    for markup in ('<div key="term" class="term" data-theme="white-night"', '<ol class="steplog" data-theme="white-night"',
                   '<div class="log" data-theme="white-night">', '<div class="ask-diff" data-theme="white-night">',
                   'data-theme=${compact ? undefined : "white-night"}'):
        assert markup in script, markup
    assert "...terminalLook(box.current)" in _component(script, "TerminalView")
    look = script[script.index("const terminalLook"):script.index("function TerminalView(")]
    assert all(f'token("{t}")' in look for t in ("--paper", "--ink", "--font-mono"))


def test_severity_is_an_outline_and_pills_never_fill_by_state():
    """A static check (002 FR-003, 001 FR-012): no ItemPill rule sets a background but paper; states pick an outline class."""
    css, script = _style_css(), _app_js()
    for cls, border in (("high", "double"), ("medium", "solid"), ("low", "solid"), ("info", "dashed")):
        assert re.search(rf"\.sev-{cls} {{ border: [\d.]+px {border} var\(--ink\); }}", css), cls
    pill_rules = [line for line in css.splitlines() if ".itempill" in line]
    assert pill_rules and all("background" not in line or "background: var(--paper)" in line for line in pill_rules)
    pill = _component(script, "ItemPill")
    assert "background" not in pill and "style=" not in pill.replace('style="gap: 6px; flex-wrap: nowrap; min-width: 0"', "")
    states = re.search(r"const PILL_STATE = \{(.*?)\};", script, re.S)[1]
    assert set(re.findall(r"(\w+): \[", states)) == {"open", "draft", "merged", "closed", "failing", "running", "passed", "cancelled", "skipped"}
    assert all(re.search(rf'{s}: \["{s}", "sev-', states) for s in ("open", "failing", "draft")), "each state has its word"
    assert "aria-label=${name}" in pill and "Remove ${ref(item)}" in pill


def test_the_repo_picker_shows_a_count_past_three():
    """A static check (002 FR-007): more than 3 chosen repositories read as a count, never as a list of pills."""
    picker = _component(_app_js(), "RepoPicker")
    assert "chosen.length > 3 ? `${chosen.length} repos`" in picker
    assert "localStorage" not in picker and "readPicks" in picker, "storage goes through the try/catch helpers"
    keys = _component(_app_js(), "listKeys")
    assert all(k in keys for k in ('"ArrowDown"', '"ArrowUp"', '"Enter"', '"Escape"')), "002 FR-010"
    picks = _component(_app_js(), "readPicks") + _component(_app_js(), "writePicks")
    assert picks.count("try {") == 2


def test_yellow_marks_only_a_session_that_waits():
    """A static check (002 FR-017, 001 FR-011): a chip is yellow only under [data-waits], set only when it waits."""
    css, script = _style_css(), _app_js()
    chip_rules = [line for line in css.splitlines() if line.startswith(".sesschip")]
    assert [line for line in chip_rules if "var(--highlight)" in line] == [
        ".sesschip[data-waits], .sesschip[data-waits]:hover:not(:disabled) { background: var(--highlight); font-weight: 600; }"]
    chip = _component(script, "SessionChip")
    assert '"data-waits": waits ? "" : undefined' in chip and "aria-label" in chip
    assert "${pending} waiting" in chip and "state.toUpperCase()" in chip
    state = _component(script, "sessionState")
    assert all(f'"{s}"' in state for s in ("done", "waiting", "attached", "running"))


def test_the_steward_and_plain_shells_have_their_own_badges():
    """A static check (002 FR-013, 002 FR-014): the pen-blue S is drawn for the Steward only; a plain shell is no family."""
    badge = _component(_app_js(), "PersonaBadge")
    assert 'persona.id === STEWARD) return html`<span class="pbadge steward"' in badge
    assert 'if (!persona) return html`<span class="pbadge shell"' in badge
    assert '"aria-label": label' in badge
    css = _style_css()
    assert ".pbadge.steward { background: var(--pen);" in css


def test_the_shared_components_are_used():
    """A static check: each component has a place in this release, so none is dead code."""
    script = _app_js()
    for used in ("<${SessionChip} ", "<${ItemPill} ", "<${RepoPicker} ", "<${PersonaBadge} ", "<${FamilyLegend} />", "<${ItemPicker} "):
        assert used in script.replace(_component(script, "FamilyLegend"), "").replace(_component(script, "SessionChip"), ""), used
    assert "RepoSelect" not in script and 'class="sesschip" href' not in script


def test_every_component_the_page_renders_is_defined():
    """A removed view must not leave a <${Name} /> behind: it only fails when that branch renders."""
    script = _app_js()
    used = set(re.findall(r"<\$\{([A-Za-z_]\w*)\}", script))
    defined = set(re.findall(r"(?:function|const|let|class)\s+([A-Za-z_]\w*)", script))
    defined |= {n.strip() for group in re.findall(r"import\s*\{([^}]*)\}", script) for n in group.split(",")}
    assert used - defined == set()


def test_a_page_that_cant_reach_hubd_is_told_so_not_signed_out():
    """001 FR-005, 001 FR-020: no hubd is a 503 the page shows as a banner; a refused login is still a 401. Neither reads anything."""
    class Gone(FakeHubd):
        async def call(self, **request):
            if request["op"] == "auth.check":
                raise HubdError("hubd is not reachable: no such file", unreachable=True)
            return await super().call(**request)
    client = TestClient(web.build(Gone(), None, FakeDocs(), secure_cookie=False, allowed_hosts={"testserver"}))
    client.cookies.set("hub_session", "good")
    reply = client.get("/api/interactions")
    assert reply.status_code == 503 and reply.json() == {"error": "hubd can't be reached", "unreachable": True}
    client = TestClient(web.build(FakeHubd(), None, FakeDocs(), secure_cookie=False, allowed_hosts={"testserver"}))
    client.cookies.set("hub_session", "nope")
    assert client.get("/api/interactions").status_code == 401
    assert "hostPoll.error || listed.error" in _component(_app_js(), "Hub")


def test_a_reset_on_another_day_names_the_day():
    words = re.search(r"const resetWords = .*?\n};", _app_js(), re.S)[0]
    assert "toDateString() === new Date().toDateString() ? time :" in words and "toLocaleDateString" in words
    node = shutil.which("node")
    if node:  # run it: today gives the time alone, a week on gives the date too
        out = subprocess.run([node, "-e", words.replace("const resetWords", "var resetWords") + """
const now = Math.floor(Date.now() / 1000);
console.log(JSON.stringify([resetWords(now), resetWords(now + 7 * 86400), resetWords("Monday")]));"""], capture_output=True, text=True, check=True).stdout
        today, later, text = json.loads(out)
        assert len(later) > len(today) + 4 and text == "Monday"


def test_a_failed_reload_keeps_what_the_views_showed():
    """001 FR-005: the banner says "showing what was last read", so useLoad keeps its data on an error (not for other deps)."""
    script = _app_js()
    load = _component(script, "useLoad")
    assert "set({ error: error.message" not in load, "an error alone would drop the data the banner promises"
    assert "...(loadedFor.current === sig ? s : {}), error: error.message, loading: false" in load
    assert "loadedFor.current = sig; set({ data, loading: false })" in load, "a good read clears the error and notes what it was for"
    for view in ("IssueDetail", "PrDetail", "RunDetail"):
        source = _component(script, view)
        assert "if (error && !data) return" in source and "if (error) return" not in source, f"{view} keeps the item it showed"
        assert re.search(r"<\$\{Err\} text=\$\{[\w. |]*\berror\} />", source), f"{view} shows the error beside the item"


def test_every_claude_session_is_a_chat():
    """A static check (004 FR-008, 010 FR-006): the Steward panel and Sessions both have a message field, posting to say."""
    script = _app_js()
    field = _component(script, "MessageField")
    assert 'post("agents/say", { name, text, where })' in field and "agents/press" not in field
    assert 'role="status"' in field and "<${Err} text=${act.error}" in field and "<label" in field
    # Both draw it through the SessionView, which has the field for every Claude session.
    assert "<${MessageField} key=${name} name=${name} where=${where}" in _component(script, "SessionView")
    assert '<${SessionView} session=${session} mode="compact"' in _component(script, "StewardSession")
    assert '<${SessionView} key=${name} session=${session} mode="tile"' in _component(script, "SessionTile")
    assert '<${SessionView} key=${open} session=${session} mode="full"' in _component(script, "PhoneRunning")


def test_the_work_item_has_its_black_github_button_and_its_sections():
    """A static check (006 FR-011–FR-033): the black split button acts as you, every entry in its menu has a branch for
    why it's off, Merge goes through hubd's merge path with the head, and the item's sections are where the spec puts them."""
    script, css = _app_js(), _style_css()
    entries = _component(script, "ghEntries")
    ids = re.findall(r'\{ id: "([a-z-]+)"', entries) + re.findall(r'id: `close-\$\{reason\}`', entries)
    assert len(ids) >= 13
    assert entries.count("disabled:") >= len(ids) + 1, "every entry, Open on GitHub too, says whether it's off"
    assert "blockers.join" in entries and "merged pull requests can't reopen" in entries
    assert "HOST_USER" not in entries and "assigned to you" not in entries, "the host's Unix user is not a GitHub login"
    gh = _component(script, "GhActions")
    assert 'class="gh"' in gh and "On GitHub, as" in gh and 'aria-haspopup="menu"' in gh and 'role="menuitem"' in gh
    assert "/merge`, { method, head: data.headRefOid })" in gh and "confirm({ ...e.confirm, danger: true }, doIt)" in gh
    assert 'class="primary"' not in gh and 'class="pen"' not in gh, "the GitHub button is never blue"
    assert "background: var(--ink)" in re.search(r"\nbutton\.gh, \.button\.gh \{[^}]*\}", css).group(0)
    frame = _component(script, "ItemFrame")
    assert 'aria-label="Breadcrumb"' in frame and "Details" in frame and "<${DetailsFlyout}" in frame
    assert "Large file — load the diff" in _component(script, "FileDiff") and "diffRows(diff.data)" in _component(script, "FileDiff")
    assert '<li class=${l.error ? "err" : ""}' in _component(script, "FailedStep")
    assert "Sessions on ${here} · ${sessions.length}" in _component(script, "SessionsOn") and "sent to background" in _component(script, "SessionsOn")
    assert "<${SuggestBest} " in _component(script, "SessionsOn")
    assert "if (!best || best.lead) return" in _component(script, "SuggestBest"), "the lead start is not suggested twice"
    assert 'launch({ verb: "address", covers: [{ kind: "pr", repo, number }], pins: address.map(threadPin)' in _component(script, "Threads")
    assert 'launch({ verb: "review", covers: [{ kind: "pr", repo, number }]' in _component(script, "PrDetail")
    starts = _component(script, "Starts")  # 012 FR-102: the lead start, then the quick tasks the item's state offers
    assert "New work from this…" in starts and "offeredFor(starts.filter((s) => s !== lead && s.availability !== \"refused\"), facts)" in starts


ALL_VERBS = ("review", "fix", "address", "triage", "implement", "investigate")


@pytest.mark.parametrize("facts, kind, verb, offered", [
    ({"failing": True}, "pr", "fix", ALL_VERBS), ({"failing": True}, "run", "fix", ALL_VERBS),
    ({"failing": True}, "run", "investigate", ("investigate", "review")),  # no fix offered: investigate
    ({"changesRequested": True, "openThreads": 0}, "pr", "address", ALL_VERBS),
    ({"openThreads": 2}, "pr", "address", ALL_VERBS), ({"untriaged": True}, "issue", "triage", ALL_VERBS),
    # otherwise the kind's lead start (012 FR-102), which has no verb: Take this on, Work on this, run-diagnose
    ({}, "pr", "lead", ALL_VERBS), ({}, "issue", "lead", ALL_VERBS), ({}, "run", "lead", ALL_VERBS),
])
def test_best_action_picks_by_the_items_state(facts, kind, verb, offered):
    """bestAction (006 FR-007) runs in node, on the function as it is in app.js. Work's rows and the item page share it."""
    import shutil
    import subprocess
    if not shutil.which("node"):
        pytest.skip("node isn't installed")
    script = _app_js()
    src = script[script.index("function bestAction"):script.index("const useKindActions")]
    actions = [{"id": v, "verb": v} for v in offered] + [{"id": "lead", "verb": None, "lead": True}]
    code = src + f"\nconsole.log(bestAction({json.dumps(kind)}, {{openThreads: 0, ...{json.dumps(facts)}}}, {json.dumps(actions)}).id);"
    assert subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout.strip() == verb


def test_one_session_view_everywhere():
    """A static check (004 FR-001, FR-005, FR-009, FR-011): one SessionView in Sessions, Work and the Steward panel;
    its terminal on night paper; Stop only after a confirmation; the old manifest column gone."""
    script, css = _app_js(), _style_css()
    view = _component(script, "SessionView")
    assert "<${SessionsOn} " in _component(script, "WorkLists")
    assert '<${SessionView} key=${current.name} session=${current} mode="embedded"' in _component(script, "SessionsOn")
    assert "function Manifest(" not in script and "<${Manifest}" not in script and ".manifest" not in css
    assert 'data-theme="white-night"' in _component(script, "TerminalView"), "night paper: test_night_surfaces_carry_the_night_theme"
    # Stop: a Confirm first, then the DELETE, never the DELETE on its own.
    stop = view[view.index("const stop = () => confirm("):]
    stop = stop[:stop.index("\n  );")]
    assert 'danger: true' in stop and stop.index("confirm(") < stop.index('method: "DELETE"')
    assert view.count('method: "DELETE"') == 1 and "onClick=${stop}" in view
    # The spec, the origin in words, the state in words, the stored view, the other items.
    spec = _component(script, "SessionSpec")
    for row in ("Persona", "Action", "Model", "Permission mode", "Ceiling", "Covered items", "Worktree", "Branch", "Start command"):
        assert f"<dt>{row}</dt>" in spec, row
    assert "started before origins were kept" in _component(script, "originWords")
    assert 'post("agents/view"' in view and 'aria-label="Also on these items"' in view and "Ask} key=${x.id}" in view
    assert "Waiting for you" in _component(script, "sessionWords")


def test_work_says_when_stop_kept_the_checkout():
    """A static check only (the JS isn't run): Stop from a Work item uses shell.kill's reply, as Sessions does (#34 review 4)."""
    lists = _component(_app_js(), "WorkLists")
    assert "onEnded=${(r) => { setKeptCheckout(r && r.kept ? { ref: here, path: r.kept } : null)" in lists
    assert "keptCheckout.ref === here" in lists and "<code>${keptCheckout.path}</code>" in lists


def test_the_steward_panel_reloads_its_state_after_a_press():
    """A static check only (the JS isn't run): the compact SessionView gets the panel's reload as `after` (#34 review 6)."""
    script = _app_js()
    assert "const act = useAct(after);" in _component(script, "SessionView")
    assert "after=${reload}" in _component(script, "StewardSession")


def test_the_steward_panel_has_stop_behind_a_confirmation():
    """A static check only (the JS isn't run; 004 FR-011): the panel's head has Stop while the Steward runs, and the DELETE sits inside the confirm."""
    steward = _component(_app_js(), "Steward")
    stop = steward[steward.index("const stop = () => confirm("):]
    stop = stop[:stop.index("\n  );")]
    assert "danger: true" in stop and stop.index("confirm(") < stop.index('method: "DELETE"') and "shells/${encodeURIComponent(STEWARD)}" in stop
    assert steward.count('method: "DELETE"') == 1 and "discard" not in stop
    assert "${running && html`<button class=\"plain\" disabled=${stopping.busy} onClick=${stop}>Stop…</button>`}" in steward
    assert "${dialog}" in steward and "useAct(reload)" in steward


def test_the_sessions_list_polls_quickly():
    """A static check only (the JS isn't run): a session started elsewhere shows within seconds, not after the 15 s poll or a reload."""
    script = _app_js()
    assert re.search(r"^const SESSIONS_EVERY = (\d+);", script, re.M) and int(re.search(r"^const SESSIONS_EVERY = (\d+);", script, re.M).group(1)) <= 5000
    assert 'useLoad(() => api("sessions/tree"), [], SESSIONS_EVERY)' in _component(script, "Running")


def test_the_terminal_keeps_your_place():
    """A static check (004 FR-005): tmux, not the page, keeps your place while output arrives."""
    term = _component(_app_js(), "TerminalView")
    # The place is kept by tmux copy mode (the wheel, with tmux's mouse on): the page leaves the scrolling to it.
    assert "scrollToBottom" not in term and "copy mode keeps your place" in term
    assert '"mouse", "on"' in (Path(__file__).resolve().parents[1] / "hubd" / "shells.py").read_text()


# --- results: who sees submit_result, and sessions started before it ----------------------
def test_submit_result_is_listed_only_for_a_token_whose_action_has_it():
    from hubd.agents import Library
    library = Library(Path(__file__).parents[1] / "agents")
    review = library.actions["pr-review"]["grant"].hub_tools
    assert "submit_result" in listed_for({"session": "s", "tools": review, "persona": "reviewer"})
    assert "review_pr" not in listed_for({"session": "s", "tools": review, "persona": "reviewer"})
    implement_less = library.actions["pr-explain"]["grant"].hub_tools
    assert "submit_result" not in listed_for({"session": "s", "tools": implement_less, "persona": "x"})
    listed = {t.name: t for t in asyncio.run(tools.build(GitHub(Hubd("/nonexistent"), CONFIG), FakeDocs()).list_tools())}
    assert listed["submit_result"].annotations.read_only_hint is False and listed["submit_result"].annotations.destructive_hint is False


def test_a_session_started_with_the_old_review_tools_still_reaches_review_pr():
    """The running-session rule: its scope is its own frozen list, so it keeps review_pr and never sees submit_result."""
    old = ["get_pr", "get_pr_diff", "review_pr", "docs_search"]
    plain = Hubd("/nonexistent")

    async def call(**request):
        if request["op"] == "auth.check_agent":
            return {"ok": True, "scope": {"session": "pr-review-boot-5", "tools": old, "persona": "reviewer"}}
        if request["op"] == "gh":
            return {"ok": True, "code": 0, "stdout": "", "stderr": ""}
        return {"ok": True}
    plain.call = call
    assert "review_pr" in listed_for({"session": "s", "tools": old, "persona": "reviewer"})
    with TestClient(main.agent_app(plain, GitHub(plain, CONFIG), FakeDocs(), 9095), base_url="http://127.0.0.1:9095") as client:
        assert "doesn't have the tool" not in _tool_call(client, "review_pr", token="old").text
        assert "doesn't have the tool submit_result" in _tool_call(client, "submit_result", token="old").json()["error"]["message"]


def test_submit_result_goes_to_hubd_under_the_sessions_token(github, hubd):
    async def go():
        hubd_client.CALLER.set("session-token")
        return await github.submit_result("comment", {"summary": "s", "event": "comment"})
    original = hubd.call

    async def call(**request):
        assert request == {"op": "result.submit", "agent_token": "session-token", "type": "comment", "payload": {"summary": "s", "event": "comment"}}
        return {"ok": True, "id": "r-0123456789ab"}
    hubd.call = call
    assert asyncio.run(go())["handed_in"] == "r-0123456789ab"
    hubd.call = original


def test_results_and_the_background_go_through_to_hubd_for_a_login():
    seen = []

    class Recording(FakeHubd):
        async def call(self, **request):
            if request["op"].startswith(("result.", "work.")):
                seen.append(request)
                return {"ok": True, "results": [], "result": {"id": request.get("id")}, "work": {"id": request.get("id")}}
            return await super().call(**request)
    client = TestClient(web.build(Recording(), None, FakeDocs(), secure_cookie=False, allowed_hosts={"testserver"}))
    assert client.get("/api/results").status_code == 401
    signed_in(client)
    assert client.get("/api/results?type=comment&kept=1&session=s1").status_code == 200
    assert seen[-1] == {"op": "result.list", "token": "good", "type": "comment", "kept": True, "session": "s1", "after": None}
    assert client.post("/api/results/r-0123456789ab/apply", json={"indexes": [0]}, headers=ORIGIN).status_code == 200
    assert seen[-1] == {"op": "result.apply", "token": "good", "id": "r-0123456789ab", "indexes": [0]}
    assert client.post("/api/results/r-0123456789ab/resolve", json={"index": 1, "found": False}, headers=ORIGIN).status_code == 200
    assert seen[-1] == {"op": "result.resolve", "token": "good", "id": "r-0123456789ab", "index": 1, "found": False}
    assert client.post("/api/results/r-0123456789ab/post", json={}, headers=ORIGIN).status_code == 400
    assert client.post("/api/results/r-0123456789ab/dismiss", json={}).status_code == 403  # same origin only
    assert client.post("/api/new-work/0123456789ab/background", json={"on": True}, headers=ORIGIN).status_code == 200
    assert seen[-1] == {"op": "work.background", "token": "good", "id": "0123456789ab", "on": True}
    body = {"action": "issue-docs", "covers": [{"kind": "issue", "repo": "kernel", "number": 204}], "from": {"view": "Work"}, "background": False}
    assert client.post("/api/new-work", json=body, headers=ORIGIN).status_code == 200
    assert {k: seen[-1][k] for k in ("op", "covers", "from", "background")} == {"op": "work.start", **{k: body[k] for k in ("covers", "from", "background")}}


def test_a_result_card_shows_its_words_as_text_and_applies_through_the_answer():
    """A static check (003 FR-010): Needs you posts a review or applies labels a session handed in, through the answer."""
    script = _app_js()
    view = _component(script, "ResultView")
    assert "answerAt(r.id, { verdict, ...extra }, where)" in view and 'answer("dismiss")' in view
    assert re.search(r"const plainText = .*white-space: pre-wrap", script), "a session's text as text"
    assert "<${Md}" not in view
    assert 'item.kind === "result" && d.type' in _component(script, "InteractionCard")


def test_launch_is_one_modal_with_five_stages_opened_by_one_event():
    """A static check: the page isn't run here. Launch replaces the old planner forms and the advanced page;
    every entry point dispatches hub-launch with where it was opened; the brief posts covers and from."""
    script = _app_js()
    for gone in ("hub-new-work", "hub-start-form", "function Spawn(", "function NewWork(", "function StartForm(", "function Launch(",
                 "advancedHandoff", "rowPlan", "const plans =", "planErrors", "const steering", "planWork(", "startForm(", 'hash("launch"'):
        assert gone not in script, gone
    stages = re.search(r"const LAUNCH_STAGES = \[(.*?)\];", script)[1]
    assert re.findall(r'\["(\w+)", "\w+"\]', stages) == ["brief", "planning", "plan", "run", "result"]
    hub = _component(script, "Hub")
    assert 'window.addEventListener("hub-launch", show)' in hub and "<${LaunchModal} " in hub
    assert "launch: Launch" not in re.search(r"const views = \{(.*?)\};", script)[1]
    brief = _component(script, "LaunchBrief")
    assert 'post("new-work", {' in brief and "covers: onItems ? covers : null" in brief and "from: seed.from || null" in brief
    assert "launchRefusal(action, covers)" in brief and "result_words" in brief and "action.ceiling" in brief
    assert "<${ItemPicker} " in brief and "<${RepoPicker} " in brief and "<${SteerFields} " in brief and "<${PlannerModel} " in brief
    modal = _component(script, "LaunchModal")
    assert "`new-work/${live.id}/background`, { on: true }" in modal and "/approve`" in modal
    # between Plan and the list having the new record, the brief must not come back with Plan enabled (a second click would plan twice)
    assert "setFresh(w.id); setId(w.id)" in modal and 'const starting = !live && id !== null && id === fresh;' in modal
    assert 'starting ? "planning" :' in modal
    assert 'mode="compact"' in _component(script, "LaunchRun")
    # Each entry point says where it was opened (005 FR-001), in the screens hubd knows.
    assert 'launch({ action: action.id, covers: [{ kind, repo: row.repo, number: row.number }], from: { view: "Work"' in _component(script, "WorkRow")
    assert 'from: { view: "Work", ref: here }' in _component(script, "Starts")
    assert 'from: { view: "Roadmap" }' in _component(script, "Roadmap") and 'from: { view: "Overview" }' in _component(script, "RepoDetail")
    # The Steward panel's ＋ asks the Steward in its chat (010 FR-006); its suggestions open Launch.
    assert "launch(" not in _component(script, "Steward")
    assert "launch({ id: item.id" in _component(script, "SuggestedSession")
    # The old address lands on the item.
    assert 'route.path === "launch"' in _component(script, "movedRoute")


def test_every_result_type_has_its_view_in_launch_and_in_needs_you():
    """A static check (005 FR-015–FR-020, 003 FR-010): one ResultView, used by the Launch result stage and by the card."""
    script = _app_js()
    view = _component(script, "ResultView")
    for kind, press in (("comment", ">Post<"), ("labels", ">Apply<"), ("findings", ">Start a fix session<"), ("report", ">Save to Knowledge<"), ("pr", "Closes ")):
        assert f'r.type === "{kind}"' in view and press in view, kind
    assert 'answer("apply")' in view and 'answer("keep")' in view and 'answer("dismiss")' in view
    assert "<${ResultView} " in _component(script, "InteractionCard") and "<${ResultView} " in _component(script, "LaunchResult")
    drafts = _component(script, "DraftsResult")
    # an open edit isn't saved by File: both are off until it's saved or cancelled
    assert "Boolean(editing) || !chosen.length || unknown.length > 0} onClick=${file}" in drafts and "Boolean(editing) || !chosen.length} onClick=${hand}" in drafts
    assert "`new-work/${item.id}/file`" in drafts and "`new-work/${item.id}/hand`" in drafts and "`new-work/${item.id}/edit`" in drafts
    assert "dangerouslySetInnerHTML" not in view, "a session's text is shown, never rendered"
    # the findings are a session's words: the fix session's brief says whose they are, and shows them in full
    assert 'launch({ verb: "fix", notes, by: r.session, from: { view: where } })' in view
    brief = _component(script, "LaunchBrief")
    assert "rows=${suggester ? 8 : 2}" in brief and "reach the planner and the session as yours" in brief


def test_sessions_running_tree_tiles_and_history_filters():
    """A static check (004 FR-012–FR-030, FR-016–FR-022): the page isn't run here; its pure parts run in test_app_js."""
    script = _app_js()
    running = _component(script, "Running")
    # A session started elsewhere shows without a reload: polled every SESSIONS_EVERY (test_the_sessions_list_polls_quickly).
    assert 'useLoad(() => api("sessions/tree"), [], SESSIONS_EVERY)' in running
    assert "Resume a past session" in running and "<${NewShell} " in running and 'post("agents/resume", { name })' in running
    assert "<${PhoneRunning} " in running and "<${SessionTree} " in running and "<${SessionTiles} " in running
    # Ctrl+] and Ctrl+[ are Esc's neighbours in a terminal: caught on the window before the terminal sees them.
    assert 'window.addEventListener("keydown", on, true)' in running
    tree = _component(script, "SessionTree")
    assert 'role="tree"' in tree and "<${FamilyLegend} />" in tree and "Clear the filters" in tree and "Expand all" in tree
    row = _component(script, "TreeRow")
    assert 'role: "treeitem"' in row and '"aria-level": r.level' in row and "Open this workflow" in row
    tiles = _component(script, "SessionTiles")
    assert 'role="tablist"' in tiles and 'role="separator"' in tiles and "ResizeObserver" in tiles
    assert 'post("agents/worktrees", { repo })' in _component(script, "NewShell") and "<${RepoPicker} " in _component(script, "NewShell")
    # #36 review, 4: no Start in the last repository's folder while the next one's list loads.
    new_shell = _component(script, "NewShell")
    assert "setRepo(r); setCwd(\"\");" in new_shell and "!name.trim() || loadingPlaces}" in new_shell
    past = _component(script, "PastSessions")
    assert 'post("agents/past", { persona: persona || undefined, repo: repo || undefined, outcome:' in past
    assert "Running again" in past and "Resuming…" in past and "Restoring…" in past
    # #36 review, 3: by the conversation's id from hubd, and Transcript stays whatever the first button is.
    assert "[persona, repo, filter, running]" in past and "const runningAgain = (r) => r.running_again;" in past and "${r.transcript && html`<button disabled=${act.busy} onClick=${() => setReading(r)}>Transcript</button>`}" in past
    clean = _component(script, "Cleanup")
    assert "safe.filter((r) => r.pr_settled)" in clean and ">Select safe<" in clean and "r.commands.join" in clean and 'role="switch"' in clean


# --- Work (006/PR 2) --------------------------------------------------------------------------
WORKFLOW = """name: Release
on:
  push:
    branches: [main]
  workflow_dispatch:
    inputs:
      level:
        description: "How loud"
        required: true
        default: 'warning'
        type: choice
        options:
        - info
        - warning
      dry:
        type: boolean
        default: true
      target:
        type: environment
      note: # a plain one
        description: free text
jobs:
  a:
    runs-on: ubuntu-latest
"""


@pytest.mark.parametrize("text, dispatchable, names", [
    (WORKFLOW, True, ["level", "dry", "target", "note"]),
    ("on: workflow_dispatch\njobs: {}", True, []),
    ("on: [push, workflow_dispatch]", True, []),
    ('"on":\n  - pull_request\n  - workflow_dispatch', True, []),
    ("on:\n  workflow_dispatch:\n  push:", True, []),
    ("on:\n  push:\n    branches: [main]\njobs:\n  x:\n    steps: []", False, []),
    ("on: push", False, []),
    ("name: no trigger at all", False, []),
    ("on:\n  workflow_dispatch:\n    inputs:\n      who:\n        type: choice\n        options: [a, 'b c']", True, ["who"]),
])
def test_the_workflow_reader_finds_dispatch_and_its_inputs(text, dispatchable, names):
    from hub.workflowfile import dispatch_inputs
    found, inputs = dispatch_inputs(text)
    assert found is dispatchable and [i["name"] for i in inputs] == names


def test_the_workflow_reader_keeps_a_comma_inside_quotes():
    from hub.workflowfile import dispatch_inputs
    text = "on:\n  workflow_dispatch:\n    inputs:\n      w:\n        type: choice\n        options: ['a, b', c, \"d, e\", 'f[1]']"
    assert dispatch_inputs(text)[1][0]["options"] == ["a, b", "c", "d, e", "f[1]"]


def test_the_workflow_reader_types_each_input():
    from hub.workflowfile import dispatch_inputs
    inputs = {i["name"]: i for i in dispatch_inputs(WORKFLOW)[1]}
    assert inputs["level"] == {"name": "level", "type": "choice", "required": True, "description": "How loud", "default": "warning", "options": ["info", "warning"]}
    assert inputs["dry"]["type"] == "boolean" and inputs["dry"]["default"] is True
    assert inputs["target"]["type"] == "environment" and inputs["note"]["type"] == "string" and "default" not in inputs["note"]
    assert dispatch_inputs("on:\n  workflow_dispatch:\n    inputs:\n      w:\n        type: choice\n        options: [x, y]")[1][0]["options"] == ["x", "y"]


@pytest.mark.parametrize("text, words", [
    ("on:\n  workflow_dispatch:\n    inputs:\n      a: &anchor\n        type: string", "settings aren't a block"),
    ("on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: secret", "type secret"),
    ("on:\n  workflow_dispatch:\n    inputs:\n      a:\n        type: choice", "no options"),
    ("on: {workflow_dispatch: {}}", "braces"),
    ("on: [push,\n  workflow_dispatch]", "doesn't close on its line"),
    ("on:\n  workflow_dispatch:\n    inputs:\n      w:\n        type: choice\n        options: [dev,\n          prod]", "doesn't close on its line"),
    ("on: [push, 'workflow_dispatch]", "doesn't close"),
    ("on:\n  workflow_dispatch:\n    inputs:\n      w:\n        type: choice\n        options: [a, 'b]", "doesn't close"),
    ("on:\n  workflow_dispatch:\n    inputs:\n      w:\n        type: choice\n        options: [a, [b]]", "nested list"),
])
def test_the_workflow_reader_says_what_it_cant_read(text, words):
    from hub.workflowfile import Unreadable, dispatch_inputs
    with pytest.raises(Unreadable, match=re.escape(words)):
        dispatch_inputs(text)


def test_the_workflow_reader_refuses_a_long_file_before_reading_it():
    """#41 review: it reads on the event loop. A file over MAX_TEXT is Unreadable unparsed, and too many inputs are counted
    before any is read (input 0's bad type isn't what it says)."""
    from hub.workflowfile import MAX_INPUTS, MAX_TEXT, Unreadable, dispatch_inputs
    head = "on:\n  workflow_dispatch:\n    inputs:\n"
    with pytest.raises(Unreadable, match="over 256 KB"):
        dispatch_inputs(head + "#" * MAX_TEXT)
    many = head + "      i0:\n        type: secret\n" + "".join(f"      i{k}:\n        type: string\n" for k in range(1, MAX_INPUTS + 1))
    with pytest.raises(Unreadable, match=f"more than {MAX_INPUTS} inputs"):
        dispatch_inputs(many)
    assert len(dispatch_inputs(head + "".join(f"      i{k}:\n        type: string\n" for k in range(MAX_INPUTS)))[1]) == MAX_INPUTS


def _contents(text):
    import base64
    return json.dumps({"encoding": "base64", "content": base64.b64encode(text.encode()).decode()})


def test_workflows_say_which_can_be_started_by_hand(client, hubd):
    signed_in(client)
    hubd.answers["workflow list"] = json.dumps([
        {"id": 1, "name": "Release", "path": ".github/workflows/release.yml", "state": "active"},
        {"id": 2, "name": "CI", "path": ".github/workflows/ci.yml", "state": "active"},
        {"id": 3, "name": "Old", "path": ".github/workflows/old.yml", "state": "disabled_manually"},
        {"id": 4, "name": "CodeQL", "path": "dynamic/github-code-scanning/codeql", "state": "active"},
        {"id": 5, "name": "Broken", "path": ".github/workflows/broken.yml", "state": "active"}])
    hubd.answers["api repos/GlassineOS/boot/contents/.github/workflows/release.yml"] = _contents(WORKFLOW)
    hubd.answers["api repos/GlassineOS/boot/contents/.github/workflows/ci.yml"] = _contents("on: push")
    hubd.answers["api repos/GlassineOS/boot/contents/.github/workflows/broken.yml"] = GhError("HTTP 404")
    rows = {w["name"]: w for w in client.get("/api/workflows/boot").json()}
    assert [rows[n]["dispatchable"] for n in ("Release", "CI", "Old", "CodeQL", "Broken")] == [True, False, False, False, None]
    assert "couldn't read broken.yml" in rows["Broken"]["inputs_error"]
    read = client.get("/api/workflows/boot?inputs=release.yml&ref=feature/x").json()
    assert read["dispatchable"] is True and [i["type"] for i in read["inputs"]] == ["choice", "boolean", "environment", "string"]
    assert ["api", "repos/GlassineOS/boot/contents/.github/workflows/release.yml?ref=feature%2Fx"] in [c for c, _ in hubd.commands]


def test_one_odd_workflow_file_name_doesnt_fail_the_list(client, hubd):
    signed_in(client)
    hubd.answers["workflow list"] = json.dumps([
        {"id": 1, "name": "CI", "path": ".github/workflows/ci.yml", "state": "active"},
        {"id": 2, "name": "Release Build", "path": ".github/workflows/Release Build.yml", "state": "active"}])
    hubd.answers["api repos/GlassineOS/boot/contents/.github/workflows/ci.yml"] = _contents(WORKFLOW)
    reply = client.get("/api/workflows/boot")
    assert reply.status_code == 200, reply.text
    rows = {w["name"]: w for w in reply.json()}
    assert rows["CI"]["dispatchable"] is True and "inputs_error" not in rows["CI"]
    assert rows["Release Build"]["dispatchable"] is None and "couldn't read Release Build.yml" in rows["Release Build"]["inputs_error"]
    assert not any("Release" in " ".join(c) for c, _ in hubd.commands if c[0] == "api")  # nothing was asked of GitHub for it


@pytest.mark.parametrize("query", ["inputs=../x.yml", "inputs=a/b.yml", "inputs=x.sh", "inputs=x.yml&ref=a..b", "inputs=x.yml&ref=-x", "inputs=x.yml&ref={x}"])
def test_a_workflows_inputs_are_read_only_by_a_plain_file_and_ref(client, hubd, query):
    signed_in(client)
    assert client.get(f"/api/workflows/boot?{query}").status_code == 400
    assert not [c for c, _ in hubd.commands if c and c[0] == "api"]


def test_a_new_issue_writes_part_of_as_its_first_line(client, hubd):
    signed_in(client)
    hubd.answers["issue create"] = "https://github.com/GlassineOS/boot/issues/7\n"
    r = client.post("/api/issues/boot", json={"title": "T", "body": "The text.", "labels": ["bug"], "part_of": "hub#40"}, headers=ORIGIN)
    assert r.status_code == 200 and r.json()["number"] == 7
    argv, stdin = next((c, s) for c, s in hubd.commands if c[:2] == ["issue", "create"])
    assert stdin == "Part of GlassineOS/hub#40\n\nThe text.\n" and argv[argv.index("--label") + 1] == "bug"
    assert client.post("/api/issues/boot", json={"title": "T", "part_of": "hub 40"}, headers=ORIGIN).status_code == 400


def test_lists_ask_for_as_many_rows_as_the_page_wants(client, hubd):
    """001 FR-019: Work loads one page, and more on request."""
    signed_in(client)
    client.get("/api/prs?repo=boot&limit=100")
    client.get("/api/runs?repo=boot&limit=25")
    argv = [c for c, _ in hubd.commands]
    assert any(c[:2] == ["pr", "list"] and c[c.index("--limit") + 1] == "100" for c in argv)
    assert any(c[:2] == ["run", "list"] and c[c.index("--limit") + 1] == "25" for c in argv)
    assert client.get("/api/prs?limit=lots").status_code == 400
    for odd in ("²", "١٢", "0", "-3", "9" * 5000):  # #41 review: the page's own words, not Python's, and no other script's digits
        r = client.get("/api/prs", params={"limit": odd})
        assert (r.status_code, r.json()["error"]) == (400, "limit is a positive number"), odd


def _work_js(fn):
    """The Work rows' code, run in node with the bits of the app it needs."""
    import shutil
    import subprocess
    if not shutil.which("node"):
        pytest.skip("node isn't installed")
    script = _app_js()
    src = script[script.index("const sizeWords"):script.index("function readWorkFilter")]
    best = script[script.index("function offeredFor"):script.index("const useKindActions")]
    stubs = "const count = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`; const pillState = () => null;\n"
    return subprocess.run(["node", "-e", stubs + src + best + fn], capture_output=True, text=True, check=True).stdout


def test_work_groups_rows_by_what_they_need():
    """006 FR-003–FR-005, FR-007 on store-shaped rows: each row's group and its one blue action."""
    pr = lambda **kw: {"repo": "boot", "number": 1, "title": "t", "state": "OPEN", "isDraft": False, "labels": [], "author": {"login": "a"},
                       "headRefName": "x", "baseRefName": "main", "checks": "passing", "reviewDecision": "", "updatedAt": "2026-11-01T00:00:00Z",
                       "additions": 3, "deletions": 1, "part_of": "hub#40", **kw}
    issue = lambda **kw: {"repo": "boot", "number": 2, "title": "t", "state": "OPEN", "labels": [{"name": "bug"}], "author": {"login": "a"},
                          "comments": 0, "updatedAt": "2026-11-01T00:00:00Z", **kw}
    run = lambda **kw: {"repo": "boot", "databaseId": 3, "workflowName": "CI", "displayTitle": "t", "status": "completed", "conclusion": "success",
                        "event": "push", "headBranch": "main", "headSha": "abc", "createdAt": "2026-11-01T00:00:00Z", "updatedAt": "2026-11-01T00:01:05Z", **kw}
    cases = [("prs", pr(checks="failing"), False, "Needs you", "fix"), ("prs", pr(reviewDecision="CHANGES_REQUESTED", checks="pending"), False, "Needs you", "address"),
             ("prs", pr(checks="pending", headRefName="agent/x"), False, "From agent sessions", "review"),
             ("prs", pr(checks="pending"), True, "From agent sessions", "review"), ("prs", pr(checks="none"), False, "Everything else", "review"),
             ("issues", issue(labels=[]), False, "Untriaged", "triage"), ("issues", issue(), True, "In sessions", "implement"),
             ("issues", issue(), False, "Backlog", "implement"),
             ("actions", run(conclusion="failure"), False, "Failed", "fix"), ("actions", run(status="in_progress", conclusion=None), False, "Running", None),
             ("actions", run(), False, "Recent", "investigate")]
    offered = {"prs": [{"id": "pr-review", "verb": "review"}, {"id": "pr-fix-checks", "verb": "fix", "when": "failing"},
                       {"id": "pr-address-review", "verb": "address", "needs": "review"}],
               "issues": [{"id": "issue-triage", "verb": "triage"}, {"id": "implementor", "verb": "implement", "lead": True}],
               "actions": [{"id": "run-diagnose", "verb": "investigate", "lead": True}, {"id": "run-fix", "verb": "fix", "when": "failing"}]}
    kinds = {"prs": "pr", "issues": "issue", "actions": "run"}
    code = "".join(f"""{{const r = ROWS[{json.dumps(tab)}]({json.dumps(row)}); const s = {"{agent: {waiting: false}}" if in_session else "undefined"};
      const a = r.startable ? bestAction({json.dumps(kinds[tab])}, r.facts, offeredFor({json.dumps(offered[tab])}, r.facts)) : null;
      console.log(JSON.stringify([groupOf({json.dumps(tab)}, r, s), a && a.verb, r.sub]));}}""" for tab, row, in_session, _g, _v in cases)
    out = [json.loads(line) for line in _work_js(code).splitlines()]
    assert [(g, v) for g, v, _ in out] == [(g, v) for *_, g, v in cases]
    assert out[0][2] == "Part of hub#40 · +3 −1 · a · x → main" and out[-1][2] == "push on main · abc · 1m 5s"


def test_work_shows_github_actions_for_work_and_the_queue():
    """006 FR-008, FR-034, FR-009: the black button offers the two forms; the queue stays a Work view."""
    script = _app_js()
    entries = _component(script, "ghEntries")
    assert '{ id: "new-issue", label: "New issue…", panel: "new"' in entries and '{ id: "dispatch", label: "Run workflow…", panel: "dispatch"' in entries
    lists = _component(script, "WorkLists")
    assert '<${GhActions} kind="work"' in lists and "allowAll onChange=${chooseRepo}" in lists and "writeWorkRepo(name)" in lists
    assert 'query.tab === "queue" ? html`<${WorkQueue} />`' in _component(script, "Work")
    assert 'launch({ action: "new-issue", repos: [repo], describe: text' in _component(script, "NewIssue")
    assert "No workflow of ${repo} can be started by hand" in _component(script, "Dispatch")


# --- Overview (007/PR 1) -----------------------------------------------------------------------------------


def _overview_row(name, failing=0, prs=0, last=None):
    return {"name": name, "attention": {"failing_runs": failing, "open_prs": prs, "last_activity": last}}


def test_attention_order_is_failing_then_waiting_then_prs_then_activity():
    """007 FR-004: failing workflows first, then sessions waiting for you, then open PRs, then the newest activity; none last."""
    from hub.github import attention_key
    rows = [_overview_row("quiet"), _overview_row("old", last="2026-01-01T00:00:00Z"), _overview_row("new", last="2026-11-01T00:00:00Z"),
            _overview_row("prs", prs=3), _overview_row("fails", failing=1), _overview_row("fails-more", failing=2, last="2025-01-01T00:00:00Z")]
    waiting = {"old": 1}
    order = [r["name"] for r in sorted(rows, key=lambda r: attention_key(r, waiting.get(r["name"], 0)))]
    assert order == ["fails-more", "fails", "old", "prs", "new", "quiet"]


def _overview_js(fn):
    import shutil
    import subprocess
    if not shutil.which("node"):
        pytest.skip("node isn't installed")
    script = _app_js()
    src = script[script.index("function byAttention"):script.index("// 007 FR-007: one repository")]
    return subprocess.run(["node", "-e", src + fn], capture_output=True, text=True, check=True).stdout


def test_the_page_sorts_like_the_server_and_shows_five_then_the_rest():
    """byAttention in app.js orders as github.attention_key, with the page's waiting sessions; layerRows shows 5, then "Show N more"."""
    from hub.github import attention_key
    rows = [{**_overview_row(f"r{i}", failing=i % 3 == 0, prs=i % 4, last=f"2026-10-{i + 1:02d}T00:00:00Z"), "waiting": int(i == 7), "description": ""}
            for i in range(12)]
    rows.append({**_overview_row("never"), "waiting": 0, "description": "the boot loader"})
    out = json.loads(_overview_js(f"""const rows = {json.dumps(rows)};
      const a = layerRows(rows), all = layerRows(rows, {{ all: true }}), only = layerRows(rows, {{ attentionOnly: true }}), boot = layerRows(rows, {{ needle: "boot" }});
      console.log(JSON.stringify({{ shown: a.shown.map((r) => r.name), more: a.more, all: all.shown.length, allMore: all.more,
        order: all.rows.map((r) => r.name), only: only.rows.map((r) => r.name), boot: boot.shown.map((r) => r.name) }}));"""))
    expected = [r["name"] for r in sorted(rows, key=lambda r: attention_key(r, r["waiting"]))]
    assert out["order"] == expected and out["shown"] == expected[:5]
    assert out["more"] == 8 and (out["all"], out["allMore"]) == (13, 0)
    assert sorted(out["only"]) == sorted(r["name"] for r in rows if r["attention"]["failing_runs"] or r["waiting"])
    assert out["boot"] == ["never"], "the filter reads the description too"


def test_the_page_and_the_server_agree_on_every_tie():
    """#41 review: attention_key and byAttention are two copies of one order. Every mix of failing, waiting, open PRs and
    activity (none, older, newer), shuffled so ties come from both sides, sorts the same in both; ties keep their order."""
    import itertools
    import random
    from hub.github import attention_key
    combos = itertools.product((0, 1, 2), (0, 1), (0, 3), (None, "2026-01-01T00:00:00Z", "2026-11-01T00:00:00Z"))
    rows = [{**_overview_row(f"r{i}", failing=f, prs=p, last=t), "waiting": w} for i, (f, w, p, t) in enumerate(combos)]
    rows += [{**r, "name": r["name"] + "-twin"} for r in rows]
    random.Random(41).shuffle(rows)
    out = json.loads(_overview_js(f"console.log(JSON.stringify(layerRows({json.dumps(rows)}, {{ all: true }}).rows.map((r) => r.name)));"))
    assert out == [r["name"] for r in sorted(rows, key=lambda r: attention_key(r, r["waiting"]))]


def test_what_needs_attention_and_what_the_filter_finds():
    """007 FR-006: failing workflows or a session waiting for you; open PRs alone don't. The filter is typed lowercased by the
    page, reads name and description, and shows every match."""
    rows = [{**_overview_row("fails", failing=1), "waiting": 0}, {**_overview_row("waits"), "waiting": 2},
            {**_overview_row("prs", prs=4), "waiting": 0}, {**_overview_row("quiet"), "description": "The Boot loader"},
            *({**_overview_row(f"boot{i}"), "waiting": 0} for i in range(7))]
    out = json.loads(_overview_js(f"""const rows = {json.dumps(rows)};
      console.log(JSON.stringify({{ needs: rows.filter(needsAttention).map((r) => r.name),
        boot: layerRows(rows, {{ needle: "boot" }}), only: layerRows(rows, {{ attentionOnly: true, needle: "wait" }}).rows.map((r) => r.name),
        none: layerRows([]) }}));"""))
    assert out["needs"] == ["fails", "waits"], "a row with no waiting count isn't waiting"
    assert len(out["boot"]["shown"]) == 8 and out["boot"]["more"] == 0, "a typed filter shows every match, past five"
    assert out["only"] == ["waits"]
    assert out["none"] == {"rows": [], "shown": [], "more": 0}


def _store_with(repos, items):
    store = WorkStore(":memory:")
    author = {"login": "a"}
    for i in range(items):
        repo = repos[i % len(repos)]
        when = f"2026-10-{i % 28 + 1:02d}T00:00:00Z"
        if i % 2:
            store.upsert({"__typename": "PullRequest", "id": f"P{i}", "number": i + 1, "title": "t", "body": "", "state": "OPEN", "isDraft": False, "url": "u",
                          "createdAt": when, "updatedAt": when, "headRefName": "x", "baseRefName": "main", "headRefOid": "a" * 40, "reviewDecision": "",
                          "mergeable": "MERGEABLE", "author": author, "repository": {"name": repo}, "labels": {"nodes": []}, "assignees": {"nodes": []},
                          "comments": {"totalCount": 0, "nodes": []}, "additions": 1, "deletions": 0,
                          "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "FAILURE" if i % 3 == 0 else "SUCCESS"}}}]}})
        else:
            store.upsert({"__typename": "Issue", "id": f"I{i}", "number": i + 1, "title": "t", "body": "", "state": "OPEN", "url": "u", "createdAt": when,
                          "updatedAt": when, "author": author, "repository": {"name": repo}, "labels": {"nodes": []}, "assignees": {"nodes": []},
                          "comments": {"totalCount": 0, "nodes": []}})
    store.put("synced_at", "100.0")
    return store


def _run(repo, run_id, name, conclusion, created, branch="main", status="completed", workflow=None):
    from hub.workstore import run_row
    return run_row(repo, {"id": run_id, "name": name, "status": status, "conclusion": conclusion, "head_branch": branch, "head_sha": "a",
                          "created_at": created, "updated_at": created, "html_url": "u", "event": "push",
                          **({"workflow_id": workflow} if workflow is not None else {})})


def test_the_store_says_activity_failing_workflows_and_failing_prs():
    store = _store_with(["hub", "boot"], 6)
    for row in (_run("hub", 1, "CI", "failure", "2026-10-01T00:00:00Z"), _run("hub", 2, "CI", "success", "2026-10-02T00:00:00Z"),  # CI passes again
                _run("hub", 3, "Docs", "failure", "2026-10-03T00:00:00Z"), _run("hub", 4, "Lint", "failure", "2026-10-04T00:00:00Z", branch="topic"),
                _run("boot", 5, "CI", "timed_out", "2026-10-05T00:00:00Z"), _run("boot", 6, "CI", None, "2026-11-30T00:00:00Z", status="in_progress")):
        store.upsert_run(row)
    assert store.failing_workflows({"hub": "main", "boot": "main", "empty": "main"}) == {"hub": 1, "boot": 1, "empty": 0}, \
        "the newest finished run per workflow, on the default branch only"
    assert store.latest_activity()["boot"] == "2026-11-30T00:00:00Z"
    assert store.open_pr_checks() == {"boot": 1}, "item 3 (boot) is the one failing PR of the six"


def test_a_renamed_workflow_is_the_same_workflow():
    """#41 review: the key is the workflow's id, so the old name's failed run isn't its newest run forever."""
    store = WorkStore(":memory:")
    store.upsert_run(_run("hub", 1, "CI", "failure", "2026-10-01T00:00:00Z", workflow=10))
    store.upsert_run(_run("hub", 2, "Tests", "success", "2026-10-02T00:00:00Z", workflow=10))
    store.upsert_run(_run("hub", 3, "Docs", "failure", "2026-10-03T00:00:00Z", workflow=11))
    assert store.failing_workflows({"hub": "main"}) == {"hub": 1}


def test_a_run_kept_from_before_the_id_goes_by_its_names_id():
    """A row stored before `workflowId` was is the workflow its name has now, so it doesn't stay failing beside it."""
    store = WorkStore(":memory:")
    old = _run("hub", 1, "CI", "failure", "2026-10-01T00:00:00Z")
    old.pop("workflowId")
    store.upsert_run(old)
    store.upsert_run(_run("hub", 2, "CI", "success", "2026-10-02T00:00:00Z", workflow=10))
    assert store.failing_workflows({"hub": "main"}) == {"hub": 0}
    gone = _run("hub", 3, "Gone", "failure", "2026-10-03T00:00:00Z")
    gone.pop("workflowId")
    store.upsert_run(gone)
    assert store.failing_workflows({"hub": "main"}) == {"hub": 1}, "a name with no id-bearing run still counts by its name"


def test_a_cancelled_run_isnt_a_failure_and_a_repo_without_a_default_branch_has_none():
    """#41 review: `cancelled` is not failing, though it is the newest finished run; a null default branch matches no run,
    not the runs with no branch."""
    store = WorkStore(":memory:")
    store.upsert_run(_run("hub", 1, "CI", "failure", "2026-10-01T00:00:00Z", workflow=10))
    store.upsert_run(_run("hub", 2, "CI", "cancelled", "2026-10-02T00:00:00Z", workflow=10))
    store.upsert_run(_run("hub", 3, "Lint", "cancelled", "2026-10-02T00:00:00Z", workflow=12))
    store.upsert_run(_run("empty", 4, "CI", "failure", "2026-10-01T00:00:00Z", branch=None, workflow=20))
    assert store.failing_workflows({"hub": "main", "empty": None}) == {"hub": 0, "empty": 0}
    assert store.failing_workflows({"empty": None}) == {"empty": 0}, "no default branch at all: nothing to ask the store"


def test_overview_is_served_from_the_store_without_a_gh_call(github, hubd):
    """007 SC: 60 repositories and 500 items, all from the work store: no gh, no GraphQL."""
    names = [f"repo{i:02d}" for i in range(60)]
    hubd.nodes = [node(n, prs=i % 3, state="FAILURE" if i == 59 else "SUCCESS") for i, n in enumerate(names)]
    github.store = _store_with(names, 500)
    asyncio.run(github.overview())  # the first sync keeps the overview in the store
    for i, n in enumerate(names):
        github.store.upsert_run(_run(n, i + 1, "CI", "failure" if n == "repo07" else "success", "2026-10-01T00:00:00Z"))
    fresh = GitHub(hubd, CONFIG, store=github.store)
    fresh.sync = type("Sync", (), {"ready": lambda self: True, "status": lambda self: {"synced_at": 100.0}, "wake": lambda self: None})()
    hubd.commands.clear()
    view = asyncio.run(fresh.overview_page())
    assert hubd.commands == [], "nothing asked of gh"
    rows = [r for g in view["groups"] for r in g["repos"]]
    assert len(rows) == 60 and view["from_store"] is True
    by_name = {r["name"]: r for r in rows}
    assert by_name["repo07"]["attention"]["failing_runs"] == 1, "the store's runs"
    assert by_name["repo59"]["attention"]["failing_runs"] == 1, "a red head counts though the store's run of it passed"
    assert sum(r["attention"]["failing_runs"] for r in rows) == 2
    first = by_name["repo07"]
    assert view["totals"]["failing_prs"] == sum(1 for i in range(500) if i % 2 and i % 3 == 0)
    assert all(r["last_activity"] for r in rows) and first["last_commit"]["oid"] == "a"


def test_overview_before_a_sync_falls_back_to_the_heads_checks(github):
    view = asyncio.run(github.overview_page())
    rows = {r["name"]: r for g in view["groups"] for r in g["repos"]}
    assert rows["boot"]["attention"] == {"failing_runs": 1, "open_prs": 2, "last_activity": None}
    assert view["from_store"] is False and view["totals"]["failing_prs"] is None and rows["hub"]["failing_prs"] is None


def test_overview_page_static_parts():
    """007 FR-001, FR-002, FR-005–FR-008: the Needs you card opens the modal; the stats; filter, switch, collapse; each row's Launch…;
    no button inside a button."""
    script = _app_js()
    card = _component(script, "NeedsYouCard")
    assert "onClick=${() => needsYou()}" in card and "c.by_kind" in card and "c.longest_wait" in card
    overview = _component(script, "Overview")
    for text in ("Running sessions", "Open issues", "Open PRs", "<${KnowledgeStat} />", "Needs attention only", "Collapse all", "Expand all",
                 "Show ${g.more} more", "Unplaced"):
        assert text in overview, text
    card = _component(script, "RepoCard")
    assert 'launch({ repos: [r.name], from: { view: "Overview" } })' in card and "<${Strip}" in card and "SessionChip" in card
    assert card.count("<button") == 2 and '<div class="repo keycap"' in card, "the name and Launch… are two buttons side by side"
    assert "data.chunks" in _component(script, "KnowledgeStat")


# --- Roadmap (007/PR 2) ------------------------------------------------------------------------------------


def test_the_column_map_defaults_and_config():
    """007 FR-009: Status option names to the four columns, case-blind; config/repos.toml says the same as the default."""
    from hub.github import stage_map
    default = stage_map(None)
    assert {default[n] for n in ("todo", "planned", "backlog")} == {"planned"}
    assert (default["in progress"], default["in review"], default["done"]) == ("in_progress", "in_review", "done")
    assert stage_map(tomllib.loads(CONFIG.read_text())["roadmap"]) == default
    assert stage_map({"done": ["Shipped"]})["shipped"] == "done" and "done" not in stage_map({"done": ["Shipped"]})


def _project(options, items):
    return {"id": "P", "title": "t", "url": "u", "fields": {"nodes": [{"id": "F", "name": "Status", "options": options}]},
            "items": {"nodes": items}}


def _item(item_id, number, option=None, name=None, subs=()):
    values = [{"name": name, "optionId": option, "field": {"name": "Status"}}] if option else []
    return {"id": item_id, "fieldValues": {"nodes": values},
            "content": {"__typename": "Issue", "number": number, "title": "t", "url": "u", "state": "OPEN", "repository": {"name": "hub"},
                        "labels": {"nodes": []}, "assignees": {"nodes": [{"login": "syde"}]},
                        "subIssues": {"nodes": [{"number": n, "state": st, "repository": {"name": r}} for r, n, st in subs]}}}


def test_an_unknown_status_goes_to_planned_with_a_note():
    from hub.github import _board, stage_map
    options = [{"id": "a", "name": "In Progress"}, {"id": "b", "name": "Someday"}, {"id": "c", "name": "In review"}]
    board = _board(_project(options, [_item("I1", 1, "a", "In Progress"), _item("I2", 2, "b", "Someday"), _item("I3", 3, "c", "In review")]),
                   stage_map(None))
    names = {c["key"]: [i["id"] for i in c["items"]] for c in board["columns"]}
    assert names == {"planned": ["I2"], "in_progress": ["I1"], "in_review": ["I3"], "done": []}
    assert board["unmapped"] == ["Someday"] and board["columns"][0]["items"][0]["note"] == "Its status “Someday” has no column: shown under Planned."
    assert board["columns"][0]["options"] == [{"id": "b", "name": "Someday", "mapped": False}] and board["columns"][3]["options"] == []


def _issue(repo, number, body="", state="OPEN"):
    return {"repo": repo, "number": number, "body": body, "state": state}


def test_progress_is_sub_issues_and_part_of_each_counted_once():
    """007 FR-010: the union of sub-issues and "Part of hub#40" issues, per repository, each issue once; the store's
    state wins; another item's ref, a quoted line and a mention in a sentence don't count."""
    from hub.github import part_index, progress
    item = {"repo": "hub", "number": 40, "subs": [{"repo": "kernel", "number": 1, "closed": False}, {"repo": "boot", "number": 9, "closed": True}]}
    issues = [_issue("kernel", 1, "Part of hub#40", state="CLOSED"),  # a sub-issue that also says Part of, closed since the board was read
              _issue("kernel", 2, "Part of GlassineOS/hub#40\n\nWhy"), _issue("kernel", 3, "Text first.\n\nPart of hub#40"),
              _issue("kernel", 4, "Part of hub#41"), _issue("kernel", 5, "> Part of hub#40"), _issue("kernel", 6, "This is part of hub#40"),
              _issue("hub", 7, "Part of #40", state="CLOSED"), _issue("boot", 8, "Part of https://github.com/GlassineOS/hub/issues/40")]
    assert progress(item, part_index(issues)) == [{"repo": "boot", "done": 1, "total": 2}, {"repo": "hub", "done": 1, "total": 1},
                                      {"repo": "kernel", "done": 1, "total": 3}]
    assert progress({"repo": "hub", "number": 40, "subs": []}, part_index([])) == []


def test_progress_reads_the_repository_in_a_part_of_line_without_regard_to_case():
    from hub.github import part_index, progress
    issues = [_issue("kernel", 1, "Part of GlassineOS/Hub#40"), _issue("kernel", 2, "part of glassineos/hub#40"), _issue("kernel", 3, "PART OF HUB#41")]
    assert progress({"repo": "hub", "number": 40, "subs": []}, part_index(issues)) == [{"repo": "kernel", "done": 0, "total": 2}]
    assert progress({"repo": "Hub", "number": 41, "subs": []}, part_index(issues)) == [{"repo": "kernel", "done": 0, "total": 1}]


def test_progress_parses_each_issue_once_however_many_items_there_are(monkeypatch):
    """The Part of line of an issue is searched once per read, not once per board item."""
    import hub.github as gh
    calls = []
    real = gh.part_of
    monkeypatch.setattr(gh, "part_of", lambda body, repo=None: calls.append(body) or real(body, repo))
    issues = [_issue("kernel", n, f"Part of hub#{40 + n % 5}") for n in range(1, 31)]
    index = gh.part_index(issues)
    items = [{"repo": "hub", "number": 40 + n, "subs": []} for n in range(5)]
    assert [sum(p["total"] for p in gh.progress(i, index)) for i in items] == [6] * 5
    assert len(calls) == 30
    assert gh.progress({"repo": "hub", "number": 99, "subs": []}, index) == []


def test_the_roadmap_reads_progress_from_the_store(github, hubd):
    """Scenario 2: hub#1 is Done on the board; three kernel issues say they're Part of it, one closed: 1 of 3 done."""
    store = WorkStore(":memory:")
    author = {"login": "a"}
    for number, state in ((11, "CLOSED"), (12, "OPEN"), (13, "OPEN")):
        store.upsert({"__typename": "Issue", "id": f"K{number}", "number": number, "title": "t", "body": "Part of hub#1\n\nWork", "state": state, "url": "u",
                      "createdAt": "2026-01-01T00:00:00Z", "updatedAt": "2026-01-01T00:00:00Z", "author": author, "repository": {"name": "kernel"},
                      "labels": {"nodes": []}, "assignees": {"nodes": []}, "comments": {"totalCount": 0, "nodes": []}})
    github.store = store
    board = asyncio.run(github.project())
    item = board["columns"][3]["items"][0]
    assert item["progress"] == [{"repo": "kernel", "done": 1, "total": 3}] and board["from_store"] is True
    assert board["columns"][0]["items"][0]["progress"] == [], "a draft has no progress"


def test_a_session_that_reads_the_whole_project_gets_progress_marked_private(github, hubd):
    """The roadmap tool is read by sessions that see every repository: each progress row, and an item that names a private
    repository, says so. The page's own reads (no whole-project scope) are unchanged."""
    from hub.hubd_client import ALL_REPOS
    store = WorkStore(":memory:")
    for repo, number in (("kernel", 11), ("secret", 12)):
        store.upsert({"__typename": "Issue", "id": f"K{number}", "number": number, "title": "t", "body": "Part of hub#1\n\nWork", "state": "OPEN", "url": "u",
                      "createdAt": "2026-01-01T00:00:00Z", "updatedAt": "2026-01-01T00:00:00Z", "author": {"login": "a"}, "repository": {"name": repo},
                      "labels": {"nodes": []}, "assignees": {"nodes": []}, "comments": {"totalCount": 0, "nodes": []}})
    github.store = store

    async def public():
        return {"hub", "kernel"}
    github._public_repos = public

    async def read(whole):
        ALL_REPOS.set(whole)
        return (await github.project())["columns"][3]["items"][0]
    item = asyncio.run(read(True))
    assert {p["repo"]: p["private"] for p in item["progress"]} == {"kernel": False, "secret": True} and item["private"] is True
    plain = asyncio.run(read(False))
    assert "private" not in plain and not any("private" in p for p in plain["progress"])


def test_roadmap_page_static_parts():
    """007 FR-010–FR-012: the card's progress in words, who, its sessions, Plan issues… with the road action; opening a card
    opens its Work item, where Plan issues… is offered too."""
    script = _app_js()
    assert 'const planIssues = (repo, number, view) => launch({ action: "new-roadmap-item"' in script
    plan = script[script.index("const planIssues"):script.index("// 007 FR-010: progress per repository")]
    assert "Draft no strategic issue: every draft's parent is ${repo}#${number}." in plan, "the session is told to plan under the item"
    card = _component(script, "RoadmapCard")
    assert "<${Progress} rows=${item.progress} />" in card and "planIssues(item.repo, item.number, \"Roadmap\")" in card
    assert "sessionsOn(" in card and "SessionChip" in card and "item.assignees" in card and "road: 1" in card
    assert "`${p.done} of ${p.total} done`" in _component(script, "Progress")
    assert "options.find((o) => o.mapped)" in _component(script, "Roadmap"), "a move never picks an option with no column"
    assert 'road=${kind === "issue" && query.road === "1"}' in script and 'planIssues(repo, number, "Work")' in _component(script, "Starts")


# --- Knowledge: both indexes in one search (008) ---------------------------------------------------------
from hub import knowledge  # noqa: E402


class KnowledgeHub:
    """The two services Knowledge reads: the overview (what the host login sees) and the work store's search."""
    def __init__(self, rows=None, fail=None):
        self.rows = rows if rows is not None else [
            {"kind": "issue", "repo": "hub", "number": 3, "title": "LUT version 3 ships", "state": "OPEN", "url": "u3",
             "passage": "Why LUT version 3: the panel needs it", "meaning": 0.62},
            {"kind": "pr", "repo": "secret", "number": 9, "title": "LUT", "state": "OPEN", "url": "u9", "passage": "x", "meaning": 0.9}]
        self.fail = fail
        self.asked = []

    async def overview(self, fresh=False):
        return {"groups": [{"repos": [{"name": "hub"}, {"name": "boot"}]}]}

    async def work_search(self, query, kind=None, repo=None, state=None, k=8):
        self.asked.append((query, repo, state))
        self.k = k
        if self.fail:
            raise BadRequest(self.fail)
        words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 1]
        share = lambda r: sum(w in f"{r['title']}\n{r.get('full', r['passage'])}".lower() for w in words) / max(len(words), 1)
        return {"results": [{**r, "words": r.get("words", round(share(r), 3))} for r in self.rows if not repo or r["repo"] == repo]}

    def work_status(self):
        return {"enabled": True, "ready": True, "running": False, "error": None, "synced_at": 1.0,
                "counts": {"issue": 4, "pr": 2, "run": 30, "passages": 90}}


class KnowledgeDocs:
    """The docs search as it scores: score fuses ranks (2/61 at best), meaning is the cosine."""
    def __init__(self, fail=False, meaning=0.55, text="The LUT version is 3."):
        self.fail, self.meaning, self.text = fail, meaning, text
        self.exact_asked = 0

    def _rows(self):
        return [{"title": "Display", "heading": "LUT", "score": 0.0325, "meaning": self.meaning, "url": "https://docs.glassine.org/d#lut", "text": self.text}]

    async def search(self, q, k=5):
        if self.fail:
            raise RuntimeError("no index here")
        return {"results": self._rows()}

    async def exact(self, q, keep, k=8):
        self.exact_asked += 1
        return {"results": [r for r in self._rows() if keep(r)]}

    async def status(self):
        if self.fail:
            raise RuntimeError("no index here")
        return {"state": "stale", "chunks": 12, "latest_run": {"createdAt": "2026-11-01T00:00:00Z"}}


def test_knowledge_merges_both_domains_and_marks_the_words():
    found = asyncio.run(knowledge.search(KnowledgeDocs(), KnowledgeHub(), "LUT version"))
    assert [r["domain"] for r in found["results"]] == ["work", "docs"]  # best score first
    work = found["results"][0]
    assert [work["snippet"][a:b] for a, b in work["marks"]] == ["LUT", "version"]
    assert [work["title"][a:b] for a, b in work["title_marks"]] == ["LUT", "version"]
    assert found["good"] is True and all(d["ok"] for d in found["domains"])


def test_knowledge_shows_nothing_from_a_repository_the_login_cant_read():
    found = asyncio.run(knowledge.search(KnowledgeDocs(), KnowledgeHub(), "LUT", domains="work"))
    assert {r["repo"] for r in found["results"]} == {"hub"}  # not secret, which the overview doesn't list
    with pytest.raises(BadRequest, match="isn't a repository the hub can read"):
        asyncio.run(knowledge.search(KnowledgeDocs(), KnowledgeHub(), "LUT", repos="secret"))


def test_knowledge_refuses_a_planned_or_unknown_domain():
    for domains, words in (("code", "planned"), ("docs,shells", "not a domain"), ("docs,docs", "once")):
        with pytest.raises(BadRequest, match=words):
            asyncio.run(knowledge.search(KnowledgeDocs(), KnowledgeHub(), "LUT", domains=domains))


def test_knowledge_one_failed_domain_leaves_the_other():
    found = asyncio.run(knowledge.search(KnowledgeDocs(fail=True), KnowledgeHub(), "LUT"))
    assert [d["ok"] for d in found["domains"]] == [False, True] and "no index here" in found["domains"][0]["error"]
    assert found["results"] and all(r["domain"] == "work" for r in found["results"])


def test_knowledge_repositories_and_open_only_narrow_the_work_items():
    hub = KnowledgeHub()
    asyncio.run(knowledge.search(KnowledgeDocs(), hub, "LUT", domains="work", repos="hub,boot", open_only=True))
    assert hub.asked == [("LUT", "hub", "open"), ("LUT", "boot", "open")]


def test_knowledge_no_good_hits_offers_research():
    weak = KnowledgeHub(rows=[{"kind": "issue", "repo": "hub", "number": 1, "title": "t", "state": "OPEN", "url": "u", "passage": "p",
                               "meaning": 0.1, "words": 0.0}])
    assert asyncio.run(knowledge.search(KnowledgeDocs(meaning=0.1), weak, "why LUT version 3"))["good"] is False
    exact = asyncio.run(knowledge.search(KnowledgeDocs(), KnowledgeHub(), "panel needs", mode="exact"))
    assert exact["good"] is True and [r["number"] for r in exact["results"]] == [3]  # only the hit with every word
    assert asyncio.run(knowledge.search(KnowledgeDocs(), KnowledgeHub(), "nowhere words", mode="exact"))["good"] is False
    unembedded = KnowledgeHub(rows=[{"kind": "issue", "repo": "hub", "number": 1, "title": "t", "state": "OPEN", "url": "u", "passage": "p",
                                     "meaning": None, "words": 0.667}])
    assert asyncio.run(knowledge.search(KnowledgeDocs(), unembedded, "why LUT version 3", domains="work"))["good"] is False


def test_knowledge_needs_words_within_limits():
    for q, words in (("", "needs words"), ("x" * 501, "at most")):
        with pytest.raises(BadRequest, match=words):
            asyncio.run(knowledge.search(KnowledgeDocs(), KnowledgeHub(), q))
    with pytest.raises(BadRequest, match="mode"):
        asyncio.run(knowledge.search(KnowledgeDocs(), KnowledgeHub(), "LUT", mode="fuzzy"))


def test_knowledge_indexes_say_state_and_age():
    rows = {r["id"]: r for r in asyncio.run(knowledge.indexes(KnowledgeDocs(), KnowledgeHub()))}
    assert (rows["docs"]["state"], rows["docs"]["stale"], rows["docs"]["action"], rows["docs"]["can_act"]) == ("ready", True, "reindex", True)
    assert (rows["work"]["state"], rows["work"]["size"], rows["work"]["action"]) == ("ready", 6, "sync")  # issues and PRs, not runs
    assert (rows["code"]["state"], rows["code"]["action"]) == ("planned", None)
    failed = {r["id"]: r for r in asyncio.run(knowledge.indexes(KnowledgeDocs(fail=True), KnowledgeHub()))}
    assert failed["docs"]["state"] == "failed" and "no index here" in failed["docs"]["says"]


def test_knowledge_routes_need_a_login(client):
    assert client.get("/api/knowledge/search?q=x").status_code == 401
    assert client.get("/api/knowledge/indexes").status_code == 401


def test_knowledge_view_in_the_page():
    script = _app_js()
    view = _component(script, "Knowledge")
    for text in ("Research this…", "Open only", "Try:", "Exact words", "KN_LAYOUTS", "KnowledgeResult", "ResearchFlyout"):
        assert text in view, text
    assert "Pin as context" in _component(script, "KnowledgeResult") and "SessionChip" in _component(script, "KnowledgeResult")
    assert 'KN_PLANNED = ["code"]' in script and "disabled aria-pressed=\"false\" title=\"Not indexed yet\"" in script
    flyout = _component(script, "ResearchFlyout")
    assert 'action: "knowledge-research"' in flyout and "Plan a research session…" in flyout and "<${KnowledgeReports} />" in flyout
    assert 'kept: "1"' in _component(script, "KnowledgeReports") and "Follow up…" in _component(script, "KnowledgeReports")
    assert 'pins: [{ kind: "report", label: r.id }]' in _component(script, "KnowledgeReports")  # by its id, never its text
    assert "Run docs CI now" in _component(script, "KnowledgeIndexes") and "Ingest now" in _component(script, "KnowledgeIndexes")
    assert 'NO_REPO = ["knowledge"' in script and "noRepo" in _component(script, "LaunchBrief")


def test_knowledge_judges_docs_by_their_cosine_not_the_fused_rank():
    # The docs' own score fuses ranks and never passes 2/61; the cosine is what clears GOOD_SCORE (008 FR-006).
    found = asyncio.run(knowledge.search(KnowledgeDocs(meaning=0.55), KnowledgeHub(), "LUT version", domains="docs"))
    assert found["good"] is True and found["results"][0]["score"] == 0.55 and found["results"][0]["by"] == "meaning"
    weak = KnowledgeHub(rows=[{"kind": "issue", "repo": "hub", "number": 1, "title": "LUT", "state": "OPEN", "url": "u", "passage": "p", "meaning": 0.4}])
    both = asyncio.run(knowledge.search(KnowledgeDocs(meaning=0.55), weak, "LUT version"))
    assert [r["domain"] for r in both["results"]] == ["docs", "work"]  # one scale for both domains
    assert asyncio.run(knowledge.search(KnowledgeDocs(meaning=0.2), KnowledgeHub(rows=[]), "LUT version", domains="docs"))["good"] is False


def test_knowledge_a_hit_found_only_by_words_ranks_below_any_meaning_score():
    rows = [{"kind": "issue", "repo": "hub", "number": 1, "title": "LUT version", "state": "OPEN", "url": "u1", "passage": "p", "meaning": None},
            {"kind": "issue", "repo": "hub", "number": 2, "title": "panel", "state": "OPEN", "url": "u2", "passage": "p", "meaning": 0.35}]
    found = asyncio.run(knowledge.search(KnowledgeDocs(meaning=None, text="The LUT table"), KnowledgeHub(rows=rows), "LUT version"))
    assert [(r["domain"], r.get("number")) for r in found["results"]] == [("work", 2), ("work", 1), ("docs", None)]
    assert found["results"][1]["score"] is None and found["results"][1]["words"] == 1.0 and found["results"][1]["by"] == "words"


def test_knowledge_marks_count_utf16_units_as_the_page_slices():
    text = "🤖 Generated with Claude Code; the LUT version is 3"
    spans = knowledge.marks(text, "LUT version")
    utf16 = text.encode("utf-16-le")
    assert [utf16[2 * a:2 * b].decode("utf-16-le") for a, b in spans] == ["LUT", "version"]
    assert knowledge.marks("the LUT version", "LUT version") == [[4, 7], [8, 15]]  # plain text: unchanged


def test_knowledge_exact_words_on_work_use_the_whole_passage():
    rows = [{"kind": "issue", "repo": "hub", "number": 1, "title": "t", "state": "OPEN", "url": "u1", "passage": "the start",
             "full": "the start, and far below it the panel needs a waveform", "meaning": 0.2},
            {"kind": "issue", "repo": "hub", "number": 2, "title": "t", "state": "OPEN", "url": "u2", "passage": "panel", "meaning": 0.9}]
    hub = KnowledgeHub(rows=rows)
    found = asyncio.run(knowledge.search(KnowledgeDocs(), hub, "panel waveform", mode="exact", domains="work"))
    assert [r["number"] for r in found["results"]] == [1] and hub.k == knowledge.WORK_EXACT_K


def test_knowledge_exact_words_on_docs_search_every_passage():
    docs = KnowledgeDocs()
    found = asyncio.run(knowledge.search(docs, KnowledgeHub(), "version is", mode="exact", domains="docs"))
    assert docs.exact_asked == 1 and [r["title"] for r in found["results"]] == ["Display › LUT"]


def test_knowledge_exact_needs_a_usable_word():
    for q in ("C", "?", "a ?"):
        with pytest.raises(BadRequest, match="two letters"):
            asyncio.run(knowledge.search(KnowledgeDocs(), KnowledgeHub(), q, mode="exact"))
    assert asyncio.run(knowledge.search(KnowledgeDocs(), KnowledgeHub(), "C"))["query"] == "C"  # by meaning it can still be asked


class ExactSearcher(FakeSearcher):
    """A docs index whose ranked search finds one passage, though two have every word."""
    class site(FakeSearcher.site):
        @staticmethod
        def url(u):
            return f"https://docs.glassine.org/{u}"

    chunks = [{"title": "A", "heading": "a", "url": "a", "text": "LUT version table"},
              {"title": "B", "heading": "b", "url": "b", "text": "no match here"},
              {"title": "C", "heading": "c", "url": "c", "text": "the version of the LUT"}]

    def search(self, q, k):
        hit = types.SimpleNamespace(rank=1, score=0.0328, vector_score=0.61, url="https://docs.glassine.org/a", chunk=self.chunks[0])
        return [hit], 0.001


def test_docsearch_exact_finds_what_the_ranked_search_leaves_out(github):
    docs = DocSearch(github, loader=lambda: ExactSearcher())
    keep = lambda r: "lut" in r["text"].lower() and "version" in r["text"].lower()
    found = asyncio.run(docs.exact("LUT version", keep, 8))["results"]
    assert [(r["title"], r["meaning"]) for r in found] == [("A", 0.61), ("C", None)]  # ranked first, then the rest, once each


def test_read_report_is_listed_only_for_a_research_session_and_goes_to_hubd_under_its_token(github, hubd):
    from hubd.agents import Library
    library = Library(Path(__file__).parents[1] / "agents")
    assert "read_report" in listed_for({"session": "s", "tools": library.actions["knowledge-research"]["grant"].hub_tools, "persona": "researcher"})
    others = [a for a, spec in library.actions.items() if "read_report" in spec["grant"].hub_tools]
    assert others == ["knowledge-research"]
    listed = {t.name: t for t in asyncio.run(tools.build(GitHub(Hubd("/nonexistent"), CONFIG), FakeDocs()).list_tools())}
    assert listed["read_report"].annotations.read_only_hint is True

    async def call(**request):
        assert request == {"op": "result.report", "agent_token": "session-token", "id": "r-0123456789ab"}
        return {"ok": True, "report": {"id": "r-0123456789ab", "question": "q", "answer": "a"}}
    hubd.call = call

    async def go():
        hubd_client.CALLER.set("session-token")
        return await github.read_report("r-0123456789ab")
    assert asyncio.run(go())["answer"] == "a"


def test_the_page_tells_hubd_the_chosen_repositories_with_the_context():
    seen = []

    class Hubd(FakeHubd):
        async def call(self, **request):
            if not request["op"].startswith("agent."):
                return await super().call(**request)
            seen.append(request)
            return {"ok": True, "sees": [{"kind": "view", "label": "Work"}]}
    client = TestClient(web.build(Hubd(), None, FakeDocs(), secure_cookie=False, allowed_hosts={"testserver"}))
    signed_in(client)
    body = {"name": "steward", "screen": "Work", "repos": ["hub", "docs"], "text": "not here"}
    assert client.post("/api/agents/context", json=body, headers=ORIGIN).json()["sees"] == [{"kind": "view", "label": "Work"}]
    context = next(r for r in seen if r["op"] == "agent.context")
    assert (context["screen"], context["repos"]) == ("Work", ["hub", "docs"]) and "text" not in context


def test_the_steward_panel_opens_per_view_and_keeps_its_width():
    script = _app_js()
    # 010 FR-002: open beside Overview, Roadmap, Work and a work item; a rail beside Sessions, Knowledge and Notes.
    assert 'const STEWARD_OPEN = ["Overview", "Roadmap", "Work", "Work item", "Queue"];' in script
    for view in ("Sessions", "Knowledge", "Notes"):
        assert f'"{view}"' not in script.split("const STEWARD_OPEN = ")[1].split(";")[0]
    assert "keptRail" not in script and '"steward-panel"' in script
    # 010 FR-001: 320 to 760 px, a handle the keyboard moves, the width kept in this browser.
    assert "const STEWARD_WIDTH = { min: 320, max: 760" in script and '"steward-width"' in script
    handle = _component(script, "WidthHandle")
    for text in ('role="separator"', 'tabindex="0"', "aria-valuenow", "ArrowLeft", "ArrowRight", "onPointerMove"):
        assert text in handle, text
    css = (Path(__file__).resolve().parents[1] / "app" / "hub" / "static" / "style.css").read_text()
    assert "width: var(--dock-w, 440px)" in css and ".dock-handle { display: none; }" in css


def test_the_steward_panel_shows_what_hubd_says_it_was_told():
    script = _app_js()
    panel = _component(script, "Steward")
    # 010 FR-004: the chips are hubd's reply to the context it wrote, not the page's own guess.
    assert 'post("agents/context", { name: STEWARD, screen: seen.screen, kind: seen.kind, selection: seen.selection, repos: seen.repos })' in panel
    assert "r.sees" in panel and "chips.map" in panel
    assert "seenRepos(moved.query.repo)" in script and "seenRepos(moved.query.repos)" in script
    # 010 FR-005: the strip counts what Needs you counts for the Steward, and opens it filtered.
    assert 'r.status === "pending" && r.session === STEWARD' in panel and 'needsYou({ filter: "steward" })' in panel
    # 010 FR-006: a request in the Steward's chat with your words, not Launch; off while it isn't running.
    plan = _component(script, "PlanWithSteward")
    assert 'post("agents/say", { name: STEWARD, text, where })' in plan and "Start the Steward first" in plan
    assert "launch(" not in plan and "planFromSteward" not in script
    assert "＋ Plan new work with the Steward" in panel
    # 010 FR-003: the compact session view, with the model and its select.
    assert "<${StewardModel}" in panel and 'mode="compact"' in _component(script, "StewardSession")


def test_the_steward_panel_is_a_button_at_phone_width():
    script = _app_js()
    css = _style_css()
    # 001 FR-007, FR-008: at 760 px or less a floating button that opens a full sheet, at the same width the stylesheet
    # makes it one.
    assert 'const PHONE = "(max-width: 760px)";' in script and script.count("const PHONE =") == 1
    assert "@media (max-width: 760px) {" in css
    panel = _component(script, "Steward")
    # The per-view choice is the side panel's: on a phone it isn't applied, isn't kept, and the sheet closes with the view.
    assert "const open = phone ? sheet === view : view in panels ? panels[view] : panelOpen(view);" in panel
    assert panel.index("if (phone) return setSheet(next ? null : view);") < panel.index("keepPanel(view, !next);")
    assert "const [sheet, setSheet] = useSheet(view, phone);" in panel and "useEffect(() => setSheet(null), [view, phone]);" in _component(script, "useSheet") and 'query.addEventListener("change", on)' in _component(script, "usePhone")


def test_the_steward_chips_follow_the_line_on_disk_not_this_tabs_last_answer():
    panel = _component(_app_js(), "Steward")
    # 010 FR-004: another tab, or a phone, can write the line after this one; the chips are hubd's for what's on disk,
    # read again after each write, and this page's own answer only until then (or while the Steward has no folder).
    assert "const onDisk = state && state.sees && state !== toldWith.current ? state.sees : null;" in panel
    assert "const chips = onDisk || (told && told.key === seenKey ? told.chips : null);" in panel
    assert "toldWith.current = known.current; setTold({ key: seenKey, chips: r.sees || [] }); reload();" in panel
    # Back on a tab it tells the Steward its place again; a hidden tab writes nothing.
    assert 'window.addEventListener("focus", again)' in panel and 'document.addEventListener("visibilitychange", again)' in panel
    assert "if (document.hidden) return undefined;" in panel and "}, [running, seenKey, back]);" in panel


def test_the_page_drops_what_hubd_would_refuse_in_the_context():
    script = _app_js()
    # The same caps as hubd's: a name as long as GitHub allows, an id as long as an int64.
    assert "/^\\.?[A-Za-z0-9_][A-Za-z0-9._-]{0,99}$/" in _component(script, "seenRepos")
    assert "/^[A-Za-z0-9._-]{1,100}$/.test(repo" in _component(script, "seenFrom") and "/^[0-9]{1,20}$/.test(n" in _component(script, "seenFrom")
    from hubd import agents
    assert agents._SEEN_REPO_RE.pattern == r"\.?[A-Za-z0-9_][A-Za-z0-9._-]{0,99}" and agents._SELECTION_RE.pattern == r"[A-Za-z0-9._-]{1,100}#[0-9]{1,20}"


def test_knowledge_and_the_steward_chips_read_the_chosen_repositories_alike():
    """Review 5: one parser, so a crafted address can't make the Knowledge page and the chips name different repositories."""
    script = _app_js()
    assert "repos: seenRepos(q.repos)," in _component(script, "readKnowledge") and "seenRepos(moved.query.repos)" in _component(script, "seenFrom")
    if not shutil.which("node"):
        pytest.skip("node isn't installed")
    src = "\n".join(re.search(rf"\nconst {name} = .*?;\n", script)[0] for name in ("KN_DOMAINS", "KN_PLANNED", "SEEN_REPOS_MOST"))
    src += _component(script, "seenRepos") + _component(script, "readKnowledge")
    crafted = ",".join(["hub", "hub", "-x", "r" * 101, ".github"] + [f"r{i}" for i in range(12)])
    code = src + f"\nconsole.log(JSON.stringify([readKnowledge({{repos: {json.dumps(crafted)}}}).repos, seenRepos({json.dumps(crafted)})]));"
    page, chips = json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout)
    assert page == chips == ["hub", ".github"] + [f"r{i}" for i in range(8)]  # each once, names only, then the first ten


def test_home_and_end_on_the_width_handle_go_to_its_min_and_max():
    handle = _component(_app_js(), "WidthHandle")
    # Its value is the panel's width, so Home is aria-valuemin (narrowest) and End aria-valuemax (widest).
    assert "aria-valuemin=${STEWARD_WIDTH.min} aria-valuemax=${max} aria-valuenow=${width}" in handle
    assert "Home: STEWARD_WIDTH.min, End: max" in handle


def test_the_width_handle_reports_the_width_that_is_drawn():
    """Review 47: the 45 % cap is for windows up to 1000 px only, and the handle's maximum and value are what is drawn."""
    script, css = _app_js(), _style_css()
    assert "@media (max-width: 1000px) { .dock { max-width: 45vw; } }" in css
    assert re.search(r"^\.dock \{[^}]*max-width", css, re.M) is None, "the cap is only inside the width query"
    steward = _component(script, "Steward")
    assert "const shown = Math.min(width, room);" in steward and "--dock-w: ${shown}px" in steward
    assert "<${WidthHandle} width=${shown} max=${room}" in steward
    if not shutil.which("node"):
        pytest.skip("node isn't installed")
    src = "const STEWARD_WIDTH = { min: 320, max: 760, start: 440, step: 16 };\n"
    src += "\n".join(re.search(rf"\nconst {name} = .*?;\n", script, re.S)[0] for name in ("clampWidth", "widthRoom"))
    code = src + "\nconsole.log(JSON.stringify([[1440, 1001, 1000, 800, 761].map(widthRoom), clampWidth(700, widthRoom(800)), clampWidth(100, widthRoom(800)), clampWidth(700)]));"
    rooms, narrow, least, wide = json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout)
    # 1440 and 1001 px keep the spec's 760; up to 1000 px it's 45 % of the window, never under 320.
    assert rooms == [760, 760, 450, 360, 342] and (narrow, least, wide) == (360, 320, 700)
def _phone_block(css):
    start = css.index("@media (max-width: 760px) {")
    depth, i = 0, css.index("{", start)
    for i in range(i, len(css)):
        depth += {"{": 1, "}": -1}.get(css[i], 0)
        if depth == 0:
            return css[start:i + 1]
    raise AssertionError("the phone block isn't closed")


def test_one_phone_block_and_no_wide_fixed_widths_in_it():
    """A static check (001 FR-009): one @media block at 760 px holds the phone rules, and nothing in it is fixed wider
    than 360 px outside the boxes that scroll on their own."""
    css = _style_css()
    assert css.count("@media (max-width: 760px)") == 1
    # The only rule left at 1000 px is the Steward panel's cap beside a narrow page (761 to 1000 px).
    assert css.count("@media (max-width: 1000px)") == 1 and "max-width: 720px" not in css, "the phone rules are in the one block"
    block = _phone_block(css)
    scroll_boxes = (".board", ".diffbox", ".log", ".term", ".ask-code", ".ask-lines", ".steplog")
    for rule in re.findall(r"([^{}]+)\{([^{}]*)\}", block[block.index("{") + 1:]):
        selector, body = rule
        if any(box in selector for box in scroll_boxes):
            continue
        for prop, value in re.findall(r"(?<![-\w])((?:min-|max-)?width)\s*:\s*(\d+)px", body):
            assert int(value) <= 360, f"{selector.strip()}: {prop} {value}px"
    # Sheets fill the screen at phone width (001 FR-010), and the controls reach 44 px (001 FR-017).
    for sheet in ("dialog.sheet", "dialog.nw", "dialog.needs", "dialog.flyout", "dialog.transcript"):
        assert sheet in block, sheet
    assert ".dock-handle { display: none; }" in block and ".tick { width: 44px" in block
    # The 44 px box round a checkbox is for a finger: the desktop keeps the plain checkbox.
    assert ".boxhit {" in block and css.count(".boxhit {") == 1
    assert "input[type=\"checkbox\"] { width: 24px; height: 24px; }" in block and "label:has(> input[type=\"checkbox\"]) { min-height: 44px; }" in block


def test_reduced_motion_turns_motion_off():
    """001 FR-018: a reduced-motion block turns transitions and animations off; the app has no motion of its own."""
    css, script = _style_css(), _app_js()
    motion = css[css.index("@media (prefers-reduced-motion: reduce)"):]
    motion = motion[:motion.index("\n}")]
    assert "transition: none !important" in motion and "animation: none !important" in motion
    assert 'behavior: "smooth"' not in script and "@keyframes" not in css
    assert "cursorBlink: !reducedMotion()," in script


def test_the_phone_header_is_new_and_menu():
    """001 FR-007, FR-008: at 760 px or less the header has only "New" and "Menu", Menu holds the navigation, Needs you
    and the user line, and the Steward is a floating button opening a sheet."""
    script = _app_js()
    assert 'const PHONE = "(max-width: 760px)";' in script
    hub = _component(script, "Hub")
    phone = hub[hub.index("const header = phone ?"):hub.index(": html`<header class=\"top\">")]
    assert re.findall(r"<button|<\$\{(\w+)\}", phone) == ["", "MenuButton"], "one button (New) and the Menu button"
    assert "＋ New</button>" in phone and 'aria-label="New work"' in phone
    menu = _component(script, "MenuSheet")
    assert "useModal(ref);" in menu and "NAV.map" in menu and "aria-current" in menu
    assert "<${NeedsButton} asks=${asks} before=${close} />" in menu and "<${UsageMeter} />" in menu and "host.user" in menu
    button = _component(script, "MenuButton")
    assert "needsState(c)" in button and 'data-waits=${state === "blocking" ? "" : undefined}' in button and "aria-label=${`Menu${waits}`}" in button
    assert "const [menu, setMenu] = useSheet(route.path, phone);" in hub  # closes with the view and when the width leaves phone width
    steward = _component(script, "Steward")
    assert 'class="dock-s steward-fab"' in steward and "<${StewardSheet}" in steward
    # On a phone the sheet opens and closes without touching the wide panel's choice per view.
    assert "if (phone) return setSheet(next ? null : view);" in steward
    assert "useModal(ref);" in _component(script, "StewardSheet")


# --- checks across all views (001 FR-011, FR-015, FR-016, 006 SC-001) -------------------------------
def _rules(css):
    """Each rule's selector and body, outside @media blocks too."""
    return [(sel.strip(), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]


def test_yellow_marks_only_what_waits_for_the_maintainer():
    """001 FR-011: yellow (--highlight) is used only by rules for what waits for the maintainer; selections, tags, bars,
    notices and search marks use outlines or paper. 003 FR-012: of the cards, only blocking asks have a yellow head."""
    css, script = _style_css(), _app_js()
    yellow = sorted(sel for sel, body in _rules(css) if re.search(r"var\(--highlight\)", body))
    assert yellow == sorted([
        ".badge.mark",  # "Waiting for you" only, below
        "button.stat.blocking",
        ".waitbar",
        ".dock-count",
        ".dock-waiting",
        ".ask-tally.on",
        ".ask-head",  # a permission or question card; other cards override it (calm, steward, done)
        ".sesschip[data-waits], .sesschip[data-waits]:hover:not(:disabled)",
        ".icard.dense[data-waits] .icard-line .ask-kind",
        ".needs-open[data-waits], .needs-open[data-waits]:hover:not(:disabled)",
        ".il-btn.wfwaits",  # "Show the workflow" while its machine waits for your confirm, below
        '.wf-dg .wf-dg-ed[data-at="pending"] .wf-dg-lab rect',  # the diagram's exit whose move waits for your confirm
        ".sn-asks",  # Sessions › Running: "N cards for you" on a tree row or tile
        '.sn-live[data-live="waits"]::before',  # the mark of a session that waits for you, beside its words
    ]), yellow
    assert 'chip && chip.kind === "waits" && !machineOpen ? " wfwaits" : ""' in script
    for calm in (".ask.steward .ask-head", ".ask.done .ask-head", ".ask.calm .ask-head"):
        assert re.search(re.escape(calm) + r" \{ background: var\(--(sheet|paper)\)", css), calm
    # The badge class "mark" is given only to a session's "Waiting for you".
    marks = re.findall(r'[^\n]{0,60}"mark"[^\n]{0,20}', script)
    assert marks and all("Waiting for you" in line for line in marks), marks
    assert 'class="badge mark"' not in script


def _tag_end(text, i):
    depth = 0
    while i < len(text):
        if text.startswith("${", i):
            depth, i = depth + 1, i + 2
            continue
        if depth:
            depth += {"{": 1, "}": -1}.get(text[i], 0)
        elif text[i] == ">":
            return i + 1
        i += 1
    raise AssertionError("a tag isn't closed")


def _without_expressions(text):
    """An expression may be text, so it counts as some; a component (an icon) and a tag don't."""
    text = re.sub(r"<\$\{\w+\}[^>]*?/>", "", text)
    out, depth, i = [], 0, 0
    while i < len(text):
        if not depth and text.startswith("${", i):
            out.append("x")
            depth, i = 1, i + 2
            continue
        if depth:
            depth += {"{": 1, "}": -1}.get(text[i], 0)
        else:
            out.append(text[i])
        i += 1
    return re.sub(r"<[^>]*>", "", "".join(out))


def _unnamed_controls(script):
    unnamed = []
    for tag in ("button", "a"):
        for m in re.finditer(rf"<{tag}[\s>]", script):
            end = _tag_end(script, m.start())
            if "aria-label" in script[m.start():end]:
                continue
            if not _without_expressions(script[end:script.index(f"</{tag}>", end)]).strip():
                unnamed.append(script[m.start():end][:100])
    return unnamed


def test_every_button_and_link_has_a_name_and_every_dialog_the_shared_trap():
    """001 FR-015, FR-016: a button or link has text or an aria-label; every dialog opens through useModal, which
    makes it modal (Esc, the page inert) and keeps Tab inside it."""
    script = _app_js()
    assert _unnamed_controls('<button class="square" onClick=${f}><${Chevron} /></button>') != [], "the check finds an icon-only button"
    assert _unnamed_controls('<button aria-label="Close" onClick=${f}>×</button><a href="#">Work</a>') == []
    assert _unnamed_controls(script) == []
    assert script.count("showModal()") == 1 and "d.showModal();" in _component(script, "useModal")
    for name in re.findall(r"\nfunction (\w+)\(", script):
        body = _component(script, name)
        if "<dialog" in body:
            assert "useModal(" in body, f"{name} opens a dialog without the shared trap"
    assert 'e.key !== "Tab"' in _component(script, "trapTab") and "trapWrap(" in _component(script, "trapTab")
    # The terminal keeps Tab for itself, so F6 leaves it.
    assert 'e.key === "F6"' in _component(script, "TerminalView") and "focusPast(" in _component(script, "TerminalView")


def _node_json(script, names, body):
    """Runs `body` in node after the named top-level functions of app.js, as they are there; returns what it printed as JSON."""
    import shutil
    import subprocess
    if not shutil.which("node"):
        pytest.skip("node isn't installed")
    src = "\n".join(_component(script, name) for name in names)
    out = subprocess.run(["node", "-e", src + "\n" + body], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def test_the_trap_wraps_tab_and_shift_tab_from_every_place_focus_can_be():
    """001 FR-016, run in node on trapWrap as it is in app.js. When a control goes away focus lands on the dialog itself,
    and Shift+Tab from there has to go to the last control, not out of the dialog."""
    got = _node_json(_app_js(), ["trapWrap"], """
const first = {n: "first"}, mid = {n: "mid"}, last = {n: "last"}, page = {n: "page"};
const d = {n: "dialog", contains: (x) => [d, first, mid, last].includes(x)};
const all = [first, mid, last];
const to = (shift, at) => { const r = trapWrap(shift, at, d, all); return r ? r.n : null; };
console.log(JSON.stringify({
  shiftFromDialog: to(true, d), tabFromDialog: to(false, d),
  shiftFromFirst: to(true, first), tabFromLast: to(false, last),
  shiftFromMid: to(true, mid), tabFromMid: to(false, mid), tabFromFirst: to(false, first), shiftFromLast: to(true, last),
  shiftFromPage: to(true, page), tabFromPage: to(false, page),
}));""")
    assert got == {"shiftFromDialog": "last", "tabFromDialog": "first", "shiftFromFirst": "last", "tabFromLast": "first",
                   "shiftFromMid": None, "tabFromMid": None, "tabFromFirst": None, "shiftFromLast": None,
                   "shiftFromPage": "last", "tabFromPage": "first"}


def test_f6_goes_to_the_next_control_and_round_when_there_is_none_that_way():
    """001 FR-016, run in node on pickPast as it is in app.js: F6 and Shift+F6 leave a terminal for the nearest control after
    or before it, and wrap rather than stop at the last or first control."""
    got = _node_json(_app_js(), ["pickPast"], """
var Node = {DOCUMENT_POSITION_FOLLOWING: 4, DOCUMENT_POSITION_PRECEDING: 2};
const at = (n, pos) => ({n, pos});
const box = {compareDocumentPosition: (x) => x.pos};
const a = at("a", 2), b = at("b", 2), c = at("c", 4), e = at("e", 4);
const name = (x) => (x ? x.n : null);
console.log(JSON.stringify({
  next: name(pickPast([a, b, c, e], box, 1)), prev: name(pickPast([a, b, c, e], box, -1)),
  nextWraps: name(pickPast([a, b], box, 1)), prevWraps: name(pickPast([c, e], box, -1)),
  alone: name(pickPast([], box, 1)), aloneBack: name(pickPast([], box, -1)),
}));""")
    assert got == {"next": "c", "prev": "b", "nextWraps": "a", "prevWraps": "e", "alone": None, "aloneBack": None}


def test_every_dialog_has_a_name_a_screen_reader_can_read():
    """001 FR-015: each <dialog> has an aria-label or an aria-labelledby that points at an id the page sets."""
    script = _app_js()
    tags = re.findall(r"<dialog\b[^>]*>", script)
    assert len(tags) >= 11, "the check finds the dialogs"
    for tag in tags:
        labelled = re.search(r'aria-labelledby="([\w-]+)"', tag)
        assert "aria-label=" in tag or (labelled and f'id="{labelled.group(1)}"' in script), tag
    for dialog in ("Confirm", "LabelsDialog", "MergeDialog"):
        assert "aria-label" in re.search(r"<dialog\b[^>]*>", _component(script, dialog)).group(0), dialog


def test_a_disabled_menu_item_leaves_the_menu_open():
    """001 FR-016: Enter on a disabled item in the GitHub actions menu does nothing, so it doesn't close the menu and move
    focus with nothing said. A source-order check: the disabled test comes before the menu is shut."""
    go = _component(_app_js(), "GhActions")
    body = go[go.index("const go = (e) => {"):]
    assert body.index("if (e.disabled) return;") < body.index("if (menu) shut();")


# The GitHub writes the page makes, by component: the GitHub actions button and its forms, plus the Conversation's
# comment box and review-thread replies (006 FR-018, FR-019). A write anywhere else fails here (006 SC-001).
GH_WRITERS = {"LabelsDialog", "ghEntries", "GhActions", "NewIssue", "Dispatch", "Thread", "IssueDetail", "PrDetail"}


def test_github_writes_come_only_from_the_github_actions_button_and_its_forms():
    script = _app_js()
    writers = set()
    for m in re.finditer(r"post\((`|\")(\$\{base\}|prs/|issues/|runs/|workflows/)|post\(path,", script):
        before = script[:m.start()]
        writers.add(re.findall(r"\n(?:function |const )(\w+)", before)[-1])
    assert writers == GH_WRITERS, writers
    entries = _component(script, "ghEntries")
    # Every entry the button can't run names why (006 SC-001).
    assert "disabled:" in entries and '<span class="why">${e.disabled}</span>' in _component(script, "GhActions")


def test_the_page_no_longer_reads_the_old_routes():
    """The routes stay for the tools and tests; the page reads Needs you from the one interactions poll and starts
    sessions through Launch. The Steward's own Start and the editor's "Ask for a change…" (a workflow-change session, on no
    item, with your words as its notes) are the two agents/run left."""
    script = _app_js()
    for old in ('api("asks")', 'api("decisions")', '"agents/plan"', '"agents/start"', 'post("asks', "post(`asks/"):
        assert old not in script, old
    assert script.count('"agents/run"') == 2 and 'post("agents/run", { action: "project-steward" })' in script
    assert 'post("agents/run", { action: "workflow-change", notes })' in script


def test_the_editor_asks_the_workflow_author_and_a_design_card_opens_the_design_view():
    script = _app_js()
    editor = script[script.index("function WorkflowEditor("):script.index("function SaveDialog(")]
    assert "Ask for a change…" in editor and "AskChangeDialog" in editor
    ask = script[script.index("function AskChangeDialog("):script.index("function ProposeDialog(")]
    assert 'hash("shells", { name: r.name })' in ask and "disabled=${act.busy || !words.trim()}" in ask
    row = script[script.index("function DecisionRow("):]
    assert 'd.scope.type === "design"' in row and 'hash("design", { name: d.scope.design })' in row and "Look at the design" in row



_HOOKS = """
// A minimal hooks runtime: enough for useState and useEffect, with effects run after each render and renders repeated
// until nothing changes.
let slots = [], cursor = 0, dirty = false, pending = [], cleanups = [];
function useState(init) {
  const k = cursor++;
  if (!(k in slots)) slots[k] = typeof init === "function" ? init() : init;
  return [slots[k], (v) => { if (slots[k] !== v) { slots[k] = v; dirty = true; } }];
}
function useEffect(fn, deps) {
  const k = cursor++, prev = slots[k];
  if (!deps || !prev || deps.some((d, i) => d !== prev[i])) {
    pending.push(() => { if (cleanups[k]) cleanups[k](); const c = fn(); cleanups[k] = typeof c === "function" ? c : null; });
    slots[k] = deps;
  }
}
function render(component) {
  let out;
  do {
    dirty = false; cursor = 0; out = component();
    const run = pending; pending = []; run.forEach((f) => f());
  } while (dirty || pending.length);
  return out;
}
"""


def test_the_phone_state_and_the_sheets_run_in_node():
    """Review 47: usePhone on a stubbed matchMedia, and a sheet that is closed by a new view and by the width leaving phone
    width, run for real rather than searched for in the source."""
    if not shutil.which("node"):
        pytest.skip("node isn't installed")
    script = _app_js()
    src = _HOOKS + 'const PHONE = "(max-width: 760px)";\n' + _component(script, "usePhone") + "\n" + _component(script, "useSheet")
    code = src + """
// One live list, as a browser has: its matches changes and then it fires change.
let listeners = [];
const list = { matches: true, addEventListener: (t, f) => t === "change" && listeners.push(f), removeEventListener: (t, f) => { listeners = listeners.filter((l) => l !== f); } };
globalThis.window = { matchMedia: () => list };
const width = (to) => { list.matches = to; listeners.forEach((f) => f()); };
const log = [];
let view = "Work", set;
const page = () => { const phone = usePhone(); const [sheet, setSheet] = useSheet(view, phone); set = setSheet; return { phone, sheet }; };
let now = render(page); log.push(["starts on a phone", now.phone, now.sheet]);
set("Work"); now = render(page); log.push(["opened", now.phone, now.sheet]);
view = "Sessions"; now = render(page); log.push(["new view", now.phone, now.sheet]);
set("Sessions"); now = render(page); log.push(["opened again", now.phone, now.sheet]);
width(false); now = render(page); log.push(["wide", now.phone, now.sheet]);
width(true); now = render(page); log.push(["phone again", now.phone, now.sheet]);
console.log(JSON.stringify(log));
"""
    log = json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout)
    assert log == [["starts on a phone", True, None], ["opened", True, "Work"], ["new view", True, None],
                   ["opened again", True, "Sessions"], ["wide", False, None], ["phone again", True, None]]


def test_the_machine_panel_goes_with_the_login(client, hubd):
    """012 FR-026: the maintainer's moves need the page's login, a same-origin write, and go to hubd with its token."""
    assert client.get("/api/machines/s").status_code == 401
    assert client.post("/api/machines/s/move", json={"to": "fix"}, headers=ORIGIN).status_code == 401
    assert not hubd.commands
    signed_in(client)
    assert client.post("/api/machines/s/move", json={"to": "fix"}).status_code == 403, "same origin"
    got = client.get("/api/machines/s").json()
    assert got["path"] == ["work", "review"] and "ok" not in got
    assert client.get("/api/machines/s/history").json() == {"evaluations": [], "moves": [{"by": "hand"}]}
    assert hubd.commands[-1] == ("machine.history", {"op": "machine.history", "token": "good", "name": "s"})


def test_the_costs_go_with_the_login_and_an_item_is_a_repository_and_a_number(client, hubd):
    """012 FR-090: one session's piece of work, every piece on one item, each workflow's averages."""
    assert client.get("/api/machines/s/costs").status_code == 401
    assert client.get("/api/machine-costs").status_code == 401
    signed_in(client)
    got = client.get("/api/machines/s/costs").json()
    assert "ok" not in got and got["at_once"] == 0
    assert hubd.commands[-1] == ("machine.costs", {"op": "machine.costs", "token": "good", "session": "s"})
    client.get("/api/machine-costs")
    assert hubd.commands[-1][1] == {"op": "machine.costs", "token": "good", "workflows": True}
    client.get("/api/machine-costs?repo=boot&number=7")
    assert hubd.commands[-1][1] == {"op": "machine.costs", "token": "good", "repo": "boot", "number": 7}
    for bad in ("?repo=boot", "?number=7", "?repo=boot&number=-1", "?repo=boot&number=%C2%B2", "?repo=boot&number=1234567890"):
        assert client.get("/api/machine-costs" + bad).status_code == 400, bad


def test_a_widening_move_comes_back_waiting_and_is_confirmed_or_cancelled(client, hubd):
    signed_in(client)
    asked = client.post("/api/machines/s/move", json={"to": "merge-ready", "enter": "first", "by": "machine", "who": "x"}, headers=ORIGIN).json()
    assert asked["needs_confirm"] and asked["pending"] == "p1" and asked["adds"] == {"github": ["merge"]} and asked["state"] == "review"
    # Only the move's own fields reach hubd: who moved it and how come from hubd, never from the page.
    assert hubd.commands[-1] == ("machine.move", {"op": "machine.move", "token": "good", "name": "s", "to": "merge-ready", "enter": "first"})
    done = client.post("/api/machines/s/confirm", json={"pending": "p1", "accept": True}, headers=ORIGIN).json()
    assert done["moved"] and done["state"] == "merge-ready"
    no = client.post("/api/machines/s/confirm", json={"pending": "p1", "accept": False}, headers=ORIGIN).json()
    assert no["declined"] and not no["moved"]
    assert hubd.commands[-1][1]["accept"] is False
    client.post("/api/machines/s/rollback", json={"to": "x"}, headers=ORIGIN)
    assert hubd.commands[-1] == ("machine.rollback", {"op": "machine.rollback", "token": "good", "name": "s"})
    client.post("/api/machines/s/pause", json={"paused": True}, headers=ORIGIN)
    assert hubd.commands[-1][1] == {"op": "machine.pause", "token": "good", "name": "s", "paused": True}
    assert client.post("/api/machines/s/history", json={}, headers=ORIGIN).status_code == 400
    assert client.post("/api/machines/s/get", json={}, headers=ORIGIN).status_code == 400


def test_no_tool_moves_a_machine(hubd, github):
    """An agent doesn't move its own machine by hand: no tool reaches the machine ops, and the tool server has no such page."""
    listed = asyncio.run(tools.build(github, FakeDocs()).list_tools())
    assert not [t.name for t in listed if "machine" in t.name or "workflow_state" in t.name]
    source = (Path(tools.__file__)).read_text() + (Path(tools.__file__).parent / "github.py").read_text()
    assert not re.search(r'"machine\.(get|history|move|confirm|rollback|pause)"', source)
    with TestClient(main.agent_app(hubd, github, FakeDocs(), 9095), base_url="http://127.0.0.1:9095") as c:
        for path in ("/api/machines/s", "/api/machines/s/move"):
            assert c.post(path, json={"to": "x"}, headers={"authorization": "Bearer agent"}).status_code in (401, 404)
    assert not [cmd for cmd in hubd.commands if str(cmd[0]).startswith("machine.")]


def test_the_confirm_declines_or_leaves_the_move_waiting():
    """012 FR-024: Decline answers no; Not now and Esc close the confirm and the move keeps waiting. A session pill shows
    only the current state, with the whole path in its label."""
    script = _app_js()
    confirm = _component(script, "WidenConfirm")
    assert 'onClick=${() => onAnswer(false)}>Decline</button>' in confirm and 'onClick=${onClose}>Not now</button>' in confirm
    assert "onClose=${onClose}" in confirm  # Esc
    assert "Cancel" not in confirm
    chip = _component(script, "SessionChip")
    assert "<${StateChip} machine=${a.machine} ended=${a.ended} short />" in chip and "chip.said" in chip


# --- the personas' GitHub Apps: the page relays, hubd decides ----------------------------------------------------------
def test_github_sends_the_maintainer_back_to_the_page_with_no_login_needed(client):
    # The redirect from github.com is cross-site, so the strict cookie isn't sent: the callback asks for no login and only
    # moves code and state into the fragment, where no request carries them.
    r = client.get("/apps/callback?code=abcdefgh12&state=s_tate-123456", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/#/apps?code=abcdefgh12&state=s_tate-123456"
    assert r.headers["cache-control"] == "no-store"
    for bad in ("/apps/callback", "/apps/callback?code=x&state=abcdefghij", "/apps/callback?code=abcdefgh12&state=a%22%3E%3Cb"):
        assert client.get(bad, follow_redirects=False).headers["location"] == "/#/apps?failed=1"


def test_the_code_reaches_hubd_only_with_a_login_and_the_key_never_comes_back(client, hubd):
    body = {"code": "abcdefgh12", "state": "s_tate-123456"}
    assert client.post("/api/apps/convert", json=body, headers=ORIGIN).status_code == 401
    signed_in(client)
    assert client.post("/api/apps/convert", json=body).status_code == 403  # same origin, as every write
    r = client.post("/api/apps/convert", json=body, headers=ORIGIN)
    assert r.status_code == 200 and r.json() == {"persona": "reviewer", "app_id": 7, "slug": "glassine-reviewer", "replaced": False,
                                                 "install_url": "https://github.com/apps/glassine-reviewer/installations/new"}
    assert ("apps.convert", {"op": "apps.convert", "token": "good", "code": "abcdefgh12", "state": "s_tate-123456"}) in hubd.commands


def test_the_manifest_carries_the_browsers_origin_and_goes_only_to_github(client, hubd):
    signed_in(client)
    r = client.post("/api/apps/manifest", json={"persona": "reviewer"}, headers=ORIGIN)
    assert r.status_code == 200 and set(r.json()) == {"persona", "manifest", "url", "expires_in"}
    asked = [req for op, req in hubd.commands if op == "apps.manifest"][-1]
    assert asked["origin"] == "http://testserver" and asked["replace"] is False and asked["persona"] == "reviewer"
    hubd.manifest_url = "https://evil.example/apps/new"
    assert client.post("/api/apps/manifest", json={"persona": "reviewer"}, headers=ORIGIN).status_code == 400
    assert client.get("/api/apps").json() == {"apps": [{"persona": "reviewer", "app": False}]}


def test_the_page_may_post_a_form_to_github_and_nowhere_else():
    assert web.CSP.endswith("form-action 'self' https://github.com")


def test_the_callbacks_code_stays_out_of_the_access_log():
    import io
    import logging
    uvicorn.Config(lambda *a: None)  # sets up uvicorn's loggers, as the hub's own Configs do before it adds the filter
    web.redact_access_log()
    web.redact_access_log()  # once is enough
    logger = logging.getLogger("uvicorn.access")
    assert sum(isinstance(f, web.RedactCallback) for f in logger.filters) == 1
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    logger.addHandler(handler)
    level, logger.level = logger.level, logging.INFO
    try:
        logger.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:5", "GET", "/apps/callback?code=SECRETCODE1&state=nonce12345", "1.1", 303)
        logger.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:5", "GET", "/api/apps?x=1", "1.1", 200)
    finally:
        logger.removeHandler(handler)
        logger.level = level
    text = out.getvalue()
    assert "SECRETCODE1" not in text and "nonce12345" not in text and "/apps/callback?(hidden)" in text
    assert "/api/apps?x=1" in text
    assert "web.redact_access_log()" in (Path(main.__file__)).read_text()


def test_an_items_starts_lead_and_a_held_item_leads_with_its_instance():
    """A static check (012 FR-102 to FR-104): the item page's starts come from hubd's agent.starts; a held item shows its
    holder first, then the asks of its owner, the read-only starts beside it, and the hidden ones behind a disclosure."""
    script = _app_js()
    starts = _component(script, "Starts")
    assert 'post("agents/starts", { object: kind, repo, number })' in script and "<${Starts} key=${current.key}" in script
    assert "function LaunchRow(" not in script and "BEST_VERB" not in script
    assert 'class="primary lead"' in starts and "Quick tasks" in starts and "<span class=\"eyebrow\">May</span>" in starts
    assert ">Held by<" in starts and "<${SessionChip} session=${session} />" in starts and "<b>Next:</b> ${holder.next}" in starts
    assert 'post("agents/ask_owner", { object: kind, repo, number, ...body })' in starts
    assert "Runs beside it · read-only" in starts and "<details" in starts and "Hidden while ${holder.session} holds this" in starts
    assert 'size="lg"' in starts, "the state chip is yellow only when the holder waits for you (chipOf)"


def test_the_workflow_editor_has_a_starts_section_and_the_list_is_by_kind():
    """A static check (012 FR-105): every workflow is listed under the kinds its starts are on, or as managed only; the editor
    edits one start through hubd's workflow.start, shows what its session receives, and saves through the editor's save."""
    script = _app_js()
    section = _component(script, "StartsSection")
    assert "hub-workflows/${encodeURIComponent(name)}/start" in section and "onText(r.text)" in section
    assert "What the session receives" in section and "Item details · data, not instructions" in section
    assert "needs no confirm" in section and "<${StartsSection} name=${name}" in _component(script, "WorkflowEditor")
    listed = _component(script, "WorkflowList")
    assert "START_KINDS.map(" in listed and "Managed only" in listed and "w.managed_only" in listed
    assert "Starts that change" in _component(script, "SaveDialog")


def test_launchs_choices_are_the_starts():
    """005 FR-012 through 012 FR-102: Launch chooses among the starts by their labels: on an item, its kind's starts, then the
    new work any item can lead to (no one-per-repository or singleton start); with nothing covered, every start by kind."""
    script = _app_js()
    brief = _component(script, "LaunchBrief")
    assert "`For ${covers.map(ref).join(\", \")}`, leadFirst(actions.filter((a) => a.object === kindNow))" in brief
    assert '"Or new work from this", actions.filter((a) => NEW_FROM.includes(a.object) && a.object !== kindNow && !a.one)' in brief
    assert "START_KINDS.map(([k, words]) => [words, actions.filter((a) => a.object === k)])" in brief
    assert "${a.title}${RESULT_TAG[a.result]" in brief and "verbs.map" not in brief and "More…" not in brief


def test_a_refused_start_says_why_and_launchs_head_names_the_start_and_its_items():
    """On a fork's pull request a start that pushes is refused (hubd says why): the lead button is off with the reason beside
    it, other refused starts sit behind a disclosure. Launch's head names the chosen start and its items, as the board does."""
    script = _app_js()
    starts = _component(script, "Starts")
    assert 'const leadOff = lead && (lead.availability === "refused" || lead.availability === "hidden");' in starts
    assert "disabled=${leadOff}" in starts and "Can't start here · ${refused.length}" in starts
    assert '<b>${lead.availability === "hidden" ? "Can\'t start yet" : "Can\'t start here"}:</b> ${lead.why}.' in starts
    assert 's.availability === "hidden" || s.availability === "refused"' in starts
    modal, brief = _component(script, "LaunchModal"), _component(script, "LaunchBrief")
    assert ": chosen || \"Launch\";" in modal and "onChoose=${setChosen}" in modal and '<span class="nw-tag">Launch</span>' in modal
    assert "onChoose(`${action.title}${itemWords ? ` · ${itemWords}` : \"\"}`)" in brief


def test_with_a_holder_unknown_yet_the_starts_that_dont_run_beside_show_off_with_why():
    """No holder, but whether a session holds the item isn't known yet (unsure): hubd marks the starts that don't run beside a
    holder hidden. The page shows them, not live: the lead off with its reason, the tiles disabled saying why they wait."""
    script = _app_js()
    tile = _component(script, "StartTile")
    assert 'const waits = start.availability === "hidden";' in tile
    assert "disabled=${waits} onClick=${waits ? null : onOpen}" in tile and "${waits ? `Waits: ${start.why}` : start.ceiling}" in tile


def test_start_managed_and_managed_status_pass_on_how_a_session_under_you_stands():
    """An entry that starts by itself answers with how it stands, which the tool passes on; managed_status only reads."""
    plain = Hubd("/nonexistent")
    sent = []
    row = {"name": "engineer-epd-8", "entry": "engineer", "state": "Working", "idle": False, "ended": False}

    async def call(**request):
        sent.append(request)
        if request["op"] == "managed.start":
            return {"ok": True, "by_itself": True, "sessions": [row], "note": "engineer runs under you as engineer-epd-8."}
        return {"ok": True, "state": "work › implement", "entries": [{"entry": "engineer", "sessions": [row]}], "others": []}
    plain.call = call
    github = GitHub(plain, CONFIG)
    token = hubd_client.CALLER.set("session")
    try:
        assert asyncio.run(github.start_managed("engineer")) == {"by_itself": True, "sessions": [row],
                                                                 "note": "engineer runs under you as engineer-epd-8."}
        assert asyncio.run(github.managed_status()) == {"state": "work › implement", "entries": [{"entry": "engineer", "sessions": [row]}],
                                                        "others": []}
    finally:
        hubd_client.CALLER.reset(token)
    assert [r["op"] for r in sent] == ["managed.start", "managed.status"] and all(r["agent_token"] == "session" for r in sent)
    listed = listed_for({"session": "s", "tools": ["managed_status"], "persona": "x"})
    assert listed["managed_status"]["annotations"]["readOnlyHint"] is True


def test_the_sessions_tree_carries_each_items_state_from_the_work_store(hubd):
    """004 FR-015: an issue open or closed; a pull request draft, open or merged, its checks and the review verdict. GitHub's
    review decision wins; without one, the verdict a reviewer session returned; hubd's own state for one the store hasn't seen."""
    store = _store_with(["boot"], 2)  # boot#1: an open issue; boot#2: an open pull request with passing checks
    c = TestClient(web.build(hubd, GitHub(hubd, CONFIG, store=store), FakeDocs(), secure_cookie=False, allowed_hosts={"testserver"}))
    got = signed_in(c).get("/api/sessions/tree").json()
    items = got["tree"]["nodes"]["a"]["items"]
    assert got["sessions"] == [{"name": "a"}]
    assert items[0] == {"kind": "issue", "repo": "boot", "number": 1, "role": "covers", "state": "open", "title": "t"}
    assert {k: items[1][k] for k in ("state", "checks", "verdict")} == {"state": "open", "checks": "pass", "verdict": "fail"}
    assert {k: items[2][k] for k in ("state", "checks", "verdict")} == {"state": "merged", "checks": None, "verdict": None}
    assert items[3] == {"kind": "repo", "repo": "hub", "number": None, "role": "covers"}
    store.upsert({**_pr_node(2), "isDraft": True, "reviewDecision": "APPROVED"})
    items = signed_in(c).get("/api/sessions/tree").json()["tree"]["nodes"]["a"]["items"]
    assert items[1]["state"] == "draft" and items[1]["verdict"] == "pass"
    out = TestClient(web.build(hubd, GitHub(hubd, CONFIG, store=store), FakeDocs(), secure_cookie=False, allowed_hosts={"testserver"}))
    assert out.get("/api/sessions/tree").status_code == 401


def _pr_node(number):
    when = "2026-10-01T00:00:00Z"
    return {"__typename": "PullRequest", "id": f"P{number}", "number": number, "title": "t", "body": "", "state": "OPEN", "isDraft": False, "url": "u",
            "createdAt": when, "updatedAt": "2026-10-09T00:00:00Z", "headRefName": "x", "baseRefName": "main", "headRefOid": "a" * 40, "reviewDecision": "",
            "mergeable": "MERGEABLE", "author": {"login": "a"}, "repository": {"name": "boot"}, "labels": {"nodes": []}, "assignees": {"nodes": []},
            "comments": {"totalCount": 0, "nodes": []}, "additions": 1, "deletions": 0,
            "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "SUCCESS"}}}]}}


def test_the_inspector_shows_and_edits_each_entrys_prompt():
    """A static check (012 FR-048): each entry a state manages shows what its session receives, filled by hubd from an example
    item, and its prompt is edited through hubd's workflow.entry, like a start's."""
    script = _app_js()
    entry = _component(script, "EntryPrompt")
    assert "hub-workflows/${encodeURIComponent(name)}/entry" in entry and "onText(r.text)" in entry and "m.receives" in entry
    assert "needs no confirm" in entry and "never a start’s prompt" in entry
    assert "<${EntryPrompt} key=${m.name}" in _component(script, "Inspector")
    assert "onText=${setDraft} />" in _component(script, "WorkflowEditor")

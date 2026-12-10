# SPDX-License-Identifier: GPL-2.0-or-later
"""deploy/update.sh against a made-up workspace: bare "origin" repositories, stand-ins for systemctl, docker and tmux, and a
hubd and an app that answer from a thread. Nothing here touches the real hub or its service."""
import http.server
import json
import os
import shutil
import socket
import socketserver
import subprocess
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "-c", "protocol.file.allow=always"]


def git(cwd, *args):
    return subprocess.run([*GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(work, **files):
    for name, text in files.items():
        path = work / name.replace("__", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(work, "add", "-Af")
    git(work, "commit", "-qm", "change")
    git(work, "push", "-q", "origin", "HEAD:main")
    return git(work, "rev-parse", "HEAD")


class Fake:
    """The world: origins and their upstream clones in `up/`, the workspace in `ws/`, what's running in `run/`."""

    def __init__(self, tmp):
        self.tmp = tmp
        self.up, self.ws, self.run, self.state, self.stubs = (tmp / n for n in ("up", "ws", "run", "state", "stubs"))
        for d in (self.up, self.ws, self.run, self.state, self.stubs):
            d.mkdir()
        self.log = tmp / "calls.log"
        self.log.write_text("")
        self.upstream = {}
        for name in ("workspace", "hub", "docs"):
            origin = self.up / f"{name}.git"
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
            work = self.up / name
            git(self.up, "clone", "-q", str(origin), str(work))
            git(work, "checkout", "-q", "-b", "main")
            self.upstream[name] = work
        commit(self.upstream["docs"], README="docs")
        hub = self.upstream["hub"]
        (hub / "deploy").mkdir()
        shutil.copy(REPO / "deploy" / "update.sh", hub / "deploy" / "update.sh")
        commit(hub, **{"deploy/install.sh": f'#!/bin/sh\necho "install GLASSINE_UPDATE=${{GLASSINE_UPDATE:-}}" >> {self.log}\n'
                                       f'[ -e {tmp}/install-fails ] && exit 1\nrm -f {self.run}/down\ngit -C "$(dirname "$0")/.." rev-parse HEAD > {self.run}/hubd\n',
               "hubd/server_py": "v1", "app/page": "v1", "docs/notes": "v1", "Dockerfile": "FROM x", "compose.yaml": "x"})
        commit(self.upstream["workspace"], **{
            ".gitignore": "/*\n!/.gitignore\n!/workspace.toml\n!/ws\n", "workspace.toml": '[repo."hub"]\nurl = "x"\n[repo."docs"]\nurl = "x"\n',
            "ws": f'#!/bin/sh\necho "ws $*" >> {self.log}\n'})
        os.chmod(self.upstream["workspace"] / "ws", 0o755)
        git(self.upstream["workspace"], "update-index", "--chmod=+x", "ws")
        git(self.upstream["workspace"], "commit", "-qm", "exec")
        git(self.upstream["workspace"], "push", "-q", "origin", "HEAD:main")
        git(self.tmp, "clone", "-q", str(self.up / "workspace.git"), str(self.ws))
        for name in ("hub", "docs"):
            git(self.ws, "clone", "-q", str(self.up / f"{name}.git"), str(self.ws / name))
        self.write_running(hub=git(self.ws / "hub", "rev-parse", "HEAD"), app=git(self.ws / "hub", "rev-parse", "HEAD"))
        for name, script in {
            "systemctl": f'echo "systemctl $*" >> {self.log}',
            "docker": f'echo "docker $* HUB_COMMIT=$HUB_COMMIT" >> {self.log}\n[ -e {tmp}/docker-fails ] && exit 1\n'
                      f'echo "$HUB_COMMIT" > {self.run}/app',
            "tmux": f'[ "$1" = -L ] && [ "$3" = has-session ] && grep -qx "${{5#=}}" {tmp}/live 2>/dev/null',
        }.items():
            (self.stubs / name).write_text(f"#!/bin/sh\n{script}\n")
            (self.stubs / name).chmod(0o755)
        (tmp / "live").write_text("")
        self.servers = []
        self.sock = tmp / "hubd.sock"
        self._serve_hubd()
        self._serve_app()

    def write_running(self, hub=None, app=None):
        if hub:
            (self.run / "hubd").write_text(hub)
        if app:
            (self.run / "app").write_text(app)

    def _serve_hubd(self):
        run = self.run

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                self.rfile.readline()
                if (run / "down").exists():  # no answer, as when it isn't running
                    return
                commit = (run / "hubd").read_text().strip()
                self.wfile.write(json.dumps({"ok": True, "commit": commit}).encode() + b"\n")

        server = socketserver.ThreadingUnixStreamServer(str(self.sock), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.servers.append(server)

    def _serve_app(self):
        run = self.run

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"ok": True, "commit": (run / "app").read_text().strip()}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.servers.append(server)
        self.app_url = f"http://127.0.0.1:{server.server_port}"

    def stop_hubd(self):
        (self.run / "down").write_text("")

    def session(self, name, working=True, ended=False, live=True):
        d = self.state / "sessions" / name
        d.mkdir(parents=True)
        (d / "session.json").write_text("{}")
        if not working:
            (d / "idle").touch()
        if ended:
            (d / "ended").touch()
        if live:
            with open(self.tmp / "live", "a") as f:
                f.write(name + "\n")

    def update(self, *args, wait="2"):
        env = {**os.environ, "PATH": f"{self.stubs}:{os.environ['PATH']}", "HOME": str(self.tmp), "XDG_STATE_HOME": str(self.tmp / "s"),
               "HUBD_SOCKET": str(self.sock), "HUB_APP_URL": self.app_url, "UPDATE_WAIT": wait, "GIT_TERMINAL_PROMPT": "0"}
        (self.tmp / "s").mkdir(exist_ok=True)
        if not (self.tmp / "s" / "glassine-hub").exists():
            (self.tmp / "s" / "glassine-hub").symlink_to(self.state)
        return subprocess.run(["sh", str(self.ws / "hub" / "deploy" / "update.sh"), *args], capture_output=True, text=True, env=env, timeout=120)

    def calls(self):
        return self.log.read_text().splitlines()

    def head(self, name):
        return git(self.ws / name if name != "workspace" else self.ws, "rev-parse", "HEAD")


@pytest.fixture
def world(tmp_path):
    w = Fake(tmp_path)
    yield w
    for s in w.servers:
        s.shutdown()


def test_nothing_new_changes_and_restarts_nothing(world):
    done = world.update()
    assert done.returncode == 0, done.stderr + done.stdout
    assert "Moved: nothing" in done.stdout and "Restarted: nothing" in done.stdout
    assert world.calls() == ["ws sync"]


def test_a_change_outside_what_runs_moves_the_checkout_and_restarts_nothing(world):
    new = commit(world.upstream["hub"], docs__notes="v2")
    done = world.update()
    assert done.returncode == 0, done.stderr + done.stdout
    assert world.head("hub") == new and "left running" in done.stdout and "Restarted: nothing" in done.stdout
    assert not [c for c in world.calls() if c.startswith(("install", "docker"))]


def test_a_change_to_hubd_runs_install_once_and_checks_the_commit(world):
    old = world.head("hub")
    new = commit(world.upstream["hub"], hubd__server_py="v2")
    done = world.update()
    assert done.returncode == 0, done.stderr + done.stdout
    assert [c for c in world.calls() if c.startswith("install")] == ["install GLASSINE_UPDATE=1"]
    assert not [c for c in world.calls() if c.startswith("docker")]
    assert f"hub: {old[:9]} -> {new[:9]}" in done.stdout and "Restarted: hubd" in done.stdout
    assert f"hubd {new[:9]}" in done.stdout and "deploy/install.sh (restarts hubd once)" in done.stdout
    assert (world.state / "deployed-hubd").read_text().strip() == new
    assert f"git -C {world.ws / 'hub'} checkout {old[:9]}" in done.stdout  # how to go back


def test_a_change_to_the_app_rebuilds_the_container_with_its_commit(world):
    new = commit(world.upstream["hub"], app__page="v2")
    done = world.update()
    assert done.returncode == 0, done.stderr + done.stdout
    assert [c for c in world.calls() if c.startswith("docker")] == [f"docker compose up -d --build HUB_COMMIT={new}"]
    assert not [c for c in world.calls() if c.startswith("install")]
    assert "Restarted: app" in done.stdout and f"app {new[:9]}" in done.stdout


def test_changes_to_both_restart_both(world):
    commit(world.upstream["hub"], hubd__server_py="v2")
    commit(world.upstream["hub"], Dockerfile="FROM y")
    done = world.update()
    assert done.returncode == 0 and "Restarted: hubd app" in done.stdout


def test_a_dirty_hub_stops_everything_before_anything_moves(world):
    commit(world.upstream["workspace"], note="x")
    commit(world.upstream["hub"], hubd__server_py="v2")
    (world.ws / "hub" / "scratch").write_text("mine")
    before = (world.head("workspace"), world.head("hub"))
    done = world.update()
    assert done.returncode == 1 and "nothing was changed" in done.stderr and "hub (" in done.stderr and "uncommitted" in done.stderr
    assert (world.head("workspace"), world.head("hub")) == before and world.calls() == []


def test_the_workspace_root_has_to_be_able_to_move_too(world):
    commit(world.upstream["workspace"], note="x")
    (world.ws / "local").write_text("x")
    git(world.ws, "add", "-f", "local")
    git(world.ws, "commit", "-qm", "diverged")
    done = world.update()
    assert done.returncode == 1 and "workspace root" in done.stderr and "can't fast-forward" in done.stderr and world.calls() == []


def test_a_hub_on_another_branch_is_named(world):
    git(world.ws / "hub", "checkout", "-q", "-b", "mine")
    done = world.update()
    assert done.returncode == 1 and "is on mine, not main" in done.stderr


def test_another_checkout_that_cant_move_is_skipped_and_listed(world):
    new = commit(world.upstream["docs"], README="v2")
    (world.ws / "docs" / "README").write_text("local edit")
    commit(world.upstream["hub"], docs__notes="v2")
    done = world.update()
    assert done.returncode == 0, done.stderr
    assert "Skipped, and why:" in done.stdout and "docs: has uncommitted changes" in done.stdout
    assert world.head("docs") != new and (world.ws / "docs" / "README").read_text() == "local edit"
    git(world.ws / "docs", "checkout", "--", "README")
    done = world.update()
    assert world.head("docs") == new and "docs:" in done.stdout.split("Moved:")[1].split("Restarted")[0]


def test_the_root_moves_then_ws_sync_then_the_checkouts(world):
    commit(world.upstream["docs"], README="v2")
    new_root = commit(world.upstream["workspace"], note="x")
    world.update()
    assert world.head("workspace") == new_root and world.calls() == ["ws sync"]


def test_hubd_isnt_restarted_while_a_session_is_working(world):
    new = commit(world.upstream["hub"], hubd__server_py="v2")
    world.session("busy")
    world.session("resting", working=False)
    world.session("finished", ended=True)
    world.session("gone", live=False)
    old = world.head("hub")
    done = world.update()
    assert done.returncode == 1 and "  busy" in done.stderr and "resting" not in done.stderr and "finished" not in done.stderr
    assert "gone" not in done.stderr and world.head("hub") == old and world.calls() == []
    done = world.update("--force")
    assert done.returncode == 0, done.stderr + done.stdout
    assert world.head("hub") == new and "install GLASSINE_UPDATE=1" in world.calls()


def test_a_working_session_doesnt_matter_when_hubd_isnt_restarted(world):
    commit(world.upstream["hub"], app__page="v2")
    world.session("busy")
    assert world.update().returncode == 0


def test_check_only_looks(world):
    commit(world.upstream["hub"], hubd__server_py="v2")
    before = world.head("hub")
    done = world.update("--check")
    assert done.returncode == 0 and "nothing was changed" in done.stdout and "install.sh" in done.stdout
    assert world.head("hub") == before and world.calls() == []


def test_it_works_with_hubd_down_and_brings_it_up_even_with_nothing_new(world):
    world.stop_hubd()
    world.session("busy")  # nothing there to lose a request
    done = world.update()
    assert done.returncode == 0, done.stderr + done.stdout
    assert "not answering" in done.stdout and "install GLASSINE_UPDATE=1" in world.calls()
    assert f"hubd {world.head('hub')[:9]}" in done.stdout


def test_a_restart_that_fails_says_so_and_keeps_the_way_back(world):
    old = world.head("hub")
    commit(world.upstream["hub"], hubd__server_py="v2")
    (world.tmp / "install-fails").write_text("")
    done = world.update(wait="1")
    assert done.returncode == 1 and "FAILED" in done.stdout and "deploy/install.sh failed" in done.stdout
    assert f"checkout {old[:9]}" in done.stdout and (world.state / "deployed-hubd").read_text().strip() == old
    (world.tmp / "install-fails").unlink()
    done = world.update()  # the checkout is current now, but hubd never got it: still seen as changed
    assert done.returncode == 0, done.stdout + done.stderr
    assert world.calls().count("install GLASSINE_UPDATE=1") == 2


def test_a_container_that_doesnt_build_is_a_failure(world):
    commit(world.upstream["hub"], app__page="v2")
    (world.tmp / "docker-fails").write_text("")
    done = world.update(wait="1")
    assert done.returncode == 1 and "docker compose failed" in done.stdout


def test_an_unknown_option_is_refused(world):
    assert world.update("--nope").returncode == 2


def test_an_app_from_before_healthz_counts_as_up_and_says_no_commit(world):
    world.servers[1].shutdown()
    world.servers[1].server_close()

    class Old(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(404)
            self.end_headers()

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Old)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    world.servers.append(server)
    world.app_url = f"http://127.0.0.1:{server.server_port}"
    done = world.update()
    assert done.returncode == 0, done.stdout + done.stderr
    assert not [c for c in world.calls() if c.startswith("docker")] and "app -" in done.stdout

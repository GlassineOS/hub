#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# One command to bring the workspace and the hub up to date on this host, and restart only what changed.
#
#   deploy/update.sh [--check] [--force]
#
#   --check   look and say what it would do; change nothing
#   --force   restart hubd even while a session is working
#
# HUBD_SOCKET and HUB_APP_URL say where to ask whether hubd and the app are up, if they aren't at the defaults.
#
# Run it yourself from a shell, from anywhere: it finds the hub from its own path, and works with hubd down (that is when you
# need it most). No hub tool or agent runs it. It never forces anything: a checkout that is dirty, on another branch or that
# can't fast-forward is skipped and listed, and for the two it can't do without (the workspace root and the hub) it stops
# before changing anything. There is no automatic rollback: it prints the commit to go back to.
set -eu

repo=$(cd "$(dirname "$0")/.." && pwd)
root=$(dirname "$repo")
state=${XDG_STATE_HOME:-$HOME/.local/state}/glassine-hub
socket=${HUBD_SOCKET:-${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/glassine-hub/hubd.sock}
app_url=${HUB_APP_URL:-http://127.0.0.1:9094}
wait_seconds=${UPDATE_WAIT:-60}
# What a change to the hub's files means. hubd reads its code, the agent library and the UI pin when it starts; the app is an image.
hubd_paths='^(deploy/|hubd/|codemap/|agents/|app/ui\.ref$)'
app_paths='^(app/|config/|Dockerfile$|compose\.yaml$)'

check=0 force=0
for arg in "$@"; do
    case $arg in
        --check) check=1 ;;
        --force) force=1 ;;
        -h|--help) sed -n '3,17p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "update: unknown option $arg (try --help)" >&2; exit 2 ;;
    esac
done

say() { printf '%s\n' "$*"; }
die() { printf 'update: %s\n' "$*" >&2; exit 1; }
short() { printf '%.9s' "$1"; }

[ -d "$repo/.git" ] || [ -f "$repo/.git" ] || die "$repo is not a git checkout"
workspace=0
if [ -f "$root/workspace.toml" ] && [ "$(git -C "$root" rev-parse --show-toplevel 2>/dev/null)" = "$root" ]; then workspace=1; fi

# --- looking at one checkout --------------------------------------------------------------------------
# Sets: why (empty when it can move), def (its default branch), cur (where it is).
inspect() {
    why=
    git -C "$1" fetch --quiet origin 2>/dev/null || { why="can't fetch origin"; return 0; }
    def=$(git -C "$1" symbolic-ref --quiet --short refs/remotes/origin/HEAD 2>/dev/null | sed 's|^origin/||' || true)
    [ -n "$def" ] || def=main
    git -C "$1" rev-parse --verify --quiet "origin/$def" >/dev/null || { why="no origin/$def"; return 0; }
    cur=$(git -C "$1" symbolic-ref --quiet --short HEAD 2>/dev/null || echo "a detached HEAD")
    if [ "$cur" != "$def" ]; then why="is on $cur, not $def"
    elif [ -n "$(git -C "$1" status --porcelain)" ]; then why="has uncommitted changes"
    elif ! git -C "$1" merge-base --is-ancestor HEAD "origin/$def"; then why="has commits origin/$def doesn't, so it can't fast-forward"
    fi
}

repos() {  # the main checkouts workspace.toml lists that exist here, besides the hub
    [ "$workspace" = 1 ] || return 0
    sed -n 's/^\[repo\."\(.*\)"\]$/\1/p' "$root/workspace.toml" | while read -r name; do
        if [ "${name#.}" != hub ] && [ -e "$root/${name#.}/.git" ]; then printf '%s\n' "$name"; fi
    done
}

hubd_answers() {  # prints hubd's running commit ("-" if it doesn't say) and returns 0 if it answers a ping
    python3 - "$socket" <<'PY'
import json, socket, sys
try:
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(5)
    s.connect(sys.argv[1])
    s.sendall(b'{"op": "ping"}\n')
    reply = json.loads(s.makefile().readline())
except (OSError, ValueError):
    sys.exit(1)
print(reply.get("commit") or "-" if reply.get("ok") else "")
sys.exit(0 if reply.get("ok") else 1)
PY
}

app_answers() {  # likewise for the app
    python3 - "$app_url" <<'PY'
import json, ssl, sys, urllib.error, urllib.request
context = ssl.create_default_context()
context.check_hostname, context.verify_mode = False, ssl.CERT_NONE  # a certificate of its own is no reason to say it's down
try:
    reply = json.load(urllib.request.urlopen(sys.argv[1] + "/healthz", timeout=5, context=context))
except urllib.error.HTTPError:
    print("-")  # an app from before /healthz: it answered, and doesn't say which commit
    sys.exit(0)
except (OSError, ValueError):
    sys.exit(1)
print(reply.get("commit") or "-" if reply.get("ok") else "")
sys.exit(0 if reply.get("ok") else 1)
PY
}

working_sessions() {  # sessions whose terminal is live and whose turn hasn't ended
    [ -d "$state/sessions" ] || return 0
    for dir in "$state"/sessions/*/; do
        name=$(basename "$dir")
        [ -f "$dir/session.json" ] && [ ! -e "$dir/ended" ] && [ ! -e "$dir/idle" ] || continue
        tmux -L glassine-hub has-session -t "=$name" 2>/dev/null && echo "$name"
    done
    return 0
}

# --- 1. look first, change nothing --------------------------------------------------------------------
say "Looking at what would move..."
blocked=
if [ "$workspace" = 1 ]; then
    inspect "$root"
    if [ -n "$why" ]; then blocked="$blocked
  workspace root ($root) $why"; fi
    root_def=$def
fi
inspect "$repo"
if [ -n "$why" ]; then blocked="$blocked
  hub ($repo) $why"; fi
hub_def=$def
[ -z "$blocked" ] || die "nothing was changed. These must be able to move first:$blocked"

hub_old=$(git -C "$repo" rev-parse HEAD)
hub_target=$(git -C "$repo" rev-parse "origin/$hub_def")
# What's running was last made from the commit recorded here, so a run that stopped halfway is made up for on the next one.
base=$(cat "$state/deployed-hubd" 2>/dev/null || true)
git -C "$repo" cat-file -e "${base:-x}^{commit}" 2>/dev/null || base=$hub_old
app_base=$(cat "$state/deployed-app" 2>/dev/null || true)
git -C "$repo" cat-file -e "${app_base:-x}^{commit}" 2>/dev/null || app_base=$hub_old

hub_up=0; running_hubd=$(hubd_answers 2>/dev/null) && hub_up=1 || true
app_up=0; running_app=$(app_answers 2>/dev/null) && app_up=1 || true

decide() {  # $1 = the commit the hub will be at; sets do_install, do_build, do_up and the words for each
    do_install=0 do_build=0 do_up=0 reasons=
    changed=$(git -C "$repo" diff --name-only "$base" "$1" | grep -E "$hubd_paths" || true)
    app_changed=$(git -C "$repo" diff --name-only "$app_base" "$1" | grep -E "$app_paths" || true)
    if [ -n "$changed" ]; then
        do_install=1
        reasons="$reasons
  hubd: $(printf '%s\n' "$changed" | wc -l) changed file(s) in $(printf '%s\n' "$changed" | sed 's|/.*||' | sort -u | tr '\n' ' ')-> deploy/install.sh (restarts hubd once)"
    elif [ "$hub_up" = 0 ]; then
        do_install=1
        reasons="$reasons
  hubd: not answering on $socket -> deploy/install.sh to bring it up"
    else
        reasons="$reasons
  hubd: nothing in deploy/, hubd/, codemap/, agents/ changed -> left running"
    fi
    if [ -n "$app_changed" ]; then
        do_build=1
        reasons="$reasons
  app: $(printf '%s\n' "$app_changed" | wc -l) changed file(s) in $(printf '%s\n' "$app_changed" | sed 's|/.*||' | sort -u | tr '\n' ' ')-> docker compose up -d --build"
    elif [ "$app_up" = 0 ]; then
        do_up=1
        reasons="$reasons
  app: not answering on $app_url -> docker compose up -d"
    else
        reasons="$reasons
  app: nothing in app/, config/, Dockerfile, compose.yaml changed -> left running"
    fi
}
decide "$hub_target"
say "Decided, for the hub at $(short "$hub_target") (running now: hubd ${running_hubd:-not answering}, app ${running_app:-not answering}):$reasons"

sessions=
if [ "$do_install" = 1 ] && [ "$hub_up" = 1 ]; then sessions=$(working_sessions); fi
if [ -n "$sessions" ] && [ "$force" = 0 ]; then
    die "nothing was changed. Restarting hubd with sessions working could lose what they are waiting for; these are:
$(printf '%s\n' "$sessions" | sed 's/^/  /')
Wait for them, or run again with --force."
fi
if [ "$do_build$do_up" != 00 ]; then command -v docker >/dev/null || die "nothing was changed. The app needs docker, and it isn't on this host"; fi
if [ "$check" = 1 ]; then
    [ -z "$sessions" ] || say "(sessions working, which --force would restart hubd over: $(printf '%s' "$sessions" | tr '\n' ' '))"
    say "--check: nothing was changed."
    exit 0
fi

# --- 2. fetch and fast-forward ------------------------------------------------------------------------
# With nothing recorded yet, what's running is taken to be what's checked out, so a restart that fails halfway is made up for next time.
mkdir -p "$state"
[ -e "$state/deployed-hubd" ] || printf '%s\n' "$hub_old" > "$state/deployed-hubd"
[ -e "$state/deployed-app" ] || printf '%s\n' "$hub_old" > "$state/deployed-app"
moved= unchanged= skipped=
note_move() {  # name old new
    if [ "$2" = "$3" ]; then unchanged="$unchanged $1"
    else moved="$moved
  $1: $(short "$2") -> $(short "$3")"; fi
}
forward() {  # name path default
    old=$(git -C "$2" rev-parse HEAD)
    git -C "$2" merge --quiet --ff-only "origin/$3" >/dev/null || die "$1 could not fast-forward, though it looked possible. Nothing else was changed after it."
    if [ -f "$2/.gitmodules" ]; then git -C "$2" submodule update --init --recursive --quiet 2>/dev/null || skipped="$skipped
  $1: its submodules didn't update (git -C $2 submodule update --init)"; fi
    note_move "$1" "$old" "$(git -C "$2" rev-parse HEAD)"
}

if [ "$workspace" = 1 ]; then
    forward workspace "$root" "$root_def"
    if [ -x "$root/ws" ]; then "$root/ws" sync || die "ws sync failed. The workspace root has moved; nothing else was changed."; fi
    list=$(repos)
    while IFS= read -r name; do  # in this shell, from the list: skipped and moved are what the summary reads
        [ -n "$name" ] || continue
        path=$root/${name#.}
        inspect "$path"
        if [ -n "$why" ]; then skipped="$skipped
  $name: $why"; else forward "$name" "$path" "$def"; fi
    done <<LIST
$list
LIST
fi
forward hub "$repo" "$hub_def"
hub_new=$(git -C "$repo" rev-parse HEAD)

# --- 3. restart what changed --------------------------------------------------------------------------
if [ "$hub_new" != "$hub_target" ]; then  # fetched again by ws sync, and moved on: decide again from where it is
    decide "$hub_new"
    say "The hub moved past what was looked at; deciding again:$reasons"
    if [ "$do_install" = 1 ] && [ "$hub_up" = 1 ] && [ "$force" = 0 ] && [ -n "$(working_sessions)" ]; then
        die "the hub is now at $(short "$hub_new") but hubd was not restarted: sessions are working. Run again when they are done, or with --force."
    fi
fi
failed=
if [ "$do_install" = 1 ]; then
    say "Running deploy/install.sh..."
    GLASSINE_UPDATE=1 sh "$repo/deploy/install.sh" || failed="$failed
  deploy/install.sh failed"
fi
if [ "$do_build" = 1 ] || [ "$do_up" = 1 ]; then
    if [ "$do_build" = 1 ]; then say "Running docker compose up -d --build..."; build=--build; else say "Running docker compose up -d..."; build=; fi
    (cd "$repo" && HUB_COMMIT="$hub_new" docker compose up -d $build) || failed="$failed
  docker compose failed"
fi

# --- 4. did it come back ------------------------------------------------------------------------------
wait_for() {  # command, label
    n=0
    while [ "$n" -lt "$wait_seconds" ]; do
        if out=$("$1" 2>/dev/null); then printf '%s' "$out"; return 0; fi
        n=$((n + 1)); sleep 1
    done
    return 1
}
now_hubd="not restarted" now_app="not restarted"
if [ "$do_install" = 1 ] || [ "$hub_up" = 0 ]; then
    if now_hubd=$(wait_for hubd_answers); then
        if [ "$now_hubd" != "$hub_new" ] && [ "$now_hubd" != "-" ]; then failed="$failed
  hubd answers but runs $(short "$now_hubd"), not $(short "$hub_new")"; fi
    else
        now_hubd="not answering"; failed="$failed
  hubd didn't answer on $socket within ${wait_seconds}s (systemctl --user status glassine-hubd)"
    fi
else now_hubd=$(hubd_answers 2>/dev/null || echo "not answering"); fi
if [ "$do_build" = 1 ] || [ "$do_up" = 1 ] || [ "$app_up" = 0 ]; then
    if now_app=$(wait_for app_answers); then
        if [ "$do_build" = 1 ] && [ "$now_app" != "$hub_new" ]; then failed="$failed
  the app answers but is built from $now_app, not $(short "$hub_new")"; fi
    else
        now_app="not answering"; failed="$failed
  the app didn't answer on $app_url within ${wait_seconds}s (docker compose logs in $repo)"
    fi
else now_app=$(app_answers 2>/dev/null || echo "not answering"); fi

# --- 5. summary ---------------------------------------------------------------------------------------
say ""
say "Moved:${moved:- nothing}"
[ -z "$unchanged" ] || say "Already up to date:$unchanged"
[ -z "$skipped" ] || say "Skipped, and why:$skipped"
restarted=
[ "$do_install" = 0 ] || restarted="$restarted hubd"
[ "$do_build$do_up" = 00 ] || restarted="$restarted app"
say "Restarted:${restarted:- nothing}"
say "Running: hubd $(short "$now_hubd"), app $(short "$now_app"); the hub checkout is at $(short "$hub_new")"
if [ -n "$failed" ]; then
    say "FAILED:$failed"
    say "The old state is still there to go back to: git -C $repo checkout $(short "$hub_old") && sh $repo/deploy/install.sh"
    exit 1
fi
mkdir -p "$state"
printf '%s\n' "$hub_new" > "$state/deployed-hubd"
printf '%s\n' "$hub_new" > "$state/deployed-app"
if [ "$hub_new" != "$hub_old" ]; then say "To go back: git -C $repo checkout $(short "$hub_old") && sh $repo/deploy/install.sh"; fi

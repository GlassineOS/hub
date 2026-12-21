# SPDX-License-Identifier: GPL-2.0-or-later
"""Which program runs a session, and on which model (specs/013-agent-harnesses).

hubd speaks to a session through what it writes into its folder: settings.json (hooks), the persona, the prompt, a
tool token, and what it reads back: markers, status.json and a transcript. Claude Code takes those natively. Another
harness gets an adapter that honours the same contract, so nothing else in hubd cares which one runs.

A profile is {name, harness, model, effort, level}. Profiles and the defaults live in one file in hubd's state folder
that only a login changes. With no profile chosen or set as a default, a session starts as its action says, on Claude.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

CLAUDE, PI = "claude", "pi"
HARNESSES = (CLAUDE, PI)
LEVELS = ("deep", "standard", "light")
# The action library names Claude models. This is the level each stands for.
MODEL_LEVELS = {"fable": "deep", "opus": "deep", "sonnet": "standard", "haiku": "light"}
EFFORTS = {CLAUDE: ("low", "medium", "high", "xhigh"), PI: ("off", "minimal", "low", "medium", "high", "xhigh", "max")}
HEADLESS = ("planner", "drafter")  # they have a default like a persona
BRIDGE = Path(__file__).with_name("pi_bridge.ts")
MAX_PROFILES = 32
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._,()+-]{0,47}")
_PI_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._:/@-]*")
MODELS_FOR = 60  # seconds pi's list of models is kept
# pi's own names for its built-in tools, and the names hubd's grants and hooks use.
PI_TOOLS = {"Read": ("read",), "Grep": ("grep",), "Glob": ("find", "ls"), "Bash": ("bash",), "Edit": ("edit",), "Write": ("write",),
            "Skill": ("Skill",), "AskUserQuestion": ("AskUserQuestion",)}


class ProfileError(Exception):
    pass


def levels_of(action: dict) -> list[str]:
    """The levels an action allows, its usual one first."""
    return list(dict.fromkeys(MODEL_LEVELS.get(m, "standard") for m in action.get("models", ())))


class Profiles:
    def __init__(self, path: Path | None = None, pi: str = "pi", environment: dict | None = None):
        self.path, self.pi, self.environment = path, pi, dict(environment or {})
        self._models: tuple[float, list[str] | None, str | None] = (0.0, None, None)

    # --- the file ---------------------------------------------------------------------------
    def load(self) -> dict:
        """{profiles: [...], personas: {persona: name}, levels: {level: name}}. An unreadable file is an empty one."""
        try:
            data = json.loads(self.path.read_text()) if self.path else {}
            return self._checked(data)
        except (OSError, ValueError, ProfileError, TypeError, AttributeError):
            return {"profiles": [], "personas": {}, "levels": {}}

    @staticmethod
    def _checked(data) -> dict:
        if not isinstance(data, dict) or set(data) - {"profiles", "personas", "levels"}:
            raise ProfileError("the settings are {profiles, personas, levels}")
        profiles, names = [], set()
        listed = data.get("profiles", [])
        if not isinstance(listed, list) or len(listed) > MAX_PROFILES:
            raise ProfileError(f"at most {MAX_PROFILES} profiles")
        for p in listed:
            if not isinstance(p, dict) or set(p) != {"name", "harness", "model", "effort", "level"}:
                raise ProfileError("a profile is {name, harness, model, effort, level}")
            name, harness, model = p["name"], p["harness"], p["model"]
            if not isinstance(name, str) or not _NAME_RE.fullmatch(name) or name in names:
                raise ProfileError(f"not a profile name, or used twice: {name!r}")
            if harness not in HARNESSES:
                raise ProfileError(f"{name}: the harness is one of {', '.join(HARNESSES)}")
            good = model in MODEL_LEVELS if harness == CLAUDE else isinstance(model, str) and _PI_MODEL_RE.fullmatch(model)
            if not good:
                raise ProfileError(f"{name}: not a {harness} model: {model!r}" + (" (provider/model)" if harness == PI else ""))
            if harness == PI and model.split("/", 1)[0] == "anthropic":
                raise ProfileError(f"{name}: Claude models run in Claude Code only")
            if p["effort"] not in EFFORTS[harness]:
                raise ProfileError(f"{name}: {harness} efforts are {', '.join(EFFORTS[harness])}")
            if p["level"] not in LEVELS:
                raise ProfileError(f"{name}: the level is one of {', '.join(LEVELS)}")
            names.add(name)
            profiles.append(dict(p))
        out = {"profiles": profiles}
        for key in ("personas", "levels"):
            chosen = data.get(key, {})
            if not isinstance(chosen, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in chosen.items()):
                raise ProfileError(f"{key} is a table of profile names")
            if unknown := sorted(set(chosen.values()) - names):
                raise ProfileError(f"{key} names no such profile: {', '.join(unknown)}")
            out[key] = dict(chosen)
        if set(out["levels"]) - set(LEVELS):
            raise ProfileError(f"the levels are {', '.join(LEVELS)}")
        for level, name in out["levels"].items():
            if next(p["level"] for p in profiles if p["name"] == name) != level:
                raise ProfileError(f"{name} isn't a {level} profile")
        return out

    def save(self, data) -> dict:
        checked = self._checked(data)
        if self.path is None:
            raise ProfileError("profiles can't be saved here")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        scratch = self.path.with_suffix(".tmp")
        with os.fdopen(os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump(checked, f, indent=1)
        scratch.replace(self.path)
        return checked

    def get(self, name) -> dict | None:
        return next((p for p in self.load()["profiles"] if p["name"] == name), None)

    # --- choosing ---------------------------------------------------------------------------
    def choose(self, action: dict, persona: str) -> tuple[dict | None, str | None]:
        """The profile a session starts with when none was picked: (profile or None for what the action says,
        why the persona's own default was passed over)."""
        data = self.load()
        by_name = {p["name"]: p for p in data["profiles"]}
        allowed, passed = levels_of(action), None
        mine = by_name.get(data["personas"].get(persona))
        if mine:
            if mine["level"] in allowed:
                return mine, None
            passed = f"{mine['name']} is {mine['level']}, and this takes {' or '.join(allowed)}"
        return (by_name.get(data["levels"].get(allowed[0])) if allowed else None), passed

    # --- pi ---------------------------------------------------------------------------------
    def pi_models(self) -> tuple[list[str] | None, str | None]:
        """(provider/model names pi says it can use, or None and why)."""
        at, models, why = self._models
        if at and time.monotonic() - at < MODELS_FOR:
            return models, why
        models, why = None, None
        if not shutil.which(self.pi):
            why = "pi isn't installed on the host"
        else:
            try:
                done = subprocess.run([self.pi, "--offline", "--list-models"], capture_output=True, text=True, timeout=30,
                                      env={**os.environ, **self.environment})
                rows = [line.split() for line in done.stdout.splitlines()[1:]]
                models = [f"{r[0]}/{r[1]}" for r in rows if len(r) >= 2 and r[0] != "anthropic"]
                if done.returncode or not models:
                    models, why = None, "pi has no usable model: sign in or add one in pi"
            except (OSError, subprocess.SubprocessError) as e:
                why = f"pi didn't answer: {type(e).__name__}"
        self._models = (time.monotonic(), models, why)
        return models, why

    def view(self) -> dict:
        data = self.load()
        models, why = self.pi_models()
        rows = []
        for p in data["profiles"]:
            unavailable = None
            if p["harness"] == PI:
                unavailable = why or (None if p["model"] in models else f"pi has no model {p['model']}")
            rows.append({**p, "unavailable": unavailable})
        return {"profiles": rows, "personas": data["personas"], "levels": data["levels"],
                "harnesses": {CLAUDE: {"models": list(MODEL_LEVELS), "efforts": list(EFFORTS[CLAUDE]), "why": None},
                              PI: {"models": models or [], "efforts": list(EFFORTS[PI]), "why": why}}}


def with_profile(config: dict, profile: dict | None) -> dict:
    """The config as this profile runs it. A Claude profile leaves no harness in it: that's what a config without one is."""
    out = {k: v for k, v in config.items() if k not in ("harness", "profile")}
    if profile is None:
        return out
    out.update(profile=profile["name"], model=profile["model"], effort=profile["effort"])
    if profile["harness"] != CLAUDE:
        out["harness"] = profile["harness"]
    return out


def of(config: dict) -> str:
    return config.get("harness") or CLAUDE


# --- the pi adapter ---------------------------------------------------------------------------
def agent_dir(folder: Path, source: Path | None = None) -> Path:
    """A pi setup of the hub's own for limited sessions: your login and models, and none of your settings, extensions,
    tool servers or instructions. The files are links, so pi reads them; hubd never does."""
    source = source or Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / ".pi" / "agent")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in ("auth.json", "models.json", "models-store.json", "bin"):
        link = folder / name
        if (source / name).exists() and not link.is_symlink():
            link.unlink(missing_ok=True) if not link.is_dir() else shutil.rmtree(link)
            link.symlink_to(source / name)
    (folder / "settings.json").write_text(json.dumps({"quietStartup": True}))
    (folder / "mcp.json").write_text(json.dumps({"mcpServers": {}, "autoEnableCodemode": False}))
    return folder


def pi_tools(tools, hub_server: str) -> str:
    """--tools for a limited session: its own built-ins under pi's names, and the hub's server. Which of the hub's tools
    it may call is the bridge's to check, as that changes with its workflow state."""
    mine = [name for tool in tools for name in PI_TOOLS.get(tool, ())]
    return ",".join([*mine, f"mcp__{re.sub(r'[^A-Za-z0-9_]', '_', hub_server)}__*"])

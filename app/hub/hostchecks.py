# SPDX-License-Identifier: GPL-2.0-or-later
"""What the app itself needs, in the same form as the checks hubd reports (hubd/health.py), so the page lists them together."""
from __future__ import annotations

import importlib.util
from pathlib import Path


def _check(id: str, label: str, ok: bool, without: str, detail: str = "") -> dict:
    return {"id": id, "label": label, "ok": ok, "without": without, "detail": detail}


def app_checks(cache: Path | None, socket: str | None) -> list[dict]:
    """One cheap look each: nothing is imported, loaded or fetched. Called after hubd answered, so the connection is up."""
    onnx = importlib.util.find_spec("onnxruntime") is not None
    checks = [_check("hubd_link", "App to hubd", True, "Nothing that needs the host", socket or ""),
              _check("onnxruntime", "onnxruntime", onnx, "Search by words only", "" if onnx else "the app has no onnxruntime")]
    if onnx and cache is not None:
        try:
            have = any(True for _ in (Path(cache) / "models").rglob("*.onnx"))
        except OSError:
            have = False
        checks.append(_check("model", "Search model", have, "Search by words only",
                             "" if have else "not downloaded yet: it is fetched when the search first needs it"))
    return checks

# SPDX-License-Identifier: GPL-2.0-or-later
"""The app's own checks, which sit beside hubd's on the page."""
import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from hub import hostchecks  # noqa: E402


def by_id(cache=None):
    return {c["id"]: c for c in hostchecks.app_checks(cache, "/run/hubd.sock")}


def test_without_onnxruntime_search_is_by_words_only(monkeypatch, tmp_path):
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: None if name == "onnxruntime" else real(name, *a))
    checks = by_id(tmp_path)
    assert checks["onnxruntime"]["ok"] is False and checks["onnxruntime"]["without"] == "Search by words only"
    assert "model" not in checks  # nothing to run it with
    assert checks["hubd_link"]["ok"] is True


def test_the_model_is_there_when_a_file_of_it_is_in_the_cache(monkeypatch, tmp_path):
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: object() if name == "onnxruntime" else real(name, *a))
    assert by_id(tmp_path)["model"]["ok"] is False and by_id(tmp_path)["onnxruntime"]["ok"] is True
    (tmp_path / "models" / "x").mkdir(parents=True)
    (tmp_path / "models" / "x" / "model.onnx").write_text("")
    assert by_id(tmp_path)["model"]["ok"] is True
    assert "model" not in by_id(None)  # no cache, nothing to look in

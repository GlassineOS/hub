# SPDX-License-Identifier: GPL-2.0-or-later
"""Questions that ask the person nothing go back to the session (003 FR-028)."""
import asyncio

from hubd.asks import QUESTION_TOOL, asks_nothing
from hubd.server import Hubd


def _q(question, *labels):
    return {"questions": [{"question": question, "options": [{"label": x} for x in labels]}]}


def test_the_stand_ins_an_agent_really_sent_are_refused():
    assert asks_nothing(_q("placeholder", "continue")) and asks_nothing(_q("skip", "skip"))
    assert asks_nothing(_q("Continue?", "yes", "no")) and asks_nothing(_q("Shall I use the new layout?", "Yes"))


def test_a_real_question_is_asked():
    assert asks_nothing(_q("Skip the slow tests?", "Skip them", "Run them")) is None
    assert asks_nothing({"questions": [{"question": "Which name should it have?"}]}) is None
    assert asks_nothing({"questions": "x"}) is None and asks_nothing(None) is None


def test_it_is_said_before_anything_comes_up():
    got = asyncio.run(Hubd._before_asking(None, {"asks_first": []}, QUESTION_TOOL, _q("skip", "skip")))
    assert got.startswith("Not shown to the person")

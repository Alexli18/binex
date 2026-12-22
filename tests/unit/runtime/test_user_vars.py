"""Recovering ``${user.*}`` values from a run's snapshot (#183)."""

from __future__ import annotations

import pytest

from binex.models.workflow import NodeSpec, WorkflowSpec
from binex.runtime.user_vars import (
    MissingVariablesError,
    check_no_missing_vars,
    recover_user_vars,
    restore_user_vars,
)


def _spec(prompt: str, **inputs: str) -> WorkflowSpec:
    return WorkflowSpec(name="w", nodes={
        "a": NodeSpec(agent="llm://m", system_prompt=prompt, inputs=inputs, outputs=["o"]),
    })


@pytest.mark.parametrize(("current", "stored", "expected"), [
    ({"t": "About ${user.x}!"}, {"t": "About CATS!"}, {"x": "CATS"}),
    ({"t": "${user.x}"}, {"t": ""}, {"x": ""}),
    # Two variables in one string: solved once another field gives one of them
    ({"t": "${user.x} ${user.y}", "u": "${user.y}"}, {"t": "a b c", "u": "b c"},
     {"x": "a", "y": "b c"}),
    ({"t": "${user.x} ${user.y}"}, {"t": "a b c"}, {}),
    # The text around it was edited
    ({"t": "On ${user.x}"}, {"t": "About CATS"}, {}),
    # Edited so that it still fits, but another field disagrees
    ({"t": "About ${user.x}", "u": "${user.x}"}, {"t": "About CATS, briefly", "u": "CATS"}, {}),
    ({"l": ["-", "${user.x}"]}, {"l": ["-", "v"]}, {"x": "v"}),
])
def test_recover(current: dict, stored: dict, expected: dict) -> None:
    assert recover_user_vars(current, stored) == expected


def test_an_edited_prompt_gets_the_value_found_elsewhere() -> None:
    spec, values = restore_user_vars(
        _spec("New text on ${user.x}", t="${user.x}"), _spec("About CATS", t="CATS"),
    )
    assert spec.nodes["a"].system_prompt == "New text on CATS"
    assert values == {"x": "CATS"}


def test_text_that_went_to_the_run_as_it_is_stays() -> None:
    """E.g. a prompt file: variables in it were never substituted."""
    stored = _spec("Literal ${user.x}", t="CATS")
    spec, _ = restore_user_vars(_spec("Literal ${user.x}", t="${user.x}"), stored)
    assert spec.nodes["a"].system_prompt == "Literal ${user.x}"
    assert spec.nodes["a"].inputs == {"t": "CATS"}
    check_no_missing_vars(spec, stored, ["a"])


def test_a_given_value_wins_and_an_unknown_one_is_refused() -> None:
    template, stored = _spec("On ${user.x}"), _spec("About CATS")
    with pytest.raises(MissingVariablesError, match=r"--var x="):
        check_no_missing_vars(restore_user_vars(template, stored)[0], stored, ["a"])
    with pytest.raises(MissingVariablesError):  # a run without a snapshot
        check_no_missing_vars(template, None, ["a"])
    spec, _ = restore_user_vars(template, stored, {"x": "DOGS"})
    assert spec.nodes["a"].system_prompt == "On DOGS"
    check_no_missing_vars(spec, stored, ["a"])

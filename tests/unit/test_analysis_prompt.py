"""The AI's instructions are put together from the outcomes a workflow allows."""

from __future__ import annotations

import pytest

from app.services.analysis_prompt import (
    _OUTCOME_DEFINITIONS,
    PRIORITY_ORDER,
    build_system_prompt,
    build_tool_schema,
)
from app.services.workflows import WORKFLOWS, outcomes_for_workflow


def test_every_outcome_has_a_definition_and_a_priority() -> None:
    every = frozenset().union(*(w.outcomes for w in WORKFLOWS.values()))
    assert set(_OUTCOME_DEFINITIONS) == set(PRIORITY_ORDER) == every


@pytest.mark.parametrize("workflow_code", WORKFLOWS)
def test_the_ai_is_told_only_the_outcomes_it_may_choose(workflow_code: str) -> None:
    prompt = build_system_prompt(workflow_code)
    allowed = outcomes_for_workflow(workflow_code)
    assert {o for o in _OUTCOME_DEFINITIONS if f"\n- {o}: " in prompt} == allowed
    schema = build_tool_schema(workflow_code)["input_schema"]
    assert set(schema["properties"]["call_outcome"]["enum"]) == allowed

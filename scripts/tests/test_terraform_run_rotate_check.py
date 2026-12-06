"""
Unit tests for the rotation's checker in scripts/terraform_run.py (the terraform rotation's design, 5.9, Round Table
129, step 3d-3b).

A rotate step's plan held to exactly what its step makes. In every step no drift, import, moved address, deposed
object or replace. A checkpoint, a confirmation and a recorded decision change no resource, the anchor's root output
moving to their snapshot's alone. A phase's apply changes no output, and at each address the pending intent's phase
changes makes exactly the transition not yet applied. Every value is synthetic, a session rotation's four phases
from tests/rotation_phases.py.
"""

from __future__ import annotations

import copy
import itertools
import json

import pytest
import terraform_run as tr
from terraform_run import Refused
from tests.rotation_phases import (
    ACCEPTED,
    AFTER_ONE,
    CURRENT,
    FACTS,
    OUTSIDE,
    PHASES,
    SCHEDULE,
    SCHEMA,
    UNTIL,
    change,
    partly,
    phase_intent,
    phase_plan,
    phase_state,
)
from tests.rotation_states import BOOT, RELEASE

# each phase's addresses, and every set of them a failed apply could have finished already
DONE_CASES = [
    (phase, done)
    for phase in sorted(FACTS)
    for size in range(1, len(FACTS[phase]) + 1)
    for done in itertools.combinations(sorted(FACTS[phase]), size)
]


def _apply(phase: int, plan: dict, objects: dict | None = None, schema: dict | None = SCHEMA) -> list[str]:
    intent = phase_intent(phase)
    state  = phase_state(PHASES[phase][0] if objects is None else objects, intent)
    output = {"applied": BOOT, "head": intent, "pending": True}
    return tr.rotation_plan_findings(json.loads(json.dumps(plan)), "apply", state, output, schema)


def _at(plan: dict, address: str) -> dict:
    return next(item for item in plan["resource_changes"] if item["address"] == address)


def _one(found: list[str], said: str) -> None:
    assert len(found) == 1 and said in found[0], found

# ======================================================================================================================
# Each phase
# ======================================================================================================================

class TestEachPhase:
    """
    Each of the four phases' exact plan passes, whole or resumed after a partial result, and a transition missing or
    made twice is refused.
    """
    @pytest.mark.parametrize("phase", sorted(FACTS))
    def test_the_phases_exact_plan_passes(self, phase):
        assert _apply(phase, phase_plan(phase)) == []


    @pytest.mark.parametrize("phase, done", DONE_CASES)
    def test_a_resumed_apply_makes_the_transitions_not_yet_applied_alone(self, phase, done):
        # a failed apply that proved part of the phase, the rest the plan's (Round Table 129, L3)
        assert _apply(phase, phase_plan(phase, done), partly(phase, done)) == []


    @pytest.mark.parametrize("phase, done", [case for case in DONE_CASES if len(case[1]) == 1])
    def test_a_transition_the_plan_leaves_out_is_refused(self, phase, done):
        _one(_apply(phase, phase_plan(phase, done)), "its transition is")


    @pytest.mark.parametrize("phase, done", [case for case in DONE_CASES if len(case[1]) == 1])
    def test_a_transition_planned_again_at_an_address_already_after_is_refused(self, phase, done):
        _one(_apply(phase, phase_plan(phase), partly(phase, done)), "holds the intent's fact after already")


    def test_an_address_at_neither_side_goes_to_the_reconciliation(self):
        objects = copy.deepcopy(PHASES[2][0])
        objects[SCHEDULE]["text"] = UNTIL
        _one(_apply(2, phase_plan(2), objects), "reconciliation decides")

# ======================================================================================================================
# What a phase's apply refuses
# ======================================================================================================================

class TestAPhaseRefuses:
    """
    One change at a time from a phase's exact plan, each refused by name.
    """
    def test_a_change_at_an_address_the_phase_does_not_change_is_refused(self):
        plan  = phase_plan(1)
        moved = _at(plan, OUTSIDE)
        moved["change"].update({"actions": ["update"], "after": {**moved["change"]["before"], "value_wo_version": 4}})
        _one(_apply(1, plan), "changes no address but its phase's")


    @pytest.mark.parametrize("actions", [["delete", "create"], ["create", "delete"]])
    def test_a_replace_in_either_order_is_refused(self, actions):
        plan = phase_plan(3)
        _at(plan, CURRENT)["change"]["actions"] = actions
        found = _apply(3, plan)
        assert any("is replaced" in line for line in found) and any("its transition is" in line for line in found)


    def test_a_named_attribute_unknown_on_a_create_is_refused(self):
        plan    = phase_plan(1)
        created = _at(plan, ACCEPTED)["change"]
        del created["after"]["value_wo_version"]
        created["after_unknown"]["value_wo_version"] = True
        _one(_apply(1, plan), "creates value_wo_version other than the intent's fact after")


    def test_an_unknown_attribute_the_schema_does_not_compute_is_refused_on_a_create(self):
        plan = phase_plan(1)
        _at(plan, ACCEPTED)["change"]["after_unknown"]["text"] = True
        _one(_apply(1, plan), "creates text unknown")


    def test_a_computed_attribute_unknown_in_part_is_refused_on_a_create(self):
        plan = phase_plan(1)
        _at(plan, ACCEPTED)["change"]["after_unknown"]["id"] = {"part": True}
        _one(_apply(1, plan), "creates id unknown")


    def test_a_known_attribute_the_fact_does_not_name_is_refused_on_a_create(self):
        plan = phase_plan(1)
        _at(plan, ACCEPTED)["change"]["after"]["text"] = "a value the definition never named"
        _one(_apply(1, plan), "a known attribute the intent's fact after does not name")


    def test_a_create_over_an_object_it_held_is_refused(self):
        plan = phase_plan(1)
        _at(plan, SCHEDULE)["change"]["before"] = AFTER_ONE[SCHEDULE]
        _one(_apply(1, plan), "created over an object it held")


    @pytest.mark.parametrize("name, value, said", [
        ("value_wo_version", 8, "updates value_wo_version other than the intent's fact after"),
        ("target", ["production"], "changes target, which the intent's facts do not name"),
        ("comment", "moved", "changes comment, which the intent's facts do not name"),
    ])
    def test_an_update_other_than_its_fact_is_refused(self, name, value, said):
        plan = phase_plan(3)
        _at(plan, CURRENT)["change"]["after"][name] = value
        _one(_apply(3, plan), said)


    def test_an_update_from_another_before_is_refused(self):
        plan = phase_plan(3)
        _at(plan, CURRENT)["change"]["before"]["value_wo_version"] = 6
        _one(_apply(3, plan), "holds value_wo_version other than the intent's fact before")


    def test_an_update_to_a_value_unknown_is_refused(self):
        plan = phase_plan(3)
        _at(plan, CURRENT)["change"]["after_unknown"] = {"value_wo_version": True}
        _one(_apply(3, plan), "updates value_wo_version to a value unknown")


    def test_a_schedule_of_another_kind_is_refused(self):
        plan = phase_plan(2)
        _at(plan, SCHEDULE)["change"]["after"]["text"] = UNTIL
        _one(_apply(2, plan), "updates text other than the intent's fact after")


    def test_a_delete_of_another_object_is_refused(self):
        plan = phase_plan(4)
        _at(plan, ACCEPTED)["change"]["before"]["key"] = "ANOTHER"
        _one(_apply(4, plan), "deletes an object holding key other than the intent's fact before")


    def test_a_delete_leaving_an_object_after_is_refused(self):
        plan = phase_plan(4)
        _at(plan, SCHEDULE)["change"]["after"] = PHASES[4][0][SCHEDULE]
        _one(_apply(4, plan), "still holds an object after")


    @pytest.mark.parametrize("address", [ACCEPTED, OUTSIDE], ids = ["fact-address", "elsewhere"])
    def test_drift_anywhere_is_refused(self, address):
        plan = phase_plan(1)
        plan["resource_drift"] = [{"address": address, "change": {"actions": ["update"]}}]
        _one(_apply(1, plan), "drifted from the stored state")


    @pytest.mark.parametrize("extra, said", [
        ({"body": {"importing": {"id": "x"}}}, "is imported"),
        ({"previous_address": 'example_project.other["EXAMPLE_INPUT"]'}, "moved from"),
        ({"deposed": "00000001"}, "deposed object"),
    ], ids = ["import", "moved", "deposed"])
    def test_an_import_a_move_or_a_deposed_object_is_refused(self, extra, said):
        plan = phase_plan(1)
        held = PHASES[1][0][OUTSIDE]
        plan["resource_changes"].append(change(OUTSIDE, ["no-op"], held, held, **extra))
        assert any(said in line for line in _apply(1, plan))


    @pytest.mark.parametrize("changed, said", [
        ({"errored": True}, "marked errored"),
        ({"complete": False}, "incomplete"),
        ({"deferred_changes": [{"reason": "provider_config_unknown"}]}, "incomplete"),
    ])
    def test_an_errored_or_incomplete_plan_is_refused(self, changed, said):
        _one(_apply(1, {**phase_plan(1), **changed}), said)


    @pytest.mark.parametrize("name", [tr.ANCHOR_OUTPUT, "release"])
    def test_any_output_change_is_refused(self, name):
        plan = phase_plan(1)
        plan["output_changes"] = {name: {"actions": ["update"], "after": "v9.9.9"}}
        _one(_apply(1, plan), f"output {name} plans")


    def test_a_state_with_no_pending_intent_applies_no_phase(self):
        intent = phase_intent(1)
        state  = phase_state(PHASES[1][0], intent, pending = False)
        with pytest.raises(Refused, match = "no pending intent"):
            tr.rotation_plan_findings(phase_plan(1), "apply", state, None, SCHEMA)


    def test_no_finding_prints_a_value(self):
        plan = phase_plan(2)
        _at(plan, SCHEDULE)["change"]["after"]["text"] = UNTIL
        assert all("aaaaaaaaaaaaaaaa" not in line and "bbbb" not in line for line in _apply(2, plan))

# ======================================================================================================================
# The provider schema
# ======================================================================================================================

class TestTheSchema:
    """
    A set compared by its members whatever their order, and an unknown admitted only where the schema computes it.
    """
    def test_a_set_in_another_order_is_the_same_set(self):
        plan = phase_plan(1)
        _at(plan, ACCEPTED)["change"]["after"]["target"] = ["production", "preview"]
        assert _apply(1, plan) == []


    def test_without_the_schema_no_set_reorders_and_no_unknown_passes(self):
        plan = phase_plan(1)
        _at(plan, ACCEPTED)["change"]["after"]["target"] = ["production", "preview"]
        found = _apply(1, plan, schema = None)
        assert any("creates target other than" in line for line in found)
        assert any("creates id unknown" in line for line in found)


    def test_a_state_holding_a_set_in_another_order_holds_its_fact(self):
        intent  = phase_intent(3)
        objects = copy.deepcopy(PHASES[3][1])
        objects[CURRENT]["target"] = ["production", "preview"]
        after = {"present": True, "attributes": {"value_wo_version": 9, "target": ["preview", "production"]}}
        facts = {CURRENT: {**FACTS[3][CURRENT], "after": after}}
        state = phase_state(objects, intent)
        assert tr.facts_findings(state, facts, "after", SCHEMA) == []
        said = f"{CURRENT} holds target other than the intent's fact after"
        assert tr.facts_findings(state, facts, "after") == [said]

# ======================================================================================================================
# The other steps
# ======================================================================================================================

class TestTheOtherSteps:
    """
    A checkpoint, a confirmation and a recorded decision change no resource, the anchor's root output moving to their
    snapshot's alone, and refuse drift as the phase's apply does.
    """
    @staticmethod
    def _check(step: str, plan: dict) -> list[str]:
        intent = phase_intent(1)
        state  = phase_state(PHASES[1][0], BOOT, pending = False)
        output = {"applied": BOOT, "head": intent, "pending": True}
        return tr.rotation_plan_findings(plan, step, state, output, SCHEMA)


    @staticmethod
    def _quiet(moved: bool = True) -> dict:
        objects = PHASES[1][0]
        plan    = {
            "resource_changes": [change(address, ["no-op"], held, held) for address, held in sorted(objects.items())],
            "output_changes": {},
        }
        if moved:
            output = {"applied": BOOT, "head": phase_intent(1), "pending": True}
            plan["output_changes"][tr.ANCHOR_OUTPUT] = {"actions": ["update"], "after": output, "after_unknown": False}
        return plan


    @pytest.mark.parametrize("step", ["checkpoint", "confirm", "record"])
    @pytest.mark.parametrize("moved", [True, False])
    def test_the_anchor_output_moving_to_the_snapshots_passes(self, step, moved):
        assert self._check(step, self._quiet(moved)) == []


    @pytest.mark.parametrize("step", ["checkpoint", "confirm", "record"])
    def test_a_resource_change_is_refused(self, step):
        plan  = self._quiet()
        moved = _at(plan, OUTSIDE)
        moved["change"].update({"actions": ["update"], "after": {**moved["change"]["before"], "value_wo_version": 4}})
        _one(self._check(step, plan), "changes no address but its phase's")


    @pytest.mark.parametrize("step", ["checkpoint", "confirm", "record"])
    def test_drift_is_refused_before_pending_is_set(self, step):
        plan = self._quiet()
        plan["resource_drift"] = [{"address": OUTSIDE, "change": {"actions": ["update"]}}]
        _one(self._check(step, plan), "drifted from the stored state")


    @pytest.mark.parametrize("name, after", [
        (tr.ANCHOR_OUTPUT, {"applied": BOOT, "head": BOOT, "pending": False}),
        ("release", f"v{RELEASE}"),
    ], ids = ["another-head", "the-marker"])
    def test_any_other_output_change_is_refused(self, name, after):
        plan = self._quiet(moved = False)
        plan["output_changes"][name] = {"actions": ["update"], "after": after}
        _one(self._check("checkpoint", plan), f"output {name} plans")


    def test_a_step_that_is_none_of_the_modes_is_refused(self):
        with pytest.raises(Refused, match = "none of"):
            tr.rotation_plan_findings(self._quiet(), "rotate", {}, None, SCHEMA)

# ======================================================================================================================
# The command
# ======================================================================================================================

class TestTheCommand:
    """
    rotate-check reads the JSON decoded from the saved binary, the state, the snapshot and the schema, and reports.
    """
    @staticmethod
    def _files(tmp_path, plan: dict) -> list[str]:
        intent = phase_intent(1)
        files  = {
            "plan": plan,
            "state": phase_state(PHASES[1][0], intent),
            "snapshot": {"output": {"applied": BOOT, "head": intent, "pending": True}},
            "schema": SCHEMA,
        }
        argv   = ["rotate-check", "--step", "apply"]
        for name, value in files.items():
            path = tmp_path / f"{name}.json"
            path.write_text(json.dumps(value), encoding = "utf-8")
            argv += [f"--{name}", str(path)]
        return argv


    def test_the_exact_plan_passes(self, tmp_path, capsys):
        assert tr.main(self._files(tmp_path, phase_plan(1))) == 0
        assert "The rotation's checker, the rotate step apply PASSED" in capsys.readouterr().out


    def test_a_finding_fails_it_by_name(self, tmp_path, capsys):
        plan = phase_plan(1)
        plan["resource_drift"] = [{"address": OUTSIDE, "change": {"actions": ["update"]}}]
        assert tr.main(self._files(tmp_path, plan)) == 1
        out = capsys.readouterr().out
        assert f"ERROR: {OUTSIDE} drifted" in out and "FAILED, 1 findings" in out


    def test_a_plan_holding_a_key_twice_is_refused(self, tmp_path, capsys):
        argv = self._files(tmp_path, phase_plan(1))
        (tmp_path / "plan.json").write_text('{"errored": false, "errored": true}', encoding = "utf-8")
        assert tr.main(argv) == 2
        assert "REFUSED: the plan" in capsys.readouterr().out

"""
Unit tests for the rotation's checker in scripts/terraform_run.py (the terraform rotation's design, 5.9, Round Table
129, step 3d-3b).

A rotate step's plan held to exactly what its step makes. In every step no drift, import, moved address, deposed
object or replace, but in a phase's apply its own transition landed with its answer lost (Round Table 131). A
checkpoint, a confirmation and a recorded decision change no resource, the anchor's root output moving to their
snapshot's alone and wherever the stored output is another. A phase's apply changes no output, and at each address
the pending intent's phase changes makes exactly the transition not yet applied. Every value is synthetic, a session
rotation's four phases from tests/rotation_phases.py.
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
    KIND,
    OUTSIDE,
    PHASES,
    PROVIDER,
    SCHEDULE,
    SCHEMA,
    UNTIL,
    change,
    drift,
    landed_plan,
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

# each phase's update or delete landed with its answer lost, alone, together, and beside a transition already done
LANDED_CASES = [
    (2, (SCHEDULE,), ()),
    (3, (SCHEDULE,), ()),
    (3, (SCHEDULE,), (CURRENT,)),
    (4, (ACCEPTED,), ()),
    (4, (SCHEDULE,), ()),
    (4, (ACCEPTED, SCHEDULE), ()),
    (4, (SCHEDULE,), (ACCEPTED,)),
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
# A transition landed with its answer lost
# ======================================================================================================================

class TestALandedTransition:
    """
    A phase's apply admits a drift at an address its phase changes only as that phase's own update or delete landed
    with its answer lost, the stored object at its fact before, the refreshed one at its fact after or gone, nothing
    else on it changed and nothing planned there (Round Table 131, L9 and L11, the owner's "Admit in the apply
    (Recommended)" of 2026-12-06). Every other drift is refused, and every drift in another step.
    """
    @staticmethod
    def _landed(plan: dict, address: str, **changed) -> dict:
        entry = next(item for item in plan["resource_drift"] if item["address"] == address)
        entry["change"]["after"] = {**entry["change"]["after"], **changed}
        return plan


    @pytest.mark.parametrize("phase, landed, done", LANDED_CASES)
    def test_a_landed_update_or_delete_is_admitted_beside_the_rest_of_the_phase(self, phase, landed, done):
        assert _apply(phase, landed_plan(phase, landed, done), partly(phase, done)) == []


    def test_a_secrets_lost_update_leaves_its_version_before_and_is_written_again(self):
        # a write only version is never refreshed, so the plan updates it again with the verified bytes, as built
        assert _apply(3, phase_plan(3)) == []


    def test_a_drift_to_a_third_value_is_refused(self):
        plan = self._landed(landed_plan(2, (SCHEDULE,)), SCHEDULE, text = UNTIL)
        _one(_apply(2, plan), f"{SCHEDULE} holds text other than the intent's fact after")


    def test_a_drift_moving_an_attribute_the_facts_do_not_name_is_refused(self):
        plan = self._landed(landed_plan(2, (SCHEDULE,)), SCHEDULE, comment = "moved")
        _one(_apply(2, plan), "drifted comment, which the intent's facts do not name")


    def test_a_drift_from_a_stored_object_not_at_its_fact_before_is_refused(self):
        objects = copy.deepcopy(PHASES[2][0])
        objects[SCHEDULE]["text"] = UNTIL
        _one(_apply(2, landed_plan(2, (SCHEDULE,)), objects), "no transition of its phase landed")


    def test_a_delete_where_the_fact_after_holds_it_present_is_refused(self):
        plan = landed_plan(2, (SCHEDULE,))
        plan["resource_drift"][0]["change"].update({"actions": ["delete"], "after": None})
        plan["resource_changes"] = [item for item in plan["resource_changes"] if item["address"] != SCHEDULE]
        _one(_apply(2, plan), "its transition is an update")


    def test_an_update_where_the_fact_after_holds_it_absent_is_refused(self):
        plan = landed_plan(4, (SCHEDULE,))
        held = PHASES[4][0][SCHEDULE]
        plan["resource_drift"][0]["change"].update({"actions": ["update"], "after": {**held, "comment": "kept"}})
        _one(_apply(4, plan), "its transition is a delete")


    def test_a_landed_drift_with_its_transition_still_planned_is_refused(self):
        plan = landed_plan(2, (SCHEDULE,))
        plan["resource_changes"] = phase_plan(2)["resource_changes"]
        _one(_apply(2, plan), "holds the intent's fact after already and plans")


    def test_a_second_drift_at_one_address_is_refused(self):
        plan = landed_plan(2, (SCHEDULE,))
        plan["resource_drift"].append(copy.deepcopy(plan["resource_drift"][0]))
        _one(_apply(2, plan), "which no rotate step writes")


    def test_a_drift_at_a_create_address_is_refused(self):
        plan = phase_plan(1)
        plan["resource_drift"] = [drift(ACCEPTED, ["update"], None, AFTER_ONE[ACCEPTED])]
        _one(_apply(1, plan), "no transition of its phase landed")


    @pytest.mark.parametrize("step", ["checkpoint", "confirm", "record"])
    def test_a_landed_transition_is_refused_in_every_other_step(self, step):
        intent = phase_intent(2)
        output = {"applied": BOOT, "head": intent, "pending": True}
        plan   = {
            "resource_changes": [change(address, ["no-op"], held, held) for address, held in PHASES[2][1].items()],
            "resource_drift": landed_plan(2, (SCHEDULE,))["resource_drift"],
            "output_changes": {},
        }
        state  = phase_state(PHASES[2][0], intent)
        found  = tr.rotation_plan_findings(plan, step, state, output, SCHEMA)
        _one(found, f"{SCHEDULE} drifted from the stored state")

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
    def test_the_anchor_output_moving_to_the_snapshots_passes(self, step):
        assert self._check(step, self._quiet()) == []


    @pytest.mark.parametrize("step", ["checkpoint", "confirm", "record"])
    def test_an_output_the_snapshot_moves_left_unmoved_is_refused(self, step):
        # no step is returned as done with its output unwritten (Round Table 131, L5)
        _one(self._check(step, self._quiet(moved = False)), "plans no move")


    @pytest.mark.parametrize("step", ["checkpoint", "confirm"])
    def test_an_output_already_the_snapshots_needs_no_move(self, step):
        # a resumed checkpoint, or a confirmation run again on the intent it applied
        intent = phase_intent(1)
        output = {"applied": BOOT, "head": intent, "pending": True}
        state  = phase_state(PHASES[1][0], intent)
        assert tr.rotation_plan_findings(self._quiet(moved = False), step, state, output, SCHEMA) == []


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
        plan = self._quiet()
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

# ======================================================================================================================
# What the step proved, and what a failed apply leaves to do
# ======================================================================================================================

def _written(tmp_path, name: str, value: object) -> str:
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(value), encoding = "utf-8")
    return str(path)


class TestTheProvedOutput:
    """
    rotate-proved holds the state after a rotate step's apply to exactly the output its snapshot named, before the
    step returns its head or a proof time (Round Table 131, L5).
    """
    @staticmethod
    def _argv(tmp_path, stored: dict, output: dict | None) -> list[str]:
        intent = phase_intent(1)
        state  = phase_state(PHASES[1][1], intent)
        state["outputs"][tr.ANCHOR_OUTPUT]["value"] = stored
        argv = ["rotate-proved", "--state", _written(tmp_path, "after", state), "--snapshot"]
        if output is None:
            return [*argv, str(tmp_path / "none.json")]
        return [*argv, _written(tmp_path, "snapshot", {"output": output})]


    def test_the_confirmed_output_passes(self, tmp_path, capsys):
        intent = phase_intent(1)
        output = {"applied": intent, "head": intent, "pending": False}
        assert tr.main(self._argv(tmp_path, output, output)) == 0
        assert "PASSED" in capsys.readouterr().out


    def test_an_output_the_apply_did_not_write_fails(self, tmp_path, capsys):
        intent = phase_intent(1)
        stored = {"applied": BOOT, "head": intent, "pending": True}
        assert tr.main(self._argv(tmp_path, stored, {**stored, "applied": intent, "pending": False})) == 1
        assert "not the output the step's snapshot named" in capsys.readouterr().out


    def test_no_snapshot_proves_nothing(self, tmp_path, capsys):
        intent = phase_intent(1)
        assert tr.main(self._argv(tmp_path, {"applied": BOOT, "head": intent, "pending": True}, None)) == 1
        assert "proves nothing" in capsys.readouterr().out


class TestTheRotateSummary:
    """
    rotate-summary says the next rotate run finishes a failed step, never an older release, and for a phase's apply
    names each create the state lacks with the public attributes its fact after names, never a sensitive or write
    only value (Round Table 131, L15).
    """
    @staticmethod
    def _lines(tmp_path, capsys, objects: dict, step: str = "apply", schema: dict | None = SCHEMA) -> str:
        state = phase_state(objects, phase_intent(1))
        argv  = ["rotate-summary", "--state", _written(tmp_path, "after", state), "--step", step]
        if schema is not None:
            argv += ["--schema", _written(tmp_path, "schema", schema)]
        assert tr.main(argv) == 0
        return capsys.readouterr().out


    def test_each_create_the_state_lacks_is_named_with_its_public_attributes(self, tmp_path, capsys):
        out = self._lines(tmp_path, capsys, PHASES[1][0])
        assert "never an older release" in out and f"`{ACCEPTED}` is created by this phase" in out
        assert f"`{SCHEDULE}` is created by this phase" in out
        assert '  - key "EXAMPLE_SESSION_SECRET_ACCEPTED"' in out and '  - target ["preview", "production"]' in out
        assert "value_wo_version" not in out and "  - sensitive" not in out


    def test_a_create_the_state_holds_is_not_named(self, tmp_path, capsys):
        out = self._lines(tmp_path, capsys, partly(1, (ACCEPTED,)))
        assert f"`{ACCEPTED}`" not in out and f"`{SCHEDULE}`" in out


    def test_with_no_schema_the_addresses_are_named_alone(self, tmp_path, capsys):
        out = self._lines(tmp_path, capsys, PHASES[1][0], schema = None)
        assert f"`{ACCEPTED}`" in out and "  - " not in out


    @pytest.mark.parametrize("address", [
        'example_project.variable["A.B"]',
        'module.app["hub"].example_project.variable["A"]',
        'module.app[0].module.inner.example_project.variable[2]',
    ])
    def test_the_type_is_read_past_every_index_a_modules_among_them(self, address):
        assert tr._plan_resource_specs(SCHEMA, address) == SCHEMA["provider_schemas"][PROVIDER]["resource_schemas"][
            KIND
        ]["block"]["attributes"]


    def test_a_type_no_provider_holds_names_no_attribute(self):
        assert tr._plan_resource_specs(SCHEMA, 'other_kind.variable["A"]') == {}


    def test_another_step_names_no_address(self, tmp_path, capsys):
        out = self._lines(tmp_path, capsys, PHASES[1][0], step = "confirm")
        assert "The rotate step confirm failed" in out and "is created by this phase" not in out

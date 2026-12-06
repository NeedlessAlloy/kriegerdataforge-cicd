"""
Unit tests for a state no proof record names, in scripts/terraform_run.py (the terraform rotation's design, 5.6, Round
Table 131, step 3d-3c).

While an intent is pending each record seals the state's frame, what a refresh cannot verify of it, so a rotate apply
or confirmation finding a state no record names goes on where the newest record's frame explains it and otherwise
stops for the owner's named certification, let through a pending intent only on such a state. A rotate apply marks
its run before it writes, so the stop names the run that wrote the state and how GitHub says its steps ended. Every
value is synthetic, a session rotation's four phases from tests/rotation_phases.py.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timezone

import pytest
import terraform_run as tr
from terraform_run import Refused
from tests.rotation_phases import (
    ACCEPTED,
    CURRENT,
    INDEXES,
    OUTSIDE,
    PHASES,
    POINTERS,
    SCHEDULE,
    partly,
    phase_intent,
    phase_state,
)
from tests.rotation_phases import FACTS as PHASE_FACTS
from tests.rotation_states import BOOT, rotation_intent

KEY        = "an-example-manifest-key"
REPOSITORY = "example-owner/example-infra"
IDENTITY   = "a" * 64
NOW        = datetime(2026, 12, 6, 12, 0, tzinfo = timezone.utc)
ENTRY      = "b" * 64


def _state(phase: int, objects: dict, *, serial: int = 9, pending: bool = True) -> dict:
    state = phase_state(objects, phase_intent(phase), pending = pending)
    state["serial"] = serial
    return state


def _bytes(state: dict) -> bytes:
    return json.dumps(state).encode("utf-8")


def _record(state: dict, record_id: int = 5, **changed) -> dict:
    fields = tr.record_fields(
        _bytes(state),
        repository = REPOSITORY,
        environment = "dev",
        backend_identity = IDENTITY,
        release = "v1.2.0",
        commit = "c" * 40,
        kind = "partial",
        run_id = "300",
        run_attempt = "1",
        now = NOW,
    )
    fields.update(changed)
    fields = {name: value for name, value in fields.items() if value is not None}
    return {"id": record_id, "record": tr.seal(fields, KEY)}


def _explained(records: list, stored: dict, **changed) -> list[str]:
    asked = {
        "state_data": _bytes(stored),
        "repository": REPOSITORY,
        "environment": "dev",
        "backend_identity": IDENTITY,
        **changed,
    }
    return tr.explained_findings(records, KEY, **asked)


def _moved(state: dict, address: str, **changed) -> dict:
    moved = copy.deepcopy(state)
    for instance in moved["resources"][0]["instances"]:
        if instance["index_key"] == INDEXES[address]:
            instance["attributes"].update(changed)
    return moved

# ======================================================================================================================
# The frame
# ======================================================================================================================

class TestTheFrame:
    """
    A pending intent's frame leaves out what a refresh verifies at the phase's own addresses, a plain object created
    or deleted and a plain attribute the facts name, and keeps every write only secret's instance whole and every other
    thing in the state, the serial alone left out (Round Table 131, L2 and L16).
    """
    def test_a_state_with_no_pending_intent_has_no_frame(self):
        assert tr.frame_digest(_state(2, PHASES[2][0], pending = False)) is None


    def test_the_serial_is_left_out(self):
        assert tr.frame_digest(_state(2, PHASES[2][0])) == tr.frame_digest(_state(2, PHASES[2][0], serial = 12))


    @pytest.mark.parametrize("phase, before, after", [
        (2, PHASES[2][0], PHASES[2][1]),
        (1, partly(1, (ACCEPTED,)), PHASES[1][1]),
        (4, partly(4, (ACCEPTED,)), PHASES[4][1]),
        (3, PHASES[3][0], partly(3, (SCHEDULE,))),
    ], ids = ["plain-update", "plain-create", "plain-delete", "plain-beside-secrets-before"])
    def test_a_plain_transition_leaves_the_frame_as_it_was(self, phase, before, after):
        assert tr.frame_digest(_state(phase, before)) == tr.frame_digest(_state(phase, after))


    @pytest.mark.parametrize("phase, done", [
        (1, (ACCEPTED,)),
        (3, (CURRENT,)),
        (3, (ACCEPTED,)),
        (4, (ACCEPTED,)),
    ], ids = ["secret-created", "secret-written", "accepted-written", "secret-deleted"])
    def test_a_secret_claimed_written_created_or_deleted_moves_the_frame(self, phase, done):
        assert tr.frame_digest(_state(phase, PHASES[phase][0])) != tr.frame_digest(_state(phase, partly(phase, done)))


    def test_a_change_outside_the_facts_moves_the_frame(self):
        before = _state(2, PHASES[2][0])
        assert tr.frame_digest(before) != tr.frame_digest(_moved(before, OUTSIDE, value_wo_version = 4))


    def test_an_attribute_the_facts_do_not_name_at_a_fact_address_moves_the_frame(self):
        before = _state(2, PHASES[2][0])
        assert tr.frame_digest(before) != tr.frame_digest(_moved(before, SCHEDULE, comment = "moved"))


    def test_an_output_moved_moves_the_frame(self):
        before = _state(2, PHASES[2][0])
        moved  = copy.deepcopy(before)
        moved["outputs"]["release"]["value"] = "v9.9.9"
        assert tr.frame_digest(before) != tr.frame_digest(moved)


    def test_a_pending_records_fields_carry_the_frame_and_others_none(self):
        pending = _state(2, PHASES[2][0])
        fields  = _record(pending)["record"]["fields"]
        assert fields["frame_sha256"] == tr.frame_digest(pending)
        assert "frame_sha256" not in _record(_state(2, PHASES[2][0], pending = False))["record"]["fields"]

# ======================================================================================================================
# A state no record names
# ======================================================================================================================

class TestAStateNoRecordNames:
    """
    A rotate apply or confirmation admits a state no record names where the newest record, its seal holding, is this
    run's, of the stored state's lineage at a lower serial, and carries the stored state's frame, and refuses any other.
    """
    def test_a_plain_transition_since_the_newest_record_is_explained(self):
        records = [_record(_state(2, PHASES[2][0]))]
        assert _explained(records, _state(2, PHASES[2][1], serial = 10)) == []


    def test_a_secret_claimed_written_since_the_newest_record_goes_to_the_owner(self):
        records = [_record(_state(3, PHASES[3][0]))]
        found   = _explained(records, _state(3, partly(3, (CURRENT,)), serial = 10))
        assert len(found) == 1 and "what moved is no refresh's to verify" in found[0]


    def test_a_secret_the_newest_record_holds_written_already_is_explained(self):
        written = partly(3, (CURRENT,))
        records = [_record(_state(3, written))]
        assert _explained(records, _state(3, {**written, SCHEDULE: PHASES[3][1][SCHEDULE]}, serial = 10)) == []


    def test_a_change_outside_the_facts_goes_to_the_owner(self):
        stored = _moved(_state(2, PHASES[2][1], serial = 10), OUTSIDE, value_wo_version = 4)
        found  = _explained([_record(_state(2, PHASES[2][0]))], stored)
        assert len(found) == 1 and "frame" in found[0]


    @pytest.mark.parametrize("changed, said", [
        ({"repository": "another/repo"}, "repository is not this run's"),
        ({"environment": "prod"}, "environment is not this run's"),
        ({"backend_identity": "d" * 64}, "backend_identity is not this run's"),
        ({"lineage": "another-lineage"}, "lineage is not this run's"),
        ({"serial": 10}, "serial is not below the stored state's"),
        ({"serial": 11}, "serial is not below the stored state's"),
        ({"frame_sha256": None}, "frame is not the stored state's"),
        ({"kind": "another"}, "names no known kind"),
    ], ids = ["repository", "environment", "backend", "lineage", "serial-equal", "serial-above", "no-frame", "kind"])
    def test_each_field_not_as_the_rule_asks_is_refused_alone(self, changed, said):
        found = _explained([_record(_state(2, PHASES[2][0]), **changed)], _state(2, PHASES[2][1], serial = 10))
        assert len(found) == 1 and said in found[0], found


    def test_a_seal_that_does_not_hold_is_refused(self):
        record = _record(_state(2, PHASES[2][0]))
        record["record"]["fields"]["serial"] = 8
        found = _explained([record], _state(2, PHASES[2][1], serial = 10))
        assert found == ["the newest proof record, deployment 5, has a seal that does not hold"]


    def test_the_newest_record_alone_is_judged(self):
        older = _record(_state(2, PHASES[2][0]), record_id = 4)
        newer = _record(_state(2, PHASES[2][0]), record_id = 6, lineage = "another-lineage")
        found = _explained([older, newer], _state(2, PHASES[2][1], serial = 10))
        assert len(found) == 1 and "deployment 6" in found[0]


    def test_a_stored_state_with_no_pending_intent_is_refused(self):
        found = _explained([_record(_state(2, PHASES[2][0]))], _state(2, PHASES[2][1], serial = 10, pending = False))
        assert any("no pending intent" in line for line in found)


    def test_no_record_is_refused(self):
        assert _explained([], _state(2, PHASES[2][1], serial = 10)) == [
            "no proof record is held, so no frame explains the stored state",
        ]

# ======================================================================================================================
# A checkpoint's or a confirmation's lost record
# ======================================================================================================================

def _checkpointed(objects: dict, proof_of: dict | None = None) -> tuple[dict, dict, dict]:
    # the state before a checkpoint, the intent starting from it, and the state its checkpoint saved
    before = phase_state(objects, BOOT, pending = False)
    intent = rotation_intent(
        proof_of = before if proof_of is None else proof_of,
        facts = copy.deepcopy(PHASE_FACTS[2]),
        resources = POINTERS[2],
        phase = 2,
    )
    after  = phase_state(objects, intent)
    after["serial"] = before["serial"] + 1
    return before, intent, after


def _confirmed(state: dict, intent: dict) -> dict:
    confirmed = copy.deepcopy(state)
    confirmed["serial"] += 1
    confirmed["outputs"][tr.ANCHOR_OUTPUT]["value"] = {"applied": intent, "head": intent, "pending": False}
    return confirmed


class TestALostRecord:
    """
    Each record of a state recording a head also seals its rest, the state outside its serial, the anchor's output and
    the check results, so a checkpoint's lost record is explained where the pending intent started from the newest
    record's state, and a confirmation's where the newest record's state was pending and the head is now the intent
    applied, nothing else moved (the owner's "Add a second digest (Recommended)" of 2026-12-06).
    """
    def test_the_rest_leaves_out_the_serial_the_anchors_output_and_the_check_results(self):
        state = _state(2, PHASES[2][0])
        moved = copy.deepcopy(state)
        moved["serial"] = 30
        moved["outputs"][tr.ANCHOR_OUTPUT]["value"]["pending"] = False
        moved["check_results"] = [{"object_kind": "check", "status": "pass"}]
        assert tr.rest_digest(state) == tr.rest_digest(moved)
        moved["outputs"]["release"]["value"] = "v9.9.9"
        assert tr.rest_digest(state) != tr.rest_digest(moved)


    def test_a_state_recording_no_head_has_no_rest_and_its_record_none(self):
        state = _state(2, PHASES[2][0])
        del state["outputs"][tr.ANCHOR_OUTPUT]
        assert tr.rest_digest(state) is None
        assert "rest_sha256" not in _record(state)["record"]["fields"]


    def test_a_checkpoints_lost_record_is_explained(self):
        before, _intent, after = _checkpointed(PHASES[2][0])
        assert _explained([_record(before)], after) == []


    def test_a_checkpoint_from_another_state_is_not_explained(self):
        other = _moved(phase_state(PHASES[2][0], BOOT, pending = False), OUTSIDE, comment = "elsewhere")
        before, _intent, after = _checkpointed(PHASES[2][0], proof_of = other)
        found = _explained([_record(before)], after)
        assert len(found) == 1 and "frame is not the stored state's" in found[0]


    def test_a_checkpoint_beside_any_other_change_is_not_explained(self):
        before, _intent, after = _checkpointed(PHASES[2][0])
        found = _explained([_record(before)], _moved(after, OUTSIDE, value_wo_version = 4))
        assert len(found) == 1 and "frame is not the stored state's" in found[0]


    def test_a_confirmations_lost_record_is_explained(self):
        intent  = phase_intent(2)
        applied = _state(2, PHASES[2][1])
        assert _explained([_record(applied)], _confirmed(applied, intent)) == []


    def test_a_confirmation_over_a_record_of_no_pending_state_is_not_explained(self):
        intent = phase_intent(2)
        quiet  = _state(2, PHASES[2][1], pending = False)
        found  = _explained([_record(quiet)], _confirmed(quiet, intent))
        assert len(found) == 1 and "no confirmation the newest record awaited" in found[0]


    def test_a_head_moved_to_an_entry_not_applied_is_not_explained(self):
        applied = _state(2, PHASES[2][1])
        moved   = copy.deepcopy(applied)
        moved["serial"] += 1
        moved["outputs"][tr.ANCHOR_OUTPUT]["value"]["pending"] = False
        found = _explained([_record(applied)], moved)
        assert len(found) == 1 and "no confirmation the newest record awaited" in found[0]


    def test_a_confirmation_beside_any_other_change_is_not_explained(self):
        intent  = phase_intent(2)
        applied = _state(2, PHASES[2][1])
        found   = _explained([_record(applied)], _moved(_confirmed(applied, intent), OUTSIDE, comment = "elsewhere"))
        assert len(found) == 1 and "no confirmation the newest record awaited" in found[0]

# ======================================================================================================================
# The record check's two ways
# ======================================================================================================================

class TestTheRecordCheck:
    """
    record-check --explain admits a rotate apply's state the newest record's frame explains and otherwise names the
    owner's certification, and --certify lets the certification through a pending intent only on a state no record
    names.
    """
    @staticmethod
    def _argv(tmp_path, monkeypatch, records: list, stored: dict, *how: str) -> list[str]:
        monkeypatch.setenv("GITHUB_REPOSITORY", REPOSITORY)
        monkeypatch.setenv("TF_MANIFEST_KEY", KEY)
        monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
        (tmp_path / "records.jsonl").write_text("".join(json.dumps(row) + "\n" for row in records), encoding = "utf-8")
        (tmp_path / "before.json").write_text(json.dumps(stored), encoding = "utf-8")
        return [
            "record-check",
            "--records",
            str(tmp_path / "records.jsonl"),
            "--state",
            str(tmp_path / "before.json"),
            "--environment",
            "dev",
            "--identity",
            IDENTITY,
            *how,
        ]


    def test_an_explained_state_goes_on(self, tmp_path, monkeypatch, capsys):
        argv = self._argv(
            tmp_path,
            monkeypatch,
            [_record(_state(2, PHASES[2][0]))],
            _state(2, PHASES[2][1], serial = 10),
            "--explain",
        )
        assert tr.main(argv) == 0
        assert "its frame or rest explains it" in capsys.readouterr().out


    def test_an_unexplained_state_names_the_owners_certification_of_its_digest(self, tmp_path, monkeypatch, capsys):
        stored = _state(3, partly(3, (CURRENT,)), serial = 10)
        argv   = self._argv(tmp_path, monkeypatch, [_record(_state(3, PHASES[3][0]))], stored, "--explain")
        assert tr.main(argv) == 1
        out = capsys.readouterr().out
        assert f"the owner's named certification of {tr.state_digest(_bytes(stored))} records it" in out
        assert "what moved is no refresh's to verify" in out


    def test_without_explain_a_state_no_record_names_stops_as_before(self, tmp_path, monkeypatch, capsys):
        argv = self._argv(
            tmp_path,
            monkeypatch,
            [_record(_state(2, PHASES[2][0]))],
            _state(2, PHASES[2][1], serial = 10),
        )
        assert tr.main(argv) == 1
        assert "FAILED" in capsys.readouterr().out


    def test_the_certification_runs_as_before_with_no_intent_pending(self, tmp_path, monkeypatch, capsys):
        stored = _state(2, PHASES[2][1], serial = 10, pending = False)
        assert tr.main(self._argv(tmp_path, monkeypatch, [], stored, "--certify")) == 0
        assert "runs as before" in capsys.readouterr().out


    def test_the_certification_runs_on_a_pending_state_no_record_names(self, tmp_path, monkeypatch, capsys):
        stored = _state(3, partly(3, (CURRENT,)), serial = 10)
        argv   = self._argv(tmp_path, monkeypatch, [_record(_state(3, PHASES[3][0]))], stored, "--certify")
        assert tr.main(argv) == 0
        assert "the owner's certification runs" in capsys.readouterr().out
        assert (tmp_path / "output").read_text(encoding = "utf-8") == "pending=true\n"


    def test_the_certification_of_a_pending_state_a_record_names_is_refused(self, tmp_path, monkeypatch, capsys):
        stored = _state(2, PHASES[2][0])
        record = _record(stored)
        argv   = self._argv(tmp_path, monkeypatch, [record], stored, "--certify")
        assert tr.main(argv) == 1
        assert "nothing is certified while the intent is pending" in capsys.readouterr().out


    def test_the_two_ways_are_one_or_the_other(self, tmp_path, monkeypatch):
        argv = self._argv(tmp_path, monkeypatch, [], _state(2, PHASES[2][0]), "--explain", "--certify")
        with pytest.raises(SystemExit):
            tr.main(argv)


    def test_the_named_certification_is_no_deferring_writer(self):
        pending = _state(2, PHASES[2][0])
        assert tr.pending_findings(pending, True) != []
        assert tr.pending_findings(pending, True, certify = True) == []

# ======================================================================================================================
# The rotate apply's marker
# ======================================================================================================================

def _marker(record_id: int, run_id: str = "555", key: str = KEY, **changed) -> dict:
    fields = tr.marker_fields(
        _bytes(_state(3, PHASES[3][0])),
        repository = REPOSITORY,
        environment = "dev",
        step = "apply",
        entry = ENTRY,
        run_id = run_id,
        run_attempt = "1",
        now = NOW,
    )
    fields.update(changed)
    return {"id": record_id, "marker": tr.seal(fields, key)}


def _runs(markers: list, records: list, own_run: str = "100") -> list[str]:
    found = tr.marker_runs(markers, records, KEY, repository = REPOSITORY, environment = "dev", own_run = own_run)
    return [fields["run_id"] for fields in found]


class TestTheMarker:
    """
    A rotate apply's marker names its run and the state it starts from, sealed, and a stopped run reads the markers
    newer than the newest record, its own aside, and how GitHub says each run's apply and record ended.
    """
    def test_the_marker_names_the_run_the_step_and_the_state_it_starts_from(self):
        fields = _marker(7)["marker"]["fields"]
        assert fields["type"] == tr.MARKER_TYPE and fields["run_id"] == "555" and fields["step"] == "apply"
        assert fields["state_sha256"] == tr.state_digest(_bytes(_state(3, PHASES[3][0])))


    @pytest.mark.parametrize("step, entry", [("reconcile", ENTRY), ("apply", "B" * 64)])
    def test_a_step_or_entry_not_as_frozen_is_refused(self, step, entry):
        with pytest.raises(Refused):
            tr.marker_fields(
                b"{}",
                repository = REPOSITORY,
                environment = "dev",
                step = step,
                entry = entry,
                run_id = "1",
                run_attempt = "1",
                now = NOW,
            )


    def test_the_markers_newer_than_the_newest_record_alone_are_read_oldest_first(self):
        markers = [_marker(4, "400"), _marker(9, "900"), _marker(7, "700")]
        assert _runs(markers, [{"id": 5, "record": {}}]) == ["700", "900"]


    @pytest.mark.parametrize("marker", [
        _marker(9, key = "another-key"),
        _marker(9, environment = "prod"),
        _marker(9, repository = "another/repo"),
        _marker(9, type = "terraform_proof_record"),
        _marker(9, run_id = "not-a-run"),
        _marker(9, run_id = "100"),
    ], ids = ["seal", "environment", "repository", "type", "run-id", "own-run"])
    def test_a_marker_no_run_of_this_environment_wrote_is_set_aside(self, marker):
        assert _runs([marker], [{"id": 5, "record": {}}]) == []


    def test_each_run_is_named_with_its_link_and_how_its_steps_ended(self):
        runs  = tr.marker_runs([_marker(9)], [], KEY, repository = REPOSITORY, environment = "dev", own_run = "100")
        jobs  = [{"run_id": 555, "steps": [
            {"name": "Terraform apply", "conclusion": "success"},
            {"name": "Record the proven state", "conclusion": "failure"},
        ]}]
        lines = tr.marker_run_lines(runs, jobs, REPOSITORY)
        assert len(lines) == 1
        assert "run 555, attempt 1, the rotate step apply" in lines[0]
        assert "its Terraform apply success, its record failure" in lines[0]
        assert lines[0].endswith(f"https://github.com/{REPOSITORY}/actions/runs/555")


    def test_a_run_lost_before_its_steps_ended_and_one_gone_are_named_so(self):
        runs  = tr.marker_runs(
            [_marker(8, "555"), _marker(9, "556")],
            [],
            KEY,
            repository = REPOSITORY,
            environment = "dev",
            own_run = "100",
        )
        jobs  = [
            {"run_id": 555, "steps": [{"name": "Terraform apply", "conclusion": None}]},
            {"run_id": "556", "missing": True},
        ]
        lines = tr.marker_run_lines(runs, jobs, REPOSITORY)
        assert "its Terraform apply not ended, its record not ended" in lines[0]
        assert "GitHub returns it no more" in lines[1]


    def test_with_no_marker_the_run_is_unknown(self):
        assert tr.marker_run_lines([], [], REPOSITORY) == [
            "no rotate apply's marker is newer than the newest record, so the run that wrote this state is unknown",
        ]


    def test_the_commands_write_a_sealed_body_list_the_runs_and_name_them(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("GITHUB_REPOSITORY", REPOSITORY)
        monkeypatch.setenv("TF_MANIFEST_KEY", KEY)
        monkeypatch.setenv("GITHUB_RUN_ID", "555")
        monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
        (tmp_path / "before.json").write_text(json.dumps(_state(3, PHASES[3][0])), encoding = "utf-8")
        assert tr.main([
            "rotate-marker", "--state", str(tmp_path / "before.json"), "--environment", "dev", "--step", "apply",
            "--entry", ENTRY, "--commit", "c" * 40, "--out", str(tmp_path / "marker.json"),
        ]) == 0
        body   = json.loads((tmp_path / "marker.json").read_text(encoding = "utf-8"))
        sealed = body["payload"][tr.MARKER_TYPE]
        assert sealed["seal"] == tr.seal(sealed["fields"], KEY)["seal"] and body["ref"] == "c" * 40
        (tmp_path / "markers.jsonl").write_text(json.dumps({"id": 9, "marker": sealed}) + "\n", encoding = "utf-8")
        (tmp_path / "records.jsonl").write_text(json.dumps({"id": 5, "record": {}}) + "\n", encoding = "utf-8")
        listed = [
            "rotate-runs",
            "--markers",
            str(tmp_path / "markers.jsonl"),
            "--records",
            str(tmp_path / "records.jsonl"),
            "--environment",
            "dev",
        ]
        monkeypatch.setenv("GITHUB_RUN_ID", "600")
        assert tr.main([*listed, "--list-runs", str(tmp_path / "runs")]) == 0
        # a newline alone on every platform, so the shell's read takes the digits and nothing else
        assert (tmp_path / "runs").read_bytes() == b"555\n"
        (tmp_path / "jobs.jsonl").write_text(json.dumps({"run_id": 555, "missing": True}) + "\n", encoding = "utf-8")
        capsys.readouterr()
        assert tr.main([*listed, "--jobs", str(tmp_path / "jobs.jsonl")]) == 0
        assert "==> run 555, attempt 1" in capsys.readouterr().out

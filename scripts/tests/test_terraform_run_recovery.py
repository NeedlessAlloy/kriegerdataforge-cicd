"""
Unit tests for the scratch recovery's handoff in scripts/terraform_run.py (the terraform rotation's design, 5.7,
Round Table 124).

The preliminary job reads the live anchor and hands the scratch job public values alone, the envelope, the
commitments the scratch connection and the seal key are held to and the live head's digest, and the scratch job holds
what it was handed before any connection. Every value is synthetic, the vectors read from
scripts/tests/fixtures/terraform_run/rotation_vectors.json.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest
import terraform_run as tr
from terraform_run import Refused
from tests.oidc_fakes import published_keys
from tests.test_terraform_run_anchor import (
    BOOT,
    COMPLETION,
    ENROLL,
    HELD,
    INTENT,
    KEY,
    KID,
    REPOSITORY,
    VECTORS,
    _attested,
    _state,
    _verifies,
)

# the commitments the bootstrap and the intent following it carry, each entry's own
BOOT_HELD   = tr.canonical({name: BOOT[name] for name in tr.HELD_NAMES}).decode("ascii")
SWITCH      = ENROLL["switch"]
FIRST_USE   = VECTORS["envelopes"]["first_use"]
OTHER_BYTES = b"postgres://synthetic:another-password@db.example.invalid:5432/state"
NOW         = datetime(2026, 12, 4, 12, 0, tzinfo = timezone.utc)


def _public(enrolled: bool, state: dict, entries: list[dict], contract: int = 2) -> dict[str, str]:
    return tr.anchor_public("dev", enrolled, contract, state, entries, _verifies)[0]


def _head(**changed: str) -> dict[str, str]:
    head = {
        "attempt": "1",
        "contract": "2",
        "enrolled": "true",
        "commitments": BOOT_HELD,
        "envelope": "{}",
        "live_head": "none",
    }
    head.update(changed)
    return head


def _hold(head: dict[str, str], *, switch: str = SWITCH, contract: int = 2, held: dict | None = None) -> list[str]:
    return tr.recovery_findings(head, attempt = "1", contract = contract, switch = switch, held = held or HELD)

# ======================================================================================================================
# What the preliminary job hands on
# ======================================================================================================================

class TestTheLiveHeadsPublicValues:
    """
    The live anchor read as every other run reads it, its values handed on public, and no connection held.
    """
    def test_first_use_hands_on_its_envelope_and_no_commitments(self):
        assert _public(False, _state(None), []) == {
            "enrolled": "false",
            "envelope": FIRST_USE,
            "commitments": "none",
            "live_head": "none",
        }


    def test_the_bootstraps_recording_apply_hands_on_its_commitments(self):
        outputs = _public(False, _state(None), [_attested(BOOT)])
        assert outputs["commitments"] == BOOT_HELD
        assert outputs["envelope"] == tr.anchor_snapshot(
            "dev",
            False,
            2,
            _state(None),
            [_attested(BOOT)],
            _verifies,
            HELD,
        )[0]


    def test_an_enrolled_head_hands_on_the_ordinary_envelope_and_the_newest_commitments(self):
        state   = _state(BOOT)
        entries = [_attested(BOOT), _attested(INTENT)]
        outputs = _public(True, state, entries)
        assert outputs["envelope"] == tr.anchor_snapshot("dev", True, 2, state, entries, _verifies, HELD)[0]
        assert outputs["commitments"] == tr.canonical({name: INTENT[name] for name in tr.HELD_NAMES}).decode("ascii")
        assert outputs["live_head"] == hashlib.sha256(tr.canonical(tr.anchor_output(state))).hexdigest()


    def test_no_connection_is_held_here_so_none_is_given(self):
        # the preliminary job never maps the scratch string, so its read takes no held bytes at all (L3)
        assert "held" not in tr.anchor_public.__code__.co_varnames[:tr.anchor_public.__code__.co_argcount]


    def test_a_head_carrying_an_attestation_is_never_handed_on(self):
        # the digest leaves the attestation out, so a stored head can match the anchor and still carry one (L5)
        carried = {**BOOT, "attestation": "carried.past.the.digest"}
        with pytest.raises(Refused, match = "carries an attestation"):
            _public(True, _state(carried), [_attested(BOOT)])


    def test_an_applied_entry_the_anchor_does_not_publish_is_never_handed_on(self):
        with pytest.raises(Refused, match = "no entry the anchor publishes"):
            _public(True, _state(BOOT, applied = COMPLETION), [_attested(BOOT)])


    def test_contract_1_is_refused_once_a_generation_shows(self):
        # the recovery reads the anchor too, so the one hole in contract 1's refusal is closed (L11)
        with pytest.raises(Refused, match = "contract 2 runs"):
            _public(True, _state(BOOT), [_attested(BOOT)], contract = 1)


    def test_an_enrolled_state_with_no_head_is_refused_naming_the_way_on(self):
        # the case a recovery is most wanted for goes to the restore by hand, then the owner's recovery (L17)
        with pytest.raises(Refused, match = "Restore the live state by hand first, then the owner's recovery"):
            _public(True, _state(None), [_attested(BOOT)])


class TestTheStoredHeadsDigest:
    """
    The digest a backup's recorded head must equal, the root output whole.
    """
    def test_no_output_is_none(self):
        assert tr.stored_head_digest(_state(None)) == "none"


    def test_equal_outputs_give_equal_digests_and_any_difference_another(self):
        boot = tr.stored_head_digest(_state(BOOT))
        assert boot == tr.stored_head_digest(_state(BOOT))
        assert boot != tr.stored_head_digest(_state(INTENT, applied = BOOT))
        assert boot != tr.stored_head_digest(_state(BOOT, pending = True))

# ======================================================================================================================
# What the scratch job holds before any connection
# ======================================================================================================================

class TestTheScratchJobsHold:
    """
    The scratch job holds its own attempt, contract and switch, then its connection and seal key, before it connects.
    """
    def test_a_handoff_that_holds_passes(self):
        assert _hold(_head()) == []


    def test_first_use_holds_nothing_and_passes(self):
        assert _hold(_head(enrolled = "false", commitments = "none"), switch = "") == []


    @pytest.mark.parametrize("attempt", ["2", ""])
    def test_another_attempts_or_a_withheld_attempt_is_refused_alone(self, attempt):
        found = _hold(_head(attempt = attempt))
        assert len(found) == 1 and "attempt" in found[0]


    @pytest.mark.parametrize("changed, word", [
        ({"contract": "1"}, "run contract"),
        ({"enrolled": "false"}, "enrollment"),
        ({"commitments": "none"}, "no commitments"),
        ({"commitments": ""}, "no commitments"),
        ({"commitments": "[]"}, "no JSON object"),
        ({"envelope": ""}, "no envelope"),
        ({"live_head": ""}, "no digest of itself"),
    ])
    def test_each_value_out_of_place_is_refused(self, changed, word):
        found = _hold(_head(**changed))
        assert found and any(word in line for line in found)


    def test_a_scratch_connection_or_seal_key_other_than_committed_is_refused(self):
        for name in tr.HELD_NAMES:
            found = _hold(_head(), held = {**HELD, name: OTHER_BYTES})
            assert found == [f"the {name} is not the one the newest trusted entry commits"]


    def test_contract_1_handed_an_envelope_is_refused(self):
        found = _hold(_head(contract = "1", envelope = "{}"), contract = 1)
        assert found == ["the live head handed contract 1 an envelope, which it never reads"]


    def test_commitments_not_as_frozen_are_refused(self):
        with pytest.raises(Refused):
            _hold(_head(commitments = json.dumps({"scratch": BOOT["scratch"]})))

# ======================================================================================================================
# The commands
# ======================================================================================================================

class TestTheCommands:
    """
    Each command's exit code and what it writes.
    """
    def test_head_digest_prints_the_digest_and_refuses_another_expected(self, tmp_path, capsys):
        state = tmp_path / "state.json"
        state.write_text(json.dumps(_state(BOOT)), encoding = "utf-8")
        assert tr.main(["head-digest", "--state", str(state)]) == 0
        digest = capsys.readouterr().out.strip()
        assert digest == tr.stored_head_digest(_state(BOOT))
        assert tr.main(["head-digest", "--state", str(state), "--expect", digest]) == 0
        assert tr.main(["head-digest", "--state", str(state), "--expect", "none"]) == 1
        assert "no candidate" in capsys.readouterr().out


    def test_recovery_hold_writes_the_envelope_and_nothing_on_a_finding(self, tmp_path, monkeypatch):
        out = tmp_path / "tf-snapshot.json"
        monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
        monkeypatch.setenv("ENROLLED_DEV", SWITCH)
        for name in tr.HELD_NAMES:
            monkeypatch.setenv({"scratch": "PG_CONN_STR", "seal_key": "TF_MANIFEST_KEY"}[name], HELD[name].decode())
        for name, value in _head(envelope = FIRST_USE).items():
            monkeypatch.setenv(f"HEAD_{name.upper()}", value)
        args = ["recovery-hold", "--contract", "2", "--switch-env", "ENROLLED_DEV", "--out", str(out)]
        assert tr.main(args) == 0
        assert out.read_text(encoding = "ascii") == FIRST_USE
        out.unlink()
        monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
        assert tr.main(args) == 1
        assert not out.exists()


    def test_anchor_public_writes_each_output(self, tmp_path, monkeypatch):
        records = tmp_path / "anchor.jsonl"
        records.write_text("", encoding = "utf-8")
        jwks = tmp_path / "jwks.json"
        jwks.write_text(json.dumps(published_keys((KID, KEY))), encoding = "utf-8")
        state = tmp_path / "live.json"
        state.write_text(json.dumps(_state(None)), encoding = "utf-8")
        out = tmp_path / "out"
        out.write_text("", encoding = "utf-8")
        monkeypatch.setenv("GITHUB_OUTPUT", str(out))
        monkeypatch.setenv("GITHUB_REPOSITORY", REPOSITORY)
        args = ["anchor-public", "--records", str(records), "--jwks", str(jwks), "--state", str(state)]
        assert tr.main([*args, "--environment", "dev", "--enrolled", "false", "--contract", "2"]) == 0
        written = dict(line.split("=", 1) for line in out.read_text(encoding = "utf-8").splitlines())
        assert written == {"enrolled": "false", "envelope": FIRST_USE, "commitments": "none", "live_head": "none"}

# ======================================================================================================================
# A writer defers to a pending intent and holds the head it read (the design's 5.6 and 5.9, step 3d-2)
# ======================================================================================================================

class TestTheWritersDeferralAndHead:
    """
    Every run that writes or plans for a write defers while the head is a pending intent, and holds the state to the
    head it read just before it writes.
    """
    def test_a_writer_defers_to_a_pending_intent_naming_it_and_the_runs_that_end_it(self):
        found = tr.pending_findings(_state(INTENT, applied = BOOT, pending = True), True)
        assert len(found) == 1 and tr.entry_digest(INTENT) in found[0]
        assert "the scheduled rotation, the owner's named rotation of that batch or the recovery" in found[0]


    @pytest.mark.parametrize("state, writes", [
        (_state(INTENT, applied = BOOT, pending = True), False),
        (_state(INTENT, applied = BOOT), True),
        (_state(None), True),
    ])
    def test_a_run_that_writes_nothing_or_a_head_not_pending_never_defers(self, state, writes):
        assert tr.pending_findings(state, writes) == []


    def test_the_anchor_command_writes_the_head_and_defers_a_writer(self, tmp_path, monkeypatch, capsys):
        records = tmp_path / "anchor.jsonl"
        records.write_text("", encoding = "utf-8")
        jwks = tmp_path / "jwks.json"
        jwks.write_text(json.dumps(published_keys((KID, KEY))), encoding = "utf-8")
        state = tmp_path / "before.json"
        state.write_text(json.dumps(_state(INTENT, applied = BOOT, pending = True)), encoding = "utf-8")
        out = tmp_path / "out"
        out.write_text("", encoding = "utf-8")
        monkeypatch.setenv("GITHUB_OUTPUT", str(out))
        monkeypatch.setenv("GITHUB_REPOSITORY", REPOSITORY)
        args = ["anchor", "--records", str(records), "--jwks", str(jwks), "--state", str(state), "--environment", "dev"]
        args += ["--enrolled", "true", "--contract", "2", "--out", str(tmp_path / "snap.json"), "--writes", "true"]
        assert tr.main(args) == 1
        assert out.read_text(encoding = "utf-8") == f"head={tr.stored_head_digest(json.loads(state.read_text()))}\n"
        assert "defers" in capsys.readouterr().out
        assert not (tmp_path / "snap.json").exists()


    def test_head_digest_for_a_write_names_the_move(self, tmp_path, capsys):
        state = tmp_path / "now.json"
        state.write_text(json.dumps(_state(INTENT, applied = BOOT)), encoding = "utf-8")
        assert tr.main(["head-digest", "--state", str(state), "--expect", "none", "--for", "write"]) == 1
        assert "moved" in capsys.readouterr().out

# ======================================================================================================================
# The reservation, live by what GitHub keeps alone (Round Table 125, the owner's choice of 2026-12-04)
# ======================================================================================================================

def _held(of: str, run: str = "555", attempt: str = "1", hours: float = 1.0, **payload: object) -> dict:
    created = (NOW - timedelta(hours = hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    body    = {"v": 1, "kind": of, "environment": "prod", "run_id": run, "run_attempt": attempt, "follows": "none"}
    body.update(payload)
    return {"id": 9, "created_at": created, "payload": {tr.RESERVATION_KEY: body}}


def _run_of(status: str, conclusion: str | None = None, attempt: int = 1) -> dict:
    return {"555": {"id": 555, "status": status, "conclusion": conclusion, "run_attempt": attempt}}


def _live(records: list[dict], runs: dict, own: str = "100") -> list[dict]:
    return tr.live_reservations(records, runs, now = NOW, own_run = own)


class TestTheReservation:
    """
    A record is live only by its run's status and attempt, a gate's claim and its age, and a writer defers to a live
    rotation's.
    """
    @pytest.mark.parametrize("kind, status, conclusion, live", [
        ("gate", "in_progress", None, True),
        ("gate", "completed", "success", True),
        ("gate", "completed", "failure", False),
        ("gate", "completed", "cancelled", False),
        ("rotation", "in_progress", None, True),
        ("rotation", "queued", None, True),
        ("rotation", "completed", "success", False),
    ])
    def test_a_record_lives_by_its_runs_status(self, kind, status, conclusion, live):
        assert bool(_live([_held(kind)], _run_of(status, conclusion))) is live


    def test_a_gate_is_ended_by_the_claim_naming_its_run(self):
        claim = {"id": 10, "created_at": "2026-11-11T11:00:00Z", "payload": {tr.CLAIM_KEY: "555"}}
        assert _live([_held("gate"), claim], _run_of("completed", "success")) == []


    def test_a_gates_own_record_is_never_read_as_its_claim(self):
        # the claim's key is never the reservation's, so a gate's record leaves its deploy unconsumed (L8)
        assert tr.CLAIM_KEY not in _held("gate")["payload"]
        assert len(_live([_held("gate")], _run_of("completed", "success"))) == 1


    @pytest.mark.parametrize("runs", [{}, {"555": {"id": "555", "missing": True}}, _run_of("in_progress", attempt = 2)])
    def test_a_run_github_does_not_return_or_another_attempt_ends_it(self, runs):
        assert _live([_held("rotation")], runs) == []


    def test_a_record_past_its_bound_or_from_the_future_ends_whatever_its_payload_says(self):
        old    = _held("rotation", hours = tr.RESERVATION_HOURS + 1, expires = "2099-01-01T00:00:00Z")
        future = _held("rotation", hours = -1)
        assert _live([old, future], _run_of("in_progress")) == []


    def test_the_readers_own_run_is_never_its_own_deferral(self):
        assert _live([_held("rotation")], _run_of("in_progress"), own = "555") == []


    @pytest.mark.parametrize("payload", [
        {"run_id": "55a"},
        {"run_id": 555},
        {"kind": "writer"},
        {"v": 2},
        {"run_attempt": None},
    ])
    def test_a_malformed_record_is_skipped(self, payload):
        record = _held("rotation", **payload)
        assert tr.reservation_runs([record], NOW) == [] and _live([record], _run_of("in_progress")) == []


    def test_a_writer_defers_to_a_live_rotation_and_never_to_a_gate(self):
        rotation = tr.reservation_findings([{"id": 9, "kind": "rotation", "run": "555", "attempt": "1"}], ("rotation",))
        gate     = tr.reservation_findings([{"id": 9, "kind": "gate", "run": "555", "attempt": "1"}], ("rotation",))
        assert len(rotation) == 1 and "deployment 9" in rotation[0] and "run 555" in rotation[0]
        assert gate == []


    def test_the_command_lists_runs_then_defers(self, tmp_path, capsys):
        deployments = tmp_path / "reserved.jsonl"
        deployments.write_text(json.dumps(_held("rotation", hours = 0.1)) + "\n", encoding = "utf-8")
        assert tr.main(["reservations", "--deployments", str(deployments), "--list-runs"]) == 0
        assert capsys.readouterr().out.split() == ["555"]
        runs = tmp_path / "runs.jsonl"
        runs.write_text(json.dumps(_run_of("in_progress")["555"]) + "\n", encoding = "utf-8")
        args = ["reservations", "--deployments", str(deployments), "--runs", str(runs), "--own-run", "100"]
        assert tr.main([*args, "--defer-to", "rotation"]) == 1
        assert tr.main([*args, "--defer-to", "gate"]) == 0

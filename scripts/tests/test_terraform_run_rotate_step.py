"""
Unit tests for the rotate mode's steps in scripts/terraform_run.py (the terraform rotation's design, 5.6, 5.9 and 5.15,
step 3d-3).

Each step's one plan carries the envelope the design's table gives it, once the state and the anchor show the step is
the one due for the entry its caller names. A checkpoint records an intent over applied's pointer, a phase's apply
carries the intent's pointer, a confirmation makes the intent applied, and a recorded decision makes a completion the
head. Every value is synthetic, the entries the vectors' bootstrap and the intents and completions following it, each
attested by a key the anchor's tests make.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
import terraform_run as tr
from terraform_run import Refused
from tests.oidc_fakes import published_keys
from tests.rotation_states import ACCEPTED, BOOT, COMMIT, FACTS, OUTSIDE, PHASE_ONE, RELEASE, SECRET
from tests.rotation_states import completion as _completion
from tests.rotation_states import rotation_intent as _intent
from tests.rotation_states import rotation_state as _state
from tests.rotation_states import state_bytes as _bytes
from tests.test_terraform_run_anchor import HELD, KEY, KID, REPOSITORY, _attested, _records, _verifies

# the first phase's intent over the bootstrap and its digest, the entry most steps here act on
INTENT = _intent()
DIGEST = tr.entry_digest(INTENT)

# the vectors' anchor section, its intent, commitment and proof frozen for step 4 and terraform's feature
VECTORS = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "terraform_run" / "rotation_vectors.json").read_text(
        encoding = "utf-8",
    ),
)["anchor"]


def _step(step: str, named: str, state: dict, entries: list[dict], release: str = RELEASE, commit: str = COMMIT):
    return tr.rotation_step(step, named, "dev", _bytes(state), entries, _verifies, release, commit)


def _snapshot(text: str) -> dict:
    return json.loads(text)

# ======================================================================================================================
# The checkpoint
# ======================================================================================================================

class TestTheCheckpoint:
    """
    An intent after the state's head, computed from applied and starting from the very state pulled, recorded over
    applied's pointer with pending set, so no provider change happens before the state names it.
    """
    def test_it_records_the_intent_over_applieds_pointer(self):
        envelope, kind, _ = _step("checkpoint", DIGEST, _state(), [_attested(BOOT), _attested(INTENT)])
        snapshot = _snapshot(envelope)
        assert kind == "intent"
        assert snapshot["output"] == {"applied": BOOT, "head": INTENT, "pending": True}
        assert snapshot["resources"] == BOOT["resources"]
        assert snapshot["slots"] == BOOT["slots"] and snapshot["inputs"] == BOOT["inputs"]
        assert snapshot["enrolled"] is True and snapshot["environment"] == "dev"


    def test_the_slots_are_the_newest_trusted_entrys(self):
        newer = {**copy.deepcopy(BOOT), "kind": "completion", "predecessor": DIGEST}
        newer["slots"]["EXAMPLE_SESSION_SECRET"]["B"] = copy.deepcopy(BOOT["slots"]["EXAMPLE_SESSION_SECRET"]["A"])
        envelope, _, _ = _step("checkpoint", DIGEST, _state(), [_attested(BOOT), _attested(INTENT), _attested(newer)])
        assert set(_snapshot(envelope)["slots"]["EXAMPLE_SESSION_SECRET"]) == {"A", "B"}


    def test_a_state_moved_since_the_starting_proof_is_stale(self):
        moved = _state()
        moved["serial"] = 8
        with pytest.raises(Refused, match = "stale, so the driver supersedes it"):
            _step("checkpoint", DIGEST, moved, [_attested(BOOT), _attested(INTENT)])


    def test_a_marker_moved_alone_since_the_starting_proof_is_stale(self):
        # an ordinary apply that moved the marker and nothing else, the head unchanged (Round Table 126, L4)
        moved = _state()
        moved["outputs"]["release"]["value"] = "v1.3.0"
        with pytest.raises(Refused, match = "stale, so the driver supersedes it"):
            _step("checkpoint", DIGEST, moved, [_attested(BOOT), _attested(INTENT)])


    @pytest.mark.parametrize(
        "step, side, release, commit",
        [
            ("checkpoint", None, "1.3.0", COMMIT),
            ("checkpoint", None, RELEASE, "b" * 40),
            ("apply", "before", "1.3.0", COMMIT),
            ("apply", "before", RELEASE, "b" * 40),
            ("confirm", "after", "1.1.0", COMMIT),
            ("confirm", "after", RELEASE, "b" * 40),
        ],
    )
    def test_a_run_handed_another_release_or_commit_acts_on_no_intent(self, step, side, release, commit):
        # a release or a tag moved since the intent's verify (Round Table 126, L10)
        state = _state() if side is None else _state(side = side, head = INTENT, applied = BOOT, pending = True)
        with pytest.raises(Refused, match = "acts on no other release or commit"):
            _step(step, DIGEST, state, [_attested(BOOT), _attested(INTENT)], release, commit)


    def test_an_intent_computed_from_another_applied_entry_is_stale(self):
        other  = _completion(BOOT)
        intent = _intent(computed_from = other)
        with pytest.raises(Refused, match = "another applied entry, stale"):
            _step("checkpoint", tr.entry_digest(intent), _state(), [_attested(BOOT), _attested(intent)])


    @pytest.mark.parametrize("attested", [False, True], ids = ["unattested", "attested-elsewhere"])
    def test_an_entry_not_trusted_after_the_head_is_refused(self, attested):
        stray   = _intent(predecessor = _completion(BOOT))
        entries = [_attested(BOOT), _attested(stray) if attested else stray]
        with pytest.raises(Refused, match = "no trusted entry after the state's head"):
            _step("checkpoint", tr.entry_digest(stray), _state(), entries)


    def test_a_named_entry_that_is_no_intent_is_refused(self):
        completion = _completion(BOOT)
        with pytest.raises(Refused, match = "not an intent"):
            _step("checkpoint", tr.entry_digest(completion), _state(), [_attested(BOOT), _attested(completion)])


    def test_another_pending_intent_is_finished_first(self):
        other   = _intent(facts = {SECRET: FACTS[SECRET]})
        pending = _state(head = other, applied = BOOT, pending = True)
        with pytest.raises(Refused, match = "is not the pending intent"):
            _step("checkpoint", DIGEST, pending, [_attested(BOOT), _attested(other), _attested(INTENT)])


    def test_a_resumed_run_finds_its_own_checkpoint_and_plans_no_change(self):
        resumed = _state(head = INTENT, applied = BOOT, pending = True)
        envelope, kind, account = _step("checkpoint", DIGEST, resumed, [_attested(BOOT), _attested(INTENT)])
        snapshot = _snapshot(envelope)
        assert kind == "intent" and "already" in account
        assert snapshot["resources"] == BOOT["resources"]
        assert snapshot["output"] == {"applied": BOOT, "head": INTENT, "pending": True}


    def test_a_resumed_run_finding_the_phase_partly_applied_leaves_it_to_the_reconciliation(self):
        partly = _state(side = "after", head = INTENT, applied = BOOT, pending = True)
        with pytest.raises(Refused, match = "reconciliation decides"):
            _step("checkpoint", DIGEST, partly, [_attested(BOOT), _attested(INTENT)])

# ======================================================================================================================
# The phase's apply and its confirmation
# ======================================================================================================================

class TestThePhase:
    """
    The phase's apply carries the intent's pointer with the output as the checkpoint wrote it, and the confirmation,
    every address after, makes the intent applied and clears pending.
    """
    def test_the_apply_carries_the_intents_pointer_and_the_checkpoints_output(self):
        checkpointed = _state(head = INTENT, applied = BOOT, pending = True)
        envelope, kind, _ = _step("apply", DIGEST, checkpointed, [_attested(BOOT), _attested(INTENT)])
        snapshot = _snapshot(envelope)
        assert kind == "intent"
        assert snapshot["resources"] == PHASE_ONE
        assert snapshot["output"] == {"applied": BOOT, "head": INTENT, "pending": True}


    @pytest.mark.parametrize("step", ["apply", "confirm"])
    def test_with_no_checkpoint_the_checkpoint_comes_first(self, step):
        with pytest.raises(Refused, match = "its checkpoint comes first"):
            _step(step, DIGEST, _state(), [_attested(BOOT), _attested(INTENT)])


    @pytest.mark.parametrize(
        "secret, accepted, done",
        [("after", "before", 1), ("before", "after", 1), ("after", "after", 2)],
        ids = ["secret-after", "accepted-after", "all-after"],
    )
    def test_an_apply_finds_a_partial_result_a_failed_apply_proved_and_finishes_it(self, secret, accepted, done):
        # each address at its fact before or after, the transitions not yet applied the plan's (Round Table 129, L3)
        partly = _state(head = INTENT, applied = BOOT, pending = True, secret_side = secret, accepted_side = accepted)
        envelope, kind, account = _step("apply", DIGEST, partly, [_attested(BOOT), _attested(INTENT)])
        assert kind == "intent" and _snapshot(envelope)["resources"] == PHASE_ONE
        assert f"{done} of 2 addresses already after" in account


    @pytest.mark.parametrize("secret, accepted", [("neither", "before"), ("after", "neither")])
    def test_an_apply_finding_an_address_at_neither_side_leaves_it_to_the_reconciliation(self, secret, accepted):
        lost = _state(head = INTENT, applied = BOOT, pending = True, secret_side = secret, accepted_side = accepted)
        with pytest.raises(Refused, match = "reconciliation decides") as caught:
            _step("apply", DIGEST, lost, [_attested(BOOT), _attested(INTENT)])
        assert (SECRET in str(caught.value)) == (secret == "neither")
        assert "another comment" not in str(caught.value)


    def test_the_confirmation_makes_the_intent_applied(self):
        applied = _state(side = "after", head = INTENT, applied = BOOT, pending = True)
        envelope, kind, _ = _step("confirm", DIGEST, applied, [_attested(BOOT), _attested(INTENT)])
        snapshot = _snapshot(envelope)
        assert kind == "intent"
        assert snapshot["resources"] == PHASE_ONE
        assert snapshot["output"] == {"applied": INTENT, "head": INTENT, "pending": False}


    def test_a_confirmation_with_any_address_not_after_keeps_pending(self):
        partly = _state(side = "before", head = INTENT, applied = BOOT, pending = True)
        with pytest.raises(Refused, match = "pending stays set") as caught:
            _step("confirm", DIGEST, partly, [_attested(BOOT), _attested(INTENT)])
        assert SECRET in str(caught.value) and ACCEPTED in str(caught.value)
        assert "accepts B" not in str(caught.value)


    def test_a_confirmation_runs_again_on_the_intent_it_applied_with_the_output_unchanged(self):
        # its write landed and its proof time was lost, so a plan of no changes proves it again (Round Table 131, L5)
        confirmed = _state(side = "after", head = INTENT, applied = INTENT, pending = False)
        envelope, kind, account = _step("confirm", DIGEST, confirmed, [_attested(BOOT), _attested(INTENT)])
        snapshot = _snapshot(envelope)
        assert kind == "intent" and snapshot["resources"] == PHASE_ONE
        assert snapshot["output"] == {"applied": INTENT, "head": INTENT, "pending": False}
        assert "confirmed already" in account


    def test_a_confirmation_run_again_with_an_address_not_after_goes_to_the_recovery(self):
        moved = _state(side = "before", head = INTENT, applied = INTENT, pending = False)
        with pytest.raises(Refused, match = "recovery decides") as caught:
            _step("confirm", DIGEST, moved, [_attested(BOOT), _attested(INTENT)])
        assert SECRET in str(caught.value)


    def test_a_confirmation_run_again_by_another_release_acts_on_nothing(self):
        confirmed = _state(side = "after", head = INTENT, applied = INTENT, pending = False)
        with pytest.raises(Refused):
            _step("confirm", DIGEST, confirmed, [_attested(BOOT), _attested(INTENT)], release = "1.1.0")


    def test_an_intent_another_entry_followed_is_not_confirmed_again(self):
        later = _completion(INTENT)
        moved = _state(side = "after", head = later, applied = later, pending = False)
        with pytest.raises(Refused, match = "its checkpoint comes first"):
            _step("confirm", DIGEST, moved, [_attested(BOOT), _attested(INTENT), _attested(later)])


    def test_a_pending_intent_naming_another_applied_entry_goes_to_the_recovery(self):
        odd = _state(side = "after", head = INTENT, applied = _completion(BOOT), pending = True)
        with pytest.raises(Refused, match = "recovery decides"):
            _step("confirm", DIGEST, odd, [_attested(BOOT), _attested(INTENT)])

# ======================================================================================================================
# A recorded decision
# ======================================================================================================================

class TestARecordedDecision:
    """
    A completion, a named input's binding or a retirement made the head over applied's pointer, pending never set.
    """
    def test_a_completion_is_recorded_over_applieds_pointer(self):
        completion = _completion(INTENT)
        state      = _state(side = "after", head = INTENT, applied = INTENT)
        entries    = [_attested(BOOT), _attested(INTENT), _attested(completion)]
        envelope, kind, _ = _step("record", tr.entry_digest(completion), state, entries)
        snapshot = _snapshot(envelope)
        assert kind == "decision"
        assert snapshot["resources"] == PHASE_ONE
        assert snapshot["output"] == {"applied": INTENT, "head": completion, "pending": False}


    def test_no_decision_is_recorded_over_a_pending_intent(self):
        completion = _completion(INTENT)
        pending    = _state(head = INTENT, applied = BOOT, pending = True)
        with pytest.raises(Refused, match = "no decision is recorded over it"):
            _step("record", tr.entry_digest(completion), pending, [_attested(BOOT), _attested(INTENT), completion])


    def test_an_intent_is_no_decision(self):
        with pytest.raises(Refused, match = "which no recorded decision is"):
            _step("record", DIGEST, _state(), [_attested(BOOT), _attested(INTENT)])


    def test_an_entry_not_trusted_after_the_head_is_refused(self):
        completion = _completion(INTENT)
        state      = _state(side = "after", head = INTENT, applied = INTENT)
        with pytest.raises(Refused, match = "no trusted entry after"):
            _step("record", tr.entry_digest(completion), state, [_attested(BOOT), _attested(INTENT), completion])

# ======================================================================================================================
# What every step refuses
# ======================================================================================================================

class TestEveryStep:
    """
    A state with no head, an unknown step, a named digest that is none, and an intent not as frozen.
    """
    def test_a_state_recording_no_head_runs_no_step(self):
        with pytest.raises(Refused, match = "records no head"):
            _step("checkpoint", DIGEST, _state(head = None), [_attested(BOOT), _attested(INTENT)])


    @pytest.mark.parametrize("step, named", [("rotate", DIGEST), ("checkpoint", "x" * 64), ("checkpoint", "")])
    def test_an_unknown_step_or_a_digest_that_is_none_is_refused(self, step, named):
        with pytest.raises(Refused):
            _step(step, named, _state(), [_attested(BOOT), _attested(INTENT)])


    @pytest.mark.parametrize(
        "changed, match",
        [
            ({"facts": {}}, "no address"),
            ({"facts": {SECRET: {"before": FACTS[SECRET]["before"]}}}, "before and after alone"),
            ({"facts": {"": FACTS[SECRET]}}, "empty address"),
            ({"facts": {SECRET: {**FACTS[SECRET], "after": {"present": True}}}}, "neither absent nor present"),
            ({"facts": {SECRET: {**FACTS[SECRET], "after": {"present": 1, "attributes": {"a": 1}}}}}, "neither"),
            ({"facts": {SECRET: {**FACTS[SECRET], "before": {"present": True, "attributes": {"a": 1.5}}}}}, "fraction"),
            ({"facts": {SECRET: {**FACTS[SECRET], "before": {"present": True, "attributes": {"": 1}}}}}, "no name"),
            ({"applied": "not-a-digest"}, "applied entry"),
            ({"proof": None}, "starting proof"),
            ({"release": "1.2.0"}, "release is no marker"),
            ({"release": "v1.2"}, "release is no marker"),
            ({"release": None}, "release is no marker"),
            ({"commit": "A" * 40}, "full commit"),
            ({"commit": "a" * 39}, "full commit"),
            ({"resources": {"EXAMPLE_SESSION_SECRET": {"active": "C", "accepted": None, "phase": 1}}}, "pointer"),
            # a fact asking no change of its address (Round Table 129, L14)
            ({"facts": {ACCEPTED: {"before": {"present": False}, "after": {"present": False}}}}, "no transition"),
            ({"facts": {SECRET: {"before": FACTS[SECRET]["after"], "after": FACTS[SECRET]["after"]}}}, "no transition"),
        ],
        ids = [
            "no-facts", "one-side", "empty-address", "present-alone", "present-one", "a-fraction", "nameless",
            "applied", "proof", "release-no-v", "release-two-numbers", "release-none", "commit-upper", "commit-short",
            "pointer", "absent-both", "same-both",
        ],
    )
    def test_an_intent_not_as_frozen_is_refused(self, changed, match):
        intent = _intent(**changed)
        with pytest.raises(Refused, match = match):
            _step("checkpoint", tr.entry_digest(intent), _state(), [_attested(BOOT), _attested(intent)])

# ======================================================================================================================
# The intent, the commitment and the proof, frozen for step 4 and terraform's feature
# ======================================================================================================================

class TestTheFrozenEntries:
    """
    The synthetic intent, commitment and proof the vectors hold after their bootstrap, each read as frozen, and the
    two entries the driver appends after an intent read by the chain and never recorded as a decision (the owner's
    answers of 2026-12-04).
    """
    @pytest.mark.parametrize("name", ["intent", "commitment", "proof"])
    def test_each_example_is_read_as_frozen_and_its_digest_is_its_own(self, name):
        case = VECTORS[name]
        assert tr.entry_digest(case["entry"]) == case["digest"]
        assert tr._checked_entry(case["entry"], "dev", name) == case["entry"]


    def test_the_chain_links_and_the_tail_names_its_intent(self):
        intent, commitment, proof = (VECTORS[name] for name in ("intent", "commitment", "proof"))
        assert tr.intent_fields(intent["entry"])["applied"] == VECTORS["bootstrap"]["digest"]
        assert intent["entry"]["predecessor"] == VECTORS["bootstrap"]["digest"]
        assert commitment["entry"]["predecessor"] == intent["digest"] == commitment["entry"]["intent"]
        assert proof["entry"]["predecessor"] == commitment["digest"] and proof["entry"]["intent"] == intent["digest"]


    @pytest.mark.parametrize(
        "kind, changed, match",
        [
            ("commitment", {"intent": None}, "intent"),
            ("commitment", {"intent": "A" * 64}, "intent"),
            ("proof", {"intent": "a" * 63}, "intent"),
            ("proof", {"proved_at": None}, "YYYY-MM-DD"),
            ("proof", {"proved_at": "2026-12-03T09:00:00+00:00"}, "YYYY-MM-DD"),
            ("proof", {"proved_at": "2026-12-03T09:00:00.5Z"}, "YYYY-MM-DD"),
            ("proof", {"proved_at": "2026-12-03 09:00:00Z"}, "YYYY-MM-DD"),
            ("proof", {"proved_at": "2026-13-03T09:00:00Z"}, "no real date"),
            ("proof", {"proved_at": "2026-02-30T09:00:00Z"}, "no real date"),
        ],
    )
    def test_a_tail_entry_not_as_frozen_is_refused(self, kind, changed, match):
        with pytest.raises(Refused, match = match):
            tr._checked_entry({**VECTORS[kind]["entry"], **changed}, "dev", kind)


    def test_a_checkpoint_after_a_commitment_takes_the_minted_slot_from_it(self):
        intent     = INTENT
        commitment = {
            **copy.deepcopy(BOOT),
            "kind": "commitment",
            "predecessor": DIGEST,
            "intent": DIGEST,
            "slots": VECTORS["commitment"]["entry"]["slots"],
        }
        entries    = [_attested(BOOT), _attested(intent), _attested(commitment)]
        envelope, _, _ = _step("checkpoint", DIGEST, _state(), entries)
        assert set(_snapshot(envelope)["slots"]["EXAMPLE_SESSION_SECRET"]) == {"A", "B"}


    @pytest.mark.parametrize("kind", ["commitment", "proof"])
    def test_a_tail_entry_is_no_decision(self, kind):
        tail = {**copy.deepcopy(BOOT), "kind": kind, "predecessor": DIGEST, "intent": DIGEST}
        if kind == "proof":
            tail["proved_at"] = "2026-12-03T09:00:00Z"
        state   = _state(side = "after", head = INTENT, applied = INTENT)
        entries = [_attested(BOOT), _attested(INTENT), _attested(tail)]
        with pytest.raises(Refused, match = "which no recorded decision is"):
            _step("record", tr.entry_digest(tail), state, entries)

# ======================================================================================================================
# The anchor command's rotate step
# ======================================================================================================================

class TestTheCommand:
    """
    The anchor command run for a rotate step writes that step's envelope and says whether anything applies and which
    hold it is, the held values never printed.
    """
    def _run(self, tmp_path, monkeypatch, capsys, step: str, state: dict, entries: list[dict]):
        output = tmp_path / "output"
        monkeypatch.setenv("GITHUB_OUTPUT", str(output))
        monkeypatch.setenv("GITHUB_REPOSITORY", REPOSITORY)
        for name, env in (("scratch", "TF_STATE_RECOVERY_CONN_STR"), ("seal_key", "TF_MANIFEST_KEY")):
            monkeypatch.setenv(env, HELD[name].decode("utf-8"))
        keys = tmp_path / "jwks.json"
        keys.write_text(json.dumps(published_keys((KID, KEY))), encoding = "utf-8")
        (tmp_path / "state.json").write_text(json.dumps(state), encoding = "utf-8")
        out     = tmp_path / "snapshot.json"
        code    = tr.main([
            "anchor",
            "--records", str(_records(tmp_path / "records.jsonl", entries)),
            "--jwks", str(keys),
            "--state", str(tmp_path / "state.json"),
            "--environment", "dev",
            "--enrolled", "true",
            "--contract", "2",
            "--out", str(out),
            "--rotate-step", step,
            "--rotate-entry", DIGEST,
            "--release", RELEASE,
            "--commit", COMMIT,
        ])
        printed = capsys.readouterr().out
        for value in HELD.values():
            assert value.decode("utf-8") not in printed
        written = output.read_text(encoding = "utf-8") if output.exists() else ""
        return code, written, out.read_text(encoding = "ascii") if out.exists() else None, printed


    def test_a_checkpoint_writes_its_envelope_and_its_hold(self, tmp_path, monkeypatch, capsys):
        code, written, snapshot, _ = self._run(
            tmp_path,
            monkeypatch,
            capsys,
            "checkpoint",
            _state(),
            [_attested(BOOT), _attested(INTENT)],
        )
        assert code == 0 and "hold_kind=intent\n" in written
        assert _snapshot(snapshot)["output"]["pending"] is True


    def test_a_step_not_due_refuses_and_writes_nothing(self, tmp_path, monkeypatch, capsys):
        code, written, snapshot, printed = self._run(
            tmp_path,
            monkeypatch,
            capsys,
            "confirm",
            _state(),
            [_attested(BOOT), _attested(INTENT)],
        )
        assert code == 2 and snapshot is None and "hold_kind=" not in written
        assert "checkpoint comes first" in printed


    def test_an_ordinary_run_writes_no_rotate_outputs(self, tmp_path, monkeypatch, capsys):
        output = tmp_path / "output"
        monkeypatch.setenv("GITHUB_OUTPUT", str(output))
        monkeypatch.setenv("GITHUB_REPOSITORY", REPOSITORY)
        for name, env in (("scratch", "TF_STATE_RECOVERY_CONN_STR"), ("seal_key", "TF_MANIFEST_KEY")):
            monkeypatch.setenv(env, HELD[name].decode("utf-8"))
        keys = tmp_path / "jwks.json"
        keys.write_text(json.dumps(published_keys((KID, KEY))), encoding = "utf-8")
        (tmp_path / "state.json").write_text(json.dumps(_state()), encoding = "utf-8")
        code = tr.main([
            "anchor",
            "--records", str(_records(tmp_path / "records.jsonl", [_attested(BOOT)])),
            "--jwks", str(keys),
            "--state", str(tmp_path / "state.json"),
            "--environment", "dev",
            "--enrolled", "true",
            "--contract", "2",
            "--out", str(tmp_path / "snapshot.json"),
        ])
        assert code == 0
        assert "hold_kind" not in output.read_text(encoding = "utf-8")

# ======================================================================================================================
# A repair's candidate agreeing with the live state at every versioned address (the design's 5.7, Repair)
# ======================================================================================================================

def _with(state: dict, index: str, **changed) -> dict:
    """
    The state with one instance's attributes changed, none removed where a value is None.
    """
    changed_state = copy.deepcopy(state)
    for held in changed_state["resources"][0]["instances"]:
        if held["index_key"] == index:
            held["attributes"].update(changed)
            held["attributes"] = {name: value for name, value in held["attributes"].items() if value is not None}
    return changed_state


class TestTheHeldAgreement:
    """
    A forced push of a candidate agrees with the live state at every address holding a write only version, so a backup
    from before an ordinary apply that carried a held change is refused, and one with the live metadata passes.
    """
    def test_a_candidate_holding_the_live_versions_ids_and_targets_passes(self):
        live = _with(_state(side = "after"), "EXAMPLE_INPUT", id = "obj-input", target = ["production"])
        assert tr.held_agreement_findings(copy.deepcopy(live), live) == []


    @pytest.mark.parametrize(
        "changed, said",
        [
            ({"value_wo_version": 2}, "another version"),
            ({"id": "obj-other"}, "another id"),
            ({"target": ["preview"]}, "another target"),
            ({"target": None}, "another target"),
        ],
        ids = ["older-version", "another-object", "other-targets", "targets-gone"],
    )
    def test_a_candidate_holding_a_held_address_apart_is_refused(self, changed, said):
        live      = _with(_state(side = "after"), "EXAMPLE_INPUT", id = "obj-input", target = ["production"])
        candidate = _with(live, "EXAMPLE_INPUT", **changed)
        found     = tr.held_agreement_findings(candidate, live)
        assert found == [f"{OUTSIDE} holds {said} in the candidate than in the live state"]


    def test_an_address_on_one_side_alone_is_refused_either_way(self):
        before, after = _state(), _state(side = "after")
        assert tr.held_agreement_findings(before, after) == [
            f"{ACCEPTED} holds a write only version in the live state and none in the candidate",
        ]
        assert tr.held_agreement_findings(after, before) == [
            f"{ACCEPTED} holds a write only version in the candidate and none in the live state",
        ]


    def test_the_forced_push_holds_the_agreement_once_the_live_state_records_a_head(self):
        live      = _bytes(_state())
        candidate = _bytes(_with(_state(), "EXAMPLE_INPUT", value_wo_version = 2))
        args      = {
            "candidate_sha256": tr.state_digest(candidate),
            "live_sha256": tr.state_digest(live),
            "lineage": "example-lineage",
            "serial": "7",
            "named_release": "",
        }
        assert tr.bind_push_findings(candidate, live, **args) == [
            f"{OUTSIDE} holds another version in the candidate than in the live state",
        ]
        # an environment whose state records no head is held by the push's other bindings alone
        unenrolled = _bytes(_state(head = None))
        older      = _bytes(_with(_state(head = None), "EXAMPLE_INPUT", value_wo_version = 2))
        assert tr.bind_push_findings(
            older,
            unenrolled,
            **{**args, "candidate_sha256": tr.state_digest(older), "live_sha256": tr.state_digest(unenrolled)},
        ) == []

# ======================================================================================================================
# The state's marker held to the caller's release (Round Table 126, L10, L7 and L16)
# ======================================================================================================================

class TestTheMarker:
    """
    The rotate mode applies the release the state's marker names alone, exactly v and X.Y.Z, a moved one deferring the
    run, a missing or malformed one refused.
    """
    def test_the_marker_naming_the_release_passes(self):
        assert tr.marker_findings(_state(), RELEASE) == []


    @pytest.mark.parametrize("release", ["1.3.0", "1.1.0"])
    def test_a_marker_naming_another_release_defers_naming_both(self, release):
        found = tr.marker_findings(_state(), release)
        assert len(found) == 1
        assert f"v{RELEASE}" in found[0] and f"v{release}" in found[0] and "defers" in found[0]


    @pytest.mark.parametrize("value", ["1.2.0", "v1.2", "v1.2.0 ", " v1.2.0", "v01.2.0", "", None, 7, ["v1.2.0"]])
    def test_a_marker_of_any_other_form_is_refused(self, value):
        state = _state()
        state["outputs"]["release"]["value"] = value
        with pytest.raises(Refused, match = "no release marker"):
            tr.marker_findings(state, RELEASE)


    @pytest.mark.parametrize("outputs", [{}, {"release": None}, {"release": {}}, None])
    def test_a_state_with_no_marker_is_refused(self, outputs):
        state = _state()
        state["outputs"] = outputs
        with pytest.raises(Refused, match = "no release marker"):
            tr.marker_findings(state, RELEASE)


    @pytest.mark.parametrize("release", ["v1.2.0", "1.2", ""])
    def test_a_release_that_is_no_x_y_z_is_refused(self, release):
        with pytest.raises(Refused):
            tr.marker_findings(_state(), release)


    def test_the_command_defers_with_no_refusal_and_passes_the_named_release(self, tmp_path, capsys):
        state = tmp_path / "before.json"
        state.write_text(json.dumps(_state()), encoding = "utf-8")
        assert tr.main(["marker", "--state", str(state), "--release", "1.3.0"]) == 1
        said = capsys.readouterr().out
        assert "defers" in said and "REFUSED" not in said
        assert tr.main(["marker", "--state", str(state), "--release", RELEASE]) == 0

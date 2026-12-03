"""
Unit tests for the terraform rotation's literal forms in scripts/terraform_run.py (the rotation's design, 5.15).

Every vector is synthetic and read from scripts/tests/fixtures/terraform_run/rotation_vectors.json, the same bytes the
terraform repo's tests hold, so the two sides of run contract 2 agree without reading each other's code (D-117).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import terraform_run as tr
from terraform_run import Refused

VECTORS = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "terraform_run" / "rotation_vectors.json").read_text(
        encoding = "utf-8",
    ),
)

# a blind and a salt from the vectors, for the refusal cases
BLIND = VECTORS["setter_commitment"][0]["blind"]
SALT  = VECTORS["slot_commitment"][0]["salt"]

# ======================================================================================================================
# The interface contract 2 adds
# ======================================================================================================================

class TestTheInterface:
    """
    The names contract 2 adds to contract 1 are the ones frozen beside the vectors, read by both sides.
    """
    def test_the_names_are_the_frozen_ones(self):
        names = VECTORS["interface"]
        assert names["contract"] == 2
        assert tr.SNAPSHOT_ENV      == names["snapshot_env"]
        assert tr.HELD_VERSIONS_ENV == names["held_versions_env"]
        assert tr.HOLD_KIND_ENV     == names["hold_kind_env"]
        assert list(tr.HOLD_KINDS)  == names["hold_kinds"]
        assert tr.SEARCH_ARGUMENT   == names["search_argument"]
        assert tr.SEARCH_FILE       == names["search_file"]


    def test_the_names_name_no_tenant_and_differ(self):
        names = [tr.SNAPSHOT_ENV, tr.HELD_VERSIONS_ENV, tr.HOLD_KIND_ENV]
        assert len(set(names)) == len(names)
        assert all(name.startswith("TF_ROTATION_") for name in names)

# ======================================================================================================================
# The fingerprint, the slot commitment and the setter's commitment
# ======================================================================================================================

class TestFingerprint:
    """
    The fingerprint takes the secret's exact bytes behind the fixed prefix, an incumbent base64 secret among them.
    """
    @pytest.mark.parametrize("case", VECTORS["fingerprint"]["cases"])
    def test_each_vector(self, case):
        assert tr.session_fingerprint(case["value"].encode("utf-8")) == case["fingerprint"]


    def test_the_full_digest_of_a(self):
        case = VECTORS["fingerprint"]["cases"][0]
        assert tr.FINGERPRINT_PREFIX == VECTORS["fingerprint"]["prefix"].encode("ascii")
        assert case["digest"].startswith(tr.session_fingerprint(case["value"].encode("utf-8")))


class TestSlotCommitment:
    """
    The commitment binds the salt's hex text and the value's exact bytes, refusing a malformed salt.
    """
    @pytest.mark.parametrize("case", VECTORS["slot_commitment"])
    def test_each_vector(self, case):
        assert tr.slot_commitment(case["salt"], case["value"].encode("utf-8")) == case["commitment"]


    @pytest.mark.parametrize("salt", ["", "00" * 31, SALT.upper(), SALT[:-1] + "g", SALT + "0", None])
    def test_a_malformed_salt_is_refused(self, salt):
        with pytest.raises(Refused, match = "salt"):
            tr.slot_commitment(salt, b"value")


class TestSetterCommitment:
    """
    The setter commits to a presence with its value and to an absence with none, each under its environment.
    """
    @pytest.mark.parametrize("case", VECTORS["setter_commitment"])
    def test_each_vector(self, case):
        value = None if case["value"] is None else case["value"].encode("utf-8")
        got   = tr.setter_commitment(case["environment"], case["name"], case["present"], case["blind"], value)
        assert got == case["commitment"]


    def test_the_environment_and_the_presence_each_change_it(self):
        present = tr.setter_commitment("dev", "EXAMPLE_INPUT", True, BLIND, b"owner@example.com")
        assert tr.setter_commitment("prod", "EXAMPLE_INPUT", True, BLIND, b"owner@example.com") != present
        assert tr.setter_commitment("dev", "EXAMPLE_INPUT", False, BLIND, None) != present


    @pytest.mark.parametrize("args, match", [
        (("staging", "EXAMPLE_INPUT", True, BLIND, b"x"), "environment"),
        (("dev", "", True, BLIND, b"x"), "name"),
        (("dev", "A:B", True, BLIND, b"x"), "name"),
        (("dev", "EXAMPLE_INPUT", 1, BLIND, b"x"), "present"),
        (("dev", "EXAMPLE_INPUT", True, BLIND, None), "no value"),
        (("dev", "EXAMPLE_INPUT", False, BLIND, b""), "absent"),
        (("dev", "EXAMPLE_INPUT", True, "f" * 63, b"x"), "blind"),
    ])
    def test_each_malformed_call_is_refused(self, args, match):
        with pytest.raises(Refused, match = match):
            tr.setter_commitment(*args)

# ======================================================================================================================
# The entry digest
# ======================================================================================================================

class TestEntryDigest:
    """
    An entry's digest is over its canonical bytes with its attestation left out, so a token never covers itself.
    """
    @pytest.mark.parametrize("name", ["bootstrap", "intent"])
    def test_each_vector_and_its_bytes(self, name):
        case = VECTORS["entries"][name]
        assert tr.canonical(case["entry"]).decode("ascii") == case["bytes"]
        assert tr.entry_digest(case["entry"]) == case["digest"]


    def test_the_intent_chains_to_the_bootstrap(self):
        entries = VECTORS["entries"]
        assert entries["intent"]["entry"]["predecessor"] == tr.entry_digest(entries["bootstrap"]["entry"])


    def test_the_attestation_is_left_out_and_any_other_field_counts(self):
        entry = dict(VECTORS["entries"]["bootstrap"]["entry"])
        plain = tr.entry_digest(entry)
        assert tr.entry_digest({**entry, "attestation": "a-made-up-token"}) == plain
        assert tr.entry_digest({**entry, "environment": "prod"}) != plain
        assert tr.entry_digest({**entry, "extra": 1}) != plain


    @pytest.mark.parametrize("entry", [[], "entry", None])
    def test_an_entry_that_is_no_object_is_refused(self, entry):
        with pytest.raises(Refused, match = "not a JSON object"):
            tr.entry_digest(entry)

# ======================================================================================================================
# The snapshot envelope and the hold's versions
# ======================================================================================================================

def _checkpoint_parts() -> dict:
    decoded = json.loads(VECTORS["envelopes"]["checkpoint"])
    return {key: decoded[key] for key in ("output", "resources", "slots", "inputs")}


class TestSnapshotEnvelope:
    """
    The envelope's exact bytes, first use and a checkpoint as the design writes them, and each operation's pair.
    """
    def test_first_use(self):
        assert tr.snapshot_envelope("dev", False, None) == VECTORS["envelopes"]["first_use"]


    def test_a_checkpoint(self):
        assert tr.snapshot_envelope("dev", True, **_checkpoint_parts()) == VECTORS["envelopes"]["checkpoint"]


    def test_the_phase_apply_differs_in_its_resources_alone(self):
        parts       = _checkpoint_parts()
        checkpoint  = json.loads(tr.snapshot_envelope("dev", True, **parts))
        resources   = json.loads(VECTORS["envelopes"]["phase_apply_resources"])
        phase_apply = json.loads(tr.snapshot_envelope("dev", True, **{**parts, "resources": resources}))
        assert {k: v for k, v in phase_apply.items() if k != "resources"} == {
            k: v for k, v in checkpoint.items() if k != "resources"
        }
        assert phase_apply["resources"] == resources


    def test_the_confirmation_names_the_intent_applied_and_not_pending(self):
        parts  = _checkpoint_parts()
        intent = parts["output"]["head"]
        output = {"applied": intent, "head": intent, "pending": False}
        text   = tr.snapshot_envelope("dev", True, **{**parts, "output": output})
        assert json.loads(text)["output"] == output
        assert text == tr.canonical(json.loads(text)).decode("ascii")


    @pytest.mark.parametrize("args, match", [
        (("staging", False, None), "environment"),
        (("dev", "yes", None), "enrolled"),
        (("dev", True, {"applied": None, "head": None}), "applied, head and pending"),
        (("dev", True, {"applied": None, "head": None, "pending": True, "extra": 1}), "applied, head and pending"),
        (("dev", True, {"applied": None, "head": None, "pending": "yes"}), "pending"),
    ])
    def test_each_malformed_envelope_is_refused(self, args, match):
        with pytest.raises(Refused, match = match):
            tr.snapshot_envelope(*args)


class TestHeldVersions:
    """
    The hold's versions as their variable carries them, each a whole number the state holds.
    """
    def test_the_vector(self):
        case = VECTORS["held_versions"]
        assert tr.held_versions(case["versions"]) == case["bytes"]


    @pytest.mark.parametrize("versions, match", [
        ({}, "no address"),
        ([], "no address"),
        ({"": 1}, "empty address"),
        ({"a.b": 1.0}, "whole number"),
        ({"a.b": True}, "whole number"),
        ({"a.b": -1}, "whole number"),
        ({"a.b": "1"}, "whole number"),
    ])
    def test_each_malformed_hold_is_refused(self, versions, match):
        with pytest.raises(Refused, match = match):
            tr.held_versions(versions)

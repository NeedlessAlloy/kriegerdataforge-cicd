"""
Unit tests for the anchor's check in scripts/terraform_run.py (the terraform rotation's design, 5.7 and 5.15).

The enrollment switch held to the live backend credential, each entry's attestation, GitHub's OIDC token, checked by
its RS256 signature and its claims, the chain read forward from the state's head, the unenrolled cases, the scratch
connection and the seal key held to the newest trusted entry, and the snapshot a contract 2 preflight is handed.

The tokens are signed here with an RSA key the tests make from the standard library, so no key is ever committed.
Every value is synthetic, the vectors read from scripts/tests/fixtures/terraform_run/rotation_vectors.json (D-119).
"""

from __future__ import annotations

import copy
import hashlib
import json
from decimal import Decimal
from pathlib import Path

import pytest
import terraform_run as tr
from terraform_run import Refused
from tests.oidc_fakes import b64url, cube_root, make_key, published_keys, sign, signed_token, token_part

VECTORS = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "terraform_run" / "rotation_vectors.json").read_text(
        encoding = "utf-8",
    ),
)
ENROLL  = VECTORS["enrollment"]
ANCHOR  = VECTORS["anchor"]
HELD    = {name: ANCHOR["held"][name]["value"].encode("utf-8") for name in tr.HELD_NAMES}

# a repository standing for the terraform repo, naming no tenant, the key id the tests publish, a key GitHub
# publishes and one it does not, made from fixed seeds
REPOSITORY = "example-owner/example-terraform"
KID        = "test-key"
KEY        = make_key(20261203)
OTHER      = make_key(20261204)
KEYS       = tr.jwks_keys(published_keys((KID, KEY)))

# the bootstrap of the vectors, an intent and a completion following it, each carrying the bootstrap's other fields
BOOT       = ANCHOR["bootstrap"]["entry"]
INTENT     = {**copy.deepcopy(BOOT), "kind": "intent", "predecessor": tr.entry_digest(BOOT)}
COMPLETION = {**copy.deepcopy(BOOT), "kind": "completion", "predecessor": tr.entry_digest(INTENT)}
DIGEST     = tr.entry_digest(BOOT)

# a header naming its algorithm twice, which two readers may each take differently
TWICE = b64url(b'{"alg":"RS256","alg":"none"}')

# a key whose modulus is no whole number of bytes wide, and JSON nested past any reader's depth, as a record writer
# may send it
WIDE = make_key(20261205, 2050)
DEEP = '{"a":' * 50000 + "1" + "}" * 50000

# ======================================================================================================================
# GitHub's token as the anchor job would carry it
# ======================================================================================================================

def _claims(digest: str, **changed: object) -> dict:
    claims = {
        "iss": tr.OIDC_ISSUER,
        "aud": digest,
        "sub": "repo:example-owner/example-terraform:ref:refs/heads/main",
        "repository": REPOSITORY,
        "ref": "refs/heads/main",
        "event_name": "schedule",
        "workflow_ref": f"{REPOSITORY}/.github/workflows/rotate.yml@refs/heads/main",
        "job_workflow_ref": tr.ANCHOR_JOB_WORKFLOW,
        "iat": 1764700000,
        "nbf": 1764700000,
        "exp": 1764700300,
    }
    claims.update(changed)
    return {name: value for name, value in claims.items() if value is not None}


def _token(claims: dict, key: tuple[int, int, int] = KEY, header: dict | None = None) -> str:
    return signed_token(claims, key, header if header is not None else {"alg": "RS256", "kid": KID, "typ": "JWT"})


def _jwks(*pairs: tuple[str, tuple[int, int, int]]) -> dict:
    return published_keys(*(pairs or ((KID, KEY),)))


def _verifies(entry: dict, digest: str) -> bool:
    return not tr.attestation_findings(entry.get("attestation"), digest, KEYS, REPOSITORY)

# ======================================================================================================================
# Entries, the bootstrap of the vectors and what follows it
# ======================================================================================================================

def _after(predecessor: dict, kind: str, **changed: object) -> dict:
    """
    An entry following another, carrying the bootstrap's fields, the slots given a B where changed says so.
    """
    entry = copy.deepcopy(BOOT)
    entry.update({"kind": kind, "predecessor": tr.entry_digest(predecessor)})
    entry.update(changed)
    return entry


def _attested(entry: dict, **claims: object) -> dict:
    signed = dict(entry)
    signed["attestation"] = _token(_claims(tr.entry_digest(entry), **claims))
    return signed


def _state(head: dict | None, applied: dict | None = None, pending: bool = False) -> dict:
    state: dict = {"lineage": "example-lineage", "serial": 7, "outputs": {"release": {"value": "v1.0.0"}}}
    if head is not None:
        state["outputs"][tr.ANCHOR_OUTPUT] = {
            "value": {"applied": applied or head, "head": head, "pending": pending},
            "type": ["object", {}],
        }
    return state


def _read(enrolled: bool, state: dict, entries: list[dict], contract: int = 2, held: dict | None = None):
    return tr.anchor_snapshot("dev", enrolled, contract, state, entries, _verifies, HELD if held is None else held)

# ======================================================================================================================
# The frozen names and vectors
# ======================================================================================================================

class TestTheFrozenForms:
    """
    The anchor's names and the enrollment switch's text are the ones frozen beside the vectors.
    """
    def test_the_anchor_names(self):
        assert tr.ANCHOR_ENV_PREFIX == ANCHOR["env_prefix"]
        assert tr.ANCHOR_PAYLOAD    == ANCHOR["payload"]
        assert tr.ANCHOR_OUTPUT     == ANCHOR["output"]
        assert list(tr.ENTRY_KINDS) == ANCHOR["kinds"]
        claims = ANCHOR["attestation"]
        assert tr.OIDC_ISSUER         == claims["issuer"]
        assert tr.ANCHOR_JOB_WORKFLOW == claims["job_workflow"]
        assert tr.ANCHOR_REF          == claims["ref"]
        assert list(tr.ANCHOR_EVENTS) == claims["events"]
        assert claims["workflow"] == "<the caller's repository>/" + tr.ANCHOR_WORKFLOW


    def test_the_enrollment_vector_and_its_form(self):
        credential = ENROLL["credential"].encode("utf-8")
        assert tr.enrollment_binding(ENROLL["salt"], credential) == ENROLL["switch"]
        # the commitment computed apart from the module, the salt's hex characters then the credential's bytes
        alone = hashlib.sha256(ENROLL["salt"].encode("ascii") + credential).hexdigest()
        assert ENROLL["switch"] == f"v1:{ENROLL['salt']}:{alone}"


    def test_the_held_commitments_and_the_bootstrap_entry(self):
        for name in tr.HELD_NAMES:
            held = ANCHOR["held"][name]
            assert tr.slot_commitment(held["salt"], held["value"].encode("utf-8")) == held["commitment"]
            assert BOOT[name] == {"salt": held["salt"], "commitment": held["commitment"]}
        assert tr.entry_digest(BOOT) == ANCHOR["bootstrap"]["digest"]
        assert tr._checked_entry(BOOT, "dev", "entry") is BOOT

# ======================================================================================================================
# The enrollment switch
# ======================================================================================================================

class TestEnrollment:
    """
    A set switch binds the live backend credential before any connection, and a switch that holds no binding refuses
    rather than reads as unset.
    """
    def test_the_bound_credential_passes(self):
        assert tr.enrollment_findings(ENROLL["switch"], ENROLL["credential"].encode("utf-8")) == []


    @pytest.mark.parametrize("credential", [b"postgres://other", ENROLL["credential"].encode("utf-8") + b" ", b""])
    def test_any_other_credential_is_found(self, credential):
        assert len(tr.enrollment_findings(ENROLL["switch"], credential)) == 1


    @pytest.mark.parametrize("switch", [
        "true",
        ENROLL["switch"].upper(),
        ENROLL["switch"] + "\n",
        " " + ENROLL["switch"],
        ENROLL["switch"].replace("v1:", "v2:"),
        ENROLL["switch"].replace("v1:", ""),
        ENROLL["switch"] + ":extra",
        ENROLL["switch"][:-1],
    ])
    def test_a_switch_holding_no_binding_is_refused(self, switch):
        with pytest.raises(Refused, match = "holds no binding"):
            tr.enrollment_findings(switch, ENROLL["credential"].encode("utf-8"))


    def test_a_malformed_salt_is_refused_when_made(self):
        with pytest.raises(Refused, match = "salt"):
            tr.enrollment_binding("ABC", b"credential")

# ======================================================================================================================
# The signature
# ======================================================================================================================

class TestTheSignature:
    """
    RS256 by the encoding's whole comparison, so nothing in a signature is parsed.
    """
    SIGNED = b"header.claims"


    def test_a_signature_verifies_with_its_key_alone(self):
        modulus, exponent, _ = KEY
        signature = sign(self.SIGNED, KEY)
        assert tr.rs256_verifies(self.SIGNED, signature, modulus, exponent)
        assert not tr.rs256_verifies(self.SIGNED, signature, OTHER[0], OTHER[1])
        assert not tr.rs256_verifies(self.SIGNED + b".", signature, modulus, exponent)


    def test_a_flipped_bit_anywhere_in_the_signature_is_refused(self):
        modulus, exponent, _ = KEY
        signature = bytearray(sign(self.SIGNED, KEY))
        for index in (0, 1, len(signature) // 2, len(signature) - 1):
            changed = bytearray(signature)
            changed[index] ^= 0x01
            assert not tr.rs256_verifies(self.SIGNED, bytes(changed), modulus, exponent)


    def test_a_key_whose_width_is_no_whole_number_of_bytes(self):
        # the width rounded up, so a reader rounding it down refuses every signature of such a key
        modulus, exponent, _ = WIDE
        signature = sign(self.SIGNED, WIDE)
        assert modulus.bit_length() == 2050 and len(signature) == 257
        assert tr.rs256_verifies(self.SIGNED, signature, modulus, exponent)


    def test_a_signature_plus_the_modulus_is_refused_by_its_range_alone(self):
        # the same residue, so its encoding matches and only the range check refuses it, the wide key leaving room
        modulus, exponent, _ = WIDE
        signature = sign(self.SIGNED, WIDE)
        raised    = (int.from_bytes(signature, "big") + modulus).to_bytes(len(signature), "big")
        assert pow(int.from_bytes(raised, "big"), exponent, modulus) == pow(
            int.from_bytes(signature, "big"),
            exponent,
            modulus,
        )
        assert tr.rs256_verifies(self.SIGNED, signature, modulus, exponent)
        assert not tr.rs256_verifies(self.SIGNED, raised, modulus, exponent)


    def test_a_signature_of_another_length_or_not_below_the_modulus_is_refused(self):
        modulus, exponent, _ = KEY
        signature = sign(self.SIGNED, KEY)
        size      = len(signature)
        assert not tr.rs256_verifies(self.SIGNED, signature[1:], modulus, exponent)
        assert not tr.rs256_verifies(self.SIGNED, b"\x00" + signature, modulus, exponent)
        assert not tr.rs256_verifies(self.SIGNED, modulus.to_bytes(size, "big"), modulus, exponent)
        assert not tr.rs256_verifies(self.SIGNED, (modulus + 1).to_bytes(size, "big"), modulus, exponent)
        assert not tr.rs256_verifies(self.SIGNED, bytes(size), modulus, exponent)


    def test_a_low_exponent_forgery_a_lenient_parse_would_take_is_refused(self):
        # the forgery Bleichenbacher showed in 2006, a cube whose top bytes hold the padding's start, the digest info
        # and the digest, with garbage after them, which a reader that parses the encoding rather than building it takes
        modulus, _, _ = KEY
        size   = (modulus.bit_length() + 7) // 8
        info   = tr.SHA256_DIGEST_INFO + hashlib.sha256(self.SIGNED).digest()
        prefix = b"\x00\x01\xff\x00" + info
        target = int.from_bytes(prefix + b"\xff" * (size - len(prefix)), "big")
        root   = cube_root(target)
        cubed  = (root ** 3).to_bytes(size, "big")
        assert cubed.startswith(prefix), "the forgery's cube starts as a lenient parse wants"
        assert not tr.rs256_verifies(self.SIGNED, root.to_bytes(size, "big"), modulus, 3)


    def test_a_modulus_too_short_for_the_encoding_verifies_nothing(self):
        assert not tr.rs256_verifies(self.SIGNED, bytes(40), (1 << 320) - 1, 65537)

# ======================================================================================================================
# The published keys
# ======================================================================================================================

class TestThePublishedKeys:
    """
    GitHub's RSA keys for RS256 signatures of 2048 bits or more, any other passed over.
    """
    def test_each_usable_key_by_its_id(self):
        keys = tr.jwks_keys(_jwks((KID, KEY), ("second", OTHER)))
        assert keys == {KID: KEY[:2], "second": OTHER[:2]}


    def test_keys_that_cannot_sign_rs256_are_passed_over(self):
        document = _jwks()
        usable   = document["keys"][0]
        document["keys"] += [
            {"kty": "EC", "kid": "ec", "crv": "P-256", "x": "AA", "y": "AA"},
            dict(usable, kid = "encryption", use = "enc"),
            dict(usable, kid = "other-alg", alg = "RS512"),
            dict(usable, kid = "short", n = b64url((1 << 1023 | 1).to_bytes(128, "big"))),
            dict(usable, kid = "even-exponent", e = b64url(b"\x01\x00\x00")),
            dict(usable, kid = ""),
            "not a key",
        ]
        assert list(tr.jwks_keys(document)) == [KID]


    @pytest.mark.parametrize("document, match", [
        ({}, "no list of keys"),
        ({"keys": "none"}, "no list of keys"),
        ({"keys": []}, "no RSA key"),
        ([], "no list of keys"),
    ])
    def test_a_set_with_no_usable_key_is_refused(self, document, match):
        with pytest.raises(Refused, match = match):
            tr.jwks_keys(document)


    def test_a_key_id_published_twice_or_a_malformed_modulus_is_refused(self):
        twice = _jwks((KID, KEY), (KID, OTHER))
        with pytest.raises(Refused, match = "twice"):
            tr.jwks_keys(twice)
        malformed = _jwks()
        malformed["keys"][0]["n"] += "="
        with pytest.raises(Refused, match = "base64url"):
            tr.jwks_keys(malformed)

# ======================================================================================================================
# The attestation
# ======================================================================================================================

class TestTheAttestation:
    """
    GitHub's token for the anchor job, its signature first, then every named claim, never exp or nbf.
    """
    def test_the_entrys_own_token_passes(self):
        assert tr.attestation_findings(_token(_claims(DIGEST)), DIGEST, KEYS, REPOSITORY) == []


    def test_a_dispatch_passes_and_an_expired_token_still_verifies(self):
        claims = _claims(DIGEST, event_name = "workflow_dispatch", exp = 1, nbf = 4102444800)
        assert tr.attestation_findings(_token(claims), DIGEST, KEYS, REPOSITORY) == []


    @pytest.mark.parametrize("changed, claim", [
        ({"iss": "https://token.actions.example.invalid"}, "iss"),
        ({"aud": "0" * 64}, "aud"),
        ({"aud": [DIGEST]}, "aud"),
        ({"aud": None}, "aud"),
        ({"repository": "example-owner/other"}, "repository"),
        # step 1's probe of a pull request's run, its own workflow and ref, a signed token for the digest asked for
        ({"workflow_ref": f"{REPOSITORY}/.github/workflows/rotate.yml@refs/pull/1/merge"}, "workflow_ref"),
        ({"workflow_ref": f"{REPOSITORY}/.github/workflows/other.yml@refs/heads/main"}, "workflow_ref"),
        ({"job_workflow_ref": tr.ANCHOR_JOB_WORKFLOW.replace("refs/heads/main", "refs/heads/feature")},
         "job_workflow_ref"),
        ({"job_workflow_ref": f"{REPOSITORY}/.github/workflows/rotate.yml@refs/heads/main"}, "job_workflow_ref"),
        ({"ref": "refs/pull/1/merge"}, "ref"),
        ({"ref": None}, "ref"),
        ({"event_name": "pull_request"}, "event_name"),
        ({"event_name": None}, "event_name"),
    ])
    def test_each_claim_is_held(self, changed, claim):
        found = tr.attestation_findings(_token(_claims(DIGEST, **changed)), DIGEST, KEYS, REPOSITORY)
        assert len(found) == 1 and claim in found[0], found


    def test_a_token_for_another_entry_is_found(self):
        other = tr.entry_digest(INTENT)
        found = tr.attestation_findings(_token(_claims(other)), DIGEST, KEYS, REPOSITORY)
        assert found == ["the attestation's aud is not the one expected"]


    @pytest.mark.parametrize("header, finding", [
        ({"alg": "none", "kid": KID}, "RS256"),
        ({"alg": "HS256", "kid": KID}, "RS256"),
        ({"alg": "RS256", "kid": KID, "crit": ["exp"]}, "RS256"),
        ({"alg": "RS256", "kid": "unknown"}, "no key"),
        ({"alg": "RS256"}, "no key"),
        ({"alg": "RS256", "kid": 1}, "no key"),
    ])
    def test_a_header_naming_anything_but_rs256_and_a_published_key_is_found(self, header, finding):
        found = tr.attestation_findings(_token(_claims(DIGEST), header = header), DIGEST, KEYS, REPOSITORY)
        assert len(found) == 1 and finding in found[0], found


    def test_a_signature_by_another_key_under_the_published_id_is_found(self):
        found = tr.attestation_findings(_token(_claims(DIGEST), key = OTHER), DIGEST, KEYS, REPOSITORY)
        assert found == ["the attestation's signature does not verify"]


    def test_changed_claims_under_the_old_signature_are_found(self):
        head, _body, signature = _token(_claims(DIGEST)).split(".")
        forged = f"{head}.{token_part(_claims(DIGEST, repository = 'example-owner/other'))}.{signature}"
        assert tr.attestation_findings(forged, DIGEST, KEYS, REPOSITORY) == [
            "the attestation's signature does not verify",
        ]


    @pytest.mark.parametrize("token", [
        None,
        42,
        "",
        "one.two",
        "one.two.three.four",
        "e30.e30.@@@",
        _token(_claims(DIGEST)) + "=",
        f"{b64url(b'not json')}.{token_part(_claims(DIGEST))}.AA",
        f"{b64url(b'[1]')}.{token_part(_claims(DIGEST))}.AA",
        f"{TWICE}.{token_part(_claims(DIGEST))}.AA",
    ])
    def test_anything_that_is_no_signed_token_is_found(self, token):
        assert len(tr.attestation_findings(token, DIGEST, KEYS, REPOSITORY)) == 1


    def test_claims_holding_a_key_twice_are_found(self):
        head  = token_part({"alg": "RS256", "kid": KID})
        body  = b64url(b'{"aud":"' + DIGEST.encode() + b'","aud":"' + b"0" * 64 + b'"}')
        token = f"{head}.{body}.{b64url(sign(f'{head}.{body}'.encode('ascii'), KEY))}"
        found = tr.attestation_findings(token, DIGEST, KEYS, REPOSITORY)
        assert len(found) == 1 and "twice" in found[0]


    @pytest.mark.parametrize("header", [
        b'{"alg":"none","kid":"test-key","alg":"RS256"}',
        b'{"alg":"RS256","kid":"test-key","alg":"RS256"}',
        b'{"alg":"RS256","kid":"other","kid":"test-key"}',
    ])
    def test_a_signed_header_naming_a_key_twice_is_found(self, header):
        # signed by the published key, so the key named twice is the one thing wrong
        head  = b64url(header)
        body  = token_part(_claims(DIGEST))
        token = f"{head}.{body}.{b64url(sign(f'{head}.{body}'.encode('ascii'), KEY))}"
        found = tr.attestation_findings(token, DIGEST, KEYS, REPOSITORY)
        assert len(found) == 1 and "twice" in found[0]


    @pytest.mark.parametrize("part", [0, 1])
    def test_a_part_nested_past_the_readers_depth_is_found_never_raised(self, part):
        parts = [token_part({"alg": "RS256", "kid": KID}), token_part(_claims(DIGEST)), "AA"]
        parts[part] = b64url(DEEP.encode("ascii"))
        found = tr.attestation_findings(".".join(parts), DIGEST, KEYS, REPOSITORY)
        assert len(found) == 1 and "no JSON this reader takes" in found[0]

# ======================================================================================================================
# The state's head
# ======================================================================================================================

class TestTheStatesHead:
    """
    The root output every apply writes, applied and head each an entry and pending, or none.
    """
    @pytest.mark.parametrize("state", [
        {"lineage": "l", "serial": 1},
        {"lineage": "l", "serial": 1, "outputs": {}},
        {"lineage": "l", "serial": 1, "outputs": {tr.ANCHOR_OUTPUT: {"value": None}}},
        {"lineage": "l", "serial": 1, "outputs": []},
    ])
    def test_a_state_recording_none(self, state):
        assert tr.anchor_output(state) is None


    def test_a_recorded_head(self):
        assert tr.anchor_output(_state(BOOT)) == {"applied": BOOT, "head": BOOT, "pending": False}


    @pytest.mark.parametrize("value, match", [
        ("head", "applied, head and pending"),
        ({"applied": BOOT, "head": BOOT}, "applied, head and pending"),
        ({"applied": BOOT, "head": BOOT, "pending": False, "extra": 1}, "applied, head and pending"),
        ({"applied": BOOT, "head": BOOT, "pending": 0}, "pending"),
        ({"applied": None, "head": BOOT, "pending": False}, "applied is no entry"),
        ({"applied": BOOT, "head": "digest", "pending": False}, "head is no entry"),
    ])
    def test_a_malformed_output_is_refused(self, value, match):
        state = {"lineage": "l", "serial": 1, "outputs": {tr.ANCHOR_OUTPUT: {"value": value}}}
        with pytest.raises(Refused, match = match):
            tr.anchor_output(state)


    def test_an_output_that_is_no_object_is_refused(self):
        with pytest.raises(Refused, match = "malformed"):
            tr.anchor_output({"lineage": "l", "serial": 1, "outputs": {tr.ANCHOR_OUTPUT: "head"}})

# ======================================================================================================================
# Not enrolled, first use, the bootstrap's recording apply and after the way out
# ======================================================================================================================

class TestNotEnrolled:
    """
    An environment not enrolled reads the anchor for first use and the bootstrap's recording apply alone, ignores it
    after the way out, and refuses any other case.
    """
    def test_first_use_is_the_literal_envelope(self):
        envelope, account, found = _read(False, _state(None), [])
        assert envelope == VECTORS["envelopes"]["first_use"] and found == []
        assert "first use" in account


    def test_first_use_stands_beside_records_no_attestation_vouches_for(self):
        unsigned = [BOOT, _attested(INTENT, ref = "refs/pull/1/merge"), {"v": 1}]
        envelope, _, _ = _read(False, _state(None), unsigned)
        assert envelope == VECTORS["envelopes"]["first_use"]


    def test_the_bootstraps_recording_apply_records_the_bootstrap(self):
        envelope, account, found = _read(False, _state(None), [_attested(BOOT)])
        assert found == [] and ANCHOR["bootstrap"]["digest"] in account
        assert json.loads(envelope) == {
            "enrolled": False,
            "environment": "dev",
            "inputs": BOOT["inputs"],
            "output": {"applied": BOOT, "head": BOOT, "pending": False},
            "slots": BOOT["slots"],
            "v": 1,
        }


    def test_the_bootstraps_recording_apply_holds_the_scratch_connection_and_seal_key(self):
        held = dict(HELD, seal_key = b"another seal key")
        envelope, _account, found = _read(False, _state(None), [_attested(BOOT)], held = held)
        assert envelope is None and found == ["the seal_key is not the one the newest trusted entry commits"]


    @pytest.mark.parametrize("entries", [
        [_attested(BOOT), _attested(INTENT)],
        [_attested(INTENT)],
        [_attested(BOOT), _attested(INTENT), _attested(COMPLETION)],
    ])
    def test_attested_entries_beyond_one_bootstrap_with_no_head_are_refused(self, entries):
        with pytest.raises(Refused, match = "beyond one bootstrap"):
            _read(False, _state(None), entries)


    def test_two_attested_bootstraps_are_a_fork(self):
        second = dict(BOOT, inputs = {"EXAMPLE_INPUT": {"present": False}})
        with pytest.raises(Refused, match = "forks"):
            _read(False, _state(None), [_attested(BOOT), _attested(second)])


    def test_a_recorded_head_with_the_switch_unset_is_refused(self):
        with pytest.raises(Refused, match = "set its enrollment switch"):
            _read(False, _state(BOOT), [_attested(BOOT)])


    def test_after_the_way_out_the_anchor_is_read_no_more(self):
        retired = _after(BOOT, "retirement")
        state   = _state(retired)
        envelope, account, _ = _read(False, state, [])
        assert json.loads(envelope) == {
            "enrolled": False,
            "environment": "dev",
            "output": {"applied": retired, "head": retired, "pending": False},
            "v": 1,
        }
        assert "read no more" in account

# ======================================================================================================================
# Enrolled, the chain from the state's head
# ======================================================================================================================

class TestTheChain:
    """
    Enrolled, the state's head must be in the anchor, and the newest trusted entry is the far end of the authenticated
    chain after it, its attestation verifying.
    """
    def test_the_head_alone(self):
        envelope, account, found = _read(True, _state(BOOT), [_attested(BOOT)])
        assert found == [] and "0 set aside" in account
        assert json.loads(envelope) == {
            "enrolled": True,
            "environment": "dev",
            "inputs": BOOT["inputs"],
            "output": {"applied": BOOT, "head": BOOT, "pending": False},
            "resources": BOOT["resources"],
            "slots": BOOT["slots"],
            "v": 1,
        }


    def test_the_head_needs_no_attestation_of_its_own(self):
        envelope, _, found = _read(True, _state(BOOT), [BOOT])
        assert envelope is not None and found == []


    def test_an_attested_entry_after_the_head_is_the_newest_trusted(self):
        slots  = {"EXAMPLE_SESSION_SECRET": dict(BOOT["slots"]["EXAMPLE_SESSION_SECRET"], B = {
            "salt": VECTORS["slot_commitment"][1]["salt"],
            "commitment": VECTORS["slot_commitment"][1]["commitment"],
        })}
        intent = _after(BOOT, "intent", slots = slots)
        envelope, account, _ = _read(True, _state(BOOT), [_attested(BOOT), _attested(intent)])
        assert json.loads(envelope)["slots"] == slots
        assert json.loads(envelope)["resources"] == BOOT["resources"], "the pointer stays applied's"
        assert tr.entry_digest(intent) in account and "its kind intent" in account


    def test_a_mixed_tail_keeps_the_authenticated_prefix_and_sets_the_suffix_aside(self):
        # an intermediate entry whose token was stripped, a later one whose token verifies, and an unattested suffix
        suffix  = _after(COMPLETION, "intent")
        entries = [BOOT, INTENT, _attested(COMPLETION), suffix]
        envelope, account, found = _read(True, _state(BOOT), entries)
        assert found == [] and envelope is not None
        assert tr.entry_digest(COMPLETION) in account and "1 set aside" in account


    def test_an_entry_read_after_its_signing_key_turned_over_is_set_aside_never_refused(self):
        turned_over = dict(INTENT, attestation = _token(_claims(tr.entry_digest(INTENT)), key = OTHER))
        envelope, account, _ = _read(True, _state(BOOT), [BOOT, turned_over])
        assert envelope is not None
        assert ANCHOR["bootstrap"]["digest"] in account and "1 set aside" in account


    def test_an_expired_token_still_authenticates_its_entry(self):
        _, account, _ = _read(True, _state(BOOT), [BOOT, _attested(INTENT, exp = 1)])
        assert tr.entry_digest(INTENT) in account


    def test_a_replayed_genuine_entry_changes_nothing(self):
        once  = _read(True, _state(BOOT), [BOOT, _attested(INTENT)])
        twice = _read(True, _state(BOOT), [BOOT, _attested(INTENT), _attested(INTENT), INTENT])
        assert once == twice


    def test_a_replay_whose_first_copies_carry_no_good_token_is_still_verified(self):
        once  = _read(True, _state(BOOT), [BOOT, _attested(INTENT)])
        again = _read(True, _state(BOOT), [BOOT, INTENT, dict(INTENT, attestation = "x.y.z"), _attested(INTENT)])
        assert once == again and tr.entry_digest(INTENT) in once[1]


    def test_an_entry_nested_past_the_readers_depth_is_set_aside_never_raised(self):
        nested: dict = {}
        for _ in range(50000):
            nested = {"a": nested}
        envelope, account, _ = _read(True, _state(BOOT), [BOOT, dict(INTENT, inputs = nested)])
        assert envelope is not None and ANCHOR["bootstrap"]["digest"] in account


    @pytest.mark.parametrize("stray", [
        _after(BOOT, "intent", inputs = {}),
        _attested(_after(BOOT, "intent", inputs = {}), ref = "refs/pull/1/merge", event_name = "pull_request",
                  workflow_ref = f"{REPOSITORY}/.github/workflows/rotate.yml@refs/pull/1/merge"),
        _attested(_after(BOOT, "intent", inputs = {}), repository = "example-owner/other"),
        {"v": 1, "environment": "dev", "kind": "intent", "predecessor": 7},
        {"note": "no entry"},
    ])
    def test_a_record_no_attestation_vouches_for_is_set_aside(self, stray):
        envelope, account, _ = _read(True, _state(BOOT), [BOOT, stray])
        assert envelope is not None and ANCHOR["bootstrap"]["digest"] in account


    def test_a_record_linking_before_the_head_changes_nothing(self):
        before = _attested(dict(BOOT, inputs = {"EXAMPLE_INPUT": {"present": False}}))
        once   = _read(True, _state(INTENT, applied = BOOT), [BOOT, INTENT])
        again  = _read(True, _state(INTENT, applied = BOOT), [BOOT, INTENT, before])
        assert once == again


    def test_a_fork_of_two_attested_entries_is_refused(self):
        other = _after(BOOT, "intent", inputs = {})
        with pytest.raises(Refused, match = "forks"):
            _read(True, _state(BOOT), [BOOT, _attested(INTENT), _attested(other)])


    def test_a_fork_an_attested_follower_authenticates_is_refused(self):
        # one branch verified itself, the other by the verified entry after it
        other = _after(BOOT, "intent", inputs = {})
        later = _after(other, "completion")
        with pytest.raises(Refused, match = "forks"):
            _read(True, _state(BOOT), [BOOT, _attested(INTENT), other, _attested(later)])


    @pytest.mark.parametrize("entries", [[], [INTENT], [_attested(INTENT), _attested(COMPLETION)]])
    def test_an_anchor_ending_before_the_head_is_refused(self, entries):
        with pytest.raises(Refused, match = "ends before the state's head"):
            _read(True, _state(BOOT), entries)


    def test_enrolled_with_no_head_is_refused(self):
        with pytest.raises(Refused, match = "records no head"):
            _read(True, _state(None), [_attested(BOOT)])


    @pytest.mark.parametrize("changed, match", [
        ({"environment": "prod"}, "another environment"),
        ({"v": 2}, "version 1"),
        ({"v": True}, "version 1"),
        ({"kind": "unknown"}, "no kind"),
        ({"kind": "bootstrap"}, "predecessor is set"),
        ({"predecessor": tr.entry_digest(BOOT).upper()}, None),
    ])
    def test_an_attested_entry_after_the_head_held_to_its_frozen_fields(self, changed, match):
        if match is None:
            # a predecessor written otherwise than the head's digest links to nothing and is set aside
            envelope, account, _ = _read(True, _state(BOOT), [BOOT, _attested(dict(INTENT, **changed))])
            assert envelope is not None and "0 set aside" in account
            return
        entry = dict(INTENT, **changed)
        with pytest.raises(Refused, match = match):
            _read(True, _state(BOOT), [BOOT, _attested(entry)])


    def test_the_states_head_held_to_its_frozen_fields(self):
        head = dict(BOOT, kind = "intent")
        with pytest.raises(Refused, match = "predecessor is missing"):
            _read(True, _state(head), [head])


    def test_a_number_in_the_head_that_is_no_whole_number_is_refused(self):
        head = dict(BOOT, v = Decimal("1.0"))
        with pytest.raises(Refused, match = "whole number"):
            _read(True, _state(head), [BOOT])

# ======================================================================================================================
# The newest trusted entry's commitments and the envelope's fields
# ======================================================================================================================

class TestTheHeldValues:
    """
    The scratch connection and the seal key held to the newest trusted entry, before any plan or write.
    """
    @pytest.mark.parametrize("name", tr.HELD_NAMES)
    def test_another_value_is_found_and_no_envelope_written(self, name):
        held = dict(HELD, **{name: b"another value"})
        envelope, _account, found = _read(True, _state(BOOT), [BOOT], held = held)
        assert envelope is None and found == [f"the {name} is not the one the newest trusted entry commits"]


    @pytest.mark.parametrize("name", tr.HELD_NAMES)
    def test_a_value_not_given_is_found(self, name):
        held = dict(HELD, **{name: b""})
        envelope, _account, found = _read(True, _state(BOOT), [BOOT], held = held)
        assert envelope is None and found == [f"the {name} is not given, so it cannot be held to the anchor"]


    def test_the_newest_trusted_entrys_commitments_are_the_ones_held(self):
        moved  = {"salt": "4" * 64, "commitment": tr.slot_commitment("4" * 64, b"a new seal key")}
        intent = _after(BOOT, "intent", seal_key = moved)
        _, _, found = _read(True, _state(BOOT), [BOOT, _attested(intent)])
        assert found == ["the seal_key is not the one the newest trusted entry commits"]
        _, _, found = _read(
            True,
            _state(BOOT),
            [BOOT, _attested(intent)],
            held = dict(HELD, seal_key = b"a new seal key"),
        )
        assert found == []


    @pytest.mark.parametrize("name", tr.HELD_NAMES)
    def test_an_entry_committing_none_is_refused(self, name):
        head = {key: value for key, value in BOOT.items() if key != name}
        with pytest.raises(Refused, match = name):
            _read(True, _state(head), [head])


    @pytest.mark.parametrize("field, value, match", [
        ("slots", {"EXAMPLE_SESSION_SECRET": {"C": BOOT["seal_key"]}}, "slot A or B"),
        ("slots", {"EXAMPLE_SESSION_SECRET": {}}, "slot A or B"),
        ("slots", {"EXAMPLE_SESSION_SECRET": {"A": {"salt": "0" * 64}}}, "salt and a commitment"),
        ("slots", {"not a name": {"A": BOOT["seal_key"]}}, "no input's name"),
        ("slots", None, "no JSON object"),
        ("inputs", {"EXAMPLE_INPUT": {"present": True}}, "neither absent nor present"),
        ("inputs", {"EXAMPLE_INPUT": {"present": 0}}, "neither absent nor present"),
        ("inputs", {"EXAMPLE_INPUT": {"present": False, "hash": "3" * 64}}, "neither absent nor present"),
        ("inputs", {"EXAMPLE_INPUT": {"present": True, "hash": "XYZ"}}, "hash"),
        ("inputs", None, "no JSON object"),
    ])
    def test_the_newest_trusted_entrys_fields_are_held_to_their_frozen_shape(self, field, value, match):
        head = dict(BOOT, **{field: value})
        with pytest.raises(Refused, match = match):
            _read(True, _state(head), [head])


    @pytest.mark.parametrize("pointer, match", [
        ({"EXAMPLE_SESSION_SECRET": {"active": "C", "accepted": None, "phase": 0}}, "not A or B"),
        ({"EXAMPLE_SESSION_SECRET": {"active": "A", "accepted": "A", "phase": 0}}, "accepts its active slot"),
        ({"EXAMPLE_SESSION_SECRET": {"active": "A", "accepted": None, "phase": -1}}, "whole number phase"),
        ({"EXAMPLE_SESSION_SECRET": {"active": "A", "accepted": None, "phase": True}}, "whole number phase"),
        ({"EXAMPLE_SESSION_SECRET": {"active": "A", "accepted": None}}, "active, accepted and phase alone"),
        (None, "no JSON object"),
    ])
    def test_applieds_pointer_is_held_to_its_frozen_shape(self, pointer, match):
        head = dict(BOOT, resources = pointer)
        with pytest.raises(Refused, match = match):
            _read(True, _state(head), [head])

# ======================================================================================================================
# Contract 1 beside a generation
# ======================================================================================================================

class TestContractOne:
    """
    A release declaring contract 1 runs only while nothing shows a generation, and is handed no envelope.
    """
    @pytest.mark.parametrize("entries", [[], [BOOT, _attested(INTENT, ref = "refs/pull/1/merge")]])
    def test_no_generation_runs_as_before(self, entries):
        envelope, account, found = _read(False, _state(None), entries, contract = 1)
        assert envelope is None and found == [] and "contract 1 runs as before" in account


    @pytest.mark.parametrize("enrolled, state, entries", [
        (True, _state(None), []),
        (False, _state(BOOT), []),
        (False, _state(None), [_attested(BOOT)]),
        (False, _state(_after(BOOT, "retirement")), []),
    ])
    def test_any_generation_refuses_it(self, enrolled, state, entries):
        with pytest.raises(Refused, match = "contract 1"):
            _read(enrolled, state, entries, contract = 1)


    @pytest.mark.parametrize("contract", [0, 3])
    def test_a_contract_the_check_does_not_read_is_refused(self, contract):
        with pytest.raises(Refused, match = "none the anchor's check reads"):
            _read(False, _state(None), [], contract = contract)


    def test_an_environment_no_run_names_is_refused(self):
        with pytest.raises(Refused, match = "not one a run names"):
            tr.anchor_snapshot("staging", False, 2, _state(None), [], _verifies, HELD)

# ======================================================================================================================
# The subcommands
# ======================================================================================================================

def _records(path: Path, entries: list[dict]) -> Path:
    path.write_text(
        "".join(json.dumps({"id": index, "entry": entry}) + "\n" for index, entry in enumerate(entries)),
        encoding = "utf-8",
    )
    return path


class TestTheEnrollmentCommand:
    """
    The check before any connection, its output naming whether the environment is enrolled, the credential never
    printed.
    """
    def _run(self, tmp_path, monkeypatch, capsys, switch: str, credential: str, entries: list[dict]):
        output = tmp_path / "output"
        monkeypatch.setenv("GITHUB_OUTPUT", str(output))
        monkeypatch.setenv("ROTATION_SWITCH", switch)
        monkeypatch.setenv("PG_CONN_STR", credential)
        records = _records(tmp_path / "records.jsonl", entries)
        code    = tr.main(["enrollment", "--switch-env", "ROTATION_SWITCH", "--records", str(records)])
        printed = capsys.readouterr().out
        assert credential not in printed
        return code, output.read_text(encoding = "utf-8") if output.exists() else "", printed


    def test_an_unset_switch_is_not_enrolled(self, tmp_path, monkeypatch, capsys):
        code, output, _ = self._run(tmp_path, monkeypatch, capsys, "", ENROLL["credential"], [])
        assert code == 0 and output == "enrolled=false\n"


    def test_the_bound_credential_with_an_entry_is_enrolled(self, tmp_path, monkeypatch, capsys):
        code, output, _ = self._run(tmp_path, monkeypatch, capsys, ENROLL["switch"], ENROLL["credential"], [BOOT])
        assert code == 0 and output == "enrolled=true\n"


    def test_another_credential_fails(self, tmp_path, monkeypatch, capsys):
        code, output, _ = self._run(tmp_path, monkeypatch, capsys, ENROLL["switch"], "postgres://other", [BOOT])
        assert code == 1 and output == ""


    def test_an_enrolled_environment_with_an_empty_anchor_fails(self, tmp_path, monkeypatch, capsys):
        code, output, printed = self._run(tmp_path, monkeypatch, capsys, ENROLL["switch"], ENROLL["credential"], [])
        assert code == 1 and output == "" and "holds no entry" in printed


    def test_a_switch_holding_no_binding_refuses(self, tmp_path, monkeypatch, capsys):
        code, output, _ = self._run(tmp_path, monkeypatch, capsys, "false", ENROLL["credential"], [BOOT])
        assert code == 2 and output == ""


class TestTheAnchorCommand:
    """
    The check once the state is read, the snapshot written for contract 2 alone, the held values never printed.
    """
    def _run(
        self,
        tmp_path,
        monkeypatch,
        capsys,
        state: dict,
        entries: list[dict],
        *,
        enrolled: str = "true",
        contract: int = 2,
        jwks: dict | None = None,
        held: dict | None = None,
        extra: str = "",
    ):
        monkeypatch.setenv("GITHUB_REPOSITORY", REPOSITORY)
        for name, env in (("scratch", "TF_STATE_RECOVERY_CONN_STR"), ("seal_key", "TF_MANIFEST_KEY")):
            monkeypatch.setenv(env, (held or HELD)[name].decode("utf-8"))
        keys = tmp_path / "jwks.json"
        if jwks is not None:
            keys.write_text(json.dumps(jwks), encoding = "utf-8")
        (tmp_path / "state.json").write_text(json.dumps(state), encoding = "utf-8")
        records = _records(tmp_path / "records.jsonl", entries)
        records.write_text(records.read_text(encoding = "utf-8") + extra, encoding = "utf-8")
        out     = tmp_path / "snapshot.json"
        code    = tr.main([
            "anchor",
            "--records", str(records),
            "--jwks", str(keys),
            "--state", str(tmp_path / "state.json"),
            "--environment", "dev",
            "--enrolled", enrolled,
            "--contract", str(contract),
            "--out", str(out),
        ])
        printed = capsys.readouterr().out
        for value in HELD.values():
            assert value.decode("utf-8") not in printed
        return code, out.read_text(encoding = "ascii") if out.exists() else None, printed


    def test_an_enrolled_read_writes_the_snapshot(self, tmp_path, monkeypatch, capsys):
        code, written, printed = self._run(
            tmp_path,
            monkeypatch,
            capsys,
            _state(BOOT),
            [BOOT, _attested(INTENT)],
            jwks = _jwks(),
        )
        assert code == 0 and tr.entry_digest(INTENT) in printed
        assert json.loads(written)["enrolled"] is True


    def test_first_use_reads_no_published_key(self, tmp_path, monkeypatch, capsys):
        code, written, _ = self._run(tmp_path, monkeypatch, capsys, _state(None), [], enrolled = "false")
        assert code == 0 and written == VECTORS["envelopes"]["first_use"]


    @pytest.mark.parametrize("attestation", ["", "no token", 7])
    def test_an_attestation_shaped_as_no_token_reads_no_published_key(self, tmp_path, monkeypatch, capsys, attestation):
        entries = [dict(BOOT, attestation = attestation)]
        code, written, _ = self._run(tmp_path, monkeypatch, capsys, _state(None), entries, enrolled = "false")
        assert code == 0 and written == VECTORS["envelopes"]["first_use"]


    def test_a_record_nested_past_the_readers_depth_is_passed_over(self, tmp_path, monkeypatch, capsys):
        line = '{"id": 9, "entry": ' + DEEP + "}\n"
        code, written, _ = self._run(tmp_path, monkeypatch, capsys, _state(BOOT), [BOOT], extra = line)
        assert code == 0 and json.loads(written)["enrolled"] is True


    @pytest.mark.parametrize("depth, taken", [(tr.JSON_DEPTH, 1), (tr.JSON_DEPTH + 1, 0)])
    def test_the_readers_depth_is_its_own_alike_on_every_platform(self, tmp_path, depth, taken):
        # a limit of the reader's own, so a Linux runner's larger stack takes no deeper record than a Windows one
        record = '{"id": 1, "n": ' + "[" * (depth - 1) + "]" * (depth - 1) + "}"
        path   = tmp_path / "records.jsonl"
        path.write_text(record + "\n", encoding = "utf-8")
        assert len(tr.anchor_records(str(path))) == taken


    def test_brackets_inside_a_string_are_no_nesting(self):
        assert not tr._too_deep('{"a": "' + "[{" * 200 + '\\"' + "}]" * 200 + '"}')
        assert tr._too_deep("[" * (tr.JSON_DEPTH + 1) + "]" * (tr.JSON_DEPTH + 1))


    def test_the_records_reader_passes_over_what_it_cannot_take(self, tmp_path):
        path = tmp_path / "records.jsonl"
        path.write_text("\n".join([DEEP, "not json", "[1]", '{"id": 1}', ""]), encoding = "utf-8")
        assert tr.anchor_records(str(path)) == [{"id": 1}]
        with pytest.raises(Refused, match = "cannot be read"):
            tr.anchor_records(str(tmp_path / "missing.jsonl"))


    def test_a_held_value_that_differs_fails_with_no_snapshot(self, tmp_path, monkeypatch, capsys):
        code, written, _ = self._run(
            tmp_path,
            monkeypatch,
            capsys,
            _state(BOOT),
            [BOOT],
            held = dict(HELD, scratch = b"postgres://another"),
        )
        assert code == 1 and written is None


    def test_contract_1_writes_nothing(self, tmp_path, monkeypatch, capsys):
        code, written, _ = self._run(tmp_path, monkeypatch, capsys, _state(None), [], enrolled = "false", contract = 1)
        assert code == 0 and written is None


    def test_a_refusal_writes_nothing(self, tmp_path, monkeypatch, capsys):
        code, written, printed = self._run(tmp_path, monkeypatch, capsys, _state(BOOT), [], jwks = _jwks())
        assert code == 2 and written is None and "ends before the state's head" in printed


    def test_entries_to_check_with_no_published_keys_refuse(self, tmp_path, monkeypatch, capsys):
        code, written, _ = self._run(tmp_path, monkeypatch, capsys, _state(BOOT), [BOOT, _attested(INTENT)])
        assert code == 2 and written is None


    def test_no_repository_refuses(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("GITHUB_REPOSITORY", "")
        (tmp_path / "state.json").write_text(json.dumps(_state(None)), encoding = "utf-8")
        code = tr.main([
            "anchor", "--records", str(_records(tmp_path / "r.jsonl", [])), "--jwks", "none", "--state",
            str(tmp_path / "state.json"), "--environment", "dev", "--enrolled", "false", "--contract", "2", "--out",
            str(tmp_path / "out.json"),
        ])
        assert code == 2

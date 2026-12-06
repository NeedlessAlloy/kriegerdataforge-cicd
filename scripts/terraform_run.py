#!/usr/bin/env python3
"""
terraform_run.py, the reusable terraform workflow's generic helpers (terraform in Actions, design 5.6 and 5.7).

Each subcommand is one check the workflow `terraform-run.yml` makes, environment agnostic, the names of tenants,
secrets and roots staying in the caller's own manifest and scripts (AGENTS.md rule 12).

The release's tag is resolved once by `check_release_commit.py`, the one release check every CD workflow runs, and
its floor held by `at-least` here.

  no-changes  A plan of no changes, no resource change and no output change, the release marker's move to the run's
              own release the one change expected and checked to be the marker alone (Round Table 80, L4), and with
              --snapshot the anchor's root output moving to exactly the output the run's snapshot names (D-119).
  seal        The gate's plan manifest sealed by an HMAC-SHA256 under TF_MANIFEST_KEY over its canonical JSON.
  verify      A deploy's check of that manifest, the seal first, then each field equal to the deploy's own, the plan's
              age within its limit, the Terraform version's syntax and floor, in that order, since every field is
              untrusted until the seal holds (the revision read of version 9).
  at-least    A version at or above a floor, the release against its environment's, the Terraform version against
              the supported floor, and an automatic run's release against the one the state last applied.
  identity    A backend's identity from its connection string, host, port, database and schema, never the role or
              its password, read from a named environment variable so the string never reaches a process's argv.
  differences Each change and each address a refresh found drifted, what validate lists for the owner (D-103).
  record-seal The deployment body that records a proven state, its fields sealed under TF_MANIFEST_KEY (D-103), and
              while an intent is pending the state's frame, what a refresh cannot verify of it (Round Table 131).
  record-check The PROD gate's and deploy's check that the stored state is the newest sealed record's, the newest
              judged alone and never an older one in its place (D-103). With --explain, a rotate apply's state no
              record names admitted by the newest record's frame, and with --certify, the owner's certification let
              through while an intent is pending only where no record names the state (Round Table 131).
  state-digest A pulled state's digest, lineage and serial, the digest the sha256 of the state's canonical JSON, one
              for every pull of one stored state, held by --expect to a digest the owner names (D-107).
  contract    The run contract the release declares in manifest/run_contract.json, read from its checkout before any
              of its scripts runs, refused by name when missing, malformed or not one this workflow supports, nothing
              taken from it but its number (design 5.6, Round Table 92, L12, D-106).
  run-contract The run contract the release declares, 1 or 2, written as the step's output number, the contract 1
              steps or contract 2's run by it, contract 2 additive beside 1 during the bridge (D-119).
  enrollment  The live backend credential held to a set enrollment switch's binding before any connection, and an
              enrolled environment's anchor held to some entry (the terraform rotation's design, 5.7, D-119).
  anchor      The anchor's check once the state is read, each entry's attestation, GitHub's token, checked by its
              signature and claims, the chain taken forward from the state's head, the scratch connection and the
              seal key held to the newest trusted entry, and the snapshot a contract 2 preflight is handed (D-119).
  held-versions The version the state holds at every instance with a write only attribute's version, by address, the
              rotate mode's hold variable, the caller's resolver choosing which it holds (D-119).
  marker      The rotate mode's hold of the state's release marker, exactly vX.Y.Z, to the release its caller
              resolved, a moved release deferring the run to the next (Round Table 126).
  rotate-check The rotation's checker, a rotate step's plan held to its step, every drift refused but a phase's own
              transition landed, a phase's apply making exactly the pending intent's transitions not yet applied and
              nothing else (Round Tables 129 and 131).
  rotate-marker The marker a rotate apply posts before it writes, its run and the state it starts from, sealed, so a
              later run stopped on a state no record names shows the owner the run that wrote it (Round Table 131).
  rotate-runs The rotate applies that may have written a state no record names, the runs to look up first, then each
              with its link and how GitHub says its apply and its record ended, for the owner's sign off.
  rotate-proved The rotate step's postcondition, the state after its apply holding exactly the output its snapshot
              named, before the step returns what it proved (Round Table 131, L5).
  rotate-summary What a rotate step's failed apply leaves to do, each create the state lacks named with the public
              attributes its fact after names, never a sensitive or write only value (Round Table 131, L15).

Prints names, addresses and digests alone, never a secret. Exit 0 when the check passes, 1 when it finds anything,
2 on a refusal, an input it will not read.

Requirements: standard library only (no pip install).
"""

from __future__ import annotations

# standard imports
import argparse
import base64
import functools
import hashlib
import hmac
import json
import os
import re
import stat
import sys
import urllib.parse
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

# ======================================================================================================================
# Configuration
# ======================================================================================================================

# a release version and a Terraform version, three numbers, no leading zero, nothing else
VERSION: re.Pattern[str] = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")

# a backend schema's name, a Postgres identifier the backend block commits
SCHEMA: re.Pattern[str] = re.compile(r"[a-z_][a-z0-9_]{0,62}")

# a sha256 as the helper prints one, 64 lower case hex digits
SHA256: re.Pattern[str] = re.compile(r"[0-9a-f]{64}")

# a full commit as git names one, 40 lower case hex digits, the form the caller resolves and an intent binds
COMMIT_SHA: re.Pattern[str] = re.compile(r"[0-9a-f]{40}")

# the manifest's schema, and how long a gate's plan stays good unless the owner sets another limit
MANIFEST_SCHEMA:       int = 2
DEFAULT_MAX_AGE_HOURS: int = 72

# the fields a deploy compares with its own, each equal or the deploy stops
COMPARED_FIELDS: tuple[str, ...] = (
    "gate_run_id",
    "gate_run_attempt",
    "environment",
    "backend_identity",
    "commit",
    "plan_sha256",
    "lock_sha256",
    "secret_hashes",
    "anchor_head",
)

# the resource actions a plan of no changes allows, a no-op and a data source's read
QUIET_ACTIONS: tuple[list[str], ...] = (["no-op"], ["read"])

# the release marker's output (D-018 in the terraform repo)
RELEASE_OUTPUT: str = "release"

# the proof record, a type of its own beside the gate's claim, and the three ways one is made (design version 14),
# schema 2 binding the state's canonical digest, where schema 1 bound the pulled bytes' sha256 (D-107)
RECORD_SCHEMA: int             = 2
RECORD_TYPE:   str             = "terraform_proof_record"
RECORD_KINDS:  tuple[str, ...] = ("complete", "partial", "certified")

# the deepest nesting of objects and arrays the anchor's readers take, far past any entry, record or token part, so a
# deeper one is refused alike on every platform rather than by the interpreter's stack, which Python 3.14 sizes by the
# machine's own, a Linux runner's eight times a Windows one's
JSON_DEPTH: int = 64

# the marker a rotate apply posts before it writes, naming its run, so a later run stopped on a state no record names
# shows the owner which run wrote it and how its steps ended (Round Table 131, the owner's "Start, with the marker
# (Recommended)" of 2026-12-06)
MARKER_TYPE:   str = "terraform_rotate_apply"
MARKER_SCHEMA: int = 1

# the run contract, where a release declares it, the contracts this workflow runs, and the most a declaration holds,
# contract 1 being the interface as merged, each release script's call in every mode, the files read by fixed names
# and the exit handling, frozen by scripts/tests/fixtures/terraform_run/contract_1.json (D-106)
CONTRACT_FILE:       str             = "manifest/run_contract.json"
SUPPORTED_CONTRACTS: tuple[int, ...] = (1,)
CONTRACT_MAX_BYTES:  int             = 4096
CONTRACT_SHAPE:      str             = "one JSON object holding one key, contract, a whole number"

# the contracts run-contract reads, contract 2 additive beside 1 during the bridge, the contract command kept to
# contract 1 alone so a workflow from before contract 2, which fetches this helper from main, never takes a 2 (D-119)
RUN_CONTRACTS: tuple[int, ...] = (1, 2)

# the names contract 2 adds to contract 1 (the terraform rotation's design, 5.3 and 5.9), the snapshot envelope every
# contract 2 preflight is handed, the hold's two variables in the rotate mode alone, and the file the preflight writes
# and the plan proof reads so each member of a composite is searched for alone, under the run's temporary folder,
# frozen with the design's 5.15 vectors by scripts/tests/fixtures/terraform_run/rotation_vectors.json (D-119)
SNAPSHOT_ENV:      str             = "TF_ROTATION_SNAPSHOT"
HELD_VERSIONS_ENV: str             = "TF_ROTATION_HELD_VERSIONS"
HOLD_KIND_ENV:     str             = "TF_ROTATION_HOLD_KIND"
HOLD_KINDS:        tuple[str, ...] = ("decision", "intent")
SEARCH_ARGUMENT:   str             = "--search"
SEARCH_FILE:       str             = "tf-search.json"

# a write only attribute's version, Terraform's own naming, the one attribute of a resource instance whose version the
# hold reads from the state, the provider and the address never named here (the design's 5.9), and what a repair's
# candidate keeps at each such address beside its version, its identity and its targets (the design's 5.7, Repair)
WO_VERSION_SUFFIX: str             = "_wo_version"
HELD_ATTRIBUTES:   tuple[str, ...] = ("id", "target")

# the rotation's literal forms (the design's 5.15), each version 1, the environments a run names, the fingerprint's
# and the setter commitment's fixed prefixes, and the one field an entry's digest leaves out
ROTATION_V:          int             = 1
ROTATION_ENVS:       tuple[str, ...] = ("dev", "prod")
FINGERPRINT_PREFIX:  bytes           = b"kdf-session-secret"
FINGERPRINT_LENGTH:  int             = 16
SETTER_PREFIX:       str             = "kdf-set-v1"
ENTRY_UNSIGNED_SKIP: str             = "attestation"

# the anchor (the design's 5.7 and 6), deployment records in the caller's repository under an environment of this
# prefix, each entry in its payload under one key, the kinds an entry is, the two slots, and the root output in which
# every apply records the head, each entry's fields the reader takes frozen in rotation_vectors.json (D-119)
ANCHOR_ENV_PREFIX: str             = "rotation-anchor-"
ANCHOR_PAYLOAD:    str             = "rotation_anchor_entry"
ANCHOR_OUTPUT:     str             = "rotation_anchor_head"
ENTRY_KINDS:       tuple[str, ...] = (
    "bootstrap",
    "intent",
    "completion",
    "named-inputs",
    "recovery",
    "retirement",
    "commitment",
    "proof",
)
SLOT_NAMES:        tuple[str, ...] = ("A", "B")
HELD_NAMES:        tuple[str, ...] = ("scratch", "seal_key")

# the two entries the driver appends after an intent and the state never records, a minted slot's commitment and the
# time a phase's completion was proved, each naming the intent it serves, the proof's time UTC to the whole second
# (the design's 5.6, job graph steps 5 and 9, the owner's answer of 2026-12-04)
TAIL_KINDS: tuple[str, ...] = ("commitment", "proof")
UTC_SECOND: re.Pattern[str] = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")

# the rotate mode's steps, each one plan and one apply under the group, and the entries a recorded decision names, a
# phase's completion, a named input's accepted binding and a retirement (the design's 5.6, step 3d-3)
ROTATE_STEPS:   tuple[str, ...] = ("checkpoint", "apply", "confirm", "record")
DECISION_KINDS: tuple[str, ...] = ("completion", "named-inputs", "retirement")

# the one action a fact's transition plans, by its presence before and after, so a replace is never one, and the
# provider's source a state names inside provider["..."], which a plan names bare (Round Table 129, L11 and L14)
TRANSITION_ACTIONS: dict[tuple[bool, bool], list[str]] = {
    (False, True): ["create"],
    (True, False): ["delete"],
    (True, True): ["update"],
}
PROVIDER_SOURCE:    re.Pattern[str]                    = re.compile(r'provider\["([^"]+)"\]$')

# what a scratch recovery's preliminary job hands the scratch job, each a job output read as HEAD_<NAME>, every one
# public (the design's 5.7, Round Table 124)
RECOVERY_OUTPUTS: tuple[str, ...] = ("attempt", "contract", "enrolled", "commitments", "envelope", "live_head")

# a reservation, a deployment in the run's own environment beside the claims under a key of its own, never the claim's,
# written by a gate and by a rotation, live only by what GitHub keeps, the run it names and its attempt, a gate's
# claim and its age, nothing in it trusted for that (the design's 5.9, Round Table 125, the owner's choice of
# 2026-12-04)
RESERVATION_KEY:   str             = "terraform_reservation"
CLAIM_KEY:         str             = "terraform_gate_run"
RESERVATION_KINDS: tuple[str, ...] = ("gate", "rotation")
RESERVATION_HOURS: int             = DEFAULT_MAX_AGE_HOURS
RUN_ID:            re.Pattern[str] = re.compile(r"[0-9]{1,20}")

# the one workflow and branch a rotation's run is, so a record naming any other run holds no writer back (Codex's
# read of 09cd732, finding 4)
ROTATION_RUN_PATH:   str = ".github/workflows/rotate.yml"
ROTATION_RUN_BRANCH: str = "main"

# an input's or a secret's name in an entry, and base64url as a signed token writes it, without padding
ENTRY_NAME: re.Pattern[str] = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
B64URL:     re.Pattern[str] = re.compile(r"[A-Za-z0-9_-]*")

# the enrollment switch's text, its version, a salt and the sha256 of the salt's 64 hex characters followed by the
# live backend credential's exact bytes, the slot commitment's form, frozen for the bootstrap and terraform's setter
ENROLLMENT_V: str             = "v1"
ENROLLMENT:   re.Pattern[str] = re.compile(r"v1:([0-9a-f]{64}):([0-9a-f]{64})")

# an entry's attestation, GitHub's OIDC token for the anchor job of cicd's terraform-rotate.yml on main as the caller's
# rotate.yml on main calls it, its audience the entry's digest, its signature checked against a key GitHub publishes,
# and exp and nbf deliberately never read (the design's 5.7, step 1's probes G4 and L1)
OIDC_ISSUER:         str             = "https://token.actions.githubusercontent.com"
ANCHOR_WORKFLOW:     str             = ".github/workflows/rotate.yml@refs/heads/main"
ANCHOR_JOB_WORKFLOW: str             = (
    "NeedlessAlloy/kriegerdataforge-cicd/.github/workflows/terraform-rotate.yml@refs/heads/main"
)
ANCHOR_REF:          str             = "refs/heads/main"
ANCHOR_EVENTS:       tuple[str, ...] = ("schedule", "workflow_dispatch")
RSA_MIN_BITS:        int             = 2048

# the DigestInfo of SHA-256, the bytes an RS256 signature's encoding holds before the digest (RFC 8017, 9.2, note 1)
SHA256_DIGEST_INFO: bytes = bytes.fromhex("3031300d060960864801650304020105000420")

# the cause a deploy names when the gate run's attempt is not the one its plan sealed (the design's 5.7, D-106), when
# the state's recorded head moved since the gate planned, and when the gate's manifest is of an older schema
RERUN_CAUSE:  str = (
    ", the gate run was rerun after its plan was sealed, and a gate is never rerun, so dispatch a new one"
)
HEAD_CAUSE:   str = ", the state's recorded head moved since the gate planned from it, so dispatch a new gate"
SCHEMA_CAUSE: str = ", a gate sealed before this workflow's change, so dispatch a new gate"

# the cause of each compared field's own finding, every other field's empty
FIELD_CAUSES: dict[str, str] = {"gate_run_attempt": RERUN_CAUSE, "anchor_head": HEAD_CAUSE}


class Refused(ValueError):
    """
    An input this script will not read, its message naming no secret.
    """

# ======================================================================================================================
# Versions
# ======================================================================================================================

def version_tuple(version: str) -> tuple[int, int, int]:
    """
    A version's three numbers, refused unless it is exactly X.Y.Z.

    Args:
        version: The version, without a v

    Returns:
        The three numbers, comparable in order

    Raises:
        Refused: When it is not X.Y.Z
    """
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise Refused(f"{version!r} is no version of the form X.Y.Z")
    major, minor, patch = (int(part) for part in version.split("."))
    return major, minor, patch

# ======================================================================================================================
# A plan of no changes
# ======================================================================================================================

def _same_json(value: object, expected: dict) -> bool:
    """
    Whether a value a plan shows is exactly the expected object, compared as canonical JSON so true is never 1.

    Args:
        value: The value the plan shows
        expected: The object it must be

    Returns:
        True when the two are the same JSON
    """
    return isinstance(value, dict) and canonical(value) == canonical(expected)


def no_change_findings(plan: dict, release: str, anchor: dict | None = None) -> list[str]:
    """
    Every change a plan holds beyond the release marker's move to the run's own release, and beyond the anchor's root
    output moving to exactly the output the run's snapshot names, the one change of a recorded head (the terraform
    rotation's design, 5.6 and 5.15).

    Args:
        plan: The plan as `terraform show -json` writes it
        release: The run's release, the tag's name, e.g. v0.11.0
        anchor: The snapshot envelope's output, the root output this run's apply writes, None when it hands none

    Returns:
        One finding per change, by address or output name, empty for a plan of no changes
    """
    found: list[str] = []
    if plan.get("errored"):
        found.append("the plan is marked errored")
    for change in plan.get("resource_changes") or []:
        actions = (change.get("change") or {}).get("actions")
        if actions not in QUIET_ACTIONS:
            found.append(f"{change.get('address')} plans {actions}")
    for name, change in sorted((plan.get("output_changes") or {}).items()):
        actions = change.get("actions")
        if actions == ["no-op"]:
            continue
        if name == RELEASE_OUTPUT and actions in (["update"], ["create"]) and change.get("after") == release:
            continue
        if (
            name == ANCHOR_OUTPUT
            and anchor is not None
            and actions in (["update"], ["create"])
            and _same_json(change.get("after"), anchor)
        ):
            continue
        if name == ANCHOR_OUTPUT:
            found.append(f"output {name} plans {actions}, and may move only to the output the run's snapshot names")
        else:
            found.append(f"output {name} plans {actions}, only {RELEASE_OUTPUT} may move, and only to {release}")
    return found


def snapshot_output(path: str | None) -> dict | None:
    """
    The root output a run's snapshot names, read from the file the anchor's check wrote, None when it wrote none,
    contract 1 and a recovery's plan among them.

    Args:
        path: The snapshot file, or None

    Returns:
        The envelope's output, None when there is no file or it names none

    Raises:
        Refused: When the file is no envelope
    """
    if path is None or not Path(path).is_file():
        return None
    envelope = _read_json(path)
    if not isinstance(envelope, dict) or "output" not in envelope:
        raise Refused("the snapshot is no envelope holding an output")
    output = envelope["output"]
    if output is not None and not isinstance(output, dict):
        raise Refused("the snapshot's output is neither none nor an object")
    return output


def differences(plan: dict, release: str, anchor: dict | None = None) -> list[str]:
    """
    What validate lists for the owner, every change beyond the release marker's move and the anchor output's move to
    the snapshot's, and every address a refresh found drifted from the stored state, which a no-op change hides and a
    certify would record (D-103).

    Args:
        plan: The plan as `terraform show -json` writes it
        release: The run's release, the tag's name
        anchor: The snapshot envelope's output, None when the run hands none

    Returns:
        One line per change or drifted address, names alone
    """
    found = no_change_findings(plan, release, anchor)
    for drift in plan.get("resource_drift") or []:
        actions = (drift.get("change") or {}).get("actions")
        found.append(f"{drift.get('address')} drifted from the stored state, {actions}")
    return found

# ======================================================================================================================
# The sealed plan manifest
# ======================================================================================================================

def canonical(fields: dict) -> bytes:
    """
    The manifest's fields as the bytes the seal is taken over, sorted keys, no spaces, ASCII.

    Args:
        fields: The manifest's fields

    Returns:
        The canonical JSON's bytes
    """
    return json.dumps(fields, sort_keys = True, separators = (",", ":"), ensure_ascii = True).encode("ascii")


def _mac(fields: dict, key: str) -> str:
    """
    The HMAC-SHA256 of the fields' canonical bytes under the key.

    Args:
        fields: The manifest's fields
        key: TF_MANIFEST_KEY

    Returns:
        The digest in hex

    Raises:
        Refused: When the key is empty
    """
    if not key:
        raise Refused("the manifest key is empty")
    return hmac.new(key.encode("utf-8"), canonical(fields), hashlib.sha256).hexdigest()


def seal(fields: dict, key: str) -> dict:
    """
    Seal the gate's plan manifest.

    Args:
        fields: The manifest's fields, no secret among them, each secret's keyed hash alone
        key: TF_MANIFEST_KEY

    Returns:
        ``{"fields": fields, "seal": hex}``

    Raises:
        Refused: When the key is empty
    """
    return {"fields": fields, "seal": _mac(fields, key)}


def _parse_time(value: object) -> datetime | None:
    """
    A UTC time written as YYYY-MM-DDTHH:MM:SSZ.

    Args:
        value: The written time

    Returns:
        The time, or None when it is not written so
    """
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo = timezone.utc)
    except ValueError:
        return None


def _opened(manifest: object, key: str) -> tuple[dict, list[str]]:
    """
    The manifest's fields once its seal holds, the one check every other check of a manifest waits on.

    Args:
        manifest: The manifest the gate uploaded
        key: TF_MANIFEST_KEY

    Returns:
        The fields and no finding, or no fields and the one finding that stops every other check
    """
    fields = manifest.get("fields") if isinstance(manifest, dict) else None
    given  = manifest.get("seal") if isinstance(manifest, dict) else None
    if not isinstance(fields, dict) or not isinstance(given, str) or not given:
        return {}, ["the manifest holds no fields or no seal"]
    if not hmac.compare_digest(_mac(fields, key), given):
        return {}, ["the manifest's seal does not hold"]
    return fields, []


def _schema_findings(fields: dict) -> list[str]:
    """
    The sealed manifest's schema.

    Args:
        fields: The fields of a manifest whose seal holds

    Returns:
        The finding when the schema is not this workflow's, else none
    """
    if fields.get("schema") != MANIFEST_SCHEMA:
        return [f"the manifest's schema is {fields.get('schema')!r}, not {MANIFEST_SCHEMA}{SCHEMA_CAUSE}"]
    return []


def _floor_findings(fields: dict, floor: str) -> list[str]:
    """
    The sealed manifest's Terraform version against the supported floor.

    Args:
        fields: The fields of a manifest whose seal holds
        floor: The supported Terraform floor, X.Y.Z

    Returns:
        The finding when the version is below the floor or is no version, else none
    """
    version = fields.get("terraform_version")
    try:
        if version_tuple(version) < version_tuple(floor):
            return [f"the manifest's Terraform {version} is below the floor {floor}"]
    except Refused:
        return ["the manifest's terraform_version is no version of the form X.Y.Z"]
    return []


def verify(
    manifest: dict,
    key: str,
    expected: dict,
    now: datetime,
    *,
    floor: str,
    max_age_hours: int = DEFAULT_MAX_AGE_HOURS,
) -> list[str]:
    """
    A deploy's check of the gate's manifest, the seal first and nothing else judged when it fails.

    Args:
        manifest: The manifest the gate uploaded
        key: TF_MANIFEST_KEY
        expected: The deploy's own value of each compared field
        now: The deploy's time
        floor: The supported Terraform floor, X.Y.Z
        max_age_hours: How old a gate's plan may be

    Returns:
        One finding per failed check, empty when the manifest may be applied
    """
    fields, refused = _opened(manifest, key)
    if refused:
        return refused
    found = _schema_findings(fields)
    for name in COMPARED_FIELDS:
        if fields.get(name) != expected.get(name):
            found.append(f"the manifest's {name} is not the deploy's own{FIELD_CAUSES.get(name, '')}")
    created = _parse_time(fields.get("created_at"))
    if created is None:
        found.append("the manifest's created_at is no time")
    elif created > now:
        found.append("the manifest was created after the deploy's own time")
    elif (now - created).total_seconds() > max_age_hours * 3600:
        found.append(f"the gate's plan is older than {max_age_hours} hours, a new gate is needed")
    found.extend(_floor_findings(fields, floor))
    return found


def seal_findings(manifest: dict, key: str, *, floor: str) -> list[str]:
    """
    What a deploy under run contract 2 reads of the gate's manifest before its Terraform is installed, since its full
    check waits for the secret hashes the preflight makes once the state is read. The seal first and nothing else
    judged when it fails, then the schema and the floor, so the Terraform installed is the version the gate sealed.
    The full check, ``verify``, runs after the preflight all the same (the deploy mode's order, D-119).

    Args:
        manifest: The manifest the gate uploaded
        key: TF_MANIFEST_KEY
        floor: The supported Terraform floor, X.Y.Z

    Returns:
        One finding per failed check, empty when the manifest's Terraform may be installed
    """
    fields, refused = _opened(manifest, key)
    if refused:
        return refused
    return _schema_findings(fields) + _floor_findings(fields, floor)


def verified_terraform_version(manifest: dict) -> str:
    """
    The Terraform version a verified manifest names, the one the deploy installs and reads back.

    Args:
        manifest: A manifest ``verify`` passed

    Returns:
        The version, X.Y.Z
    """
    version = manifest["fields"]["terraform_version"]
    version_tuple(version)
    return version

# ======================================================================================================================
# A state's digest (D-107)
# ======================================================================================================================

def _unique_members(pairs: list[tuple[str, object]]) -> dict:
    """
    A JSON object's members, refused when one key comes twice, since two readers of it may keep different values.

    Args:
        pairs: The members in the order written

    Returns:
        The object

    Raises:
        Refused: When a key comes twice, the key never named
    """
    members: dict = {}
    for name, value in pairs:
        if name in members:
            raise Refused("holds one key twice in an object")
        members[name] = value
    return members


def _no_constant(name: str) -> None:
    """
    Refuse NaN and the infinities, which Python's reader takes and JSON has no number for.

    Args:
        name: The constant read

    Raises:
        Refused: Always, the constant never named
    """
    raise Refused("holds NaN or an infinity, which is no JSON number")


def _state_json(value: object) -> str:
    """
    A state or a part of one as canonical JSON, every object's keys sorted, no spaces and ASCII alone, each fraction
    written with the digits it was read with, since a binary float would round the last ones of a long fraction and
    Terraform's numbers are exact (Codex's review of 6e74666). For a part with no fraction it writes what `canonical`
    writes.

    Args:
        value: A JSON value as `_state_of` reads it, each fraction a Decimal

    Returns:
        The canonical JSON
    """
    if isinstance(value, dict):
        return "{" + ",".join(f"{json.dumps(name)}:{_state_json(value[name])}" for name in sorted(value)) + "}"
    if isinstance(value, list):
        return "[" + ",".join(_state_json(item) for item in value) + "]"
    if isinstance(value, Decimal):
        return str(value)
    return json.dumps(value, ensure_ascii = True)


def _checks_in_order(state: dict) -> dict:
    """
    A state with its check results and each result's objects in order, each list sorted by its entries' own canonical
    JSON, the two lists Terraform writes in Go's map order, which differs from one write to the next. Every other list
    stays as Terraform wrote it.

    Args:
        state: A pulled state

    Returns:
        The same state, its check results in order
    """
    results = state.get("check_results")
    if not isinstance(results, list):
        return state
    ordered: list = []
    for result in results:
        if isinstance(result, dict) and isinstance(result.get("objects"), list):
            result = {**result, "objects": sorted(result["objects"], key = _state_json)}
        ordered.append(result)
    return {**state, "check_results": sorted(ordered, key = _state_json)}


def state_digest(data: bytes) -> str:
    """
    A pulled state's digest, the sha256 of its canonical JSON, the same for every pull of one stored state.

    `terraform state pull` writes the stored state anew, its check results in Go's map order, so two pulls of one
    stored state can differ in their bytes. The canonical JSON puts the check results and each result's objects in
    order, sorts every object's keys, writes each fraction with its digits as read, and writes no spaces and ASCII
    alone, so the digest names the state and not one writing of it. Any other change of the state, an order of another
    list or a fraction's last digit among them, moves it.

    Args:
        data: The bytes `terraform state pull` wrote

    Returns:
        The digest in hex

    Raises:
        Refused: When the bytes are no state, or a key comes twice in one of its objects
    """
    return hashlib.sha256(_state_json(_checks_in_order(_state_of(data, "state"))).encode("ascii")).hexdigest()


def named_digest_findings(data: bytes, named: str) -> list[str]:
    """
    The named validate's check that the pulled state is the one whose digest the owner names.

    Args:
        data: The bytes `terraform state pull` wrote
        named: The digest the dispatch names, untrusted until it is a sha256

    Returns:
        One finding when the state's digest is another, empty when it is the one named

    Raises:
        Refused: When the named value is no sha256, before anything prints it, or the bytes are no state
    """
    if not SHA256.fullmatch(named or ""):
        raise Refused("the digest named is no sha256, 64 lower case hex digits")
    digest = state_digest(data)
    if digest != named:
        return [f"the pulled state is {digest}, not the {named} named, nothing is recorded"]
    return []

# ======================================================================================================================
# The proof record (design version 14, 5.6 item 6, the revision reads' H1 and H)
# ======================================================================================================================

def record_fields(
    state_data: bytes,
    *,
    repository: str,
    environment: str,
    backend_identity: str,
    release: str,
    commit: str,
    kind: str,
    run_id: str,
    run_attempt: str,
    now: datetime,
) -> dict:
    """
    The fields of a record that a state passed its proof, bound to where and by which run, names and digests alone.

    Args:
        state_data: The bytes `terraform state pull` wrote of the proven state
        repository: The caller's repository, owner/name
        environment: dev or prod
        backend_identity: The backend's identity the run held
        release: The release applied or validated, its tag
        commit: The commit the release resolved to
        kind: complete, partial or certified, which of the three ways made it
        run_id: The run that proved it
        run_attempt: Its attempt
        now: The record's time

    Returns:
        The fields to seal

    Raises:
        Refused: When the kind is unknown or the bytes are no state
    """
    if kind not in RECORD_KINDS:
        raise Refused(f"{kind!r} is no record kind, {', '.join(RECORD_KINDS)}")
    state  = _state_of(state_data, "state")
    frame  = frame_digest(state)
    fields = {
        "schema": RECORD_SCHEMA,
        "type": RECORD_TYPE,
        "repository": repository,
        "environment": environment,
        "backend_identity": backend_identity,
        "state_sha256": state_digest(state_data),
        "lineage": state["lineage"],
        "serial": state["serial"],
        "release": release,
        "commit": commit,
        "kind": kind,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    # while an intent is pending the record also seals the state's frame, so a later state no record names is
    # explained by it or sent to the owner, and once the state records a head, the state outside its serial and the
    # anchor's output, so a checkpoint's or a confirmation's lost record is explained too (Round Table 131, L2 and L16,
    # the owner's "Add a second digest (Recommended)" of 2026-12-06)
    if frame is not None:
        fields["frame_sha256"] = frame
    rest = rest_digest(state)
    if rest is not None:
        fields["rest_sha256"] = rest
    return fields


def rest_digest(state: dict) -> str | None:
    """
    The digest of a state outside what a checkpoint or a confirmation moves, the sha256 of its canonical JSON with the
    serial, the anchor's root output and the check results left out, so a state whose lost record follows one of
    those two applies is told from the record before it (the owner's "Add a second digest (Recommended)" of
    2026-12-06, the blind read of Round Table 131).

    Args:
        state: A pulled state

    Returns:
        The digest in hex, None where the state records no head
    """
    if anchor_output(state) is None:
        return None
    outputs = state.get("outputs") if isinstance(state.get("outputs"), dict) else {}
    rest    = {name: value for name, value in state.items() if name not in ("serial", "outputs", "check_results")}
    rest["outputs"] = {name: value for name, value in outputs.items() if name != ANCHOR_OUTPUT}
    return hashlib.sha256(_state_json(rest).encode("ascii")).hexdigest()


def _secret_fact(pair: dict) -> bool:
    """
    Whether an address's fact names a write only attribute's version on either side, a secret whose bytes no refresh
    reads, by Terraform's own naming of that version and no name of a tenant's.

    Args:
        pair: The intent's fact before and after at the address

    Returns:
        True for a secret's address
    """
    return any(
        isinstance(name, str) and name.endswith(WO_VERSION_SUFFIX)
        for side in ("before", "after")
        if pair[side]["present"]
        for name in pair[side]["attributes"]
    )


def frame_digest(state: dict) -> str | None:
    """
    The digest of a state outside what a refresh can verify of its pending intent's phase, the sha256 of its canonical
    JSON with the serial and the check results left out, since an apply may write those anew, and, at each address the
    phase changes, a plain object's instance left out where the phase creates or deletes it and its fact's named
    attributes left out where it updates it, every write only secret's instance kept whole. A state matching a
    record's frame moved since only where the next plan's refresh reads, and a secret claimed written, created or
    deleted moves the frame and goes to the owner (Round Table 131, L2 and L16, the owner's "Frame, secrets to you
    (Recommended)" of 2026-12-06). A managed resource left with no instance is left out, so a create and its absence
    read alike.

    Args:
        state: A pulled state

    Returns:
        The digest in hex, None where the state's head is no pending intent

    Raises:
        Refused: When the anchor's output or the intent is not as frozen, or an instance's index is no index
    """
    stored = anchor_output(state)
    if stored is None or not stored["pending"]:
        return None
    facts     = intent_fields(stored["head"])["facts"]
    resources = []
    for resource in state.get("resources") or []:
        if not isinstance(resource, dict) or resource.get("mode") != "managed":
            resources.append(resource)
            continue
        module = resource.get("module") or ""
        head   = (f"{module}." if module else "") + f"{resource.get('type')}.{resource.get('name')}"
        kept   = []
        for instance in resource.get("instances") or []:
            current = isinstance(instance, dict) and not instance.get("deposed")
            pair    = facts.get(head + _index_text(instance.get("index_key"))) if current else None
            if pair is None or _secret_fact(pair):
                kept.append(instance)
            elif pair["before"]["present"] == pair["after"]["present"]:
                named    = set(pair["before"]["attributes"]) | set(pair["after"]["attributes"])
                held     = instance.get("attributes") if isinstance(instance.get("attributes"), dict) else {}
                verified = {name: value for name, value in held.items() if name not in named}
                kept.append({**instance, "attributes": verified})
        if kept:
            resources.append({**resource, "instances": kept})
    frame = {name: value for name, value in state.items() if name not in ("serial", "resources", "check_results")}
    frame["resources"] = resources
    return hashlib.sha256(_state_json(frame).encode("ascii")).hexdigest()


def marker_fields(
    state_data: bytes,
    *,
    repository: str,
    environment: str,
    step: str,
    entry: str,
    run_id: str,
    run_attempt: str,
    now: datetime,
) -> dict:
    """
    The fields of the marker a rotate apply posts before it writes, its run and the state it starts from, names and
    digests alone, sealed like a record so a marker no run of this environment wrote is set aside.

    Args:
        state_data: The bytes `terraform state pull` wrote of the state before the apply
        repository: The caller's repository, owner/name
        environment: dev or prod
        step: The rotate step
        entry: The digest of the entry the step acts on
        run_id: The run about to write
        run_attempt: Its attempt
        now: The marker's time

    Returns:
        The fields to seal

    Raises:
        Refused: When the step is none of the rotate mode's, the entry no digest, or the bytes no state
    """
    if step not in ROTATE_STEPS:
        raise Refused(f"the rotate step {step!r} is none of {', '.join(ROTATE_STEPS)}")
    _hex64(entry, "named entry")
    return {
        "schema": MARKER_SCHEMA,
        "type": MARKER_TYPE,
        "repository": repository,
        "environment": environment,
        "step": step,
        "entry": entry,
        "state_sha256": state_digest(state_data),
        "run_id": run_id,
        "run_attempt": run_attempt,
        "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def marker_runs(markers: list, records: list, key: str, *, repository: str, environment: str, own_run: str) -> list:
    """
    The rotate applies that may have written a state no record names, each marker newer than the newest record whose
    seal holds and whose repository and environment are this run's, this run's own left out, oldest first.

    Args:
        markers: Each ``{"id": deployment id, "marker": sealed marker}`` the environment's deployments hold
        records: Each ``{"id": deployment id, "record": sealed record}`` the environment's deployments hold
        key: TF_MANIFEST_KEY
        repository: The caller's repository
        environment: dev or prod
        own_run: This run's id

    Returns:
        Each marker's fields, a run's and the state it started from
    """
    ids    = [item["id"] for item in records if isinstance(item, dict) and type(item.get("id")) is int]
    newest = max(ids, default = -1)
    found  = []
    for item in sorted(
        (item for item in markers if isinstance(item, dict) and type(item.get("id")) is int),
        key = lambda item: item["id"],
    ):
        sealed = item.get("marker")
        fields = sealed.get("fields") if isinstance(sealed, dict) else None
        given  = sealed.get("seal") if isinstance(sealed, dict) else None
        if item["id"] <= newest or not isinstance(fields, dict) or not isinstance(given, str) or not given:
            continue
        if not hmac.compare_digest(_mac(fields, key), given) or fields.get("type") != MARKER_TYPE:
            continue
        if fields.get("repository") != repository or fields.get("environment") != environment:
            continue
        if not isinstance(fields.get("run_id"), str) or not fields["run_id"].isdigit() or fields["run_id"] == own_run:
            continue
        found.append(fields)
    return found


def marker_run_lines(runs: list[dict], jobs: list, repository: str) -> list[str]:
    """
    Each rotate apply that may have written the stored state, for the owner's sign off, its run's link and how its
    apply and its record ended as GitHub keeps them, evidence a holder of the backend's credential alone cannot write
    (Round Table 131, the owner's sign off on a claimed secret).

    Args:
        runs: Each marker's fields, as marker_runs gives them
        jobs: Each ``{"run_id": id, "steps": [{"name", "conclusion"}]}`` read of a run's jobs, or ``{"run_id": id,
            "missing": true}`` for a run GitHub no longer returns
        repository: The caller's repository

    Returns:
        The lines, names, digests and conclusions alone
    """
    if not runs:
        return ["no rotate apply's marker is newer than the newest record, so the run that wrote this state is unknown"]
    lines = []
    for fields in runs:
        run   = fields["run_id"]
        steps = {
            step.get("name"): step.get("conclusion")
            for job in jobs
            if isinstance(job, dict) and str(job.get("run_id")) == run
            for step in job.get("steps") or []
            if isinstance(step, dict)
        }
        gone  = any(isinstance(job, dict) and str(job.get("run_id")) == run and job.get("missing") for job in jobs)
        ended = (
            "GitHub returns it no more"
            if gone
            else f"its Terraform apply {steps.get('Terraform apply') or 'not ended'}, its record "
            f"{steps.get('Record the proven state') or 'not ended'}"
        )
        said  = (
            f"run {run}, attempt {fields.get('run_attempt')}, the rotate step {fields.get('step')} on "
            f"{fields.get('entry')} from the state {fields.get('state_sha256')}, {ended}, "
            f"https://github.com/{repository}/actions/runs/{run}"
        )
        lines.append(said)
    return lines


def explained_findings(
    records: list,
    key: str,
    *,
    state_data: bytes,
    repository: str,
    environment: str,
    backend_identity: str,
) -> list[str]:
    """
    A rotate apply's or confirmation's check of a stored state the newest record does not name, admitted while the
    state's head is a pending intent when the newest record, its seal holding, is of this repository, environment and
    backend, the stored state's lineage at a lower serial, and carries the frame the stored state has, so nothing
    moved since but what the next plan's refresh verifies at the phase's own addresses (Round Table 131, L2, L8 and
    L16). Anything else goes to the owner's named certification.

    Args:
        records: Each ``{"id": deployment id, "record": sealed record}`` the environment's deployments hold
        key: TF_MANIFEST_KEY
        state_data: The bytes `terraform state pull` wrote of the stored state
        repository: The caller's repository
        environment: dev or prod
        backend_identity: The backend's identity the run held

    Returns:
        Each finding, none when the newest record's frame explains the stored state
    """
    held = [item for item in records if isinstance(item, dict) and type(item.get("id")) is int]
    if not held:
        return ["no proof record is held, so no frame explains the stored state"]
    newest = max(held, key = lambda item: item["id"])
    label  = f"the newest proof record, deployment {newest['id']},"
    sealed = newest.get("record")
    fields = sealed.get("fields") if isinstance(sealed, dict) else None
    given  = sealed.get("seal") if isinstance(sealed, dict) else None
    if not isinstance(fields, dict) or not isinstance(given, str) or not given:
        return [f"{label} holds no fields or no seal"]
    if not hmac.compare_digest(_mac(fields, key), given):
        return [f"{label} has a seal that does not hold"]
    if fields.get("schema") != RECORD_SCHEMA or fields.get("type") != RECORD_TYPE:
        return [f"{label} is of another schema or type than {RECORD_TYPE} schema {RECORD_SCHEMA}"]
    state = _state_of(state_data, "stored state")
    found = [] if fields.get("kind") in RECORD_KINDS else [f"{label} names no known kind"]
    for name, value in (
        ("repository", repository),
        ("environment", environment),
        ("backend_identity", backend_identity),
        ("lineage", state["lineage"]),
    ):
        if fields.get(name) != value:
            found.append(f"{label} {name} is not this run's")
    serial = fields.get("serial")
    if type(serial) is not int or type(state["serial"]) is not int or state["serial"] <= serial:
        found.append(f"{label} serial is not below the stored state's")
    stored = anchor_output(state)
    if stored is None:
        return [*found, "the stored state records no head, so no record explains it"]
    if not _explained_by(fields, state, stored):
        said = (
            f"{label} frame is not the stored state's, so what moved is no refresh's to verify"
            if stored["pending"]
            else "the stored state's head is no pending intent and no confirmation the newest record awaited"
        )
        found.append(said)
    return found


def _explained_by(fields: dict, state: dict, stored: dict) -> bool:
    """
    Whether the newest record's digests explain a state it does not name, its frame where only the pending phase's
    own verifiable addresses moved, or its rest where only a checkpoint of the pending intent moved the output, the
    intent's starting proof the record's state, or only the confirmation of the intent the record's pending state
    awaited (Round Table 131, the owner's "Add a second digest (Recommended)" of 2026-12-06).

    Args:
        fields: The newest record's fields, its seal held already
        state: The stored state
        stored: The stored state's anchor output

    Returns:
        True when one of the three explains it
    """
    frame = frame_digest(state)
    if frame is not None and fields.get("frame_sha256") == frame:
        return True
    rest = rest_digest(state)
    if rest is None or fields.get("rest_sha256") != rest:
        return False
    if stored["pending"]:
        # a checkpoint whose record was lost, the intent starting from the very state the record names
        return intent_fields(stored["head"])["proof"] == fields.get("state_sha256")
    # a confirmation whose record was lost, the record's state pending and the head now the applied intent
    try:
        confirmed = entry_digest(stored["head"]) == entry_digest(stored["applied"])
    except TypeError:
        return False
    return confirmed and isinstance(fields.get("frame_sha256"), str)


def record_findings(
    records: list,
    key: str,
    *,
    state_data: bytes,
    repository: str,
    environment: str,
    backend_identity: str,
) -> list[str]:
    """
    The PROD gate's and deploy's check that the stored state is the one the newest sealed record names.

    The newest record alone is judged, so a newer record that fails never lets an older one stand in for it.

    Args:
        records: Each ``{"id": deployment id, "record": sealed record}`` the environment's deployments hold
        key: TF_MANIFEST_KEY
        state_data: The bytes `terraform state pull` wrote of the stored state
        repository: The caller's repository
        environment: dev or prod
        backend_identity: The backend's identity the run held

    Returns:
        One finding per failed check, empty when the state is the newest record's
    """
    held = [item for item in records if isinstance(item, dict) and type(item.get("id")) is int]
    if not held:
        return ["no proof record is held for this environment, a named validate makes one"]
    newest = max(held, key = lambda item: item["id"])
    label  = f"the newest proof record, deployment {newest['id']},"
    sealed = newest.get("record")
    fields = sealed.get("fields") if isinstance(sealed, dict) else None
    given  = sealed.get("seal") if isinstance(sealed, dict) else None
    if not isinstance(fields, dict) or not isinstance(given, str) or not given:
        return [f"{label} holds no fields or no seal"]
    if not hmac.compare_digest(_mac(fields, key), given):
        return [f"{label} has a seal that does not hold"]
    # a record of another schema or type binds its fields otherwise, schema 1 the pulled bytes' sha256, so it is judged
    # by that alone (D-107)
    if fields.get("schema") != RECORD_SCHEMA or fields.get("type") != RECORD_TYPE:
        return [f"{label} is of another schema or type than {RECORD_TYPE} schema {RECORD_SCHEMA}, a named validate "
                "makes one"]
    found: list[str] = []
    if fields.get("kind") not in RECORD_KINDS:
        found.append(f"{label} names no known kind")
    state    = _state_of(state_data, "stored state")
    expected = {
        "repository": repository,
        "environment": environment,
        "backend_identity": backend_identity,
        "state_sha256": state_digest(state_data),
        "lineage": state["lineage"],
        "serial": state["serial"],
    }
    for name, value in expected.items():
        if fields.get(name) != value:
            found.append(f"{label} {name} is not this run's")
    return found


def _read_records(path: str) -> list:
    """
    The records a workflow listed, one JSON object a line.

    Args:
        path: The file

    Returns:
        The objects

    Raises:
        Refused: When a line is no JSON object
    """
    records: list = []
    try:
        lines = Path(path).read_text(encoding = "utf-8").splitlines()
    except OSError as exc:
        raise Refused(f"{path} cannot be read, {exc.__class__.__name__}") from None
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            raise Refused(f"{path} line {number} is no JSON") from None
        if not isinstance(record, dict):
            raise Refused(f"{path} line {number} holds no JSON object")
        records.append(record)
    return records

# ======================================================================================================================
# A repair's forced push
# ======================================================================================================================

def _state_of(data: bytes, what: str) -> dict:
    """
    A pulled state's JSON object.

    Args:
        data: The bytes `terraform state pull` wrote
        what: Which state, for a refusal's message

    Returns:
        The state

    Raises:
        Refused: When the bytes are no state, a key comes twice in one of its objects, or it holds NaN or an infinity
    """
    try:
        # each fraction read exactly, so no two numbers a binary float cannot tell apart are read as one
        state = json.loads(
            data.decode("utf-8"),
            object_pairs_hook = _unique_members,
            parse_float = Decimal,
            parse_constant = _no_constant,
        )
    except Refused as exc:
        raise Refused(f"the {what} {exc}") from None
    except (UnicodeDecodeError, ValueError):
        raise Refused(f"the {what} is no state JSON") from None
    if not isinstance(state, dict) or "lineage" not in state or "serial" not in state:
        raise Refused(f"the {what} holds no lineage or serial")
    return state


def _marker(state: dict) -> str | None:
    """
    The release marker a state holds, None when it holds none.

    Args:
        state: A pulled state

    Returns:
        The marker without its v, or None
    """
    value = ((state.get("outputs") or {}).get(RELEASE_OUTPUT) or {}).get("value")
    if not isinstance(value, str) or not value:
        return None
    return value[1:] if value.startswith("v") else value


def marker_findings(state: dict, release: str) -> list[str]:
    """
    The rotate mode's hold of the state's release marker to the release its caller resolved, read from the state
    pulled under the group before any of the release's scripts reads it, the marker exactly v and X.Y.Z. A marker
    naming another release is a release that moved since the caller's read, so the run defers and the next run
    resolves afresh (Round Table 126, L10, L7 and L16).

    Args:
        state: The state pulled under the group
        release: The release the caller passed, X.Y.Z

    Returns:
        The deferral, none when the marker names the release

    Raises:
        Refused: When the release is no X.Y.Z, or the state holds no marker of the form vX.Y.Z
    """
    version_tuple(release)
    outputs = state.get("outputs")
    output  = outputs.get(RELEASE_OUTPUT) if isinstance(outputs, dict) else None
    value   = output.get("value") if isinstance(output, dict) else None
    if not isinstance(value, str) or not value.startswith("v") or not VERSION.fullmatch(value[1:]):
        raise Refused("the state holds no release marker of the form vX.Y.Z, so the rotate mode applies nothing")
    if value == f"v{release}":
        return []
    return [" ".join((
        f"the state's marker is {value} and this run was handed v{release}, a release that moved since its caller",
        "resolved it, so this run defers and the next run resolves the live release afresh",
    ))]


def bind_push_findings(
    candidate: bytes,
    live: bytes,
    *,
    candidate_sha256: str,
    live_sha256: str,
    lineage: str,
    serial: str,
    named_release: str,
) -> list[str]:
    """
    Bind a forced push to what the recovery mode and the live read recorded, since state push -force skips
    Terraform's own refusal (the revision read of version 9 and the last read).

    The candidate must be the one reviewed, the live state unchanged since its digest, lineage and serial were read,
    a live state that moved sending the repair back to the recovery mode, and the candidate's release marker no older
    than the live one's unless the dispatch names that release, since an old version forgets every object made since.
    Once the live state records a head, the candidate also agrees with it at every address holding a write only
    version (the design's 5.7, Repair, step 3d-3).

    Args:
        candidate: The candidate pulled from the scratch schema
        live: The live state pulled once the environment's group is held
        candidate_sha256: The candidate's digest the recovery mode recorded
        live_sha256: The live state's digest read before the review
        lineage: The live state's lineage then
        serial: The live state's serial then, digits
        named_release: An older release the owner names on purpose, empty for none

    Returns:
        One finding per broken binding, empty when the push may go ahead

    Raises:
        Refused: When a binding is malformed or a state is no state
    """
    for name, digest in (("candidate_sha256", candidate_sha256), ("live_sha256", live_sha256)):
        if not SHA256.fullmatch(digest or ""):
            raise Refused(f"{name} is no sha256")
    if not lineage or not re.fullmatch(r"[0-9]+", serial or ""):
        raise Refused("the live lineage or serial is missing or malformed")
    candidate_state = _state_of(candidate, "candidate")
    live_state      = _state_of(live, "live state")
    found: list[str] = []
    # both pulled again here, so both are held by the canonical digest the recovery mode and the live read printed
    if state_digest(candidate) != candidate_sha256:
        found.append("the candidate is not the one the recovery mode recorded")
    if state_digest(live) != live_sha256:
        found.append("the live state changed since it was read, the repair goes back to the recovery mode")
    if live_state.get("lineage") != lineage or str(live_state.get("serial")) != serial:
        found.append("the live state's lineage or serial is not the one reviewed")
    older, newer = _marker(candidate_state), _marker(live_state)
    if older is not None and newer is not None and version_tuple(older) < version_tuple(newer):
        named = named_release[1:] if named_release.startswith("v") else named_release
        if named != older:
            found.append(f"the candidate's release v{older} is older than the live v{newer}, and no dispatch named it")
    if anchor_output(live_state) is not None:
        found.extend(held_agreement_findings(candidate_state, live_state))
    return found

# ======================================================================================================================
# The secrets handed to the caller's preflight
# ======================================================================================================================

def filtered_secrets(bundle: object, drops: list[str]) -> dict[str, str]:
    """
    The inherited secrets less the named ones, so the caller's code never receives a connection string and a
    recovery's guarantee, the live string never held by anything but the backend's mapping, rests on cicd alone.

    Args:
        bundle: The secrets context as `toJSON(secrets)` gives it
        drops: The names left out

    Returns:
        Every other secret, name to value

    Raises:
        Refused: When the bundle is no object of strings
    """
    if not isinstance(bundle, dict) or any(not isinstance(v, str) for v in bundle.values()):
        raise Refused("the secrets bundle is no JSON object of strings")
    return {name: value for name, value in bundle.items() if name not in set(drops)}

# ======================================================================================================================
# The backend identity
# ======================================================================================================================

def identity(conn: str, schema: str) -> str:
    """
    A pg backend's identity, its host, port, database and schema, the same for every role of one state.

    Args:
        conn: The connection string, postgres or postgresql
        schema: The schema the backend block commits

    Returns:
        ``host:port/database?schema=name``, the host lower cased

    Raises:
        Refused: When the string is no postgres URL with a host and a database, or the schema is no name, the
            message never naming the string
    """
    if not isinstance(schema, str) or not SCHEMA.fullmatch(schema):
        raise Refused("the schema is no Postgres name")
    try:
        parts = urllib.parse.urlsplit(conn or "")
        port  = parts.port or 5432
    except ValueError:
        raise Refused("the connection string is no postgres URL") from None
    database = parts.path.lstrip("/")
    if parts.scheme not in ("postgres", "postgresql") or not parts.hostname or not database or "/" in database:
        raise Refused("the connection string is no postgres URL with a host and a database")
    return f"{parts.hostname.lower()}:{port}/{database}?schema={schema}"

# ======================================================================================================================
# The run contract (design 5.6, Round Table 92, L12, D-106)
# ======================================================================================================================

def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    """
    A JSON object's pairs as a dict, refused when a key is written twice, since json would keep the last silently.

    Args:
        pairs: The object's pairs in order

    Returns:
        The object

    Raises:
        ValueError: When a key is written twice
    """
    keys = [key for key, _value in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("a key written twice")
    return dict(pairs)


def read_contract(root: Path, release: str, supported: tuple[int, ...] = SUPPORTED_CONTRACTS) -> int:
    """
    The run contract the release declares, read from its checkout before any of its scripts runs.

    Nothing is taken from the declaration but its number, no command, path or identity, and a refusal never quotes
    what the file holds. The file must be a regular file inside the checkout, no larger than a declaration.

    Args:
        root: The release's checkout
        release: The release's tag, for the refusal's message
        supported: The contracts the caller runs, contract 1 alone unless run-contract names both

    Returns:
        The contract number, one this workflow supports

    Raises:
        Refused: When the declaration is missing, malformed or a contract this workflow does not support
    """
    path  = Path(root) / CONTRACT_FILE
    where = f"the release {release}'s {CONTRACT_FILE}"
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise Refused(f"the release {release} declares no run contract, {CONTRACT_FILE} is missing") from None
    except OSError as exc:
        raise Refused(f"{where} cannot be read, {exc.__class__.__name__}") from None
    if not stat.S_ISREG(info.st_mode):
        raise Refused(f"{where} is no regular file")
    if not path.resolve().is_relative_to(Path(root).resolve()):
        raise Refused(f"{where} lies outside the release's checkout")
    if info.st_size > CONTRACT_MAX_BYTES:
        raise Refused(f"{where} is larger than a declaration, {info.st_size} bytes")
    try:
        with open(path, "rb") as handle:
            data = handle.read(CONTRACT_MAX_BYTES + 1)
    except OSError as exc:
        raise Refused(f"{where} cannot be read, {exc.__class__.__name__}") from None
    if len(data) > CONTRACT_MAX_BYTES:
        raise Refused(f"{where} is larger than a declaration")
    try:
        declared = json.loads(data.decode("utf-8"), object_pairs_hook = _no_duplicate_keys)
    except (UnicodeDecodeError, ValueError):
        raise Refused(f"{where} is malformed, {CONTRACT_SHAPE}") from None
    if not isinstance(declared, dict) or set(declared) != {"contract"} or type(declared["contract"]) is not int:
        raise Refused(f"{where} is malformed, {CONTRACT_SHAPE}")
    number = declared["contract"]
    if number not in supported:
        named = ", ".join(str(n) for n in supported)
        raise Refused(f"the release {release} declares run contract {number}, this workflow supports contract {named}")
    return number

# ======================================================================================================================
# The rotation's literal forms (the terraform rotation's design, 5.15)
# ======================================================================================================================

def _hex64(value: object, what: str) -> str:
    """
    A 64 digit lower case hex string, a salt, a blind or a digest, or a refusal naming what it is.

    Args:
        value: The string to check
        what: Its name in a refusal

    Returns:
        The value

    Raises:
        Refused: When it is not 64 lower case hex digits
    """
    if not isinstance(value, str) or not SHA256.fullmatch(value):
        raise Refused(f"the {what} is not 64 lower case hex digits")
    return value


def session_fingerprint(value: bytes) -> str:
    """
    A session secret's fingerprint, the first 16 hex digits of the sha256 of the fixed prefix and the secret's exact
    bytes, which never assumes their alphabet, so an incumbent base64 secret is taken as sent.

    Args:
        value: The secret's bytes as the hub is sent them

    Returns:
        The fingerprint
    """
    return hashlib.sha256(FINGERPRINT_PREFIX + bytes(value)).hexdigest()[:FINGERPRINT_LENGTH]


def slot_commitment(salt: str, value: bytes) -> str:
    """
    A slot's commitment, the sha256 of the salt's 64 hex characters and the value's exact bytes, no separator.

    Args:
        salt: The slot's salt
        value: The value's bytes as it is sent

    Returns:
        The commitment in hex

    Raises:
        Refused: When the salt is not 64 lower case hex digits
    """
    return hashlib.sha256(_hex64(salt, "salt").encode("ascii") + bytes(value)).hexdigest()


def setter_commitment(environment: str, name: str, present: bool, blind: str, value: bytes | None) -> str:
    """
    The setter's commitment to an input it sets or leaves absent, the sha256 of the fixed prefix, the environment, the
    input's name, present or absent and the blind, each followed by a colon, then the value's exact bytes, none for an
    absence.

    Args:
        environment: dev or prod
        name: The input's name
        present: Whether the input is set
        blind: The setter's blind, 64 hex digits
        value: The value's bytes when present, None when absent

    Returns:
        The commitment in hex

    Raises:
        Refused: On an unknown environment, an empty name or one holding a colon, a malformed blind, or a value given
            for an absence or missing for a presence
    """
    if environment not in ROTATION_ENVS:
        raise Refused(f"the environment {environment!r} is not one a run names")
    if not isinstance(name, str) or not name or ":" in name:
        raise Refused("the input's name is empty or holds a colon")
    if present is not True and present is not False:
        raise Refused("present is not true or false")
    if present and value is None:
        raise Refused(f"the input {name} is present with no value")
    if not present and value is not None:
        raise Refused(f"the input {name} is absent and still given a value")
    state = "present" if present else "absent"
    head  = f"{SETTER_PREFIX}:{environment}:{name}:{state}:{_hex64(blind, 'blind')}:".encode("ascii")
    return hashlib.sha256(head + (bytes(value) if present else b"")).hexdigest()


def entry_digest(entry: dict) -> str:
    """
    An anchor entry's digest, the sha256 of its canonical JSON with its attestation left out, the audience its token
    carries, so the digest covers the entry's environment, kind and predecessor.

    Args:
        entry: The entry as a JSON object

    Returns:
        The digest in hex

    Raises:
        Refused: When the entry is not a JSON object
    """
    if not isinstance(entry, dict):
        raise Refused("an anchor entry is not a JSON object")
    return hashlib.sha256(canonical({k: v for k, v in entry.items() if k != ENTRY_UNSIGNED_SKIP})).hexdigest()


def snapshot_envelope(
    environment: str,
    enrolled: bool,
    output: dict | None,
    resources: dict | None = None,
    slots: dict | None = None,
    inputs: dict | None = None,
) -> str:
    """
    The snapshot envelope a contract 2 preflight is handed as TF_ROTATION_SNAPSHOT, its canonical JSON, the pointer the
    plan's resources carry apart from the exact root output the apply writes, each operation's pair as the design's
    5.15 table gives it. Resources, slots and inputs are left out when not given, first use naming slot A as today.

    Args:
        environment: dev or prod, the run's own
        enrolled: Whether the environment is enrolled
        output: The root output, its applied and head entries whole and pending, or None for first use
        resources: The pointer the plan's resources carry
        slots: Each slot's salt and commitment, by secret
        inputs: Each other root input's presence and keyed hash, by name

    Returns:
        The envelope's text

    Raises:
        Refused: On an unknown environment, an enrolled flag that is no boolean, or an output not shaped as the root
            output, applied, head and pending alone
    """
    if environment not in ROTATION_ENVS:
        raise Refused(f"the environment {environment!r} is not one a run names")
    if enrolled is not True and enrolled is not False:
        raise Refused("enrolled is not true or false")
    if output is not None:
        if not isinstance(output, dict) or set(output) != {"applied", "head", "pending"}:
            raise Refused("the envelope's output is not applied, head and pending alone")
        if output["pending"] is not True and output["pending"] is not False:
            raise Refused("the envelope's pending is not true or false")
    envelope: dict = {"enrolled": enrolled, "environment": environment, "output": output, "v": ROTATION_V}
    for key, value in (("resources", resources), ("slots", slots), ("inputs", inputs)):
        if value is not None:
            envelope[key] = value
    return canonical(envelope).decode("ascii")


def held_versions(versions: dict) -> str:
    """
    The hold's versions as TF_ROTATION_HELD_VERSIONS carries them, the canonical JSON of each held address's whole
    number version, read from the state under the group in the job that plans.

    Args:
        versions: Each address to its version

    Returns:
        The variable's text

    Raises:
        Refused: When there is no address, an address is empty, or a version is no whole number of zero or more
    """
    if not isinstance(versions, dict) or not versions:
        raise Refused("the hold names no address")
    for address, version in versions.items():
        if not isinstance(address, str) or not address:
            raise Refused("the hold names an empty address")
        if type(version) is not int or version < 0:
            raise Refused(f"the state holds no whole number version at {address}")
    return canonical(versions).decode("ascii")


def _instances(state: dict) -> dict[str, dict]:
    """
    Every current managed resource instance's attributes by the address Terraform prints, a data source and a deposed
    object left out, since no plan writes either.

    Args:
        state: A pulled state, format 4

    Returns:
        Each address to its attributes

    Raises:
        Refused: When the state is not format 4, an index is neither a string nor a whole number, or two instances
            print one address
    """
    return {address: attributes for address, (attributes, _resource) in _instances_with_resources(state).items()}


def _instances_with_resources(state: dict) -> dict[str, tuple[dict, dict]]:
    """
    Every current managed resource instance's attributes and the resource it belongs to, by the address Terraform
    prints, a data source and a deposed object left out.

    Args:
        state: A pulled state, format 4

    Returns:
        Each address to its attributes and its resource

    Raises:
        Refused: When the state is not format 4, an index is neither a string nor a whole number, or two instances
            print one address
    """
    if not isinstance(state, dict) or state.get("version") != 4:
        raise Refused("the state is not of format 4")
    found: dict[str, tuple[dict, dict]] = {}
    for resource in state.get("resources") or []:
        if not isinstance(resource, dict) or resource.get("mode") != "managed":
            continue
        module = resource.get("module") or ""
        head   = (f"{module}." if module else "") + f"{resource.get('type')}.{resource.get('name')}"
        for instance in resource.get("instances") or []:
            if not isinstance(instance, dict) or instance.get("deposed"):
                continue
            attributes = instance.get("attributes")
            address    = head + _index_text(instance.get("index_key"))
            if address in found:
                raise Refused(f"two instances of the state print the address {address}")
            found[address] = (attributes if isinstance(attributes, dict) else {}, resource)
    return found


def _index_text(key: object) -> str:
    """
    A resource instance's index as Terraform prints it in an address, none, a whole number, or a JSON string.

    Args:
        key: The instance's index_key

    Returns:
        The bracketed index, or nothing for none

    Raises:
        Refused: When the key is neither a string nor a whole number
    """
    if key is None:
        return ""
    if type(key) is int:
        return f"[{key}]"
    if isinstance(key, str):
        return "[" + json.dumps(key, ensure_ascii = False) + "]"
    raise Refused("a resource instance's index is neither a string nor a whole number")


def state_versions(state: dict) -> dict[str, int]:
    """
    The version the state holds at every managed resource instance carrying a write only attribute's version, by the
    address Terraform prints, read under the group in the job that plans, the hold's variable built from it. The
    caller's resolver picks the addresses it holds from its own manifest, so nothing here names one (the terraform
    rotation's design, 5.9). A deposed object is left out, since no plan writes it.

    Args:
        state: A pulled state, format 4

    Returns:
        Each address to its whole number version

    Raises:
        Refused: When the state is not format 4, an instance holds two such versions or one that is no whole number of
            zero or more, or two instances print one address
    """
    return {address: version for address, (version, _attributes) in _versioned(state).items()}


def _versioned(state: dict) -> dict[str, tuple[int, dict]]:
    """
    Every current managed instance holding a write only attribute's version, its version and its attributes, by the
    address Terraform prints.

    Args:
        state: A pulled state, format 4

    Returns:
        Each address to its version and attributes

    Raises:
        Refused: As state_versions refuses
    """
    found: dict[str, tuple[int, dict]] = {}
    for address, attributes in _instances(state).items():
        versions = [
            value
            for name, value in attributes.items()
            if isinstance(name, str) and name.endswith(WO_VERSION_SUFFIX) and value is not None
        ]
        if not versions:
            continue
        if len(versions) > 1:
            raise Refused(f"{address} holds more than one write only version, so the hold cannot read it")
        if type(versions[0]) is not int or versions[0] < 0:
            raise Refused(f"the state holds no whole number version at {address}")
        found[address] = (versions[0], attributes)
    return found


def held_agreement_findings(candidate: dict, live: dict) -> list[str]:
    """
    A repair's candidate agreeing with the live state at every address holding a write only version, the address on
    both sides, its version, its identity and its targets the same, so a backup from before an ordinary apply that
    carried a held change, or from another rotation, is refused and nothing is grafted onto it (the design's 5.7,
    Repair, step 3d-3). Names alone, never a value.

    Args:
        candidate: The candidate pulled from the scratch schema
        live: The live state pulled under the group

    Returns:
        One finding per address the two hold apart, none when they agree

    Raises:
        Refused: When either state cannot be read so
    """
    live_held, candidate_held = _versioned(live), _versioned(candidate)
    found: list[str] = []
    for address in sorted(set(live_held) | set(candidate_held)):
        if address not in candidate_held:
            found.append(f"{address} holds a write only version in the live state and none in the candidate")
            continue
        if address not in live_held:
            found.append(f"{address} holds a write only version in the candidate and none in the live state")
            continue
        (live_version, live_attributes), (version, attributes) = live_held[address], candidate_held[address]
        if version != live_version:
            found.append(f"{address} holds another version in the candidate than in the live state")
        for name in HELD_ATTRIBUTES:
            if _state_json(attributes.get(name)) != _state_json(live_attributes.get(name)):
                found.append(f"{address} holds another {name} in the candidate than in the live state")
    return found

# ======================================================================================================================
# The anchor's check (the terraform rotation's design, 5.7)
# ======================================================================================================================

def enrollment_binding(salt: str, credential: bytes) -> str:
    """
    The enrollment switch's text for a backend credential, the form the bootstrap prints and terraform's setter
    writes, its version, the salt and the credential's commitment under it, colon separated.

    Args:
        salt: A fresh salt, 64 lower case hex digits
        credential: The live backend credential's exact bytes

    Returns:
        The switch's text

    Raises:
        Refused: When the salt is not 64 lower case hex digits
    """
    return f"{ENROLLMENT_V}:{_hex64(salt, 'salt')}:{slot_commitment(salt, credential)}"


def enrollment_findings(switch: str, credential: bytes) -> list[str]:
    """
    Whether the live backend credential is the one a set enrollment switch binds, checked before any connection, so a
    substituted backend, one serving a copy of the real state among them, is refused before it is read.

    Args:
        switch: The enrollment switch as the job naming no environment read it, set
        credential: The live backend credential's exact bytes

    Returns:
        Each finding, none when the credential is the one bound

    Raises:
        Refused: When the switch is set but holds no binding
    """
    match = ENROLLMENT.fullmatch(switch)
    if match is None:
        raise Refused(f"the enrollment switch is set but holds no binding, {ENROLLMENT_V}, a salt and a commitment")
    if not credential:
        return ["the live backend credential is empty"]
    salt, commitment = match.groups()
    if not hmac.compare_digest(slot_commitment(salt, credential), commitment):
        return ["the live backend credential is not the one the enrollment switch binds, so no connection is made"]
    return []


def _b64url(text: object, what: str) -> bytes:
    """
    Bytes written in base64url without padding, as a signed token and a published key write them, any other letter
    refused rather than passed over.

    Args:
        text: The text
        what: Its name in a refusal

    Returns:
        The bytes

    Raises:
        Refused: When the text is no base64url
    """
    if not isinstance(text, str) or not B64URL.fullmatch(text) or len(text) % 4 == 1:
        raise Refused(f"the {what} is not base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _token_part(text: str, what: str) -> dict:
    """
    One of a signed token's JSON parts, its header or its claims, an object whose every key comes once.

    Args:
        text: The part as the token writes it
        what: Its name in a refusal

    Returns:
        The object

    Raises:
        Refused: When the part is no base64url, no JSON object, or holds a key twice or no JSON number
    """
    data = _b64url(text, what)
    try:
        decoded = data.decode("utf-8")
        if _too_deep(decoded):
            raise ValueError("nested past the reader's depth")
        part = json.loads(decoded, object_pairs_hook = _unique_members, parse_constant = _no_constant)
    except Refused as exc:
        raise Refused(f"the {what} {exc}") from None
    except (UnicodeDecodeError, ValueError, RecursionError):
        # a part nested past the reader's depth is no token, never an error that ends the whole read
        raise Refused(f"the {what} is no JSON this reader takes") from None
    if not isinstance(part, dict):
        raise Refused(f"the {what} is no JSON object")
    return part


def jwks_keys(document: object) -> dict[str, tuple[int, int]]:
    """
    The signing keys GitHub publishes, each RSA key for RS256 signatures of at least 2048 bits by its key id, any
    other key passed over.

    Args:
        document: The published key set as read

    Returns:
        Each key id's modulus and exponent

    Raises:
        Refused: When there is no list of keys, a key is malformed, a usable key id comes twice, or none is usable
    """
    listed = document.get("keys") if isinstance(document, dict) else None
    if not isinstance(listed, list):
        raise Refused("the published keys hold no list of keys")
    found: dict[str, tuple[int, int]] = {}
    for key in listed:
        if not isinstance(key, dict) or key.get("kty") != "RSA":
            continue
        if key.get("use", "sig") != "sig" or key.get("alg", "RS256") != "RS256":
            continue
        kid = key.get("kid")
        if not isinstance(kid, str) or not kid:
            continue
        modulus  = int.from_bytes(_b64url(key.get("n"), "published key's modulus"), "big")
        exponent = int.from_bytes(_b64url(key.get("e"), "published key's exponent"), "big")
        if modulus.bit_length() < RSA_MIN_BITS or modulus % 2 == 0 or exponent < 3 or exponent % 2 == 0:
            continue
        if kid in found:
            raise Refused(f"the published keys name the key {kid} twice")
        found[kid] = (modulus, exponent)
    if not found:
        raise Refused("the published keys hold no RSA key for RS256 signatures")
    return found


def rs256_verifies(signed: bytes, signature: bytes, modulus: int, exponent: int) -> bool:
    """
    Whether an RS256 signature verifies, RSASSA-PKCS1-v1_5 with SHA-256 (RFC 8017, 8.2.2). The encoding the signed
    bytes must have is built whole and compared with the signature's in constant time, so nothing in the signature is
    parsed and no lenient parse can be forged.

    Args:
        signed: The bytes signed, a token's header and claims as it writes them
        signature: The signature's bytes
        modulus: The key's modulus
        exponent: The key's public exponent

    Returns:
        Whether it verifies
    """
    size = (modulus.bit_length() + 7) // 8
    info = SHA256_DIGEST_INFO + hashlib.sha256(signed).digest()
    if len(signature) != size or size < len(info) + 11:
        return False
    value = int.from_bytes(signature, "big")
    if value >= modulus:
        return False
    encoded  = pow(value, exponent, modulus).to_bytes(size, "big")
    expected = b"\x00\x01" + b"\xff" * (size - len(info) - 3) + b"\x00" + info
    return hmac.compare_digest(encoded, expected)


def attestation_findings(token: object, digest: str, keys: dict[str, tuple[int, int]], repository: str) -> list[str]:
    """
    Whether an entry's attestation is GitHub's token for that entry, made for the anchor job of cicd's
    terraform-rotate.yml on main as the caller's rotate.yml on main called it, on a schedule or a dispatch, its
    audience the entry's digest. The signature is checked first, against the key the token names among those GitHub
    publishes, then every named claim. exp and nbf are never read, since the audience binds the token to one digest and
    an expired one grants nothing (the design's 5.7).

    Args:
        token: The entry's attestation
        digest: The entry's digest, the audience it must name
        keys: GitHub's published signing keys
        repository: The caller's repository, owner and name, the terraform repo

    Returns:
        Each finding, none when the attestation is the entry's
    """
    if not isinstance(token, str):
        return ["the entry carries no attestation"]
    parts = token.split(".")
    if len(parts) != 3:
        return ["the attestation is no signed token"]
    try:
        header    = _token_part(parts[0], "attestation's header")
        claims    = _token_part(parts[1], "attestation's claims")
        signature = _b64url(parts[2], "attestation's signature")
    except Refused as exc:
        return [str(exc)]
    if header.get("alg") != "RS256" or "crit" in header:
        return ["the attestation is not signed RS256 alone"]
    kid = header.get("kid")
    if not isinstance(kid, str) or kid not in keys:
        return ["the attestation names no key GitHub publishes"]
    if not rs256_verifies(f"{parts[0]}.{parts[1]}".encode("ascii"), signature, *keys[kid]):
        return ["the attestation's signature does not verify"]
    expected = {
        "iss": OIDC_ISSUER,
        "aud": digest,
        "repository": repository,
        "workflow_ref": f"{repository}/{ANCHOR_WORKFLOW}",
        "job_workflow_ref": ANCHOR_JOB_WORKFLOW,
        "ref": ANCHOR_REF,
    }
    found    = [
        f"the attestation's {name} is not the one expected"
        for name, want in expected.items()
        if claims.get(name) != want
    ]
    if claims.get("event_name") not in ANCHOR_EVENTS:
        found.append("the attestation's event_name is not schedule or workflow_dispatch")
    return found


def anchor_records(path: str) -> list:
    """
    The anchor's listed records, one JSON object a line. A line that is no JSON object, or is nested past the reader's
    depth, is passed over rather than refused, since a record proves nothing and any workflow of the caller's
    repository may write one, so no record can end the read.

    Args:
        path: The file

    Returns:
        The objects

    Raises:
        Refused: When the file cannot be read
    """
    try:
        lines = Path(path).read_text(encoding = "utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise Refused(f"{path} cannot be read, {exc.__class__.__name__}") from None
    records: list = []
    for line in lines:
        if _too_deep(line):
            continue
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _too_deep(text: str, limit: int = JSON_DEPTH) -> bool:
    """
    Whether a JSON text nests objects and arrays past the readers' depth, counted outside its strings, so the readers
    refuse it alike on every platform before the interpreter's stack would.

    Args:
        text: The JSON text
        limit: The deepest nesting taken

    Returns:
        True when some object or array lies deeper than the limit
    """
    depth   = 0
    quoted  = False
    escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > limit:
                return True
        elif char in "]}":
            depth -= 1
    return False


def carries_token(entry: dict) -> bool:
    """
    Whether an entry carries an attestation shaped as a signed token, three dot separated parts, the one case that
    needs GitHub's published keys read.

    Args:
        entry: The entry

    Returns:
        Whether it does
    """
    token = entry.get(ENTRY_UNSIGNED_SKIP)
    return isinstance(token, str) and token.count(".") == 2


def anchor_entries(records: list) -> list[dict]:
    """
    The entries an anchor's listed records hold, each as its writer stored it, a record holding none passed over,
    since a record proves nothing of its writer and only an entry's attestation or its chain to the state's head does.

    Args:
        records: The records, each with its entry under "entry"

    Returns:
        The entries
    """
    return [record["entry"] for record in records if isinstance(record, dict) and isinstance(record.get("entry"), dict)]


def anchor_output(state: dict) -> dict | None:
    """
    The root output in which every apply records the anchor's head, its applied and head entries whole and pending,
    None when the state records none.

    Args:
        state: A pulled state

    Returns:
        The output's value, or None

    Raises:
        Refused: When the output is not applied and head, each an object, and pending alone
    """
    outputs = state.get("outputs")
    output  = outputs.get(ANCHOR_OUTPUT) if isinstance(outputs, dict) else None
    if output is None:
        return None
    if not isinstance(output, dict):
        raise Refused(f"the state's {ANCHOR_OUTPUT} is malformed")
    value = output.get("value")
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"applied", "head", "pending"}:
        raise Refused(f"the state's {ANCHOR_OUTPUT} is not applied, head and pending alone")
    if value["pending"] is not True and value["pending"] is not False:
        raise Refused(f"the state's {ANCHOR_OUTPUT} pending is not true or false")
    for name in ("applied", "head"):
        if not isinstance(value[name], dict):
            raise Refused(f"the state's {ANCHOR_OUTPUT} {name} is no entry")
    return value


def _anchor_index(
    entries: list[dict],
    verifies: Callable[[dict, str], bool],
) -> tuple[dict[str, dict], set[str], dict[str | None, list[str]]]:
    """
    Every distinct entry by its digest, those whose attestation verifies, and each digest's followers, the entries
    naming it their predecessor. A replayed entry is kept once and verified when any copy's attestation verifies, and
    an entry with no digest or a predecessor that is no digest links nowhere.

    Args:
        entries: The anchor's entries
        verifies: Whether an entry's attestation verifies, given the entry and its digest

    Returns:
        The entries without their attestations by digest, the verified digests, and each digest's followers
    """
    unsigned:  dict[str, dict]             = {}
    verified:  set[str]                    = set()
    followers: dict[str | None, list[str]] = {}
    for entry in entries:
        try:
            digest = entry_digest(entry)
        except (Refused, TypeError, ValueError, RecursionError):
            continue
        if verifies(entry, digest):
            verified.add(digest)
        if digest in unsigned:
            continue
        unsigned[digest] = {key: value for key, value in entry.items() if key != ENTRY_UNSIGNED_SKIP}
        predecessor = entry.get("predecessor")
        if predecessor is None or isinstance(predecessor, str):
            followers.setdefault(predecessor, []).append(digest)
    return unsigned, verified, followers


def _trusted_path(
    start: str | None,
    verified: set[str],
    followers: dict[str | None, list[str]],
) -> tuple[list[str], int]:
    """
    The chain the reader takes forward from the state's head, or from the anchor's beginning when there is none. An
    entry is authenticated when its attestation verifies or one that follows it is authenticated, since a verified
    entry's digest covers its predecessor's. The far end of the authenticated chain is the newest trusted entry, its
    attestation verifying, and anything after it is set aside as a redo. Two authenticated entries following one are a
    fork, which rotate.yml under its lock never makes, the design's fork of two verified entries read with the
    entries each one authenticates.

    Args:
        start: The state's head's digest, or None for the anchor's beginning
        verified: The digests whose attestation verifies
        followers: Each digest's followers

    Returns:
        The chain's digests after start in order, and how many entries after start are set aside

    Raises:
        Refused: On a fork
    """
    reached: list[str] = []
    seen:    set[str]  = set() if start is None else {start}
    stack = list(followers.get(start, []))
    while stack:
        digest = stack.pop()
        if digest in seen:
            continue
        seen.add(digest)
        reached.append(digest)
        stack.extend(followers.get(digest, []))
    # each entry names one predecessor, so its followers are reached after it and taken first here
    authenticated: set[str] = set()
    for digest in reversed(reached):
        if digest in verified or any(follower in authenticated for follower in followers.get(digest, [])):
            authenticated.add(digest)
    path: list[str] = []
    node = start
    while True:
        after = [digest for digest in followers.get(node, []) if digest in authenticated and digest not in path]
        if len(after) > 1:
            raise Refused("the anchor forks, two authenticated entries follow one, which rotate.yml never makes")
        if not after:
            return path, len(reached) - len(path)
        node = after[0]
        path.append(node)


def _checked_entry(entry: dict, environment: str, what: str) -> dict:
    """
    An entry the reader takes, held to its frozen first fields, version 1, the run's environment, a kind an entry is,
    and a predecessor that is null for a bootstrap alone and a digest for every other kind, a commitment or a proof
    naming the intent it serves and a proof the time completion was proved.

    Args:
        entry: The entry without its attestation
        environment: The run's environment
        what: Its name in a refusal

    Returns:
        The entry

    Raises:
        Refused: When a field is not as frozen
    """
    if type(entry.get("v")) is not int or entry["v"] != ROTATION_V:
        raise Refused(f"the {what} is not version {ROTATION_V}")
    if entry.get("environment") != environment:
        raise Refused(f"the {what} names another environment than {environment}")
    kind = entry.get("kind")
    if not isinstance(kind, str) or kind not in ENTRY_KINDS:
        raise Refused(f"the {what} is of no kind an entry is")
    predecessor = entry.get("predecessor")
    if (predecessor is None) != (kind == "bootstrap"):
        raise Refused(f"the {what} is a {kind} whose predecessor is " + ("missing" if predecessor is None else "set"))
    if predecessor is not None:
        _hex64(predecessor, f"{what}'s predecessor")
    if kind in TAIL_KINDS:
        _hex64(entry.get("intent"), f"{what}'s intent")
    if kind == "proof":
        _utc_second(entry.get("proved_at"), f"{what}'s proved_at")
    return entry


def _utc_second(value: object, what: str) -> str:
    """
    A time UTC to the whole second, YYYY-MM-DDTHH:MM:SSZ and a real date and time.

    Args:
        value: The time's text
        what: Its name in a refusal

    Returns:
        The text

    Raises:
        Refused: When it is any other form or no real time
    """
    if not isinstance(value, str) or not UTC_SECOND.fullmatch(value):
        raise Refused(f"the {what} is no time of the form YYYY-MM-DDTHH:MM:SSZ")
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise Refused(f"the {what} is no real date and time") from None
    return value


def _commitment(value: object, what: str) -> dict:
    """
    A salt and a commitment alone, each 64 lower case hex digits.

    Args:
        value: The object
        what: Its name in a refusal

    Returns:
        The object

    Raises:
        Refused: When it is anything else
    """
    if not isinstance(value, dict) or set(value) != {"salt", "commitment"}:
        raise Refused(f"the {what} is not a salt and a commitment alone")
    _hex64(value["salt"], f"{what}'s salt")
    _hex64(value["commitment"], f"{what}'s commitment")
    return value


def _named(value: object, what: str) -> dict:
    """
    An object keyed by inputs' or secrets' names.

    Args:
        value: The object
        what: Its name in a refusal

    Returns:
        The object

    Raises:
        Refused: When it is no object or a key is no name
    """
    if not isinstance(value, dict):
        raise Refused(f"the {what} is no JSON object")
    if not all(ENTRY_NAME.fullmatch(name) for name in value):
        raise Refused(f"the {what} holds a key that is no input's name")
    return value


def _pointer(value: object, what: str) -> dict:
    """
    A pointer, each secret's active slot, the slot it also accepts or none, and its phase, the envelope's resources.

    Args:
        value: The pointer
        what: Its name in a refusal

    Returns:
        The pointer

    Raises:
        Refused: When it is not as frozen
    """
    for name, held in _named(value, what).items():
        if not isinstance(held, dict) or set(held) != {"active", "accepted", "phase"}:
            raise Refused(f"the {what} at {name} is not active, accepted and phase alone")
        if held["active"] not in SLOT_NAMES or (held["accepted"] is not None and held["accepted"] not in SLOT_NAMES):
            raise Refused(f"the {what} at {name} names a slot that is not A or B")
        if held["accepted"] == held["active"]:
            raise Refused(f"the {what} at {name} accepts its active slot")
        if type(held["phase"]) is not int or held["phase"] < 0:
            raise Refused(f"the {what} at {name} holds no whole number phase")
    return value


def _slots(value: object, what: str) -> dict:
    """
    Each secret's slots, A or B, each a salt and a commitment.

    Args:
        value: The slots
        what: Its name in a refusal

    Returns:
        The slots

    Raises:
        Refused: When they are not as frozen
    """
    for name, held in _named(value, what).items():
        if not isinstance(held, dict) or not held or not all(slot in SLOT_NAMES for slot in held):
            raise Refused(f"the {what} at {name} holds no slot A or B alone")
        for slot, committed in held.items():
            _commitment(committed, f"{what} at {name} slot {slot}")
    return value


def _inputs(value: object, what: str) -> dict:
    """
    Every other root input by its name, absent, or present with its keyed hash.

    Args:
        value: The inputs
        what: Its name in a refusal

    Returns:
        The inputs

    Raises:
        Refused: When they are not as frozen
    """
    for name, held in _named(value, what).items():
        if isinstance(held, dict) and set(held) == {"present"} and held["present"] is False:
            continue
        if not isinstance(held, dict) or set(held) != {"present", "hash"} or held["present"] is not True:
            raise Refused(f"the {what} at {name} is neither absent nor present with its keyed hash")
        _hex64(held["hash"], f"{what} at {name}'s hash")
    return value


def held_findings(entry: dict, held: dict[str, bytes]) -> list[str]:
    """
    Repair's scratch connection and the seal key held to the newest trusted entry's commitments, before any plan or
    write (the design's 5.7).

    Args:
        entry: The newest trusted entry
        held: The scratch connection's and the seal key's exact bytes, by "scratch" and "seal_key"

    Returns:
        Each finding, none when both are the ones committed

    Raises:
        Refused: When the entry commits either malformed or not at all
    """
    found: list[str] = []
    for name in HELD_NAMES:
        committed = _commitment(entry.get(name), f"newest trusted entry's {name}")
        value     = held.get(name) or b""
        if not value:
            found.append(f"the {name} is not given, so it cannot be held to the anchor")
        elif not hmac.compare_digest(slot_commitment(committed["salt"], value), committed["commitment"]):
            found.append(f"the {name} is not the one the newest trusted entry commits")
    return found


def anchor_view(
    environment: str,
    enrolled: bool,
    contract: int,
    state: dict,
    entries: list[dict],
    verifies: Callable[[dict, str], bool],
) -> tuple[str | None, str, dict | None, dict[str, dict]]:
    """
    The anchor's check once the run has connected and read its state, all but the connections held to it (the
    design's 5.7 and 5.15). A release declaring contract 1 runs only while neither the switch, the state nor an
    attested entry shows a generation. For contract 2, not enrolled, the anchor is read for first use, an empty anchor
    and no head, and for the bootstrap's recording apply, a bootstrap its newest trusted entry and no head, and is
    ignored after the way out, a head naming the retiring entry, any other case refused. Enrolled, the state must name a
    head, the anchor must reach it, and the chain after it gives the newest trusted entry. The envelope then names the
    stored output unchanged, applied's pointer and the newest trusted entry's slots and inputs, an ordinary run's (the
    rotate mode's own envelopes are its own).

    Args:
        environment: The run's environment
        enrolled: Whether the enrollment check found the environment enrolled, the live credential bound
        contract: The run contract the release declares
        state: The pulled state
        entries: The anchor's entries
        verifies: Whether an entry's attestation verifies, given the entry and its digest

    Returns:
        The envelope's text, None for contract 1, one line saying what was read, the entry the scratch connection and
        the seal key are held to, None where none is, and the anchor's entries by digest

    Raises:
        Refused: On a case the design refuses, or an entry or output not as frozen
    """
    if environment not in ROTATION_ENVS:
        raise Refused(f"the environment {environment!r} is not one a run names")
    if contract not in (1, 2):
        raise Refused(f"the run contract {contract} is none the anchor's check reads")
    stored = anchor_output(state)
    if contract == 1:
        if enrolled or stored is not None or _anchor_index(entries, verifies)[1]:
            raise Refused("the release declares run contract 1 and the anchor shows a generation, so contract 2 runs")
        return None, "no generation in the switch, the state or the anchor, so contract 1 runs as before", None, {}
    try:
        if not enrolled and stored is not None and stored["head"].get("kind") == "retirement":
            account = "the state's head is the retiring entry and the switch cleared, the anchor read no more"
            return snapshot_envelope(environment, False, stored), account, None, {}
        unsigned, verified, followers = _anchor_index(entries, verifies)
        if stored is None:
            return (*_unrecorded(environment, enrolled, unsigned, verified, followers), unsigned)
        head_digest = entry_digest(stored["head"])
    except TypeError:
        raise Refused(f"the state's {ANCHOR_OUTPUT} holds a number that is no whole number") from None
    _checked_entry(stored["head"], environment, "state's head")
    if not enrolled:
        raise Refused("the state records a head and the environment is not enrolled, set its enrollment switch")
    if head_digest not in unsigned:
        raise Refused("the anchor ends before the state's head, shortened or deleted, so the owner's recovery decides")
    path, aside = _trusted_path(head_digest, verified, followers)
    for digest in path:
        _checked_entry(unsigned[digest], environment, "entry after the state's head")
    newest  = path[-1] if path else head_digest
    trusted = unsigned[newest] if path else stored["head"]
    for name in HELD_NAMES:
        _commitment(trusted.get(name), f"newest trusted entry's {name}")
    try:
        envelope = snapshot_envelope(
            environment,
            True,
            stored,
            resources = _pointer(stored["applied"].get("resources"), "applied entry's pointer"),
            slots = _slots(trusted.get("slots"), "newest trusted entry's slots"),
            inputs = _inputs(trusted.get("inputs"), "newest trusted entry's inputs"),
        )
    except TypeError:
        raise Refused(f"the state's {ANCHOR_OUTPUT} holds a number that is no whole number") from None
    account = (
        f"the anchor read from the state's head {head_digest}, the newest trusted entry {newest}, its kind "
        f"{trusted['kind']}, {aside} set aside as a redo"
    )
    return envelope, account, trusted, unsigned


def anchor_snapshot(
    environment: str,
    enrolled: bool,
    contract: int,
    state: dict,
    entries: list[dict],
    verifies: Callable[[dict, str], bool],
    held: dict[str, bytes],
) -> tuple[str | None, str, list[str]]:
    """
    The anchor's check once the run has connected and read its state, ``anchor_view`` and then the scratch connection
    and the seal key held to the entry it names, before any plan or write (the design's 5.7).

    Args:
        environment: The run's environment
        enrolled: Whether the enrollment check found the environment enrolled, the live credential bound
        contract: The run contract the release declares
        state: The pulled state
        entries: The anchor's entries
        verifies: Whether an entry's attestation verifies, given the entry and its digest
        held: The scratch connection's and the seal key's exact bytes

    Returns:
        The envelope's text, None for contract 1 or on a finding, one line saying what was read, and each finding
    """
    envelope, account, trusted, _unsigned = anchor_view(environment, enrolled, contract, state, entries, verifies)
    found = held_findings(trusted, held) if trusted is not None else []
    return (None if found else envelope), account, found


def _published(entry: dict, unsigned: dict[str, dict], what: str) -> None:
    """
    An entry handed on between jobs is one the anchor publishes, by its digest, and carries no attestation, so a field
    the digest leaves out cannot carry anything past it (Round Table 124, L5).

    Args:
        entry: The entry
        unsigned: The anchor's entries by digest
        what: Its name in a refusal

    Raises:
        Refused: When it carries an attestation or the anchor publishes no entry of its digest
    """
    if ENTRY_UNSIGNED_SKIP in entry:
        raise Refused(f"the {what} carries an attestation, which is never handed on")
    if entry_digest(entry) not in unsigned:
        raise Refused(f"the {what} is no entry the anchor publishes, so it is not handed on")


def pending_findings(state: dict, writes: bool, certify: bool = False) -> list[str]:
    """
    A writer defers while the state's head is a pending intent, the one case a provider change may rest on, and only a
    fresh rotate invocation or the recovery finishes it (the design's 5.6, step 3d-2). The owner's named certification
    is let through, its record check holding it to a stored state no record names, the case a rotate run sends to the
    owner (Round Table 131, the owner's "Frame, secrets to you (Recommended)" and "Your certification too
    (Recommended)" of 2026-12-06).

    Args:
        state: The pulled state
        writes: Whether the run writes the state or plans for a write, the apply, the gate, the deploy, acceptance,
            repair and the named certification
        certify: Whether the run is the owner's named certification

    Returns:
        The finding naming the intent and the runs that end it, or none
    """
    stored = anchor_output(state)
    if not writes or certify or stored is None or not stored["pending"]:
        return []
    return [" ".join((
        f"the state's head is the pending intent {entry_digest(stored['head'])}, so this run defers,",
        "the scheduled rotation, the owner's named rotation of that batch or the recovery finishing it",
    ))]

# ======================================================================================================================
# The rotate mode's steps (the design's 5.6 and 5.9, step 3d-3)
# ======================================================================================================================

def _no_fraction(value: object, what: str) -> None:
    """
    A public value an intent's fact holds, JSON with no fraction, so it compares with the state's exactly.

    Args:
        value: The value
        what: Its name in a refusal

    Raises:
        Refused: When it holds a fraction anywhere
    """
    if isinstance(value, (float, Decimal)):
        raise Refused(f"the {what} holds a fraction, which no fact holds")
    if isinstance(value, dict):
        for item in value.values():
            _no_fraction(item, what)
    elif isinstance(value, list):
        for item in value:
            _no_fraction(item, what)


def _fact(value: object, what: str) -> dict:
    """
    One side of an address's fact, absent, or present with the attributes the phase's definition names and their
    values, a write only attribute's version among them and never a secret.

    Args:
        value: The fact
        what: Its name in a refusal

    Returns:
        The fact

    Raises:
        Refused: When it is not as frozen
    """
    if isinstance(value, dict) and set(value) == {"present"} and value["present"] is False:
        return value
    if (
        not isinstance(value, dict)
        or set(value) != {"present", "attributes"}
        or value["present"] is not True
        or not isinstance(value["attributes"], dict)
        or not value["attributes"]
    ):
        raise Refused(f"the {what} is neither absent nor present with the attributes it holds")
    for name, held in value["attributes"].items():
        if not isinstance(name, str) or not name:
            raise Refused(f"the {what} names an attribute with no name")
        _no_fraction(held, what)
    return value


def intent_fields(entry: dict) -> dict:
    """
    The fields of an intent the rotate mode reads beside every entry's, the digest of the applied entry its facts were
    computed from, the state digest they start from, the release and full commit they were derived from, the pointer
    after the phase, and each address the phase changes with its fact before and after (the design's 5.6, Round
    Table 126, L10), its generation, phase and obligations the driver's own.

    Args:
        entry: The intent without its attestation

    Returns:
        The intent

    Raises:
        Refused: When a field is not as frozen
    """
    if entry.get("kind") != "intent":
        raise Refused(f"the entry is a {entry.get('kind')}, not an intent")
    _hex64(entry.get("applied"), "intent's applied entry")
    _hex64(entry.get("proof"), "intent's starting proof")
    release = entry.get("release")
    if not isinstance(release, str) or not release.startswith("v") or not VERSION.fullmatch(release[1:]):
        raise Refused("the intent's release is no marker of the form vX.Y.Z")
    if not isinstance(entry.get("commit"), str) or not COMMIT_SHA.fullmatch(entry["commit"]):
        raise Refused("the intent's commit is no full commit of 40 lower case hex digits")
    _pointer(entry.get("resources"), "intent's pointer")
    facts = entry.get("facts")
    if not isinstance(facts, dict) or not facts:
        raise Refused("the intent names no address its phase changes")
    for address, pair in facts.items():
        if not isinstance(address, str) or not address:
            raise Refused("the intent's facts name an empty address")
        if not isinstance(pair, dict) or set(pair) != {"before", "after"}:
            raise Refused(f"the intent's fact at {address} is not before and after alone")
        _fact(pair["before"], f"intent's fact before at {address}")
        _fact(pair["after"], f"intent's fact after at {address}")
        # a fact the same on both sides, or absent on both, asks no change of its address (Round Table 129, L14)
        if _state_json(pair["before"]) == _state_json(pair["after"]):
            raise Refused(f"the intent's fact at {address} is no transition, its before and its after the same")
    return entry


def facts_findings(state: dict, facts: dict, side: str, schema: dict | None = None) -> list[str]:
    """
    Each address an intent's phase changes that the state does not hold as its fact on one side, its presence and
    every attribute the fact names, compared as canonical JSON, a set by its members in order where the provider
    schema types it so (Round Table 129, L7), names alone and never a value.

    Args:
        state: A pulled state
        facts: The intent's facts by address
        side: before or after
        schema: The provider schema `terraform providers schema -json` writes, None to read no set as one

    Returns:
        Each finding, none when every address holds its fact
    """
    held:  dict[str, tuple[dict, dict]] = _instances_with_resources(state)
    found: list[str]                    = []
    for address in sorted(facts):
        attributes, resource = held.get(address, (None, {}))
        specs = _attribute_specs(schema, _state_provider(resource.get("provider")), resource.get("type"))
        found.extend(_fact_held_findings(address, facts[address][side], attributes, specs, side))
    return found


def _fact_held_findings(address: str, fact: dict, attributes: dict | None, specs: dict, side: str) -> list[str]:
    """
    Whether a state's instance holds one side of a fact, its presence and every attribute the fact names.

    Args:
        address: The instance's address
        fact: The fact's side, absent or present with its attributes
        attributes: The instance's attributes, None when the state holds no such instance
        specs: The provider schema's attributes of its type, by name
        side: before or after, for a finding's words

    Returns:
        Each finding, none when it holds the fact
    """
    if fact["present"] is False:
        return [] if attributes is None else [f"{address} is present, and the intent's fact {side} holds it absent"]
    if attributes is None:
        return [f"{address} is absent, and the intent's fact {side} holds it present"]
    return [
        f"{address} holds {name} other than the intent's fact {side}"
        for name in sorted(fact["attributes"])
        if name not in attributes or not _same_value(attributes[name], fact["attributes"][name], specs.get(name))
    ]


def _intent_pair(intent: dict, release: str, commit: str) -> None:
    """
    An intent is acted on only by a run handed the release and full commit its facts were derived from, so a release
    or a tag that moved since its verify stops the step (Round Table 126, L10).

    Args:
        intent: The intent, its fields checked
        release: The run's release, X.Y.Z
        commit: The run's expected commit

    Raises:
        Refused: When either differs
    """
    if intent["release"] != f"v{release}" or intent["commit"] != commit:
        raise Refused(" ".join((
            f"the intent was derived from {intent['release']} at {intent['commit']}, and this run was handed",
            f"v{release} at {commit}, so it acts on no other release or commit",
        )))


def _step_envelope(environment: str, slots: dict, inputs: dict, resources: dict, output: dict) -> str:
    """
    A rotate step's envelope, enrolled, its pointer and root output the step's own.

    Args:
        environment: The run's environment
        slots: The newest trusted entry's slots
        inputs: The newest trusted entry's inputs
        resources: The pointer the plan's resources carry
        output: The root output the apply writes

    Returns:
        The envelope's text
    """
    return snapshot_envelope(environment, True, output, resources = resources, slots = slots, inputs = inputs)


def rotation_step(
    step: str,
    named: str,
    environment: str,
    data: bytes,
    entries: list[dict],
    verifies: Callable[[dict, str], bool],
    release: str,
    commit: str,
    schema: dict | None = None,
) -> tuple[str, str, str]:
    """
    The snapshot a rotate step's one plan carries and the hold's kind, each step's envelope as the design's 5.15 table
    gives it, once the state and the anchor show the step is the one due for the named entry (the design's 5.6), an
    intent's steps each held to the release and commit its facts were derived from (Round Table 126, L10).

    A checkpoint records an intent appended after the state's head, computed from the applied entry and starting from
    the very state pulled, every resource on applied's pointer and the head the intent, pending. A resumed run finding
    its own intent checkpointed with every address before plans no change and goes on. A phase's apply carries the
    intent's pointer with the output as the checkpoint wrote it, each address at exactly its fact before or its fact
    after, so a partial result a failed apply proved is finished, and an address at neither is the reconciliation's
    (Round Table 129, L3). A confirmation, every address after, makes the intent applied and clears pending, and runs
    again on the intent it applied with the output unchanged, so a lost proof time is proved again (Round Table 131,
    L5). A recorded decision makes a completion, a named input's binding or a retirement the head over applied's
    pointer, never while an intent is pending.

    Args:
        step: checkpoint, apply, confirm or record
        named: The digest of the entry the step acts on, the caller's own
        environment: The run's environment
        data: The pulled state's bytes
        entries: The anchor's entries
        verifies: Whether an entry's attestation verifies, given the entry and its digest
        release: The run's release, X.Y.Z, the one the state's marker names
        commit: The run's expected commit
        schema: The provider schema, None to read no set as one

    Returns:
        The envelope's text, the hold's kind, and one line saying what was read

    Raises:
        Refused: When the step is not the one due, its entry stale, or a field not as frozen
    """
    if step not in ROTATE_STEPS:
        raise Refused(f"the rotate step {step!r} is none of {', '.join(ROTATE_STEPS)}")
    _hex64(named, "named entry")
    state  = _state_of(data, "state")
    stored = anchor_output(state)
    if stored is None:
        raise Refused("the state records no head, so no rotate step runs before the bootstrap is recorded")
    try:
        head_digest    = entry_digest(stored["head"])
        applied_digest = entry_digest(stored["applied"])
    except TypeError:
        raise Refused(f"the state's {ANCHOR_OUTPUT} holds a number that is no whole number") from None
    unsigned, verified, followers = _anchor_index(entries, verifies)
    if head_digest not in unsigned:
        raise Refused("the anchor ends before the state's head, shortened or deleted, so the owner's recovery decides")
    path, _aside = _trusted_path(head_digest, verified, followers)
    newest  = unsigned[path[-1]] if path else stored["head"]
    pointer = _pointer(stored["applied"].get("resources"), "applied entry's pointer")
    # every step's envelope enrolled, its slots and inputs the newest trusted entry's, given its pointer and output
    envelope = functools.partial(
        _step_envelope,
        environment,
        _slots(newest.get("slots"), "newest trusted entry's slots"),
        _inputs(newest.get("inputs"), "newest trusted entry's inputs"),
    )
    if step == "record":
        if stored["pending"]:
            raise Refused(f"the state's head is the pending intent {head_digest}, and no decision is recorded over it")
        if named not in path:
            raise Refused(f"{named} is no trusted entry after the state's head {head_digest}")
        entry = _checked_entry(unsigned[named], environment, "named decision")
        if entry["kind"] not in DECISION_KINDS:
            raise Refused(f"the named entry is a {entry['kind']}, which no recorded decision is")
        output = {"applied": stored["applied"], "head": entry, "pending": False}
        return envelope(pointer, output), "decision", f"the {entry['kind']} {named} recorded as the state's head"
    if step == "checkpoint" and not stored["pending"]:
        if named not in path:
            raise Refused(f"{named} is no trusted entry after the state's head {head_digest}")
        intent = intent_fields(_checked_entry(unsigned[named], environment, "named intent"))
        _intent_pair(intent, release, commit)
        if intent["applied"] != applied_digest:
            raise Refused("the intent was computed from another applied entry, stale, so the driver supersedes it")
        if intent["proof"] != state_digest(data):
            raise Refused("the state moved since the intent's starting proof, stale, so the driver supersedes it")
        output = {"applied": stored["applied"], "head": intent, "pending": True}
        return envelope(pointer, output), "intent", f"the intent {named} checkpointed over {applied_digest}"
    if step == "confirm" and not stored["pending"] and head_digest == named and applied_digest == named:
        # a confirmation whose write landed and whose proof time or proof entry was lost runs again on the intent it
        # applied, every address after, a plan of no changes giving a later and so safe time, by the design's 5.6 and
        # the rows L5 and L10 of Round Table 131
        intent = intent_fields(_checked_entry(stored["head"], environment, "state's applied head"))
        _intent_pair(intent, release, commit)
        found = facts_findings(state, intent["facts"], "after", schema)
        if found:
            cause = "the applied intent's addresses are not every one after, so the recovery decides"
            raise Refused(f"{cause}, " + "; ".join(found))
        return envelope(intent["resources"], stored), "intent", (
            f"the intent {named} confirmed already, every address after, its completion proved again"
        )
    if not stored["pending"] or head_digest != named:
        raise Refused(f"the state's head is not the pending intent {named}, so its checkpoint comes first")
    intent = intent_fields(_checked_entry(stored["head"], environment, "state's pending head"))
    _intent_pair(intent, release, commit)
    if intent["applied"] != applied_digest:
        raise Refused("the pending intent names another applied entry than the state's, so the recovery decides")
    if step == "apply":
        # each address before or after, the transitions not yet applied the plan's to make (Round Table 129, L3)
        sides = fact_sides(state, intent["facts"], schema)
        lost  = sorted(address for address, side in sides.items() if side is None)
        if lost:
            cause = "an address holds neither its fact before nor its fact after, so the reconciliation decides"
            raise Refused(f"{cause}, {', '.join(lost)}")
        done = sum(side == "after" for side in sides.values())
        return envelope(intent["resources"], stored), "intent", (
            f"the intent {named} applied at its own pointer, {done} of {len(sides)} addresses already after"
        )
    side  = "after" if step == "confirm" else "before"
    found = facts_findings(state, intent["facts"], side, schema)
    if found:
        cause = (
            "not every address carries the intent's facts after, so pending stays set"
            if step == "confirm"
            else "the phase's apply left the state partly changed, so the reconciliation decides"
        )
        raise Refused(f"{cause}, " + "; ".join(found))
    if step == "checkpoint":
        # the checkpoint's own output over applied's pointer, a plan of no changes, so a resumed run goes on
        return envelope(pointer, stored), "intent", f"the intent {named} is checkpointed already, its apply next"
    output = {"applied": stored["head"], "head": stored["head"], "pending": False}
    return envelope(intent["resources"], output), "intent", f"the intent {named} confirmed, every address after"


def stored_head_digest(state: dict) -> str:
    """
    The digest of the root output the state records, applied, head and pending whole, the one a backup's must equal.

    Args:
        state: A pulled state

    Returns:
        The sha256 of its canonical JSON, or none when the state records no output
    """
    stored = anchor_output(state)
    return "none" if stored is None else hashlib.sha256(canonical(stored)).hexdigest()


def anchor_public(
    environment: str,
    enrolled: bool,
    contract: int,
    state: dict,
    entries: list[dict],
    verifies: Callable[[dict, str], bool],
) -> tuple[dict[str, str], str]:
    """
    What a scratch recovery's preliminary job hands the scratch job, read where the live backend is mapped and the
    scratch one never is, every value public (the design's 5.7, Round Table 124). The anchor's view of the live state,
    the commitments the scratch connection and the seal key are held to, never the values, and the live head's
    digest, each entry the envelope hands on one the anchor publishes.

    Args:
        environment: The run's environment
        enrolled: Whether the enrollment check found the environment enrolled
        contract: The run contract the release declares
        state: The live state
        entries: The anchor's entries
        verifies: Whether an entry's attestation verifies, given the entry and its digest

    Returns:
        Each output by name, enrolled, envelope, commitments and live_head, and one line saying what was read

    Raises:
        Refused: As ``anchor_view`` refuses, an enrolled live state with no head naming the way on
    """
    if enrolled and anchor_output(state) is None:
        raise Refused(" ".join((
            "the live state records no head, lost or empty, so no backup can be held to it.",
            "Restore the live state by hand first, then the owner's recovery (the design's 5.7)",
        )))
    envelope, account, trusted, unsigned = anchor_view(environment, enrolled, contract, state, entries, verifies)
    stored = anchor_output(state)
    if envelope is not None and stored is not None:
        # after the way out the view reads no anchor, so the entries handed on are looked up in it here
        unsigned = unsigned or _anchor_index(entries, verifies)[0]
        for name in ("applied", "head"):
            _published(stored[name], unsigned, f"state's {name} entry")
    commitments = "none"
    if trusted is not None:
        held        = {name: _commitment(trusted.get(name), f"trusted entry's {name}") for name in HELD_NAMES}
        commitments = canonical(held).decode("ascii")
    outputs = {
        "enrolled": "true" if enrolled else "false",
        "envelope": envelope or "",
        "commitments": commitments,
        "live_head": stored_head_digest(state),
    }
    return outputs, account


def recovery_findings(
    head: dict[str, str],
    *,
    attempt: str,
    contract: int,
    switch: str,
    held: dict[str, bytes],
) -> list[str]:
    """
    The scratch job's hold of what the preliminary job handed it, before any connection (Round Table 124, L3 and L8).
    The run's own attempt, the release's contract and the switch as this job reads them, then the scratch connection
    and the seal key held to the commitments, and an envelope for contract 2, an empty value refused wherever one is
    needed, since GitHub withholds an output that holds a secret's value.

    Args:
        head: The preliminary job's outputs, attempt, contract, enrolled, commitments and envelope
        attempt: This run's attempt
        contract: The run contract the release declares
        switch: The environment's enrollment switch as this job reads it
        held: The scratch connection's and the seal key's exact bytes

    Returns:
        Each finding, none when the scratch job may connect
    """
    if not head.get("attempt") or head["attempt"] != attempt:
        return [f"the live head was read in attempt {head.get('attempt') or 'none'}, this is {attempt}, run it anew"]
    found: list[str] = []
    if head.get("contract") != str(contract):
        found.append("the live head was read for another run contract than the release declares")
    enrolled = "true" if switch else "false"
    if head.get("enrolled") != enrolled:
        found.append("the live head's enrollment differs from the switch as this job reads it")
    commitments = head.get("commitments") or ""
    if not commitments or (enrolled == "true" and commitments == "none"):
        found.append("the live head handed no commitments, an empty or withheld output, so nothing can be held")
    elif commitments != "none":
        try:
            committed = json.loads(commitments)
        except ValueError:
            committed = None
        if not isinstance(committed, dict):
            found.append("the live head's commitments are no JSON object")
        else:
            found.extend(held_findings(committed, held))
    if contract == 2 and not head.get("envelope"):
        found.append("the live head handed contract 2 no envelope, an empty or withheld output")
    if not head.get("live_head"):
        found.append("the live head handed no digest of itself, an empty or withheld output")
    if contract == 1 and head.get("envelope"):
        found.append("the live head handed contract 1 an envelope, which it never reads")
    return found


def _reservation(record: object, now: datetime) -> dict | None:
    """
    A reservation record read as the reader takes it, its run named by digits alone and younger than its bound by
    GitHub's own creation time, any other record skipped as proving nothing.

    Args:
        record: One listed deployment, its id, creation time and payload
        now: The reader's time

    Returns:
        The reservation's id, kind, run and attempt, or None
    """
    payload = record.get("payload") if isinstance(record, dict) else None
    held    = payload.get(RESERVATION_KEY) if isinstance(payload, dict) else None
    if not isinstance(held, dict) or held.get("v") != 1 or held.get("kind") not in RESERVATION_KINDS:
        return None
    run, attempt = held.get("run_id"), held.get("run_attempt")
    if not isinstance(run, str) or not RUN_ID.fullmatch(run) or not isinstance(attempt, str):
        return None
    if not RUN_ID.fullmatch(attempt):
        return None
    created = _parse_time(record.get("created_at"))
    if created is None or created > now or (now - created).total_seconds() > RESERVATION_HOURS * 3600:
        return None
    lapses = (created + timedelta(hours = RESERVATION_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": record.get("id"), "kind": held["kind"], "run": run, "attempt": attempt, "lapses": lapses}


def reservation_runs(records: list[dict], now: datetime) -> list[str]:
    """
    The runs a reader must look up, each one a reservation within its bound names.

    Args:
        records: The environment's listed reservations and claims
        now: The reader's time

    Returns:
        Each run's id, once, in order
    """
    runs = [held["run"] for record in records if (held := _reservation(record, now)) is not None]
    return sorted(set(runs), key = int)


def live_reservations(records: list[dict], runs: dict[str, dict], *, now: datetime, own_run: str) -> list[dict]:
    """
    The reservations live now, each by what GitHub keeps alone. A run GitHub does not return, or whose latest attempt
    is not the one recorded, ends it, and so does a record past its bound. A rotation's lives while its run is not
    complete. A gate's lives while its run is not complete, and after while it ended well and no claim names its run.
    The reader's own run's records are never its own deferral.

    Args:
        records: The environment's listed reservations and claims
        runs: Each looked up run by its id, its status, conclusion and latest attempt, or missing
        now: The reader's time
        own_run: The reader's own run's id

    Returns:
        Each live reservation, its id, kind and run
    """
    # a claim the workflow's own filter reads, its run named as a string, so the two readers agree (Codex's read of
    # 09cd732, finding 5)
    claimed = {
        record["payload"][CLAIM_KEY] for record in records
        if isinstance(record, dict) and isinstance(record.get("payload"), dict)
        and isinstance(record["payload"].get(CLAIM_KEY), str)
    }
    live: list[dict] = []
    for record in records:
        held = _reservation(record, now)
        if held is None or held["run"] == own_run:
            continue
        run = runs.get(held["run"])
        if not isinstance(run, dict) or run.get("missing") or str(run.get("run_attempt")) != held["attempt"]:
            continue
        if held["kind"] == "rotation" and (
            run.get("path") != ROTATION_RUN_PATH or run.get("head_branch") != ROTATION_RUN_BRANCH
        ):
            continue
        going = run.get("status") != "completed"
        if going or (held["kind"] == "gate" and run.get("conclusion") == "success" and held["run"] not in claimed):
            live.append(held)
    return live


def reservation_findings(live: list[dict], defer_to: tuple[str, ...]) -> list[str]:
    """
    A writer's deferral to each live reservation of a kind it defers to, naming its deployment, its run and what ends
    it.

    Args:
        live: The live reservations
        defer_to: The kinds the writer defers to

    Returns:
        Each finding
    """
    ends = {
        "rotation": "its run completes, and cancelling run {run} ends it now",
        "gate": "its deploy claims it or its run fails, and deploying that gate ends it now",
    }
    return [
        " ".join((
            f"deployment {held['id']} reserves the environment for the {held['kind']} of run {held['run']},",
            f"so this run defers until {ends[held['kind']].format(run = held['run'])}, the record lapsing at",
            f"{held['lapses']} at the latest",
        ))
        for held in live if held["kind"] in defer_to
    ]


def _unrecorded(
    environment: str,
    enrolled: bool,
    unsigned: dict[str, dict],
    verified: set[str],
    followers: dict[str | None, list[str]],
) -> tuple[str, str, dict | None]:
    """
    The anchor's check when the state records no head, first use or the bootstrap's recording apply, an environment
    not enrolled alone.

    Args:
        environment: The run's environment
        enrolled: Whether the environment is enrolled
        unsigned: The entries by digest
        verified: The verified digests
        followers: Each digest's followers

    Returns:
        The envelope's text, one line saying what was read, and the bootstrap the connections are held to, None for
        first use

    Raises:
        Refused: Enrolled, or an anchor holding attested entries beyond one bootstrap
    """
    if enrolled:
        raise Refused("the environment is enrolled and its state records no head, so the owner's recovery decides")
    path, _aside = _trusted_path(None, verified, followers)
    if not path and not verified:
        return snapshot_envelope(environment, False, None), "first use, no attested entry and no head", None
    if len(path) == 1 and verified <= set(path) and unsigned[path[0]].get("kind") == "bootstrap":
        boot = _checked_entry(unsigned[path[0]], environment, "bootstrap entry")
        for name in HELD_NAMES:
            _commitment(boot.get(name), f"newest trusted entry's {name}")
        envelope = snapshot_envelope(
            environment,
            False,
            {"applied": boot, "head": boot, "pending": False},
            slots = _slots(boot.get("slots"), "bootstrap entry's slots"),
            inputs = _inputs(boot.get("inputs"), "bootstrap entry's inputs"),
        )
        return envelope, f"the bootstrap's recording apply, its entry {path[0]}", boot
    raise Refused("the environment is not enrolled, its state records no head and its anchor goes beyond one bootstrap")

# ======================================================================================================================
# The rotation's checker (the design's 5.9, Round Table 129)
# ======================================================================================================================

def _state_provider(text: object) -> str | None:
    """
    The provider's source a state's resource names inside provider["..."], the plan's provider_name for it.

    Args:
        text: The resource's provider as the state writes it

    Returns:
        The source, None when it names none
    """
    found = PROVIDER_SOURCE.search(text) if isinstance(text, str) else None
    return found.group(1) if found else None


def _attribute_specs(schema: dict | None, provider: object, kind: object) -> dict:
    """
    The provider schema's attributes of one resource type, by name, none where the schema holds no such type.

    Args:
        schema: The provider schema `terraform providers schema -json` writes, or None
        provider: The provider's source
        kind: The resource type

    Returns:
        Each attribute's schema by its name
    """
    if not isinstance(schema, dict) or not isinstance(provider, str) or not isinstance(kind, str):
        return {}
    providers = schema.get("provider_schemas")
    resources = (providers.get(provider) or {}).get("resource_schemas") if isinstance(providers, dict) else None
    block     = ((resources or {}).get(kind) or {}).get("block") if isinstance(resources, dict) else None
    specs     = (block or {}).get("attributes") if isinstance(block, dict) else None
    return specs if isinstance(specs, dict) else {}


def _set_typed(spec: object) -> bool:
    """
    Whether the provider schema types an attribute a set, of values or of nested objects.

    Args:
        spec: The attribute's schema, or None

    Returns:
        True for a set
    """
    if not isinstance(spec, dict):
        return False
    kind   = spec.get("type")
    nested = spec.get("nested_type")
    return (isinstance(kind, list) and kind[:1] == ["set"]) or (
        isinstance(nested, dict) and nested.get("nesting_mode") == "set"
    )


def _same_value(value: object, expected: object, spec: object) -> bool:
    """
    Whether two values are one, compared as canonical JSON, a set's members in their own canonical order, so a set
    rendered in another order is still the same set (Round Table 129, L7).

    Args:
        value: The value held or planned
        expected: The value a fact names
        spec: The attribute's schema, or None

    Returns:
        True when they are the same
    """
    if _set_typed(spec) and isinstance(value, list) and isinstance(expected, list):
        return sorted(_state_json(item) for item in value) == sorted(_state_json(item) for item in expected)
    return _state_json(value) == _state_json(expected)


def fact_sides(state: dict, facts: dict, schema: dict | None = None) -> dict[str, str | None]:
    """
    Which side of its fact each address the intent's phase changes holds, after where it holds that side, before where
    it holds the other, None where it holds neither.

    Args:
        state: A pulled state
        facts: The intent's facts by address
        schema: The provider schema, or None

    Returns:
        Each address to after, before or None
    """
    held:  dict[str, tuple[dict, dict]] = _instances_with_resources(state)
    sides: dict[str, str | None]        = {}
    for address, pair in facts.items():
        attributes, resource = held.get(address, (None, {}))
        specs = _attribute_specs(schema, _state_provider(resource.get("provider")), resource.get("type"))
        sides[address] = None
        for side in ("after", "before"):
            if not _fact_held_findings(address, pair[side], attributes, specs, side):
                sides[address] = side
                break
    return sides


def _plan_of(data: bytes) -> dict:
    """
    A plan's JSON object as `terraform show -json` writes it, each fraction read exactly as a state's is.

    Args:
        data: The JSON's bytes

    Returns:
        The plan

    Raises:
        Refused: When the bytes are no JSON object, a key comes twice in one of its objects, or it holds NaN or an
            infinity
    """
    try:
        plan = json.loads(
            data.decode("utf-8"),
            object_pairs_hook = _unique_members,
            parse_float = Decimal,
            parse_constant = _no_constant,
        )
    except Refused as exc:
        raise Refused(f"the plan {exc}") from None
    except (UnicodeDecodeError, ValueError):
        raise Refused("the plan is no JSON") from None
    if not isinstance(plan, dict):
        raise Refused("the plan is no JSON object")
    return plan


def _plan_shape_findings(plan: dict, drifts: list | None = None) -> list[str]:
    """
    What no rotate step's plan may hold, whatever its step, an error, a plan left incomplete or deferred, and any
    drift a refresh found, since an unattended run would write an outside change into the state unread (Round Table
    129, L2), but a phase's own transition landed with its answer lost, which its apply judges (Round Table 131, L9).

    Args:
        plan: The plan
        drifts: The drift entries to refuse, the plan's every one when None

    Returns:
        Each finding, names alone
    """
    found: list[str] = []
    if plan.get("errored"):
        found.append("the plan is marked errored")
    if plan.get("complete") is False or plan.get("deferred_changes"):
        found.append("the plan is incomplete, a change deferred")
    for drift in (plan.get("resource_drift") or []) if drifts is None else drifts:
        actions = (drift.get("change") or {}).get("actions") if isinstance(drift, dict) else None
        address = drift.get("address") if isinstance(drift, dict) else None
        found.append(f"{address} drifted from the stored state, {actions}, which no rotate step writes")
    return found


def _rotate_output_findings(
    plan: dict,
    step: str,
    output: dict | None,
    stored: dict | None = None,
) -> list[str]:
    """
    A rotate step's output changes, the anchor's root output moving to exactly the output its snapshot names in a
    checkpoint, a confirmation or a recorded decision, and moving there wherever the stored output is another, so no
    step is returned as done with its output unwritten, and no output changing in a phase's apply, the release marker
    never moving, since the run's release is the marker's (Round Table 126, Round Table 129, L11, Round Table 131, L5).

    Args:
        plan: The plan
        step: The rotate step
        output: The snapshot envelope's output
        stored: The anchor's root output the state holds, None where it holds none

    Returns:
        Each finding, by output name
    """
    found: list[str] = []
    moving = (plan.get("output_changes") or {}).get(ANCHOR_OUTPUT)
    if (
        step != "apply"
        and output is not None
        and stored is not None
        and not _same_json(stored, output)
        and (not isinstance(moving, dict) or moving.get("actions") == ["no-op"])
    ):
        found.append(f"output {ANCHOR_OUTPUT} plans no move, and the rotate step {step} moves it to its snapshot's")
    for name, change in sorted((plan.get("output_changes") or {}).items()):
        actions = change.get("actions") if isinstance(change, dict) else None
        if actions == ["no-op"]:
            continue
        moves = (
            name == ANCHOR_OUTPUT
            and step != "apply"
            and output is not None
            and actions in (["update"], ["create"])
            and _same_json(change.get("after"), output)
            and not change.get("after_unknown")
        )
        if not moves:
            found.append(f"output {name} plans {actions}, which the rotate step {step} does not make")
    return found


def _change_shape_findings(change: dict) -> list[str]:
    """
    What no rotate step's resource change may be at any address, an import, a moved address, a deposed object or a
    replace in either order (Round Table 129, L11).

    Args:
        change: One of the plan's resource changes

    Returns:
        Each finding, by address
    """
    address = change.get("address")
    body    = change.get("change") or {}
    found: list[str] = []
    if body.get("importing"):
        found.append(f"{address} is imported, which no rotate step does")
    if change.get("previous_address") not in (None, address):
        found.append(f"{address} moved from {change.get('previous_address')}, which no rotate step does")
    if change.get("deposed"):
        found.append(f"{address} holds a deposed object, which no rotate step plans")
    if body.get("actions") in (["delete", "create"], ["create", "delete"]):
        found.append(f"{address} is replaced, which no rotate step does")
    return found


def _created_findings(address: str, after_fact: dict, body: dict, specs: dict) -> list[str]:
    """
    A create held to its fact after, every attribute the plan knows named by the fact with its value, a write only
    one aside as null, and an unknown value admitted only at a whole attribute the fact does not name and the provider
    schema marks computed (Round Table 129, L6 and L11).

    Args:
        address: The address
        after_fact: The fact after, present with its attributes
        body: The change's before, after and after_unknown
        specs: The provider schema's attributes of its type, by name

    Returns:
        Each finding, names alone
    """
    after   = body.get("after") if isinstance(body.get("after"), dict) else {}
    unknown = body.get("after_unknown") if isinstance(body.get("after_unknown"), dict) else {}
    named   = after_fact["attributes"]
    found: list[str] = [] if body.get("before") is None else [f"{address} is created over an object it held"]
    for name in sorted(set(after) | set(unknown) | set(named)):
        spec    = specs.get(name)
        flagged = unknown.get(name)
        if name in named:
            if flagged or name not in after or not _same_value(after[name], named[name], spec):
                found.append(f"{address} creates {name} other than the intent's fact after")
        elif flagged:
            computed = isinstance(spec, dict) and spec.get("computed") is True and not spec.get("required")
            if flagged is not True or not computed:
                found.append(f"{address} creates {name} unknown, and only a whole computed attribute may be")
        elif after.get(name) is not None:
            found.append(f"{address} creates {name}, a known attribute the intent's fact after does not name")
    return found


def _updated_findings(address: str, pair: dict, body: dict, specs: dict) -> list[str]:
    """
    An update held to its fact, each attribute the fact names before held there and each named after moving to it,
    every other attribute unchanged, and no value unknown (Round Table 129, L11).

    Args:
        address: The address
        pair: The fact before and after, each present
        body: The change's before, after and after_unknown
        specs: The provider schema's attributes of its type, by name

    Returns:
        Each finding, names alone
    """
    before  = body.get("before") if isinstance(body.get("before"), dict) else {}
    after   = body.get("after") if isinstance(body.get("after"), dict) else {}
    unknown = body.get("after_unknown") if isinstance(body.get("after_unknown"), dict) else {}
    wanted  = (pair["before"]["attributes"], pair["after"]["attributes"])
    found: list[str] = []
    for name in sorted(set(before) | set(after) | set(unknown) | set(wanted[0]) | set(wanted[1])):
        spec = specs.get(name)
        if unknown.get(name):
            found.append(f"{address} updates {name} to a value unknown")
            continue
        if name in wanted[0] and (name not in before or not _same_value(before[name], wanted[0][name], spec)):
            found.append(f"{address} holds {name} other than the intent's fact before")
        if name in wanted[1]:
            if name not in after or not _same_value(after[name], wanted[1][name], spec):
                found.append(f"{address} updates {name} other than the intent's fact after")
        elif not _same_value(before.get(name), after.get(name), spec):
            found.append(f"{address} changes {name}, which the intent's facts do not name")
    return found


def _deleted_findings(address: str, before_fact: dict, body: dict, specs: dict) -> list[str]:
    """
    A delete held to its fact before, each attribute the fact names held by the object deleted and nothing after.

    Args:
        address: The address
        before_fact: The fact before, present with its attributes
        body: The change's before and after
        specs: The provider schema's attributes of its type, by name

    Returns:
        Each finding, names alone
    """
    before = body.get("before") if isinstance(body.get("before"), dict) else {}
    found: list[str] = [] if body.get("after") is None else [f"{address} is deleted and still holds an object after"]
    for name in sorted(before_fact["attributes"]):
        if name not in before or not _same_value(before[name], before_fact["attributes"][name], specs.get(name)):
            found.append(f"{address} deletes an object holding {name} other than the intent's fact before")
    return found


def _landed_findings(address: str, pair: dict, drift: dict, side: str | None, specs: dict) -> list[str]:
    """
    A drift at an address the pending intent's phase changes, admitted in a phase's apply only as that phase's own
    update or delete landed in the provider with its answer lost, the stored object at exactly its fact before, the
    refreshed one at exactly its fact after or gone where the fact after is absent, and every attribute the facts do
    not name unchanged. A write only version is never refreshed, so a secret's update never lands this way and is
    written again by the plan (Round Table 131, L9 and L11, the owner's "Admit in the apply (Recommended)" of
    2026-12-06, reopening the refusal of all drift of 2026-12-04 for this case alone).

    Args:
        address: The address
        pair: The intent's fact before and after there
        drift: The plan's drift entry at the address
        side: The side the stored state holds, after, before or None
        specs: The provider schema's attributes of its type, by name

    Returns:
        Each finding, names alone, none when the drift is the phase's own transition landed
    """
    body    = drift.get("change") if isinstance(drift.get("change"), dict) else {}
    actions = body.get("actions")
    before  = body.get("before")
    after   = body.get("after")
    if drift.get("deposed") or side != "before" or not isinstance(before, dict):
        return [f"{address} drifted from the stored state, {actions}, which is no transition of its phase landed"]
    found = _fact_held_findings(address, pair["before"], before, specs, "before")
    if pair["after"]["present"] is False:
        if actions != ["delete"] or after is not None:
            found.append(f"{address} drifted {actions}, and its transition is a delete")
        return found
    if actions != ["update"] or not isinstance(after, dict):
        return found + [f"{address} drifted {actions}, and its transition is an update"]
    found.extend(_fact_held_findings(address, pair["after"], after, specs, "after"))
    named = set(pair["before"]["attributes"]) | set(pair["after"]["attributes"])
    for name in sorted((set(before) | set(after)) - named):
        if not _same_value(before.get(name), after.get(name), specs.get(name)):
            found.append(f"{address} drifted {name}, which the intent's facts do not name")
    return found


def _transition_findings(address: str, pair: dict, side: str | None, change: dict | None, specs: dict) -> list[str]:
    """
    One address a phase changes held to its transition, a no op where the state holds its fact after already, its
    exact create, update or delete where the state holds its fact before, and the reconciliation's where it holds
    neither (Round Table 129, L3 and L11).

    Args:
        address: The address
        pair: The intent's fact before and after there
        side: The side the state holds, after, before or None
        change: The plan's change at the address, None when it plans none
        specs: The provider schema's attributes of its type, by name

    Returns:
        Each finding, names alone
    """
    actions = (change.get("change") or {}).get("actions") if change else None
    if side is None:
        return [f"{address} holds neither the intent's fact before nor its fact after, so the reconciliation decides"]
    if side == "after":
        quiet = actions is None or actions in QUIET_ACTIONS
        return [] if quiet else [f"{address} holds the intent's fact after already and plans {actions}"]
    expected = TRANSITION_ACTIONS[(pair["before"]["present"], pair["after"]["present"])]
    if actions != expected:
        return [f"{address} plans {actions or 'nothing'}, and its transition is {expected}"]
    body = change.get("change") or {}
    if expected == ["create"]:
        return _created_findings(address, pair["after"], body, specs)
    if expected == ["delete"]:
        return _deleted_findings(address, pair["before"], body, specs)
    return _updated_findings(address, pair, body, specs)


def rotate_proved_findings(state: dict, output: dict | None) -> list[str]:
    """
    The rotate step's postcondition, the anchor's root output the state holds after the apply exactly the output its
    snapshot named, read before the step returns what it proved, so no head and no proof time is returned for an
    output the apply did not write (Round Table 131, L5).

    Args:
        state: The state pulled after the apply
        output: The snapshot envelope's output, None when the run handed none

    Returns:
        The finding, none when the state holds the snapshot's output
    """
    if output is None:
        return ["the run handed no snapshot, so the rotate step proves nothing"]
    stored = anchor_output(state)
    if stored is None or not _same_json(stored, output):
        return [f"the state's {ANCHOR_OUTPUT} after the apply is not the output the step's snapshot named"]
    return []


def rotate_summary_lines(state: dict, step: str, schema: dict | None = None) -> list[str]:
    """
    What a rotate step's failed apply leaves to do, for the run's summary, the next rotate run finishing it and never
    an older release, which the rotate mode refuses, and for a phase's apply each address its intent creates that the
    state still lacks with the public attributes its fact after names, so a variable the provider took and the state
    lacks is found and deleted by the owner, that one object, before the next run creates it (Round Table 131, L15,
    the owner's "Refuse, you delete it (Recommended)" of 2026-12-06).

    Args:
        state: The state pulled after the failed apply
        step: The rotate step
        schema: The provider schema, None to name the addresses alone

    Returns:
        The summary's lines, markdown, names and public attributes alone, never a sensitive or write only value
    """
    head   = (
        f"**The rotate step {step} failed.** Nothing is rolled back. The next rotate run of the same step reads the "
        "state again and finishes it, never an older release, which the rotate mode refuses."
    )
    lines  = [head]
    stored = anchor_output(state)
    if step != "apply" or stored is None or not stored["pending"]:
        return lines
    held = _instances_with_resources(state)
    for address, pair in sorted(intent_fields(stored["head"])["facts"].items()):
        if pair["before"]["present"] or not pair["after"]["present"] or address in held:
            continue
        said = (
            f"- `{address}` is created by this phase and absent from the state. If the next run fails on the "
            "provider's conflict, the provider took the create and lost its answer, so delete that one object there, "
            "and the next rotate run creates it."
        )
        lines.append(said)
        specs = _plan_resource_specs(schema, address)
        for name, value in sorted(pair["after"]["attributes"].items()):
            spec = specs.get(name)
            if not isinstance(spec, dict) or spec.get("sensitive") or spec.get("write_only"):
                continue
            if isinstance(value, str) or (isinstance(value, list) and all(isinstance(item, str) for item in value)):
                lines.append(f"  - {name} {json.dumps(value, ensure_ascii = True)}")
    return lines


def _plan_resource_specs(schema: dict | None, address: str) -> dict:
    """
    The provider schema's attributes of the one resource type an address names, when exactly one provider holds that
    type, none otherwise, so a summary names no attribute it cannot classify.

    Args:
        schema: The provider schema, or None
        address: A resource instance's address, its type the step before its name once every index is left out, a
            module's among them

    Returns:
        Each attribute's schema by its name
    """
    providers = schema.get("provider_schemas") if isinstance(schema, dict) else None
    if not isinstance(providers, dict):
        return {}
    steps = re.sub(r'\["(?:[^"\\]|\\.)*"\]|\[\d+\]', "", address).split(".")
    kind  = steps[-2] if len(steps) >= 2 else ""
    found = [source for source, held in providers.items() if kind in ((held or {}).get("resource_schemas") or {})]
    return _attribute_specs(schema, found[0], kind) if len(found) == 1 else {}


def rotation_plan_findings(
    plan: dict,
    step: str,
    state: dict,
    output: dict | None,
    schema: dict | None = None,
) -> list[str]:
    """
    The rotation's checker, a rotate step's plan held to exactly what its step makes, read from the JSON decoded from
    the saved binary before any release script reads it (the design's 5.9, Round Table 129).

    In every step it refuses an errored or incomplete plan, any drift, an import, a moved address, a deposed object
    and a replace. A checkpoint, a confirmation and a recorded decision change no resource, the anchor's root output
    moving to exactly the output their snapshot names. A phase's apply changes no output, and at each address the
    pending intent's phase changes it makes exactly the transition not yet applied, every other address quiet, the held
    ones among them. A phase's apply alone admits a drift at such an address that is the phase's own transition landed
    with its answer lost, the address then judged after (Round Table 131, L9).

    Args:
        plan: The plan as `terraform show -json` writes it
        step: The rotate step, checkpoint, apply, confirm or record
        state: The state pulled under the group before the plan
        output: The snapshot envelope's output, the root output the step's apply writes
        schema: The provider schema `terraform providers schema -json` writes, or None

    Returns:
        One finding per fault, names alone and never a value

    Raises:
        Refused: When the step is none of the rotate mode's, or a phase's apply finds no pending intent at the head
    """
    if step not in ROTATE_STEPS:
        raise Refused(f"the rotate step {step!r} is none of {', '.join(ROTATE_STEPS)}")
    stored = anchor_output(state)
    facts: dict = {}
    if step == "apply":
        if stored is None or not stored["pending"]:
            raise Refused("the state's head is no pending intent, so no phase is applied")
        facts = intent_fields(stored["head"])["facts"]
    sides = fact_sides(state, facts, schema)
    # a drift at an address the phase changes is judged as its transition landed, the first at each address, and
    # every other drift refused
    landed: dict[str, list[str]] = {}
    drifts: list                 = []
    for drift in plan.get("resource_drift") or []:
        address = drift.get("address") if isinstance(drift, dict) else None
        if address in facts and address not in landed:
            specs = _attribute_specs(schema, drift.get("provider_name"), drift.get("type"))
            landed[address] = _landed_findings(address, facts[address], drift, sides[address], specs)
        else:
            drifts.append(drift)
    found = _plan_shape_findings(plan, drifts) + _rotate_output_findings(plan, step, output, stored)
    for address, refused in sorted(landed.items()):
        found.extend(refused)
        if not refused:
            sides[address] = "after"
    changes: dict[str, dict] = {}
    for change in plan.get("resource_changes") or []:
        if not isinstance(change, dict):
            raise Refused("the plan holds a resource change that is no object")
        found.extend(_change_shape_findings(change))
        address = change.get("address")
        actions = (change.get("change") or {}).get("actions")
        if change.get("deposed"):
            continue
        if address in facts:
            changes[address] = change
        elif actions not in QUIET_ACTIONS:
            found.append(f"{address} plans {actions}, and the rotate step {step} changes no address but its phase's")
    for address in sorted(facts):
        if landed.get(address):
            continue
        change = changes.get(address)
        specs  = _attribute_specs(schema, (change or {}).get("provider_name"), (change or {}).get("type"))
        found.extend(_transition_findings(address, facts[address], sides[address], change, specs))
    return found

# ======================================================================================================================
# CLI
# ======================================================================================================================

def _read_json(path: str) -> dict:
    """
    A file's JSON object.

    Args:
        path: The file

    Returns:
        The object

    Raises:
        Refused: When the file cannot be read as a JSON object
    """
    try:
        with open(path, encoding = "utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise Refused(f"{path} cannot be read as JSON, {exc.__class__.__name__}") from None
    if not isinstance(data, dict):
        raise Refused(f"{path} holds no JSON object")
    return data


def _write_output(name: str, value: str) -> None:
    """
    Write one step output when the job has an output file.

    Args:
        name: The output's name
        value: Its value, no secret
    """
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding = "utf-8") as output:
            output.write(f"{name}={value}\n")


def _report(found: list[str], what: str) -> int:
    """
    Print each finding and the verdict, and answer the exit code.

    Args:
        found: The findings, no secret in any
        what: The check's name

    Returns:
        0 with none, 1 with any
    """
    for line in found:
        print(f"ERROR: {line}")
    print(f"==> {what} " + (f"FAILED, {len(found)} findings" if found else "PASSED"))
    return 1 if found else 0


def parse_cli_args(argv: list[str] | None = None) -> argparse.Namespace:
    """
    Parse the subcommand and its flags.

    Args:
        argv: The CLI arguments, None for the process's own

    Returns:
        The parsed namespace
    """
    parser = argparse.ArgumentParser(description = "The reusable terraform workflow's generic helpers.")
    sub    = parser.add_subparsers(dest = "command", required = True)

    quiet_cmd = sub.add_parser("no-changes", help = "check a plan is a plan of no changes")
    quiet_cmd.add_argument("--plan", required = True)
    quiet_cmd.add_argument("--release", required = True)
    quiet_cmd.add_argument("--snapshot", default = None)

    diff_cmd = sub.add_parser("differences", help = "list each change and drifted address, names alone")
    diff_cmd.add_argument("--plan", required = True)
    diff_cmd.add_argument("--release", required = True)
    diff_cmd.add_argument("--snapshot", default = None)

    seal_cmd = sub.add_parser("seal", help = "seal the gate's plan manifest")
    seal_cmd.add_argument("--fields", required = True)
    seal_cmd.add_argument("--out", required = True)
    seal_cmd.add_argument("--key-env", default = "TF_MANIFEST_KEY")

    verify_cmd = sub.add_parser("verify", help = "verify the gate's plan manifest")
    verify_cmd.add_argument("--manifest", required = True)
    verify_cmd.add_argument("--expected", required = True)
    verify_cmd.add_argument("--floor", required = True)
    verify_cmd.add_argument("--max-age-hours", type = int, default = DEFAULT_MAX_AGE_HOURS)
    verify_cmd.add_argument("--key-env", default = "TF_MANIFEST_KEY")

    version_cmd = sub.add_parser("seal-version", help = "check the manifest's seal and floor, write its Terraform")
    version_cmd.add_argument("--manifest", required = True)
    version_cmd.add_argument("--floor", required = True)
    version_cmd.add_argument("--key-env", default = "TF_MANIFEST_KEY")

    least_cmd = sub.add_parser("at-least", help = "check a version is at or above a floor")
    least_cmd.add_argument("--version", required = True)
    least_cmd.add_argument("--floor", required = True)
    least_cmd.add_argument("--what", default = "the version")

    identity_cmd = sub.add_parser("identity", help = "print a backend's identity from a named variable's string")
    identity_cmd.add_argument("--env-var", required = True)
    identity_cmd.add_argument("--schema", required = True)

    push_cmd = sub.add_parser("bind-push", help = "bind a repair's forced push to what was reviewed")
    push_cmd.add_argument("--candidate", required = True)
    push_cmd.add_argument("--live", required = True)
    push_cmd.add_argument("--candidate-sha256", required = True)
    push_cmd.add_argument("--live-sha256", required = True)
    push_cmd.add_argument("--lineage", required = True)
    push_cmd.add_argument("--serial", required = True)
    push_cmd.add_argument("--named-release", default = "")

    secrets_cmd = sub.add_parser("secrets-file", help = "write the inherited secrets less the named ones to a file")
    secrets_cmd.add_argument("--env-var", default = "SECRETS_JSON")
    secrets_cmd.add_argument("--out", required = True)
    secrets_cmd.add_argument("--drop", action = "append", default = [])

    digest_cmd = sub.add_parser("state-digest", help = "print a pulled state's canonical sha256, lineage and serial")
    digest_cmd.add_argument("--state", required = True)
    digest_cmd.add_argument("--expect", default = None)

    record_cmd = sub.add_parser("record-seal", help = "write the deployment that records a proven state, sealed")
    record_cmd.add_argument("--state", required = True)
    record_cmd.add_argument("--environment", required = True)
    record_cmd.add_argument("--identity", required = True)
    record_cmd.add_argument("--release", required = True)
    record_cmd.add_argument("--commit", required = True)
    record_cmd.add_argument("--kind", required = True)
    record_cmd.add_argument("--out", required = True)
    record_cmd.add_argument("--key-env", default = "TF_MANIFEST_KEY")

    check_cmd = sub.add_parser("record-check", help = "check the stored state is the newest sealed record's")
    check_cmd.add_argument("--records", required = True)
    check_cmd.add_argument("--state", required = True)
    check_cmd.add_argument("--environment", required = True)
    check_cmd.add_argument("--identity", required = True)
    check_cmd.add_argument("--key-env", default = "TF_MANIFEST_KEY")
    check_how = check_cmd.add_mutually_exclusive_group()
    check_how.add_argument("--explain", action = "store_true")
    check_how.add_argument("--certify", action = "store_true")

    rotate_marker_cmd = sub.add_parser("rotate-marker", help = "write the marker a rotate apply posts before it writes")
    rotate_marker_cmd.add_argument("--state", required = True)
    rotate_marker_cmd.add_argument("--environment", required = True)
    rotate_marker_cmd.add_argument("--step", required = True)
    rotate_marker_cmd.add_argument("--entry", required = True)
    rotate_marker_cmd.add_argument("--commit", required = True)
    rotate_marker_cmd.add_argument("--out", required = True)
    rotate_marker_cmd.add_argument("--key-env", default = "TF_MANIFEST_KEY")

    rotate_runs_cmd = sub.add_parser("rotate-runs", help = "name the rotate applies that may have written the state")
    rotate_runs_cmd.add_argument("--markers", required = True)
    rotate_runs_cmd.add_argument("--records", required = True)
    rotate_runs_cmd.add_argument("--environment", required = True)
    rotate_runs_cmd.add_argument("--key-env", default = "TF_MANIFEST_KEY")
    runs_how = rotate_runs_cmd.add_mutually_exclusive_group(required = True)
    runs_how.add_argument("--list-runs", default = None)
    runs_how.add_argument("--jobs", default = None)

    contract_cmd = sub.add_parser("contract", help = "hold the release to a run contract this workflow supports")
    contract_cmd.add_argument("--root", default = ".")
    contract_cmd.add_argument("--release", required = True)

    run_contract_cmd = sub.add_parser("run-contract", help = "read the release's run contract, 1 or 2, as an output")
    run_contract_cmd.add_argument("--root", default = ".")
    run_contract_cmd.add_argument("--release", required = True)

    enroll_cmd = sub.add_parser("enrollment", help = "hold the live backend credential to the enrollment switch")
    enroll_cmd.add_argument("--switch-env", required = True)
    enroll_cmd.add_argument("--credential-env", default = "PG_CONN_STR")
    enroll_cmd.add_argument("--records", required = True)

    anchor_cmd = sub.add_parser("anchor", help = "read the anchor from the state's head and write the snapshot")
    anchor_cmd.add_argument("--records", required = True)
    anchor_cmd.add_argument("--jwks", required = True)
    anchor_cmd.add_argument("--state", required = True)
    anchor_cmd.add_argument("--environment", required = True)
    anchor_cmd.add_argument("--enrolled", choices = ("true", "false"), required = True)
    anchor_cmd.add_argument("--contract", type = int, required = True)
    anchor_cmd.add_argument("--out", required = True)
    anchor_cmd.add_argument("--scratch-env", default = "TF_STATE_RECOVERY_CONN_STR")
    anchor_cmd.add_argument("--seal-key-env", default = "TF_MANIFEST_KEY")
    anchor_cmd.add_argument("--writes", choices = ("true", "false", "certify"), default = "false")
    anchor_cmd.add_argument("--rotate-step", choices = ROTATE_STEPS, default = None)
    anchor_cmd.add_argument("--rotate-entry", default = "")
    anchor_cmd.add_argument("--release", default = "")
    anchor_cmd.add_argument("--commit", default = "")
    anchor_cmd.add_argument("--schema", default = None)

    check_rotate_cmd = sub.add_parser("rotate-check", help = "hold a rotate step's plan to exactly what its step makes")
    check_rotate_cmd.add_argument("--plan", required = True)
    check_rotate_cmd.add_argument("--state", required = True)
    check_rotate_cmd.add_argument("--step", choices = ROTATE_STEPS, required = True)
    check_rotate_cmd.add_argument("--snapshot", required = True)
    check_rotate_cmd.add_argument("--schema", required = True)

    proved_cmd = sub.add_parser("rotate-proved", help = "hold the state after a rotate step to its snapshot's output")
    proved_cmd.add_argument("--state", required = True)
    proved_cmd.add_argument("--snapshot", required = True)

    rotate_summary_cmd = sub.add_parser("rotate-summary", help = "write what a rotate step's failed apply leaves to do")
    rotate_summary_cmd.add_argument("--state", required = True)
    rotate_summary_cmd.add_argument("--step", choices = ROTATE_STEPS, required = True)
    rotate_summary_cmd.add_argument("--schema", default = None)

    marker_cmd = sub.add_parser("marker", help = "hold the state's release marker to the release the caller resolved")
    marker_cmd.add_argument("--state", required = True)
    marker_cmd.add_argument("--release", required = True)

    public_cmd = sub.add_parser("anchor-public", help = "read the live anchor and write a recovery's public values")
    public_cmd.add_argument("--records", required = True)
    public_cmd.add_argument("--jwks", required = True)
    public_cmd.add_argument("--state", required = True)
    public_cmd.add_argument("--environment", required = True)
    public_cmd.add_argument("--enrolled", choices = ("true", "false"), required = True)
    public_cmd.add_argument("--contract", type = int, required = True)

    hold_cmd = sub.add_parser("recovery-hold", help = "hold a scratch recovery to the live head's public values")
    hold_cmd.add_argument("--contract", type = int, required = True)
    hold_cmd.add_argument("--switch-env", required = True)
    hold_cmd.add_argument("--out", required = True)
    hold_cmd.add_argument("--scratch-env", default = "PG_CONN_STR")
    hold_cmd.add_argument("--seal-key-env", default = "TF_MANIFEST_KEY")

    head_cmd = sub.add_parser("head-digest", help = "print a state's recorded head's digest, held to one expected")
    head_cmd.add_argument("--state", required = True)
    head_cmd.add_argument("--expect", default = None)
    head_cmd.add_argument("--for", dest = "purpose", choices = ("candidate", "write"), default = "candidate")
    head_cmd.add_argument("--entry", action = "store_true")

    reserve_cmd = sub.add_parser("reservations", help = "list the runs to look up, or defer to a live reservation")
    reserve_cmd.add_argument("--deployments", required = True)
    reserve_cmd.add_argument("--list-runs", default = None, metavar = "OUT")
    reserve_cmd.add_argument("--runs", default = None)
    reserve_cmd.add_argument("--defer-to", action = "append", choices = RESERVATION_KINDS, default = [])
    reserve_cmd.add_argument("--own-run", default = "")

    held_cmd = sub.add_parser("held-versions", help = "write the versions the state holds, the hold's variable")
    held_cmd.add_argument("--state", required = True)
    held_cmd.add_argument("--out", required = True)
    return parser.parse_args(argv)


def _record_check_command(args: argparse.Namespace) -> int:
    """
    The record-check command. The stored state held to the newest sealed record, and with --explain, a rotate apply's
    or confirmation's, a state no record names admitted by the newest record's frame or sent to the owner's named
    certification, and with --certify, the owner's certification, let through while an intent is pending only where
    no record names the stored state (Round Table 131).

    Args:
        args: The parsed arguments

    Returns:
        0 when the run goes on, 1 when it stops
    """
    data    = Path(args.state).read_bytes()
    common  = {
        "state_data": data,
        "repository": os.environ.get("GITHUB_REPOSITORY", ""),
        "environment": args.environment,
        "backend_identity": args.identity,
    }
    records = _read_records(args.records)
    key     = os.environ.get(args.key_env, "")
    found   = record_findings(records, key, **common)
    if args.certify:
        stored = anchor_output(_state_of(data, "stored state"))
        if stored is None or not stored["pending"]:
            print("==> no intent is pending, so the named certification runs as before")
            return 0
        if not found:
            print("ERROR: a record names the stored state, so nothing is certified while the intent is pending")
            return 1
        print("==> the stored state is no record's while the intent is pending, so the owner's certification runs")
        _write_output("pending", "true")
        return 0
    if found and args.explain:
        unexplained = explained_findings(records, key, **common)
        if not unexplained:
            print("==> the newest record does not name the stored state, and its frame or rest explains it")
            return 0
        for line in found + unexplained:
            print(f"ERROR: {line}")
        digest = state_digest(data)
        print(f"==> the owner's named certification of {digest} records it, once the run below that wrote it is read")
        return 1
    return _report(found, "Proof record check")


def _rotate_runs_command(args: argparse.Namespace) -> int:
    """
    The rotate-runs command, the runs to look up written first, so a failed listing names none, and then each rotate
    apply that may have written the stored state with how GitHub says its steps ended.

    Args:
        args: The parsed arguments

    Returns:
        0, the lines being the owner's to read
    """
    runs = marker_runs(
        [{"id": item.get("id"), "marker": item.get("marker")} for item in _read_records(args.markers)],
        _read_records(args.records),
        os.environ.get(args.key_env, ""),
        repository = os.environ.get("GITHUB_REPOSITORY", ""),
        environment = args.environment,
        own_run = os.environ.get("GITHUB_RUN_ID", ""),
    )
    if args.list_runs is not None:
        # one id a line ending in a newline alone on every platform, so the shell's read takes digits and nothing else
        lines = "".join(f"{fields['run_id']}\n" for fields in runs)
        Path(args.list_runs).write_text(lines, encoding = "ascii", newline = "\n")
        return 0
    for line in marker_run_lines(runs, _read_records(args.jobs), os.environ.get("GITHUB_REPOSITORY", "")):
        print(f"==> {line}")
    return 0


def _anchor_public_command(args: argparse.Namespace) -> int:
    """
    The anchor-public command, the live anchor read and the recovery's public values written as the step's outputs.

    Args:
        args: The parsed arguments

    Returns:
        0 when written, 2 on a refusal
    """
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if not repository:
        print("REFUSED: GITHUB_REPOSITORY names no repository")
        return 2
    entries = anchor_entries(anchor_records(args.records))
    keys    = jwks_keys(_read_json(args.jwks)) if any(carries_token(entry) for entry in entries) else {}
    data    = Path(args.state).read_bytes()
    state   = _state_of(data, "state") if data.strip() else {}
    outputs, account = anchor_public(
        args.environment,
        args.enrolled == "true",
        args.contract,
        state,
        entries,
        functools.partial(_attested, keys = keys, repository = repository),
    )
    print(f"==> {account}")
    for name, value in outputs.items():
        _write_output(name, value)
    print(f"==> the live head {outputs['live_head']}, enrolled {outputs['enrolled']}, handed on as public values")
    return 0


def _reservations_command(args: argparse.Namespace) -> int:
    """
    The reservations command, the runs a reader looks up printed one a line, or the writer held to every live
    reservation of a kind it defers to.

    Args:
        args: The parsed arguments

    Returns:
        0 when listed or nothing live is deferred to, 1 on a deferral, 2 on a refusal

    Raises:
        Refused: When the looked up runs are not given, or a file cannot be read
    """
    now     = datetime.now(timezone.utc)
    records = anchor_records(args.deployments)
    if args.list_runs is not None:
        # one id a line ending in a newline alone on every platform, so the shell's read takes digits and nothing else
        runs = reservation_runs(records, now)
        Path(args.list_runs).write_text("".join(f"{run}\n" for run in runs), encoding = "ascii", newline = "\n")
        print(f"==> {len(runs)} runs to look up")
        return 0
    if args.runs is None:
        raise Refused("the looked up runs are not given")
    runs = {str(run.get("id")): run for run in anchor_records(args.runs) if isinstance(run, dict)}
    # a run asked for and not answered, or answered without its status or attempt, stops the writer, only GitHub's
    # own 404 ending a record (Codex's read of 09cd732, finding 2)
    for wanted in reservation_runs(records, now):
        answer = runs.get(wanted)
        if answer is None:
            raise Refused(f"run {wanted} a reservation names was not looked up, so nothing can be read live")
        if not answer.get("missing") and (answer.get("status") is None or answer.get("run_attempt") is None):
            raise Refused(f"run {wanted} was answered without its status or attempt, so nothing can be read live")
    live = live_reservations(records, runs, now = now, own_run = args.own_run)
    for held in live:
        print(f"==> deployment {held['id']} reserves the environment for the {held['kind']} of run {held['run']}")
    return _report(reservation_findings(live, tuple(args.defer_to)), "Deferral to a live reservation")


def _recovery_hold_command(args: argparse.Namespace) -> int:
    """
    The recovery-hold command, the preliminary job's outputs read from HEAD_ATTEMPT, HEAD_CONTRACT, HEAD_ENROLLED,
    HEAD_COMMITMENTS and HEAD_ENVELOPE, never an argument, held before any connection, and contract 2's envelope written
    where its preflight reads it.

    Args:
        args: The parsed arguments

    Returns:
        0 when the scratch job may connect, 1 on a finding, 2 on a refusal
    """
    head  = {name: os.environ.get(f"HEAD_{name.upper()}", "") for name in RECOVERY_OUTPUTS}
    held  = {
        "scratch": os.environ.get(args.scratch_env, "").encode("utf-8"),
        "seal_key": os.environ.get(args.seal_key_env, "").encode("utf-8"),
    }
    found = recovery_findings(
        head,
        attempt = os.environ.get("GITHUB_RUN_ATTEMPT", ""),
        contract = args.contract,
        switch = os.environ.get(args.switch_env, ""),
        held = held,
    )
    code  = _report(found, "The scratch recovery held to the live head, before any connection")
    if code == 0 and args.contract == 2:
        Path(args.out).write_text(head["envelope"], encoding = "ascii")
        print(f"==> the live envelope written, {args.out}")
    return code


def _attested(entry: dict, digest: str, keys: dict[str, tuple[int, int]], repository: str) -> bool:
    """
    Whether an entry carries an attestation that verifies.

    Args:
        entry: The entry
        digest: Its digest
        keys: GitHub's published signing keys
        repository: The caller's repository

    Returns:
        Whether it verifies
    """
    return carries_token(entry) and not attestation_findings(entry[ENTRY_UNSIGNED_SKIP], digest, keys, repository)


def main(argv: list[str] | None = None) -> int:
    """
    Run one subcommand.

    Args:
        argv: The CLI arguments, None for the process's own

    Returns:
        0 when the check passes, 1 when it finds anything, 2 on a refusal
    """
    args = parse_cli_args(argv)
    try:
        if args.command == "no-changes":
            anchor = snapshot_output(args.snapshot)
            return _report(no_change_findings(_read_json(args.plan), args.release, anchor), "Plan of no changes")
        if args.command == "differences":
            listed = differences(_read_json(args.plan), args.release, snapshot_output(args.snapshot))
            for line in listed:
                print(line)
            print(f"==> {len(listed)} differences from the stored state and the configuration")
            return 0
        if args.command == "seal":
            sealed = seal(_read_json(args.fields), os.environ.get(args.key_env, ""))
            Path(args.out).write_text(json.dumps(sealed, indent = 2, sort_keys = True) + "\n", encoding = "utf-8")
            print(f"==> Manifest sealed, {args.out}")
            return 0
        if args.command == "verify":
            manifest = _read_json(args.manifest)
            found    = verify(
                manifest,
                os.environ.get(args.key_env, ""),
                _read_json(args.expected),
                datetime.now(timezone.utc),
                floor = args.floor,
                max_age_hours = args.max_age_hours,
            )
            code     = _report(found, "Manifest check")
            if code == 0:
                _write_output("terraform_version", verified_terraform_version(manifest))
            return code
        if args.command == "seal-version":
            manifest = _read_json(args.manifest)
            found    = seal_findings(manifest, os.environ.get(args.key_env, ""), floor = args.floor)
            code     = _report(found, "Manifest seal")
            if code == 0:
                _write_output("terraform_version", verified_terraform_version(manifest))
            return code
        if args.command == "at-least":
            # a leading v is the tag's spelling of the same version
            version = args.version[1:] if args.version.startswith("v") else args.version
            if version_tuple(version) < version_tuple(args.floor):
                print(f"ERROR: {args.what} {version} is below {args.floor}")
                return 1
            print(f"==> {args.what} {version} is at or above {args.floor}")
            return 0
        if args.command == "bind-push":
            found = bind_push_findings(
                Path(args.candidate).read_bytes(),
                Path(args.live).read_bytes(),
                candidate_sha256 = args.candidate_sha256,
                live_sha256 = args.live_sha256,
                lineage = args.lineage,
                serial = args.serial,
                named_release = args.named_release,
            )
            return _report(found, "Forced push binding")
        if args.command == "secrets-file":
            try:
                bundle = json.loads(os.environ.get(args.env_var, ""))
            except ValueError:
                print(f"REFUSED: {args.env_var} holds no JSON")
                return 2
            kept = filtered_secrets(bundle, args.drop)
            # created for its owner alone, the runner's other users never reading it
            handle = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(handle, "w", encoding = "utf-8") as out:
                json.dump(kept, out)
            dropped = sorted(name for name in args.drop if name in bundle)
            print(f"==> {len(kept)} secrets handed on, dropped {', '.join(dropped) or 'none'}")
            return 0
        if args.command == "state-digest":
            # the named digest is the dispatch's input, so it is checked before anything prints
            data  = Path(args.state).read_bytes()
            found = None if args.expect is None else named_digest_findings(data, args.expect)
            state = _state_of(data, "state")
            print(f"sha256 {state_digest(data)} lineage {state['lineage']} serial {state['serial']}")
            return 0 if found is None else _report(found, "Named digest check")
        if args.command == "record-seal":
            fields = record_fields(
                Path(args.state).read_bytes(),
                repository = os.environ.get("GITHUB_REPOSITORY", ""),
                environment = args.environment,
                backend_identity = args.identity,
                release = args.release,
                commit = args.commit,
                kind = args.kind,
                run_id = os.environ.get("GITHUB_RUN_ID", ""),
                run_attempt = os.environ.get("GITHUB_RUN_ATTEMPT", ""),
                now = datetime.now(timezone.utc),
            )
            body   = {
                "ref": args.commit,
                "environment": args.environment,
                "auto_merge": False,
                "required_contexts": [],
                "production_environment": args.environment == "prod",
                "description": f"terraform proof record, {args.kind}, serial {fields['serial']}",
                "payload": {RECORD_TYPE: seal(fields, os.environ.get(args.key_env, ""))},
            }
            Path(args.out).write_text(json.dumps(body, sort_keys = True) + "\n", encoding = "utf-8")
            print(f"==> Proof record sealed, {args.kind}, sha256 {fields['state_sha256']} serial {fields['serial']}")
            return 0
        if args.command == "record-check":
            return _record_check_command(args)
        if args.command == "rotate-marker":
            fields = marker_fields(
                Path(args.state).read_bytes(),
                repository = os.environ.get("GITHUB_REPOSITORY", ""),
                environment = args.environment,
                step = args.step,
                entry = args.entry,
                run_id = os.environ.get("GITHUB_RUN_ID", ""),
                run_attempt = os.environ.get("GITHUB_RUN_ATTEMPT", ""),
                now = datetime.now(timezone.utc),
            )
            body   = {
                "ref": args.commit,
                "environment": args.environment,
                "auto_merge": False,
                "required_contexts": [],
                "production_environment": args.environment == "prod",
                "description": f"terraform rotate apply, {args.step}, run {fields['run_id']}",
                "payload": {MARKER_TYPE: seal(fields, os.environ.get(args.key_env, ""))},
            }
            Path(args.out).write_text(json.dumps(body, sort_keys = True) + "\n", encoding = "utf-8")
            print(f"==> The rotate apply's marker sealed, run {fields['run_id']}, from {fields['state_sha256']}")
            return 0
        if args.command == "rotate-runs":
            return _rotate_runs_command(args)
        if args.command == "contract":
            number = read_contract(Path(args.root), args.release)
            print(f"==> the release {args.release} declares run contract {number}, which this workflow supports")
            return 0
        if args.command == "run-contract":
            number = read_contract(Path(args.root), args.release, RUN_CONTRACTS)
            print(f"==> the release {args.release} declares run contract {number}, which this workflow runs")
            _write_output("number", str(number))
            return 0
        if args.command == "enrollment":
            switch = os.environ.get(args.switch_env, "")
            if not switch:
                print("==> the environment is not enrolled, its enrollment switch unset")
                _write_output("enrolled", "false")
                return 0
            found = enrollment_findings(switch, os.environ.get(args.credential_env, "").encode("utf-8"))
            if not found and not anchor_entries(anchor_records(args.records)):
                found = ["the environment is enrolled and its anchor holds no entry, so the owner's recovery decides"]
            code = _report(found, "Enrollment check, before any connection")
            if code == 0:
                _write_output("enrolled", "true")
            return code
        if args.command == "anchor":
            repository = os.environ.get("GITHUB_REPOSITORY", "")
            if not repository:
                print("REFUSED: GITHUB_REPOSITORY names no repository")
                return 2
            held    = {
                "scratch": os.environ.get(args.scratch_env, "").encode("utf-8"),
                "seal_key": os.environ.get(args.seal_key_env, "").encode("utf-8"),
            }
            entries = anchor_entries(anchor_records(args.records))
            # the published keys read only when an entry carries a token to check, so first use needs none
            keys = jwks_keys(_read_json(args.jwks)) if any(carries_token(entry) for entry in entries) else {}
            # a repair of an empty backend pulls an empty state, which records no head, an enrolled run refusing it
            data  = Path(args.state).read_bytes()
            state = _state_of(data, "state") if data.strip() else {}
            # the head this run read, which every write holds the state to again just before it writes (step 3d-2)
            _write_output("head", stored_head_digest(state))
            deferred = pending_findings(state, args.writes != "false", certify = args.writes == "certify")
            if deferred:
                return _report(deferred, "Deferral to a pending intent")
            envelope, account, found = anchor_snapshot(
                args.environment,
                args.enrolled == "true",
                args.contract,
                state,
                entries,
                functools.partial(_attested, keys = keys, repository = repository),
                held,
            )
            print(f"==> {account}")
            if found:
                return _report(found, "Anchor check")
            if args.rotate_step is not None:
                # the rotate step's own envelope in place of an ordinary run's
                envelope, kind, account = rotation_step(
                    args.rotate_step,
                    args.rotate_entry,
                    args.environment,
                    data,
                    entries,
                    functools.partial(_attested, keys = keys, repository = repository),
                    args.release,
                    args.commit,
                    None if args.schema is None else _read_json(args.schema),
                )
                print(f"==> {account}")
                _write_output("hold_kind", kind)
                # a confirmation run again on an intent already applied writes while nothing is pending, so it
                # defers to a live gate as a recorded decision does (Round Table 131, L10)
                again = args.rotate_step == "confirm" and not (anchor_output(state) or {}).get("pending")
                _write_output("rotate_again", "true" if again else "false")
            if envelope is not None:
                Path(args.out).write_text(envelope, encoding = "ascii")
                print(f"==> the snapshot written, {args.out}")
            return 0
        if args.command == "rotate-check":
            found = rotation_plan_findings(
                _plan_of(Path(args.plan).read_bytes()),
                args.step,
                _state_of(Path(args.state).read_bytes(), "state"),
                snapshot_output(args.snapshot),
                _read_json(args.schema),
            )
            return _report(found, f"The rotation's checker, the rotate step {args.step}")
        if args.command == "rotate-proved":
            found = rotate_proved_findings(
                _state_of(Path(args.state).read_bytes(), "state"),
                snapshot_output(args.snapshot),
            )
            return _report(found, "The rotate step's output held to its snapshot")
        if args.command == "rotate-summary":
            schema = None
            if args.schema is not None and Path(args.schema).is_file():
                schema = _read_json(args.schema)
            for line in rotate_summary_lines(_state_of(Path(args.state).read_bytes(), "state"), args.step, schema):
                print(line)
            return 0
        if args.command == "anchor-public":
            return _anchor_public_command(args)
        if args.command == "reservations":
            return _reservations_command(args)
        if args.command == "recovery-hold":
            return _recovery_hold_command(args)
        if args.command == "head-digest" and args.entry:
            # the digest of the entry the state records as its head, what a rotate step returns, none refused
            stored = anchor_output(_state_of(Path(args.state).read_bytes(), "state"))
            if stored is None:
                print("REFUSED: the state records no head")
                return 2
            print(entry_digest(stored["head"]))
            return 0
        if args.command == "head-digest":
            digest = stored_head_digest(_state_of(Path(args.state).read_bytes(), "state"))
            if args.expect is not None and digest != args.expect and args.purpose == "write":
                print(f"ERROR: the state's head moved to {digest} since this run read {args.expect}, nothing written")
                return 1
            if args.expect is not None and digest != args.expect:
                print(f"ERROR: the backup's head is {digest}, the live one {args.expect}, so it is no candidate")
                return 1
            print(digest)
            return 0
        if args.command == "marker":
            state = _state_of(Path(args.state).read_bytes(), "state")
            return _report(marker_findings(state, args.release), "The state's marker held to the caller's release")
        if args.command == "held-versions":
            versions = state_versions(_state_of(Path(args.state).read_bytes(), "state"))
            Path(args.out).write_text(held_versions(versions), encoding = "ascii", newline = "\n")
            print(f"==> {len(versions)} addresses' versions as the state holds them, for the hold")
            return 0
        print(identity(os.environ.get(args.env_var, ""), args.schema))
        return 0
    except Refused as exc:
        print(f"REFUSED: {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())

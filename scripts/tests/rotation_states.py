"""
The terraform rotation's synthetic states and entries the rotate mode's tests share (the design's 5.6 and 5.15, step
3d-3, D-117).

A session rotation's first phase over the vectors' bootstrap, its two addresses as a pulled state holds them before
or after the phase, and the intent and the completion that follow the bootstrap. Every value is synthetic, the names
generic, so cicd's tests name no tenant.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import terraform_run as tr

# the vectors' bootstrap, the entry every synthetic chain here starts from
BOOT = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "terraform_run" / "rotation_vectors.json").read_text(
        encoding = "utf-8",
    ),
)["anchor"]["bootstrap"]["entry"]

# the addresses a session rotation's first phase changes, the secret's version kept and a public attribute moved and
# the accepted one created, as a state holds them, and an address outside the phase that stays as it is
SECRET   = 'example_project.variable["EXAMPLE_SESSION_SECRET"]'
ACCEPTED = 'example_project.variable["EXAMPLE_SESSION_SECRET_ACCEPTED"]'
OUTSIDE  = 'example_project.variable["EXAMPLE_INPUT"]'

FACTS = {
    SECRET: {
        "before": {"present": True, "attributes": {"value_wo_version": 7}},
        "after": {"present": True, "attributes": {"value_wo_version": 7, "comment": "accepts B"}},
    },
    ACCEPTED: {
        "before": {"present": False},
        "after": {"present": True, "attributes": {"value_wo_version": 9, "target": ["production", "preview"]}},
    },
}

# the pointer after phase 1, B accepted beside A
PHASE_ONE = {"EXAMPLE_SESSION_SECRET": {"accepted": "B", "active": "A", "phase": 1}}

# the release and full commit the state's marker and the intent's facts name, the job runner's own pair
RELEASE = "1.2.0"
COMMIT  = "a" * 40


def instance(index: object, /, **attributes) -> dict:
    """
    A resource instance at an index, holding the attributes given.
    """
    return {"index_key": index, "attributes": attributes}


def rotation_state(
    *,
    side: str = "before",
    head: dict | None = BOOT,
    applied: dict | None = None,
    pending: bool = False,
) -> dict:
    """
    A pulled state, its addresses at the facts' side, the anchor's output recording head and applied, none where head
    is None.
    """
    instances = [
        instance("EXAMPLE_INPUT", value_wo_version = 3),
        instance("EXAMPLE_SESSION_SECRET", value_wo_version = 7, comment = "accepts B" if side == "after" else ""),
    ]
    if side == "after":
        instances.append(
            instance("EXAMPLE_SESSION_SECRET_ACCEPTED", value_wo_version = 9, target = ["production", "preview"]),
        )
    state: dict = {
        "version": 4,
        "lineage": "example-lineage",
        "serial": 7,
        "outputs": {"release": {"value": f"v{RELEASE}", "type": "string"}},
        "resources": [{"mode": "managed", "type": "example_project", "name": "variable", "instances": instances}],
    }
    if head is not None:
        state["outputs"][tr.ANCHOR_OUTPUT] = {
            "value": {"applied": applied or head, "head": head, "pending": pending},
            "type": ["object", {}],
        }
    return state


def state_bytes(state: dict) -> bytes:
    """
    A state's bytes as a pull would write them.
    """
    return json.dumps(state).encode("utf-8")


def rotation_intent(
    predecessor: dict = BOOT,
    *,
    computed_from: dict = BOOT,
    proof_of: dict | None = None,
    **changed,
) -> dict:
    """
    An intent following an entry, computed from an applied entry and starting from the state given, the default state
    before the phase, derived from the job runner's release and commit and holding the first phase's facts.
    """
    intent = copy.deepcopy(BOOT)
    intent.update({
        "kind": "intent",
        "predecessor": tr.entry_digest(predecessor),
        "applied": tr.entry_digest(computed_from),
        "proof": tr.state_digest(state_bytes(proof_of if proof_of is not None else rotation_state())),
        "release": f"v{RELEASE}",
        "commit": COMMIT,
        "resources": PHASE_ONE,
        "facts": copy.deepcopy(FACTS),
        "generation": 1,
        "phase": 1,
        "obligations": [],
    })
    intent.update(changed)
    return intent


def completion(after: dict) -> dict:
    """
    A completion following an entry, over the first phase's pointer.
    """
    entry = copy.deepcopy(BOOT)
    entry.update({"kind": "completion", "predecessor": tr.entry_digest(after), "resources": PHASE_ONE})
    return entry

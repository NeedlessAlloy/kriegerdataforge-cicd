"""
A session rotation's four phases as the rotation's checker reads them (the terraform rotation's design, 5.3 and 5.9,
Round Table 129, step 3d-3b).

Each phase's objects as a state holds them before and after it, the intent's facts the phase's definition would name,
a provider schema of one resource type, and the plan `terraform show -json` would write for the phase's apply. Every
value is synthetic and every name generic, so cicd's tests name no tenant and no provider of the owner's.
"""

from __future__ import annotations

import copy

import terraform_run as tr
from tests.rotation_states import BOOT, RELEASE, created, variable_object
from tests.rotation_states import rotation_intent as _intent

# the one provider and resource type, its schema's attributes as `terraform providers schema -json` writes them, the
# write only value null in every plan and state, its version the attribute that moves, and the targets a set
PROVIDER = "registry.terraform.io/example/example"
KIND     = "example_project"
SCHEMA   = {
    "format_version": "1.0",
    "provider_schemas": {
        PROVIDER: {
            "resource_schemas": {
                KIND: {
                    "version": 0,
                    "block": {
                        "attributes": {
                            "id": {"type": "string", "computed": True},
                            "key": {"type": "string", "required": True},
                            "value": {"type": "string", "optional": True, "sensitive": True, "write_only": True},
                            "value_wo_version": {"type": "number", "optional": True},
                            "text": {"type": "string", "optional": True},
                            "target": {"type": ["set", "string"], "optional": True},
                            "sensitive": {"type": "bool", "optional": True, "computed": True},
                            "comment": {"type": "string", "optional": True},
                        },
                    },
                },
            },
        },
    },
}

# the four addresses, the current secret, the accepted one, the public schedule and one input outside the rotation
CURRENT  = 'example_project.variable["EXAMPLE_SESSION_SECRET"]'
ACCEPTED = 'example_project.variable["EXAMPLE_SESSION_SECRET_ACCEPTED"]'
SCHEDULE = 'example_project.variable["EXAMPLE_SESSION_SECRET_SCHEDULE"]'
OUTSIDE  = 'example_project.variable["EXAMPLE_INPUT"]'
INDEXES  = {
    CURRENT: "EXAMPLE_SESSION_SECRET",
    ACCEPTED: "EXAMPLE_SESSION_SECRET_ACCEPTED",
    SCHEDULE: "EXAMPLE_SESSION_SECRET_SCHEDULE",
    OUTSIDE: "EXAMPLE_INPUT",
}

# the schedule's three shapes for A moving to B, fingerprints and an end all synthetic (the design's 5.3)
ACCEPTS = '{"accepted":"bbbbbbbbbbbbbbbb","current":"aaaaaaaaaaaaaaaa","kind":"accepts","v":1}'
SIGNS   = '{"accepted":"bbbbbbbbbbbbbbbb","current":"aaaaaaaaaaaaaaaa","kind":"signs","v":1}'
UNTIL   = (
    '{"accepted":"aaaaaaaaaaaaaaaa","current":"bbbbbbbbbbbbbbbb","end":"2026-12-17T09:00:00Z","kind":"until","v":1}'
)

# each secret's version for A's bytes and B's, versions following the bytes sent
A_VERSION = 7
B_VERSION = 9

# each phase's objects before and after it, by address, absent where the state holds none
OUTSIDE_OBJECT = variable_object(INDEXES[OUTSIDE], version = 3)
BEFORE_ONE     = {OUTSIDE: OUTSIDE_OBJECT, CURRENT: variable_object(INDEXES[CURRENT], version = A_VERSION)}
AFTER_ONE      = {
    **BEFORE_ONE,
    ACCEPTED: variable_object(INDEXES[ACCEPTED], version = B_VERSION),
    SCHEDULE: variable_object(INDEXES[SCHEDULE], text = ACCEPTS, sensitive = False),
}
AFTER_TWO      = {**AFTER_ONE, SCHEDULE: variable_object(INDEXES[SCHEDULE], text = SIGNS, sensitive = False)}
AFTER_THREE    = {
    **AFTER_TWO,
    CURRENT: variable_object(INDEXES[CURRENT], version = B_VERSION),
    ACCEPTED: variable_object(INDEXES[ACCEPTED], version = A_VERSION),
    SCHEDULE: variable_object(INDEXES[SCHEDULE], text = UNTIL, sensitive = False),
}
AFTER_FOUR     = {OUTSIDE: OUTSIDE_OBJECT, CURRENT: variable_object(INDEXES[CURRENT], version = B_VERSION)}

# each phase's facts, the attributes its definition would name (the design's 5.3, Round Table 129, L11)
FACTS = {
    1: {
        ACCEPTED: {"before": {"present": False}, "after": created(AFTER_ONE[ACCEPTED])},
        SCHEDULE: {"before": {"present": False}, "after": created(AFTER_ONE[SCHEDULE])},
    },
    2: {
        SCHEDULE: {
            "before": {"present": True, "attributes": {"text": ACCEPTS}},
            "after": {"present": True, "attributes": {"text": SIGNS}},
        },
    },
    3: {
        CURRENT: {
            "before": {"present": True, "attributes": {"value_wo_version": A_VERSION}},
            "after": {"present": True, "attributes": {"value_wo_version": B_VERSION}},
        },
        ACCEPTED: {
            "before": {"present": True, "attributes": {"value_wo_version": B_VERSION}},
            "after": {"present": True, "attributes": {"value_wo_version": A_VERSION}},
        },
        SCHEDULE: {
            "before": {"present": True, "attributes": {"text": SIGNS}},
            "after": {"present": True, "attributes": {"text": UNTIL}},
        },
    },
    4: {
        ACCEPTED: {
            "before": {"present": True, "attributes": {"key": INDEXES[ACCEPTED], "value_wo_version": A_VERSION}},
            "after": {"present": False},
        },
        SCHEDULE: {
            "before": {"present": True, "attributes": {"key": INDEXES[SCHEDULE], "text": UNTIL}},
            "after": {"present": False},
        },
    },
}

# each phase's objects before and after it
PHASES = {
    1: (BEFORE_ONE, AFTER_ONE),
    2: (AFTER_ONE, AFTER_TWO),
    3: (AFTER_TWO, AFTER_THREE),
    4: (AFTER_THREE, AFTER_FOUR),
}

# each phase's pointer after it
POINTERS = {
    1: {"EXAMPLE_SESSION_SECRET": {"accepted": "B", "active": "A", "phase": 1}},
    2: {"EXAMPLE_SESSION_SECRET": {"accepted": "B", "active": "A", "phase": 2}},
    3: {"EXAMPLE_SESSION_SECRET": {"accepted": "A", "active": "B", "phase": 3}},
    4: {"EXAMPLE_SESSION_SECRET": {"accepted": None, "active": "B", "phase": 4}},
}


def phase_intent(phase: int) -> dict:
    """
    The intent of one phase, its facts and its pointer, over the vectors' bootstrap.
    """
    return _intent(facts = copy.deepcopy(FACTS[phase]), resources = POINTERS[phase], phase = phase)


def phase_state(objects: dict, intent: dict, *, pending: bool = True) -> dict:
    """
    A pulled state holding the objects given, the anchor's output recording the intent pending over the bootstrap.
    """
    instances = [
        {"index_key": INDEXES[address], "attributes": copy.deepcopy(attributes)}
        for address, attributes in objects.items()
    ]
    return {
        "version": 4,
        "lineage": "example-lineage",
        "serial": 9,
        "outputs": {
            "release": {"value": f"v{RELEASE}", "type": "string"},
            tr.ANCHOR_OUTPUT: {"value": {"applied": BOOT, "head": intent, "pending": pending}, "type": ["object", {}]},
        },
        "resources": [
            {
                "mode": "managed",
                "type": KIND,
                "name": "variable",
                "provider": f'provider["{PROVIDER}"]',
                "instances": instances,
            },
        ],
    }


def change(address: str, actions: list[str], before: dict | None, after: dict | None, **extra) -> dict:
    """
    One resource change as `terraform show -json` writes it, each side a copy of its own, a create's computed id
    unknown and left out of after.
    """
    after_shown = copy.deepcopy(after)
    unknown     = {}
    if actions == ["create"] and after_shown is not None:
        after_shown.pop("id", None)
        unknown = {"id": True}
    body = {"actions": actions, "before": copy.deepcopy(before), "after": after_shown, "after_unknown": unknown}
    body.update(extra.pop("body", {}))
    return {
        "address": address,
        "mode": "managed",
        "type": KIND,
        "name": "variable",
        "index": INDEXES[address],
        "provider_name": PROVIDER,
        "change": body,
        **extra,
    }


def phase_plan(phase: int, done: tuple[str, ...] = ()) -> dict:
    """
    The plan of one phase's apply, each address the phase changes making its transition but those already done, which
    plan a no op where they exist, and every other address a no op.
    """
    before, after = PHASES[phase]
    changes = []
    for address in sorted(set(before) | set(after)):
        if address in FACTS[phase] and address not in done:
            held, wanted = before.get(address), after.get(address)
            if held is None:
                actions = ["create"]
            else:
                actions = ["delete"] if wanted is None else ["update"]
            changes.append(change(address, actions, held, wanted))
        elif after.get(address) is not None and (address not in FACTS[phase] or address in done):
            quiet = after[address] if address in done else before[address]
            changes.append(change(address, ["no-op"], quiet, quiet))
    return {"format_version": "1.2", "resource_changes": changes, "output_changes": {}}


def drift(address: str, actions: list[str], before: dict | None, after: dict | None) -> dict:
    """
    One drift entry as `terraform show -json` writes it, its before the stored object and its after the refreshed one,
    null where the object is gone, the shape the owner's probe of Round Table 131's L14 showed.
    """
    return {
        "address": address,
        "mode": "managed",
        "type": KIND,
        "name": "variable",
        "index": INDEXES[address],
        "provider_name": PROVIDER,
        "change": {
            "actions": actions,
            "before": copy.deepcopy(before),
            "after": copy.deepcopy(after),
            "after_unknown": {},
        },
    }


def landed_plan(phase: int, landed: tuple[str, ...], done: tuple[str, ...] = ()) -> dict:
    """
    The plan of a phase's apply after the transitions at the landed addresses reached the provider and lost their
    answers, the state still before there, each a drift entry beside a no op over the refreshed object, or no change
    at all where the object is gone, every other address as the phase's plan has it (Round Table 131, L11).
    """
    before, after = PHASES[phase]
    plan    = phase_plan(phase, done)
    changes = [item for item in plan["resource_changes"] if item["address"] not in landed]
    drifts  = []
    for address in sorted(landed):
        wanted = after.get(address)
        drifts.append(drift(address, ["delete"] if wanted is None else ["update"], before[address], wanted))
        if wanted is not None:
            changes.append(change(address, ["no-op"], wanted, wanted))
    return {**plan, "resource_changes": changes, "resource_drift": drifts}


def partly(phase: int, done: tuple[str, ...]) -> dict:
    """
    A phase's objects with the addresses done already after and the rest before.
    """
    before, after = PHASES[phase]
    objects = {address: attributes for address, attributes in before.items() if address not in done}
    for address in done:
        if after.get(address) is not None:
            objects[address] = after[address]
    return objects

"""
The run job of terraform-run.yml run step by step, per contract and mode, against stub release scripts (D-119).

The freeze of each contract reads the workflow's text, which would miss a value one step hands a later one through
GITHUB_ENV or a file (Codex's read of the contracts, its second condition). So here the run job's own shell runs in
order in bash, each condition evaluated and each output and GITHUB_ENV write passed on as GitHub passes them, with
stubs for Terraform, gh, curl, git, tar and every script of the release, which record what each call receives. The
helper's commands on the handoff run for real, run-contract, identity, secrets-file, enrollment, anchor and
state-digest, and the rest are stubbed. Every value is synthetic.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
import terraform_run as tr
import yaml
from tests.oidc_fakes import published_keys
from tests.rotation_states import ACCEPTED, OUTSIDE, SECRET, completion, rotation_intent
from tests.rotation_states import rotation_state as _rotate_state
from tests.test_terraform_run_anchor import KEY, KID, _attested
from tests.workflow_runner import expand, posix_env, run_job, run_job_with_outputs

ROOT     = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "terraform-run.yml"
HELPER   = ROOT / "scripts" / "terraform_run.py"
BASH     = os.environ.get("KDF_TEST_BASH") or shutil.which("bash")
VECTORS  = json.loads((ROOT / "scripts" / "tests" / "fixtures" / "terraform_run" / "rotation_vectors.json").read_text(
    encoding = "utf-8",
))

# the synthetic values, the backend credentials and seal key the vectors commit, so an enrolled run holds them
LIVE       = VECTORS["enrollment"]["credential"]
SCRATCH    = VECTORS["anchor"]["held"]["scratch"]["value"]
SEAL_KEY   = VECTORS["anchor"]["held"]["seal_key"]["value"]
SCHEMA     = "terraform_remote_state"
REPOSITORY = "example-owner/example-terraform"
COMMIT     = "a" * 40
TF_VERSION = "1.13.4"
SEALED     = "1.14.2"
BOOT       = VECTORS["anchor"]["bootstrap"]["entry"]

# the enrollment switch that binds the live string, and an intent following the bootstrap, for a recovery's live head
ENROLLED_SWITCH = VECTORS["enrollment"]["switch"]
INTENT_ENTRY    = {**BOOT, "kind": "intent", "predecessor": tr.entry_digest(BOOT)}

# a run in progress, the one a live reservation names in the job runner's cases
ROTATING = {"path": tr.ROTATION_RUN_PATH, "head_branch": tr.ROTATION_RUN_BRANCH}
RUNNING  = {"555": {"id": 555, "status": "in_progress", "conclusion": None, "run_attempt": 1, **ROTATING}}

# the rotate mode's cases, the first phase's intent over the vectors' bootstrap, pending with its addresses already
# after, which a confirmation finds, confirmed, and a completion following it, which a recorded decision makes the head
ROTATE_INTENT = rotation_intent()
ROTATE_DIGEST = tr.entry_digest(ROTATE_INTENT)
PENDING       = _rotate_state(side = "after", head = ROTATE_INTENT, applied = BOOT, pending = True)
CONFIRMED     = _rotate_state(side = "after", head = ROTATE_INTENT, applied = ROTATE_INTENT)
DONE          = completion(ROTATE_INTENT)

# the intent checkpointed with every address still before, which its phase's apply finds, and the plan that apply
# makes, the secret's public attribute moving and the accepted one created, no value unknown (Round Table 129)
CHECKPOINTED = _rotate_state(head = ROTATE_INTENT, applied = BOOT, pending = True)
PHASE_PLAN   = {
    "resource_changes": [
        {
            "address": SECRET,
            "change": {
                "actions": ["update"],
                "before": {"value_wo_version": 7, "comment": ""},
                "after": {"value_wo_version": 7, "comment": "accepts B"},
                "after_unknown": {},
            },
        },
        {
            "address": ACCEPTED,
            "change": {
                "actions": ["create"],
                "before": None,
                "after": {"value_wo_version": 9, "target": ["production", "preview"]},
                "after_unknown": {},
            },
        },
    ],
    "output_changes": {},
}

# the steps a gate's plan crosses runs by, none of which the rotate mode's one job takes (Round Table 129, L15)
SEAL_STEPS = (
    "Seal the gate's manifest",
    "Keep the plan and its manifest",
    "Download the sealed plan back by this run's id (acceptance)",
    "Verify the downloaded copy (acceptance)",
    "Claim the gate run",
)

# the search file contract 2's preflight and plan proof read, and the snapshot's file
SEARCH = ' --search "$RUNNER_TEMP/tf-search.json"'

# each mode's environment and the switch its run needs, apply's and acceptance's DEV and the gate's and deploy's PROD
MODES = {
    "apply": ("dev", "true"),
    "acceptance": ("dev", "true"),
    "gate-plan": ("prod", "true"),
    "deploy": ("prod", "true"),
    "validate": ("dev", "false"),
    "repair": ("dev", "false"),
    "recovery": ("dev", "false"),
    "rotate": ("dev", "true"),
}

# each contract and mode run, the rotate mode's own below, since each of its steps needs an enrolled state and the
# entry it acts on (step 3d-3)
CASES = [(mode, contract) for contract in (1, 2) for mode in MODES if mode != "rotate"]

# the release's scripts each mode calls, in order, under either contract
CALLED = {
    "apply": [
        "tf_inputs",
        "tf_state_rules",
        "tf_state_extra",
        "tf_state_proof",
        "tf_state_rules",
        "tf_plan_proof",
        "tf_state_extra",
        "tf_state_proof",
    ],
    "acceptance": [
        "tf_inputs",
        "tf_state_rules",
        "tf_state_extra",
        "tf_state_proof",
        "tf_state_rules",
        "tf_plan_proof",
        "tf_state_extra",
        "tf_state_proof",
    ],
    "gate-plan": ["tf_inputs", "tf_state_rules", "tf_state_extra", "tf_state_proof", "tf_state_rules", "tf_plan_proof"],
    "deploy": [
        "tf_inputs",
        "tf_state_rules",
        "tf_state_extra",
        "tf_state_proof",
        "tf_state_rules",
        "tf_state_extra",
        "tf_state_proof",
    ],
    "validate": ["tf_inputs", "tf_state_rules", "tf_state_extra", "tf_state_proof"],
    "repair": [
        "tf_inputs",
        "tf_state_rules",
        "tf_state_extra",
        "tf_state_proof",
        "tf_repair_import",
        "tf_state_rules",
        "tf_state_extra",
        "tf_state_proof",
    ],
    "recovery": ["tf_inputs"],
    "rotate": [
        "tf_inputs",
        "tf_state_rules",
        "tf_state_extra",
        "tf_state_proof",
        "tf_state_rules",
        "tf_plan_proof",
        "tf_state_extra",
        "tf_state_proof",
    ],
}

# a stand in for python3, the release's scripts recorded and given their outputs, the helper's handoff commands run
# for real and its others stubbed, and inline scripts run by the real interpreter
PYTHON_STUB = r'''
import json, os, subprocess, sys
from pathlib import Path

REAL    = os.environ["REAL_PYTHON"]
TEMP    = os.environ.get("RUNNER_TEMP", "")
HANDOFF = {
    "run-contract", "at-least", "identity", "secrets-file", "enrollment", "anchor", "state-digest", "seal",
    "seal-version", "verify", "anchor-public", "recovery-hold", "head-digest", "reservations", "held-versions",
    "no-changes", "marker", "rotate-check", "rotate-proved", "rotate-summary",
}
WATCHED = ("TF_ROTATION_SNAPSHOT", "TF_ROTATION_HELD_VERSIONS", "TF_ROTATION_HOLD_KIND", "MANIFEST_PATH")
WRITES  = {"tf_inputs.py": ("--var-file", "--hashes", "--search"), "tf_state_rules.py": ("--existing-out",
                                                                                         "--full-out")}

def log(entry):
    with open(os.environ["FAKE_LOG"], "a", encoding = "utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")

def flag(args, name):
    return args[args.index(name) + 1] if name in args else None

args = sys.argv[1:]
# isolated mode passed on to the real interpreter, the call read as the one it wraps
iso  = ["-I"] if args[:1] == ["-I"] else []
args = args[len(iso):]
if not args or args[0] in ("-", "-c"):
    sys.exit(subprocess.run([REAL, *iso, *args]).returncode)
if args[0] == os.environ.get("HELPER"):
    log({"kind": "helper", "command": args[1], "isolated": bool(iso)})
    # the records, the marker and their checks run for real where a test asks it (Round Table 131)
    recorded = {"record-seal", "record-check", "rotate-marker", "rotate-runs"}
    if args[1] in HANDOFF or (os.environ.get("FAKE_REAL_RECORDS") and args[1] in recorded):
        sys.exit(subprocess.run([REAL, *iso, *args]).returncode)
    if args[1] in ("record-seal", "rotate-marker"):
        Path(flag(args, "--out")).write_text("{}", encoding = "utf-8")
    sys.exit(0)
if args[0].endswith("check_prod_gate.py"):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding = "utf-8") as handle:
        handle.write("gate_run_id=7\ngate_run_attempt=1\n")
    sys.exit(0)
if args[0].startswith("scripts/"):
    script = args[0].split("/")[-1]
    log({
        "kind": "release",
        "script": script,
        "argv": args[1:],
        "env": {name: os.environ.get(name) for name in WATCHED},
        "key": bool(os.environ.get("TF_MANIFEST_KEY")),
        "secrets_file": Path(TEMP, "tf-secrets.json").exists(),
    })
    for name in WRITES.get(script, ()):
        if flag(args, name):
            Path(flag(args, name)).write_text("{}", encoding = "utf-8")
    sys.exit(0)
sys.exit(subprocess.run([REAL, *args]).returncode)
'''

# a stand in for Terraform, each call recorded with the backend it reaches and answered as a root holding one project
# would, the version the setup installed, the state of the backend named, and the digest of the plan an apply is given
TERRAFORM_STUB = r'''
import hashlib, json, os, sys
from pathlib import Path

args  = [arg for arg in sys.argv[1:] if not arg.startswith("-chdir=")]
found = Path(os.environ.get("RUNNER_TEMP", ""), "tf-secrets.json").exists()
conn  = os.environ.get("PG_CONN_STR", "")
reach = {os.environ["FAKE_LIVE"]: "live", os.environ["FAKE_SCRATCH"]: "scratch"}.get(conn, "other" if conn else "none")
entry = {"kind": "terraform", "args": args[:2], "secrets_file": found, "conn": reach}
if args[:1] == ["apply"]:
    entry["plan_sha256"] = hashlib.sha256(Path(args[-1]).read_bytes()).hexdigest()
with open(os.environ["FAKE_LOG"], "a", encoding = "utf-8") as handle:
    handle.write(json.dumps(entry) + "\n")
if args[:1] == ["apply"] and os.environ.get("FAKE_APPLY_FAILS"):
    # an apply the provider failed partway, the state left as it was
    sys.exit(1)
if args[:1] == ["apply"] and reach == "live" and os.environ.get("FAKE_APPLIED"):
    # the state the apply writes where a test names it, so the pulls after it read the applied state
    applied = Path(os.environ["FAKE_APPLIED"]).read_text(encoding = "utf-8")
    Path(os.environ["FAKE_STATE"]).write_text(applied, encoding = "utf-8")
if args[:2] == ["version", "-json"]:
    print(json.dumps({"terraform_version": Path(os.environ["FAKE_INSTALLED"]).read_text(encoding = "utf-8")}))
elif args[:2] == ["providers", "schema"]:
    print("{}")
elif args[:2] == ["state", "list"]:
    print("example_project.this")
elif args[:2] == ["state", "pull"]:
    # the live state, or from its second pull on the moved one where a test names it
    state = os.environ["FAKE_BACKUP"] if reach == "scratch" else os.environ["FAKE_STATE"]
    if reach != "scratch":
        pulls = Path(os.environ["FAKE_PULLS"])
        count = int(pulls.read_text(encoding = "utf-8")) + 1 if pulls.exists() else 1
        pulls.write_text(str(count), encoding = "utf-8")
        if os.environ.get("FAKE_STATE_MOVED") and count > 1:
            state = os.environ["FAKE_STATE_MOVED"]
    print(Path(state).read_text(encoding = "utf-8"), end = "")
elif args[:1] == ["plan"]:
    Path(next(arg.split("=", 1)[1] for arg in args if arg.startswith("-out="))).write_text("plan", encoding = "utf-8")
    sys.exit(2)
elif args[:1] == ["show"]:
    # a plan of no changes, or the plan a test names
    named = os.environ.get("FAKE_PLAN", "")
    quiet = json.dumps({"resource_changes": [], "output_changes": {}})
    shown = Path(named).read_text(encoding = "utf-8") if named else quiet
    print(shown if "-json" in args else "no changes")
elif args[:2] == ["output", "-raw"]:
    print("v1.0.0", end = "")
'''

# a stand in for gh, the anchor's records listed from the test's file and every write answered with an id
GH_STUB = r'''
import json, os, sys
from datetime import datetime, timezone
from pathlib import Path

args  = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a", encoding = "utf-8") as handle:
    handle.write(json.dumps({"kind": "gh", "args": args[:3]}) + "\n")
held  = Path(os.environ["FAKE_DEPLOYMENTS"])
rows  = [json.loads(line) for line in held.read_text(encoding = "utf-8").splitlines() if line.strip()]
query = args[args.index("--jq") + 1] if "--jq" in args else ""
if any("environment=rotation-anchor-" in arg for arg in args):
    print(Path(os.environ["FAKE_ANCHOR"]).read_text(encoding = "utf-8"), end = "")
elif any("/actions/runs/" in arg for arg in args):
    path = next(arg for arg in args if "/actions/runs/" in arg).split("/actions/runs/", 1)[1].split("/")
    run  = path[0]
    runs = json.loads(Path(os.environ["FAKE_RUNS"]).read_text(encoding = "utf-8"))
    if run not in runs:
        print("gh: Not Found (HTTP 404)", file = sys.stderr)
        sys.exit(1)
    if path[1:] == ["jobs"]:
        # a run's jobs as the listing's filter writes them, one a line
        for job in runs[run].get("jobs", []):
            print(json.dumps({"run_id": int(run), "steps": job["steps"]}))
    else:
        print(json.dumps(runs[run]))
elif any("deployments?environment=" in arg for arg in args):
    # each listing's own filter, as the workflow writes it, over every deployment written so far
    if "terraform_proof_record" in query or "terraform_rotate_apply" in query:
        kind = "terraform_proof_record" if "terraform_proof_record" in query else "terraform_rotate_apply"
        name = "record" if kind == "terraform_proof_record" else "marker"
        for row in rows:
            if kind in row["payload"]:
                print(json.dumps({"id": row["id"], name: row["payload"][kind]}))
    elif "terraform_reservation" in query:
        for row in rows:
            if "terraform_reservation" in row["payload"] or "terraform_gate_run" in row["payload"]:
                print(json.dumps(row))
    elif "terraform_gate_run == env.GATE_RUN_ID" in query:
        for row in rows:
            if str(row["payload"].get("terraform_gate_run")) == os.environ.get("GATE_RUN_ID"):
                print(row["id"])
elif "POST" in args and any(arg.endswith("/deployments") for arg in args):
    body = json.loads(Path(args[args.index("--input") + 1]).read_text(encoding = "utf-8"))
    row  = {
        "id": 42 + len(rows),
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "payload": body.get("payload", {}),
    }
    with held.open("a", encoding = "utf-8") as handle:
        handle.write(json.dumps(row) + "\n")
    print(row["id"])
elif "POST" in args and "--jq" in args:
    print("42")
'''

# a stand in for curl, GitHub's published keys from the test's file and any other download a placeholder
CURL_STUB = r'''
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
url  = next(arg for arg in args if arg.startswith("https://"))
with open(os.environ["FAKE_LOG"], "a", encoding = "utf-8") as handle:
    handle.write(json.dumps({"kind": "curl", "url": url}) + "\n")
body = Path(os.environ["FAKE_JWKS"]).read_text(encoding = "utf-8") if url.endswith("/jwks") else "placeholder"
Path(args[args.index("-o") + 1]).write_text(body, encoding = "utf-8")
'''

# shell stand ins, git naming the resolved commit, sha256sum's check passing, and tar unpacking a conftest that passes
SHELL_STUBS = {
    "git": "\n".join(["#!/usr/bin/env bash", 'echo "$EXPECTED_COMMIT"', ""]),
    "sha256sum": "\n".join([
        "#!/usr/bin/env bash",
        'if [ "${1:-}" = -c ]; then cat >/dev/null; exit 0; fi',
        'exec "$REAL_SHA256SUM" "$@"',
        "",
    ]),
    "tar": "\n".join([
        "#!/usr/bin/env bash",
        'while [ $# -gt 0 ]; do if [ "$1" = -C ]; then dir="$2"; fi; shift; done',
        'printf "#!/usr/bin/env bash\\nexit 0\\n" > "$dir/conftest"',
        'chmod +x "$dir/conftest"',
        "",
    ]),
}

# ======================================================================================================================
# The rig
# ======================================================================================================================

def _stubs(folder: Path) -> Path:
    folder.mkdir()
    for name, body in (("python3", PYTHON_STUB), ("terraform", TERRAFORM_STUB), ("gh", GH_STUB), ("curl", CURL_STUB)):
        (folder / f"{name}.py").write_text(body, encoding = "utf-8")
        (folder / name).write_text(
            f'#!/usr/bin/env bash\nexec "$REAL_PYTHON" "{(folder / name).as_posix()}.py" "$@"\n',
            encoding = "utf-8",
            newline = "\n",
        )
    for name, body in SHELL_STUBS.items():
        (folder / name).write_text(body, encoding = "utf-8", newline = "\n")
    for path in folder.iterdir():
        path.chmod(0o755)
    return folder


def _context(mode: str, environment: str, switch: str, enrolled: str, temp: Path) -> dict[str, object]:
    secrets   = {
        "TF_MANIFEST_KEY": SEAL_KEY,
        "TF_STATE_PG_CONN_STR": LIVE,
        "TF_STATE_RECOVERY_CONN_STR": SCRATCH,
        "EXAMPLE_SECRET": "synthetic-example-secret",
        "github_token": "synthetic-token",
    }
    inputs    = {
        "mode": mode,
        "environment": environment,
        "release": "1.2.0",
        "expected_commit": COMMIT,
        "manifest_path": "manifest/manifest.json",
        "state_rules_path": "manifest/state_rules.json",
        "terraform_version": TF_VERSION,
        "terraform_floor": "1.10.0",
        "release_floor": "1.0.0",
        "max_plan_age_hours": "72",
        "gate_run_id": "7",
        "certify_digest": "",
        "repair_action": "import",
        "repair_address": "example_project.this",
        "repair_object_id": "synthetic-object",
        "allow_older_release": False,
        "rotate_kind": "named" if mode == "rotate" else "",
    }
    switches  = {
        "actions_dev": switch if environment == "dev" else "",
        "actions_prod": switch if environment == "prod" else "",
        "rotation_dev": "",
        "rotation_prod": "",
        "enrolled_dev": enrolled if environment == "dev" else "",
        "enrolled_prod": enrolled if environment == "prod" else "",
    }
    variables = {
        "TF_ACTIONS_ON_DEV": switches["actions_dev"],
        "TF_ACTIONS_ON_PROD": switches["actions_prod"],
        "ROTATION_ON_DEV": "",
        "ROTATION_ON_PROD": "",
        "ROTATION_ENROLLED_DEV": switches["enrolled_dev"],
        "ROTATION_ENROLLED_PROD": switches["enrolled_prod"],
        "TF_STATE_SCHEMA": SCHEMA,
        "TF_STATE_IDENTITY": tr.identity(LIVE, SCHEMA),
    }
    context: dict[str, object] = {"secrets": secrets}
    context.update({f"secrets.{name}": value for name, value in secrets.items()})
    context.update({f"inputs.{name}": value for name, value in inputs.items()})
    context.update({f"needs.switches.outputs.{name}": value for name, value in switches.items()})
    context.update({f"vars.{name}": value for name, value in variables.items()})
    context.update({
        "github.token": "synthetic-token",
        "github.repository": REPOSITORY,
        "github.run_id": "100",
        "github.run_attempt": "1",
        "github.event_name": "workflow_dispatch",
        "runner.temp": temp.as_posix(),
    })
    return context


def _uses(temp: Path, log: Path, installed: Path, manifest: Path):
    def play(step: dict, context: dict[str, object]) -> str:
        name = step["name"]
        if name.startswith("Set up Terraform"):
            # the version the step installs, as GitHub would render it, the one Terraform then reports
            version = expand(str(step["with"]["terraform_version"]), context)
            installed.write_text(version or "9.9.9", encoding = "utf-8")
            with log.open("a", encoding = "utf-8") as handle:
                handle.write(json.dumps({"kind": "setup", "version": version}) + "\n")
        elif name == "Download the gate's plan":
            (temp / "gate").mkdir(exist_ok = True)
            (temp / "gate" / "tfplan").write_text("plan", encoding = "utf-8")
            shutil.copy(manifest, temp / "gate" / "manifest.json")
        elif name.startswith("Download the sealed plan back"):
            (temp / "gate").mkdir(exist_ok = True)
            for path in (temp / "sealed").iterdir():
                shutil.copy(path, temp / "gate" / path.name)
        return "success"


    return play


def _gate_manifest(work: Path, key: str, **changed: object) -> dict:
    """
    The manifest the named gate run sealed, over the stubs' own values, its Terraform unlike the caller's, a field
    changed after the seal where tampered names one.
    """
    tampered = changed.pop("tampered", None)
    fields   = {
        "schema": tr.MANIFEST_SCHEMA,
        "gate_run_id": "7",
        "gate_run_attempt": "1",
        "environment": "prod",
        "backend_identity": tr.identity(LIVE, SCHEMA),
        "commit": COMMIT,
        "plan_sha256": hashlib.sha256(b"plan").hexdigest(),
        "terraform_version": SEALED,
        "lock_sha256": hashlib.sha256((work / "environments" / "prod" / ".terraform.lock.hcl").read_bytes()).hexdigest(
        ),
        "secret_hashes": {},
        "anchor_head": "none",
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    fields.update(changed)
    manifest = tr.seal(fields, key)
    if tampered:
        manifest["fields"].update(tampered)
    return manifest


def _run(
    tmp_path: Path,
    mode: str,
    contract: int,
    *,
    enrolled: str = "",
    state: dict | None = None,
    backup: dict | None = None,
    anchor: list[dict] | None = None,
    job: dict | None = None,
    key: str = SEAL_KEY,
    scratch: str = SCRATCH,
    sealed: dict | None = None,
    withhold: tuple[str, ...] = (),
    attempt: str = "1",
    moved: dict | None = None,
    deployments: list[dict] | None = None,
    runs: dict | None = None,
    rotate_step: str = "",
    rotate_entry: str = "",
    jwks: dict | None = None,
    plan: dict | None = None,
    applied: dict | None = None,
    apply_fails: bool = False,
    real_records: bool = False,
    certify: str = "",
) -> tuple[list[dict], list[dict]]:
    """
    The run job run once, the workflow's own unless a changed one is given, answering each step's outcome and every
    recorded call in order. A recovery runs the live head's job first, as its own runner, its steps named head: and
    its outputs handed on as GitHub hands them, those withhold names dropped, and the run job not run when it fails.
    The state an apply writes is the one applied names, the stored one unchanged where it names none.
    """
    if BASH is None:
        pytest.skip("no bash to run the job's steps")
    environment, switch = MODES[mode]
    work, temp = tmp_path / "work", tmp_path / "runner-temp"
    for folder in (
        work / "manifest",
        work / "environments" / "dev",
        work / "environments" / "prod",
        work / "_kdf_cicd" / "scripts",
        temp,
        tmp_path / "head-runner-temp",
        tmp_path / "head-runner",
    ):
        folder.mkdir(parents = True, exist_ok = True)
    (work / "manifest" / "run_contract.json").write_text(json.dumps({"contract": contract}), encoding = "utf-8")
    for root in ("dev", "prod"):
        (work / "environments" / root / ".terraform.lock.hcl").write_text("# lock\n", encoding = "utf-8")
    shutil.copy(HELPER, work / "_kdf_cicd" / "scripts" / "terraform_run.py")
    stored = state if state is not None else {"version": 4, "lineage": "example-lineage", "serial": 7, "outputs": {}}
    (tmp_path / "state.json").write_text(json.dumps(stored), encoding = "utf-8")
    (tmp_path / "backup.json").write_text(json.dumps(backup if backup is not None else stored), encoding = "utf-8")
    if moved is not None:
        (tmp_path / "moved.json").write_text(json.dumps(moved), encoding = "utf-8")
    if plan is not None:
        (tmp_path / "plan.json").write_text(json.dumps(plan), encoding = "utf-8")
    if applied is not None:
        (tmp_path / "applied.json").write_text(json.dumps(applied), encoding = "utf-8")
    listed = "".join(json.dumps(row) + "\n" for row in deployments or [])
    (tmp_path / "deployments.jsonl").write_text(listed, encoding = "utf-8")
    (tmp_path / "runs.json").write_text(json.dumps(runs or {}), encoding = "utf-8")
    lines = "".join(json.dumps({"id": i, "entry": entry}) + "\n" for i, entry in enumerate(anchor or []))
    (tmp_path / "anchor.jsonl").write_text(lines, encoding = "utf-8")
    (tmp_path / "jwks.json").write_text(json.dumps(jwks if jwks is not None else {"keys": []}), encoding = "utf-8")
    manifest = tmp_path / "gate-manifest.json"
    planned  = sealed if sealed is not None else _gate_manifest(work, key, anchor_head = tr.stored_head_digest(stored))
    manifest.write_text(json.dumps(planned), encoding = "utf-8")
    stubs = _stubs(tmp_path / "stubs")
    env   = posix_env()
    env.update({
        "PATH": f"{stubs.as_posix()}{os.pathsep}{env.get('PATH', '')}",
        "REAL_PYTHON": Path(sys.executable).as_posix(),
        "REAL_SHA256SUM": Path(shutil.which("sha256sum") or "/usr/bin/sha256sum").as_posix(),
        "FAKE_LOG": (tmp_path / "calls.jsonl").as_posix(),
        "FAKE_STATE": (tmp_path / "state.json").as_posix(),
        "FAKE_BACKUP": (tmp_path / "backup.json").as_posix(),
        "FAKE_PULLS": (tmp_path / "pulls.txt").as_posix(),
        "FAKE_DEPLOYMENTS": (tmp_path / "deployments.jsonl").as_posix(),
        "FAKE_RUNS": (tmp_path / "runs.json").as_posix(),
        "FAKE_STATE_MOVED": (tmp_path / "moved.json").as_posix() if moved is not None else "",
        "FAKE_PLAN": (tmp_path / "plan.json").as_posix() if plan is not None else "",
        "FAKE_APPLIED": (tmp_path / "applied.json").as_posix() if applied is not None else "",
        "FAKE_APPLY_FAILS": "1" if apply_fails else "",
        "FAKE_REAL_RECORDS": "1" if real_records else "",
        "FAKE_ANCHOR": (tmp_path / "anchor.jsonl").as_posix(),
        "FAKE_JWKS": (tmp_path / "jwks.json").as_posix(),
        "FAKE_INSTALLED": (tmp_path / "installed.txt").as_posix(),
        "FAKE_LIVE": LIVE,
        "FAKE_SCRATCH": SCRATCH,
        "RUNNER_TEMP": temp.as_posix(),
        "GITHUB_STEP_SUMMARY": (tmp_path / "summary.md").as_posix(),
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_RUN_ID": "100",
        "GITHUB_RUN_ATTEMPT": attempt,
    })
    flow    = yaml.safe_load(WORKFLOW.read_text(encoding = "utf-8"))
    job     = job or flow["jobs"]["run"]
    context = _context(mode, environment, switch, enrolled, temp)
    context.update({"secrets.TF_MANIFEST_KEY": key, "secrets.TF_STATE_RECOVERY_CONN_STR": scratch})
    context["secrets"] = {**context["secrets"], "TF_MANIFEST_KEY": key, "TF_STATE_RECOVERY_CONN_STR": scratch}
    context["github.run_attempt"] = attempt
    context.update({"inputs.rotate_step": rotate_step, "inputs.rotate_entry": rotate_entry})
    if certify:
        context["inputs.certify_digest"] = certify
    log  = tmp_path / "calls.jsonl"
    head = []
    if mode == "recovery":
        head_temp = tmp_path / "head-runner-temp"
        ran, outputs = run_job_with_outputs(
            flow["jobs"]["recovery_head"],
            {**context, "runner.temp": head_temp.as_posix(), "github.run_attempt": "1"},
            cwd = work,
            temp = tmp_path / "head-runner",
            base_env = {**env, "RUNNER_TEMP": head_temp.as_posix(), "GITHUB_RUN_ATTEMPT": "1"},
            bash = BASH,
            uses = _uses(head_temp, log, tmp_path / "installed.txt", manifest),
        )
        head = [{**step, "name": f"head: {step['name']}"} for step in ran]
        if any(step["outcome"] == "failure" for step in ran):
            return head, _calls(log)
        context.update({f"needs.recovery_head.outputs.{name}": value for name, value in outputs.items()})
        context.update({f"needs.recovery_head.outputs.{name}": "" for name in withhold})
        context["needs.recovery_head.result"] = "success"
    steps = run_job(
        job,
        context,
        cwd = work,
        temp = tmp_path,
        base_env = env,
        bash = BASH,
        uses = _uses(temp, log, tmp_path / "installed.txt", manifest),
    )
    return head + steps, _calls(log)


def _calls(log: Path) -> list[dict]:
    return [json.loads(line) for line in log.read_text(encoding = "utf-8").splitlines()] if log.exists() else []


def _failed(steps: list[dict]) -> list[str]:
    return [f"{step['name']}\n{step['stdout']}\n{step['stderr']}" for step in steps if step["outcome"] == "failure"]


def _releases(calls: list[dict]) -> list[dict]:
    return [call for call in calls if call["kind"] == "release"]


def _first(calls: list[dict], predicate) -> int:
    return next(i for i, call in enumerate(calls) if predicate(call))

# ======================================================================================================================
# Each contract's run in each mode
# ======================================================================================================================

def _expected(mode: str, contract: int) -> list[str]:
    """
    The release's scripts a mode calls in order, contract 2's preflight after the state's own three checks, which the
    anchor's check follows, but in a recovery, which reads no state before its plan.
    """
    called = CALLED[mode]
    if contract == 1 or mode == "recovery":
        return called
    return [*called[1:4], called[0], *called[4:]]


@pytest.mark.parametrize("mode, contract", CASES)
def test_each_contract_and_mode_hands_the_release_what_its_contract_names(tmp_path, mode, contract):
    steps, calls = _run(tmp_path, mode, contract)
    assert _failed(steps) == []
    releases = _releases(calls)
    assert [call["script"].removesuffix(".py") for call in releases] == _expected(mode, contract)
    preflight = next(call for call in releases if call["script"] == "tf_inputs.py")
    assert preflight["secrets_file"] and preflight["key"]
    # the run job's own calls, on the scratch backend in a recovery, whose live head job runs first
    own  = "scratch" if mode == "recovery" else "live"
    init = _first(
        calls,
        lambda call: call["kind"] == "terraform" and call["args"][:1] == ["init"] and call["conn"] == own,
    )
    at   = calls.index(preflight)
    if contract == 1:
        # contract 1 as merged, before any connection, no snapshot, no search file
        assert at < init and "--search" not in preflight["argv"]
        assert preflight["env"]["TF_ROTATION_SNAPSHOT"] is None
    else:
        # a recovery handed the live head's envelope as every other mode is handed its own (Round Table 124)
        assert preflight["argv"][-2:] == ["--search", f"{(tmp_path / 'runner-temp').as_posix()}/tf-search.json"]
        pull = _first(
            calls,
            lambda call: call["kind"] == "terraform" and call["args"] == ["state", "pull"] and call["conn"] == own,
        )
        assert init < pull < at
        first_use = VECTORS["envelopes"]["first_use"].replace('"dev"', f'"{MODES[mode][0]}"')
        assert preflight["env"]["TF_ROTATION_SNAPSHOT"] == first_use
    # each Terraform call on the backend its job maps, a recovery's live head job alone on the live one and the scratch
    # job on the scratch one, every other mode on the live one
    reached = [call["conn"] for call in calls if call["kind"] == "terraform"]
    if mode == "recovery":
        assert reached == ["live"] * 3 + ["scratch"] * (len(reached) - 3)
    else:
        assert set(reached) == {"live"}
    proofs = [call for call in releases if call["script"] == "tf_plan_proof.py"]
    assert all((("--search" in call["argv"]) == (contract == 2)) for call in proofs)
    # nothing is written where every later step inherits it, and no other release call sees the snapshot
    assert all(step["exported"] == {} for step in steps)
    # the secrets file lives for the preflight alone, never beside Terraform or another of the release's scripts
    assert not [call for call in calls if call["kind"] == "terraform" and call["secrets_file"]]
    assert not [call for call in releases if call is not preflight and call["secrets_file"]]
    assert all(call["env"]["TF_ROTATION_SNAPSHOT"] is None for call in releases if call is not preflight)
    assert all(call["env"]["TF_ROTATION_HELD_VERSIONS"] is None for call in releases)


@pytest.mark.parametrize("contract", [1, 2])
def test_a_deploy_installs_the_sealed_terraform_and_verifies_once_its_hashes_exist(tmp_path, contract):
    # contract 1's deploy verifies before its Terraform is installed, contract 2's reads the seal and its Terraform
    # alone then and verifies once its preflight has made the hashes, after the state is read (the deploy mode's order,
    # D-119)
    steps, calls = _run(tmp_path, "deploy", contract)
    assert _failed(steps) == []
    helper    = [call["command"] for call in calls if call["kind"] == "helper"]
    setups    = [call["version"] for call in calls if call["kind"] == "setup"]
    init      = _first(calls, lambda call: call["kind"] == "terraform" and call["args"][:1] == ["init"])
    verify    = _first(calls, lambda call: call["kind"] == "helper" and call["command"] == "verify")
    preflight = _first(calls, lambda call: call["kind"] == "release" and call["script"] == "tf_inputs.py")
    apply     = _first(calls, lambda call: call["kind"] == "terraform" and call["args"][:1] == ["apply"])
    # the sealed Terraform installed, unlike the caller's, and the apply given the downloaded plan's own bytes
    assert setups == [SEALED] and SEALED != TF_VERSION
    plan = next(call for call in calls if call["kind"] == "terraform" and call["args"][:1] == ["apply"])
    assert plan["plan_sha256"] == hashlib.sha256(b"plan").hexdigest()
    assert helper.count("verify") == 1
    if contract == 1:
        assert "seal-version" not in helper
        assert preflight < verify < init < apply
    else:
        read = _first(calls, lambda call: call["kind"] == "helper" and call["command"] == "seal-version")
        assert helper.count("seal-version") == 1
        assert read < init < preflight < verify < apply
        assert _first(calls, lambda call: call["kind"] == "terraform" and call["args"] == ["state", "pull"]) < preflight
    assert (tmp_path / "runner-temp" / "tfplan").read_text(encoding = "utf-8") == "plan"


def test_a_snapshot_exported_through_github_env_is_caught(tmp_path):
    # the case the freeze of the workflow's text alone would miss (Codex's read of the contracts, its second condition)
    job  = yaml.safe_load(WORKFLOW.read_text(encoding = "utf-8"))["jobs"]["run"]
    step = next(step for step in job["steps"] if step["name"] == "Read the anchor from the state's head")
    step["run"] += 'echo "TF_ROTATION_SNAPSHOT=$(cat "$RUNNER_TEMP/tf-snapshot.json")" >> "$GITHUB_ENV"\n'
    steps, calls = _run(tmp_path, "apply", 2, job = job)
    assert _failed(steps) == []
    assert any(step["exported"] for step in steps)
    later = [call for call in _releases(calls) if call["script"] != "tf_inputs.py"]
    assert any(call["env"]["TF_ROTATION_SNAPSHOT"] for call in later)


def test_the_secrets_file_is_gone_once_the_preflight_ran(tmp_path):
    steps, _ = _run(tmp_path, "apply", 2)
    assert _failed(steps) == []
    assert not (tmp_path / "runner-temp" / "tf-secrets.json").exists()


def test_a_release_declaring_another_contract_is_refused_before_any_script(tmp_path):
    steps, calls = _run(tmp_path, "apply", 3)
    failed = [step["name"] for step in steps if step["outcome"] == "failure"]
    assert failed == ["Hold the release to a run contract this workflow runs"]
    assert _releases(calls) == []

# ======================================================================================================================
# The anchor in the run, enrolled and not
# ======================================================================================================================

def _recorded(head: dict) -> dict:
    return {
        "version": 4,
        "lineage": "example-lineage",
        "serial": 7,
        "outputs": {tr.ANCHOR_OUTPUT: {"value": {"applied": head, "head": head, "pending": False}, "type": "object"}},
    }


def test_an_enrolled_contract_2_run_hands_the_preflight_the_anchors_snapshot(tmp_path):
    steps, calls = _run(
        tmp_path,
        "apply",
        2,
        enrolled = VECTORS["enrollment"]["switch"],
        state = _recorded(BOOT),
        anchor = [BOOT],
    )
    assert _failed(steps) == []
    preflight = next(call for call in _releases(calls) if call["script"] == "tf_inputs.py")
    assert json.loads(preflight["env"]["TF_ROTATION_SNAPSHOT"]) == {
        "enrolled": True,
        "environment": "dev",
        "inputs": BOOT["inputs"],
        "output": {"applied": BOOT, "head": BOOT, "pending": False},
        "resources": BOOT["resources"],
        "slots": BOOT["slots"],
        "v": 1,
    }
    # the anchor's records and GitHub's published keys read before the first connection
    records = _first(calls, lambda call: call["kind"] == "gh" and "rotation-anchor-dev" in " ".join(call["args"]))
    keys    = _first(calls, lambda call: call["kind"] == "curl" and call["url"].endswith("/jwks"))
    init    = _first(calls, lambda call: call["kind"] == "terraform" and call["args"][:1] == ["init"])
    assert records < keys < init


def test_an_empty_anchor_fetches_no_published_keys(tmp_path):
    steps, calls = _run(tmp_path, "apply", 2)
    assert _failed(steps) == []
    assert not [call for call in calls if call["kind"] == "curl" and call["url"].endswith("/jwks")]


def test_a_backend_the_switch_does_not_bind_is_refused_before_any_connection(tmp_path):
    other = VECTORS["enrollment"]["switch"][:-1] + ("0" if VECTORS["enrollment"]["switch"][-1] != "0" else "1")
    steps, calls = _run(tmp_path, "apply", 2, enrolled = other, state = _recorded(BOOT), anchor = [BOOT])
    failed = [step["name"] for step in steps if step["outcome"] == "failure"]
    assert failed == ["Hold the backend to the enrollment switch, before any connection"]
    assert not [call for call in calls if call["kind"] == "terraform" and call["args"][:1] == ["init"]]
    assert _releases(calls) == []


def test_an_enrolled_environment_refuses_a_release_declaring_contract_1(tmp_path):
    steps, calls = _run(
        tmp_path,
        "apply",
        1,
        enrolled = VECTORS["enrollment"]["switch"],
        state = _recorded(BOOT),
        anchor = [BOOT],
    )
    failed = [step["name"] for step in steps if step["outcome"] == "failure"]
    assert failed == ["Read the anchor from the state's head"]
    # the preflight ran before the connection, as contract 1's always has, and nothing was planned or applied
    assert [call["script"] for call in _releases(calls)] == [
        "tf_inputs.py",
        "tf_state_rules.py",
        "tf_state_extra.py",
        "tf_state_proof.py",
    ]
    assert not [call for call in calls if call["kind"] == "terraform" and call["args"][:1] in (["plan"], ["apply"])]


def test_a_state_recording_a_head_with_the_switch_unset_refuses_before_any_plan(tmp_path):
    steps, calls = _run(tmp_path, "apply", 2, state = _recorded(BOOT), anchor = [BOOT])
    failed = [step["name"] for step in steps if step["outcome"] == "failure"]
    assert failed == ["Read the anchor from the state's head"]
    assert [call["script"] for call in _releases(calls)] == [
        "tf_state_rules.py",
        "tf_state_extra.py",
        "tf_state_proof.py",
    ]

# ======================================================================================================================
# The deploy's seal and verify run for real (Round Table 124, L2)
# ======================================================================================================================

def _stopped(steps: list[dict]) -> list[str]:
    return [step["name"] for step in steps if step["outcome"] == "failure"]


def _terraform(calls: list[dict], verb: str) -> list[dict]:
    return [call for call in calls if call["kind"] == "terraform" and call["args"][:1] == [verb]]


@pytest.mark.parametrize("contract, stop", [
    (1, "Verify the gate's manifest"),
    (2, "Check the gate's seal and read its Terraform, contract 2"),
])
def test_a_broken_seal_stops_the_deploy_before_terraform_is_installed(tmp_path, contract, stop):
    work = tmp_path / "work" / "environments" / "prod"
    work.mkdir(parents = True)
    (work / ".terraform.lock.hcl").write_text("# lock\n", encoding = "utf-8")
    sealed = _gate_manifest(tmp_path / "work", SEAL_KEY, tampered = {"terraform_version": TF_VERSION})
    steps, calls = _run(tmp_path, "deploy", contract, sealed = sealed)
    assert _stopped(steps) == [stop]
    assert not [call for call in calls if call["kind"] == "setup"]
    assert not _terraform(calls, "init")


@pytest.mark.parametrize("contract", [1, 2])
def test_hashes_unlike_the_sealed_ones_stop_the_deploy_before_the_copy_the_claim_and_the_apply(tmp_path, contract):
    work = tmp_path / "work" / "environments" / "prod"
    work.mkdir(parents = True)
    (work / ".terraform.lock.hcl").write_text("# lock\n", encoding = "utf-8")
    sealed = _gate_manifest(tmp_path / "work", SEAL_KEY, secret_hashes = {"module.a.secret": "c" * 64})
    steps, calls = _run(tmp_path, "deploy", contract, sealed = sealed)
    stop = "Verify the gate's manifest" if contract == 1 else "Verify the gate's manifest, contract 2"
    assert _stopped(steps) == [stop]
    assert not (tmp_path / "runner-temp" / "tfplan").exists()
    assert not _terraform(calls, "apply")
    if contract == 2:
        # the seal read installed the sealed Terraform and the preflight made its hashes before the verify refused
        preflight = _first(calls, lambda call: call["kind"] == "release" and call["script"] == "tf_inputs.py")
        assert _first(calls, lambda call: call["kind"] == "setup") < preflight


def test_an_enrolled_deploy_whose_seal_key_fails_the_anchor_stops_after_the_seal_read(tmp_path):
    # the manifest sealed under a key the anchor does not commit, so the seal read passes and the anchor's hold stops it
    other = "synthetic-seal-key-the-anchor-does-not-commit"
    work  = tmp_path / "work" / "environments" / "prod"
    work.mkdir(parents = True)
    (work / ".terraform.lock.hcl").write_text("# lock\n", encoding = "utf-8")
    steps, calls = _run(
        tmp_path,
        "deploy",
        2,
        enrolled = VECTORS["enrollment"]["switch"],
        state = _recorded({**BOOT, "environment": "prod"}),
        anchor = [{**BOOT, "environment": "prod"}],
        key = other,
        sealed = _gate_manifest(tmp_path / "work", other),
    )
    assert _stopped(steps) == ["Read the anchor from the state's head"]
    assert "seal-version" in [call["command"] for call in calls if call["kind"] == "helper"]
    assert not [call for call in _releases(calls) if call["script"] == "tf_inputs.py"]

# ======================================================================================================================
# A recovery held to the live head (the design's 5.7, Round Table 124)
# ======================================================================================================================

def test_an_enrolled_recovery_hands_the_preflight_the_live_envelope_and_keeps_each_job_to_its_backend(tmp_path):
    steps, calls = _run(tmp_path, "recovery", 2, enrolled = ENROLLED_SWITCH, state = _recorded(BOOT), anchor = [BOOT])
    assert _failed(steps) == []
    preflight = next(call for call in _releases(calls) if call["script"] == "tf_inputs.py")
    # the envelope an ordinary run of the same state is handed, byte for byte
    _, ordinary = _run(
        tmp_path / "ordinary",
        "apply",
        2,
        enrolled = ENROLLED_SWITCH,
        state = _recorded(BOOT),
        anchor = [BOOT],
    )
    assert preflight["env"]["TF_ROTATION_SNAPSHOT"] == next(
        call for call in _releases(ordinary) if call["script"] == "tf_inputs.py"
    )["env"]["TF_ROTATION_SNAPSHOT"]
    reached = [call["conn"] for call in calls if call["kind"] == "terraform"]
    assert reached == ["live"] * 3 + ["scratch"] * (len(reached) - 3)
    # no output of the live head's job holds a synthetic secret, and its summary names the live state
    head = [step for step in steps if step["name"].startswith("head: ")]
    for step in head:
        for value in step["outputs"].values():
            assert LIVE not in value and SCRATCH not in value and SEAL_KEY not in value


@pytest.mark.parametrize("held", ["scratch", "seal_key"])
def test_a_scratch_string_or_seal_key_the_anchor_does_not_commit_is_refused_before_the_scratch_init(tmp_path, held):
    changed = {"scratch": "postgres://synthetic:other@db.example.invalid:5432/scratch?sslmode=verify-full"}
    steps, calls = _run(
        tmp_path,
        "recovery",
        2,
        enrolled = ENROLLED_SWITCH,
        state = _recorded(BOOT),
        anchor = [BOOT],
        scratch = changed["scratch"] if held == "scratch" else SCRATCH,
        key = "synthetic-other-seal-key" if held == "seal_key" else SEAL_KEY,
    )
    assert _stopped(steps) == ["Hold the scratch backend to the live head, before any connection"]
    assert [call["conn"] for call in _terraform(calls, "init")] == ["live"]


@pytest.mark.parametrize("backup", ["no head", "an older head"])
def test_a_backup_whose_head_is_not_the_live_one_is_refused_before_its_plan(tmp_path, backup):
    intent = {**INTENT_ENTRY}
    older  = {"version": 4, "lineage": "example-lineage", "serial": 6, "outputs": {}} if backup == "no head" else (
        _recorded(BOOT)
    )
    steps, calls = _run(
        tmp_path,
        "recovery",
        2,
        enrolled = ENROLLED_SWITCH,
        state = _recorded(intent),
        backup = older,
        anchor = [BOOT, intent],
    )
    assert _stopped(steps) == ["Hold the backup's head to the live head, before the plan"]
    assert not _terraform(calls, "plan")


@pytest.mark.parametrize("withheld", ["envelope", "commitments", "attempt"])
def test_a_withheld_output_is_refused_before_the_scratch_init(tmp_path, withheld):
    steps, calls = _run(
        tmp_path,
        "recovery",
        2,
        enrolled = ENROLLED_SWITCH,
        state = _recorded(BOOT),
        anchor = [BOOT],
        withhold = (withheld,),
    )
    assert _stopped(steps) == ["Hold the scratch backend to the live head, before any connection"]
    assert [call["conn"] for call in _terraform(calls, "init")] == ["live"]


def test_a_rerun_of_the_scratch_job_alone_is_refused_its_earlier_live_read(tmp_path):
    steps, _calls_made = _run(tmp_path, "recovery", 2, state = None, attempt = "2")
    assert _stopped(steps) == ["Hold the scratch backend to the live head, before any connection"]


def test_contract_1_is_refused_in_a_recovery_once_enrolled(tmp_path):
    steps, calls = _run(tmp_path, "recovery", 1, enrolled = ENROLLED_SWITCH, state = _recorded(BOOT), anchor = [BOOT])
    assert _stopped(steps) == ["head: Read the anchor from the live state's head, public values alone"]
    assert not [call for call in _terraform(calls, "init") if call["conn"] == "scratch"]


def test_an_enrolled_live_state_with_no_head_is_refused_naming_the_way_on(tmp_path):
    steps, _calls_made = _run(tmp_path, "recovery", 2, enrolled = ENROLLED_SWITCH, anchor = [BOOT])
    failed = [step for step in steps if step["outcome"] == "failure"]
    assert [
        step["name"] for step in failed
    ] == ["head: Read the anchor from the live state's head, public values alone"]
    assert "Restore the live state by hand first" in failed[0]["stdout"]


def test_a_switch_that_does_not_bind_the_live_credential_is_refused_before_any_connection(tmp_path):
    other = ENROLLED_SWITCH[:-1] + ("0" if ENROLLED_SWITCH[-1] != "0" else "1")
    steps, calls = _run(tmp_path, "recovery", 2, enrolled = other, state = _recorded(BOOT), anchor = [BOOT])
    assert _stopped(steps) == ["head: Hold the backend to the enrollment switch, before any connection"]
    assert not _terraform(calls, "init")

# ======================================================================================================================
# A writer defers to a pending intent and holds the head it read (the design's 5.6 and 5.9, step 3d-2)
# ======================================================================================================================

def _pending() -> dict:
    head = {"applied": BOOT, "head": INTENT_ENTRY, "pending": True}
    return {
        "version": 4,
        "lineage": "example-lineage",
        "serial": 8,
        "outputs": {tr.ANCHOR_OUTPUT: {"value": head, "type": "object"}},
    }


@pytest.mark.parametrize("mode", ["apply", "acceptance"])
def test_a_writer_defers_to_a_pending_intent_before_its_preflight(tmp_path, mode):
    steps, calls = _run(
        tmp_path,
        mode,
        2,
        enrolled = ENROLLED_SWITCH,
        state = _pending(),
        anchor = [BOOT, INTENT_ENTRY],
    )
    assert _stopped(steps) == ["Read the anchor from the state's head"]
    assert "defers" in next(step for step in steps if step["outcome"] == "failure")["stdout"]
    assert not [call for call in _releases(calls) if call["script"] == "tf_inputs.py"]
    assert not _terraform(calls, "plan") and not _terraform(calls, "apply")


def test_a_run_that_writes_nothing_reads_a_pending_intent_and_goes_on(tmp_path):
    steps, _calls_made = _run(
        tmp_path,
        "validate",
        2,
        enrolled = ENROLLED_SWITCH,
        state = _pending(),
        anchor = [BOOT, INTENT_ENTRY],
    )
    assert _failed(steps) == []


def test_a_head_moved_since_the_runs_read_stops_the_write_before_the_apply(tmp_path):
    # an intent's checkpoint lands between the run's read and its write, whatever became of any reservation
    steps, calls = _run(
        tmp_path,
        "apply",
        2,
        enrolled = ENROLLED_SWITCH,
        state = _recorded(BOOT),
        anchor = [BOOT, INTENT_ENTRY],
        moved = _pending(),
    )
    assert _stopped(steps) == ["Hold the state's head to this run's read, just before the write"]
    assert "moved" in next(step for step in steps if step["outcome"] == "failure")["stdout"]
    assert _terraform(calls, "plan") and not _terraform(calls, "apply")

# ======================================================================================================================
# A deploy held to the head its gate planned from (Round Table 125, L2 and L14)
# ======================================================================================================================

@pytest.mark.parametrize("moved", [True, False])
def test_a_deploy_is_refused_at_its_verify_once_the_head_its_gate_planned_from_moved(tmp_path, moved):
    # the gate sealed at the bootstrap's head, the state since recording a confirmed intent, refused before the claim
    boot   = {**BOOT, "environment": "prod"}
    intent = {**boot, "kind": "intent", "predecessor": tr.entry_digest(boot)}
    now    = _recorded(intent if moved else boot)
    work   = tmp_path / "work" / "environments" / "prod"
    work.mkdir(parents = True)
    (work / ".terraform.lock.hcl").write_text("# lock\n", encoding = "utf-8")
    sealed = _gate_manifest(tmp_path / "work", SEAL_KEY, anchor_head = tr.stored_head_digest(_recorded(boot)))
    steps, calls = _run(
        tmp_path,
        "deploy",
        2,
        enrolled = ENROLLED_SWITCH,
        state = now,
        anchor = [boot, intent],
        sealed = sealed,
    )
    posts = [call for call in calls if call["kind"] == "gh" and "POST" in call["args"]]
    if moved:
        assert _stopped(steps) == ["Verify the gate's manifest, contract 2"]
        assert "dispatch a new gate" in next(step for step in steps if step["outcome"] == "failure")["stdout"]
        assert not posts and not _terraform(calls, "apply")
    else:
        assert _failed(steps) == []
        assert _terraform(calls, "apply")

# ======================================================================================================================
# The reservation, live by what GitHub keeps (Round Table 125, the owner's choice of 2026-12-04)
# ======================================================================================================================

def _reserved(environment: str, of: str, run: str = "555") -> dict:
    held = {"v": 1, "kind": of, "environment": environment, "run_id": run, "run_attempt": "1", "follows": "none"}
    now  = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"id": 7, "created_at": now, "payload": {tr.RESERVATION_KEY: held}}


def _deployments_written(tmp_path: Path) -> list[dict]:
    return [json.loads(line) for line in (tmp_path / "deployments.jsonl").read_text(encoding = "utf-8").splitlines()]


@pytest.mark.parametrize("mode", ["apply", "gate-plan", "deploy", "acceptance"])
def test_a_live_rotation_holds_every_writer_back_before_any_plan_or_deployment(tmp_path, mode):
    environment = MODES[mode][0]
    steps, calls = _run(
        tmp_path,
        mode,
        2,
        deployments = [_reserved(environment, "rotation")],
        runs = RUNNING,
    )
    assert _stopped(steps) == ["Hold the run to the live reservations, before any plan"]
    # the deferral itself, never a refusal that also names the run
    said = next(step for step in steps if step["outcome"] == "failure")["stdout"]
    assert "run 555, so this run defers until its run completes" in said and "REFUSED" not in said
    assert not _terraform(calls, "plan") and not _terraform(calls, "apply")
    assert [row["id"] for row in _deployments_written(tmp_path)] == [7]


@pytest.mark.parametrize("runs", [
    {"555": {"id": 555, "status": "completed", "conclusion": "success", "run_attempt": 1, **ROTATING}},
    {"555": {"id": 555, "status": "in_progress", "conclusion": None, "run_attempt": 2, **ROTATING}},
    {},
])
def test_a_rotation_ended_by_its_run_another_attempt_or_its_run_gone_holds_nothing(tmp_path, runs):
    steps, _calls_made = _run(tmp_path, "apply", 2, deployments = [_reserved("dev", "rotation")], runs = runs)
    assert _failed(steps) == []


def test_a_writer_never_defers_to_a_live_gate(tmp_path):
    steps, calls = _run(tmp_path, "deploy", 2, deployments = [_reserved("prod", "gate")], runs = RUNNING)
    assert _failed(steps) == [] and _terraform(calls, "apply")


def test_acceptance_reserves_before_its_claim_and_its_claim_never_reads_the_reservation(tmp_path):
    # the gate's own record under a key of its own, so its claim finds the run unconsumed (L8)
    steps, _calls_made = _run(tmp_path, "acceptance", 2)
    assert _failed(steps) == []
    # the proof records, sealed by a stub here, carry no payload and are left out
    written = [row for row in _deployments_written(tmp_path) if row["payload"]]
    kinds   = [next(iter(row["payload"])) for row in written]
    assert kinds == [tr.RESERVATION_KEY, tr.CLAIM_KEY]
    held = written[0]["payload"][tr.RESERVATION_KEY]
    assert held["kind"] == "gate" and held["run_id"] == "100" and held["environment"] == "dev"

# ======================================================================================================================
# The rotate mode's steps, each one plan and one apply under the group (the design's 5.6 and 5.9, step 3d-3)
# ======================================================================================================================

def _rotate(
    tmp_path: Path,
    step: str,
    state: dict,
    anchor: list[dict],
    *,
    entry: str = ROTATE_DIGEST,
    contract: int = 2,
    **changed,
) -> tuple[list[dict], list[dict]]:
    return _run(
        tmp_path,
        "rotate",
        contract,
        enrolled = ENROLLED_SWITCH,
        state = state,
        anchor = anchor,
        rotate_step = step,
        rotate_entry = entry,
        jwks = published_keys((KID, KEY)),
        **changed,
    )


def _moving(output: dict) -> dict:
    # a checkpoint's, a confirmation's or a recorded decision's plan, no resource change and the anchor's root output
    # moving to the step's snapshot, as Terraform plans it (Round Table 131, L5)
    change = {"actions": ["update"], "after": output, "after_unknown": False}
    return {"resource_changes": [], "output_changes": {tr.ANCHOR_OUTPUT: change}}


def _preflight(calls: list[dict]) -> dict:
    return next(call for call in _releases(calls) if call["script"] == "tf_inputs.py")


def _ran(steps: list[dict], name: str) -> str:
    return next(step["outcome"] for step in steps if step["name"] == name)


def test_a_checkpoint_hands_the_preflight_its_envelope_and_the_hold_then_applies(tmp_path):
    state = _rotate_state()
    steps, calls = _rotate(
        tmp_path,
        "checkpoint",
        state,
        [_attested(BOOT), _attested(ROTATE_INTENT)],
        plan = _moving({"applied": BOOT, "head": ROTATE_INTENT, "pending": True}),
        applied = CHECKPOINTED,
    )
    assert _failed(steps) == []
    releases = _releases(calls)
    assert [call["script"].removesuffix(".py") for call in releases] == _expected("rotate", 2)
    preflight = _preflight(calls)
    snapshot  = json.loads(preflight["env"]["TF_ROTATION_SNAPSHOT"])
    assert snapshot["output"] == {"applied": BOOT, "head": ROTATE_INTENT, "pending": True}
    assert snapshot["resources"] == BOOT["resources"]
    # the hold's two variables, the versions the state holds and the step's kind, handed to the preflight alone
    assert preflight["env"]["TF_ROTATION_HOLD_KIND"] == "intent"
    assert json.loads(preflight["env"]["TF_ROTATION_HELD_VERSIONS"]) == tr.state_versions(state)
    assert all(call["env"]["TF_ROTATION_HELD_VERSIONS"] is None for call in releases if call is not preflight)
    # the reservations read before any plan, the plan held by the rotation's checker, then the apply of that plan
    assert _ran(steps, "Hold the run to the live reservations, before any plan") == "success"
    assert _ran(steps, "Check the rotate step's plan, the rotation's checker") == "success"
    assert _ran(steps, "Hold the plan to a plan of no changes") == "skipped"
    assert _ran(steps, "Hold the state's head to this run's read, just before the write") == "success"
    assert _ran(steps, "Hold the plan to the one the rotation's checker read") == "success"
    assert _terraform(calls, "apply") and _ran(steps, "Return what the rotate step proved") == "success"


def test_a_confirmation_makes_the_intent_applied_and_reads_no_reservation(tmp_path):
    steps, calls = _rotate(
        tmp_path,
        "confirm",
        PENDING,
        [BOOT, ROTATE_INTENT],
        deployments = [_reserved("dev", "gate")],
        runs = RUNNING,
        plan = _moving({"applied": ROTATE_INTENT, "head": ROTATE_INTENT, "pending": False}),
        applied = CONFIRMED,
    )
    assert _failed(steps) == []
    snapshot = json.loads(_preflight(calls)["env"]["TF_ROTATION_SNAPSHOT"])
    assert snapshot["output"] == {"applied": ROTATE_INTENT, "head": ROTATE_INTENT, "pending": False}
    assert snapshot["resources"] == ROTATE_INTENT["resources"]
    # a live gate's reservation never holds a pending intent's own run back
    assert _ran(steps, "Hold the run to the live reservations, before any plan") == "skipped"
    proved = next(step for step in steps if step["name"] == "Return what the rotate step proved")
    assert proved["outcome"] == "success" and ROTATE_DIGEST in proved["stdout"]


def test_a_recorded_decision_makes_the_completion_the_head_under_the_decisions_hold(tmp_path):
    anchor = [BOOT, ROTATE_INTENT, _attested(DONE)]
    output = {"applied": ROTATE_INTENT, "head": DONE, "pending": False}
    steps, calls = _rotate(
        tmp_path,
        "record",
        CONFIRMED,
        anchor,
        entry = tr.entry_digest(DONE),
        plan = _moving(output),
        applied = _rotate_state(side = "after", head = DONE, applied = ROTATE_INTENT),
    )
    assert _failed(steps) == []
    preflight = _preflight(calls)
    snapshot  = json.loads(preflight["env"]["TF_ROTATION_SNAPSHOT"])
    assert snapshot["output"] == {"applied": ROTATE_INTENT, "head": DONE, "pending": False}
    assert preflight["env"]["TF_ROTATION_HOLD_KIND"] == "decision"
    assert _terraform(calls, "apply")


def test_a_confirmation_whose_apply_left_its_output_unwritten_returns_no_proof_time(tmp_path):
    # the plan moved the output and the state after the apply does not hold it (Round Table 131, L5)
    steps, _calls_made = _rotate(
        tmp_path,
        "confirm",
        PENDING,
        [BOOT, ROTATE_INTENT],
        plan = _moving({"applied": ROTATE_INTENT, "head": ROTATE_INTENT, "pending": False}),
    )
    assert _stopped(steps) == ["Return what the rotate step proved"]
    proved = next(step for step in steps if step["name"] == "Return what the rotate step proved")
    assert "not the output the step's snapshot named" in proved["stdout"] and "proved_at" not in proved["stdout"]


def test_a_confirmation_run_again_on_its_applied_intent_proves_its_time_again(tmp_path):
    # its write landed and its proof time was lost, a plan of no changes and a fresh time (Round Table 131, L10)
    steps, calls = _rotate(tmp_path, "confirm", CONFIRMED, [BOOT, ROTATE_INTENT])
    assert _failed(steps) == []
    assert _ran(steps, "Hold the run to the live reservations, before any plan") == "success"
    snapshot = json.loads(_preflight(calls)["env"]["TF_ROTATION_SNAPSHOT"])
    assert snapshot["output"] == {"applied": ROTATE_INTENT, "head": ROTATE_INTENT, "pending": False}
    proved = next(step for step in steps if step["name"] == "Return what the rotate step proved")
    assert proved["outcome"] == "success" and ROTATE_DIGEST in proved["stdout"]


def test_a_confirmation_run_again_defers_to_a_live_gate(tmp_path):
    # nothing of its own is pending, so it waits on a gate's plan as a recorded decision does
    steps, calls = _rotate(
        tmp_path,
        "confirm",
        CONFIRMED,
        [BOOT, ROTATE_INTENT],
        deployments = [_reserved("dev", "gate")],
        runs = RUNNING,
    )
    assert _stopped(steps) == ["Hold the run to the live reservations, before any plan"]
    assert not _terraform(calls, "plan") and not _terraform(calls, "apply")


def test_a_failed_phase_apply_says_the_next_rotate_run_finishes_it_and_names_the_create_left(tmp_path):
    # never an older release, which the rotate mode refuses, and the create the state lacks named, as asked by
    # the row L15 of Round Table 131
    steps, _calls_made = _rotate(
        tmp_path,
        "apply",
        CHECKPOINTED,
        [_attested(BOOT), _attested(ROTATE_INTENT)],
        plan = PHASE_PLAN,
        apply_fails = True,
    )
    assert _ran(steps, "Terraform apply") == "failure"
    summary = (tmp_path / "summary.md").read_text(encoding = "utf-8")
    assert "The rotate step apply failed" in summary and "never an older release" in summary
    assert f"`{ACCEPTED}` is created by this phase" in summary and f"`{SECRET}`" not in summary
    assert "dispatch an older release" not in summary


def _sealed_record(state: dict, row: int) -> dict:
    # a proof record of the state as the run's own record step seals it, the backend the run holds
    fields = tr.record_fields(
        json.dumps(state).encode("utf-8"),
        repository = REPOSITORY,
        environment = "dev",
        backend_identity = tr.identity(LIVE, SCHEMA),
        release = "v1.2.0",
        commit = COMMIT,
        kind = "partial",
        run_id = "300",
        run_attempt = "1",
        now = datetime.now(timezone.utc),
    )
    return {"id": row, "created_at": "2026-12-06T12:00:00Z", "payload": {tr.RECORD_TYPE: tr.seal(fields, SEAL_KEY)}}


def _sealed_marker(state: dict, row: int, run: str) -> dict:
    # the marker a rotate apply of another run posted before it wrote
    fields = tr.marker_fields(
        json.dumps(state).encode("utf-8"),
        repository = REPOSITORY,
        environment = "dev",
        step = "apply",
        entry = ROTATE_DIGEST,
        run_id = run,
        run_attempt = "1",
        now = datetime.now(timezone.utc),
    )
    return {"id": row, "created_at": "2026-12-06T12:01:00Z", "payload": {tr.MARKER_TYPE: tr.seal(fields, SEAL_KEY)}}


def _later(state: dict, **changed) -> dict:
    # the state a later write saved, its serial one on
    moved = copy.deepcopy(state)
    moved["serial"] += 1
    moved.update(changed)
    return moved


def test_a_rotate_apply_marks_its_run_before_it_writes_and_records_what_it_proved(tmp_path):
    steps, _calls_made = _rotate(
        tmp_path,
        "apply",
        CHECKPOINTED,
        [_attested(BOOT), _attested(ROTATE_INTENT)],
        plan = PHASE_PLAN,
        deployments = [_sealed_record(CHECKPOINTED, 1)],
        real_records = True,
    )
    assert _failed(steps) == []
    names = [step["name"] for step in steps]
    assert names.index("Mark the rotate apply's run, before it writes") < names.index("Terraform apply")
    written = [row for row in _deployments_written(tmp_path) if row["id"] >= 42]
    assert [next(iter(row["payload"])) for row in written] == [tr.MARKER_TYPE, tr.RECORD_TYPE]
    marker = written[0]["payload"][tr.MARKER_TYPE]["fields"]
    assert marker["run_id"] == "100" and marker["step"] == "apply" and marker["entry"] == ROTATE_DIGEST
    assert marker["state_sha256"] == tr.state_digest(json.dumps(CHECKPOINTED).encode("utf-8"))


def test_a_state_the_newest_records_frame_explains_goes_on(tmp_path):
    # the state saved again with nothing a refresh cannot verify moved, its record lost (Round Table 131, L2)
    steps, _calls_made = _rotate(
        tmp_path,
        "apply",
        _later(CHECKPOINTED),
        [_attested(BOOT), _attested(ROTATE_INTENT)],
        plan = PHASE_PLAN,
        deployments = [_sealed_record(CHECKPOINTED, 1)],
        real_records = True,
    )
    assert _failed(steps) == []
    checked = next(step for step in steps if step["name"] == "Require the last proof record")
    assert "its frame or rest explains it" in checked["stdout"]


def test_a_checkpoints_lost_record_is_explained_and_the_apply_goes_on(tmp_path):
    # the checkpoint saved its state and lost its record, so the newest record is the state the intent started from
    # (the owner's "Add a second digest (Recommended)" of 2026-12-06)
    steps, _calls_made = _rotate(
        tmp_path,
        "apply",
        _later(CHECKPOINTED),
        [_attested(BOOT), _attested(ROTATE_INTENT)],
        plan = PHASE_PLAN,
        deployments = [_sealed_record(_rotate_state(), 1)],
        real_records = True,
    )
    assert _failed(steps) == []
    checked = next(step for step in steps if step["name"] == "Require the last proof record")
    assert "its frame or rest explains it" in checked["stdout"]


def test_a_secret_a_state_no_record_names_claims_stops_and_names_the_run_that_wrote_it(tmp_path):
    # the secret's version moved after the newest record and no record followed, so the owner signs off, reading the
    # run that wrote it (Round Table 131, the owner's "Frame, secrets to you (Recommended)" of 2026-12-06)
    claimed = _later(_rotate_state(head = ROTATE_INTENT, applied = BOOT, pending = True, secret_side = "after"))
    steps, calls = _rotate(
        tmp_path,
        "apply",
        claimed,
        [_attested(BOOT), _attested(ROTATE_INTENT)],
        plan = PHASE_PLAN,
        deployments = [_sealed_record(CHECKPOINTED, 1), _sealed_marker(CHECKPOINTED, 2, "555")],
        runs = {"555": {"id": 555, "jobs": [{"steps": [
            {"name": "Terraform apply", "conclusion": "success"},
            {"name": "Record the proven state", "conclusion": "failure"},
        ]}]}},
        real_records = True,
    )
    assert _stopped(steps) == ["Require the last proof record"]
    said = next(step for step in steps if step["name"] == "Require the last proof record")["stdout"]
    assert f"the owner's named certification of {tr.state_digest(json.dumps(claimed).encode('utf-8'))}" in said
    assert "run 555, attempt 1, the rotate step apply" in said
    assert "its Terraform apply success, its record failure" in said
    assert f"https://github.com/{REPOSITORY}/actions/runs/555" in said
    assert not _terraform(calls, "plan") and not _terraform(calls, "apply")


@pytest.mark.parametrize("recorded", [False, True], ids = ["no-record-names-it", "a-record-names-it"])
def test_the_owners_certification_runs_through_a_pending_intent_on_a_state_no_record_names_alone(tmp_path, recorded):
    claimed = _later(_rotate_state(head = ROTATE_INTENT, applied = BOOT, pending = True, secret_side = "after"))
    rows    = [_sealed_record(CHECKPOINTED, 1)] + ([_sealed_record(claimed, 2)] if recorded else [])
    steps, _calls_made = _run(
        tmp_path,
        "validate",
        2,
        enrolled = ENROLLED_SWITCH,
        state = claimed,
        anchor = [_attested(BOOT), _attested(ROTATE_INTENT)],
        jwks = published_keys((KID, KEY)),
        deployments = rows,
        real_records = True,
        certify = tr.state_digest(json.dumps(claimed).encode("utf-8")),
    )
    if recorded:
        assert _stopped(steps) == ["Require the last proof record"]
        return
    assert _failed(steps) == []
    assert _ran(steps, "Certify the named state") == "success"
    summary = (tmp_path / "summary.md").read_text(encoding = "utf-8")
    assert "The state's head is a pending intent" in summary
    written = [row for row in _deployments_written(tmp_path) if row["id"] >= 42]
    assert [row["payload"][tr.RECORD_TYPE]["fields"]["kind"] for row in written] == ["certified"]


def test_a_step_not_due_stops_at_the_anchor_before_any_preflight(tmp_path):
    steps, calls = _rotate(tmp_path, "confirm", _rotate_state(), [_attested(BOOT), _attested(ROTATE_INTENT)])
    assert _stopped(steps) == ["Read the anchor from the state's head"]
    assert "checkpoint comes first" in next(step for step in steps if step["outcome"] == "failure")["stdout"]
    assert all(call["script"] != "tf_inputs.py" for call in _releases(calls))
    assert not _terraform(calls, "plan") and not _terraform(calls, "apply")


@pytest.mark.parametrize("step", ["checkpoint", "record"])
def test_a_checkpoint_or_a_recorded_decision_defers_to_a_live_gate(tmp_path, step):
    state, anchor, entry = (
        (_rotate_state(), [_attested(BOOT), _attested(ROTATE_INTENT)], ROTATE_DIGEST)
        if step == "checkpoint"
        else (CONFIRMED, [BOOT, ROTATE_INTENT, _attested(DONE)], tr.entry_digest(DONE))
    )
    steps, calls = _rotate(
        tmp_path,
        step,
        state,
        anchor,
        entry = entry,
        deployments = [_reserved("dev", "gate")],
        runs = RUNNING,
    )
    assert _stopped(steps) == ["Hold the run to the live reservations, before any plan"]
    said = next(step for step in steps if step["outcome"] == "failure")["stdout"]
    assert "run 555" in said and "REFUSED" not in said
    assert not _terraform(calls, "plan") and not _terraform(calls, "apply")


@pytest.mark.parametrize("step, entry, older, match", [
    ("", ROTATE_DIGEST, False, "names one step"),
    ("rotate", ROTATE_DIGEST, False, "names one step"),
    ("checkpoint", "", False, "no entry's digest"),
    ("checkpoint", "A" * 64, False, "no entry's digest"),
    ("checkpoint", ROTATE_DIGEST, True, "never an older one"),
])
def test_the_rotate_step_is_held_to_its_mode_before_the_helpers(tmp_path, step, entry, older, match):
    flow = yaml.safe_load(WORKFLOW.read_text(encoding = "utf-8"))
    job  = copy.deepcopy(flow["jobs"]["run"])
    if older:
        hold = next(step for step in job["steps"] if step["name"] == "Hold the rotate step to its mode")
        hold["env"]["OLDER"] = "true"
    steps, calls = _rotate(tmp_path, step, _rotate_state(), [BOOT], entry = entry, job = job)
    assert _stopped(steps) == ["Hold the rotate step to its mode"]
    assert match in next(step for step in steps if step["outcome"] == "failure")["stdout"]
    assert not [call for call in calls if call["kind"] in ("terraform", "release")]


def test_a_rotate_step_named_in_another_mode_is_refused(tmp_path):
    steps, _calls_made = _run(tmp_path, "apply", 2, rotate_step = "checkpoint", rotate_entry = ROTATE_DIGEST)
    assert _stopped(steps) == ["Hold the rotate step to its mode"]


def test_a_release_declaring_contract_1_never_runs_a_rotate_step(tmp_path):
    steps, calls = _rotate(
        tmp_path,
        "checkpoint",
        _rotate_state(),
        [_attested(BOOT), _attested(ROTATE_INTENT)],
        contract = 1,
    )
    assert _stopped(steps) == ["Hold the rotate mode to run contract 2"]
    assert not _terraform(calls, "init")


@pytest.mark.parametrize("marker, said", [
    ("v1.3.0", "defers"),
    ("v1.1.0", "defers"),
    (None, "no release marker"),
])
def test_a_marker_not_the_callers_release_stops_before_any_release_script_reads_the_state(tmp_path, marker, said):
    # the caller resolved 1.2.0, and under the group the state names another release or none (Round Table 126, L10)
    state = _rotate_state()
    if marker is None:
        del state["outputs"]["release"]
    else:
        state["outputs"]["release"]["value"] = marker
    steps, calls = _rotate(tmp_path, "checkpoint", state, [_attested(BOOT), _attested(ROTATE_INTENT)])
    assert _stopped(steps) == ["Hold the state before the plan"]
    stdout = next(step for step in steps if step["outcome"] == "failure")["stdout"]
    assert said in stdout and ("REFUSED" not in stdout) == (marker is not None)
    assert not _releases(calls) and not (tmp_path / "runner-temp" / "tf-secrets.json").exists()
    assert not _terraform(calls, "plan") and not _terraform(calls, "apply")
    assert not [call for call in calls if call["kind"] == "gh" and "POST" in call["args"]]


def test_an_intent_derived_at_another_commit_stops_at_the_anchor(tmp_path):
    # a tag moved to another commit under the same release since the intent's verify (Round Table 126, L10)
    moved = rotation_intent(commit = "b" * 40)
    steps, calls = _rotate(
        tmp_path,
        "checkpoint",
        _rotate_state(),
        [_attested(BOOT), _attested(moved)],
        entry = tr.entry_digest(moved),
    )
    assert _stopped(steps) == ["Read the anchor from the state's head"]
    assert "acts on no other release or commit" in next(s for s in steps if s["outcome"] == "failure")["stdout"]
    assert all(call["script"] != "tf_inputs.py" for call in _releases(calls)) and not _terraform(calls, "apply")


def test_a_head_moved_since_the_rotate_steps_read_stops_it_before_the_apply(tmp_path):
    moved = _rotate_state(head = ROTATE_INTENT, applied = BOOT, pending = True)
    steps, calls = _rotate(
        tmp_path,
        "checkpoint",
        _rotate_state(),
        [_attested(BOOT), _attested(ROTATE_INTENT)],
        moved = moved,
        plan = _moving({"applied": BOOT, "head": ROTATE_INTENT, "pending": True}),
    )
    assert _stopped(steps) == ["Hold the state's head to this run's read, just before the write"]
    assert _terraform(calls, "plan") and not _terraform(calls, "apply")

# ======================================================================================================================
# The phase's apply, held by the rotation's checker (the design's 5.9, Round Table 129, step 3d-3b)
# ======================================================================================================================

def test_a_phases_apply_makes_its_transitions_and_applies_the_plan_its_checker_read(tmp_path):
    steps, calls = _rotate(
        tmp_path,
        "apply",
        CHECKPOINTED,
        [_attested(BOOT), _attested(ROTATE_INTENT)],
        plan = PHASE_PLAN,
    )
    assert _failed(steps) == []
    snapshot = json.loads(_preflight(calls)["env"]["TF_ROTATION_SNAPSHOT"])
    assert snapshot["resources"] == ROTATE_INTENT["resources"]
    assert snapshot["output"] == {"applied": BOOT, "head": ROTATE_INTENT, "pending": True}
    assert _ran(steps, "Check the rotate step's plan, the rotation's checker") == "success"
    assert _ran(steps, "Hold the plan to the one the rotation's checker read") == "success"
    # the release's rules built from the plan after the checker passed, the call a refusal never reaches
    assert any("--full-out" in call["argv"] for call in _releases(calls))
    # the binary applied is the one the stub's plan wrote and the checker's JSON was decoded from
    assert [call["plan_sha256"] for call in _terraform(calls, "apply")] == [hashlib.sha256(b"plan").hexdigest()]
    assert all(_ran(steps, name) == "skipped" for name in SEAL_STEPS)
    assert not [row for row in _deployments_written(tmp_path) if tr.CLAIM_KEY in (row.get("payload") or {})]


def test_an_apply_resumed_after_a_partial_result_makes_the_rest_alone(tmp_path):
    # the secret's change proved by a failed apply, the accepted one's create the plan's (Round Table 129, L3)
    state = _rotate_state(head = ROTATE_INTENT, applied = BOOT, pending = True, secret_side = "after")
    plan  = copy.deepcopy(PHASE_PLAN)
    held  = {"value_wo_version": 7, "comment": "accepts B"}
    plan["resource_changes"][0]["change"].update({"actions": ["no-op"], "before": held, "after": held})
    steps, calls = _rotate(tmp_path, "apply", state, [_attested(BOOT), _attested(ROTATE_INTENT)], plan = plan)
    assert _failed(steps) == [] and _terraform(calls, "apply")


def test_a_phases_plan_changing_another_address_stops_at_the_checker(tmp_path):
    plan = copy.deepcopy(PHASE_PLAN)
    plan["resource_changes"].append({
        "address": OUTSIDE,
        "change": {"actions": ["update"], "before": {"value_wo_version": 3}, "after": {"value_wo_version": 4}},
    })
    steps, calls = _rotate(tmp_path, "apply", CHECKPOINTED, [_attested(BOOT), _attested(ROTATE_INTENT)], plan = plan)
    assert _stopped(steps) == ["Check the rotate step's plan, the rotation's checker"]
    assert OUTSIDE in next(step for step in steps if step["outcome"] == "failure")["stdout"]
    assert not _terraform(calls, "apply")
    # the release's rules built from the plan, its first script to read it, never run after a refusal
    assert all("--full-out" not in call["argv"] for call in _releases(calls))


def test_drift_in_a_checkpoint_stops_it_before_pending_is_set(tmp_path):
    # an outside change a refresh found, which the checkpoint's apply would write into the state (Round Table 129, L2)
    plan = {
        "resource_changes": [],
        "output_changes": {},
        "resource_drift": [{"address": OUTSIDE, "change": {"actions": ["update"]}}],
    }
    steps, calls = _rotate(
        tmp_path,
        "checkpoint",
        _rotate_state(),
        [_attested(BOOT), _attested(ROTATE_INTENT)],
        plan = plan,
    )
    assert _stopped(steps) == ["Check the rotate step's plan, the rotation's checker"]
    assert not _terraform(calls, "apply")


def test_a_plan_changed_after_its_check_is_refused_before_the_apply(tmp_path):
    flow  = yaml.safe_load(WORKFLOW.read_text(encoding = "utf-8"))
    job   = copy.deepcopy(flow["jobs"]["run"])
    names = [step.get("name") for step in job["steps"]]
    job["steps"].insert(names.index("Check the rotate step's plan, the rotation's checker") + 1, {
        "name": "Change the plan after its check",
        "run": 'printf other > "$RUNNER_TEMP/tfplan"',
    })
    steps, calls = _rotate(
        tmp_path,
        "apply",
        CHECKPOINTED,
        [_attested(BOOT), _attested(ROTATE_INTENT)],
        plan = PHASE_PLAN,
        job = job,
    )
    assert _stopped(steps) == ["Hold the plan to the one the rotation's checker read"]
    assert not _terraform(calls, "apply")

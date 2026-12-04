"""
The run job of terraform-run.yml run step by step, per contract and mode, against stub release scripts (D-117).

The freeze of each contract reads the workflow's text, which would miss a value one step hands a later one through
GITHUB_ENV or a file (Codex's read of the contracts, its second condition). So here the run job's own shell runs in
order in bash, each condition evaluated and each output and GITHUB_ENV write passed on as GitHub passes them, with
stubs for Terraform, gh, curl, git, tar and every script of the release, which record what each call receives. The
helper's commands on the handoff run for real, run-contract, identity, secrets-file, enrollment, anchor and
state-digest, and the rest are stubbed. Every value is synthetic.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest
import terraform_run as tr
import yaml
from tests.workflow_runner import expand, posix_env, run_job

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
BOOT       = VECTORS["anchor"]["bootstrap"]["entry"]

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

# each contract and mode run, the rotate mode's runs contract 2's alone
CASES = [(mode, 1) for mode in MODES if mode != "rotate"] + [(mode, 2) for mode in MODES]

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
    "rotate": ["tf_inputs", "tf_state_rules", "tf_state_extra", "tf_state_proof"],
}

# a stand in for python3, the release's scripts recorded and given their outputs, the helper's handoff commands run
# for real and its others stubbed, and inline scripts run by the real interpreter
PYTHON_STUB = r'''
import json, os, subprocess, sys
from pathlib import Path

REAL    = os.environ["REAL_PYTHON"]
TEMP    = os.environ.get("RUNNER_TEMP", "")
HANDOFF = {"run-contract", "at-least", "identity", "secrets-file", "enrollment", "anchor", "state-digest"}
WATCHED = ("TF_ROTATION_SNAPSHOT", "TF_ROTATION_HELD_VERSIONS", "TF_ROTATION_HOLD_KIND", "MANIFEST_PATH")
WRITES  = {"tf_inputs.py": ("--var-file", "--hashes", "--search"), "tf_state_rules.py": ("--existing-out",
                                                                                         "--full-out")}

def log(entry):
    with open(os.environ["FAKE_LOG"], "a", encoding = "utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")

def flag(args, name):
    return args[args.index(name) + 1] if name in args else None

args = sys.argv[1:]
if not args or args[0] in ("-", "-c"):
    sys.exit(subprocess.run([REAL, *args]).returncode)
if args[0] == os.environ.get("HELPER"):
    log({"kind": "helper", "command": args[1]})
    if args[1] in HANDOFF:
        sys.exit(subprocess.run([REAL, *args]).returncode)
    if args[1] in ("verify", "seal-version"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding = "utf-8") as handle:
            handle.write("terraform_version=" + os.environ["FAKE_TF_VERSION"] + "\n")
    if args[1] in ("seal", "record-seal"):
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

# a stand in for Terraform, each call recorded and answered as a root holding one project would
TERRAFORM_STUB = r'''
import json, os, sys
from pathlib import Path

args  = [arg for arg in sys.argv[1:] if not arg.startswith("-chdir=")]
found = Path(os.environ.get("RUNNER_TEMP", ""), "tf-secrets.json").exists()
with open(os.environ["FAKE_LOG"], "a", encoding = "utf-8") as handle:
    handle.write(json.dumps({"kind": "terraform", "args": args[:2], "secrets_file": found}) + "\n")
if args[:2] == ["version", "-json"]:
    print(json.dumps({"terraform_version": os.environ["FAKE_TF_VERSION"]}))
elif args[:2] == ["providers", "schema"]:
    print("{}")
elif args[:2] == ["state", "list"]:
    print("example_project.this")
elif args[:2] == ["state", "pull"]:
    print(Path(os.environ["FAKE_STATE"]).read_text(encoding = "utf-8"), end = "")
elif args[:1] == ["plan"]:
    Path(next(arg.split("=", 1)[1] for arg in args if arg.startswith("-out="))).write_text("plan", encoding = "utf-8")
    sys.exit(2)
elif args[:1] == ["show"]:
    print(json.dumps({"resource_changes": [], "output_changes": {}}) if "-json" in args else "no changes")
elif args[:2] == ["output", "-raw"]:
    print("v1.0.0", end = "")
'''

# a stand in for gh, the anchor's records listed from the test's file and every write answered with an id
GH_STUB = r'''
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a", encoding = "utf-8") as handle:
    handle.write(json.dumps({"kind": "gh", "args": args[:3]}) + "\n")
if any("environment=rotation-anchor-" in arg for arg in args):
    print(Path(os.environ["FAKE_ANCHOR"]).read_text(encoding = "utf-8"), end = "")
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


def _uses(temp: Path, log: Path):
    def play(step: dict, context: dict[str, object]) -> str:
        name = step["name"]
        if name.startswith("Set up Terraform"):
            # the version the step would install, as GitHub would render it
            version = expand(str(step["with"]["terraform_version"]), context)
            with log.open("a", encoding = "utf-8") as handle:
                handle.write(json.dumps({"kind": "setup", "version": version}) + "\n")
        elif name == "Download the gate's plan":
            (temp / "gate").mkdir(exist_ok = True)
            (temp / "gate" / "tfplan").write_text("plan", encoding = "utf-8")
            (temp / "gate" / "manifest.json").write_text("{}", encoding = "utf-8")
        elif name.startswith("Download the sealed plan back"):
            (temp / "gate").mkdir(exist_ok = True)
            for path in (temp / "sealed").iterdir():
                shutil.copy(path, temp / "gate" / path.name)
        return "success"


    return play


def _run(
    tmp_path: Path,
    mode: str,
    contract: int,
    *,
    enrolled: str = "",
    state: dict | None = None,
    anchor: list[dict] | None = None,
    job: dict | None = None,
) -> tuple[list[dict], list[dict]]:
    """
    The run job run once, the workflow's own unless a changed one is given, answering each step's outcome and every
    recorded call in order.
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
    ):
        folder.mkdir(parents = True, exist_ok = True)
    (work / "manifest" / "run_contract.json").write_text(json.dumps({"contract": contract}), encoding = "utf-8")
    for root in ("dev", "prod"):
        (work / "environments" / root / ".terraform.lock.hcl").write_text("# lock\n", encoding = "utf-8")
    shutil.copy(HELPER, work / "_kdf_cicd" / "scripts" / "terraform_run.py")
    stored = state if state is not None else {"version": 4, "lineage": "example-lineage", "serial": 7, "outputs": {}}
    (tmp_path / "state.json").write_text(json.dumps(stored), encoding = "utf-8")
    lines = "".join(json.dumps({"id": i, "entry": entry}) + "\n" for i, entry in enumerate(anchor or []))
    (tmp_path / "anchor.jsonl").write_text(lines, encoding = "utf-8")
    (tmp_path / "jwks.json").write_text(json.dumps({"keys": []}), encoding = "utf-8")
    stubs = _stubs(tmp_path / "stubs")
    env   = posix_env()
    env.update({
        "PATH": f"{stubs.as_posix()}{os.pathsep}{env.get('PATH', '')}",
        "REAL_PYTHON": Path(sys.executable).as_posix(),
        "REAL_SHA256SUM": Path(shutil.which("sha256sum") or "/usr/bin/sha256sum").as_posix(),
        "FAKE_LOG": (tmp_path / "calls.jsonl").as_posix(),
        "FAKE_STATE": (tmp_path / "state.json").as_posix(),
        "FAKE_ANCHOR": (tmp_path / "anchor.jsonl").as_posix(),
        "FAKE_JWKS": (tmp_path / "jwks.json").as_posix(),
        "FAKE_TF_VERSION": TF_VERSION,
        "RUNNER_TEMP": temp.as_posix(),
        "GITHUB_STEP_SUMMARY": (tmp_path / "summary.md").as_posix(),
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_RUN_ID": "100",
        "GITHUB_RUN_ATTEMPT": "1",
    })
    job   = job or yaml.safe_load(WORKFLOW.read_text(encoding = "utf-8"))["jobs"]["run"]
    steps = run_job(
        job,
        _context(mode, environment, switch, enrolled, temp),
        cwd = work,
        temp = tmp_path,
        base_env = env,
        bash = BASH,
        uses = _uses(temp, tmp_path / "calls.jsonl"),
    )
    log   = tmp_path / "calls.jsonl"
    calls = [json.loads(line) for line in log.read_text(encoding = "utf-8").splitlines()] if log.exists() else []
    return steps, calls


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
    init = _first(calls, lambda call: call["kind"] == "terraform" and call["args"][:1] == ["init"])
    at   = calls.index(preflight)
    if contract == 1:
        # contract 1 as merged, before any connection, no snapshot, no search file
        assert at < init and "--search" not in preflight["argv"]
        assert preflight["env"]["TF_ROTATION_SNAPSHOT"] is None
    else:
        assert preflight["argv"][-2:] == ["--search", f"{(tmp_path / 'runner-temp').as_posix()}/tf-search.json"]
        if mode == "recovery":
            # the scratch recovery reads no anchor, so the release is handed none and refuses (step 3d's own job)
            assert preflight["env"]["TF_ROTATION_SNAPSHOT"] is None and at > init
        else:
            pull = _first(calls, lambda call: call["kind"] == "terraform" and call["args"] == ["state", "pull"])
            assert init < pull < at
            first_use = VECTORS["envelopes"]["first_use"].replace('"dev"', f'"{MODES[mode][0]}"')
            assert preflight["env"]["TF_ROTATION_SNAPSHOT"] == first_use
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
    # D-117)
    steps, calls = _run(tmp_path, "deploy", contract)
    assert _failed(steps) == []
    helper    = [call["command"] for call in calls if call["kind"] == "helper"]
    setups    = [call["version"] for call in calls if call["kind"] == "setup"]
    init      = _first(calls, lambda call: call["kind"] == "terraform" and call["args"][:1] == ["init"])
    verify    = _first(calls, lambda call: call["kind"] == "helper" and call["command"] == "verify")
    preflight = _first(calls, lambda call: call["kind"] == "release" and call["script"] == "tf_inputs.py")
    apply     = _first(calls, lambda call: call["kind"] == "terraform" and call["args"][:1] == ["apply"])
    assert setups == [TF_VERSION]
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

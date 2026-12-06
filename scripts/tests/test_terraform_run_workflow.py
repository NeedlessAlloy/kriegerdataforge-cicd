"""
Contract tests for .github/workflows/terraform-run.yml, the reusable terraform workflow (terraform in Actions, design
5.6 to 5.8).

The workflow is read as YAML and as text. Its switch rule runs as a real shell with each mode and switch, so the rule
is tested as it runs and not as it reads. Nothing here reaches GitHub or Terraform.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import terraform_run as tr
import yaml
from tests.workflow_runner import evaluate, truthy

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "terraform-run.yml"
MODES    = ("apply", "gate-plan", "deploy", "validate", "recovery", "repair", "acceptance", "rotate")
PINNED   = re.compile(r"[^@\s]+@[0-9a-f]{40}")

# each switch as the switch step names it, the switches job's output that carries it and the variable read, read once
# where no environment can shadow it and again under OWN_ in each job that decides (design 5.3)
SWITCHES = (
    ("SWITCH_DEV", "actions_dev", "TF_ACTIONS_ON_DEV"),
    ("SWITCH_PROD", "actions_prod", "TF_ACTIONS_ON_PROD"),
    ("ROTATION_DEV", "rotation_dev", "ROTATION_ON_DEV"),
    ("ROTATION_PROD", "rotation_prod", "ROTATION_ON_PROD"),
    ("ENROLLED_DEV", "enrolled_dev", "ROTATION_ENROLLED_DEV"),
    ("ENROLLED_PROD", "enrolled_prod", "ROTATION_ENROLLED_PROD"),
)

# a scheduled DEV rotation with its slice armed, its enrollment switch a made up binding
ARMED_DEV = {
    "MODE":         "rotate",
    "TARGET":       "dev",
    "EVENT":        "schedule",
    "KIND":         "scheduled",
    "SWITCH_DEV":   "true",
    "ROTATION_DEV": "slice-a",
    "ENROLLED_DEV": "made-up-binding",
}

# contract 1, the interface as merged, frozen (design 5.6, Round Table 92, L12), contract 2 frozen beside it, and the
# clause a step one contract alone runs names it by (D-118)
CONTRACT_1      = Path(__file__).resolve().parent / "fixtures" / "terraform_run" / "contract_1.json"
CONTRACT_2      = Path(__file__).resolve().parent / "fixtures" / "terraform_run" / "contract_2.json"
CONTRACT_CLAUSE = re.compile(r"steps\.contract\.outputs\.number == '([0-9]+)'")

# the lines contract 2's preflight adds before its call, the snapshot handed in its one variable inside the step alone
SNAPSHOT_LINES = [
    'if [ -f "$RUNNER_TEMP/tf-snapshot.json" ]; then',
    'TF_ROTATION_SNAPSHOT="$(cat "$RUNNER_TEMP/tf-snapshot.json")"',
    "export TF_ROTATION_SNAPSHOT",
    "fi",
]

# the hold's two variables beside the snapshot, the rotate mode's alone, its versions file written by that mode only
# (the design's 5.9, step 3d-3)
HOLD_LINES = [
    'if [ -f "$RUNNER_TEMP/tf-held.json" ]; then',
    'TF_ROTATION_HELD_VERSIONS="$(cat "$RUNNER_TEMP/tf-held.json")"',
    'TF_ROTATION_HOLD_KIND="$HOLD_KIND"',
    "export TF_ROTATION_HELD_VERSIONS TF_ROTATION_HOLD_KIND",
    "fi",
]

# a call of a release script, python3 running it by its path in the caller's checkout, never one of cicd's own under
# _kdf_cicd/, so a message naming a script is no call
RELEASE_CALL = re.compile(r"(?<![\w/.$-])python3 scripts/[a-z_]+\.py")

# the names the workflow reads from the release, a path in its checkout, its lock file and its policies
RELEASE_NAMES = re.compile(
    r"(?<![\w/.$-])(?:manifest|scripts|environments|modules|policy)/[\w.-]+(?:/[\w.-]+)*"
    r"|\.terraform\.lock\.hcl|--policy \S+"
)

# the names the workflow asks of the release's root, each variable it sets, each variables file it passes and each
# output it reads, however the argument is quoted (Codex's second read of 3b, of e5cdd09, finding 3)
ROOT_NAMES = (
    (re.compile(r"-var(?:\s+|=)[\"']?([A-Za-z_][\w-]*)[\"']?="), "-var {}"),
    (re.compile(r"-var-file(?:\s+|=)[\"']?([^\"'\s]+)"), "-var-file {}"),
    (re.compile(r"\boutput(?:\s+-[\w=-]+)*\s+[\"']?([A-Za-z_][\w-]*)"), "output {}"),
)

# a Terraform call against the release's root, which reads the root's files, variables, outputs and backend, so each
# is frozen whole with its step's condition (Codex's third read of 3b, of bc1fca8, findings 2 and 3)
TERRAFORM_CALL = re.compile(r"(?<![\w/.$-])terraform\s+-chdir=")

# the keys of a step and of the job that decide whether a step runs, what it reads and what a failure does
STEP_KEYS = ("if", "env", "continue-on-error", "shell", "working-directory")
JOB_KEYS  = ("env", "defaults", "continue-on-error")

# the lines of each verify that may touch the folder a download fills, a read of the copy, its verify and its copy to
# the apply's path, in that order
GATE_VERIFY = " ".join([
    'python3 "$HELPER" verify --manifest "$RUNNER_TEMP/gate/manifest.json"',
    '--expected "$RUNNER_TEMP/expected.json" --floor "$TF_FLOOR" --max-age-hours "$MAX_AGE"',
])
GATE_LINES  = [
    "plan_sha=\"$(sha256sum \"$RUNNER_TEMP/gate/tfplan\" | cut -d' ' -f1)\"",
    GATE_VERIFY,
    'cp "$RUNNER_TEMP/gate/tfplan" "$RUNNER_TEMP/tfplan"',
]

# the one step besides the verifies that reads the folder a download fills, contract 2's deploy reading the manifest's
# seal, schema and floor and its Terraform before that Terraform is installed, its lines these and the plan never named
# (the deploy mode's order, D-118)
SEAL_READ  = "Check the gate's seal and read its Terraform"
SEAL_LINES = [
    "set -euo pipefail",
    'python3 "$HELPER" seal-version --manifest "$RUNNER_TEMP/gate/manifest.json" --floor "$TF_FLOOR"',
]

# the folder a download fills, however the runner's temporary folder is spelled or reached, the keys a guarded step may
# carry, so no failure override, shell or folder of its own slips in, the seal read's exact values, and a write to the
# apply's path, a redirect, a plan's -out or a copy or move whose last word is it (Round Table 124, L2 and L10)
GATE_FOLDER  = re.compile(r"(\$RUNNER_TEMP|\$\{RUNNER_TEMP\}|\$\{\{\s*runner\.temp\s*\}\})/gate\b|(?<![\w/$.{}-])gate/")
GUARDED_KEYS = {"name", "id", "if", "env", "run"}
SEAL_ENV     = {"TF_MANIFEST_KEY": "${{ secrets.TF_MANIFEST_KEY }}", "TF_FLOOR": "${{ inputs.terraform_floor }}"}
TEMP_PLAN    = r"\"?((\$RUNNER_TEMP|\$\{RUNNER_TEMP\}|\$\{\{\s*runner\.temp\s*\}\})/|\./)?tfplan\"?(?=\s|$|\))"
PLAN_WRITE   = re.compile(rf"(>|-out=)\s*{TEMP_PLAN}|\b(cp|mv|ln|install|tee)\b.*\s{TEMP_PLAN}\s*$")

# the one action a deploy runs between its verify and the apply, contract 1's Terraform installed after its verify, so
# no other action can write the verified copy unseen (Codex's read of 0279bed, finding 5)
WINDOW_ACTIONS = ("Set up Terraform for the deploy",)

# the three verifies by name, the deploy's under each contract and acceptance's
VERIFY_NAMES = (
    "Verify the gate's manifest",
    "Verify the gate's manifest, contract 2",
    "Verify the downloaded copy",
)

# the run job's start, the deployer check's success named for every mode since a status call drops each need's implied
# success, the live head's success for a recovery and its skip for every other (Round Table 124, L6)
RUN_CONDITION = " ".join([
    "needs.authorize.result == 'success' && !cancelled()",
    "&& (inputs.mode == 'recovery' && needs.recovery_head.result == 'success'",
    "|| inputs.mode != 'recovery' && needs.recovery_head.result == 'skipped')",
    "&& github.actor == github.triggering_actor",
])

# what the live head's job hands on, every value public, and the scratch job's hold of it
HEAD_OUTPUTS = ("attempt", "contract", "enrolled", "commitments", "envelope", "live_head")
HEAD_HOLD    = "Hold the scratch backend to the live head, before any connection"

# the apply's own lines, the verified plan at its fixed path and nothing else applied
APPLY_LINES = [
    "set -euo pipefail",
    " ".join([
        'terraform -chdir="$TF_DIR" apply -input=false -var-file="$RUNNER_TEMP/tf-inputs.tfvars.json"',
        '"$RUNNER_TEMP/tfplan"',
    ]),
]

# a Terraform for the repair push's step run as a shell, failing as the real one did when the root's own relative path
# is not there beside the folder it runs in, and recording each call's folder, data folder and backend string (D-108)
FAKE_TERRAFORM = """
import json, os, sys
args  = sys.argv[1:]
chdir = next(a.split("=", 1)[1] for a in args if a.startswith("-chdir="))
rest  = [a for a in args if not a.startswith("-chdir=")]
conn  = os.environ.get("PG_CONN_STR")
call  = {"chdir": chdir, "args": rest, "data_dir": os.environ.get("TF_DATA_DIR"), "conn": conn}
with open(os.environ["FAKE_TF_LOG"], "a", encoding = "utf-8") as log:
    log.write(json.dumps(call) + "\\n")
if not os.path.exists(os.path.join(chdir, "..", "..", "manifest", "manifest.json")):
    print("Error: Invalid function argument, no file exists at ./../../manifest/manifest.json")
    sys.exit(1)
if rest[:2] == ["state", "pull"]:
    which = "FAKE_CANDIDATE" if conn == os.environ["FAKE_RECOVERY"] else "FAKE_LIVE"
    with open(os.environ[which], encoding = "utf-8") as fh:
        sys.stdout.write(fh.read())
sys.exit(0)
"""


@pytest.fixture(scope = "module")
def text() -> str:
    """
    The workflow's text.
    """
    return WORKFLOW.read_text(encoding = "utf-8")


@pytest.fixture(scope = "module")
def flow(text: str) -> dict:
    """
    The workflow parsed, PyYAML reading the key on as True.
    """
    return yaml.safe_load(text)


def _steps(flow: dict, job: str) -> list[dict]:
    """
    A job's steps.
    """
    return flow["jobs"][job]["steps"]


def _index(steps: list[dict], name: str) -> int:
    """
    The position of the first step whose name holds the words given.
    """
    for i, step in enumerate(steps):
        if name in step.get("name", ""):
            return i
    raise AssertionError(f"no step named {name!r}")


def _bash() -> str | None:
    """
    A bash to run a step's shell, Git Bash on Windows.
    """
    git_bash = Path("C:/Program Files/Git/bin/bash.exe")
    if git_bash.exists():
        return str(git_bash)
    return None if os.name == "nt" else shutil.which("bash")

# ======================================================================================================================
# The interface
# ======================================================================================================================

class TestInterface:
    """
    A reusable workflow alone, its inputs the contract the terraform repo's callers meet.
    """
    def test_it_is_called_and_never_triggered(self, flow):
        assert list(flow[True]) == ["workflow_call"]


    @pytest.mark.parametrize("name", [
        "mode", "environment", "release", "expected_commit", "release_floor", "terraform_version",
    ])
    def test_each_required_input_is_a_string(self, flow, name):
        spec = flow[True]["workflow_call"]["inputs"][name]
        assert spec["required"] is True
        assert spec["type"] == "string"


    def test_every_mode_is_named_in_the_mode_inputs_description(self, flow):
        description = flow[True]["workflow_call"]["inputs"]["mode"]["description"]
        for mode in MODES:
            assert mode in description


    def test_the_rotate_kind_is_an_optional_string(self, flow):
        spec = flow[True]["workflow_call"]["inputs"]["rotate_kind"]
        assert spec["required"] is False and spec["type"] == "string" and spec["default"] == ""


    def test_the_workflow_grants_nothing_itself(self, flow):
        assert flow["permissions"] == {}


    def test_every_action_is_pinned_to_a_commit(self, text):
        for line in text.splitlines():
            match = re.match(r"\s*(?:-\s*)?uses:\s*(\S+)", line)
            if match and not match.group(1).startswith("./"):
                assert PINNED.fullmatch(match.group(1)), f"an action not pinned to a commit: {line.strip()}"

# ======================================================================================================================
# The jobs
# ======================================================================================================================

class TestJobs:
    """
    The deployer and switch check holding nothing, then one job in the environment.
    """
    def test_the_switches_are_read_in_a_job_that_names_no_environment_and_holds_nothing(self, flow):
        # an environment's variable takes precedence over the repository's of the same name in a job naming it, and
        # the writer can write variables in every terraform environment (design 5.3)
        job = flow["jobs"]["switches"]
        assert "environment" not in job and "needs" not in job
        assert job["permissions"] == {}
        assert job["outputs"] == {output: "${{ vars.%s }}" % variable for _, output, variable in SWITCHES}
        assert all("uses" not in step for step in job["steps"])


    def test_the_authorize_job_holds_no_environment_and_reads_alone(self, flow):
        job = flow["jobs"]["authorize"]
        assert "environment" not in job
        assert job["permissions"] == {"contents": "read"}
        assert job["needs"] == "switches"


    def test_the_run_job_is_in_the_environment_after_the_check(self, flow):
        job = flow["jobs"]["run"]
        assert job["environment"] == "${{ inputs.environment }}"
        assert job["needs"] == ["switches", "authorize", "recovery_head"]
        assert " ".join(job["if"].split()) == RUN_CONDITION


    def test_the_run_job_takes_its_environments_group_with_cancellation_off(self, flow):
        assert flow["jobs"]["run"]["concurrency"] == {
            "group": "terraform-${{ inputs.environment }}",
            "cancel-in-progress": False,
        }


    def test_the_run_job_ends_before_githubs_six_hours(self, flow):
        assert 0 < flow["jobs"]["run"]["timeout-minutes"] <= 330


    def test_the_run_job_grants_exactly_what_it_uses(self, flow):
        assert flow["jobs"]["run"]["permissions"] == {"contents": "read", "actions": "read", "deployments": "write"}

# ======================================================================================================================
# The switch, run as a shell
# ======================================================================================================================

def _switch(flow: dict, tmp_path: Path, job: str = "authorize", **values: str) -> subprocess.CompletedProcess:
    """
    A job's switch step run in bash. The switches as the job naming no environment read them, empty unless given, the
    job's own read equal to them unless an OWN_ value is given, and the owner's dispatch on its first attempt unless
    EVENT or ATTEMPT is.
    """
    shell = _bash()
    if shell is None:
        pytest.skip("no bash to run the step's shell")
    steps  = _steps(flow, job)
    script = steps[_index(steps, "switch")]["run"]
    (tmp_path / "step.sh").write_text(script, encoding = "utf-8", newline = "\n")
    env = {"MODE": "", "TARGET": "", "KIND": "", "EVENT": "workflow_dispatch", "ATTEMPT": "1"}
    env.update({name: "" for name, _, _ in SWITCHES})
    env.update(values)
    for name, _, _ in SWITCHES:
        env.setdefault("OWN_" + name, env[name])
    return subprocess.run(
        [shell, "step.sh"],
        cwd = tmp_path,
        env = {**os.environ, **env},
        capture_output = True,
        text = True,
        check = False,
    )


def _run_certify(flow: dict, tmp_path: Path, state: bytes, named: str) -> tuple[subprocess.CompletedProcess, Path]:
    """
    The validate's certify step run in bash on a pulled state with a named digest, the real helper reached through a
    python3 on the path, and the runner's folder holding its summary and outputs.
    """
    shell = _bash()
    if shell is None:
        pytest.skip("no bash to run the step's shell")
    steps  = _steps(flow, "run")
    script = steps[_index(steps, "Certify the named state")]["run"]
    (tmp_path / "step.sh").write_text(script, encoding = "utf-8", newline = "\n")
    programs = tmp_path / "bin"
    programs.mkdir()
    python = programs / "python3"
    python.write_text('#!/usr/bin/env bash\nexec "$FAKE_PY" "$@"\n', encoding = "utf-8", newline = "\n")
    python.chmod(0o755)
    runner = tmp_path / "runner"
    runner.mkdir()
    (runner / "before.json").write_bytes(state)
    (runner / "tfplan.proof.json").write_text(json.dumps({"resource_changes": []}), encoding = "utf-8")
    env = {
        **os.environ,
        "PATH": os.pathsep.join([programs.as_posix(), os.environ.get("PATH", "")]),
        "FAKE_PY": Path(sys.executable).as_posix(),
        "HELPER": Path(tr.__file__).as_posix(),
        "RUNNER_TEMP": runner.as_posix(),
        "TARGET": "dev",
        "RELEASE": "0.11.0",
        "CERTIFY_DIGEST": named,
        "GITHUB_STEP_SUMMARY": (runner / "summary.md").as_posix(),
        "GITHUB_OUTPUT": (runner / "output").as_posix(),
    }
    run = subprocess.run(
        [shell, "--noprofile", "--norc", "step.sh"],
        cwd = tmp_path,
        env = env,
        capture_output = True,
        text = True,
        check = False,
    )
    return run, runner


def _run_push(flow: dict, tmp_path: Path, live_sha: str | None = None) -> tuple[subprocess.CompletedProcess, list]:
    """
    The repair's push step run in bash in a made up checkout whose root reads ../../manifest, as the terraform repo's
    does, the real helper's bind-push between a fake Terraform's pulls, and each Terraform call it made.
    """
    shell = _bash()
    if shell is None:
        pytest.skip("no bash to run the step's shell")
    steps  = _steps(flow, "run")
    script = steps[_index(steps, "Repair, push the candidate")]["run"]
    repo   = tmp_path / "repo"
    (repo / "environments" / "dev").mkdir(parents = True)
    (repo / "manifest").mkdir()
    (repo / "manifest" / "manifest.json").write_text("{}", encoding = "utf-8")
    (repo / "step.sh").write_text(script, encoding = "utf-8", newline = "\n")
    programs = tmp_path / "bin"
    programs.mkdir()
    fake = tmp_path / "fake_terraform.py"
    fake.write_text(FAKE_TERRAFORM, encoding = "utf-8")
    for name, target in (("python3", '"$@"'), ("terraform", '"$FAKE_TF" "$@"')):
        program = programs / name
        program.write_text(f'#!/usr/bin/env bash\nexec "$FAKE_PY" {target}\n', encoding = "utf-8", newline = "\n")
        program.chmod(0o755)
    runner = tmp_path / "runner"
    runner.mkdir()
    # two states of one lineage and serial that differ, so a read of one through the other's string breaks the binding
    candidate = b'{"version": 4, "serial": 5, "lineage": "l", "outputs": {"from": {"value": "scratch"}}}'
    live      = b'{"version": 4, "serial": 5, "lineage": "l", "outputs": {"from": {"value": "live"}}}'
    (tmp_path / "candidate.json").write_bytes(candidate)
    (tmp_path / "live.json").write_bytes(live)
    env = {
        **os.environ,
        "PATH": os.pathsep.join([programs.as_posix(), os.environ.get("PATH", "")]),
        "FAKE_PY": Path(sys.executable).as_posix(),
        "FAKE_TF": fake.as_posix(),
        "FAKE_TF_LOG": (tmp_path / "calls.jsonl").as_posix(),
        "FAKE_RECOVERY": "postgresql://r:kdfmk-scratch-made-up@db.example.test/scratch",
        "FAKE_CANDIDATE": (tmp_path / "candidate.json").as_posix(),
        "FAKE_LIVE": (tmp_path / "live.json").as_posix(),
        "HELPER": Path(tr.__file__).as_posix(),
        "RUNNER_TEMP": runner.as_posix(),
        "TF_DIR": "environments/dev",
        "PG_CONN_STR": "postgresql://w:kdfmk-live-made-up@db.example.test/terraform",
        "RECOVERY_CONN_STR": "postgresql://r:kdfmk-scratch-made-up@db.example.test/scratch",
        "CANDIDATE_SHA": tr.state_digest(candidate),
        "LIVE_SHA": live_sha or tr.state_digest(live),
        "LIVE_LINEAGE": "l",
        "LIVE_SERIAL": "5",
        "NAMED_RELEASE": "",
        # the head this run's anchor step read, none for states that record no rotation
        "HEAD": "none",
    }
    env.pop("TF_DATA_DIR", None)
    run   = subprocess.run(
        [shell, "--noprofile", "--norc", "step.sh"],
        cwd = repo,
        env = env,
        capture_output = True,
        text = True,
        check = False,
    )
    log   = tmp_path / "calls.jsonl"
    calls = [json.loads(line) for line in log.read_text(encoding = "utf-8").splitlines()] if log.exists() else []
    return run, calls


class TestTheSwitch:
    """
    Each mode held to its environment's switch in this workflow as well as its caller (Round Table 78, L2).
    """
    @pytest.mark.parametrize("mode, target, dev, prod, allowed", [
        ("apply", "dev", "true", "", True),
        ("apply", "dev", "", "", False),
        ("apply", "dev", "false", "", False),
        ("apply", "prod", "true", "true", False),
        ("gate-plan", "prod", "", "true", True),
        ("gate-plan", "prod", "", "", False),
        ("gate-plan", "dev", "true", "true", False),
        ("deploy", "prod", "", "true", True),
        ("deploy", "prod", "true", "", False),
        ("deploy", "dev", "true", "true", False),
        ("validate", "dev", "", "", True),
        ("validate", "prod", "", "false", True),
        ("validate", "dev", "true", "", False),
        ("repair", "prod", "", "", True),
        ("repair", "prod", "", "true", False),
        ("recovery", "dev", "true", "", True),
        ("recovery", "prod", "", "", True),
        ("acceptance", "dev", "", "", True),
        ("acceptance", "dev", "true", "", True),
        ("acceptance", "prod", "", "", False),
        ("plan", "dev", "true", "", False),
        ("apply", "staging", "true", "true", False),
    ])
    def test_each_mode_against_its_switch(self, flow, tmp_path, mode, target, dev, prod, allowed):
        run = _switch(flow, tmp_path, MODE = mode, TARGET = target, SWITCH_DEV = dev, SWITCH_PROD = prod)
        assert (run.returncode == 0) is allowed


    def test_the_switch_step_decides_on_the_read_passed_and_holds_its_own_to_it(self, flow):
        steps = _steps(flow, "authorize")
        env   = steps[_index(steps, "switch")]["env"]
        for name, output, variable in SWITCHES:
            assert env[name] == "${{ needs.switches.outputs.%s }}" % output
            assert env["OWN_" + name] == "${{ vars.%s }}" % variable
        assert env["EVENT"] == "${{ github.event_name }}"
        assert env["ATTEMPT"] == "${{ github.run_attempt }}"
        assert env["KIND"] == "${{ inputs.rotate_kind }}"


    @pytest.mark.parametrize("mode, target", [
        ("apply", "dev"),
        ("gate-plan", "prod"),
        ("deploy", "prod"),
        ("validate", "dev"),
        ("recovery", "dev"),
        ("repair", "prod"),
        ("acceptance", "dev"),
    ])
    def test_a_scheduled_event_is_refused_in_every_other_mode(self, flow, tmp_path, mode, target):
        # each passing on the owner's dispatch, so the schedule alone refuses it (design 5.8)
        switch = {"SWITCH_" + target.upper(): "" if mode in ("validate", "repair") else "true"}
        owner  = _switch(flow, tmp_path, MODE = mode, TARGET = target, **switch)
        timed  = _switch(flow, tmp_path, MODE = mode, TARGET = target, EVENT = "schedule", **switch)
        assert owner.returncode == 0 and timed.returncode != 0
        assert "scheduled" in timed.stdout


    def test_a_kind_named_outside_the_rotate_mode_is_refused(self, flow, tmp_path):
        run = _switch(flow, tmp_path, MODE = "apply", TARGET = "dev", SWITCH_DEV = "true", KIND = "named")
        assert run.returncode != 0


    def test_a_rerun_of_another_mode_is_held_as_before(self, flow, tmp_path):
        run = _switch(flow, tmp_path, MODE = "apply", TARGET = "dev", SWITCH_DEV = "true", ATTEMPT = "2")
        assert run.returncode == 0


class TestTheRotateModesSwitches:
    """
    The rotate mode runs with both switches on, or with TF_ACTIONS_ON_<env> alone under the owner's dispatch of the
    recovery, of a named rotation or of the anchor of named inputs, the mode itself holding a named rotation to its
    pending intent and named inputs to their output only change (design 4 and 5.9). The rotation switch names the
    slices armed, comma separated, and is off while it names none, a word such as false or off, set to stop it,
    naming none. The owner's dispatches are never held by its value. A scheduled event runs this mode alone and a
    rerun of it is refused.
    """
    @pytest.mark.parametrize("event, kind, actions, rotation, allowed", [
        ("schedule", "scheduled", "true", "slice-a", True),
        ("schedule", "scheduled", "true", "slice-a,slice-b", True),
        ("schedule", "scheduled", "true", "slice_a", True),
        ("schedule", "scheduled", "true", "", False),
        ("schedule", "scheduled", "true", " ", False),
        ("schedule", "scheduled", "true", "false", False),
        ("schedule", "scheduled", "true", "off", False),
        ("schedule", "scheduled", "true", "none", False),
        ("schedule", "scheduled", "true", "true", False),
        ("schedule", "scheduled", "true", "slice-a,false", False),
        ("schedule", "scheduled", "true", "Slice-A", False),
        ("schedule", "scheduled", "true", "slice-a, slice-b", False),
        ("schedule", "scheduled", "true", "slice-a,", False),
        ("schedule", "scheduled", "true", "slice-a\nslice-b", False),
        ("workflow_dispatch", "recovery", "true", "false", True),
        ("workflow_dispatch", "named", "true", "off", True),
        ("workflow_dispatch", "named-inputs", "true", "slice-a, slice-b", True),
        ("schedule", "scheduled", "", "slice-a", False),
        ("schedule", "scheduled", "false", "slice-a", False),
        ("schedule", "named", "true", "slice-a", False),
        ("schedule", "recovery", "true", "slice-a", False),
        ("workflow_dispatch", "named", "true", "slice-a", True),
        ("workflow_dispatch", "named", "true", "", True),
        ("workflow_dispatch", "recovery", "true", "", True),
        ("workflow_dispatch", "named-inputs", "true", "", True),
        ("workflow_dispatch", "recovery", "", "slice-a", False),
        ("workflow_dispatch", "named-inputs", "false", "", False),
        ("workflow_dispatch", "scheduled", "true", "slice-a", False),
        ("workflow_dispatch", "", "true", "slice-a", False),
        ("workflow_dispatch", "bootstrap", "true", "slice-a", False),
        ("push", "named", "true", "slice-a", False),
        ("workflow_run", "recovery", "true", "", False),
    ])
    @pytest.mark.parametrize("target", ["dev", "prod"])
    def test_each_run_against_both_switches(self, flow, tmp_path, event, kind, actions, rotation, allowed, target):
        values = {"SWITCH_" + target.upper(): actions, "ROTATION_" + target.upper(): rotation}
        run    = _switch(flow, tmp_path, MODE = "rotate", TARGET = target, EVENT = event, KIND = kind, **values)
        assert (run.returncode == 0) is allowed


    def test_the_other_environments_switches_admit_nothing(self, flow, tmp_path):
        prod = {**ARMED_DEV, "ROTATION_DEV": "", "SWITCH_PROD": "true", "ROTATION_PROD": "slice-a"}
        run  = _switch(flow, tmp_path, **prod)
        assert run.returncode != 0


    @pytest.mark.parametrize("job", ["authorize", "run"])
    @pytest.mark.parametrize("event, kind", [("schedule", "scheduled"), ("workflow_dispatch", "recovery")])
    def test_a_rerun_is_refused(self, flow, tmp_path, job, event, kind):
        # a new run reads everything afresh, and a rerun would pass a switch turned off since (design 5.5)
        first = _switch(flow, tmp_path, job, **{**ARMED_DEV, "EVENT": event, "KIND": kind})
        again = _switch(flow, tmp_path, job, **{**ARMED_DEV, "EVENT": event, "KIND": kind, "ATTEMPT": "2"})
        assert first.returncode == 0 and again.returncode != 0
        assert "rerun" in again.stdout


class TestTheOwnRead:
    """
    The switches decide as the job naming no environment read them, and each job's own read, where an environment's
    variable of the same name would take precedence, must equal them, so such a variable admits nothing (design 5.3).
    """
    @pytest.mark.parametrize("job", ["authorize", "run"])
    @pytest.mark.parametrize("name", [name for name, _, _ in SWITCHES])
    def test_a_read_that_differs_refuses(self, flow, tmp_path, job, name):
        same   = _switch(flow, tmp_path, job, **ARMED_DEV)
        shadow = _switch(flow, tmp_path, job, **{**ARMED_DEV, "OWN_" + name: ARMED_DEV.get(name, "") + "-shadowed"})
        assert same.returncode == 0 and shadow.returncode != 0
        assert "differs" in shadow.stdout


    @pytest.mark.parametrize("job", ["authorize", "run"])
    def test_an_environments_switch_turned_on_admits_nothing_the_repositorys_refuses(self, flow, tmp_path, job):
        run = _switch(flow, tmp_path, job, MODE = "apply", TARGET = "dev", SWITCH_DEV = "", OWN_SWITCH_DEV = "true")
        assert run.returncode != 0


    @pytest.mark.parametrize("job", ["authorize", "run"])
    def test_an_environments_rotation_switch_admits_no_scheduled_rotation(self, flow, tmp_path, job):
        armed = {**ARMED_DEV, "ROTATION_DEV": "", "OWN_ROTATION_DEV": "slice-a"}
        run   = _switch(flow, tmp_path, job, **armed)
        assert run.returncode != 0

# ======================================================================================================================
# The run job's order and its guards
# ======================================================================================================================

class TestTheRunJob:
    """
    The checkout held to the resolved commit first, the backend's identity and the seal before what rests on them.
    """
    def test_the_checkout_is_the_expected_commit_without_its_credentials(self, flow):
        first = next(s for s in _steps(flow, "run") if str(s.get("uses", "")).startswith("actions/checkout@"))
        assert first["with"]["ref"] == "${{ inputs.expected_commit }}"
        assert first["with"]["persist-credentials"] is False


    def test_the_run_job_holds_the_switch_first_on_every_execution_word_for_word(self, flow):
        # a rerun of failed jobs alone keeps the authorize job's pass (Codex's first read of 144057c)
        run_steps = _steps(flow, "run")
        first     = run_steps[0]
        assert "switch" in first["name"]
        authorize = _steps(flow, "authorize")
        held      = authorize[_index(authorize, "switch")]
        assert first["run"] == held["run"]
        assert first["env"] == held["env"]


    def test_a_repair_goes_ahead_on_a_state_the_check_refuses(self, flow):
        # the repair the failure summary prescribes cures what this check refuses (Codex's first read of 144057c)
        steps  = _steps(flow, "run")
        script = steps[_index(steps, "state before the plan")]["run"]
        assert script.count('"$MODE" != repair') == 2
        assert "exit 1" in script


    def test_the_proof_after_a_change_refuses_an_empty_state_itself(self, flow):
        # both roots always hold projects, so an empty state after an apply or a repair is wrong whatever the caller's
        # proof says of it (Codex's second read of 82c3c8e)
        steps  = _steps(flow, "run")
        script = steps[_index(steps, "state proof after")]["run"]
        assert "state list" in script
        assert "empty after" in script


    def test_a_deploy_claims_its_gate_run_once_before_the_apply(self, flow):
        steps = _steps(flow, "run")
        claim = _index(steps, "Claim the gate run")
        assert claim < _index(steps, "Terraform apply")
        assert steps[claim]["if"] == "inputs.mode == 'deploy' || inputs.mode == 'acceptance'"
        assert "already consumed" in steps[claim]["run"] and "exit 1" in steps[claim]["run"]
        assert "terraform_gate_run" in steps[claim]["run"]
        mark = steps[_index(steps, "Mark the gate run's deployment")]
        assert mark["if"] == "always() && steps.claim.outcome == 'success'"


    def test_head_is_checked_before_any_of_the_callers_code_or_terraform_runs(self, flow):
        steps = _steps(flow, "run")
        check = _index(steps, "resolved commit")
        assert 'git rev-parse HEAD' in steps[check]["run"]
        assert steps[check]["env"]["EXPECTED_COMMIT"] == "${{ inputs.expected_commit }}"
        for step in steps[1:check]:
            assert "terraform" not in step.get("run", "") and "scripts/" not in step.get("run", "")


    def test_the_live_string_is_never_mapped_in_recovery_even_with_its_own_secret_empty(self, flow):
        mapping = flow["jobs"]["run"]["env"]["PG_CONN_STR"]
        assert mapping == (
            "${{ inputs.mode == 'recovery' && secrets.TF_STATE_RECOVERY_CONN_STR "
            "|| inputs.mode != 'recovery' && secrets.TF_STATE_PG_CONN_STR || '' }}"
        )


    def test_the_live_string_is_named_nowhere_else(self, flow, text):
        # the run job's mapping above, and the live head's job, which maps it alone and runs no script of the release
        assert text.count("secrets.TF_STATE_PG_CONN_STR") == 2
        assert flow["jobs"]["recovery_head"]["env"]["PG_CONN_STR"] == "${{ secrets.TF_STATE_PG_CONN_STR }}"


    def test_the_bundle_reaches_cicds_own_filter_alone(self, flow, text):
        # a caller passes secrets by name only when cicd declares each, so it inherits them all, and cicd's own step
        # drops the connection strings before the caller's code sees any (the owner's answer of 2026-11-11). Each run
        # contract has its own copy of that step, word for word, written just before its preflight, so the file lives
        # for the preflight alone (the owner's choice of 2026-12-03)
        steps   = _steps(flow, "run")
        filters = [step for step in steps if "toJSON(secrets)" in json.dumps(step)]
        assert text.count("toJSON(secrets)") == len(filters) == 2
        for bundle in filters:
            assert bundle["name"].startswith("Drop the connection strings from the secrets")
            assert bundle["env"] == filters[0]["env"] and bundle["run"] == filters[0]["run"]
        for contract in (1, 2):
            seen   = _contract_steps(flow, contract)
            places = [i for i, step in enumerate(seen) if "toJSON(secrets)" in json.dumps(step)]
            assert len(places) == 1, f"contract {contract} runs one filter"
            assert "python3 scripts/tf_inputs.py" in seen[places[0] + 1]["run"], "its preflight follows it at once"
        bundle = filters[0]
        assert bundle["env"]["SECRETS_JSON"] == "${{ toJSON(secrets) }}"
        script = bundle["run"]
        assert 'python3 "$HELPER" secrets-file' in script
        for name in ("TF_STATE_PG_CONN_STR", "TF_STATE_RECOVERY_CONN_STR", "TF_MANIFEST_KEY", "github_token"):
            assert f"--drop {name}" in script
        assert "scripts/" not in script.replace("_kdf_cicd/scripts/", "")


    def test_the_callers_preflight_reads_the_filtered_file_and_never_the_bundle(self, flow):
        steps     = _steps(flow, "run")
        preflight = steps[_index(steps, "Map the inputs")]
        assert "SECRETS_JSON" not in preflight.get("env", {})
        assert '--secrets-file "$RUNNER_TEMP/tf-secrets.json"' in preflight["run"]
        assert _index(steps, "Drop the connection strings") < _index(steps, "Map the inputs")


    def test_no_step_refuses_an_inherited_live_string(self, text):
        # an inherited bundle always holds it, so such a refusal would stop every recovery
        assert "LIVE_PRESENT" not in text


    def test_the_identity_is_held_before_init(self, flow):
        steps    = _steps(flow, "run")
        identity = _index(steps, "backend's identity")
        assert identity < _index(steps, "Terraform init")
        script = steps[identity]["run"]
        assert "TF_STATE_IDENTITY" in str(steps[identity]["env"])
        assert '"$MODE" = recovery' in script


    def test_a_deploy_verifies_the_seal_before_installing_terraform(self, flow):
        steps  = _steps(flow, "run")
        verify = _index(steps, "Verify the gate's manifest")
        setup  = [
            i for i, step in enumerate(steps) if str(step.get("uses", "")).startswith("hashicorp/setup-terraform@")
        ]
        deploy = [
            i for i in setup if "deploy" in str(steps[i].get("if", "")) and "!=" not in str(steps[i].get("if", ""))
        ]
        assert deploy and all(verify < i for i in deploy)


    def test_terraforms_wrapper_is_off_wherever_it_is_installed(self, flow):
        for step in _steps(flow, "run"):
            if str(step.get("uses", "")).startswith("hashicorp/setup-terraform@"):
                assert step["with"]["terraform_wrapper"] is False


    def test_the_state_proof_runs_after_every_apply_that_started(self, flow):
        steps = _steps(flow, "run")
        apply = _index(steps, "Terraform apply")
        proof = _index(steps, "state proof after")
        assert proof > apply
        assert "always()" in steps[proof]["if"]
        assert "steps.apply.outcome != 'skipped'" in steps[proof]["if"]


    def test_a_forced_push_is_made_by_a_repair_alone(self, flow):
        for step in _steps(flow, "run"):
            if "state push -force" in step.get("run", ""):
                assert "inputs.mode == 'repair'" in step["if"]


    def test_validate_and_acceptance_hold_the_plan_to_no_changes_before_any_apply(self, flow):
        steps = _steps(flow, "run")
        quiet = _index(steps, "plan of no changes")
        assert quiet < _index(steps, "Terraform apply")
        for mode in ("validate", "acceptance"):
            assert mode in steps[quiet]["if"]


    def test_validate_recovery_and_gate_plan_never_apply(self, flow):
        condition = _steps(flow, "run")[_index(_steps(flow, "run"), "Terraform apply")]["if"]
        for mode in ("apply", "deploy", "acceptance"):
            assert f"'{mode}'" in condition
        for mode in ("validate", "recovery", "gate-plan", "repair"):
            assert f"'{mode}'" not in condition


    def test_the_gates_artifact_holds_the_plan_and_its_manifest_alone_for_three_days(self, flow):
        uploads = [s for s in _steps(flow, "run") if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
        assert len(uploads) == 1
        files = [line.strip() for line in uploads[0]["with"]["path"].splitlines() if line.strip()]
        assert sorted(Path(f).name for f in files) == ["manifest.json", "tfplan"]
        assert uploads[0]["with"]["retention-days"] <= 3


    def test_no_state_file_is_ever_uploaded(self, text):
        assert "errored.tfstate" not in text.split("actions/upload-artifact@", 1)[1].split("- name:", 1)[0]

# ======================================================================================================================
# The saved plan read whole, the run's rules and the proof record (design version 14, Round Table 88)
# ======================================================================================================================

def _if(steps: list[dict], name: str) -> str:
    """
    A step's condition, by the words in its name.
    """
    return str(steps[_index(steps, name)].get("if", ""))


class TestThePlanProofAndTheRecord:
    """
    The binary plan given by name, full rules built from the plan a run applies, a sealed record of each proven state
    the PROD gate and deploy require, and the owner's named validate as the way back.
    """
    def test_certify_digest_is_an_optional_string(self, flow):
        spec = flow[True]["workflow_call"]["inputs"]["certify_digest"]
        assert spec["required"] is False and spec["type"] == "string" and spec["default"] == ""


    def test_a_certify_digest_outside_validate_is_refused(self, flow):
        steps = _steps(flow, "run")
        step  = steps[_index(steps, "certify_digest outside validate")]
        assert "exit 1" in step["run"]
        assert step["if"] == "inputs.certify_digest != '' && inputs.mode != 'validate'"
        assert _index(steps, "certify_digest outside validate") < _index(steps, "Terraform init")


    def test_the_proofs_json_is_written_from_the_binary_in_the_step_that_saves_it(self, flow):
        # the policies' step rewrites its own copy, so the proof and the builder read one it never touches (M2)
        steps = _steps(flow, "run")
        plan  = steps[_index(steps, "Terraform plan")]["run"]
        assert '-out="$RUNNER_TEMP/tfplan"' in plan and "tfplan.proof.json" in plan
        assert "tfplan.proof.json" not in steps[_index(steps, "The policies")]["run"]


    @pytest.mark.parametrize("contract", [1, 2])
    def test_a_deploy_decodes_the_gates_binary_with_the_manifests_terraform(self, flow, contract):
        steps  = _contract_steps(flow, contract)
        decode = _index(steps, "Decode the gate's plan")
        assert _if(steps, "Decode the gate's plan") == "inputs.mode == 'deploy'"
        assert 'show -json "$RUNNER_TEMP/tfplan" > "$RUNNER_TEMP/tfplan.proof.json"' in steps[decode]["run"]
        assert _index(steps, "Verify the gate's manifest") < decode
        assert _index(steps, "Set up Terraform for the deploy") < decode < _index(steps, "Terraform apply")


    def test_the_rules_are_built_from_the_proofs_json_in_each_mode_that_writes_or_gates(self, flow):
        steps     = _steps(flow, "run")
        build     = _index(steps, "Build the run's rules")
        condition = _if(steps, "Build the run's rules")
        for mode in ("apply", "gate-plan", "acceptance", "deploy"):
            assert f"'{mode}'" in condition
        for mode in ("validate", "recovery", "repair"):
            assert f"'{mode}'" not in condition
        script = steps[build]["run"]
        assert "scripts/tf_state_rules.py" in script and '"$RUNNER_TEMP/tfplan.proof.json"' in script
        assert "tf-inputs.tfvars.json" not in script
        assert build > _index(steps, "Decode the gate's plan") and build < _index(steps, "Terraform apply")


    def test_the_plan_proof_reads_the_binary_by_name_in_the_gate_acceptance_and_devs_apply(self, flow):
        steps     = _steps(flow, "run")
        proof     = _index(steps, "Prove every state the saved plan carries")
        condition = _if(steps, "Prove every state the saved plan carries")
        for mode in ("apply", "gate-plan", "acceptance"):
            assert f"'{mode}'" in condition
        script = steps[proof]["run"]
        for argument in (
            '--plan "$RUNNER_TEMP/tfplan.proof.json"',
            '--planfile "$RUNNER_TEMP/tfplan"',
            '--stored "$RUNNER_TEMP/before.json"',
            "--existing-rules",
            "--full-rules",
        ):
            assert argument in script
        assert _index(steps, "Build the run's rules") < proof < _index(steps, "Terraform apply")
        assert proof < _index(steps, "Keep the plan and its manifest")


    def test_the_plan_proof_searches_for_every_value_the_preflight_wrote(self, flow, text):
        # the known search beside the structural proof (Round Table 88, L1, the owner's answer of 2026-11-12)
        steps  = _steps(flow, "run")
        script = steps[_index(steps, "Prove every state the saved plan carries")]["run"]
        assert '--var-file "$RUNNER_TEMP/tf-inputs.tfvars.json"' in script
        assert _index(steps, "Map the inputs") < _index(steps, "Prove every state the saved plan carries")
        assert "known search" in text.split("name: CD, Terraform run", 1)[0]


    def test_the_stored_state_is_kept_for_the_proof_and_removed_at_the_end(self, flow):
        steps = _steps(flow, "run")
        hold  = steps[_index(steps, "state before the plan")]["run"]
        assert 'rm -f "$RUNNER_TEMP/before.json"' not in hold
        assert "scripts/tf_state_extra.py" in hold
        last = steps[_index(steps, "Remove the pulled states")]
        assert last["if"] == "always()"
        assert 'rm -f "$RUNNER_TEMP/before.json"' in last["run"]


    def test_the_prod_gate_and_deploy_require_the_last_sealed_record_before_anything_rests_on_the_state(self, flow):
        # acceptance runs the same check on DEV (Round Table 92, the owner's answers of 2026-11-12), the rotate mode in
        # either environment (step 3d-3), and the owner's certification, held to a state no record names while an
        # intent is pending (Round Table 131)
        steps   = _steps(flow, "run")
        require = _index(steps, "Require the last proof record")
        assert " ".join(_if(steps, "Require the last proof record").split()) == (
            "inputs.mode == 'gate-plan' || inputs.mode == 'deploy' || inputs.mode == 'acceptance'"
            " || inputs.mode == 'rotate' || (inputs.mode == 'validate' && inputs.certify_digest != '')"
        )
        script = steps[require]["run"]
        assert "--paginate" in script and 'python3 "$HELPER" record-check' in script
        lines = _shell_lines(script)
        assert "how=(--certify)" in lines and "how=(--explain)" in lines
        assert 'elif [ "$MODE" = rotate ] && [ "$STEP" != record ]; then' in lines
        assert steps[require]["env"]["TF_MANIFEST_KEY"] == "${{ secrets.TF_MANIFEST_KEY }}"
        assert _index(steps, "state before the plan") < require < _index(steps, "Terraform plan")
        assert require < _index(steps, "Keep the plan and its manifest")
        assert require < _index(steps, "Claim the gate run")


    def test_the_proof_after_a_write_takes_the_full_rules_or_the_partial_rule_and_names_its_record(self, flow):
        steps  = _steps(flow, "run")
        script = steps[_index(steps, "state proof after")]["run"]
        assert "state-rules-full.json" in script and "scripts/tf_state_extra.py" in script
        assert "--partial-plan" in script
        assert "record=complete" in script and "record=partial" in script and "record=none" in script


    def test_a_completed_write_is_held_to_the_full_rules_and_never_the_committed_ones(self, flow):
        # a mutation giving the success branch the structural rules passed before (Codex's review of f05c870)
        steps   = _steps(flow, "run")
        script  = steps[_index(steps, "state proof after")]["run"]
        success = script.split('elif [ "$APPLY" = success ]; then', 1)[1].split("else", 1)[0]
        assert success.count('--rules "$full"') == 2
        assert "STATE_RULES" not in success


    def test_validate_lists_every_difference_and_drift_and_the_certify_step_does_too(self, flow):
        steps  = _steps(flow, "run")
        lister = steps[_index(steps, "List what differs")]
        assert lister["if"] == "inputs.mode == 'validate'"
        assert 'python3 "$HELPER" differences' in lister["run"]
        assert 'python3 "$HELPER" differences' in steps[_index(steps, "Certify the named state")]["run"]
        assert "no-changes" not in steps[_index(steps, "Certify the named state")]["run"]


    @pytest.mark.parametrize("step", ["state before the plan", "state proof after"])
    def test_the_supplemental_check_runs_before_the_frozen_proof(self, flow, step):
        # the frozen proof names a private data key it does not hold, the payload's own bytes, and the supplemental
        # check refuses such data by count, so it runs first and the frozen proof never sees it (D-105)
        steps  = _steps(flow, "run")
        script = steps[_index(steps, step)]["run"]
        extra  = [i for i in range(len(script)) if script.startswith("scripts/tf_state_extra.py", i)]
        proof  = [i for i in range(len(script)) if script.startswith("scripts/tf_state_proof.py", i)]
        assert extra and len(extra) == len(proof)
        for e, p in zip(extra, proof):
            assert e < p
        # a refusal stops the step before the frozen proof, by && before the plan and by set -e after a write, and
        # the order alone would not hold that (Codex's review of 9b71366)
        if step == "state before the plan":
            between = script[extra[0]:proof[0]]
            assert "&& python3 scripts/tf_state_proof.py" in script and ";" not in between
        else:
            assert script.lstrip().startswith("set -euo pipefail")
            assert "|| true" not in script


    def test_the_check_before_the_plan_takes_rules_built_from_the_stored_state(self, flow):
        # a release that moves a secret leaves it at its old address in the stored state, which the committed rules
        # alone would refuse, so the caller adds every address holding a write only version (D-105, the owner's
        # choice of 2026-11-12)
        steps  = _steps(flow, "run")
        script = steps[_index(steps, "state before the plan")]["run"]
        build  = script.index("scripts/tf_state_rules.py --existing-only")
        assert build < script.index("scripts/tf_state_extra.py")
        assert '--stored "$RUNNER_TEMP/before.json"' in script
        assert script.count('--rules "$RUNNER_TEMP/state-rules-stored.json"') == 2
        assert '--rules "$STATE_RULES"' not in script.split("scripts/tf_state_rules.py", 1)[1]


    def test_a_repair_and_a_partial_write_take_rules_built_from_the_written_state(self, flow):
        steps  = _steps(flow, "run")
        script = steps[_index(steps, "state proof after")]["run"]
        assert "scripts/tf_state_rules.py --existing-only" in script
        assert '--stored "$after"' in script
        for branch in (
            script.split('if [ "$MODE" = repair ]; then', 1)[1].split("elif", 1)[0],
            script.split('elif [ "$APPLY" = success ]; then', 1)[1].split("else", 1)[1],
        ):
            assert '--rules "$written"' in branch and '--rules "$STATE_RULES"' not in branch


    def test_a_repair_never_makes_a_record(self, flow):
        steps  = _steps(flow, "run")
        script = steps[_index(steps, "state proof after")]["run"]
        repair = script.split('"$MODE" = repair', 1)[1].split("fi", 1)[0]
        assert "record=none" in repair


    def test_the_record_is_sealed_by_the_environments_job_after_its_proof(self, flow):
        steps  = _steps(flow, "run")
        record = _index(steps, "Record the proven state")
        step   = steps[record]
        assert "steps.proof.outcome == 'success'" in step["if"] and "steps.certify.outcome == 'success'" in step["if"]
        assert 'python3 "$HELPER" record-seal' in step["run"]
        assert step["env"]["TF_MANIFEST_KEY"] == "${{ secrets.TF_MANIFEST_KEY }}"
        assert "deployments" in step["run"]
        assert record > _index(steps, "state proof after") and record > _index(steps, "Certify the named state")


    def test_the_named_validate_certifies_the_pulled_state_and_skips_the_plan_of_no_changes(self, flow):
        steps   = _steps(flow, "run")
        certify = steps[_index(steps, "Certify the named state")]
        assert certify["if"] == "inputs.mode == 'validate' && inputs.certify_digest != ''"
        assert "CERTIFY_DIGEST" in certify["env"]
        # the helper's canonical digest held to the named one, a mismatch failing the step by set -e (D-107)
        assert certify["run"].lstrip().startswith("set -euo pipefail")
        assert 'python3 "$HELPER" state-digest --state "$RUNNER_TEMP/before.json" --expect "$CERTIFY_DIGEST"' in (
            certify["run"]
        )
        assert "sha256sum" not in certify["run"]
        quiet = _if(steps, "plan of no changes")
        assert "inputs.certify_digest == ''" in quiet and "'acceptance'" in quiet


    @pytest.mark.parametrize("named, certified", [("same", True), ("other", False), ("forged", False)])
    def test_the_certify_step_records_the_named_state_alone(self, flow, tmp_path, named, certified):
        # the step run as a shell with the real helper, so a mismatch is shown to stop it before anything is recorded,
        # not read from its text (Codex's review of 6e74666)
        state = (
            b'{"version": 4, "serial": 7, "lineage": "l",'
            b' "check_results": [{"config_addr": "b"}, {"config_addr": "a"}]}'
        )
        other = b'{"version": 4, "serial": 8, "lineage": "l"}'
        given = {
            "same": tr.state_digest(state.replace(b'"b"}, {"config_addr": "a"', b'"a"}, {"config_addr": "b"')),
            "other": tr.state_digest(other),
            "forged": tr.state_digest(state) + "\n::error::forged",
        }[named]
        run, runner = _run_certify(flow, tmp_path, state, given)
        output  = (runner / "output").read_text(encoding = "utf-8") if (runner / "output").exists() else ""
        summary = (runner / "summary.md").read_text(encoding = "utf-8") if (runner / "summary.md").exists() else ""
        if certified:
            assert run.returncode == 0 and "record=certified" in output
            assert f"Certifying the dev state {given}" in summary
        else:
            assert run.returncode != 0 and "record=certified" not in output and "Certifying" not in summary
            assert "::error::forged" not in run.stdout


    def test_no_state_is_hashed_by_its_bytes(self, text):
        # a pull writes one stored state in many byte strings, its check results in Go's map order, so every digest
        # of a state is the helper's canonical one, and sha256sum hashes the plan, the lock file and the tools alone
        assert not re.findall(r"sha256sum[^\n]*\.json", text)
        assert not re.findall(r"sha256sum[^\n]*(?:before|after|candidate|live)\b", text)


    def test_the_header_names_each_script_and_both_rules_files(self, text):
        header = text.split("name: CD, Terraform run", 1)[0]
        for name in (
            "tf_state_rules.py",
            "tf_state_extra.py",
            "tf_plan_proof.py",
            "certify_digest",
            "state-rules-full.json",
            "manifest/run_contract.json",
        ):
            assert name in header

# ======================================================================================================================
# The repair's push, its candidate read in the root itself (D-108)
# ======================================================================================================================

class TestTheRepairPush:
    """
    The push reads its candidate from the scratch in the root itself, a data folder of its own keeping that backend
    apart, since a copy of the root alone loses every path the root reaches outside it (the rehearsal of 2026-11-15).
    """
    def test_the_candidate_is_read_in_the_root_with_a_data_folder_of_its_own_and_pushed(self, flow, tmp_path):
        run, calls = _run_push(flow, tmp_path)
        assert run.returncode == 0, run.stdout + run.stderr
        assert "Forced push binding PASSED" in run.stdout
        recovery  = "postgresql://r:kdfmk-scratch-made-up@db.example.test/scratch"
        live_conn = "postgresql://w:kdfmk-live-made-up@db.example.test/terraform"
        candidate = [call for call in calls if call["conn"] == recovery]
        live      = [call for call in calls if call["conn"] != recovery]
        assert [call["args"][:2] for call in candidate] == [["init", "-input=false"], ["state", "pull"]]
        for call in candidate:
            assert call["chdir"] == "environments/dev"
            assert call["data_dir"] and Path(call["data_dir"]).is_absolute()
            assert Path(call["data_dir"]).as_posix().startswith((tmp_path / "runner").as_posix())
        # the candidate's init and pull share one data folder, so the pull reads the backend the init set
        assert candidate[0]["data_dir"] == candidate[1]["data_dir"]
        # the live state's own calls keep the job's string and the root's .terraform, the scratch's data never in it
        assert [call["args"][:2] for call in live] == [["state", "pull"], ["state", "push"]]
        assert all(call["conn"] == live_conn for call in live)
        assert all(call["data_dir"] is None and call["chdir"] == "environments/dev" for call in live)
        assert live[1]["args"] == ["state", "push", "-force", (tmp_path / "runner" / "candidate.json").as_posix()]


    def test_a_binding_that_does_not_hold_pushes_nothing(self, flow, tmp_path):
        run, calls = _run_push(flow, tmp_path, live_sha = "0" * 64)
        assert run.returncode != 0
        assert "Forced push binding FAILED" in run.stdout and "the live state changed since it was read" in run.stdout
        assert not any(call["args"][:2] == ["state", "push"] for call in calls)


    def test_the_step_copies_no_root(self, flow):
        steps  = _steps(flow, "run")
        script = steps[_index(steps, "Repair, push the candidate")]["run"]
        assert "cp -r" not in script and "candidate-root" not in script

# ======================================================================================================================
# The run contract (design 5.6, Round Table 92, L12, the owner's answers of 2026-11-12)
# ======================================================================================================================

def _shell_lines(script: str) -> list[str]:
    """
    A step's script as its shell runs it, each continued line joined, its spaces made single and its comments left out.
    """
    joined = re.sub(r"\\\n[ \t]*", " ", script)
    lines  = (" ".join(line.split()) for line in joined.splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def _prints_only(line: str) -> bool:
    """
    Whether a shell line only prints, an echo with no redirect either way, no command run inside it and nothing
    chained to it or run beside it (Codex's second read of 3b, of e5cdd09, finding 2).
    """
    is_echo = line == "echo" or line.startswith("echo ")
    return is_echo and not any(mark in line for mark in (">", "<", "$(", "`", "|", ";", "&"))


def _names_in(text: str) -> set[str]:
    """
    Every name the release is read by that a line or a variable's value holds.
    """
    names = {match.group(0) for match in RELEASE_NAMES.finditer(text)}
    for pattern, shape in ROOT_NAMES:
        names.update(shape.format(match.group(1)) for match in pattern.finditer(text))
    return names


def _logical_lines(script: str) -> list[str]:
    """
    The lines of a step that can change what the release is asked, its shell lines less each one that only prints,
    so a changed message declares nothing.
    """
    return [line for line in _shell_lines(script) if not _prints_only(line)]


def _for_contract(step: dict, contract: int) -> dict | None:
    """
    A step as one contract's run sees it, None when another contract alone runs it. A step one contract alone runs
    names it by the clause alone, or by the clause last after its own condition in parentheses, so the clause's && can
    bind no other way, and the clause is left out here, so contract 1's view is the interface as merged (D-118).
    """
    condition = " ".join(str(step.get("if", "")).split())
    found     = CONTRACT_CLAUSE.findall(condition)
    if not found:
        return step
    assert len(found) == 1, f"{step['name']} names a contract twice"
    if int(found[0]) != contract:
        return None
    clause = f"steps.contract.outputs.number == '{found[0]}'"
    seen   = {key: value for key, value in step.items() if key != "if"}
    if condition == clause:
        return seen
    rest = condition.removesuffix(f" && {clause}")
    assert rest != condition and rest.startswith("(") and rest.endswith(")"), (
        f"{step['name']} names its contract other than alone or last after its own condition in parentheses"
    )
    depth = 0
    for at, char in enumerate(rest):
        depth += {"(": 1, ")": -1}.get(char, 0)
        assert depth > 0 or at == len(rest) - 1, f"{step['name']}'s parentheses do not hold its own condition whole"
    return {**seen, "if": rest[1:-1]}


def _release_line(call: dict) -> str:
    """
    The first line of a frozen call that runs a release script.
    """
    return next(line for line in call["run"] if RELEASE_CALL.search(line))


def _call_of(interface: dict, script: str) -> dict:
    """
    The frozen call of one release script in a contract's interface.
    """
    return next(call for call in interface["calls"] if script in _release_line(call))


def _contract_steps(flow: dict, contract: int) -> list[dict]:
    """
    The run job's steps as one contract's run sees them.
    """
    return [seen for step in flow["jobs"]["run"]["steps"] if (seen := _for_contract(step, contract)) is not None]


def release_interface(flow: dict, contract: int = 1) -> dict:
    """
    What the workflow asks of a release declaring the contract, in the steps that contract's run sees. Each step that
    calls a release script, whole, in order, its condition, its variables, whether a failure stops it, its shell and
    every line it runs but its comments and its echoes that only print. Then the job's variables, the release's
    checkout, the defaults of the caller's file inputs, every path in the release's checkout and name of its root the
    job reads (Codex's review of a2bdbd1, finding 1), and every Terraform call against the root with its step's
    condition (its third read, of bc1fca8).
    """
    inputs = flow[True]["workflow_call"]["inputs"]
    job    = flow["jobs"]["run"]
    calls:     list[dict]     = []
    terraform: list[dict] = []
    names:     set[str]       = set()
    for key in job.get("env") or {}:
        if key.startswith("TF_VAR_"):
            names.add("env " + key)
    for step in _contract_steps(flow, contract):
        lines = _logical_lines(step.get("run", ""))
        for text in [*lines, *(str(value) for value in (step.get("env") or {}).values())]:
            names.update(_names_in(text))
        names.update("env " + key for key in (step.get("env") or {}) if key.startswith("TF_VAR_"))
        terraform.extend({"if": str(step.get("if", "")), "line": line} for line in lines if TERRAFORM_CALL.search(line))
        if not any(RELEASE_CALL.search(line) for line in lines):
            continue
        frozen = {key: step[key] for key in STEP_KEYS if key in step}
        frozen["run"] = lines
        calls.append(frozen)
    checkout = next(
        step for step in _contract_steps(flow, contract)
        if str(step.get("uses", "")).startswith("actions/checkout@") and "repository" not in (step.get("with") or {})
    )
    # a recovery's live head job reads the release's root too, its Terraform calls and the names it reads frozen
    # beside the run job's, a script of the release never among them (Round Table 124)
    head: list[dict] = []
    for step in flow["jobs"].get("recovery_head", {}).get("steps", []):
        lines = _logical_lines(step.get("run", ""))
        for text in [*lines, *(str(value) for value in (step.get("env") or {}).values())]:
            names.update(_names_in(text))
        head.extend({"if": str(step.get("if", "")), "line": line} for line in lines if TERRAFORM_CALL.search(line))
    return {
        "job": {key: job[key] for key in JOB_KEYS if key in job},
        "checkout": checkout["with"],
        "manifest_path": inputs["manifest_path"]["default"],
        "state_rules_path": inputs["state_rules_path"]["default"],
        "names": sorted(names),
        "calls": calls,
        "terraform": terraform,
        "recovery_head": head,
    }


class TestTheRunContract:
    """
    The release declares the interface it holds, read before any of its scripts runs, and contract 1 is frozen here
    wider than the interface itself, a tripwire. A change it catches that every contract 1 release still meets updates
    the frozen copy in its pull request, the decision log naming why no script argument, release file, root name or
    exit handling changed. A change a contract 1 release cannot meet declares contract 2, in order, a terraform release
    declaring 2, its floors raised, then cicd moved to 2, every run between refused by the reader, so no workflow runs
    two contracts (D-106, the owner's answer of 2026-11-12).
    """
    def test_the_declaration_is_read_after_the_checkouts_hold_and_before_any_release_script(self, flow):
        # the new command the steps are chosen by, the older contract command left to contract 1 alone (D-118)
        steps    = _steps(flow, "run")
        contract = _index(steps, "run contract")
        step     = steps[contract]
        assert "if" not in step and step["id"] == "contract"
        assert step["run"].strip() == 'python3 "$HELPER" run-contract --root . --release "v$RELEASE"'
        helpers = next(i for i, s in enumerate(steps) if (s.get("with") or {}).get("path") == "_kdf_cicd")
        assert _index(steps, "resolved commit") < helpers < contract
        first = next(i for i, s in enumerate(steps) if RELEASE_CALL.search(s.get("run", "")))
        assert contract < first
        assert contract < _index(steps, "Terraform init")


    def test_contract_1_is_the_interface_as_merged(self, flow):
        frozen = json.loads(CONTRACT_1.read_text(encoding = "utf-8"))
        assert release_interface(flow) == frozen, (
            "the frozen copy of contract 1 changed. If every release declaring contract 1 still meets the change, "
            "update scripts/tests/fixtures/terraform_run/contract_1.json in this pull request, its decision log line "
            "naming why no script argument, release file, root name or exit handling changed. Else it declares "
            "contract 2, in order, a terraform release declaring 2, its floors raised, then cicd moved to 2 (D-106)"
        )


    @pytest.mark.parametrize("step, field, old, new", [
        # an argument, the exit handling, a branch and a mode's condition
        ("Map the inputs", "run", "--hashes", "--new --hashes"),
        ("Map the inputs", "run", "set -euo pipefail\n", ""),
        ("Map the inputs", "run", "set -euo pipefail\n", "set -euo pipefail\nset +e\n"),
        ("Hold the state before the plan", "run", "&& python3 scripts/tf_state_proof.py",
         "|| python3 scripts/tf_state_proof.py"),
        ("Hold the state before the plan", "run", 'if [ "$MODE" != repair ]; then', 'if [ "$MODE" != validate ]; then'),
        ("The state proof after", "run", 'elif [ "$APPLY" = success ]', 'elif [ "$APPLY" = failure ]'),
        ("Build the run's rules", "if", "inputs.mode == 'apply' || ", ""),
        # the secrets file kept after the call, and a name the release is read by (Codex's review of a2bdbd1)
        ("Map the inputs", "run", 'rm -f "$RUNNER_TEMP/tf-secrets.json"', 'true'),
        ("The policies", "run", "--policy policy", "--policy rules"),
        ("The policies", "run", "--policy policy", "--policy policy --data manifest/new-policy.json"),
        ("Refuse an obsolete run", "run", "output -raw release", "output -raw marker"),
        # a file read by an echo, and a variable or variables file the root must take, however quoted (Codex's second
        # read of 3b, of e5cdd09, findings 2 and 3)
        ("Map the inputs", "run", "set -euo pipefail\n",
         'set -euo pipefail\necho "starting preflight" < manifest/required.json\n'),
        ("Terraform plan", "run", '-var "release=v$RELEASE"', "-var \"release=v$RELEASE\" -var 'new_required=true'"),
        ("Terraform plan", "run", '-var "release=v$RELEASE"', '-var "release=v$RELEASE" -var=other_required=1'),
        ("Terraform plan", "run", '-var "release=v$RELEASE"',
         '-var "release=v$RELEASE" -var-file="$RUNNER_TEMP/extra.tfvars.json"'),
        # a file a Terraform call now needs, and a variable hidden by joined quotes (Codex's third read of 3b, of
        # bc1fca8, findings 2 and 3)
        ("Terraform init", "run", "-lockfile=readonly", "-lockfile=readonly -backend-config=backend.hcl"),
        ("Terraform plan", "run", '-var "release=v$RELEASE"', "-var \"release=v$RELEASE\" -var 'new_required'=true"),
    ])
    def test_the_freeze_sees_each_part_of_the_interface(self, flow, step, field, old, new):
        changed = copy.deepcopy(flow)
        target  = changed["jobs"]["run"]["steps"][_index(changed["jobs"]["run"]["steps"], step)]
        assert old in target[field]
        target[field] = target[field].replace(old, new)
        assert release_interface(changed) != release_interface(flow)


    def test_the_freeze_sees_a_moved_removal_a_step_variable_a_kept_failure_and_the_jobs_own(self, flow):
        # each a change Codex's review of a2bdbd1 made that the first freeze missed
        changes = []
        moved   = copy.deepcopy(flow)
        step    = _steps(moved, "run")[_index(_steps(moved, "run"), "Map the inputs")]
        removal = 'rm -f "$RUNNER_TEMP/tf-secrets.json"\n'
        assert removal in step["run"]
        step["run"] = step["run"].replace(removal, "").replace("set -euo pipefail\n", "set -euo pipefail\n" + removal)
        changes.append(moved)
        renamed = copy.deepcopy(flow)
        _steps(renamed, "run")[_index(_steps(renamed, "run"), "Map the inputs")]["env"]["MANIFEST_PATH"] = (
            "manifest/new-name.json"
        )
        changes.append(renamed)
        kept = copy.deepcopy(flow)
        _steps(kept, "run")[_index(_steps(kept, "run"), "Map the inputs")]["continue-on-error"] = True
        changes.append(kept)
        rooted = copy.deepcopy(flow)
        rooted["jobs"]["run"]["env"]["TF_DIR"] = "roots/${{ inputs.environment }}"
        changes.append(rooted)
        variable = copy.deepcopy(flow)
        plan     = _steps(variable, "run")[_index(_steps(variable, "run"), "Terraform plan")]
        plan.setdefault("env", {})["TF_VAR_new_required"] = "1"
        changes.append(variable)
        moved_checkout = copy.deepcopy(flow)
        next(s for s in _steps(moved_checkout, "run") if str(s.get("uses", "")).startswith("actions/checkout@")
             and "repository" not in s["with"])["with"]["path"] = "release"
        changes.append(moved_checkout)
        for changed in changes:
            assert release_interface(changed) != release_interface(flow)


    @pytest.mark.parametrize("step, old, new", [
        ("Map the inputs", "set -euo pipefail\n", 'set -euo pipefail\necho "the preflight starts"\n'),
        ("Terraform plan", "set -euo pipefail\n", 'set -euo pipefail\necho "scripts/tf_inputs.py finished"\n'),
        ("Hold the state before the plan", "set -euo pipefail\n", "set -euo pipefail\n# a note on the check\n"),
    ])
    def test_a_message_or_a_comment_declares_nothing(self, flow, step, old, new):
        changed = copy.deepcopy(flow)
        target  = _steps(changed, "run")[_index(_steps(changed, "run"), step)]
        assert old in target["run"]
        target["run"] = target["run"].replace(old, new, 1)
        assert release_interface(changed) == release_interface(flow)


    def test_cicd_keeps_contract_1_at_its_fixed_name(self):
        assert 1 in tr.SUPPORTED_CONTRACTS
        assert tr.CONTRACT_FILE == "manifest/run_contract.json"


    def test_the_older_command_stays_contract_1_and_the_new_one_reads_both(self):
        # a workflow from before contract 2 fetches the helper from main and calls the older command, which must never
        # take a 2 (Codex's read of the contracts, its first condition, D-118)
        assert tr.SUPPORTED_CONTRACTS == (1,)
        assert tr.RUN_CONTRACTS == (1, 2)


    def test_contract_2_is_the_interface_frozen_beside_it(self, flow):
        frozen = json.loads(CONTRACT_2.read_text(encoding = "utf-8"))
        assert release_interface(flow, 2) == frozen, (
            "the frozen copy of contract 2 changed, the interface terraform's releases declaring 2 are built against. "
            "Update scripts/tests/fixtures/terraform_run/contract_2.json only with terraform's side in step, its "
            "decision log line naming the change (D-118)"
        )


    def test_contract_2_moves_the_preflight_after_the_state_and_adds_the_snapshot_and_search_alone(self, flow):
        one, two = release_interface(flow, 1), release_interface(flow, 2)
        assert {key: value for key, value in one.items() if key != "calls"} == {
            key: value for key, value in two.items() if key != "calls"
        }
        search = ' --search "$RUNNER_TEMP/tf-search.json"'
        first  = [_release_line(call) for call in one["calls"]]
        later  = [_release_line(call).replace(search, "") for call in two["calls"]]
        # the preflight after the state's own check, which the anchor's check follows, every other call in its place
        assert "tf_inputs.py" in first[0] and later == [first[1], first[0], *first[2:]]
        pre_1, pre_2 = _call_of(one, "tf_inputs.py"), _call_of(two, "tf_inputs.py")
        assert pre_2["run"] == [
            pre_1["run"][0],
            *SNAPSHOT_LINES,
            *HOLD_LINES,
            pre_1["run"][1] + search,
            *pre_1["run"][2:],
        ]
        assert pre_2["env"] == {**pre_1["env"], "HOLD_KIND": "${{ steps.anchor.outputs.hold_kind }}"}
        assert {k: v for k, v in pre_2.items() if k not in ("run", "env")} == {
            k: v for k, v in pre_1.items() if k not in ("run", "env")
        }
        # contract 2's proof alone proves the rotate mode's plan, a contract 1 release never running in that mode
        proof_1, proof_2 = _call_of(one, "tf_plan_proof.py"), _call_of(two, "tf_plan_proof.py")
        assert proof_2 == {
            **proof_1,
            "if": proof_1["if"] + " || inputs.mode == 'rotate'",
            "run": [proof_1["run"][0] + search],
        }


    @pytest.mark.parametrize("condition", [
        "steps.contract.outputs.number == '2' && inputs.mode == 'apply'",
        "inputs.mode == 'apply' || inputs.mode == 'deploy' && steps.contract.outputs.number == '2'",
        "(inputs.mode == 'apply') || (inputs.mode == 'deploy') && steps.contract.outputs.number == '2'",
        "steps.contract.outputs.number == '1' || steps.contract.outputs.number == '2'",
    ])
    def test_a_contract_named_anywhere_but_alone_or_last_after_parentheses_is_refused(self, flow, condition):
        step = {"name": "a step", "if": condition, "run": "true\n"}
        with pytest.raises(AssertionError):
            _for_contract(step, 2)


    def test_each_step_one_contract_alone_runs_names_it_so(self, flow):
        # every such step read for both contracts, so a malformed clause fails here before any view is frozen
        for step in _steps(flow, "run"):
            if CONTRACT_CLAUSE.search(str(step.get("if", ""))):
                assert (_for_contract(step, 1) is None) != (_for_contract(step, 2) is None), step["name"]

# ======================================================================================================================
# The handoff inside acceptance, PROD's gate and deploy run on DEV in one job (Round Table 92)
# ======================================================================================================================

def _downloads(steps: list[dict]) -> list[int]:
    return [i for i, step in enumerate(steps) if str(step.get("uses", "")).startswith("actions/download-artifact@")]


def _admits_deploy(step: dict) -> bool:
    """
    Whether a deploy may run a step, its condition read with the mode a deploy and nothing else known.
    """
    condition = str(step.get("if", ""))
    return not condition or truthy(evaluate(condition, {"inputs.mode": "deploy"}))


def handoff_faults(flow: dict) -> list[str]:
    """
    Every way acceptance could verify or apply a copy the download did not bring back, or skip the seal or the upload,
    so the handoff it runs is the deploy's (Codex's review of a2bdbd1, finding 2), in each contract's run, each fault
    named with the contract whose run shows it.
    """
    return [
        f"contract {contract}, {fault}"
        for contract in (1, 2)
        for fault in _contract_handoff_faults(_contract_steps(flow, contract), contract)
    ]


def _contract_handoff_faults(steps: list[dict], contract: int) -> list[str]:
    """
    The handoff's faults in one contract's run. The deploy verifies before its Terraform is installed under contract
    1, and under contract 2 reads the manifest's seal and Terraform alone then and verifies at once after its preflight
    has made the hashes the verify compares, word for word acceptance's either way (the deploy mode's order, D-118).
    """
    faults: list[str] = []
    seal   = _index(steps, "Seal the gate's manifest")
    upload = _index(steps, "Keep the plan and its manifest")
    for place in (seal, upload):
        if steps[place].get("if") != "inputs.mode == 'gate-plan' || inputs.mode == 'acceptance'":
            faults.append(f"{steps[place]['name']} does not run in both the gate and acceptance")
    deploy    = _index(steps, "Verify the gate's manifest")
    back      = _index(steps, "Verify the downloaded copy")
    verifies  = (deploy, back)
    reads     = [i for i, step in enumerate(steps) if SEAL_READ in step.get("name", "")]
    downloads = _downloads(steps)
    for i, step in enumerate(steps):
        text = json.dumps({key: value for key, value in step.items() if key != "name"})
        if "sealed" in text and i not in (seal, upload):
            faults.append(f"{step['name']} names the sealed folder")
        lines = _shell_lines(step.get("run", ""))
        gate  = [line for line in lines if GATE_FOLDER.search(line)]
        if i in verifies and gate != GATE_LINES:
            faults.append(f"{step['name']} touches the downloaded copy other than to read, verify and apply it")
        if i in reads and lines != SEAL_LINES:
            faults.append(f"{step['name']} reads the downloaded copy other than to check its seal")
        if (i in verifies or i in reads) and not set(step) <= GUARDED_KEYS:
            faults.append(f"{step['name']} carries {sorted(set(step) - GUARDED_KEYS)}, a key a guarded step never does")
        if i in reads and step.get("env") != SEAL_ENV:
            faults.append(f"{step['name']} reads other values than the seal key and the floor")
        # every value of the step, its env and its inputs among them, a download's own folder alone excepted
        named = GATE_FOLDER.search(json.dumps({
            key: value for key, value in step.items() if key != "name" and not (key == "with" and i in downloads)
        }))
        if i not in verifies and i not in reads and named:
            faults.append(f"{step['name']} touches the folder a download fills")
        # inside a verify, the plan is named only to read the copy and to copy it to the apply's path, that copy its
        # last line (Codex's third read of 3b, of bc1fca8, finding 1)
        if i in verifies and ([line for line in lines if "tfplan" in line] != [GATE_LINES[0], GATE_LINES[2]]
                              or lines[-1:] != [GATE_LINES[2]]):
            faults.append(f"{step['name']} names the plan other than to read the copy and apply it last")
    if steps[deploy].get("if") != "inputs.mode == 'deploy'":
        faults.append("the deploy's verify runs in another mode")
    if steps[deploy].get("run") != steps[back].get("run"):
        faults.append("acceptance's verify is not the deploy's word for word")
    own = ("GATE_RUN_ID", "GATE_RUN_ATTEMPT")
    if ({key: value for key, value in (steps[deploy].get("env") or {}).items() if key not in own}
            != {key: value for key, value in (steps[back].get("env") or {}).items() if key not in own}):
        faults.append("acceptance's verify reads other values than the deploy's but its run's own")
    download = _downloads(steps)[0]
    setup    = _index(steps, "Set up Terraform for the deploy")
    if contract == 1 and reads:
        faults.append("contract 1's deploy reads the manifest's seal alone")
    if contract == 1 and not download < deploy < setup:
        faults.append("the deploy verifies other than between its download and its Terraform's installation")
    if contract == 2 and (len(reads) != 1 or not download < reads[0] < setup):
        faults.append("the deploy reads its Terraform other than once between its download and its installation")
    if contract == 2 and any(steps[i].get("if") != "inputs.mode == 'deploy'" for i in reads):
        faults.append("the seal's read runs in another mode")
    if contract == 2 and deploy != _index(steps, "Map the inputs with the snapshot") + 1:
        faults.append("the deploy's verify does not follow its preflight at once")
    # the deploy applies the copy its verify brought, so no step a deploy runs writes the apply's path after that
    # verify (Round Table 124, L2)
    apply = _index(steps, "Terraform apply")
    for i in range(deploy + 1, apply):
        if i in verifies or not _admits_deploy(steps[i]):
            continue
        if any(PLAN_WRITE.search(line) for line in _shell_lines(steps[i].get("run", ""))):
            faults.append(f"{steps[i]['name']} writes the apply's path after the deploy's verify")
        if "uses" in steps[i] and steps[i]["name"] not in WINDOW_ACTIONS:
            faults.append(f"{steps[i]['name']} runs an action between the deploy's verify and the apply")
    # the verified copy is the plan applied, so between acceptance's verify and the apply stands the claim alone, and
    # nothing there touches the plan (Codex's second read of 3b, of e5cdd09, finding 1)
    window = range(back + 1, apply)
    if [steps[i]["name"] for i in window] != ["Claim the gate run"]:
        faults.append("a step other than the claim stands between acceptance's verify and the apply")
    for i in window:
        if "tfplan" in json.dumps({key: value for key, value in steps[i].items() if key != "name"}):
            faults.append(f"{steps[i]['name']} touches the plan between acceptance's verify and the apply")
    if _shell_lines(steps[apply].get("run", "")) != APPLY_LINES:
        faults.append("the apply applies something other than the plan at its fixed path")
    return faults


class TestTheAcceptanceHandoff:
    """
    Acceptance runs the gate's upload, the deploy's download by a run's id, its verify of that copy, the record check,
    the claim and the apply of the copy on the same code, so their plumbing runs on DEV before PROD needs it.
    """
    def test_the_seal_writes_a_folder_of_its_own_and_a_download_alone_fills_the_gates(self, flow):
        steps = _steps(flow, "run")
        seal  = steps[_index(steps, "Seal the gate's manifest")]["run"]
        assert '--out "$RUNNER_TEMP/sealed/manifest.json"' in seal
        assert 'cp "$RUNNER_TEMP/tfplan" "$RUNNER_TEMP/sealed/tfplan"' in seal
        assert "$RUNNER_TEMP/gate" not in seal
        upload = steps[_index(steps, "Keep the plan and its manifest")]["with"]["path"].splitlines()
        assert sorted(line.strip() for line in upload if line.strip()) == [
            "${{ runner.temp }}/sealed/manifest.json",
            "${{ runner.temp }}/sealed/tfplan",
        ]
        assert [steps[i]["with"]["path"] for i in _downloads(steps)] == ["${{ runner.temp }}/gate"] * 2
        assert handoff_faults(flow) == []


    @pytest.mark.parametrize("change", [
        "the verifies fill the folder from the sealed one first",
        "the seal skips acceptance",
        "the upload skips acceptance",
        "a later step copies the sealed plan to the apply's path",
        "the seal keeps a local plan and the claim restores it",
        "a step is put between acceptance's verify and the apply",
        "the apply names another plan",
        "the verifies end by copying a local plan over the verified one",
        "the verifies copy a local plan in place from inside the folder",
    ])
    def test_each_way_around_the_download_is_a_fault(self, flow, change):
        # each passed every case before (Codex's review of a2bdbd1, finding 2, and its second read, of e5cdd09,
        # finding 1)
        changed = copy.deepcopy(flow)
        steps   = _steps(changed, "run")
        claim   = steps[_index(steps, "Claim the gate run")]
        if change.startswith("the verifies"):
            filled = 'if [ -d "$RUNNER_TEMP/sealed" ]; then cp "$RUNNER_TEMP/sealed/"* "$RUNNER_TEMP/gate/"; fi\n'
            for name in VERIFY_NAMES:
                step = steps[_index(steps, name)]
                step["run"] = step["run"].replace("set -euo pipefail\n", "set -euo pipefail\n" + filled)
        elif change == "the seal skips acceptance":
            steps[_index(steps, "Seal the gate's manifest")]["if"] = "inputs.mode == 'gate-plan'"
        elif change == "the upload skips acceptance":
            steps[_index(steps, "Keep the plan and its manifest")]["if"] = "inputs.mode == 'gate-plan'"
        elif change == "a later step copies the sealed plan to the apply's path":
            claim["run"] = 'cp "$RUNNER_TEMP/sealed/tfplan" "$RUNNER_TEMP/tfplan"\n' + claim["run"]
        elif change == "the seal keeps a local plan and the claim restores it":
            seal = steps[_index(steps, "Seal the gate's manifest")]
            seal["run"] += 'cp "$RUNNER_TEMP/tfplan" "$RUNNER_TEMP/local-plan"\n'
            claim["run"] = 'cd "$RUNNER_TEMP" && cp local-plan tfplan\n' + claim["run"]
        elif change == "a step is put between acceptance's verify and the apply":
            steps.insert(_index(steps, "Terraform apply"), {"name": "Note the plan", "run": "true\n"})
        elif change.startswith("the verifies end") or change.startswith("the verifies copy"):
            swap = (
                'if [ "$MODE" = acceptance ]; then cp "$RUNNER_TEMP/local-plan" "$RUNNER_TEMP/tfplan"; fi\n'
                if change.startswith("the verifies end")
                else 'cd "$RUNNER_TEMP" && cp local-plan tfplan\n'
            )
            for name in VERIFY_NAMES:
                steps[_index(steps, name)]["run"] += swap
        else:
            apply = steps[_index(steps, "Terraform apply")]
            apply["run"] = apply["run"].replace('"$RUNNER_TEMP/tfplan"', '"$RUNNER_TEMP/local-plan"')
        assert handoff_faults(changed)


    @pytest.mark.parametrize("change", [
        "the seal's read copies the plan to the apply's path",
        "the seal's read hashes the plan",
        "the seal's read runs under contract 1 too",
        "the seal's read runs in every mode",
        "the seal's read is dropped",
        "the seal's read follows Terraform's installation",
        "contract 2's verify runs before its preflight",
        "a step stands between contract 2's preflight and its verify",
        "contract 2's verify runs a line acceptance's does not",
        "contract 2's verify reads another value",
        "contract 1's verify follows Terraform's installation",
    ])
    def test_each_way_around_the_deploy_modes_order_is_a_fault(self, flow, change):
        # contract 2's deploy reads the seal and its Terraform alone before installing it and verifies at once after
        # its preflight, word for word (the deploy mode's order, D-118)
        changed = copy.deepcopy(flow)
        steps   = _steps(changed, "run")
        read    = steps[_index(steps, SEAL_READ)]
        later   = steps[_index(steps, "Verify the gate's manifest, contract 2")]
        if change == "the seal's read copies the plan to the apply's path":
            read["run"] += 'cp "$RUNNER_TEMP/gate/tfplan" "$RUNNER_TEMP/tfplan"\n'
        elif change == "the seal's read hashes the plan":
            read["run"] += "sha256sum \"$RUNNER_TEMP/gate/tfplan\"\n"
        elif change == "the seal's read runs under contract 1 too":
            read["if"] = "inputs.mode == 'deploy'"
        elif change == "the seal's read runs in every mode":
            read["if"] = "steps.contract.outputs.number == '2'"
        elif change == "the seal's read is dropped":
            steps.remove(read)
        elif change == "the seal's read follows Terraform's installation":
            steps.remove(read)
            steps.insert(_index(steps, "Set up Terraform for the deploy") + 1, read)
        elif change == "contract 2's verify runs before its preflight":
            steps.remove(later)
            steps.insert(_index(steps, "Map the inputs with the snapshot"), later)
        elif change == "a step stands between contract 2's preflight and its verify":
            steps.insert(_index(steps, "Verify the gate's manifest, contract 2"), {"name": "Note it", "run": "true\n"})
        elif change == "contract 2's verify runs a line acceptance's does not":
            later["run"] = later["run"].replace("set -euo pipefail\n", "set -euo pipefail\nexport NOTE=1\n")
        elif change == "contract 2's verify reads another value":
            later["env"] = {**later["env"], "MAX_AGE": "${{ inputs.terraform_floor }}"}
        else:
            first = steps[_index(steps, "Verify the gate's manifest")]
            steps.remove(first)
            steps.insert(_index(steps, "Set up Terraform for the deploy") + 1, first)
        assert handoff_faults(changed)


    @pytest.mark.parametrize("change", [
        "acceptance's verify goes on after a failure",
        "the deploy's verify takes a shell of its own",
        "contract 2's verify runs in a folder of its own",
        "the seal's read is handed another value",
        "a verify reads the folder by another spelling",
        "a step names the folder in its env",
        "a step reaches the folder from the runner's own",
        "a deploy step copies over the apply's path after the verify",
        "a deploy step redirects into the apply's path after the verify",
        "a deploy step copies over the apply's path from the runner's own folder",
        "a deploy runs another action between its verify and the apply",
    ])
    def test_each_way_past_a_guarded_step_held_whole_is_a_fault(self, flow, change):
        # the guarded steps held whole and the folder however spelled, and the deploy's verified copy never written
        # over before its apply (Round Table 124, L2 and L10)
        changed = copy.deepcopy(flow)
        steps   = _steps(changed, "run")
        record  = steps[_index(steps, "Record the plan's digest")]
        if change == "acceptance's verify goes on after a failure":
            steps[_index(steps, "Verify the downloaded copy")]["continue-on-error"] = True
        elif change == "the deploy's verify takes a shell of its own":
            steps[_index(steps, "Verify the gate's manifest")]["shell"] = "sh"
        elif change == "contract 2's verify runs in a folder of its own":
            steps[_index(steps, "Verify the gate's manifest, contract 2")]["working-directory"] = "environments"
        elif change == "the seal's read is handed another value":
            read = steps[_index(steps, SEAL_READ)]
            read["env"] = {**read["env"], "NOTE": "${{ inputs.release }}"}
        elif change == "a verify reads the folder by another spelling":
            later = steps[_index(steps, "Verify the gate's manifest, contract 2")]
            later[
                "run"
            ] = later["run"].replace("set -euo pipefail\n", 'set -euo pipefail\ncat "${RUNNER_TEMP}/gate/x"\n')
        elif change == "a step names the folder in its env":
            record["env"] = {**(record.get("env") or {}), "FOLDER": "${{ runner.temp }}/gate"}
        elif change == "a step reaches the folder from the runner's own":
            record["run"] = 'cd "$RUNNER_TEMP" && cat gate/manifest.json\n' + record["run"]
        elif change == "a deploy step copies over the apply's path after the verify":
            record["run"] += 'cp "$RUNNER_TEMP/local-plan" "$RUNNER_TEMP/tfplan"\n'
        elif change == "a deploy step copies over the apply's path from the runner's own folder":
            record["run"] += 'cd "$RUNNER_TEMP" && cp local-plan tfplan\n'
        elif change == "a deploy runs another action between its verify and the apply":
            steps.insert(_index(steps, "Record the plan's digest") + 1, {
                "name": "Note the plan",
                "uses": "example/action@0123456789abcdef0123456789abcdef01234567",
            })
        else:
            record["run"] += 'echo planned > "$RUNNER_TEMP/tfplan"\n'
        assert handoff_faults(changed)


    def test_the_upload_keeps_the_gates_and_the_acceptances_plan_after_its_proofs(self, flow):
        steps = _steps(flow, "run")
        assert _if(steps, "Keep the plan and its manifest") == (
            "inputs.mode == 'gate-plan' || inputs.mode == 'acceptance'"
        )
        assert _index(steps, "Prove every state the saved plan carries") < _index(steps, "Seal the gate's manifest")
        assert _index(steps, "Seal the gate's manifest") < _index(steps, "Keep the plan and its manifest")


    def test_acceptance_downloads_the_same_artifact_back_by_its_own_run_id(self, flow):
        steps = _steps(flow, "run")
        deploy, back = _downloads(steps)
        assert steps[deploy]["if"] == "inputs.mode == 'deploy'"
        assert steps[back]["if"] == "inputs.mode == 'acceptance'"
        assert steps[back]["uses"] == steps[deploy]["uses"]
        mine, theirs = dict(steps[back]["with"]), dict(steps[deploy]["with"])
        assert mine.pop("run-id") == "${{ github.run_id }}"
        assert theirs.pop("run-id") == "${{ inputs.gate_run_id }}"
        assert mine == theirs
        assert back > _index(steps, "Keep the plan and its manifest")


    def test_acceptance_verifies_that_copy_with_the_deploys_own_script_against_its_own_values(self, flow):
        steps  = _steps(flow, "run")
        deploy = steps[_index(steps, "Verify the gate's manifest")]
        place  = _index(steps, "Verify the downloaded copy")
        back   = steps[place]
        assert back["if"] == "inputs.mode == 'acceptance'"
        assert back["run"] == deploy["run"]
        assert back["env"]["GATE_RUN_ID"] == "${{ github.run_id }}"
        assert back["env"]["GATE_RUN_ATTEMPT"] == "${{ github.run_attempt }}"
        own = ("GATE_RUN_ID", "GATE_RUN_ATTEMPT")
        assert {k: v for k, v in back["env"].items() if k not in own} == {
            k: v for k, v in deploy["env"].items() if k not in own
        }
        assert _downloads(steps)[1] < place < _index(steps, "Claim the gate run")
        assert 'cp "$RUNNER_TEMP/gate/tfplan" "$RUNNER_TEMP/tfplan"' in back["run"]
        verifies = [s for s in steps if 'python3 "$HELPER" verify' in s.get("run", "")]
        assert [steps.index(s) for s in verifies] == [_index(steps, name) for name in VERIFY_NAMES]
        # each contract's run verifies twice, its deploy and acceptance, contract 2's deploy at its own place
        for contract in (1, 2):
            seen = [s for s in _contract_steps(flow, contract) if 'python3 "$HELPER" verify' in s.get("run", "")]
            assert len(seen) == 2
            assert all(s["run"] == deploy["run"] for s in seen)


    def test_acceptance_claims_its_own_run_then_applies_the_copy_and_marks_the_claim(self, flow):
        steps = _steps(flow, "run")
        claim = steps[_index(steps, "Claim the gate run")]
        assert claim["env"]["GATE_RUN_ID"] == (
            "${{ inputs.mode == 'acceptance' && github.run_id || steps.gate.outputs.gate_run_id }}"
        )
        assert "terraform_gate_run" in claim["run"]
        assert _index(steps, "Verify the downloaded copy") < _index(steps, "Claim the gate run")
        assert _index(steps, "Claim the gate run") < _index(steps, "Terraform apply")
        assert '"$RUNNER_TEMP/tfplan"' in steps[_index(steps, "Terraform apply")]["run"]
        assert _if(steps, "Mark the gate run's deployment") == "always() && steps.claim.outcome == 'success'"


    @pytest.mark.parametrize("contract", [1, 2])
    def test_the_deploy_keeps_its_own_values(self, flow, contract):
        # nothing of the deploy changes, its run, attempt and artifact the named gate's, under either contract
        steps  = _contract_steps(flow, contract)
        verify = steps[_index(steps, "Verify the gate's manifest")]
        assert verify["if"] == "inputs.mode == 'deploy'"
        assert verify["env"]["GATE_RUN_ID"] == "${{ steps.gate.outputs.gate_run_id }}"
        assert verify["env"]["GATE_RUN_ATTEMPT"] == "${{ steps.gate.outputs.gate_run_attempt }}"
        before = _index(steps, SEAL_READ) if contract == 2 else _index(steps, "Verify the gate's manifest")
        assert before < _index(steps, "Set up Terraform for the deploy")


    def test_the_deploy_installs_the_terraform_its_contracts_check_read(self, flow):
        # contract 1's from the verify, contract 2's from the seal's read, the only two steps that write it
        steps = _steps(flow, "run")
        setup = steps[_index(steps, "Set up Terraform for the deploy")]["with"]["terraform_version"]
        assert " ".join(setup.split()) == (
            "${{ steps.contract.outputs.number == '2' && steps.seal_version.outputs.terraform_version"
            " || steps.verify.outputs.terraform_version }}"
        )
        wanted = steps[_index(steps, "Read the installed Terraform back")]["env"]["WANTED"]
        assert " ".join(wanted.split()) == (
            "${{ inputs.mode == 'deploy'"
            " && (steps.contract.outputs.number == '2' && steps.seal_version.outputs.terraform_version"
            " || steps.verify.outputs.terraform_version) || inputs.terraform_version }}"
        )
        assert steps[_index(steps, SEAL_READ)]["id"] == "seal_version"
        assert steps[_index(steps, "Verify the gate's manifest")]["id"] == "verify"
        assert "id" not in steps[_index(steps, "Verify the gate's manifest, contract 2")]

# ======================================================================================================================
# A recovery's live head, read where the live backend is mapped and the scratch one never is (Round Table 124)
# ======================================================================================================================

class TestTheRecoveryHead:
    """
    The live head's job reads the live state's anchor with the live string alone, runs no script of the release, and
    hands the scratch job public values, which that job holds before any connection.
    """
    def test_it_runs_in_recovery_alone_in_the_environment_reading_alone(self, flow):
        job = flow["jobs"]["recovery_head"]
        assert job["needs"] == ["switches", "authorize"]
        assert job["if"] == "inputs.mode == 'recovery' && github.actor == github.triggering_actor"
        assert job["environment"] == "${{ inputs.environment }}"
        assert job["permissions"] == {"contents": "read", "deployments": "read"}
        assert "concurrency" not in job


    def test_it_names_the_live_string_alone_never_the_bundle_or_a_token_grant(self, flow):
        text = json.dumps(flow["jobs"]["recovery_head"])
        assert re.findall(r"secrets\.[A-Z_]+", text) == ["secrets.TF_STATE_PG_CONN_STR"]
        assert "toJSON(secrets)" not in text and "id-token" not in text


    def test_it_runs_no_release_script_and_terraform_only_to_read(self, flow):
        lines = [
            line for step in flow["jobs"]["recovery_head"]["steps"] for line in _logical_lines(step.get("run", ""))
        ]
        assert not [line for line in lines if RELEASE_CALL.search(line)]
        calls = [
            line.split(None, 2)[2] for line in lines if TERRAFORM_CALL.search(line) and line.startswith("terraform ")
        ]
        assert [call.split()[0] for call in calls] == ["init", "state"]
        assert any(line.startswith("installed=\"$(terraform version -json") for line in lines)


    def test_its_switch_step_is_the_run_jobs_word_for_word(self, flow):
        name = "Hold the mode to its environment and switch, on every execution"
        mine = flow["jobs"]["recovery_head"]["steps"][0]
        assert mine == flow["jobs"]["run"]["steps"][_index(_steps(flow, "run"), name)]


    def test_its_enrollment_is_the_run_jobs_but_for_the_condition(self, flow):
        name = "Hold the backend to the enrollment switch, before any connection"
        mine = flow["jobs"]["recovery_head"]["steps"][_index(_steps(flow, "recovery_head"), name)]
        run  = flow["jobs"]["run"]["steps"][_index(_steps(flow, "run"), name)]
        assert mine == {key: value for key, value in run.items() if key != "if"}


    def test_its_outputs_are_the_public_values_alone(self, flow):
        outputs = flow["jobs"]["recovery_head"]["outputs"]
        assert tuple(outputs) == HEAD_OUTPUTS
        assert outputs["attempt"] == "${{ github.run_attempt }}"
        assert all("secrets." not in value for value in outputs.values())
        assert tr.RECOVERY_OUTPUTS == HEAD_OUTPUTS


    def test_every_python_it_runs_is_isolated_so_nothing_of_the_release_is_imported(self, flow):
        # python3 -c puts the folder it runs in, the release's checkout, first on its path, so a module there would
        # run beside the live string. Isolated, neither that folder nor a PYTHON variable reaches it (Codex's read of
        # 0279bed, finding 1)
        lines = [line for step in flow["jobs"]["recovery_head"]["steps"] for line in _shell_lines(step.get("run", ""))]
        calls = re.findall(r"(?<![\w/.$-])python3\b(?:\s+-\S+)?", "\n".join(lines))
        assert calls and all(call == "python3 -I" for call in calls)


    @pytest.mark.parametrize("mode", ["recovery", "apply", "deploy"])
    @pytest.mark.parametrize("authorize", ["success", "failure", "cancelled", "skipped"])
    @pytest.mark.parametrize("head", ["success", "failure", "cancelled", "skipped"])
    @pytest.mark.parametrize("actor", ["owner", "another"])
    def test_the_run_jobs_condition_for_each_result_of_each_need(self, flow, mode, authorize, head, actor):
        context = {
            "inputs.mode": mode,
            "needs.authorize.result": authorize,
            "needs.recovery_head.result": head,
            "github.actor": actor,
            "github.triggering_actor": "owner",
        }
        runs    = truthy(evaluate(flow["jobs"]["run"]["if"], context))
        want    = head == "success" if mode == "recovery" else head == "skipped"
        assert runs == (authorize == "success" and want and actor == "owner")


    def test_the_scratch_job_holds_what_it_was_handed_before_any_connection(self, flow):
        steps = _steps(flow, "run")
        hold  = steps[_index(steps, HEAD_HOLD)]
        assert hold["if"] == "inputs.mode == 'recovery'"
        assert _index(steps, "Hold the backend's identity") < _index(steps, HEAD_HOLD) < _index(steps, "Terraform init")
        for name in tr.RECOVERY_OUTPUTS:
            assert hold["env"][f"HEAD_{name.upper()}"] == f"${{{{ needs.recovery_head.outputs.{name} }}}}"
        assert '--out "$RUNNER_TEMP/tf-snapshot.json"' in " ".join(_shell_lines(hold["run"]))


    def test_the_backups_head_is_held_before_the_plan_and_the_report_to_the_state_planned(self, flow):
        steps     = _steps(flow, "run")
        candidate = steps[_index(steps, "Hold the backup's head to the live head")]
        assert candidate["if"] == "inputs.mode == 'recovery'"
        assert candidate["env"] == {"LIVE_HEAD": "${{ needs.recovery_head.outputs.live_head }}"}
        assert _index(steps, "Read the provider schema") < _index(steps, "Hold the backup's head") < _index(
            steps,
            "Terraform plan",
        )
        report = steps[_index(steps, "Report every difference (recovery, never applied)")]
        assert report["env"]["PLANNED"] == "${{ steps.candidate.outputs.digest }}"
        assert '[ "$now" != "$PLANNED" ]' in report["run"]

# ======================================================================================================================
# A writer defers to a pending intent and holds the head it read just before it writes (step 3d-2)
# ======================================================================================================================

class TestTheWritersHead:
    """
    The anchor's step names the head it read and defers every writer while it is pending, and each write holds the
    state to it again just before it writes, outside acceptance's guarded window.
    """
    def test_the_anchor_step_names_its_head_and_tells_the_helper_which_runs_write(self, flow):
        steps = _steps(flow, "run")
        step  = steps[_index(steps, "Read the anchor from the state's head")]
        assert step["id"] == "anchor"
        assert step["env"]["CERTIFY"] == "${{ inputs.certify_digest }}"
        lines = _shell_lines(step["run"])
        assert "apply|gate-plan|deploy|acceptance|repair) writes=true ;;" in lines
        # the rotate mode no deferring writer, its own step deciding what a pending intent allows, an intent's steps
        # held to the run's release and commit (step 3d-3, Round Table 126, L10), and the provider schema read so a
        # set is compared by its members (Round Table 129, L7)
        rotate = lines.index("rotate)")
        assert lines[rotate + 1:rotate + 5] == [
            "writes=false",
            'rotate=(--rotate-step "$STEP" --rotate-entry "$ENTRY" --release "$RELEASE" --commit "$EXPECTED_COMMIT"',
            '--schema "$RUNNER_TEMP/schema.json")',
            ";;",
        ]
        assert lines[-1].endswith('--writes "$writes" "${rotate[@]}"')
        assert step["env"]["STEP"] == "${{ inputs.rotate_step }}"
        assert step["env"]["ENTRY"] == "${{ inputs.rotate_entry }}"
        assert step["env"]["EXPECTED_COMMIT"] == "${{ inputs.expected_commit }}"


    def test_the_rotate_mode_holds_the_states_marker_before_any_release_script_reads_the_state(self, flow):
        # right after the pull, before the release's three state checks, the anchor, the reservations, both
        # preflights and the plan, the release read from the job's own input (Round Table 126, L10, L15 and L14)
        steps = _steps(flow, "run")
        state = steps[_index(steps, "Hold the state before the plan")]
        lines = _shell_lines(state["run"])
        pull  = lines.index('terraform -chdir="$TF_DIR" state pull > "$RUNNER_TEMP/before.json"')
        assert lines[pull + 1:pull + 4] == [
            'if [ "$MODE" = rotate ]; then',
            'python3 "$HELPER" marker --state "$RUNNER_TEMP/before.json" --release "$RELEASE"',
            "fi",
        ]
        assert "scripts/tf_state_rules.py" in lines[pull + 4]
        assert flow["jobs"]["run"]["env"]["RELEASE"] == "${{ inputs.release }}"
        assert _index(steps, "Hold the state before the plan") < _index(steps, "Read the anchor from the state's head")


    @pytest.mark.parametrize("name, condition, before", [
        (
            "Hold the state's head to this run's read, just before the write",
            " ".join([
                "inputs.mode == 'apply' || inputs.mode == 'deploy' || inputs.mode == 'acceptance'",
                "|| (inputs.mode == 'validate' && inputs.certify_digest != '') || inputs.mode == 'rotate'",
            ]),
            "Download the sealed plan back",
        ),
        (
            "Hold the state's head to this run's read, just before the import",
            "inputs.mode == 'repair' && inputs.repair_action == 'import'",
            "Repair, import one object",
        ),
    ])
    def test_each_write_holds_the_head_it_read_just_before(self, flow, name, condition, before):
        steps = _steps(flow, "run")
        step  = steps[_index(steps, name)]
        assert " ".join(step["if"].split()) == condition
        assert step["env"] == {"HEAD": "${{ steps.anchor.outputs.head }}"}
        assert _shell_lines(step["run"])[1:3] == [
            'terraform -chdir="$TF_DIR" state pull > "$RUNNER_TEMP/now.json"',
            'python3 "$HELPER" head-digest --state "$RUNNER_TEMP/now.json" --expect "$HEAD" --for write',
        ]
        assert _index(steps, name) + 1 == _index(steps, before)


    def test_the_gate_seals_the_head_it_read_under_the_helpers_schema(self, flow):
        # the seal's literal schema moved with the helper's, and its head the anchor step's read (Round Table 125, L2)
        steps = _steps(flow, "run")
        seal  = steps[_index(steps, "Seal the gate's manifest")]
        assert seal["env"]["ANCHOR_HEAD"] == "${{ steps.anchor.outputs.head }}"
        assert f'"schema": {tr.MANIFEST_SCHEMA},' in seal["run"]
        assert '"anchor_head": os.environ["ANCHOR_HEAD"],' in seal["run"]
        for name in VERIFY_NAMES:
            assert '"anchor_head": head,' in steps[_index(steps, name)]["run"]


    def test_every_writer_reads_the_live_reservations_before_any_plan(self, flow):
        steps = _steps(flow, "run")
        hold  = steps[_index(steps, "Hold the run to the live reservations, before any plan")]
        modes = {"apply", "gate-plan", "deploy", "acceptance", "repair"}
        for mode in [*modes, "validate", "recovery", "rotate"]:
            context = {"inputs.mode": mode, "inputs.certify_digest": "", "inputs.rotate_step": ""}
            assert truthy(evaluate(hold["if"], context)) is (mode in modes)
        assert truthy(evaluate(hold["if"], {"inputs.mode": "validate", "inputs.certify_digest": "a" * 64}))
        # a rotate step defers before a checkpoint or a recorded decision, never once its own intent is pending
        for step in ("checkpoint", "apply", "confirm", "record"):
            context = {"inputs.mode": "rotate", "inputs.certify_digest": "", "inputs.rotate_step": step}
            assert truthy(evaluate(hold["if"], context)) is (step in ("checkpoint", "record"))
        anchor = _index(steps, "Read the anchor from the state's head")
        assert anchor < _index(
            steps,
            "Hold the run to the live reservations",
        ) < _index(steps, "Reserve the environment")
        assert _index(
            steps,
            "Reserve the environment",
        ) < _index(steps, "Drop the connection strings from the secrets the caller's preflight reads, contract 2")
        assert _index(steps, "Reserve the environment") < _index(steps, "Terraform plan")
        # every writer defers to a live rotation's, and the rotate mode to a live gate's too
        lines = _shell_lines(hold["run"])
        assert lines[-5:-1] == [
            "defer=(--defer-to rotation)",
            'if [ "$MODE" = rotate ]; then',
            "defer+=(--defer-to gate)",
            "fi",
        ]
        assert lines[-1].endswith('"${defer[@]}" --own-run "$GITHUB_RUN_ID"')


    def test_each_listing_selects_its_own_payload_key_and_the_gates_record_never_the_claims(self, flow):
        # a reservation read as a claim would consume every gate, and a claim missed would keep a gate held (L8, L9)
        steps   = _steps(flow, "run")
        hold    = steps[_index(steps, "Hold the run to the live reservations")]
        reserve = steps[_index(steps, "Reserve the environment")]
        claim   = steps[_index(steps, "Claim the gate run")]
        assert " ".join(hold["env"]["RESERVED_JQ"].split()) == (
            ".[] | select(.payload.terraform_reservation != null or .payload.terraform_gate_run != null)"
            " | {id: .id, created_at: .created_at, payload: .payload}"
        )
        assert "select(.payload.terraform_gate_run == env.GATE_RUN_ID)" in claim["run"]
        assert reserve["if"] == "inputs.mode == 'gate-plan' || inputs.mode == 'acceptance'"
        assert '"payload": {"terraform_reservation": held}' in reserve["run"]
        assert tr.CLAIM_KEY not in reserve["run"]


    def test_a_repair_push_holds_its_candidate_to_the_live_head_before_the_push(self, flow):
        lines = _shell_lines(_steps(flow, "run")[_index(_steps(flow, "run"), "Repair, push the candidate")]["run"])
        bind  = next(i for i, line in enumerate(lines) if "bind-push" in line)
        own = lines.index('python3 "$HELPER" head-digest --state "$RUNNER_TEMP/live.json" --expect "$HEAD" --for write')
        held = lines.index('python3 "$HELPER" head-digest --state "$RUNNER_TEMP/candidate.json" --expect "$live_head"')
        push = next(i for i, line in enumerate(lines) if "state push -force" in line)
        assert bind < own < held < push

# ======================================================================================================================
# The rotation's checker and the plan applied (the design's 5.9, Round Table 129, step 3d-3b)
# ======================================================================================================================

class TestTheRotationsChecker:
    """
    Every rotate step's plan held by the rotation's checker right after the plan's digest, before any release script
    reads it, the binary applied held to that digest, and none of the gate's seal, artifact or claim in the mode.
    """
    def test_the_checker_runs_in_every_rotate_step_before_any_release_script_reads_the_plan(self, flow):
        steps = _steps(flow, "run")
        check = steps[_index(steps, "Check the rotate step's plan, the rotation's checker")]
        assert check["if"] == "inputs.mode == 'rotate'"
        assert check["env"]["STEP"] == "${{ inputs.rotate_step }}"
        assert " ".join(check["run"].split()) == (
            'python3 "$HELPER" rotate-check --plan "$RUNNER_TEMP/tfplan.proof.json" --state "$RUNNER_TEMP/before.json"'
            ' --step "$STEP" --snapshot "$RUNNER_TEMP/tf-snapshot.json" --schema "$RUNNER_TEMP/schema.json"'
        )
        assert _index(steps, "Record the plan's digest") + 1 == _index(steps, "Check the rotate step's plan")
        assert _index(steps, "Check the rotate step's plan") < _index(steps, "Build the run's rules")
        assert _index(steps, "Read the provider schema") < _index(steps, "Read the anchor from the state's head")


    def test_the_phases_apply_is_no_longer_refused_and_the_no_change_hold_is_not_the_modes(self, flow):
        steps = _steps(flow, "run")
        hold  = steps[_index(steps, "Hold the rotate step to its mode")]
        assert "checkpoint|apply|confirm|record) ;;" in _shell_lines(hold["run"])
        assert "rotation's checker" not in hold["run"]
        quiet = steps[_index(steps, "Hold the plan to a plan of no changes")]
        assert "rotate" not in quiet["if"]


    def test_the_plan_applied_is_held_to_the_digest_the_checker_read(self, flow):
        steps = _steps(flow, "run")
        held  = steps[_index(steps, "Hold the plan to the one the rotation's checker read")]
        assert held["if"] == "inputs.mode == 'rotate'"
        assert held["env"]["PLAN_SHA256"] == "${{ steps.digest.outputs.plan_sha256 }}"
        lines = _shell_lines(held["run"])
        assert 'held="$(sha256sum "$RUNNER_TEMP/tfplan" | cut -d\' \' -f1)"' in lines
        assert 'if [ -z "$PLAN_SHA256" ] || [ "$held" != "$PLAN_SHA256" ]; then' in lines
        # only the head's hold, which runs no release script, between it and the apply in the rotate mode
        first = _index(steps, "Hold the plan to the one the rotation's checker read") + 1
        after = steps[first:_index(steps, "Terraform apply")]
        ran   = [step["name"] for step in after if "rotate" in str(step.get("if", ""))]
        assert ran == ["Hold the state's head to this run's read, just before the write"]


    @pytest.mark.parametrize("name", [
        "Seal the gate's manifest",
        "Keep the plan and its manifest",
        "Download the sealed plan back by this run's id (acceptance)",
        "Verify the downloaded copy (acceptance)",
        "Claim the gate run",
    ])
    def test_no_seal_artifact_or_claim_runs_in_the_rotate_mode(self, flow, name):
        steps = _steps(flow, "run")
        assert "rotate" not in str(steps[_index(steps, name)].get("if", ""))

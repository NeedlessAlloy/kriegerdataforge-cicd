"""
The rotate mode's contract with its caller, terraform-run.yml held to scripts/tests/fixtures/terraform_run/
rotate_contract.json (the terraform rotation's design 5.3, D-118 decisions 10 to 18, step 3d-3).

The fixture freezes what the caller, cicd's terraform-rotate.yml, passes and reads back, the grants it gives, the
attempt that may run, the group and the one deployment the mode writes, before the caller builds. A change here moves
the caller in step, its decision log line naming why.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import terraform_run as tr
import yaml
from tests.test_terraform_run_workflow import _index, _shell_lines, _steps
from tests.workflow_runner import evaluate, truthy

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "terraform-run.yml"
CONTRACT = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "terraform_run" / "rotate_contract.json").read_text(
        encoding = "utf-8",
    ),
)

# a token's levels in order, a job asking a level above its caller's grant failing the caller's whole file
LEVELS = {"none": 0, "read": 1, "write": 2}

# every key a deployment the workflow writes carries in its payload, by the step that writes it, and a write making a
# deployment, never a status posted to one already made
PAYLOAD_KEY = re.compile(r'"payload": \{"(terraform_[a-z_]+)"')
CREATES     = re.compile(r'-X POST "repos/\$GITHUB_REPOSITORY/deployments"')


@pytest.fixture(scope = "module")
def flow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding = "utf-8"))


def _call(flow: dict) -> dict:
    # yaml reads the bare key on as True
    return (flow.get("on") or flow.get(True))["workflow_call"]


class TestTheCall:
    """
    What the caller passes and reads back, the two new inputs optional strings, so no existing caller changes.
    """
    def test_the_new_inputs_are_optional_strings_with_no_default(self, flow):
        inputs = _call(flow)["inputs"]
        for name, frozen in CONTRACT["new_inputs"].items():
            assert {key: inputs[name][key] for key in ("required", "type", "default")} == frozen


    def test_the_step_and_its_entry_are_the_ones_frozen(self):
        assert list(tr.ROTATE_STEPS) == CONTRACT["inputs"]["rotate_step"]
        assert tr.SHA256.fullmatch("a" * 64) and not tr.SHA256.fullmatch("A" * 64)


    def test_a_confirmation_runs_again_and_every_proof_waits_on_the_output_written(self, flow):
        # step 4's driver may call confirm again on an intent whose proof time was lost (Round Table 131, L5 and L10)
        assert "confirm_again" in CONTRACT and "failed_apply" in CONTRACT
        steps   = _steps(flow, "run")
        held    = steps[_index(steps, "Hold the run to the live reservations, before any plan")]
        context = {"inputs.mode": "rotate", "inputs.rotate_step": "confirm", "inputs.certify_digest": ""}
        for again, reads in (("true", True), ("false", False)):
            asked = {**context, "steps.anchor.outputs.rotate_again": again}
            assert truthy(evaluate(str(held["if"]), asked)) is reads
        lines = _shell_lines(steps[_index(steps, "Return what the rotate step proved")]["run"])
        proved, head = (
            next(i for i, line in enumerate(lines) if word in line) for word in ("rotate-proved", "head-digest")
        )
        assert proved < head


    def test_the_outputs_are_the_ones_frozen_and_each_reads_the_run_jobs(self, flow):
        outputs = _call(flow)["outputs"]
        assert sorted(outputs) == sorted(CONTRACT["outputs"])
        job = flow["jobs"]["run"]["outputs"]
        for name in CONTRACT["outputs"]:
            assert outputs[name]["value"] == f"${{{{ jobs.run.outputs.{name} }}}}"
            assert name in job


    def test_each_event_runs_its_kinds_alone_on_the_first_attempt(self, flow):
        steps = _steps(flow, "run")
        lines = _shell_lines(steps[_index(steps, "Hold the mode to its environment and switch")]["run"])
        table = "|".join(f"{event}:{kind}" for event, kinds in CONTRACT["events"].items() for kind in kinds)
        assert f"{table}) ;;" in lines
        assert f'if [ "$ATTEMPT" != {CONTRACT["attempt"]} ]; then' in lines

# ======================================================================================================================
# The grants and the writes
# ======================================================================================================================

class TestTheGrants:
    """
    The workflow asks no permission of its own, and each job's token asks no more than every caller grants, the run
    job exactly the frozen three, since a called workflow asking more fails its caller's whole file.
    """
    def test_the_workflow_asks_nothing_and_the_run_job_the_frozen_three(self, flow):
        assert flow["permissions"] == {}
        assert flow["jobs"]["run"]["permissions"] == CONTRACT["permissions"]
        assert flow["jobs"]["run"]["concurrency"]["group"] == CONTRACT["group"]


    @pytest.mark.parametrize("grant", CONTRACT["caller_grants"])
    def test_no_job_asks_more_than_a_caller_grants(self, flow, grant):
        for name, job in flow["jobs"].items():
            for scope, level in (job.get("permissions") or {}).items():
                assert LEVELS[level] <= LEVELS[grant.get(scope, "none")], f"{name} asks {scope}: {level}"


    def test_no_job_mints_an_oidc_token(self, flow):
        assert all("id-token" not in (job.get("permissions") or {}) for job in flow["jobs"].values())


    def test_the_deployments_a_rotate_run_writes_are_its_marker_and_its_proof_record(self, flow):
        # each step posting a deployment, those a rotate run cannot reach ruled out by its own condition, the marker
        # naming its run before its apply writes (Round Table 131)
        steps   = _steps(flow, "run")
        writers = [step for step in steps if CREATES.search(" ".join(_shell_lines(str(step.get("run", "")))))]
        # the gate's reservation, the marker, the claim and the proof record, so the rule below rules some out
        assert [step["name"] for step in writers] == [
            "Reserve the environment for this gate's plan",
            "Mark the rotate apply's run, before it writes",
            "Claim the gate run",
            "Record the proven state",
        ]
        # the helper writes the marker's and the record's bodies, so their keys are the helper's commands'
        written = {"rotate-marker": tr.MARKER_TYPE, "record-seal": tr.RECORD_TYPE}
        reached = []
        for step in writers:
            keys      = PAYLOAD_KEY.findall(step["run"]) or [
                key for command, key in written.items() if command in step["run"]
            ]
            condition = str(step.get("if", ""))
            context   = {"inputs.mode": "rotate", "inputs.certify_digest": "", "inputs.rotate_step": "checkpoint"}
            if "inputs.mode" not in condition or truthy(evaluate(condition, context)):
                reached.extend(keys)
        assert reached == CONTRACT["deployment_writes"]
        assert "record-seal" in steps[_index(steps, "Record the proven state")]["run"]

"""
A runner of one job's steps as GitHub Actions runs them, for the handoff tests of terraform-run.yml (D-119).

Each step's condition is evaluated as GitHub evaluates one, a condition naming no status function holding only while
no step has failed, its `${{ }}` expressions expanded from a context of the test's own, its shell run in bash in the
job's folder with the job's and the step's variables, and its outputs and the variables it writes to GITHUB_ENV passed
on as GitHub passes them, so a value one step exports reaches every later one here too. A step that uses an action is
handed to the test, which plays it.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

# an expression's tokens, a quoted string, an operator, a call and a name
TOKENS = (
    r"(?P<text>'(?:[^']|'')*')",
    r"(?P<op>&&|\|\||==|!=|!|\(|\))",
    r"(?P<call>[A-Za-z]+\([^()]*\))",
    r"(?P<name>[A-Za-z_][\w.\-]*)",
)
TOKEN  = re.compile(r"\s*(?:" + "|".join(TOKENS) + ")")

# a `${{ }}` expression inside a value or a script
EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)

# the status functions, which make a condition hold after a failure too
STATUS = ("always()", "success()", "failure()", "cancelled()")


def truthy(value: object) -> bool:
    """
    Whether GitHub reads a value as true, every value but false, an empty string and null.

    Args:
        value: The value

    Returns:
        Whether it is true
    """
    return value not in (False, "", None)


def _same(left: object, right: object) -> bool:
    """
    Whether two values are equal as GitHub compares them, strings case blind and a boolean as its name.

    Args:
        left: One value
        right: The other

    Returns:
        Whether they are equal
    """
    def text(value: object) -> str:
        return ("true" if value else "false") if isinstance(value, bool) else str(value or "")


    return text(left).lower() == text(right).lower()


class _Parser:
    """
    An expression read by its operators, `!` binding tightest, then `==` and `!=`, then `&&`, then `||`, each `&&` and
    `||` giving an operand as GitHub's do.
    """
    def __init__(self, source: str, lookup: Callable[[str], object], call: Callable[[str], object]) -> None:
        self.tokens: list[tuple[str, str]] = []
        at = 0
        while source[at:].strip():
            token = TOKEN.match(source, at)
            if token is None:
                raise ValueError(f"cannot read {source[at:]!r}")
            at   = token.end()
            kind = next(name for name in ("text", "op", "call", "name") if token[name] is not None)
            self.tokens.append((kind, token[kind]))
        self.at     = 0
        self.lookup = lookup
        self.call   = call


    def _peek(self) -> tuple[str, str] | None:
        return self.tokens[self.at] if self.at < len(self.tokens) else None


    def _take(self, op: str) -> bool:
        if self._peek() == ("op", op):
            self.at += 1
            return True
        return False


    def value(self) -> object:
        result = self._or()
        if self._peek() is not None:
            raise ValueError(f"cannot read past {self._peek()}")
        return result


    def _or(self) -> object:
        left = self._and()
        while self._take("||"):
            right = self._and()
            left  = left if truthy(left) else right
        return left


    def _and(self) -> object:
        left = self._compare()
        while self._take("&&"):
            right = self._compare()
            left  = right if truthy(left) else left
        return left


    def _compare(self) -> object:
        left = self._not()
        if self._take("=="):
            return _same(left, self._not())
        if self._take("!="):
            return not _same(left, self._not())
        return left


    def _not(self) -> object:
        if self._take("!"):
            return not truthy(self._not())
        return self._atom()


    def _atom(self) -> object:
        if self._take("("):
            inner = self._or()
            if not self._take(")"):
                raise ValueError("a parenthesis is not closed")
            return inner
        token = self._peek()
        if token is None:
            raise ValueError("an expression ends early")
        self.at += 1
        kind, text = token
        if kind == "text":
            return text[1:-1].replace("''", "'")
        if kind == "call":
            return self.call(text)
        if kind == "name":
            return self.lookup(text)
        raise ValueError(f"cannot read {text!r} here")


def evaluate(source: str, context: dict[str, object], failed: bool = False) -> object:
    """
    An expression's value.

    Args:
        source: The expression, with or without its `${{ }}`
        context: Each dotted name's value, a name it lacks reading as an empty string
        failed: Whether a step has failed, for the status functions

    Returns:
        The value
    """
    text = source.strip()
    if text.startswith("${{") and text.endswith("}}"):
        text = text[3:-2]


    def call(name: str) -> object:
        calls = {
            "always()": True,
            "success()": not failed,
            "failure()": failed,
            "cancelled()": False,
            "toJSON(secrets)": json.dumps(context.get("secrets", {})),
        }
        if name not in calls:
            raise ValueError(f"no call {name}")
        return calls[name]


    return _Parser(text, lambda name: context.get(name, ""), call).value()


def render(value: object) -> str:
    """
    A value as GitHub writes it into text.

    Args:
        value: The value

    Returns:
        Its text
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    return "" if value is None else str(value)


def expand(text: str, context: dict[str, object]) -> str:
    """
    Text with each `${{ }}` replaced by its value.

    Args:
        text: The text
        context: The context

    Returns:
        The text expanded
    """
    return EXPRESSION.sub(lambda match: render(evaluate(match.group(1), context)), text)


def _read_pairs(path: Path) -> dict[str, str]:
    """
    The name=value lines and name<<DELIMITER blocks GitHub reads from an output or variables file.

    Args:
        path: The file

    Returns:
        Each name's value
    """
    if not path.exists():
        return {}
    pairs: dict[str, str] = {}
    lines = path.read_text(encoding = "utf-8").splitlines()
    at    = 0
    while at < len(lines):
        line = lines[at]
        at  += 1
        if "<<" in line and ("=" not in line or line.index("<<") < line.index("=")):
            name, delimiter = line.split("<<", 1)
            block: list[str] = []
            while at < len(lines) and lines[at] != delimiter:
                block.append(lines[at])
                at += 1
            at += 1
            pairs[name] = "\n".join(block)
        elif "=" in line:
            name, value = line.split("=", 1)
            pairs[name] = value
    return pairs


def run_job(
    job: dict,
    context: dict[str, object],
    *,
    cwd: Path,
    temp: Path,
    base_env: dict[str, str],
    bash: str,
    uses: Callable[[dict, dict[str, object]], str],
) -> list[dict]:
    """
    Run a job's steps in order.

    Args:
        job: The job
        context: The names its expressions read, the steps' own added as they run
        cwd: The job's folder
        temp: A folder for the runner's own files
        base_env: The variables every step starts from
        bash: The bash that runs each script
        uses: Plays a step that uses an action, given the step and the context, and answers its outcome

    Returns:
        Each step's name, outcome and outputs, and the variables GITHUB_ENV held after it
    """
    return run_job_with_outputs(job, context, cwd = cwd, temp = temp, base_env = base_env, bash = bash, uses = uses)[0]


def run_job_with_outputs(
    job: dict,
    context: dict[str, object],
    *,
    cwd: Path,
    temp: Path,
    base_env: dict[str, str],
    bash: str,
    uses: Callable[[dict, dict[str, object]], str],
) -> tuple[list[dict], dict[str, str]]:
    """
    Run a job's steps in order, and give its outputs as a later job reads them, an output holding a secret's value
    withheld as GitHub withholds it.

    Args:
        job: The job
        context: The names its expressions read, the steps' own added as they run, its secrets under "secrets"
        cwd: The job's folder
        temp: A folder for the runner's own files
        base_env: The variables every step starts from
        bash: The bash that runs each script
        uses: Plays a step that uses an action, given the step and the context, and answers its outcome

    Returns:
        Each step as run_job gives it, and each of the job's outputs by name
    """
    ran:      list[dict]     = []
    exported: dict[str, str] = {}
    failed  = False
    context = dict(context)
    for number, step in enumerate(job["steps"]):
        condition = str(step.get("if", ""))
        if not condition:
            runs = not failed
        elif any(status in condition for status in STATUS):
            runs = truthy(evaluate(condition, context, failed))
        else:
            runs = not failed and truthy(evaluate(condition, context, failed))
        outputs: dict[str, str] = {}
        if not runs:
            outcome = "skipped"
        elif "uses" in step:
            outcome = uses(step, context)
        else:
            env = dict(base_env)
            env.update(exported)
            for scope in (job.get("env") or {}, step.get("env") or {}):
                env.update({name: expand(str(value), context) for name, value in scope.items()})
            output_file = temp / f"output-{number}"
            env_file    = temp / f"env-{number}"
            env.update({"GITHUB_OUTPUT": output_file.as_posix(), "GITHUB_ENV": env_file.as_posix()})
            script = temp / f"step-{number}.sh"
            script.write_text(expand(step["run"], context), encoding = "utf-8", newline = "\n")
            done    = subprocess.run(
                [bash, "--noprofile", "--norc", "-e", script.as_posix()],
                cwd = cwd,
                env = env,
                capture_output = True,
                text = True,
                timeout = 120,
            )
            outcome = "success" if done.returncode == 0 else "failure"
            outputs = _read_pairs(output_file)
            exported.update(_read_pairs(env_file))
            step = {**step, "stdout": done.stdout, "stderr": done.stderr}
        if outcome == "failure":
            failed = True
        if step.get("id"):
            context[f"steps.{step['id']}.outcome"] = outcome
            context[f"steps.{step['id']}.conclusion"] = outcome
            for name, value in outputs.items():
                context[f"steps.{step['id']}.outputs.{name}"] = value
        ran.append({
            "name": step["name"],
            "outcome": outcome,
            "outputs": outputs,
            "exported": dict(exported),
            "stdout": step.get("stdout", ""),
            "stderr": step.get("stderr", ""),
        })
    secrets = [str(value) for value in (context.get("secrets") or {}).values() if value]
    outputs = {}
    for name, value in (job.get("outputs") or {}).items():
        written = expand(str(value), context)
        outputs[name] = "" if any(secret in written for secret in secrets) else written
    return ran, outputs


def posix_env() -> dict[str, str]:
    """
    The variables a step's bash needs from this process, its path and the system's own, and nothing of GitHub's.

    Returns:
        The variables
    """
    keep = ("PATH", "SYSTEMROOT", "SystemRoot", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE", "COMSPEC", "PATHEXT")
    return {name: value for name, value in os.environ.items() if name in keep}

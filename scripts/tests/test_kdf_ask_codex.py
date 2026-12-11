"""
Tests for kdf-ask-codex.sh (D-052), the one way a session asks Codex for a read only review or a second opinion.

The tool runs as it ships, against a throwaway repo and a stand in for codex that records how it was started, the
frame it read on stdin and the folder it ran in, and plays a clean answer, a tool outside the shell, a folder it
changed, a file edited, a repo made in it, events that vouch for nothing, no answer or a failure. Codex's folder is
a plain export with no git in it (D-121), and the stand in records whether git finds any repo from it. Stand ins for
cp, date, node, git and tar, put first on PATH, play a race, one second, a broken reader and a .git slipped into the
folder. The tests need bash, node and git.
GitHub's runners have all three, and a machine without them skips the module. The stand in logs its folder with
`pwd -W` where Git Bash has it, so a Windows path is checked on Windows and not a `/c/...` path Python cannot find.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[2] / "tools" / "claude-code" / "kdf-ask-codex.sh"
NODE = shutil.which("node")
BASH = os.environ.get("KDF_TEST_BASH") or shutil.which("bash")

# the review panel's fourteen questions by the words each opens with in a frame (D-056), and 15 to 19 on trial (D-070,
# D-094)
QUESTION_WORDS = {
    1: "1. Outcome.",
    2: "2. Assumptions.",
    3: "3. Blast radius.",
    4: "4. Inputs and authority.",
    5: "5. Trust.",
    6: "6. Failure, order and undo.",
    7: "7. Time.",
    8: "8. Load.",
    9: "9. Evidence of success.",
    10: "10. The class.",
    11: "11. Enforcement and wording.",
    12: "12. Contradiction and drift.",
    13: "13. The doer and the cost.",
    14: "14. Pre mortem.",
    15: "15. Existing state.",
    16: "16. Exposure.",
    17: "17. Supply.",
    18: "18. Proportion.",
    19: "19. Detection.",
}

# the flags verified on 2026-10-05, each as the tool must pass it, the default model gpt-6.2-sol since 2026-11-19
VERIFIED = (
    "--ignore-user-config",
    "-c windows.sandbox=unelevated",
    "--ephemeral",
    "-s read-only",
    "--skip-git-repo-check",
    "-m gpt-6.2-sol",
    "-c model_reasoning_effort=high",
    "-c approval_policy=never",
    "-c web_search=disabled",
    "--disable memories",
    "--disable plugins",
    "--disable apps",
    "--disable multi_agent",
    "--disable image_generation",
    "--disable goals",
    "--disable browser_use",
    "--disable computer_use",
    "--json",
)

# a stand in for codex, it records how it was started, the files it finds, whether git finds any repo from its folder,
# the live test that no git command works there (D-121), and plays what STUB_MODE says. Like Codex's exec, it quits in
# a folder that is in no git repo unless given --skip-git-repo-check, so a tool that drops the flag fails every run
STUB = """#!/usr/bin/env bash
printf 'args=%s\\n' "$*" >> "$STUB_LOG"
printf 'pwd=%s\\n' "$(pwd -W 2>/dev/null || pwd)" >> "$STUB_LOG"
printf 'files=%s\\n' "$(find . -mindepth 1 | LC_ALL=C sort | tr '\\n' ' ')" >> "$STUB_LOG"
printf 'gitdir=%s\\n' "$(git rev-parse --git-dir 2>/dev/null || echo none)" >> "$STUB_LOG"
printf 'gitlog=%s\\n' "$(git log -1 --format=%H 2>/dev/null || echo none)" >> "$STUB_LOG"
printf 'gitenv=%s\\n' "$(env | grep -c '^GIT_')" >> "$STUB_LOG"
case " $* " in
    *" --skip-git-repo-check "*) ;;
    *) if ! git rev-parse --git-dir >/dev/null 2>&1; then
           echo "Not inside a trusted directory and --skip-git-repo-check was not specified." >&2; exit 1
       fi ;;
esac
cat > "$STUB_FRAME"
answer=""
while [ $# -gt 0 ]; do
    if [ "$1" = "-o" ]; then answer="$2"; shift 2; continue; fi
    shift
done
if [ "${STUB_MODE:-clean}" = noevents ]; then printf 'No real problems.\\n' > "$answer"; exit 0; fi
printf '{"type":"thread.started","thread_id":"t"}\\n'
printf '{"type":"item.completed","item":{"id":"1","type":"command_execution","command":"git log"}}\\n'
case "${STUB_MODE:-clean}" in
    strange) printf '{"type":"item.completed","item":{"id":"2","type":"mcp_tool_call","server":"s","tool":"t"}}\\n' ;;
    garbled) printf 'not an event\\n' ;;
    shapeless) printf '{}\\n[]\\n' ;;
    turns) usage='"usage":{"input_tokens":100,"cached_input_tokens":150,"output_tokens":10}'
           printf '{"type":"turn.completed",%s}\\n' "$usage" ;;
    dirty) printf 'x\\n' > written.txt ;;
    edit) printf 'changed\\n' > a.txt ;;
    gitinit) git init -q . ;;
    silent) answer="" ;;
    fail) echo "boom" >&2; exit 3 ;;
esac
printf '{"type":"item.completed","item":{"id":"3","type":"agent_message","text":"No real problems."}}\\n'
printf '{"type":"turn.completed","usage":{"input_tokens":100,"cached_input_tokens":40,"output_tokens":20}}\\n'
# blank writes an answer of ASCII white space alone and unicodeblank one of no break, next line, em and zero width
# spaces, each no answer, and accented an answer of letters past ASCII, which is one
if [ -z "$answer" ]; then :
elif [ "${STUB_MODE:-clean}" = blank ]; then printf ' \\r\\n\\t\\n\\n' > "$answer"
elif [ "${STUB_MODE:-clean}" = unicodeblank ]; then
    printf '\\302\\240\\302\\205\\342\\200\\203\\342\\200\\213\\n' > "$answer"
elif [ "${STUB_MODE:-clean}" = accented ]; then printf 'R\\303\\251ponse, aucun probl\\303\\250me.\\n' > "$answer"
else printf 'No real problems.\\n' > "$answer"
fi
"""

pytestmark = pytest.mark.skipif(
    (NODE is None or BASH is None) and not os.environ.get("CI"),
    reason = "kdf-ask-codex.sh needs bash and node",
)


@dataclass
class Rig:
    """
    A repo with two commits, a brief, a settled decisions file, an archive folder and the stand in for codex.
    """
    repo:    Path
    brief:   Path
    stub:    Path
    log:     Path
    frame:   Path
    settled: Path
    archive: Path
    tmp:     Path


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check = True,
        capture_output = True,
        text = True,
    ).stdout.strip()


@pytest.fixture()
def rig(tmp_path: Path) -> Rig:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")
    _git(repo, "config", "core.autocrlf", "false")
    (repo / "a.txt").write_text("first\n", encoding = "utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "first")
    (repo / "b.txt").write_text("second\n", encoding = "utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "second")
    brief = tmp_path / "brief.md"
    brief.write_text("Is there a real problem in b.txt?\n", encoding = "utf-8")
    settled = tmp_path / "SETTLED.md"
    settled.write_text("Settled line one.\n", encoding = "utf-8")
    stub = tmp_path / "stub-codex"
    stub.write_text(STUB, encoding = "utf-8", newline = "\n")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return Rig(
        repo = repo,
        brief = brief,
        stub = stub,
        log = tmp_path / "stub.log",
        frame = tmp_path / "frame.txt",
        settled = settled,
        archive = tmp_path / "archive",
        tmp = tmp_path,
    )


def _run(
    rig: Rig,
    *args: str,
    mode: str = "clean",
    env: dict[str, str | None] | None = None,
    tool: Path = TOOL,
) -> subprocess.CompletedProcess[str]:
    """
    Run the tool, this checkout's unless another copy is named, with exactly these arguments, the stand in playing
    codex in the given mode, and no role but env's. A variable given as None is unset.
    """
    environment: dict[str, str | None] = {key: value for key, value in os.environ.items() if key != "KDF_ROLE"}
    environment.update({
        "KDF_CODEX_BIN": rig.stub.as_posix(),
        "KDF_SETTLED": rig.settled.as_posix(),
        "KDF_CODEX_ARCHIVE": rig.archive.as_posix(),
        "STUB_LOG": rig.log.as_posix(),
        "STUB_FRAME": rig.frame.as_posix(),
        "STUB_MODE": mode,
        "TMPDIR": rig.tmp.as_posix(),
    })
    environment.update(env or {})
    return subprocess.run(
        [str(BASH), str(tool), *args],
        capture_output = True,
        text = True,
        env = {key: value for key, value in environment.items() if value is not None},
    )


def _ask(
    rig: Rig,
    *extra: str,
    mode: str = "clean",
    env: dict[str, str | None] | None = None,
    tool: Path = TOOL,
) -> subprocess.CompletedProcess[str]:
    """
    Ask about the rig's repo with the rig's brief.
    """
    asked = ("--repo", rig.repo.as_posix(), "--brief", rig.brief.as_posix(), *extra)
    return _run(rig, *asked, mode = mode, env = env, tool = tool)


def _logged(rig: Rig, key: str) -> str:
    lines = rig.log.read_text(encoding = "utf-8").splitlines()
    return next(line.split("=", 1)[1] for line in lines if line.startswith(key))


def _answers(rig: Rig) -> list[Path]:
    return sorted(path for path in rig.archive.glob("*.md") if not path.name.endswith(".frame.md"))


def _worktrees(rig: Rig) -> list[str]:
    lines = _git(rig.repo, "worktree", "list", "--porcelain").splitlines()
    return [line for line in lines if line.startswith("worktree")]


def _stand_ins(rig: Rig, **bodies: str) -> dict[str, str]:
    """
    Put stand ins for the named programs first on PATH, each reaching the real one with its folder taken off PATH.
    """
    folder = rig.tmp / "bin"
    folder.mkdir(exist_ok = True)
    for name, body in bodies.items():
        program = folder / name
        program.write_text(f'#!/usr/bin/env bash\nPATH="${{PATH#*:}}"\n{body}', encoding = "utf-8", newline = "\n")
        program.chmod(program.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return {"PATH": f"{folder}{os.pathsep}{os.environ['PATH']}"}


def _left(rig: Rig) -> list[Path]:
    """
    What a run left behind, its scratch folder in TMPDIR and any worktree but the repo itself.
    """
    return [*rig.tmp.glob("kdf-ask-codex.*"), *[Path(line) for line in _worktrees(rig)[1:]]]

# ======================================================================================================================
# a clean run
# ======================================================================================================================

def test_a_clean_run_passes_the_verified_flags_and_archives_the_answer(rig: Rig) -> None:
    done = _ask(rig)
    assert done.returncode == 0, done.stderr
    args = _logged(rig, "args=")
    for flag in VERIFIED:
        assert f" {flag} " in f" {args} ", flag
    assert args.endswith(" -"), "the frame reaches codex on stdin"
    answers = _answers(rig)
    assert len(answers) == 1
    text = answers[0].read_text(encoding = "utf-8")
    assert text.startswith("# Codex on repo at commit ")
    assert "**Settled decisions in the frame.** yes." in text and "**Outside the shell.** none." in text
    assert "**Verdict.** passed." in text and "**Kind.** review." in text, "review is the default kind"
    assert "**Tokens.** 60 new input, 40 cached input read again, 20 output." in text
    assert ", 1 commands, " in text and text.rstrip().endswith("No real problems.")
    assert answers[0].with_suffix(".events.jsonl").is_file() and (rig.archive / f"{answers[0].stem}.frame.md").is_file()
    assert "its folder unchanged" in done.stdout and not _left(rig)


def test_codex_reads_a_plain_export_of_the_commit_with_no_git_that_is_removed_after(rig: Rig) -> None:
    done = _ask(rig, "--at", "HEAD~1")
    assert done.returncode == 0, done.stderr
    assert _logged(rig, "files=") == "./a.txt ", "the first commit's tracked files alone, no .git and no b.txt"
    assert _logged(rig, "gitdir=") == "none" and _logged(rig, "gitlog=") == "none", "no git command works in it"
    ran_in = Path(_logged(rig, "pwd="))
    assert ran_in.name == "folder" and ran_in.parent.parent == rig.tmp, "a native path, so exists() means something"
    assert not ran_in.exists() and not _left(rig), "the scratch folder is gone and no worktree was ever made"


def test_two_runs_in_the_same_second_keep_their_own_answer_frame_and_events(rig: Rig) -> None:
    frozen = _stand_ins(rig, date = 'exec date -d "2026-10-05 12:00:00" "$@"\n')
    assert _ask(rig, env = frozen).returncode == 0 and _ask(rig, env = frozen).returncode == 0
    answers = _answers(rig)
    assert len(answers) == 2 and all(answer.name.startswith("2026-10-05-120000-") for answer in answers)
    assert len(list(rig.archive.glob("*.frame.md"))) == 2 and len(list(rig.archive.glob("*.events.jsonl"))) == 2


@pytest.mark.parametrize("kind, closes", [
    ("review", "Report only real problems, most severe first"),
    ("plan", "The question holds a plan, not code. Judge it against what you read, in this order."),
    ("decision", "The question holds a decision and its options. Choose as if the choice were yours."),
    ("rules", "The question holds rules or process text, proposed or about to be pushed"),
])
def test_each_kind_closes_the_frame_with_its_own_instruction(rig: Rig, kind: str, closes: str) -> None:
    others = {
        "review": "Report only real problems",
        "plan": "holds a plan",
        "decision": "Name your pick first",
        "rules": "holds rules or process text",
    }
    assert _ask(rig).returncode == 0
    review = rig.frame.read_text(encoding = "utf-8")
    assert _ask(rig, "--kind", kind).returncode == 0
    frame = rig.frame.read_text(encoding = "utf-8")
    assert frame.count(closes) == 1 and frame.rstrip().endswith("it changes nothing by itself.")
    assert not [text for name, text in others.items() if name != kind and text in frame], "one closing, its own"
    review_closes = "Report only real problems, most severe first"
    assert frame.split(closes)[0] == review.split(review_closes)[0], "the frame before the closing is the same"
    assert frame.count("it changes nothing by itself.") == 1
    assert f"**Kind.** {kind}." in max(_answers(rig), key = lambda path: path.stat().st_mtime_ns).read_text(
        encoding = "utf-8",
    )


def test_a_plan_asks_whether_its_route_is_worth_taking_before_it_is_judged(rig: Rig) -> None:
    # D-055, the owner's ask of 2026-10-06. A reader asked only what is wrong takes the route as given, so a plan first
    # asks for the reader's own approach, then whether the route is worth taking at all and its simplest alternative,
    # and only then for its problems
    assert _ask(rig, "--kind", "plan").returncode == 0
    closing = " ".join(rig.frame.read_text(encoding = "utf-8").split("The question holds")[-1].split())
    asked   = [closing.find(words) for words in (
        "how you would approach it yourself", "worth taking at all", "the simplest alternative",
        "report what is wrong, missing or riskier",
    )]
    assert -1 not in asked and asked == sorted(asked), "own approach, worth taking, simplest alternative, then judged"


def test_a_decision_names_its_pick_first_and_lets_it_be_none_of_the_options(rig: Rig) -> None:
    # D-053 keeps a decision's pick first, since the owner wants a pick and the case against it. D-055 lets that pick
    # be none of the options or doing nothing, so the question of worth is asked there too
    assert _ask(rig, "--kind", "decision").returncode == 0
    closing = " ".join(rig.frame.read_text(encoding = "utf-8").split("The question holds")[-1].split())
    asked   = [closing.find(words) for words in (
        "Name your pick first", "doing nothing included", "a simpler alternative", "worth taking at all",
        "the strongest case against your pick",
    )]
    assert -1 not in asked and asked == sorted(asked), "the pick first, then none or simpler, then the case against"


def test_a_review_asks_no_worth_taking_question(rig: Rig) -> None:
    # a review reads a change the session already made, so its closing asks for real problems alone
    assert _ask(rig).returncode == 0
    frame = " ".join(rig.frame.read_text(encoding = "utf-8").split())
    assert "worth taking" not in frame and "how you would approach it yourself" not in frame


@pytest.mark.parametrize("args, asked, header", [
    (["--kind", "plan"], {1, 2, 3, 6, 14}, "plan, 1 2 3 6 14"),
    (["--kind", "decision"], {1, 2, 9, 13, 14}, "decision, 1 2 9 13 14"),
    (["--kind", "rules"], {3, 7, 11, 12, 13}, "rules, 3 7 11 12 13"),
    ([], {2, 3, 4, 6, 9}, "review, 2 3 4 6 9"),
    (["--fix"], {2, 10, 4, 6, 9}, "review, 2 10 4 6 9"),
    (["--security"], {2, 3, 4, 5, 9}, "review, 2 3 4 5 9"),
    (["--fix", "--security"], {2, 10, 4, 5, 9}, "review, 2 10 4 5 9"),
    # what the session declares on top of a kind's five, each once, in the order given
    (["--kind", "plan", "--also", "8"], {1, 2, 3, 6, 14, 8}, "plan, 1 2 3 6 14 8"),
    (["--kind", "plan", "--security"], {1, 2, 3, 6, 14, 5}, "plan, 1 2 3 6 14 5"),
    (["--kind", "decision", "--fix"], {1, 2, 9, 13, 14, 10}, "decision, 1 2 9 13 14 10"),
    (["--also", "8"], {2, 3, 4, 6, 9, 8}, "review, 2 3 4 6 9 8"),
    (["--kind", "plan", "--also", "3"], {1, 2, 3, 6, 14}, "plan, 1 2 3 6 14"),
    (["--kind", "rules", "--also", "8", "--also", "5"], {3, 7, 11, 12, 13, 8, 5}, "rules, 3 7 11 12 13 8 5"),
    (["--kind", "rules", "--security", "--fix"], {3, 7, 11, 12, 13, 10, 5}, "rules, 3 7 11 12 13 10 5"),
    (["--kind", "plan", "--also", "8", "--also", "8"], {1, 2, 3, 6, 14, 8}, "plan, 1 2 3 6 14 8"),
    (["--kind", "plan", "--security", "--also", "5"], {1, 2, 3, 6, 14, 5}, "plan, 1 2 3 6 14 5"),
    (["--fix", "--also", "10"], {2, 10, 4, 6, 9}, "review, 2 10 4 6 9"),
    # 18 is in no kind's five, so it is asked only when declared (D-070)
    (["--kind", "plan", "--also", "18"], {1, 2, 3, 6, 14, 18}, "plan, 1 2 3 6 14 18"),
    (["--kind", "decision", "--also", "18", "--also", "8"], {1, 2, 9, 13, 14, 18, 8}, "decision, 1 2 9 13 14 18 8"),
    (["--also", "18"], {2, 3, 4, 6, 9, 18}, "review, 2 3 4 6 9 18"),
    # 15, 16, 17 and 19 are on trial and in no kind's five too, so each is asked only when declared (D-094)
    (["--kind", "plan", "--also", "16"], {1, 2, 3, 6, 14, 16}, "plan, 1 2 3 6 14 16"),
    (["--kind", "decision", "--also", "15", "--also", "17"], {1, 2, 9, 13, 14, 15, 17}, "decision, 1 2 9 13 14 15 17"),
    (["--kind", "rules", "--also", "19", "--also", "18"], {3, 7, 11, 12, 13, 19, 18}, "rules, 3 7 11 12 13 19 18"),
    (["--also", "19", "--also", "15"], {2, 3, 4, 6, 9, 19, 15}, "review, 2 3 4 6 9 19 15"),
])
def test_each_kind_asks_exactly_its_five_and_the_answer_names_them(
    rig: Rig,
    args: list[str],
    asked: set[int],
    header: str,
) -> None:
    # D-056. Each kind asks its five of the bank, a review's swaps declared by the session so every reader gets the
    # same five, and the answer's header names them, so a question left out, mapped wrong, or a frame from an old
    # clone shows
    assert _ask(rig, *args).returncode == 0
    frame = rig.frame.read_text(encoding = "utf-8")
    lines = frame.splitlines()
    found = {number for number, words in QUESTION_WORDS.items() if any(line.startswith(words) for line in lines)}
    # each asked once, whole, a heading alone or a repeat failing
    for number in asked:
        printed = [line for line in lines if line.startswith(QUESTION_WORDS[number])]
        assert len(printed) == 1 and printed[0].endswith("?") and len(printed[0]) > len(QUESTION_WORDS[number]) + 20
    assert found == asked
    assert "the probe it rests on" in frame and "not applicable" in frame and "unresolved" in frame
    answer = max(_answers(rig), key = lambda path: path.stat().st_mtime_ns).read_text(encoding = "utf-8")
    assert f"**Questions.** {header}." in answer


def test_the_bank_holds_the_nineteen_questions_each_once() -> None:
    # the words live in the script alone, every question of the bank once, those in no kind's five included, 15 to 19
    # on trial among them (D-070, D-094)
    text    = TOOL.read_text(encoding = "utf-8")
    numbers = [int(match) for match in re.findall(r"^questions\[(\d+)\]=", text, re.MULTILINE)]
    assert sorted(numbers) == [*range(1, 20)]
    # each whole, its number first and a question at its end, a part added with += included
    bank = {number: "" for number in numbers}
    for number, part in re.findall(r'^questions\[(\d+)\]\+?="(.*)"$', text, re.MULTILINE):
        bank[int(number)] += part
    assert all(
        words.startswith(f"{number}. ") and words.endswith("?") and len(words) > 40 for number, words in bank.items()
    )


def test_rules_is_its_own_kind_with_its_own_opening_and_archived_as_rules(rig: Rig) -> None:
    # rules or process text is read as text that sessions follow, not as a plan, and its answer says so
    assert _ask(rig, "--kind", "rules").returncode == 0
    frame = " ".join(rig.frame.read_text(encoding = "utf-8").split())
    assert "The question holds rules or process text" in frame and "holds a plan" not in frame
    assert "**Kind.** rules." in max(_answers(rig), key = lambda path: path.stat().st_mtime_ns).read_text(
        encoding = "utf-8",
    )


def test_the_frame_carries_the_question_the_conventions_and_the_settled_decisions(rig: Rig) -> None:
    first = _git(rig.repo, "rev-parse", "HEAD~1")
    head  = _git(rig.repo, "rev-parse", "HEAD")
    assert _ask(rig, "--base", "HEAD~1").returncode == 0
    frame = rig.frame.read_text(encoding = "utf-8")
    assert "Is there a real problem in b.txt?" in frame and "PowerShell" in frame
    assert "commas and periods" in frame and "Settled line one." in frame
    assert "no git command works here" in frame, "Codex is told the folder holds no git"
    assert f"the file .kdf-ask-codex-change.diff in this folder, git diff {first}..{head}" in frame
    assert _ask(rig, "--no-settled").returncode == 0
    assert "Settled line one." not in rig.frame.read_text(encoding = "utf-8")
    texts = [answer.read_text(encoding = "utf-8") for answer in _answers(rig)]
    assert sorted("in the frame.** yes." in text for text in texts) == [False, True], "one run with them, one without"


def test_a_base_is_read_from_its_merge_base_as_three_dots_would(rig: Rig) -> None:
    first  = _git(rig.repo, "rev-parse", "HEAD~1")
    moved  = _git(rig.repo, "commit-tree", "-p", first, "-m", "main moved on", f"{first}^{{tree}}")
    orphan = _git(rig.repo, "commit-tree", "-m", "no shared history", f"{first}^{{tree}}")
    assert _ask(rig, "--base", moved).returncode == 0
    frame = rig.frame.read_text(encoding = "utf-8")
    assert f"git diff {first}.." in frame and moved not in frame
    done = _ask(rig, "--base", orphan)
    assert done.returncode == 2 and "share no history" in done.stderr, done.stderr
    assert len(_worktrees(rig)) == 1, "the refusal leaves no worktree"


def test_the_change_is_written_into_the_folder_so_codex_needs_no_git_to_read_it(rig: Rig) -> None:
    """
    With --base the tool writes the change, git diff from the merge base to the commit, into the folder on the host
    before Codex starts, the owner's plan of 2026-12-10 (D-121). The stand in finds it and no repo.
    """
    assert _ask(rig, "--base", "HEAD~1").returncode == 0, "a base read"
    assert _logged(rig, "files=") == "./.kdf-ask-codex-change.diff ./a.txt ./b.txt "
    assert _logged(rig, "gitdir=") == "none", "the change is a file, and git still finds no repo"
    assert _ask(rig).returncode == 0
    second_files = rig.log.read_text(encoding = "utf-8").splitlines()[-4]
    assert second_files.startswith("files=") and ".kdf-ask-codex-change.diff" not in second_files, "no base, no file"


def test_the_change_file_holds_the_diff_from_the_base(rig: Rig) -> None:
    kept   = rig.tmp / "change.txt"
    copy   = (
        f'cp "$(pwd)/.kdf-ask-codex-change.diff" "{kept.as_posix()}" 2>/dev/null\n'
        f'exec "{rig.stub.as_posix()}" "$@"\n'
    )
    reader = rig.tmp / "reader"
    reader.write_text(f"#!/usr/bin/env bash\n{copy}", encoding = "utf-8", newline = "\n")
    reader.chmod(reader.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    assert _ask(rig, "--base", "HEAD~1", env = {"KDF_CODEX_BIN": reader.as_posix()}).returncode == 0
    diff = kept.read_text(encoding = "utf-8")
    assert "+++ b/b.txt" in diff and "+second" in diff, "the change from the base"
    assert "a.txt" not in diff, "and nothing else"


def test_a_commit_that_tracks_the_change_files_name_is_refused(rig: Rig) -> None:
    (rig.repo / ".kdf-ask-codex-change.diff").write_text("not the change\n", encoding = "utf-8")
    _git(rig.repo, "add", "-A")
    _git(rig.repo, "commit", "-q", "-m", "a file of the change's name")
    done = _ask(rig, "--base", "HEAD~1")
    assert done.returncode == 2 and "the name the tool writes the change to" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


def test_a_git_variable_cannot_point_the_tool_or_codex_anywhere_else(rig: Rig) -> None:
    other = rig.tmp / "other"
    other.mkdir()
    _git(other, "init", "-q", "-b", "main")
    _git(other, "-c", "user.name=o", "-c", "user.email=o@example.com", "commit", "-q", "--allow-empty", "-m", "other")
    moved = {"GIT_DIR": (other / ".git").as_posix(), "GIT_CONFIG": (other / ".git" / "config").as_posix()}
    done  = _ask(rig, env = moved)
    assert done.returncode == 0, done.stderr
    assert _logged(rig, "files=") == "./a.txt ./b.txt ", "Codex read the repo it was given"
    assert _logged(rig, "gitdir=") == "none", "and neither it nor the other repo can be reached from the folder"
    assert _logged(rig, "gitenv=") == "0", "no GIT_ variable reached Codex"
    assert not _left(rig)


def test_no_worktree_is_made_and_no_hook_of_the_repo_runs(rig: Rig) -> None:
    marker = rig.tmp / "hook-ran"
    hook   = rig.repo / ".git" / "hooks" / "post-checkout"
    hook.write_text(f'#!/bin/sh\n: > "{marker.as_posix()}"\n', encoding = "utf-8", newline = "\n")
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    log  = rig.tmp / "git.log"
    body = f'printf "%s\\n" "$*" >> "{log.as_posix()}"\nexec git "$@"\n'
    assert _ask(rig, env = _stand_ins(rig, git = body)).returncode == 0
    asked = f" {log.read_text(encoding = 'utf-8')} ".replace("\n", " \n ")
    assert " worktree " not in asked and " archive " in asked, "the commit is exported, never checked out"
    assert not marker.exists() and not _left(rig)


def test_a_folder_under_a_repo_is_refused_before_codex_starts(rig: Rig) -> None:
    """
    The owner's second refusal (D-121). Git finding any repo from the folder, a parent one here since the scratch
    folder sits inside a repo, refuses the run, so a parent repo cannot be reached either.
    """
    parent = rig.tmp / "parent"
    parent.mkdir()
    _git(parent, "init", "-q", "-b", "main")
    done = _ask(rig, env = {"TMPDIR": parent.as_posix()})
    assert done.returncode == 2 and "git finds a repo from Codex's folder" in done.stderr, done.stderr
    assert not rig.log.exists() and not list(parent.glob("kdf-ask-codex.*")), "Codex never started, nothing is left"


def test_a_git_in_the_folder_is_refused_before_codex_starts(rig: Rig) -> None:
    """
    The owner's first refusal (D-121). A .git that reaches the folder however it came, here a tar that slips a pointer
    file in as it unpacks, refuses the run before Codex starts.
    """
    body = (
        'tar "$@" || exit\nwhile [ $# -gt 0 ]; do [ "$1" = -C ] && dir="$2"; shift; done\n'
        'printf "gitdir: /elsewhere\\n" > "$dir/.git"\n'
    )
    done = _ask(rig, env = _stand_ins(rig, tar = body))
    assert done.returncode == 2 and ".git is a .git in Codex's folder" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


def _attributes(rig: Rig, line: str) -> None:
    """
    Commit a .gitattributes holding the one line, on top of the rig's two commits.
    """
    (rig.repo / ".gitattributes").write_text(f"{line}\n", encoding = "utf-8")
    _git(rig.repo, "add", "-A")
    _git(rig.repo, "commit", "-q", "-m", "attributes")


@pytest.mark.parametrize(
    ("line", "said"),
    [
        ("b.txt export-ignore", "b.txt sets export-ignore to set"),
        ("a.txt export-subst", "a.txt sets export-subst to set"),
        ("a.txt filter=lfs", "a.txt sets filter to lfs"),
        ("a.txt -filter", "a.txt sets filter to unset"),
        ("a.txt filter=unset", "a.txt sets filter to unset"),
        ("a.txt filter=unspecified", "a.txt sets filter to unspecified"),
    ],
)
def test_a_commit_whose_attributes_git_archive_acts_on_is_refused(rig: Rig, line: str, said: str) -> None:
    """
    The owner's additions of 2026-12-10 (D-121). export-ignore would drop a file quietly, export-subst would write
    commit details into one, and a filter would run its program on the export, so a commit that sets any is refused
    before anything is exported.
    """
    _attributes(rig, line)
    done = _ask(rig)
    assert done.returncode == 2 and said in done.stderr and "git archive would act on" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


def test_a_marking_in_the_repos_info_attributes_is_refused(rig: Rig) -> None:
    info = rig.repo / ".git" / "info"
    info.mkdir(exist_ok = True)
    (info / "attributes").write_text("a.txt export-ignore\n", encoding = "utf-8")
    done = _ask(rig)
    assert done.returncode == 2 and "a.txt sets export-ignore to set" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


def test_attributes_git_archive_does_not_act_on_are_read_as_ever(rig: Rig) -> None:
    _attributes(rig, "* text=auto eol=lf\nb.txt -export-ignore")
    done = _ask(rig)
    assert done.returncode == 0, done.stderr
    files = _logged(rig, "files=")
    assert files == "./.gitattributes ./a.txt ./b.txt ", "every tracked file, the attributes among them"


@pytest.mark.parametrize(
    ("step", "named"),
    [
        ('rm "$dir/b.txt"', "b.txt"),
        ('printf "x\\n" > "$dir/extra.txt"', "extra.txt"),
        ('ln -s a.txt "$dir/link.txt"', "link.txt"),
    ],
)
def test_a_folder_whose_files_differ_from_the_commits_is_refused(rig: Rig, step: str, named: str) -> None:
    """
    The owner's second addition (D-121). After the export the folder's every entry that is no folder is held to git
    ls-tree -r of the commit, here a tar that drops a file, adds one, or adds a link.
    """
    body = ('tar "$@" || exit\nwhile [ $# -gt 0 ]; do [ "$1" = -C ] && dir="$2"; shift; done\n' f"{step}\n")
    done = _ask(rig, env = _stand_ins(rig, tar = body))
    assert done.returncode == 2 and "differ from those of HEAD" in done.stderr and named in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


def test_the_change_is_written_after_the_compare_so_an_export_cannot_hold_its_name(rig: Rig) -> None:
    """
    The owner's word of 2026-12-10 (D-121). The change file is written after the folder is held to the commit, as a
    new file, so a file of its name the export left is refused, never written over and passed.
    """
    body = (
        'tar "$@" || exit\nwhile [ $# -gt 0 ]; do [ "$1" = -C ] && dir="$2"; shift; done\n'
        'printf "x\\n" > "$dir/.kdf-ask-codex-change.diff"\n'
    )
    done = _ask(rig, "--base", "HEAD~1", env = _stand_ins(rig, tar = body))
    assert done.returncode == 2 and "differ from those of HEAD" in done.stderr, done.stderr
    assert ".kdf-ask-codex-change.diff" in done.stderr and not rig.log.exists() and not _left(rig)


def test_a_subfolder_given_as_the_repo_still_exports_the_whole_commit(rig: Rig) -> None:
    (rig.repo / "sub").mkdir()
    (rig.repo / "sub" / "c.txt").write_text("third\n", encoding = "utf-8")
    _git(rig.repo, "add", "-A")
    _git(rig.repo, "commit", "-q", "-m", "a subfolder")
    done = _run(rig, "--repo", (rig.repo / "sub").as_posix(), "--brief", rig.brief.as_posix())
    assert done.returncode == 0, done.stderr
    files = _logged(rig, "files=")
    assert files == "./a.txt ./b.txt ./sub ./sub/c.txt ", "the commit's whole tree, never the subfolder alone"


def test_a_replace_ref_never_changes_the_tree_exported(rig: Rig) -> None:
    first = _git(rig.repo, "rev-parse", "HEAD~1")
    _git(rig.repo, "replace", "HEAD", first)
    done = _ask(rig)
    assert done.returncode == 0, done.stderr
    assert _logged(rig, "files=") == "./a.txt ./b.txt ", "the commit's own tree, the replacement's ignored"


def test_a_folder_git_cannot_answer_for_is_refused(rig: Rig) -> None:
    """
    The owner's word of 2026-12-10 (D-121). Only git's own words that it found no repo pass, so another failure, a
    parent repo git refuses as owned by another here, refuses the run.
    """
    body = (
        'case " $* " in *" rev-parse --git-dir "*)\n'
        "  echo \"fatal: detected dubious ownership in repository at '/elsewhere'\" >&2; exit 128 ;;\nesac\n"
        'exec git "$@"\n'
    )
    done = _ask(rig, env = _stand_ins(rig, git = body))
    assert done.returncode == 2 and "git could not say whether a repo is found" in done.stderr, done.stderr
    assert "dubious ownership" in done.stderr and not rig.log.exists() and not _left(rig)


def test_a_walk_of_codexs_folder_that_fails_is_refused(rig: Rig) -> None:
    body = 'case " $* " in *" -iname .git "*) exit 1 ;; esac\nexec find "$@"\n'
    done = _ask(rig, env = _stand_ins(rig, find = body))
    assert done.returncode == 2 and "could not be walked whole" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


def test_a_dry_run_prints_the_frame_and_starts_nothing(rig: Rig) -> None:
    done = _ask(rig, "--dry-run")
    assert done.returncode == 0, done.stderr
    assert "Is there a real problem in b.txt?" in done.stdout and "Codex was not started" in done.stdout
    assert not rig.log.exists() and len(_worktrees(rig)) == 1


@pytest.mark.parametrize("kind, five", [
    ("plan", [1, 2, 3, 6, 14]),
    ("decision", [1, 2, 9, 13, 14]),
    ("rules", [3, 7, 11, 12, 13]),
    ("review", [2, 3, 4, 6, 9]),
])
def test_a_dry_run_of_each_kind_prints_sixteen_under_its_five(rig: Rig, kind: str, five: list[int]) -> None:
    # what a session sees before it pays for a read, question 16 asked once and after the kind's own five (D-094)
    done = _ask(rig, "--kind", kind, "--also", "16", "--dry-run")
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    where = {
        number: [index for index, line in enumerate(lines) if line.startswith(words)]
        for number, words in QUESTION_WORDS.items()
    }
    assert all(len(where[number]) == 1 for number in [*five, 16])
    assert {number for number, found in where.items() if found} == {*five, 16}
    assert where[16][0] > max(where[number][0] for number in five)
    assert not rig.log.exists()

# ======================================================================================================================
# refusals, before codex starts
# ======================================================================================================================

def test_a_session_in_the_reviewer_role_is_refused(rig: Rig) -> None:
    done = _ask(rig, env = {"KDF_ROLE": "reviewer"})
    assert done.returncode == 2 and "reviewer role" in done.stderr
    assert not rig.log.exists()


@pytest.mark.parametrize("args, says", [
    (["--brief", "BRIEF"], "give --repo or --files"),
    (["--repo", "REPO"], "--brief is required"),
    (["--repo", "REPO", "--brief", "EMPTY"], "missing or empty"),
    (["--repo", "REPO", "--brief", "BRIEF", "--at", "0123456789abcdef"], "has no commit"),
    (["--repo", "REPO", "--files", "REPO", "--brief", "BRIEF"], "give --repo or --files"),
    (["--files", "TMP", "--brief", "BRIEF", "--at", "HEAD"], "go with --repo"),
    (["--repo", "REPO", "--brief", "BRIEF", "--effort", "low"], "high, xhigh or max"),
    (["--repo", "REPO", "--brief", "BRIEF", "--effort", "ultra"], "high, xhigh or max"),
    (["--repo", "REPO", "--brief", "BRIEF", "--kind", "essay"], "review, plan, decision or rules"),
    (["--repo", "REPO", "--brief", "BRIEF", "--also", "20"], "--also takes a question's number, 1 to 19"),
    (["--repo", "REPO", "--brief", "BRIEF", "--also", "190"], "--also takes a question's number, 1 to 19"),
    (["--repo", "REPO", "--brief", "BRIEF", "--also", "180"], "--also takes a question's number, 1 to 19"),
    (["--repo", "REPO", "--brief", "BRIEF", "--also", "019"], "--also takes a question's number, 1 to 19"),
    (["--repo", "REPO", "--brief", "BRIEF", "--also", "0"], "--also takes a question's number, 1 to 19"),
    (["--repo", "REPO", "--brief", "BRIEF", "--also", "load"], "--also takes a question's number, 1 to 19"),
    (["--repo", "REPO", "--brief", "BRIEF", "--also", ""], "--also takes a question's number, 1 to 19"),
    (["--repo", "REPO", "--brief", "BRIEF", "--also", "8 11"], "--also takes a question's number, 1 to 19"),
    (["--repo", "REPO", "--brief", "BRIEF", "--also", "*"], "--also takes a question's number, 1 to 19"),
    (["--repo", "REPO", "--brief", "BRIEF", "--surprise"], "unknown argument"),
])
def test_a_wrong_call_is_refused_before_codex_starts(rig: Rig, args: list[str], says: str) -> None:
    empty = rig.tmp / "empty.md"
    empty.write_text("", encoding = "utf-8")
    names = {
        "REPO": rig.repo.as_posix(),
        "BRIEF": rig.brief.as_posix(),
        "EMPTY": empty.as_posix(),
        "TMP": rig.tmp.as_posix(),
    }
    done  = _run(rig, *[names.get(arg, arg) for arg in args])
    assert done.returncode == 2 and says in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


@pytest.mark.parametrize("name, text, says", [
    (".env.kdf", "Is there a real problem?\n", "named like a secret file"),
    ("CLIENT.PEM", "Is there a real problem?\n", "named like a secret file"),
    ("brief.md", "Is " + "gh" + "p_" + "A" * 36 + " real?\n", "token's shape"),
])
def test_a_brief_that_could_hold_a_secret_is_refused_dry_run_too(rig: Rig, name: str, text: str, says: str) -> None:
    brief = rig.tmp / name
    brief.write_text(text, encoding = "utf-8")
    done = _run(rig, "--repo", rig.repo.as_posix(), "--brief", brief.as_posix(), "--dry-run")
    assert done.returncode == 2 and says in done.stderr, done.stderr
    assert "real" not in done.stdout and not rig.log.exists()


@pytest.mark.parametrize("brief", ["missing/.env.prod", "C:\\work\\keys\\notes.md", "C:\\work\\.ENV.KDF"])
def test_a_briefs_secret_name_is_judged_before_any_file_is_read(rig: Rig, brief: str) -> None:
    done = _run(rig, "--repo", rig.repo.as_posix(), "--brief", brief, "--dry-run")
    assert done.returncode == 2 and "named like a secret file" in done.stderr, done.stderr


def test_the_frame_reads_the_brief_it_checked_never_the_file_again(rig: Rig) -> None:
    token = "gh" + "p_" + "B" * 36
    # a cp that, once the brief is copied, writes a token into the file the session named
    racing = _stand_ins(
        rig,
        cp = f'cp "$@" || exit\ncase "${{@: -1}}" in */brief.md) printf "{token}\\n" >> "${{@: -2:1}}" ;; esac\n',
    )
    done   = _ask(rig, env = racing)
    assert done.returncode == 0, done.stderr
    assert token in rig.brief.read_text(encoding = "utf-8") and token not in rig.frame.read_text(encoding = "utf-8")


def test_a_brief_that_is_a_symbolic_link_is_refused(rig: Rig) -> None:
    link = rig.tmp / "linked.md"
    try:
        link.symlink_to(rig.brief)
    except OSError:
        pytest.skip("this machine cannot make a symbolic link")
    done = _run(rig, "--repo", rig.repo.as_posix(), "--brief", link.as_posix())
    assert done.returncode == 2 and "symbolic link" in done.stderr and not rig.log.exists()


def test_a_commit_that_tracks_a_symbolic_link_is_refused(rig: Rig) -> None:
    target = rig.tmp / "target.txt"
    target.write_text("../../outside/.env.kdf", encoding = "utf-8")
    blob = _git(rig.repo, "hash-object", "-w", target.as_posix())
    _git(rig.repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},docs/link")
    _git(rig.repo, "commit", "-q", "-m", "a link")
    done = _ask(rig)
    assert done.returncode == 2 and "tracks docs/link, a symbolic link" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)

# ======================================================================================================================
# what codex did
# ======================================================================================================================

def test_a_tool_outside_the_shell_is_warned(rig: Rig) -> None:
    done = _ask(rig, mode = "strange")
    assert done.returncode == 0, done.stderr
    assert "WARNING" in done.stdout and "mcp_tool_call" in done.stdout
    assert "**Outside the shell.** mcp_tool_call." in _answers(rig)[0].read_text(encoding = "utf-8")


def test_codex_changing_its_folder_fails_the_run_and_the_folder_still_goes(rig: Rig) -> None:
    done = _ask(rig, mode = "dirty")
    assert done.returncode == 1 and "changed its folder" in done.stderr and "written.txt" in done.stderr
    assert not _left(rig) and not Path(_logged(rig, "pwd=")).exists()
    text = _answers(rig)[0].read_text(encoding = "utf-8")
    assert "**Verdict.** failed, Codex changed its folder" in text, "its answer is kept and never passes for a review"


def test_a_file_edited_in_the_folder_fails_the_run(rig: Rig) -> None:
    done = _ask(rig, mode = "edit")
    assert done.returncode == 1 and "differ from the export" in done.stderr and "a.txt" in done.stderr, done.stderr
    assert not _left(rig)


def test_a_repo_codex_makes_in_its_folder_fails_the_run(rig: Rig) -> None:
    done = _ask(rig, mode = "gitinit")
    assert done.returncode == 1 and "differ from the export" in done.stderr and ".git" in done.stderr, done.stderr
    assert not _left(rig)


def test_a_run_leaves_another_sessions_worktree_as_it_was(rig: Rig) -> None:
    other = rig.tmp / "other"
    _git(rig.repo, "worktree", "add", "-q", "--detach", other.as_posix(), "HEAD")
    assert _ask(rig, mode = "dirty").returncode == 1
    registered = [Path(line.split(" ", 1)[1]).name for line in _worktrees(rig)[1:]]
    assert registered == ["other"] and other.exists(), "a run makes no worktree and touches none"


def test_codex_failing_fails_the_run_and_keeps_what_it_was_told(rig: Rig) -> None:
    done = _ask(rig, mode = "fail")
    assert done.returncode == 1 and "codex exited 3" in done.stderr and "boom" in done.stderr
    assert list(rig.archive.glob("*.frame.md")), "the frame is archived for the next try"
    assert "**Verdict.** failed, codex exited 3" in _answers(rig)[0].read_text(encoding = "utf-8")


def test_codex_writing_no_answer_fails_the_run(rig: Rig) -> None:
    done = _ask(rig, mode = "silent")
    assert done.returncode == 1 and "wrote no answer" in done.stderr, done.stderr
    text = _answers(rig)[0].read_text(encoding = "utf-8")
    assert "(no answer was written)" in text
    assert "**Verdict.** failed, Codex exited cleanly and wrote no answer." in text


@pytest.mark.parametrize("mode", ["blank", "unicodeblank"])
def test_an_answer_of_white_space_alone_fails_the_run(rig: Rig, mode: str) -> None:
    done = _ask(rig, mode = mode)
    assert done.returncode == 1 and "wrote no answer" in done.stderr, done.stderr
    text = _answers(rig)[0].read_text(encoding = "utf-8")
    assert "(no answer was written)" in text
    assert "**Verdict.** failed, Codex exited cleanly and wrote no answer." in text
    assert "the answer is" not in done.stdout, "a run that failed never names its answer as one"


def test_an_answer_past_ascii_passes(rig: Rig) -> None:
    done = _ask(rig, mode = "accented")
    assert done.returncode == 0, done.stderr
    assert "aucun probl" in _answers(rig)[0].read_text(encoding = "utf-8")


def test_an_answer_check_that_cannot_run_fails_the_run_and_never_disagrees(rig: Rig) -> None:
    broken = _stand_ins(rig, node = 'case "$*" in *White_Space*) exit 1 ;; esac\nexec node "$@"\n')
    done   = _ask(rig, env = broken)
    assert done.returncode == 1 and "wrote no answer" in done.stderr, done.stderr
    text = _answers(rig)[0].read_text(encoding = "utf-8")
    assert "**Verdict.** failed, Codex exited cleanly and wrote no answer." in text
    assert "(no answer was written)" in text and "the answer is" not in done.stdout


def test_a_blank_answer_that_cannot_be_archived_is_never_printed_as_one(rig: Rig) -> None:
    rig.archive.write_text("a file where the archive folder should be\n", encoding = "utf-8")
    done = _ask(rig, mode = "blank")
    assert done.returncode == 1 and "could not be made" in done.stderr, done.stderr
    assert "Codex answered" not in done.stdout


@pytest.mark.parametrize("effort", ["xhigh", "max"])
def test_each_effort_above_the_default_reaches_codex_and_the_header(rig: Rig, effort: str) -> None:
    done = _ask(rig, "--effort", effort)
    assert done.returncode == 0, done.stderr
    assert f" -c model_reasoning_effort={effort} " in f" {_logged(rig, 'args=')} "
    assert f"gpt-6.2-sol at {effort} effort." in _answers(rig)[0].read_text(encoding = "utf-8")


def test_events_that_cannot_be_read_fail_the_run(rig: Rig) -> None:
    done = _ask(rig, env = _stand_ins(rig, node = "exit 1\n"))
    assert done.returncode == 1 and "with 1 errors" in done.stderr, done.stderr
    assert "WARNING" in done.stdout and "unread" in done.stdout


@pytest.mark.parametrize("mode, warns", [("noevents", ""), ("garbled", "unreadable"), ("shapeless", "unreadable")])
def test_events_that_vouch_for_nothing_fail_the_run(rig: Rig, mode: str, warns: str) -> None:
    done = _ask(rig, mode = mode)
    assert done.returncode == 1 and "with 1 errors" in done.stderr, done.stderr
    assert warns in done.stdout


def test_an_archive_that_cannot_be_written_fails_the_run_and_prints_the_answer(rig: Rig) -> None:
    rig.archive.write_text("a file where the archive folder should be\n", encoding = "utf-8")
    done = _ask(rig)
    assert done.returncode == 1 and "could not be made" in done.stderr, done.stderr
    assert "could not be archived" in done.stdout and "No real problems." in done.stdout
    assert not _left(rig)


def test_a_frame_that_cannot_be_kept_beside_the_answer_fails_the_run(rig: Rig) -> None:
    broken = _stand_ins(rig, cp = 'case "${@: -1}" in *.frame.md) exit 1 ;; esac\nexec cp "$@"\n')
    done   = _ask(rig, env = broken)
    assert done.returncode == 1 and "could not be written beside" in done.stderr, done.stderr
    assert "No real problems." in done.stdout and not _left(rig)
    assert _answers(rig) == [], "no answer stays behind to claim a verdict its archive could not keep"


def test_new_input_is_counted_turn_by_turn(rig: Rig) -> None:
    assert _ask(rig, mode = "turns").returncode == 0
    text = _answers(rig)[0].read_text(encoding = "utf-8")
    assert "**Tokens.** 60 new input, 140 cached input read again, 30 output." in text, text

# ======================================================================================================================
# files mode
# ======================================================================================================================

def test_files_mode_reads_a_plain_copy_of_the_files_with_no_git(rig: Rig) -> None:
    bundle = rig.tmp / "bundle"
    (bundle / "patches").mkdir(parents = True)
    (bundle / "patches" / "1-change.patch").write_text("diff --git a/x b/x\n", encoding = "utf-8")
    done = _run(rig, "--files", bundle.as_posix(), "--brief", rig.brief.as_posix())
    assert done.returncode == 0, done.stderr
    ran_in = Path(_logged(rig, "pwd="))
    assert ran_in != bundle and not ran_in.exists()
    assert _logged(rig, "files=") == "./patches ./patches/1-change.patch ", "the copy alone, no throwaway repo"
    assert _logged(rig, "gitdir=") == "none", "no git command works in it"
    assert "the files of bundle" in rig.frame.read_text(encoding = "utf-8")


def _bundle(rig: Rig, ignore: str) -> Path:
    """
    A folder of files for files mode, a patch and a private note, with the one .gitignore line given.
    """
    bundle = rig.tmp / "bundle"
    (bundle / "patches").mkdir(parents = True)
    (bundle / "patches" / "1-change.patch").write_text("diff --git a/x b/x\n", encoding = "utf-8")
    (bundle / "private-notes.txt").write_text("not for the review\n", encoding = "utf-8")
    (bundle / ".gitignore").write_text(f"{ignore}\n", encoding = "utf-8")
    return bundle


def test_files_mode_refuses_a_file_its_own_ignore_rules_exclude(rig: Rig) -> None:
    """
    The owner's word of 2026-12-10 (D-121), the refusal the throwaway repo's git status held before. The rules are read
    from a repo of the tool's own in its scratch folder, never in Codex's folder.
    """
    done = _run(rig, "--files", _bundle(rig, "private-notes.txt").as_posix(), "--brief", rig.brief.as_posix())
    assert done.returncode == 2 and "private-notes.txt in" in done.stderr, done.stderr
    assert "its ignore rules exclude" in done.stderr and not rig.log.exists() and not _left(rig)


def test_files_mode_reads_a_bundle_whose_ignore_rules_exclude_nothing_in_it(rig: Rig) -> None:
    done = _run(rig, "--files", _bundle(rig, "*.log").as_posix(), "--brief", rig.brief.as_posix())
    assert done.returncode == 0, done.stderr
    files = _logged(rig, "files=")
    assert files == "./.gitignore ./patches ./patches/1-change.patch ./private-notes.txt ", files
    assert _logged(rig, "gitdir=") == "none", "the ignore rules' repo is gone before Codex starts"


@pytest.mark.parametrize(
    ("program", "body"),
    [
        ("find", 'case " $* " in *" -print0 "*) exit 1 ;; esac\nexec find "$@"\n'),
        ("find", 'case " $* " in *" -iname .git "*) exit 1 ;; esac\nexec find "$@"\n'),
        ("grep", 'case " $* " in *" -r "*) exit 2 ;; esac\nexec grep "$@"\n'),
    ],
)
def test_a_walk_of_the_files_that_fails_is_refused(rig: Rig, program: str, body: str) -> None:
    """
    The owner's word of 2026-12-10 (D-121). The walk for a secret's name, the walk for a .git and the search for a
    token's shape each fail closed, so a folder that could not be read whole is never read as holding nothing.
    """
    bundle = _bundle(rig, "*.log")
    stand  = _stand_ins(rig, **{program: body})
    done   = _run(rig, "--files", bundle.as_posix(), "--brief", rig.brief.as_posix(), env = stand)
    assert done.returncode == 2 and ("walked whole" in done.stderr or "searched whole" in done.stderr), done.stderr
    assert not rig.log.exists() and not _left(rig)


def test_files_mode_refuses_a_git_folder_in_any_case(rig: Rig) -> None:
    """
    The owner's word of 2026-12-11 (D-121). Windows and git on it read .GIT as .git, so the copy's walk refuses one.
    """
    bundle = _bundle(rig, "*.log")
    (bundle / "patches" / ".GIT").mkdir()
    (bundle / "patches" / ".GIT" / "HEAD").write_text("ref: refs/heads/main\n", encoding = "utf-8")
    done = _run(rig, "--files", bundle.as_posix(), "--brief", rig.brief.as_posix())
    assert done.returncode == 2 and "patches/.GIT in" in done.stderr and "a repo inside it" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


def test_a_git_folder_in_any_case_in_codexs_folder_is_refused(rig: Rig) -> None:
    body = (
        'tar "$@" || exit\nwhile [ $# -gt 0 ]; do [ "$1" = -C ] && dir="$2"; shift; done\n'
        'mkdir -p "$dir/sub/.GIT" && printf "ref: refs/heads/main\\n" > "$dir/sub/.GIT/HEAD"\n'
    )
    done = _ask(rig, env = _stand_ins(rig, tar = body))
    assert done.returncode == 2 and "sub/.GIT is a .git in Codex's folder" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


@pytest.mark.parametrize(
    ("said", "status"),
    [
        ("fatal: detected dubious ownership in repository at '/x/not a git repository'", 128),
        ("fatal: not a git repository (or any of the parent directories): .git", 1),
    ],
)
def test_the_repo_check_passes_git_s_exact_words_at_its_own_status_alone(rig: Rig, said: str, status: int) -> None:
    """
    The owner's word of 2026-12-11 (D-121). Words that merely hold "not a git repository", or git's own words at
    another status, refuse the run.
    """
    body = f'case " $* " in *" rev-parse --git-dir "*) echo "{said}" >&2; exit {status} ;; esac\nexec git "$@"\n'
    done = _ask(rig, env = _stand_ins(rig, git = body))
    assert done.returncode == 2 and "git could not say whether a repo is found" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


def test_a_secret_walk_whose_listing_ends_in_a_fragment_is_refused(rig: Rig) -> None:
    """
    The owner's word of 2026-12-11 (D-121). The walk's listing is read again through to its end, so a last entry with
    no NUL, which the loop would drop unread, refuses rather than reads as clean.
    """
    fragment = 'printf "%s/notes.txt\\0%s/id_rsa" "$1" "$1"; exit 0'
    body     = f'case " $* " in *" -print0 "*) {fragment} ;; esac\nexec find "$@"\n'
    bundle   = _bundle(rig, "*.log")
    stand    = _stand_ins(rig, find = body)
    done     = _run(rig, "--files", bundle.as_posix(), "--brief", rig.brief.as_posix(), env = stand)
    assert done.returncode == 2 and "could not be walked whole" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


def test_a_brief_that_cannot_be_searched_is_refused(rig: Rig) -> None:
    done = _ask(rig, env = _stand_ins(rig, grep = 'case " $* " in *"brief.md "*) exit 2 ;; esac\nexec grep "$@"\n'))
    assert done.returncode == 2 and "could not be searched whole" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


def test_files_given_through_a_link_to_a_store_are_refused(rig: Rig) -> None:
    """
    The owner's word of 2026-12-11 (D-121). The folder is judged at its real path, so a link with a plain name that
    leads to a store is refused, and its files are never copied.
    """
    store = rig.tmp / ".ssh"
    store.mkdir()
    (store / "notes.md").write_text("a store's file\n", encoding = "utf-8")
    link = rig.tmp / "bundle-link"
    try:
        link.symlink_to(store, target_is_directory = True)
    except OSError:
        pytest.skip("this machine cannot make a symbolic link")
    done = _run(rig, "--files", link.as_posix(), "--brief", rig.brief.as_posix())
    assert done.returncode == 2 and "at its real path" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


def test_a_brief_reached_through_a_linked_folder_into_a_store_is_refused(rig: Rig) -> None:
    store = rig.tmp / ".ssh"
    store.mkdir()
    (store / "brief.md").write_text("Is there a real problem?\n", encoding = "utf-8")
    link = rig.tmp / "notes"
    try:
        link.symlink_to(store, target_is_directory = True)
    except OSError:
        pytest.skip("this machine cannot make a symbolic link")
    done = _run(rig, "--repo", rig.repo.as_posix(), "--brief", (link / "brief.md").as_posix())
    assert done.returncode == 2 and "at its real path" in done.stderr, done.stderr
    assert not rig.log.exists()


def test_a_brief_folder_that_cannot_be_resolved_is_refused(rig: Rig) -> None:
    """
    The owner's word of 2026-12-11 (D-121). Each resolution of the brief's folder answers for itself, so one that
    fails refuses, here a folder that is not there, rather than leaving a bare name to judge and read the brief on.
    """
    body = 'case " $* " in *"brief.md "*) echo /no-such-folder-of-kdf; exit 0 ;; esac\nexec dirname "$@"\n'
    done = _ask(rig, env = _stand_ins(rig, dirname = body))
    assert done.returncode == 2 and "could not be resolved" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


def test_a_brief_named_through_a_link_and_dot_dot_is_judged_where_it_is_read(rig: Rig) -> None:
    """
    The owner's word of 2026-12-11 (D-121). The brief's folder resolves physically, so link/.. is taken where the link
    leads, as the copy takes it, and a brief in a store reached that way is refused.
    """
    store = rig.tmp / ".ssh"
    (store / "inner").mkdir(parents = True)
    (store / "brief.md").write_text("Is there a real problem?\n", encoding = "utf-8")
    link = rig.tmp / "notes"
    try:
        link.symlink_to(store / "inner", target_is_directory = True)
    except OSError:
        pytest.skip("this machine cannot make a symbolic link")
    done = _run(rig, "--repo", rig.repo.as_posix(), "--brief", f"{link.as_posix()}/../brief.md")
    assert done.returncode == 2 and "at its real path" in done.stderr, done.stderr
    assert not rig.log.exists()


def test_files_inside_a_git_folder_are_refused(rig: Rig) -> None:
    """
    The owner's word of 2026-12-11 (D-121). A folder inside a repo's git folder, its logs here, holds git data as plain
    files, so a real path with a part named .git refuses before anything is copied.
    """
    logs = rig.repo / ".git" / "logs"
    assert logs.is_dir(), "the rig's commits keep logs"
    done = _run(rig, "--files", logs.as_posix(), "--brief", rig.brief.as_posix())
    assert done.returncode == 2 and "inside a git folder" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


def test_files_inside_a_git_folder_named_in_any_case_are_refused(rig: Rig) -> None:
    bundle = rig.tmp / "work" / ".GIT" / "bundle"
    bundle.mkdir(parents = True)
    (bundle / "notes.md").write_text("a note\n", encoding = "utf-8")
    done = _run(rig, "--files", bundle.as_posix(), "--brief", rig.brief.as_posix())
    assert done.returncode == 2 and "inside a git folder" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


@pytest.mark.parametrize("name, text, says", [
    (".env.kdf", "X=1\n", "named like a secret file"),
    ("patches/.ENV.KDF", "X=1\n", "named like a secret file"),
    ("keys/deploy.pem", "x\n", "named like a secret file"),
    ("keys/notes.txt", "x\n", "named like a secret file"),
    ("certs/client.PFX", "x\n", "named like a secret file"),
    ("ssh/id_ed25519", "x\n", "named like a secret file"),
    ("infra/terraform.tfstate", "{}\n", "named like a secret file"),
    ("notes.md", "gh" + "p_" + "A" * 36 + "\n", "token's shape"),
    (".git/HEAD", "ref: refs/heads/main\n", "is a repo"),
    ("other/.git/HEAD", "ref: refs/heads/main\n", "is a repo inside it"),
])
def test_files_mode_refuses_a_secret_a_token_or_a_repo(rig: Rig, name: str, text: str, says: str) -> None:
    bundle = rig.tmp / "bundle"
    (bundle / name).parent.mkdir(parents = True, exist_ok = True)
    (bundle / name).write_text(text, encoding = "utf-8")
    done = _run(rig, "--files", bundle.as_posix(), "--brief", rig.brief.as_posix())
    assert done.returncode == 2 and says in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


def test_files_mode_refuses_a_secret_name_before_it_copies_anything(rig: Rig) -> None:
    bundle = rig.tmp / "bundle"
    (bundle / "keys").mkdir(parents = True)
    (bundle / "keys" / "deploy.txt").write_text("x\n", encoding = "utf-8")
    log     = rig.tmp / "cp.log"
    watched = _stand_ins(rig, cp = f'printf "%s\\n" "$*" >> "{log.as_posix()}"\nexec cp "$@"\n')
    done    = _run(rig, "--files", bundle.as_posix(), "--brief", rig.brief.as_posix(), env = watched)
    assert done.returncode == 2 and "keys/deploy.txt in" in done.stderr, done.stderr
    assert "-R" not in log.read_text(encoding = "utf-8").split(), "the brief was copied, the folder never was"


@pytest.mark.parametrize("inside", [".codex/auth.json", "home/.ssh/config", "AppData/Roaming/GitHub CLI/hosts.yml"])
def test_files_mode_refuses_a_credential_store_inside_the_folder(rig: Rig, inside: str) -> None:
    """
    A store's folder anywhere below the folder handed over refuses it, whatever the file inside is named, its contents
    harmless and outside the token shapes, so the name alone refuses it (D-096).
    """
    bundle = rig.tmp / "bundle"
    target = bundle / inside
    target.parent.mkdir(parents = True)
    target.write_text("{}\n", encoding = "utf-8")
    done = _run(rig, "--files", bundle.as_posix(), "--brief", rig.brief.as_posix())
    assert done.returncode == 2 and f"{inside} in" in done.stderr and "secret file" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


def test_files_mode_refuses_a_folder_whose_own_name_is_a_store(rig: Rig) -> None:
    """
    A folder handed over whole that is itself a store, a .ssh, is refused by its own name, where the check of the files
    below it alone once read notes.txt and let it through (D-096).
    """
    bundle = rig.tmp / ".ssh"
    bundle.mkdir()
    (bundle / "notes.txt").write_text("harmless\n", encoding = "utf-8")
    done = _run(rig, "--files", bundle.as_posix(), "--brief", rig.brief.as_posix())
    assert done.returncode == 2 and "named like a secret file or a store" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


def test_files_mode_checks_the_copy_so_a_file_that_lands_during_it_is_caught(rig: Rig) -> None:
    bundle = rig.tmp / "bundle"
    bundle.mkdir()
    (bundle / "1-change.patch").write_text("diff --git a/x b/x\n", encoding = "utf-8")
    # a cp that drops a secret file into the copy as it finishes, after any check of the source
    landing = _stand_ins(rig, cp = 'cp "$@" || exit\n[ ! -d "${@: -1}" ] || printf "X=1\\n" > "${@: -1}/.env.kdf"\n')
    done    = _run(rig, "--files", bundle.as_posix(), "--brief", rig.brief.as_posix(), env = landing)
    assert done.returncode == 2 and ".env.kdf in" in done.stderr and "secret file" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


def test_files_mode_refuses_a_symbolic_link(rig: Rig) -> None:
    bundle = rig.tmp / "bundle"
    bundle.mkdir()
    try:
        (bundle / "notes.md").symlink_to(rig.settled)
    except OSError:
        pytest.skip("this machine cannot make a symbolic link")
    done = _run(rig, "--files", bundle.as_posix(), "--brief", rig.brief.as_posix())
    assert done.returncode == 2 and "notes.md in" in done.stderr and "symbolic link" in done.stderr, done.stderr
    assert not rig.log.exists() and not _left(rig)


def test_help_is_the_tools_own_header() -> None:
    done = subprocess.run([str(BASH), str(TOOL), "--help"], capture_output = True, text = True)
    assert done.returncode == 0 and done.stdout.startswith("kdf-ask-codex.sh, ask Codex")

# ======================================================================================================================
# the workspace, the folder holding the main clone of the tool's checkout
# ======================================================================================================================

def _checkouts(tmp_path: Path) -> tuple[Path, dict[str, Path]]:
    """
    A workspace whose path holds a space, a main clone in it with the tool committed at tools/claude-code/, a worktree
    of that clone under the workspace's temp/ and one outside the workspace, each the tool's path in it by its place.
    """
    workspace = tmp_path / "work space"
    main      = workspace / "kriegerdataforge-cicd"
    (main / "tools" / "claude-code").mkdir(parents = True)
    shutil.copy2(TOOL, main / "tools" / "claude-code" / TOOL.name)
    _git(main, "init", "-q", "-b", "main")
    _git(main, "config", "user.email", "dev@example.com")
    _git(main, "config", "user.name", "Dev")
    _git(main, "config", "core.autocrlf", "false")
    _git(main, "add", "-A")
    _git(main, "commit", "-q", "-m", "the tool")
    places = {"main": main, "temp": workspace / "temp" / "wt tool", "elsewhere": tmp_path / "elsewhere" / "wt-tool"}
    for place in ("temp", "elsewhere"):
        _git(main, "worktree", "add", "-q", "--detach", str(places[place]))
    return workspace, {place: path / "tools" / "claude-code" / TOOL.name for place, path in places.items()}


def _settled_in(workspace: Path) -> None:
    settled = workspace / "kriegerdataforge-context-old" / "context" / "SETTLED.md"
    settled.parent.mkdir(parents = True)
    settled.write_text("Settled in the workspace.\n", encoding = "utf-8")


def _answered_in(archive: Path) -> list[Path]:
    return sorted(path for path in archive.glob("*.md") if not path.name.endswith(".frame.md"))


@pytest.mark.parametrize("place", ["main", "temp", "elsewhere"])
def test_a_run_from_any_checkout_archives_and_reads_the_settled_decisions_in_the_workspace(
    rig: Rig,
    tmp_path: Path,
    place: str,
) -> None:
    # a session runs the tool from a worktree under temp when it needs a newer one than the main clone holds, and the
    # three folders above such a copy are temp, which once took the archive into temp and the settled decisions away,
    # and the repo asked about lies outside the workspace, so a workspace found from --repo fails here too
    workspace, tools = _checkouts(tmp_path)
    _settled_in(workspace)
    done = _ask(rig, tool = tools[place], env = {"KDF_CODEX_ARCHIVE": None, "KDF_SETTLED": None})
    assert done.returncode == 0, done.stderr
    answer, = _answered_in(workspace / "codex-archive")
    assert "**Settled decisions in the frame.** yes." in answer.read_text(encoding = "utf-8")
    assert "Settled in the workspace." in rig.frame.read_text(encoding = "utf-8")
    assert not (workspace / "temp" / "codex-archive").exists(), "never the archive of the worktree's parent"
    assert not (tmp_path / "elsewhere" / "codex-archive").exists(), "never the archive of the worktree's parent"


def test_a_copy_outside_every_repo_keeps_the_folder_three_above_it(rig: Rig, tmp_path: Path) -> None:
    # git names no main clone for a copy outside every repo, so the folder three above the script stands, as before,
    # and git's own complaint stays off the screen
    workspace = tmp_path / "loose copy"
    tool      = workspace / "copy" / "tools" / "claude-code" / TOOL.name
    tool.parent.mkdir(parents = True)
    shutil.copy2(TOOL, tool)
    _settled_in(workspace)
    done = _ask(rig, tool = tool, env = {"KDF_CODEX_ARCHIVE": None, "KDF_SETTLED": None})
    assert done.returncode == 0, done.stderr
    assert "not a git repository" not in done.stderr, done.stderr
    answer, = _answered_in(workspace / "codex-archive")
    assert "**Settled decisions in the frame.** yes." in answer.read_text(encoding = "utf-8")

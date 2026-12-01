# Feature. The review process reviewed whole

_Last updated: 2026-11-30 (ADR D-116, kit v1.30.0, VERSION 0.15.0) · Status: live_

## 1. Overview

The KDF Code Review Process (`kit/common/docs/agent/CODE_REVIEW_PROCESS.md`) was read whole after six releases of
retrospective changes, and this release carries what the owner approved of that reading (ADR **D-116**, see
[`../CHANGELOG_AND_DECISION_LOG.md`](../CHANGELOG_AND_DECISION_LOG.md)). The kit's pages gained a break for every rule
no mutation row proves, a pass over the sentences that say what the code does, a third party's claim probed or read at
its source, a gate's clones fetched first, both mutation runners in words, and each change judged by its own kind. The
tools in `tools/claude-code/` gained the checks this page describes. The kit reaches every synced repo by the
Distribute, and the tools reach a machine when its clone of this repo is brought forward, between pins.

## 2. A reviewer is one session of one model

A read scores one model, so the launcher starts a Claude reviewer with Claude Code's subagent tool denied, and since a
reviewer uses no connector, the tools that read a connected server's resources too. The names sit in one array and
the flag takes every name after it, so the prompt comes before it (`tools/claude-code/kdf-review.sh:653-654`).

After every run the launcher reads the tool list of the stream's first `init` event against `kdf-review-tools.txt`, the
built in tools a launched reviewer is offered, one name a line (`tools/claude-code/kdf-review.sh:348`). It warns of a
denied tool that was offered, a built in tool the list lacks, a call of a denied tool in the log, or no list it can
read, and it never blocks. The usage file beside the report keeps the built in names with a count of MCP tools and of
connected servers, never a server's or a tool's name (`tools/claude-code/kdf-review.sh:308`). A run a signal stops
reads the list too before it exits (`tools/claude-code/kdf-review.sh:667-670`).

The roles page and the brief template's role paragraph say the same for a reviewer started by hand.

## 3. The launcher checks its guard before a review opens

- **The repo's own settings.** The launcher reads the repo's `.claude/settings.json` and `.claude/settings.local.json`
  for one diagnostic (`tools/claude-code/kdf-review.sh:558`). Each invocation of the guard, `node` then a quoted path
  that ends in `kdf-guard.js`, must name a regular file on this machine, and every invocation in a command is read. A
  file it cannot parse, or a guard path that is no file, stops the review with exit 5, naming the settings file and
  none of its contents. A path behind a variable or a home, unquoted, in Git Bash's drive form, or spelled as or
  resolved by Node to a network share is a warning before any lookup, and so is a name of the guard the launcher
  cannot read as an invocation, beside one it can too.
- **The canaries.** Three calls built by node in the reviewer's launch environment, the repo its project and the
  owner's self edit switch removed, go to the installed guard (`tools/claude-code/kdf-review.sh:626`). It must refuse
  `git add .` as the reviewer and a force push as the owner, and allow the reviewer's `git status --short`
  (`tools/claude-code/kdf-review.sh:644-646`). An exit of 0 that asks the owner or denies is no allow, so a guard that
  refuses everything, allows everything or asks about a plain read is caught before the review opens.
- **The collect's error.** A cloud branch that cannot be fetched prints git's own error with every URL in it removed
  up to the next whitespace, whatever its scheme, case or quotes, since a URL's user part or query can hold a token
  (`tools/claude-code/kdf-review.sh:460-463`).

## 4. Each change judged by its own kind

`kdf-retro.js` reads a verdict through its bold or underscore marks and by its whole first word, so `Agreedish` or
`Agreed2` is never a verdict, and places a question the owner acted on (`tools/claude-code/kdf-retro.js:127`). A
severity is read the same way, so `P2` is unknown (`tools/claude-code/kdf-retro.js:139`). It prints the escape rows by
severity with an unknown bucket (`tools/claude-code/kdf-retro.js:201`) and lists every verdict it cannot place by its
id (`tools/claude-code/kdf-retro.js:459`). An older answer key reads as it always did, a verdict the tool cannot place
listed rather than hidden.

## 5. The cite warnings for Python

`kdf-brief.js cites` lists every `file:line` cite of the living docs beside the lines it names, and flags a missing
file, line zero, a line past the end, a backwards range and an ambiguous basename. A span into a Python file is now
read against the file's syntax too (`tools/claude-code/kdf-brief.js:425`), and what it finds is listed apart, after
the hand read lists and before the summary line, so the listing and the exit status stay as they were
(`tools/claude-code/kdf-brief.js:616`).

| A span that | Warns |
| --- | --- |
| Starts at a class or a function and stops short of its end, with no partial mark | Yes |
| Runs past its definition's end, or cuts the next definition | Yes |
| Starts on no definition's, decorator's or comment block's line, a span of statements among them | Yes |
| Starts inside a definition's decorators | Yes |
| Cites a definition nested in a function | Yes |
| Holds a whole definition, a method, a block of them, its decorators, or a comment block that runs down to it | No |
| Is a single line | Never read as a span |

The rules are in `tools/claude-code/kdf-brief.js:384`. A comment is a line Python's own tokenizer reads as one, so a
line inside a string is none, a comment block heads a definition at that definition's own indentation, and a
decorator starts at its `@` however many lines it takes. A span that starts inside a definition's decorators warns
too. A cite that stops short on purpose carries the word `(partial)` right after its closing backtick, outside the
span, a line the paragraph wraps between them included, which the reader sees when the cite is found
(`tools/claude-code/kdf-brief.js:543`). The mark answers for the definition the span starts at, so it never hides a
flag or a cut through another definition. A method is a class's own and never nested.

The syntax is read by a small program on Python's `ast` module (`tools/claude-code/kdf-brief.js:303`), given every
cited file's text at the pin on its input. The interpreter is the one `KDF_BRIEF_PYTHON` names, a path in it read
from the folder the check runs from, else this clone's
`.venv`, never one found on the `PATH`, since the guard keeps a session from running a bare `python`, and it must be
Python 3.8 or later
(`tools/claude-code/kdf-brief.js:355`). A file none of them can read, one Python cannot parse, one whose lone carriage
return Python would number otherwise than the listing, and one whose reply breaks the record's form are listed as
files whose span analysis was unavailable, and any failure in the analysis leaves the listing's own exit. The warnings
stay a list to read until fixtures show one reliable enough to block.

## 6. The pre-flight reads every pipe whole

Under `pipefail`, a `grep -q` that stops at its first match leaves its writer on a closed pipe, which fails the check
whatever matched. Every grep that tests a pipe for a match in `kdf-preflight.sh` and the launcher now reads the pipe
whole and throws its output away (`tools/claude-code/kdf-review.sh:658`), so a large Makefile whose targets come
first still finds them.

## 7. Security

- The launcher prints no setting's contents and runs no command of it, and looks up no path whose spelling, or Node's
  resolution of it, names a network share. A link on the machine that leads to one is followed, as the hook itself
  would follow it once the reviewer starts.
- The span reader runs its interpreter from node's own folder with `-I`, `-S` and `-B`, which keep the working folder,
  the environment's Python settings and the user's packages off its path, load no site module, so no startup hook
  runs, and write no bytecode. The program needs nothing beyond Python's own library. It reads the files at the pin
  from git's objects, and a reply it cannot trust leaves the file unavailable.
- The tool list check keeps every MCP server's and tool's name out of the usage file, which sits in the reviewed repo.

## 8. Tests

`scripts/tests/test_claude_code_tools.py` holds them.

- The deny and its arguments, each read apart (`scripts/tests/test_claude_code_tools.py:2807`), the tool list
  warnings (`scripts/tests/test_claude_code_tools.py:2883`, `scripts/tests/test_claude_code_tools.py:2908`).
- The settings diagnostic (`scripts/tests/test_claude_code_tools.py:2690`,
  `scripts/tests/test_claude_code_tools.py:2740`), the canaries and a guard that asks
  (`scripts/tests/test_claude_code_tools.py:2617`, `scripts/tests/test_claude_code_tools.py:2640`), and the collect's
  error (`scripts/tests/test_claude_code_tools.py:2958`).
- The retro tool's verdicts and severities (`scripts/tests/test_claude_code_tools.py:4422`,
  `scripts/tests/test_claude_code_tools.py:4462`).
- The cite warnings, each case of the table above (`scripts/tests/test_claude_code_tools.py:4141`), the listing and
  exit status unchanged with no interpreter, a clean doc and a flagged one
  (`scripts/tests/test_claude_code_tools.py:4201`), an interpreter named by a relative path
  (`scripts/tests/test_claude_code_tools.py:4221`), no interpreter found on the `PATH` ever run
  (`scripts/tests/test_claude_code_tools.py:4234`), and a partial mark that never hides a range flag
  (`scripts/tests/test_claude_code_tools.py:4259`).
- The members test, which pins each change's key sentence in the kit and runs the cite check itself over the kit's
  pages so none cites a file a synced repo may lack (`scripts/tests/test_claude_code_tools.py:1989`).

`scripts/tests/test_kdf_preflight.py:1596` holds the large Makefile.

## 9. Consumers

The tools run on the owner's machines from each machine's clone of this repo and are not synced. The kit's pages and
templates reach every synced repo by the Distribute. No workflow, input, output or secret changed, and the guard,
`install.sh` and the settings did not change.

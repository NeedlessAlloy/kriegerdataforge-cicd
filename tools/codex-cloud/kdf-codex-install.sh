#!/usr/bin/env bash
# kdf-codex-install.sh, the Install script of a Codex cloud environment that reviews a KDF Python repo, the KDF Code
# Review Process section 11, cicd ADR D-048. The owner sets `repo` below to the reviewed repo's folder name and pastes
# the file whole into the environment's Install script field.
#
# It needs no token and no secret. A development package installed from one of the owner's private repos, a line
# `name @ git+https://github.com/NeedlessAlloy/...` in requirements-dev.in, is left out, since only the style lane uses
# one, kdf-fmt, and a review read does not run it. A repo whose runtime lockfile names a private package, a backend
# that installs kdf-sdk, stops here, since its install would need a token and this script never holds one.
#
# Python. The image's python3.14 when it has one, otherwise uv installs 3.14 under the workspace, which the published
# environment keeps. A .venv that runs is kept, one whose interpreter is gone is made again.
#
# KDF_CODEX_WORKSPACE moves the workspace for the tests alone, Codex's is /workspace.
#
# Exit codes. 0 installed, and pip check passed. 1 a private runtime package, no requirements file, a requirements file
# that includes another or names the owner's name before the rename, or an install that failed.
set -euo pipefail

repo=kriegerdataforge-sdk

say() { printf 'kdf-codex-install: %s\n' "$*" >&2; }

workspace="${KDF_CODEX_WORKSPACE:-/workspace}"
private='@ git+https://github.com/NeedlessAlloy/'
# the owner's name before the account's rename of 2026-11-26 after a slash or a colon, any host or port, no place to
# fetch from, refused in either file in any case
old_owner='[:/][Nn][Ee][Ee][Dd][Ll][Ee][Ss][Ss]2[Ss][Aa][Yy]/'
# an option that brings in another file, anywhere on its line, which pip would read and these checks would not
include='(^|[[:space:]])(-r|-c|--requirement|--constraint)'

cd "$workspace/$repo"
for file in requirements.txt requirements-dev.in; do
	[ -f "$file" ] || { say "no $file in $repo, so this script cannot install it"; exit 1; }
done
# the two files' text with each comment gone, a # at the start of a line or after whitespace, so a note stops nothing.
# A failed sed stops the script under set -e, and bash matches the text itself, so no failure reads as no match. The
# checks read lines as written, a guard against a stale pin and not pip's parser
text="$(sed -E 's/(^|[[:space:]])#.*$//' requirements.txt requirements-dev.in)"
if [[ "$text" =~ $include ]]; then
	say "a requirements file includes another, which this script does not read, so it stops"
	exit 1
fi
if [[ "$text" =~ $old_owner ]]; then
	say "a requirements file names Needless2Say, the owner's name before the rename, which is no place to fetch from"
	exit 1
fi
if grep -qF "$private" requirements.txt; then
	say "requirements.txt installs a private package, which needs a token. Section 11 covers only a repo without one"
	exit 1
fi

export UV_PYTHON_INSTALL_DIR="$workspace/.local/share/uv/python"
command -v python3.14 >/dev/null || uv python install 3.14
python="$(command -v python3.14 || uv python find 3.14)"
.venv/bin/python -c '' 2>/dev/null || "$python" -m venv --clear .venv

.venv/bin/python -m pip install -r requirements.txt
grep -vF "$private" requirements-dev.in | .venv/bin/python -m pip install -r /dev/stdin
.venv/bin/python -m pip install -e . --no-deps
.venv/bin/python -m pip check
say "installed $repo without its private development packages"

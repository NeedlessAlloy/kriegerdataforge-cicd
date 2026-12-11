#!/usr/bin/env bash
# kdf-ask-codex.sh, ask Codex for a read only review or a second opinion, the one way every session does (D-052).
#
#   bash kdf-ask-codex.sh --repo <root> --brief <file> [--at <commit>] [--base <commit>]
#   bash kdf-ask-codex.sh --files <folder> --brief <file>
#   either takes [--kind review|plan|decision|rules] [--effort high|xhigh|max] [--model <model>] [--no-settled]
#   [--dry-run]
#   and [--fix] [--security] [--also <n>]..., the questions the session declares on top of its kind's five (D-056),
#   any of 1 to 19, of which 15 to 19 are on trial and asked only this way (D-070, D-094)
#
# --kind says what the brief asks for, and only the frame's closing instruction changes with it (D-053). review, the
# default, asks for real problems in the change. plan asks Codex to judge a plan in the brief against the code it reads,
# what is wrong, missing or riskier than the plan says and what to do instead. decision asks Codex to choose among the
# options in the brief as if the choice were its own, its pick first, then why, then the strongest case against it.
#
# Codex's folder is plain files with no git in it (D-121). Codex's read only sandbox limits what it writes and not
# what it reads, so a folder with a .git, or under a repo, would let a git command there read the repo's whole history
# outside the folder. The folder is a fresh one in the tool's own scratch folder, and the tool refuses to start when
# any .git, in any case, is in it or when git finds a repo from it at all, its own or one above it. Only git's own
# words that it found no repo, whole and at its status 128, pass, and every walk of the folder refuses when it cannot
# read the folder whole. A folder given with --files and the brief's folder are judged at their real paths too,
# resolved physically, each resolution refusing when it fails, the brief read from its checked real path, and a
# --files folder whose real path has a part named .git, in any case, refuses.
#
# Repo mode reads <commit> of <root>, HEAD when --at is not given, as a plain export, git archive of the commit unpacked
# into the folder, so the folder holds the commit's tracked files alone, a secret file that git ignores never among
# them, and no repo hook runs. Every git call for the commit runs from the repo's top level with --no-replace-objects.
# A commit that tracks a symbolic link is refused, since a link can lead out of the folder. --base names the branch or
# commit a change is measured from, and the tool writes the change, git diff from their merge base to the commit,
# what git diff <base>...HEAD shows, into the folder as .kdf-ask-codex-change.diff before Codex starts, so a main that
# moved on is not read as part of it and Codex needs no git to read it. A commit that tracks a file of that name is
# refused, and so is one where git check-attr --all lists export-ignore or export-subst set, or filter at any value, on
# any file, each of which git archive would act on. The folder's entries are then held to git ls-tree -r of the
# commit, any difference refusing the run, and the change is written after, as a new file. Files mode copies a folder
# of files, patches from several repos for one, into the folder, and checks the copy. It refuses a folder that is a
# repo or holds one, a symbolic link, a file named like a secret file in any case (.env*, *.pem, *.key, *.p12, *.pfx,
# *.tfvars, *.tfstate*, an ssh key, .git-credentials, .netrc, anything under keys/), a name judged before anything is
# copied, a file that holds a token's shape, and a file the folder's own ignore rules exclude, read by git from a repo
# in the scratch folder that is removed before Codex starts. The brief's name is judged before it is read, and then it
# is read once, into a copy, which is held to the same checks and framed. Every GIT_ variable is dropped first, so
# none points the tool or Codex elsewhere.
#
# The brief holds the session's question alone, and the tool sets it in the standard frame. Read only, files in this
# folder alone, PowerShell for commands since Git Bash cannot start in Codex's sandbox, the ecosystem's writing
# conventions, the owner's settled decisions from the context repo's context/SETTLED.md when that clone sits in the
# workspace (--no-settled leaves them out), and real problems only. The frame reaches Codex on stdin. Codex runs with
# the flags verified on 2026-10-05, the user's config, MCP servers, plugins, apps, web search, memories and other
# agents off, a read only sandbox, and nothing kept after the run, and with --skip-git-repo-check, since its folder is
# in no git repo and Codex's exec quits in such a folder without it, a flag that gates that one exit alone (D-121).
#
# Before it runs it refuses a session in the reviewer role (KDF_ROLE=reviewer), a missing or empty brief, a commit the
# repo does not have, and a folder with a .git in it or that git finds a repo from. After it runs it fails when the
# folder changed, any file, folder or link added, removed or altered against the folder's listing and each file's
# sha256 taken before Codex started, when Codex failed or wrote no answer, and when its JSON
# events hold no completed turn or a line that is no event. It warns when the events show Codex doing anything but
# running commands, reasoning, keeping a plan and answering. The answer, the frame and the events go to the archive,
# $KDF_CODEX_ARCHIVE or codex-archive in the workspace, kept outside every repo and outside temp, so a session
# removing temp files never takes it (D-069), each run under a name of its own. The workspace is the folder holding the
# main clone of the checkout this script sits in, which git names from a worktree too, so a run from a worktree under
# temp or anywhere else archives and reads the settled decisions where the main clone's run does. An ordinary clone
# with its own .git folder is assumed, and a copy outside every repo takes the folder three above itself. The answer's
# header holds the verdict, passed or why the run failed, settled before the archive is written, so a failed run's
# answer never passes for a review, then the kind, what was read, the model, the time, and the tokens with the cached
# input Codex read again apart from the new. --dry-run prints the frame and runs nothing.
#
# Exit 0 when Codex answered and changed nothing, 1 when it failed, changed its folder or wrote no answer, or the
# archive could not be written, 2 on a refusal before it ran. KDF_CODEX_BIN names the codex binary and KDF_SETTLED the
# settled decisions file, for a test.
set -uo pipefail
export LC_ALL=C
# git finds its repo, its config and its programs through GIT_ variables first, and the tool needs none of them, so
# every one goes and none can point the tool, its cleanup or Codex anywhere else
while IFS= read -r variable; do unset "$variable"; done < <(compgen -e | grep '^GIT_')

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# the workspace holds the main clone that git's common folder names, the same from the clone and from any worktree of
# it, so a worktree under temp never archives into temp or frames without the settled decisions. Where git names none,
# a copy outside every repo, or the folder cannot be reached, the folder three above the script stands
common="$(git -C "$here" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" || common=""
workspace=""
[ -n "$common" ] && workspace="$(cd "$common/../.." 2>/dev/null && pwd)"
[ -n "$workspace" ] || workspace="$(cd "$here/../../.." && pwd)"
codex_bin="${KDF_CODEX_BIN:-codex}"
settled_file="${KDF_SETTLED-$workspace/kriegerdataforge-context-old/context/SETTLED.md}"
archive="${KDF_CODEX_ARCHIVE:-$workspace/codex-archive}"
# a token's shape, GitHub's, a private key's, AWS's and OpenAI's, so nothing sent holds one
token_shapes='gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{22,}|-----BEGIN [A-Z ]*PRIVATE KEY'
token_shapes="$token_shapes|AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_-]{20,}"

die() { local code=$1; shift; printf 'kdf-ask-codex: %s\n' "$*" >&2; exit "$code"; }
say() { printf 'kdf-ask-codex: %s\n' "$*"; }
usage() { awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "${BASH_SOURCE[0]}"; }
# the names of secret files, matched in any case, the guard's names and the usual key and state files
secret_globs=('.env*' '*.pem' '*.key' '*.p12' '*.pfx' '*.tfvars' '*.tfstate*' 'id_rsa*' 'id_dsa*' 'id_ecdsa*'
	'id_ed25519*' '.git-credentials' '.netrc' '_netrc')
# the credential stores the guard closes whole, each a folder a tool keeps its login in or the one file of a folder
# that is, matched as a whole part of the path in any case, so a folder named like one is closed too (D-096)
secret_places=('.ssh' '.codex' '.docker' 'github cli' 'com.vercel.cli' '.config/gh' '.claude/.credentials.json')
# whether a path is named like a secret file or sits under a keys folder or a store, judged from the name alone, no
# file read
secret_name() {
	local path="${1,,}" glob place
	path="${path//\\//}"   # a Windows path's backslashes, so its last part is still its name
	for glob in "${secret_globs[@]}"; do
		# shellcheck disable=SC2254 # the glob is a pattern on purpose
		case "${path##*/}" in $glob) return 0 ;; esac
	done
	case "/$path" in */keys/*) return 0 ;; esac
	for place in "${secret_places[@]}"; do
		case "/$path/" in */"$place"/*) return 0 ;; esac
	done
	return 1
}
# the first file under a folder named like a secret file, as its path below that folder, 0 when one is found, 1 when
# none is, and 2 when the folder could not be walked whole, so a walk that failed never reads as a clean one (D-121)
secret_under() {
	local found count=0 total
	find "$1" -type f -print0 > "$work/walk" || return 2
	while IFS= read -r -d '' found; do
		count=$((count + 1))
		found="${found#"$1"/}"
		if secret_name "$found"; then printf '%s\n' "$found"; return 0; fi
	done < "$work/walk" || return 2
	# the listing read again through to its end, every entry ended by its NUL, so a listing that cannot be reopened or
	# ends in a fragment the loop would drop refuses rather than reads as clean (D-121)
	total="$(tr -cd '\0' < "$work/walk" | wc -c)" || return 2
	[ "$count" -eq "$total" ] || return 2
	[ ! -s "$work/walk" ] || [ "$(tail -c 1 "$work/walk" | od -An -tx1 | tr -d ' \n')" = "00" ] || return 2
	return 1
}

repo="" files="" brief="" at="" base="" kind="review" effort="high" model="gpt-6.2-sol" settled=1 dry=0 fix=0 security=0
also=()
while [ $# -gt 0 ]; do
	case "$1" in
		--repo) repo="${2:-}"; shift 2 || die 2 "--repo needs a value" ;;
		--kind) kind="${2:-}"; shift 2 || die 2 "--kind needs a value" ;;
		--fix) fix=1; shift ;;
		--security) security=1; shift ;;
		--also)
			# each value whole, one number, so an empty, spaced or wildcard value is refused rather than split. The bank
			# holds 1 to 19, so anything past 19 is refused (D-070, D-094)
			case "${2:-}" in
				[1-9]|1[0-9]) also+=("$2") ;;
				*) die 2 "--also takes a question's number, 1 to 19" ;;
			esac
			shift 2 ;;
		--files) files="${2:-}"; shift 2 || die 2 "--files needs a value" ;;
		--brief) brief="${2:-}"; shift 2 || die 2 "--brief needs a value" ;;
		--at) at="${2:-}"; shift 2 || die 2 "--at needs a value" ;;
		--base) base="${2:-}"; shift 2 || die 2 "--base needs a value" ;;
		--effort) effort="${2:-}"; shift 2 || die 2 "--effort needs a value" ;;
		--model) model="${2:-}"; shift 2 || die 2 "--model needs a value" ;;
		--no-settled) settled=0; shift ;;
		--dry-run) dry=1; shift ;;
		-h|--help) usage; exit 0 ;;
		*) die 2 "unknown argument $1" ;;
	esac
done

# ---- 1. what may run at all, and a brief that holds nothing secret
[ "${KDF_ROLE:-}" != reviewer ] || die 2 "a session in the reviewer role never asks Codex, its review is its own"
if [ -n "$repo" ] && [ -n "$files" ] || [ -z "$repo$files" ]; then
	die 2 "give --repo or --files, one of them. See --help."
fi
[ -z "$files" ] || [ -z "$at$base" ] || die 2 "--at and --base go with --repo"
[ -n "$brief" ] || die 2 "--brief is required. See --help."
! secret_name "$brief" || die 2 "the brief $brief is named like a secret file, Codex never reads one"
# and judged again by its real path, every link in its folders resolved, so a linked folder's name never hides a store
# the brief sits in (D-121). The folder resolves physically, cd -P, so a .. after a link is taken where the link leads,
# as cp would take it, and in a step of its own, so a failed resolution refuses rather than leaves a name to judge.
# The brief is then copied from that checked real path alone
brief_dir="$(dirname -- "$brief")" || die 2 "the folder of the brief $brief could not be named"
brief_dir="$(CDPATH='' cd -P -- "$brief_dir" 2>/dev/null && pwd -P)" \
	|| die 2 "the folder of the brief $brief could not be resolved"
brief_name="$(basename -- "$brief")" || die 2 "the brief $brief could not be named"
brief_real="$brief_dir/$brief_name"
! secret_name "$brief_real" || die 2 "the brief $brief is in a store or named like a secret file at its real path"
case "$kind" in review|plan|decision|rules) ;; *) die 2 "--kind is review, plan, decision or rules" ;; esac
# the five questions each kind asks (D-056), and what the session declares on top, so every reader gets the same list.
# A review swaps 3 for 10 on a fix and 6 for 5 on a change to security, and any other kind adds them as extras
case "$kind" in
	plan) asked="1 2 3 6 14" ;;
	decision) asked="1 2 9 13 14" ;;
	rules) asked="3 7 11 12 13" ;;
	review) asked="2 $([ "$fix" -eq 1 ] && echo 10 || echo 3) 4 $([ "$security" -eq 1 ] && echo 5 || echo 6) 9" ;;
esac
if [ "$kind" != review ]; then
	[ "$fix" -eq 0 ] || also+=(10)
	[ "$security" -eq 0 ] || also+=(5)
fi
for number in ${also[@]+"${also[@]}"}; do
	case " $asked " in *" $number "*) ;; *) asked="$asked $number" ;; esac
done
# the efforts a read is worth, of those OpenAI's API takes for its GPT-6 models, max among them since 2026-10-08
case "$effort" in high|xhigh|max) ;; *) die 2 "--effort is high, xhigh or max" ;; esac
command -v node >/dev/null 2>&1 || die 2 "node is not on PATH, it reads Codex's events"
[ "$dry" -eq 1 ] || command -v "$codex_bin" >/dev/null 2>&1 || die 2 "$codex_bin is not on PATH"

work="$(mktemp -d "${TMPDIR:-/tmp}/kdf-ask-codex.XXXXXX")" || die 2 "no scratch folder"
folder="$work/folder"
# the folder is plain files in the scratch folder alone, no worktree and no repo, so the scratch folder is all there is
# to remove
cleanup() { rm -rf "$work"; }
trap cleanup EXIT
# git for the repo mode's commit, always from the repo's top level, so a subfolder given as --repo never narrows what is
# listed or exported, and with replace objects off, so a local replace ref never changes the tree read (D-121)
rgit() { git --no-replace-objects -C "$top" "$@"; }
# the folder's every entry, a file by its sha256 and path, anything else by its type and path, sorted, so a change
# Codex makes is seen without git
snapshot() {
	(cd "$folder" && find . -mindepth 1 \( -type f -exec sha256sum -b {} + \) -o \( ! -type f -printf '%y %p\n' \)) \
		| sort
}

# the brief, its name judged above, is read once, into a copy, and the checks and the frame read that copy alone
if ! cp -P "$brief_real" "$work/brief.md" 2>/dev/null; then die 2 "the brief $brief is missing or cannot be read"; fi
[ ! -L "$work/brief.md" ] || die 2 "the brief $brief is a symbolic link, give the file itself"
[ -s "$work/brief.md" ] || die 2 "the brief $brief is missing or empty"
grep -q -E "$token_shapes" "$work/brief.md"
case $? in
	0) die 2 "the brief $brief holds a token's shape, nothing is sent" ;;
	1) ;;
	*) die 2 "the brief $brief could not be searched whole for a token's shape, nothing is sent" ;;
esac

# ---- 2. the folder Codex reads, holding tracked files alone
base_commit=""
if [ -n "$repo" ]; then
	repo="$(cd "$repo" 2>/dev/null && pwd)" || die 2 "--repo is not a directory"
	top="$(git -C "$repo" rev-parse --show-toplevel 2>/dev/null)" || die 2 "$repo is not a git repository"
	commit="$(rgit rev-parse -q --verify "${at:-HEAD}^{commit}")" || die 2 "$repo has no commit ${at:-HEAD}"
	if [ -n "$base" ]; then
		base_commit="$(rgit rev-parse -q --verify "$base^{commit}")" || die 2 "$repo has no commit $base"
		# measured from the merge base, as git diff <base>...HEAD is, so a main that moved on is not read as the change
		base_commit="$(rgit merge-base "$base_commit" "$commit")" \
			|| die 2 "$base and ${at:-HEAD} share no history"
	fi
	# the commit's whole tree, read once, which the link check, the attribute check and the compare after the export
	# all read, so none of them reads a narrower or another tree (D-121)
	rgit ls-tree -r -z "$commit" > "$work/tree" || die 2 "the files of ${at:-HEAD} could not be listed"
	while IFS= read -r -d '' entry; do printf '%s\0' "${entry#*$'\t'}"; done < "$work/tree" > "$work/tracked" \
		|| die 2 "the files of ${at:-HEAD} could not be read"
	link=""
	while IFS= read -r -d '' entry; do
		case "${entry%%$'\t'*}" in "120000 "*) link="${entry#*$'\t'}"; break ;; esac
	done < "$work/tree"
	[ -z "$link" ] || die 2 "${at:-HEAD} tracks $link, a symbolic link, which can lead Codex out of its folder"
	# git archive honours the commit's attributes, its own .gitattributes and the repo's info/attributes among them, so
	# a file marked export-ignore would leave the folder quietly, one marked export-subst would get commit details such
	# as an author's email written into it, and one that names a filter would run that filter's program, git-lfs's
	# smudge among them, on the export. A commit that sets any of the three on any file is refused (D-121). check-attr
	# --all lists only what is set, so a filter refuses at any value, unset among them, and a driver named unset or
	# unspecified cannot pass as that state, since its name is printed as those states are
	rgit check-attr --source="$commit" -z --stdin --all < "$work/tracked" > "$work/attributes" \
		|| die 2 "the attributes of ${at:-HEAD} could not be read"
	marked=""
	while IFS= read -r -d '' path && IFS= read -r -d '' name && IFS= read -r -d '' value; do
		case "$name:$value" in
			filter:* | export-ignore:* | export-subst:*)
				[ "$name:$value" = "export-ignore:unset" ] || [ "$name:$value" = "export-subst:unset" ] \
					|| [ -n "$marked" ] || marked="$path sets $name to $value" ;;
		esac
	done < "$work/attributes"
	# whole records of a path, a name and a value, so output git did not give as asked refuses rather than passes
	[ $(( $(tr -cd '\0' < "$work/attributes" | wc -c) % 3 )) -eq 0 ] \
		|| die 2 "the attributes of ${at:-HEAD} could not be read whole"
	[ -z "$marked" ] || die 2 "in ${at:-HEAD}, $marked, which git archive would act on, nothing is sent"
	# a plain export of the commit, its tracked files alone and no .git, so no git command in the folder reaches the
	# repo, and no checkout, so none of the repo's hooks runs (D-121)
	change=".kdf-ask-codex-change.diff"
	if [ -n "$base_commit" ] && rgit cat-file -e "$commit:$change" 2>/dev/null; then
		die 2 "${at:-HEAD} tracks $change, the name the tool writes the change to"
	fi
	mkdir "$folder" || die 2 "the folder could not be made"
	rgit archive --format=tar "$commit" | tar -x -C "$folder" -f - \
		|| die 2 "the commit could not be exported into the folder"
	subject="$(rgit log -1 --format=%s "$commit" | cut -c1-90)"
	what="$(basename "$top") at commit $commit, \"$subject\""
	label="$(basename "$top")-${commit:0:7}"
else
	given="$(CDPATH='' cd -- "$files" 2>/dev/null && pwd)" || die 2 "--files is not a directory"
	# every check and the copy read the folder's real path, every link in it resolved, so a link that leads to a store
	# is judged by where it leads and its files are walked where they are (D-121)
	files="$(CDPATH='' cd -P -- "$files" 2>/dev/null && pwd -P)" || die 2 "the folder $given could not be resolved"
	[ ! -e "$files/.git" ] || die 2 "$files is a repo, read it with --repo"
	# a folder inside a repo's git folder, its logs or its objects, holds git data as plain files, so a real path with a
	# part named .git, in any case, refuses (D-121)
	case "/$(printf '%s' "$files" | tr '[:upper:]' '[:lower:]')/" in
		*/.git/*) die 2 "$given is inside a git folder at its real path, $files, nothing is sent" ;;
	esac
	# a secret's name refuses the folder before anything is copied, the folder's own name too, so a folder that is a
	# store, a .ssh handed whole, is never read by what it holds (D-096), by the name given and by its real path
	! secret_name "$given" || die 2 "$given is named like a secret file or a store, Codex never reads one"
	! secret_name "$files" || die 2 "$given is a store or named like a secret file at its real path, $files"
	found="$(secret_under "$files")" || [ $? -eq 1 ] || die 2 "$files could not be walked whole, nothing is sent"
	[ -z "$found" ] || die 2 "$found in $files is named like a secret file, Codex never reads one"
	# and every check reads the copy, so nothing that lands in the source after them reaches Codex. Each walk fails
	# closed, so a folder that could not be read whole is never read as one holding nothing (D-121)
	if ! { mkdir -p "$folder" && cp -R "$files/." "$folder/"; }; then die 2 "the files could not be copied"; fi
	# a .git in any case, since Windows and git on it read .GIT as .git (D-121)
	found="$(find "$folder" -iname .git -print -quit)" || die 2 "the copy of $files could not be walked whole"
	[ -z "$found" ] || die 2 "${found#"$folder"/} in $files is a repo inside it, nothing is sent"
	found="$(find "$folder" -type l -print -quit)" || die 2 "the copy of $files could not be walked whole"
	[ -z "$found" ] || die 2 "${found#"$folder"/} in $files is a symbolic link, which can lead Codex out of its folder"
	found="$(secret_under "$folder")" || [ $? -eq 1 ] || die 2 "the copy of $files could not be walked whole"
	[ -z "$found" ] || die 2 "$found in $files is named like a secret file, Codex never reads one"
	grep -r -q -E "$token_shapes" "$folder"
	case $? in
		0) die 2 "a file in $files holds a token's shape, nothing is sent" ;;
		1) ;;
		*) die 2 "the copy of $files could not be searched whole for a token's shape" ;;
	esac
	# a file the bundle's own ignore rules exclude is refused, as the throwaway repo's git status did before D-121.
	# git reads the rules from a repo of its own in the scratch folder, beside Codex's folder and never in it, which is
	# removed before Codex starts
	git init -q "$work/ignore-check" || die 2 "the ignore rules of $files could not be read"
	git --git-dir="$work/ignore-check/.git" --work-tree="$folder" ls-files -z --others --ignored --exclude-standard \
		> "$work/ignored" || die 2 "the ignore rules of $files could not be read"
	rm -rf "$work/ignore-check" || die 2 "the ignore rules' scratch repo could not be removed"
	if [ -s "$work/ignored" ]; then
		die 2 "$(tr '\0' '\n' < "$work/ignored" | head -1) in $files is a file its ignore rules exclude, nothing is sent"
	fi
	what="the files of $(basename "$given"), patches and the facts they rest on"
	label="files-$(basename "$given")"
fi
# no git in the folder at all, the owner's two refusals (D-121). Any .git inside it, in any case, a folder or a file
# that points elsewhere, and any repo git finds from it, its own or one above it, so no parent repo can be reached
found="$(find "$folder" -iname .git -print -quit)" || die 2 "Codex's folder could not be walked whole, nothing is sent"
[ -z "$found" ] || die 2 "${found#"$folder"/} is a .git in Codex's folder, nothing is sent"
# git's own words that it found no repo, whole and at its own status 128, are the one pass, so any other failure, a
# parent repo git refuses as owned by another among them, refuses rather than passes. Discovery crosses filesystems, so
# it reads every folder above, and git's words are the same wherever the folder sits (D-121)
probe="$(LC_ALL=C GIT_DISCOVERY_ACROSS_FILESYSTEM=1 git -C "$folder" rev-parse --git-dir 2>&1)"
probe_status=$?
case "$probe_status" in
	0) die 2 "git finds a repo from Codex's folder, its own or one above it, nothing is sent" ;;
	128) [ "$probe" = "fatal: not a git repository (or any of the parent directories): .git" ] \
		|| die 2 "git could not say whether a repo is found from Codex's folder, $(printf '%s' "$probe" | head -1)" ;;
	*) die 2 "git could not say whether a repo is found from Codex's folder, exit $probe_status" ;;
esac
# in repo mode the folder holds the commit's files alone, every entry that is no folder held to git ls-tree -r of the
# commit, so a file the export dropped or added, or a link, refuses the run (D-121)
if [ -n "$repo" ]; then
	while IFS= read -r -d '' entry; do
		case "${entry%%$'\t'*}" in *" blob "*) printf '%s\0' "${entry#*$'\t'}" ;; esac
	done < "$work/tree" > "$work/expected" || die 2 "the commit's files could not be read"
	LC_ALL=C sort -z -o "$work/expected" "$work/expected" || die 2 "the commit's files could not be sorted"
	(cd "$folder" && find . -mindepth 1 ! -type d -printf '%P\0') > "$work/exported" \
		|| die 2 "the folder could not be listed"
	LC_ALL=C sort -z -o "$work/exported" "$work/exported" || die 2 "the folder's files could not be sorted"
	if ! cmp -s "$work/expected" "$work/exported"; then
		differ="$(LC_ALL=C comm -3 -z "$work/expected" "$work/exported" | tr '\0\t' '  ' | cut -c1-200)"
		die 2 "the folder's files differ from those of ${at:-HEAD}, ${differ:-its listing}, nothing is sent"
	fi
	# the change, written on the host from the repo's own history after the compare, as a new file that no name the
	# export left can stand in for, so Codex reads it with no git
	if [ -n "$base_commit" ]; then
		(
			set -o noclobber
			rgit diff --no-ext-diff --no-textconv --no-color "$base_commit" "$commit" > "$folder/$change"
		) || die 2 "the change could not be written into the folder"
	fi
fi
snapshot > "$work/before" || die 2 "the folder could not be listed"

# ---- 3. the frame, the session's question in the standard words
# The review panel's questions, worded here alone so they cannot drift (D-056). Each kind asks its own five of them,
# and a reader may answer any other that applies. A question in no kind's five stays in the bank. Questions 15 to 19
# are on trial and in no kind's five, each asked only by --also with its number, 18 since D-070 and 15, 16, 17 and 19
# since D-094, each keeping the number it had among the candidates it was chosen from.
questions[1]="1. Outcome. What exact result must hold, for whom, in which states?"
questions[2]="2. Assumptions. What could overturn the answer, and what evidence supports it, a test, a probe, or a"
questions[2]+=" platform's or dependency's documented behaviour quoted from the folder?"
questions[3]="3. Blast radius. Who else reads or depends on what changes, repos, synced copies, consumers, citations,"
questions[3]+=" and do they still work?"
questions[4]="4. Inputs and authority. What happens with missing, malformed or competing values, and who controls each"
questions[4]+=" input, path, child's environment and parse?"
questions[5]="5. Trust. Who can now do or read what they could not before?"
questions[6]="6. Failure, order and undo. A crash halfway, a rerun, two at once, events reordered, versions that"
questions[6]+=" differ during a rollout, and the way back?"
questions[7]="7. Time. What expires, rotates, grows or turns on a date?"
questions[8]="8. Load. What happens under real load, or when a dependency fails?"
questions[9]="9. Evidence of success. Which broken version would still pass the checks, does each number match its"
questions[9]+=" source, and does the conclusion follow?"
questions[10]="10. The class. Does the fix close every instance of its cause and keep what is valid?"
questions[11]="11. Enforcement and wording. What holds each rule, a tool, a test or words, what if two rules conflict"
questions[11]+=" or the tool is down, and which sentence reads two ways?"
questions[12]="12. Contradiction and drift. Does it disagree with a file, a settled decision, an ADR or itself, or"
questions[12]+=" make a second copy that can drift?"
questions[13]="13. The doer and the cost. Walk each step as whoever does it, with only what they have. What does it"
questions[13]+=" cost the owner in time, merges, quota and money?"
questions[14]="14. Pre mortem. If it is reverted in a month, what is the likeliest reason?"
questions[15]="15. Existing state. What already exists that the change must meet, stored data, caches, issued tokens or"
questions[15]+=" keys, config files, other machines or installs, and does each still work after it?"
questions[16]="16. Exposure. What leaves the machine or a private repository, to which service or public place, and can"
questions[16]+=" it be pulled back?"
questions[17]="17. Supply. What new package, image, tool or service is trusted, who publishes it, how is it pinned, and"
questions[17]+=" what happens when it changes or disappears?"
questions[18]="18. Proportion. Which part is heavier than the risk it guards, and what could go without losing what it"
questions[18]+=" protects?"
questions[19]="19. Detection. If it fails quietly, how and when would anyone notice?"
# the questions a kind asks, each answered briefly and apart from the findings
ask() {
	local number
	printf '\nAlso answer each question below in a line or two, apart from your findings. Give the file and line or the'
	printf ' probe it rests on, or say it is not applicable, or say it is unresolved and what would settle it.\n\n'
	for number in "$@"; do printf '%s\n' "${questions[$number]}"; done
}

frame="$work/frame.md"
with_settled="no"
{
	cat <<'EOF'
You are giving a read only review or a second opinion. Read only. Read only files inside this folder, never a file
outside it. Use PowerShell for your commands, since Git Bash cannot start in your sandbox. The folder is plain files
with no git in it, so no git command works here, and none is needed.

EOF
	printf 'What you read. %s.' "$what"
	if [ -n "$base_commit" ]; then
		printf ' The change is the file %s in this folder, git diff %s..%s, written before you started.' \
			"$change" "$base_commit" "$commit"
	fi
	printf '\n\nThe question.\n\n'
	cat "$work/brief.md"
	cat <<'EOF'


The ecosystem's conventions. Prose uses commas and periods, never dashes, colons or semicolons in sentences, and no
hyphen joining ordinary words. Lines stay within 120 characters, table rows excepted. An append only log keeps the
entries already merged as they were written, and an entry new in the change may still be edited. Do not report style
beyond these.
EOF
	if [ "$settled" -eq 1 ] && [ -n "$settled_file" ] && [ -s "$settled_file" ]; then
		printf '\nThe owner'"'"'s settled decisions. Do not propose one again, report only code that contradicts one.\n\n'
		cat "$settled_file"
	fi
	printf '\n'
	# the closing instruction is the one part of the frame that changes with the kind
	case "$kind" in
		review) cat <<'EOF'
Report only real problems, most severe first, each with the file and the line, the concrete input or state that
triggers it, and what goes wrong. If you find nothing real, say so plainly.
EOF
		;;
		plan) cat <<'EOF'
The question holds a plan, not code. Judge it against what you read, in this order. First, in a few lines, how you
would approach it yourself, before you weigh the plan. Then whether the route is worth taking at all, and the
simplest alternative that would get most of its value. Then report what is wrong, missing or riskier than the plan
says, most severe first, each tied to the file and the line that shows it, and what you would do instead. If the
plan is sound, say so plainly.
EOF
		;;
		decision) cat <<'EOF'
The question holds a decision and its options. Choose as if the choice were yours. Name your pick first. It may be none
of the options, doing nothing included, or a simpler alternative that would get most of the value, so say whether the
decision is worth taking at all. Then why, each reason tied to the file and the line that shows it, then the
strongest case against your pick. If no option is sound, say which and why.
EOF
		;;
		rules) cat <<'EOF'
The question holds rules or process text, proposed or about to be pushed, which sessions and readers will follow as
written. Judge it against what you read, in this order. First, in a few lines, how you would write it yourself,
before you weigh it. Then whether the change is worth making at all, and the simplest alternative that would get most
of its value. Then report what is wrong, missing or riskier than it says, most severe first, each tied to the file
and the line that shows it, and what you would do instead. If it is sound, say so plainly.
EOF
		;;
	esac
	# shellcheck disable=SC2086 # the five numbers split into one argument each
	ask $asked
	if [ "$kind" = review ]; then
		printf '\nIf the change is a fix or touches security and these questions do not show it, say so.\n'
	fi
	printf '\n'
	printf 'Your answer is advice for the session that asked, it changes nothing by itself.\n'
} > "$frame"
if [ "$settled" -eq 1 ] && [ -n "$settled_file" ] && [ -s "$settled_file" ]; then with_settled="yes"; fi

if [ "$dry" -eq 1 ]; then
	cat "$frame"
	say "dry run, Codex was not started. It would read $what."
	exit 0
fi

# ---- 4. Codex, with the flags verified on 2026-10-05 and its events as JSON, and --skip-git-repo-check, since the
# folder is in no git repo and Codex's exec quits in one without it (D-121)
began="$(date '+%Y-%m-%d %H:%M')"
start=$(date +%s)
(
	cd "$folder" && "$codex_bin" exec --ignore-user-config -c windows.sandbox=unelevated --ephemeral -s read-only \
		--skip-git-repo-check \
		-m "$model" -c "model_reasoning_effort=$effort" -c approval_policy=never -c web_search=disabled \
		--disable memories --disable plugins --disable apps --disable multi_agent --disable image_generation \
		--disable goals --disable browser_use --disable computer_use --json -o "$work/answer.md" - \
		< "$frame" > "$work/events.jsonl" 2> "$work/stderr.txt"
)
status=$?
seconds=$(( $(date +%s) - start ))
# the folder against its listing before Codex started, every file's bytes and every folder and link, a folder that
# cannot be listed counting as changed
changed=""
if ! snapshot > "$work/after"; then
	changed="the folder could not be listed"
elif ! cmp -s "$work/before" "$work/after"; then
	changed="$(diff "$work/before" "$work/after" | grep -E '^[<>]' | head -3 | tr '\n' ' ')"
	changed="its files differ from the export, ${changed:-the listing changed}"
fi

# ---- 5. what Codex did, from its events, anything but commands, reasoning, a plan and answers called strange
read -r commands fresh cached spoken strange errors < <(node -e '
	const fs = require("fs");
	const allowed = new Set(["command_execution", "agent_message", "reasoning", "todo_list"]);
	const types = {};
	let fresh = 0, cached = 0, output = 0, errors = 0, turns = 0, unreadable = 0;
	for (const line of fs.readFileSync(process.argv[1], "utf8").split("\n")) {
		if (!line.trim()) continue;
		let event;
		try { event = JSON.parse(line); } catch (err) { event = null; }
		if (!event || typeof event !== "object" || Array.isArray(event) || typeof event.type !== "string") {
			unreadable += 1;
			continue;
		}
		if (event.type === "item.completed" && event.item) {
			const type = String(event.item.type).replace(/[^\w.-]/g, "_");
			types[type] = (types[type] || 0) + 1;
		}
		if (event.type === "turn.completed") {
			turns += 1;
			// the input Codex read again from its cache apart from the new, most of a run and the cheaper part, each
			// turn on its own, so one turn reporting more cached than input never hides the new input of another
			const usage = event.usage || {};
			const input = usage.input_tokens || 0;
			const again = Math.min(usage.cached_input_tokens || 0, input);
			fresh += input - again;
			cached += again;
			output += usage.output_tokens || 0;
		}
		if (event.type === "error" || event.type === "turn.failed") errors += 1;
	}
	const strange = Object.keys(types).filter((type) => !allowed.has(type));
	if (unreadable) strange.push("unreadable");
	// with no completed turn, or a line that is no event, nothing vouches for what Codex did
	if (!turns || unreadable) errors += 1;
	console.log([types.command_execution || 0, fresh, cached, output, strange.join(",") || "none", errors].join(" "));
' "$work/events.jsonl" 2>/dev/null || echo "0 0 0 0 unread 1")

# ---- 6. the verdict, settled before the archive so the archive records it, a passed run alone counting as a review
# an answer is a file with something in it besides white space, so blank lines alone are no answer. Node reads it as
# UTF-8, where white space is Unicode's White_Space property, the no break, em and next line spaces among them, and the
# invisible format characters, a zero width space or a byte order mark, count as nothing too, which grep in this C
# locale cannot see. It is judged once, so the verdict, the archive and the exit never disagree, and a check that
# cannot run counts as no answer
has_answer=0
if [ -s "$work/answer.md" ] && node -e '
	const text = require("fs").readFileSync(process.argv[1], "utf8");
	process.exit(/[^\p{White_Space}\p{Cf}]/u.test(text) ? 0 : 1);
' "$work/answer.md" 2>/dev/null; then
	has_answer=1
fi
answered() { [ "$has_answer" -eq 1 ]; }
if [ -n "$changed" ]; then
	verdict="failed, Codex changed its folder, which a read only run never does"
elif [ "$status" -ne 0 ] || [ "$errors" != 0 ]; then
	verdict="failed, codex exited $status with $errors errors in its events"
elif ! answered; then
	verdict="failed, Codex exited cleanly and wrote no answer"
else
	verdict="passed"
fi

# ---- 7. the archive, each run under a name of its own, then the verdict said
answer=""
unarchived() {
	# no answer file stays behind to claim a verdict the archive could not keep whole
	[ -z "$answer" ] || rm -f "$answer"
	if answered; then
		printf 'Codex answered, and the answer could not be archived. It follows.\n\n'
		cat "$work/answer.md"
	fi
	die 1 "$*"
}
mkdir -p "$archive" || unarchived "the archive $archive could not be made"
answer="$(mktemp --suffix=.md "$archive/$(date '+%Y-%m-%d-%H%M%S')-$label-XXXXXX")" \
	|| unarchived "no answer file could be made in $archive"
# the frame and the events first and the answer last, so an answer in the archive always has its whole record
if ! { cp "$frame" "${answer%.md}.frame.md" && cp "$work/events.jsonl" "${answer%.md}.events.jsonl"; }; then
	unarchived "the frame and the events could not be written beside $answer"
fi
{
	printf '# Codex on %s\n\n' "$what"
	printf -- '- **Verdict.** %s.\n' "$verdict"
	printf -- '- **Kind.** %s.\n' "$kind"
	printf -- '- **Questions.** %s, %s.\n' "$kind" "$asked"
	printf -- '- **Asked.** %s, %s seconds, %s commands, %s at %s effort.\n' \
		"$began" "$seconds" "$commands" "$model" "$effort"
	printf -- '- **Tokens.** %s new input, %s cached input read again, %s output.\n' "$fresh" "$cached" "$spoken"
	printf -- '- **Settled decisions in the frame.** %s.\n' "$with_settled"
	printf -- '- **Outside the shell.** %s.\n\n' "$strange"
	if answered; then cat "$work/answer.md"; else printf '(no answer was written)\n'; fi
} > "$answer" || unarchived "the answer could not be written to $answer"

if [ "$strange" != none ]; then
	say "WARNING Codex did more than run commands and answer, $strange, read ${answer%.md}.events.jsonl"
fi
if [ -n "$changed" ]; then
	die 1 "Codex changed its folder, which a read only run never does. $(printf '%s' "$changed" | head -3 | tr '\n' ' ')"
fi
if [ "$status" -ne 0 ] || [ "$errors" != 0 ]; then
	die 1 "codex exited $status with $errors errors in its events, ${answer%.md}.events.jsonl." \
		"$(tail -3 "$work/stderr.txt" | tr '\n' ' ')"
fi
answered || die 1 "Codex exited cleanly and wrote no answer, its events are ${answer%.md}.events.jsonl"
say "Codex answered the $kind in $seconds seconds, $commands commands, $fresh new and $cached cached input tokens," \
	"$spoken output tokens, its folder unchanged"
say "the answer is $answer"

#!/usr/bin/env bash
# Finish a task worktree in one shot: commit -> merge --no-ff into the main
# branch -> remove the worktree -> delete the branch.
#
# Why a script: the DSH sandbox is per-session (the session workspace is the
# worktree), while every git write lands in the shared Git administration
# directory of the main checkout. One script = one confined bash call instead
# of a chain of git commands, so a single approval (or the profile-level
# `additionalWritableRoots` grant) covers the whole finish step. See
# docs/agent-worktree-flow.md.
#
# Usage:
#   scripts/worktree_finish.sh <branch|slug> [options]
#
# Options:
#   -m, --message <text>   commit message for uncommitted changes
#                          (default: "chore(<slug>): finish task worktree")
#       --keep-worktree    merge but keep the checkout and the branch (WIP)
#       --dry-run          print the plan, change nothing
#   -h, --help             this help
#
# Exit codes:
#   0  finished (merged/removed, or nothing to do)
#   2  usage / environment error
#   3  merge conflict — aborted, worktree and branch are kept
#   4  worktree exists but is not clean after the commit step
#
# The script never pushes. It does not `cd` the calling Session: run
# `working_directory({cd: <repo>})` first when the Session cwd is the worktree.

set -euo pipefail

usage() {
  sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'
}

start_cwd="$(pwd -P 2>/dev/null || true)"

die() {
  echo "error: $*" >&2
  exit 2
}

info() { printf '%s\n' "$*"; }

# Progress line: real actions print plainly, a dry run marks them.
note() {
  if [ "$dry_run" -eq 1 ]; then
    info "[dry-run] would: $*"
  else
    info "$*"
  fi
}

branch=""
message=""
keep_worktree=0
dry_run=0

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    -m|--message) [ $# -ge 2 ] || die "--message needs a value"; message="$2"; shift 2 ;;
    --keep-worktree) keep_worktree=1; shift ;;
    --dry-run) dry_run=1; shift ;;
    -*) die "unknown option: $1 (see --help)" ;;
    *)
      [ -z "$branch" ] || die "unexpected argument: $1"
      branch="$1"
      shift
      ;;
  esac
done

[ -n "$branch" ] || die "missing <branch|slug> (see --help)"

run() {
  if [ "$dry_run" -eq 1 ]; then
    info "[dry-run] $*"
    return 0
  fi
  "$@"
}

# --- resolve the main checkout -------------------------------------------
common_dir="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" \
  || die "not inside a git repository"
[ -d "$common_dir" ] || die "git common dir not found: $common_dir"
repo="$(dirname "$common_dir")"
[ -d "$repo/.git" ] || die "cannot find the main checkout next to $common_dir"

if [ "$(git -C "$repo" rev-parse --is-bare-repository 2>/dev/null)" = "true" ]; then
  die "main checkout is a bare repository: $repo"
fi
main_branch="$(git -C "$repo" symbolic-ref --short HEAD 2>/dev/null || true)"
[ -n "$main_branch" ] || die "main checkout has no current branch (detached HEAD?)"

# --- resolve the branch spelling ------------------------------------------
# The plugin creates `task/<slug>`, the built-in create_worktree creates the
# bare name; accept either and pick the one that exists.
case "$branch" in
  task/*) alt="${branch#task/}" ;;
  *) alt="task/$branch" ;;
esac
branch_exists() {
  git -C "$repo" show-ref --verify --quiet "refs/heads/$1" \
    || git -C "$repo" worktree list --porcelain | grep -qx "branch refs/heads/$1"
}
if ! branch_exists "$branch" && branch_exists "$alt"; then
  branch="$alt"
fi
slug="${branch#task/}"

# --- locate the worktree for the branch -----------------------------------
worktree_path="$(git -C "$repo" worktree list --porcelain \
  | awk -v want="refs/heads/$branch" '
      /^worktree / { wt = substr($0, 10); next }
      /^branch /   { if ($2 == want) { print wt; found = 1; exit } }
      END { if (!found) exit 0 }')"

if [ -z "$worktree_path" ] && [ "$keep_worktree" -eq 0 ] && [ "$dry_run" -eq 0 ]; then
  if ! git -C "$repo" show-ref --verify --quiet "refs/heads/$branch"; then
    info "nothing to do: neither a worktree nor a branch named '$branch'"
    exit 0
  fi
  if git -C "$repo" merge-base --is-ancestor "refs/heads/$branch" "refs/heads/$main_branch"; then
    info "nothing to do: '$branch' is already merged into '$main_branch'"
    git -C "$repo" branch -d "$branch" >/dev/null
    info "deleted merged branch '$branch'"
    exit 0
  fi
  die "branch '$branch' exists but has no worktree: merge it by hand or re-create the checkout"
fi

info "repo:      $repo"
info "main:      $main_branch"
info "branch:    $branch"
info "worktree:  ${worktree_path:-<none>}"

# --- 1. commit ------------------------------------------------------------
if [ -n "$worktree_path" ]; then
  if [ -n "$(git -C "$worktree_path" status --porcelain)" ]; then
    [ -n "$message" ] || message="chore($slug): finish task worktree"
    note "commit uncommitted worktree changes"
    run git -C "$worktree_path" add -A
    run git -C "$worktree_path" commit -m "$message"
  else
    info "worktree is clean, nothing to commit"
  fi
  if [ "$dry_run" -eq 0 ] && [ -n "$(git -C "$worktree_path" status --porcelain)" ]; then
    die "worktree is still dirty after commit"
  fi
fi

# --- 2. merge -------------------------------------------------------------
already_merged=0
if git -C "$repo" merge-base --is-ancestor "refs/heads/$branch" "refs/heads/$main_branch"; then
  already_merged=1
  # A fresh branch sits on the merge base: nothing to merge, not "merged" yet.
  info "branch is already contained in '$main_branch' — nothing to merge"
fi

if [ "$already_merged" -eq 0 ]; then
  if [ "$dry_run" -eq 1 ]; then
    info "[dry-run] git -C $repo merge --no-ff $branch"
  elif git -C "$repo" merge --no-ff "$branch" -m "Merge branch '$branch'"; then
    note "merged '$branch' into '$main_branch'"
    git -C "$repo" log --oneline -1
  else
    conflicted="$(git -C "$repo" diff --name-only --diff-filter=U || true)"
    git -C "$repo" merge --abort || true
    {
      echo "error: merge conflict — merge aborted, worktree and branch kept"
      echo "conflicting files:"
      printf '%s\n' "${conflicted:-<unknown>}" | sed 's/^/  - /'
      echo "resolve by hand, then re-run: scripts/worktree_finish.sh $branch"
    } >&2
    exit 3
  fi
fi

if [ "$keep_worktree" -eq 1 ]; then
  info "--keep-worktree: checkout '$worktree_path' and branch '$branch' kept"
  exit 0
fi

# --- 3. remove the checkout, then the branch ------------------------------
if [ -n "$worktree_path" ]; then
  run git -C "$repo" worktree remove "$worktree_path"
  note "remove worktree $worktree_path"
fi
run git -C "$repo" branch -d "$branch"
note "delete branch '$branch'"

# A removed checkout cannot stay the Session cwd: the harness would spawn the
# next command in a missing directory.
case "$start_cwd" in
  "$worktree_path"|"$worktree_path"/*)
    info "warning: this Session cwd was inside the removed worktree."
    info "warning: call working_directory({cd: \"$repo\"}) before the next command."
    ;;
esac

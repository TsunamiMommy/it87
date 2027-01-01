#!/usr/bin/env bash
# Queue one pushed driver revision, without modifying the development branch.
# Run via git show origin/qa/kernel-interface:tests/queue-kernel-qa.sh | bash -s -- [ref] [suite] [curve-abi] [seed]
set -euo pipefail
ref="${1:-HEAD}"
suite="${2:-smoke}"
curve_abi="${3:-vectors}"
seed="${4:-$(date -u +%Y%m%d)}"
if (( $# > 4 )); then
    echo "Usage: [ref] [suite] [base|vectors|coordinates] [seed]" >&2
    exit 2
fi
# Retain the original third positional argument (a numeric seed).
if [[ "$curve_abi" =~ ^[0-9]+$ ]] && (( $# == 3 )); then
    seed="$curve_abi"
    curve_abi=vectors
fi
case "$curve_abi" in base|vectors|coordinates) ;; *) echo "Invalid curve ABI: $curve_abi (use base, vectors or coordinates)" >&2; exit 2 ;; esac
case "$suite" in smoke|legacy-clang|trim|baseline|extended|all) ;; *) echo "Invalid suite: $suite" >&2; exit 2 ;; esac
[[ "$seed" =~ ^[0-9]+$ ]] || { echo "Seed must be an integer" >&2; exit 2; }
repo="$(git rev-parse --show-toplevel)"
cd "$repo"
for url in "$(git remote get-url origin)" "$(git remote get-url --push origin)"; do
    case "${url%.git}" in
        https://github.com/TsunamiMommy/it87|git@github.com:TsunamiMommy/it87|ssh://git@github.com/TsunamiMommy/it87) ;;
        *) echo "Refusing to use origin: expected your TsunamiMommy/it87 fork, got $url" >&2; exit 2 ;;
    esac
done
sha="$(git rev-parse --verify --end-of-options "$ref^{commit}")"
# Fetch only; never push the development branch or include unstaged changes.
git fetch origin "$sha" || {
    echo "Driver commit $sha must be available on your fork. Push your development branch first." >&2
    exit 1
}
git fetch origin refs/heads/qa/kernel-interface:refs/remotes/origin/qa/kernel-interface
qa_head="$(git rev-parse refs/remotes/origin/qa/kernel-interface)"
# Do not accidentally test a QA branch as the driver source.
if git cat-file -e "$sha:tests/kernel-request.json" 2>/dev/null ||
   git cat-file -e "$sha:tests/test-pwm.py" 2>/dev/null; then
    echo "Target contains QA infrastructure; select a clean driver revision." >&2
    exit 2
fi
tmp="$(mktemp -d -t it87-kernel-qa.XXXXXX)"
worktree="$tmp/qa"
cleanup() {
    if test -d "$worktree"; then
        git -C "$repo" worktree remove --force "$worktree" || true
    fi
    rm -f "$tmp/driver.c"
    rmdir "$tmp" 2>/dev/null || true
}
trap cleanup EXIT
git worktree add --detach "$worktree" "$qa_head"
git show "$sha:it87.c" > "$tmp/driver.c"
python3 "$worktree/tests/test-mock.py" "$tmp/driver.c" --curve-abi "$curve_abi" --check-only
python3 - "$worktree/tests/kernel-request.json" "$sha" "$suite" "$seed" "$curve_abi" <<'PY'
import json, pathlib, sys
path, sha, suite, seed, curve_abi = sys.argv[1:]
pathlib.Path(path).write_text(json.dumps({"driver_repo":"TsunamiMommy/it87",
    "driver_sha":sha, "suite":suite, "seed":int(seed),
    "curve_abi":curve_abi}, indent=2)+"\n")
PY
python3 "$worktree/tests/plan-kernel.py" --request "$worktree/tests/kernel-request.json" >/dev/null
git -C "$worktree" add tests/kernel-request.json
git -C "$worktree" commit --allow-empty -m "QA: Test ${sha:0:12} ($suite, $curve_abi)"
# Explicit single ref, no force. If another request won a race, retry.
git -C "$worktree" push origin HEAD:refs/heads/qa/kernel-interface
printf '\nQueued %s (%s curve ABI) against %s.\nhttps://github.com/TsunamiMommy/it87/actions\n' "$suite" "$curve_abi" "$sha"

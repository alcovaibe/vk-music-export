#!/usr/bin/env bash
# Persist the queue before any external notification; use fast-forward pushes.
set -euo pipefail
state="$RUNNER_TEMP/vk-monitor-state.json"
parent_file="$RUNNER_TEMP/vk-monitor-parent"
ref=refs/heads/vk-monitor-state
case "$1" in
  load)
    parent=""
    if git ls-remote --exit-code origin "$ref" >/dev/null; then
      git fetch --no-tags origin "$ref"
      parent=$(git rev-parse FETCH_HEAD)
      git show "$parent:state.json" > "$state"
    else
      rc=$?
      test "$rc" -eq 2
    fi
    printf '%s' "$parent" > "$parent_file"
    ;;
  save)
    parent=$(cat "$parent_file")
    blob=$(git hash-object -w "$state")
    tree=$(printf '100644 blob %s\tstate.json\n' "$blob" | git mktree)
    if [[ -n "$parent" && "$(git rev-parse "$parent^{tree}")" == "$tree" ]]; then exit 0; fi
    git config user.name 'github-actions[bot]'
    git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
    parents=()
    if [[ -n "$parent" ]]; then parents+=(-p "$parent"); fi
    commit=$(git commit-tree "$tree" "${parents[@]}" -m "Update VK monitor state")
    gh auth setup-git
    git push origin "$commit:$ref"
    printf '%s' "$commit" > "$parent_file"
    ;;
  *) exit 2 ;;
esac

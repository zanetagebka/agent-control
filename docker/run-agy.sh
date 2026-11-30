#!/bin/sh
set -eu

usage() {
  echo "Usage: $0 /absolute/path/to/worktree -- [agy arguments...]" >&2
  exit 64
}

[ "$#" -ge 2 ] || usage
worktree=$1
shift
[ "$1" = "--" ] || usage
shift
if [ "${1:-}" = "agy" ]; then
  shift
fi

[ -d "$worktree" ] || { echo "Worktree does not exist: $worktree" >&2; exit 66; }
worktree=$(cd "$worktree" && pwd -P)
git -C "$worktree" rev-parse --is-inside-work-tree >/dev/null 2>&1 || {
  echo "Refusing to run in a directory that is not a Git worktree." >&2
  exit 65
}

branch=$(git -C "$worktree" branch --show-current 2>/dev/null || true)
if [ "$branch" = "main" ] || [ "$branch" = "master" ]; then
  echo "Refusing to run Antigravity directly on $branch; use an isolated task worktree." >&2
  exit 65
fi

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
settings=${AGENT_AGY_SETTINGS:-"$root/docker/agy-sandbox-settings.json"}
[ -f "$settings" ] || { echo "Missing Antigravity sandbox settings: $settings" >&2; exit 66; }

if [ -n "${AGY_BIN:-}" ]; then
  agy_bin=$AGY_BIN
elif command -v agy >/dev/null 2>&1; then
  agy_bin=$(command -v agy)
elif [ -x "$HOME/.local/bin/agy" ]; then
  agy_bin="$HOME/.local/bin/agy"
else
  echo "Antigravity CLI (agy) not found on PATH or ~/.local/bin/agy." >&2
  exit 127
fi

session_settings=$(python3 -c '
import json, sys
with open(sys.argv[1], encoding="utf-8") as handle:
    data = json.load(handle)
data.pop("$schema", None)
worktree = sys.argv[2]
data["trustedWorkspaces"] = [worktree]
deny = list(data.setdefault("permissions", {}).setdefault("deny", []))
for env_rule in (f"read_file({worktree}/.env)", f"write_file({worktree}/.env)"):
    if env_rule not in deny:
        deny.append(env_rule)
data["permissions"]["deny"] = deny
print(json.dumps(data))
' "$settings" "$worktree")

cd "$worktree"
exec "$agy_bin" --sandbox --settings "$session_settings" "$@"

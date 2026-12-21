#!/bin/sh
set -eu

usage() {
  echo "Usage: $0 /absolute/path/to/worktree [--readonly] -- command [args...]" >&2
  exit 64
}

[ "$#" -ge 3 ] || usage
worktree=$1
shift
readonly_workspace=${AGENT_SANDBOX_READONLY:-0}
if [ "${1:-}" = "--readonly" ]; then
  readonly_workspace=1
  shift
fi
[ "${1:-}" = "--" ] || usage
shift
[ "$#" -ge 1 ] || usage

[ -d "$worktree" ] || { echo "Worktree does not exist: $worktree" >&2; exit 66; }
worktree=$(cd "$worktree" && pwd -P)
git -C "$worktree" rev-parse --is-inside-work-tree >/dev/null 2>&1 || {
  echo "Refusing to mount a directory that is not a Git worktree." >&2
  exit 65
}

image=${AGENT_SANDBOX_IMAGE:-agent-control-sandbox:local}
memory=${AGENT_SANDBOX_MEMORY:-2g}
cpus=${AGENT_SANDBOX_CPUS:-2}
pids=${AGENT_SANDBOX_PIDS:-256}

if [ "$readonly_workspace" = "1" ]; then
  exec docker run --rm --init \
    --network none \
    --read-only \
    --cap-drop ALL \
    --security-opt no-new-privileges=true \
    --pids-limit "$pids" \
    --memory "$memory" \
    --cpus "$cpus" \
    --user "$(id -u):$(id -g)" \
    --env TMPDIR=/tmp \
    --env HOME=/home/sandbox \
    --env PYTHONDONTWRITEBYTECODE=1 \
    --env PYTHONPYCACHEPREFIX=/tmp/pycache \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=512m \
    --tmpfs /home/sandbox:rw,nosuid,nodev,size=128m \
    --mount "type=bind,source=$worktree,target=/workspace,readonly" \
    --workdir /workspace \
    "$image" "$@"
fi

exec docker run --rm --init \
  --network none \
  --read-only \
  --cap-drop ALL \
  --security-opt no-new-privileges=true \
  --pids-limit "$pids" \
  --memory "$memory" \
  --cpus "$cpus" \
  --user "$(id -u):$(id -g)" \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=512m \
  --tmpfs /home/sandbox:rw,nosuid,nodev,size=128m \
  --mount "type=bind,source=$worktree,target=/workspace" \
  --workdir /workspace \
  "$image" "$@"

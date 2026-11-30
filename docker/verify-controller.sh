#!/bin/sh
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
demo=$(mktemp -d "${TMPDIR:-/tmp}/agent-controller-demo.XXXXXX")
repo="$demo/repository"
state="$demo/controller-state"

mkdir -p "$repo"
git -C "$repo" init -q -b main
git -C "$repo" config user.name "Controller verifier"
git -C "$repo" config user.email "controller-verifier@example.test"
printf '# Controller verification\n' > "$repo/README.md"
git -C "$repo" add README.md
git -C "$repo" commit -qm "Initial test repository"

echo "Building the sandbox image..."
docker build -t agent-control-sandbox:local -f "$root/docker/Dockerfile" "$root"

echo "Running controller → Git worktree → Docker sandbox..."
export AGENT_CONTROL_HOME="$state"
python3 "$root/bin/agent-control" init
python3 "$root/bin/agent-control" repo "$repo"
python3 "$root/bin/agent-control" new "Verify the controller path"
python3 "$root/bin/agent-control" plan task-0001
python3 "$root/bin/agent-control" run task-0001
python3 "$root/bin/agent-control" sandbox task-0001 -- python3 --version

test -z "$(git -C "$repo" status --porcelain)"
test -z "$(git -C "$repo/.agent-sandbox/worktrees/task-0001" status --porcelain)"

echo "PASS: controller created a real isolated worktree and ran a command in Docker."
echo "Disposable controller test retained for inspection: $demo"

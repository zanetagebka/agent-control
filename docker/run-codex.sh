#!/bin/sh
set -eu

usage() { echo "Usage: $0 /absolute/path/to/worktree -- codex [arguments]" >&2; exit 64; }
[ "$#" -ge 3 ] || usage
worktree=$1; shift
[ "$1" = "--" ] || usage
shift
[ -d "$worktree" ] || { echo "Worktree does not exist: $worktree" >&2; exit 66; }
worktree=$(cd "$worktree" && pwd -P)
git -C "$worktree" rev-parse --is-inside-work-tree >/dev/null 2>&1 || { echo "Refusing non-Git worktree." >&2; exit 65; }

image=${AGENT_CODEX_IMAGE:-agent-control-codex:local}
proxy_image=${AGENT_CODEX_PROXY_IMAGE:-agent-control-openai-proxy:local}
network=${AGENT_CODEX_NETWORK:-agent-control-codex-internal}
proxy=${AGENT_CODEX_PROXY_NAME:-agent-control-openai-proxy}
volume=${AGENT_CODEX_AUTH_VOLUME:-agent-control-codex-auth}

interactive=false
if [ "$#" -eq 1 ] && [ "$1" = "codex" ]; then
  if [ ! -t 0 ] || [ ! -t 1 ]; then
    echo "Interactive Codex requires a terminal on stdin and stdout." >&2
    exit 64
  fi
  interactive=true
  set -- codex --no-daemon
fi

docker network inspect "$network" >/dev/null 2>&1 || docker network create --internal "$network" >/dev/null
docker volume create "$volume" >/dev/null
if docker inspect "$proxy" >/dev/null 2>&1; then docker start "$proxy" >/dev/null 2>&1 || true; else
  docker run -d --name "$proxy" --restart unless-stopped --cap-drop ALL --security-opt no-new-privileges=true --network bridge "$proxy_image" >/dev/null
fi
sleep 1
if ! docker inspect --format '{{.State.Running}}' "$proxy" 2>/dev/null | grep -qx true; then
  echo "OpenAI proxy container failed to start. Its logs follow:" >&2
  docker logs "$proxy" >&2 || true
  exit 70
fi
docker network inspect "$network" | grep -q "\"$proxy\"" || docker network connect "$network" "$proxy"
docker run --rm --user root --mount "type=volume,source=$volume,target=/home/sandbox/.codex" "$image" sh -c "mkdir -p /home/sandbox/.codex && chown -R $(id -u):$(id -g) /home/sandbox/.codex"

exec docker run --rm --init --interactive="$interactive" --tty="$interactive" --network "$network" --read-only --cap-drop ALL --security-opt no-new-privileges=true \
  --pids-limit "${AGENT_SANDBOX_PIDS:-256}" --memory "${AGENT_SANDBOX_MEMORY:-2g}" --cpus "${AGENT_SANDBOX_CPUS:-2}" \
  --user "$(id -u):$(id -g)" --env HOME=/home/sandbox --env HTTPS_PROXY="http://$proxy:3128" --env HTTP_PROXY="http://$proxy:3128" --env NO_PROXY=localhost,127.0.0.1 \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=512m \
  --mount "type=volume,source=$volume,target=/home/sandbox/.codex" \
  --mount "type=bind,source=$worktree,target=/workspace" --workdir /workspace "$image" "$@"

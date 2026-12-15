#!/bin/sh
set -eu

usage() { echo "Usage: $0 /absolute/path/to/worktree [host-port] [static-directory]" >&2; exit 64; }
[ "$#" -ge 1 ] && [ "$#" -le 3 ] || usage
worktree=$1
port=${2:-4173}
preview_dir=${3:-dist}
case "$preview_dir" in ''|/*|*'..'*) echo "Preview directory must be a relative path inside the worktree." >&2; exit 64 ;; esac
case "$port" in *[!0-9]*|'') usage ;; esac
worktree=$(cd "$worktree" && pwd -P)
[ -d "$worktree/$preview_dir" ] || { echo "Expected static preview directory: $worktree/$preview_dir" >&2; exit 66; }
git -C "$worktree" rev-parse --is-inside-work-tree >/dev/null 2>&1 || { echo "Refusing non-Git worktree." >&2; exit 65; }

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
image=${AGENT_PREVIEW_IMAGE:-agent-control-sandbox:local}
network=${AGENT_PREVIEW_NETWORK:-agent-control-preview-noegress}
prefix=${AGENT_PREVIEW_PREFIX:-agent-preview-task-}
case "$prefix" in
  agent-preview-task-) ;;
  agent-preview-p-*-task-)
    project=${prefix#agent-preview-p-}
    project=${project%-task-}
    case "$project" in *[!0-9a-f]*|'') exit 64 ;; esac
    [ "${#project}" -eq 32 ] || exit 64
    network="$network-p-$project"
    ;;
  *) exit 64 ;;
esac
task=$(basename "$worktree")
case "$task" in *[!a-zA-Z0-9_-]*|'') exit 64 ;; esac
case "$task" in
  task-*) name="$prefix${task#task-}"; filter="^/?$prefix" ;;
  *) [ "$prefix" = agent-preview-task- ] || exit 64
     name="agent-preview-$task"; filter="^/?$name\$" ;;
esac

docker network inspect "$network" >/dev/null 2>&1 || \
  docker network create --driver bridge \
    --opt com.docker.network.bridge.enable_ip_masquerade=false \
    "$network" >/dev/null
for existing in $(docker ps -aq --filter "name=$filter"); do
  docker rm -f "$existing" >/dev/null 2>&1 || true
done
if ! run_err=$(docker run -d --name "$name" --init --network "$network" --dns 127.0.0.1 --read-only \
  --cap-drop ALL --security-opt no-new-privileges=true --pids-limit 64 --memory 256m --cpus 1 \
  --user "$(id -u):$(id -g)" --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m \
  --publish "127.0.0.1:$port:4173" \
  --mount "type=bind,source=$worktree/$preview_dir,target=/workspace/dist,readonly" \
  --mount "type=bind,source=$root/docker,target=/opt,readonly" \
  --workdir /workspace "$image" python3 -B /opt/preview_server.py /workspace/dist 2>&1 >/dev/null); then
  printf '%s\n' "$run_err" | grep -v "Localhost DNS setting (--dns=127.0.0.1)" >&2 || true
  exit 1
fi
filtered_warn=$(printf '%s\n' "$run_err" | grep -v "Localhost DNS setting (--dns=127.0.0.1)" || true)
if [ -n "$filtered_warn" ]; then
  printf '%s\n' "$filtered_warn" >&2
fi

ready=0
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
  if curl -fsS "http://127.0.0.1:$port/" >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 0.1
done

if [ "$ready" -ne 1 ]; then
  echo "Preview container failed to respond on http://127.0.0.1:$port/" >&2
  docker logs "$name" >&2 || true
  exit 1
fi

ts_bin=""
if command -v tailscale >/dev/null 2>&1; then
  ts_bin=$(command -v tailscale)
elif [ -x /opt/homebrew/bin/tailscale ]; then
  ts_bin=/opt/homebrew/bin/tailscale
fi

ts_url=""
if [ -n "$ts_bin" ]; then
  ts_status=$("$ts_bin" serve status 2>/dev/null || true)
  if printf '%s\n' "$ts_status" | grep -q "127.0.0.1:$port"; then
    ts_url=$(printf '%s\n' "$ts_status" | grep -Eo 'https://[^[:space:]]+' | head -n 1 || true)
  fi
fi

echo "Preview: http://127.0.0.1:$port (container $name; localhost-only, outbound NAT disabled)"
if [ -n "$ts_url" ]; then
  echo "Telefon (Tailscale): $ts_url"
else
  echo "To open on a phone, enable this once on the Mac: tailscale serve --bg $port"
fi

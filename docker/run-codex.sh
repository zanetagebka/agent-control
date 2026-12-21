#!/bin/sh
set -eu

usage() { echo "Usage: $0 /absolute/path/to/worktree [--run-scope ID --worktree-access ro|rw [--attachments DIR] [--reply-file FILE] [--codex-home DIR]] -- codex [arguments]" >&2; exit 64; }
[ "$#" -ge 3 ] || usage
worktree=$1; shift
scope=
attachments=
reply_file=
codex_home=
if [ "$1" = "--run-scope" ]; then
  [ "$#" -ge 6 ] && [ "$3" = "--worktree-access" ] || usage
  scope=$2
  access=$4
  case "$scope" in ''|*[!0-9a-f]*) usage ;; esac
  [ "${#scope}" -eq 64 ] || usage
  case "$access" in ro|rw) ;; *) usage ;; esac
  shift 4
  if [ "$1" = "--attachments" ]; then
    [ "$#" -ge 4 ] && [ -d "$2" ] || usage
    attachments=$(cd "$2" && pwd -P)
    case "$attachments" in *','*|*'"'*) usage ;; esac
    shift 2
  fi
  if [ "$1" = "--reply-file" ]; then
    [ "$#" -ge 4 ] && [ -f "$2" ] && [ ! -L "$2" ] || usage
    reply_file=$2
    case "$reply_file" in /*) ;; *) usage ;; esac
    case "$reply_file" in *','*|*'"'*) usage ;; esac
    shift 2
  fi
  if [ "$1" = "--codex-home" ]; then
    [ "$#" -ge 4 ] && [ -d "$2" ] || usage
    codex_home=$(cd "$2" && pwd -P)
    case "$codex_home" in *','*|*'"'*) usage ;; esac
    shift 2
  fi
fi
[ "$#" -ge 2 ] && [ "$1" = "--" ] || usage
shift
[ -d "$worktree" ] || { echo "Worktree does not exist: $worktree" >&2; exit 66; }
worktree=$(cd "$worktree" && pwd -P)
git -C "$worktree" rev-parse --is-inside-work-tree >/dev/null 2>&1 || { echo "Refusing non-Git worktree." >&2; exit 65; }

image=${AGENT_CODEX_IMAGE:-agent-control-codex:local}
proxy_image=${AGENT_CODEX_PROXY_IMAGE:-agent-control-openai-proxy:local}
network=${AGENT_CODEX_NETWORK:-agent-control-codex-internal}
proxy=${AGENT_CODEX_PROXY_NAME:-agent-control-openai-proxy}
volume=${AGENT_CODEX_AUTH_VOLUME:-agent-control-codex-auth}
workspace_mount="type=bind,source=$worktree,target=/workspace"

interactive=false
attach_stdin=false
if [ "$#" -eq 1 ] && [ "$1" = "codex" ]; then
  if [ ! -t 0 ] || [ ! -t 1 ]; then
    echo "Interactive Codex requires a terminal on stdin and stdout." >&2
    exit 64
  fi
  interactive=true
  attach_stdin=true
  set -- codex --no-daemon
elif [ "${1:-}" = "codex" ] && [ "${2:-}" = "app-server" ]; then
  attach_stdin=true
fi

if [ -n "$scope" ]; then
  [ "$(git -C "$worktree" rev-parse --show-toplevel)" = "$worktree" ] &&
    [ -f "$worktree/.git" ] && [ ! -L "$worktree/.git" ] ||
    { echo "An isolated run requires a linked Git worktree root." >&2; exit 65; }
  case "$worktree" in *','*|*'"'*) echo "Unsupported character in Docker mount path." >&2; exit 65 ;; esac
  docker_client_version=$(docker version --format '{{.Client.Version}}')
  docker_client_major=${docker_client_version%%.*}
  case "$docker_client_major" in
    ''|*[!0-9]*) echo "Cannot determine Docker CLI version: $docker_client_version" >&2; exit 69 ;;
  esac
  # Docker 25 renamed the option that excludes nested mounts.
  if [ "$docker_client_major" -lt 25 ]; then
    bind_option="bind-nonrecursive=true"
  else
    bind_option="bind-recursive=disabled"
  fi
  workspace_mount="$workspace_mount,$bind_option"
  if [ "$access" = ro ]; then workspace_mount="$workspace_mount,readonly"; fi
  worktree_key=$(printf '%s' "$worktree" | git hash-object --stdin)
  volume="agent-codex-run-$scope"
  attempt_dir=$(mktemp -d)
  cidfile="$attempt_dir/container-id"
  git_pointer="$attempt_dir/git-pointer"
  git_placeholder="$attempt_dir/git-metadata"
  network_id=
  proxy_id=
  cleanup() {
    if [ -s "$cidfile" ]; then docker rm -f "$(cat "$cidfile")" >/dev/null 2>&1 || true; fi
    if [ -n "$proxy_id" ]; then docker rm -f "$proxy_id" >/dev/null 2>&1 || true; fi
    if [ -n "$network_id" ]; then docker network rm "$network_id" >/dev/null 2>&1 || true; fi
    rm -f "$cidfile" "$git_pointer"
    if [ -d "$git_placeholder" ]; then rmdir "$git_placeholder"; fi
    rmdir "$attempt_dir"
  }
  trap cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  case "$attempt_dir" in *','*|*'"'*) echo "Unsupported character in Docker mount path." >&2; exit 65 ;; esac
  # Codex resolves the worktree's gitdir when configuring sandbox permissions.
  mkdir "$git_placeholder"
  printf '%s\n' 'gitdir: /agc-git-metadata' > "$git_pointer"
  proxy="agc-codex-proxy-${attempt_dir##*.}"
  network_id=$(docker network create --internal "$proxy")
  network=$network_id
  proxy_id=$(docker run -d --name "$proxy" --cap-drop ALL --security-opt no-new-privileges=true --network bridge "$proxy_image")
else
  docker network inspect "$network" >/dev/null 2>&1 || docker network create --internal "$network" >/dev/null
  if docker inspect "$proxy" >/dev/null 2>&1; then docker start "$proxy" >/dev/null 2>&1 || true; else
    docker run -d --name "$proxy" --restart unless-stopped --cap-drop ALL --security-opt no-new-privileges=true --network bridge "$proxy_image" >/dev/null
  fi
fi
sleep 1
if ! docker inspect --format '{{.State.Running}}' "$proxy" 2>/dev/null | grep -qx true; then
  echo "OpenAI proxy container failed to start. Its logs follow:" >&2
  docker logs "$proxy" >&2 || true
  exit 70
fi
proxy_host=$proxy
if [ -n "$scope" ]; then
  docker network connect "$network" "$proxy_id"
  proxy_address=$(docker network inspect --format '{{range .Containers}}{{println .IPv4Address}}{{end}}' "$network")
  proxy_host=${proxy_address%%/*}
  if ! printf '%s\n' "$proxy_host" | grep -Eq '^([0-9]{1,3}\.){3}[0-9]{1,3}$'; then
    echo "Could not determine the proxy IPv4 address on the run network." >&2
    exit 70
  fi
else
  docker network inspect --format '{{range .Containers}}{{println .Name}}{{end}}' "$network" |
    grep -Fxq "$proxy" || docker network connect "$network" "$proxy"
fi

docker volume create "$volume" >/dev/null
session_mount="type=volume,source=$volume,target=/home/sandbox/.codex"
if [ -n "$scope" ]; then
  session_mount="$session_mount,volume-nocopy"
  docker run --rm --network none --user root --mount "$session_mount" "$image" \
    chown "$(id -u):$(id -g)" /home/sandbox/.codex
  set -- --name "agent-codex-worktree-$worktree_key" --cidfile "$cidfile" --dns 127.0.0.1 \
    --mount "type=bind,source=$git_pointer,target=/workspace/.git,readonly" \
    --mount "type=bind,source=$git_placeholder,target=/agc-git-metadata,readonly,$bind_option" \
    --mount "$workspace_mount" --workdir /workspace "$image" "$@"
  if [ -n "$attachments" ]; then
    set -- --mount "type=bind,source=$attachments,target=/task-attachments,readonly,$bind_option" "$@"
  fi
  if [ -n "$reply_file" ]; then
    set -- --mount "type=bind,source=$reply_file,target=/task-reply.txt,$bind_option" "$@"
  fi
  if [ -n "$codex_home" ]; then
    session_mount="type=volume,source=$volume,target=/agc-codex-home/sessions,volume-nocopy"
    set -- --env CODEX_HOME=/agc-codex-home \
      --mount "type=bind,source=$codex_home,target=/agc-codex-home,$bind_option" "$@"
  fi
else
  docker run --rm --user root --mount "$session_mount" "$image" sh -c "mkdir -p /home/sandbox/.codex && chown -R $(id -u):$(id -g) /home/sandbox/.codex"
  set -- --mount "$workspace_mount" --workdir /workspace "$image" "$@"
fi

set -- docker run --rm --init --interactive="$attach_stdin" --tty="$interactive" --network "$network" --read-only --cap-drop ALL --security-opt no-new-privileges=true \
  --pids-limit "${AGENT_SANDBOX_PIDS:-256}" --memory "${AGENT_SANDBOX_MEMORY:-2g}" --cpus "${AGENT_SANDBOX_CPUS:-2}" \
  --user "$(id -u):$(id -g)" --env HOME=/home/sandbox --env HTTPS_PROXY="http://$proxy_host:3128" --env HTTP_PROXY="http://$proxy_host:3128" --env NO_PROXY=localhost,127.0.0.1 \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=512m \
  --mount "$session_mount" "$@"
if [ -n "$scope" ]; then "$@"; else exec "$@"; fi

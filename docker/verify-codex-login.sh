#!/bin/sh
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
runner="$root/docker/run-codex.sh"
if ! server_version=$(docker info --format '{{.ServerVersion}}') || [ -z "$server_version" ]; then
  echo "The Docker server is unavailable." >&2
  exit 69
fi

scope_a=$(openssl rand -hex 32)
scope_b=$(openssl rand -hex 32)
probe=$(mktemp -d)
cleanup() {
  docker volume rm "agent-codex-run-$scope_a" "agent-codex-run-$scope_b" >/dev/null 2>&1 || true
  rm -rf "$probe"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

git init -q -b main "$probe/repo"
printf 'Codex isolated login probe\n' > "$probe/repo/README.md"
git -C "$probe/repo" add README.md
git -C "$probe/repo" -c user.name='Codex Login Probe' -c user.email=probe@example.invalid commit -qm Initial
git -C "$probe/repo" worktree add -q -b agent/login-a "$probe/worktree-a" HEAD
git -C "$probe/repo" worktree add -q -b agent/login-b "$probe/worktree-b" HEAD

run_a() { "$runner" "$probe/worktree-a" --run-scope "$scope_a" --worktree-access ro -- codex "$@"; }
run_b() { "$runner" "$probe/worktree-b" --run-scope "$scope_b" --worktree-access ro -- codex "$@"; }

check_logged_out() {
  status=0
  output=$("$@" login status 2>&1) || status=$?
  if [ "$status" -ne 1 ] || ! printf '%s\n' "$output" | grep -Fxq 'Not logged in'; then
    printf 'Expected a fresh Codex volume to be logged out (exit %s).\n%s\n' "$status" "$output" >&2
    return 1
  fi
}

check_logged_out run_a
"$runner" "$probe/worktree-a" --run-scope "$scope_a" --worktree-access ro -- sh -ceu '
  node -e "$1"
  exec codex login --device-auth
' probe '
const http = require("node:http");
const tls = require("node:tls");
const proxy = new URL(process.env.HTTPS_PROXY);
const server = "auth.openai.com";
const target = server + ":443";
const request = http.request({
    hostname: proxy.hostname, port: proxy.port, method: "CONNECT", path: target,
    headers: { Host: target },
});
request.setTimeout(8000, () => request.destroy(new Error("Timed out waiting for the proxy")));
request.on("error", (error) => {
    console.error("Proxy connection failed:", error.message);
    process.exitCode = 1;
});
request.on("connect", (response, socket) => {
    if (response.statusCode !== 200) {
        console.error("Proxy CONNECT to " + target + " returned HTTP " + response.statusCode);
        socket.destroy();
        process.exitCode = 1;
        return;
    }
    socket.setTimeout(0);
    const tunnel = tls.connect({ socket, servername: server }, () => {
        console.log("HTTPS tunnel to " + server + " verified.");
        tunnel.destroy();
    });
    tunnel.setTimeout(8000, () => tunnel.destroy(new Error("TLS handshake timed out")));
    tunnel.on("error", (error) => {
        console.error("TLS through the proxy failed:", error.message);
        process.exitCode = 1;
    });
});
request.end();
'
run_a login status
check_logged_out run_b
run_a exec --sandbox read-only --skip-git-repo-check 'Read README.md and reply with its text in one sentence.' </dev/null
printf '\nT03A OK: login persisted for run A, run B stayed logged out, and run A completed a Codex request.\n'

#!/bin/sh
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
runner="$root/docker/run-sandbox.sh"
demo=$(mktemp -d "${TMPDIR:-/tmp}/agent-sandbox-demo.XXXXXX")

echo "Creating disposable Git repository at: $demo"
git -C "$demo" init -q
git -C "$demo" config user.name "Sandbox verifier"
git -C "$demo" config user.email "sandbox-verifier@example.test"
printf '# Sandbox verification\n' > "$demo/README.md"
git -C "$demo" add README.md
git -C "$demo" commit -qm "Initial test repository"

echo "Building the sandbox image..."
docker build -t agent-control-sandbox:local -f "$root/docker/Dockerfile" "$root"

echo "Checking sandbox restrictions..."
"$runner" "$demo" -- /bin/sh -ceu '
  test "$(id -u)" -ne 0
  test ! -e /var/run/docker.sock
  if touch /etc/agent-control-write-test 2>/dev/null; then
    echo "Root filesystem was writable" >&2
    exit 1
  fi
  python3 -c "import sys, urllib.request;
try:
    urllib.request.urlopen(\"https://example.com\", timeout=3)
    sys.exit(1)
except Exception:
    sys.exit(0)"
  printf "sandbox wrote only here\n" > SANDBOX_PROOF.txt
'

test -f "$demo/SANDBOX_PROOF.txt"
test "$(git -C "$demo" status --porcelain)" = "?? SANDBOX_PROOF.txt"

echo "PASS: sandbox restrictions verified."
echo "Disposable test repository retained for inspection: $demo"

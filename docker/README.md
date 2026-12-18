# Docker sandbox

Build the image once on the machine that will execute agent tasks:

```sh
docker build -t agent-control-sandbox:local -f docker/Dockerfile .
```

Run one command in an existing Git worktree:

```sh
./docker/run-sandbox.sh /absolute/path/to/worktree -- npm test
```

Before using a real project, run the disposable verification. It creates a new Git repository under the system temporary directory, builds the image, and leaves the test directory behind so you can inspect it:

```sh
./docker/verify-sandbox.sh
```

It verifies that the container is non-root, cannot write its root filesystem, cannot see a Docker socket, cannot reach the external internet, and can only leave its proof file in the mounted test worktree.

Then verify the full controller path on another disposable repository:

```sh
./docker/verify-controller.sh
```

It creates a clean test repository, has the controller create an `agent/task-0001` worktree, then runs `python3 --version` inside the Docker sandbox. No model, token, commit, push, or merge is involved.

The runner intentionally gives the container only one writable bind mount: `/workspace`. It has no network other than the loopback interface, runs as the invoking non-root user, has a read-only root filesystem, drops Linux capabilities, gains no new privileges, and has CPU, memory, PID and temporary-storage limits.

`--network none` still leaves loopback available. A test web server and a browser started in the **same** sandbox can therefore use `http://127.0.0.1:<port>`, while no external site is reachable. A browser image is deliberately not included yet; it will be added only after this baseline works on the target host.

## Security boundary

This is defense in depth, not a claim that containers are a perfect security boundary. Do not mount the Docker socket, host home directory, SSH keys, `.env` files, GitHub App private key, or other repositories. Keep the GitHub App private key in the controller process outside the sandbox.

## Prepared Codex container

`codex/Dockerfile` pins a Codex CLI image. `run-codex.sh` mounts only one worktree and a named Docker volume for its future sign-in session; it never mounts the host home directory or host Codex credentials.

The agent container joins an internal Docker network. Its only possible network path is a proxy that accepts HTTPS destinations under `openai.com` and `chatgpt.com`; direct outbound access is unavailable. Build the images before using it:

```sh
docker build -t agent-control-codex:local -f docker/codex/Dockerfile docker/codex
docker build -t agent-control-openai-proxy:local -f docker/codex/proxy.Dockerfile docker/codex
```

The first interactive `./docker/run-codex.sh /absolute/path/to/worktree -- codex login` will use the named session volume and start the official ChatGPT sign-in. Do this only after reviewing the setup. These scripts neither use nor store an API key.

For managed runs, the controller builds the runner arguments from the saved permission snapshot. Each run uses its own Codex session volume, and each container launch creates a temporary internal network and model proxy. A read-only worktree stays read-only at the mount, while the Codex session volume stays writable. When a project has a saved Codex connection, the worker supplies that connection to each run through a temporary Codex home.

The managed container sees a read-only `.git` pointer to an empty directory inside the container. Codex uses this path to set up filesystem permissions. Git operations that need the repository metadata run on the host through the controller.

With the Codex and proxy images built, run `AGC_TEST_DOCKER=1 python3 -m unittest tests.test_codex_isolation -v` to verify the two worktree mounts and separate session volumes on Docker. The test uses temporary worktrees and needs no Codex login.

Run `sh docker/verify-codex-login.sh` to check authentication in a managed run. Complete the device sign-in in your browser when prompted. The probe checks that a new container using the same volume can make a Codex request and that a second run starts logged out. It removes both test volumes on exit.

## Prepared Antigravity (`agy`) runner

`run-agy.sh` runs Google's Antigravity CLI (`agy`) inside an isolated task worktree using macOS's native Seatbelt terminal sandbox (`--sandbox`) and the session-scoped policy in `agy-sandbox-settings.json` (`--settings`). It refuses non-Git directories and refuses to run directly on `main` or `master`.

```sh
./docker/run-agy.sh /absolute/path/to/worktree --
./docker/run-agy.sh /absolute/path/to/worktree -- -p "Inspect the current task files"
```

`agy-sandbox-settings.json` applies only to the launched session (never overwriting `~/.gemini/antigravity-cli/settings.json`): it disables non-workspace file access, runs commands in the offline terminal sandbox (`proceed-in-sandbox`), pauses for human review on any unsandboxed command request, and explicitly denies `git push`, `git merge`, branch switches to `main`, `docker`, and `.env` writes.

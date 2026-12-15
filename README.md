# Agent Control (`agc`)

A lightweight, **zero-dependency Python 3** controller for safely steering AI coding agents (**Google Antigravity `agy`** and **OpenAI `codex`**) on your local machine — designed to work comfortably from your phone via **Tailscale** and **Herdr** without exposing ports to the public internet or giving an agent unrestricted access to your `main` branch.

Every task runs inside its own isolated Git worktree, previews run read-only on `127.0.0.1` with outbound internet cut off, verification checks execute inside an offline Docker container, and nothing touches `main` until you explicitly approve it.

---

## How It Works

```text
Phone (Herdr terminal + Mobile Browser)
  │
  │  Private Tailscale tailnet (no open router ports, no public relay)
  ▼
Host Machine (macOS / Linux)
  ├── Herdr session ──▶ agc CLI (pure Python 3 stdlib, 0 external packages)
  │                       │
  │                       ├── 1. Creates isolated Git worktree (.agent-sandbox/worktrees/task-XXXX)
  │                       ├── 2. Runs coding agent inside a strict sandbox:
  │                       │      • Antigravity (`agy --sandbox` OS Seatbelt/namespaces + deny rules)
  │                       │      • Codex (read-only Docker + internal network + Squid allowlist proxy)
  │                       ├── 3. Streams live tool progress (reads, edits, spinner, tab title)
  │                       ├── 4. Serves read-only static preview on 127.0.0.1:4173 (no outbound NAT)
  │                       └── 5. On `agc ok`: runs offline Docker check (`--network none`)
  │                              and performs a guarded `git merge --ff-only` into clean `main`
  │
  └── Tailscale Serve (tailnet-only HTTPS) ──▶ proxies 127.0.0.1:4173 to your phone browser
```

### Safety Boundaries

1. **Isolated Git worktrees per task:**
   Attaching a repository adds `.agent-sandbox/` to `<repo>/.git/info/exclude` (never polluting `git status` or commits). Each task gets a dedicated checkout under `<repo>/.agent-sandbox/worktrees/task-XXXX` on branch `agent/task-XXXX`. Your `main` checkout remains untouched while the agent works.
2. **Scoped agent sandboxes (`agy` and `codex`):**
   - **Antigravity (`docker/run-agy.sh` + `docker/agy-sandbox-settings.json`):** Refuses to run on `main`/`master`, enables native OS sandboxing (`--sandbox`: macOS Seatbelt / Linux namespaces), disables file access outside the task worktree (`allowNonWorkspaceAccess: false`), blocks reading and writing `<worktree>/.env`, denies shell file-browsing/escape commands (`ls`, `cat`, `find`, `grep`, `rg`, `cd`, `..`, `/Users/...`), and enforces hard `deny` rules on `git commit`, `git merge`, `git push`, branch switches to `main`, and `docker`. Settings are passed per session (`--settings`) without overwriting your global `~/.gemini/antigravity-cli/settings.json`.
   - **Codex (`docker/run-codex.sh` + `docker/codex/`):** Runs non-root with a read-only root filesystem, dropped Linux capabilities, a dedicated Docker auth volume (never mounting your host `$HOME`), and an `--internal` Docker network whose only exit is a Squid proxy restricted to `HTTPS` (`443`) for `.openai.com` and `.chatgpt.com`.
3. **Offline verification container (`docker/run-sandbox.sh`):**
   Before a task can be merged, `agc` runs a check command inside a disposable container with `--network none`, `--read-only`, `--cap-drop ALL`, `no-new-privileges`, PID/CPU/memory caps, and only the task worktree mounted.
4. **Localhost-only, no-egress preview (`docker/run-preview.sh` + `docker/preview_server.py`):**
   Static builds (`<worktree>/dist`) are served read-only by a minimal Python HTTP server (`X-Content-Type-Options: nosniff` and strict path-traversal protection) inside a read-only container on a bridge with `enable_ip_masquerade=false` and `--dns 127.0.0.1`, published exclusively to `127.0.0.1:4173`. Pair with `tailscale serve` (never public `funnel`) to inspect the UI from your phone.
5. **Guarded human merge & automatic cleanup (`agc ok` / `agc drop` / `agc clean`):**
   Merging is never automatic. When you run `agc ok`, the controller runs the offline Docker check, verifies that the main repository is still on `main`, has a clean working tree, and has not advanced past the task's `baseCommit`, commits the task branch, merges with `git merge --ff-only`, stops any running Docker preview/proxy containers, and removes the isolated Git worktree and `agent/task-*` branch. It never pushes to a remote.
6. **Locked phone terminal (`agc shell` / `agc-shell`):**
   Replacing raw `zsh` in your Herdr mobile pane (`exec agc shell` or `default_shell = "~/.local/bin/agc-shell"`) pins the terminal session to the attached repository and disables `cd`, shell commands (`ls`, `rm`, `/bin/zsh`), repository switching (`repo`), and `--` raw flag injection.

### Task State Machine

```text
queued ──▶ planned ──▶ sandbox_ready ──▶ awaiting_approval ──▶ merged / accepted
                            ▲                   │
                            └─── resume ◀── changes_requested
                                         (from awaiting_approval or sandbox_failed)
```

Requesting changes (`agc fix ...` or `changes` + `resume`) keeps the exact same worktree and conversation context open for follow-up iterations.

---

## Requirements

- **Python 3.11+** (standard library only — no `pip install` or `.venv` needed)
- **Git**
- **Docker** (Docker Desktop on macOS or Docker Engine on Linux)
- At least one supported coding agent:
  - **Google Antigravity CLI (`agy`)** signed in locally, and/or
  - **OpenAI Codex CLI** (built via `docker/codex/Dockerfile`)
- *(Optional, for phone control)* **Tailscale** and **Herdr** on your computer and phone

---

## Installation & Initial Setup

1. **Build the local Docker sandbox image** (used for offline checks and static previews):
   ```sh
   cd agent-control-mvp
   docker build -t agent-control-sandbox:local -f docker/Dockerfile .
   ```

2. *(Optional)* Verify the Docker and controller isolation boundaries on disposable temporary repositories:
   ```sh
   ./docker/verify-sandbox.sh
   ./docker/verify-controller.sh
   ```

3. **Install the global `agc` shortcut** (creates `~/.local/bin/agc` and ensures `~/.local/bin` is in `~/.zshrc`):
   ```sh
   ./bin/agc install
   source ~/.zshrc
   ```

4. **Set up a clean target Git repository** (must have at least one initial commit on `main`):
   ```sh
   agc setup /absolute/path/to/your-project
   agc status
   ```
   `agc setup` detects Python, Node, Rust, and Go projects, proposes an offline test command, and detects static output directories such as `dist/`, `build/`, `out/`, or `public/`. Override an uncertain detection explicitly:
   ```sh
   agc setup /absolute/path/to/your-project --test "npm run check" --preview-dir build
   ```
   Project settings live in the controller state and are never committed to the target repository. Dynamic server previews, databases, and unsupported runtimes remain project-specific; use their own safe local preview workflow.

5. *(Optional, for private phone previews)* Expose `127.0.0.1:4173` inside your private Tailscale tailnet:
   ```sh
   tailscale serve --bg 4173
   tailscale serve status
   ```
   *(Disable anytime with `tailscale serve --https=443 off` or `tailscale serve reset`.)*

---

## How to Use It

### Daily Workflow (Phone-Friendly `agc` Commands)

After initial setup, the `agc` shortcuts require **no file paths, no task IDs, and no quotation marks** — making them comfortable to type on a phone screen in Herdr:

1. **Start a task (pick either style):**
   - **One-shot instruction (creates worktree, runs agent with live streaming progress, records diff, and switches preview on port `4173`):**
     ```sh
     agc do add a button to clear today checkmarks
     ```
   - **Interactive chat session inside an isolated worktree:**
     ```sh
     agc chat
     ```
     *(Or pass an opening message: `agc chat add a button to clear today checkmarks`. When you exit `/exit`, run `agc preview` to refresh port `4173`.)*

2. **Watch live progress & inspect the result:**
   - While `agc do` or `agc fix` runs, `agc` streams each file read (`🔎`), edit (`✏️`), and command (`⚙️`) in real time alongside an elapsed-time spinner and terminal title updates.
   - Refresh your private Tailscale URL on your phone to test the live app visually.
   - Inspect the exact code diff in the terminal if needed:
     ```sh
     agc diff
     ```

3. **Iterate or finish:**
   - **Request follow-up changes in the same worktree:**
     ```sh
     agc fix make the spacing above the button smaller
     ```
   - **Approve, run offline Docker verification, and fast-forward merge into `main`:**
     ```sh
     agc ok
     ```
   - **Discard the experiment without touching `main`:**
     ```sh
     agc drop
     ```

### Locking the Herdr Phone Terminal (`agc shell`)

If you leave a normal `zsh` prompt open in Herdr, typing `cd ..` from your phone can navigate outside your project folder. To lock the terminal pane strictly to the attached project with **no raw shell access**:

- **Per-pane in Herdr (replaces the `zsh` process in-place so exiting closes the pane instead of returning to `zsh`):**
  ```sh
  exec agc shell --keep-open
  ```
- **Or globally for new Herdr panes in `~/.config/herdr/config.toml`:**
  ```toml
  [terminal]
  default_shell = "/Users/your-user/.local/bin/agc-shell"
  ```

Inside `agc shell`, you don't even need the `agc` prefix (`do ...`, `fix ...`, `diff`, `preview`, `ok`, `drop`, `status`, `chat`). Use `agent` to see which coding agent the active task uses, or `agent agy` / `agent codex` to switch it. Commands like `cd ..`, `ls`, `/bin/zsh`, or switching `repo` are blocked.

### Using Codex Instead of Antigravity

Tasks default to `agy`. To build and use the isolated Codex container + OpenAI Squid proxy:

```sh
docker build -t agent-control-codex:local -f docker/codex/Dockerfile docker/codex
docker build -t agent-control-openai-proxy:local -f docker/codex/proxy.Dockerfile docker/codex

# Run a task with Codex (or switch an existing task):
agc do --agent codex inspect layout spacing
agc agent task-0001 codex
```

`agc` runs Codex with a `workspace-write` sandbox. In headless `exec` mode, Codex uses its non-interactive approval behavior. The outer Docker container remains read-only except for the one mounted task worktree; Codex cannot see the host or other repositories.

On first use, sign in to the isolated Docker session volume. When controlling the Mac remotely from a phone, use device login rather than the localhost callback flow:

```sh
./docker/run-codex.sh /absolute/path/to/task-worktree -- codex login --device-auth
```

---

## Command Reference

### High-Level Shortcuts (`agc`)

| Command | Description |
| --- | --- |
| `agc help [cmd]` | Show general or subcommand help (no `--` needed on mobile keyboards). |
| `agc setup [path] [--test CMD] [--preview-dir DIR]` | Attach a project and detect its test command and static preview directory. |
| `agc repo PATH` | Register a local repository and make it the selected project. |
| `agc projects` | List registered repositories and their IDs. `*` marks the selected project. |
| `agc project PROJECT_ID` | Select a registered project by ID. |
| `agc status` | Show attached repository, current active task, and recent tasks. |
| `agc tasks` | List all tasks with status, agent, short description, and touched-file hints. |
| `agc show [id]` | Inspect a task's description, follow-up notes, changed files, and event history (accepts `8` or `task-0008`). |
| `agc switch [id]` / `agc use [id]` | Switch the active task worktree (e.g. `switch 6` or `use 6`, optional `--preview`; omit `id` to list open worktrees). |
| `agc sync [id] [--resolve]` / `agc rebase` | Rebase a task worktree onto a newer `main` (`--resolve` uses the agent if Git hits a merge conflict). |
| `agc chat [--agent agy\|codex] [prompt...]` | Open or reopen an interactive agent chat inside an isolated worktree. |
| `agc do [--agent agy\|codex] [--port 4173] [--no-preview] <prompt...>` | Create/reuse clean worktree, run prompt with live progress, generate diff, and update preview. |
| `agc fix [--agent agy\|codex] [--port 4173] [--no-preview] <note...>` | Continue work in the active task's worktree and refresh diff + preview. |
| `agc preview [task-id] [--port 4173]` | Serve `<worktree>/dist` read-only on `127.0.0.1:<port>`. |
| `agc diff [task-id]` | Print `git status` and unified diff against the task's `baseCommit`. |
| `agc ok [task-id]` | Run offline Docker check, fast-forward merge into clean `main`, and clean up the worktree, branch, and Docker containers. |
| `agc drop [task-id]` | Reject the task (`main` untouched) and clean up its worktree, branch, and Docker preview container. |
| `agc clean` | Sweep any leftover worktrees, branches, and Docker containers from previously finished tasks. |
| `agc shell [--repo PATH] [--keep-open]` | Launch a locked REPL pinned to the attached repository (`cd` and raw shell commands disabled). |
| `agc install` | Create/update the `~/.local/bin/agc` and `~/.local/bin/agc-shell` symlinks. |

Task IDs are local to the selected project. Two projects may each have a `task-0001`. An open `agc shell` stays pinned to its project when another terminal switches the default project. Existing single-project state is registered in place on first use. To keep previews from two projects open at once, use different local ports, for example `agc preview --port 4174` for the second project.

### Low-Level Plumbing Commands (JSON Output)

For scripting or step-by-step inspection, every underlying state transition is also available directly:

```sh
agc init
agc repo /absolute/path/to/clean/repository
agc new [--agent agy|codex] "Task description"
agc agent task-0001 <agy|codex>
agc plan task-0001
agc run task-0001
agc agent-cmd task-0001
agc launch task-0001 [--agent agy|codex] [-- extra-args...]
agc sandbox task-0001 -- python3 -m unittest
agc review task-0001
agc changes task-0001 "Follow-up note"
agc resume task-0001
agc accept task-0001
agc approve task-0001
agc reject task-0001
agc list
```

State and task logs are stored under `<project>/.agent-control/` by default (override anytime via `AGENT_CONTROL_HOME`).

---

## Project Layout & Tests

```text
agent-control-mvp/
├── agent_control/
│   ├── cli.py                  # argparse CLI (phone shortcuts + JSON plumbing commands)
│   ├── controller.py           # Worktree lifecycle, state machine, guarded fast-forward merge
│   └── progress.py             # Live NDJSON stream formatter and TTY spinner for agy
├── bin/
│   ├── agc                     # Short CLI entrypoint
│   ├── agc-shell               # Locked REPL entrypoint (for Herdr default_shell)
│   └── agent-control           # Full-name CLI entrypoint
├── docker/
│   ├── Dockerfile              # Offline sandbox & preview image (Node 22 + Python 3 + Git)
│   ├── agy-sandbox-settings.json
│   ├── preview_server.py       # Read-only static file server with path-traversal protection
│   ├── run-agy.sh              # Antigravity OS-sandboxed runner
│   ├── run-codex.sh            # Codex Docker + internal Squid proxy runner
│   ├── run-preview.sh          # Localhost-only, no-egress preview container runner
│   ├── run-sandbox.sh          # Offline (--network none) command runner
│   ├── verify-controller.sh    # End-to-end disposable repository verification
│   ├── verify-sandbox.sh       # Container boundary verification
│   └── codex/                  # Codex Dockerfile and Squid allowlist proxy config
└── tests/                      # Python unittest suite
```

Run the test suite:

```sh
python3 -m unittest discover -s tests -v
```

---

## License

Released under the [MIT License](LICENSE).

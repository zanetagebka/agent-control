# Agent Control (`agc`)

Agent Control lets you supervise coding agents on your computer from your phone. The Python CLI uses the standard library and supports Google Antigravity (`agy`) and OpenAI Codex (`codex`). Use the CLI locally or through Herdr. The optional web app adds a private phone interface over Tailscale.

Agent tasks use dedicated Git worktrees. The controller runs verification checks inside offline Docker containers and requires explicit approval before merging into `main`.

---

## How It Works

```text
Phone (Herdr terminal or mobile browser)
  │
  │  Private Tailscale tailnet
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
  ├── Tailscale Serve ──▶ FastAPI + PWA at 127.0.0.1:8765
  │                       ├── Projects and tasks from the local controller
  │                       └── Run state and events from PostgreSQL
  └── Tailscale Serve ──▶ optional preview at 127.0.0.1:4173 on a separate hostname
```

### Safety Boundaries

1. **Isolated Git worktrees per task:**
   Each task gets a checkout from a committed Git revision under `<repo>/.agent-sandbox/worktrees/` and a branch named from its description, such as `agent/task-implement-toolbar`. If that branch already exists, the controller adds a unique suffix. The controller excludes `.agent-sandbox/` through `.git/info/exclude`. Uncommitted edits and untracked files in your original checkout stay there.
2. **Scoped agent sandboxes (`agy` and `codex`):**
   - **Antigravity (`docker/run-agy.sh` + `docker/agy-sandbox-settings.json`):** Refuses to run on `main`/`master`, enables native OS sandboxing (`--sandbox`: macOS Seatbelt / Linux namespaces), disables file access outside the task worktree (`allowNonWorkspaceAccess: false`), blocks reading and writing `<worktree>/.env`, denies shell file-browsing/escape commands (`ls`, `cat`, `find`, `grep`, `rg`, `cd`, `..`, `/Users/...`), and enforces hard `deny` rules on `git commit`, `git merge`, `git push`, branch switches to `main`, and `docker`. Settings are passed per session (`--settings`) without overwriting your global `~/.gemini/antigravity-cli/settings.json`.
   - **Codex (`docker/run-codex.sh` + `docker/codex/`):** Runs non-root with a read-only root filesystem, dropped Linux capabilities, a Docker volume for Codex session data, and an internal network with an HTTPS proxy restricted to OpenAI and ChatGPT domains. The managed runner gives each run its own session volume and enforces the saved worktree access setting when it mounts the checkout.
3. **Offline verification container (`docker/run-sandbox.sh`):**
   The configured offline checks run in a disposable container with `--network none`, a read-only root filesystem, dropped capabilities, `no-new-privileges`, and PID, CPU, and memory limits. The container gets a read-only copy of the task files. Git metadata and repository history stay on the Mac.
4. **Localhost-only, no-egress preview (`docker/run-preview.sh` + `docker/preview_server.py`):**
   Static builds (`<worktree>/dist` by default) are served read-only by a Python HTTP server inside a read-only container with outbound NAT disabled. The preview listens on `127.0.0.1:4173` by default. Give it a separate hostname from the panel when making both available through private Tailscale Serve.
5. **Guarded human merge & automatic cleanup (`agc ok` / `agc drop` / `agc clean`):**
   When you explicitly run `agc ok`, the controller verifies the current review and runs the configured offline Docker checks on a read-only copy if review is still pending. Reviews record skipped checks when none are enabled. The controller checks the branch, working tree, and base commit before fast-forwarding `main` to the verified commit. After a successful merge it normally removes the task worktree, branch, and preview resources. If it detects an edit during the merge, it keeps the task worktree.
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

## Phone app

The web app supports owner sign-in, project registration, task submission, task and run inspection, and per-agent permissions. Use the CLI to run verification checks and approve merges.

Run `agc review TASK_ID` on the Mac to create a snapshot. To inspect it in Safari, sign into the panel and open `/api/v1/tasks/PROJECT_ID:TASK_ID/review` on the same host. The response includes `review_version`, the diff and new files, offline check results, and `can_accept`. An edit after review marks the snapshot stale. Find the project ID with `agc projects`.

### Home

**Home** shows whether the app can reach your Mac, the time of its last successful synchronization, and a **Check connection** button. If the connection drops, check Tailscale on both devices.

### Sessions

**Sessions** lists conversations with their project names. Under **New session**, choose a project and send a message to start a conversation. You can optionally attach an existing task before sending. With no attached task, the first message creates a task for the session automatically. **Send message** queues a Codex turn. The session reports when the message is queued, when Agent Control creates the task worktree and sandbox, and when Codex is working or finished. The first turn creates a separate Git worktree. Follow-ups use the same worktree and start a fresh isolated run with a new permission snapshot. Each run receives the current message, the task description, and excerpts from up to five recent completed turns. When you attach a task that already has run history, its earlier replies are visible in the conversation. Agent Control keeps the full recorded messages available in the session and lets you load older messages on demand. Sessions open at the latest message and keep your reading position when you scroll up. Use the down arrow to return to the newest messages. **Close session** removes the conversation from Inbox and moves it to the **Closed** filter. **Reopen session** restores it. **Delete session** removes the session and releases its task for attachment to another session. The task, worktree and run history are kept. Wait for the current turn to finish before closing or deleting a session. Once a task has a configured static build, use **Start preview** to serve its output read-only from that task's worktree, then select **Open preview**. The preview URL must use a separate private HTTPS origin configured through `AGC_PREVIEW_ORIGIN`, routed to the host's local preview port `4173`. A different HTTPS port on the Mac's Tailscale hostname works for testing. For a permanent setup, use a separate private hostname from the panel.

### Inbox

**Inbox** shows unread replies separately from sessions that need action. The navigation badge counts open decisions, failed turns and turns with an unknown outcome. Open a session to read its reply or inspect a failed or unknown result. An open decision stays in Inbox until it is answered or becomes stale. The experimental questions pilot lets you tap an answer button in the session on your phone. On the Mac, start the panel with `AGC_CODEX_QUESTIONS=1 ENV_WORKING_FOLDER="$HOME/development" ./bin/agc-web`. The pilot uses the direct worker and the project's existing Codex connection. If you have configured `AGC_HERDR_CORE`, unset it for this pilot. A question holds the current turn for up to 15 minutes. The worker starts no other turn while waiting. A read-only turn can also request **Worktree write access**. Choose **Continue without write access** or **End this turn**. If you enable worktree write access for Codex in **Agents**, the decision card shows that write access is ready for new turns. End the read-only turn and explicitly send a new message to use it. The request never changes the agent settings.

### Projects

**Projects** lists repositories registered on the Mac. Use **Add project** to browse the directory the host owner approved with `ENV_WORKING_FOLDER`. Open a Git checkout and confirm **Add project** to register it. The picker can register a checkout with local edits. Registration saves its location in the controller, and later tasks use a separate worktree based on committed files.

Select a project to see its tasks and filter them by status. Open a task to see its status, last update, and latest managed run. Expand **Technical events** for the task's event history. Once you reach the end of the history, the open panel receives new events and updates the run status. If the connection drops, it resumes after the last received event. Projects registered with the local CLI share the same list. To make both interfaces see the same registry, run them with the same `AGENT_CONTROL_HOME`.

Choose **New task** inside a project, enter a description, and optionally attach up to five files totaling 10 MiB. **Save task** opens the saved task. Its description and attachments stay in the project until you explicitly select **Start task**. Starting queues Codex and the worker creates a fresh worktree from the registered checkout's current commit. Attachments stay outside Git and are available to the isolated agent read-only at `/task-attachments`. Agent roles and provider selection are planned.

For a trusted private repository, open **Project Codex connection**, confirm that the repository is private, then select **Connect Codex**. Follow the link and enter the displayed code on OpenAI’s sign-in page from your phone. The account or workspace must allow device-code sign-in. Each project has its own saved sign-in and queued tasks wait until its connection is available. If Codex can no longer renew the saved session, use **Reconnect Codex** from the same project. Keep the launcher running and the Mac connected to Tailscale. [Codex App Server device flow](https://learn.chatgpt.com/docs/app-server#3b-log-in-with-chatgpt-device-code-flow) · [Codex authentication for trusted private runners](https://learn.chatgpt.com/docs/auth/ci-cd-auth)

Open an existing queued Codex task and choose **Start task** if it has no managed run yet.

The **Conversation** section shows the Codex reply from a completed managed run. Follow-up messages remain available in an interactive CLI session.

Use **Close task** to preserve the task and its history under the **Closed** status. **Delete task** removes it from the project view after confirmation. The Mac retains existing worktrees and run history. Either action cancels a queued run, including a task waiting for its project connection. Wait for an active run to finish before archiving its task.

Open a closed task and choose **Reopen task** to restore its previous status and history. Restart a stopped run explicitly.

If a run failed or was stopped before the worktree was created, choose **Retry task** in its details. Agent Control keeps the original run in the history and schedules a fresh sandbox with the task's attachments.

### Agents

**Agents** shows the settings for each registered agent. **Write to the task worktree** defaults to off. Switch it on and select **Save permissions** to let that agent edit files in its assigned worktree on future managed runs. Unrestricted network access is unavailable. Each existing run keeps the permissions captured when it was created.

The roadmap includes [role-based agent profiles](FUTURE_PLANS.md#role-based-agent-profiles), with custom profiles and a catalog for roles such as implementer, reviewer, and planner.

### Set up the phone app

On the Mac, have Python 3.11 or newer, Node.js 22.12 or newer, and the Tailscale CLI available. Connect both the Mac and iPhone to your private tailnet with HTTPS enabled. From the repository root, run:

```sh
ENV_WORKING_FOLDER="$HOME/development" ./bin/agc-web
```

Choose the absolute directory you want **Projects → Add project** to browse. The launcher installs missing web dependencies, builds the PWA, and asks for a password on the first launch. Open the HTTPS address it prints in Safari on the iPhone and sign in.

On a personal device, select **Keep me signed in for 30 days** on the sign-in form. The remembered session survives an API restart and expires 30 days after sign-in. Use **Sign out** to end it early.

The launcher uses the database specified by `AGC_POSTGRES_DSN` when that variable is set. Keep using that setting to preserve access to your existing task history. Otherwise, the launcher uses the PostgreSQL server tools on your PATH or from Postgres.app to start a cluster at `.agent-control/web-postgres`. The cluster keeps its data between launches and listens only on a private Unix socket. If you set `AGENT_CONTROL_HOME`, the cluster lives under that directory.

Keep the terminal open while using the app. The launcher starts the worker with the same database and host ID as the API. Install Codex CLI on the Mac, start Docker, and build the [Codex and proxy images](docker/README.md) before submitting tasks. Set `AGC_HERDR_CORE` to an absolute path to the Herdr Core executable if you want to view runs in Herdr. **Ctrl+C** stops the API, worker, and any PostgreSQL or Tailscale Serve processes started by the launcher. If the Mac's Tailscale hostname already serves a preview or has Funnel enabled, the launcher stops and reports the conflict. It can reuse a matching private panel route.

<details>
<summary>Manual setup</summary>

To start the services individually with an existing PostgreSQL database, build the frontend and install the optional web dependencies from the repository root.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[web]'
npm --prefix web ci
npm --prefix web run build
```

In the terminal you use to run the API, set the exact HTTPS origin assigned to the panel in your tailnet, the database connection, and the absolute path you approve for project browsing. Replace the example origin and database name with your own values. The password command prompts for your password and stores its hash on the Mac. Run that command once, or again when changing the password.

```sh
export AGC_WEB_ORIGIN='https://agent-control.example.ts.net'
export AGC_POSTGRES_DSN='postgresql://127.0.0.1:5432/agent_control'
export ENV_WORKING_FOLDER="$HOME/development"
export AGC_HOST_ID='my-mac'
.venv/bin/python -m agent_control.web_password
.venv/bin/python -m agent_control.web
```

The API applies the database migrations at startup and listens on `127.0.0.1:8765`. For manual startup, run `.venv/bin/python -m agent_control.worker work` in another terminal with the same `AGC_POSTGRES_DSN`, `AGC_HOST_ID`, and `ENV_WORKING_FOLDER` to process submitted tasks. On the panel's hostname, check the existing Tailscale mappings and configure a private HTTPS proxy to the API.

```sh
tailscale serve status
tailscale serve --bg --https=443 http://127.0.0.1:8765
```

Open `AGC_WEB_ORIGIN` in Safari on the iPhone. Sign in with the password you set on the Mac, then open **Projects → Add project**.

</details>

### Run a managed task from the Mac

Use this standalone workflow to queue a CLI task in an existing PostgreSQL database. The selected project must be inside `ENV_WORKING_FOLDER`. To show its run in the phone app, share `AGC_POSTGRES_DSN` and `AGENT_CONTROL_HOME`. To let the web launcher process it, share `AGC_HOST_ID` and skip the standalone `work` command below. Run one worker per controller directory.

```sh
export AGC_POSTGRES_DSN='postgresql://127.0.0.1:5432/agent_control'
export ENV_WORKING_FOLDER="$HOME/development"
export AGC_HOST_ID='my-mac'
./bin/agc projects
./bin/agc project PROJECT_ID
./bin/agc new --agent codex "Read the README and summarize it"
.venv/bin/python -m agent_control.worker enqueue PROJECT_ID TASK_ID
.venv/bin/python -m agent_control.worker work --once
```

Replace `PROJECT_ID` and `TASK_ID` with the IDs printed by the CLI. The terminal prints a Codex device sign-in prompt for each run's own sandbox. After sign-in, the worker executes the task using the permissions captured when it entered the queue. Omit `--once` to poll for more jobs. The worker runs independently of the phone connection. On restart, interrupted runs are marked `outcome_unknown` and their worktrees remain available for inspection in `agc diff TASK_ID`. Submit a fresh task if you decide to run the instruction again.

To view the run in Herdr, use a local Herdr Core with access to the same Docker daemon and images as the worker. Complete device sign-in in the worker's terminal. The worker prints the address of the task terminal and records it in the run's technical events. Use that address with `herdr-core read` to inspect the output. The current pilot executes the initial instruction in headless mode. Interactive messaging is planned. [Herdr Core CLI reference](https://github.com/herdrdev/herdr-core/blob/v0.1.23/docs/commands.md)

```sh
.venv/bin/python -m agent_control.worker work --once --herdr "$HOME/.local/bin/herdr-core"
```

With Docker and the images running, verify the queue, isolated runner and Herdr binding using a test database and a disposable Git repository. The test creates a separate PostgreSQL schema, mocks device sign-in and reads a fixture file in the actual container. It runs without a Codex account or a hosted model request. Remove the `AGC_TEST_HERDR` line to run the same probe directly in the terminal.

```sh
AGC_TEST_POSTGRES_DSN='postgresql://127.0.0.1:5432/agent_control_test?connect_timeout=3' \
  AGC_TEST_WORKER_DOCKER=1 \
  AGC_TEST_HERDR="$HOME/.local/bin/herdr-core" \
  .venv/bin/python -m unittest tests.test_postgres.PostgresStoreTests.test_worker_executes_sandboxed_probe_in_a_disposable_repository -v
```

### Web security rules

| Boundary | Behaviour |
| --- | --- |
| Network | The API binds to loopback. Use private Tailscale Serve for phone access and reserve a separate hostname for agent previews. |
| Owner session | The panel requires a password over HTTPS. The Mac stores a salted scrypt password hash. The browser holds a secure, HttpOnly, SameSite=Strict cookie. By default the session expires after 12 hours or at API restart. An opt-in remembered session lasts 30 days and is stored as a token digest with an expiry in the private controller directory. Signing out revokes the token. Applying a new owner password by restarting the API invalidates remembered sessions. Repeated failed sign-ins are throttled. |
| Project picker | The Mac owner defines `ENV_WORKING_FOLDER`. Browsing and registration accept relative selections and open directories without following symlinks. Registration requires an authenticated session and a matching request origin. Task reads resolve a project ID through the host registry. |
| Agent access | A managed run uses the assigned worktree and saved permissions. The project's worktree is the sandbox boundary. The owner uses the broader browsing directory to select repositories. |
| Project sign-in | The owner starts a device sign-in from an authenticated panel session. The one-time code is visible to that session. The Mac stores credentials in a private directory for that project. The run uses a temporary copy and returns updated credentials under the same project’s lock. |
| Permission changes | Saving requires an authenticated session and the panel's exact origin. A version check prevents a stale page from overwriting newer settings. A retried save reuses the same request key. |
| Review and merge | An owner must explicitly approve changes. The controller checks the branch and worktree and runs verification offline before merging. General terminal access, deployment, and Git push are outside the web interface. |
| Data handling | The PWA caches static app files. API responses use `Cache-Control: no-store`. Hosted Codex can send prompts and selected project context to its provider. |

See [SECURITY.md](SECURITY.md) for security reporting and [FUTURE_PLANS.md](FUTURE_PLANS.md) for local models, additional agents, and project-scoped skills.

---

## CLI requirements

- **Python 3.11+** (standard library only — no `pip install` or `.venv` needed)
- **Git**
- **Docker** (Docker Desktop on macOS or Docker Engine on Linux)
- At least one supported coding agent:
  - **Google Antigravity CLI (`agy`)** signed in locally, and/or
  - **OpenAI Codex CLI** (built via `docker/codex/Dockerfile`)
- *(Optional, for the terminal workflow on your phone)* **Tailscale** and **Herdr** on your computer and phone

---

## Installation & Initial Setup

1. **Build the local Docker sandbox image** (used for offline checks and static previews):
   ```sh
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

5. *(Optional, for private phone previews)* For a quick test, expose the local preview on a second HTTPS port in your tailnet, then set `AGC_PREVIEW_ORIGIN` to that origin before starting the launcher:
   ```sh
   tailscale serve --bg --https=8443 4173
   export AGC_PREVIEW_ORIGIN='https://<this-Mac-tailnet-hostname>:8443'
   ```
   The launcher accepts that exact port only when it is configured to proxy to `http://127.0.0.1:4173`. For a permanent setup, use a separate private hostname for the preview. In a session, **Start preview** selects the attached task's static build, and **Open preview** opens its preview origin.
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
| `agc ok [task-id]` | Verify or create the review, fast-forward clean `main` to the verified commit, and clean up the task resources. Run `agc review [task-id]` to refresh a stale or failed review. |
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

`agc review` runs the enabled offline checks configured for the project. An explicit `agc sandbox TASK_ID -- COMMAND` includes the requested command alongside the configured checks. Both commands verify a copy of the task worktree.

Controller state and task logs are stored under `<agent-control-checkout>/.agent-control/` by default. Set `AGENT_CONTROL_HOME` to use another directory.

---

## Project Layout & Tests

```text
agent-control-mvp/
├── agent_control/
│   ├── cli.py                  # argparse CLI (phone shortcuts + JSON plumbing commands)
│   ├── controller.py           # Worktree lifecycle, state machine, guarded fast-forward merge
│   ├── migrations/             # Versioned PostgreSQL schema changes
│   ├── projects.py              # Registered repositories and project state
│   ├── web.py                   # Optional FastAPI server and PWA hosting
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
├── tests/                      # Python unittest suite
└── web/                        # Vue PWA, assets, and build configuration
```

Run the test suite:

```sh
python3 -m unittest discover -s tests -v
```

See [VERSION](VERSION) for the application version and [CHANGELOG.md](CHANGELOG.md) for user-facing changes.

---

## License

Released under the [MIT License](LICENSE).

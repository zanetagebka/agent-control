# Agent instructions

## Project context

Agent Control lets the owner supervise coding agents on a Mac from a phone. Start with the task description and follow the links for the area you are changing.

- [How Agent Control works](README.md#how-it-works) covers the task lifecycle and isolation model. [Command reference](README.md#command-reference) covers the CLI contract.
- [Phone app](README.md#phone-app) describes the PWA flows. [Web security rules](README.md#web-security-rules) document the API and sandbox boundaries.
- [Docker runner guide](docker/README.md) covers sandbox and preview runs. [Phone app setup](README.md#set-up-the-phone-app) covers private phone access through Tailscale.
- [Contributing](CONTRIBUTING.md) covers development setup. [Security policy](SECURITY.md) covers reporting security issues. Consult the owner's plan and API notes if they are available in the private workspace.

## Where to make changes

- Start with [`agent_control/cli.py`](agent_control/cli.py) for CLI changes, [`agent_control/controller.py`](agent_control/controller.py) for worktree and merge behaviour, and [`agent_control/review.py`](agent_control/review.py) for review snapshots. Keep the CLI usable with the Python standard library.
- [`agent_control/web.py`](agent_control/web.py) assembles the FastAPI app. The `agent_control/web_*.py` modules define HTTP routes and supporting services. [`agent_control/worker.py`](agent_control/worker.py) handles managed runs.
- `agent_control/postgres*.py` contains persistence for agents, runs, events, and decisions. Put schema changes in new numbered SQL files under `agent_control/migrations/` and register them in the migrator. Preserve previously applied migrations.
- [`docker/`](docker/) contains the sandbox and preview runners and their verification scripts. [`web/src/`](web/src/) contains the Vue PWA. Start at [`web/src/App.vue`](web/src/App.vue) for app navigation and [`web/src/read-api.ts`](web/src/read-api.ts) for shared API calls.
- Keep code grouped by responsibility. Update affected documentation when behaviour or verification changes. Keep the owner's plan and draft notes in the private workspace.

Keep project-wide instructions in this file and link to detailed documentation in the repository. When adding a reusable project-specific skill, put its instructions in `.agents/skills/<skill-name>/SKILL.md` and keep any supporting files it needs within the project.

## Product and security boundaries

- Keep all application text in English, including labels, errors, prompts, and accessibility text. Follow the existing language of each documentation file.
- Bind the API to loopback and expose the phone interface through private Tailscale Serve with an application session. Give the panel and agent previews separate hostnames when both are available.
- Resolve projects and tasks on the host. A managed run uses its own sandbox and the saved permission snapshot for that agent and run. Enforce permissions at the sandbox boundary.
- Use Git and the controller for worktree and review state. Use PostgreSQL for the queue, runs, events, and decisions. Persist decisions only for questions that block an agent awaiting an answer.
- Require an explicit owner action for approvals and merges. Keep general shell access, host credentials, deployment, and Git push outside the PWA.

## Versioning and changelog

- Follow [Semantic Versioning](https://semver.org/). Versions use `MAJOR.MINOR.PATCH`, for example `1.0.0`.
- Increment **MAJOR** for incompatible changes to the public contract, including documented CLI and API behaviour. Reset MINOR and PATCH to zero.
- Increment **MINOR** for backward-compatible features. Reset PATCH to zero.
- Increment **PATCH** for backward-compatible fixes.
- Use `0.y.z` during initial development. Use `1.0.0` for the first stable public contract.
- [VERSION](VERSION) is the source of the application version and supplies the Python package metadata. Add notable changes in English under `[Unreleased]` in [CHANGELOG.md](CHANGELOG.md), with the date each change is recorded in `YYYY-MM-DD` format. When preparing a release, update `VERSION` and move the shipped entries into a version section headed `## [X.Y.Z] - YYYY-MM-DD` with the release date.

## Verification and commits

Run the relevant checks from the repository root.

```sh
python3 -m unittest discover -s tests -v
npm --prefix web ci
npm --prefix web run build
```

- Web tests use the optional `.[web,web-test]` dependencies. For PostgreSQL integration, set `AGC_TEST_POSTGRES_DSN` to a test database and run `python3 -m unittest tests.test_postgres tests.test_web -v` in the same environment.
- With the Codex and proxy images built, run `AGC_TEST_DOCKER=1 python3 -m unittest tests.test_codex_isolation -v` for Docker isolation. Use the local deployment notes for the iPhone check.
- Report which tests passed, which were skipped, and which require the host. Mark a task complete when its acceptance checks have passed.
- Use descriptive commit messages without `Co-authored-by` trailers. Keep credentials, local state, generated worktrees, and build output out of commits.

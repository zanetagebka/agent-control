# Agent instructions

## Project context

Agent Control lets the owner supervise coding agents on a Mac from a phone. Refer to [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md) for repository-wide guidance. Consult the owner's private plan and API notes when available in the local workspace.

## Where to make changes

- `agent_control/` contains the CLI, project registry, Git controller, and FastAPI backend. Keep the CLI usable with the Python standard library.
- `agent_control/postgres*.py` contains persistence for agents, runs, events, and decisions. Put schema changes in new numbered SQL files under `agent_control/migrations/` and register them in the migrator. Preserve previously applied migrations.
- `docker/` contains the sandbox and preview runners and their verification scripts. `web/` contains the Vue PWA.
- Keep code grouped by responsibility. Update affected documentation when behaviour or verification changes. Keep the owner's plan and draft notes in the private workspace.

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

# Changelog

All notable changes to Agent Control are documented here. This project follows [Semantic Versioning](https://semver.org/).

Unreleased entries show when the change was recorded. Released versions use the release date in the version heading. Dates use `YYYY-MM-DD`.

## [Unreleased]

## [0.3.0] - 2026-12-29

### Added

- **2026-12-29** Added GitHub Actions checks for the PWA build, web API, and integration tests backed by a disposable PostgreSQL database.
- **2026-12-21** Added immutable task review snapshots to the CLI and the authenticated read API, including new files, offline check results, and staleness.
- **2026-12-21** Added closing, reopening, and deleting project sessions from the phone.
- **2026-12-21** Added worktree write requests in Codex sessions, with an explicit restart after permission changes.
- **2026-12-21** Added project conversations that start without selecting an existing task.
- **2026-12-21** Added an opt-in pilot for answering a Codex choice from its session on the phone.
- **2026-12-18** Added a session action to start a task's read-only static preview and open it through a separately configured private HTTPS origin.
- **2026-12-18** Added a pending session count to the Inbox tab and clear attention indicators for each waiting thread.
- **2026-12-18** Added Inbox links for unread session replies and turns that failed or have an unknown outcome.
- **2026-12-18** Added project sessions with task attachment, saved conversations, and follow-up messages in the same task worktree.
- **2026-12-18** Added separate Codex connections for trusted private projects, with device sign-in and reconnection from the phone.
- **2026-12-18** Added a Start task action for queued Codex tasks without a managed run.
- **2026-12-18** Added task closing and removal from the project list with queued-run cancellation.
- **2026-12-18** Added reopening a closed task without losing its previous status, worktree, or history.
- **2026-12-18** Added retrying a failed or stopped task when no worktree was created.
- **2026-12-18** Added the saved Codex reply to the task conversation view.
- **2026-12-18** Added an opt-in 30-day sign-in for personal devices that survives an API restart.
- **2026-12-18** Added a local Codex worker pilot with a host-scoped queue, per-run permission enforcement, and restart recovery.
- **2026-12-18** Added optional Herdr execution for the worker pilot and recorded the terminal identity in run history.
- **2026-12-18** Added live updates to task event history with replay after a connection drop.
- **2026-12-18** Added task submission from Projects with optional read-only attachments and automatic worker startup.
- **2026-12-18** Added a per-agent worktree write switch for new managed Codex runs, with version checks and safe retries.
- **2026-12-18** Added `bin/agc-web` to build the phone app and run the API, PostgreSQL, and private Tailscale Serve from one terminal.
- **2026-12-18** Added registered projects, task status filtering, and task details to the PWA.
- **2026-12-18** Added run status summaries and a collapsible, paginated task event history.
- **2026-12-18** Added a project picker confined to the host directory configured through `ENV_WORKING_FOLDER`.
- **2026-12-17** Added PostgreSQL persistence for the run queue, permission snapshots, events, and decisions.
- **2026-12-17** Added a read-only API and an English PWA with password sign-in, connection status, and mobile navigation.
- **2026-12-17** Added a repository guide for agents and a `VERSION` file used by Python package builds.
- **2026-11-30** Added phone-oriented task discovery, switching, cleanup, and agent selection.
- **2026-11-30** Added guarded rebasing and automatic worktree and Docker cleanup after merge or discard.
- **2026-11-30** Added isolated Codex proxy startup checks and workspace-write execution.

### Changed

- **2026-12-21** Kept chat scroll position during refreshes and added a jump to the latest message.
- **2026-12-21** Separated unread replies from sessions that need action in Inbox and limited the navigation badge to items that need action.
- **2026-12-18** Clarified session turn progress across queued, worktree creation, sandbox preparation, running, and finished states.
- **2026-12-18** Rendered safe HTTP links in agent replies as clickable links and labeled sandbox-only paths as unavailable from the phone.
- **2026-12-18** Kept newly saved tasks in Projects in the backlog until an explicit start.
- **2026-12-18** Required `ENV_WORKING_FOLDER` in the web process to define the directory available to the project picker.
- **2026-12-17** Standardized application text and agent instructions in English.

### Fixed

- **2026-12-29** Fixed importing the PostgreSQL conversation store on Python 3.11–3.13.
- **2026-12-23** Restored reopening of closed tasks and sessions, initial chat scrolling, and the task status filter when returning from task details.
- **2026-12-23** Preserved retry keys when session creation or message delivery returned an unreadable confirmation.
- **2026-12-21** Coordinated session polling, pagination continuity, optimistic turns, and retry idempotency keys in the PWA.
- **2026-12-21** Prevented background Codex connection polling from blocking Connect or Cancel actions and aborted in-flight reads on unmount.
- **2026-12-21** Synchronized the Inbox navigation badge on sign-in, sign-out, and read receipts, and fixed timer cleanup on unmount.
- **2026-12-21** Hardened Projects task-start error handling, avoided redundant project registry fetches, and made task SSE parsing resilient to malformed frames and large cursors.
- **2026-12-21** Required all configured offline checks for the current review, kept review versions stable across Git diff settings, and merged the verified Git tree.
- **2026-12-18** Fixed repeated Git path errors when Codex starts in a managed worktree sandbox.
- **2026-12-18** Named task branches from their descriptions and preserved existing branches on name collisions.
- **2026-12-18** Allowed closing a task while Codex waits for device sign-in and reduced duplicate run-status polling.
- **2026-12-17** Removed the focus outline from page headings while retaining keyboard focus indicators on interactive controls.

### Security

- **2026-12-21** Kept Git metadata and repository history out of offline review containers.
- **2026-12-17** Scoped Codex run storage and network resources and enforced read-only worktree access through Docker mounts.
- **2026-12-17** Documented model locality and outbound network controls for sensitive repositories.

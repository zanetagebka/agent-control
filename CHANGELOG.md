# Changelog

All notable changes to Agent Control are documented here. This project follows [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Added phone-oriented task discovery, switching, cleanup, and agent selection.
- Added guarded rebasing and automatic worktree and Docker cleanup after merge or discard.
- Added PostgreSQL persistence for the run queue, permission snapshots, events, and decisions.
- Added a read-only API and an English PWA with password sign-in, connection status, and mobile navigation.
- Added registered projects, task status filtering, and task details to the PWA.
- Added run status summaries and a collapsible, paginated task event history.
- Added a project picker confined to the host directory configured through `ENV_WORKING_FOLDER`.
- Added a repository guide for agents and a `VERSION` file used by Python package builds.
- Added `bin/agc-web` to build the phone app and run the API, PostgreSQL, and private Tailscale Serve from one terminal.

### Changed

- Standardized application text and agent instructions in English.
- The web process requires `ENV_WORKING_FOLDER` to define the directory available to the project picker.

### Fixed

- Removed the focus outline from page headings while retaining keyboard focus indicators on interactive controls.

### Security

- Scoped Codex run storage and network resources and enforced read-only worktree access through Docker mounts.
- Documented model locality and outbound network controls for sensitive repositories.

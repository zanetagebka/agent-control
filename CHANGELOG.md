# Changelog

All notable changes to Agent Control are documented here. This project follows [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Added phone-oriented task discovery, switching, cleanup, and agent selection.
- Added guarded rebasing and automatic worktree and Docker cleanup after merge or discard.
- Added PostgreSQL persistence for the run queue, permission snapshots, events, and decisions.
- Added a read-only API and an English PWA with password sign-in, connection status, and mobile navigation.
- Added a repository guide for agents and a `VERSION` file used by Python package builds.

### Changed

- Standardized application text and agent instructions in English.

### Fixed

- Removed the focus outline from page headings while retaining keyboard focus indicators on interactive controls.

### Security

- Scoped Codex run storage and network resources and enforced read-only worktree access through Docker mounts.
- Documented model locality and outbound network controls for sensitive repositories.

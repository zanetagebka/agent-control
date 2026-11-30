# Contributing

Thanks for considering a contribution to Agent Control.

## Development setup

Use Python 3.11 or newer. The controller intentionally uses only the Python standard library.

```sh
git clone <your-fork-url>
cd agent-control
PYTHONPATH=. python3 -m unittest discover -s tests -v
```

Docker-based checks require Docker Desktop or Docker Engine. Do not commit local controller state, `.env` files, Docker credentials, editor settings, or generated worktrees.

## Pull requests

- Keep changes narrow and explain the security impact.
- Add or update tests for behavior changes.
- Keep all user-facing text and agent instructions in English.
- Never weaken the sandbox, network, filesystem, or merge protections merely to make an agent run more easily.
- Do not add dependencies without explaining why the Python standard library is insufficient.

## Reporting bugs

Use GitHub Issues for reproducible defects and feature requests. For a potential security issue, follow [SECURITY.md](SECURITY.md) instead of opening a public issue.

# Security Policy

Agent Control is experimental software for running coding agents with layered local safeguards. It is not a guarantee of isolation.

## Model hosting and data confidentiality

For sensitive repositories, the safest option for data confidentiality is local inference on a trusted host, with internet egress blocked for both the agent sandbox and the model runtime. This keeps prompts, source snippets, and tool output away from external inference providers. Apply the same per-run sandbox and permission controls to local agents.

Local model integration is planned. The current hosted adapter may send prompts and selected project context to its model provider.

## Supported versions

Security fixes are applied to the latest development version only.

## Reporting a vulnerability

Do not publish vulnerabilities, exploit steps, secrets, or proof-of-concept code in a GitHub Issue.

Until a dedicated security contact is added, report a vulnerability privately to the repository owner through GitHub's private reporting feature, if enabled, or a direct private contact listed in the repository profile. Include the affected version, environment, impact, and steps to reproduce.

## Scope

Especially valuable reports involve escaping a task worktree, accessing host credentials, bypassing a denied command or network restriction, unsafe merge behavior, or accidental exposure through previews or logs.

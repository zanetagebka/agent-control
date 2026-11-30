# GitHub repository setup

Complete these settings immediately after creating the GitHub repository. `CODEOWNERS` requests reviews; these branch rules enforce them.

## Repository ownership

- Keep the repository under the `zanetagebka` account or organization.
- Keep `@zanetagebka` as the only write-capable maintainer unless you intentionally add another maintainer.
- Do not grant collaborators `Maintain` or `Admin` access merely to review pull requests.

## Protect `main`

In **Settings → Rules → Rulesets**, create an active branch ruleset targeting `main` with these settings:

1. Require a pull request before merging.
2. Require one approval.
3. Require review from Code Owners.
4. Dismiss stale approvals when new commits are pushed.
5. Require conversation resolution before merging.
6. Require the `tests` GitHub Actions status check to pass.
7. Block force pushes and branch deletion.
8. Do not allow bypassing these settings. If GitHub offers bypass actors, leave the list empty; repository administration remains with `@zanetagebka`.

For a public repository, contributors can still open pull requests from branches or forks, but only `@zanetagebka` can provide the required code-owner approval and merge them.

## Repository options

- Enable Dependabot security updates.
- Enable private vulnerability reporting if it is available for the repository.
- Allow squash merging and disable merge commits if a linear history is preferred.
- Leave GitHub Actions workflow permissions at the default read-only setting.

## Before the first push

Run the local test suite and inspect the staged files:

```sh
PYTHONPATH=. python3 -m unittest discover -s tests -v
git status --short
git log --oneline --all
```

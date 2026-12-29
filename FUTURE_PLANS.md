# Future plans

## Local models

Add a managed adapter that runs inference on a trusted host and sends requests to a private local endpoint. The sandbox and model runtime should block internet egress during a run. Prompts, selected source code, and tool output should stay on the host. If the local model is unavailable, the run should report an error and wait for an explicit next action.

The first verification will use a disposable repository. It will cover successful local inference, rejection of traffic outside the approved model endpoint, and recovery when the local model is stopped. Local models will use the same per-run worktree and permission snapshot as hosted agents. See [SECURITY.md](SECURITY.md) for the data confidentiality boundary.

## Additional coding agents

Codex is the initial managed adapter for the phone workflow. Antigravity already has a local CLI runner. A future adapter can bring Antigravity into the managed workflow once its run lifecycle, sandbox, and messaging behaviour have been verified. Other coding agents can be evaluated against the same criteria.

Each adapter should declare the capabilities it supports, such as starting and stopping a run, reporting structured events, accepting a message, asking a blocking question, and resuming a session. The PWA should make those capabilities visible for the selected agent. Verify event attribution, restart behaviour, and sandbox permissions before exposing an adapter to the phone.

## Role-based agent profiles

Make **Agents** a place to manage profiles for roles such as **Ticket Implementer**, **Code Reviewer**, and **Planner**. The owner can create a custom profile with a role, a system prompt, reference documentation, and selected skills, or start from an existing profile in the agent catalog and customize a copy.

Each profile has its own sandbox permission toggles. The owner can select a compatible language model and its provider, including a supported local provider, and see which runner adapter will handle the execution. A catalog profile can suggest settings. The owner grants permissions explicitly, and each new run captures the selected profile configuration and permissions for its own sandbox.

## Project-scoped skills

Load project skills from the selected project's worktree, for example from its `.agents/skills` directory. The host folder used to browse and register repos grants browsing to the owner. Each run should see only its own project's skills. Verify the boundary with two projects, a host-installed skill, and a symlink pointing outside the assigned worktree.

## Model Context Protocol (MCP)

Let the owner register approved MCP servers and choose which tools and resources each agent profile may use. Start with read-only access to project documentation and issue context. Display the server, available capabilities, and required access when the owner configures the profile. A write-capable tool requires an explicit grant.

Capture MCP permissions when each run is queued and enforce them when the agent calls a tool or reads a resource. Scope requests to the assigned project and use narrowly scoped credentials managed on the host. Require an explicit network grant for a remote MCP server. Verify that two agents with different profiles see only their granted capabilities and that a call outside the approved project is denied.

## GitHub access for each project

To connect a project to GitHub, the owner creates a dedicated GitHub App and installs it only on the repository registered for that project. Grant only the permissions needed for the enabled operations. Start with read access and require the owner to enable each write operation separately.

Keep the app's credentials on the host. Agent Control authorizes every GitHub operation against the project's repository and the agent's saved permissions. The agent sandbox receives only the explicitly enabled operations for its project.

## Configurable agent workflows

Let the owner define a workflow when starting a task from an agent's screen. For example, the owner can ask the selected agent to implement a task and choose a second agent to review the result. Show the stages and the assigned agents before the run starts.

When implementation succeeds, Agent Control starts the review automatically and gives the reviewer the task description, the exact revision and diff, and any available test results. The reviewer gets a separate sandbox and its own saved permissions. The task view shows the status of each stage and the review findings. If implementation fails or is stopped, the workflow pauses before review. Retrying the handoff should create at most one review run for the same implementation result. The owner still approves any merge.

## Persistent Codex sign-in on the host

For trusted private automation on the Mac, use a dedicated Codex login per project. The owner starts or reconnects the sign-in from the phone and completes it at OpenAI. Each project keeps its own protected credentials, worktrees, session data, and permissions. Serialize the complete credential lifecycle per project and keep the desktop Codex login independent. [Codex App Server device flow](https://learn.chatgpt.com/docs/app-server#3b-log-in-with-chatgpt-device-code-flow) · [Codex authentication for trusted runners](https://learn.chatgpt.com/docs/auth/ci-cd-auth)

Verify that two consecutive tasks for the same project complete after one sign-in, a different project cannot reuse that connection, and the owner can reconnect from the phone after revocation. Keep credentials out of task worktrees, attachments, logs, and phone storage.

For distribution, evaluate the documented **Sign in with ChatGPT** integration for locally hosted apps. Keep OAuth renewal on the host and verify which Codex app-server capabilities the preview supports. Business and Enterprise workspaces can also use scoped Codex access tokens for trusted automation. [Sign in with ChatGPT overview](https://developers.openai.com/siwc/token-sharing-open-source) · [Codex app-server integration](https://developers.openai.com/siwc/token-sharing-open-source/codex-app-server) · [Codex access tokens](https://learn.chatgpt.com/docs/enterprise/access-tokens)

## Task errors and agent-assisted recovery

Show the owner where a task failed, what the app was doing, and the relevant error in the task view. Offer an action to ask an agent to diagnose or resolve the problem. Include the failing step and relevant diagnostic output in the new request. Keep credentials and unrelated host details out of that context.

The owner reviews the proposed recovery and its permission scope before starting it. Preserve the original task history and distinguish retrying a failed step from asking an agent to propose a fix. Recovery cannot expand the agent's permissions or change the owner's branches without approval.

## Browser checks after implementation

Give each agent a **Browser access to the task preview** permission, off by default. When enabled for a run, the implementing agent can invoke a script that opens the task's isolated preview in `agent-browser` and runs browser checks before handing the result to the reviewer. Start with the existing static preview. Attach the check result and any screenshots to the revision that was checked.

Agent Control supplies the preview address for that run. Use a fresh browser session with network access limited to the assigned preview, including its page assets. Keep the panel, other task previews, external sites, and the owner's browser profile outside that scope.

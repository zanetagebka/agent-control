export type SessionProject = {
  project_id: string
  name: string
}

export type SessionTask = {
  task_id: string
  description: string
  status: string
}

export type Conversation = {
  session_id: string
  project_id: string
  project_name: string
  closed: boolean
  task_attached: boolean
  task_id: string | null
  task_description: string | null
  worktree_ready: boolean
  branch: string | null
  can_preview: boolean
  has_static_build: boolean
  preview_configured: boolean
  preview_url: string | null
  state: string | null
}

export type Turn = {
  run_id: string
  instruction: string
  reply: string | null
  state: string
  worktree_write?: boolean
}

export type Decision = {
  decision_id: string
  run_id: string
  question: string
  kind: 'question' | 'worktree_write'
  agent_id: string
  write_enabled_for_next_turn?: boolean
  options: Record<string, string> | null
}

export type SessionDetails = Conversation & {
  turns: Turn[]
  next_offset: number | null
  can_send: boolean
  decision: Decision | null
}

export function sessionHref(id: string) {
  return `#sessions/${encodeURIComponent(id)}`
}

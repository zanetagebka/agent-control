export type Project = {
  project_id: string
  name: string
}

export type ProjectTask = {
  task_id: string
  project_id: string
  description: string
  status: string
  run_id: string | null
  updated_at: string
  can_start: boolean
  can_manage: boolean
}

export const TASK_STATUSES = [
  'saved', 'queued', 'planned', 'sandbox_ready', 'awaiting_approval',
  'sandbox_failed', 'changes_requested', 'accepted', 'merged', 'rejected', 'closed',
] as const

export function projectLink(projectId: string) {
  return `#projects/${encodeURIComponent(projectId)}`
}

export function taskLink(projectId: string, taskId: string) {
  return `${projectLink(projectId)}/tasks/${encodeURIComponent(taskId)}`
}

export type PermissionName = 'worktree_write' | 'unrestricted_network'

export type AgentSettings = {
  agent_id: string
  adapter: string
  permissions_version: number
  permissions: Record<PermissionName, { enabled: boolean; available: boolean; default: boolean }>
}

<script setup lang="ts">
import { computed, ref } from 'vue'

import type { AgentSettings, PermissionName } from './agent-permissions'
import { ApiError, isWriteOutcomeUnknown, readApi, writeApi } from './read-api'
import { useSession } from './session'

type PermissionDraft = Record<PermissionName, boolean>
type PendingChange = {
  key: string
  version: number
  changes: Partial<PermissionDraft>
}

const props = defineProps<{ agent: AgentSettings }>()
const session = useSession()
const editablePermissions: readonly PermissionName[] = ['worktree_write']

function buildDraft(source: AgentSettings): PermissionDraft {
  return {
    worktree_write: source.permissions.worktree_write.enabled,
    unrestricted_network: source.permissions.unrestricted_network.enabled,
  }
}

const settings = ref(props.agent)
const draft = ref<PermissionDraft>(buildDraft(props.agent))
const saving = ref(false)
const needsRefresh = ref(false)
const error = ref('')
const notice = ref('')
let pending: PendingChange | undefined
const retry = ref(false)
const path = `agents/${encodeURIComponent(props.agent.agent_id)}/permissions`

const permissions: { name: PermissionName; label: string; description: string }[] = [
  {
    name: 'worktree_write',
    label: 'Write to the task worktree',
    description: 'Allow this agent to create, edit, and delete files in its assigned worktree.',
  },
  {
    name: 'unrestricted_network',
    label: 'Unrestricted network access',
    description: 'Allow network connections beyond the managed model connection.',
  },
]

function isEditable(name: PermissionName): boolean {
  return editablePermissions.includes(name) && settings.value.permissions[name].available
}

const hasEditablePermission = computed(() => editablePermissions.some((name) => isEditable(name)))

const dirtyChanges = computed<Partial<PermissionDraft>>(() => {
  const changes: Partial<PermissionDraft> = {}
  for (const name of editablePermissions) {
    if (isEditable(name) && draft.value[name] !== settings.value.permissions[name].enabled) {
      changes[name] = draft.value[name]
    }
  }
  return changes
})

const hasChanges = computed(() => Object.keys(dirtyChanges.value).length > 0)

async function refresh() {
  saving.value = true
  error.value = ''
  try {
    settings.value = await readApi<AgentSettings>(path)
    draft.value = buildDraft(settings.value)
    needsRefresh.value = false
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : 'Could not load permissions.'
  } finally {
    saving.value = false
  }
}

async function save() {
  if (saving.value || needsRefresh.value || (!retry.value && !hasChanges.value)) return
  const change: PendingChange = pending ?? {
    key: crypto.randomUUID(),
    version: settings.value.permissions_version,
    changes: { ...dirtyChanges.value },
  }
  pending = change
  saving.value = true
  error.value = ''
  notice.value = ''
  try {
    const result = await writeApi<{ permissions_version?: unknown }>(path, {
      method: 'PATCH',
      idempotencyKey: change.key,
      body: { expected_version: change.version, changes: change.changes },
      timeout: 6000,
      fallbackError: 'Could not save this permission.',
    })
    if (typeof result?.permissions_version !== 'number') {
      throw new ApiError('Save outcome unknown', { status: 500 })
    }
    const updatedPermissions = { ...settings.value.permissions }
    for (const [name, enabled] of Object.entries(change.changes) as [PermissionName, boolean][]) {
      updatedPermissions[name] = { ...updatedPermissions[name], enabled }
    }
    settings.value = {
      ...settings.value,
      permissions_version: result.permissions_version,
      permissions: updatedPermissions,
    }
    draft.value = buildDraft(settings.value)
    notice.value = 'Saved for new runs.'
    pending = undefined
    retry.value = false
  } catch (failure) {
    if (isWriteOutcomeUnknown(failure)) {
      retry.value = true
      error.value = 'Could not confirm the save. Check the connection and retry.'
    } else if (failure instanceof ApiError && failure.status === 409) {
      needsRefresh.value = true
      pending = undefined
      retry.value = false
      error.value = 'Permissions changed on the Mac. Reload before editing again.'
    } else if (failure instanceof ApiError && failure.status === 401) {
      pending = undefined
      retry.value = false
      error.value = 'Your session expired. Sign in again.'
      void session.synchronize()
    } else {
      pending = undefined
      retry.value = false
      error.value = 'Could not save this permission.'
    }
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <section class="panel">
    <h2>{{ settings.adapter === 'codex' ? 'Codex' : settings.adapter }}</h2>
    <p v-if="settings.agent_id !== settings.adapter">Agent {{ settings.agent_id }}</p>
    <form class="permissions-form" @submit.prevent="save">
      <label v-for="permission in permissions" :key="permission.name" class="permission-option">
        <span>
          {{ permission.label }}
          <small>{{ permission.description }}</small>
          <small v-if="!settings.permissions[permission.name].available">Unavailable in this sandbox</small>
          <small v-else>Default {{ settings.permissions[permission.name].default ? 'on' : 'off' }}</small>
        </span>
        <input
          v-if="isEditable(permission.name)"
          v-model="draft[permission.name]"
          type="checkbox"
          role="switch"
          :disabled="saving || needsRefresh || retry"
          @change="notice = ''"
        >
        <input v-else type="checkbox" role="switch" :checked="draft[permission.name]" disabled>
      </label>
      <button v-if="needsRefresh" class="secondary-button" type="button" :disabled="saving" @click="refresh">
        Reload permissions
      </button>
      <button
        v-else-if="hasEditablePermission"
        class="secondary-button"
        type="submit"
        :disabled="saving || (!retry && !hasChanges)"
      >{{ saving ? 'Saving…' : retry ? 'Retry save' : 'Save permissions' }}</button>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <p v-if="notice" role="status">{{ notice }}</p>
    </form>
  </section>
</template>

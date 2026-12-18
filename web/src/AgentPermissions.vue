<script setup lang="ts">
import { computed, ref } from 'vue'

import type { AgentSettings, PermissionName } from './agent-permissions'
import { readApi } from './read-api'
import { request, useSession } from './session'

const props = defineProps<{ agent: AgentSettings }>()
const settings = ref(props.agent)
const savedWrite = computed(() => settings.value.permissions.worktree_write.enabled)
const allowWrite = ref(savedWrite.value)
const saving = ref(false)
const needsRefresh = ref(false)
const error = ref('')
const notice = ref('')
let pending: { key: string; version: number; allowWrite: boolean } | undefined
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

async function refresh() {
  saving.value = true
  error.value = ''
  try {
    settings.value = await readApi<AgentSettings>(path)
    allowWrite.value = savedWrite.value
    needsRefresh.value = false
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : 'Could not load permissions.'
  } finally {
    saving.value = false
  }
}

async function save() {
  if (saving.value || needsRefresh.value || (!retry.value && allowWrite.value === savedWrite.value)) return
  const change = pending ?? {
    key: crypto.randomUUID(),
    version: settings.value.permissions_version,
    allowWrite: allowWrite.value,
  }
  pending = change
  saving.value = true
  error.value = ''
  notice.value = ''
  try {
    const response = await request(path, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json', 'Idempotency-Key': change.key },
      body: JSON.stringify({ expected_version: change.version, changes: { worktree_write: change.allowWrite } }),
    })
    if (response.status >= 500) throw new Error('Save outcome unknown')
    if (response.ok) {
      const result = await response.json() as { permissions_version: number }
      settings.value = {
        ...settings.value,
        permissions_version: result.permissions_version,
        permissions: {
          ...settings.value.permissions,
          worktree_write: { ...settings.value.permissions.worktree_write, enabled: change.allowWrite },
        },
      }
      notice.value = 'Saved for new runs.'
    } else if (response.status === 409) {
      needsRefresh.value = true
      error.value = 'Permissions changed on the Mac. Reload before editing again.'
    } else if (response.status === 401) {
      error.value = 'Your session expired. Sign in again.'
      void useSession().synchronize()
    } else {
      error.value = 'Could not save this permission.'
    }
    pending = undefined
    retry.value = false
  } catch {
    retry.value = true
    error.value = 'Could not confirm the save. Check the connection and retry.'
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
          v-if="permission.name === 'worktree_write'"
          v-model="allowWrite"
          type="checkbox"
          role="switch"
          :disabled="!settings.permissions.worktree_write.available || saving || needsRefresh || retry"
          @change="notice = ''"
        >
        <input v-else type="checkbox" role="switch" disabled>
      </label>
      <button v-if="needsRefresh" class="secondary-button" type="button" :disabled="saving" @click="refresh">
        Reload permissions
      </button>
      <button
        v-else-if="settings.permissions.worktree_write.available"
        class="secondary-button"
        type="submit"
        :disabled="saving || (!retry && allowWrite === savedWrite)"
      >{{ saving ? 'Saving…' : retry ? 'Retry save' : 'Save permissions' }}</button>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <p v-if="notice" role="status">{{ notice }}</p>
    </form>
  </section>
</template>

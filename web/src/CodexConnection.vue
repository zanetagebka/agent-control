<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'

import { request, useSession } from './session'

type Connection = {
  status: 'connected' | 'connecting' | 'sign_in_required'
  challenge?: { url: string; code: string } | null
  error?: string | null
}

const session = useSession()
const props = defineProps<{ projectId: string }>()
const connection = ref<Connection>()
const supported = ref(true)
const busy = ref(false)
const error = ref('')
const copied = ref(false)
const privateProject = ref(false)
let timer: number | undefined

async function update(method: 'GET' | 'POST' | 'DELETE' = 'GET') {
  if (busy.value) return
  busy.value = true
  if (method !== 'GET') error.value = ''
  try {
    const response = await request(`projects/${encodeURIComponent(props.projectId)}/codex-connection`, {
      method,
      ...(method === 'POST' && {
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ private_project: privateProject.value }),
      }),
    }, 35_000)
    if (response.status === 401) void session.synchronize()
    if (response.status === 404) {
      supported.value = false
      return
    }
    if (!response.ok) {
      const failure = await response.json().catch(() => undefined)
      throw new Error(failure?.error?.message ?? 'Could not reach the Codex connection.')
    }
    if (method === 'DELETE') {
      copied.value = false
      connection.value = undefined
    } else {
      const result = await response.json() as Connection
      if (result.challenge?.code !== connection.value?.challenge?.code) copied.value = false
      connection.value = result
      error.value = result.error ?? ''
    }
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : 'Could not reach the Mac.'
  } finally {
    busy.value = false
  }
  if (method === 'DELETE' && !connection.value) void update()
}

async function copyCode() {
  const code = connection.value?.challenge?.code
  if (!code) return
  try {
    await navigator.clipboard.writeText(code)
    copied.value = true
  } catch {
    copied.value = false
  }
}

onMounted(() => {
  void update()
  timer = window.setInterval(() => {
    if (connection.value?.status === 'connecting' && document.visibilityState === 'visible') void update()
  }, 2500)
})
onBeforeUnmount(() => window.clearInterval(timer))
</script>

<template>
  <section v-if="supported" class="panel project-connection" aria-labelledby="codex-connection">
    <h2 id="codex-connection">Project Codex connection</h2>
    <p v-if="connection?.status === 'connected'" role="status">Sign-in saved for tasks in this project.</p>
    <p v-else-if="connection?.status === 'sign_in_required'">Connect Codex to start queued tasks.</p>
    <template v-else-if="connection?.status === 'connecting'">
      <template v-if="connection.challenge">
        <p>Enter this code on OpenAI’s device sign-in page.</p>
        <p class="device-code"><code>{{ connection.challenge.code }}</code></p>
        <div class="task-actions">
          <a class="secondary-button" :href="connection.challenge.url" target="_blank" rel="noopener noreferrer">Open OpenAI sign-in</a>
          <button type="button" class="secondary-button" @click="copyCode">{{ copied ? 'Copied' : 'Copy code' }}</button>
        </div>
      </template>
      <p v-else>Sign-in is in progress.</p>
      <button type="button" class="secondary-button" :disabled="busy" @click="update('DELETE')">Cancel sign-in</button>
    </template>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <label v-if="connection?.status !== 'connecting'" class="remember-session">
      <input v-model="privateProject" type="checkbox" :disabled="busy">
      This is a trusted private repository.
    </label>
    <button
      v-if="connection?.status !== 'connecting'"
      type="button" class="primary-button" :disabled="busy || !privateProject"
      @click="update('POST')"
    >
      {{ busy ? 'Checking Codex…' : connection?.status === 'connected' ? 'Reconnect Codex' : 'Connect Codex' }}
    </button>
  </section>
</template>

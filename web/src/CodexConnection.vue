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
const mutating = ref(false)
const error = ref('')
const copied = ref(false)
const privateProject = ref(false)
let timer: number | undefined
let alive = true
let activePollVersion = 0
let requestVersion = 0
let readController: AbortController | undefined

function connectionPath() {
  return `projects/${encodeURIComponent(props.projectId)}/codex-connection`
}

function abortRead() {
  readController?.abort()
  readController = undefined
}

async function loadStatus() {
  if (!alive || mutating.value || activePollVersion !== 0) return
  const version = ++requestVersion
  const controller = new AbortController()
  readController = controller
  activePollVersion = version
  try {
    const response = await request(connectionPath(), { method: 'GET', signal: controller.signal }, 35_000)
    if (!alive || version !== requestVersion) return
    if (response.status === 401) void session.synchronize()
    if (response.status === 404) {
      supported.value = false
      return
    }
    if (!response.ok) {
      const failure = await response.json().catch(() => undefined)
      if (!alive || version !== requestVersion) return
      throw new Error(failure?.error?.message ?? 'Could not reach the Codex connection.')
    }
    const result = await response.json().catch(() => undefined) as Connection | undefined
    if (!alive || version !== requestVersion) return
    if (!result) throw new Error('Could not reach the Codex connection.')
    if (result.challenge?.code !== connection.value?.challenge?.code) copied.value = false
    connection.value = result
    error.value = result.error ?? ''
  } catch (failure) {
    if (!alive || version !== requestVersion) return
    error.value = failure instanceof Error ? failure.message : 'Could not reach the Mac.'
  } finally {
    if (readController === controller) readController = undefined
    if (activePollVersion === version) activePollVersion = 0
  }
}

async function runAction(method: 'POST' | 'DELETE') {
  if (!alive || mutating.value) return
  const version = ++requestVersion
  activePollVersion = 0
  abortRead()
  mutating.value = true
  error.value = ''
  let shouldRefresh = false
  try {
    const response = await request(connectionPath(), {
      method,
      ...(method === 'POST' && {
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ private_project: privateProject.value }),
      }),
    }, 35_000)
    if (!alive || version !== requestVersion) return
    if (response.status === 401) void session.synchronize()
    if (response.status === 404) {
      supported.value = false
      return
    }
    if (!response.ok) {
      const failure = await response.json().catch(() => undefined)
      if (!alive || version !== requestVersion) return
      throw new Error(failure?.error?.message ?? 'Could not reach the Codex connection.')
    }
    if (method === 'DELETE') {
      copied.value = false
      connection.value = undefined
      shouldRefresh = true
    } else {
      const result = await response.json().catch(() => undefined) as Connection | undefined
      if (!alive || version !== requestVersion) return
      if (!result) throw new Error('Could not reach the Codex connection.')
      if (result.challenge?.code !== connection.value?.challenge?.code) copied.value = false
      connection.value = result
      error.value = result.error ?? ''
    }
  } catch (failure) {
    if (!alive || version !== requestVersion) return
    error.value = failure instanceof Error ? failure.message : 'Could not reach the Mac.'
  } finally {
    mutating.value = false
  }
  if (shouldRefresh && alive) void loadStatus()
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
  void loadStatus()
  timer = window.setInterval(() => {
    if (
      alive && !mutating.value && connection.value?.status === 'connecting'
      && document.visibilityState === 'visible'
    ) {
      void loadStatus()
    }
  }, 2500)
})

onBeforeUnmount(() => {
  alive = false
  requestVersion++
  abortRead()
  window.clearInterval(timer)
})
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
      <button type="button" class="secondary-button" :disabled="mutating" @click="runAction('DELETE')">Cancel sign-in</button>
    </template>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <label v-if="connection?.status !== 'connecting'" class="remember-session">
      <input v-model="privateProject" type="checkbox" :disabled="mutating">
      This is a trusted private repository.
    </label>
    <button
      v-if="connection?.status !== 'connecting'"
      type="button" class="primary-button" :disabled="mutating || !privateProject"
      @click="runAction('POST')"
    >
      {{ mutating ? 'Checking Codex…' : connection?.status === 'connected' ? 'Reconnect Codex' : 'Connect Codex' }}
    </button>
  </section>
</template>

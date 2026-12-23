<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'

import { ApiError, isWriteOutcomeUnknown, readApi, statusLabel, writeApi } from './read-api'
import { type Conversation, type SessionProject, sessionHref } from './session-types'

const projects = ref<SessionProject[]>([])
const sessions = ref<Conversation[]>([])
const projectId = ref('')
const loading = ref(true)
const busy = ref(false)
const error = ref('')
const showClosed = ref(false)
const page = ref<number | null>(null)
let alive = true
let createAttempt: { projectId: string; key: string } | undefined

async function action(work: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await work()
  } catch (failure) {
    if (alive) error.value = failure instanceof Error ? failure.message : 'Could not complete the request.'
  } finally {
    if (alive) busy.value = false
  }
}

async function loadList(offset = 0, closed = showClosed.value) {
  const viewLabel = closed ? 'closed sessions' : 'open sessions'
  try {
    const result = await readApi<{ sessions: Conversation[]; next_offset: number | null }>(
      `sessions?offset=${offset}&closed=${closed}`,
    )
    if (!alive) return
    showClosed.value = closed
    sessions.value = offset ? [...sessions.value, ...result.sessions] : result.sessions
    page.value = result.next_offset
  } catch (failure) {
    const reason = failure instanceof Error ? failure.message : 'Try again.'
    throw new Error(`Could not load ${viewLabel}. ${reason}`)
  }
}

function create() {
  return action(async () => {
    const selectedProject = projectId.value
    if (!selectedProject) return
    if (createAttempt?.projectId !== selectedProject) {
      createAttempt = { projectId: selectedProject, key: crypto.randomUUID() }
    }
    try {
      const created = await writeApi<{ session_id?: unknown }>(
        `projects/${encodeURIComponent(selectedProject)}/sessions`,
        {
          method: 'POST',
          idempotencyKey: createAttempt.key,
          timeout: 20_000,
          fallbackError: 'Could not save your request.',
        },
      )
      if (typeof created?.session_id !== 'string' || !created.session_id) {
        throw new ApiError('Could not confirm session creation. Retry to resume the same request.')
      }
      createAttempt = undefined
      if (alive) window.location.hash = sessionHref(created.session_id)
    } catch (failure) {
      if (!isWriteOutcomeUnknown(failure)) createAttempt = undefined
      throw failure
    }
  })
}

async function initialize() {
  loading.value = true
  await action(async () => {
    const registered = await readApi<{ projects: SessionProject[] }>('projects')
    if (!alive) return
    projects.value = registered.projects
    await loadList()
  })
  if (alive) loading.value = false
}

onMounted(() => void initialize())
onUnmounted(() => { alive = false })
</script>

<template>
  <section class="panel" :aria-busy="loading || busy">
    <p v-if="loading" role="status">Loading…</p>
    <template v-else>
      <form class="stack-form" @submit.prevent="create">
        <h2>New session</h2>
        <label for="session-project">Project</label>
        <select id="session-project" v-model="projectId" required :disabled="busy">
          <option value="" disabled>Choose a project</option>
          <option v-for="project in projects" :key="project.project_id" :value="project.project_id">{{ project.name }}</option>
        </select>
        <button class="primary-button" type="submit" :disabled="busy || !projectId">Create session</button>
      </form>
      <h2>Project sessions</h2>
      <div class="task-actions" role="group" aria-label="Filter sessions">
        <button class="secondary-button" type="button" :disabled="busy" :aria-pressed="!showClosed"
          @click="action(() => loadList(0, false))">Open</button>
        <button class="secondary-button" type="button" :disabled="busy" :aria-pressed="showClosed"
          @click="action(() => loadList(0, true))">Closed</button>
      </div>
      <ul v-if="sessions.length" class="data-list">
        <li v-for="entry in sessions" :key="entry.session_id">
          <a :href="sessionHref(entry.session_id)">
            <span>{{ entry.task_description ?? 'New session' }}</span>
            <small>{{ entry.project_name }}<template v-if="entry.state"> · {{ statusLabel(entry.state) }}</template></small>
          </a>
        </li>
      </ul>
      <p v-else>{{ showClosed ? 'No closed sessions.' : 'No open sessions.' }}</p>
      <button v-if="page !== null" class="secondary-button" type="button" :disabled="busy"
        @click="action(() => loadList(page ?? 0))">More sessions</button>
    </template>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <button v-if="error && !sessions.length && !loading" class="secondary-button" type="button" @click="initialize">
      Try again
    </button>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import { readApi, statusLabel } from './read-api'
import { request, useSession } from './session'

type Run = { state: string; reply: string | null; can_retry: boolean }
type TaskEvent = { event_cursor: string; run_id: string | null; type: string; created_at: string; data: { state?: string; text?: string } }
type EventPage = { events: TaskEvent[] }

const props = defineProps<{ taskId: string; runId: string }>()
const emit = defineEmits<{ retried: [runId: string] }>()
const session = useSession()
const state = ref('')
const reply = ref('')
const canRetry = ref(false)
const retrying = ref(false)
const retryError = ref('')
const runLoading = ref(false)
const runError = ref('')
const events = ref<TaskEvent[]>([])
const eventLoading = ref(false)
const eventError = ref('')
const hasMore = ref(true)
const pageSize = 25
let cursor = 0n
let statusUpdates = 0
let eventsRequested = false
let historyOpen = false
let source: EventSource | undefined

const summaries: Partial<Record<string, string>> = {
  queued: 'The task is waiting for the worker.',
  starting: 'The worker is preparing the sandbox.',
  stop_requested: 'The worker is stopping sandbox setup.',
  waiting_for_decision: 'The agent is waiting for your answer.',
  failed: 'The run failed.',
  outcome_unknown: 'The run outcome needs verification.',
  finished: 'The run finished.',
  stopped: 'The run was stopped.',
}
const summary = computed(() => summaries[state.value])

async function loadRun() {
  const updatesAtStart = statusUpdates
  runLoading.value = true
  runError.value = ''
  try {
    const run = await readApi<Run>(`runs/${encodeURIComponent(props.runId)}`)
    if (updatesAtStart === statusUpdates) {
      state.value = run.state
      reply.value = run.reply ?? ''
      canRetry.value = run.can_retry
    }
  } catch (failure) {
    if (updatesAtStart === statusUpdates) {
      runError.value = failure instanceof Error ? failure.message : 'Could not load the run.'
    }
  } finally {
    runLoading.value = false
  }
}

async function retryRun() {
  if (retrying.value) return
  retrying.value = true
  retryError.value = ''
  try {
    const url = `tasks/${encodeURIComponent(props.taskId)}/runs/${encodeURIComponent(props.runId)}/retry`
    const response = await request(url, { method: 'POST' })
    if (response.status === 401) void session.synchronize()
    const result = await response.json().catch(() => undefined)
    if (!response.ok || !result?.run_id) throw new Error(result?.error?.message ?? 'Could not retry the run.')
    emit('retried', result.run_id)
  } catch (failure) {
    retryError.value = failure instanceof Error ? failure.message : 'Could not retry the run.'
  } finally {
    retrying.value = false
  }
}

function addEvent(event: TaskEvent) {
  const eventId = BigInt(event.event_cursor)
  if (eventId <= cursor) return false
  events.value.push(event)
  cursor = eventId
  return true
}

function stopEvents() {
  source?.close()
  source = undefined
}

function startEvents() {
  if (!historyOpen || hasMore.value || source) return
  const url = `/api/v1/tasks/${encodeURIComponent(props.taskId)}/events/stream?after=${cursor}`
  const stream = new EventSource(url)
  source = stream
  stream.onopen = () => {
    if (source === stream && !runLoading.value) void loadRun()
  }
  stream.onmessage = ({ data }: MessageEvent<string>) => {
    if (source !== stream) return
    const event = JSON.parse(data) as TaskEvent
    if (!addEvent(event) || event.run_id !== props.runId) return
    if (event.type === 'agent.message' && event.data.text) reply.value = event.data.text
    if (event.type !== 'run.state_changed' || !event.data.state) return
    statusUpdates++
    state.value = event.data.state
    runError.value = ''
    if (['finished', 'failed', 'stopped'].includes(state.value)) void loadRun()
  }
  stream.onerror = () => {
    if (source !== stream || stream.readyState !== EventSource.CLOSED) return
    stopEvents()
    eventError.value = 'Live updates are unavailable. Try again.'
    void session.synchronize()
  }
}

async function loadEvents() {
  if (eventLoading.value) return
  eventLoading.value = true
  eventError.value = ''
  eventsRequested = true
  try {
    const params = new URLSearchParams({ after: String(cursor), limit: String(pageSize) })
    const page = await readApi<EventPage>(`tasks/${encodeURIComponent(props.taskId)}/events?${params}`)
    for (const event of page.events) addEvent(event)
    hasMore.value = page.events.length === pageSize
    startEvents()
  } catch (failure) {
    eventError.value = failure instanceof Error ? failure.message : 'Could not load events.'
  } finally {
    eventLoading.value = false
  }
}

function openHistory(event: Event) {
  historyOpen = event.currentTarget instanceof HTMLDetailsElement && event.currentTarget.open
  if (!historyOpen) stopEvents()
  else if (!eventsRequested) void loadEvents()
  else startEvents()
}

let statusTimer: number | undefined
onMounted(() => {
  void loadRun()
  statusTimer = window.setInterval(() => {
    if (
      document.visibilityState === 'visible' && !runLoading.value && source?.readyState !== EventSource.OPEN
      && ['queued', 'starting', 'active', 'stop_requested'].includes(state.value)
    ) {
      void loadRun()
    }
  }, 5000)
})
onBeforeUnmount(() => {
  window.clearInterval(statusTimer)
  historyOpen = false
  stopEvents()
})
</script>

<template>
  <div class="run-details">
    <h3>Latest run</h3>
    <p v-if="runLoading" role="status">Loading run…</p>
    <p v-else-if="runError" class="error" role="alert">{{ runError }}</p>
    <template v-else>
      <p class="task-status">{{ statusLabel(state) }}</p>
      <p v-if="summary">{{ summary }}</p>
      <a
        v-if="state === 'queued' || state === 'starting' || state === 'failed'"
        :href="`#projects/${encodeURIComponent(taskId.split(':')[0])}`"
      >
        Check the Codex connection
      </a>
    </template>
    <button class="secondary-button" type="button" :disabled="runLoading" @click="loadRun">
      Refresh run status
    </button>
    <button v-if="canRetry" class="primary-button" type="button" :disabled="retrying" @click="retryRun">
      {{ retrying ? 'Retrying…' : 'Retry task' }}
    </button>
    <p v-if="retryError" class="error" role="alert">{{ retryError }}</p>
    <section class="task-conversation" aria-label="Conversation">
      <h3>Conversation</h3>
      <p v-if="reply" class="agent-reply">{{ reply }}</p>
      <p v-else-if="state === 'finished'">This run has no saved reply.</p>
      <p v-else-if="state === 'queued' || state === 'starting' || state === 'active'">Waiting for the Codex reply.</p>
    </section>
    <details class="event-history" @toggle="openHistory">
      <summary>Technical events</summary>
      <ol v-if="events.length" class="event-list">
        <li v-for="event in events" :key="event.event_cursor">
          <span>
            {{ event.type === 'run.state_changed' && event.data.state ? statusLabel(event.data.state) : event.type }}
          </span>
          <time :datetime="event.created_at">{{ new Date(event.created_at).toLocaleString('en-GB') }}</time>
        </li>
      </ol>
      <p v-if="eventLoading" role="status">Loading events…</p>
      <template v-else-if="eventError">
        <p class="error" role="alert">{{ eventError }}</p>
        <button class="secondary-button" type="button" @click="loadEvents">Try again</button>
      </template>
      <button v-else-if="events.length && hasMore" class="secondary-button" type="button" @click="loadEvents">
        Load more
      </button>
      <p v-else-if="!events.length">This task has no events yet.</p>
    </details>
  </div>
</template>

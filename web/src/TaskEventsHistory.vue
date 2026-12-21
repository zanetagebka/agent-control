<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'

import { readApi, statusLabel } from './read-api'
import { useSession } from './session'

type TaskEvent = {
  event_cursor: string
  run_id: string | null
  type: string
  created_at: string
  data: { state?: string; text?: string }
}
type EventPage = { events: TaskEvent[] }

const props = defineProps<{ taskId: string; runId: string }>()
const emit = defineEmits<{
  streamOpen: []
  streamClosed: []
  runStateChanged: [state: string]
  agentMessage: [text: string]
}>()

const session = useSession()
const events = ref<TaskEvent[]>([])
const loading = ref(false)
const error = ref('')
const hasMore = ref(true)
const pageSize = 25
let cursor = 0n
let eventsRequested = false
let historyOpen = false
let alive = true
let source: EventSource | undefined

function parseCursor(raw: unknown): bigint | null {
  if (typeof raw !== 'string' || !/^\d+$/.test(raw)) return null
  try {
    return BigInt(raw)
  } catch {
    return null
  }
}

function addEvent(event: TaskEvent) {
  const eventId = parseCursor(event.event_cursor)
  if (eventId === null || eventId <= cursor) return false
  events.value.push(event)
  cursor = eventId
  return true
}

function parseEventFrame(raw: string): TaskEvent | null {
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return null
  }
  if (!parsed || typeof parsed !== 'object') return null
  const candidate = parsed as Partial<TaskEvent>
  if (
    typeof candidate.event_cursor !== 'string'
    || parseCursor(candidate.event_cursor) === null
    || typeof candidate.type !== 'string'
    || typeof candidate.created_at !== 'string'
  ) {
    return null
  }
  const data = candidate.data && typeof candidate.data === 'object' ? candidate.data : {}
  return {
    event_cursor: candidate.event_cursor,
    run_id: typeof candidate.run_id === 'string' ? candidate.run_id : null,
    type: candidate.type,
    created_at: candidate.created_at,
    data,
  }
}

function stopEvents() {
  if (!source) return
  source.close()
  source = undefined
  if (alive) emit('streamClosed')
}

function startEvents() {
  if (!alive || !historyOpen || hasMore.value || source) return
  const url = `/api/v1/tasks/${encodeURIComponent(props.taskId)}/events/stream?after=${cursor}`
  const stream = new EventSource(url)
  source = stream
  stream.onopen = () => {
    if (alive && source === stream) emit('streamOpen')
  }
  stream.onmessage = ({ data }: MessageEvent<string>) => {
    if (!alive || source !== stream) return
    const event = parseEventFrame(data)
    if (!event || !addEvent(event) || event.run_id !== props.runId) return
    if (event.type === 'agent.message' && typeof event.data.text === 'string' && event.data.text) {
      emit('agentMessage', event.data.text)
    }
    if (event.type === 'run.state_changed' && typeof event.data.state === 'string' && event.data.state) {
      emit('runStateChanged', event.data.state)
    }
  }
  stream.onerror = () => {
    if (!alive || source !== stream || stream.readyState !== EventSource.CLOSED) return
    stopEvents()
    error.value = 'Live updates are unavailable. Try again.'
    void session.synchronize()
  }
}

async function loadEvents() {
  if (!alive || loading.value) return
  loading.value = true
  error.value = ''
  eventsRequested = true
  try {
    const params = new URLSearchParams({ after: String(cursor), limit: String(pageSize) })
    const page = await readApi<EventPage>(`tasks/${encodeURIComponent(props.taskId)}/events?${params}`)
    if (!alive) return
    for (const event of page.events) addEvent(event)
    hasMore.value = page.events.length === pageSize
    startEvents()
  } catch (failure) {
    if (alive) error.value = failure instanceof Error ? failure.message : 'Could not load events.'
  } finally {
    if (alive) loading.value = false
  }
}

function openHistory(event: Event) {
  historyOpen = event.currentTarget instanceof HTMLDetailsElement && event.currentTarget.open
  if (!historyOpen) stopEvents()
  else if (!eventsRequested) void loadEvents()
  else startEvents()
}

onBeforeUnmount(() => {
  alive = false
  historyOpen = false
  stopEvents()
})
</script>

<template>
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
    <p v-if="loading" role="status">Loading events…</p>
    <template v-else-if="error">
      <p class="error" role="alert">{{ error }}</p>
      <button class="secondary-button" type="button" @click="loadEvents">Try again</button>
    </template>
    <button v-else-if="events.length && hasMore" class="secondary-button" type="button" @click="loadEvents">
      Load more
    </button>
    <p v-else-if="!events.length">This task has no events yet.</p>
  </details>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { readApi, statusLabel } from './read-api'

type Run = { state: string }
type TaskEvent = { event_id: number; type: string; created_at: string; data: { state?: string } }
type EventPage = { events: TaskEvent[]; next_event_id: number }

const props = defineProps<{ taskId: string; runId: string }>()
const state = ref('')
const runLoading = ref(false)
const runError = ref('')
const events = ref<TaskEvent[]>([])
const eventLoading = ref(false)
const eventError = ref('')
const hasMore = ref(true)
const pageSize = 25
let cursor = 0
let eventsRequested = false

const summaries: Partial<Record<string, string>> = {
  waiting_for_decision: 'The agent is waiting for your answer.',
  failed: 'The run failed.',
  outcome_unknown: 'The run outcome needs verification.',
  finished: 'The run finished.',
  stopped: 'The run was stopped.',
}
const summary = computed(() => summaries[state.value])

async function loadRun() {
  runLoading.value = true
  runError.value = ''
  try {
    const run = await readApi<Run>(`runs/${encodeURIComponent(props.runId)}`)
    state.value = run.state
  } catch (failure) {
    runError.value = failure instanceof Error ? failure.message : 'Could not load the run.'
  } finally {
    runLoading.value = false
  }
}

async function loadEvents() {
  eventLoading.value = true
  eventError.value = ''
  eventsRequested = true
  try {
    const params = new URLSearchParams({ after: String(cursor), limit: String(pageSize) })
    const page = await readApi<EventPage>(`tasks/${encodeURIComponent(props.taskId)}/events?${params}`)
    events.value.push(...page.events)
    cursor = page.next_event_id
    hasMore.value = page.events.length === pageSize
  } catch (failure) {
    eventError.value = failure instanceof Error ? failure.message : 'Could not load events.'
  } finally {
    eventLoading.value = false
  }
}

function openHistory(event: Event) {
  if (event.currentTarget instanceof HTMLDetailsElement && event.currentTarget.open && !eventsRequested) {
    void loadEvents()
  }
}

onMounted(() => void loadRun())
</script>

<template>
  <div class="run-details">
    <h3>Latest run</h3>
    <p v-if="runLoading" role="status">Loading run…</p>
    <p v-else-if="runError" class="error" role="alert">{{ runError }}</p>
    <template v-else>
      <p class="task-status">{{ statusLabel(state) }}</p>
      <p v-if="summary">{{ summary }}</p>
    </template>
    <button class="secondary-button" type="button" :disabled="runLoading" @click="loadRun">
      Refresh run status
    </button>
    <details class="event-history" @toggle="openHistory">
      <summary>Technical events</summary>
      <ol v-if="events.length" class="event-list">
        <li v-for="event in events" :key="event.event_id">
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

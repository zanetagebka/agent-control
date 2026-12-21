<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'

import { readApi, statusLabel, writeApi } from './read-api'
import TaskEventsHistory from './TaskEventsHistory.vue'
import { useVisiblePolling } from './use-visible-polling'

type Run = { state: string; reply: string | null; can_retry: boolean }

const props = defineProps<{ taskId: string; runId: string }>()
const emit = defineEmits<{ retried: [runId: string] }>()
const state = ref('')
const reply = ref('')
const canRetry = ref(false)
const retrying = ref(false)
const retryError = ref('')
const runLoading = ref(false)
const runError = ref('')
const streamOpen = ref(false)
let statusUpdates = 0
let alive = true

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
  if (!alive) return
  const updatesAtStart = statusUpdates
  runLoading.value = true
  runError.value = ''
  try {
    const run = await readApi<Run>(`runs/${encodeURIComponent(props.runId)}`)
    if (!alive) return
    if (updatesAtStart === statusUpdates) {
      state.value = run.state
      reply.value = run.reply ?? ''
      canRetry.value = run.can_retry
    }
  } catch (failure) {
    if (!alive) return
    if (updatesAtStart === statusUpdates) {
      runError.value = failure instanceof Error ? failure.message : 'Could not load the run.'
    }
  } finally {
    if (alive) runLoading.value = false
  }
}

async function retryRun() {
  if (!alive || retrying.value) return
  retrying.value = true
  retryError.value = ''
  try {
    const url = `tasks/${encodeURIComponent(props.taskId)}/runs/${encodeURIComponent(props.runId)}/retry`
    const result = await writeApi<{ run_id?: unknown }>(url, {
      method: 'POST',
      timeout: 6000,
      fallbackError: 'Could not retry the run.',
    })
    if (!alive) return
    if (typeof result?.run_id !== 'string' || !result.run_id) {
      throw new Error('Could not retry the run.')
    }
    emit('retried', result.run_id)
  } catch (failure) {
    if (alive) retryError.value = failure instanceof Error ? failure.message : 'Could not retry the run.'
  } finally {
    if (alive) retrying.value = false
  }
}

function handleStreamOpen() {
  streamOpen.value = true
  if (!runLoading.value) void loadRun()
}

function handleStreamClosed() {
  streamOpen.value = false
}

function handleRunStateChanged(nextState: string) {
  statusUpdates++
  state.value = nextState
  runError.value = ''
  if (['finished', 'failed', 'stopped'].includes(nextState)) void loadRun()
}

function handleAgentMessage(text: string) {
  reply.value = text
}

useVisiblePolling({
  intervalMs: 5000,
  onMount: () => void loadRun(),
  onTick: () => {
    if (
      alive && !runLoading.value && !streamOpen.value
      && ['queued', 'starting', 'active', 'stop_requested'].includes(state.value)
    ) {
      void loadRun()
    }
  },
})

onBeforeUnmount(() => { alive = false })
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
    <TaskEventsHistory
      :task-id="taskId"
      :run-id="runId"
      @stream-open="handleStreamOpen"
      @stream-closed="handleStreamClosed"
      @run-state-changed="handleRunStateChanged"
      @agent-message="handleAgentMessage"
    />
  </div>
</template>

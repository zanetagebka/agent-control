<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'

import { useInboxCount } from './inbox-count'
import LifecycleActions from './LifecycleActions.vue'
import { ApiError, isWriteOutcomeUnknown, readApi, writeApi } from './read-api'
import SessionDecisionCard from './SessionDecisionCard.vue'
import SessionMessageComposer from './SessionMessageComposer.vue'
import SessionProgressBanner from './SessionProgressBanner.vue'
import SessionTurnsList from './SessionTurnsList.vue'
import type { SessionDetails, SessionTask, Turn } from './session-types'
import { useVisiblePolling } from './use-visible-polling'

const props = defineProps<{ sessionId: string }>()
const inbox = useInboxCount()
const details = ref<SessionDetails>()
const turns = ref<Turn[]>([])
const tasks = ref<SessionTask[]>([])
const turnsListRef = ref<InstanceType<typeof SessionTurnsList> | null>(null)
const taskId = ref('')
const text = ref('')
const loading = ref(true)
const busy = ref(false)
const error = ref('')
const older = ref<number | null>(null)

const latestTurn = computed(() => turns.value.at(-1))
const pendingStates = ['queued', 'starting', 'active', 'waiting_for_decision', 'stop_requested']
const activeState = computed(() => latestTurn.value?.state ?? details.value?.state ?? null)
const turnPending = computed(() => activeState.value !== null && pendingStates.includes(activeState.value))

let alive = true
let syncVersion = 0
let activeDetailsRequest = 0
let messageAttempt: { text: string; key: string } | undefined
let seenRun: string | undefined
let answerAttempt: { decisionId: string; optionId: string; key: string } | undefined

function detailsPath() {
  return `sessions/${encodeURIComponent(props.sessionId)}`
}

function post<T = undefined>(path: string, body?: unknown, key?: string) {
  return writeApi<T>(path, {
    method: 'POST',
    body,
    idempotencyKey: key,
    timeout: 20_000,
    fallbackError: 'Could not save your request.',
  })
}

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

async function loadDetails(options: { force?: boolean } = {}) {
  if (!options.force && activeDetailsRequest !== 0) return
  const requestVersion = ++syncVersion
  activeDetailsRequest = requestVersion
  try {
    const updated = await readApi<SessionDetails>(detailsPath())
    if (!alive || requestVersion !== syncVersion) return
    const hadDetails = Boolean(details.value)
    if (!updated.task_attached && !hadDetails) {
      const { tasks: available } = await readApi<{ tasks: SessionTask[] }>(
        `projects/${encodeURIComponent(updated.project_id)}/tasks`,
      )
      if (!alive || requestVersion !== syncVersion) return
      tasks.value = available.filter((task) => !['closed', 'deleted', 'merged', 'rejected'].includes(task.status))
    }
    const newIds = new Set(updated.turns.map((turn) => turn.run_id))
    const firstUpdated = turns.value.findIndex((turn) => newIds.has(turn.run_id))
    if (firstUpdated >= 0) {
      const previous = turns.value.slice(0, firstUpdated).filter((turn) => !newIds.has(turn.run_id))
      turns.value = [...previous, ...updated.turns]
      if (updated.next_offset === null) {
        older.value = null
      } else if (older.value !== null) {
        older.value = Math.max(updated.next_offset, turns.value.length)
      } else if (previous.length === 0) {
        older.value = updated.next_offset
      }
    } else {
      turns.value = updated.turns
      older.value = updated.next_offset
    }
    details.value = updated
    const latest = updated.turns.at(-1)
    if (latest && latest.run_id !== seenRun && document.visibilityState === 'visible'
      && (latest.reply || ['failed', 'outcome_unknown'].includes(latest.state))) {
      try {
        await post(`${detailsPath()}/seen`, { run_id: latest.run_id })
        if (!alive || requestVersion !== syncVersion) return
        seenRun = latest.run_id
        void inbox.refresh()
      } catch {
        // A failed receipt leaves the entry in Inbox.
      }
    }
  } finally {
    if (activeDetailsRequest === requestVersion) activeDetailsRequest = 0
  }
}

function attach() {
  return action(async () => {
    if (!taskId.value) return
    await post(`${detailsPath()}/task`, { task_id: taskId.value })
    if (!alive) return
    syncVersion++
    await loadDetails({ force: true })
  })
}

function send() {
  return action(async () => {
    const message = text.value.trim()
    if (!message) return
    if (messageAttempt?.text !== message) {
      messageAttempt = { text: message, key: crypto.randomUUID() }
    }
    let accepted: { run_id: string; state: string }
    try {
      const result = await post<{ run_id?: unknown; state?: unknown }>(
        `${detailsPath()}/messages`,
        { text: message },
        messageAttempt.key,
      )
      if (
        typeof result?.run_id !== 'string' || !result.run_id
        || typeof result.state !== 'string' || !result.state
      ) {
        throw new ApiError('Could not confirm that your message was sent. Retry to resume the same request.')
      }
      accepted = { run_id: result.run_id, state: result.state }
      messageAttempt = undefined
    } catch (failure) {
      if (!isWriteOutcomeUnknown(failure)) messageAttempt = undefined
      throw failure
    }
    if (!alive) return
    syncVersion++
    turnsListRef.value?.followLatest()
    if (!turns.value.some((turn) => turn.run_id === accepted.run_id)) {
      turns.value = [...turns.value, {
        run_id: accepted.run_id,
        instruction: message,
        reply: null,
        state: accepted.state,
      }]
    }
    if (details.value) {
      details.value = { ...details.value, task_attached: true, state: accepted.state }
    }
    text.value = ''
    await loadDetails({ force: true })
  })
}

function answerDecision(optionId: string) {
  return action(async () => {
    const decision = details.value?.decision
    if (!decision?.options || !Object.hasOwn(decision.options, optionId)) return
    if (answerAttempt?.decisionId !== decision.decision_id || answerAttempt.optionId !== optionId) {
      answerAttempt = { decisionId: decision.decision_id, optionId, key: crypto.randomUUID() }
    }
    try {
      await post(`${detailsPath()}/decisions/${encodeURIComponent(decision.decision_id)}/answer`, {
        run_id: decision.run_id,
        option_id: optionId,
      }, answerAttempt.key)
      answerAttempt = undefined
    } catch (failure) {
      if (!isWriteOutcomeUnknown(failure)) answerAttempt = undefined
      throw failure
    }
    if (!alive) return
    syncVersion++
    if (details.value?.decision?.decision_id === decision.decision_id) {
      details.value = { ...details.value, decision: null }
    }
    await loadDetails({ force: true })
  })
}

function loadOlder() {
  return action(async () => {
    if (older.value === null) return
    const requestVersion = ++syncVersion
    const anchorId = turns.value[0]?.run_id
    const queryOffset = anchorId && older.value > 0 ? older.value - 1 : older.value
    const result = await readApi<SessionDetails>(`${detailsPath()}?offset=${queryOffset}`)
    if (!alive || requestVersion !== syncVersion) return
    const anchorIndex = anchorId ? result.turns.findIndex((turn) => turn.run_id === anchorId) : -1
    if (anchorId && anchorIndex === -1) {
      await loadDetails({ force: true })
      return
    }
    const anchor = turnsListRef.value?.captureAnchor() ?? { element: null, top: undefined }
    const displayed = new Set(turns.value.map((turn) => turn.run_id))
    const olderSlice = anchorIndex >= 0 ? result.turns.slice(0, anchorIndex) : result.turns
    const prepended = olderSlice.filter((turn) => !displayed.has(turn.run_id))
    turns.value = [...prepended, ...turns.value]
    older.value = result.next_offset
    await nextTick()
    if (!alive || requestVersion !== syncVersion) return
    turnsListRef.value?.restoreAnchor(anchor)
  })
}

function startPreview() {
  return action(async () => {
    const result = await post<{ url: string }>(`${detailsPath()}/preview`)
    if (!alive) return
    if (details.value && result?.url) details.value = { ...details.value, preview_url: result.url }
  })
}

function changeLifecycle(change: 'close' | 'reopen' | 'delete') {
  return action(async () => {
    await post(`${detailsPath()}/${change}`)
    if (!alive) return
    syncVersion++
    if (change === 'delete') window.location.hash = '#sessions'
    else await loadDetails({ force: true })
  })
}

async function initialize() {
  loading.value = true
  await action(async () => {
    await loadDetails({ force: true })
  })
  if (alive) loading.value = false
}

function refreshVisible() {
  if (!busy.value && details.value) {
    void loadDetails().catch(() => undefined)
  }
}

useVisiblePolling({
  intervalMs: 4000,
  onVisible: refreshVisible,
  onTick: () => {
    if (turnPending.value) refreshVisible()
  },
})

onMounted(() => void initialize())
onUnmounted(() => { alive = false })
</script>

<template>
  <a class="back-link" href="#sessions">All sessions</a>
  <section class="panel" :aria-busy="loading || busy">
    <p v-if="loading" role="status">Loading…</p>
    <template v-else-if="details">
      <p>{{ details.project_name }}</p>
      <h2>{{ details.task_description ?? 'New session' }}</h2>
      <SessionProgressBanner
        :details="details"
        :active-state="activeState"
        :latest-turn="latestTurn"
        :turn-pending="turnPending"
        :busy="busy"
        @start-preview="startPreview"
      />
      <details v-if="!details.closed && !details.task_attached && tasks.length">
        <summary>Attach an existing task</summary>
        <form class="stack-form" @submit.prevent="attach">
          <label for="session-task">Task</label>
          <select id="session-task" v-model="taskId" required :disabled="busy">
            <option value="" disabled>Choose a task</option>
            <option v-for="task in tasks" :key="task.task_id" :value="task.task_id">{{ task.description }}</option>
          </select>
          <button class="primary-button" type="submit" :disabled="busy || !taskId">Attach task</button>
        </form>
      </details>
      <template v-if="details.task_attached">
        <SessionTurnsList
          ref="turnsListRef"
          :turns="turns"
          :has-older="older !== null"
          :busy="busy"
          :loading="loading"
          :decision-id="details.decision?.decision_id"
          @load-older="loadOlder"
        />
        <SessionDecisionCard
          v-if="!details.closed && details.decision"
          :decision="details.decision"
          :busy="busy"
          @answer="answerDecision"
        />
      </template>
      <SessionMessageComposer
        v-model="text"
        :can-send="details.can_send"
        :closed="details.closed"
        :task-attached="details.task_attached"
        :busy="busy"
        :turn-pending="turnPending"
        @send="send"
      />
      <LifecycleActions
        entity-label="session"
        aria-label="Manage session"
        :closed="details.closed"
        :busy="busy"
        :can-close="!turnPending"
        :can-delete="!turnPending"
        :reset-key="sessionId"
        delete-warning="Delete this session from Sessions and Inbox? The linked task, its files and run history will be kept."
        @close="changeLifecycle('close')"
        @reopen="changeLifecycle('reopen')"
        @delete="changeLifecycle('delete')"
      />
    </template>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <button v-if="error && !details && !loading" class="secondary-button" type="button" @click="initialize">
      Try again
    </button>
  </section>
</template>

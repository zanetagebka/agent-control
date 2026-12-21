<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'

import { useInboxCount } from './inbox-count'
import { readApi, statusLabel } from './read-api'
import MessageText from './MessageText.vue'
import { request, useSession } from './session'

type Project = { project_id: string; name: string }
type Task = { task_id: string; description: string; status: string }
type Conversation = {
  session_id: string
  project_id: string
  project_name: string
  closed: boolean
  task_attached: boolean
  task_id: string | null
  task_description: string | null
  worktree_ready: boolean
  branch: string | null
  can_preview: boolean
  has_static_build: boolean
  preview_configured: boolean
  preview_url: string | null
  state: string | null
}
type Turn = {
  run_id: string
  instruction: string
  reply: string | null
  state: string
  worktree_write?: boolean
}
type Decision = {
  decision_id: string
  run_id: string
  question: string
  kind: 'question' | 'worktree_write'
  agent_id: string
  write_enabled_for_next_turn?: boolean
  options: Record<string, string> | null
}
type Details = Conversation & {
  turns: Turn[]
  next_offset: number | null
  can_send: boolean
  decision: Decision | null
}

const props = defineProps<{ sessionId: string }>()
const owner = useSession()
const inbox = useInboxCount()
const projects = ref<Project[]>([])
const sessions = ref<Conversation[]>([])
const tasks = ref<Task[]>([])
const details = ref<Details>()
const turns = ref<Turn[]>([])
const turnList = ref<HTMLOListElement | null>(null)
const followingLatest = ref(true)
const latestTurn = computed(() => turns.value.at(-1))
const projectId = ref('')
const taskId = ref('')
const text = ref('')
const loading = ref(true)
const busy = ref(false)
const error = ref('')
const showClosed = ref(false)
const confirmDelete = ref(false)
const page = ref<number | null>(null)
const older = ref<number | null>(null)
const pendingStates = ['queued', 'starting', 'active', 'waiting_for_decision', 'stop_requested']
const activeState = computed(() => latestTurn.value?.state ?? details.value?.state ?? null)
const turnPending = computed(() => activeState.value !== null && pendingStates.includes(activeState.value))
const currentActivity = computed(() => {
  const state = activeState.value
  if (state === 'queued') return 'Message queued on your Mac.'
  if (state === 'starting' && !details.value?.worktree_ready) return 'Creating an isolated task worktree.'
  if (state === 'starting') return 'Preparing the agent sandbox.'
  if (state === 'active') return 'Codex is working in the task sandbox.'
  if (state === 'waiting_for_decision') {
    return details.value?.decision?.kind === 'worktree_write'
      ? 'Codex is waiting for a decision about write access.'
      : 'Codex is waiting for your decision.'
  }
  if (state === 'stop_requested') return 'Stopping the current turn.'
  if (state === 'finished') return 'This turn is complete.'
  if (state === 'failed') return 'This turn failed. Open Inbox for the result.'
  if (state === 'outcome_unknown') return 'The run stopped before its outcome was confirmed. Check Inbox.'
  return ''
})
let timer: number | undefined
let alive = true
let syncVersion = 0
let activeDetailsRequest = 0
let createAttempt: { projectId: string; key: string } | undefined
let messageAttempt: { text: string; key: string } | undefined
let seenRun: string | undefined
let answerAttempt: { decisionId: string; optionId: string; key: string } | undefined

class PostError extends Error {
  status?: number

  constructor(message: string, status?: number) {
    super(message)
    this.status = status
  }
}

function isOutcomeUnknown(failure: unknown): boolean {
  if (!(failure instanceof PostError) || failure.status === undefined) return true
  return failure.status >= 500 || failure.status === 408 || failure.status === 429
}

function updateScrollPosition() {
  const page = document.scrollingElement
  if (page && !loading.value && latestTurn.value) {
    followingLatest.value = page.scrollHeight - page.scrollTop - page.clientHeight <= 48
  }
}

function jumpToLatest() {
  if (loading.value || !latestTurn.value) return
  followingLatest.value = true
  const page = document.scrollingElement
  if (page) window.scrollTo(0, page.scrollHeight)
}

watch(
  [
    loading,
    () => latestTurn.value?.run_id,
    () => latestTurn.value?.reply,
    () => latestTurn.value?.state,
    () => details.value?.decision?.decision_id,
  ],
  () => {
    if (followingLatest.value) jumpToLatest()
  },
  { flush: 'post' },
)

function sessionHref(id: string) {
  return `#sessions/${encodeURIComponent(id)}`
}

function detailsPath() {
  return `sessions/${encodeURIComponent(props.sessionId)}`
}

async function post(path: string, body?: unknown, key?: string) {
  const headers: Record<string, string> = {}
  if (key) headers['Idempotency-Key'] = key
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const response = await request(path, {
    method: 'POST',
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  }, 20_000)
  if (response.status === 401) void owner.synchronize()
  const result = await response.json().catch(() => undefined)
  if (!response.ok) throw new PostError(result?.error?.message ?? 'Could not save your request.', response.status)
  return result
}

async function loadDetails(options: { force?: boolean } = {}) {
  if (!options.force && activeDetailsRequest !== 0) return
  const requestVersion = ++syncVersion
  activeDetailsRequest = requestVersion
  try {
    const updated = await readApi<Details>(detailsPath())
    if (!alive || requestVersion !== syncVersion) return
    const hadDetails = Boolean(details.value)
    if (!updated.task_attached && !hadDetails) {
      const { tasks: available } = await readApi<{ tasks: Task[] }>(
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

function changeLifecycle(change: 'close' | 'reopen' | 'delete') {
  return action(async () => {
    await post(`${detailsPath()}/${change}`)
    if (!alive) return
    syncVersion++
    confirmDelete.value = false
    if (change === 'delete') window.location.hash = '#sessions'
    else await loadDetails({ force: true })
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
    busy.value = false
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
      const created = await post(`projects/${encodeURIComponent(selectedProject)}/sessions`, undefined, createAttempt.key)
      createAttempt = undefined
      if (alive) window.location.hash = sessionHref(created.session_id)
    } catch (failure) {
      if (!isOutcomeUnknown(failure)) createAttempt = undefined
      throw failure
    }
  })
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
      accepted = await post(`${detailsPath()}/messages`, { text: message }, messageAttempt.key)
      messageAttempt = undefined
    } catch (failure) {
      if (!isOutcomeUnknown(failure)) messageAttempt = undefined
      throw failure
    }
    if (!alive) return
    syncVersion++
    followingLatest.value = true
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
      if (!isOutcomeUnknown(failure)) answerAttempt = undefined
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
    const result = await readApi<Details>(`${detailsPath()}?offset=${queryOffset}`)
    if (!alive || requestVersion !== syncVersion) return
    const anchorIndex = anchorId ? result.turns.findIndex((turn) => turn.run_id === anchorId) : -1
    if (anchorId && anchorIndex === -1) {
      await loadDetails({ force: true })
      return
    }
    const previousFirst = turnList.value?.firstElementChild
    const previousTop = previousFirst?.getBoundingClientRect().top
    const displayed = new Set(turns.value.map((turn) => turn.run_id))
    const olderSlice = anchorIndex >= 0 ? result.turns.slice(0, anchorIndex) : result.turns
    const prepended = olderSlice.filter((turn) => !displayed.has(turn.run_id))
    turns.value = [...prepended, ...turns.value]
    older.value = result.next_offset
    await nextTick()
    if (!alive || requestVersion !== syncVersion) return
    if (previousFirst && previousTop !== undefined) {
      window.scrollBy(0, previousFirst.getBoundingClientRect().top - previousTop)
    }
    updateScrollPosition()
  })
}

function startPreview() {
  return action(async () => {
    const result = await post(`${detailsPath()}/preview`)
    if (!alive) return
    if (details.value) details.value = { ...details.value, preview_url: result.url }
  })
}

async function initialize() {
  loading.value = true
  await action(async () => {
    if (props.sessionId) await loadDetails({ force: true })
    else {
      const registered = await readApi<{ projects: Project[] }>('projects')
      if (!alive) return
      projects.value = registered.projects
      await loadList()
    }
  })
  loading.value = false
}

function refreshVisible() {
  if (!busy.value && details.value && document.visibilityState === 'visible') {
    void loadDetails().catch(() => undefined)
  }
}

onMounted(() => {
  void initialize()
  if (props.sessionId) {
    document.addEventListener('visibilitychange', refreshVisible)
    window.addEventListener('scroll', updateScrollPosition, { passive: true })
    window.addEventListener('resize', updateScrollPosition)
    timer = window.setInterval(() => {
      if (turnPending.value) refreshVisible()
    }, 4000)
  }
})

onUnmounted(() => {
  alive = false
  document.removeEventListener('visibilitychange', refreshVisible)
  window.removeEventListener('scroll', updateScrollPosition)
  window.removeEventListener('resize', updateScrollPosition)
  window.clearInterval(timer)
})
</script>

<template>
  <a v-if="sessionId" class="back-link" href="#sessions">All sessions</a>
  <section class="panel" :aria-busy="loading || busy">
    <p v-if="loading" role="status">Loading…</p>
    <template v-else-if="!sessionId">
      <form class="new-task-form" @submit.prevent="create">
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
    <template v-else-if="details">
      <p>{{ details.project_name }}</p>
      <h2>{{ details.task_description ?? 'New session' }}</h2>
      <section v-if="details.task_attached" class="session-progress" :data-state="activeState ?? 'idle'"
        role="status" aria-live="polite">
        <strong>{{ details.closed ? 'Session closed.' : currentActivity || 'Ready. Sending a message will start the agent.' }}</strong>
        <p v-if="!details.worktree_ready">The first message creates a separate Git worktree for this task.</p>
        <p v-else-if="details.branch">Task branch {{ details.branch }}</p>
        <p v-if="latestTurn?.worktree_write !== undefined">
          Worktree access for this turn: {{ latestTurn.worktree_write ? 'Read and write' : 'Read-only' }}.
        </p>
        <p v-if="turnPending">Your next message is available after this turn finishes.</p>
      </section>
      <div v-if="details.preview_url || details.can_preview" class="session-preview">
        <a v-if="details.preview_url" class="primary-button" :href="details.preview_url"
          target="_blank" rel="noopener noreferrer">Open preview</a>
        <button v-else-if="!details.closed" class="secondary-button" type="button" :disabled="busy || turnPending" @click="startPreview">
          {{ busy ? 'Starting preview…' : 'Start preview' }}
        </button>
        <small v-if="details.preview_url">Preview is served from this task's read-only build.</small>
      </div>
      <p v-else-if="details.has_static_build && !details.preview_configured" class="session-preview-note">
        To open previews on your phone, configure a separate private HTTPS origin with AGC_PREVIEW_ORIGIN.
      </p>
      <details v-if="!details.closed && !details.task_attached && tasks.length">
        <summary>Attach an existing task</summary>
        <form class="new-task-form" @submit.prevent="attach">
          <label for="session-task">Task</label>
          <select id="session-task" v-model="taskId" required :disabled="busy">
            <option value="" disabled>Choose a task</option>
            <option v-for="task in tasks" :key="task.task_id" :value="task.task_id">{{ task.description }}</option>
          </select>
          <button class="primary-button" type="submit" :disabled="busy || !taskId">Attach task</button>
        </form>
      </details>
      <template v-if="details.task_attached">
        <button v-if="older !== null" class="secondary-button" type="button" :disabled="busy" @click="loadOlder">
          Older messages
        </button>
        <ol v-if="turns.length" ref="turnList" class="conversation-turns">
          <li v-for="turn in turns" :key="turn.run_id">
            <strong>You</strong>
            <p>{{ turn.instruction }}</p>
            <strong>Codex</strong>
            <MessageText v-if="turn.reply" :text="turn.reply" />
            <p v-else class="task-status">{{ turn.state === 'queued' ? 'Queued on your Mac' : turn.state === 'starting' ? 'Preparing worktree and sandbox' : turn.state === 'active' ? 'Working in the isolated task sandbox' : statusLabel(turn.state) }}</p>
          </li>
        </ol>
        <section v-if="!details.closed && details.decision?.options" class="session-decision" aria-labelledby="decision-heading">
          <h3 id="decision-heading">
            {{ details.decision.kind === 'worktree_write' ? 'Permission required' : 'Decision required' }}
          </h3>
          <strong v-if="details.decision.kind === 'worktree_write'">Worktree write access</strong>
          <p>{{ details.decision.question }}</p>
          <template v-if="details.decision.kind === 'worktree_write'">
            <p v-if="details.decision.write_enabled_for_next_turn" role="status">
              Worktree write access is enabled for new turns. End this read-only turn and send a new message to use it.
            </p>
            <p v-else>
              This turn stays read-only. To allow edits, enable worktree write access for
              {{ details.decision.agent_id }} in <a href="#agents">Agents and permissions</a>, end this turn,
              then send a new message.
            </p>
          </template>
          <div class="decision-options">
            <button v-for="(label, value) in details.decision.options" :key="value"
              class="secondary-button" type="button" :disabled="busy" @click="answerDecision(value)">{{ label }}</button>
          </div>
          <p>Without an answer, this turn ends after 15 minutes or when its time limit is reached.</p>
        </section>
      </template>
      <form v-if="details.can_send" class="new-task-form" @submit.prevent="send">
        <label for="session-message">Message</label>
        <p v-if="!details.task_attached">Sending your first message starts Codex in a separate workspace for this session.</p>
        <textarea id="session-message" v-model="text" rows="4" maxlength="4000" required :disabled="busy" />
        <button class="primary-button" type="submit"
          :disabled="busy || !text.trim() || turnPending">Send message</button>
      </form>
      <p v-else-if="details.closed">Reopen this session to send another message.</p>
      <p v-else>This task is unavailable for new messages.</p>
      <div class="task-actions" role="group" aria-label="Manage session">
        <template v-if="confirmDelete">
          <p>Delete this session from Sessions and Inbox? The linked task, its files and run history will be kept.</p>
          <button type="button" class="secondary-button" :disabled="busy || turnPending"
            @click="changeLifecycle('delete')">Confirm delete</button>
          <button type="button" class="secondary-button" :disabled="busy" @click="confirmDelete = false">Cancel</button>
        </template>
        <template v-else>
          <button v-if="details.closed" type="button" class="secondary-button" :disabled="busy"
            @click="changeLifecycle('reopen')">Reopen session</button>
          <button v-else type="button" class="secondary-button" :disabled="busy || turnPending"
            @click="changeLifecycle('close')">Close session</button>
          <button type="button" class="secondary-button" :disabled="busy || turnPending"
            @click="confirmDelete = true">Delete session</button>
        </template>
      </div>
    </template>
    <button v-if="!loading && latestTurn && !followingLatest" type="button" class="jump-to-latest"
      aria-label="Jump to latest message" @click="jumpToLatest">
      <span aria-hidden="true">↓</span>
    </button>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <button v-if="error && !details && !loading" class="secondary-button" type="button" @click="initialize">Try again</button>
  </section>
</template>

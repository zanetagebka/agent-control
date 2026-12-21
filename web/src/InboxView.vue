<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'

import { useInboxCount } from './inbox-count'
import { readApi } from './read-api'

type Attention = {
  session_id: string
  project_name: string
  task_description: string
  inbox_reason: 'new_reply' | 'decision_required' | 'permission_required' | 'failed' | 'outcome_unknown'
  updated_at: string
}

const reasons = {
  new_reply: 'Unread reply',
  decision_required: 'Decision required',
  permission_required: 'Permission required',
  failed: 'Turn failed',
  outcome_unknown: 'Check the outcome',
}
const sessions = ref<Attention[]>([])
const nextOffset = ref<number | null>(null)
type InboxPage = {
  sessions: Attention[]
  next_offset: number | null
  action_required_count?: number
  unread_reply_count?: number
}

const inbox = useInboxCount()
const actionCount = ref(0)
const unreadCount = ref(0)
const loading = ref(false)
const error = ref('')
let timer: number | undefined
let paging = false

async function load(offset = 0, background = false) {
  if (loading.value) return
  if (offset > 0) paging = true
  loading.value = true
  if (!background) error.value = ''
  try {
    const result = await readApi<InboxPage>(`inbox?offset=${offset}`)
    sessions.value = offset ? [...sessions.value, ...result.sessions] : result.sessions
    nextOffset.value = result.next_offset
    if (result.action_required_count !== undefined) {
      actionCount.value = result.action_required_count
      inbox.setCount(result.action_required_count)
    }
    if (result.unread_reply_count !== undefined) unreadCount.value = result.unread_reply_count
  } catch (failure) {
    if (!background) error.value = failure instanceof Error ? failure.message : 'Could not load Inbox.'
  } finally {
    loading.value = false
  }
}

function refreshVisible() {
  if (!paging && !error.value && document.visibilityState === 'visible') void load(0, true)
}

onMounted(() => {
  void load()
  timer = window.setInterval(refreshVisible, 10000)
  document.addEventListener('visibilitychange', refreshVisible)
})

onUnmounted(() => {
  window.clearInterval(timer)
  document.removeEventListener('visibilitychange', refreshVisible)
})
</script>

<template>
  <section class="panel" :aria-busy="loading">
    <p class="inbox-summary" role="status">
      {{ actionCount }} need action · {{ unreadCount }} {{ unreadCount === 1 ? 'unread reply' : 'unread replies' }}
    </p>
    <ul v-if="sessions.length" class="data-list">
      <li v-for="entry in sessions" :key="entry.session_id">
        <a :href="`#sessions/${encodeURIComponent(entry.session_id)}`">
          <span class="inbox-item-title">
            {{ entry.task_description }}
            <span class="attention-indicator" :data-reason="entry.inbox_reason" aria-hidden="true"></span>
          </span>
          <small>{{ entry.project_name }} · {{ reasons[entry.inbox_reason] }} · {{ new Date(entry.updated_at).toLocaleString('en-GB') }}</small>
        </a>
      </li>
    </ul>
    <p v-else-if="loading" role="status">Loading…</p>
    <p v-else-if="!error">No unread replies or sessions that need action.</p>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <button v-if="nextOffset !== null || error" class="secondary-button" type="button" :disabled="loading"
      @click="load(nextOffset ?? 0)">{{ error ? 'Try again' : 'More sessions' }}</button>
  </section>
</template>

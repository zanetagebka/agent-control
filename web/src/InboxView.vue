<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'

import { readApi } from './read-api'

type Attention = {
  session_id: string
  project_name: string
  task_description: string
  state: 'finished' | 'failed' | 'outcome_unknown'
  updated_at: string
}

const reasons = {
  finished: 'New reply',
  failed: 'Turn failed',
  outcome_unknown: 'Check the outcome',
}
const sessions = ref<Attention[]>([])
const nextOffset = ref<number | null>(null)
const pendingCount = ref(0)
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
    const result = await readApi<{ sessions: Attention[]; next_offset: number | null; pending_count?: number }>(`inbox?offset=${offset}`)
    sessions.value = offset ? [...sessions.value, ...result.sessions] : result.sessions
    nextOffset.value = result.next_offset
    if (result.pending_count !== undefined) pendingCount.value = result.pending_count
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
      {{ pendingCount }} {{ pendingCount === 1 ? 'session needs' : 'sessions need' }} your attention
    </p>
    <ul v-if="sessions.length" class="data-list">
      <li v-for="entry in sessions" :key="entry.session_id">
        <a :href="`#sessions/${encodeURIComponent(entry.session_id)}`">
          <span class="inbox-item-title">
            {{ entry.task_description }}
            <span class="attention-indicator" aria-hidden="true"></span>
          </span>
          <small>{{ entry.project_name }} · {{ reasons[entry.state] }} · {{ new Date(entry.updated_at).toLocaleString('en-GB') }}</small>
        </a>
      </li>
    </ul>
    <p v-else-if="loading" role="status">Loading…</p>
    <p v-else-if="!error">No sessions need your attention.</p>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <button v-if="nextOffset !== null || error" class="secondary-button" type="button" :disabled="loading"
      @click="load(nextOffset ?? 0)">{{ error ? 'Try again' : 'More sessions' }}</button>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'

import type { SessionDetails, Turn } from './session-types'

const props = defineProps<{
  details: SessionDetails
  activeState: string | null
  latestTurn?: Turn
  turnPending: boolean
  busy: boolean
}>()

const emit = defineEmits<{
  startPreview: []
}>()

const currentActivity = computed(() => {
  const state = props.activeState
  if (state === 'queued') return 'Message queued on your Mac.'
  if (state === 'starting' && !props.details.worktree_ready) return 'Creating an isolated task worktree.'
  if (state === 'starting') return 'Preparing the agent sandbox.'
  if (state === 'active') return 'Codex is working in the task sandbox.'
  if (state === 'waiting_for_decision') {
    return props.details.decision?.kind === 'worktree_write'
      ? 'Codex is waiting for a decision about write access.'
      : 'Codex is waiting for your decision.'
  }
  if (state === 'stop_requested') return 'Stopping the current turn.'
  if (state === 'finished') return 'This turn is complete.'
  if (state === 'failed') return 'This turn failed. Open Inbox for the result.'
  if (state === 'outcome_unknown') return 'The run stopped before its outcome was confirmed. Check Inbox.'
  return ''
})
</script>

<template>
  <section
    v-if="details.task_attached"
    class="session-progress"
    :data-state="activeState ?? 'idle'"
    role="status"
    aria-live="polite"
  >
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
    <button
      v-else-if="!details.closed"
      class="secondary-button"
      type="button"
      :disabled="busy || turnPending"
      @click="emit('startPreview')"
    >
      {{ busy ? 'Starting preview…' : 'Start preview' }}
    </button>
    <small v-if="details.preview_url">Preview is served from this task's read-only build.</small>
  </div>
  <p v-else-if="details.has_static_build && !details.preview_configured" class="session-preview-note">
    To open previews on your phone, configure a separate private HTTPS origin with AGC_PREVIEW_ORIGIN.
  </p>
</template>

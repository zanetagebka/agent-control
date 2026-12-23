<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'

import MessageText from './MessageText.vue'
import { statusLabel } from './read-api'
import type { Turn } from './session-types'

const props = defineProps<{
  turns: Turn[]
  hasOlder: boolean
  busy: boolean
  loading: boolean
  decisionId?: string | null
}>()

const emit = defineEmits<{
  loadOlder: []
}>()

const turnList = ref<HTMLOListElement | null>(null)
const followingLatest = ref(true)
const latestTurn = computed(() => props.turns.at(-1))

function updateScrollPosition() {
  const page = document.scrollingElement
  if (page && !props.loading && latestTurn.value) {
    followingLatest.value = page.scrollHeight - page.scrollTop - page.clientHeight <= 48
  }
}

function jumpToLatest() {
  if (props.loading || !latestTurn.value) return
  followingLatest.value = true
  const page = document.scrollingElement
  if (page) window.scrollTo(0, page.scrollHeight)
}

function followLatest() {
  followingLatest.value = true
}

function captureAnchor() {
  const element = turnList.value?.firstElementChild ?? null
  return { element, top: element?.getBoundingClientRect().top }
}

function restoreAnchor(anchor: { element: Element | null; top: number | undefined }) {
  if (anchor.element && anchor.top !== undefined) {
    window.scrollBy(0, anchor.element.getBoundingClientRect().top - anchor.top)
  }
  updateScrollPosition()
}

watch(
  [
    () => props.loading,
    () => latestTurn.value?.run_id,
    () => latestTurn.value?.reply,
    () => latestTurn.value?.state,
    () => props.decisionId,
  ],
  () => {
    if (followingLatest.value) jumpToLatest()
  },
  { flush: 'post' },
)

onMounted(() => {
  window.addEventListener('scroll', updateScrollPosition, { passive: true })
  window.addEventListener('resize', updateScrollPosition)
  jumpToLatest()
})

onUnmounted(() => {
  window.removeEventListener('scroll', updateScrollPosition)
  window.removeEventListener('resize', updateScrollPosition)
})

defineExpose({ captureAnchor, restoreAnchor, followLatest })
</script>

<template>
  <button v-if="hasOlder" class="secondary-button" type="button" :disabled="busy" @click="emit('loadOlder')">
    Older messages
  </button>
  <ol v-if="turns.length" ref="turnList" class="conversation-turns">
    <li v-for="turn in turns" :key="turn.run_id">
      <strong>You</strong>
      <p>{{ turn.instruction }}</p>
      <strong>Codex</strong>
      <MessageText v-if="turn.reply" :text="turn.reply" />
      <p v-else class="task-status">
        {{
          turn.state === 'queued'
            ? 'Queued on your Mac'
            : turn.state === 'starting'
              ? 'Preparing worktree and sandbox'
              : turn.state === 'active'
                ? 'Working in the isolated task sandbox'
                : statusLabel(turn.state)
        }}
      </p>
    </li>
  </ol>
  <button
    v-if="!loading && latestTurn && !followingLatest"
    type="button"
    class="jump-to-latest"
    aria-label="Jump to latest message"
    @click="jumpToLatest"
  >
    <span aria-hidden="true">↓</span>
  </button>
</template>

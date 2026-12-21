<script setup lang="ts">
import type { Decision } from './session-types'

defineProps<{
  decision: Decision
  busy: boolean
}>()

const emit = defineEmits<{
  answer: [optionId: string]
}>()
</script>

<template>
  <section v-if="decision.options" class="session-decision" aria-labelledby="decision-heading">
    <h3 id="decision-heading">
      {{ decision.kind === 'worktree_write' ? 'Permission required' : 'Decision required' }}
    </h3>
    <strong v-if="decision.kind === 'worktree_write'">Worktree write access</strong>
    <p>{{ decision.question }}</p>
    <template v-if="decision.kind === 'worktree_write'">
      <p v-if="decision.write_enabled_for_next_turn" role="status">
        Worktree write access is enabled for new turns. End this read-only turn and send a new message to use it.
      </p>
      <p v-else>
        This turn stays read-only. To allow edits, enable worktree write access for
        {{ decision.agent_id }} in <a href="#agents">Agents and permissions</a>, end this turn,
        then send a new message.
      </p>
    </template>
    <div class="decision-options">
      <button
        v-for="(label, value) in decision.options"
        :key="value"
        class="secondary-button"
        type="button"
        :disabled="busy"
        @click="emit('answer', value)"
      >{{ label }}</button>
    </div>
    <p>Without an answer, this turn ends after 15 minutes or when its time limit is reached.</p>
  </section>
</template>

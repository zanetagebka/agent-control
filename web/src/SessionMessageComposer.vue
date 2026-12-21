<script setup lang="ts">
defineProps<{
  modelValue: string
  canSend: boolean
  closed: boolean
  taskAttached: boolean
  busy: boolean
  turnPending: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: string]
  send: []
}>()
</script>

<template>
  <form v-if="canSend" class="new-task-form" @submit.prevent="emit('send')">
    <label for="session-message">Message</label>
    <p v-if="!taskAttached">Sending your first message starts Codex in a separate workspace for this session.</p>
    <textarea
      id="session-message"
      :value="modelValue"
      rows="4"
      maxlength="4000"
      required
      :disabled="busy"
      @input="emit('update:modelValue', ($event.target as HTMLTextAreaElement).value)"
    />
    <button
      class="primary-button"
      type="submit"
      :disabled="busy || !modelValue.trim() || turnPending"
    >Send message</button>
  </form>
  <p v-else-if="closed">Reopen this session to send another message.</p>
  <p v-else>This task is unavailable for new messages.</p>
</template>

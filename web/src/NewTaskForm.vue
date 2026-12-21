<script setup lang="ts">
import { ref } from 'vue'

import { isWriteOutcomeUnknown, writeApi } from './read-api'

const props = defineProps<{ projectId: string }>()
const emit = defineEmits<{ cancel: []; created: [taskId: string] }>()
const description = ref('')
const files = ref<File[]>([])
const saving = ref(false)
const error = ref('')
let requestKey: string | undefined

function chooseFiles(event: Event) {
  const input = event.target as HTMLInputElement
  files.value = Array.from(input.files ?? [])
  requestKey = undefined
}

function encode(file: File): Promise<{ name: string; content: string }> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve({ name: file.name, content: String(reader.result).split(',', 2)[1] })
    reader.onerror = () => reject(new Error('Could not read an attachment.'))
    reader.readAsDataURL(file)
  })
}

async function submit() {
  if (saving.value) return
  const instruction = description.value.trim()
  if (!instruction) {
    error.value = 'Enter a task description.'
    return
  }
  if (files.value.length > 5 || files.value.reduce((bytes, file) => bytes + file.size, 0) > 10 * 1024 * 1024) {
    error.value = 'Attach up to five files totaling 10 MiB or less.'
    return
  }
  requestKey ??= crypto.randomUUID()
  error.value = ''
  saving.value = true
  try {
    const attachments = await Promise.all(files.value.map(encode))
    const task = await writeApi<{ task_id?: unknown }>(`projects/${encodeURIComponent(props.projectId)}/tasks`, {
      method: 'POST',
      idempotencyKey: requestKey,
      body: { description: instruction, attachments, start: false },
      timeout: 60_000,
      fallbackError: 'Could not create the task. Try again.',
      transportError: 'Could not confirm the submission. Retry this form to resume the same request.',
    })
    if (typeof task?.task_id !== 'string' || !task.task_id) {
      throw new Error('Could not create the task. Try again.')
    }
    requestKey = undefined
    emit('created', task.task_id)
  } catch (failure) {
    if (!isWriteOutcomeUnknown(failure)) requestKey = undefined
    error.value = failure instanceof Error
      ? failure.message
      : 'Could not confirm the submission. Retry this form to resume the same request.'
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <form class="new-task-form" @submit.prevent="submit">
    <h3>New task</h3>
    <label for="new-task-description">Description</label>
    <textarea
      id="new-task-description" v-model="description" rows="5" maxlength="4000" required
      :disabled="saving" @input="requestKey = undefined"
    />
    <label for="new-task-attachments">Attachments</label>
    <input
      id="new-task-attachments" type="file" multiple aria-describedby="attachment-limit"
      :disabled="saving" @change="chooseFiles"
    >
    <small id="attachment-limit">Up to five files, 10 MiB total.</small>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <div class="new-task-actions">
      <button class="primary-button" type="submit" :disabled="saving">
        {{ saving ? 'Saving task…' : 'Save task' }}
      </button>
      <button class="secondary-button" type="button" :disabled="saving" @click="emit('cancel')">Cancel</button>
    </div>
  </form>
</template>

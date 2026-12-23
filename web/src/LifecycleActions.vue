<script setup lang="ts">
import { ref, watch } from 'vue'

const props = withDefaults(defineProps<{
  entityLabel: string
  closed: boolean
  busy: boolean
  canClose?: boolean
  canReopen?: boolean
  canDelete?: boolean
  deleteWarning: string
  ariaLabel?: string
  resetKey?: string | number
}>(), {
  canClose: true,
  canReopen: true,
  canDelete: true,
})

const emit = defineEmits<{
  close: []
  reopen: []
  delete: []
}>()

const confirmingDelete = ref(false)

watch(() => props.resetKey, () => {
  confirmingDelete.value = false
})

function confirmDelete() {
  confirmingDelete.value = false
  emit('delete')
}
</script>

<template>
  <div class="task-actions" :role="ariaLabel ? 'group' : undefined" :aria-label="ariaLabel">
    <template v-if="confirmingDelete">
      <p>{{ deleteWarning }}</p>
      <button type="button" class="secondary-button" :disabled="busy || canDelete === false" @click="confirmDelete">
        Confirm delete
      </button>
      <button type="button" class="secondary-button" :disabled="busy" @click="confirmingDelete = false">
        Cancel
      </button>
    </template>
    <template v-else>
      <button
        v-if="closed"
        type="button"
        class="secondary-button"
        :disabled="busy || canReopen === false"
        @click="emit('reopen')"
      >Reopen {{ entityLabel }}</button>
      <button
        v-else
        type="button"
        class="secondary-button"
        :disabled="busy || canClose === false"
        @click="emit('close')"
      >Close {{ entityLabel }}</button>
      <button
        type="button"
        class="secondary-button"
        :disabled="busy || canDelete === false"
        @click="confirmingDelete = true"
      >Delete {{ entityLabel }}</button>
    </template>
  </div>
</template>

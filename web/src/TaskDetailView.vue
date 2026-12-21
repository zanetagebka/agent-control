<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'

import LifecycleActions from './LifecycleActions.vue'
import { type Project, type ProjectTask, projectLink } from './project-types'
import { readApi, statusLabel, writeApi } from './read-api'
import TaskRunView from './TaskRunView.vue'

const props = defineProps<{ project: Project; taskId: string }>()
const task = ref<ProjectTask | null>(null)
const loading = ref(false)
const error = ref('')
const refresh = ref(0)
const starting = ref(false)
const startError = ref('')
const lifecycleError = ref('')
const savingLifecycle = ref(false)
let alive = true

async function startTask() {
  if (!task.value || starting.value) return
  const taskId = task.value.task_id
  starting.value = true
  startError.value = ''
  try {
    const result = await writeApi<{ run_id?: unknown }>(`tasks/${encodeURIComponent(taskId)}/start`, {
      method: 'POST',
      timeout: 6000,
      fallbackError: 'Could not start the task.',
    })
    if (!alive) return
    if (typeof result?.run_id !== 'string' || !result.run_id) throw new Error('Could not start the task.')
    if (task.value?.task_id === taskId) {
      task.value = {
        ...task.value,
        status: task.value.status === 'saved' ? 'queued' : task.value.status,
        run_id: result.run_id,
        can_start: false,
      }
    }
  } catch (failure) {
    if (alive && task.value?.task_id === taskId) {
      startError.value = failure instanceof Error ? failure.message : 'Could not start the task.'
    }
  } finally {
    if (alive) starting.value = false
  }
}

function showRetried(runId: string) {
  if (task.value) task.value = { ...task.value, run_id: runId }
}

async function changeTask(action: 'close' | 'delete' | 'reopen') {
  if (!task.value || savingLifecycle.value) return
  const taskId = task.value.task_id
  const projectId = task.value.project_id
  savingLifecycle.value = true
  lifecycleError.value = ''
  try {
    const path = `tasks/${encodeURIComponent(taskId)}`
    const remove = action === 'delete'
    await writeApi(remove ? path : `${path}/${action}`, {
      method: remove ? 'DELETE' : 'POST',
      timeout: 20_000,
      fallbackError: 'Could not change the task.',
    })
    if (!alive || task.value?.task_id !== taskId) return
    if (remove) window.location.hash = projectLink(projectId)
    else refresh.value++
  } catch (failure) {
    if (alive && task.value?.task_id === taskId) {
      lifecycleError.value = failure instanceof Error ? failure.message : 'Could not change the task.'
    }
  } finally {
    if (alive) savingLifecycle.value = false
  }
}

watch(
  () => [props.project.project_id, props.taskId, refresh.value] as const,
  async ([projectId, taskId], _previous, onCleanup) => {
    let active = true
    onCleanup(() => { active = false })
    loading.value = true
    error.value = ''
    startError.value = ''
    lifecycleError.value = ''
    task.value = null
    try {
      const selected = await readApi<ProjectTask>(`tasks/${encodeURIComponent(taskId)}`)
      if (!active) return
      if (selected.project_id !== projectId) throw new Error('This task does not belong to the selected project.')
      task.value = selected
    } catch (failure) {
      if (active) error.value = failure instanceof Error ? failure.message : 'Could not load projects. Try again.'
    } finally {
      if (active) loading.value = false
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => { alive = false })
</script>

<template>
  <a class="back-link" :href="projectLink(project.project_id)">Back to project</a>
  <section class="panel" :aria-busy="loading">
    <h2>{{ project.name }}</h2>
    <p v-if="loading" role="status">Loading…</p>
    <template v-else-if="error">
      <p class="error" role="alert">{{ error }}</p>
      <button class="secondary-button" type="button" @click="refresh++">Try again</button>
    </template>
    <template v-else-if="task">
      <h2>{{ task.description }}</h2>
      <dl class="facts">
        <div><dt>Status</dt><dd class="task-status">{{ statusLabel(task.status) }}</dd></div>
        <div><dt>Updated</dt><dd>{{ new Date(task.updated_at).toLocaleString('en-GB') }}</dd></div>
        <div v-if="!task.run_id"><dt>Run</dt><dd>No run yet</dd></div>
      </dl>
      <button v-if="task.can_start" class="primary-button" type="button" :disabled="starting" @click="startTask">
        {{ starting ? 'Starting task…' : 'Start task' }}
      </button>
      <p v-if="startError" class="error" role="alert">{{ startError }}</p>
      <TaskRunView
        v-if="task.run_id"
        :key="task.run_id"
        :task-id="task.task_id"
        :run-id="task.run_id"
        @retried="showRetried"
      />
      <LifecycleActions
        v-if="task.can_manage"
        entity-label="task"
        :closed="task.status === 'closed'"
        :busy="savingLifecycle"
        :can-close="!starting"
        :can-delete="!starting"
        :reset-key="`${project.project_id}:${taskId}`"
        delete-warning="Remove this task from the project list? Its files and run history will be retained on the Mac."
        @close="changeTask('close')"
        @reopen="changeTask('reopen')"
        @delete="changeTask('delete')"
      />
      <p v-if="lifecycleError" class="error" role="alert">{{ lifecycleError }}</p>
    </template>
  </section>
</template>

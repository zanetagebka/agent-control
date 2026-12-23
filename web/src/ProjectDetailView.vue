<script setup lang="ts">
import { ref, watch } from 'vue'

import CodexConnection from './CodexConnection.vue'
import NewTaskForm from './NewTaskForm.vue'
import { type Project, type ProjectTask, TASK_STATUSES, taskLink } from './project-types'
import { readApi, statusLabel } from './read-api'

const props = defineProps<{ project: Project; status: string }>()
const emit = defineEmits<{ 'update:status': [status: string] }>()
const tasks = ref<ProjectTask[]>([])
const loading = ref(false)
const error = ref('')
const creating = ref(false)
const refresh = ref(0)

function showCreated(taskId: string) {
  creating.value = false
  window.location.hash = taskLink(props.project.project_id, taskId).slice(1)
}

watch(
  () => [props.project.project_id, props.status, refresh.value] as const,
  async ([projectId, taskStatus], _previous, onCleanup) => {
    let active = true
    onCleanup(() => { active = false })
    loading.value = true
    error.value = ''
    tasks.value = []
    try {
      const query = taskStatus ? `?status=${encodeURIComponent(taskStatus)}` : ''
      const result = await readApi<{ tasks: ProjectTask[] }>(
        `projects/${encodeURIComponent(projectId)}/tasks${query}`,
      )
      if (active) tasks.value = result.tasks
    } catch (failure) {
      if (active) error.value = failure instanceof Error ? failure.message : 'Could not load projects. Try again.'
    } finally {
      if (active) loading.value = false
    }
  },
  { immediate: true },
)

function updateStatus(event: Event) {
  emit('update:status', (event.currentTarget as HTMLSelectElement).value)
}
</script>

<template>
  <a class="back-link" href="#projects">All projects</a>
  <section class="panel" :aria-busy="loading">
    <h2>{{ project.name }}</h2>
    <NewTaskForm v-if="creating" :project-id="project.project_id" @cancel="creating = false" @created="showCreated" />
    <button v-else class="primary-button" type="button" @click="creating = true">New task</button>
    <label for="task-status">Task status</label>
    <select id="task-status" :value="status" @change="updateStatus">
      <option value="">All statuses</option>
      <option v-for="value in TASK_STATUSES" :key="value" :value="value">{{ statusLabel(value) }}</option>
    </select>
    <p v-if="loading" role="status">Loading…</p>
    <template v-else-if="error">
      <p class="error" role="alert">{{ error }}</p>
      <button class="secondary-button" type="button" @click="refresh++">Try again</button>
    </template>
    <ul v-else-if="tasks.length" class="data-list">
      <li v-for="entry in tasks" :key="entry.task_id">
        <a :href="taskLink(project.project_id, entry.task_id)">
          <span>{{ entry.description }}</span>
          <small class="task-status">{{ statusLabel(entry.status) }}</small>
        </a>
      </li>
    </ul>
    <p v-else>{{ status ? 'No tasks match this status.' : 'This project has no tasks yet.' }}</p>
  </section>
  <CodexConnection :key="project.project_id" :project-id="project.project_id" />
</template>

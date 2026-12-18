<script setup lang="ts">
import { ref, watch } from 'vue'

import { readApi, statusLabel } from './read-api'
import NewTaskForm from './NewTaskForm.vue'
import TaskRunView from './TaskRunView.vue'

type Project = { project_id: string; name: string }
type Task = {
  task_id: string
  project_id: string
  description: string
  status: string
  run_id: string | null
  updated_at: string
}

const props = defineProps<{ projectId: string; taskId: string }>()
const projects = ref<Project[]>([])
const tasks = ref<Task[]>([])
const project = ref<Project | null>(null)
const task = ref<Task | null>(null)
const status = ref('')
const loading = ref(false)
const error = ref('')
const refresh = ref(0)
const creating = ref(false)
const statuses = [
  'queued', 'planned', 'sandbox_ready', 'awaiting_approval',
  'sandbox_failed', 'changes_requested', 'accepted', 'merged', 'rejected',
]

function projectLink(id: string) {
  return `#projects/${encodeURIComponent(id)}`
}

function showCreated(taskId: string) {
  creating.value = false
  window.location.hash = `projects/${encodeURIComponent(props.projectId)}/tasks/${encodeURIComponent(taskId)}`
}

watch(() => [props.projectId, props.taskId], () => { creating.value = false })

watch(
  () => [props.projectId, props.taskId, status.value, refresh.value] as const,
  async ([projectId, taskId, taskStatus], _previous, onCleanup) => {
    let active = true
    onCleanup(() => { active = false })
    loading.value = true
    error.value = ''
    task.value = null
    tasks.value = []
    try {
      const { projects: registered } = await readApi<{ projects: Project[] }>('projects')
      if (!active) return
      projects.value = registered
      project.value = registered.find((entry) => entry.project_id === projectId) ?? null
      if (!projectId) return
      if (!project.value) throw new Error('This project is no longer registered on your Mac.')
      if (taskId) {
        const selected = await readApi<Task>(`tasks/${encodeURIComponent(taskId)}`)
        if (selected.project_id !== projectId) throw new Error('This task does not belong to the selected project.')
        if (active) task.value = selected
      } else {
        const query = taskStatus ? `?status=${encodeURIComponent(taskStatus)}` : ''
        const result = await readApi<{ tasks: Task[] }>(`projects/${encodeURIComponent(projectId)}/tasks${query}`)
        if (active) tasks.value = result.tasks
      }
    } catch (failure) {
      if (!active) return
      error.value = failure instanceof Error ? failure.message : 'Could not load projects. Try again.'
    } finally {
      if (active) loading.value = false
    }
  },
  { immediate: true },
)
</script>

<template>
  <a v-if="projectId" class="back-link" :href="taskId ? projectLink(projectId) : '#projects'">
    {{ taskId ? 'Back to project' : 'All projects' }}
  </a>
  <a v-else class="back-link" href="#projects/add">Add project</a>
  <section class="panel" :aria-busy="loading">
    <h2 v-if="projectId && project">{{ project.name }}</h2>
    <template v-if="projectId && !taskId && project">
      <NewTaskForm v-if="creating" :project-id="projectId" @cancel="creating = false" @created="showCreated" />
      <button v-else class="primary-button" type="button" @click="creating = true">New task</button>
    </template>
    <template v-if="projectId && !taskId && project">
      <label for="task-status">Task status</label>
      <select id="task-status" v-model="status">
        <option value="">All statuses</option>
        <option v-for="value in statuses" :key="value" :value="value">{{ statusLabel(value) }}</option>
      </select>
    </template>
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
      <TaskRunView v-if="task.run_id" :key="task.run_id" :task-id="task.task_id" :run-id="task.run_id" />
    </template>
    <template v-else-if="projectId">
      <ul v-if="tasks.length" class="data-list">
        <li v-for="entry in tasks" :key="entry.task_id">
          <a :href="`${projectLink(projectId)}/tasks/${encodeURIComponent(entry.task_id)}`">
            <span>{{ entry.description }}</span>
            <small class="task-status">{{ statusLabel(entry.status) }}</small>
          </a>
        </li>
      </ul>
      <p v-else>{{ status ? 'No tasks match this status.' : 'This project has no tasks yet.' }}</p>
    </template>
    <ul v-else-if="projects.length" class="data-list">
      <li v-for="entry in projects" :key="entry.project_id">
        <a :href="projectLink(entry.project_id)">{{ entry.name }}</a>
      </li>
    </ul>
    <p v-else>Add a Git repository to see it here.</p>
  </section>
</template>

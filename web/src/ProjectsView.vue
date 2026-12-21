<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'

import { readApi, statusLabel } from './read-api'
import CodexConnection from './CodexConnection.vue'
import NewTaskForm from './NewTaskForm.vue'
import TaskRunView from './TaskRunView.vue'
import { request, useSession } from './session'

type Project = { project_id: string; name: string }
type Task = {
  task_id: string
  project_id: string
  description: string
  status: string
  run_id: string | null
  updated_at: string
  can_start: boolean
  can_manage: boolean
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
const starting = ref(false)
const startError = ref('')
const lifecycleError = ref('')
const savingLifecycle = ref(false)
const confirmDelete = ref(false)
const session = useSession()
let alive = true
const statuses = [
  'saved', 'queued', 'planned', 'sandbox_ready', 'awaiting_approval',
  'sandbox_failed', 'changes_requested', 'accepted', 'merged', 'rejected', 'closed',
]

function projectLink(id: string) {
  return `#projects/${encodeURIComponent(id)}`
}

function showCreated(taskId: string) {
  creating.value = false
  window.location.hash = `projects/${encodeURIComponent(props.projectId)}/tasks/${encodeURIComponent(taskId)}`
}

watch(() => [props.projectId, props.taskId], () => {
  creating.value = false
  startError.value = ''
  lifecycleError.value = ''
  confirmDelete.value = false
})

async function startTask() {
  if (!task.value || starting.value) return
  const taskId = task.value.task_id
  starting.value = true
  startError.value = ''
  try {
    const response = await request(`tasks/${encodeURIComponent(taskId)}/start`, { method: 'POST' })
    if (response.status === 401) void session.synchronize()
    const result = await response.json().catch(() => undefined) as { run_id?: unknown; error?: { message?: string } } | undefined
    if (!alive) return
    if (!response.ok) throw new Error(result?.error?.message ?? 'Could not start the task.')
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
    const response = await request(remove ? path : `${path}/${action}`, { method: remove ? 'DELETE' : 'POST' }, 20_000)
    if (response.status === 401) void session.synchronize()
    if (!response.ok) {
      const result = await response.json().catch(() => undefined)
      if (!alive) return
      throw new Error(result?.error?.message ?? 'Could not change the task.')
    }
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
  () => [props.projectId, props.taskId, status.value, refresh.value] as const,
  async ([projectId, taskId, taskStatus], _previous, onCleanup) => {
    let active = true
    onCleanup(() => { active = false })
    loading.value = true
    error.value = ''
    task.value = null
    tasks.value = []
    try {
      if (!projectId) {
        const { projects: registered } = await readApi<{ projects: Project[] }>('projects')
        if (!active) return
        projects.value = registered
        project.value = null
        return
      }
      if (project.value?.project_id !== projectId) {
        const cached = projects.value.find((entry) => entry.project_id === projectId) ?? null
        if (cached) {
          project.value = cached
        } else {
          const { projects: registered } = await readApi<{ projects: Project[] }>('projects')
          if (!active) return
          projects.value = registered
          project.value = registered.find((entry) => entry.project_id === projectId) ?? null
        }
      }
      if (!project.value) throw new Error('This project is no longer registered on your Mac.')
      if (taskId) {
        const selected = await readApi<Task>(`tasks/${encodeURIComponent(taskId)}`)
        if (!active) return
        if (selected.project_id !== projectId) throw new Error('This task does not belong to the selected project.')
        task.value = selected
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

onBeforeUnmount(() => { alive = false })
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
      <button v-if="task.can_start" class="primary-button" type="button" :disabled="starting" @click="startTask">
        {{ starting ? 'Starting task…' : 'Start task' }}
      </button>
      <p v-if="startError" class="error" role="alert">{{ startError }}</p>
      <TaskRunView
        v-if="task.run_id" :key="task.run_id" :task-id="task.task_id" :run-id="task.run_id" @retried="showRetried"
      />
      <div v-if="task.can_manage" class="task-actions">
        <template v-if="confirmDelete">
          <p>Remove this task from the project list? Its files and run history will be retained on the Mac.</p>
          <button class="secondary-button" type="button" :disabled="savingLifecycle" @click="changeTask('delete')">Confirm delete</button>
          <button class="secondary-button" type="button" :disabled="savingLifecycle" @click="confirmDelete = false">Cancel</button>
        </template>
        <template v-else>
          <button
            v-if="task.status !== 'closed'" class="secondary-button" type="button"
            :disabled="savingLifecycle || starting" @click="changeTask('close')"
          >Close task</button>
          <button
            v-else class="secondary-button" type="button" :disabled="savingLifecycle" @click="changeTask('reopen')"
          >Reopen task</button>
          <button
            class="secondary-button" type="button" :disabled="savingLifecycle || starting" @click="confirmDelete = true"
          >Delete task</button>
        </template>
      </div>
      <p v-if="lifecycleError" class="error" role="alert">{{ lifecycleError }}</p>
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
  <CodexConnection v-if="project && !taskId" :key="project.project_id" :project-id="project.project_id" />
</template>

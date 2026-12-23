<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import ProjectDetailView from './ProjectDetailView.vue'
import ProjectsListView from './ProjectsListView.vue'
import type { Project } from './project-types'
import { readApi } from './read-api'
import TaskDetailView from './TaskDetailView.vue'

const props = defineProps<{ projectId: string; taskId: string }>()
const projects = ref<Project[]>([])
const loadedRegistry = ref(false)
const loading = ref(false)
const error = ref('')
const refresh = ref(0)
const taskStatus = ref('')
let lastRefresh = 0

const selectedProject = computed(
  () => projects.value.find((entry) => entry.project_id === props.projectId) ?? null,
)

watch(() => props.projectId, () => {
  taskStatus.value = ''
})

watch(
  () => [props.projectId, refresh.value] as const,
  async ([projectId, refreshCount], _previous, onCleanup) => {
    const manualRetry = refreshCount !== lastRefresh
    lastRefresh = refreshCount
    const needRegistry = manualRetry || (!projectId ? !loadedRegistry.value : !selectedProject.value)
    if (!needRegistry) {
      error.value = ''
      return
    }
    let active = true
    onCleanup(() => { active = false })
    loading.value = true
    error.value = ''
    try {
      const { projects: registered } = await readApi<{ projects: Project[] }>('projects')
      if (!active) return
      projects.value = registered
      loadedRegistry.value = true
      if (projectId && !registered.some((entry) => entry.project_id === projectId)) {
        error.value = 'This project is no longer registered on your Mac.'
      }
    } catch (failure) {
      if (active) error.value = failure instanceof Error ? failure.message : 'Could not load projects. Try again.'
    } finally {
      if (active) loading.value = false
    }
  },
  { immediate: true },
)
</script>

<template>
  <ProjectsListView
    v-if="!projectId"
    :projects="projects"
    :loading="loading"
    :error="error"
    @retry="refresh++"
  />
  <template v-else-if="selectedProject">
    <TaskDetailView
      v-if="taskId"
      :key="`${selectedProject.project_id}:${taskId}`"
      :project="selectedProject"
      :task-id="taskId"
    />
    <ProjectDetailView
      v-else
      :key="selectedProject.project_id"
      :project="selectedProject"
      :status="taskStatus"
      @update:status="taskStatus = $event"
    />
  </template>
  <template v-else>
    <a class="back-link" href="#projects">All projects</a>
    <section class="panel" :aria-busy="loading">
      <p v-if="loading" role="status">Loading…</p>
      <template v-else-if="error">
        <p class="error" role="alert">{{ error }}</p>
        <button class="secondary-button" type="button" @click="refresh++">Try again</button>
      </template>
    </section>
  </template>
</template>

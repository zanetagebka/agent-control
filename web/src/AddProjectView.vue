<script setup lang="ts">
import { onMounted, ref } from 'vue'

import { writeApi } from './read-api'
import { request, useSession } from './session'

type Folder = {
  path: string
  name: string
  parent: string | null
  folders: string[]
  is_repository: boolean
}

const session = useSession()
const folder = ref<Folder | null>(null)
const loading = ref(false)
const error = ref('')

async function browse(path = '') {
  loading.value = true
  error.value = ''
  try {
    const response = await request(`project-folders?${new URLSearchParams({ path })}`)
    if (response.status === 401) void session.synchronize()
    if (!response.ok) {
      error.value = 'This folder is unavailable. Check the approved working folder on your Mac.'
      return
    }
    folder.value = await response.json() as Folder
  } catch {
    error.value = 'Cannot reach your Mac. Check Tailscale and try again.'
  } finally {
    loading.value = false
  }
}

async function addProject() {
  if (!folder.value?.is_repository) return
  loading.value = true
  error.value = ''
  try {
    const project = await writeApi<{ project_id?: unknown }>('projects', {
      method: 'POST',
      body: { path: folder.value.path },
      timeout: 6000,
      fallbackError: 'This repository could not be added. Choose a Git repository inside the approved working folder.',
    })
    if (typeof project?.project_id !== 'string' || !project.project_id) {
      error.value = 'This repository could not be added. Choose a Git repository inside the approved working folder.'
      return
    }
    window.location.hash = `projects/${encodeURIComponent(project.project_id)}`
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : 'Cannot reach your Mac. Check Tailscale and try again.'
  } finally {
    loading.value = false
  }
}

onMounted(() => void browse())
</script>

<template>
  <a class="back-link" href="#projects">All projects</a>
  <section class="panel" :aria-busy="loading">
    <template v-if="folder">
      <h2>{{ folder.name }}</h2>
      <button
        v-if="folder.parent !== null" class="secondary-button" type="button" :disabled="loading"
        @click="browse(folder.parent)"
      >Up one folder</button>
      <p v-if="folder.is_repository">Git repository</p>
      <button
        v-if="folder.is_repository" class="primary-button" type="button" :disabled="loading"
        @click="addProject"
      >Add project</button>
      <ul v-if="folder.folders.length" class="data-list">
        <li v-for="name in folder.folders" :key="name">
          <button type="button" :disabled="loading" @click="browse([folder.path, name].filter(Boolean).join('/'))">
            {{ name }}
          </button>
        </li>
      </ul>
      <p v-else-if="!folder.is_repository">This folder has no subfolders.</p>
    </template>
    <p v-if="loading" role="status">Loading…</p>
    <template v-if="error">
      <p class="error" role="alert">{{ error }}</p>
      <button v-if="!folder" class="secondary-button" type="button" :disabled="loading" @click="browse()">
        Try again
      </button>
    </template>
  </section>
</template>

<script setup lang="ts">
import { type Project, projectLink } from './project-types'

defineProps<{
  projects: Project[]
  loading: boolean
  error: string
}>()

const emit = defineEmits<{
  retry: []
}>()
</script>

<template>
  <a class="back-link" href="#projects/add">Add project</a>
  <section class="panel" :aria-busy="loading">
    <p v-if="loading" role="status">Loading…</p>
    <template v-else-if="error">
      <p class="error" role="alert">{{ error }}</p>
      <button class="secondary-button" type="button" @click="emit('retry')">Try again</button>
    </template>
    <ul v-else-if="projects.length" class="data-list">
      <li v-for="entry in projects" :key="entry.project_id">
        <a :href="projectLink(entry.project_id)">{{ entry.name }}</a>
      </li>
    </ul>
    <p v-else>Add a Git repository to see it here.</p>
  </section>
</template>

<script setup lang="ts">
import { nextTick, onMounted, onUnmounted, ref, watch } from 'vue'

import AddProjectView from './AddProjectView.vue'
import AgentsView from './AgentsView.vue'
import HomeView from './HomeView.vue'
import { useInboxCount } from './inbox-count'
import InboxView from './InboxView.vue'
import LoginView from './LoginView.vue'
import ProjectsView from './ProjectsView.vue'
import { useSession } from './session'
import SessionDetailView from './SessionDetailView.vue'
import SessionsListView from './SessionsListView.vue'
import { SCREENS, useHashRoute } from './use-hash-route'
import { useVisiblePolling } from './use-visible-polling'

const session = useSession()
const inbox = useInboxCount()
const heading = ref<HTMLHeadingElement | null>(null)
const content = ref<HTMLElement | null>(null)

async function focusHeading() {
  await nextTick()
  heading.value?.focus()
}

const { screen, projectId, taskId, conversationId, addingProject, pageTitle } = useHashRoute({
  onNavigate: () => {
    void focusHeading()
    void inbox.refresh()
  },
})

useVisiblePolling({
  intervalMs: 10_000,
  onTick: () => void inbox.refresh(),
  onVisible: () => {
    void session.synchronize()
    void inbox.refresh()
  },
})

watch(
  () => session.authenticated,
  (authenticated) => {
    if (authenticated) void inbox.refresh()
    else inbox.reset()
  },
  { immediate: true },
)

onMounted(() => {
  void session.synchronize()
  window.addEventListener('online', session.synchronize)
  window.addEventListener('offline', session.markOffline)
})

onUnmounted(() => {
  window.removeEventListener('online', session.synchronize)
  window.removeEventListener('offline', session.markOffline)
})
</script>

<template>
  <a class="skip-link" href="#content" @click.prevent="content?.focus()">Skip to content</a>
  <header class="topbar">
    <div class="topbar-inner">
      <a class="brand" href="#home">
        <img src="/icons/agent-control-192.png" alt="" width="34" height="34">
        Agent Control
      </a>
      <button
        v-if="session.authenticated"
        class="quiet-button"
        type="button"
        :disabled="session.busy"
        @click="session.changeSession('DELETE')"
      >Sign out</button>
    </div>
  </header>

  <div class="workspace" :class="{ 'workspace-signed-in': session.authenticated }">
    <nav v-if="session.authenticated" class="navigation" aria-label="Main navigation">
      <a
        v-for="(label, name) in SCREENS"
        :key="name"
        :href="`#${name}`"
        :aria-current="screen === name ? 'page' : undefined"
      >
        {{ name === 'agents' ? 'Agents' : label }}
        <span
          v-if="name === 'inbox' && inbox.count"
          class="navigation-count"
          :aria-label="`${inbox.count} sessions need action`"
        >{{ inbox.count > 99 ? '99+' : inbox.count }}</span>
      </a>
    </nav>

    <main id="content" ref="content" class="content" tabindex="-1">
      <LoginView v-if="!session.authenticated" @signed-in="focusHeading" />
      <template v-else>
        <header class="page-heading">
          <h1 ref="heading" tabindex="-1">{{ pageTitle }}</h1>
          <p v-if="session.message" class="error" role="alert">{{ session.message }}</p>
        </header>
        <HomeView v-if="screen === 'home'" />
        <AddProjectView v-else-if="addingProject" />
        <ProjectsView v-else-if="screen === 'projects'" :project-id="projectId" :task-id="taskId" />
        <AgentsView v-else-if="screen === 'agents'" />
        <SessionDetailView v-else-if="screen === 'sessions' && conversationId" :key="conversationId" :session-id="conversationId" />
        <SessionsListView v-else-if="screen === 'sessions'" />
        <InboxView v-else />
      </template>
    </main>
  </div>
</template>

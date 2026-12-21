<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'

import AddProjectView from './AddProjectView.vue'
import AgentsView from './AgentsView.vue'
import ConversationSessions from './ConversationSessions.vue'
import InboxView from './InboxView.vue'
import ProjectsView from './ProjectsView.vue'
import { request, useSession } from './session'

const screens = {
  home: 'Home',
  sessions: 'Sessions',
  inbox: 'Inbox',
  projects: 'Projects',
  agents: 'Agents and permissions',
} as const
type Screen = keyof typeof screens

const session = useSession()
const screen = ref<Screen>('home')
const projectId = ref('')
const taskId = ref('')
const conversationId = ref('')
const inboxCount = ref(0)
const addingProject = computed(() => screen.value === 'projects' && projectId.value === 'add' && !taskId.value)
const pageTitle = computed(() => {
  if (addingProject.value) return 'Add project'
  if (screen.value === 'projects' && taskId.value) return 'Task details'
  if (screen.value === 'sessions' && conversationId.value) return 'Session'
  return screens[screen.value]
})
const heading = ref<HTMLHeadingElement | null>(null)
const content = ref<HTMLElement | null>(null)
const password = ref('')
const remember = ref(false)
const statusLabel = computed(() => ({
  checking: 'Checking connection',
  connected: 'Connected to your Mac',
  offline: 'Cannot reach your Mac',
  error: 'Server error',
})[session.connection])
const syncTime = computed(() => session.lastSync?.toLocaleTimeString('en-GB', {
  hour: '2-digit', minute: '2-digit', second: '2-digit',
}) ?? 'Waiting for first check')

function updateScreen() {
  const [name = '', project = '', section = '', task = ''] = window.location.hash.slice(1).split('/')
  screen.value = Object.hasOwn(screens, name) ? name as Screen : 'home'
  projectId.value = ''
  taskId.value = ''
  conversationId.value = ''
  if (screen.value === 'sessions' && /^[a-z0-9-]+$/.test(project)) conversationId.value = project
  if (screen.value === 'projects') {
    try {
      projectId.value = decodeURIComponent(project)
      if (section === 'tasks') taskId.value = decodeURIComponent(task)
    } catch {
      projectId.value = ''
    }
  }
}

async function navigate() {
  updateScreen()
  await nextTick()
  heading.value?.focus()
}

function onVisible() {
  if (document.visibilityState === 'visible') {
    void session.synchronize()
    void updateInboxCount()
  }
}

async function updateInboxCount() {
  if (!session.authenticated) {
    inboxCount.value = 0
    return
  }
  try {
    const response = await request('inbox/count')
    if (response.status === 401) {
      inboxCount.value = 0
      return
    }
    if (response.ok) inboxCount.value = (await response.json()).action_required_count
  } catch {
    // Keep the last count while the Mac is unreachable.
  }
}

async function login() {
  await session.changeSession('POST', password.value, remember.value)
  if (session.authenticated) {
    password.value = ''
    remember.value = false
    await nextTick()
    heading.value?.focus()
  }
}

onMounted(() => {
  updateScreen()
  void session.synchronize()
  void updateInboxCount()
  const countTimer = window.setInterval(updateInboxCount, 10000)
  window.addEventListener('hashchange', navigate)
  window.addEventListener('online', session.synchronize)
  window.addEventListener('offline', session.markOffline)
  document.addEventListener('visibilitychange', onVisible)
  window.addEventListener('hashchange', updateInboxCount)
  onUnmounted(() => window.clearInterval(countTimer))
})

onUnmounted(() => {
  window.removeEventListener('hashchange', navigate)
  window.removeEventListener('hashchange', updateInboxCount)
  window.removeEventListener('online', session.synchronize)
  window.removeEventListener('offline', session.markOffline)
  document.removeEventListener('visibilitychange', onVisible)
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
        v-for="(label, name) in screens"
        :key="name"
        :href="`#${name}`"
        :aria-current="screen === name ? 'page' : undefined"
      >
        {{ name === 'agents' ? 'Agents' : label }}
        <span v-if="name === 'inbox' && inboxCount" class="navigation-count"
          :aria-label="`${inboxCount} sessions need action`">{{ inboxCount > 99 ? '99+' : inboxCount }}</span>
      </a>
    </nav>

    <main id="content" ref="content" class="content" tabindex="-1">
      <section v-if="!session.authenticated" class="panel login-panel" aria-labelledby="login-heading">
        <h1 id="login-heading">Sign in</h1>
        <form v-if="session.initialized" class="login-form" @submit.prevent="login">
          <label for="password">Password</label>
          <input
            id="password" v-model="password" name="password"
            type="password" autocomplete="current-password" autocapitalize="none"
            spellcheck="false" maxlength="128" required
          >
          <label class="remember-session">
            <input v-model="remember" type="checkbox">
            Keep me signed in for 30 days
          </label>
          <button type="submit" class="primary-button" :disabled="session.busy">
            {{ session.busy ? 'Signing in…' : 'Sign in' }}
          </button>
          <p v-if="session.message" class="error" role="alert">{{ session.message }}</p>
        </form>
        <p class="connection-line" role="status">
          <span class="status-dot" :data-connection="session.connection" aria-hidden="true"></span>
          {{ statusLabel }}
        </p>
        <p v-if="session.connection === 'offline'">Check that Tailscale is connected on your phone and Mac.</p>
      </section>

      <template v-else>
        <header class="page-heading">
          <h1 ref="heading" tabindex="-1">{{ pageTitle }}</h1>
          <p v-if="session.message" class="error" role="alert">{{ session.message }}</p>
        </header>
        <section v-if="screen === 'home'" class="panel">
          <h2>Connection</h2>
          <p class="connection-line" role="status">
            <span class="status-dot" :data-connection="session.connection" aria-hidden="true"></span>
            {{ statusLabel }}
          </p>
          <p v-if="session.connection === 'offline'">Check Tailscale on your phone and Mac.</p>
          <dl class="facts">
            <div><dt>Last sync</dt><dd>{{ syncTime }}</dd></div>
          </dl>
          <button type="button" class="secondary-button" :disabled="session.busy" @click="session.synchronize">
            Check connection
          </button>
        </section>
        <AddProjectView v-else-if="addingProject" />
        <ProjectsView v-else-if="screen === 'projects'" :key="projectId" :project-id="projectId" :task-id="taskId" />
        <AgentsView v-else-if="screen === 'agents'" />
        <ConversationSessions v-else-if="screen === 'sessions'" :key="conversationId" :session-id="conversationId" />
        <InboxView v-else />
      </template>
    </main>
  </div>
</template>

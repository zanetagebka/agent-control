import { computed, onMounted, onUnmounted, ref } from 'vue'

export const SCREENS = {
  home: 'Home',
  sessions: 'Sessions',
  inbox: 'Inbox',
  projects: 'Projects',
  agents: 'Agents and permissions',
} as const

export type Screen = keyof typeof SCREENS

export function useHashRoute(options: { onNavigate?: () => void } = {}) {
  const screen = ref<Screen>('home')
  const projectId = ref('')
  const taskId = ref('')
  const conversationId = ref('')

  const addingProject = computed(
    () => screen.value === 'projects' && projectId.value === 'add' && !taskId.value,
  )

  const pageTitle = computed(() => {
    if (addingProject.value) return 'Add project'
    if (screen.value === 'projects' && taskId.value) return 'Task details'
    if (screen.value === 'sessions' && conversationId.value) return 'Session'
    return SCREENS[screen.value]
  })

  function updateScreen() {
    const [name = '', project = '', section = '', task = ''] = window.location.hash.slice(1).split('/')
    screen.value = Object.hasOwn(SCREENS, name) ? name as Screen : 'home'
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

  function handleHashChange() {
    updateScreen()
    options.onNavigate?.()
  }

  onMounted(() => {
    updateScreen()
    window.addEventListener('hashchange', handleHashChange)
  })

  onUnmounted(() => {
    window.removeEventListener('hashchange', handleHashChange)
  })

  return { screen, projectId, taskId, conversationId, addingProject, pageTitle }
}

<script setup lang="ts">
import { ref } from 'vue'

import ConnectionStatus from './ConnectionStatus.vue'
import { useSession } from './session'

const emit = defineEmits<{ signedIn: [] }>()
const session = useSession()
const password = ref('')
const remember = ref(false)

async function login() {
  await session.changeSession('POST', password.value, remember.value)
  if (session.authenticated) {
    password.value = ''
    remember.value = false
    emit('signedIn')
  }
}
</script>

<template>
  <section class="panel login-panel" aria-labelledby="login-heading">
    <h1 id="login-heading">Sign in</h1>
    <form v-if="session.initialized" class="login-form" @submit.prevent="login">
      <label for="password">Password</label>
      <input
        id="password"
        v-model="password"
        name="password"
        type="password"
        autocomplete="current-password"
        autocapitalize="none"
        spellcheck="false"
        maxlength="128"
        required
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
    <ConnectionStatus offline-hint="Check that Tailscale is connected on your phone and Mac." />
  </section>
</template>

import { createPinia } from 'pinia'
import { registerSW } from 'virtual:pwa-register'
import { createApp } from 'vue'

import App from './App.vue'
import './style.css'

createApp(App).use(createPinia()).mount('#app')
registerSW({ immediate: true })

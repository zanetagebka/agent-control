import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'
import { VitePWA } from 'vite-plugin-pwa'

export default defineConfig({
  plugins: [
    vue(),
    VitePWA({
      registerType: 'autoUpdate',
      manifest: {
        name: 'Agent Control',
        short_name: 'Agent Control',
        lang: 'en',
        start_url: '/',
        scope: '/',
        display: 'standalone',
        theme_color: '#101821',
        background_color: '#101821',
        icons: [
          { src: '/icons/agent-control-192.png', sizes: '192x192', type: 'image/png' },
          { src: '/icons/agent-control-512.png', sizes: '512x512', type: 'image/png' },
        ],
      },
      workbox: {
        inlineWorkboxRuntime: true,
        navigateFallback: '/index.html',
        navigateFallbackDenylist: [/^\/api(?:\/|$)/],
        globPatterns: ['index.html', 'assets/**/*.{js,css}', 'icons/*.png'],
      },
    }),
  ],
})

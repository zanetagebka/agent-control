<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{ text: string }>()
const parts = computed(() => {
  const result = []
  const markdownLink = /\[([^\]]+)\]\(([^)]+)\)/g
  let start = 0
  for (const match of props.text.matchAll(markdownLink)) {
    const index = match.index ?? 0
    if (index > start) result.push({ kind: 'text', value: props.text.slice(start, index) })
    const [, label, rawUrl] = match
    let url: URL | undefined
    try {
      url = new URL(rawUrl)
    } catch {
      url = undefined
    }
    if (url && ['https:', 'http:'].includes(url.protocol)) {
      result.push({ kind: 'link', label, url: url.href })
    } else if (rawUrl.startsWith('sandbox:')) {
      result.push({ kind: 'sandbox', label })
    } else {
      result.push({ kind: 'text', value: match[0] })
    }
    start = index + match[0].length
  }
  if (start < props.text.length) result.push({ kind: 'text', value: props.text.slice(start) })
  return result.length ? result : [{ kind: 'text', value: props.text }]
})
</script>

<template>
  <p class="message-text"><template v-for="(part, index) in parts" :key="index"><a
    v-if="part.kind === 'link'" :href="part.url" target="_blank" rel="noopener noreferrer"
  >{{ part.label }}</a><span v-else-if="part.kind === 'sandbox'">{{ part.label }}<small
    class="unavailable-preview-link"
  > (available inside the agent sandbox only)</small></span><template v-else>{{ part.value }}</template></template></p>
</template>

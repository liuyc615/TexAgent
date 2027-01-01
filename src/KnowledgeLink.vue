<script setup>
import { computed, inject } from 'vue'
import { can } from './session.js'
import { parseReference } from './knowledgeReference.js'

const props = defineProps({ reference: String, quote: Object, usage: String, searchResult: Boolean })
const { index, preview } = inject('knowledgePreview')
const target = computed(() => parseReference(props.reference))
const entry = computed(() => index.value.get(props.reference?.split('#')[0]))
const title = computed(() => props.quote?.title || entry.value?.title || props.reference)
const suffix = computed(() => {
  const section = props.quote?.section_path
  const parts = []
  if (entry.value?.duplicate) parts.push(target.value.document)
  if (section && section !== '正文') parts.push(section)
  if (target.value?.chunk) parts.push('分段 ' + (Number(props.reference.split('#')[1]) + 1))
  return parts.join(' · ')
})
</script>

<template>
  <span v-if="!target">{{ reference }}</span>
  <span v-else-if="!can('knowledge:read')">无权查看</span>
  <button v-else type="button" class="citation-link" aria-haspopup="dialog"
    :title="[title, suffix, reference].filter(Boolean).join(' · ')"
    @click.stop="preview({ ...target, reference, title, quote, usage, searchResult })">
    {{ title }}<template v-if="suffix"> · {{ suffix }}</template>
  </button>
</template>

<style scoped>
button.citation-link { display:inline; padding:0; border:0; background:none; font:inherit; font-size:13px;
  font-weight:600; line-height:1.55; color:#087669; text-align:left; white-space:normal; overflow-wrap:anywhere; cursor:pointer }
.citation-link:is(:hover,:focus-visible) { text-decoration:underline; text-underline-offset:3px }
.knowledge-item-static .citation-link, .message-citation .citation-link {
  display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; min-width:0 }
</style>

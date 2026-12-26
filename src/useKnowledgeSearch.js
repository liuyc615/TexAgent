import { computed, ref, shallowRef, watch } from 'vue'
import { submit } from './session.js'

export function useKnowledgeSearch(props, send = submit) {
  const messages = computed(() => props.conversations.flatMap(c =>
    c.messages.filter(m => m.id && m.direction === 'inbound').reverse().map(m => ({
      id: m.id, text: m.text || '', conversation: c.id, company: c.company,
    }))))
  const messageId = ref(props.currentId || messages.value[0]?.id || '')
  const selected = computed(() => messages.value.find(item => item.id === messageId.value))
  const query = ref('')
  const scope = ref('public')
  const topK = ref('')
  const product = ref('')
  const color = ref('')
  const busy = ref(false)
  const error = ref('')
  const result = shallowRef(null)
  const canSearch = computed(() => !!selected.value && !!query.value.trim() && !busy.value)
  let revision = 0

  watch(selected, message => {
    query.value = message?.text.slice(0, 2000) || ''
    product.value = ''
    color.value = ''
  }, { immediate: true })
  watch(() => props.currentId, id => {
    if (id && messages.value.some(message => message.id === id)) messageId.value = id
  }, { flush: 'sync' })
  // A response for another message, visibility, or published version is stale.
  watch([messageId, query, scope, topK, product, color, () => props.documents], () => {
    revision++
    busy.value = false
    result.value = null
    error.value = ''
  }, { flush: 'sync' })

  async function search() {
    if (!canSearch.value) return
    const requestRevision = revision
    busy.value = true
    error.value = ''
    result.value = null
    const payload = { query: query.value.trim(), scope: scope.value, message_id: messageId.value }
    if (topK.value !== '') payload.top_k = Number(topK.value)
    if (product.value.trim()) payload.product_id = product.value.trim()
    if (color.value.trim()) payload.color_code = color.value.trim()
    try {
      const data = await send('/batches/' + encodeURIComponent(props.batchId) + '/knowledge/search', payload)
      if (requestRevision === revision) result.value = data
    } catch (failure) {
      if (requestRevision === revision) error.value = failure.message
    } finally {
      if (requestRevision === revision) busy.value = false
    }
  }

  return { messages, messageId, query, scope, topK, product, color, busy, error, result, canSearch, search }
}

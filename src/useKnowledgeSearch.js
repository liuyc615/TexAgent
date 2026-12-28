import { computed, ref, shallowRef, watch } from 'vue'
import { submit } from './session.js'

export function useKnowledgeSearch(props, send = submit) {
  const messages = computed(() => props.conversations.flatMap(c =>
    c.messages.filter(m => m.id && m.direction === 'inbound').reverse().map(m => ({
      id: m.id, text: m.text || '', conversation: c.id, company: c.company,
    }))))
  const messageId = ref(props.currentId || '')
  const selected = computed(() => messages.value.find(item => item.id === messageId.value))
  const query = ref('')
  const scope = ref('public')
  const topK = ref(5)
  const product = ref('')
  const color = ref('')
  const mode = ref('hybrid')
  const minCosine = ref(0.6)
  const minLexical = ref(0.1)
  const rerank = ref(false)
  const busy = ref(false)
  const error = ref('')
  const result = shallowRef(null)
  const canSearch = computed(() => !!query.value.trim() && (!messageId.value || !!selected.value) && !busy.value)
  let revision = 0

  watch(messageId, () => {
    const message = selected.value
    if (!message) {
      product.value = ''
      color.value = ''
      return
    }
    query.value = message.text.slice(0, 2000)
    const model = message.text.match(/\bJX-\d{3}\b/i)
    const shade = message.text.match(/\b\d{2}-\d{4}\b/)
    product.value = model?.[0].toUpperCase() || ''
    color.value = shade?.[0] || ''
  }, { immediate: true })
  watch(() => props.currentId, id => {
    if (id && messageId.value && messages.value.some(message => message.id === id)) messageId.value = id
  }, { flush: 'sync' })
  watch([messageId, query, scope, topK, product, color, mode, minCosine, minLexical, rerank, () => props.documents], () => {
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
    const payload = {
      query: query.value.trim(), scope: scope.value, mode: mode.value, top_k: Number(topK.value),
      ...(mode.value !== 'keyword' && { min_cosine: Number(minCosine.value) }),
      ...(mode.value !== 'vector' && { min_lexical: Number(minLexical.value) }),
      rerank: mode.value === 'hybrid' && Boolean(rerank.value),
    }
    if (messageId.value) payload.message_id = messageId.value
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

  return {
    messages, messageId, selected, query, scope, topK, product, color, mode, minCosine, minLexical,
    rerank, busy, error, result, canSearch, search,
  }
}

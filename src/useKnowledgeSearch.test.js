import assert from 'node:assert/strict'
import test from 'node:test'
import { reactive, nextTick } from 'vue'
import { useKnowledgeSearch } from './useKnowledgeSearch.js'

function fixture(send) {
  const props = reactive({
    batchId: 'B-1', currentId: 'M1', documents: [],
    conversations: [{ id: 'V01', company: '样例', messages: [
      { id: 'M1', direction: 'inbound', text: '原问题' },
      { id: 'M2', direction: 'outbound', text: '回复' },
      { id: 'M3', direction: 'inbound', text: '另一条问题' },
    ] }],
  })
  const state = useKnowledgeSearch(props, send)
  return { props, state }
}

test('linked tests use inbound messages and explicit temporary parameters', async () => {
  const calls = []
  const { state, props } = fixture(async (path, data) => { calls.push([path, data]); return { items: [] } })
  assert.deepEqual(state.messages.value.map(m => m.id), ['M3', 'M1'])
  await state.search()
  assert.deepEqual(calls[0], ['/batches/B-1/knowledge/search', {
    query: '原问题', scope: 'public', message_id: 'M1', top_k: 5, mode: 'hybrid', min_cosine: 0.6, min_lexical: 0.1, rerank: false,
  }])
  state.topK.value = 3
  state.scope.value = 'internal'
  state.product.value = ' JX-220 '
  state.color.value = '007'
  state.query.value = '克重'
  assert.equal(state.result.value, null)
  await state.search()
  assert.deepEqual(calls[1][1], {
    query: '克重', scope: 'internal', message_id: 'M1', product_id: 'JX-220', color_code: '007', top_k: 3, mode: 'hybrid', min_cosine: 0.6, min_lexical: 0.1, rerank: false,
  })
  state.messageId.value = 'M3'
  await nextTick()
  assert.equal(state.query.value, '另一条问题')
  assert.equal(state.product.value, '')
  assert.equal(state.color.value, '')
  state.messageId.value = 'M2'
  await state.search()
  assert.equal(calls.length, 2)
  props.currentId = 'M3'
  await nextTick()
  assert.equal(state.messageId.value, 'M3')
  assert.equal(state.query.value, '另一条问题')
})

test('scope changes discard late internal results and publishing clears old hits', async () => {
  let finish
  const { state, props } = fixture(async (_, data) => data.scope === 'internal'
    ? new Promise(resolve => { finish = resolve }) : { items: ['public'] })
  state.scope.value = 'internal'
  const pending = state.search()
  assert.equal(state.busy.value, true)
  state.scope.value = 'public'
  await state.search()
  finish({ items: ['internal'] })
  await pending
  assert.deepEqual(state.result.value.items, ['public'])
  props.documents = [{ id: 'K1', version: 2 }]
  assert.equal(state.result.value, null)
})

test('failed trial search can be retried and does not keep stale errors', async () => {
  let attempt = 0
  const { state } = fixture(async () => {
    if (attempt++ === 0) throw new Error('型号不一致')
    return { items: [] }
  })
  await state.search()
  assert.equal(state.error.value, '型号不一致')
  assert.equal(state.canSearch.value, true)
  await state.search()
  assert.equal(state.error.value, '')
  assert.deepEqual(state.result.value.items, [])
})

test('independent vector test needs no conversation or keyword settings', async () => {
  let sent
  const state = useKnowledgeSearch({ conversations: [], batchId: 'B' }, async (_, data) => { sent = data })
  state.query.value = '缩水'
  state.mode.value = 'vector'
  await state.search()
  assert.deepEqual(sent, { query: '缩水', scope: 'public', mode: 'vector', top_k: 5, min_cosine: 0.6, rerank: false })
})

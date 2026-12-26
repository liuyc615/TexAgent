import test from 'node:test'
import assert from 'node:assert/strict'
import { backendApi } from './backendApi.js'
import { viewer } from './session.js'

test('confirmed ticket API keeps its title, review description, and original customer text distinct', async () => {
  const previousFetch = globalThis.fetch
  let requestOptions
  viewer.value = { batch_id: 'batch-one', csrf_token: 'test-token' }
  globalThis.fetch = async (_url, options) => {
    requestOptions = options
    return { ok: true, async json() { return { ticket_id: 'TK-TEST' } } }
  }
  try {
    const response = await backendApi.confirmTicket(
      'V01', 'action-one', 'high', '19-4024 色差复核',
      '核对确认样和留样。', '客户原话：样布偏紫。', 'ORDER-1',
    )
    assert.equal(response.ticket_id, 'TK-TEST')
    const sent = JSON.parse(requestOptions.body)
    assert.deepEqual(
      { title: sent.title, description: sent.description, customer_text: sent.customer_text },
      { title: '19-4024 色差复核', description: '核对确认样和留样。', customer_text: '客户原话：样布偏紫。' },
    )
  } finally {
    globalThis.fetch = previousFetch
    viewer.value = null
  }
})

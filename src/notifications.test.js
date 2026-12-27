import test from 'node:test'
import assert from 'node:assert/strict'
import { useNotifications } from './notifications.js'

test('notification count comes from all unread reminders and refreshes after acknowledgement', async () => {
  const notice = { id: 'event', acknowledged: false }
  let reads = 0
  const writes = []
  const state = useNotifications('batch', async () => {
    reads++
    return { items: [{ ...notice, acknowledged: reads > 1 }], unread_count: reads > 1 ? 100 : 101 }
  }, async (...args) => writes.push(args))
  await state.load()
  assert.equal(state.unreadCount.value, 101)
  await state.acknowledge(notice)
  assert.equal(state.unreadCount.value, 100)
  assert.equal(state.items.value[0].acknowledged, true)
  assert.equal(writes[0][0], '/batches/batch/notifications/event:ack')
  await state.acknowledge(state.items.value[0])
  assert.equal(writes.length, 1)
})

test('uncertain writes keep their action ID for explicit retry and release the busy state', async () => {
  const ids = []
  const notice = { id: 'event', acknowledged: false }
  const state = useNotifications('batch', async () => ({ items: [], unread_count: 0 }), async (_, body) => {
    ids.push(body.action_id)
    if (ids.length === 1) throw new Error('connection lost')
  })
  await assert.rejects(state.acknowledge(notice), /connection lost/)
  assert.equal(state.pending.value.size, 0)
  await state.acknowledge(notice)
  assert.equal(ids[0], ids[1])
  assert.equal(state.pending.value.size, 0)
})

test('repeated clicks while acknowledgement is pending submit once', async () => {
  let complete
  let writes = 0
  const gate = new Promise(resolve => { complete = resolve })
  const notice = { id: 'event', acknowledged: false }
  const state = useNotifications('batch', async () => ({ items: [], unread_count: 0 }), async () => {
    writes++
    await gate
  })
  const first = state.acknowledge(notice)
  await state.acknowledge(notice)
  assert.equal(writes, 1)
  complete()
  await first
})

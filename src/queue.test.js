import test from 'node:test'
import assert from 'node:assert/strict'
import { queueRows, ticketMatches } from './queue.js'

test('waiting queue ranks by active priority, due time and first outstanding message', () => {
  const rows = ['a','b','c','d','e'].map((id,i) => ({ id, status: i ? 'pending_agent' : 'waiting_customer', channel: 'web',
    messages: [{ direction:'inbound', time:'2026-12-01T00:0'+i+':00Z' }] }))
  rows[1].messages.push({direction:'outbound',status:'failed'})
  const tickets = ['a','c','d'].map((id,i) => ({ conversation_id:id, source_type:'created', priority:i ? 'high' : 'urgent',
    status:'pending', sla_due_at:'2026-12-0'+(4-i)+'T00:00:00Z' }))
  tickets.push({...tickets[0],conversation_id:'e',status:'resolved'})
  const ids = filter => queueRows(rows,tickets,filter,'').map(r=>r.id)
  assert.deepEqual(ids({}),['d','c','b','e','a'])
  assert.deepEqual(ids({priority:'normal',channel:'web',status:'pending_agent',owner:'unassigned'}),['b','e'])
})
test('ticket filters use Beijing due date and originating message intent', () => {
  const t={priority:'high', intent:'quality',sla_due_at:'2026-12-24T16:00:00Z'}
  assert.ok(ticketMatches(t,{priority:'high',owner:'unassigned',intent:'quality',from:'2026-12-25'}))
  assert.ok(!ticketMatches(t,{to:'2026-12-24'}))
})

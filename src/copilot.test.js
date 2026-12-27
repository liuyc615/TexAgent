import test from 'node:test'
import assert from 'node:assert/strict'
import { matchOrder, replyWarnings } from './copilot.js'

test('only a single current inbound order in the customer scope can prefill a ticket', () => {
  const id = 'TX-20261218-028'
  const item = { orders:[{id,customer_id:'C01'}], customerId:'C01', messages:[{direction:'inbound',text:id}] }
  assert.equal(matchOrder(item).id, id)
  for (const text of ['你好','TX-20261218-029',id+' 和 TX-20261218-029',id+'4']) {
    item.messages.push({direction:'inbound',text})
    assert.equal(matchOrder(item), null)
  }
  item.messages.push({direction:'inbound',text:id})
  item.customerId = 'C02'
  assert.equal(matchOrder(item),null)
})
test('manual draft review flags sensitive prices, claims, commitments and unverified actions', () => {
  assert.equal(replyWarnings('内部参考，已发货，保证质量合格').length,4)
  assert.deepEqual(replyWarnings('我们会核实后回复您。'),[])
})

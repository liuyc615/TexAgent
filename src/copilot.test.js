import test from 'node:test'
import assert from 'node:assert/strict'
import { matchOrder, orderSuggestion, replyWarnings } from './copilot.js'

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

const blue = { id: 'TX-20261218-028', customer_id: 'C01', product_id: 'JX-220', color_code: '19-4024' }
const white = { ...blue, id: 'TX-20261212-009', color_code: '11-0601' }
function conversation(...texts) {
  return { customerId: 'C01', orders: [blue, white],
    messages: texts.map(text => ({ direction: 'inbound', text })) }
}

test('quality follow-up retains a scoped order and its customer source across staff replies', () => {
  const item = conversation('查订单 ' + blue.id, '样布 19-4024 偏紫，请帮我转技术质检核实')
  item.messages.splice(1, 0, { direction: 'outbound', text: white.id })
  assert.deepEqual(orderSuggestion(item), { order: blue, previous: true, text: '查订单 ' + blue.id })
  assert.equal(matchOrder(conversation(blue.id, '19-4024')), blue)
  assert.equal(matchOrder(conversation(blue.id, '这单还有多久？')), blue)
  assert.equal(matchOrder(conversation(blue.id, white.id.toLowerCase())), white)
})

test('do not carry order across mismatches, unknown orders, topic switches or stale context', () => {
  for (const message of ['另一单样布 19-4024', '色号 11-0601', 'JX-145 19-4024', '这单不是上次那单',
    'TX-20261218-999 样布 19-4024', blue.id + ' 和 ' + white.id, '库存 19-4024', '不要关联这单',
    '样布 TX-123 19-4024', '你好']) {
    assert.equal(matchOrder(conversation(blue.id, message)), null, message)
  }
  assert.equal(matchOrder(conversation(blue.id, '你好', '这单')), null)
  assert.equal(matchOrder(conversation(blue.id, '这单', '这单', '这单')), null)
  const other = conversation(blue.id, '这单')
  other.customerId = 'C02'
  assert.equal(matchOrder(other), null)
})

test('a conflicting current entity prevents a historical suggestion', () => {
  const item = conversation(blue.id, '这单请帮忙复核')
  item.entities = { order_id: white.id }
  assert.equal(matchOrder(item), null)
})

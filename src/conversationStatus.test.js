import test from 'node:test'
import assert from 'node:assert/strict'
import { conversationQueueStatus } from './conversationStatus.js'

test('review queue distinguishes unsent drafts, confirmed replies, and human ownership', () => {
  const conversation = { route: 'review', ownerMode: 'ai', messages: [] }
  assert.equal(conversationQueueStatus(conversation), '需人工审核')
  conversation.messages.push({ direction: 'outbound', auto: false })
  assert.equal(conversationQueueStatus(conversation), '已回复')
  conversation.ownerMode = 'human_copilot'
  assert.equal(conversationQueueStatus(conversation), '人工辅助')
  conversation.ownerMode = 'human'
  assert.equal(conversationQueueStatus(conversation), '客服处理')
  conversation.ownerMode = 'pending_takeover'
  assert.equal(conversationQueueStatus(conversation), '待接管')
})

test('completed automatic routes stay clearly marked as demos', () => {
  assert.equal(conversationQueueStatus({ route: 'auto', ownerMode: 'ai', messages: [] }), '演示样例')
})

test('human-only routes never masquerade as a normal automated demo', () => {
  const conversation = { route: 'human_only', ownerMode: 'ai', messages: [] }
  assert.equal(conversationQueueStatus(conversation), '需人工审核')
  conversation.messages.push({ direction: 'outbound', auto: false })
  assert.equal(conversationQueueStatus(conversation), '已回复')
})

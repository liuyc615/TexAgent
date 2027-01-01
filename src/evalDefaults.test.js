import test from 'node:test'
import assert from 'node:assert/strict'
import { liveExperiment, selectChatModel } from './evalDefaults.js'

test('fresh manual evaluations use live hybrid ranking without extra judge calls', () => {
  assert.deepEqual(liveExperiment(), { mode:'live', repeats:1, retrieval:'hybrid', rerank:true, judge:false })
})

test('copy and retry preserve retrieval and leave original snapshot untouched', () => {
  const previous = Object.freeze({ mode:'mock', retrieval:'keyword', model_id:null })
  assert.deepEqual(liveExperiment(previous), { mode:'live', repeats:1, retrieval:'keyword', rerank:false, judge:false })
  assert.equal(liveExperiment({mode:'live', model_id:'selected'}).model_id, 'selected')
})

test('only enabled chat models can be selected, missing explicit model needs a new choice', () => {
  const items = [
    {id:'vector',kind:'embedding',enabled:true,default:true},
    {id:'off',kind:'chat',enabled:false,default:true},
    {id:'other',kind:'chat',enabled:true},
    {id:'default',kind:'chat',enabled:true,default:true}
  ]
  assert.equal(selectChatModel(items).id,'default')
  assert.equal(selectChatModel(items,'other').id,'other')
  assert.equal(selectChatModel(items,'off').id,undefined)
  assert.equal(selectChatModel([]).id,undefined)
})

test('copying old experiments retains business settings without reviving a workflow switch', () => {
  const copy = liveExperiment({workflow_version: 'v1', planning: true, top_k: 7})
  assert.equal(copy.top_k, 7)
  assert.ok(!('workflow_version' in copy))
  assert.ok(!('planning' in copy))
})

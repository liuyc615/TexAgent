import test from 'node:test'
import assert from 'node:assert/strict'
import { presentTraceEvent, traceNodeLabel, traceStatus } from './tracePresentation.js'

test('trace nodes have readable labels and preserve unknown node names', () => {
  assert.equal(traceNodeLabel('understand'), '意图识别')
  assert.equal(traceNodeLabel('custom_node'), 'custom_node')
})

test('failed and unknown states cannot appear as successful', () => {
  assert.deepEqual(traceStatus('failed'), { label: '失败', tone: 'error' })
  assert.equal(traceStatus('degraded').label, '降级回退')
  assert.equal(traceStatus('new_status').label, '未知状态')
})

test('trace presentation preserves zero duration, summaries and errors', () => {
  const result = presentTraceEvent({ node: 'compose', status: 'degraded', duration_ms: 0,
    input: { route: 'review' }, output: { draft_created: true }, error_code: 'HTTP_429' })
  assert.equal(result.durationMs, 0)
  assert.equal(result.errorCode, 'HTTP_429')
  assert.equal(result.input.route, 'review')
  assert.equal(result.source, 'backend')
})

test('missing usage is displayed as unknown and no duration is invented', () => {
  const result = presentTraceEvent({ node: 'compose', status: 'degraded', output: {
    model_call: { requested_model: 'deepseek-test', status: 'fallback', usage_known: false,
      input_tokens: 0, output_tokens: 0, error_code: 'TIMEOUT' },
  } })
  assert.match(result.detail, /用量未返回/)
  assert.equal(result.errorCode, 'TIMEOUT')
  assert.equal(result.durationMs, null)
})

import test from 'node:test'
import assert from 'node:assert/strict'
import { presentTraceEvent, presentTrace, formatDuration, traceOutcome, traceNodeLabel, traceStatus } from './tracePresentation.js'

test('multi-step plan and skipped results are readable and do not inflate evidence', () => {
  const trace = presentTrace({ events: [
    { node: 'plan', output: { source: 'model', condition: { operator: 'gt', meters: '500' },
      steps: [{ tool: 'stock' }, { tool: 'knowledge', depends_on: [0] }] } },
    { node: 'query', output: { results: [{ kind: 'stock', status: 'ok', available_quantity: 500 }] } },
    { node: 'verify_plan', output: { step_results: [
      { tool: 'stock', status: 'ok' }, { tool: 'knowledge', status: 'condition_not_met' },
    ] } },
  ] })
  assert.match(trace.events[0].summary, /模型规划.*超过500.*依赖第1步/)
  assert.match(trace.events[2].summary, /未满足条件/)
  assert.equal(trace.evidence.length, 1)
})

test('selective intent decisions explain why model understanding was skipped', () => {
  const event = presentTraceEvent({ node: 'understand', output: {
    intent: 'stock', entities: { product_id: 'JX-220' }, intent_source: 'rules',
    model_skipped: 'RULE_CONFIDENT',
  } })
  assert.match(event.summary, /规则已明确识别，跳过模型理解/)
})

test('trace nodes have readable labels and preserve unknown node names', () => {
  assert.equal(traceNodeLabel('understand'), '意图识别')
  assert.equal(traceNodeLabel('custom_node'), 'custom_node')
})

test('trace attributes a draft to the selected chunk within a single version', () => {
  const trace = presentTrace({ events: [
    { node: 'query', output: { results: [0, 3].map(i => ({
      kind: 'knowledge', document_id: 'KF-1', version: 2, reference: 'KF-1@2#' + i,
      section_path: '规格 / 验收', status: 'ok',
    })) } },
    { node: 'compose', output: { draft_evidence_refs: ['KF-1@2#3'] } },
  ] })
  assert.deepEqual(trace.evidence.map(row => row.adopted), [false, true])
  assert.match(trace.evidence[1].label, /验收.*KF-1@2#3/)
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

test('timings use the run clock, retain small steps and keep unknown separate from zero', () => {
  const trace = presentTrace({ duration_ms: 10, events: [
    { node: 'query', duration_ms: 2, duration_us: 2100 },
    { node: 'risk_check', duration_ms: 0, duration_us: 16 },
    { node: 'mock_send', duration_ms: null },
  ] })
  assert.equal(trace.events[0].share, 21)
  assert.equal(formatDuration(trace.events[1].durationMs), '0.02 ms')
  assert.equal(trace.events[2].share, null)
  assert.equal(formatDuration(null), '未计时')
  assert.equal(formatDuration(0), '0 ms')
  assert.equal(formatDuration(1250), '1.25 s')
})

test('distinguishes selected draft references from search hits and excludes stale stock', () => {
  const trace = presentTrace({ route: 'review', state: 'waiting_review', events: [
    { node: 'query', output: { results: [
      { kind: 'knowledge', document_id: 'K01', version: 2, status: 'ok' },
      { kind: 'order', order_id: 'A', status: 'ok' },
      { kind: 'stock', status: 'stale' },
    ] } },
    { node: 'compose', input: { route: 'clarify' }, output: {
      draft_evidence_refs: ['K01@2'], route: 'review', reason_code: 'STOCK_STALE_REVIEW',
    } },
  ] })
  assert.equal(traceOutcome(trace), '待客服审核')
  assert.deepEqual(trace.evidence.map(row => row.adopted), [true, false])
  assert.equal(trace.stock, undefined)
  assert.match(trace.events[1].summary, /澄清 → 人工审核/)
})

test('keeps internal references labeled as staff-only in the evidence presentation', () => {
  const trace = presentTrace({ events: [{ node: 'query', output: { results: [
    { kind: 'knowledge', status: 'ok', visibility: 'internal', title: '色差处理 SOP', reference: 'K07@3' },
  ] } }] })
  assert.equal(trace.evidence[0].visibility, 'internal')
  assert.equal(trace.evidence[0].adopted, false)
})

test('shows unknown delivery receipts as pending reconciliation', () => {
  const event = presentTraceEvent({ node: 'mock_send', status: 'failed', input: {}, output: { send_status: 'unknown' }, duration_ms: 1 })
  assert.equal(event.summary, '发送结果待核对')
})

test('V2 trace matches repeated knowledge calls by step ID and marks the else branch', () => {
  const trace = presentTrace({ events: [
    {node:'plan', output:{source:'rules_v2',workflow_version:'v2',condition:{operator:'le',meters:'800'},
      steps:[{id:'s1',tool:'stock',clause:'库存'}, {id:'s2',tool:'knowledge',clause:'门幅',branch:true},
        {id:'s3',tool:'knowledge',clause:'克重',branch:false}]}},
    {node:'verify_plan',output:{step_results:[
      {step_id:'s3',tool:'knowledge',called:true,status:'ok',arguments:{product_id:'JX-220'}},
      {step_id:'s2',tool:'knowledge',called:false,status:'condition_not_met'},
      {step_id:'s1',tool:'stock',called:true,status:'ok'}]}}
  ] })
  assert.match(trace.events[0].summary,/不超过800/)
  assert.equal(trace.tasks[1].called,false)
  assert.match(trace.tasks[2].label,/JX-220.*否则.*克重/)
})

test('color records show the codes used in the draft without suggesting availability', () => {
  const row = { kind: 'colors', product_id: 'JX-220', codes: ['11-0601', '19-4024'], status: 'ok', reference: 'colors:test' }
  const trace = presentTrace({ events: [
    { node: 'query', output: { results: [row] } },
    { node: 'compose', output: { draft_evidence_refs: [row.reference] } },
  ] })
  assert.match(trace.evidence[0].label, /JX-220.*11-0601、19-4024/)
  assert.doesNotMatch(trace.evidence[0].label, /可用|有现货/)
  assert.equal(trace.evidence[0].adopted, true)
})

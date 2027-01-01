import test from 'node:test'
import assert from 'node:assert/strict'
import { parseReference, referenceText, snapshotNotice } from './knowledgeReference.js'
import { presentTrace } from './tracePresentation.js'

const target = parseReference('KF-1@2#1')
const data = { document_id: 'KF-1', version: 2, body: '全文',
  chunks: ['上文', '原文', '下文'].map((text, i) => ({ id: 'KF-1@2#' + i, text })) }

test('separates documents, chunks, and other tool references', () => {
  assert.deepEqual(target, { document: 'KF-1', version: 2, chunk: 'KF-1@2#1' })
  assert.equal(parseReference('K09@1').version, 1)
  assert.equal(parseReference('K09@1#0').chunk, 'K09@1#0')
  for (const value of ['inventory:P1', 'order:123', 'K09@0', 'K09@1#', 'K09@1x', 'a/b@1']) {
    assert.equal(parseReference(value), null)
  }
})

test('only shows neighbors for exact matches, never substitutes another version', () => {
  assert.deepEqual(referenceText(target, data), { text:'原文', changed:false, before:'上文', after:'下文' })
  assert.equal(referenceText(parseReference('KF-1@2'), data).text, '全文')
  assert.equal(referenceText(parseReference('KF-1@2#9'), data).text, undefined)
  assert.equal(referenceText(target, { ...data, version:3 }).text, undefined)
  assert.equal(referenceText(target, null, { body:'摘录' }).text, '摘录')
  assert.deepEqual(referenceText(target, data, { body:'历史原文' }),
    { text:'历史原文', changed:true, before:'', after:'' })
})

test('distinguishes missing snapshots from temporary failures and current searches', () => {
  const passage = referenceText(target, data)
  assert.match(snapshotNotice(target, passage), /没有保存.*片段/)
  assert.match(snapshotNotice(parseReference('KF-1@2'), passage), /没有保存.*正文/)
  assert.match(snapshotNotice(target, passage, null, true), /暂时无法读取/)
  assert.equal(snapshotNotice({ ...target, searchResult: true }, passage), '')
  assert.equal(snapshotNotice(target, passage, { body: '原文' }), '')
  assert.equal(snapshotNotice(target, referenceText(target, null)), '')
})

test('retains reference metadata and separates retrieval, adoption and staff material', () => {
  const results = [1,2,3].map(n => ({ kind:'knowledge', status:'ok', document_id:'K0'+n,
    version:1, title:'资料'+n, visibility:n === 3 ? 'internal' : 'public' }))
  const trace = presentTrace({ run_id:'r', events:[
    { node:'query', output:{ results } }, { node:'compose', output:{ draft_evidence_refs:['K01@1'] } },
  ] })
  assert.deepEqual(trace.evidence.map(e => e.usage), ['草稿采用','仅召回','仅客服可见'])
  assert.equal(trace.evidence[0].reference, 'K01@1')
  assert.equal(trace.evidence[0].runId, 'r')
})

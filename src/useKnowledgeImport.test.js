import assert from 'node:assert/strict'
import test from 'node:test'
import { useKnowledgeImport } from './useKnowledgeImport.js'

const location = { locator: { record: 2, lines: [2, 2] }, body_span: [0, 12], block_span: [0, 12] }
const group = (id, product, color) => ({
  group_id: id, title: '说明 ' + id, product_id: product, color_code: color,
  body: '内容 ' + id, chunks: [{
    section_path: '', start_char: 0, end_char: 12, text: '内容 ' + id, source_spans: [location],
  }],
})
const preview = (id = 'IMP-1', warnings = []) => ({
  import_id: id, filename: 'test.csv', preview_hash: 'hash-1', status: 'ready', warnings,
  length_unit: 'characters', chunk_count: 2, options: {
    encoding: 'auto', delimiter: null, sheet: null, header_row: 1,
    product_column: null, product_id: null, title: null,
  },
  groups: [group('1', 'JX-220', '007'), group('2', 'JX-220', '008')],
})

function fixture({ request, submit, docs = [], drafts = [], saved = [] } = {}) {
  const calls = []
  const api = {
    request: async (...args) => { calls.push(['request', ...args]); return request ? request(...args) : preview() },
    submit: async (...args) => {
      calls.push(['submit', ...args])
      return submit ? submit(...args) : args[0].endsWith(':confirm')
        ? { duplicate: false, drafts: [{ id: 'KF-1' }] } : preview('IMP-1')
    },
  }
  const state = useKnowledgeImport({ batchId: 'B-1', documents: docs, drafts }, result => saved.push(result), api)
  return { state, calls, saved }
}

test('preview blocks warning-bearing groups until review and confirms only selected groups', async () => {
  const { state, calls, saved } = fixture({
    request: async () => preview('IMP-1', ['PDF 文本需要核对']),
  })
  state.choose(new File(['abc'], 'test.csv'))
  await state.parse()
  assert.equal(state.selected.value.length, 2)
  assert.equal(state.canSave.value, false)
  state.checked.value = ['1']
  assert.equal(state.canSave.value, false)
  state.acknowledged.value = true
  assert.equal(state.canSave.value, true)
  await state.confirm()
  assert.deepEqual(calls[1][2].groups, [{ group_id: '1' }])
  assert.equal(calls[1][2].acknowledge_warnings, true)
  assert.equal(state.file.value, null)
  assert.equal(saved[0][0].id, 'KF-1')
})

test('changing options requires a new preview and warning review before saving', async () => {
  const updated = preview('IMP-1', ['检查新表头'])
  updated.preview_hash = 'hash-2'
  updated.options.header_row = 2
  const { state, calls } = fixture({
    request: async () => preview('IMP-1', ['检查表头']),
    submit: async path => path.endsWith(':preview') ? updated : { drafts: [] },
  })
  state.choose(new File(['abc'], 'test.csv'))
  await state.parse()
  state.acknowledged.value = true
  assert.equal(state.canSave.value, true)
  state.options.value.header_row = 2
  await state.confirm()
  assert.equal(calls.length, 1)
  await state.parse()
  assert.equal(calls[1][2].preview_hash, 'hash-1')
  assert.equal(calls[1][2].options.header_row, 2)
  assert.equal(state.acknowledged.value, false)
  assert.equal(state.canSave.value, false)
  state.acknowledged.value = true
  await state.confirm()
  assert.equal(calls[2][2].preview_hash, 'hash-2')
})

test('retries the same unacknowledged upload with the same action id', async () => {
  const ids = []
  let attempts = 0
  const { state } = fixture({ request: async (_, options) => {
    ids.push(options.body.get('action_id'))
    if (!attempts++) throw new Error('网络断开')
    return preview()
  } })
  state.choose(new File(['abc'], 'test.csv'))
  await state.parse()
  assert.equal(state.failure.value, '网络断开')
  await state.parse()
  assert.ok(ids[0])
  assert.equal(ids[1], ids[0])
})

test('a stale preview is reloaded and requires a new group selection', async () => {
  const calls = []
  let first = true
  const { state } = fixture({
    request: async path => {
      calls.push(path)
      if (first) { first = false; return preview() }
      return preview('IMP-1', ['A warning'])
    },
    submit: async () => { const error = new Error('PREVIEW_STALE'); error.payload = { error: { code: 'PREVIEW_STALE' } }; throw error },
  })
  state.choose(new File(['abc'], 'test.csv'))
  await state.parse()
  state.options.value.title = 'edited'
  await state.parse()
  assert.equal(state.preview.value.warnings[0], 'A warning')
  assert.deepEqual(state.checked.value, [])
  assert.match(state.failure.value, /重新勾选/)
  assert.equal(calls.at(-1), '/batches/B-1/knowledge/imports/IMP-1')
})

test('existing versions require matching product and color and cannot target a draft', async () => {
  const docs = [
    { id: 'KF-1', product_id: 'JX-220', color_code: '007', version: 3 },
    { id: 'KF-2', product_id: 'JX-220', color_code: '008', version: 4 },
    { id: 'KF-3', product_id: 'JX-180', color_code: '007', version: 2 },
  ]
  const { state, calls } = fixture({ docs, drafts: [{ id: 'KF-2' }] })
  state.choose(new File(['abc'], 'test.csv'))
  await state.parse()
  assert.equal(state.matches(docs[0], state.group.value), true)
  assert.equal(state.matches(docs[1], state.group.value), false)
  assert.equal(state.matches(docs[2], state.group.value), false)
  state.targets.value['1'] = 'KF-1'
  state.targets.value['2'] = 'KF-2'
  assert.equal(state.canSave.value, false)
  state.checked.value = ['1']
  assert.equal(state.canSave.value, true)
  await state.confirm()
  assert.deepEqual(calls[1][2].groups, [{ group_id: '1', document_id: 'KF-1', expected_version: 3 }])
})

test('overlarge files are rejected locally before upload', () => {
  const { state, calls } = fixture()
  state.choose(new File([new Uint8Array(10 * 1024 * 1024 + 1)], 'large.txt'))
  assert.equal(state.file.value, null)
  assert.equal(calls.length, 0)
})

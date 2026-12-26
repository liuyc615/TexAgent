import { computed, ref, shallowRef } from 'vue'
import { request, submit } from './session.js'

export function useKnowledgeImport(props, onSaved, api = { request, submit }) {
  const sendRequest = api.request
  const sendJson = api.submit
  const path = '/batches/' + encodeURIComponent(props.batchId) + '/knowledge/imports'
  const file = shallowRef(null)
  const preview = shallowRef(null)
  const busy = ref(false)
  const failure = ref('')
  const checked = ref([])
  const targets = ref({})
  const acknowledged = ref(false)
  const current = ref(0)
  const chunkNumber = ref(0)
  const defaults = () => ({ encoding: 'auto', delimiter: '', sheet: '', header_row: 1, product_column: '', product_id: '', title: '' })
  const options = ref(defaults())
  let uploadId, uploadOptions
  const extension = computed(() => file.value?.name.split('.').pop().toLowerCase())
  const optionData = computed(() => Object.fromEntries(Object.entries(options.value).map(([k, v]) =>
    [k, typeof v === 'string' ? v.trim() || null : v])))
  const changed = computed(() => preview.value && Object.entries(optionData.value).some(([k, v]) => preview.value.options[k] !== v))
  const group = computed(() => preview.value?.groups[current.value])
  const chunk = computed(() => group.value?.chunks[chunkNumber.value])
  const selected = computed(() => preview.value?.groups.filter(g => checked.value.includes(g.group_id)) || [])
  const documents = computed(() => props.documents.filter(d => !props.drafts.some(draft => draft.id === d.id)))
  function matches(doc, g) {
    return doc.product_id === g.product_id && (doc.color_code || null) === (g.color_code || null)
  }
  const selection = computed(() => selected.value.map(g => {
    const id = targets.value[g.group_id]
    if (!id) return { group_id: g.group_id }
    const doc = documents.value.find(d => d.id === id && matches(d, g))
    return { group_id: g.group_id, document_id: id, expected_version: doc?.version }
  }))
  const canSave = computed(() => !busy.value && preview.value && !changed.value && selection.value.length > 0
    && selection.value.every(t => !t.document_id || t.expected_version)
    && (!preview.value.warnings.length || acknowledged.value))

  function choose(next) {
    file.value = next
    options.value = defaults()
    preview.value = null
    failure.value = ''
    uploadId = uploadOptions = null
    if (next?.size > 10 * 1024 * 1024) {
      failure.value = '文件不能超过 10 MB，请拆分后重新选择。'
      file.value = null
    }
  }

  function showGroup(index) {
    current.value = index
    chunkNumber.value = 0
  }

  function showPreview(data) {
    if (data.status === 'confirmed') {
      choose(null)
      onSaved(data.drafts)
      return
    }
    options.value = Object.fromEntries(Object.entries(data.options).map(([key, value]) => [key, value ?? '']))
    preview.value = data
    checked.value = data.groups.map(g => g.group_id)
    targets.value = Object.fromEntries(data.groups.map(g => [g.group_id, '']))
    acknowledged.value = false
    showGroup(0)
  }

  async function parse() {
    if (busy.value || !file.value) return
    busy.value = true
    failure.value = ''
    const previous = preview.value
    try {
      if (previous) {
        showPreview(await sendJson(path + '/' + previous.import_id + ':preview', {
          preview_hash: previous.preview_hash, options: optionData.value,
        }))
      } else {
        const encoded = JSON.stringify(optionData.value)
        if (uploadOptions !== encoded) {
          uploadId = crypto.randomUUID()
          uploadOptions = encoded
        }
        const form = new FormData()
        form.set('action_id', uploadId)
        form.set('options', encoded)
        form.set('file', file.value)
        showPreview(await sendRequest(path, { method: 'POST', body: form }))
      }
    } catch (error) {
      await recover(error)
    } finally { busy.value = false }
  }

  async function confirm() {
    if (!canSave.value) return
    busy.value = true
    failure.value = ''
    const data = preview.value
    try {
      const result = await sendJson(path + '/' + data.import_id + ':confirm', {
        preview_hash: data.preview_hash, groups: selection.value, acknowledge_warnings: acknowledged.value,
      })
      choose(null)
      onSaved(result.drafts)
    } catch (error) {
      await recover(error)
    } finally { busy.value = false }
  }

  async function recover(error) {
    failure.value = error.message
    const code = error.payload?.error?.code
    if (!preview.value || !['PREVIEW_STALE', 'ALREADY_CONFIRMED'].includes(code)) return
    try {
      const latest = await sendRequest(path + '/' + preview.value.import_id)
      showPreview(latest)
      if (latest.status !== 'confirmed') {
        checked.value = []
        failure.value = '预览已更新，请重新勾选需要保存的分组。'
      }
    } catch (readError) {
      failure.value = '无法读取最新预览，请重试。' + readError.message
    }
  }

  return {
    file, preview, busy, failure, checked, targets, acknowledged, current, chunkNumber, options,
    extension, changed, group, chunk, selected, documents, matches, canSave,
    choose, showGroup, parse, confirm,
  }
}

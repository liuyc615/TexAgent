export function parseReference(reference) {
  const match = /^([^@/#?]+)@([1-9]\d*)(?:#(\d+))?$/.exec(reference)
  if (!match || Number(match[2]) > 2147483647) return null
  return { document: match[1], version: Number(match[2]), chunk: match[3] == null ? undefined : reference }
}

export function snapshotNotice(target, passage, snapshot, failed) {
  if (target.searchResult || snapshot?.body || !passage.text) return ''
  const reason = failed ? '暂时无法读取当时的摘录' : '这条记录没有保存当时的摘录'
  return reason + '，以下是该版本目前的' + (target.chunk ? '片段。' : '正文。')
}

export function referenceText(target, data, snapshot) {
  if (data && (data.document_id !== target.document || data.version !== target.version)) data = null
  const chunks = data?.chunks || []
  const index = chunks.findIndex(c => c.id === target.chunk)
  const original = target.chunk ? chunks[index]?.text : data?.body
  const changed = Boolean(data && snapshot?.body && snapshot.body !== original)
  return { text: snapshot?.body || original, changed,
    before: !changed && index > 0 ? chunks[index - 1]?.text : '',
    after: !changed && index >= 0 ? chunks[index + 1]?.text : '' }
}

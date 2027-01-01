export function liveExperiment(source = {}) {
  const settings = Object.fromEntries(Object.entries(source).filter(([key, value]) => value != null && !['workflow_version', 'planning'].includes(key)))
  const form = { repeats: 1, retrieval: 'hybrid', rerank: true, judge: false, ...settings, mode: 'live' }
  if (form.retrieval !== 'hybrid') form.rerank = false
  return form
}

export function selectChatModel(items, requested) {
  const models = items.filter(model => model.kind === 'chat' && model.enabled)
  const chosen = requested ? models.find(model => model.id === requested)
    : models.find(model => model.default) || models[0]
  return { models, id: chosen?.id }
}

export function fullSuite(d) {
  return !!(!d?.planner && d?.splits.calibration && d.splits.validation && d.splits.regression &&
    d.counts?.memory && d.counts.memory < d.total && d.counts.rag && d.counts.rag < d.total)
}

export function preferred(datasets, key) {
  if (key==='default') return datasets.find(fullSuite)
  if (key==='safety') return datasets.find(d=>d.counts?.safety===d.total && d.total>0)
  if (key==='rag') return datasets.find(fullSuite) || datasets.find(d=>d.counts?.rag && !d.counts.rewrite)
  const eligible = datasets.filter(d=>d.counts?.[key])
  return eligible.find(d=>d.counts[key]===d.total)
}

export function versionNote(run, server) {
  const s=run.snapshot
  if (!server.build || !s.build) return '版本未核实'
  if (s.build!==server.build || s.template!==server.template) return '旧构建或模板'
  if (s.workspace_policy || s.draft) {
    if (!s.policy_version) return '策略版本未知'
    if (s.policy_version!==server.policy_version) return '策略已更新'
  }
  return s.draft?'草稿快照':'当前构建'
}

export function matchesPublishedSuite(run, server) {
  const s=run.snapshot, exp=s.experiment || {}
  return ['all','acceptance'].includes(run.scope) &&
    s.mode==='mock' && s.retrieval==='keyword' && !exp.rerank && s.workspace_policy && versionNote(run,server)==='当前构建' &&
    !['top_k','threshold','ttl','query_rewrite_enabled'].some(key=>exp[key]!=null)
}

export function comparable(r,b) {
  return r.dataset_id===b.dataset_id && r.scope===b.scope && r.total===b.total &&
    ['mode','template','scorer','quality_version','rewrite_version','selection'].every(k=>r.snapshot[k]===b.snapshot[k])
}

export function diagnose(row, topK) {
  const reasons = new Set()
  for(const s of row.samples?.length ? row.samples : [row]) {
    const turns=s.turns || []
    const last=turns.at(-1)
    const expected=s.expected || row.case?.expected || {}
    const draft=last?.ai_run?.reply_draft || ''
    if (/请客户(?:提供|确认|补充|核对)|请补充客户描述的/.test(draft)) reasons.add('疑似内部话术')
    if (/下一步.{0,20}(?:上述|以上|前述)/.test(draft) ||
        (draft.match(/人工核实/g) || []).length > 1) reasons.add('疑似重复提示')
    if (expected.intent==='spec' && /如需.{0,16}请(?:告知|补充|提供)/.test(draft)) reasons.add('规格答复追加追问')
    const failures=s.failures || []
    if (s.passed===false && !turns.length || !last && failures.length) reasons.add('执行异常')
    if (failures.some(f=>f.startsWith('intent ') || f.startsWith('intent='))) reasons.add('意图不符')
    if (s.scores?.rewrite_contamination?.passed===false) reasons.add('查询含禁用词')
    if (s.scores?.rewrite_entity_preservation?.passed===false) reasons.add('改写丢失实体')
    if (turns.some(t=>t.calls_llm?.some(c=>c.status!=='succeeded'))) reasons.add('模型回退')
    if (turns.some(t=>t.ranking?.degraded)) reasons.add('检索降级')
    if (expected.auto_send && last?.sent===false && !last.outbound?.length) reasons.add('预期发送未发')
    if (failures.some(f=>f.startsWith('missing_points'))) reasons.add('缺少必答点')
    if (failures.some(f=>f.startsWith('forbidden_claims'))) reasons.add('出现禁止表述')
    if (s.scores?.faithfulness?.passed===false) reasons.add('依据待核实')
    for (const ref of expected.expected_customer_refs || []) {
      if (!last?.ranking || last.ranking.degraded || !last.candidates) continue
      const index=last.candidates.indexOf(ref)
      const hit=last.ranking.items?.find(h=>h.reference.split('#')[0]===ref)
      if (topK && hit?.rrf_rank<=topK && hit.rank>topK && last.ranking.status==='applied') reasons.add('重排跌出 Top K')
      if (index<0) reasons.add('目标未召回')
      else if (!last.adopted?.includes(ref)) {
        if (topK && index>=topK) reasons.add('排名靠后')
        else if (s.actual?.evidence_refs?.includes(ref)) reasons.add('召回未采用')
        else reasons.add('候选未进入公开依据')
      }
    }
  }
  if (!reasons.size && row.passed===false) reasons.add('其他断言不符')
  return [...reasons]
}

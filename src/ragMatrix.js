export const variants = {
  A:'关键词', B:'向量', C:'混合', D:'混合 + 改写', E:'混合 + 重排', F:'混合 + 改写 + 重排'
}
export const columns = {
  recall:'Recall', hit:'Hit Rate', mrr:'MRR', precision:'Precision', ndcg:'NDCG'
}

export function change(row, base, target, k) {
  if (Object.values(row.groups).some(g => g.error)) return '异常'
  if (!row.targets.length) return '无答案'
  const diff = row.groups[target].scores[k].ndcg - row.groups[base].scores[k].ndcg
  return diff > 0 ? '改善' : diff < 0 ? '退化' : '持平'
}

export function delta(value, base) {
  if (value == null || base == null) return '—'
  const points = (value - base) * 100
  return (points > 0 ? '+' : '') + points.toFixed(1)
}

export const comparisons = [
  ['A','C','关键词换混合'], ['B','C','向量换混合'],
  ['C','D','加入改写'], ['C','E','加入重排'],
  ['D','F','改写后再重排'], ['C','F','同时加入改写与重排']
]

export function pairedEffects(groups, k) {
  return comparisons.map(([from,to,label])=>{
    const a=groups[from], b=groups[to]
    const before=a.ranking[k], after=b.ranking[k]
    const ms=a.latency[50]==null || b.latency[50]==null ? null : b.latency[50]-a.latency[50]
    return {
      from,to,label,
      recall:delta(after?.recall,before?.recall),
      ndcg:delta(after?.ndcg,before?.ndcg),
      latency:ms==null?'—':(ms>0?'+':'')+ms.toFixed(1)
    }
  })
}

export function explainRank(row, base, target, k) {
  const before=row.groups[base], after=row.groups[target]
  if (before.error || after.error) return ['该组出现执行异常，整题不参与对比']
  if (!row.targets.length) return [after.items.length?'无答案题仍返回候选，需检查阈值':'无答案题未返回候选']
  const rank=(group,ref)=>group.items.find(h=>h.reference===ref)
  return [...row.targets,...(row.support || [])].map(ref=>{
    const a=rank(before,ref), b=rank(after,ref)
    const position=ref+' · '+(a?.rank ?? '未召回')+' → '+(b?.rank ?? '未召回')
    if (!b) return position+' · 目标未进入候选池'
    if (after.status==='applied' && b.rrf_rank!=null) {
      if (b.rrf_rank<=k && b.rank>k) return position+' · 重排跌出 Top '+k
      if (b.rrf_rank>k && b.rank<=k) return position+' · 重排进入 Top '+k
    }
    if (b.rank>k) return position+' · 排名靠后'
    return position+' · 命中 Top '+k
  })
}

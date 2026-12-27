export const sum = values => values.reduce((total, value) => total + value, 0)
const ratio = (n, d) => d ? n / d : null
export const count = n => n == null ? '—' : n.toLocaleString('zh-CN')
export const percent = n => n == null ? '—' : n.toFixed(1) + '%'
export const money = n => {
  if (n == null) return '—'
  if (n > 0 && n < 1e-8) return '<¥0.00000001'
  return '¥' + Number(n.toFixed(8)).toLocaleString('zh-CN', { maximumFractionDigits: 8 })
}
export const score = n => n == null ? '—' : n.toFixed(2) + ' 分'
export const seconds = n => n == null ? '—' : n < .01 ? count(Math.round(n * 1000)) + ' 毫秒' : n.toFixed(2) + ' 秒'
export const shortDate = day => day.slice(5).replace('-', '/')

// Aggregate numerators and denominators, never daily averages. Empty dates
// contribute zero volume but do not turn missing measurements into zeroes.
export function summarize(rows) {
  const total = key => sum(rows.map(r => r[key]))
  const messages = total('messages'), unknown = total('unknown'), unanswered = total('unanswered')
  const ratings = [0, 1, 2, 3, 4].map(i => sum(rows.map(r => r.ratings[i])))
  const reviews = sum(ratings), satisfied = ratings[3] + ratings[4]
  const timed = total('timed'), unpriced = total('unpriced'), legacy = total('legacy_usd')
  const usageUnknown = total('usage_unknown')
  const known = rows.filter(r => r.estimated_cny != null && r.messages)
  const measured = rows.filter(r => r.tokens && r.messages)
  const fee = !known.length && (unpriced || legacy) ? null : sum(known.map(r => Number(r.estimated_cny)))
  const volume = !measured.length && usageUnknown ? null : sum(measured.map(r => sum(r.tokens)))
  return {
    messages, calls: total('calls'), unknown, unanswered, timed, usageUnknown, unpriced, legacy,
    rate: ratio(unanswered * 100, messages - unknown), average: ratio(total('duration_ms'), timed * 1000),
    ratings, reviews, satisfied, satisfaction: ratio(satisfied * 100, reviews),
    score: ratio(sum(ratings.map((n, i) => n * (i + 1))), reviews),
    fee, volume, unitCost: unpriced || legacy ? null : ratio(fee, messages),
  }
}

export function dayMetrics(row) {
  return {
    ...row, ...summarize([row]),
    p95: row.p95_ms == null ? null : row.p95_ms / 1000,
    fees: row.cost_parts_cny?.map(Number) ?? null,
    perConversation: ratio(row.messages, row.conversations),
  }
}

const number = unit => n => n == null ? '—' : count(n) + ' ' + unit
export const metrics = [
  { name: 'AI 处理量', color: '#346da6', hint: r => '模型调用 ' + count(r.calls) + ' 次', options: [
    { key: 'messages', label: '处理消息', unit: '条', format: number('条'), bar: true },
    { key: 'conversations', label: '参与会话', unit: '个', format: number('个'), bar: true },
    { key: 'calls', label: '模型调用', unit: '次', format: number('次'), bar: true },
  ] },
  { name: '未能回答', color: '#ae541b', hint: r => count(r.unanswered) + ' 条未答' + (r.unknown ? ' · ' + r.unknown + ' 条未知' : ''), options: [
    { key: 'rate', label: '未答率', unit: '%', format: percent },
    { key: 'unanswered', label: '未答条数', unit: '条', format: number('条'), bar: true },
  ] },
  { name: 'AI 平均耗时', color: '#745ba8', hint: r => count(r.timed) + ' 条 · 不含人工等待', options: [
    { key: 'average', label: '平均耗时', unit: '秒', format: seconds },
    { key: 'p95', label: 'P95 耗时', unit: '秒', format: seconds },
  ] },
  { name: 'Token 与费用', color: '#147960', hint: r => count(r.volume) + ' Token' + (r.usageUnknown ? '（已知）' : ''), options: [
    { key: 'fee', label: '估算费用', unit: '元', format: money, bar: true, parts: 'fees' },
    { key: 'volume', label: 'Token 用量', unit: 'Token', format: number('Token'), bar: true, parts: 'tokens' },
    { key: 'unitCost', label: '每条费用', unit: '元 / 条', format: money },
  ] },
  { name: '会话满意度', color: '#346da6', hint: r => r.reviews ? count(r.reviews) + ' 条评价' : '暂无评价', options: [
    { key: 'score', label: '平均评分', unit: '分', format: score },
    { key: 'satisfaction', label: '满意比例', unit: '%', format: percent },
    { key: 'reviews', label: '评价数', unit: '条', format: number('条'), bar: true },
  ] },
]

export const partNames = ['非缓存输入', '缓存输入', '输出']
export const colors = ['#248976', '#94d6bd', '#597db9']
export function dayDetails(group, option, row) {
  switch (group) {
    case 0:
      return { lines: metrics[0].options.map(o => [o.label, o.format(row[o.key])]),
        note: row.perConversation == null ? '当日无 AI 处理记录' : '平均每个参与会话处理 ' + row.perConversation.toFixed(1) + ' 条消息' }
    case 1:
      return { lines: [['缺少知识依据', row.reasons.knowledge + ' 条'], ['业务数据不可用', row.reasons.business + ' 条'],
        ['系统或模型失败', row.reasons.system + ' 条'], ['结果未知', row.unknown + ' 条']],
        note: '可判定 ' + (row.messages - row.unknown) + ' 条 · 未答 ' + row.unanswered + ' 条' }
    case 2:
      return { lines: [['平均处理耗时', seconds(row.average)], ['P95 处理耗时', seconds(row.p95)], ['计时样本', row.timed + ' 条']],
        note: 'P95 表示 95% 的计时样本在该时长内处理完毕。' }
    case 3: {
      const tokens = option.key === 'volume'
      const unit = option.key === 'unitCost'
      const parts = tokens ? row.tokens : unit
        ? (row.unitCost == null ? null : row.fees?.map(fee => fee / row.messages)) : row.fees
      return { parts, lines: partNames.map((label, i) => [label + (unit ? ' / 条' : ''), (tokens ? count : money)(parts?.[i])]),
        note: count(row.volume) + ' Token · ' + row.calls + ' 次调用 · 每条 ' + money(row.unitCost)
          + (!tokens && !row.fees && row.fee != null ? '。历史单价快照不完整，仅显示总额。' : '') }
    }
    case 4:
      return { lines: [['满意 · 4–5 分', row.satisfied + ' 条'], ['一般 · 3 分', row.ratings[2] + ' 条'],
        ['不满意 · 1–2 分', row.ratings[0] + row.ratings[1] + ' 条']],
        note: row.reviews ? '满意占比 ' + percent(row.satisfaction) + ' · ' + row.reviews + ' 条评价' : '当日无评价' }
  }
}

export function linePath(values, x, y) {
  return values.map((v, i) => v == null ? '' : (values[i - 1] == null ? 'M' : 'L') + x(i) + ' ' + y(v)).filter(Boolean).join(' ')
}

export function scale(values, key) {
  if (key === 'score') return { max: 5, steps: 5 }
  if (key === 'satisfaction') return { max: 100, steps: 4 }
  const peak = Math.max(...values)
  if (!peak) return { max: 1, steps: 1 }
  if (peak < 4 && values.every(v => v == null || Number.isInteger(v))) return { max: peak, steps: peak }
  const base = 10 ** Math.floor(Math.log10(peak / 4))
  return { max: Math.ceil(peak / 4 / base) * base * 4, steps: 4 }
}

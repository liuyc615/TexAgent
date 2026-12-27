export const priorities = { urgent: '紧急', high: '高', normal: '普通', low: '低' }
export const states = { new: '新会话', ai_processing: 'AI 处理中', pending_agent: '待客服处理', agent_processing: '客服处理中', waiting_customer: '等待客户', closed: '已结束' }
const order = Object.keys(priorities)
const active = t => !['closed','resolved'].includes(t.status)
export function queueRows(conversations, tickets, filter, query) {
  const linked = new Map()
  for (const ticket of tickets) {
    if (!active(ticket) || ticket.source_type !== 'created') continue
    const id = ticket.conversation_id
    const row = linked.get(id) || { rank: order.length, due: Infinity }
    row.rank = Math.min(row.rank, order.indexOf(ticket.priority))
    row.due = Math.min(row.due, Date.parse(ticket.sla_due_at))
    linked.set(id, row)
  }
  const result = []
  for (const item of conversations) {
    const row = linked.get(item.id)
    const rank = row?.rank ?? order.indexOf('normal')
    const priority = order[rank]
    if ((filter.priority && filter.priority !== priority) || (filter.channel && item.channel !== filter.channel) ||
        (filter.status && item.status !== filter.status) ||
        (filter.owner && (item.assigneeId || 'unassigned') !== filter.owner) ||
        ![item.company,item.name,item.preview,item.id].join(' ').toLowerCase().includes(query.trim().toLowerCase())) continue
    let since = Infinity
    for (const m of item.messages) {
      if (m.direction === 'outbound' && m.status === 'sent') since = Infinity
      if (m.direction === 'inbound') since = Math.min(since, Date.parse(m.time))
    }
    result.push({ ...item, priority, rank, due: row?.due ?? Infinity, since,
      pending: item.status !== 'closed' && (item.status === 'pending_agent' || item.ownerMode === 'pending_takeover') })
  }
  return result.sort((a,b) => b.pending - a.pending || a.rank - b.rank ||
    a.due - b.due || a.since - b.since || Date.parse(b.time) - Date.parse(a.time) || a.id.localeCompare(b.id))
}

export function ticketMatches(ticket, filters) {
  const owner = ticket.assigned_to || ticket.assignee_id || 'unassigned'
  const due = new Date(Date.parse(ticket.sla_due_at) + 8 * 3600000)
  const day = Number.isNaN(due.valueOf()) ? '' : due.toISOString().slice(0,10)
  return (!filters.priority || ticket.priority === filters.priority) &&
    (!filters.owner || owner === filters.owner) &&
    (!filters.intent || (ticket.intent || 'unclassified') === filters.intent) &&
    (!filters.from || day >= filters.from) && (!filters.to || (day && day <= filters.to))
}

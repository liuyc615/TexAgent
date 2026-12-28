export function conversationQueueStatus(item) {
  if (item.ownerMode === 'human_copilot') return '人工辅助'
  if (item.ownerMode === 'human') return '客服处理'
  if (item.ownerMode === 'pending_takeover') return '待接管'
  if (['review', 'handoff', 'human_only'].includes(item.route)) {
    return item.messages.some(message => message.direction === 'outbound' && !message.auto) ? '已回复' : '需人工审核'
  }
  return item.route === 'auto' ? '自动回复' : '待处理'
}

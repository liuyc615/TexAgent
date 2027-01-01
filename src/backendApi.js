import { request, viewer } from './session.js'

async function allPages(path) {
  const first = await request(path + '?page=1&page_size=100')
  for (let page = 2; first.items.length < first.total; page++) {
    const more = await request(path + '?page=' + page + '&page_size=100')
    if (!more.items.length) break
    first.items.push(...more.items)
  }
  return first
}

export const backendApi = {
  ensureBatch() {
    if (!viewer.value) throw new Error('请重新登录')
    return viewer.value.batch_id
  },
  async getContext(id) {
    return request('/batches/' + this.ensureBatch() + '/conversations/' + encodeURIComponent(id) + '/context')
  },
  async getKnowledge() {
    const path = '/batches/' + this.ensureBatch() + '/knowledge/documents?page_size=100&page='
    const result = await request(path + '1')
    for (let page = 2; result.items.length < result.total; page++) {
      const { items } = await request(path + page)
      if (!items.length) break
      result.items.push(...items)
    }
    return result
  },
  async getKnowledgeDocument(documentId, version) {
    const query = version == null ? '' : '?version=' + encodeURIComponent(version)
    return request(`/batches/${this.ensureBatch()}/knowledge/documents/${encodeURIComponent(documentId)}${query}`)
  },
  async getKnowledgeJobs(limit = 30) {
    return request(`/batches/${this.ensureBatch()}/knowledge/jobs?limit=${limit}`)
  },
  async getKnowledgeJob(jobId) {
    return request(`/batches/${this.ensureBatch()}/knowledge/jobs/${encodeURIComponent(jobId)}`)
  },
  async retryKnowledgeJob(jobId) {
    return request(`/batches/${this.ensureBatch()}/knowledge/jobs/${encodeURIComponent(jobId)}:retry`, { method: 'POST' })
  },
  async disableKnowledge(documentId, version) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/knowledge/documents/${encodeURIComponent(documentId)}/versions/${version}:disable`, { method: 'POST' })
  },
  async getAssignees() {
    return request('/batches/' + this.ensureBatch() + '/assignees')
  },
  async takeover(conversationId, actionId, expectedVersion, reason) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/conversations/${conversationId}/takeover`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId, expected_version: expectedVersion, reason }),
    })
  },
  async toggleCopilot(conversationId, actionId, expectedVersion, enabled) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/conversations/${conversationId}/copilot`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId, expected_version: expectedVersion, enabled }),
    })
  },
  async resumeAI(conversationId, actionId, expectedVersion) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/conversations/${conversationId}/resume-ai`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId, expected_version: expectedVersion, enabled: true }),
    })
  },
  async closeConversation(conversationId, actionId, expectedVersion, reason) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/conversations/${encodeURIComponent(conversationId)}:close`, {
      method: 'POST', body: JSON.stringify({ action_id: actionId, expected_version: expectedVersion, reason }),
    })
  },
  async runForMessage(messageId) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/messages/${messageId}/runs`, { method: 'POST' })
  },
  async ingestMessage(content, sourceMessageId, receivedAt, channel = 'web', customerId = 'C01', conversationId = undefined) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/messages:ingest`, {
      method: 'POST',
      body: JSON.stringify({
        conversation_id: conversationId,
        channel,
        channel_account: channel === 'web' ? 'WEB-DEMO' : 'WC-DEMO',
        external_contact_id: `${channel}-${customerId}`,
        source_message_id: sourceMessageId,
        received_at: receivedAt,
        content,
        attachments: [],
      }),
    })
  },
  async sendReply(runId, actionId, conversationVersion, draftVersion, body, citationIds) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/runs/${runId}:send`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId, confirm: true, conversation_version: conversationVersion, expected_draft_version: draftVersion, body, citation_ids: citationIds }),
    })
  },
  async saveReplyDraft(runId, actionId, conversationVersion, draftVersion, body) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/runs/${runId}/draft`, {
      method: 'PUT', body: JSON.stringify({ action_id: actionId, conversation_version: conversationVersion, expected_draft_version: draftVersion, body }),
    })
  },
  async rejectReplyDraft(runId, actionId, conversationVersion, draftVersion, reason) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/runs/${runId}/draft:reject`, {
      method: 'POST', body: JSON.stringify({ action_id: actionId, conversation_version: conversationVersion, expected_draft_version: draftVersion, reason }),
    })
  },
  async sendHumanReply(conversationId, actionId, conversationVersion, body, citationIds) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/conversations/${conversationId}/messages:send`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId, confirm: true, conversation_version: conversationVersion, body, citation_ids: citationIds }),
    })
  },
  async confirmDeliveryReceipt(messageId, actionId, status, externalMessageId = undefined) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/messages/${encodeURIComponent(messageId)}:receipt`, {
      method: 'POST', body: JSON.stringify({ action_id: actionId, status, external_message_id: externalMessageId }),
    })
  },
  async confirmTicket(conversationId, actionId, priority, title, description, customerText, orderId) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/conversations/${conversationId}/tickets:confirm`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId, confirm: true, priority, title, description, customer_text: customerText, order_id: orderId || undefined }),
    })
  },
  async createTicketDraft(conversationId, actionId, priority, title, description, orderId, category = 'other', evidenceRefs = []) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/ticket-drafts`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId, conversation_id: conversationId, category, priority, title, description, order_id: orderId || undefined, evidence_refs: evidenceRefs }),
    })
  },
  async getTicketDraft(draftId) {
    return request(`/batches/${this.ensureBatch()}/ticket-drafts/${encodeURIComponent(draftId)}`)
  },
  async updateTicketDraft(draftId, actionId, baseVersion, priority, title, description, orderId, category = 'other', evidenceRefs = []) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/ticket-drafts/${encodeURIComponent(draftId)}/versions`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId, base_version: baseVersion, category, priority, title, description, order_id: orderId || undefined, evidence_refs: evidenceRefs }),
    })
  },
  async confirmTicketDraft(draftId, actionId, draftVersion) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/ticket-drafts/${encodeURIComponent(draftId)}:confirm`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId, draft_version: draftVersion, confirm: true }),
    })
  },
  async getTicket(ticketId) {
    return request(`/batches/${this.ensureBatch()}/tickets/${encodeURIComponent(ticketId)}`)
  },
  async getTicketAttachments(ticketId) {
    return request(`/batches/${this.ensureBatch()}/tickets/${encodeURIComponent(ticketId)}/attachments`)
  },
  async uploadTicketAttachment(ticketId, file, actionId) {
    const form = new FormData()
    form.set('file', file)
    form.set('action_id', actionId)
    return request(`/batches/${this.ensureBatch()}/tickets/${encodeURIComponent(ticketId)}/attachments`, {
      method: 'POST', body: form,
    })
  },
  async getCustomerProfile(customerId) {
    return request(`/batches/${this.ensureBatch()}/customers/${encodeURIComponent(customerId)}`)
  },
  async startCustomerConversation(customerId, actionId, contactId, channel, channelAccount, body) {
    return request(`/batches/${this.ensureBatch()}/customers/${encodeURIComponent(customerId)}/conversations`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId, confirm: true, contact_id: contactId, channel, channel_account: channelAccount, body }),
    })
  },
  async updateCustomerProfile(customerId, actionId, expectedVersion, serviceTags, followup) {
    return request(`/batches/${this.ensureBatch()}/customers/${encodeURIComponent(customerId)}`, {
      method: 'PATCH', body: JSON.stringify({ action_id: actionId, expected_version: expectedVersion, service_tags: serviceTags, followup }),
    })
  },
  async saveConversationFeedback(conversationId, actionId, expectedVersion, rating, customerQuote) {
    return request(`/batches/${this.ensureBatch()}/conversations/${encodeURIComponent(conversationId)}/feedback`, {
      method: 'PUT',
      body: JSON.stringify({ action_id: actionId, expected_version: expectedVersion, rating, customer_quote: customerQuote }),
    })
  },
  async assignTicket(ticketId, actionId, assigneeId, role, expectedVersion) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/tickets/${ticketId}:assign`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId, assignee_id: assigneeId, role, expected_version: expectedVersion }),
    })
  },
  async transitionTicket(ticketId, actionId, expectedVersion, action, note = '', evidenceRefs = [], priority = undefined) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/tickets/${ticketId}:transition`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId, expected_version: expectedVersion, action, note: note || undefined, evidence_refs: evidenceRefs, priority }),
    })
  },
  async createKnowledgeCandidate(ticketId, actionId, solution) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/tickets/${encodeURIComponent(ticketId)}:knowledge-candidate`, {
      method: 'POST', body: JSON.stringify({ action_id: actionId, solution, redacted: true }),
    })
  },
  async getConversation(conversationId) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/conversations/${conversationId}`)
  },
  async getConversations() {
    const batchId = this.ensureBatch()
    return allPages(`/batches/${batchId}/conversations`)
  },
  async getMessages(conversationId) {
    const batchId = this.ensureBatch()
    const path = '/batches/' + batchId + '/conversations/' + conversationId + '/messages?page_size=100&page='
    const timeline = await request(path + '1')
    for (let page = 2; timeline.items.length < timeline.total; page++) {
      const next = await request(path + page)
      if (!next.items.length) break
      timeline.items.push(...next.items)
    }
    return timeline
  },
  async getTickets() {
    const batchId = this.ensureBatch()
    return allPages(`/batches/${batchId}/tickets`)
  },
  async getOverview() {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/analytics/overview`)
  },
  async getAnalyticsTrends(metric = 'conversations') {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/analytics/trends?metric=${encodeURIComponent(metric)}`)
  },
  async getTicketAnalytics() {
    return request(`/batches/${this.ensureBatch()}/analytics/tickets`)
  },
  async getConversationAnalytics() {
    return request(`/batches/${this.ensureBatch()}/analytics/conversations`)
  },
  async getCustomerAnalytics(customerTier = '') {
    const query = customerTier ? `?customer_tier=${encodeURIComponent(customerTier)}` : ''
    return request(`/batches/${this.ensureBatch()}/analytics/customers${query}`)
  },
  async getAIEffectiveness() {
    return request(`/batches/${this.ensureBatch()}/analytics/ai-effectiveness`)
  },
  async getKnowledgeEffectiveness() {
    return request(`/batches/${this.ensureBatch()}/analytics/knowledge-effectiveness`)
  },
  async getAnalyticsDrilldown(filters = {}) {
    const query = new URLSearchParams()
    for (const [key, value] of Object.entries(filters)) if (value !== '' && value != null) query.set(key, value)
    return request(`/batches/${this.ensureBatch()}/analytics/drilldown?${query}`)
  },
  async getCosts() {
    return request(`/batches/${this.ensureBatch()}/costs`)
  },
  async getAIDaily() {
    return request(`/batches/${this.ensureBatch()}/analytics/ai-daily?days=14`)
  },
  async compareAnalyticsPeriods(from, to) {
    const query = new URLSearchParams({ from, to })
    return request(`/batches/${this.ensureBatch()}/analytics/compare?${query}`)
  },
  async getAIConfig() {
    return request('/ai/config')
  },
  async getTrace(traceId) {
    const batchId = this.ensureBatch()
    return request(`/batches/${batchId}/traces/${traceId}`)
  },
  async getTraces(filters = {}) {
    const batchId = this.ensureBatch()
    const query = new URLSearchParams()
    for (const [key, value] of Object.entries(filters)) if (value !== '' && value != null) query.set(key, value)
    return request(`/batches/${batchId}/traces?${query}`)
  },
}

const apiBase = import.meta.env.VITE_API_BASE_URL || '/api/v1'
const demoRole = () => sessionStorage.getItem('demo-role') || 'agent'
let batchPromise

async function request(path, options = {}) {
  const response = await fetch(`${apiBase}${path}`, {
    ...options,
    headers: { 'Content-Type': 'application/json', 'X-Demo-Role': demoRole(), ...(options.headers || {}) },
  })
  const payload = await response.json().catch(() => ({}))
  if (!response.ok) {
    const message = payload?.error?.message || `API 请求失败（${response.status}）`
    const error = new Error(message)
    error.status = response.status
    error.payload = payload
    throw error
  }
  return payload
}

export const backendApi = {
  async ensureBatch() {
    if (!batchPromise) {
      const stored = localStorage.getItem('textile-demo-batch-id')
      batchPromise = (stored
        ? Promise.resolve(stored)
        : request('/demo-batches/current').then((payload) => payload.batch_id).catch(() => null)
      ).then((batchId) => {
        if (batchId) {
          localStorage.setItem('textile-demo-batch-id', batchId)
          return batchId
        }
        return request('/demo-batches', {
          method: 'POST',
          headers: { 'Idempotency-Key': `frontend-demo-${crypto.randomUUID()}` },
          body: JSON.stringify({ template_id: 'TEXTILE-DEMO-01', mode: 'mock', purpose: 'demo' }),
        }).then((payload) => {
          localStorage.setItem('textile-demo-batch-id', payload.batch_id)
          return payload.batch_id
        })
      })
    }
    return batchPromise
  },
  async takeover(conversationId, actionId, expectedVersion, reason, assigneeId) {
    const batchId = await this.ensureBatch()
    return request(`/batches/${batchId}/conversations/${conversationId}/takeover`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId, expected_version: expectedVersion, reason, assignee_id: assigneeId }),
    })
  },
  async runForMessage(messageId) {
    const batchId = await this.ensureBatch()
    return request(`/batches/${batchId}/messages/${messageId}/runs`, { method: 'POST' })
  },
  async ingestMessage(content, sourceMessageId, receivedAt, channel = 'web', customerId = 'C01', conversationId = undefined) {
    const batchId = await this.ensureBatch()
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
  async sendReply(runId, actionId, conversationVersion, body) {
    const batchId = await this.ensureBatch()
    return request(`/batches/${batchId}/runs/${runId}:send`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId, confirm: true, conversation_version: conversationVersion, body }),
    })
  },
  async confirmTicket(conversationId, actionId, priority, customerText, orderId) {
    const batchId = await this.ensureBatch()
    return request(`/batches/${batchId}/conversations/${conversationId}/tickets:confirm`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId, confirm: true, priority, customer_text: customerText, order_id: orderId || undefined }),
    })
  },
  async assignTicket(ticketId, actionId, assigneeId, role) {
    const batchId = await this.ensureBatch()
    return request(`/batches/${batchId}/tickets/${ticketId}:assign`, {
      method: 'POST',
      body: JSON.stringify({ action_id: actionId, assignee_id: assigneeId, role }),
    })
  },
  async getConversation(conversationId) {
    const batchId = await this.ensureBatch()
    return request(`/batches/${batchId}/conversations/${conversationId}`)
  },
  async getConversations() {
    const batchId = await this.ensureBatch()
    return request(`/batches/${batchId}/conversations?page=1&page_size=100`)
  },
  async getMessages(conversationId) {
    const batchId = await this.ensureBatch()
    return request(`/batches/${batchId}/conversations/${conversationId}/messages?page=1&page_size=100`)
  },
  async getTickets() {
    const batchId = await this.ensureBatch()
    return request(`/batches/${batchId}/tickets?page=1&page_size=100`)
  },
  async getOverview() {
    const batchId = await this.ensureBatch()
    return request(`/batches/${batchId}/analytics/overview`)
  },
  async getAIConfig() {
    return request('/ai/config')
  },
  async getTrace(traceId) {
    const batchId = await this.ensureBatch()
    return request(`/batches/${batchId}/traces/${traceId}`)
  },
}

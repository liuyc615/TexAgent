<script setup>
import { computed, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { demoApi } from './demoApi.js'
import { backendApi } from './backendApi.js'
import { presentTraceEvent, traceNodeLabel, traceStatus } from './tracePresentation.js'

const template = demoApi.getTemplate()
const navItems = [
  { id: 'overview', label: '运营概览', icon: '◫' }, { id: 'inbox', label: '智能会话', icon: '▣' },
  { id: 'tickets', label: '工单中心', icon: '▤' }, { id: 'knowledge', label: '知识库', icon: '▧' },
  { id: 'customers', label: '客户档案', icon: '♙' }, { id: 'analytics', label: '数据分析', icon: '▥' },
  { id: 'ai', label: 'AI 配置', icon: '✧' }, { id: 'settings', label: '工作台设置', icon: '⚙' },
]
const roles = [
  { id: 'agent', label: '客服人员' }, { id: 'manager', label: '管理层' },
  { id: 'quality', label: '技术和质检人员' }, { id: 'sales', label: '销售人员' }, { id: 'planner', label: '生产计划人员' },
]
const roleUser = { agent: 'CS-01', manager: 'MG-01', quality: 'QA-01', sales: 'SL-01', planner: 'PL-01' }
const roleName = { agent: '客服·小麦', manager: '管理·林岚', quality: '质检·禾青', sales: '销售·夏黎', planner: '计划·江舟' }
const route = useRoute()
const router = useRouter()
const activeView = computed({
  get: () => route.meta.view || 'inbox',
  set: (view) => { if (view !== route.meta.view) router.push({ name: view }) },
})
const currentRole = ref(sessionStorage.getItem('demo-role') || 'agent')
const selectedId = ref('V03')
const searchText = ref('')
const customerInput = ref('')
const replyInput = ref('')
const knowledgeSearch = ref('')
const toastText = ref('')
const showToast = ref(false)
const modal = ref('')
const modalText = ref('')
const simulatedNow = ref(Date.parse(template.initial_time))
const ticketForm = reactive({ title: '19-4024 深蓝样布反馈，申请复核', priority: 'high', note: '请核对客户原话、关联订单和必要资料，补充复核记录后再由客服反馈客户。' })
const assignTo = ref('QA-01')
const sendActionId = ref(null)
const assignActionId = ref(null)
const ticketDraftId = ref(0)
const nextTicketNumber = ref(10285)
const runCounter = ref(0)
const autoEnabled = reactive({ spec: true, stock: true, greeting: true })
const backendReady = ref(false)
const backendOverview = ref(null)
const backendAIConfig = ref(null)
const sendingCustomerMessage = ref(false)
const traceLoading = ref(false)
const modelStatusLabel = computed(() => {
  if (!backendAIConfig.value) return '模型配置未读取'
  if (backendAIConfig.value.ai_mode === 'mock') return 'Mock 规则'
  return backendAIConfig.value.configured ? `DeepSeek · ${backendAIConfig.value.model}` : 'DeepSeek 未配置密钥，将使用规则回退'
})
let toastTimer

const conversations = reactive(template.scenarios.map((scenario) => {
  const customer = template.customers[0]
  const contact = template.contacts.find((item) => item.customer_id === customer.id)
  const auto = scenario.expected.route === 'auto'
  return {
    id: scenario.conversation_id, scenarioId: scenario.scenario_id, messageId: scenario.message_id,
    runId: null, traceId: null, traceSource: 'preset', traceError: null,
    customerId: customer.id, contactId: contact.id, name: contact.display_name, company: customer.name,
    channel: scenario.channel, time: scenario.received_at, preview: scenario.content,
    route: scenario.expected.route, ownerMode: auto ? 'ai' : 'pending_takeover', assigneeId: null,
    currentMessageVersion: 1,
    messages: [
      { direction: 'inbound', sender: contact.display_name, text: scenario.content, time: scenario.received_at },
      ...(auto ? [{ direction: 'outbound', sender: 'Agent（Mock）', text: scenario.expected.reply_draft, time: scenario.received_at, auto: true }] : []),
    ],
    replyDraft: auto ? '' : scenario.expected.reply_draft, draftVersion: 1,
    ticketDraft: null, ticket: null, pendingStock: null,
    stockResult: scenario.expected.queries.includes('stock')
      ? (() => { const stock = template.inventory.find((item) => item.product_id === 'JX-220' && item.color_code === '19-4024'); return { available_quantity: stock.available_quantity, updated_at: stock.updated_at } })()
      : null,
    trace: auto
      ? [
          { node: 'ingest', status: 'succeeded', detail: '入站消息已去重并关联模拟客户' },
          { node: 'understand', status: 'succeeded', detail: `识别意图：${scenario.expected.intent}` },
          { node: scenario.expected.queries.includes('stock') ? 'stock_query' : 'knowledge_search', status: 'succeeded', detail: '按当前问题执行必要查询' },
          { node: 'auto_send', status: 'succeeded', detail: 'Mock 预设低风险场景已自动回复' },
        ]
      : [
          { node: 'ingest', status: 'succeeded', detail: '入站消息已去重并关联模拟客户' },
          { node: 'understand', status: 'succeeded', detail: '识别意图：质量问题' },
          { node: 'order_scope_check', status: 'succeeded', detail: '订单属于当前模拟客户' },
          { node: 'knowledge_search', status: 'succeeded', detail: '引用色差处理 SOP K07@3' },
          { node: 'human_review', status: 'waiting', detail: '质量结论需要客服审核' },
        ],
  }
}))
const historyTickets = reactive(template.history.map((item) => ({
  ...item,
  customer_id: template.contacts.find((contact) => contact.id === item.contact_id)?.customer_id || null,
  synthetic: true,
  title: item.customer_text,
})))
const newTickets = reactive([])
const current = computed(() => conversations.find((item) => item.id === selectedId.value) || conversations[0])
const selectedCustomer = computed(() => template.customers.find((item) => item.id === current.value.customerId))
const selectedContact = computed(() => template.contacts.find((item) => item.id === current.value.contactId))
const customerOrders = computed(() => template.orders.filter((item) => item.customer_id === current.value.customerId))
const relatedOrder = computed(() => {
  const orderId = current.value.messages.map((item) => item.text || '').join(' ').match(/TX-\d{8}-\d{3}/)?.[0]
  return template.orders.find((entry) => entry.id === orderId && entry.customer_id === current.value.customerId) || customerOrders.value[0] || null
})
const relatedProduct = computed(() => relatedOrder.value && template.products.find((item) => item.id === relatedOrder.value.product_id))
const filteredConversations = computed(() => conversations.filter((item) => `${item.company} ${item.preview} ${item.scenarioId}`.toLowerCase().includes(searchText.value.toLowerCase())))
const allTickets = computed(() => [...newTickets, ...historyTickets])
const visibleTickets = computed(() => {
  if (currentRole.value === 'agent' || currentRole.value === 'manager') return allTickets.value
  const assignee = roleUser[currentRole.value]
  return allTickets.value.filter((ticket) => ticket.assignee_id === assignee || ticket.assigned_to === assignee)
})
const publishedKnowledge = computed(() => template.knowledge.filter((item) => item.status === 'published' && (!knowledgeSearch.value || `${item.title} ${item.body}`.toLowerCase().includes(knowledgeSearch.value.toLowerCase()))))
const autoReplyCount = computed(() => conversations.reduce((sum, item) => sum + item.messages.filter((message) => message.auto).length, 0))
const takeoverCount = computed(() => conversations.filter((item) => item.ownerMode === 'human').length)
const createdTicketCount = computed(() => newTickets.length)
const currentLabel = computed(() => navItems.find((item) => item.id === activeView.value)?.label || '智能会话')
const isAgent = computed(() => currentRole.value === 'agent')
const isManager = computed(() => currentRole.value === 'manager')

function timeLabel(value = new Date(simulatedNow.value).toISOString()) {
  return new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Shanghai' }).format(new Date(value))
}
function stampNow() { return new Date(simulatedNow.value).toISOString() }
function formatDate(value) {
  return new Intl.DateTimeFormat('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'Asia/Shanghai' }).format(new Date(value))
}
function toast(message) {
  toastText.value = message
  showToast.value = true
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => { showToast.value = false }, 2600)
}
function selectConversation(id) { selectedId.value = id; replyInput.value = '' }
function setRole(role) { currentRole.value = role; sessionStorage.setItem('demo-role', role) }
async function refreshBackendState() {
  try { backendAIConfig.value = await backendApi.getAIConfig() } catch { backendAIConfig.value = null }
  try {
    const remoteConversations = await backendApi.getConversations()
    for (const remote of remoteConversations.items || []) {
      const local = conversations.find((item) => item.id === remote.conversation_id)
      if (local) {
        local.ownerMode = remote.owner_mode
        local.assigneeId = remote.assignee_id
        local.currentMessageVersion = remote.current_message_version
        local.status = remote.status
      }
    }
    for (const item of conversations) {
      try {
        const [detail, timeline] = await Promise.all([backendApi.getConversation(item.id), backendApi.getMessages(item.id)])
        if (detail.latest_run) {
          item.runId = detail.latest_run.run_id
          item.route = detail.latest_run.route
          item.replyDraft = ['review', 'handoff', 'human_only'].includes(detail.latest_run.route) ? (detail.latest_run.reply_draft || '') : ''
          item.draftVersion += 1
          item.modelMode = detail.latest_run.model_mode
          item.modelMetadata = detail.latest_run.model_metadata
          await loadRunTrace(item, detail.latest_run)
        }
        if (timeline.items?.length) {
          item.messages = timeline.items.map((message) => ({
            direction: message.direction,
            sender: message.direction === 'inbound' ? item.name : message.direction === 'outbound' ? (message.automated ? 'Agent（Mock）' : '客服（Mock）') : '系统',
            text: message.content,
            time: message.created_at,
            auto: message.automated === true,
          }))
        }
      } catch { /* 单个会话恢复失败时保留本地演示状态 */ }
    }
    backendOverview.value = await backendApi.getOverview()
    backendReady.value = true
    const tickets = await backendApi.getTickets()
    for (const remote of tickets.items || []) {
      const local = newTickets.find((item) => item.id === remote.ticket_id)
      if (local) Object.assign(local, { status: remote.status, assignee_id: remote.assignee_id, sla_due_at: remote.sla_due_at })
    }
  } catch {
    backendReady.value = false
  }
}
function addTrace(item, node, status, detail) {
  item.trace.push({ node, status, detail, source: 'local' })
  if (item.traceSource === 'preset') item.traceSource = 'local'
}
function traceSourceLabel(item) {
  return ({ backend: '后端执行记录', preset: '预设演示轨迹', local: '本地演示轨迹',
    backend_cached: '后端记录缓存', unavailable: '后端记录暂不可用' })[item.traceSource] || '演示轨迹'
}
async function openTrace() {
  modal.value = 'trace'
  const item = current.value
  if (!item.traceId || traceLoading.value) return
  traceLoading.value = true
  try { await loadRunTrace(item, { trace_id: item.traceId, run_id: item.runId }) }
  finally { traceLoading.value = false }
}
async function loadRunTrace(item, run) {
  item.stockResult = null
  if (!run.trace_id) return
  if (item.traceId !== run.trace_id) item.trace = []
  item.traceId = run.trace_id
  item.traceError = null
  try {
    const trace = await backendApi.getTrace(run.trace_id)
    item.traceSource = 'backend'
    const stock = trace.events?.flatMap((event) => event.output?.results || []).find((result) => result.kind === 'stock' && result.status === 'ok')
    if (stock) item.stockResult = { available_quantity: stock.available_quantity, updated_at: stock.updated_at }
    item.trace = (trace.events || []).map(presentTraceEvent)
  } catch {
    item.traceSource = item.trace.some((event) => event.source === 'backend') ? 'backend_cached' : 'unavailable'
    item.traceError = '暂时无法读取后端 Trace，可稍后重新加载。'
  }
}
function addSystem(item, text) { item.messages.push({ direction: 'system', text, time: stampNow() }) }
function addOutbound(item, text, auto = false) {
  item.messages.push({ direction: 'outbound', sender: auto ? 'Agent（Mock）' : roleName[currentRole.value], text, time: stampNow(), auto })
}
function productFromText(text) { return template.products.find((product) => text.includes(product.id) || text.includes(product.name)) || null }
function knowledgeFor(productId, intent) {
  if (intent === 'quality') return template.knowledge.find((doc) => doc.id === 'K07' && doc.status === 'published')
  if (productId) return template.knowledge.find((doc) => doc.product_id === productId && doc.status === 'published')
  return template.knowledge.find((doc) => doc.status === 'published' && doc.visibility === 'public')
}
function respond(item, text, route, node, detail) {
  item.route = route
  item.replyDraft = text
  item.draftVersion += 1
  addTrace(item, node, 'succeeded', detail)
  if (route === 'auto' || route === 'clarify') {
    addOutbound(item, text, true)
    item.replyDraft = ''
    item.ownerMode = 'ai'
    addTrace(item, 'auto_send', 'succeeded', route === 'clarify' ? '自动发送澄清问题，未查询库存' : 'Mock 预设低风险场景自动回复')
  } else {
    item.ownerMode = 'pending_takeover'
    addTrace(item, 'human_review', 'waiting', '等待客服审核，尚未发送回复')
  }
}
async function runMockAgent(item, text, messageId = null, aiRun = null) {
  runCounter.value += 1
  addTrace(item, 'ingest', 'succeeded', `入站消息去重，Mock 运行 #${runCounter.value}`)
  if (messageId || aiRun) {
    try {
      const result = aiRun || await backendApi.runForMessage(messageId)
      item.runId = result.run_id
      item.modelMode = result.model_mode
      item.modelMetadata = result.model_metadata
      item.route = result.route
      item.replyDraft = result.reply_draft || ''
      item.draftVersion += 1
      await loadRunTrace(item, result)
      addTrace(item, 'backend_langgraph', 'succeeded', `后端运行 ${result.run_id} · ${result.intent} · ${result.required_queries.join(', ') || '无业务查询'}`)
      if (result.route === 'auto' || result.route === 'clarify') {
        addOutbound(item, result.reply_draft, true)
        item.replyDraft = ''
      } else {
        if (item.ownerMode !== 'human') item.ownerMode = 'pending_takeover'
        addTrace(item, 'human_review', 'waiting', '等待客服确认，没有自动发送或建单')
      }
      return
    } catch (error) {
      if (error.status || backendReady.value || backendAIConfig.value?.ai_mode === 'live') {
        addTrace(item, 'backend_run_unconfirmed', 'degraded', `后端运行未确认，未生成本地替代结果：${error.message}`)
        toast('后端运行状态未确认，请刷新核对 Trace，不会自动重复请求模型')
        return
      }
      addTrace(item, 'backend_fallback', 'waiting', `后端不可用，使用本地 Mock：${error.message}`)
    }
  }
  if (item.ownerMode !== 'ai') {
    addSystem(item, '当前会话由人工处理或正在等待客服接管，AI 未执行查询或生成回复。')
    addTrace(item, 'owner_check', 'succeeded', `owner_mode=${item.ownerMode}，跳过 AI`)
    return
  }
  if (/转人工|人工客服|真人|找个人/.test(text)) {
    item.route = 'handoff'; item.ownerMode = 'pending_takeover'; item.replyDraft = ''
    addSystem(item, '客户请求人工处理，等待客服接管。')
    addTrace(item, 'route', 'waiting', '客户明确要求人工，停止自动发送')
    return
  }
  let explicitStock = /库存|现货|有货|余量|多少米|剩多少/.test(text)
  const product = productFromText(text)
  const color = text.match(/\b\d{2}-\d{4}\b/)?.[0] || null
  if (item.pendingStock && (product || color)) explicitStock = true
  if (item.pendingStock && !explicitStock && /色差|偏紫|偏红|缩水|质量|不合格|瑕疵|投诉/.test(text)) {
    item.pendingStock = null
    addTrace(item, 'clear_pending_query', 'succeeded', '客户更换为质量主题，清除上一轮库存条件')
  }
  addTrace(item, 'understand', 'succeeded', explicitStock ? '识别为明确库存诉求' : `识别当前诉求，产品实体${product ? ` ${product.id}` : '待核实'}`)
  if (explicitStock) {
    item.pendingStock = { product_id: product?.id || item.pendingStock?.product_id || null, color_code: color || item.pendingStock?.color_code || null }
    if (!item.pendingStock.product_id && !item.pendingStock.color_code) {
      item.stockResult = null
      respond(item, '我可以帮您查可用库存。请补充面料名称、型号或色号，方便精确匹配。', 'clarify', 'clarify', '查询条件不足，未调用库存查询')
      return
    }
    const matches = template.inventory.filter((stock) => (!item.pendingStock.product_id || stock.product_id === item.pendingStock.product_id) && (!item.pendingStock.color_code || stock.color_code === item.pendingStock.color_code))
    if (matches.length > 1) {
      item.stockResult = null
      const candidateNames = [...new Set(matches.map((stock) => template.products.find((entry) => entry.id === stock.product_id)?.name || stock.product_id))]
      respond(item, `找到多个可能的面料（${candidateNames.join('、')}），请补充具体面料后再查。`, 'clarify', 'clarify', '存在多个候选，未查询库存数量')
      return
    }
    if (matches.length === 0) {
      item.stockResult = null
      respond(item, '没有找到符合条件的模拟库存记录，请客服核实。', 'review', 'stock_query', '没有匹配库存记录，不把它解释为零库存')
      return
    }
    const stock = matches[0]
    item.pendingStock = null
    const ageMinutes = (simulatedNow.value - Date.parse(stock.updated_at)) / 60000
    if (ageMinutes < 0 || ageMinutes > template.policy.stock_max_age_minutes) {
      item.stockResult = null
      respond(item, '这条库存快照已超过演示的有效时限，需要客服核实后回复。', 'review', 'stock_query', '库存快照过期，不返回旧数量')
      return
    }
    item.stockResult = { available_quantity: stock.available_quantity, updated_at: stock.updated_at }
    const answer = stock.available_quantity === 0
      ? `该面料当前可用库存为 0 米，更新时间 ${timeLabel(stock.updated_at)}。`
      : `该面料当前可用库存为 ${stock.available_quantity} 米，更新时间 ${timeLabel(stock.updated_at)}。`
    respond(item, answer, autoEnabled.stock ? 'auto' : 'review', 'stock_query', '只读取可用数量和更新时间')
    return
  }
  if (/色差|偏紫|偏红|缩水|质量|不合格|瑕疵|投诉/.test(text)) {
    const orderId = text.match(/TX-\d{8}-\d{3}/)?.[0]
    const order = orderId ? template.orders.find((entry) => entry.id === orderId && entry.customer_id === item.customerId) : null
    const knowledge = knowledgeFor(product?.id, 'quality')
    item.stockResult = null
    if (!order && orderId) {
      respond(item, '当前模拟客户没有这笔订单的授权记录，不能展示订单详情。请客服核实客户身份和订单归属。', 'review', 'order_scope_check', '订单归属不匹配，拒绝读取详情')
      return
    }
    const answer = knowledge?.body.includes('同一光源')
      ? '我先协助核对。请提供同一光源下的对比照片和样布标签，便于核对确认色号与留样。当前还不能判断原因或责任。'
      : '这个质量问题需要人工复核，请客服核对订单和检测依据后再回复。'
    respond(item, answer, 'review', 'knowledge_search', `质量问题引用 ${knowledge?.id || '无可用知识版本'}`)
    return
  }
  if (/交期|什么时候到|保证.*到|提前.*天|哪天交/.test(text)) {
    item.stockResult = null
    respond(item, '订单预计日期只供参考，承诺交期需要生产计划人员复核。请提供订单号，客服再核对当前进度。', 'review', 'order_query', '交期承诺需要人工复核')
    return
  }
  if (product && /成分|克重|门幅|规格|材质/.test(text)) {
    const knowledge = knowledgeFor(product.id, 'spec')
    if (!knowledge) return respond(item, '我暂时没有找到当前有效的规格资料，需要客服核实后回复。', 'review', 'knowledge_search', '没有可引用的已发布规格版本')
    respond(item, `${knowledge.title}：${knowledge.body}`, autoEnabled.spec ? 'auto' : 'review', 'knowledge_search', `引用 ${knowledge.id}@${knowledge.version}`)
    return
  }
  if (/你好|您好|早上好|在吗|有人吗/.test(text) && autoEnabled.greeting) {
    respond(item, '您好，我在。请告诉我您想咨询的面料或订单问题。', 'auto', 'compose', '低风险问候回复')
    return
  }
  respond(item, '我已记录您的问题，请客服核实相关资料后回复。', 'review', 'risk_check', '无法从模拟资料确定事实')
}
async function sendCustomerMessage() {
  const text = customerInput.value.trim()
  if (!text || sendingCustomerMessage.value) return
  sendingCustomerMessage.value = true
  const item = current.value
  simulatedNow.value += 60_000
  item.messages.push({ direction: 'inbound', sender: item.name, text, time: stampNow() })
  item.preview = text; item.time = stampNow(); customerInput.value = ''
  let messageId = null
  let aiRun = null
  try {
    const result = await backendApi.ingestMessage(text, `${item.channel.toUpperCase()}-${crypto.randomUUID()}`, stampNow(), item.channel, item.customerId, item.id)
    messageId = result.message_id
    item.messageId = result.message_id
    aiRun = result.ai_run || null
    item.currentMessageVersion = result.current_message_version ?? item.currentMessageVersion + 1
  } catch (error) {
    if (error.status || backendReady.value || backendAIConfig.value?.ai_mode === 'live') {
      addTrace(item, 'backend_unconfirmed', 'degraded', `消息提交状态未确认，未执行本地替代回复：${error.message}`)
      toast(`提交未完成确认，请刷新核对消息和 Trace：${error.message}`)
      sendingCustomerMessage.value = false
      return
    }
    addTrace(item, 'backend_fallback', 'waiting', `后端未连接，使用本地 Mock：${error.message}`)
  }
  try { await runMockAgent(item, text, messageId, aiRun) } finally { sendingCustomerMessage.value = false }
}
async function takeOver() {
  if (!isAgent.value) return toast('当前角色没有客服接管权限')
  const actionId = `TAKEOVER-${crypto.randomUUID()}`
  try {
    await backendApi.takeover(current.value.id, actionId, current.value.currentMessageVersion, 'agent_requested', roleUser.agent)
  } catch (error) {
    toast(`后端接管未完成：${error.message}`)
    return
  }
  current.value.ownerMode = 'human'; current.value.assigneeId = roleUser.agent
  addTrace(current.value, 'human_takeover', 'succeeded', `${roleName[currentRole.value]} 接管会话`)
  addSystem(current.value, '客服已接管。之后的新消息不触发 AI 查询或自动回复。')
  toast('会话已由客服接管')
}
function prepareReply(text = '') { replyInput.value = text || current.value.replyDraft; if (text) current.value.replyDraft = '' }
function requestSend() {
  if (!replyInput.value.trim()) return toast('请先输入或采用一条回复草稿')
  if (!isAgent.value) return toast('当前角色没有确认发送权限')
  modalText.value = replyInput.value.trim(); sendActionId.value = `SEND-${crypto.randomUUID()}`; modal.value = 'send'
}
async function confirmSend() {
  try {
    if (!current.value.runId) {
      const run = await backendApi.runForMessage(current.value.messageId)
      current.value.runId = run.run_id
    }
    const sendResult = await backendApi.sendReply(current.value.runId, sendActionId.value, current.value.currentMessageVersion, modalText.value)
    current.value.currentMessageVersion = sendResult.current_message_version || current.value.currentMessageVersion
  } catch (error) {
    toast(`后端发送未完成：${error.message}`)
    return
  }
  addOutbound(current.value, modalText.value)
  current.value.ownerMode = 'human'
  addTrace(current.value, 'human_confirm_send', 'succeeded', `客服确认发送草稿版本 ${current.value.draftVersion}`)
  current.value.replyDraft = ''; replyInput.value = ''; sendActionId.value = null; modal.value = ''
  toast('Mock 收件箱已记录这条回复')
}
function openTicketDraft() {
  if (!isAgent.value) return toast('只有客服可以创建工单草稿')
  ticketForm.title = relatedOrder.value ? `${relatedOrder.value.color_code} 色样布反馈，申请复核` : '客户问题跟进'
  ticketForm.note = '请核对客户原话、关联订单和必要资料，补充复核记录后再由客服反馈客户。'
  modal.value = 'ticket'
}
function saveTicketDraft() {
  ticketDraftId.value += 1
  current.value.ticketDraft = { id: `TD-${String(ticketDraftId.value).padStart(3, '0')}`, actionId: `TICKET-${crypto.randomUUID()}`, title: ticketForm.title.trim(), priority: ticketForm.priority, note: ticketForm.note.trim(), status: 'draft', version: 1 }
  addTrace(current.value, 'ticket_draft_saved', 'succeeded', '只保存工单草稿，未创建正式工单和 SLA')
  modal.value = ''; toast('工单草稿已保存，尚未创建正式工单')
}
async function confirmTicket() {
  if (!isAgent.value) return toast('只有客服可以确认创建工单')
  const item = current.value
  if (!item.ticketDraft || item.ticketDraft.status !== 'draft') return
  const slaHours = item.ticketDraft.priority === 'normal' ? template.policy.normal_hours : template.policy.high_hours
  let backendTicket = null
  try {
    backendTicket = await backendApi.confirmTicket(item.id, item.ticketDraft.actionId, item.ticketDraft.priority, item.ticketDraft.note, relatedOrder.value?.id)
  } catch (error) {
    toast(`后端建单未完成：${error.message}`)
    return
  }
  const ticket = { id: backendTicket.ticket_id, customer_id: item.customerId, contact_id: item.contactId, order_id: relatedOrder.value?.id || null, conversation_id: item.id, title: item.ticketDraft.title, priority: backendTicket.priority, note: item.ticketDraft.note, status: backendTicket.status, assignee_id: backendTicket.assignee_id, created_at: stampNow(), sla_due_at: backendTicket.sla_due_at, synthetic: true }
  item.ticketDraft.status = 'confirmed'; item.ticket = ticket; newTickets.unshift(ticket)
  addTrace(item, 'ticket_confirmed', 'succeeded', `客服确认创建工单 ${ticket.id}，未自动分派或发送消息`)
  toast(`工单 ${ticket.id} 已创建，当前待分派`)
}
function openAssign(ticket = current.value.ticket) {
  if (!ticket) return toast('请先由客服确认创建工单')
  if (!isAgent.value) return toast('当前角色没有工单分派权限')
  modalText.value = ticket.id; assignTo.value = 'QA-01'; assignActionId.value = `ASSIGN-${crypto.randomUUID()}`; modal.value = 'assign'
}
async function confirmAssign() {
  const ticket = [...newTickets, ...historyTickets].find((item) => item.id === modalText.value)
  if (!ticket) return
  const role = assignTo.value.startsWith('QA') ? 'quality' : assignTo.value.startsWith('SL') ? 'sales' : 'planner'
  try {
    await backendApi.assignTicket(ticket.id, assignActionId.value, assignTo.value, role)
  } catch (error) {
    toast(`后端分派未完成：${error.message}`)
    return
  }
  ticket.assignee_id = assignTo.value; ticket.status = 'assigned'
  const conversation = conversations.find((item) => item.id === ticket.conversation_id)
  if (conversation) addTrace(conversation, 'ticket_assigned', 'succeeded', `单独分派给 ${assignTo.value}`)
  assignActionId.value = null; modal.value = ''; toast(`工单已分派给 ${ticketAssignee(assignTo.value)}`)
}
function ticketAssignee(id) { return template.users.find((item) => item.id === id)?.display_name || '未分派' }
function ticketStatus(status) { return ({ pending: '待处理', assigned: '已分派', in_progress: '处理中', awaiting_customer: '等待客户', resolved: '已解决', closed: '已关闭' })[status] || status }
function acceptTicket(ticket) {
  const assignee = roleUser[currentRole.value]
  if (!assignee || (ticket.assignee_id !== assignee && ticket.assigned_to !== assignee)) return toast('只能处理分派给当前演示角色的工单')
  ticket.status = 'in_progress'
  const conversation = conversations.find((item) => item.id === ticket.conversation_id)
  if (conversation) addTrace(conversation, 'ticket_accepted', 'succeeded', `${assignee} 接受工单 ${ticket.id}`)
  toast('工单已标记为处理中')
}
function resetDemo() { window.location.reload() }
refreshBackendState()
</script>

<template>
  <div class="app-shell">
    <aside class="sidebar" aria-label="主导航">
      <div class="brand-lockup"><div class="brand-mark"><span></span><span></span><span></span></div><div><div class="brand-name">TexAgent</div><div class="brand-subtitle">AI SERVICE WORKBENCH</div></div></div>
      <div class="workspace-switcher"><div class="workspace-icon">T</div><div class="workspace-copy"><strong>TexAgent Demo</strong><span>独立 Mock 批次</span></div><span class="tiny-icon">⌄</span></div>
      <div class="nav-label">工作台</div>
      <nav class="main-nav">
        <button v-for="item in navItems" :key="item.id" class="nav-item" :class="{ active: activeView === item.id }" @click="activeView = item.id">
          <span class="nav-icon">{{ item.icon }}</span><span>{{ item.label }}</span>
          <em v-if="item.id === 'inbox'">{{ conversations.length }}</em><em v-else-if="item.id === 'tickets'" class="nav-dot">{{ allTickets.length }}</em>
        </button>
      </nav>
      <div class="sidebar-bottom"><div class="system-health"><span class="pulse-dot"></span><span>本地 Mock 正常</span><span class="mono">隔离数据</span></div><div class="user-card"><div class="avatar avatar-user">{{ roleName[currentRole].slice(-1) }}</div><div class="user-copy"><strong>{{ roleName[currentRole] }}</strong><span>{{ roles.find((item) => item.id === currentRole)?.label }} · 演示角色</span></div></div></div>
    </aside>

    <main class="app-main">
      <header class="topbar"><div class="breadcrumb"><span>工作台</span><span>›</span><strong>{{ currentLabel }}</strong></div><div class="topbar-actions"><label class="global-search"><span>⌕</span><input v-model="searchText" placeholder="搜索当前模拟数据" /></label><span class="mode-chip">AI 生成数据 · Mock</span><label class="role-picker"><span>角色</span><select :value="currentRole" @change="setRole($event.target.value)"><option v-for="role in roles" :key="role.id" :value="role.id">{{ role.label }}</option></select></label></div></header>
      <div class="demo-banner"><strong>AI 生成的模拟数据</strong><span>批次 {{ template.template_id }} · 北京时间 {{ timeLabel() }} · 人工操作写入本地演示后端</span><span>{{ backendReady ? 'FastAPI 已连接' : '离线 Mock 回退' }} · 无真实客户或渠道连接</span></div>

      <div v-if="activeView === 'inbox'" class="page-content">
        <section class="page-heading"><div><div class="eyebrow"><span class="live-indicator"></span>演示批次 TEXTILE-DEMO-01</div><h1>智能会话</h1><p>按需查询业务信息，客服确认后再发送或创建工单。</p></div><div class="heading-actions"><button class="button button-secondary" @click="activeView = 'analytics'">查看本批次数据</button><button class="button button-primary" @click="selectedId = 'V02'; customerInput = 'JX-220，色号 19-4024，还有多少现货？'">载入库存问答案例</button></div></section>
        <section class="metrics-grid" aria-label="当前演示指标">
          <article class="metric-card"><div class="metric-top"><span>模拟会话</span><span class="metric-icon orange">▣</span></div><div class="metric-value">{{ conversations.length }}</div><div class="metric-foot">来自 demo.json 三条预设场景</div></article>
          <article class="metric-card"><div class="metric-top"><span>Mock 自动回复</span><span class="metric-icon teal">✧</span></div><div class="metric-value">{{ autoReplyCount }}</div><div class="metric-foot">预设演示回复加本地操作结果</div></article>
          <article class="metric-card"><div class="metric-top"><span>客服接管</span><span class="metric-icon blue">♙</span></div><div class="metric-value">{{ takeoverCount }}</div><div class="metric-foot">当前演示批次内存状态</div></article>
          <article class="metric-card"><div class="metric-top"><span>本轮新建工单</span><span class="metric-icon purple">▤</span></div><div class="metric-value">{{ createdTicketCount }}</div><div class="metric-foot">草稿不计入正式工单</div></article>
        </section>

        <section class="workspace-grid">
          <aside class="queue-panel panel"><div class="panel-header queue-header"><div><h2>会话队列</h2><span class="subtle-text">三条可重复演示场景</span></div><span class="status-chip info">Mock</span></div><div class="queue-tabs"><span class="queue-tab active">全部 <b>{{ filteredConversations.length }}</b></span></div><div class="queue-list">
            <button v-for="item in filteredConversations" :key="item.id" class="queue-item" :class="{ selected: item.id === current.id }" @click="selectConversation(item.id)"><div class="avatar avatar-demo">{{ item.scenarioId.slice(-1) }}</div><div class="queue-main"><div class="queue-line"><span class="queue-name">{{ item.company }}</span><span class="queue-time">{{ timeLabel(item.time) }}</span></div><div class="queue-preview">{{ item.preview }}</div><div class="queue-meta"><span class="source-chip">{{ item.channel === 'web' ? '官网' : '模拟企业微信' }}</span><span class="priority-chip" :class="item.route === 'review' ? 'high' : 'normal'">{{ item.route === 'review' ? '需人工审核' : '演示样例' }}</span></div></div></button>
          </div><div class="queue-note">业务模板为 AI 生成数据，客服确认动作写入本地 FastAPI。</div></aside>

          <section class="conversation-panel panel">
            <header class="conversation-header">
              <div class="conv-customer"><div class="avatar avatar-demo">{{ current.scenarioId.slice(-1) }}</div><div><div class="conv-name">{{ current.company }}</div><div class="conv-meta"><span>{{ current.channel === 'web' ? '模拟官网' : '模拟企业微信' }}</span><span>·</span><span class="status-chip" :class="current.ownerMode === 'human' ? 'info' : current.ownerMode === 'pending_takeover' ? 'warning' : 'success'">{{ current.ownerMode === 'human' ? '客服已接管' : current.ownerMode === 'pending_takeover' ? '待客服处理' : 'AI 可处理' }}</span></div></div></div>
              <div class="conv-actions"><button v-if="current.ownerMode !== 'human'" class="icon-action" :disabled="!isAgent" @click="takeOver">客服接管</button><button v-else class="icon-action" disabled>人工处理中</button><button class="icon-action" @click="activeView = 'tickets'">工单列表</button><button class="icon-action trace-action" @click="openTrace">处理轨迹 Trace</button></div>
            </header>
            <section class="trace-entry" aria-label="当前会话处理轨迹">
              <div class="trace-entry-copy"><strong>处理轨迹 <span>Trace</span></strong><p>{{ traceSourceLabel(current) }} · {{ current.trace.length }} 条记录<span v-if="current.traceId"> · {{ current.traceId }}</span></p></div>
              <button class="button button-secondary" @click="openTrace">查看处理轨迹 →</button>
            </section>
            <div class="conversation-body"><div class="date-divider">模拟会话 {{ current.scenarioId }}</div>
              <div v-for="(message, index) in current.messages" :key="`${current.id}-${index}`" class="message-row" :class="message.direction"><div v-if="message.direction !== 'outbound'" class="message-avatar">{{ message.direction === 'system' ? 'AI' : '客' }}</div><div class="message-wrap"><div class="message-meta">{{ message.sender || '系统' }} · {{ timeLabel(message.time) }} <span v-if="message.auto" class="auto-label">Mock 自动回复</span></div><div class="message-bubble">{{ message.text }}</div></div></div>
              <div v-if="current.stockResult" class="stock-result"><div><strong>可用库存</strong><span>仅展示本次有效查询结果</span></div><b>{{ current.stockResult.available_quantity }} 米</b><small>更新时间 {{ timeLabel(current.stockResult.updated_at) }}</small></div>
              <div v-if="current.replyDraft" class="draft-card"><div class="draft-heading"><strong>待审核回复草稿</strong><span>版本 {{ current.draftVersion }} · 尚未发送</span></div><p>{{ current.replyDraft }}</p><button class="text-button primary" @click="prepareReply()">采用到回复框</button></div>
              <div v-if="current.ticketDraft" class="ticket-draft-card"><div><strong>工单草稿 {{ current.ticketDraft.id }}</strong><span class="status-chip" :class="current.ticketDraft.status === 'confirmed' ? 'success' : 'warning'">{{ current.ticketDraft.status === 'confirmed' ? '已确认创建' : '未创建' }}</span></div><p>{{ current.ticketDraft.title }}</p><small>保存草稿不创建工单，也不启动 SLA。</small><div v-if="current.ticketDraft.status === 'draft'" class="card-actions"><button class="button button-primary" :disabled="!isAgent" @click="confirmTicket">客服确认创建</button></div><div v-else class="card-actions"><button class="button button-secondary" :disabled="!isAgent || !!current.ticket?.assignee_id" @click="openAssign()">{{ current.ticket?.assignee_id ? `已分派给 ${ticketAssignee(current.ticket.assignee_id)}` : '单独分派' }}</button></div></div>
            </div>
            <div class="composer-wrap"><div class="customer-simulator"><label>模拟客户发消息</label><div><input v-model="customerInput" placeholder="例如：JX-220 的 19-4024 还有多少米库存？" @keydown.enter.prevent="sendCustomerMessage" /><button class="button button-secondary" :disabled="sendingCustomerMessage" @click="sendCustomerMessage">{{ sendingCustomerMessage ? '处理中…' : '运行 Agent' }}</button></div><small>Agent 只在明确库存诉求时读取库存。接管后会跳过 AI。</small></div><div v-if="!current.replyDraft && !replyInput" class="composer-hint-line">客服回复区。发送前会显示确认步骤。</div><div class="composer"><textarea v-model="replyInput" rows="2" placeholder="输入或采用一条客服回复草稿"></textarea><div class="composer-toolbar"><span class="composer-hint">保存草稿不会发送消息</span><button class="send-button" :disabled="!replyInput.trim() || !isAgent" @click="requestSend">请求确认发送</button></div></div><div v-if="current.route === 'review' && current.ownerMode === 'human' && !current.ticketDraft" class="composer-footer-actions"><button class="button button-secondary" :disabled="!isAgent" @click="openTicketDraft">创建工单草稿</button></div></div>
          </section>
          <aside class="context-panel">
            <section class="context-section customer-context panel"><div class="section-title-row"><h2>模拟客户档案</h2><span class="mode-chip small">{{ selectedCustomer?.tier }}</span></div><div class="customer-summary"><div class="avatar avatar-demo">{{ current.scenarioId.slice(-1) }}</div><div><div class="customer-name">{{ current.company }}</div><div class="customer-company">联系人 {{ selectedContact?.display_name }}</div></div></div><div class="detail-list"><div class="detail-line"><span>客户 ID</span><b>{{ selectedCustomer?.id }}</b></div><div class="detail-line"><span>渠道</span><b>{{ current.channel }}</b></div><div class="detail-line"><span>数据来源</span><b>AI 生成样例</b></div></div></section>
            <section class="context-section order-context panel"><div class="section-title-row"><div><h2>关联订单</h2><span class="subtle-text">来自同一演示数据批次</span></div></div><template v-if="relatedOrder"><div class="order-number"><strong>{{ relatedOrder.id }}</strong></div><div class="fabric-preview"><div class="fabric-swatch"></div><div class="fabric-copy"><strong>{{ relatedProduct?.name }} · {{ relatedProduct?.id }}</strong><span>色号 {{ relatedOrder.color_code }}<br />数量 {{ relatedOrder.quantity_m }} 米</span></div></div><div class="progress-block"><div class="progress-head"><span>模拟订单节点</span><strong>{{ relatedOrder.stage }}</strong></div><div class="delivery-foot"><span>预计日期仅作模拟参考</span><strong>{{ relatedOrder.estimated_date || '未确认' }}</strong></div></div></template><p v-else class="empty-note">当前会话没有可授权关联的订单。</p></section>
            <section class="context-section stock-context panel"><div class="section-title-row"><h2>可用库存</h2><span class="subtle-text">按需读取</span></div><p v-if="!current.stockResult">本轮没有成功的库存查询。不会预先查询。</p><div v-else class="stock-mini"><strong>{{ current.stockResult.available_quantity }} 米</strong><span>更新时间 {{ timeLabel(current.stockResult.updated_at) }}</span></div><div class="context-footnote">库存接口结果只包含可用数量和更新时间。</div></section>
            <section class="context-section knowledge-context panel"><div class="section-title-row"><div><h2>当前依据</h2><span class="subtle-text">有效发布版本</span></div></div><div v-for="doc in template.knowledge.filter((item) => current.route === 'review' ? item.id === 'K07' : item.product_id === relatedProduct?.id).slice(0, 2)" :key="doc.id" class="knowledge-item-static"><strong>{{ doc.title }}</strong><span>{{ doc.id }}@{{ doc.version }} · {{ doc.status }}</span></div><p v-if="!template.knowledge.some((doc) => doc.status === 'published' && (doc.id === 'K07' || doc.product_id === relatedProduct?.id))" class="empty-note">尚无匹配的已发布知识版本。</p></section>
          </aside>
        </section>
      </div>

      <div v-else class="page-content module-page">
        <section class="page-heading"><div><div class="eyebrow"><span class="live-indicator"></span>AI 生成模拟数据 · {{ template.template_id }}</div><h1>{{ currentLabel }}</h1><p>{{ backendReady ? '当前批次已连接 FastAPI，展示数据来自隔离 Mock 批次。' : '后端不可用时展示本地 Mock 回退数据。' }}</p></div><div class="heading-actions"><span class="mode-chip">Mock 模式</span></div></section>
        <template v-if="activeView === 'overview'">
          <section class="metrics-grid"><article class="metric-card"><div class="metric-top"><span>演示会话</span></div><div class="metric-value">{{ conversations.length }}</div><div class="metric-foot">本批次固定场景</div></article><article class="metric-card"><div class="metric-top"><span>自动回复</span></div><div class="metric-value">{{ autoReplyCount }}</div><div class="metric-foot">成功写入 Mock 对话</div></article><article class="metric-card"><div class="metric-top"><span>人工接管</span></div><div class="metric-value">{{ takeoverCount }}</div><div class="metric-foot">客服明确接管</div></article><article class="metric-card"><div class="metric-top"><span>本轮新建工单</span></div><div class="metric-value">{{ createdTicketCount }}</div><div class="metric-foot">须客服确认创建</div></article></section>
          <section class="panel module-card"><div class="panel-header"><div><h2>本批次演示路径</h2><span class="subtle-text">不代表企业实际经营数据</span></div></div><div class="module-list"><button v-for="item in conversations" :key="item.id" class="module-row" @click="selectConversation(item.id); activeView = 'inbox'"><span class="scenario-pill">{{ item.scenarioId }}</span><span>{{ item.preview }}</span><span class="status-chip" :class="item.route === 'review' ? 'warning' : 'success'">{{ item.route === 'review' ? '客服审核' : 'Mock 回复' }}</span></button></div></section>
        </template>
        <template v-else-if="activeView === 'tickets'"><section class="panel module-card"><div class="panel-header"><div><h2>工单列表</h2><span class="subtle-text">{{ isAgent || isManager ? '正式工单只在客服确认后创建' : '只显示分派给当前协作角色的工单' }}</span></div><button class="button button-primary" :disabled="!isAgent" @click="activeView = 'inbox'; openTicketDraft()">从当前会话创建草稿</button></div><div class="ticket-table ticket-table-wide"><div class="ticket-row ticket-head"><span>工单</span><span>客户</span><span>负责人</span><span>状态</span><span>来源</span><span>操作</span></div><div v-for="ticket in visibleTickets" :key="ticket.id" class="ticket-row"><span><b>{{ ticket.id }}</b><small>{{ ticket.title }}</small></span><span>{{ template.customers.find((item) => item.id === ticket.customer_id)?.name || '模拟客户' }}</span><span>{{ ticketAssignee(ticket.assigned_to || ticket.assignee_id) }}</span><span><span class="status-chip" :class="ticket.status === 'closed' || ticket.status === 'resolved' ? 'success' : 'warning'">{{ ticketStatus(ticket.status) }}</span></span><span>AI 生成 / Mock</span><span><button v-if="!isAgent && !isManager && ticket.status === 'assigned'" class="text-button primary" @click="acceptTicket(ticket)">接受工单</button><button v-else-if="ticket.status === 'pending' && isAgent" class="text-button primary" @click="openAssign(ticket)">分派</button><span v-else class="subtle-text">—</span></span></div><div v-if="visibleTickets.length === 0" class="empty-note">当前演示角色没有已分派工单。</div></div></section></template>
        <template v-else-if="activeView === 'knowledge'"><section class="panel module-card"><div class="panel-header"><div><h2>已发布知识</h2><span class="subtle-text">只引用当前有效且有权限的版本</span></div><input v-model="knowledgeSearch" class="module-search" placeholder="搜索标题或内容" /></div><div class="knowledge-grid"><article v-for="doc in publishedKnowledge" :key="doc.id" class="knowledge-card"><div><span class="scenario-pill">{{ doc.id }}@{{ doc.version }}</span><span class="status-chip success">已发布</span></div><h3>{{ doc.title }}</h3><p>{{ doc.body }}</p><small>{{ doc.visibility === 'internal' ? '内部可见' : '公开知识' }} · AI 生成示例</small></article></div></section></template>
        <template v-else-if="activeView === 'customers'"><section class="panel module-card"><div class="panel-header"><div><h2>模拟客户</h2><span class="subtle-text">客户和联系人均为虚构资料</span></div></div><div class="customer-grid"><article v-for="customer in template.customers" :key="customer.id" class="customer-card"><div class="customer-card-head"><div class="avatar avatar-demo">{{ customer.id.slice(-1) }}</div><div><strong>{{ customer.name }}</strong><span>{{ customer.id }} · {{ customer.tier }}</span></div></div><div class="customer-card-foot">关联模拟订单 {{ template.orders.filter((order) => order.customer_id === customer.id).length }} 条</div></article></div></section></template>
        <template v-else-if="activeView === 'analytics'"><section class="metrics-grid"><article class="metric-card"><div class="metric-top"><span>会话量</span></div><div class="metric-value">{{ backendOverview?.metrics?.conversation_count ?? conversations.length }}</div><div class="metric-foot">来自 FastAPI 运营概览</div></article><article class="metric-card"><div class="metric-top"><span>自动回复率</span></div><div class="metric-value">{{ Math.round((backendOverview?.metrics?.auto_reply_rate ?? (conversations.length ? autoReplyCount / conversations.length : 0)) * 100) }}%</div><div class="metric-foot">数据库 AI Run 统计</div></article><article class="metric-card"><div class="metric-top"><span>人工接管率</span></div><div class="metric-value">{{ Math.round((backendOverview?.metrics?.human_takeover_rate ?? 0) * 100) }}%</div><div class="metric-foot">高风险路由占比</div></article><article class="metric-card"><div class="metric-top"><span>工单数量</span></div><div class="metric-value">{{ backendOverview?.metrics?.tickets_created ?? createdTicketCount }}</div><div class="metric-foot">正式工单</div></article></section><section class="panel module-card"><div class="panel-header"><div><h2>成本说明</h2><span class="subtle-text">演示批次数据库估算</span></div></div><div v-if="isManager" class="cost-card"><strong>US$ {{ (backendOverview?.metrics?.estimated_cost_usd ?? template.expected_summary.estimated_usd).toFixed ? (backendOverview?.metrics?.estimated_cost_usd ?? template.expected_summary.estimated_usd).toFixed(6) : template.expected_summary.estimated_usd }}</strong><span>{{ backendOverview?.metrics?.cost_is_complete === false ? `已计价部分，另有 ${backendOverview.metrics.unpriced_call_count} 次调用缺少用量或价格，合计尚不完整。` : 'Mock 不计费。DeepSeek 按接口用量和配置单价估算，以供应商账单为准。' }}</span></div><div v-else class="empty-note">成本估算仅管理层可见。</div><p class="module-disclaimer">统计来自当前演示批次，评测和预览批次不进入运营概览。</p></section></template>
        <template v-else-if="activeView === 'ai'"><section class="panel module-card"><div class="panel-header"><div><h2>AI 模型与演示策略</h2><span class="subtle-text">前端开关仅影响本地 Mock 行为</span></div><span class="mode-chip">{{ modelStatusLabel }}</span></div><div class="config-list"><div class="config-row"><span><strong>后端模型配置</strong><small>{{ modelStatusLabel }}。{{ backendAIConfig?.configured ? '已配置密钥，尚未验证云端连通性。' : '默认使用 Mock 规则，可在后端 .env 中启用 DeepSeek。' }}</small></span></div><div class="config-row"><span><strong>DeepSeek 回复草稿</strong><small>首版自由生成内容需要客服审核。库存回复保持固定数量和更新时间。</small></span><span class="status-chip warning">确认后发送</span></div><label v-for="key in ['spec', 'stock', 'greeting']" :key="key" class="config-row"><span><strong>{{ key === 'spec' ? '规格问答' : key === 'stock' ? '明确库存查询' : '问候语' }}</strong><small>低风险样例，可按策略模拟自动回复</small></span><input v-model="autoEnabled[key]" type="checkbox" :disabled="!isManager" /></label><div class="config-row"><span><strong>质量、交期、售后和赔付类</strong><small>固定进入客服审核，不允许自动发送</small></span><span class="status-chip warning">人工审核</span></div></div><p class="module-disclaimer">这不是后端策略配置。正式版本将由 FastAPI 权限和策略服务统一校验。</p></section></template>
        <template v-else-if="activeView === 'settings'"><section class="panel module-card"><div class="panel-header"><div><h2>演示环境</h2><span class="subtle-text">独立模板，不连接企业业务系统</span></div><span class="status-chip success">仅本地 Mock</span></div><div class="settings-grid"><div><small>模板</small><strong>{{ template.template_id }}</strong></div><div><small>初始模拟时间</small><strong>{{ formatDate(template.initial_time) }}</strong></div><div><small>客户 / 订单 / 库存</small><strong>{{ template.customers.length }} / {{ template.orders.length }} / {{ template.inventory.length }}</strong></div><div><small>知识条目</small><strong>{{ template.knowledge.length }}</strong></div></div><p class="module-disclaimer">角色切换只用于展示不同工作台视角。当前前端没有服务端鉴权，正式版本不能依赖页面开关实现权限控制。</p><button class="button button-secondary" @click="resetDemo">重置本地演示状态</button></section></template>
      </div>
    </main>
    <div v-if="modal" class="modal-backdrop open" @click.self="modal = ''">
      <section v-if="modal === 'send'" class="modal" role="dialog" aria-modal="true"><header class="modal-header"><div><span class="eyebrow">SEND CONFIRMATION</span><h2>确认发送这条回复</h2></div><button class="icon-button" @click="modal = ''">×</button></header><div class="modal-body"><p class="confirm-copy">确认后会将当前文本写入本地 Mock 对话。没有真实渠道发送。</p><blockquote>{{ modalText }}</blockquote><p class="module-disclaimer">请确认内容没有未经核实的质量结论、交期承诺或赔付承诺。</p></div><footer class="modal-footer"><button class="button button-secondary" @click="modal = ''">返回修改</button><button class="button button-primary" @click="confirmSend">确认发送</button></footer></section>
      <section v-else-if="modal === 'ticket'" class="modal" role="dialog" aria-modal="true"><header class="modal-header"><div><span class="eyebrow">TICKET DRAFT</span><h2>保存工单草稿</h2></div><button class="icon-button" @click="modal = ''">×</button></header><div class="modal-body"><label>工单标题<input v-model="ticketForm.title" /></label><label>问题描述<textarea v-model="ticketForm.note" rows="4"></textarea></label><label>建议优先级<select v-model="ticketForm.priority"><option value="normal">普通</option><option value="high">高</option><option value="urgent">紧急</option></select></label><p class="module-disclaimer">保存后仍是草稿。下一步需要客服单独确认创建，之后再单独分派。</p></div><footer class="modal-footer"><button class="button button-secondary" @click="modal = ''">取消</button><button class="button button-primary" @click="saveTicketDraft">保存草稿</button></footer></section>
      <section v-else-if="modal === 'assign'" class="modal" role="dialog" aria-modal="true"><header class="modal-header"><div><span class="eyebrow">ASSIGN TICKET</span><h2>单独分派工单</h2></div><button class="icon-button" @click="modal = ''">×</button></header><div class="modal-body"><p>工单 {{ modalText }} 已由客服确认创建。请选择协作负责人。</p><label>负责人<select v-model="assignTo"><option value="QA-01">技术和质检人员 · QA-01</option><option value="SL-01">销售人员 · SL-01</option><option value="PL-01">生产计划人员 · PL-01</option></select></label></div><footer class="modal-footer"><button class="button button-secondary" @click="modal = ''">取消</button><button class="button button-primary" @click="confirmAssign">确认分派</button></footer></section>
      <section v-else-if="modal === 'trace'" class="modal trace-modal" role="dialog" aria-modal="true" aria-labelledby="trace-title" @keydown.esc="modal = ''">
        <header class="modal-header"><div><span class="eyebrow">{{ current.scenarioId }} · {{ traceSourceLabel(current) }}</span><h2 id="trace-title">处理轨迹 Trace</h2></div><button class="icon-button" aria-label="关闭处理轨迹" @click="modal = ''">×</button></header>
        <div class="modal-body">
          <div class="trace-identifiers"><span>Trace ID <code>{{ current.traceId || '预设或本地演示，暂无后端 ID' }}</code></span><span>Run ID <code>{{ current.runId || '尚未关联后端运行' }}</code></span></div>
          <p v-if="traceLoading" class="trace-notice" role="status">正在读取后端执行记录…</p>
          <p v-if="current.traceError" class="trace-notice trace-error" role="alert">{{ current.traceError }}</p>
          <p v-if="current.traceSource === 'preset' || current.traceSource === 'local'" class="trace-notice">当前展示演示轨迹。运行一条模拟客户消息后，可查看对应的后端执行记录。</p>
          <div v-for="(event, index) in current.trace" :key="`${event.node}-${index}`" class="trace-row">
            <span class="trace-index">{{ String(index + 1).padStart(2, '0') }}</span>
            <div class="trace-event-copy"><strong>{{ traceNodeLabel(event.node) }}</strong><div class="trace-event-meta"><code>{{ event.node }}</code><span>{{ event.source === 'backend' ? '后端节点' : '界面演示记录' }}</span><span v-if="event.durationMs != null">{{ event.durationMs }} ms</span></div><p>{{ event.detail }}</p><p v-if="event.errorCode" class="trace-error">错误码 {{ event.errorCode }}</p><details v-if="event.source === 'backend'"><summary>输入与输出摘要</summary><pre>{{ JSON.stringify({ input: event.input, output: event.output }, null, 2) }}</pre></details></div>
            <span class="status-chip" :class="traceStatus(event.status).tone">{{ traceStatus(event.status).label }}</span>
          </div>
          <p v-if="!current.trace.length && !traceLoading" class="empty-note">暂无执行记录，可运行新的模拟客户消息后查看。</p>
        </div>
        <footer class="modal-footer"><button v-if="current.traceId" class="button button-secondary" :disabled="traceLoading" @click="openTrace">重新加载记录</button><button class="button button-secondary" @click="modal = ''">关闭</button></footer>
      </section>
    </div>
    <div v-if="showToast" class="toast show"><span>✓</span><span>{{ toastText }}</span></div>
  </div>
</template>

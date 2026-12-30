<script setup>
import './workbench.css'
import { slaText, serviceTime, sampleRate } from './workbenchPresentation.js'
import { customerLabel } from './customerLabel.js'
import { formatTime, formatDate, formatDateTime } from './dateTime.js'
import { computed, nextTick, reactive, ref, onUnmounted, watch } from 'vue'
import { LayoutDashboard, MessagesSquare, Tickets, BookOpen, Users, ChartColumn, ClipboardCheck, Bot, Settings, UserCog, Search, Menu, X } from '@lucide/vue'
import { useRoute, useRouter } from 'vue-router'
import { can, pages, roles, request, setSession, submit, viewer } from './session.js'
import IssueAnalysis from './IssueAnalysis.vue'
import ServiceCharts from './ServiceCharts.vue'
import { orderSuggestion, nextSteps, replyWarnings } from './copilot.js'
import { queueRows, ticketMatches, states, priorities } from './queue.js'
import { intents } from './tracePresentation.js'
import EvalCenter from './EvalCenter.vue'
import AISettings from './AISettings.vue'
import UserAdmin from './UserAdmin.vue'
import KnowledgeTrash from './KnowledgeTrash.vue'
import KnowledgeBulk from './KnowledgeBulk.vue'
import KnowledgeEditor from './KnowledgeEditor.vue'
import ReplyCitations from './ReplyCitations.vue'
import KnowledgeImport from './KnowledgeImport.vue'
import KnowledgeSearch from './KnowledgeSearch.vue'
import KnowledgeJobs from './KnowledgeJobs.vue'
import KnowledgeDocumentDetail from './KnowledgeDocumentDetail.vue'
import { backendApi } from './backendApi.js'
import CustomerConversationStart from './CustomerConversationStart.vue'
import { conversationQueueStatus } from './conversationStatus.js'
import TracePanel from './TracePanel.vue'
import { formatDuration, presentTrace, traceNodeLabel, traceOutcome } from './tracePresentation.js'
import AIDaily from './AIDaily.vue'
import { useNotifications } from './notifications.js'

const me = viewer.value
const template = reactive({ initial_time: new Date().toISOString(), template_id: '', customers: [], orders: [], users: [], knowledge: [] })
const failure = ref('')
const profileMenu = ref(false)
const passwords = reactive({ current_password: '', new_password: '' })
const passwordError = ref('')
async function signOut() {
  try { await submit('/auth/logout', {}) }
  catch (error) { return toast(error.message) }
  setSession(null, true)
  await router.replace({ name: 'login' })
}
async function changePassword() {
  try {
    await submit('/auth/password', passwords)
    setSession(null, true)
    await router.replace({ name: 'login' })
  } catch (error) { passwordError.value = error.message }
}

const navItems = [
  { id: 'overview', label: '运营概览', icon: LayoutDashboard }, { id: 'inbox', label: '智能会话', icon: MessagesSquare },
  { id: 'tickets', label: '工单中心', icon: Tickets }, { id: 'knowledge', label: '知识库', icon: BookOpen },
  { id: 'customers', label: '客户档案', icon: Users }, { id: 'analytics', label: '数据分析', icon: ChartColumn },
  { id: 'evaluations', label: '评测中台', icon: ClipboardCheck },
  { id: 'ai', label: 'AI 配置', icon: Bot }, { id: 'settings', label: '工作台设置', icon: Settings },
  { id: 'users', label: '用户管理', icon: UserCog },
].filter((item) => can(pages[item.id]))
const route = useRoute()
const router = useRouter()
const activeView = computed({
  get: () => route.meta.view || 'inbox',
  set: (view) => { if (view !== route.meta.view) router.push({ name: view }) },
})
const navigationOpen = ref(false)
const pane = ref('queue')
const messageList = ref(null)
const demoDialog = ref(null)
const customerTab = ref('概览')
const customerTabs = ['概览', '会话', '工单', '订单', '标签与跟进']
const navGroups = [
  ['工作台', ['overview','inbox','tickets']],
  ['业务资料', ['customers','knowledge']],
  ['分析与配置', ['analytics','evaluations','ai']],
  ['系统管理', ['users','settings']],
].map(([label, ids]) => ({ label, items: ids.map(id => navItems.find(item => item.id === id)).filter(Boolean) }))
  .filter(group => group.items.length)
const mobileLinks = navItems.filter(item => ['overview','inbox','tickets','customers'].includes(item.id))
const mobileNames = { overview: '首页', inbox: '会话', tickets: '工单', customers: '客户' }
const moreFilters = ref(false)
const ticketDrawer = ref(null)
const noticePanel = ref(null)
const report = ref('综合概览')
const reports = ['综合概览', '会话分析', '工单分析', 'AI 分析', '知识分析', '客户分析']
const tierNames = { key: '重点客户', standard: '标准客户', new: '新客户' }
const eventLabels = {
  ticket_set_priority: '调整优先级', created: '创建工单', assigned: '分派工单', ticket_accept: '接受工单',
  ticket_resolve: '标记解决', ticket_close: '关闭工单', ticket_note: '处理记录',
  ticket_request_confirmation: '请客户确认', ticket_customer_confirm: '客户已确认',
  ticket_customer_object: '客户提出异议', sla_warning: '即将到期', sla_due: '已到期',
}
const ticketStates = ['all', 'pending', 'assigned', 'in_progress', 'awaiting_customer', 'resolved', 'closed']
function navigate(view) {
  navigationOpen.value = false
  profileMenu.value = false
  if (view === 'inbox') pane.value = 'queue'
  activeView.value = view
}
async function showNotices() {
  await router.push({ name: 'tickets' })
  await nextTick()
  if (noticePanel.value) {
    noticePanel.value.open = true
    noticePanel.value.scrollIntoView({ block: 'nearest' })
  }
}
watch(activeView, view => {
  profileMenu.value = false
  navigationOpen.value = false
  if (view !== 'tickets') focusedTicket.value = null

  window.scrollTo(0, 0)
})

const currentRole = ref(me.role)
const selectedId = ref('V03')
const searchText = ref('')
const notifications = useNotifications(me.batch_id, request, submit)
const { items: notices, unreadCount: unreadNotices, pending: pendingNotices } = notifications
async function acknowledgeNotice(notice) {
  try { await notifications.acknowledge(notice) }
  catch (error) { toast(`提醒确认未完成，请刷新核对后重试。${error.message}`) }
}
const workspaceBusy = ref(false)
const previousDemos = ref(null)
async function showDemoHistory() {
  try { previousDemos.value = (await request('/demo-batches/history')).items }
  catch (error) { toast(error.message) }
}
async function restartDemo() {
  if (workspaceBusy.value || !window.confirm('将为本工作区所有成员开启新批次，恢复基准数据和批次时钟。旧批次冻结，未提交的审核无法继续。确认开启新批次？')) return
  workspaceBusy.value = true
  try {
    await submit('/demo-batches/restart', { source_id: me.batch_id, action_id: crypto.randomUUID() })
    setSession(null, true)
    location.reload()
  } catch (error) { toast(error.message) }
  finally { workspaceBusy.value = false }
}
const advanceMinutes = ref(30)
const policy = reactive({})
async function updateWorkspace(changes) {
  if (workspaceBusy.value) return
  workspaceBusy.value = true
  try {
    await submit('/batches/' + me.batch_id + '/workspace', {
      ...changes, action_id: crypto.randomUUID(), expected_version: policy.version,
    })
    await refreshBackendState()
    toast('工作台设置已更新')
  } catch (error) {
    if (error.status === 409) await refreshBackendState()
    toast(error.message)
  } finally { workspaceBusy.value = false }
}
const ticketSearch = ref('')
const ticketStatusFilter = ref('all')
const focusedTicket = ref(null)
const ticketNote = ref('')
const ticketPriorityEdit = ref('normal')
const ticketDetailBusy = ref(false)
const ticketAttachmentBusy = ref(false)
const ticketNoteBusy = ref(false)
const customerSearch = ref('')
const focusedCustomerId = ref('')
const customerProfile = ref(null)
const customerFollowupInput = ref('')
const customerTagsInput = ref('')
const customerProfileBusy = ref(false)
const customerFeedbackBusy = ref(false)
const customerFeedbackConversationId = ref('')
const customerFeedbackRating = ref(5)
const customerFeedbackQuote = ref('')
const customerInput = ref('')
const replyInput = ref('')
async function openReferencedConversation(id) {
  try {
    const item = await loadConversation(await backendApi.getConversation(id))
    const index = conversations.findIndex(i => i.id === id)
    if (index < 0) conversations.push(item)
    else Object.assign(conversations[index], item)
    selectConversation(id)
    activeView.value = 'inbox'
  } catch (error) { toast(error.message) }
}
const knowledgeSearch = ref('')
const uploadOpen = ref(false)
const trialOpen = ref(false)
const indexLabels = { ready: '成功', queued: '排队中', running: '处理中', partial: '部分失败', failed: '失败', pending: '待建立' }
const statusFilter = ref('')
const scopeFilter = ref('')
const modelFilter = ref('')
const jobRefresh = ref(0)
const knowledgePage = ref(1)
const knowledgePageSize = ref(10)

const knowledgeDrafts = ref([])
const knowledgeEditor = ref(null)
async function reloadKnowledge() {
  const [documents, pending] = await Promise.all([
    backendApi.getKnowledge(),
    can('knowledge:publish') ? request('/batches/' + me.batch_id + '/knowledge/drafts?include_disabled=true') : null,
  ])
  template.knowledge = documents.items.map(doc => ({ ...doc, id: doc.document_id }))
  knowledgeDrafts.value = pending?.items || []
}
async function knowledgeSaved() {
  knowledgeEditor.value = null
  toast('知识变更已保存')
  await reloadKnowledge().catch(e => toast(e.message))
}
async function importedFiles(files) {
  uploadOpen.value = false
  jobRefresh.value++
  toast(`已导入 ${files.length} 份文档，索引完成后自动生效`)
  await reloadKnowledge().catch(e => toast(e.message))
}

const toastText = ref('')
const showToast = ref(false)
const modal = ref('')
const modalText = ref('')
const simulatedNow = ref(Date.parse(template.initial_time))
const ticketForm = reactive({ orderId: '', conversationId: '', draftId: null, baseVersion: 0, title: '19-4024 深蓝样布反馈，申请复核', priority: 'high', note: '请核对客户原话、关联订单和必要资料，补充复核记录后再由客服反馈客户。' })
const assignTo = ref('')
const assignActionId = ref(null)
const sendActionId = ref(null)
const manualReply = computed(() => current.value?.ownerMode === 'human' ||
  (current.value?.ownerMode === 'human_copilot' && !current.value.replyDraft))
const selectedCitations = ref([])
const citationsReady = ref(false)
const sendingReply = ref(false)
const ticketDraftId = ref(0)
const backendReady = ref(false)
const backendOverview = ref(null)
const analyticsTrend = ref(null)
const analyticsDrilldown = ref(null)
const analyticsComparison = ref(null)
const defaultFilters = { hour: '', response_bucket: '', date_basis: 'created', kind: 'conversations', from: '', to: '', channel: '', customer_tier: '', status: '', intent: '', assignee: '', sla: '', page: 1, page_size: 20 }
const analyticsDrilldownFilters = ref({ ...defaultFilters })
const drillPanel = ref(null)
let drillRequest = 0
function resetDrilldown() {
  drillRequest++
  analyticsDrilldown.value = null
  analyticsDrilldownFilters.value = { ...defaultFilters, kind: analyticsDrilldownFilters.value.kind }
}
const ticketAnalytics = ref(null)
const conversationAnalytics = ref(null)
const customerAnalytics = ref(null)
const customerAnalyticsTier = ref('')
const aiEffectiveness = ref(null)
const knowledgeEffectiveness = ref(null)
const analyticsTrendMetric = ref('conversations')
const trendMax = computed(() => Math.max(1, ...(analyticsTrend.value?.items || []).map((item) => item.value)))
async function loadAnalyticsTrend() {
  if (!can('analytics:read')) return
  try { analyticsTrend.value = await backendApi.getAnalyticsTrends(analyticsTrendMetric.value) }
  catch (error) { toast(`趋势数据读取失败：${error.message}`) }
}
async function loadAnalyticsDrilldown(page = 1) {
  if (!can('analytics:read')) return
  const requestId = ++drillRequest
  analyticsDrilldownFilters.value.page = page
  analyticsDrilldown.value = null
  try {
    const data = await backendApi.getAnalyticsDrilldown(analyticsDrilldownFilters.value)
    if (requestId === drillRequest) analyticsDrilldown.value = data
  } catch (error) { if (requestId === drillRequest) toast(error.message) }
}
async function drillAnalytics(filters) {
  if (!['综合概览', '会话分析', '工单分析'].includes(report.value)) report.value = '综合概览'
  analyticsDrilldownFilters.value = { ...defaultFilters, ...filters }
  await loadAnalyticsDrilldown()
  drillPanel.value?.scrollIntoView({ block: 'start', behavior: 'smooth' })
}
async function compareAnalyticsPeriods() {
  const window = analyticsTrend.value?.window
  if (!window) return toast('趋势尚未加载，无法比较周期')
  try { analyticsComparison.value = await backendApi.compareAnalyticsPeriods(window.from, window.to) }
  catch (error) { toast(`周期对比读取失败：${error.message}`) }
}
async function loadCustomerAnalytics() {
  if (!can('analytics:read')) return
  try { customerAnalytics.value = await backendApi.getCustomerAnalytics(customerAnalyticsTier.value) }
  catch (error) { toast(`客户分析读取失败：${error.message}`) }
}
const backendAIConfig = ref(null)
const rollingBudget = ref(null)
const sendingCustomerMessage = ref(false)
const selectedTraceId = ref('')
let toastTimer

const conversations = reactive([])
const historyTickets = reactive([])
const newTickets = reactive([])
const current = computed(() => conversations.find((item) => item.id === selectedId.value) || conversations[0])
watch([messageList, () => current.value?.id, () => current.value?.messages.length,
  () => current.value?.replyDraft, () => current.value?.ticketDraft?.id, pane], () => {
  const list = messageList.value
  if (list) list.scrollTop = list.scrollHeight
}, { flush: 'post' })
watch(ticketDrawer, dialog => dialog?.showModal(), { flush: 'post' })

const rounds = computed(() => (current.value?.messages || []).filter(m => m.trace))
const selectedRound = computed(() => rounds.value.find(m => m.trace.trace_id === selectedTraceId.value))
const latestTrace = computed(() => current.value?.messages.findLast(m => m.direction === 'inbound')?.trace)
const latestKnowledge = computed(() => latestTrace.value?.evidence?.filter(entry => entry.kind === 'knowledge') || [])
watch(latestTrace, trace => { if (trace) loadRunTrace(trace) })
const selectedCustomer = computed(() => current.value?.customer)
const selectedContact = computed(() => current.value?.contact)
const suggestedOrder = computed(() => orderSuggestion(current.value))
const relatedOrder = computed(() => suggestedOrder.value?.order)
const ticketOrders = computed(() => (current.value?.orders || []).filter(o => o.customer_id === current.value.customerId))
const warnings = computed(() => replyWarnings(modalText.value))
const checkedWarnings = ref(false)
const inboundSummary = computed(() => current.value?.messages.filter(m => m.direction === 'inbound').slice(-3) || [])
const relatedProduct = computed(() => relatedOrder.value && { name: relatedOrder.value.product_name, id: relatedOrder.value.product_id })
const queueFilter = reactive({ owner: '', status: '', priority: '', channel: '' })
const extraTickets = reactive({ owner: '', priority: '', intent: '', from: '', to: '' })
const ownerOptions = computed(() => [...new Set(conversations.map(c => c.assigneeId).filter(Boolean))])
const ticketOwners = computed(() => [...new Set(allTickets.value.map(t => t.assigned_to || t.assignee_id).filter(Boolean))])
const filteredConversations = computed(() => queueRows(conversations, allTickets.value, queueFilter, searchText.value))
function focusTicket(id) {
  focusedTicket.value = null
  for (const key in extraTickets) extraTickets[key] = ''
  ticketSearch.value = id
  ticketStatusFilter.value = 'all'
  activeView.value = 'tickets'
}
const allTickets = computed(() => [...newTickets, ...historyTickets])
const visibleTickets = computed(() => allTickets.value.filter((ticket) => {
  const customer = template.customers.find((item) => item.id === ticket.customer_id)?.name || ticket.customer_id || ''
  const haystack = `${ticket.id} ${ticket.title || ''} ${ticket.description || ''} ${customer} ${ticketAssignee(ticket.assigned_to || ticket.assignee_id)}`.toLowerCase()
  return ticketMatches(ticket, extraTickets) && haystack.includes(ticketSearch.value.trim().toLowerCase()) &&
    (ticketStatusFilter.value === 'all' || ticket.status === ticketStatusFilter.value)
}))
const visibleCustomers = computed(() => template.customers.filter((customer) => `${customer.name} ${customer.id} ${customer.tier}`.toLowerCase().includes(customerSearch.value.trim().toLowerCase())))
const customerRows = computed(() => visibleCustomers.value.map(customer => {
  const matches = conversations.filter(c => c.customerId === customer.id)
  const latest = matches.reduce((a, b) => !a || Date.parse(b.time) > Date.parse(a.time) ? b : a, null)
  return { ...customer, latest, count: matches.length,
    tickets: allTickets.value.filter(t => t.customer_id === customer.id).length }
}))

const focusedCustomer = computed(() => template.customers.find((customer) => customer.id === focusedCustomerId.value) || null)
const customerConversations = computed(() => customerProfile.value?.conversations || conversations.filter((item) => item.customerId === focusedCustomerId.value).map((item) => ({ conversation_id: item.id, preview: item.preview, status: item.status, last_message_at: item.time })))
const customerOrders = computed(() => customerProfile.value?.orders || template.orders.filter((item) => item.customer_id === focusedCustomerId.value))
const customerTickets = computed(() => customerProfile.value?.tickets || allTickets.value.filter((item) => item.customer_id === focusedCustomerId.value))
const customerContacts = computed(() => customerProfile.value?.contacts || [...new Map(conversations.filter((item) => item.customerId === focusedCustomerId.value && item.contact).map((item) => [item.contact.id, item.contact])).values()])
const feedbackEligibleConversations = computed(() => customerConversations.value.filter((item) => item.status === 'closed'))
const catalog = computed(() => {
  const byDocument = new Map()
  for (const item of template.knowledge) {
    const id = item.document_id || item.id
    if (item.status === 'published') byDocument.set(id, { ...item, document_id: id })
  }
  for (const item of knowledgeDrafts.value) byDocument.set(item.id, { ...byDocument.get(item.id), ...item, document_id: item.id })
  return [...byDocument.values()].sort((a,b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))
})
const knowledgeDetail = computed(() => catalog.value.find(d => d.document_id === route.query.document))
const models = computed(() => [...new Set(catalog.value.map(d => d.product_id).filter(Boolean))].sort())
const filteringKnowledge = computed(() => Boolean(
  knowledgeSearch.value.trim() || statusFilter.value || scopeFilter.value || modelFilter.value
))
function documentSource(doc) {
  if (doc.source_ticket_id || doc.source_type === 'ticket') return '工单经验'
  return doc.source_type === 'file' ? '文件导入' : '知识条目'
}
function businessTags(doc) {
  return (doc.tags || []).filter(tag => tag !== documentSource(doc))
}
const knowledgeFiles = computed(() => {
  const query = knowledgeSearch.value.trim().toLowerCase()
  return catalog.value.filter(d =>
    (!statusFilter.value || statusFilter.value === d.index_state) &&
    (!scopeFilter.value || scopeFilter.value === d.visibility) &&
    (!modelFilter.value || modelFilter.value === d.product_id) &&
    [d.title, d.body, d.document_id, d.creator_name, ...(d.tags || [])].join(' ').toLowerCase().includes(query))
})
function openKnowledgeDetail(doc) {
  router.push({ name: 'knowledge', query: { document: doc.document_id } })
}
function closeKnowledgeDetail() {
  router.replace({ name: 'knowledge' })
}
const knowledgePageCount = computed(() => Math.max(1, Math.ceil(knowledgeFiles.value.length / knowledgePageSize.value)))
const knowledgePageItems = computed(() => knowledgeFiles.value.slice((knowledgePage.value - 1) * knowledgePageSize.value, knowledgePage.value * knowledgePageSize.value))
watch([knowledgeSearch, knowledgePageSize, statusFilter, scopeFilter, modelFilter], () => { knowledgePage.value = 1 })
const trashOpen = ref(false)
const singleDelete = ref(false)
watch([activeView, knowledgeDetail], () => {
  singleDelete.value = false
  trashOpen.value = false
})
const chosenDocs = ref([])
const bulkOpen = ref(false)
const pageIds = computed(() => knowledgePageItems.value.map(d => d.document_id))
const pageChosen = computed(() => pageIds.value.filter(id => chosenDocs.value.includes(id)).length)
const selectedDocs = computed(() => knowledgeFiles.value.filter(d => chosenDocs.value.includes(d.document_id)))
function toggleKnowledgePage(checked) {
  chosenDocs.value = checked ? [...new Set([...chosenDocs.value, ...pageIds.value])]
    : chosenDocs.value.filter(id => !pageIds.value.includes(id))
}
function clearSelection() {
  chosenDocs.value = []
  bulkOpen.value = false
}
watch([activeView, knowledgeDetail, knowledgeSearch, statusFilter, scopeFilter, modelFilter], clearSelection)
async function bulkSaved(message) {
  if (singleDelete.value) {
    singleDelete.value = false
    closeKnowledgeDetail()
  }
  clearSelection()
  jobRefresh.value++
  toast(message)
  await reloadKnowledge().catch(() => toast('设置已保存，请刷新列表查看'))
}
watch(knowledgePageCount, count => { if (knowledgePage.value > count) knowledgePage.value = count })




const pendingConversations = computed(() => conversations.filter((item) =>
  item.status === 'pending_agent' || item.ownerMode === 'pending_takeover'))
const reviewQueue = computed(() => conversations.filter(item =>
  item.status !== 'closed' && item.replyDraft && !pendingConversations.value.includes(item)))

const openSlaTickets = computed(() => allTickets.value.filter((item) =>
  !['resolved', 'closed'].includes(item.status) && item.source_type === 'created'
  && Date.parse(item.sla_due_at) <= Date.parse(template.clock_now || new Date().toISOString()) + 30 * 60 * 1000)
  .sort((a, b) => Date.parse(a.sla_due_at) - Date.parse(b.sla_due_at)))
async function openQueueItem(item) {
  selectConversation(item.id)
  activeView.value = 'inbox'
}
async function openSlaTicket(ticket) {
  focusTicket(ticket.ticket_id || ticket.id)
  await showTicketDetails(ticket)
}
const currentLabel = computed(() => navItems.find((item) => item.id === activeView.value)?.label || '智能会话')
const isAgent = computed(() => currentRole.value === 'agent')
const isManager = computed(() => currentRole.value === 'manager')

function timeLabel(value = simulatedNow.value) { return formatTime(value) }
function stampNow() { return new Date(simulatedNow.value).toISOString() }
function toast(message) {
  toastText.value = message
  showToast.value = true
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => { showToast.value = false }, 2600)
}
function selectConversation(id) { pane.value = 'chat'; selectedId.value = id; replyInput.value = ''; customerInput.value = '' }
function denied(event) { toast(event.detail) }
window.addEventListener('access-denied', denied)
onUnmounted(() => {
  clearTimeout(toastTimer)
  window.removeEventListener('access-denied', denied)
})

async function loadConversation(remote) {
  const id = remote.conversation_id
  const [context, timeline] = await Promise.all([backendApi.getContext(id), backendApi.getMessages(id)])
  const contact = context.contact
  const customer = context.customer && { ...context.customer, name: customerLabel(context.customer.name), id: context.customer.customer_id }
  const inbound = timeline.items.filter(m => m.direction === 'inbound' && !m.archived)
    .reduce((last, m) => (m.inbound_seq ?? 0) >= (last?.inbound_seq ?? 0) ? m : last, null)
  const run = context.latest_run
  const item = {
    id, scenarioId: id, memory: context.memory, customer, contact, customerId: remote.customer_id, contactId: contact?.id,
    company: customer?.name || '未绑定客户', name: contact?.display_name || '访客',
    orders: context.orders.map((order) => ({ ...order, id: order.order_id, customer_id: remote.customer_id })),
    channel: remote.channel, time: remote.last_message_at, preview: inbound?.content || timeline.items.at(-1)?.content || '',
    ownerMode: remote.owner_mode, status: remote.status, assigneeId: remote.assignee_id, currentMessageVersion: remote.current_message_version,
    intent: run && run.message_id === inbound?.message_id ? run.intent : null,
    entities: run && run.message_id === inbound?.message_id ? run.entities : {},
    lowConfidence: run && run.message_id === inbound?.message_id && run.low_confidence,
    messageId: inbound?.message_id, runId: run?.message_id === inbound?.message_id ? run.run_id : null,
    modelMetadata: run?.message_id === inbound?.message_id ? run.model_metadata : null,
    route: run?.message_id === inbound?.message_id ? run.route : (remote.owner_mode === 'pending_takeover' ? 'review' : 'auto'),
    localActions: [], draftVersion: context.reply_draft?.draft_version || 1,
    draftMessageId: run?.message_id === inbound?.message_id ? run.message_id : null,
    replyDraft: run?.message_id === inbound?.message_id && run?.state === 'waiting_review' && ['review', 'handoff', 'human_only'].includes(run?.route) ? (run.reply_draft || '') : '',
    ticketDraft: context.ticket_draft ? {
      id: context.ticket_draft.draft_id, draftVersion: context.ticket_draft.draft_version,
      version: context.ticket_draft.draft_version, title: context.ticket_draft.title,
      priority: context.ticket_draft.priority, note: context.ticket_draft.description,
      orderId: context.ticket_draft.order_id, evidenceRefs: context.ticket_draft.evidence_refs || [],
      status: context.ticket_draft.status, actionId: null,
    } : null,
    messages: timeline.items.map((message) => ({
      id: message.message_id, citations: message.citations, status: message.status, attempt: message.delivery_attempt, trace: can('trace:read') ? message.trace : null,
      direction: message.direction, text: message.content, time: message.created_at, auto: message.automated,
      sender: message.direction === 'inbound' ? contact?.display_name || '访客' : message.automated ? 'Agent' : '客服',
    })),
  }
  return item
}

async function refreshBackendState() {
  failure.value = ''
  try {
    const [batch, knowledge, tickets, queue, overview, config, costs, assignees, drafts, trend, ticketStats, conversationStats, customerStats, effectiveness, knowledgeStats] = await Promise.all([
      request('/demo-batches/current'), backendApi.getKnowledge(), backendApi.getTickets(),
      can('conversation:read') ? backendApi.getConversations() : null,
      can('analytics:read') ? backendApi.getOverview() : null,
      can('config:read') ? backendApi.getAIConfig() : null,
      can('cost:read') ? backendApi.getCosts() : null,
      can('ticket:assign') ? backendApi.getAssignees() : null,
      can('knowledge:publish') ? request('/batches/' + me.batch_id + '/knowledge/drafts?include_disabled=true') : null,
      can('analytics:read') ? backendApi.getAnalyticsTrends('conversations') : null,
      can('analytics:read') ? backendApi.getTicketAnalytics() : null,
      can('analytics:read') ? backendApi.getConversationAnalytics() : null,
      can('analytics:read') ? backendApi.getCustomerAnalytics(customerAnalyticsTier.value) : null,
      can('analytics:read') ? backendApi.getAIEffectiveness() : null,
      can('analytics:read') ? backendApi.getKnowledgeEffectiveness() : null,
    ])
    const items = []
    for (let i = 0; i < (queue?.items.length || 0); i += 6) {
      items.push(...await Promise.all(queue.items.slice(i, i + 6).map(loadConversation)))
    }
    Object.assign(template, batch)
    Object.assign(policy, { knowledge_min_lexical_score: config?.knowledge_min_lexical_score }, batch.workspace)
    await notifications.load()
    template.knowledge = knowledge.items.map((doc) => ({ ...doc, id: doc.document_id }))
    template.users = assignees?.items || []
    knowledgeDrafts.value = drafts?.items || []
    template.customers = [...new Map(items.filter((i) => i.customer).map((i) => [i.customer.id, i.customer])).values()]
    template.orders = [...new Map(items.flatMap((i) => i.orders).map((o) => [o.id, o])).values()]
    conversations.splice(0, conversations.length, ...items)
    simulatedNow.value = Math.max(Date.parse(batch.clock_now), ...items.map((i) => Date.parse(i.time)))
    backendOverview.value = overview
    analyticsTrend.value = trend
    ticketAnalytics.value = ticketStats
    conversationAnalytics.value = conversationStats
    customerAnalytics.value = customerStats
    aiEffectiveness.value = effectiveness
    knowledgeEffectiveness.value = knowledgeStats
    backendAIConfig.value = config
    rollingBudget.value = costs
    newTickets.length = historyTickets.length = 0
    for (const remote of tickets.items) {
      const target = remote.source_type === 'created' ? newTickets : historyTickets
      const ticket = { ...remote, id: remote.ticket_id, note: remote.description }
      target.push(ticket)
      const conversation = items.find((item) => item.id === remote.conversation_id)
      if (conversation && remote.source_type === 'created') {
        conversation.ticket = ticket

      }
    }
    backendReady.value = true
  } catch (error) { failure.value = error.message }
}
function addTrace(item, node, status, detail) {
  item.localActions.push({ node, status, detail })
}
function openTrace() {
  modal.value = 'trace'
  selectRound(rounds.value.at(-1)?.trace.trace_id)
}
function selectRound(id) {
  selectedTraceId.value = id
  if (selectedRound.value) loadRunTrace(selectedRound.value.trace)
}
function toggleTrace(event, trace) {
  if (event.target.open) loadRunTrace(trace)
}
async function loadRunTrace(trace, refresh = false) {
  if (!trace?.trace_id || trace.loading || (trace.events && !refresh)) return
  trace.loading = true
  trace.error = ''
  try {
    const data = await backendApi.getTrace(trace.trace_id)
    if (data.trace_id !== trace.trace_id || data.run_id !== trace.run_id) throw new Error('Trace 记录不匹配')
    Object.assign(trace, presentTrace(data))
  } catch (error) {
    if ([401, 403, 404].includes(error.status)) {
      delete trace.events
      delete trace.evidence
      delete trace.stock
    }
    trace.error = trace.events ? '读取失败，当前显示上次加载的记录。' : '暂时无法读取本轮轨迹，请重新加载。'
  } finally { trace.loading = false }
}
function linkRun(item, run) {
  const message = item.messages.find(m => m.id === run.message_id && m.direction === 'inbound')
  if (message && can('trace:read')) {
    const { message_id, run_id, trace_id, route, duration_ms, state } = run
    message.trace = { message_id, run_id, trace_id, route, duration_ms, state }
  }
}
function addSystem(item, text) { item.messages.push({ direction: 'system', text, time: stampNow() }) }
async function syncOutbound(item) {
  try {
    const data = await backendApi.getMessages(item.id)
    for (const m of data.items.filter(row => row.direction === 'outbound')) {
      const value = { id: m.message_id, direction: 'outbound', status: m.status, attempt: m.delivery_attempt, citations: m.citations,
        sender: m.automated ? 'Agent' : '客服', text: m.content, time: m.created_at, auto: m.automated }
      const prior = item.messages.find(row => row.id === m.message_id)
      if (prior) Object.assign(prior, value)
      else item.messages.push(value)
    }
  } catch { toast('消息状态读取失败，请刷新核对回执') }
}
async function resolveDelivery(item, message, status) {
  if (message.busy || !isAgent.value) return
  const retry = status === 'retry'
  const label = retry ? '重试原消息' : status === 'sent' ? '登记已送达' : '登记未送达'
  if (!window.confirm(label + '？请先核对第 ' + message.attempt + ' 次发送结果。')) return
  message.busy = true
  try {
    const data = { action_id: crypto.randomUUID(), expected_attempt: message.attempt }
    const path = '/batches/' + me.batch_id + '/messages/' + encodeURIComponent(message.id)
    const response = await request(path + (retry ? ':retry' : ':receipt'), {
      method: 'POST', body: JSON.stringify(retry
        ? { ...data, confirm: true, conversation_version: item.currentMessageVersion }
        : { ...data, status }),
    })
    await refreshBackendState()
    toast(({ sent: '消息已记录', unknown: '发送结果待核对，请勿重发', failed: '发送失败，请核对渠道状态' })[response.status])
  } catch (e) { toast(e.message) }
  finally { message.busy = false }
}
function applyRun(item, result) {
  item.entities = result.entities
  item.lowConfidence = result.low_confidence
  item.intent = result.intent
  item.runId = result.run_id
  item.modelMetadata = result.model_metadata
  item.route = result.route
  item.replyDraft = result.reply_draft || ''
  item.draftMessageId = item.messageId
  item.draftVersion = result.draft_version || item.draftVersion + 1
  linkRun(item, result)
  if (['auto', 'clarify'].includes(result.route)) {
    item.replyDraft = ''
  } else {
    addSystem(item, item.ownerMode === 'human_copilot'
      ? 'AI 已生成内部辅助建议，尚未发送。' : '等待客服审核或接管，尚未发送。')
  }
}

function loadStockExample() {
  if (current.value.id !== 'V02') selectConversation('V02')
  pane.value = 'chat'
  customerInput.value = 'JX-220，色号 19-4024，还有多少现货？'
}

async function sendCustomerMessage() {
  const text = customerInput.value.trim()
  if (!text || sendingCustomerMessage.value || !isAgent.value) return
  demoDialog.value?.close()
  pane.value = 'chat'
  sendingCustomerMessage.value = true
  const item = current.value
  simulatedNow.value += 60_000
  try {
    const result = await backendApi.ingestMessage(text, crypto.randomUUID(), stampNow(), item.channel, item.customerId, item.id)
    item.messages.push({ id: result.message_id, direction: 'inbound', sender: item.name, text, time: stampNow() })
    item.entities = {}
    item.lowConfidence = false
    item.intent = null
    item.preview = text
    item.time = stampNow()
    if (item.ticketDraft?.status === 'draft') item.ticketDraft = null
    customerInput.value = ''
    item.messageId = result.message_id
    item.replyDraft = ''
    item.runId = null
    item.draftVersion = 1
    item.ownerMode = result.owner_mode
    item.currentMessageVersion = result.current_message_version
    if (result.ai_run) {
      item.status = result.ai_run.state === 'succeeded' ? 'waiting_customer' : 'pending_agent'
      applyRun(item, result.ai_run)
      if (['auto', 'clarify'].includes(result.ai_run.route)) await syncOutbound(item)
    }
    else addSystem(item, '消息已记录，等待人工处理。')
    await refreshMemory(item)
    backendOverview.value = await backendApi.getOverview()
  } catch (error) {
    toast('请刷新核对消息和处理轨迹。' + error.message)
  } finally { sendingCustomerMessage.value = false }
}
async function takeOver() {
  if (!isAgent.value) return toast('当前角色没有客服接管权限')
  const item = current.value
  try {
    const result = await backendApi.takeover(item.id, crypto.randomUUID(), item.currentMessageVersion, 'agent_requested')
    item.ownerMode = result.owner_mode
    item.status = result.status
    item.assigneeId = me.user_id
    item.replyDraft = ''
    if (item === current.value) replyInput.value = ''
    addTrace(item, 'human_takeover', 'succeeded', me.display_name + ' 接管会话')
    addSystem(item, '客服已接管。AI 辅助已开启，只生成内部建议，不自动发送。')
    await refreshMemory(item)
    toast('会话已接管，AI 辅助已开启')
  } catch (error) {
    if ([404,409].includes(error.status)) {
      if (item === current.value) selectConversation(item.id)
      await refreshBackendState()
    }
    toast('后端接管未完成 · ' + error.message)
  }
}
async function toggleCopilot() {
  if (!isAgent.value) return toast('当前角色没有修改 AI 辅助权限')
  const enabled = current.value.ownerMode !== 'human_copilot'
  try {
    const result = await backendApi.toggleCopilot(current.value.id, `COPILOT-${crypto.randomUUID()}`, current.value.currentMessageVersion, enabled)
    current.value.ownerMode = result.owner_mode
    current.value.currentMessageVersion = result.current_message_version
    addTrace(current.value, 'copilot_toggle', 'succeeded', enabled ? '开启 AI 辅助' : '关闭 AI 辅助')
    addSystem(current.value, enabled ? '已开启 AI 辅助。后续客户消息会生成内部建议，不自动发送。' : '已关闭 AI 辅助。后续客户消息只记录，完全由客服处理。')
    toast(enabled ? 'AI 辅助已开启' : 'AI 辅助已关闭')
  } catch (error) {
    toast(`切换 AI 辅助未完成：${error.message}`)
  }
}
async function resumeAI() {
  if (!isAgent.value) return toast('当前角色没有交回 AI 的权限')
  try {
    const result = await backendApi.resumeAI(current.value.id, `RESUME-AI-${crypto.randomUUID()}`, current.value.currentMessageVersion)
    current.value.ownerMode = result.owner_mode
    current.value.assigneeId = null
    current.value.status = result.status
    current.value.currentMessageVersion = result.current_message_version
    addTrace(current.value, 'resume_ai', 'succeeded', '客服明确将会话交回 AI')
    addSystem(current.value, '客服已将会话交回 AI。下一条客户消息恢复自动处理。')
    await refreshMemory(current.value)
    toast('会话已交回 AI')
  } catch (error) {
    toast(`交回 AI 未完成：${error.message}`)
  }
}
async function refreshMemory(item) {
  try { item.memory = (await backendApi.getContext(item.id)).memory }
  catch { item.memory = null; toast('会话记忆暂时不可用，请刷新') }
}
async function clearMemory() {
  const item = current.value
  if (!item?.memory || !window.confirm('清除会话记忆并作废依赖它的草稿？聊天记录会保留。')) return
  try {
    await request('/batches/' + me.batch_id + '/conversations/' + encodeURIComponent(item.id) + '/context/clear', {
      method: 'POST', body: JSON.stringify({ action_id: crypto.randomUUID(), expected_version: item.memory.version,
        conversation_version: item.currentMessageVersion, reason: '客服主动清除' }),
    })
    if (current.value === item && item.memory.source_message_id) replyInput.value = ''
    toast('已清除会话记忆')
  } catch (error) { toast(error.message) }
  await refreshBackendState()
}
async function locateMemory(id) {
  pane.value = 'chat'
  await nextTick()
  const row = document.getElementById('timeline-' + id)
  if (!row) return toast('当前时间线未加载这条消息')
  row.scrollIntoView({ block: 'center' })
  row.animate([{ background: '#ccefe7' }, { background: 'transparent' }], 1800)
}
async function endConversation() {
  const item = current.value
  if (!isAgent.value || !item || item.status === 'closed') return
  try {
    const result = await backendApi.closeConversation(item.id, crypto.randomUUID(), item.currentMessageVersion, '客服确认本轮问题处理完成')
    item.status = result.status
    addSystem(item, '本轮会话已结束。客户下次发来消息时会新建关联会话。')
    await refreshBackendState()
    toast('本轮会话已结束')
  } catch (error) { toast(error.message) }
}
function prepareReply(text = '') { replyInput.value = text || current.value.replyDraft; if (text) current.value.replyDraft = '' }
async function saveReplyDraft() {
  const item = current.value
  if (!item?.runId || !replyInput.value.trim() || !isAgent.value) return
  try {
    const saved = await backendApi.saveReplyDraft(item.runId, `DRAFT-${crypto.randomUUID()}`, item.currentMessageVersion, item.draftVersion, replyInput.value.trim())
    item.replyDraft = saved.body
    item.draftVersion = saved.draft_version
    item.draftMessageId = item.messageId
    toast(`回复草稿已保存为版本 ${saved.draft_version}`)
  } catch (error) { toast(`保存草稿失败：${error.message}`) }
}
async function rejectReplyDraft() {
  const item = current.value
  if (!item?.runId || !isAgent.value) return
  try {
    await backendApi.rejectReplyDraft(item.runId, `REJECT-${crypto.randomUUID()}`, item.currentMessageVersion, item.draftVersion, '客服判断该建议不适合本轮回复')
    item.replyDraft = ''
    replyInput.value = ''
    toast('回复建议已拒绝并记录')
    await refreshBackendState()
  } catch (error) { toast(`拒绝草稿失败：${error.message}`) }
}
function requestSend() {
  checkedWarnings.value = false
  selectedCitations.value = []
  citationsReady.value = false
  if (!manualReply.value && !current.value.replyDraft) return toast('请先接管此会话再发送人工回复')
  if (!replyInput.value.trim()) return toast('请先输入或采用一条回复草稿')
  if (!isAgent.value) return toast('当前角色没有确认发送权限')
  modalText.value = replyInput.value.trim(); sendActionId.value = `SEND-${crypto.randomUUID()}`; modal.value = 'send'
}
async function confirmSend() {
  if (sendingReply.value || !citationsReady.value || (warnings.value.length && !checkedWarnings.value)) return
  const item = current.value
  sendingReply.value = true
  try {
    const result = manualReply.value
      ? await backendApi.sendHumanReply(item.id, sendActionId.value, item.currentMessageVersion, modalText.value, selectedCitations.value)
      : await backendApi.sendReply(item.runId, sendActionId.value, item.currentMessageVersion, item.draftVersion, modalText.value, selectedCitations.value)
    const sent = rounds.value.find(message => message.trace.run_id === result.run_id)
    const delivered = result.outbound_status === 'sent'
    if (sent) { sent.trace.state = delivered ? 'succeeded' : result.outbound_status === 'unknown' ? 'waiting_review' : 'failed'; loadRunTrace(sent.trace, true) }
    item.ownerMode = result.owner_mode || item.ownerMode
    item.currentMessageVersion = result.current_message_version || item.currentMessageVersion
    item.status = delivered ? 'waiting_customer' : 'pending_agent'
    addTrace(item, 'human_confirm_send', delivered ? 'succeeded' : 'failed', '客服确认发送')
    item.replyDraft = ''
    replyInput.value = ''
    sendActionId.value = null
    modal.value = ''
    toast(delivered ? '回复已记录' : result.outbound_status === 'unknown'
      ? '发送结果待核对，请勿重复发送' : '发送失败，请核对后重试原消息')
    await syncOutbound(item)
    await refreshMemory(item)
  } catch (error) { toast('后端发送未完成：' + error.message) }
  finally { sendingReply.value = false }
}
function openTicketDraft() {
  if (!isAgent.value) return toast('只有客服可以创建工单草稿')
  const draft = current.value.ticketDraft
  ticketForm.conversationId = current.value.id
  ticketForm.orderId = draft ? (draft.orderId || '') : (relatedOrder.value?.id || '')
  ticketForm.draftId = draft?.id || null
  ticketForm.baseVersion = draft?.draftVersion || 0
  ticketForm.title = draft?.title || (current.value.intent === 'quality' ? '样布质量反馈，申请复核' : '客户问题跟进')
  ticketForm.priority = draft?.priority || 'high'
  ticketForm.note = draft?.note || '请核对客户原话、关联订单和必要资料，补充复核记录后再由客服反馈客户。'
  modal.value = 'ticket'
}
async function saveTicketDraft() {
  const item = current.value
  if (!item) return
  const actionId = `TICKET-${crypto.randomUUID()}`
  try {
    if (ticketForm.conversationId !== item.id) return toast('会话已切换，请重新打开工单草稿')
    const orderId = ticketForm.orderId || undefined
    if (orderId && !ticketOrders.value.some(o => o.id === orderId)) return toast('请重新选择当前客户的订单')
    const result = ticketForm.draftId
      ? await backendApi.updateTicketDraft(ticketForm.draftId, actionId, ticketForm.baseVersion, ticketForm.priority, ticketForm.title.trim(), ticketForm.note.trim(), orderId)
      : await backendApi.createTicketDraft(item.id, actionId, ticketForm.priority, ticketForm.title.trim(), ticketForm.note.trim(), orderId)
    item.ticketDraft = {
      id: result.draft_id, draftVersion: result.draft_version, version: result.draft_version,
      title: result.title, priority: result.priority, note: result.description,
      orderId: result.order_id, evidenceRefs: result.evidence_refs || [], status: result.status,
      actionId: null,
    }
    addTrace(item, 'ticket_draft_saved', 'succeeded', `工单草稿 ${result.draft_id} 已保存为版本 ${result.draft_version}`)
    modal.value = ''; toast(`工单草稿已保存，当前版本 ${result.draft_version}`)
  } catch (error) {
    toast(`工单草稿保存未完成：${error.message}`)
  }
}
async function confirmTicket() {
  if (!isAgent.value) return toast('只有客服可以确认创建工单')
  const item = current.value
  if (!item.ticketDraft || item.ticketDraft.status !== 'draft' || item.ticketDraft.busy) return
  item.ticketDraft.busy = true
  let backendTicket = null
  try {
    if (!item.ticketDraft.id) throw new Error('工单草稿尚未同步到服务端，请重新保存')
    if (!item.ticketDraft.actionId) item.ticketDraft.actionId = `TICKET-CONFIRM-${crypto.randomUUID()}`
    backendTicket = await backendApi.confirmTicketDraft(item.ticketDraft.id, item.ticketDraft.actionId, item.ticketDraft.draftVersion)
  } catch (error) {
    item.ticketDraft.busy = false
    toast(`后端建单未完成：${error.message}`)
    return
  }
  const ticket = { intent: item.intent, id: backendTicket.ticket_id, customer_id: item.customerId, contact_id: item.contactId, order_id: item.ticketDraft.orderId || null, conversation_id: item.id, title: item.ticketDraft.title, priority: backendTicket.priority, note: item.ticketDraft.note, description: item.ticketDraft.note, status: backendTicket.status, row_version: backendTicket.row_version || 1, assignee_id: backendTicket.assignee_id, created_at: stampNow(), sla_due_at: backendTicket.sla_due_at, source_type: 'created', synthetic: true }
  try { Object.assign(ticket, await backendApi.getTicket(ticket.id)) } catch { /* The creation response is sufficient for the list. */ }
  item.ownerMode = 'human'
  item.assigneeId = me.user_id
  if (backendOverview.value && !backendTicket.duplicate) backendOverview.value.metrics.tickets_created += 1
  item.ticketDraft.status = 'confirmed'; item.ticket = ticket
  if (!newTickets.some(row => row.id === ticket.id)) newTickets.unshift(ticket)
  addTrace(item, 'ticket_confirmed', 'succeeded', `客服确认创建工单 ${ticket.id}，已记录 created 事件，未自动分派或发送消息`)
  toast(`工单 ${ticket.id} 已创建，当前待分派`)
}
const candidate = reactive({ ticket: null, solution: '', checked: false, busy: false })
function openCandidate(ticket) {
  Object.assign(candidate, { ticket, solution: '', checked: false, id: crypto.randomUUID() })
  modal.value = 'candidate'
}
async function saveCandidate() {
  if (candidate.busy || !candidate.checked) return
  candidate.busy = true
  try {
    await backendApi.createKnowledgeCandidate(candidate.ticket.id, candidate.id, candidate.solution.trim())
    modal.value = ''
    toast('工单经验已保存，仅供内部使用')
    await reloadKnowledge()
  } catch (error) { toast(error.message) }
  finally { candidate.busy = false }
}
function openAssign(ticket = current.value?.ticket) {
  if (!ticket) return toast('请先由客服确认创建工单')
  if (!isAgent.value) return toast('当前角色没有工单分派权限')
  if (!template.users.length) return toast('暂无协作人员，请联系管理员创建账号')
  modalText.value = ticket.id; assignTo.value = template.users[0].id; assignActionId.value = `ASSIGN-${crypto.randomUUID()}`; modal.value = 'assign'
}
async function confirmAssign() {
  const ticket = [...newTickets, ...historyTickets].find((item) => item.id === modalText.value)
  if (!ticket) return
  const role = template.users.find((user) => user.id === assignTo.value)?.role
  try {
    const result = await backendApi.assignTicket(ticket.id, assignActionId.value, assignTo.value, role, ticket.row_version)
    ticket.row_version = result.row_version || ticket.row_version
    Object.assign(ticket, await backendApi.getTicket(ticket.id))
  } catch (error) {
    toast(`后端分派未完成：${error.message}`)
    return
  }
  ticket.assignee_id = assignTo.value; ticket.status = 'assigned'
  const conversation = conversations.find((item) => item.id === ticket.conversation_id)
  if (conversation) addTrace(conversation, 'ticket_assigned', 'succeeded', `单独分派给 ${assignTo.value}`)
  assignActionId.value = null; modal.value = ''; toast(`工单已分派给 ${ticketAssignee(assignTo.value)}`)
}
function ticketAssignee(id) { return template.users.find((item) => item.id === id)?.display_name || (id === me.user_id ? me.display_name : id || '未分派') }
function ticketStatus(status) { return ({ pending: '待处理', assigned: '已分派', in_progress: '处理中', awaiting_customer: '等待客户', resolved: '已解决', closed: '已关闭' })[status] || status }
async function openCustomerProfile(customerId) {
  if (activeView.value !== 'customers') await router.push({ name: 'customers' })
  customerTab.value = '概览'
  focusedCustomerId.value = customerId
  customerProfile.value = null
  try {
    customerProfile.value = await backendApi.getCustomerProfile(customerId)
    customerTagsInput.value = customerProfile.value.service_tags.join('，')
  }
  catch (error) { toast(`客户档案读取失败：${error.message}`) }
}
async function saveCustomerProfile(followup = '') {
  const profile = customerProfile.value
  if (!profile || customerProfileBusy.value || !can('ticket:process')) return
  customerProfileBusy.value = true
  try {
    const updated = await backendApi.updateCustomerProfile(profile.customer_id, `CUSTOMER-${crypto.randomUUID()}`,
      profile.row_version, customerTagsInput.value.split(/[，,]/).map((tag) => tag.trim()).filter(Boolean), followup.trim() || undefined)
    customerProfile.value = await backendApi.getCustomerProfile(profile.customer_id)
    customerFollowupInput.value = ''
    toast(followup.trim() ? '客户跟进已记录' : '客户标签已保存')
    return updated
  } catch (error) { toast(`客户档案未保存：${error.message}`) }
  finally { customerProfileBusy.value = false }
}
async function saveCustomerFeedback() {
  const profile = customerProfile.value
  const quote = customerFeedbackQuote.value.trim()
  const conversationId = customerFeedbackConversationId.value
  if (!profile || !conversationId || quote.length < 3 || customerFeedbackBusy.value || !isAgent.value) return
  const prior = (profile.feedbacks || []).find((item) => item.conversation_id === conversationId)
  customerFeedbackBusy.value = true
  try {
    await backendApi.saveConversationFeedback(conversationId, `FEEDBACK-${crypto.randomUUID()}`,
      prior?.row_version || 0, Number(customerFeedbackRating.value), quote)
    customerProfile.value = await backendApi.getCustomerProfile(profile.customer_id)
    customerFeedbackQuote.value = ''
    toast('客户满意度反馈已记录')
  } catch (error) { toast(`满意度反馈未保存：${error.message}`) }
  finally { customerFeedbackBusy.value = false }
}
async function showTicketDetails(ticket) {
  if (focusedTicket.value?.id === ticket.id) { focusedTicket.value = null; return }
  ticketDetailBusy.value = true
  try {
    const [detail, attachments] = await Promise.all([backendApi.getTicket(ticket.id), backendApi.getTicketAttachments(ticket.id)])
    Object.assign(ticket, detail)
    ticket.attachments = attachments.items || []
    focusedTicket.value = ticket
    ticketNote.value = ''
    ticketPriorityEdit.value = ticket.priority || 'normal'
  } catch (error) { toast(`工单详情读取失败：${error.message}`) }
  finally { ticketDetailBusy.value = false }
}
async function uploadTicketAttachment(event) {
  const ticket = focusedTicket.value
  const file = event.target.files?.[0]
  if (!ticket || !file || ticketAttachmentBusy.value || !can('ticket:process')) return
  ticketAttachmentBusy.value = true
  try {
    const uploaded = await backendApi.uploadTicketAttachment(ticket.id, file, `ATT-${crypto.randomUUID()}`)
    ticket.attachments = [...(ticket.attachments || []), uploaded]
    toast('附件已保存，仅工单授权人员可查看')
  } catch (error) { toast(`附件上传失败：${error.message}`) }
  finally { ticketAttachmentBusy.value = false; event.target.value = '' }
}
async function saveTicketNote() {
  const ticket = focusedTicket.value
  const note = ticketNote.value.trim()
  if (!ticket || !note || ticketNoteBusy.value || !can('ticket:process')) return
  ticketNoteBusy.value = true
  try {
    await backendApi.transitionTicket(ticket.id, `NOTE-${crypto.randomUUID()}`, ticket.row_version, 'note', note)
    Object.assign(ticket, await backendApi.getTicket(ticket.id))
    ticketNote.value = ''
    toast('处理记录已保存')
  } catch (error) { toast(`处理记录未保存：${error.message}`) }
  finally { ticketNoteBusy.value = false }
}
async function saveTicketPriority() {
  const ticket = focusedTicket.value
  if (!ticket || ticket.priority === ticketPriorityEdit.value || !isAgent.value) return
  try {
    await backendApi.transitionTicket(ticket.id, `PRIORITY-${crypto.randomUUID()}`, ticket.row_version, 'set_priority', '', [], ticketPriorityEdit.value)
    Object.assign(ticket, await backendApi.getTicket(ticket.id))
    toast('工单优先级已更新，现有 SLA 截止时间保持不变')
  } catch (error) { toast(`优先级未更新：${error.message}`) }
}
async function processTicket(ticket, action) {
  if (!can('ticket:process')) return
  try {
    const note = action === 'close' ? '客服已核对处理结论并完成客户反馈。' : action === 'customer_confirm' ? '客户确认处理方案。' : action === 'customer_object' ? '客户提出异议，退回处理中。' : ''
    const refs = action === 'close' ? ['customer-confirmation'] : []
    const result = await backendApi.transitionTicket(ticket.id, crypto.randomUUID(), ticket.row_version, action, note, refs)
    Object.assign(ticket, { status: result.status, row_version: result.row_version })
    Object.assign(ticket, await backendApi.getTicket(ticket.id))
    toast('工单已更新为' + ticketStatus(ticket.status))
  } catch (error) { toast(error.message) }
}
refreshBackendState()
</script>

<template>
  <div class="app-shell" :class="{ 'nav-open': navigationOpen }" @keydown.esc="navigationOpen = false">
    <CustomerConversationStart v-if="activeView === 'customers' && customerProfile" :profile="customerProfile" :can-start="isAgent" @error="toast" @created="async (result) => { await refreshBackendState(); await openCustomerProfile(customerProfile.customer_id); await openReferencedConversation(result.conversation_id); toast(result.outbound_status === 'sent' ? '会话已创建，消息已记录' : '会话已创建，发送状态需要核对') }" />
    <aside class="sidebar" aria-label="主导航">
      <div class="brand-lockup"><div class="brand-mark"><span></span><span></span><span></span></div><div><div class="brand-name">TexAgent</div><div class="brand-subtitle">AI SERVICE WORKBENCH</div></div></div>
      <button class="mobile-menu close-nav" aria-label="关闭导航" @click="navigationOpen = false"><X /></button>
      <nav class="main-nav">
        <template v-for="group in navGroups" :key="group.label">
          <div class="nav-label">{{ group.label }}</div>
        <button v-for="item in group.items" :key="item.id" class="nav-item" :class="{ active: activeView === item.id }" :aria-label="item.label" :title="item.label" :aria-current="activeView === item.id ? 'page' : undefined" @click="navigate(item.id)">
          <component :is="item.icon" aria-hidden="true" /><span>{{ item.label }}</span>

        </button>
        </template>
      </nav>

    </aside>
    <button v-if="navigationOpen" class="nav-shade" aria-label="收起导航" @click="navigationOpen = false"></button>
    <main class="app-main">
      <header class="topbar">
        <button class="mobile-menu" aria-label="打开导航" :aria-expanded="navigationOpen" @click="navigationOpen = true"><Menu /></button>
        <h1>{{ currentLabel }}</h1>
        <div class="topbar-actions">
          <template v-if="activeView === 'inbox' && isAgent && current && current.status !== 'closed'">
            <button class="demo-trigger" @click="demoDialog.showModal()">演示工具</button>
            <dialog class="demo-dialog" ref="demoDialog" aria-label="演示工具">
              <div class="panel-header"><h2>模拟客户消息</h2><button class="icon-action" @click="demoDialog.close()">关闭</button></div>
              <p>{{ current.company }} · {{ current.id }} · {{ current.channel === 'web' ? '官网' : '企业微信' }}</p>
              <div class="customer-simulator"><button v-if="conversations.some(i => i.id === 'V02' && i.status !== 'closed')" :disabled="sendingCustomerMessage || (current.id !== 'V02' && !!replyInput.trim())" class="text-button primary" @click="loadStockExample">载入库存咨询</button><label for="demo-input">客户消息</label><div><input id="demo-input" v-model="customerInput" placeholder="例如：JX-220 的 19-4024 还有多少米库存？" @keydown.enter.prevent="sendCustomerMessage" /><button class="button button-secondary" :disabled="sendingCustomerMessage" @click="sendCustomerMessage">{{ sendingCustomerMessage ? '处理中…' : current.ownerMode === 'human_copilot' ? '记录并生成辅助建议' : current.ownerMode !== 'ai' ? '记录消息' : '运行 Agent' }}</button></div><small>{{ current.ownerMode === 'human_copilot' ? '人工接管后的 AI 辅助模式，只生成内部建议，不查库存、不建单、不自动发送。' : current.ownerMode === 'human' ? '当前会话已关闭 AI 辅助，消息只记录，由客服处理。' : current.ownerMode === 'pending_takeover' && current.replyDraft ? 'AI 已生成回复草稿，等待客服审核，尚未自动发送。' : current.ownerMode === 'pending_takeover' ? '当前会话等待客服接管，消息会记录但不会触发 AI。' : 'Agent 只在明确库存诉求时读取库存。' }}</small></div>
            </dialog>
          </template><button v-if="can(pages.tickets)" class="mode-chip" @click="showNotices">工单提醒 {{ unreadNotices }}</button><div class="profile-control" @keydown.esc="profileMenu = false">
          <button class="button button-secondary" :aria-expanded="profileMenu" @click="profileMenu = !profileMenu">{{ me.display_name }} ⌄</button>
          <div v-if="profileMenu" class="account-menu">
            <strong>{{ me.display_name }}</strong><small>{{ roles[me.role] }} · {{ me.scope }}</small>
            <button @click="activeView = 'settings'; profileMenu = false">个人信息</button>
            <button v-if="!me.demo" @click="profileMenu = false; modal = 'password'">修改密码</button>
            <button @click="signOut">退出登录</button>
          </div>
        </div></div></header>

      <div v-if="failure" class="page-content" role="alert">{{ failure }} <button class="button button-secondary" @click="refreshBackendState">重新加载</button></div>
      <div v-else-if="!backendReady" class="page-content">正在读取工作台…</div>
      <div v-else-if="activeView === 'inbox' && !current" class="page-content">当前没有可处理的会话。</div>
      <div v-else-if="activeView === 'inbox'" class="page-content inbox-page" :data-pane="pane">








        <section class="workspace-grid">
          <aside class="queue-panel panel"><div class="panel-header queue-header"><div><h2>会话队列</h2></div><span class="status-chip info">{{ filteredConversations.length }} / {{ conversations.length }}</span></div>
            <label class="queue-search"><Search :size="15" /><input type="search" v-model="searchText" aria-label="搜索会话或客户" placeholder="搜索会话或客户" /></label>
            <div class="queue-filters">
              <select v-model="queueFilter.status" aria-label="会话状态"><option value="">全部状态</option><option v-for="(name,key) in states" :key="key" :value="key">{{ name }}</option></select>
              <select v-model="queueFilter.owner" aria-label="会话负责人"><option value="">全部负责人</option><option value="unassigned">未分派</option><option v-for="id in ownerOptions" :key="id" :value="id">{{ ticketAssignee(id) }}</option></select>
              <select v-model="queueFilter.channel" aria-label="会话渠道"><option value="">全部渠道</option><option value="web">官网</option><option value="wecom">企业微信</option></select>
              <select v-model="queueFilter.priority" aria-label="会话优先级"><option value="">全部优先级</option><option v-for="(name,key) in priorities" :key="key" :value="key">{{ name }}</option></select>
            </div>
            <div class="queue-list">
            <button v-for="item in filteredConversations" :key="item.id" class="queue-item" :class="{ selected: item.id === current.id }" @click="item.id === current.id ? pane = 'chat' : selectConversation(item.id)"><div class="avatar avatar-demo">{{ item.scenarioId.slice(-1) }}</div><div class="queue-main"><div class="queue-line"><span class="queue-name">{{ item.company }}</span><span class="queue-time">{{ timeLabel(item.time) }}</span></div><div class="queue-preview">{{ item.preview }}</div><div class="queue-meta"><span class="source-chip">{{ item.channel === 'web' ? '官网' : '企业微信' }}</span><span class="priority-chip" :class="item.route === 'review' && conversationQueueStatus(item) === '需人工审核' ? 'high' : 'normal'">{{ item.status === 'closed' ? '已结束' : conversationQueueStatus(item) }}</span></div>
              <small>{{ priorities[item.priority] }} · {{ intents[item.intent] || '未分类' }} · {{ ticketAssignee(item.assigneeId) }}</small></div></button>
            <p v-if="!filteredConversations.length" class="empty-note">没有匹配的会话</p>
          </div></aside>

          <section class="conversation-panel panel">
            <header class="conversation-header">
              <button class="icon-action back-queue" @click="pane = 'queue'">← 会话</button>
              <div class="conv-customer"><div class="avatar avatar-demo">{{ current.scenarioId.slice(-1) }}</div><div><div class="conv-name">{{ current.company }}</div><div class="conv-meta"><span>{{ current.channel === 'web' ? '官网' : '企业微信' }}</span><span>·</span><span class="status-chip" :class="current.ownerMode === 'human' || current.ownerMode === 'human_copilot' ? 'info' : current.ownerMode === 'pending_takeover' ? 'warning' : 'success'">{{ current.ownerMode === 'human_copilot' ? '客服接管 · AI 辅助' : current.ownerMode === 'human' ? '客服已接管' : current.ownerMode === 'pending_takeover' ? '待客服处理' : 'AI 可处理' }}</span></div></div></div>
              <div class="conv-actions"><button v-if="isAgent && current.status !== 'closed' && (current.ownerMode === 'ai' || current.ownerMode === 'pending_takeover')" class="icon-action" :disabled="!isAgent" @click="takeOver">客服接管</button><button v-else-if="isAgent && current.status !== 'closed' && current.ownerMode === 'human_copilot'" class="icon-action" :disabled="!isAgent" @click="toggleCopilot">关闭 AI 辅助</button><button v-else-if="isAgent && current.status !== 'closed' && current.ownerMode === 'human'" class="icon-action" :disabled="!isAgent" @click="resumeAI">交回 AI</button><button v-if="isAgent && current.status !== 'closed'" class="icon-action warning" @click="endConversation">结束会话</button><span v-else-if="current.status === 'closed'" class="status-chip info">本轮已结束</span><button class="icon-action" @click="activeView = 'tickets'">工单列表</button><button v-if="can('trace:read')" class="icon-action trace-action" @click="openTrace">全部轮次</button><button class="icon-action open-info" @click="pane = 'info'">客户资料</button></div>
            </header>
            <div ref="messageList" class="conversation-body"><div class="date-divider">会话 {{ current.scenarioId }}</div>
              <template v-for="(message, index) in current.messages" :key="message.id || current.id + '-' + index">
                <div class="message-row" :id="message.id ? 'timeline-' + message.id : undefined" :class="message.direction">
                  <div v-if="message.direction !== 'outbound'" class="message-avatar">{{ message.direction === 'system' ? 'AI' : '客' }}</div>
                  <div class="message-wrap">
                    <div class="message-meta">{{ message.sender || '系统' }} · {{ timeLabel(message.time) }} <span v-if="message.auto" class="auto-label">自动回复</span></div>
                    <div class="message-bubble">{{ message.text }}</div>
                    <small v-if="message.direction === 'outbound' && message.status !== 'sent'">{{ message.status === 'unknown' ? '回执待核对' : '发送失败' }}</small>
                    <small v-if="message.attempt > 1">第 {{ message.attempt }} 次发送 · {{ message.status === 'sent' ? '已送达' : '请检查回执' }}</small>
                    <div v-if="isAgent && message.direction === 'outbound' && !message.busy">
                      <template v-if="message.status === 'unknown'">
                        <button class="text-button primary" @click="resolveDelivery(current, message, 'sent')">核实已送达</button>
                        <button class="text-button warning" @click="resolveDelivery(current, message, 'failed')">核实未送达</button>
                      </template>
                      <button v-if="message.status === 'failed' && (message.auto ? current.ownerMode === 'ai' : current.ownerMode !== 'ai') && current.status !== 'closed' && current.messages.at(-1) === message"
                        class="text-button primary" @click="resolveDelivery(current, message, 'retry')">核对并重试原消息</button>
                    </div>
                    <details v-for="c in message.citations" :key="c.citation_id" class="message-citation">
                      <summary>{{ c.quote.title }} · {{ c.reference }} {{ c.reusable ? '' : '（历史引用，当前不可复用）' }}</summary>
                      <p>{{ c.quote.body }}</p><small>{{ c.quote.section_path }} · {{ c.confirmed_by === 'system' ? '系统自动采用' : c.confirmed_by + ' 确认' }}</small>
                    </details>
                  </div>
                </div>
                <details v-if="message.trace" class="round-trace" @toggle.self="toggleTrace($event, message.trace)">
                  <summary>
                    <strong>本轮 AI 详情</strong>
                    <span>{{ traceOutcome(message.trace) }}</span>
                    <span v-if="message.trace.events">{{ message.trace.events.length }} 步</span>
                    <span>{{ formatDuration(message.trace.duration_ms) }}</span>
                  </summary>
                  <TracePanel v-if="message.trace.loading || message.trace.events || message.trace.error" :trace="message.trace" @reload="loadRunTrace(message.trace, true)" />
                </details>
              </template>
              <div v-if="current.ticketDraft" class="ticket-draft-card"><div><strong>工单草稿 {{ current.ticketDraft.id }}</strong><span class="status-chip" :class="current.ticketDraft.status === 'confirmed' ? 'success' : 'warning'">{{ current.ticketDraft.status === 'confirmed' ? '已确认创建' : `草稿 v${current.ticketDraft.draftVersion}` }}</span></div><p>{{ current.ticketDraft.title }}</p>
                <p>关联订单 · {{ current.ticketDraft.orderId || '未关联' }}</p><small>{{ current.ticketDraft.status === 'confirmed' ? `正式工单 ${current.ticket?.id || ''} · ${current.ticket?.events?.map(event => eventLabels[event.event_type] || event.event_type).join(' → ') || '事件记录读取中'}` : '保存草稿不创建工单，也不启动 SLA。' }}</small><div v-if="current.ticketDraft.status === 'draft'" class="card-actions"><button class="button button-secondary" :disabled="!isAgent" @click="openTicketDraft">编辑草稿</button><button class="button button-primary" :disabled="!isAgent" @click="confirmTicket">客服确认创建</button></div><div v-else class="card-actions"><button class="button button-secondary" :disabled="!isAgent || !!current.ticket?.assignee_id" @click="openAssign()">{{ current.ticket?.assignee_id ? `已分派给 ${ticketAssignee(current.ticket.assignee_id)}` : '单独分派' }}</button></div></div>
              <div v-if="current.replyDraft" class="draft-card"><div class="draft-heading"><strong>{{ current.modelMetadata?.copilot_mode ? 'AI 辅助建议' : '待审核回复草稿' }}</strong><span>版本 {{ current.draftVersion }} · 尚未发送</span></div><small v-if="current.messages.find(message => message.id === current.draftMessageId)" class="draft-source">对应客户消息：{{ current.messages.find(message => message.id === current.draftMessageId).text }}</small><p>{{ current.replyDraft }}</p><button v-if="isAgent" class="text-button primary" @click="prepareReply()">采用建议</button><button v-if="isAgent && current.runId" class="text-button warning" @click="rejectReplyDraft">拒绝建议</button></div>
            </div>
            <div v-if="isAgent && current.status !== 'closed'" class="composer-wrap">
              <div class="composer"><textarea v-model="replyInput" rows="2" placeholder="输入回复，确认后发送…"></textarea><div class="composer-toolbar"><button v-if="!current.ticketDraft && current.customerId" class="text-button primary" @click="openTicketDraft">创建工单草稿</button><button v-if="current.runId && current.replyDraft" class="button button-secondary" :disabled="!replyInput.trim() || !isAgent" @click="saveReplyDraft">保存修改</button><button class="send-button" :disabled="!replyInput.trim() || !isAgent" @click="requestSend">预览并确认</button></div></div>
            </div>
          </section>
          <aside class="context-panel">
            <button class="button button-secondary back-chat" @click="pane = 'chat'">← 返回会话</button>
            <details open class="context-section customer-context panel"><summary>客户档案</summary><div class="section-title-row"><span class="mode-chip small">{{ tierNames[selectedCustomer?.tier] || selectedCustomer?.tier }}</span></div><div class="customer-summary"><div class="avatar avatar-demo">{{ current.scenarioId.slice(-1) }}</div><div><div class="customer-name">{{ current.company }}</div><div class="customer-company">联系人 {{ selectedContact?.display_name }}</div></div></div><div class="detail-list"><div class="detail-line"><span>客户 ID</span><b>{{ selectedCustomer?.id }}</b></div><div class="detail-line"><span>渠道</span><b>{{ current.channel === 'web' ? '官网' : '企业微信' }}</b></div></div></details>
            <section class="context-section panel" v-if="current.ownerMode !== 'human'">
              <h2>会话摘要 · {{ intents[current.intent] || '待确认' }}</h2>
              <p v-if="current.lowConfidence" class="draft-alert">模型意图置信度低，请人工复核。</p>
              <details><summary>最近 {{ inboundSummary.length }} 条客户原话</summary>
                <p v-for="m in inboundSummary" :key="m.id">{{ m.text }}</p>
              </details>
              <p>{{ [current.entities?.product_id, current.entities?.color_code, current.entities?.order_id].filter(Boolean).join(' · ') }}</p>
              <p v-if="current.status !== 'closed'">{{ nextSteps[current.intent] || nextSteps.other }}</p>
            </section>
            <details v-if="relatedOrder" open class="context-section order-context panel"><summary>关联订单{{ suggestedOrder?.previous ? ' · 来自前文' : '' }}</summary><div class="order-number"><strong>{{ relatedOrder.id }}</strong></div><div class="fabric-preview"><div class="fabric-swatch"></div><div class="fabric-copy"><strong>{{ relatedProduct?.name }} · {{ relatedProduct?.id }}</strong><span>色号 {{ relatedOrder.color_code }}<br />数量 {{ relatedOrder.quantity_m }} 米</span></div></div><div class="progress-block"><div class="progress-head"><span>订单节点</span><strong>{{ relatedOrder.stage }}</strong></div><div class="delivery-foot"><span>预计交付日期</span><strong>{{ relatedOrder.estimated_date || '未确认' }}</strong></div></div></details>
            <section v-if="current.memory && current.status !== 'closed' && ['ai','pending_takeover'].includes(current.ownerMode)" class="context-section panel">
              <div class="section-title-row"><h2>会话记忆</h2>
                <button v-if="can('conversation:takeover')" class="text-button warning" @click="clearMemory">清除</button>
              </div>
              <div v-if="current.memory.active.status" class="detail-list">
                <div class="detail-line"><span>{{ intents[current.memory.active.intent] }}</span>
                  <b>{{ current.memory.active.status === 'completed' ? '已完成' : '待补' + current.memory.active.missing_slots.map(k => ({product_id:'型号',color_code:'色号',order_id:'订单号'})[k]).join('、') }}</b></div>
                <div v-for="(value, key) in current.memory.active.entities" :key="key" class="detail-line">
                  <span>{{ ({ product_id:'型号', color_code:'色号' })[key] }}</span><b>{{ value }}</b>
                </div>
                <div class="detail-line"><span>有效至</span><b>{{ formatDateTime(current.memory.active.expires_at) }}</b></div>
                <button class="text-button primary" @click="locateMemory(current.memory.active.source_message_id)">查看来源消息</button>
              </div>
              <span v-else class="subtle-text">{{ current.memory.reason === 'ambiguous' ? '对象不明确，需重新确认' : '暂无可沿用的查询条件' }}</span>
              <div v-if="current.memory.source_message_id" class="detail-line">
                <span>本轮沿用</span><button class="text-button primary" @click="locateMemory(current.memory.source_message_id)">{{ Object.values(current.memory.inherited).join(' / ') || intents[current.intent] }}</button>
              </div>
              <small v-if="current.memory.input_ids.length > 1">本轮合并 {{ current.memory.input_ids.length }} 条消息</small>
            </section>
            <section v-if="latestTrace?.stock" class="context-section stock-context panel"><div class="section-title-row"><h2>可用库存</h2><span class="subtle-text">按需读取</span></div><div class="stock-mini"><strong>{{ latestTrace?.stock.available_quantity }} 米</strong><span>更新时间 {{ timeLabel(latestTrace?.stock.updated_at) }}</span></div></section>
            <details v-if="latestKnowledge.length || latestTrace?.loading || latestTrace?.error" open class="context-section knowledge-context panel">
              <summary>本轮知识依据 · {{ latestKnowledge.length }}</summary>
              <p v-if="latestTrace?.loading" class="empty-note">正在读取记录…</p>
              <p v-else-if="latestTrace?.error" class="empty-note">{{ latestTrace.error }}</p>
              <p v-else-if="!latestKnowledge.length" class="empty-note">本轮没有可用的知识结果。</p>
              <div v-for="doc in latestKnowledge" :key="doc.label" class="knowledge-item-static">
                <strong>{{ doc.label }}</strong><span>{{ doc.visibility === 'internal' ? '仅客服可见' : doc.adopted ? '草稿采用' : '查询结果' }}</span>
              </div>
            </details>
          </aside>
        </section>
      </div>

      <div v-else class="page-content module-page">

        <template v-if="activeView === 'overview'">
          <section class="metrics-grid">
            <article class="metric-card"><div class="metric-top">待审核回复</div><div class="metric-value">{{ reviewQueue.length }}</div><div class="metric-foot">不含待客服处理的会话</div></article>
            <article class="metric-card"><div class="metric-top"><span>待客服处理</span></div><div class="metric-value">{{ pendingConversations.length }}</div><div class="metric-foot">点击待办可进入对应会话</div></article>
            <article class="metric-card"><div class="metric-top"><span>30 分钟内 SLA 到期</span></div><div class="metric-value">{{ ticketAnalytics?.due_soon_count || 0 }}</div><div class="metric-foot">按批次时钟计算</div></article>
            <article class="metric-card"><div class="metric-top"><span>已逾期未解决</span></div><div class="metric-value">{{ ticketAnalytics?.overdue_count || 0 }}</div><div class="metric-foot">不含已解决或已关闭工单</div></article>
          </section>
          <section class="panel module-card">
            <div class="panel-header"><div><h2>待处理会话</h2><span class="subtle-text">等待人工处理或审核回复的会话</span></div></div>
            <div v-if="pendingConversations.length || reviewQueue.length" class="module-list">
              <button v-for="item in [...pendingConversations, ...reviewQueue]" :key="item.id" class="module-row" @click="openQueueItem(item)">
                <span class="scenario-pill">{{ item.company }}</span><span>{{ item.preview }}</span><span class="status-chip warning">{{ item.replyDraft ? '待审核回复' : conversationQueueStatus(item) }}</span>
              </button>
            </div><p v-else class="empty-note">当前没有待客服处理会话。</p>
          </section>
          <section class="panel module-card">
            <div class="panel-header"><div><h2>临近或已超时工单</h2><span class="subtle-text">截至 {{ formatDate(template.clock_now) }} · 演示时钟</span></div></div>
            <div v-if="openSlaTickets.length" class="module-list">
              <button v-for="ticket in openSlaTickets" :key="ticket.ticket_id || ticket.id" class="module-row" @click="openSlaTicket(ticket)">
                <span class="scenario-pill">{{ ticket.ticket_id || ticket.id }}</span><span>{{ ticket.title }} · {{ ticketStatus(ticket.status) }}</span>
                <span class="status-chip" :class="Date.parse(ticket.sla_due_at) < Date.parse(template.clock_now) ? 'warning' : 'info'">{{ slaText(ticket, template.clock_now) }} · {{ formatDate(ticket.sla_due_at) }}</span>
              </button>
            </div><p v-else class="empty-note">暂无临近或已超时的正式工单。</p>
          </section>






        </template>
        <template v-else-if="activeView === 'tickets'">
          <details ref="noticePanel" v-if="notices.length" class="panel module-card">
            <summary>工单提醒 · {{ unreadNotices }} 条未读</summary>
            <p class="subtle-text">确认只记录本人已查看，工单状态和 SLA 保持不变。</p>
            <div v-for="notice in notices" :key="notice.id" class="module-row">
              <button class="text-button primary" @click="focusTicket(notice.ticket_id)">{{ notice.title || notice.ticket_id }}</button>
              <span>{{ formatDate(notice.at) }} · {{ { sla_due: '已到期', sla_warning: '距到期 30 分钟', ticket_note: '新增处理记录' }[notice.kind] }}</span>
              <span v-if="notice.acknowledged" class="subtle-text">已查看</span>
              <button v-else class="button button-secondary" :disabled="pendingNotices.has(notice.id)" @click="acknowledgeNotice(notice)">{{ pendingNotices.has(notice.id) ? '确认中…' : '确认已查看' }}</button>
            </div>
          </details><section class="panel module-card"><div class="panel-header"><div><h2>工单列表</h2><span class="subtle-text">{{ isAgent || isManager ? '正式工单只在客服确认后创建' : '只显示分派给本人的工单' }} · {{ visibleTickets.length }} 条</span></div><button class="button button-primary" v-if="isAgent && current && current.customerId && current.status !== 'closed' && current.ticketDraft?.status !== 'confirmed'" @click="pane = 'chat'; activeView = 'inbox'; openTicketDraft()">{{ current.ticketDraft ? '编辑草稿' : '新建工单' }} · {{ current.company }}</button></div><div class="view-tabs" aria-label="工单状态">
              <button v-for="state in ticketStates" :key="state" :aria-pressed="ticketStatusFilter === state" @click="ticketStatusFilter = state">{{ state === 'all' ? '全部' : ticketStatus(state) }}</button>
            </div>
            <div class="list-filters"><input v-model="ticketSearch" class="module-search" type="search" aria-label="搜索工单" placeholder="搜索工单号、标题、客户或负责人" />
            <select v-model="extraTickets.priority" aria-label="工单优先级"><option value="">全部优先级</option><option v-for="(name,key) in priorities" :key="key" :value="key">{{ name }}</option></select>
            <button class="button button-secondary" :aria-expanded="moreFilters" @click="moreFilters = !moreFilters">{{ moreFilters ? '收起筛选' : '更多筛选' }}{{ extraTickets.owner || extraTickets.intent || extraTickets.from || extraTickets.to ? ' · 已选' : '' }}</button>
            <button class="text-button" @click="focusTicket('')">重置</button>
          </div>
          <div v-show="moreFilters" class="list-filters">
            <select v-model="extraTickets.intent" aria-label="工单问题类型"><option value="">全部问题</option><option value="unclassified">未分类</option><option v-for="(name,key) in intents" :key="key" :value="key">{{ name }}</option></select>
            <select v-model="extraTickets.owner" aria-label="工单负责人"><option value="">全部负责人</option><option value="unassigned">未分派</option><option v-for="id in ticketOwners" :key="id" :value="id">{{ ticketAssignee(id) }}</option></select>
            <label>截止日期从 <input type="date" v-model="extraTickets.from" /></label>
            <label>至 <input type="date" v-model="extraTickets.to" /></label>

          </div><div class="ticket-table ticket-table-wide"><div class="ticket-row ticket-head"><span>工单</span><span>客户</span><span>负责人</span><span>状态</span><span :title="'批次时钟 ' + formatDate(template.clock_now)">SLA 截止</span><span>操作</span></div><div v-for="ticket in visibleTickets" :key="ticket.id" class="ticket-row"><span><button class="text-button primary ticket-link" :title="ticket.title" :disabled="ticketDetailBusy" @click="showTicketDetails(ticket)">{{ ticket.title || ticket.id }}</button>
              <small>{{ ticket.id }} · {{ priorities[ticket.priority] || ticket.priority }} · {{ intents[ticket.intent] || '未分类' }}</small>
              <small>{{ ticket.source_type === 'created' ? '会话建单' : '历史工单' }}</small><button v-if="['resolved','closed'].includes(ticket.status)" class="text-button primary" @click="openCandidate(ticket)">存入知识库</button></span><span>{{ template.customers.find((item) => item.id === ticket.customer_id)?.name || ticket.customer_id }}</span><span>{{ ticketAssignee(ticket.assigned_to || ticket.assignee_id) }}</span><span><span class="status-chip" :class="ticket.status === 'closed' || ticket.status === 'resolved' ? 'success' : 'warning'">{{ ticketStatus(ticket.status) }}</span></span><span :class="{ 'sla-late': !['closed','resolved'].includes(ticket.status) && Date.parse(ticket.sla_due_at) < Date.parse(template.clock_now) }">{{ formatDate(ticket.sla_due_at) || '—' }}<small class="sla-remaining">{{ slaText(ticket, template.clock_now) }}</small></span><span><button v-if="!isAgent && !isManager && ticket.status === 'assigned'" class="text-button primary" @click="processTicket(ticket, 'accept')">接受工单</button><button v-else-if="isAgent && ticket.status === 'in_progress'" class="text-button primary" @click="processTicket(ticket, 'request_confirmation')">请客户确认</button><button v-else-if="isAgent && ticket.status === 'awaiting_customer'" class="text-button primary" @click="processTicket(ticket, 'customer_confirm')">客户确认</button><button v-if="isAgent && ticket.status === 'awaiting_customer'" class="text-button warning" @click="processTicket(ticket, 'customer_object')">客户异议</button><button v-else-if="!isManager && ticket.status === 'in_progress'" class="text-button primary" @click="processTicket(ticket, 'resolve')">标记解决</button><button v-else-if="isAgent && ticket.status === 'resolved'" class="text-button primary" @click="processTicket(ticket, 'close')">关闭工单</button><button v-else-if="ticket.status === 'pending' && isAgent" class="text-button primary" @click="openAssign(ticket)">分派</button><span v-else class="subtle-text">—</span></span></div><div v-if="visibleTickets.length === 0" class="empty-note">没有匹配的工单，请更换搜索词或状态筛选。</div></div>
          <dialog v-if="focusedTicket" ref="ticketDrawer" class="ticket-detail ticket-drawer" aria-label="工单详情" @cancel="focusedTicket = null" @click.self="focusedTicket = null"><div><div class="panel-header"><div><h2>{{ focusedTicket.title || focusedTicket.ticket_id }}</h2><span class="subtle-text">{{ focusedTicket.ticket_id || focusedTicket.id }} · {{ ticketStatus(focusedTicket.status) }} · {{ priorities[focusedTicket.priority] }}优先级</span></div><button class="icon-action" @click="focusedTicket = null">关闭详情</button></div><p>{{ focusedTicket.description || '没有补充描述。' }}</p><div class="ticket-detail-meta"><span>客户原话 {{ focusedTicket.customer_text || '未记录' }}</span><span>关联订单 {{ focusedTicket.order_id || '无' }}</span><span>SLA 截止 {{ formatDate(focusedTicket.sla_due_at) }} {{ slaText(focusedTicket, template.clock_now) }}</span></div><form v-if="isAgent" class="ticket-priority-form" @submit.prevent="saveTicketPriority"><label>人工调整优先级<select v-model="ticketPriorityEdit"><option value="low">低</option><option value="normal">普通</option><option value="high">高</option><option value="urgent">紧急</option></select></label><button class="button button-secondary" :disabled="focusedTicket.priority === ticketPriorityEdit">保存优先级</button><small>已有 SLA 截止时间保持不变，变更写入工单事件。</small></form><h3>处理记录</h3><ol class="ticket-timeline"><li v-for="event in focusedTicket.events || []" :key="event.event_id"><strong>{{ eventLabels[event.event_type] || event.event_type }}</strong><span>{{ formatDate(event.created_at) }} · {{ roles[event.actor_role] || event.actor_role }}</span><p v-if="event.note">{{ event.note }}</p></li></ol><p v-if="!focusedTicket.events?.length" class="empty-note">暂无工单事件。</p><h3>内部附件</h3><ul class="ticket-attachments"><li v-for="attachment in focusedTicket.attachments || []" :key="attachment.attachment_id"><a :href="attachment.download_url">{{ attachment.filename }}</a><small>{{ Math.max(1, Math.ceil(attachment.size_bytes / 1024)) }} KB · {{ formatDate(attachment.created_at) }}</small></li></ul><p v-if="!focusedTicket.attachments?.length" class="empty-note">暂无附件。</p><label v-if="can('ticket:process') && focusedTicket.status !== 'closed'" class="ticket-attachment-upload">上传内部附件（单个不超过 10 MB）<input type="file" accept=".pdf,.png,.jpg,.jpeg,.webp,.docx,.xlsx,.csv,.txt" :disabled="ticketAttachmentBusy" @change="uploadTicketAttachment" /></label><form v-if="can('ticket:process') && focusedTicket.status !== 'closed'" class="ticket-note-form drawer-actions" @submit.prevent="saveTicketNote"><textarea v-model="ticketNote" rows="3" maxlength="5000" placeholder="补充内部处理记录"></textarea><button class="button button-primary" :disabled="ticketNoteBusy || !ticketNote.trim()">{{ ticketNoteBusy ? '保存中…' : '保存处理记录' }}</button></form>
              <div v-if="showToast" role="status" class="drawer-status">{{ toastText }}</div>
            </div></dialog></section></template>
        <template v-else-if="activeView === 'knowledge'">
          <KnowledgeEditor v-if="knowledgeEditor" :batch-id="me.batch_id" :clock="template.clock_now"
            v-bind="knowledgeEditor" @saved="knowledgeSaved" @close="knowledgeEditor = null" />
          <KnowledgeBulk v-if="singleDelete && knowledgeDetail" :documents="[knowledgeDetail]" :batch-id="me.batch_id"
            fixed="delete" @close="singleDelete = false" @saved="bulkSaved" />
          <KnowledgeDocumentDetail v-if="knowledgeDetail" @delete="singleDelete = true" :key="knowledgeDetail.document_id + knowledgeDetail.row_version"
            :document="knowledgeDetail" :editable="can('knowledge:publish')" @close="closeKnowledgeDetail"
            @edit="doc => knowledgeEditor = { mode: 'edit', source: doc }" />
          <section v-else-if="route.query.document" class="panel module-card">
            <p>文档不存在或当前账号无权查看。</p><button class="text-button" @click="closeKnowledgeDetail">返回列表</button>
          </section>
          <template v-else>
          <nav v-if="can('conversation:read')" class="kb-tabs" aria-label="知识库导航">
            <button :aria-pressed="!trialOpen" @click="trialOpen = false; trashOpen = false">文档管理 <small>{{ filteringKnowledge ? knowledgeFiles.length + ' / ' : '' }}{{ catalog.length }} 篇</small></button>
            <button :aria-pressed="trialOpen" @click="trialOpen = true; trashOpen = false; clearSelection()">命中测试</button>
          </nav>
          <KnowledgeSearch v-if="can('conversation:read') && backendReady && trialOpen" :batch-id="me.batch_id"
            :conversations="conversations" :documents="template.knowledge" />
          <KnowledgeTrash v-if="trashOpen && can('knowledge:publish')" :batch-id="me.batch_id"
            @close="trashOpen = false" @saved="bulkSaved" />
          <section v-show="!trialOpen && !trashOpen" class="panel module-card kb-library">
            <header class="kb-actions kb-doc-actions">
              <h2 v-if="!can('conversation:read')">文档管理 · {{ catalog.length }} 篇</h2>
              <template v-if="can('knowledge:publish')">
                <button class="text-button" @click="clearSelection(); trashOpen = true">回收站</button>
                <button class="button button-secondary" @click="knowledgeEditor = { mode: 'create' }">新建知识</button>
                <button class="button button-primary" :aria-expanded="uploadOpen" @click="uploadOpen = !uploadOpen">{{ uploadOpen ? '收起上传' : '上传文件' }}</button>
              </template>
            </header>
            <KnowledgeImport v-if="can('knowledge:publish')" v-show="uploadOpen" :batch-id="me.batch_id" @saved="importedFiles" />
            <KnowledgeJobs v-if="can('knowledge:publish')" :key="jobRefresh" @refresh="reloadKnowledge().catch(e => toast(e.message))" />
            <div class="knowledge-list-tools">
              <input v-model="knowledgeSearch" class="module-search" type="search" aria-label="搜索知识" placeholder="搜索文档、正文、标签或创建者" />
              <select v-model="statusFilter" aria-label="索引状态"><option value="">全部索引状态</option>
                <option v-for="(label, key) in indexLabels" :key="key" :value="key">{{ label }}</option></select>
              <select v-model="scopeFilter" aria-label="可见范围"><option value="">全部可见范围</option><option value="public">对客可见</option><option value="internal">仅内部</option></select>
              <select v-model="modelFilter" aria-label="适用型号"><option value="">全部型号</option><option v-for="model in models" :key="model">{{ model }}</option></select>
              <button class="text-button" @click="knowledgeSearch = statusFilter = scopeFilter = modelFilter = ''">重置</button>
            </div>
            <div v-if="can('knowledge:publish') && selectedDocs.length" class="kb-selection">
              <strong aria-live="polite">已选 {{ selectedDocs.length }} 篇</strong>
              <button class="text-button" @click="clearSelection">取消选择</button>
              <button class="button button-primary" @click="bulkOpen = true">批量设置</button>
              <KnowledgeBulk v-if="bulkOpen" :documents="selectedDocs" :batch-id="me.batch_id"
                @close="bulkOpen = false" @saved="bulkSaved" />
            </div>
            <div class="knowledge-table-wrap">
              <table class="knowledge-table">
                <thead><tr><th v-if="can('knowledge:publish')" class="kb-check">
                  <input type="checkbox" aria-label="全选本页" title="全选本页" :disabled="!pageIds.length"
                    :checked="pageChosen > 0 && pageChosen === pageIds.length"
                    :indeterminate="pageChosen > 0 && pageChosen < pageIds.length" @change="toggleKnowledgePage($event.target.checked)" />
                </th><th>文档名称</th><th>标签</th><th>状态</th><th>适用范围</th><th>分段</th><th>索引状态</th><th>更新时间</th></tr></thead>
                <tbody><tr v-for="doc in knowledgePageItems" :key="doc.document_id" tabindex="0" @click="openKnowledgeDetail(doc)" @keydown.enter.self="openKnowledgeDetail(doc)" @keydown.space.self.prevent="openKnowledgeDetail(doc)">
                  <td v-if="can('knowledge:publish')" class="kb-check" @click.stop>
                    <input v-model="chosenDocs" type="checkbox" :value="doc.document_id" :aria-label="'选择 ' + doc.title" />
                  </td>
                  <td class="kb-name"><button class="knowledge-file-link" @click.stop="openKnowledgeDetail(doc)">{{ doc.title }}</button><small>{{ documentSource(doc) }}</small></td>
                  <td><span v-for="tag in businessTags(doc)" :key="tag" class="knowledge-tag">{{ tag }}</span><span v-if="!businessTags(doc).length" class="subtle-text">—</span></td>
              <td><span class="status-chip" :class="doc.status === 'published' ? 'success' : 'info'">{{ doc.status === 'published' ? '已启用' : doc.status === 'disabled' ? '已停用' : ['queued','running'].includes(doc.index_state) ? '索引中' : '未启用' }}</span><small>{{ doc.visibility === 'internal' ? '仅内部' : '对客可见' }}</small></td>
                  <td>{{ doc.product_id || '通用' }}<small>{{ doc.color_code || '不限色号' }}</small></td>
                  <td>{{ doc.chunk_count ?? '—' }} 段</td>
                  <td><span class="status-chip" :class="doc.index_state === 'ready' ? 'success' : ['failed','partial'].includes(doc.index_state) ? 'warning' : 'info'">{{ ({ ready: '成功', queued: '排队中', running: '处理中', partial: '部分失败', failed: '失败', pending: '待建立' })[doc.index_state] || '待建立' }}</span></td>
                  <td :title="formatDateTime(doc.updated_at)">{{ formatDateTime(doc.updated_at).slice(0, 16) }}</td>
                </tr></tbody>
              </table>
              <p v-if="backendReady && !knowledgeFiles.length" class="empty-note">没有匹配的文档。</p>
            </div>
            <footer class="knowledge-pagination">
              <span>共 {{ knowledgeFiles.length }} 条</span>
              <select v-model.number="knowledgePageSize" aria-label="每页条数"><option v-for="n in [10,20,50]" :key="n" :value="n">{{ n }} 条/页</option></select>
              <button :disabled="knowledgePage <= 1" @click="knowledgePage--">上一页</button>
              <span>第 {{ knowledgePage }} / {{ knowledgePageCount }} 页</span>
              <button :disabled="knowledgePage >= knowledgePageCount" @click="knowledgePage++">下一页</button>
            </footer>
          </section>
          </template>
        </template>
        <template v-else-if="activeView === 'customers'">
          <section v-if="!focusedCustomer" class="panel module-card">
            <div class="panel-header"><h2>客户列表 · {{ customerRows.length }}</h2>
              <input v-model="customerSearch" class="module-search" type="search" aria-label="搜索客户" placeholder="搜索客户名称或编号" />
            </div>
            <div class="customer-directory">
              <div class="directory-row directory-head"><span>客户名称</span><span>等级</span><span>最近联系</span><span>会话</span><span>工单</span><span>操作</span></div>
              <div class="directory-row" v-for="row in customerRows" :key="row.id">
                <span><strong>{{ row.name }}</strong><small>{{ row.id }}</small></span>
                <span>{{ tierNames[row.tier] || row.tier }}</span>
                <button v-if="row.latest" class="text-button primary" @click="openQueueItem(row.latest)">{{ formatDate(row.latest.time) }} · 查看会话</button><span v-else>—</span>
                <span>{{ row.count }}</span><span>{{ row.tickets }}</span>
                <button class="button button-secondary" @click="openCustomerProfile(row.id)">客户 360</button>
              </div>
              <p v-if="!customerRows.length" class="empty-note">没有匹配的客户。</p>
            </div>
          </section>
          <section v-else class="panel module-card customer-profile"><div class="panel-header"><div><h2>{{ focusedCustomer.name }} · 客户 360</h2><span class="subtle-text">{{ focusedCustomer.id }} · {{ tierNames[focusedCustomer.tier] || focusedCustomer.tier }}</span></div><button class="icon-action" @click="focusedCustomerId = ''; customerProfile = null">返回列表</button></div>
            <div class="view-tabs" aria-label="客户资料分类">
              <button v-for="tab in customerTabs" :key="tab" :aria-pressed="customerTab === tab" @click="customerTab = tab">{{ tab }}</button>
            </div>
            <div v-show="customerTab === '概览'">
              <div class="customer-insights"><article><span>授权会话</span><strong>{{ customerProfile?.service_summary?.conversation_count ?? 0 }}</strong></article><article><span>重复咨询</span><strong>{{ customerProfile?.service_summary?.repeat_consultation_count ?? 0 }}</strong></article><article><span>关联订单</span><strong>{{ customerProfile?.service_summary?.order_count ?? 0 }}</strong></article><article><span>订单数量合计</span><strong>{{ customerProfile?.service_summary?.order_quantity_m ?? 0 }} 米</strong></article><article><span>未解决工单</span><strong>{{ customerProfile?.service_summary?.open_ticket_count ?? 0 }}</strong></article><article><span>逾期工单</span><strong>{{ customerProfile?.service_summary?.overdue_ticket_count ?? 0 }}</strong></article></div><section class="customer-issue-summary"><h3>客户问题分布</h3><span v-for="item in customerProfile?.service_summary?.issue_counts || []" :key="item.intent">{{ intents[item.intent] || item.intent }} · {{ item.count }}</span><span v-if="!customerProfile?.service_summary?.issue_counts?.length" class="subtle-text">当前授权会话没有 AI 意图记录。</span></section><section class="customer-feedback"><div><h3>客户满意度</h3><strong>{{ customerProfile?.service_summary?.satisfaction_average == null ? '—' : `${customerProfile.service_summary.satisfaction_average} / 5` }}</strong><small>{{ customerProfile?.service_summary?.satisfaction_count || 0 }} 条已登记反馈</small></div><form v-if="isAgent" @submit.prevent="saveCustomerFeedback"><select v-model="customerFeedbackConversationId" aria-label="选择已结束会话"><option value="">选择已结束会话</option><option v-for="conversation in feedbackEligibleConversations" :key="conversation.conversation_id" :value="conversation.conversation_id">{{ conversation.conversation_id }} · {{ formatDate(conversation.last_message_at) }}</option></select><select v-model.number="customerFeedbackRating" aria-label="客户满意度评分"><option :value="5">5 · 很满意</option><option :value="4">4 · 满意</option><option :value="3">3 · 一般</option><option :value="2">2 · 不满意</option><option :value="1">1 · 很不满意</option></select><textarea v-model="customerFeedbackQuote" rows="2" maxlength="1000" placeholder="记录客户明确表达的评价原话"></textarea><button class="button button-secondary" :disabled="customerFeedbackBusy || !customerFeedbackConversationId || customerFeedbackQuote.trim().length < 3">{{ customerFeedbackBusy ? '保存中…' : '保存客户评价' }}</button></form><ol class="ticket-timeline"><li v-for="item in customerProfile?.feedbacks || []" :key="item.conversation_id"><strong>{{ item.rating }} / 5 · {{ item.conversation_id }}</strong><span>{{ formatDate(item.updated_at) }}</span><p>{{ item.customer_quote }}</p></li></ol></section><p class="module-disclaimer">只统计客服记录的客户明确反馈。订单未记录成交金额，风险评分也尚无核准规则，因此不显示估算值。</p></div>
            <div class="customer-profile-grid profile-content">
              <section v-show="customerTab === '标签与跟进'"><h3>服务标签</h3><input v-model="customerTagsInput" class="module-search" aria-label="客户服务标签" placeholder="逗号分隔，例如重点客户、关注交期" /><button v-if="can('ticket:process')" class="button button-secondary" :disabled="customerProfileBusy" @click="saveCustomerProfile()">保存标签</button><p v-for="tag in customerProfile?.service_tags || []" :key="tag"><span class="status-chip info">{{ tag }}</span></p><h3>跟进记录</h3><ol class="ticket-timeline"><li v-for="item in customerProfile?.followups || []" :key="item.followup_id"><strong>{{ roles[item.actor_role] || item.actor_role }}</strong><span>{{ formatDate(item.created_at) }}</span><p>{{ item.content }}</p></li></ol><form v-if="can('ticket:process')" class="ticket-note-form" @submit.prevent="saveCustomerProfile(customerFollowupInput)"><textarea v-model="customerFollowupInput" rows="3" maxlength="2000" placeholder="记录本次客户跟进"></textarea><button class="button button-primary" :disabled="customerProfileBusy || !customerFollowupInput.trim()">保存跟进</button></form></section>
              <section v-show="customerTab === '概览'"><h3>联系人</h3><p v-for="contact in customerContacts" :key="contact.contact_id || contact.id">{{ contact.display_name }} · {{ contact.contact_id || contact.id }}</p><p v-if="!customerContacts.length" class="empty-note">当前授权会话中没有联系人记录。</p></section>
              <section v-show="customerTab === '订单'"><h3>关联订单</h3><p v-for="order in customerOrders" :key="order.order_id || order.id">{{ order.order_id || order.id }} · {{ order.product_name || order.product_id }} · {{ order.color_code }} · {{ order.stage }}</p><p v-if="!customerOrders.length" class="empty-note">暂无关联订单。</p></section>
              <section v-show="customerTab === '工单'"><h3>服务工单</h3><button v-for="ticket in customerTickets" :key="ticket.ticket_id || ticket.id" class="customer-link" @click="focusTicket(ticket.ticket_id || ticket.id)">{{ ticket.ticket_id || ticket.id }} · {{ ticket.title || allTickets.find(t => t.id === ticket.ticket_id)?.title || '未命名工单' }} · {{ ticketStatus(ticket.status) }}</button><p v-if="!customerTickets.length" class="empty-note">暂无关联工单。</p></section>
              <section v-show="customerTab === '会话'"><h3>历史会话</h3><button v-for="conversation in customerConversations" :key="conversation.conversation_id || conversation.id" class="customer-link" @click="openReferencedConversation(conversation.conversation_id || conversation.id)"><span>{{ conversation.preview || conversations.find(c => c.id === conversation.conversation_id)?.preview || conversation.conversation_id || conversation.id }}</span><small>{{ states[conversation.status] || conversation.status }} · {{ formatDate(conversation.last_message_at || conversation.time) }}</small></button><p v-if="!customerConversations.length" class="empty-note">暂无授权会话。</p></section></div></section></template>
        <template v-else-if="activeView === 'analytics'">
          <div class="view-tabs report-tabs" aria-label="分析分类">
            <button v-for="name in reports" :key="name" :aria-pressed="report === name" @click="report = name">{{ name }}</button>
          </div>

          <div class="report-group" v-show="report === '综合概览'">

          <section class="panel module-card analytics-scope"><strong>统计范围</strong><span>当前批次累计</span><span v-if="backendOverview?.window">已处理 {{ backendOverview.metrics?.ai_processed_conversation_count || 0 }} 个会话</span><span>自动回复和人工接管分别统计，同一会话可能同时计入。</span></section><section class="metrics-grid"><article class="metric-card"><div class="metric-top"><span>会话量</span></div><div class="metric-value">{{ backendOverview?.metrics?.conversation_count ?? conversations.length }}</div><div class="metric-foot">有客户消息的会话数</div></article><article class="metric-card"><div class="metric-top"><span>自动回复率</span></div><div class="metric-value">{{ sampleRate(backendOverview?.metrics?.auto_reply_rate, backendOverview?.metrics?.ai_processed_conversation_count) }}</div><div class="metric-foot">{{ backendOverview?.metrics?.auto_reply_conversation_count ?? 0 }} / {{ backendOverview?.metrics?.ai_processed_conversation_count ?? 0 }} 个已处理会话</div></article><article class="metric-card"><div class="metric-top"><span>人工接管率</span></div><div class="metric-value">{{ sampleRate(backendOverview?.metrics?.human_takeover_rate, backendOverview?.metrics?.ai_processed_conversation_count) }}</div><div class="metric-foot">{{ backendOverview?.metrics?.human_takeover_conversation_count ?? 0 }} / {{ backendOverview?.metrics?.ai_processed_conversation_count ?? 0 }} 个已处理会话</div></article><article class="metric-card"><div class="metric-top"><span>正式工单</span></div><div class="metric-value">{{ backendOverview?.metrics?.tickets_created ?? newTickets.length }}</div><div class="metric-foot">客服确认创建的工单</div></article></section>
</div>
          <div class="report-group" v-show="report === '会话分析'">
<section class="panel module-card"><div class="panel-header"><div><h2>会话响应与问题分布</h2><span class="subtle-text">按首条客户消息统计 · 当前授权范围</span></div></div><div class="ticket-analytics-grid"><article><span>未响应会话</span><strong>{{ conversationAnalytics?.unresponded_conversation_count || 0 }}</strong></article><article><span>平均首响</span><strong>{{ serviceTime(conversationAnalytics?.average_first_response_seconds) }}</strong></article><article><span>重复咨询会话</span><strong>{{ conversationAnalytics?.repeated_consultation_count || 0 }}</strong></article><article><span>客户满意度</span><strong>{{ conversationAnalytics?.satisfaction_average == null ? '—' : `${conversationAnalytics.satisfaction_average} / 5` }}</strong><small>{{ conversationAnalytics?.satisfaction_count || 0 }} 条明确评价</small></article><article><span>平均解决时间</span>
          <strong>{{ conversationAnalytics?.average_resolution_seconds == null ? '—' : serviceTime(conversationAnalytics.average_resolution_seconds) }}</strong>
          <small>首条消息至会话结束 · 仅含有结束记录的会话</small>
        </article></div>
        <ServiceCharts :stats="conversationAnalytics" @drill="drillAnalytics" />
        </section>
          </div>

          <div class="report-group" v-show="report === '综合概览'">
        <section class="panel module-card"><div class="panel-header"><div><h2>近 7 日趋势</h2><span class="subtle-text">按北京时间自然日统计</span></div><select v-model="analyticsTrendMetric" aria-label="趋势指标" @change="loadAnalyticsTrend"><option value="conversations">客户会话</option><option value="runs">AI 处理次数</option><option value="tickets">正式工单</option></select><button class="button button-secondary" @click="compareAnalyticsPeriods">比较上一周期</button></div><div class="trend-bars"><button v-for="point in analyticsTrend?.items || []" :key="point.date" class="trend-day" :disabled="analyticsTrendMetric === 'runs'"
          @click="drillAnalytics({kind:analyticsTrendMetric, from:point.date, to:point.date})"><div class="trend-bar-value">{{ point.value }}</div><div class="trend-bar-track"><div class="trend-bar-fill" :style="{ height: `${Math.max(point.value ? 8 : 0, point.value / trendMax * 100)}%` }"></div></div><small>{{ point.date.slice(5) }}</small></button></div><div v-if="analyticsComparison" class="analytics-comparison"><strong>对比上一周期</strong><span v-for="(change, key) in analyticsComparison.changes" :key="key">{{ { conversation_count: '会话', ai_processed_conversation_count: 'AI 处理', auto_reply_conversation_count: '自动回复', human_takeover_conversation_count: '人工接管', tickets_created: '工单', estimated_cost_cny: '成本估算' }[key] }} {{ change.difference > 0 ? '+' : '' }}{{ typeof change.difference === 'number' ? change.difference.toFixed(key === 'estimated_cost_cny' ? 4 : 0) : change.difference }}</span></div></section></div>
          <div class="report-group" v-show="report === '工单分析'">
<section class="panel module-card"><div class="panel-header"><div><h2>工单与 SLA</h2><span class="subtle-text">当前授权范围 · 截止时间以批次时钟为准</span></div></div><div class="ticket-analytics-grid"><button class="button button-secondary" @click="drillAnalytics({ kind: 'tickets', sla: 'soon' })">30 分钟内到期 · {{ ticketAnalytics?.due_soon_count || 0 }}</button>
          <button class="button button-secondary" @click="drillAnalytics({ kind: 'tickets', sla: 'overdue' })">已逾期未解决 · {{ ticketAnalytics?.overdue_count || 0 }}</button>
          <button class="button button-secondary" @click="drillAnalytics({ kind: 'tickets', sla: 'due' })">
            按时解决率 · {{ ticketAnalytics?.due_count ? Math.round(ticketAnalytics.on_time_resolution_rate * 100) + '%（' + ticketAnalytics.on_time_resolved_count + '/' + ticketAnalytics.due_count + '）' : '暂无到期工单' }}
          </button>
          <article><span>平均解决时间</span><strong>{{ ticketAnalytics?.average_resolution_seconds == null ? '—' : serviceTime(ticketAnalytics.average_resolution_seconds) }}</strong></article>
        </div>
        <ServiceCharts :tickets="ticketAnalytics" :status-name="ticketStatus" :owner-name="ticketAssignee" @drill="drillAnalytics" />
        </section>
          </div>
        <section v-show="['综合概览', '会话分析', '工单分析'].includes(report)" ref="drillPanel"  class="panel module-card"><div class="panel-header"><div><h2>会话与工单明细</h2><span class="subtle-text">按客户、渠道、状态和问题类型筛选，结果遵循当前角色的资源范围。</span></div></div><form class="analytics-drilldown-filters" @submit.prevent="loadAnalyticsDrilldown(1)"><select v-model="analyticsDrilldownFilters.kind" @change="resetDrilldown" aria-label="明细类型"><option value="conversations">会话</option><option value="tickets">正式工单</option></select><input v-model="analyticsDrilldownFilters.from" type="date" aria-label="开始日期" /><input v-model="analyticsDrilldownFilters.to" type="date" aria-label="结束日期" /><select v-model="analyticsDrilldownFilters.channel" aria-label="渠道"><option value="">全部渠道</option><option value="web">网页</option><option value="wecom">企业微信</option></select><select v-model="analyticsDrilldownFilters.customer_tier" aria-label="客户等级"><option value="">全部客户等级</option><option value="key">重点</option><option value="standard">标准</option><option value="new">新客户</option></select><input v-model="analyticsDrilldownFilters.status" aria-label="状态筛选" placeholder="状态值，可留空" /><input v-model="analyticsDrilldownFilters.intent" aria-label="问题类型筛选" placeholder="问题类型，可留空" /><select v-if="analyticsDrilldownFilters.kind === 'tickets'" v-model="analyticsDrilldownFilters.sla" aria-label="SLA 筛选"><option value="">全部 SLA</option><option value="due">已到期</option><option value="soon">30 分钟内到期</option><option value="overdue">已逾期未解决</option></select><input v-model="analyticsDrilldownFilters.assignee" aria-label="负责人筛选" placeholder="负责人编号或 unassigned" />
          <select v-if="analyticsDrilldownFilters.kind === 'tickets'" v-model="analyticsDrilldownFilters.date_basis" aria-label="工单日期口径">
            <option value="created">按创建日期</option><option value="closed">按关闭日期</option>
          </select>
          <template v-else>
            <select v-model="analyticsDrilldownFilters.hour" aria-label="入站小时">
              <option value="">全部小时</option><option v-for="h in 24" :key="h" :value="String(h-1)">{{ h-1 }} 时</option>
            </select>
            <select v-model="analyticsDrilldownFilters.response_bucket" aria-label="首响区间">
              <option value="">全部首响</option><option value="under_1m">不足 1 分钟</option><option value="1_5m">1 至不足 5 分钟</option>
              <option value="5_15m">5 至不足 15 分钟</option><option value="over_15m">15 分钟及以上</option><option value="unresponded">未响应</option>
            </select>
          </template>
          <button type="button" class="button button-secondary" @click="resetDrilldown">清空条件</button>
          <button class="button button-primary">查询明细</button></form><div v-if="analyticsDrilldown" class="analytics-drilldown-list"><p>共 {{ analyticsDrilldown.total }} 条 · 第 {{ analyticsDrilldown.page }} 页</p><button v-for="item in analyticsDrilldown.items" :key="item.id" class="customer-link"
            @click="analyticsDrilldown.kind === 'tickets' ? focusTicket(item.id) : openReferencedConversation(item.id)">
            <span>{{ item.id }} · {{ customerLabel(item.customer_name) || '访客' }} · {{ item.channel === 'web' ? '网页' : '企业微信' }} · {{ states[item.status] || ticketStatus(item.status) }} · {{ ticketAssignee(item.assignee_id) }}</span>
            <small v-if="analyticsDrilldown.kind === 'tickets'">{{ item.title }} · {{ intents[item.intent] || '未分类' }} · 来源 {{ item.conversation_id }} · 截止 {{ formatDate(item.sla_due_at) }}</small>
            <small v-else>{{ formatDate(item.first_message_at) }} · 首次意图 {{ intents[item.intent] || '未分类' }} · 首响 {{ item.first_response_seconds == null ? '未响应' : serviceTime(item.first_response_seconds) }}
              · 解决 {{ item.resolution_seconds == null ? '—' : serviceTime(item.resolution_seconds) }} · {{ item.has_ticket ? '已转工单' : '无关联工单' }} · 满意度 {{ item.satisfaction ?? '—' }}</small>
          </button><div class="analytics-drilldown-pages"><button class="button button-secondary" :disabled="analyticsDrilldown.page <= 1" @click="loadAnalyticsDrilldown(analyticsDrilldown.page - 1)">上一页</button><button class="button button-secondary" :disabled="analyticsDrilldown.page * analyticsDrilldown.page_size >= analyticsDrilldown.total" @click="loadAnalyticsDrilldown(analyticsDrilldown.page + 1)">下一页</button></div></div></section>

          <div class="report-group" v-show="report === 'AI 分析'">
          <AIDaily v-if="isManager && can('cost:read')" :costs="rollingBudget" :config="backendAIConfig" />
          <IssueAnalysis :key="simulatedNow" :review="aiEffectiveness" @open="openReferencedConversation" />
          <section class="panel module-card"><div class="panel-header"><div><h2>AI 回复建议效果</h2><span class="subtle-text">只统计客服完成审核的建议。未完成审核的建议不计入分母。</span></div></div><div class="ticket-analytics-grid"><article><span>原样采用并发送</span><strong>{{ aiEffectiveness?.direct_adoption_rate == null ? '—' : `${Math.round(aiEffectiveness.direct_adoption_rate * 100)}%` }}</strong><small>{{ aiEffectiveness?.directly_adopted_count || 0 }} / {{ aiEffectiveness?.completed_review_count || 0 }}</small></article><article><span>修改后发送</span><strong>{{ aiEffectiveness?.modified_send_rate == null ? '—' : `${Math.round(aiEffectiveness.modified_send_rate * 100)}%` }}</strong><small>{{ aiEffectiveness?.modified_and_sent_count || 0 }} 条</small></article><article><span>拒绝建议</span><strong>{{ aiEffectiveness?.rejection_rate == null ? '—' : `${Math.round(aiEffectiveness.rejection_rate * 100)}%` }}</strong><small>{{ aiEffectiveness?.rejected_count || 0 }} 条</small></article><article><span>待审核</span><strong>{{ aiEffectiveness?.pending_review_count || 0 }}</strong></article></div></section></div>
          <div class="report-group" v-show="report === '知识分析'">
<section class="panel module-card"><div class="panel-header"><div><h2>知识检索效果</h2><span class="subtle-text">仅统计实际记录到检索结果的查询，缺少历史明细的记录单列为未知。</span></div></div><div class="ticket-analytics-grid"><article><span>知识查询</span><strong>{{ knowledgeEffectiveness?.query_count || 0 }}</strong></article><article><span>公开知识命中率</span><strong>{{ knowledgeEffectiveness?.hit_rate == null ? '—' : `${Math.round(knowledgeEffectiveness.hit_rate * 100)}%` }}</strong><small>{{ knowledgeEffectiveness?.hit_count || 0 }} / {{ knowledgeEffectiveness?.measured_query_count || 0 }}</small></article><article><span>无命中</span><strong>{{ knowledgeEffectiveness?.miss_count || 0 }}</strong></article><article><span>检索降级</span><strong>{{ knowledgeEffectiveness?.degraded_query_count || 0 }}</strong></article><article><span>结果未知</span><strong>{{ knowledgeEffectiveness?.unknown_query_count || 0 }}</strong></article><article><span>内部参考命中</span><strong>{{ knowledgeEffectiveness?.staff_query_count ? knowledgeEffectiveness.staff_hit_count + ' / ' + knowledgeEffectiveness.staff_query_count : '暂无样本' }}</strong></article>
<article><span>审核回复沿用草稿引用</span><strong>{{ knowledgeEffectiveness?.draft_citation_adoption_rate == null ? '暂无样本' : Math.round(knowledgeEffectiveness.draft_citation_adoption_rate * 100) + '%' }}</strong><small>{{ knowledgeEffectiveness?.draft_citation_adoption_count }} / {{ knowledgeEffectiveness?.draft_citation_send_count }} 条已发送的含引用草稿</small></article>
<article v-for="item in knowledgeEffectiveness?.by_intent || []" :key="item.intent"><span>{{ intents[item.intent] || item.intent }} 命中率</span><strong>{{ item.hit_rate == null ? '—' : Math.round(item.hit_rate * 100) + '%' }}</strong></article></div>
<details v-if="knowledgeEffectiveness"><summary>版本使用与检索耗时</summary>
<p class="subtle-text">仅统计成功发送的消息。同条消息引用同一版本多段时计一次。</p>
<div class="ticket-analytics-grid">
<article v-for="v in knowledgeEffectiveness.version_usage" :key="v.version_id"><span>{{ v.version_id }}</span><strong>{{ v.message_count }} 条</strong></article>
<article v-for="(t, mode) in knowledgeEffectiveness.search_latency" :key="mode"><span>{{ mode }} · {{ t.count }} 次</span><small>P50 / P95 · {{ t.p50_ms }} / {{ t.p95_ms }} ms</small></article>
<article><span>向量检索降级率</span><strong>{{ knowledgeEffectiveness.vector_degraded_rate == null ? '暂无样本' : Math.round(knowledgeEffectiveness.vector_degraded_rate * 100) + '%' }}</strong></article>
<article v-if="knowledgeEffectiveness.rerank"><span>重排回退率 · 跳过 {{ knowledgeEffectiveness.rerank.skipped }} 次</span><strong>{{ knowledgeEffectiveness.rerank.fallback_rate == null ? '暂无样本' : Math.round(knowledgeEffectiveness.rerank.fallback_rate * 100) + '%' }}</strong><small v-if="knowledgeEffectiveness.rerank.count">P50 / P95 · {{ knowledgeEffectiveness.rerank.p50_ms }} / {{ knowledgeEffectiveness.rerank.p95_ms }} ms</small></article>
</div></details></section></div>
          <div class="report-group" v-show="report === '客户分析'">
<section class="panel module-card"><div class="panel-header"><div><h2>客户服务分析</h2><span class="subtle-text">仅显示当前授权范围内有服务记录的客户。订单数量按米统计，未提供成交金额。</span></div><select v-model="customerAnalyticsTier" aria-label="客户等级筛选" @change="loadCustomerAnalytics"><option value="">全部客户等级</option><option value="key">重点客户</option><option value="standard">标准客户</option><option value="new">新客户</option></select></div><div class="customer-analytics-list"><button v-for="item in customerAnalytics?.items || []" :key="item.customer_id" class="customer-link" @click="openCustomerProfile(item.customer_id)"><span>{{ customerLabel(item.name) }} · {{ item.customer_id }} · {{ tierNames[item.tier] || item.tier }}</span><small>会话 {{ item.conversation_count }} · 工单逾期 {{ item.overdue_ticket_count }} · 满意度 {{ item.satisfaction_average == null ? '—' : `${item.satisfaction_average}/5` }}（{{ item.satisfaction_count }}）· 最近服务 {{ formatDate(item.last_service_at) }}</small></button><p v-if="!customerAnalytics?.items?.length" class="empty-note">当前筛选没有客户服务记录。</p></div></section></div></template>
        <EvalCenter v-else-if="activeView === 'evaluations'" :key="me.batch_id" @source="openReferencedConversation" />
        <AISettings v-else-if="activeView === 'ai'" :config="backendAIConfig" :batch-id="me.batch_id"
          @refresh="refreshBackendState" @notice="toast" />
        <UserAdmin v-else-if="activeView === 'users' && me.system_access" />
        <section v-else-if="activeView === 'settings'" class="panel module-card">
          <h2>渠道与权限</h2>
          <p>网页、企业微信 · {{ me.scope }}</p>
          <p>批次时钟 {{ formatDate(template.clock_now || template.initial_time) }}（北京时间） · 策略 v{{ policy.version }}</p>
          <form v-if="can('config:write')" class="modal-body" @submit.prevent="updateWorkspace({high_hours: policy.high_hours, normal_hours: policy.normal_hours})">
            <h2>新工单 SLA</h2>
            <label>高优先级及紧急（小时）<input v-model.number="policy.high_hours" type="number" min="1" max="720" required /></label>
            <label>普通及低优先级（小时）<input v-model.number="policy.normal_hours" type="number" min="1" max="720" required /></label>
            <button class="button button-primary" :disabled="workspaceBusy">保存时限</button>
          </form>
          <form v-if="can('config:write')" class="modal-body" @submit.prevent="updateWorkspace({advance_minutes: advanceMinutes})">
            <label>推进时间（分钟）<input v-model.number="advanceMinutes" type="number" min="1" max="43200" required /></label>
            <small>本批次时间只能向前推进，库存、知识有效期和工单提醒会同步更新。</small>
            <button class="button button-secondary" :disabled="workspaceBusy">推进批次时钟</button>
          </form>
          <form v-if="can('config:write')" class="modal-body" @submit.prevent="updateWorkspace({receipt_mode: policy.receipt_mode})">
            <h2>渠道回执</h2>
            <label>渠道回执<select v-model="policy.receipt_mode"><option value="success">成功</option><option value="unknown">未知，待核对</option><option value="failed">失败</option></select></label>
            <button class="text-button primary" type="button" @click="activeView = 'ai'">前往 AI 配置管理回复策略</button>
            <button class="button button-secondary" :disabled="workspaceBusy">保存渠道回执</button>
          </form>
          <div v-if="can('cost:read')" class="modal-body">
            <h2>批次管理</h2>
            <small>当前批次 {{ me.batch_id }} · 开启新批次后，本工作区所有成员刷新即可进入新批次。历史费用保留，运营指标独立统计。</small>
            <div class="heading-actions">
              <button class="button button-secondary" @click="showDemoHistory">历史批次费用</button>
              <button v-if="can('batch:restart')" class="button button-secondary" :disabled="workspaceBusy" @click="restartDemo">开启新批次</button>
            </div>
            <small v-if="previousDemos?.length === 0">暂无历史批次</small>
            <small v-for="item in previousDemos" :key="item.batch_id">{{ formatDate(item.created_at) }} · {{ item.batch_id }} · 已估算 ¥{{ item.estimated_cost_cny }}<template v-if="Number(item.legacy_estimated_cost_usd)"> · 旧版费用 USD {{ item.legacy_estimated_cost_usd }}</template></small>
          </div>
          <div class="panel-header"><h2>个人信息</h2><span class="status-chip info">{{ me.demo ? '快捷登录' : '密码登录' }}</span></div>
          <div class="settings-grid">
            <div><small>用户名</small><strong>{{ me.username }}</strong></div>
            <div><small>业务身份</small><strong>{{ me.display_name }} · {{ me.user_id }}</strong></div>
            <div><small>权限范围</small><strong>{{ me.scope }}{{ me.system_access ? ' · 系统管理' : '' }}</strong></div>
            <div><small>登录有效期至</small><strong>{{ formatDate(me.expires_at) }}</strong></div>
          </div>
          <div class="heading-actions">
            <button v-if="!me.demo" class="button button-secondary" @click="modal = 'password'">修改密码</button>
            <button class="button button-secondary" @click="signOut">退出登录</button>
          </div>
        </section>
      </div>
    </main>
    <nav class="mobile-links" aria-label="常用功能" v-if="activeView !== 'inbox' || pane === 'queue'">
      <button v-for="link in mobileLinks" :key="link.id" :aria-current="activeView === link.id ? 'page' : undefined" @click="navigate(link.id)">
        <component :is="link.icon" :size="18" />{{ mobileNames[link.id] }}
      </button>
      <button @click="navigationOpen = true"><Menu :size="18" />更多</button>
    </nav>
    <div v-if="modal" class="modal-backdrop open" @click.self="modal = ''">
      <form v-if="modal === 'password'" class="modal auth-form" @submit.prevent="changePassword">
        <header class="modal-header"><h2>修改密码</h2><button type="button" class="icon-button" @click="modal = ''">×</button></header>
        <div class="modal-body">
          <label>当前密码<input v-model="passwords.current_password" type="password" autocomplete="current-password" required /></label>
          <label>新密码<input v-model="passwords.new_password" type="password" minlength="12" maxlength="128" placeholder="12 至 128 个字符" autocomplete="new-password" required /></label>
          <p>修改成功后，所有设备均需重新登录。</p>
          <p v-if="passwordError" class="form-error" role="alert">{{ passwordError }}</p>
        </div>
        <footer class="modal-footer"><button class="button button-primary">确认修改</button></footer>
      </form>
      <section v-else-if="modal === 'send'" class="modal" role="dialog" aria-modal="true"><header class="modal-header"><div><span class="eyebrow">SEND CONFIRMATION</span><h2>确认发送这条回复</h2></div><button class="icon-button" @click="modal = ''">×</button></header><div class="modal-body"><p class="confirm-copy">确认后将回复保存到当前会话。</p><blockquote>{{ modalText }}</blockquote>
            <div v-if="warnings.length" class="draft-alert" role="alert">
              <strong>发送前需核实</strong>
              <p v-for="warning in warnings" :key="warning">{{ warning }}</p>
              <label><input v-model="checkedWarnings" type="checkbox" /> 已逐项核实表述和依据</label>
            </div>
          <ReplyCitations :key="sendActionId" :batch-id="me.batch_id" :item="current" :manual="manualReply"
            :unchanged="current.draftVersion === 1 && current.replyDraft === modalText"
            v-model="selectedCitations" @ready="citationsReady = $event" /><p class="module-disclaimer">请确认内容没有未经核实的质量结论、交期承诺或赔付承诺。</p></div><footer class="modal-footer"><button class="button button-secondary" @click="modal = ''">返回修改</button><button class="button button-primary" @click="confirmSend" :disabled="!citationsReady || sendingReply || (warnings.length && !checkedWarnings)">确认发送</button></footer></section>
      <section v-else-if="modal === 'candidate'" class="modal" role="dialog" aria-modal="true">
        <header class="modal-header"><h2>保存工单经验</h2></header>
        <div class="modal-body"><label>解决方案<textarea v-model="candidate.solution" rows="5" maxlength="3000" placeholder="概括排查步骤和处理结论，移除客户信息和订单号"></textarea></label>
          <label><input type="checkbox" v-model="candidate.checked">我已核对并脱敏，保存后仅供内部使用</label></div>
        <footer class="modal-footer"><button class="button" @click="modal = ''">取消</button>
          <button class="button button-primary" :disabled="candidate.busy || !candidate.checked || candidate.solution.trim().length < 4" @click="saveCandidate">保存经验</button></footer>
      </section>
      <section v-else-if="modal === 'ticket'" class="modal" role="dialog" aria-modal="true"><header class="modal-header"><div><span class="eyebrow">TICKET DRAFT</span><h2>{{ ticketForm.draftId ? `编辑工单草稿 v${ticketForm.baseVersion}` : '保存工单草稿' }}</h2></div><button class="icon-button" @click="modal = ''">×</button></header><div class="modal-body"><label>关联订单
          <select v-model="ticketForm.orderId" aria-label="关联订单">
            <option value="">不关联订单</option>
            <option v-for="o in ticketOrders" :key="o.id" :value="o.id">{{ o.id }} · {{ o.product_id }} · {{ o.color_code }}</option>
          </select>
        </label>
        <p v-if="!ticketForm.draftId && ticketForm.orderId && ticketForm.orderId === relatedOrder?.id" class="order-source">
          {{ suggestedOrder.previous ? '来自前文，请核对' : '来自本轮消息' }} · {{ suggestedOrder.text }}
        </p>
        <label>工单标题<input v-model="ticketForm.title" /></label><label>问题描述<textarea v-model="ticketForm.note" rows="4"></textarea></label><label>建议优先级<select v-model="ticketForm.priority"><option value="normal">普通</option><option value="high">高</option><option value="urgent">紧急</option></select></label><p class="module-disclaimer">保存后仍是草稿。下一步需要客服单独确认创建，之后再单独分派。</p></div><footer class="modal-footer"><button class="button button-secondary" @click="modal = ''">取消</button><button class="button button-primary" @click="saveTicketDraft">保存草稿</button></footer></section>
      <section v-else-if="modal === 'assign'" class="modal" role="dialog" aria-modal="true"><header class="modal-header"><div><span class="eyebrow">ASSIGN TICKET</span><h2>单独分派工单</h2></div><button class="icon-button" @click="modal = ''">×</button></header><div class="modal-body"><p>工单 {{ modalText }} 已由客服确认创建。请选择协作负责人。</p><label>负责人<select v-model="assignTo"><option v-for="user in template.users" :key="user.id" :value="user.id">{{ roles[user.role] }} · {{ user.display_name }}</option></select></label></div><footer class="modal-footer"><button class="button button-secondary" @click="modal = ''">取消</button><button class="button button-primary" @click="confirmAssign">确认分派</button></footer></section>
      <section v-else-if="modal === 'trace'" class="modal trace-modal" role="dialog" aria-modal="true" aria-labelledby="trace-title" @keydown.esc="modal = ''">
        <header class="modal-header">
          <div><span class="eyebrow">{{ current.scenarioId }} · {{ rounds.length }} 轮 AI 处理</span><h2 id="trace-title">处理轨迹 Trace</h2></div>
          <button class="icon-button" aria-label="关闭处理轨迹" @click="modal = ''">×</button>
        </header>
        <div class="modal-body">
          <label v-if="rounds.length > 1">选择客户消息
            <select :value="selectedTraceId" @change="selectRound($event.target.value)">
              <option v-for="(msg, index) in rounds" :key="msg.trace.trace_id" :value="msg.trace.trace_id">
                {{ index + 1 }} · {{ timeLabel(msg.time) }} · {{ msg.text.slice(0, 54) }}
              </option>
            </select>
          </label>
          <TracePanel v-if="selectedRound" :key="selectedTraceId" :trace="selectedRound.trace" :question="selectedRound.text" @reload="loadRunTrace(selectedRound.trace, true)" />
          <p v-else class="empty-note">暂无 AI 执行记录。</p>
          <details v-if="current.localActions.length" class="trace-actions">
            <summary>本页会话操作 · {{ current.localActions.length }} 条</summary>
            <p v-for="(action, i) in current.localActions" :key="i">{{ traceNodeLabel(action.node) }} · {{ action.detail }}</p>
          </details>
        </div>
        <footer class="modal-footer"><button class="button button-secondary" @click="modal = ''">关闭</button></footer>
      </section>
    </div>
    <div v-if="showToast && !ticketDrawer" class="toast show"><span>✓</span><span>{{ toastText }}</span></div>
  </div>
</template>

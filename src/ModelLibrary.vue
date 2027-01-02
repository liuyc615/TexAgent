<script setup>
import { computed, onMounted, ref } from 'vue'
import { CircleCheck, CircleX, LoaderCircle, TriangleAlert, Bot, Database, ListOrdered, Ellipsis, Search, Plus, X, RefreshCw } from '@lucide/vue'
import { request, submit } from './session.js'
import { formatDateTime } from './dateTime.js'
import { amount } from './aiPolicy.js'

const props = defineProps({ config: Object, issues: Array })
const emit = defineEmits(['refresh','items','notice','probe'])
const url = '/ai/models'
const providers = {deepseek:'DeepSeek', bailian:'阿里百炼', openai:'OpenAI 兼容', local:'本地模型', ollama:'Ollama'}
const types = {chat:'大语言模型', embedding:'向量模型', reranker:'重排序模型'}
const icons = {chat:Bot, embedding:Database, reranker:ListOrdered}
const supported = {deepseek:['chat'], bailian:['chat'], openai:['chat','embedding'], local:['embedding','reranker'], ollama:['chat','embedding']}
const groups = {全部模型:Object.keys(providers), 公有模型:['deepseek','bailian','openai'], 私有模型:['local','ollama']}
const data = ref({items:[], folders:{}, endpoints:{}})
const group = ref('全部模型'), query = ref(''), menu = ref(''), error = ref(''), busy = ref('')
const dialog = ref(), edit = ref(null), fields = ref({}), feedback = ref({}), formError = ref('')
const replacingKey = ref(false)
const storedKey = computed(() => edit.value?.endpoint===fields.value.endpoint && edit.value?.masked_key)
const prices = {cached_price:'缓存命中单价（选填）',input_price:'输入单价（元 / 百万 Token）',output_price:'输出单价（元 / 百万 Token）',message_budget:'单条预算（元）',rolling_budget:'30 天滚动预算（元）'}
const matching = keys => data.value.items.filter(p => keys.includes(p.provider))
const shown = computed(() => matching(groups[group.value] || [group.value]).filter(p =>
  [p.name,p.model,providers[p.provider],types[p.kind]].join(' ').toLowerCase().includes(query.value.trim().toLowerCase())))
const available = computed(() => Object.keys(providers).filter(k => k==='local' || data.value.endpoints[k]?.length))
const cloud = p => groups.公有模型.includes(p.provider)
async function load() {
  try {
    data.value = await request(url)
    emit('items', data.value.items)
    error.value = ''
  } catch(e) { error.value = e.message }
}
onMounted(load)
function choose(provider, source) {
  fields.value = {provider,kind:source?.kind || supported[provider][0],name:source?.name || (provider==='bailian' ? '阿里百炼 · Qwen Plus' : ''),
    model:source?.model || (provider==='deepseek' ? 'deepseek-flash' : provider==='bailian' ? 'qwen-plus' : ''),
    endpoint:source?.endpoint || data.value.endpoints[provider]?.[0] || '',
    description:source?.description || '',key:''}
  for (const k in prices) fields.value[k] = source?.[k] ?? null
}
function open(p, duplicate=false) {
  menu.value = ''
  formError.value = ''
  replacingKey.value = false
  edit.value = duplicate ? null : p
  fields.value = {}
  if (p) choose(p.provider,p)
  if (duplicate) fields.value.name += ' 副本'
  dialog.value.showModal()
}
function warning(p) {
  if (p.kind==='embedding' && cloud(p)) return '将把已发布知识、后续导入内容及检索文本发送到 '+p.endpoint+' 进行向量化并按请求收费。重建失败保留原配置，已发请求仍可能计费。确认继续？'
  return p.kind==='embedding' ? '将重建已发布知识的向量索引，待发布的向量草稿需重新准备。失败会保留原配置。' :
    p.kind==='chat' ? '新请求将使用此配置，客户消息及知识依据可能发送到 '+p.endpoint+' 并产生费用。' : '将立即用于已开启的重排序。'
}
async function act(action,p) {
  if (busy.value) return
  menu.value = ''
  const payload = {action,id:p?.id || '',revision:data.value.revision}
  let prompt = ''
  if (action==='save') {
    payload.profile = {...fields.value}
    for (const k in prices) if (payload.profile[k]==='') payload.profile[k] = null
    if(p?.default) prompt = '修改默认模型？' + warning(fields.value)
  }
  if (action==='test' && (cloud(p) || p.kind==='chat')) prompt = '将使用固定问候测试连接，费用计入全局预算。继续？'
  if (action==='default') prompt = '将「'+p.name+'」设为默认'+types[p.kind]+'？' + warning(p)
  if (action==='toggle' && p.default && p.enabled) prompt = '确认停用默认模型？' + ({chat:'新消息将使用 Mock 规则。',embedding:'向量检索将不可用，请同步切换到全文检索。',reranker:'新请求将跳过重排序。'})[p.kind]
  if (action==='delete') prompt = '删除模型「'+p.name+'」？此操作无法撤销。'
  if (prompt && !window.confirm(prompt)) return
  payload.confirm = !!prompt
  if (action==='test') feedback.value[p.id] = {state:'pending', title:'正在测试连接…'}
  busy.value = action
  formError.value = error.value = ''
  try {
    const result = await submit(url,payload)
    if (action==='test') {
      const call = result.calls?.[0]
      const failed = result.verified===false || !!call?.error_code
      const warning = result.matched===false
      const details = call ? [
        call.error_code, call.duration_ms+' ms',
        call.usage_known ? (call.input_tokens+call.output_tokens)+' Token' : null,
        call.estimated_cost_cny!=null ? amount(call.estimated_cost_cny) : null,
      ].filter(Boolean).join(' · ') : result.elapsed_ms+' ms'
      const title = failed ? '连接失败' : warning ? '已连接，排序未达预期' : '连接成功'
      feedback.value[p.id] = {state:failed?'failed':warning?'warning':'success', title, details}
      if (!failed && !warning) emit('notice',p.name+' · 连接成功')
      if (call && p.default) emit('probe',call)
    } else {
      if (dialog.value.open) dialog.value.close()
      if (action==='save') { group.value='全部模型'; query.value='' }
      feedback.value = {}
      emit('probe',null)
      emit('notice', result.indexed!=null ? '已重建 '+result.indexed+' 篇知识的索引' : '模型配置已更新')
      await load()
    }
    emit('refresh')
  } catch(e) {
    if(action==='save') formError.value=e.message
    else if(action==='test') {
      feedback.value[p.id] = {state:'failed',title:'测试未通过',details:e.message}
      if (p.default && p.kind==='chat') emit('probe',{error_code:'TEST_FAILED'})
    }
    else emit('notice',e.message)
    if(e.status===409 && action!=='save') await load()
    if(e.status===409 && action==='save' && e.message.includes('模型已变更')) {
      dialog.value.close()
      await load()
      error.value = '模型已变更，已刷新列表，请重新编辑'
    }
  } finally { busy.value='' }
}
async function switchModel(event) {
  const p = data.value.items.find(x => x.id===event.target.value)
  if(!p) return
  event.target.value = data.value.items.find(x => x.kind===p.kind && x.default)?.id || ''
  await act('default',p)
}
defineExpose({switchModel})
</script>

<template>
<div class="library panel" @click="menu=''" @keydown.esc="menu=''">
  <aside>
    <template v-for="(keys,label) in groups" :key="label">
      <button type="button" :aria-pressed="group===label" @click="group=label">{{ label }} <span>{{ matching(keys).length }}</span></button>
      <template v-if="label!=='全部模型'">
        <button v-for="key in keys.filter(k=>matching([k]).length)" :key="key" type="button" class="sub" :aria-pressed="group===key" @click="group=key">{{ providers[key] }} <span>{{ matching([key]).length }}</span></button>
      </template>
    </template>
  </aside>
  <div class="main">
    <div class="tools">
      <label><Search :size="16"/><input type="search" v-model="query" aria-label="搜索模型" placeholder="搜索名称、类型或基础模型" @keydown.enter.prevent></label>
      <button type="button" title="刷新模型" class="icon" @click="load();emit('refresh')"><RefreshCw :size="16"/></button>
      <button type="button" class="button button-primary" :disabled="!!busy" @click="open()"><Plus :size="16"/> 添加模型</button>
    </div>
    <p v-if="error || (busy && busy!=='test')" role="status">{{ error || '正在更新模型，请稍候…' }}</p>
    <div class="cards">
      <article v-for="p in shown" :key="p.id">
        <header>
          <i :class="p.kind"><component :is="icons[p.kind]" :size="21"/></i>
          <div><strong>{{ p.name }}</strong><small>{{ types[p.kind] }}{{ p.name===providers[p.provider]?'':' · '+providers[p.provider] }}</small></div>
          <button type="button" class="icon" :aria-label="p.name+' 更多操作'" :aria-expanded="menu===p.id" :disabled="!!busy" @click.stop="menu=menu===p.id?'':p.id" @focusout="!$event.relatedTarget?.closest('.actions') && (menu='')"><Ellipsis :size="19"/></button>
          <div v-if="menu===p.id" class="actions" @focusout="!$event.currentTarget.contains($event.relatedTarget) && (menu='')">
            <button type="button" @click="open(p)">编辑</button>
            <button type="button" @click="act('test',p)">测试连接</button>
            <button type="button" v-if="!p.default && p.enabled" @click="act('default',p)">设为默认</button>
            <button type="button" @click="open(p,true)">复制配置</button>
            <button type="button" v-if="!p.default || p.enabled" @click="act('toggle',p)">{{ p.enabled?'停用':'启用' }}</button>
            <button type="button" v-if="!p.default && !p.builtin" class="danger" @click="act('delete',p)">删除</button>
          </div>
        </header>
        <div v-if="feedback[p.id]" class="connection" :class="feedback[p.id].state" role="status" aria-atomic="true">
          <LoaderCircle v-if="feedback[p.id].state==='pending'" :size="19" />
          <CircleCheck v-else-if="feedback[p.id].state==='success'" :size="19" />
          <TriangleAlert v-else-if="feedback[p.id].state==='warning'" :size="19" />
          <CircleX v-else :size="19" />
          <strong>{{ feedback[p.id].title }}</strong>
          <span v-if="feedback[p.id].details">{{ feedback[p.id].details }}</span>
        </div>
        <div class="tags"><b v-if="p.default">默认</b><span :class="{off:!p.enabled || (p.default && p.kind==='chat' && issues.length)}">{{ !p.enabled?'已停用':p.default && p.kind==='chat' && issues.length?'待配置':'已启用' }}</span><small v-if="p.kind==='embedding'">512 维</small></div>
        <small v-if="p.name!==p.model">基础模型　{{ p.model }}</small>
        <div v-if="p.masked_key" class="key-preview"><span>API Key</span><code>{{ p.masked_key }}</code></div>
        <small v-if="p.description">{{ p.description }}</small>
        <button type="button" v-if="p.default && p.kind==='chat' && issues.length" class="hint" :disabled="!!busy" @click="open(p)">{{ issues.join('、') }} ›</button>
        <footer>{{ p.builtin?'服务端预置':p.creator+' · '+formatDateTime(p.created_at) }}</footer>
      </article>
    </div>
    <p v-if="!shown.length && !error">暂无匹配模型</p>
  </div>
</div>
<Teleport to="body">
  <dialog ref="dialog" class="model-dialog" @close="fields={};edit=null" @cancel="busy && $event.preventDefault()">
    <form @submit.prevent="act('save',edit)" autocomplete="off">
      <header><strong>{{ edit?'编辑模型':'添加模型' }}</strong><button class="icon" type="button" aria-label="关闭" :disabled="!!busy" @click="dialog.close()"><X :size="19"/></button></header>
      <template v-if="!fields.provider">
        <p>选择模型供应商</p>
        <button type="button" v-for="k in available" :key="k" class="provider" @click="choose(k)">{{ providers[k] }} <small>{{ supported[k].map(t=>types[t]).join(' / ') }}</small></button>
      </template>
      <template v-else>
        <div class="row"><label>供应商<input readonly :value="providers[fields.provider]"></label>
        <label>模型类型<select v-model="fields.kind" :disabled="!!edit" @change="fields.model=''"><option v-for="k in supported[fields.provider]" :key="k" :value="k">{{ types[k] }}</option></select></label></div>
        <label>模型名称<input v-model.trim="fields.name" required maxlength="60" placeholder="用于在工作台中识别模型"></label>
        <label v-if="fields.provider==='local'">模型目录（backend/models）<select required v-model="fields.model"><option value="">选择已安装的目录</option><option v-for="f in data.folders[fields.kind]" :key="f">{{ f }}</option></select></label>
        <template v-else>
          <label>基础模型<input v-model.trim="fields.model" required maxlength="100" placeholder="服务端模型 ID"></label>
          <label>API 地址<input v-model.trim="fields.endpoint" required list="model-endpoints" @change="fields.key='';replacingKey=false"><datalist id="model-endpoints"><option v-for="u in data.endpoints[fields.provider]" :key="u" :value="u"></option></datalist></label>
          <small v-if="fields.provider==='bailian'">默认地址对应北京地域，API Key 必须与地址地域一致。可直接填写百炼业务空间专属域名。模型 ID 请以百炼控制台已开通的型号为准，当前使用非思考模式。</small>
          <div v-if="storedKey && !replacingKey" class="key-preview">
            <span>API Key</span><code>{{ storedKey }}</code>
            <button type="button" class="text-button" @click="replacingKey=true">更换密钥</button>
          </div>
          <label v-else-if="cloud(fields)">API Key
            <input type="password" autocomplete="new-password" v-model="fields.key" required placeholder="请输入新的 API Key">
            <button v-if="storedKey" type="button" class="text-button" @click="fields.key='';replacingKey=false">取消更换</button>
          </label>
        </template>
        <small v-if="fields.kind==='embedding'">当前知识索引仅支持输出 512 维向量的模型。</small>
        <label>描述<textarea v-model.trim="fields.description" rows="2" maxlength="300" placeholder="选填"></textarea></label>
        <details v-if="fields.kind==='chat' || cloud(fields)" :open="!!edit?.default && !!issues.length">
          <summary>高级设置 · 计价与预算</summary>
          <div class="row"><label v-for="(label,k) in prices" :key="k" v-show="k.includes('budget') || (cloud(fields) && (fields.kind==='chat' || k==='input_price'))">{{ fields.kind==='embedding' && k==='message_budget'?'单次请求预算（元）':label }}<input type="number" :min="k.includes('budget')?0.00000001:0" step="any" v-model="fields[k]"></label></div>
          <small>测试和调用前需配齐预算，30 天滚动用量在各工作区间累计。</small>
          <small v-if="edit?.default">30 天剩余 {{ amount(config.rolling_budget_remaining_cny) }}</small>
        </details>
        <p class="danger" role="alert" v-if="formError">{{ formError }}</p>
        <footer><button type="button" class="button button-secondary" :disabled="!!busy" @click="edit?dialog.close():fields={}">{{ edit?'取消':'上一步' }}</button><button class="button button-primary" :disabled="!!busy">{{ busy?'保存中…':'保存模型' }}</button></footer>
      </template>
    </form>
  </dialog>
</Teleport>
</template>

<style scoped>
.library{display:grid;grid-template-columns:168px minmax(0,1fr);min-height:420px;overflow:visible}
aside,.main{padding:20px;min-width:0}
aside{border-right:1px solid var(--line);padding:16px 12px}
aside button,.actions button,.icon,.provider,.hint{background:none;border:none;font:inherit;cursor:pointer;color:inherit;border-radius:7px;padding:9px 12px;display:flex;align-items:center;justify-content:space-between;width:100%}
aside button{font-weight:600;margin-bottom:4px}
aside .sub{font-size:13px;padding-left:24px;font-weight:400;color:#556a6b}
aside span{font-size:12px;font-weight:400;color:#748888}
aside button[aria-pressed=true],aside button:hover,.actions button:hover,.icon:hover,.provider:hover{background:#eaf6f1;color:#116b56}
.tools,header,.tags,.model-dialog footer,.tools label,.tools .button{display:flex;align-items:center;gap:10px}
.tools{margin-bottom:21px}
.tools label{border:1px solid var(--line);padding:0 10px;border-radius:8px;color:#829390;max-width:310px;flex:1;min-width:0}
.tools input{width:100%;min-width:0;border:none;background:none;height:36px;font:inherit;color:#354843;outline:none}
.tools label:focus-within{border-color:#18836b}
.icon{width:auto;padding:6px;margin-left:auto;color:#607773}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,242px),1fr));gap:13px}
article{border:1px solid #dbe6e2;border-radius:12px;padding:15px;position:relative;display:flex;flex-direction:column;gap:10px;min-width:0;overflow-wrap:anywhere}
article:hover{border-color:#accdc1}
header i{display:grid;place-items:center;flex:none;background:#eef2ff;color:#4a67bb;width:40px;height:40px;border-radius:11px}
i.embedding{background:#e4f6ef;color:#15846c}
i.reranker{background:#fff2de;color:#b57420}
header strong{font-size:16px;display:block}
small,article footer{color:#70817e;font-size:12px;line-height:1.6}
.connection{display:grid;grid-template-columns:auto 1fr;gap:4px 7px;align-items:center;padding:10px 12px;border-radius:8px;font-size:14px;background:#edf3ff;color:#2853a0}
.connection span{grid-column:1/-1;font-size:12px;line-height:1.5;font-variant-numeric:tabular-nums}
.connection.success{color:#086442;background:#e2f7ec}
.connection.failed{color:#a32a21;background:#ffefec}
.connection.warning{color:#935310;background:#fff3dc}
@media(prefers-reduced-motion:no-preference){.connection.pending svg{animation:rotate-test 1s linear infinite}}
@keyframes rotate-test{to{transform:rotate(360deg)}}
.key-preview{display:grid;grid-template-columns:1fr auto;gap:5px;align-items:center}
.key-preview span{grid-column:1/-1;color:#597696;font-size:13px}
.key-preview code{font:14px/1.5 Consolas,monospace;color:#173855}
.key-preview button{color:#14765e}
.tags>*{font-size:12px}
.tags b{background:#e8f5ef;color:#14755c;padding:3px 7px;border-radius:5px;font-weight:500}
.tags span:before{display:inline-block;content:"";width:6px;height:6px;border-radius:50%;background:#20a47e;margin-right:6px}
.tags span.off:before{background:#a6b7b4}
article footer{margin-top:auto;padding-top:12px;border-top:1px solid #edf1f0}
.hint{color:#a75a17;padding:0;font-size:12px;text-align:left}
.actions{position:absolute;top:48px;right:14px;background:white;box-shadow:0 5px 22px #16362e22;border:1px solid #e4ebe8;border-radius:10px;z-index:3;padding:4px;width:130px}
.danger{color:#b73b2d}
.model-dialog{width:min(510px,88vw);max-height:85vh;border:0;border-radius:15px;padding:24px;color:#233d39;box-sizing:border-box}
.model-dialog::backdrop{background:#142e3055}
.model-dialog form,.model-dialog label{display:grid;gap:14px}
.model-dialog label{gap:7px;font-size:13px;min-width:0}
.model-dialog :is(input,select,textarea),.provider{border:1px solid #d6e2de;border-radius:7px;padding:10px;font:inherit;color:inherit;box-sizing:border-box;width:100%;min-width:0}
.model-dialog input:read-only{background:#f7f9f8}
.model-dialog footer{justify-content:flex-end}
.model-dialog p{margin:0}
.model-dialog summary{cursor:pointer;color:#14765e;font-size:14px}
.model-dialog details .row{margin:14px 0}
.row{display:grid;grid-template-columns:1fr 1fr;gap:12px}
@media(max-width:860px){
.library,.row{grid-template-columns:1fr}
aside{display:flex;overflow-x:auto;border:none;padding:10px}
aside button,aside .sub{white-space:nowrap;gap:6px;padding:8px}
.main{padding:12px}.tools{gap:5px}
}
</style>

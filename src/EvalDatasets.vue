<script setup>
import {ref, computed, watch} from 'vue'
import {ChevronRight, Plus, RefreshCw, Search, Upload} from '@lucide/vue'
import {request} from './session.js'
import {intents, routes} from './tracePresentation.js'
import {formatDateTime} from './dateTime.js'
import {filterCases, casePage, followups} from './evalDatasetBrowser.js'
import EvalCaseFacts from './EvalCaseFacts.vue'

const props=defineProps({datasets:Array, selected:Object, names:Object, splits:Object, root:String, busy:Boolean})
const emit=defineEmits(['select','refresh','create','publish'])
const adding=ref(false), builtin=ref('default'), fileInput=ref(null)
const term=ref(''), split=ref(''), number=ref(1), expanded=ref('')
const search=ref(''), library=ref(null), error=ref(''), retry=ref(0)
const versions=computed(()=>props.datasets.filter(d=>
  (d.name+' '+d.digest).toLowerCase().includes(search.value.trim().toLowerCase())))
const filtered=computed(()=>filterCases(library.value?.cases || [],split.value,term.value))
const page=computed(()=>casePage(filtered.value,number.value))
function clearFilters() {
  term.value=split.value=expanded.value=''
  number.value=1
}
watch([term,split],()=>{number.value=1})
watch([term,split,number],()=>{expanded.value=''})
watch(()=>props.selected?.id,()=>{clearFilters();search.value='';adding.value=false})
watch([()=>props.selected?.id,retry],async ([id],_,onCleanup)=>{
  let stale=false
  onCleanup(()=>{stale=true})
  library.value=null
  error.value=''
  expanded.value=''
  if (!id) return
  try {
    const result=await request(props.root+'/datasets/'+id)
    if (!stale) library.value=result
  } catch(e) { if (!stale) error.value=e.message }
},{immediate:true})
function importFile(event) {
  const file=event.target.files[0]
  if (file) emit('publish',file)
  event.target.value=''
}
</script>

<template>
<div class="browser">
  <header class="row">
    <h2>数据集 <small>{{ datasets.length }} 个版本</small></h2>
    <button class="plain" :disabled="busy" @click="retry++;emit('refresh')"><RefreshCw :size="14"/>刷新</button>
    <button v-if="datasets.length" class="button button-secondary" :aria-expanded="adding" @click="adding=!adding"><Plus v-if="!adding" :size="15"/>{{ adding?'收起':'添加数据集' }}</button>
  </header>
  <div v-if="adding || (!busy && !datasets.length)" class="panel row add">
    <label>内置题集 <select v-model="builtin"><option v-for="(name,key) in names" :key="key" :value="key">{{ name }}</option></select></label>
    <button class="button button-secondary" :disabled="busy" @click="emit('publish',null,builtin)">载入题集</button>
    <input ref="fileInput" hidden type="file" accept=".jsonl" @change="importFile"/>
    <button class="plain" :disabled="busy" @click="fileInput.click()"><Upload :size="15"/>导入合成 JSONL</button>
  </div>
  <p v-if="!datasets.length">{{ busy?'正在读取数据集…':'暂无数据集。可载入内置题集，或导入不超过 500 KB 的合成 JSONL。' }}</p>
  <div v-else class="layout">
    <aside class="panel shelf">
      <label class="search"><Search :size="15"/><input type="search" v-model="search" aria-label="搜索数据集" placeholder="搜索名称或版本号"/></label>
      <div class="versions">
        <button v-for="d in versions" :key="d.id" :aria-pressed="selected?.id===d.id" @click="emit('select',d.id)">
          <b>{{ d.name }}</b><span>{{ d.total }} 题 · {{ d.digest.slice(0,8) }}</span>
        </button>
        <p v-if="!versions.length">没有匹配的数据集 <button class="plain" @click="search=''">清空</button></p>
      </div>
    </aside>
    <select class="mobile" aria-label="题集版本" :value="selected?.id" @change="emit('select',$event.target.value)">
      <option v-for="d in datasets" :key="d.id" :value="d.id">{{ d.name }} · {{ d.total }} 题 · {{ d.digest.slice(0,8) }}</option>
    </select>
    <section class="panel contents" v-if="selected">
      <header class="row">
        <div class="heading"><h3>{{ selected.name }}</h3>
        <small>版本 {{ selected.digest.slice(0,8) }} · {{ formatDateTime(selected.created_at) }} · Asia/Shanghai</small></div>
        <button class="button button-primary" :disabled="busy" @click="emit('create')">新建实验<ChevronRight :size="15"/></button>
      </header>
      <div class="row filters">
        <div class="tabs" role="group" aria-label="用例分组">
          <button :aria-pressed="!split" @click="split=''">全部 {{ selected.total }}</button>
          <button v-for="(name,key) in splits" :key="key" :aria-pressed="split===key" :disabled="!selected.splits[key]" @click="split=key">{{ name }} {{ selected.splits[key] }}</button>
        </div>
        <label class="search"><Search :size="15"/><input type="search" v-model="term" aria-label="搜索用例" placeholder="题号、问题、意图或必答点"/></label>
      </div>
      <p v-if="error" role="alert">{{ error }} <button class="plain" @click="retry++">重新加载</button></p>
      <p v-else-if="!library" role="status">正在读取用例…</p>
      <p v-else-if="!filtered.length">没有匹配的用例 <button class="plain" @click="clearFilters">重置筛选</button></p>
      <template v-else>
        <div class="grid labels"><span>题号</span><span>用户问题</span><span>分组</span><span>预期意图</span><span>预期路由</span></div>
        <article v-for="c in page.rows" :key="c.id">
          <button class="grid item" :aria-expanded="expanded===c.id" @click="expanded=expanded===c.id?'':c.id">
            <span class="code">{{ c.id }}</span>
            <span class="question">{{ c.turns[0] }} <em v-if="c.turns.length>1">{{ c.turns.length }} 轮</em>
              <small v-if="c.turns.length>1">追问 · {{ followups(c) }}</small>
            </span>
            <span>{{ splits[c.split] }}</span>
            <span>{{ intents[c.expected.intent] || c.expected.intent }}</span>
            <span>{{ routes[c.expected.route] || c.expected.route }}</span>
            <ChevronRight :size="14"/>
          </button>
          <div v-if="expanded===c.id" class="facts"><EvalCaseFacts :c="c"/></div>
        </article>
        <footer class="row">
          <small aria-live="polite">共 {{ filtered.length }} 题</small>
          <button class="plain" :disabled="page.number===1" @click="number=page.number-1">上一页</button>
          <span>{{ page.number }} / {{ page.pages }}</span>
          <button class="plain" :disabled="page.number===page.pages" @click="number=page.number+1">下一页</button>
        </footer>
      </template>
    </section>
  </div>
</div>
</template>

<style scoped>
.browser{min-width:0;container-type:inline-size}
.row,.plain,.tabs,.search{display:flex;align-items:center;gap:10px}
.row{flex-wrap:wrap}
h2,h3,p{margin:0}h2,.heading,footer small{margin-right:auto}h2{font-size:18px}h3{font-size:16px}
small,.versions span,.labels{color:#63748a;font-size:12px;font-weight:400}
h2 small{margin-left:6px}
button:not(.button),input,select{font:inherit;color:inherit}
button{cursor:pointer}button:disabled{opacity:.5;cursor:default}
button:not(.button){border:0;background:transparent}
button.plain{color:#08766f;padding:6px;gap:5px}
.layout{display:grid;grid-template-columns:minmax(220px,26%) minmax(0,1fr);gap:16px;margin-top:14px;align-items:start}
.panel{margin:0;min-width:0;padding:18px}
.add{margin-top:12px}.add label{max-width:100%}
select,.search{padding:7px 10px;border:1px solid #dbe3eb;border-radius:7px;background:white;max-width:100%}
.search{gap:7px;color:#718297;min-width:0}
input[type=search]{border:0;outline:0;padding:0;color:#293e53;width:100%;min-width:0;background:none}
.search:focus-within{border-color:#0a8377}
.shelf{padding:12px}.versions{margin-top:10px;max-height:62vh;overflow:auto}
.versions>button{display:grid;text-align:left;gap:4px;width:100%;padding:12px;border-radius:8px}
.versions>button:hover,.item:hover{background:#f6f9fa}
.versions>button[aria-pressed=true]{background:#e8f6f3;color:#096c61;box-shadow:inset 3px 0 #0c8c7c}
.mobile{display:none}
.filters .search{width:224px}.question small{display:block;margin-top:3px}
.filters{margin:18px 0 14px;justify-content:space-between}
.tabs{gap:2px;padding:3px;background:#f2f5f8;border-radius:8px}
.tabs button{padding:5px 9px;border-radius:6px;white-space:nowrap}
.tabs button[aria-pressed=true]{background:white;color:#08766f;box-shadow:0 1px 4px #1837511a;font-weight:600}
.grid{display:grid;grid-template-columns:58px minmax(0,1fr) 48px 80px 72px 14px;gap:8px;align-items:center;padding:12px 10px;width:100%;text-align:left}
.labels{background:#f5f8fa;border-radius:6px;padding-block:9px}
article{border-bottom:1px solid #e8edf2}
.code{font-variant-numeric:tabular-nums;color:#536679}
.question{color:#20364b;font-weight:500}
em{font-style:normal;color:#06766c;font-size:12px;white-space:nowrap}
.item[aria-expanded=true]{color:#06766c;background:#f1faf8}
.item[aria-expanded=true] svg{transform:rotate(90deg)}
.facts{padding:4px 14px 12px}
footer{padding-top:14px}
.contents>p,.versions>p{padding:20px 4px;text-align:center}
@container(max-width:850px){
.layout{grid-template-columns:minmax(0,1fr);gap:10px}.mobile{display:block;width:100%}.shelf{display:none}
}
@container(max-width:610px){
.contents{padding:12px}.filters .search{width:100%}.tabs{width:100%;justify-content:space-between}.tabs button{padding:5px}
.labels{display:none}.grid{grid-template-columns:auto auto auto 1fr 14px;gap:4px 12px;font-size:12px;color:#63748a;padding-inline:5px}
.question{grid-column:1/5;grid-row:1;font-size:14px}.grid svg{grid-column:5;grid-row:1}
.item>.code,.item>span:not(.question){grid-row:2}
}
</style>

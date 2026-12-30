<script setup>
import { computed, ref } from 'vue'
import { ArrowUpRight, Plus } from '@lucide/vue'

import { comparable, fullSuite, preferred, versionNote } from './evalInsights.js'
const props = defineProps({page:String, runs:Array, datasets:Array, server:Object, title:Function, states:Object})
defineEmits(['open','preset','create','list','refresh'])
const mode = ref(''), text = ref(''), state = ref('')
const suite = r=>props.datasets.find(d=>d.id===r.dataset_id)
const list = computed(()=>props.runs.filter(r=>
  (!mode.value || (mode.value==='base' ? r.baseline : r.snapshot.mode===mode.value)) &&
  (!state.value || state.value===r.status) &&
  [props.title(r),suite(r)?.name,r.id].join(' ').toLowerCase().includes(text.value.toLowerCase().trim())))
const cards = computed(()=>[
  ['最近综合验收', props.runs.find(r=>r.status==='completed' && ['all','acceptance'].includes(r.scope) && r.snapshot.mode==='mock' && fullSuite(suite(r)))],
  ['最近真实模型诊断', props.runs.find(r=>r.status==='completed' && r.snapshot.mode==='live')]
])
const trend = r=>props.runs.filter(x=>x.status==='completed' && x.summary.samples && comparable(x,r)).slice(0,6).reverse()
const rate = r=>r.summary.samples ? (r.summary.sample_passed*100/r.summary.samples).toFixed(1)+'%' : '—'
const presets = [
  ['matrix','RAG 六组对比','对比关键词、向量、混合检索、改写与重排收益。'],
  ['rag','知识检索','跟随业务路由，检查候选、公开依据与引用。'],
  ['rewrite','Query Rewrite','核对查询术语覆盖、错误词污染和实体保留。'],
  ['agent','Agent 工具与计划','检查计划、工具参数、调用顺序与条件执行。'],
  ['quality','生成质量','对照参考答案和证据。选择真实模型后可启用裁判。'],
  ['memory','多轮记忆','检查上下文继承、追问与过期。'],
  ['default','综合回归','覆盖验证、回归、路由和出站安全检查。']
]
const suites = computed(()=>presets.map(([key,name,info])=>{
  const d=preferred(props.datasets,key)
  const scope=({quality:'rag',default:'all',agent:'all'})[key]||key
  const last=d && props.runs.find(r=>r.dataset_id===d.id && r.status==='completed' && r.scope===scope)
  return {key,name,info,d,last,scope}
}))
const rules = [
  ['规则评测','逐轮检查实际工具、路由和出站动作。必答点按文本匹配，语义近似可能需要复核。'],
  ['模型裁判','真实实验可独立选择裁判，评估模型原稿、事实覆盖和公开引用。裁判另计费用，不能改变安全判定。'],
  ['人工评分','打开运行记录，筛选待复核，按事实、完整性、安全、表达和下一步各评 0–2 分。安全 0 分阻断验收。'],
  ['验收标准','完整 Mock 验收要求验证组主意图和必答点至少 90%，路由、公开与内部检索命中至少 95%。回归失败、关键场景失败和安全问题独立阻断。真实模型只用于诊断。']
]
</script>
<template>
  <template v-if="page==='home'">
    <header class="bar"><h2>质量概览</h2><button @click="$emit('refresh')">刷新</button><button class="button button-primary" @click="$emit('create')"><Plus :size="15"/>新建实验</button></header>
    <div class="cards">
      <section v-for="[heading,r] in cards" :key="heading" class="panel module-card">
        <header><h2>{{ heading }}</h2><button v-if="r" @click="$emit('open',r.id)">查看报告 <ArrowUpRight :size="15"/></button></header>
        <template v-if="r">
          <p>{{ suite(r)?.name }} · {{ versionNote(r,server) }}</p>
          <p>{{ title(r) }}</p>
          <div class="numbers">
            <span>样本通过<b>{{ r.summary.sample_passed }} / {{ r.summary.samples }}</b></span>
            <span>草稿引用<b>{{ r.summary.rag ? r.summary.adopted_hits+' / '+r.summary.rag : '—' }}</b></span>
            <span>{{ r.snapshot.mode==='live'?'回退或拒绝':'未通过' }}<b>{{ r.snapshot.mode==='live'?r.summary.fallbacks:r.summary.failed }}</b></span>
          </div>
          <p v-if="trend(r).length<2">通过率 {{ rate(r) }} · 暂无同题集、同范围和同评分版本的历史对照</p>
          <template v-else>
            <p>同题集、范围与评分版本 · 最近 {{ trend(r).length }} 次通过率</p>
            <div class="trend"><button v-for="x in trend(r)" :key="x.id" :title="title(x)" @click="$emit('open',x.id)"><span :style="{width:rate(x)}"></span>{{ x.id.slice(0,8) }}　{{ rate(x) }}</button></div>
          </template>
        </template>
        <p v-else>暂无已完成记录</p>
      </section>
    </div>
  </template>
  <section v-if="page==='experiments'||page==='home'" class="panel module-card">
    <header>
      <h2>{{ page==='home'?'最近实验':'实验列表' }} · {{ page==='home'?runs.length:list.length }}</h2>
      <button v-if="page==='home'" @click="$emit('list')">查看全部 <ArrowUpRight :size="15"/></button>
      <template v-else>
        <input v-model="text" type="search" placeholder="搜索题集、实验或编号" aria-label="搜索实验"/>
        <select aria-label="实验类型" v-model="mode"><option value="">全部实验</option><option value="live">真实模型</option><option value="mock">Mock</option><option value="base">当前基线</option></select>
        <select aria-label="运行状态" v-model="state"><option value="">全部状态</option><option v-for="(name,key) in states" :key="key" :value="key">{{ name }}</option></select>
        <button @click="$emit('refresh')">刷新</button>
        <button class="button button-primary" @click="$emit('create')"><Plus :size="15"/>新建实验</button>
      </template>
    </header>
      <p v-if="!(page==='home'?runs:list).length">暂无符合条件的实验</p>
      <button v-for="r in page==='home'?runs.slice(0,5):list" :key="r.id" class="record" @click="$emit('open',r.id)">
        <span>{{ r.baseline?'★ ':'' }}{{ title(r) }}<small>{{ suite(r)?.name }} · {{ versionNote(r,server) }} · {{ r.snapshot.scorer }}</small></span>
        <span>{{ states[r.status] }} · {{ r.summary.done || 0 }}/{{ r.total }} 题</span>
        <span>{{ r.summary.samples ? '通过 '+r.summary.sample_passed+'/'+r.summary.samples : '—' }}</span>
        <ArrowUpRight :size="16"/>
      </button>
    </section>
  <div v-else-if="page==='special'" class="cards">
    <section class="panel module-card" v-for="{key,name,info,d,last,scope} in suites" :key="key">
      <header><h3>{{ name }}</h3><button @click="$emit('preset',key)">{{key==='matrix'?'查看对比':d?'配置实验':'选择题集'}} <ArrowUpRight :size="15"/></button></header>
      <p>{{ info }}</p>
      <p v-if="key==='matrix'">100 题 · 本地模型 · 6 组</p>
      <p v-else>{{ d ? d.name+' · '+(d.counts[scope]??d.total)+' 题' : '尚未载入匹配的题集' }}</p>
      <button v-if="last" class="recent" @click="$emit('open',last.id)">最近通过率 {{ rate(last) }} · {{ title(last) }}</button>
    </section>
  </div>
  <section v-else-if="page==='rules'" class="panel module-card">
    <h2>评测规则</h2>
    <article v-for="[name,info] in rules" :key="name"><h3>{{ name }}</h3><p>{{ info }}</p></article>
  </section>
</template>
<style scoped>
.bar{margin:0 0 16px}.bar h2{margin-right:auto}
input{font:inherit;padding:7px;border:1px solid #dce4ea;border-radius:6px;max-width:100%}
small{display:block;color:#687b8c;margin-top:6px}
.trend{display:grid;gap:6px;margin-top:12px}
.trend button{height:27px;position:relative;isolation:isolate;justify-content:end;font-size:12px;font-weight:600}
.trend span{position:absolute;inset:0 auto 0 0;border-radius:5px;background:#d9f1eb;z-index:-1}
.trend button:hover span{background:#bde7dd}
.recent{margin-top:12px;line-height:1.6}
.cards>section{margin:0}

.cards{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}
section{min-width:0}header,button,.numbers{display:flex;align-items:center;gap:8px}
header,.numbers{justify-content:space-between;flex-wrap:wrap}
button,select{font:inherit;cursor:pointer}
button:not(.button){background:none;color:#06766c;border:none;padding:6px 0;text-align:left}
select{border:1px solid #dce4ea;border-radius:8px;padding:6px;background:white;color:inherit;margin-left:auto}
h2,h3,p{margin:0}h3{font-size:15px}p{margin-top:8px;color:#64748b}
.numbers{padding:14px 18px;margin-top:16px;border-radius:10px;background:#f2f8f8;color:#556979}
b{display:block;font-size:22px;color:#143845;font-variant-numeric:tabular-nums}
button.record{display:grid;width:100%;grid-template-columns:minmax(0,1fr) 145px 110px 20px;border-top:1px solid #e7edf2;padding:14px 4px;color:#33485d}
.record:hover{background:#f1faf8}article,section>header{padding:12px 0}article+article{border-top:1px solid #e7edf2}
@media(max-width:900px){.cards{grid-template-columns:1fr}button.record{display:flex;flex-wrap:wrap}button.record span:first-child{width:100%}}
</style>

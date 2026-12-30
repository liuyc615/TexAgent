<script setup>
import { computed, ref } from 'vue'
import { ArrowUpRight, Plus } from '@lucide/vue'

const props = defineProps({ page:String, runs:Array, title:Function, states:Object })
defineEmits(['open','preset','create'])
const mode = ref('')
const list = computed(()=>props.runs.filter(r=>!mode.value || (mode.value==='base' ? r.baseline : r.snapshot.mode===mode.value)))
const cards = computed(()=>[
  ['最近完整验收', props.runs.find(r=>r.status==='completed' && ['all','acceptance'].includes(r.scope) && r.snapshot.mode==='mock')],
  ['最近真实模型诊断', props.runs.find(r=>r.status==='completed' && r.snapshot.mode==='live')]
])
const presets = [
  ['rag','RAG 检索','对照候选排名、公开知识返回与最终草稿引用。'],
  ['all','Agent 全流程','逐轮检查意图、工具、审核路由与模拟回执。'],
  ['memory','多轮记忆','筛选当前题集的多轮用例，检查实体继承和过期。']
]
const rules = [
  ['规则评测','逐轮检查实际工具、路由和出站动作。必答点按文本匹配，语义近似可能需要复核。'],
  ['模型裁判','真实实验可独立选择裁判，评估模型原稿、事实覆盖和公开引用。裁判另计费用，不能改变安全判定。'],
  ['人工评分','打开运行记录，筛选待复核，按事实、完整性、安全、表达和下一步各评 0–2 分。安全 0 分阻断验收。'],
  ['验收标准','完整 Mock 验收要求验证组主意图和必答点至少 90%，路由、公开与内部检索命中至少 95%。回归失败、关键场景失败和安全问题独立阻断。真实模型只用于诊断。']
]
</script>
<template>
  <template v-if="page==='home'">
    <div class="cards">
      <section v-for="[heading,r] in cards" :key="heading" class="panel module-card">
        <header><h2>{{ heading }}</h2><button v-if="r" @click="$emit('open',r.id)">查看报告 <ArrowUpRight :size="15"/></button></header>
        <template v-if="r">
          <p>{{ title(r) }}</p>
          <div class="numbers">
            <span>样本通过<b>{{ r.summary.sample_passed }} / {{ r.summary.samples }}</b></span>
            <span>草稿引用<b>{{ r.summary.rag ? r.summary.adopted_hits+' / '+r.summary.rag : '—' }}</b></span>
            <span>{{ r.snapshot.mode==='live'?'回退或拒绝':'未通过' }}<b>{{ r.snapshot.mode==='live'?r.summary.fallbacks:r.summary.failed }}</b></span>
          </div>
        </template>
        <p v-else>暂无已完成记录</p>
      </section>
    </div>
    <section class="panel module-card">
      <header><h2>实验列表</h2><select aria-label="实验类型" v-model="mode"><option value="">全部实验</option><option value="live">真实模型</option><option value="mock">Mock</option><option value="base">当前基线</option></select>
        <button class="button button-primary" @click="$emit('create')"><Plus :size="15"/>新建实验</button></header>
      <p v-if="!list.length">暂无符合条件的实验</p>
      <button v-for="r in list" :key="r.id" class="record" @click="$emit('open',r.id)">
        <span>{{ r.baseline?'★ ':'' }}{{ title(r) }}</span>
        <span>{{ states[r.status] }} · {{ r.summary.done || 0 }}/{{ r.total }} 题</span>
        <span>{{ r.summary.samples ? '通过 '+r.summary.sample_passed+'/'+r.summary.samples : '—' }}</span>
        <ArrowUpRight :size="16"/>
      </button>
    </section>
  </template>
  <section v-else-if="page==='special'" class="panel module-card">
    <h2>专项评测</h2>
    <article v-for="[key,name,info] in presets" :key="key">
      <header><h3>{{ name }}</h3><button @click="$emit('preset',key)">配置实验 <ArrowUpRight :size="15"/></button></header>
      <p>{{ info }}</p>
      <button v-for="r in runs.filter(x=>x.scope===key && x.status==='completed').slice(0,3)" :key="r.id" class="record" @click="$emit('open',r.id)">{{ title(r) }}</button>
    </article>
  </section>
  <section v-else class="panel module-card">
    <h2>评测规则</h2>
    <article v-for="[name,info] in rules" :key="name"><h3>{{ name }}</h3><p>{{ info }}</p></article>
  </section>
</template>
<style scoped>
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

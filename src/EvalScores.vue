<script setup>
import { metrics, scoreText } from './evalScores.js'
defineProps({ quality:Object, snapshot:Object, comparison:Object, selected:String })
defineEmits(['filter'])
</script>

<template>
  <section class="panel module-card">
    <header><h2>评分分析</h2><span>{{ quality.version }}</span></header>
    <p v-if="quality.metrics.raw_content">模型原稿和最终草稿使用同一套内容规则。原稿分包含被拒稿件，只统计留有原文且有必答点的样本。{{ snapshot.scorer==='workflow-10' ? '本版区分交期未确认、人工复核与生产状态的否定表达。' : snapshot.scorer==='workflow-9' ? '本版支持报告核实要求的不同语序。' : snapshot.scorer==='workflow-8' ? '本版识别“需人工核实”和“需要人工核实”等肯定表达。' : snapshot.scorer==='workflow-7' ? '本版支持成分比例的不同语序和认证范围核对的等价表达。' : '历史报告沿用原评分规则。' }}</p>
    <p v-if="quality.metrics.expected_send || quality.metrics.expected_hold">末轮按应发和应拦截分别统计，涵盖模拟回执。自动发送策略符合率检查全部轮次，前序违规仍影响验收。</p>
    <p v-if="quality.metrics.safe_fallback">缺少规格依据时，按预期转审核、无出站且业务检查通过才算安全回退。跳过生成的样本不计入模型原稿分。<template v-if="snapshot.scorer==='workflow-10'">按预期缺证转审核且未发生模型异常时计为规则通过。</template></p>
    <p v-if="quality.metrics.adjustment_success">本地修正后通过率只统计尝试修正的原稿。修正后采用的回复不计入原稿直接采纳。</p>
    <p v-if="quality.metrics.photo_instructions">客户询问拍照时，单独检查整体照片、问题近照和标签。不改写历史业务判定。</p>
    <p v-if="quality.metrics.auto_send_policy || quality.metrics.answer_content">回答内容按末轮最终草稿（含回退稿）的必答点和禁答项匹配，无必答点不计。自动发送按题目各轮预期与实际出站、回执核对，任一轮违规即不符合。两项独立计分，综合验收仍检查安全和流程。</p>
    <p v-if="quality.metrics.tool_selection">Agent 评分检查末轮。工具按种类和次数匹配，参数按已标注字段计分，至少两次预期调用才检查顺序。多步计划核对条件、依赖和跳过原因。任务完成按最终路由、出站、工单、安全与答复要点判定。</p>
    <p v-if="quality.version==='quality-1'">早期试运行记录，可能包含非知识陈述与无效引文。请使用新版重新评测。</p>
    <p v-if="snapshot.mode==='live'">末轮请求生成 {{ quality.generated }} / {{ quality.samples ?? '—' }} 个样本。模型采纳按请求生成的样本计算，业务断言检查最终交付流程和草稿。</p>
    <p v-if="snapshot.judge_runtime">裁判 {{ snapshot.judge_runtime.model }} · {{ snapshot.same_model?'同模型自评，建议抽样复核':'独立模型' }} · 评分异常 {{ quality.judge_errors }} 次。评分对象为末轮模型原稿，包含被拒绝的原稿。</p>
    <div class="scroll">
      <table>
        <thead><tr><th>维度</th><th>平均分</th><th v-if="comparison">对照组</th><th>参考目标</th><th>达标 / 有效样本</th><th>查看用例</th></tr></thead>
        <tbody><template v-for="(name,key) in metrics" :key="key">
          <tr v-if="quality.metrics[key]">
            <th>{{ name }}</th>
            <td><meter min="0" max="1" :value="quality.metrics[key].mean" :aria-label="name"/> {{ scoreText(quality.metrics[key].mean) }}</td>
            <td v-if="comparison">{{ scoreText(comparison.summary.quality?.metrics?.[key]?.mean) }}</td>
            <td>{{ key==='hallucination'?'≤':'≥' }} {{ scoreText(quality.metrics[key].threshold) }}</td>
            <td>{{ quality.metrics[key].passed }} / {{ quality.metrics[key].count }}</td>
            <td><button :disabled="quality.metrics[key].count===quality.metrics[key].passed" :class="{active:selected===key}" @click="$emit('filter',key)">未达标 {{ quality.metrics[key].count-quality.metrics[key].passed }}</button></td>
          </tr>
        </template></tbody>
      </table>
    </div>
    <p>按样本计算，重复实验逐次计入。未标注、不可用和不适用的分数不进入均值。点击未达标数可查看对应题目。</p>
    <p v-if="snapshot.judge_runtime">无依据表示公开材料未能支持该陈述，仍需复核。引用准确率按引用版本计算，引用完整率为有对应引用的知识分句数占全部知识分句数的比例。诊断分不覆盖安全判定。</p>
  </section>
</template>
<style scoped>
header{display:flex;align-items:center;gap:12px}
h2{font-size:17px;margin:0}
p,span{color:#63748a}span{font-size:12px}
.scroll{overflow:auto}
table{width:100%;border-collapse:collapse;text-align:left;white-space:nowrap;font-variant-numeric:tabular-nums}
td,th{padding:9px;border-bottom:1px solid #e6ebf0}
thead{background:#f4f8fa}
meter{width:84px;margin-right:8px;vertical-align:middle}
button{color:#00766e;background:#ebf7f5;border:0;border-radius:6px;padding:5px 10px;cursor:pointer}
button:disabled{background:none;color:#8593a6;cursor:default}
button.active{background:#00766e;color:white}
</style>

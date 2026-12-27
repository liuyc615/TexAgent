<script setup>
import { computed } from 'vue'

const props = defineProps({
  costs: { type: Object, default: null },
  config: { type: Object, default: null },
})

const money = (value) => value == null || !Number.isFinite(Number(value))
  ? '—'
  : '¥' + Number(value).toFixed(8).replace(/0+$/, '').replace(/\.$/, '')
const tokens = (value) => new Intl.NumberFormat('zh-CN').format(Number(value || 0))
const totalTokens = computed(() => Number(props.costs?.input_tokens || 0) + Number(props.costs?.output_tokens || 0))
const budgetPercent = computed(() => {
  const limit = Number(props.config?.rolling_budget_cny)
  const used = Number(props.costs?.rolling_budget_used_cny)
  if (!limit || !Number.isFinite(used)) return 0
  return Math.min(100, Math.max(0, used / limit * 100))
})
const pricingIssues = computed(() => Math.max(
  Number(props.costs?.unpriced_call_count || 0),
  Number(props.costs?.usage_unknown_call_count || 0) + Number(props.costs?.pricing_unconfigured_call_count || 0),
) + Number(props.costs?.legacy_usd_call_count || 0))
</script>

<template>
  <section class="panel cost-breakdown" aria-labelledby="cost-breakdown-title">
    <header class="cost-breakdown-header">
      <div>
        <div class="eyebrow">TOKEN USAGE &amp; COST</div>
        <h2 id="cost-breakdown-title">AI Token 使用与成本</h2>
        <p>当前演示批次累计。估算金额与全局预算分开统计。</p>
      </div>
      <span class="cost-mode" :class="config?.ai_mode === 'live' ? 'live' : 'mock'">{{ config?.ai_mode === 'live' ? 'DeepSeek Live' : 'Mock' }}</span>
    </header>

    <div class="cost-summary-grid">
      <article class="cost-summary-primary"><span>批次累计估算</span><strong>{{ money(costs?.estimated_cny) }}</strong><small>按实际用量和调用时价格快照</small></article>
      <article><span>待对账估算</span><strong>{{ money(costs?.pending_reconciliation_cny) }}</strong><small>供应商账单尚未接入</small></article>
      <article><span>模型调用</span><strong>{{ tokens(costs?.model_call_count) }} 次</strong><small>已计价 {{ tokens(costs?.priced_call_count) }} 次</small></article>
      <article><span>Token 合计</span><strong>{{ tokens(totalTokens) }}</strong><small>输入 + 输出</small></article>
    </div>

    <div class="cost-detail-grid">
      <section>
        <h3>Token 用量</h3>
        <dl class="cost-stat-list">
          <div><dt>输入 Token</dt><dd>{{ tokens(costs?.input_tokens) }}</dd></div>
          <div><dt>其中缓存输入</dt><dd>{{ tokens(costs?.cached_input_tokens) }}</dd></div>
          <div><dt>输出 Token</dt><dd>{{ tokens(costs?.output_tokens) }}</dd></div>
        </dl>
      </section>
      <section>
        <h3>分项费用估算</h3>
        <dl class="cost-stat-list">
          <div><dt>非缓存输入</dt><dd>{{ money(costs?.input_cost_cny) }}</dd></div>
          <div><dt>缓存输入</dt><dd>{{ money(costs?.cached_input_cost_cny) }}</dd></div>
          <div><dt>输出</dt><dd>{{ money(costs?.output_cost_cny) }}</dd></div>
        </dl>
      </section>
      <section class="cost-budget-section">
        <h3>滚动 30 天预算 · 跨批次共享</h3>
        <template v-if="costs?.rolling_budget_status === 'configured'">
          <div class="cost-budget-values"><span>已用 {{ money(costs.rolling_budget_used_cny) }}</span><strong>上限 {{ money(config?.rolling_budget_cny) }}</strong><span>剩余 {{ money(costs.rolling_budget_remaining_cny) }}</span></div>
          <div class="cost-budget-track" role="progressbar" aria-label="滚动 30 天预算使用比例" :aria-valuenow="Math.round(budgetPercent)" aria-valuemin="0" aria-valuemax="100"><span :style="{ width: String(budgetPercent) + '%' }"></span></div>
          <small v-if="!config?.budget_configured">累计上限已设置，但单条预算或人民币价格未完整配置，Live 调用仍关闭。</small>
          <small v-else>包含已结算费用与未完成预留，按 PostgreSQL 事务锁控制并发占用。</small>
        </template>
        <p v-else-if="costs?.rolling_budget_status === 'unconfigured'">未设置全局累计上限，当前配置会阻止新的云端模型调用。</p>
        <p v-else>预算读数暂不可用，请检查服务连接。</p>
      </section>
    </div>

    <p v-if="pricingIssues" class="cost-warning">有 {{ tokens(pricingIssues) }} 次调用的用量或价格信息不完整，不能计入完整人民币费用。历史美元调用也不会折算到人民币。</p>
    <p class="cost-method-note">估算公式为非缓存输入 Token × 输入单价，加缓存输入 Token × 缓存单价，再加输出 Token × 输出单价，除以 1,000,000。每次调用保存当时的价格快照。没有外部模型调用的 Mock 运行不产生供应商费用，真实账单金额目前不可读取。</p>
  </section>
</template>

<style src="./CostBreakdown.css"></style>

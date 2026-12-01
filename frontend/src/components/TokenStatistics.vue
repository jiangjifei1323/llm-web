<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { BarChart, LineChart } from 'echarts/charts'
import {
  GridComponent,
  LegendComponent,
  TooltipComponent,
} from 'echarts/components'
import * as echarts from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { ElMessage } from 'element-plus'

import {
  fetchAgentStatistics,
  fetchTokenStatistics,
  type AgentStatisticsResponse,
  type PeriodType,
  type StatisticsResponse,
} from '@/api/statistics'

echarts.use([
  BarChart,
  LineChart,
  GridComponent,
  LegendComponent,
  TooltipComponent,
  CanvasRenderer,
])

const loading = ref(false)
const period = ref<PeriodType>('day')
const chartData = ref<StatisticsResponse | null>(null)
const agentStats = ref<AgentStatisticsResponse | null>(null)
const chartRef = ref<HTMLElement | null>(null)

let chartInstance: echarts.ECharts | null = null
let onResize: (() => void) | null = null

const summary = computed(() => chartData.value?.summary ?? null)

function formatNumber(num: number): string {
  if (num >= 1_000_000) return (num / 1_000_000).toFixed(2) + 'M'
  if (num >= 1_000) return (num / 1_000).toFixed(1) + 'K'
  return num.toString()
}

function formatRate(rate: number): string {
  return `${(rate * 100).toFixed(1)}%`
}

async function loadData() {
  loading.value = true
  try {
    const [token, agent] = await Promise.all([
      fetchTokenStatistics(period.value),
      fetchAgentStatistics(period.value).catch(() => null),
    ])
    chartData.value = token
    agentStats.value = agent
    await nextTick()
    updateChart()
  } catch {
    ElMessage.error('加载统计数据失败')
  } finally {
    loading.value = false
  }
}

function switchPeriod(p: PeriodType) {
  if (period.value === p) return
  period.value = p
  void loadData()
}

function updateChart() {
  if (!chartRef.value) return
  if (!chartInstance) {
    chartInstance = echarts.init(chartRef.value)
  }
  if (!chartData.value) return

  const xLabels = chartData.value.data.map((d) => d.time)
  const inputTokens = chartData.value.data.map((d) => d.input_tokens)
  const outputTokens = chartData.value.data.map((d) => d.output_tokens)
  const callCounts = chartData.value.data.map((d) => d.call_count)

  chartInstance.setOption({
    color: ['#3b6fd9', '#1a7f37', '#c9891a'],
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
    },
    legend: {
      data: ['输入 Token', '输出 Token', '调用次数'],
      top: 0,
      right: 0,
      itemWidth: 12,
      itemHeight: 8,
      textStyle: { color: '#666', fontSize: 12 },
    },
    grid: {
      left: 8,
      right: 8,
      top: 40,
      bottom: 8,
      containLabel: true,
    },
    xAxis: {
      type: 'category',
      data: xLabels,
      axisLine: { lineStyle: { color: '#e5e5e5' } },
      axisTick: { show: false },
      axisLabel: {
        color: '#888',
        fontSize: 11,
        rotate: period.value === 'day' ? 0 : 45,
      },
    },
    yAxis: [
      {
        type: 'value',
        name: 'Token',
        nameTextStyle: { color: '#999', fontSize: 11, padding: [0, 0, 0, 8] },
        splitLine: { lineStyle: { color: '#f0f0f0' } },
        axisLabel: {
          color: '#888',
          fontSize: 11,
          formatter: (value: number) => formatNumber(value),
        },
      },
      {
        type: 'value',
        name: '次数',
        nameTextStyle: { color: '#999', fontSize: 11 },
        splitLine: { show: false },
        axisLabel: {
          color: '#888',
          fontSize: 11,
          formatter: (value: number) => value.toString(),
        },
      },
    ],
    series: [
      {
        name: '输入 Token',
        type: 'bar',
        stack: 'total',
        barMaxWidth: 28,
        emphasis: { focus: 'series' },
        data: inputTokens,
      },
      {
        name: '输出 Token',
        type: 'bar',
        stack: 'total',
        barMaxWidth: 28,
        emphasis: { focus: 'series' },
        data: outputTokens,
      },
      {
        name: '调用次数',
        type: 'line',
        yAxisIndex: 1,
        smooth: true,
        symbol: 'circle',
        symbolSize: 6,
        lineStyle: { width: 2 },
        data: callCounts,
      },
    ],
  })
}

watch(loading, async (v) => {
  if (!v) {
    await nextTick()
    chartInstance?.resize()
  }
})

onMounted(() => {
  onResize = () => chartInstance?.resize()
  window.addEventListener('resize', onResize)
  void loadData()
})

onUnmounted(() => {
  if (onResize) window.removeEventListener('resize', onResize)
  chartInstance?.dispose()
  chartInstance = null
})
</script>

<template>
  <div v-loading="loading" class="stats-page">
    <div class="toolbar">
      <div class="toolbar-copy">
        <h2 class="toolbar-title">用量概览</h2>
        <p class="toolbar-desc">按日 / 周 / 月查看 Token 与 Agent 任务表现</p>
      </div>
      <div class="period-tabs" role="tablist" aria-label="统计周期">
        <button
          type="button"
          role="tab"
          :aria-selected="period === 'day'"
          :class="{ active: period === 'day' }"
          @click="switchPeriod('day')"
        >
          日
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="period === 'week'"
          :class="{ active: period === 'week' }"
          @click="switchPeriod('week')"
        >
          周
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="period === 'month'"
          :class="{ active: period === 'month' }"
          @click="switchPeriod('month')"
        >
          月
        </button>
      </div>
    </div>

    <section v-if="summary" class="panel">
      <header class="panel-head">
        <h3 class="panel-title">Token 用量</h3>
      </header>
      <div class="metric-grid cols-4">
        <article class="metric accent-blue">
          <span class="metric-label">总输入 Token</span>
          <strong class="metric-value">{{ formatNumber(summary.total_input) }}</strong>
        </article>
        <article class="metric accent-green">
          <span class="metric-label">总输出 Token</span>
          <strong class="metric-value">{{ formatNumber(summary.total_output) }}</strong>
        </article>
        <article class="metric accent-ink">
          <span class="metric-label">总 Token</span>
          <strong class="metric-value">{{ formatNumber(summary.total_tokens) }}</strong>
        </article>
        <article class="metric accent-amber">
          <span class="metric-label">调用次数</span>
          <strong class="metric-value">{{ summary.total_calls }}</strong>
        </article>
      </div>
    </section>

    <section v-if="agentStats" class="panel">
      <header class="panel-head">
        <h3 class="panel-title">Agent 任务</h3>
        <p class="panel-aside">
          成功 {{ agentStats.succeeded }} · 失败 {{ agentStats.failed }} · 取消
          {{ agentStats.cancelled }} · 进行中 {{ agentStats.running_or_pending }}
        </p>
      </header>
      <div class="metric-grid cols-6">
        <article class="metric">
          <span class="metric-label">任务数</span>
          <strong class="metric-value">{{ agentStats.task_count }}</strong>
        </article>
        <article class="metric accent-ink">
          <span class="metric-label">成功率</span>
          <strong class="metric-value">{{ formatRate(agentStats.success_rate) }}</strong>
        </article>
        <article class="metric accent-blue">
          <span class="metric-label">平均步数</span>
          <strong class="metric-value">{{ agentStats.avg_steps }}</strong>
        </article>
        <article class="metric accent-green">
          <span class="metric-label">平均 Token</span>
          <strong class="metric-value">{{ formatNumber(agentStats.avg_tokens) }}</strong>
        </article>
        <article class="metric accent-amber">
          <span class="metric-label">工具调用</span>
          <strong class="metric-value">{{ agentStats.total_tool_calls }}</strong>
        </article>
        <article class="metric">
          <span class="metric-label">重规划</span>
          <strong class="metric-value">{{ agentStats.total_replans }}</strong>
        </article>
      </div>
    </section>

    <section class="panel chart-panel">
      <header class="panel-head">
        <h3 class="panel-title">Token 趋势</h3>
        <p class="panel-aside">柱状为 Token，折线为调用次数</p>
      </header>
      <div ref="chartRef" class="chart"></div>
    </section>
  </div>
</template>

<style scoped>
.stats-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-height: 280px;
}

.toolbar {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
}

.toolbar-title {
  margin: 0 0 4px;
  color: #222;
  font-size: 16px;
  font-weight: 600;
}

.toolbar-desc {
  margin: 0;
  color: #888;
  font-size: 13px;
}

.period-tabs {
  display: inline-flex;
  padding: 3px;
  border: 1px solid #e5e5e5;
  border-radius: 10px;
  background: #fff;
  gap: 2px;
}

.period-tabs button {
  min-width: 44px;
  padding: 6px 14px;
  border: none;
  border-radius: 7px;
  background: transparent;
  color: #666;
  font-size: 13px;
  cursor: pointer;
}

.period-tabs button:hover {
  color: #1a7f37;
}

.period-tabs button.active {
  background: #1a7f37;
  color: #fff;
  font-weight: 600;
}

.panel {
  padding: 16px 18px;
  border: 1px solid #e8e8e8;
  border-radius: 12px;
  background: #fff;
}

.panel-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}

.panel-title {
  margin: 0;
  color: #333;
  font-size: 14px;
  font-weight: 600;
}

.panel-aside {
  margin: 0;
  color: #999;
  font-size: 12px;
  line-height: 1.4;
}

.metric-grid {
  display: grid;
  gap: 10px;
}

.metric-grid.cols-4 {
  grid-template-columns: repeat(4, minmax(0, 1fr));
}

.metric-grid.cols-6 {
  grid-template-columns: repeat(6, minmax(0, 1fr));
}

.metric {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 14px 14px 12px;
  border: 1px solid #eef0f2;
  border-radius: 10px;
  background: #fafbfc;
  border-left: 3px solid #d0d5db;
}

.metric.accent-blue {
  border-left-color: #3b6fd9;
}

.metric.accent-green {
  border-left-color: #1a7f37;
}

.metric.accent-ink {
  border-left-color: #2f6b45;
}

.metric.accent-amber {
  border-left-color: #c9891a;
}

.metric-label {
  color: #888;
  font-size: 12px;
  line-height: 1.2;
}

.metric-value {
  color: #1f2329;
  font-size: 22px;
  font-weight: 650;
  line-height: 1.15;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
}

.chart-panel {
  padding-bottom: 10px;
}

.chart {
  width: 100%;
  height: 320px;
}

@media (max-width: 1100px) {
  .metric-grid.cols-6 {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

@media (max-width: 800px) {
  .toolbar {
    flex-direction: column;
    align-items: flex-start;
  }

  .metric-grid.cols-4,
  .metric-grid.cols-6 {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .chart {
    height: 280px;
  }
}
</style>

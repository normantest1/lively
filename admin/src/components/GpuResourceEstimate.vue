<template>
  <div class="gpu-estimate-box">
    <div class="gpu-header">
      <span class="gpu-title">
        🖥️ {{ gpuName }}
        <span v-if="!isCpu && totalVramMb > 0" class="gpu-total">
          (总显存 {{ formatGb(totalVramMb) }})
        </span>
      </span>
      <el-tag size="small" :type="tagType" effect="light">
        {{ effectiveModels }} 个独立模型并发
      </el-tag>
    </div>

    <div v-if="isCpu" class="gpu-cpu-tip">
      当前配置为 CPU 模式，不使用 GPU 显存与算力；并发数对应并行工作进程数。
    </div>

    <template v-else>
      <div class="gpu-metric">
        <div class="metric-row">
          <span class="metric-label">预计 GPU 显存占用</span>
          <span class="metric-value">
            <strong>{{ formatGb(totalEstimatedVramMb) }}</strong>
            <template v-if="totalVramMb > 0">
              / {{ formatGb(totalVramMb) }} ({{ vramPercent }}%)
            </template>
          </span>
        </div>
        <el-progress
          :percentage="vramPercent"
          :status="vramStatus"
          :stroke-width="8"
          :show-text="false"
        />
        <div class="metric-sub">
          模型显存 {{ formatGb(modelsVramMb) }}（{{ effectiveModels }} × {{ Math.round(perModelVramMb) }} MB）
          + 当前系统基础显存 {{ formatGb(systemBaseVramMb) }}
        </div>
      </div>

      <div class="gpu-metric">
        <div class="metric-row">
          <span class="metric-label">预计 GPU 使用率</span>
          <span class="metric-value">
            <strong>~{{ estimatedGpuUtil }}%</strong>
          </span>
        </div>
        <el-progress
          :percentage="estimatedGpuUtil"
          :status="utilStatus"
          :stroke-width="8"
          :show-text="false"
        />
        <div v-if="chapterLimited" class="metric-sub">
          已设置 {{ reqThreads }} 线程，但待生成仅 {{ chapterCount }} 章，实际启动 {{ effectiveModels }} 个模型实例
        </div>
      </div>

      <div v-if="totalCommitMb > 0" class="gpu-metric">
        <div class="metric-row">
          <span class="metric-label">预计系统虚拟内存占用</span>
          <span class="metric-value">
            <strong>{{ formatGb(projectedCommitMb) }}</strong>
            / {{ formatGb(totalCommitMb) }} ({{ commitPercent }}%)
          </span>
        </div>
        <el-progress
          :percentage="commitPercent"
          :status="commitStatus"
          :stroke-width="8"
          :show-text="false"
        />
        <div class="metric-sub">
          当前剩余可用 {{ formatGb(availCommitMb) }} · 本次预计新增 {{ formatGb(neededAdditionalCommitMb) }}（单并发进程约 {{ formatGb(perModelCommitMb) }}，当前安全上限 {{ maxSafeModelsByMem }} 并发）
        </div>
      </div>

      <div v-if="isVramExceeded" class="gpu-warn gpu-warn-danger">
        ⚠️ 预计总显存已超过物理显存上限，建议将线程数控制在 {{ recommendedMaxThreads }} 以内。
      </div>
      <div v-else-if="isCommitExceeded" class="gpu-warn gpu-warn-danger">
        ⚠️ 当前系统可用虚拟内存仅 {{ formatGb(availCommitMb) }}，不足以同时运行 {{ effectiveModels }} 个独立模型进程（预计还需 {{ formatGb(neededAdditionalCommitMb) }}）。实际执行时后台将自动限制并发不超过 {{ maxSafeModelsByMem }} 以防内存溢出；如需更高并发，请关闭占内存程序或增大 Windows 虚拟内存页面文件。
      </div>
      <div v-else-if="isVramTight" class="gpu-warn gpu-warn-warning">
        ⚠️ 预计显存占用超过 90%，建议不超过 {{ recommendedMaxThreads }} 个并发模型。
      </div>
      <div v-else-if="effectiveModels >= 4" class="gpu-warn gpu-warn-info">
        💡 并发 ≥ 3 时 GPU 算力通常已接近饱和（~96%+），继续增大线程数提升有限，显存与内存开销仍线性增加。
      </div>
    </template>
  </div>
</template>

<script setup>
import { computed } from 'vue'

const DEFAULT_GPU_UTIL_MAP = {
  1: 67,
  2: 82,
  3: 96,
  4: 98,
}

const props = defineProps({
  threadCount: {
    type: Number,
    default: 1,
  },
  chapterCount: {
    type: Number,
    default: 0,
  },
  gpuInfo: {
    type: Object,
    default: null,
  },
})

const reqThreads = computed(() => Math.max(1, Number(props.threadCount) || 1))
const chapterLimited = computed(() => {
  const c = Number(props.chapterCount) || 0
  return c > 0 && c < reqThreads.value
})
const effectiveModels = computed(() => {
  const c = Number(props.chapterCount) || 0
  return c > 0 ? Math.min(reqThreads.value, Math.max(1, c)) : reqThreads.value
})

const isCpu = computed(() => String(props.gpuInfo?.device || '').toLowerCase() === 'cpu')
const gpuName = computed(() => props.gpuInfo?.gpu_name || '检测 GPU 中...')
const perModelVramMb = computed(() => Number(props.gpuInfo?.per_model_vram_mb ?? 1950))
const systemBaseVramMb = computed(() => Number(props.gpuInfo?.system_base_vram_mb ?? 2350))
const totalVramMb = computed(() => Number(props.gpuInfo?.total_vram_mb ?? 0))

const totalCommitMb = computed(() => Number(props.gpuInfo?.total_commit_mb ?? 0))
const availCommitMb = computed(() => Number(props.gpuInfo?.avail_commit_mb ?? 0))
const perModelCommitMb = computed(() => Number(props.gpuInfo?.per_model_commit_mb ?? 3550))
const modelLoaded = computed(() => Boolean(props.gpuInfo?.model_loaded))
const mainHeadroomCommitMb = computed(() => Number(props.gpuInfo?.main_headroom_commit_mb ?? (modelLoaded.value ? 1700 : 0)))

const neededAdditionalCommitMb = computed(() => {
  if (modelLoaded.value) {
    return Math.round(Math.max(0, effectiveModels.value - 1) * perModelCommitMb.value + mainHeadroomCommitMb.value)
  }
  return Math.round(effectiveModels.value * perModelCommitMb.value)
})

const usedCommitMb = computed(() => Math.max(0, totalCommitMb.value - availCommitMb.value))
const projectedCommitMb = computed(() => Math.round(usedCommitMb.value + neededAdditionalCommitMb.value))
const commitPercent = computed(() => {
  if (totalCommitMb.value <= 0) return 0
  return Math.min(100, Math.round((projectedCommitMb.value / totalCommitMb.value) * 1000) / 10)
})

const maxSafeModelsByMem = computed(() => {
  if (totalCommitMb.value <= 0 || perModelCommitMb.value <= 0) return 4
  const reserve = 600
  if (modelLoaded.value) {
    const budget = availCommitMb.value - reserve - mainHeadroomCommitMb.value
    return Math.max(1, 1 + Math.max(0, Math.floor(budget / perModelCommitMb.value)))
  }
  return Math.max(1, Math.floor((availCommitMb.value - reserve) / perModelCommitMb.value))
})

const isCommitExceeded = computed(
  () => totalCommitMb.value > 0 && effectiveModels.value > maxSafeModelsByMem.value
)

const commitStatus = computed(() => {
  if (isCommitExceeded.value || commitPercent.value >= 95) return 'exception'
  if (commitPercent.value >= 85) return 'warning'
  return ''
})

const modelsVramMb = computed(() => {
  if (isCpu.value) return 0
  return Math.round(effectiveModels.value * perModelVramMb.value)
})

const totalEstimatedVramMb = computed(() => {
  if (isCpu.value) return 0
  return Math.round(systemBaseVramMb.value + modelsVramMb.value)
})

const vramPercent = computed(() => {
  if (isCpu.value || totalVramMb.value <= 0) return 0
  return Math.min(100, Math.round((totalEstimatedVramMb.value / totalVramMb.value) * 1000) / 10)
})

const estimatedGpuUtil = computed(() => {
  if (isCpu.value) return 0
  const mapFromApi = props.gpuInfo?.gpu_util_by_threads
  const key = String(effectiveModels.value)
  if (mapFromApi && mapFromApi[key] !== undefined) {
    return Number(mapFromApi[key])
  }
  return DEFAULT_GPU_UTIL_MAP[effectiveModels.value] ?? 99
})

const recommendedMaxThreads = computed(() => {
  if (isCpu.value || totalVramMb.value <= 0 || perModelVramMb.value <= 0) return maxSafeModelsByMem.value
  const recVram = Math.max(1, Math.floor((totalVramMb.value * 0.9 - systemBaseVramMb.value) / perModelVramMb.value))
  return Math.min(recVram, maxSafeModelsByMem.value)
})

const isVramExceeded = computed(
  () => !isCpu.value && totalVramMb.value > 0 && totalEstimatedVramMb.value > totalVramMb.value
)
const isVramTight = computed(
  () => !isCpu.value && totalVramMb.value > 0 && totalEstimatedVramMb.value > totalVramMb.value * 0.9
)

const vramStatus = computed(() => {
  if (isVramTight.value || vramPercent.value >= 90) return 'exception'
  if (vramPercent.value >= 75) return 'warning'
  return ''
})

const utilStatus = computed(() => {
  if (estimatedGpuUtil.value >= 95) return 'warning'
  if (estimatedGpuUtil.value >= 80) return 'success'
  return ''
})

const tagType = computed(() => {
  if (isVramExceeded.value || isCommitExceeded.value) return 'danger'
  if (isVramTight.value || estimatedGpuUtil.value >= 95) return 'warning'
  return 'primary'
})

const formatGb = (mb) => `${(Number(mb || 0) / 1024).toFixed(2)} GB`
</script>

<style scoped>
.gpu-estimate-box {
  width: 100%;
  margin-top: 8px;
  padding: 10px 12px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  font-size: 12px;
  line-height: 1.5;
  color: #334155;
  box-sizing: border-box;
}

.gpu-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
  flex-wrap: wrap;
}

.gpu-title {
  font-weight: 600;
  color: #1e293b;
}

.gpu-total {
  font-weight: 400;
  color: #64748b;
}

.gpu-metric + .gpu-metric {
  margin-top: 8px;
}

.metric-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 4px;
}

.metric-label {
  color: #475569;
}

.metric-value {
  color: #0f172a;
}

.metric-sub {
  margin-top: 3px;
  font-size: 11px;
  color: #64748b;
}

.gpu-cpu-tip {
  color: #475569;
}

.gpu-warn {
  margin-top: 8px;
  padding: 6px 8px;
  border-radius: 4px;
  font-size: 11px;
}

.gpu-warn-danger {
  background: #fef2f2;
  color: #dc2626;
  border: 1px solid #fecaca;
}

.gpu-warn-warning {
  background: #fffbeb;
  color: #d97706;
  border: 1px solid #fde68a;
}

.gpu-warn-info {
  background: #eff6ff;
  color: #2563eb;
  border: 1px solid #bfdbfe;
}
</style>

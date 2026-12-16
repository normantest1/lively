<template>
  <div v-if="status !== 'idle'" class="scan-progress-card">
    <div class="progress-top-row">
      <div class="progress-status-left">
        <el-tag
          :type="statusTagType"
          size="small"
          effect="dark"
        >
          {{ currentStatusLabel }}
        </el-tag>
        <span class="progress-count-text">
          {{ actionText }} <strong>{{ scanned }}</strong> / <strong>{{ total }}</strong> {{ unitName }}
          <template v-if="total > 0">（{{ percent }}%）</template>
        </span>
      </div>
      <div class="progress-timing-right">
        <span>已耗时：<strong>{{ formatDuration(elapsedMs) }}</strong></span>
        <span v-if="status === 'scanning' && speed > 0">
          · 速度约 {{ speed }} {{ unitName }}/秒 · 预计剩余 {{ etaText }}
        </span>
        <el-button
          v-if="showStop && status === 'scanning'"
          type="danger"
          size="small"
          plain
          @click="$emit('stop')"
        >
          {{ stopButtonText }}
        </el-button>
      </div>
    </div>

    <el-progress
      :percentage="percent"
      :status="progressBarStatus"
      :stroke-width="14"
      :striped="status === 'scanning'"
      :striped-flow="status === 'scanning'"
      style="margin: 8px 0 10px;"
    />

    <div class="progress-details-grid">
      <div class="detail-pill">
        <span class="pill-label">{{ status === 'scanning' ? locationActiveLabel : locationDoneLabel }}</span>
        <span
          v-if="currentId"
          class="pill-value"
          :title="`《${currentNovel}》 ${currentChapter}`"
        >
          ID {{ currentId }} · 《{{ currentNovel || '-' }}》 · {{ currentChapter || '无章节名' }}
        </span>
        <span v-else class="pill-value muted">准备中...</span>
      </div>

      <div v-if="$slots.stats" class="detail-pill detail-stats-pill">
        <slot name="stats" />
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  status: {
    type: String,
    default: 'idle'
  },
  scanned: {
    type: Number,
    default: 0
  },
  total: {
    type: Number,
    default: 0
  },
  percent: {
    type: Number,
    default: 0
  },
  elapsedMs: {
    type: Number,
    default: 0
  },
  currentId: {
    type: [Number, String],
    default: 0
  },
  currentNovel: {
    type: String,
    default: ''
  },
  currentChapter: {
    type: String,
    default: ''
  },
  statusLabels: {
    type: Object,
    default: () => ({
      scanning: '正在扫描',
      done: '扫描完成',
      stopped: '已停止扫描',
      error: '扫描异常'
    })
  },
  actionText: {
    type: String,
    default: '已扫描'
  },
  unitName: {
    type: String,
    default: '条'
  },
  locationActiveLabel: {
    type: String,
    default: '当前扫描到：'
  },
  locationDoneLabel: {
    type: String,
    default: '最后扫描位置：'
  },
  showStop: {
    type: Boolean,
    default: false
  },
  stopButtonText: {
    type: String,
    default: '停止'
  }
})

defineEmits(['stop'])

const statusTagType = computed(() => {
  if (props.status === 'scanning') return 'primary'
  if (props.status === 'stopped') return 'warning'
  if (props.status === 'error') return 'danger'
  return 'success'
})

const currentStatusLabel = computed(() => {
  return props.statusLabels[props.status] || ''
})

const progressBarStatus = computed(() => {
  if (props.status === 'done') return 'success'
  if (props.status === 'stopped') return 'warning'
  if (props.status === 'error') return 'exception'
  return ''
})

const formatDuration = (ms) => {
  const totalSec = Math.max(0, ms / 1000)
  if (totalSec < 60) return `${totalSec.toFixed(1)} 秒`
  const mins = Math.floor(totalSec / 60)
  const secs = Math.floor(totalSec % 60)
  return `${mins} 分 ${secs} 秒`
}

const speed = computed(() => {
  if (props.elapsedMs < 150 || props.scanned === 0) return 0
  return Math.round((props.scanned / props.elapsedMs) * 1000)
})

const etaText = computed(() => {
  if (speed.value <= 0 || props.total <= props.scanned) return '计算中...'
  const remSec = (props.total - props.scanned) / speed.value
  return formatDuration(remSec * 1000)
})
</script>

<style scoped>
.scan-progress-card {
  border: 1px solid #d9ecff;
  background: #f4f9ff;
  border-radius: 6px;
  padding: 12px 16px;
  margin-bottom: 14px;
}

.progress-top-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.progress-status-left,
.progress-timing-right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 13px;
  color: #606266;
}

.progress-details-grid {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px 18px;
  font-size: 12px;
}

.detail-pill {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
}

.pill-label {
  color: #909399;
  flex-shrink: 0;
}

.pill-value {
  color: #303133;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 480px;
}

.pill-value.muted {
  color: #909399;
}
</style>

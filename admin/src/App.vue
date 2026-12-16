<template>
  <div id="app">
    <el-container>
      <el-aside width="200px">
        <div class="logo">
          <h3>小说管理系统</h3>
        </div>
        <el-menu
          :default-active="currentRoute"
          router
          class="el-menu-vertical"
        >
          <el-menu-item index="/dashboard">
            <span>统计仪表盘</span>
          </el-menu-item>
          <el-menu-item index="/novels">
            <span>章节管理</span>
          </el-menu-item>
          <el-menu-item index="/overlimit-novels">
            <span>小说超限管理</span>
          </el-menu-item>
          <el-menu-item index="/novel-names">
            <span>小说名管理</span>
          </el-menu-item>
          <el-menu-item index="/roles">
            <span>角色管理</span>
          </el-menu-item>
          <el-menu-item index="/role-audios">
            <span>角色音频管理</span>
          </el-menu-item>
          <el-menu-item index="/scheduled-tasks">
            <span>定时任务</span>
          </el-menu-item>
          <el-menu-item index="/settings">
            <span>系统设置</span>
          </el-menu-item>
        </el-menu>
      </el-aside>
      <el-container>
        <el-main>
          <router-view />
        </el-main>
      </el-container>
    </el-container>

    <el-dialog
      v-model="shutdownDialogVisible"
      title="自动关机倒计时确认"
      width="460px"
      :close-on-click-modal="false"
      :close-on-press-escape="false"
      :show-close="false"
      align-center
    >
      <div class="shutdown-dialog-body">
        <el-alert
          :title="shutdownReason || '任务已完成，系统即将自动关机'"
          type="warning"
          :closable="false"
          show-icon
          style="margin-bottom: 16px;"
        />
        <div class="shutdown-countdown">
          <div class="countdown-number">{{ shutdownRemainingSeconds }}s</div>
          <div class="countdown-desc">
            {{ shutdownRemainingSeconds > 0 ? '若不操作，倒计时结束后电脑将自动关机' : '正在执行系统关机...' }}
          </div>
          <el-progress
            :percentage="shutdownProgressPercent"
            :status="shutdownRemainingSeconds <= 10 ? 'exception' : 'warning'"
            :stroke-width="10"
            :show-text="false"
            style="margin-top: 12px;"
          />
        </div>
      </div>
      <template #footer>
        <el-button
          @click="handleCancelShutdown"
          :loading="shutdownActionLoading"
        >
          取消关机
        </el-button>
        <el-button
          type="danger"
          @click="handleConfirmShutdown"
          :loading="shutdownActionLoading"
        >
          立即关机
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, ref, onMounted, onBeforeUnmount } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import api from '@/api'

const route = useRoute()
const currentRoute = computed(() => route.path)

const shutdownDialogVisible = ref(false)
const shutdownReason = ref('')
const shutdownRemainingSeconds = ref(60)
const shutdownTotalSeconds = ref(60)
const shutdownActionLoading = ref(false)
const currentShutdownId = ref(null)

let shutdownPollTimer = null
let shutdownTickTimer = null
let isPollingShutdown = false

const shutdownProgressPercent = computed(() => {
  const total = Math.max(1, shutdownTotalSeconds.value || 60)
  return Math.max(0, Math.min(100, Math.round((shutdownRemainingSeconds.value / total) * 100)))
})

const pollShutdownStatus = async () => {
  if (isPollingShutdown || shutdownActionLoading.value) {
    return
  }
  isPollingShutdown = true
  try {
    const res = await api.getSystemShutdownStatus()
    if (shutdownActionLoading.value) {
      return
    }
    if (res && res.pending) {
      if (currentShutdownId.value !== res.shutdown_id) {
        currentShutdownId.value = res.shutdown_id
        shutdownTotalSeconds.value = Math.max(1, Number(res.delay_seconds || 60))
      }
      shutdownReason.value = res.reason || '任务已完成，系统即将自动关机'
      shutdownRemainingSeconds.value = Math.max(0, Number(res.remaining_seconds ?? 60))
      shutdownDialogVisible.value = true
    } else {
      shutdownDialogVisible.value = false
      currentShutdownId.value = null
      shutdownRemainingSeconds.value = 0
    }
  } catch (_) {
    // 静默轮询失败，不弹窗打扰
  } finally {
    isPollingShutdown = false
  }
}

const handleConfirmShutdown = async () => {
  shutdownActionLoading.value = true
  try {
    await api.confirmSystemShutdown()
    shutdownDialogVisible.value = false
    currentShutdownId.value = null
    ElMessage.warning('已确认，电脑即将立即关机')
  } catch (error) {
    console.error('立即关机失败:', error)
  } finally {
    shutdownActionLoading.value = false
  }
}

const handleCancelShutdown = async () => {
  shutdownActionLoading.value = true
  try {
    await api.cancelSystemShutdown()
    shutdownDialogVisible.value = false
    currentShutdownId.value = null
    shutdownRemainingSeconds.value = 0
    ElMessage.success('已取消自动关机')
  } catch (error) {
    console.error('取消自动关机失败:', error)
  } finally {
    shutdownActionLoading.value = false
  }
}

onMounted(() => {
  pollShutdownStatus()
  shutdownPollTimer = setInterval(pollShutdownStatus, 2000)
  shutdownTickTimer = setInterval(() => {
    if (shutdownDialogVisible.value && shutdownRemainingSeconds.value > 0 && !shutdownActionLoading.value) {
      shutdownRemainingSeconds.value -= 1
    }
  }, 1000)
  window.addEventListener('check-shutdown-status', pollShutdownStatus)
})

onBeforeUnmount(() => {
  if (shutdownPollTimer) {
    clearInterval(shutdownPollTimer)
    shutdownPollTimer = null
  }
  if (shutdownTickTimer) {
    clearInterval(shutdownTickTimer)
    shutdownTickTimer = null
  }
  window.removeEventListener('check-shutdown-status', pollShutdownStatus)
})
</script>

<style>
* {
  margin: 0;
  padding: 0;
  box-sizing: border-box;
}

html, body {
  height: 100%;
  width: 100%;
}

#app {
  height: 100vh;
  width: 100vw;
}

.el-container {
  height: 100%;
}

.el-aside {
  background-color: #304156;
  color: #fff;
}

.logo {
  height: 60px;
  display: flex;
  align-items: center;
  justify-content: center;
  background-color: #263445;
}

.logo h3 {
  color: #fff;
  font-size: 18px;
  font-weight: 600;
}

.el-menu-vertical {
  border-right: none;
  background-color: #304156;
}

.el-menu-item {
  color: #bfcbd9;
}

.el-menu-item:hover,
.el-menu-item.is-active {
  background-color: #263445 !important;
  color: #409eff;
}

.el-main {
  background-color: #f0f2f5;
  padding: 0;
}

.shutdown-dialog-body {
  padding: 4px 0;
}

.shutdown-countdown {
  text-align: center;
  padding: 8px 12px;
}

.countdown-number {
  font-size: 40px;
  font-weight: 700;
  color: #e6a23c;
  line-height: 1.2;
}

.countdown-desc {
  margin-top: 8px;
  font-size: 13px;
  color: #606266;
}
</style>

import axios from 'axios'
import { ElMessage } from 'element-plus'

const apiClient = axios.create({
  baseURL: '/api',
  timeout: 90000,
  headers: {
    'Content-Type': 'application/json'
  }
})

apiClient.interceptors.response.use(
  response => response,
  error => {
    if (axios.isCancel(error) || error.code === 'ERR_CANCELED') {
      return Promise.reject(error)
    }
    if (!error.config?.silent) {
      const message = error.response?.data?.detail || error.message || '请求失败'
      ElMessage.error(message)
    }
    return Promise.reject(error)
  }
)

export default {
  // Novel APIs
  getNovels(params) {
    return apiClient.get('/novels', { params }).then(res => res.data)
  },
  getNovel(id) {
    return apiClient.get(`/novels/${id}`).then(res => res.data)
  },
  createNovel(data) {
    return apiClient.post('/novels', data).then(res => res.data)
  },
  updateNovel(id, data) {
    return apiClient.put(`/novels/${id}`, data).then(res => res.data)
  },
  deleteNovel(id) {
    return apiClient.delete(`/novels/${id}`)
  },
  deleteNovelByName(novelName) {
    return apiClient.delete(`/novels/by-name/${encodeURIComponent(novelName)}`).then(res => res.data)
  },
  batchUpdateNovelsState(data) {
    return apiClient.post('/novels/batch-update-state', data).then(res => res.data)
  },
  uploadNovelsBatch(files) {
    const formData = new FormData()
    files.forEach(file => {
      formData.append('files', file)
    })
    return apiClient.post('/novels/upload-batch', formData, {
      headers: {
        'Content-Type': 'multipart/form-data'
      }
    }).then(res => res.data)
  },
  getNovelSplitPresets() {
    return apiClient.get('/novels/split-presets').then(res => res.data)
  },
  previewNovelSplit({ file, novelName = '', regexPattern = '', mergeShortChapters = true, previewChapterIndex = 0 }) {
    const formData = new FormData()
    formData.append('file', file)
    formData.append('novel_name', novelName || '')
    formData.append('regex_pattern', regexPattern || '')
    formData.append('merge_short_chapters', String(Boolean(mergeShortChapters)))
    formData.append('preview_chapter_index', String(Number(previewChapterIndex) || 0))
    return apiClient.post('/novels/preview-split', formData, {
      headers: {
        'Content-Type': 'multipart/form-data'
      },
      silent: true
    }).then(res => res.data)
  },
  customImportNovel({ file, novelName = '', regexPattern = '', mergeShortChapters = true, overwrite = false }) {
    const formData = new FormData()
    formData.append('file', file)
    formData.append('novel_name', novelName || '')
    formData.append('regex_pattern', regexPattern || '')
    formData.append('merge_short_chapters', String(Boolean(mergeShortChapters)))
    formData.append('overwrite', String(Boolean(overwrite)))
    return apiClient.post('/novels/custom-import', formData, {
      headers: {
        'Content-Type': 'multipart/form-data'
      },
      silent: true
    }).then(res => res.data)
  },
  getOverlimitNovels(params, config = {}) {
    return apiClient.get('/novels/overlimit', { params, ...config }).then(res => res.data)
  },
  getNovelParagraphs(id) {
    return apiClient.get(`/novels/${id}/paragraphs`).then(res => res.data)
  },
  splitOverlimitNovel(id, payload) {
    return apiClient.post(`/novels/${id}/split-overlimit`, payload).then(res => res.data)
  },
  batchAutoSplitOverlimit(payload, config = {}) {
    return apiClient.post('/novels/overlimit/batch-auto-split', payload, config).then(res => res.data)
  },
  getNovelNamesList() {
    return apiClient.get('/novel/names').then(res => res.data)
  },
  batchAnalyzeNovel(novelName, threadCount, chapterCount, parseAll = false, autoShutdown = false, autoSwitchOn429 = false) {
    const params = {
      thread_count: threadCount,
      chapter_count: chapterCount,
      parse_all: parseAll,
      auto_shutdown: Boolean(autoShutdown),
      auto_switch_on_429: Boolean(autoSwitchOn429)
    }
    if (!parseAll && novelName) {
      params.novel_name = novelName
    }
    return apiClient.post('/novels/batch-analyze', null, { params }).then(res => res.data)
  },
  getNovelState(id) {
    return apiClient.get(`/novels/${id}/state`).then(res => res.data)
  },
  getMaxChapterCount(novelName) {
    const params = novelName ? { novel_name: novelName } : {}
    return apiClient.get('/novel/max-chapter-count', { params }).then(res => res.data)
  },
  getPendingParseCount(novelName) {
    const params = novelName ? { novel_name: novelName } : {}
    return apiClient.get('/novel/pending-parse-count', { params }).then(res => res.data)
  },
  batchGenerateNovel(novelName, chapterCount, threadCount = 2, generateAll = false, autoShutdown = false, novelNames = null) {
    const params = {
      chapter_count: chapterCount,
      thread_count: threadCount,
      generate_all: Boolean(generateAll) && !(Array.isArray(novelNames) && novelNames.length > 0),
      auto_shutdown: Boolean(autoShutdown)
    }
    let body = null
    if (Array.isArray(novelNames) && novelNames.length > 0) {
      body = { novel_names: novelNames }
    } else if (!generateAll && novelName) {
      params.novel_name = novelName
    }
    return apiClient.post('/novels/batch-generate', body, { params }).then(res => res.data)
  },
  getBatchGenerateStatus() {
    return apiClient.get('/novels/batch-generate/status', { silent: true }).then(res => res.data)
  },
  
  getNovelChapterStats() {
    return apiClient.get('/novel/chapter-stats').then(res => res.data)
  },

  // Role APIs
  getRoles(params) {
    return apiClient.get('/roles', { params }).then(res => res.data)
  },
  getRole(id) {
    return apiClient.get(`/roles/${id}`).then(res => res.data)
  },
  createRole(data) {
    return apiClient.post('/roles', data).then(res => res.data)
  },
  updateRole(id, data) {
    return apiClient.put(`/roles/${id}`, data).then(res => res.data)
  },
  deleteRole(id) {
    return apiClient.delete(`/roles/${id}`)
  },
  bindRoleAudio(roleId, audioName) {
    return apiClient.post(`/roles/${roleId}/bind-audio`, { audio_name: audioName }).then(res => res.data)
  },
  getUnboundRoleAudios(novelName) {
    return apiClient.get('/role-audio/unbound', {
      params: { novel_name: novelName }
    }).then(res => res.data)
  },

  // NovelName APIs
  getNovelNames(params) {
    return apiClient.get('/novel-names', { params }).then(res => res.data)
  },
  getNovelName(id) {
    return apiClient.get(`/novel-names/${id}`).then(res => res.data)
  },
  createNovelName(data) {
    return apiClient.post('/novel-names', data).then(res => res.data)
  },
  updateNovelName(id, data) {
    return apiClient.put(`/novel-names/${id}`, data).then(res => res.data)
  },
  deleteNovelName(id) {
    return apiClient.delete(`/novel-names/${id}`)
  },

  // RoleAudio APIs
  getRoleAudios(params) {
    return apiClient.get('/role-audios', { params }).then(res => res.data)
  },
  getRoleAudio(id) {
    return apiClient.get(`/role-audios/${id}`).then(res => res.data)
  },
  createRoleAudio(data) {
    return apiClient.post('/role-audios', data).then(res => res.data)
  },
  updateRoleAudio(id, data) {
    return apiClient.put(`/role-audios/${id}`, data).then(res => res.data)
  },
  deleteRoleAudio(id) {
    return apiClient.delete(`/role-audios/${id}`)
  },
  refreshRoleAudiosBatch() {
    return apiClient.post('/role-audios/refresh-batch').then(res => res.data)
  },

  // Statistics APIs
  getNovelsSummary() {
    return apiClient.get('/statistics/novels-summary').then(res => res.data)
  },
  getRolesSummary() {
    return apiClient.get('/statistics/roles-summary').then(res => res.data)
  },
  getStatsOverview() {
    return apiClient.get('/stats/overview').then(res => res.data)
  },
  getStatsPending() {
    return apiClient.get('/stats/pending').then(res => res.data)
  },
  getStatsNovels() {
    return apiClient.get('/stats/novels').then(res => res.data)
  },
  getStatsTopRoles(limit) {
    return apiClient.get('/stats/roles/top', { params: { limit } }).then(res => res.data)
  },

  // Settings APIs
  getSettings() {
    return apiClient.get('/settings').then(res => res.data)
  },
  saveSettings(data) {
    return apiClient.post('/settings', data).then(res => res.data)
  },

  // Scheduled Tasks APIs
  getScheduledTasks() {
    return apiClient.get('/scheduled-tasks').then(res => res.data)
  },
  createScheduledParseTask(data) {
    return apiClient.post('/scheduled-tasks/parse', data).then(res => res.data)
  },
  createScheduledGenerateTask(data) {
    return apiClient.post('/scheduled-tasks/generate', data).then(res => res.data)
  },
  createScheduledMultithreadGenerateTask(data) {
    return apiClient.post('/scheduled-tasks/multithread-generate', data).then(res => res.data)
  },
  deleteScheduledTask(jobId) {
    return apiClient.delete(`/scheduled-tasks/${jobId}`).then(res => res.data)
  },
  getParseTaskStatus() {
    return apiClient.get('/scheduled-tasks/status/parse').then(res => res.data)
  },
  getGenerateTaskStatus() {
    return apiClient.get('/scheduled-tasks/status/generate').then(res => res.data)
  },
  getMultithreadGenerateTaskStatus() {
    return apiClient.get('/scheduled-tasks/status/multithread-generate').then(res => res.data)
  },
  createScheduledWatchdogTask(data) {
    return apiClient.post('/scheduled-tasks/watchdog', data).then(res => res.data)
  },
  getWatchdogTaskStatus() {
    return apiClient.get('/scheduled-tasks/status/watchdog').then(res => res.data)
  },
  getScheduledTasksDetails() {
    return apiClient.get('/scheduled-tasks/details').then(res => res.data)
  },
  getScheduledTaskDetail(jobId) {
    return apiClient.get(`/scheduled-tasks/details/${jobId}`).then(res => res.data)
  },
  getScheduledTasksLogs(limit = 100) {
    return apiClient.get('/scheduled-tasks/logs', {
      params: { limit }
    }).then(res => res.data)
  },
  clearScheduledTasksLogs() {
    return apiClient.delete('/scheduled-tasks/logs').then(res => res.data)
  },
  getMaxChapters(novelName, currentState) {
    const params = { current_state: currentState }
    if (novelName) {
      params.novel_name = novelName
    }
    return apiClient.get('/novel/max-chapters', { params }).then(res => res.data)
  },

  // TTS Model APIs
  getTtsStatus() {
    return apiClient.get('/tts/status').then(res => res.data)
  },
  getTtsGpuInfo(params = {}) {
    return apiClient.get('/tts/gpu-info', { params }).then(res => res.data)
  },
  loadTtsModel() {
    return apiClient.post('/tts/load').then(res => res.data)
  },
  stopTtsModel() {
    return apiClient.post('/tts/stop').then(res => res.data)
  },

  // System Shutdown APIs
  getSystemShutdownStatus() {
    return apiClient.get('/system/shutdown-status', {
      timeout: 5000,
      silent: true
    }).then(res => res.data)
  },
  confirmSystemShutdown() {
    return apiClient.post('/system/shutdown/confirm').then(res => res.data)
  },
  cancelSystemShutdown() {
    return apiClient.post('/system/shutdown/cancel').then(res => res.data)
  }
}

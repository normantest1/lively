<template>
  <el-dialog
    :model-value="modelValue"
    title="自定义规则分章批量导入"
    width="1180px"
    top="3vh"
    :close-on-click-modal="false"
    :close-on-press-escape="!importing"
    :show-close="!importing"
    @update:model-value="handleDialogToggle"
    class="custom-import-dialog"
  >
    <!-- 顶部文件添加与全局设置栏 -->
    <div class="top-toolbar">
      <div class="toolbar-left">
        <el-upload
          ref="uploadRef"
          :auto-upload="false"
          :multiple="true"
          :show-file-list="false"
          accept=".txt"
          :on-change="handleFileAdded"
        >
          <el-button type="primary" :disabled="importing">选择小说 TXT 文件（可多选）</el-button>
        </el-upload>
        <el-button
          v-if="bookItems.length > 0"
          @click="handleApplyRuleToAll"
          :disabled="importing || !activeBook"
          title="将当前选中书籍的切分规则复制到列表中的所有书籍，并重新预览"
        >
          将当前规则应用到全部书籍
        </el-button>
        <el-button
          v-if="bookItems.length > 0"
          @click="handleClearAll"
          :disabled="importing"
        >
          清空列表
        </el-button>
      </div>

      <div class="toolbar-right">
        <div class="setting-pill" title="开启后会自动把太短的相邻章节合并为一条入库记录，可减少AI解析次数；关闭后严格按一章一条导入">
          <span class="setting-label">合并过短相邻章节</span>
          <el-switch
            v-model="mergeShortChapters"
            :disabled="importing"
            @change="handleGlobalOptionChange"
          />
        </div>
        <div class="setting-pill" title="关闭时遇到库中已存在的小说自动跳过；开启后导入时会先删除旧数据再重新导入">
          <span class="setting-label">已存在小说覆盖重导</span>
          <el-switch
            v-model="overwriteExisting"
            :disabled="importing"
            active-color="#e6a23c"
          />
        </div>
      </div>
    </div>

    <!-- 空状态引导（支持拖拽） -->
    <el-upload
      v-if="bookItems.length === 0"
      drag
      :auto-upload="false"
      :multiple="true"
      :show-file-list="false"
      accept=".txt"
      :on-change="handleFileAdded"
      class="empty-dropzone"
    >
      <div class="empty-guide">
        <div class="empty-icon">📚</div>
        <div class="empty-title">把一个或多个小说 .txt 文件拖到这里，或点击选择文件</div>
        <div class="empty-desc">
          导入前可为每本书单独套用常用模板或填写正则表达式，并支持实时预览章节目录与正文内容
        </div>
      </div>
    </el-upload>

    <!-- 主工作区：左侧书单 + 右侧规则与双栏预览 -->
    <div v-else class="workspace-container">
      <!-- 左侧待导入书籍列表 -->
      <div class="book-list-panel">
        <div class="panel-header">
          <span>待导入书籍 ({{ bookItems.length }})</span>
          <span v-if="previewQueueRunning" class="sub-hint">试切中...</span>
        </div>

        <div class="book-list-scroll">
          <div
            v-for="item in bookItems"
            :key="item.uid"
            class="book-card"
            :class="{
              'is-active': activeBookUid === item.uid,
              'is-error': item.preview && !item.preview.regex_valid
            }"
            @click="selectBook(item.uid)"
          >
            <div class="book-card-top">
              <span class="book-card-title" :title="item.novelName || item.filename">
                {{ item.novelName || item.filename }}
              </span>
              <el-button
                v-if="!importing"
                link
                type="info"
                size="small"
                class="remove-btn"
                @click.stop="removeBook(item.uid)"
                title="移出列表"
              >
                ✕
              </el-button>
            </div>

            <div class="book-card-meta" :title="item.filename">
              {{ item.filename }} · {{ formatFileSize(item.file.size) }}
            </div>

            <div class="book-card-tags">
              <el-tag v-if="item.previewLoading" size="small" type="info">试切中...</el-tag>
              <template v-else-if="item.preview">
                <el-tag v-if="!item.preview.regex_valid" size="small" type="danger">规则有误</el-tag>
                <el-tag v-else-if="item.preview.total_chapters === 0" size="small" type="warning">未切出章节</el-tag>
                <el-tag v-else size="small" type="success">
                  {{ item.preview.total_chapters }} 章<template v-if="mergeShortChapters"> / {{ item.preview.section_count }} 条</template>
                </el-tag>

                <el-tag
                  v-if="item.preview.exists_in_db"
                  size="small"
                  :type="overwriteExisting ? 'warning' : 'danger'"
                >
                  {{ overwriteExisting ? '将覆盖' : '库中已存在' }}
                </el-tag>
                <el-tag v-if="duplicateNamesSet.has(item.novelName.trim())" size="small" type="danger">
                  队列重名
                </el-tag>
              </template>

              <el-tag v-if="item.importStatus === 'importing'" size="small" type="primary">导入中</el-tag>
              <el-tag v-else-if="item.importStatus === 'success'" size="small" type="success">
                {{ item.overwritten ? '已重导' : '已导入' }}
              </el-tag>
              <el-tag v-else-if="item.importStatus === 'existed'" size="small" type="info">已跳过</el-tag>
              <el-tag v-else-if="item.importStatus === 'empty' || item.importStatus === 'error'" size="small" type="danger">
                失败
              </el-tag>
            </div>
          </div>
        </div>
      </div>

      <!-- 右侧：规则编辑 + 预览 -->
      <div v-if="activeBook" class="detail-panel">
        <!-- 规则配置区 -->
        <div class="rule-config-box">
          <div class="rule-row">
            <div class="field-group field-name">
              <label class="field-label">入库小说名</label>
              <el-input
                v-model="activeBook.novelName"
                size="default"
                placeholder="请输入小说名称"
                :disabled="importing"
                @input="handleNameInput"
              />
            </div>

            <div class="field-group field-regex">
              <div class="field-label-row">
                <label class="field-label">当前书籍切分正则（留空 = 使用系统通用规则）</label>
                <el-button
                  v-if="activeBook.regexPattern"
                  link
                  type="primary"
                  size="small"
                  :disabled="importing"
                  @click="applyPreset(activeBook, '')"
                >
                  恢复默认通用规则
                </el-button>
              </div>
              <el-input
                v-model="activeBook.regexPattern"
                size="default"
                placeholder="例如：^[ \t]*第[0-9一二三四五六七八九十百千万]+章.*$ （不会写可直接点下方模板）"
                clearable
                :disabled="importing"
                @input="handleRegexInput"
                @clear="() => applyPreset(activeBook, '')"
              />
            </div>
          </div>

          <!-- 一键模板条 -->
          <div class="presets-bar">
            <span class="presets-title">常用模板点选：</span>
            <div class="presets-chips">
              <el-tooltip
                v-for="preset in presets"
                :key="preset.id"
                :content="`${preset.description}｜示例：${preset.example}`"
                placement="top"
              >
                <el-tag
                  :type="isPresetSelected(activeBook, preset) ? 'primary' : 'info'"
                  :effect="isPresetSelected(activeBook, preset) ? 'dark' : 'plain'"
                  class="preset-chip"
                  @click="!importing && applyPreset(activeBook, preset.pattern)"
                >
                  {{ preset.name }}
                </el-tag>
              </el-tooltip>
            </div>
          </div>

          <!-- 正则语法报错 / 导入结果提示 / 前置文本警告 -->
          <div v-if="activeBook.preview && !activeBook.preview.regex_valid" class="inline-alert is-danger">
            {{ activeBook.preview.regex_error }}
          </div>
          <div v-else-if="activeBook.importMessage" class="inline-alert" :class="activeBook.importStatus === 'success' ? 'is-success' : 'is-warning'">
            {{ activeBook.importMessage }}
          </div>
          <div
            v-else-if="activeBook.preview && activeBook.preview.exists_in_db && !overwriteExisting"
            class="inline-alert is-warning"
          >
            数据库中已存在同名小说《{{ activeBook.novelName }}》，导入时将自动跳过；如需重新覆盖导入，请打开右上角「已存在小说覆盖重导」开关。
          </div>
          <div
            v-else-if="activeBook.preview && activeBook.preview.total_chapters === 0 && !activeBook.previewLoading"
            class="inline-alert is-warning"
          >
            当前规则未能从文本中匹配到任何章节标题，请点击上方其他常用模板或调整正则表达式后再导入。
          </div>
        </div>

        <!-- 预览摘要栏 -->
        <div v-if="activeBook.preview && activeBook.preview.regex_valid" class="preview-stats-bar">
          <div class="stats-metrics">
            <span>编码：<strong>{{ activeBook.preview.encoding || '-' }}</strong></span>
            <span>识别章节：<strong>{{ activeBook.preview.total_chapters }}</strong> 章</span>
            <span>
              入库记录：<strong>{{ activeBook.preview.section_count }}</strong> 条
              <small class="mode-note">({{ mergeShortChapters ? '按长度合并短章' : '严格一章一条' }})</small>
            </span>
            <span>总字数：<strong>{{ activeBook.preview.total_chars.toLocaleString() }}</strong> 字</span>
            <span
              v-if="activeBook.preview.ignored_prefix_count > 0"
              class="prefix-hint"
              :title="'第1章之前忽略内容预览：' + activeBook.preview.ignored_prefix_sample"
            >
              已跳过章前序言/杂文 {{ activeBook.preview.ignored_prefix_count }} 行
            </span>
          </div>

          <el-radio-group v-model="previewTab" size="small">
            <el-radio-button label="chapters">章节目录 ({{ activeBook.preview.total_chapters }})</el-radio-button>
            <el-radio-button v-if="mergeShortChapters" label="sections">
              合并分组 ({{ activeBook.preview.section_count }})
            </el-radio-button>
          </el-radio-group>
        </div>

        <!-- 双栏内容预览区 -->
        <div v-loading="activeBook.previewLoading" class="preview-split-area">
          <!-- 左：章节目录 / 合并分组列表 -->
          <div class="preview-list-pane">
            <template v-if="previewTab === 'chapters'">
              <div class="pane-search">
                <el-input
                  v-model="chapterFilterText"
                  size="small"
                  placeholder="搜索章节名快速定位..."
                  clearable
                />
              </div>

              <div v-if="filteredChapters.length === 0" class="pane-empty">
                {{ activeBook.preview?.total_chapters ? '没有符合筛选的章节' : '暂无切分出的章节' }}
              </div>

              <div v-else class="pane-scroll">
                <div
                  v-for="ch in pagedChapters"
                  :key="ch.index"
                  class="chapter-row"
                  :class="{ 'is-selected': activeChapterIndex === ch.index }"
                  @click="selectPreviewChapter(ch.index)"
                >
                  <div class="chapter-row-top">
                    <span class="chapter-idx">#{{ ch.index + 1 }}</span>
                    <span class="chapter-title" :title="ch.title">{{ ch.title }}</span>
                    <span class="chapter-len">{{ ch.char_count }} 字</span>
                  </div>
                  <div v-if="ch.snippet" class="chapter-snippet">{{ ch.snippet }}</div>
                </div>
              </div>

              <div v-if="filteredChapters.length > chapterPageSize" class="pane-pagination">
                <el-pagination
                  v-model:current-page="chapterPage"
                  :page-size="chapterPageSize"
                  :total="filteredChapters.length"
                  layout="prev, pager, next"
                  small
                />
              </div>
            </template>

            <!-- 合并入库分组视图 -->
            <template v-else>
              <div v-if="pagedSections.length === 0" class="pane-empty">暂无合并分组</div>
              <div v-else class="pane-scroll">
                <div v-for="sec in pagedSections" :key="sec.index" class="chapter-row">
                  <div class="chapter-row-top">
                    <span class="chapter-idx">第 {{ sec.index + 1 }} 条</span>
                    <span class="chapter-title" :title="sec.chapter_names">{{ sec.chapter_names }}</span>
                    <span class="chapter-len">{{ sec.chapter_count }}章 · {{ sec.char_count }}字</span>
                  </div>
                </div>
              </div>
              <div v-if="totalSectionsCount > chapterPageSize" class="pane-pagination">
                <el-pagination
                  v-model:current-page="sectionPage"
                  :page-size="chapterPageSize"
                  :total="totalSectionsCount"
                  layout="prev, pager, next"
                  small
                />
              </div>
            </template>
          </div>

          <!-- 右：单章完整正文预览 -->
          <div class="preview-content-pane">
            <template v-if="activeBook.preview?.selected_chapter">
              <div class="content-pane-header">
                <span class="content-title">{{ activeBook.preview.selected_chapter.title }}</span>
                <span class="content-meta">
                  共 {{ activeBook.preview.selected_chapter.char_count }} 字 ·
                  {{ activeBook.preview.selected_chapter.paragraphs.length }} 段正文
                </span>
              </div>
              <div class="content-pane-scroll">
                <div
                  v-if="activeBook.preview.selected_chapter.paragraphs.length === 0"
                  class="pane-empty"
                >
                  此章节标题下暂无正文内容
                </div>
                <p
                  v-for="(para, pIdx) in activeBook.preview.selected_chapter.paragraphs"
                  :key="pIdx"
                  class="preview-paragraph"
                >
                  {{ para }}
                </p>
              </div>
            </template>
            <div v-else class="pane-empty">
              点击左侧任意章节，可在此核对切分后的正文效果
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- 底部导入进度与操作按钮 -->
    <template #footer>
      <div class="dialog-footer-wrap">
        <div class="footer-status">
          <template v-if="importing">
            <el-progress
              :percentage="importProgressPercent"
              :stroke-width="14"
              style="width: 240px; display: inline-flex; vertical-align: middle; margin-right: 12px;"
            />
            <span class="progress-text">{{ importProgressText }}</span>
          </template>
          <template v-else-if="bookItems.length > 0">
            <span class="summary-text">
              共 {{ bookItems.length }} 本：可导入 <strong>{{ importableSummary.ready }}</strong> 本
              <template v-if="importableSummary.overwrite > 0">（其中覆盖重导 {{ importableSummary.overwrite }} 本）</template>
              <template v-if="importableSummary.skipExisted > 0"> · 将跳过已存在 {{ importableSummary.skipExisted }} 本</template>
              <template v-if="importableSummary.invalid > 0"> · 规则有误或0章 {{ importableSummary.invalid }} 本</template>
            </span>
          </template>
        </div>

        <div class="footer-actions">
          <el-button @click="handleDialogToggle(false)" :disabled="importing">关闭</el-button>
          <el-button
            type="primary"
            :loading="importing"
            :disabled="bookItems.length === 0 || previewQueueRunning || importableSummary.ready === 0"
            @click="handleStartImport"
          >
            {{ importing ? '导入中...' : `开始批量导入 (${importableSummary.ready} 本)` }}
          </el-button>
        </div>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { ref, computed, watch, onBeforeUnmount } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '@/api'

const props = defineProps({
  modelValue: {
    type: Boolean,
    default: false
  }
})

const emit = defineEmits(['update:modelValue', 'imported'])

const presets = ref([])
const bookItems = ref([])
const activeBookUid = ref('')
const mergeShortChapters = ref(true)
const overwriteExisting = ref(false)
const previewQueueRunning = ref(false)
const importing = ref(false)
const importProgressPercent = ref(0)
const importProgressText = ref('')
const previewTab = ref('chapters')
const chapterFilterText = ref('')
const activeChapterIndex = ref(0)
const chapterPage = ref(1)
const sectionPage = ref(1)
const chapterPageSize = 50

let uidSeq = 1
let debounceTimer = null
let pendingQueueTimer = null
const pendingQueueItems = []

const activeBook = computed(() => {
  return bookItems.value.find(item => item.uid === activeBookUid.value) || null
})

const duplicateNamesSet = computed(() => {
  const counts = new Map()
  bookItems.value.forEach(item => {
    const key = (item.novelName || '').trim()
    if (key) {
      counts.set(key, (counts.get(key) || 0) + 1)
    }
  })
  const dups = new Set()
  counts.forEach((cnt, key) => {
    if (cnt > 1) dups.add(key)
  })
  return dups
})

const filteredChapters = computed(() => {
  const list = activeBook.value?.preview?.chapters || []
  const kw = chapterFilterText.value.trim().toLowerCase()
  if (!kw) return list
  return list.filter(ch => (ch.title || '').toLowerCase().includes(kw))
})

const pagedChapters = computed(() => {
  const start = (chapterPage.value - 1) * chapterPageSize
  return filteredChapters.value.slice(start, start + chapterPageSize)
})

const totalSectionsCount = computed(() => {
  return activeBook.value?.preview?.sections_preview?.length || 0
})

const pagedSections = computed(() => {
  const list = activeBook.value?.preview?.sections_preview || []
  const start = (sectionPage.value - 1) * chapterPageSize
  return list.slice(start, start + chapterPageSize)
})

const importableSummary = computed(() => {
  let ready = 0
  let overwrite = 0
  let skipExisted = 0
  let invalid = 0

  bookItems.value.forEach(item => {
    if (!item.preview) return
    if (!item.preview.regex_valid || item.preview.total_chapters === 0 || !(item.novelName || '').trim()) {
      invalid += 1
      return
    }
    if (item.preview.exists_in_db && !overwriteExisting.value) {
      skipExisted += 1
      return
    }
    if (item.preview.exists_in_db && overwriteExisting.value) {
      overwrite += 1
    }
    ready += 1
  })

  return { ready, overwrite, skipExisted, invalid }
})

watch(() => props.modelValue, async (visible) => {
  if (visible && presets.value.length === 0) {
    try {
      const res = await api.getNovelSplitPresets()
      presets.value = res.presets || []
    } catch (error) {
      console.error('加载章节模板失败:', error)
    }
  }
})

watch(chapterFilterText, () => {
  chapterPage.value = 1
})

onBeforeUnmount(() => {
  if (debounceTimer) {
    clearTimeout(debounceTimer)
    debounceTimer = null
  }
  if (pendingQueueTimer) {
    clearTimeout(pendingQueueTimer)
    pendingQueueTimer = null
  }
})

const handleDialogToggle = (val) => {
  if (importing.value && !val) return
  emit('update:modelValue', val)
}

const formatFileSize = (bytes) => {
  if (!bytes || bytes < 1024) return `${bytes || 0} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

const stripTxtExtension = (filename) => {
  return String(filename || '').replace(/\.txt$/i, '').trim()
}

const runPreviewForItem = async (item, targetChapterIndex = 0) => {
  if (!item) return
  const reqId = (item.reqSeq || 0) + 1
  item.reqSeq = reqId
  item.previewLoading = true

  try {
    const res = await api.previewNovelSplit({
      file: item.file,
      novelName: item.novelName,
      regexPattern: item.regexPattern,
      mergeShortChapters: mergeShortChapters.value,
      previewChapterIndex: targetChapterIndex
    })
    // 若期间触发了更新的预览请求，丢弃过期响应
    if (item.reqSeq !== reqId) return
    item.preview = res
    if (activeBookUid.value === item.uid) {
      activeChapterIndex.value = res.selected_chapter ? res.selected_chapter.index : 0
    }
  } catch (error) {
    if (item.reqSeq !== reqId) return
    item.preview = {
      regex_valid: false,
      regex_error: error.response?.data?.detail || error.message || '试切预览失败',
      total_chapters: 0,
      section_count: 0,
      total_chars: 0,
      exists_in_db: false,
      chapters: [],
      sections_preview: [],
      selected_chapter: null
    }
  } finally {
    if (item.reqSeq === reqId) {
      item.previewLoading = false
    }
  }
}

const runBatchPreviewQueue = async (items) => {
  previewQueueRunning.value = true
  try {
    for (const item of items) {
      // 只检查仍存在于队列里的文件
      if (!bookItems.value.some(b => b.uid === item.uid)) continue
      await runPreviewForItem(item, 0)
    }
  } finally {
    previewQueueRunning.value = false
  }
}

const handleFileAdded = async (uploadFile) => {
  const rawFile = uploadFile.raw
  if (!rawFile) return
  if (!rawFile.name.toLowerCase().endsWith('.txt')) {
    ElMessage.warning(`已忽略非 TXT 文件：${rawFile.name}`)
    return
  }

  const alreadyQueued = bookItems.value.some(
    b => b.filename === rawFile.name && b.file.size === rawFile.size
  )
  if (alreadyQueued) {
    ElMessage.info(`文件「${rawFile.name}」已在待导入列表中`)
    return
  }

  const newItem = {
    uid: `book_${uidSeq++}`,
    file: rawFile,
    filename: rawFile.name,
    novelName: stripTxtExtension(rawFile.name),
    regexPattern: '',
    previewLoading: false,
    preview: null,
    importStatus: 'idle',
    importMessage: '',
    overwritten: false,
    reqSeq: 0
  }

  bookItems.value.push(newItem)
  if (!activeBookUid.value) {
    selectBook(newItem.uid)
  }

  pendingQueueItems.push(newItem)
  if (pendingQueueTimer) clearTimeout(pendingQueueTimer)
  pendingQueueTimer = setTimeout(() => {
    const batch = pendingQueueItems.splice(0, pendingQueueItems.length)
    if (batch.length > 0) {
      runBatchPreviewQueue(batch)
    }
  }, 50)
}

const selectBook = (uid) => {
  activeBookUid.value = uid
  previewTab.value = 'chapters'
  chapterFilterText.value = ''
  chapterPage.value = 1
  sectionPage.value = 1
  const found = bookItems.value.find(b => b.uid === uid)
  activeChapterIndex.value = found?.preview?.selected_chapter?.index || 0
}

const removeBook = (uid) => {
  const idx = bookItems.value.findIndex(b => b.uid === uid)
  if (idx === -1) return
  bookItems.value.splice(idx, 1)
  if (activeBookUid.value === uid) {
    const next = bookItems.value[idx] || bookItems.value[idx - 1] || null
    activeBookUid.value = next ? next.uid : ''
    activeChapterIndex.value = next?.preview?.selected_chapter?.index || 0
  }
}

const handleClearAll = () => {
  bookItems.value = []
  activeBookUid.value = ''
  chapterFilterText.value = ''
  activeChapterIndex.value = 0
}

const isPresetSelected = (book, preset) => {
  return (book.regexPattern || '').trim() === (preset.pattern || '').trim()
}

const applyPreset = (book, pattern) => {
  if (!book) return
  book.regexPattern = pattern || ''
  book.importStatus = 'idle'
  book.importMessage = ''
  chapterPage.value = 1
  activeChapterIndex.value = 0
  runPreviewForItem(book, 0)
}

const handleRegexInput = () => {
  if (!activeBook.value) return
  activeBook.value.importStatus = 'idle'
  activeBook.value.importMessage = ''
  scheduleActivePreview()
}

const handleNameInput = () => {
  if (!activeBook.value) return
  activeBook.value.importStatus = 'idle'
  activeBook.value.importMessage = ''
  scheduleActivePreview()
}

const scheduleActivePreview = () => {
  const target = activeBook.value
  if (!target) return
  if (debounceTimer) clearTimeout(debounceTimer)
  debounceTimer = setTimeout(() => {
    chapterPage.value = 1
    runPreviewForItem(target, 0)
  }, 350)
}

const handleGlobalOptionChange = () => {
  if (!mergeShortChapters.value && previewTab.value === 'sections') {
    previewTab.value = 'chapters'
  }
  if (bookItems.value.length > 0) {
    runBatchPreviewQueue([...bookItems.value])
  }
}

const handleApplyRuleToAll = async () => {
  if (!activeBook.value) return
  const pattern = activeBook.value.regexPattern || ''
  bookItems.value.forEach(item => {
    item.regexPattern = pattern
    item.importStatus = 'idle'
    item.importMessage = ''
  })
  ElMessage.success(`已将当前规则应用到全部 ${bookItems.value.length} 本书，正在刷新预览`)
  await runBatchPreviewQueue([...bookItems.value])
}

const selectPreviewChapter = async (chapterIndex) => {
  if (!activeBook.value) return
  activeChapterIndex.value = chapterIndex
  await runPreviewForItem(activeBook.value, chapterIndex)
}

const handleStartImport = async () => {
  if (importing.value) return

  if (duplicateNamesSet.value.size > 0) {
    ElMessage.warning('待导入列表中存在重复的小说名，请先修改其中一个小说名或移出重复文件')
    return
  }

  const candidates = bookItems.value.filter(item => {
    if (!item.preview || !item.preview.regex_valid || item.preview.total_chapters === 0) return false
    if (!(item.novelName || '').trim()) return false
    if (item.preview.exists_in_db && !overwriteExisting.value) return false
    return true
  })

  if (candidates.length === 0) {
    ElMessage.warning('当前没有可导入的有效书籍')
    return
  }

  const overwriteCount = candidates.filter(c => c.preview?.exists_in_db).length
  if (overwriteCount > 0) {
    try {
      await ElMessageBox.confirm(
        `您开启了「已存在小说覆盖重导」，本次将先清除并重新导入库中已存在的 ${overwriteCount} 本小说（含其旧章节和角色绑定），确认继续？`,
        '覆盖导入确认',
        {
          confirmButtonText: '确认覆盖导入',
          cancelButtonText: '取消',
          type: 'warning'
        }
      )
    } catch {
      return
    }
  }

  importing.value = true
  importProgressPercent.value = 0
  let successCount = 0
  let skipCount = 0
  let failCount = 0

  try {
    for (let i = 0; i < candidates.length; i++) {
      const item = candidates[i]
      item.importStatus = 'importing'
      item.importMessage = ''
      importProgressText.value = `正在导入 (${i + 1}/${candidates.length})：《${item.novelName}》`
      importProgressPercent.value = Math.round((i / candidates.length) * 100)

      try {
        const res = await api.customImportNovel({
          file: item.file,
          novelName: item.novelName.trim(),
          regexPattern: item.regexPattern,
          mergeShortChapters: mergeShortChapters.value,
          overwrite: overwriteExisting.value
        })
        item.importStatus = res.status || 'success'
        item.overwritten = Boolean(res.overwritten)
        item.importMessage = res.message || ''

        if (res.status === 'success') {
          successCount += 1
          // 更新本地状态标记为已入库
          if (item.preview) {
            item.preview.exists_in_db = true
          }
        } else if (res.status === 'existed') {
          skipCount += 1
        } else {
          failCount += 1
        }
      } catch (err) {
        item.importStatus = 'error'
        item.importMessage = err.response?.data?.detail || err.message || '导入请求失败'
        failCount += 1
      }
    }

    importProgressPercent.value = 100
    importProgressText.value = `导入完成：成功 ${successCount} 本` +
      (skipCount > 0 ? `，跳过 ${skipCount} 本` : '') +
      (failCount > 0 ? `，失败 ${failCount} 本` : '')

    if (successCount > 0) {
      emit('imported')
    }
    if (failCount === 0 && skipCount === 0) {
      ElMessage.success(importProgressText.value)
    } else if (failCount > 0) {
      ElMessage.warning(importProgressText.value)
    } else {
      ElMessage.info(importProgressText.value)
    }
  } finally {
    importing.value = false
  }
}
</script>

<style scoped>
.top-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  padding: 10px 14px;
  background: #f5f7fa;
  border-radius: 6px;
  margin-bottom: 14px;
}

.toolbar-left,
.toolbar-right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.setting-pill {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  background: #fff;
  border: 1px solid #e4e7ed;
  padding: 4px 12px;
  border-radius: 20px;
}

.setting-label {
  font-size: 13px;
  color: #303133;
}

.empty-dropzone :deep(.el-upload) {
  width: 100%;
}

.empty-dropzone :deep(.el-upload-dragger) {
  width: 100%;
  padding: 60px 24px;
}

.empty-guide {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}

.empty-icon {
  font-size: 42px;
}

.empty-title {
  font-size: 16px;
  font-weight: 600;
  color: #303133;
}

.empty-desc {
  font-size: 13px;
  color: #909399;
}

.workspace-container {
  display: flex;
  gap: 14px;
  height: 64vh;
  min-height: 480px;
}

.book-list-panel {
  width: 280px;
  flex-shrink: 0;
  border: 1px solid #e4e7ed;
  border-radius: 6px;
  display: flex;
  flex-direction: column;
  background: #fafafa;
}

.panel-header {
  padding: 10px 12px;
  font-size: 13px;
  font-weight: 600;
  color: #303133;
  border-bottom: 1px solid #ebeef5;
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.sub-hint {
  font-size: 12px;
  font-weight: normal;
  color: #409eff;
}

.book-list-scroll {
  flex: 1;
  overflow-y: auto;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.book-card {
  background: #fff;
  border: 1px solid #e4e7ed;
  border-radius: 6px;
  padding: 9px 10px;
  cursor: pointer;
  transition: all 0.15s;
}

.book-card:hover {
  border-color: #409eff;
}

.book-card.is-active {
  border-color: #409eff;
  background: #ecf5ff;
}

.book-card.is-error {
  border-color: #f56c6c;
}

.book-card-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
}

.book-card-title {
  font-size: 14px;
  font-weight: 600;
  color: #303133;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.remove-btn {
  padding: 0 4px;
  flex-shrink: 0;
}

.book-card-meta {
  font-size: 12px;
  color: #909399;
  margin: 4px 0 6px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.book-card-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.detail-panel {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.rule-config-box {
  border: 1px solid #e4e7ed;
  border-radius: 6px;
  padding: 12px 14px;
  background: #fff;
}

.rule-row {
  display: flex;
  gap: 12px;
  margin-bottom: 10px;
}

.field-group {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.field-name {
  width: 240px;
  flex-shrink: 0;
}

.field-regex {
  flex: 1;
  min-width: 0;
}

.field-label-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.field-label {
  font-size: 12px;
  color: #606266;
  font-weight: 600;
}

.presets-bar {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}

.presets-title {
  font-size: 12px;
  color: #606266;
  line-height: 24px;
  flex-shrink: 0;
}

.presets-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.preset-chip {
  cursor: pointer;
  user-select: none;
}

.inline-alert {
  margin-top: 8px;
  padding: 6px 10px;
  border-radius: 4px;
  font-size: 12px;
  line-height: 1.5;
}

.inline-alert.is-danger {
  background: #fef0f0;
  color: #f56c6c;
  border: 1px solid #fde2e2;
}

.inline-alert.is-warning {
  background: #fdf6ec;
  color: #e6a23c;
  border: 1px solid #faecd8;
}

.inline-alert.is-success {
  background: #f0f9eb;
  color: #67c23a;
  border: 1px solid #e1f3d8;
}

.preview-stats-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 8px 12px;
  background: #f5f7fa;
  border-radius: 6px;
  font-size: 13px;
  color: #606266;
}

.stats-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  align-items: center;
}

.mode-note {
  color: #909399;
}

.prefix-hint {
  color: #909399;
  font-size: 12px;
  border-bottom: 1px dashed #c0c4cc;
  cursor: help;
}

.preview-split-area {
  flex: 1;
  min-height: 0;
  display: flex;
  gap: 10px;
}

.preview-list-pane,
.preview-content-pane {
  border: 1px solid #e4e7ed;
  border-radius: 6px;
  background: #fff;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.preview-list-pane {
  width: 44%;
  flex-shrink: 0;
}

.preview-content-pane {
  flex: 1;
  min-width: 0;
}

.pane-search {
  padding: 8px;
  border-bottom: 1px solid #ebeef5;
}

.pane-scroll,
.content-pane-scroll {
  flex: 1;
  overflow-y: auto;
  padding: 8px;
}

.pane-empty {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #909399;
  font-size: 13px;
  padding: 20px;
  text-align: center;
}

.chapter-row {
  padding: 8px 10px;
  border-radius: 4px;
  cursor: pointer;
  border-bottom: 1px solid #f2f6fc;
}

.chapter-row:hover {
  background: #f5f7fa;
}

.chapter-row.is-selected {
  background: #ecf5ff;
}

.chapter-row-top {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}

.chapter-idx {
  color: #909399;
  font-size: 12px;
  flex-shrink: 0;
}

.chapter-title {
  flex: 1;
  font-weight: 500;
  color: #303133;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chapter-len {
  font-size: 12px;
  color: #909399;
  flex-shrink: 0;
}

.chapter-snippet {
  margin-top: 3px;
  font-size: 12px;
  color: #909399;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pane-pagination {
  padding: 6px 8px;
  border-top: 1px solid #ebeef5;
  display: flex;
  justify-content: center;
}

.content-pane-header {
  padding: 10px 12px;
  border-bottom: 1px solid #ebeef5;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  background: #fafafa;
}

.content-title {
  font-size: 14px;
  font-weight: 600;
  color: #303133;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.content-meta {
  font-size: 12px;
  color: #909399;
  flex-shrink: 0;
}

.preview-paragraph {
  margin: 0 0 10px;
  font-size: 13px;
  line-height: 1.7;
  color: #303133;
  text-indent: 2em;
  word-break: break-word;
}

.dialog-footer-wrap {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  width: 100%;
}

.footer-status {
  flex: 1;
  text-align: left;
  font-size: 13px;
  color: #606266;
}

.progress-text {
  font-size: 13px;
  color: #409eff;
}

.footer-actions {
  display: flex;
  gap: 8px;
}
</style>

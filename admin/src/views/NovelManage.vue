<template>
  <div class="novel-manage">
    <el-card>
      <template #header>
        <div class="card-header">
          <span>章节管理</span>
          <div>
            <el-button type="primary" @click="handleCreate">添加小说</el-button>
            <el-button type="info" @click="handleBatchUpdateState" :disabled="selectedRows.length === 0">
              批量修改状态 ({{ selectedRows.length }})
            </el-button>
            <el-button type="danger" @click="handleDeleteNovelData">删除小说相关数据</el-button>
            <el-upload
              ref="uploadRef"
              :auto-upload="false"
              :multiple="true"
              accept=".txt"
              :limit="50"
              :on-change="handleFileChange"
              :on-exceed="handleExceed"
              :file-list="fileList"
              class="batch-upload"
            >
              <el-button type="success">批量上传TXT</el-button>
              <template #tip>
                <div class="el-upload__tip">支持上传多个txt文件</div>
              </template>
            </el-upload>
            <el-button type="primary" @click="handleUploadBatch">上传文件</el-button>
            <el-button type="primary" plain @click="customImportDialogVisible = true">自定义分章导入</el-button>
            <el-button type="warning" @click="handleBatchAnalyze">批量解析</el-button>
            <el-button type="success" @click="handleBatchGenerate">批量生成</el-button>
            <el-button type="primary" @click="handleShowChapterStats">小说章节对应</el-button>
          </div>
        </div>
      </template>

      <el-form :inline="true" :model="queryForm" class="query-form">
        <el-form-item label="小说名">
          <el-input v-model="queryForm.novel_name" placeholder="输入小说名" clearable />
        </el-form-item>
        <el-form-item label="状态">
          <el-select v-model="queryForm.current_state" placeholder="选择状态" clearable>
            <el-option label="已分片待解析" :value="1" />
            <el-option label="已解析待合成" :value="2" />
            <el-option label="已合成语音" :value="3" />
          </el-select>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" @click="handleQuery">查询</el-button>
          <el-button @click="handleReset">重置</el-button>
        </el-form-item>
      </el-form>

      <el-table :data="tableData" v-loading="loading" stripe @selection-change="handleSelectionChange">
        <el-table-column type="selection" width="55" />
        <el-table-column prop="id" label="ID" width="80" />
        <el-table-column prop="novel_name" label="小说名" min-width="150" />
        <el-table-column prop="chapter_names" label="章节名" min-width="200" show-overflow-tooltip />
        <el-table-column label="当前状态" width="120">
          <template #default="{ row }">
            <el-tag :type="getStateType(row.current_state)">
              {{ getStateName(row.current_state) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="创建时间" width="180">
          <template #default="{ row }">
            {{ formatDateTime(row.create_time) }}
          </template>
        </el-table-column>
        <el-table-column label="操作" width="250" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="handleEdit(row)">编辑</el-button>
            <el-button link type="warning" @click="handleShowState(row)">状态</el-button>
            <el-button link type="danger" @click="handleDelete(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>

      <div class="pagination-container">
        <div class="custom-page-size">
          <span>每页显示：</span>
          <el-input-number
            v-model="pagination.pageSize"
            :min="1"
            :max="1000"
            :step="10"
            size="small"
            controls-position="right"
            @change="handleSizeChange"
          />
          <span>条</span>
        </div>
        <el-pagination
          v-model:current-page="pagination.page"
          :page-size="pagination.pageSize"
          :total="pagination.total"
          layout="prev, pager, next"
          @current-change="handlePageChange"
        />
        <div class="pagination-info">
          共 {{ pagination.total }} 条
        </div>
      </div>
    </el-card>

    <el-dialog
      v-model="dialogVisible"
      :title="dialogTitle"
      width="600px"
      @close="handleDialogClose"
    >
      <el-form
        ref="formRef"
        :model="formData"
        :rules="formRules"
        label-width="120px"
      >
        <el-form-item label="小说名" prop="novel_name">
          <el-input v-model="formData.novel_name" placeholder="请输入小说名" />
        </el-form-item>
        <el-form-item label="章节名" prop="chapter_names">
          <el-input
            v-model="formData.chapter_names"
            type="textarea"
            :rows="3"
            placeholder="请输入章节名"
          />
        </el-form-item>
        <el-form-item label="分片数据" prop="section_data_json">
          <el-input
            v-model="formData.section_data_json"
            type="textarea"
            :rows="4"
            placeholder="请输入分片数据"
          />
        </el-form-item>
        <el-form-item label="解析后数据" prop="after_analysis_data_json">
          <el-input
            v-model="formData.after_analysis_data_json"
            type="textarea"
            :rows="4"
            placeholder="请输入解析后数据"
          />
        </el-form-item>
        <el-form-item label="当前状态" prop="current_state">
          <el-select v-model="formData.current_state" placeholder="选择状态">
            <el-option label="已分片待解析" :value="1" />
            <el-option label="已解析待合成" :value="2" />
            <el-option label="已合成语音" :value="3" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" @click="handleSubmit">确定</el-button>
      </template>
    </el-dialog>

    <!-- 状态消息对话框 -->
    <el-dialog
      v-model="stateDialogVisible"
      title="状态消息"
      width="600px"
    >
      <el-input
        v-model="stateMessage"
        type="textarea"
        :rows="10"
        readonly
        placeholder="暂无消息..."
        style="font-family: monospace; font-size: 12px;"
      />
      <template #footer>
        <el-button @click="handleClearState">清空</el-button>
        <el-button type="primary" @click="stateDialogVisible = false">关闭</el-button>
      </template>
    </el-dialog>

    <!-- 批量生成对话框 -->
    <el-dialog
      v-model="generateDialogVisible"
      title="批量生成小说"
      :width="generateForm.sequential_mode ? '780px' : '600px'"
      @close="handleGenerateDialogClose"
    >
      <el-alert
        v-if="batchGenerateStatusInfo?.running || batchGenerateStatusInfo?.scheduler_running"
        type="info"
        :closable="false"
        show-icon
        style="margin-bottom: 16px;"
      >
        <template #title>
          <span v-if="batchGenerateStatusInfo?.running">
            后台批量生成进行中：
            <template v-if="batchGenerateStatusInfo.total_novels > 1">
              第 {{ batchGenerateStatusInfo.current_novel_index || 1 }}/{{ batchGenerateStatusInfo.total_novels }} 本《{{ batchGenerateStatusInfo.current_novel }}》
            </template>
            <template v-else-if="batchGenerateStatusInfo.current_novel">
              {{ batchGenerateStatusInfo.current_novel }}
            </template>
            （已完成 {{ batchGenerateStatusInfo.completed_chapters }}/{{ batchGenerateStatusInfo.total_chapters }} 章，成功 {{ batchGenerateStatusInfo.success_count }}，失败 {{ batchGenerateStatusInfo.fail_count }}）
          </span>
          <span v-else>
            当前有定时/看门狗音频生成任务正在后台运行（{{ batchGenerateStatusInfo?.scheduler_job_id || '运行中' }}）
          </span>
        </template>
      </el-alert>

      <el-form :model="generateForm" label-width="140px">
        <el-form-item label="按导入顺序批量生成">
          <el-switch v-model="generateForm.generate_all" @change="handleGenerateAllChange" />
          <div style="color: #909399; font-size: 12px; line-height: 1.5; margin-top: 4px; width: 100%;">
            勾选后按创建时间升序生成所有 current_state=2 的小说章节，每次生成数量由"章节数"决定
          </div>
        </el-form-item>
        <el-form-item label="按顺序生成小说">
          <el-switch v-model="generateForm.sequential_mode" @change="handleSequentialModeChange" />
          <div style="color: #909399; font-size: 12px; line-height: 1.5; margin-top: 4px; width: 100%;">
            打开后可选择第 1 本小说，再打开行右侧"下一本"开关可无限追加小说；后台将先对第 1 本多线程生成，完成后再生成第 2 本、第 3 本
          </div>
        </el-form-item>
        <el-form-item label="顺序生成列表" required v-if="generateForm.sequential_mode">
          <div class="sequential-novels-container">
            <div
              v-for="(item, index) in generateForm.sequential_novels"
              :key="item.key"
              class="sequential-novel-row"
            >
              <el-tag size="small" type="primary" effect="plain" class="seq-index-tag">
                第 {{ index + 1 }} 本
              </el-tag>
              <el-select
                v-model="item.novel_name"
                placeholder="请搜索并选择小说"
                filterable
                clearable
                class="seq-novel-select"
                @change="(val) => handleSequentialNovelChange(index, val)"
              >
                <el-option
                  v-for="name in novelNamesList"
                  :key="name"
                  :label="name"
                  :value="name"
                  :disabled="isNovelSelectedElsewhere(name, index)"
                />
              </el-select>
              <el-tag
                v-if="item.novel_name"
                size="small"
                :type="item.max_chapters > 0 ? 'success' : 'warning'"
                class="seq-count-tag"
              >
                {{ item.loading ? '统计中...' : `${item.max_chapters ?? 0} 章` }}
              </el-tag>
              <div class="seq-row-actions">
                <el-button
                  link
                  type="primary"
                  size="small"
                  :disabled="index === 0"
                  @click="moveSequentialNovel(index, -1)"
                >
                  上移
                </el-button>
                <el-button
                  link
                  type="primary"
                  size="small"
                  :disabled="index === generateForm.sequential_novels.length - 1"
                  @click="moveSequentialNovel(index, 1)"
                >
                  下移
                </el-button>
                <el-button
                  link
                  type="danger"
                  size="small"
                  :disabled="generateForm.sequential_novels.length <= 1"
                  @click="removeSequentialNovel(index)"
                >
                  删除
                </el-button>
              </div>
              <div class="seq-next-switch">
                <span class="seq-next-label">下一本</span>
                <el-switch
                  v-model="item.open_next"
                  size="small"
                  @change="(val) => handleSequentialRowSwitch(index, val)"
                />
              </div>
            </div>
            <div class="seq-summary-tip">
              已配置 {{ generateForm.sequential_novels.length }} 行顺序队列，打开右侧"下一本"开关可继续追加下一行
            </div>
          </div>
        </el-form-item>
        <el-form-item label="选择小说" required v-if="!generateForm.generate_all && !generateForm.sequential_mode">
          <el-select
            v-model="generateForm.novel_name"
            placeholder="请选择小说"
            filterable
            style="width: 100%"
            @change="handleNovelNameChange"
          >
            <el-option
              v-for="name in novelNamesList"
              :key="name"
              :label="name"
              :value="name"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="线程数" required>
          <el-input-number
            v-model="generateForm.thread_count"
            :min="1"
            :max="32"
            style="width: 100%"
          />
          <GpuResourceEstimate
            :thread-count="generateForm.thread_count"
            :chapter-count="generateForm.chapter_count"
            :gpu-info="gpuInfo"
          />
        </el-form-item>
        <el-form-item label="章节数" required>
          <el-input-number
            v-model="generateForm.chapter_count"
            :min="1"
            :max="generateForm.max_chapter_count || 9999"
            style="width: 100%"
            @change="handleChapterCountManualChange"
          />
          <el-button
            type="text"
            style="margin-left: 10px;"
            @click="handleSetMaxChapter"
            :disabled="!generateForm.max_chapter_count"
          >
            最大: {{ generateForm.max_chapter_count ?? '—' }}
          </el-button>
          <div
            v-if="generateForm.sequential_mode"
            style="color: #909399; font-size: 12px; line-height: 1.5; margin-top: 4px; width: 100%;"
          >
            顺序模式下默认自动汇总所选小说的全部待生成章节数；前一本生成完后再自动开始下一本
          </div>
        </el-form-item>
        <el-form-item label="429超限自动换模型">
          <el-switch v-model="batchForm.auto_switch_on_429" @change="handleBatch429SwitchChange" />
          <div style="color: #909399; font-size: 12px; line-height: 1.5; margin-top: 4px; width: 100%;">
            开启后，若某模型出现 OpenCode 429 用量超限，本轮接下来所有章节和重试请求都将顺延切换至下一个备用模型，直到全部试完为止（不会改动系统默认主模型）。
          </div>
          <div v-if="batchForm.auto_switch_on_429" style="width: 100%; margin-top: 6px;">
            <div
              v-if="batchRateLimitModels.length > 0"
              style="display: flex; align-items: center; flex-wrap: wrap; gap: 5px; font-size: 12px; color: #606266;"
            >
              <span>本轮切换链：</span>
              <el-tag size="small" type="info">{{ batchPrimaryModel || '主模型' }}</el-tag>
              <template v-for="(m, idx) in batchRateLimitModels" :key="m">
                <span>→</span>
                <el-tag size="small" type="warning">{{ idx + 1 }}. {{ m }}</el-tag>
              </template>
            </div>
            <el-alert
              v-else
              type="warning"
              :closable="false"
              show-icon
              style="padding: 6px 10px;"
            >
              <template #title>
                <span style="font-size: 12px;">
                  系统设置中的「429用量超限切换模型」当前为空，超限时将不会切换模型。
                  <el-button link type="primary" size="small" @click="goToSettingsFromBatch">去系统设置填写</el-button>
                </span>
              </template>
            </el-alert>
          </div>
        </el-form-item>
        <el-form-item label="完成后自动关机">
          <el-switch v-model="generateForm.auto_shutdown" />
          <div style="color: #909399; font-size: 12px; line-height: 1.5; margin-top: 4px; width: 100%;">
            开启后，本次批量生成任务完成时将自动触发系统关机（预留60秒缓冲）
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="generateDialogVisible = false">取消</el-button>
        <el-button
          type="primary"
          :loading="generateSubmitting"
          :disabled="Boolean(batchGenerateStatusInfo?.running || batchGenerateStatusInfo?.scheduler_running)"
          @click="handleGenerateSubmit"
        >
          开始生成
        </el-button>
      </template>
    </el-dialog>

    <!-- 小说章节对应对话框 -->
    <el-dialog
      v-model="chapterStatsDialogVisible"
      title="小说章节对应"
      width="800px"
    >
      <el-table :data="chapterStatsData" border style="width: 100%">
        <el-table-column prop="novel_name" label="小说名" width="200" />
        <el-table-column prop="stored_chapter_count" label="数据库储存的章节数" width="200" />
        <el-table-column prop="last_chapter_name" label="最后一章的章节" />
      </el-table>
    </el-dialog>

    <!-- 批量解析对话框 -->
    <el-dialog
      v-model="batchDialogVisible"
      title="批量解析小说"
      width="600px"
    >
      <el-form :model="batchForm" label-width="140px">
        <el-form-item label="按导入顺序全部解析">
          <el-switch v-model="batchForm.parse_all" @change="handleBatchParseAllChange" />
          <div style="color: #909399; font-size: 12px; line-height: 1.5; margin-top: 4px; width: 100%;">
            勾选后按创建时间升序解析所有 current_state=1 的小说章节，每次解析数量由"章节数"决定
          </div>
        </el-form-item>
        <el-form-item label="选择小说" required v-if="!batchForm.parse_all">
          <el-select
            v-model="batchForm.novel_name"
            placeholder="请选择小说"
            filterable
            style="width: 100%"
            @change="handleBatchNovelNameChange"
          >
            <el-option
              v-for="name in availableBatchAnalyzeNovels"
              :key="name"
              :label="name"
              :value="name"
            />
          </el-select>
          <span v-if="availableBatchAnalyzeNovels.length === 0" style="color: #909399; font-size: 12px; margin-top: 5px;">
            暂无待解析的小说（所有小说章节都已解析）
          </span>
        </el-form-item>
        <el-form-item label="线程数" required>
          <el-input-number
            v-model="batchForm.thread_count"
            :min="1"
            style="width: 100%"
          />
        </el-form-item>
        <el-form-item label="章节数" required>
          <el-input-number
            v-model="batchForm.chapter_count"
            :min="1"
            :max="batchForm.max_chapter_count || 9999"
            style="width: 100%"
          />
          <el-button
            type="text"
            style="margin-left: 10px;"
            @click="handleSetMaxBatchChapter"
            :disabled="!batchForm.max_chapter_count"
          >
            最大: {{ batchForm.max_chapter_count ?? '—' }}
          </el-button>
        </el-form-item>
        <el-form-item label="429超限自动换模型">
          <el-switch v-model="batchForm.auto_switch_on_429" @change="handleBatch429SwitchChange" />
          <div style="color: #909399; font-size: 12px; line-height: 1.5; margin-top: 4px; width: 100%;">
            开启后，若某模型出现 OpenCode 429 用量超限，本轮接下来所有章节和重试请求都将顺延切换至下一个备用模型，直到全部试完为止（不会改动系统默认主模型）。
          </div>
          <div v-if="batchForm.auto_switch_on_429" style="width: 100%; margin-top: 6px;">
            <div
              v-if="batchRateLimitModels.length > 0"
              style="display: flex; align-items: center; flex-wrap: wrap; gap: 5px; font-size: 12px; color: #606266;"
            >
              <span>本轮切换链：</span>
              <el-tag size="small" type="info">{{ batchPrimaryModel || '主模型' }}</el-tag>
              <template v-for="(m, idx) in batchRateLimitModels" :key="m">
                <span>→</span>
                <el-tag size="small" type="warning">{{ idx + 1 }}. {{ m }}</el-tag>
              </template>
            </div>
            <el-alert
              v-else
              type="warning"
              :closable="false"
              show-icon
              style="padding: 6px 10px;"
            >
              <template #title>
                <span style="font-size: 12px;">
                  系统设置中的「429用量超限切换模型」当前为空，超限时将不会切换模型。
                  <el-button link type="primary" size="small" @click="goToSettingsFromBatch">去系统设置填写</el-button>
                </span>
              </template>
            </el-alert>
          </div>
        </el-form-item>
        <el-form-item label="完成后自动关机">
          <el-switch v-model="batchForm.auto_shutdown" />
          <div style="color: #909399; font-size: 12px; line-height: 1.5; margin-top: 4px; width: 100%;">
            开启后，本次批量解析任务完成时将自动触发系统关机（预留60秒缓冲）
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="batchDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="handleBatchSubmit">开始解析</el-button>
      </template>
    </el-dialog>

    <!-- 批量修改状态对话框 -->
    <el-dialog
      v-model="batchStateDialogVisible"
      title="批量修改小说状态"
      width="600px"
    >
      <el-form :model="batchStateForm" label-width="140px">
        <el-form-item label="当前状态">
          <el-tag :type="getStateType(batchStateForm.current_state)" size="large">
            {{ getStateName(batchStateForm.current_state) }}
          </el-tag>
        </el-form-item>
        <el-form-item label="修改为" required>
          <el-select
            v-model="batchStateForm.new_state"
            placeholder="请选择新状态"
            style="width: 100%"
          >
            <el-option
              v-for="state in availableStates"
              :key="state.value"
              :label="state.label"
              :value="state.value"
              :disabled="state.value === 1"
            />
          </el-select>
        </el-form-item>
        <el-alert
          v-if="batchStateForm.new_state === 1"
          title="降级操作警告"
          type="warning"
          :closable="false"
          show-icon
          style="margin-top: 20px;"
        >
          <template #default>
            <div style="font-size: 14px; line-height: 1.6;">
              <p><strong>降级操作说明：</strong></p>
              <ul style="margin: 10px 0; padding-left: 20px;">
                <li>选中的 {{ selectedRows.length }} 条小说数据的 <code>after_analysis_data_json</code> 字段将置为空</li>
                <li>roles 表中对应小说名的角色数据的 <code>chapter_count</code> 将减少 {{ selectedRows.length }}</li>
              </ul>
            </div>
          </template>
        </el-alert>
        <el-alert
          v-if="batchStateForm.new_state === 3"
          title="升级操作说明"
          type="success"
          :closable="false"
          show-icon
          style="margin-top: 20px;"
        >
          <template #default>
            <div style="font-size: 14px; line-height: 1.6;">
              <p>选中的 {{ selectedRows.length }} 条小说数据将直接升级为"已合成语音"状态。</p>
            </div>
          </template>
        </el-alert>
      </el-form>
      <template #footer>
        <el-button @click="batchStateDialogVisible = false">取消</el-button>
        <el-button
          type="primary"
          @click="handleConfirmBatchUpdate"
          :disabled="!batchStateForm.new_state"
          :loading="batchStateLoading"
        >
          确认修改
        </el-button>
      </template>
    </el-dialog>

    <!-- 删除小说相关数据对话框 -->
    <el-dialog
      v-model="deleteDialogVisible"
      title="删除小说相关数据"
      width="600px"
    >
      <el-form :model="deleteForm" label-width="140px">
        <el-form-item label="选择小说" required>
          <el-select
            v-model="deleteForm.novel_name"
            placeholder="请选择要删除的小说"
            filterable
            style="width: 100%"
            clearable
            @clear="handleClearDeleteForm"
          >
            <el-option
              v-for="name in novelNamesList"
              :key="name"
              :label="name"
              :value="name"
            />
          </el-select>
        </el-form-item>
        <el-alert
          v-if="deleteForm.novel_name"
          title="危险操作警告"
          type="error"
          :closable="false"
          show-icon
          style="margin-top: 20px;"
        >
          <template #default>
            <div style="font-size: 14px; line-height: 1.6;">
              <p><strong>这将删除以下所有相关数据：</strong></p>
              <ul style="margin: 10px 0; padding-left: 20px;">
                <li>novel_names 表中该小说的记录</li>
                <li>novels 表中该小说的所有章节数据（原始数据、解析数据）</li>
                <li>roles 表中该小说的所有角色数据</li>
              </ul>
              <p style="color: #f56c6c; font-weight: bold;">此操作不可逆，请谨慎操作！</p>
            </div>
          </template>
        </el-alert>
      </el-form>
      <template #footer>
        <el-button @click="deleteDialogVisible = false">取消</el-button>
        <el-button
          type="danger"
          @click="handleConfirmDelete"
          :disabled="!deleteForm.novel_name"
          :loading="deleteLoading"
        >
          确认删除
        </el-button>
      </template>
    </el-dialog>

    <CustomNovelImportDialog
      v-model="customImportDialogVisible"
      @imported="handleCustomImported"
    />
  </div>
</template>

<script setup>
import { ref, reactive, onMounted, onBeforeUnmount } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '@/api'
import GpuResourceEstimate from '@/components/GpuResourceEstimate.vue'
import CustomNovelImportDialog from '@/components/CustomNovelImportDialog.vue'

const router = useRouter()

const loading = ref(false)
const tableData = ref([])
const dialogVisible = ref(false)
const dialogTitle = ref('添加小说')
const formRef = ref(null)
const uploadRef = ref(null)
const fileList = ref([])
const batchDialogVisible = ref(false)
const customImportDialogVisible = ref(false)
const novelNamesList = ref([])

const selectedRows = ref([])
const batchStateDialogVisible = ref(false)
const batchStateLoading = ref(false)
const batchStateForm = reactive({
  current_state: null,
  new_state: null
})
const availableStates = ref([
  { value: 2, label: '已解析待合成' },
  { value: 3, label: '已合成语音' }
])

const deleteDialogVisible = ref(false)
const deleteLoading = ref(false)
const deleteForm = reactive({
  novel_name: ''
})

const stateDialogVisible = ref(false)
const stateMessage = ref('')

const generateDialogVisible = ref(false)
const generateSubmitting = ref(false)
const sequentialChapterManual = ref(false)
const batchGenerateStatusInfo = ref(null)
let batchStatusPollTimer = null
let sequentialRowSeed = 1
const createSequentialRow = () => ({
  key: sequentialRowSeed++,
  novel_name: '',
  max_chapters: null,
  loading: false,
  open_next: false
})
const gpuInfo = ref(null)
const generateForm = reactive({
  novel_name: '',
  chapter_count: 1,
  thread_count: 1,
  max_chapter_count: null,
  generate_all: false,
  sequential_mode: false,
  sequential_novels: [createSequentialRow()],
  auto_shutdown: false
})

const chapterStatsDialogVisible = ref(false)
const chapterStatsData = ref([])

const batchForm = reactive({
  parse_all: false,
  novel_name: '',
  thread_count: 1,
  chapter_count: 1,
  max_chapter_count: null,
  auto_shutdown: false,
  auto_switch_on_429: false
})

const batchPrimaryModel = ref('')
const batchRateLimitModels = ref([])
const BATCH_429_STORAGE_KEY = 'lively_batch_parse_auto_switch_429'

const availableBatchAnalyzeNovels = ref([])

const queryForm = reactive({
  novel_name: '',
  current_state: null
})

const pagination = reactive({
  page: 1,
  pageSize: 10,
  total: 0
})

const formData = reactive({
  id: null,
  novel_name: '',
  chapter_names: '',
  section_data_json: '',
  after_analysis_data_json: '',
  current_state: 1
})

const formRules = {
  novel_name: [
    { required: true, message: '请输入小说名', trigger: 'blur' }
  ],
  chapter_names: [
    { required: true, message: '请输入章节名', trigger: 'blur' }
  ],
  section_data_json: [
    { required: true, message: '请输入分片数据', trigger: 'blur' }
  ],
  current_state: [
    { required: true, message: '请选择状态', trigger: 'change' }
  ]
}

const getStateType = (state) => {
  const types = { 1: 'info', 2: 'warning', 3: 'success' }
  return types[state] || 'info'
}

const getStateName = (state) => {
  const names = { 1: '已分片待解析', 2: '已解析待合成', 3: '已合成语音' }
  return names[state] || '未知'
}

const formatDateTime = (dateTime) => {
  if (!dateTime) return ''
  const date = new Date(dateTime)
  return date.toLocaleString('zh-CN')
}

const loadData = async () => {
  loading.value = true
  try {
    const params = {
      skip: (pagination.page - 1) * pagination.pageSize,
      limit: pagination.pageSize,
      order_by_create_time_desc: true
    }
    if (queryForm.novel_name) {
      params.novel_name = queryForm.novel_name
    }
    if (queryForm.current_state) {
      params.current_state = queryForm.current_state
    }

    const data = await api.getNovels(params)
    tableData.value = data

    const summary = await api.getNovelsSummary()
    pagination.total = summary.total_novels
  } catch (error) {
    console.error('加载数据失败:', error)
  } finally {
    loading.value = false
  }
}

const handleQuery = () => {
  pagination.page = 1
  loadData()
}

const handleReset = () => {
  queryForm.novel_name = ''
  queryForm.current_state = null
  handleQuery()
}

const handleSizeChange = (size) => {
  pagination.pageSize = size
  loadData()
}

const handlePageChange = (page) => {
  pagination.page = page
  loadData()
}

const handleSelectionChange = (selection) => {
  selectedRows.value = selection
}

const handleBatchUpdateState = () => {
  if (selectedRows.value.length === 0) {
    ElMessage.warning('请先选择要修改的小说')
    return
  }

  // 检查所有选中小说的状态是否相同
  const states = [...new Set(selectedRows.value.map(row => row.current_state))]

  // 如果状态不相同，不允许修改
  if (states.length !== 1) {
    ElMessage.warning('所选小说的状态不同，无法批量修改，请选择状态相同的小说')
    return
  }

  // 如果状态是1，不允许修改
  if (states[0] === 1) {
    ElMessage.warning('状态为"已分片待解析"的小说不允许修改状态')
    return
  }

  batchStateForm.current_state = states[0]
  batchStateForm.new_state = null
  batchStateDialogVisible.value = true
}

const handleConfirmBatchUpdate = async () => {
  if (!batchStateForm.new_state) {
    ElMessage.warning('请选择要修改的状态')
    return
  }

  try {
    batchStateLoading.value = true

    const novelIds = selectedRows.value.map(row => row.id)

    await api.batchUpdateNovelsState({
      novel_ids: novelIds,
      new_state: batchStateForm.new_state
    })

    ElMessage.success(`成功修改 ${novelIds.length} 条小说数据的状态`)
    batchStateDialogVisible.value = false
    selectedRows.value = []

    // 刷新数据
    await loadData()
  } catch (error) {
    console.error('批量修改状态失败:', error)
    ElMessage.error('批量修改状态失败: ' + (error.message || '未知错误'))
  } finally {
    batchStateLoading.value = false
  }
}

const handleCreate = () => {
  dialogTitle.value = '添加小说'
  resetForm()
  dialogVisible.value = true
}

const handleEdit = (row) => {
  dialogTitle.value = '编辑小说'
  Object.assign(formData, {
    id: row.id,
    novel_name: row.novel_name,
    chapter_names: row.chapter_names || '',
    section_data_json: row.section_data_json || '',
    after_analysis_data_json: row.after_analysis_data_json || '',
    current_state: row.current_state
  })
  dialogVisible.value = true
}

const handleDelete = async (row) => {
  try {
    await ElMessageBox.confirm(
      `确定要删除小说"${row.novel_name}"吗?`,
      '提示',
      {
        confirmButtonText: '确定',
        cancelButtonText: '取消',
        type: 'warning'
      }
    )
    await api.deleteNovel(row.id)
    ElMessage.success('删除成功')
    loadData()
  } catch (error) {
    if (error !== 'cancel') {
      console.error('删除失败:', error)
    }
  }
}

const handleSubmit = async () => {
  if (!formRef.value) return

  await formRef.value.validate(async (valid) => {
    if (valid) {
      try {
        if (formData.id) {
          await api.updateNovel(formData.id, formData)
          ElMessage.success('更新成功')
        } else {
          await api.createNovel(formData)
          ElMessage.success('创建成功')
        }
        dialogVisible.value = false
        loadData()
      } catch (error) {
        console.error('操作失败:', error)
      }
    }
  })
}

const handleDialogClose = () => {
  resetForm()
  formRef.value?.resetFields()
}

const resetForm = () => {
  Object.assign(formData, {
    id: null,
    novel_name: '',
    chapter_names: '',
    section_data_json: '',
    after_analysis_data_json: '',
    current_state: 1
  })
}

const handleFileChange = async (file, files) => {
  const rawFile = file.raw
  if (!rawFile) return

  if (!rawFile.name.endsWith('.txt')) {
    ElMessage.error('只能上传 TXT 文件')
    uploadRef.value.handleRemove(file)
    return
  }

  fileList.value = files
}

const handleExceed = (files, uploadFiles) => {
  ElMessage.warning(`当前限制选择 50 个文件，本次选择了 ${files.length} 个文件，共选择了 ${files.length + uploadFiles.length} 个文件`)
}

const handleUploadBatch = async () => {
  if (!fileList.value || fileList.value.length === 0) {
    ElMessage.warning('请先选择要上传的文件')
    return
  }

  try {
    loading.value = true
    const files = fileList.value.map(item => item.raw)

    const response = await api.uploadNovelsBatch(files)

    // 构建提示信息
    let message = ''
    if (response.success_count > 0) {
      message += `成功上传 ${response.success_count} 个文件`
    }

    if (response.existed_count > 0) {
      if (message) {
        message += '\n'
      }
      message += `⚠️ 跳过 ${response.existed_count} 个已存在的小说:\n${response.existed_novels.join('\n')}`
      ElMessage.warning(message)
    } else if (response.success_count > 0) {
      ElMessage.success(message)
    }

    if (response.error_count > 0) {
      ElMessage.error(`${response.error_count} 个文件处理失败`)
    }

    fileList.value = []
    loadData()
  } catch (error) {
    console.error('上传失败:', error)
    ElMessage.error('上传失败: ' + (error.message || '未知错误'))
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  loadData()
  loadNovelNames()
})

const handleCustomImported = () => {
  loadData()
  loadNovelNames()
}

const loadNovelNames = async () => {
  try {
    const names = await api.getNovelNamesList()
    novelNamesList.value = names
  } catch (error) {
    console.error('加载小说列表失败:', error)
  }
}

const handleBatch429SwitchChange = (val) => {
  try {
    localStorage.setItem(BATCH_429_STORAGE_KEY, val ? '1' : '0')
  } catch {
    // 忽略本地存储异常
  }
}

const goToSettingsFromBatch = () => {
  batchDialogVisible.value = false
  router.push('/settings')
}

const handleBatchAnalyze = async () => {
  batchForm.parse_all = false
  batchForm.novel_name = ''
  batchForm.chapter_count = 1
  batchForm.max_chapter_count = null
  batchForm.auto_shutdown = false

  // 同步读取系统设置中的 429 切换模型列表与记住的开关状态
  const [_, settingsData] = await Promise.all([
    loadAvailableBatchAnalyzeNovels(),
    api.getSettings().catch(() => null)
  ])

  let rememberedSwitch = false
  try {
    const cached = localStorage.getItem(BATCH_429_STORAGE_KEY)
    if (cached === '1' || cached === '0') {
      rememberedSwitch = cached === '1'
    } else if (settingsData) {
      rememberedSwitch = Boolean(settingsData.batch_parse_auto_switch_429)
    }
  } catch {
    rememberedSwitch = Boolean(settingsData?.batch_parse_auto_switch_429)
  }

  if (settingsData) {
    batchPrimaryModel.value = settingsData.model_name || ''
    const rawList = String(settingsData.rate_limit_retry_models || '').replace(/，/g, ',')
    const seen = new Set()
    const cleanList = []
    rawList.split(',').forEach(part => {
      const m = part.trim()
      if (m && m !== batchPrimaryModel.value && !seen.has(m)) {
        seen.add(m)
        cleanList.push(m)
      }
    })
    batchRateLimitModels.value = cleanList
  } else {
    batchPrimaryModel.value = ''
    batchRateLimitModels.value = []
  }

  batchForm.auto_switch_on_429 = rememberedSwitch
  batchDialogVisible.value = true
}

const handleBatchParseAllChange = async (parseAll) => {
  if (parseAll) {
    try {
      const pendingCount = await api.getPendingParseCount()
      batchForm.max_chapter_count = pendingCount
      batchForm.chapter_count = 1
    } catch (error) {
      console.error('获取全部待解析章节数失败:', error)
      batchForm.max_chapter_count = null
    }
  } else {
    await handleBatchNovelNameChange(batchForm.novel_name)
  }
}

const loadAvailableBatchAnalyzeNovels = async () => {
  try {
    const names = await api.getNovelNamesList()
    // 过滤出有待解析章节（状态=1）的小说
    const available = []
    for (const name of names) {
      const pendingCount = await api.getPendingParseCount(name)
      if (pendingCount > 0) {
        available.push(name)
      }
    }
    availableBatchAnalyzeNovels.value = available
  } catch (error) {
    console.error('加载待解析小说列表失败:', error)
    availableBatchAnalyzeNovels.value = []
  }
}

const handleBatchNovelNameChange = async (novelName) => {
  if (!novelName) {
    batchForm.max_chapter_count = null
    batchForm.chapter_count = 1
    return
  }

  try {
    const pendingCount = await api.getPendingParseCount(novelName)
    batchForm.max_chapter_count = pendingCount
    batchForm.chapter_count = 1
  } catch (error) {
    console.error('获取待解析章节数失败:', error)
    batchForm.max_chapter_count = null
  }
}

const handleSetMaxBatchChapter = () => {
  if (batchForm.max_chapter_count) {
    batchForm.chapter_count = batchForm.max_chapter_count
  }
}

const handleBatchSubmit = async () => {
  if (!batchForm.parse_all && !batchForm.novel_name) {
    ElMessage.warning('请选择小说或开启按导入顺序全部解析')
    return
  }
  if (batchForm.max_chapter_count === 0) {
    ElMessage.warning('当前没有待解析的章节')
    return
  }

  try {
    batchDialogVisible.value = false

    const res = await api.batchAnalyzeNovel(
      batchForm.parse_all ? '' : batchForm.novel_name,
      batchForm.thread_count,
      batchForm.chapter_count,
      batchForm.parse_all,
      batchForm.auto_shutdown,
      batchForm.auto_switch_on_429
    )

    if (res?.rate_limit_exhausted) {
      ElMessage.warning('429 用量超限且设置中的全部模型均已用尽，已停止剩余待解析章节')
    } else {
      ElMessage.success('批量解析任务已提交')
    }
    if (res?.shutdown_triggered || batchForm.auto_shutdown) {
      window.dispatchEvent(new CustomEvent('check-shutdown-status'))
    }
  } catch (error) {
    console.error('批量解析失败:', error)
  }
}

const handleShowState = async (row) => {
  stateDialogVisible.value = true
  stateMessage.value = '正在获取状态信息...'

  try {
    const response = await api.getNovelState(row.id)
    stateMessage.value = response.message || JSON.stringify(response, null, 2)
  } catch (error) {
    stateMessage.value = `获取状态失败: ${error.message || '未知错误'}`
  }
}

const handleClearState = () => {
  stateMessage.value = ''
}

const loadGpuInfo = async () => {
  try {
    gpuInfo.value = await api.getTtsGpuInfo()
  } catch (error) {
    console.error('获取GPU资源信息失败:', error)
  }
}

const stopBatchStatusPolling = () => {
  if (batchStatusPollTimer) {
    clearInterval(batchStatusPollTimer)
    batchStatusPollTimer = null
  }
}

const refreshBatchGenerateStatus = async () => {
  try {
    batchGenerateStatusInfo.value = await api.getBatchGenerateStatus()
  } catch (error) {
    console.error('获取批量生成状态失败:', error)
  }
}

onBeforeUnmount(() => {
  stopBatchStatusPolling()
})

const handleBatchGenerate = () => {
  generateForm.generate_all = false
  generateForm.sequential_mode = false
  generateForm.sequential_novels = [createSequentialRow()]
  generateForm.novel_name = ''
  generateForm.chapter_count = 1
  generateForm.max_chapter_count = null
  generateForm.auto_shutdown = false
  sequentialChapterManual.value = false
  generateDialogVisible.value = true
  loadNovelNames()
  loadGpuInfo()
  refreshBatchGenerateStatus()
  stopBatchStatusPolling()
  batchStatusPollTimer = setInterval(refreshBatchGenerateStatus, 2500)
}

const handleGenerateDialogClose = () => {
  stopBatchStatusPolling()
}

const syncSequentialRowSwitches = () => {
  const list = generateForm.sequential_novels
  list.forEach((row, idx) => {
    row.open_next = idx < list.length - 1
  })
}

const syncSequentialChapterStats = () => {
  if (!generateForm.sequential_mode) return
  const list = generateForm.sequential_novels
  const selectedRows = list.filter(row => Boolean(row.novel_name))
  const totalPending = selectedRows.reduce((sum, row) => sum + (Number(row.max_chapters) || 0), 0)
  generateForm.max_chapter_count = selectedRows.length > 0 ? totalPending : null

  if (!sequentialChapterManual.value) {
    generateForm.chapter_count = totalPending > 0 ? totalPending : 1
  } else if (totalPending > 0 && generateForm.chapter_count > totalPending) {
    generateForm.chapter_count = totalPending
  }
}

const isNovelSelectedElsewhere = (name, currentIndex) => {
  return generateForm.sequential_novels.some(
    (row, idx) => idx !== currentIndex && row.novel_name === name
  )
}

const handleGenerateAllChange = async (generateAll) => {
  if (generateAll) {
    generateForm.sequential_mode = false
    sequentialChapterManual.value = false
    try {
      const maxCount = await api.getMaxChapterCount()
      generateForm.max_chapter_count = maxCount
      generateForm.chapter_count = 1
    } catch (error) {
      console.error('获取全部待生成章节数失败:', error)
      generateForm.max_chapter_count = null
    }
  } else if (!generateForm.sequential_mode) {
    await handleNovelNameChange(generateForm.novel_name)
  }
}

const handleSequentialModeChange = async (sequential) => {
  if (sequential) {
    generateForm.generate_all = false
    sequentialChapterManual.value = false
    if (!generateForm.sequential_novels || generateForm.sequential_novels.length === 0) {
      generateForm.sequential_novels = [createSequentialRow()]
    }
    syncSequentialRowSwitches()
    syncSequentialChapterStats()
  } else if (!generateForm.generate_all) {
    await handleNovelNameChange(generateForm.novel_name)
  }
}

const handleSequentialRowSwitch = (index, opened) => {
  const list = generateForm.sequential_novels
  if (opened) {
    if (index === list.length - 1) {
      list.push(createSequentialRow())
    }
    syncSequentialRowSwitches()
  } else {
    if (index < list.length - 1) {
      list.splice(index + 1)
    }
    syncSequentialRowSwitches()
    syncSequentialChapterStats()
  }
}

const handleSequentialNovelChange = async (index, novelName) => {
  const item = generateForm.sequential_novels[index]
  if (!item) return

  const targetName = (novelName || '').trim()
  if (!targetName) {
    item.novel_name = ''
    item.max_chapters = null
    item.loading = false
    syncSequentialChapterStats()
    return
  }

  item.novel_name = targetName
  item.loading = true
  try {
    const maxCount = await api.getMaxChapterCount(targetName)
    if (item.novel_name !== targetName) return
    item.max_chapters = Number(maxCount) || 0
  } catch (error) {
    console.error('获取小说待生成章节数失败:', error)
    if (item.novel_name === targetName) {
      item.max_chapters = null
    }
  } finally {
    if (item.novel_name === targetName) {
      item.loading = false
      syncSequentialChapterStats()
    }
  }
}

const moveSequentialNovel = (index, direction) => {
  const list = generateForm.sequential_novels
  const targetIndex = index + direction
  if (targetIndex < 0 || targetIndex >= list.length) return
  const [moved] = list.splice(index, 1)
  list.splice(targetIndex, 0, moved)
  syncSequentialRowSwitches()
}

const removeSequentialNovel = (index) => {
  const list = generateForm.sequential_novels
  if (list.length <= 1) return
  list.splice(index, 1)
  syncSequentialRowSwitches()
  syncSequentialChapterStats()
}

const handleNovelNameChange = async (novelName) => {
  if (!novelName) {
    generateForm.max_chapter_count = null
    generateForm.chapter_count = 1
    return
  }

  try {
    const maxCount = await api.getMaxChapterCount(novelName)
    generateForm.max_chapter_count = maxCount
    generateForm.chapter_count = 1
  } catch (error) {
    console.error('获取最大章节数失败:', error)
    generateForm.max_chapter_count = null
  }
}

const handleChapterCountManualChange = () => {
  if (generateForm.sequential_mode) {
    sequentialChapterManual.value = true
  }
}

const handleSetMaxChapter = () => {
  if (generateForm.max_chapter_count) {
    generateForm.chapter_count = generateForm.max_chapter_count
    if (generateForm.sequential_mode) {
      sequentialChapterManual.value = false
    }
  }
}

const handleShowChapterStats = async () => {
  try {
    const response = await api.getNovelChapterStats()
    if (response.status === 'success') {
      chapterStatsData.value = response.data
      chapterStatsDialogVisible.value = true
    } else {
      ElMessage.error('获取小说章节统计数据失败')
    }
  } catch (error) {
    console.error('获取小说章节统计数据失败:', error)
    ElMessage.error('获取小说章节统计数据失败')
  }
}

const handleGenerateSubmit = async () => {
  let orderedNovels = null

  if (generateForm.sequential_mode) {
    const emptyIdx = generateForm.sequential_novels.findIndex(
      row => !(row.novel_name || '').trim()
    )
    if (emptyIdx !== -1) {
      ElMessage.warning(`第 ${emptyIdx + 1} 本未选择小说，请搜索选择小说或删除该行`)
      return
    }
    orderedNovels = generateForm.sequential_novels.map(row => row.novel_name.trim())
    if (orderedNovels.length === 0) {
      ElMessage.warning('请至少选择一本要按顺序生成的小说')
      return
    }
    if (generateForm.sequential_novels.some(row => row.loading)) {
      ElMessage.warning('正在统计所选小说的待生成章节数，请稍候')
      return
    }
  } else if (!generateForm.generate_all && !generateForm.novel_name) {
    ElMessage.warning('请选择小说或开启按导入顺序批量生成 / 按顺序生成小说')
    return
  }

  if (generateForm.max_chapter_count === 0) {
    ElMessage.warning('当前没有待生成的章节')
    return
  }

  if (!generateForm.chapter_count || generateForm.chapter_count < 1) {
    ElMessage.warning('请输入有效的章节数')
    return
  }

  if (!generateForm.thread_count || generateForm.thread_count < 1) {
    ElMessage.warning('请输入有效的线程数')
    return
  }

  try {
    generateSubmitting.value = true
    const res = await api.batchGenerateNovel(
      generateForm.generate_all || generateForm.sequential_mode ? '' : generateForm.novel_name,
      generateForm.chapter_count,
      generateForm.thread_count,
      generateForm.generate_all,
      generateForm.auto_shutdown,
      orderedNovels
    )

    if (res?.status === 'warning') {
      ElMessage.warning(res.message || '没有找到待生成的章节')
      await refreshBatchGenerateStatus()
      return
    }

    generateDialogVisible.value = false
    stopBatchStatusPolling()
    ElMessage.success(res?.message || '批量生成任务已提交')
    if (res?.shutdown_triggered) {
      window.dispatchEvent(new CustomEvent('check-shutdown-status'))
    }
  } catch (error) {
    console.error('批量生成失败:', error)
  } finally {
    generateSubmitting.value = false
  }
}

const handleDeleteNovelData = () => {
  deleteForm.novel_name = ''
  deleteDialogVisible.value = true
}

const handleClearDeleteForm = () => {
  deleteForm.novel_name = ''
}

const handleConfirmDelete = async () => {
  if (!deleteForm.novel_name) {
    ElMessage.warning('请选择要删除的小说')
    return
  }

  try {
    await ElMessageBox.confirm(
      '这将删除导入小说的所有原始数据、解析数据、角色数据，还继续吗？继续的话请点击确认按钮',
      '危险操作确认',
      {
        confirmButtonText: '确认',
        cancelButtonText: '取消',
        type: 'error'
      }
    )

    deleteLoading.value = true

    // 调用后端API删除小说所有相关数据
    await api.deleteNovelByName(deleteForm.novel_name)

    ElMessage.success(`成功删除小说 "${deleteForm.novel_name}" 的所有相关数据`)
    deleteDialogVisible.value = false

    // 刷新数据
    await loadData()
    await loadNovelNames()
  } catch (error) {
    if (error !== 'cancel') {
      console.error('删除小说相关数据失败:', error)
      ElMessage.error('删除失败: ' + (error.message || '未知错误'))
    }
  } finally {
    deleteLoading.value = false
  }
}
</script>

<style scoped>
.novel-manage {
  padding: 20px;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.card-header > div:last-child {
  display: flex;
  align-items: center;
  gap: 10px;
}

.query-form {
  margin-bottom: 20px;
}

.batch-upload {
  display: inline-block;
}

:deep(.el-upload__tip) {
  margin-top: 0;
  color: #909399;
  font-size: 12px;
}

.pagination-container {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  margin-top: 20px;
  gap: 20px;
}

.custom-page-size {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  color: #606266;
}

.custom-page-size .el-input-number {
  width: 100px;
}

.pagination-info {
  font-size: 14px;
  color: #606266;
}

.sequential-novels-container {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.sequential-novel-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  background-color: #f8fafc;
  border: 1px solid #e4e7ed;
  border-radius: 6px;
}

.seq-index-tag {
  flex-shrink: 0;
}

.seq-novel-select {
  flex: 1;
  min-width: 180px;
}

.seq-count-tag {
  flex-shrink: 0;
}

.seq-row-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  flex-shrink: 0;
}

.seq-next-switch {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
  padding-left: 8px;
  border-left: 1px solid #dcdfe6;
}

.seq-next-label {
  font-size: 12px;
  color: #606266;
  white-space: nowrap;
}

.seq-summary-tip {
  color: #909399;
  font-size: 12px;
  line-height: 1.4;
}
</style>

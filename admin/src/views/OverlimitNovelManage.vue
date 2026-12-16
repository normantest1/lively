<template>
  <div class="overlimit-manage">
    <el-card>
      <template #header>
        <div class="card-header">
          <div class="header-title-wrap">
            <span class="page-title">小说超限管理</span>
            <el-tag v-if="scanProgress.status === 'scanning'" type="primary" effect="light">
              正在实时扫描 ({{ scanProgress.percent }}%) · 已发现 {{ scanResult.overlimit_total }} 条
            </el-tag>
            <el-tag v-else-if="scanProgress.status === 'stopped'" type="warning" effect="light">
              扫描已停止（已扫 {{ scanProgress.scanned }}/{{ scanProgress.total }} 条 · 发现 {{ scanResult.overlimit_total }} 条）
            </el-tag>
            <el-tag v-else-if="scanResult.overlimit_total > 0" type="danger" effect="light">
              发现 {{ scanResult.novel_count }} 本小说 · 共 {{ scanResult.overlimit_total }} 条超限章节
            </el-tag>
            <el-tag v-else-if="scanProgress.status === 'done'" type="success" effect="light">
              当前范围内未发现超限章节
            </el-tag>
          </div>
          <div class="header-actions">
            <el-button
              v-if="scanProgress.status === 'scanning'"
              type="danger"
              plain
              @click="handleStopScan"
            >
              停止扫描
            </el-button>
            <el-button
              type="warning"
              :disabled="scanResult.overlimit_total === 0 || scanProgress.status === 'scanning'"
              :loading="batchSplitPreviewLoading"
              @click="handleOpenBatchAutoSplit"
            >
              {{ selectedRows.length > 0 ? `一键分割已选 (${selectedRows.length} 条)` : '一键自动分割 (≥200条)' }}
            </el-button>
            <el-button @click="handleSaveThresholds" :loading="savingThresholds" :disabled="scanProgress.status === 'scanning'">
              保存当前上限为默认
            </el-button>
            <el-button type="primary" @click="loadOverlimitData" :loading="scanProgress.status === 'scanning'">
              {{ scanProgress.status === 'scanning' ? '扫描中...' : '重新扫描' }}
            </el-button>
          </div>
        </div>
      </template>

      <!-- 上限设置与筛选条 -->
      <div class="filter-panel">
        <el-form :inline="true" class="filter-form">
          <el-form-item label="段落语句数量上限">
            <el-input-number
              v-model="filters.paragraph_limit"
              :min="0"
              :max="10000"
              :step="10"
              style="width: 145px;"
              @change="scheduleOverlimitScan"
            />
            <span class="unit-hint">条（0 = 不限）</span>
          </el-form-item>

          <el-form-item label="文本字数上限">
            <el-input-number
              v-model="filters.char_limit"
              :min="0"
              :max="500000"
              :step="500"
              style="width: 155px;"
              @change="scheduleOverlimitScan"
            />
            <span class="unit-hint">字（0 = 不限）</span>
          </el-form-item>

          <el-form-item label="检查范围">
            <el-select
              v-model="filters.state_scope"
              style="width: 165px;"
              @change="loadOverlimitData"
            >
              <el-option label="待解析章节（推荐）" value="1" />
              <el-option label="全部状态" value="all" />
              <el-option label="已解析待合成" value="2" />
              <el-option label="已合成语音" value="3" />
            </el-select>
          </el-form-item>

          <el-form-item label="小说筛选">
            <el-select
              v-model="filters.novel_name"
              placeholder="全部小说"
              filterable
              clearable
              style="width: 210px;"
              @change="loadOverlimitData"
            >
              <el-option
                v-for="name in availableNovelNames"
                :key="name"
                :label="name"
                :value="name"
              />
            </el-select>
          </el-form-item>
        </el-form>

        <div class="helper-tip">
          提示：当单条记录的段落语句数过多或字数过大时，AI 解析容易输出截断导致失败。勾选或直接点右上角<strong>「一键自动分割」</strong>即可按规则批量处理（200-330条拆2条；&gt;330条按165条切分，尾段少于80条则均分且余数加在第一章），不足200条也可点单行「拆分」。
        </div>
      </div>

      <!-- 实时扫描进度条与详细信息卡片 -->
      <ProgressStatusCard
        :status="scanProgress.status"
        :scanned="scanProgress.scanned"
        :total="scanProgress.total"
        :percent="scanProgress.percent"
        :elapsed-ms="scanProgress.elapsedMs"
        :current-id="scanProgress.currentId"
        :current-novel="scanProgress.currentNovel"
        :current-chapter="scanProgress.currentChapter"
      >
        <template #stats>
          <span class="pill-label">实时发现：</span>
          <span class="pill-value">
            涉及 <strong>{{ scanResult.novel_count }}</strong> 本小说，共 <strong class="danger-num">{{ scanResult.overlimit_total }}</strong> 条超限
          </span>
          <el-tag v-if="overlimitBreakdown.paragraph > 0" size="small" type="danger" effect="plain">
            段落超限 {{ overlimitBreakdown.paragraph }}
          </el-tag>
          <el-tag v-if="overlimitBreakdown.char > 0" size="small" type="warning" effect="plain">
            字数超限 {{ overlimitBreakdown.char }}
          </el-tag>
          <el-tag v-if="overlimitBreakdown.broken > 0" size="small" type="info" effect="plain">
            JSON损坏 {{ overlimitBreakdown.broken }}
          </el-tag>
        </template>
      </ProgressStatusCard>

      <!-- 按小说汇总芯片区 -->
      <div v-if="scanResult.novels_summary.length > 0" class="novel-summary-box">
        <div class="summary-title-row">
          <span>涉及超限小说（点击书名快速定位该书超限章节，本次共扫描 {{ scanResult.total_scanned }} 条记录）：</span>
          <el-button
            v-if="filters.novel_name"
            link
            type="primary"
            size="small"
            @click="clearNovelFilter"
          >
            显示全部小说
          </el-button>
        </div>
        <div class="summary-chips">
          <div
            v-for="ns in scanResult.novels_summary"
            :key="ns.novel_name"
            class="novel-chip"
            :class="{ 'is-selected': filters.novel_name === ns.novel_name }"
            @click="toggleNovelFilter(ns.novel_name)"
          >
            <span class="chip-name">{{ ns.novel_name }}</span>
            <el-tag size="small" type="danger" effect="plain">{{ ns.overlimit_count }} 条超限</el-tag>
            <span class="chip-stat">最高 {{ ns.max_paragraph_count }} 句 / {{ ns.max_char_count }} 字</span>
          </div>
        </div>
      </div>

      <!-- 超限章节列表 -->
      <el-table
        ref="overlimitTableRef"
        :data="pagedItems"
        v-loading="loading && scanProgress.scanned === 0"
        stripe
        empty-text="当前限制条件下没有超限章节"
        @selection-change="handleSelectionChange"
      >
        <el-table-column type="selection" width="50" />
        <el-table-column prop="id" label="ID" width="85" />
        <el-table-column prop="novel_name" label="小说名" min-width="150" show-overflow-tooltip />
        <el-table-column prop="chapter_names" label="章节名" min-width="200" show-overflow-tooltip />
        <el-table-column label="状态" width="115">
          <template #default="{ row }">
            <el-tag :type="getStateType(row.current_state)" size="small">
              {{ getStateName(row.current_state) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="段落语句数" width="145">
          <template #default="{ row }">
            <span :class="{ 'over-text': row.paragraph_excess > 0 }">
              {{ row.paragraph_count }} 条
            </span>
            <span v-if="row.paragraph_excess > 0" class="excess-badge">
              +{{ row.paragraph_excess }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="文本字数" width="140">
          <template #default="{ row }">
            <span :class="{ 'over-text': row.char_excess > 0 }">
              {{ row.char_count }} 字
            </span>
            <span v-if="row.char_excess > 0" class="excess-badge">
              +{{ row.char_excess }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="超限原因" min-width="210">
          <template #default="{ row }">
            <div class="reasons-wrap">
              <el-tag
                v-for="(reason, idx) in row.reasons"
                :key="idx"
                type="danger"
                size="small"
                effect="plain"
              >
                {{ reason }}
              </el-tag>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="260" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="handleViewParagraphs(row)">查看语句</el-button>
            <el-button
              link
              type="warning"
              :disabled="!row.can_split || scanProgress.status === 'scanning'"
              @click="handleOpenSplit(row)"
            >
              拆分
            </el-button>
            <el-button link type="primary" :disabled="scanProgress.status === 'scanning'" @click="handleOpenEdit(row)">编辑</el-button>
            <el-button link type="danger" :disabled="scanProgress.status === 'scanning'" @click="handleDeleteRow(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>

      <div v-if="scanResult.items.length > pageSize" class="pagination-wrap">
        <el-pagination
          v-model:current-page="currentPage"
          v-model:page-size="pageSize"
          :page-sizes="[20, 50, 100]"
          :total="scanResult.items.length"
          layout="total, sizes, prev, pager, next"
        />
      </div>
    </el-card>

    <!-- 1. 查看语句明细弹窗 -->
    <el-dialog
      v-model="paragraphDialogVisible"
      :title="`语句明细排查 · ID ${paragraphDetail.id || ''}《${paragraphDetail.novel_name || ''}》`"
      width="860px"
      top="5vh"
    >
      <div v-loading="paragraphLoading">
        <div class="detail-meta-bar">
          <span>章节名：<strong>{{ paragraphDetail.chapter_names || '-' }}</strong></span>
          <span>语句总数：<strong>{{ paragraphDetail.paragraph_count }}</strong> 条</span>
          <span>总字数：<strong>{{ paragraphDetail.char_count }}</strong> 字</span>
          <el-input
            v-model="paragraphKeyword"
            size="small"
            placeholder="搜索语句关键词（排查长文本位置）..."
            clearable
            style="width: 240px; margin-left: auto;"
          />
        </div>

        <el-alert
          v-if="!paragraphDetail.json_valid"
          type="error"
          title="该条记录的 section_data_json 格式损坏，无法正常解析为语句列表，可通过「编辑」修复或直接「删除」。"
          :closable="false"
          show-icon
          style="margin-bottom: 12px;"
        />

        <div class="paragraph-list-scroll">
          <div
            v-for="p in filteredParagraphs"
            :key="p.index"
            class="paragraph-item"
          >
            <span class="p-index">#{{ p.index }}</span>
            <span class="p-len">{{ p.char_count }}字</span>
            <span class="p-text">{{ p.text }}</span>
          </div>
          <div v-if="filteredParagraphs.length === 0 && !paragraphLoading" class="empty-tip">
            没有匹配的语句内容
          </div>
        </div>
      </div>
      <template #footer>
        <el-button @click="paragraphDialogVisible = false">关闭</el-button>
        <el-button
          v-if="paragraphDetail.json_valid && paragraphDetail.paragraph_count >= 2"
          type="warning"
          @click="handleSplitFromDetail"
        >
          直接去拆分此章节
        </el-button>
      </template>
    </el-dialog>

    <!-- 2. 智能拆分章节（原位插入 + 后续 ID 顺延）弹窗 -->
    <el-dialog
      v-model="splitDialogVisible"
      title="拆分超限章节（原位置插入并顺延后续 ID）"
      width="860px"
      top="5vh"
      :close-on-click-modal="false"
    >
      <div v-if="splitTargetRow" class="split-modal-body">
        <el-alert
          type="info"
          :closable="false"
          show-icon
          style="margin-bottom: 14px;"
        >
          <template #default>
            待拆分章节：<strong>ID {{ splitTargetRow.id }}</strong> · 《{{ splitTargetRow.novel_name }}》 · {{ splitTargetRow.chapter_names }}（共 {{ splitTargetRow.paragraph_count }} 条语句 / {{ splitTargetRow.char_count }} 字）
          </template>
        </el-alert>

        <el-form label-width="145px" class="split-form">
          <el-form-item label="拆分方式">
            <el-radio-group v-model="splitForm.mode" @change="scheduleSplitPreview">
              <el-radio label="by_limit">按每条上限自动拆（推荐）</el-radio>
              <el-radio label="by_count">均分为指定条数</el-radio>
              <el-radio
                label="auto_rule"
                :disabled="(splitTargetRow.paragraph_count || 0) < 200"
              >
                一键分割规则（≥200条适用）
              </el-radio>
            </el-radio-group>
          </el-form-item>

          <template v-if="splitForm.mode === 'auto_rule'">
            <el-form-item label="规则说明">
              <span class="unit-hint" style="margin-left: 0; line-height: 1.6;">
                200~330 条均分为 2 条（余数加在第一条）；超过 330 条按每条 165 条切分，若最后一条少于 80 条则改用当前段数均分并把余数加在第一条；标题按（一）（二）（三）递增。
              </span>
            </el-form-item>
          </template>

          <template v-else-if="splitForm.mode === 'by_limit'">
            <el-form-item label="每条最多语句数">
              <el-input-number
                v-model="splitForm.max_paragraphs"
                :min="1"
                :max="5000"
                :step="5"
                @change="scheduleSplitPreview"
              />
              <span class="unit-hint">条（建议小于上方超限上限 {{ filters.paragraph_limit || 100 }}）</span>
            </el-form-item>
            <el-form-item label="每条最多字数">
              <el-input-number
                v-model="splitForm.max_chars"
                :min="0"
                :max="500000"
                :step="200"
                @change="scheduleSplitPreview"
              />
              <span class="unit-hint">字（0 = 仅按语句数拆分）</span>
            </el-form-item>
          </template>

          <template v-else>
            <el-form-item label="拆分为几条">
              <el-input-number
                v-model="splitForm.split_count"
                :min="2"
                :max="50"
                :step="1"
                @change="scheduleSplitPreview"
              />
              <span class="unit-hint">条（将尽量均匀分配段落语句）</span>
            </el-form-item>
          </template>
        </el-form>

        <!-- 预览方案展示 -->
        <div v-loading="splitPreviewLoading" class="split-preview-box">
          <div v-if="splitPreviewError" class="split-error-tip">
            {{ splitPreviewError }}
          </div>

          <template v-else-if="splitPlan">
            <div class="id-shift-notice">
              <div>
                <strong>ID 排列预览：</strong>
                原 ID <code>{{ splitPlan.original_id }}</code> 将拆分为 <strong>{{ splitPlan.parts.length }}</strong> 条，
                依次写入 ID：
                <el-tag
                  v-for="newId in splitPlan.inserted_ids"
                  :key="newId"
                  size="small"
                  type="success"
                  style="margin-right: 4px;"
                >
                  {{ newId }}
                </el-tag>
              </div>
              <div v-if="splitPlan.shifted_count > 0" style="margin-top: 6px;">
                数据库中原有 <strong>ID &gt; {{ splitPlan.original_id }}</strong> 的
                <strong>{{ splitPlan.shifted_count }}</strong> 条章节记录将整体顺延
                <el-tag size="small" type="warning">+{{ splitPlan.shift_delta }}</el-tag>
                <span v-if="splitPlan.sample_shifts.length > 0" class="shift-sample">
                  （例如：原 ID {{ splitPlan.sample_shifts[0].old_id }} → {{ splitPlan.sample_shifts[0].new_id }}）
                </span>
              </div>
              <div v-else style="margin-top: 6px; color: #909399;">
                这是目前最后一条记录，无需顺延后续其他章节 ID。
              </div>
              <div v-if="splitPlan.state3_after_count > 0" class="state3-warn">
                ⚠️ 注意：原 ID {{ splitPlan.original_id }} 之后已有 {{ splitPlan.state3_after_count }} 条状态为「已合成语音」的记录，执行拆分后这些记录的数据库 ID 也会同步顺延 +{{ splitPlan.shift_delta }}。
              </div>
            </div>

            <el-table :data="splitPlan.parts" size="small" border max-height="240" style="margin-top: 10px;">
              <el-table-column prop="target_id" label="插入 ID" width="85" />
              <el-table-column prop="chapter_names" label="新章节名" min-width="180" show-overflow-tooltip />
              <el-table-column label="语句数" width="90">
                <template #default="{ row }">{{ row.paragraph_count }} 条</template>
              </el-table-column>
              <el-table-column label="字数" width="90">
                <template #default="{ row }">{{ row.char_count }} 字</template>
              </el-table-column>
              <el-table-column prop="first_line" label="首句预览" min-width="160" show-overflow-tooltip />
              <el-table-column prop="last_line" label="末句预览" min-width="160" show-overflow-tooltip />
            </el-table>
          </template>
        </div>
      </div>

      <template #footer>
        <el-button @click="splitDialogVisible = false" :disabled="splitSubmitting">取消</el-button>
        <el-button
          type="primary"
          :loading="splitSubmitting"
          :disabled="!splitPlan || Boolean(splitPreviewError) || splitPreviewLoading"
          @click="handleConfirmSplit"
        >
          确认拆分并顺延 ID
        </el-button>
      </template>
    </el-dialog>

    <!-- 3. 编辑章节弹窗 -->
    <el-dialog
      v-model="editDialogVisible"
      :title="`编辑章节 · ID ${editForm.id || ''}`"
      width="760px"
    >
      <el-form :model="editForm" label-width="110px">
        <el-form-item label="小说名">
          <el-input v-model="editForm.novel_name" />
        </el-form-item>
        <el-form-item label="章节名">
          <el-input v-model="editForm.chapter_names" />
        </el-form-item>
        <el-form-item label="当前状态">
          <el-select v-model="editForm.current_state" style="width: 100%;">
            <el-option label="已分片待解析" :value="1" />
            <el-option label="已解析待合成" :value="2" />
            <el-option label="已合成语音" :value="3" />
          </el-select>
        </el-form-item>
        <el-form-item label="分片数据 JSON">
          <el-input
            v-model="editForm.section_data_json"
            type="textarea"
            :rows="10"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="editSaving" @click="handleSaveEdit">保存修改</el-button>
      </template>
    </el-dialog>
    <!-- 4. 一键批量自动分割总览预览弹窗 -->
    <el-dialog
      v-model="batchSplitDialogVisible"
      title="一键自动分割总览预览"
      width="980px"
      top="4vh"
      :close-on-click-modal="false"
      @close="handleCloseBatchPreviewDialog"
    >
      <div>
        <el-alert
          type="info"
          :closable="false"
          show-icon
          style="margin-bottom: 12px;"
        >
          <template #default>
            <strong>自动分割规则：</strong>
            200~330 条 → 均分 2 条（余数加在第一条）；超过 330 条 → 每条 165 条切分，若最后一条不足 80 条则改用当前分割条数均分并把余数加在第一条。分割后插入到原 ID 位置，后续所有章节 ID 自动顺延，章节名按（一）、（二）、（三）递增。
          </template>
        </el-alert>

        <!-- 一键分割预览实时进度条与详细信息 -->
        <ProgressStatusCard
          :status="batchPreviewProgress.status"
          :scanned="batchPreviewProgress.scanned"
          :total="batchPreviewProgress.total"
          :percent="batchPreviewProgress.percent"
          :elapsed-ms="batchPreviewProgress.elapsedMs"
          :current-id="batchPreviewProgress.currentId"
          :current-novel="batchPreviewProgress.currentNovel"
          :current-chapter="batchPreviewProgress.currentChapter"
          :status-labels="{ scanning: '正在生成预览方案', done: '预览方案生成完成', stopped: '已停止预览', error: '预览生成异常' }"
          action-text="已演算"
          unit-name="章"
          location-active-label="正在计算："
          location-done-label="最后计算章节："
          :show-stop="true"
          stop-button-text="停止预览"
          @stop="handleStopBatchPreview"
        >
          <template #stats>
            <span class="pill-label">实时汇总：</span>
            <span class="pill-value">
              可分割 <strong class="danger-num">{{ batchSplitPlan ? batchSplitPlan.eligible_count : 0 }}</strong> 章 →
              拆出 <strong>{{ batchSplitPlan ? batchSplitPlan.total_new_parts : 0 }}</strong> 条
              <template v-if="batchSplitPlan && batchSplitPlan.skipped_count > 0">
                · 已跳过 {{ batchSplitPlan.skipped_count }} 章
              </template>
            </span>
          </template>
        </ProgressStatusCard>

        <template v-if="batchSplitPlan">
          <div class="batch-summary-bar">
            <el-tag type="success" effect="light">
              将自动分割 {{ batchSplitPlan.eligible_count }} 章 → 生成 {{ batchSplitPlan.total_new_parts }} 条新记录
            </el-tag>
            <el-tag v-if="batchSplitPlan.total_shift_delta > 0" type="warning" effect="light">
              后续记录累计顺延 +{{ batchSplitPlan.total_shift_delta }}
            </el-tag>
            <el-tag v-if="batchSplitPlan.skipped_count > 0" type="info" effect="light">
              自动跳过不足 200 条/异常章节：{{ batchSplitPlan.skipped_count }} 章
            </el-tag>
          </div>

          <div v-if="batchSplitPlan.state3_after_count > 0" class="state3-warn" style="margin-bottom: 10px;">
            ⚠️ 注意：涉及章节之后已有 {{ batchSplitPlan.state3_after_count }} 条状态为「已合成语音」的记录，批量执行后这些记录的数据库 ID 也会同步顺延。
          </div>

          <el-table
            v-if="batchSplitPlan.eligible_items.length > 0"
            :data="batchSplitPlan.eligible_items"
            size="small"
            border
            max-height="300"
          >
            <el-table-column prop="original_id" label="原 ID" width="75" />
            <el-table-column prop="novel_name" label="小说名" width="140" show-overflow-tooltip />
            <el-table-column prop="original_chapter_names" label="原章节名" min-width="150" show-overflow-tooltip />
            <el-table-column label="原语句数" width="85">
              <template #default="{ row }">{{ row.original_paragraph_count }} 条</template>
            </el-table-column>
            <el-table-column label="各段分配" min-width="175">
              <template #default="{ row }">
                <span class="chunk-dist">{{ row.chunk_sizes.length }} 条：{{ row.chunk_sizes.join(' + ') }}</span>
              </template>
            </el-table-column>
            <el-table-column label="插入后新 ID 与章节名" min-width="260">
              <template #default="{ row }">
                <div class="parts-tags">
                  <el-tag
                    v-for="p in row.parts_preview"
                    :key="p.target_id"
                    size="small"
                    type="success"
                    effect="plain"
                  >
                    ID {{ p.target_id }}: {{ p.chapter_names }} ({{ p.paragraph_count }}条)
                  </el-tag>
                </div>
              </template>
            </el-table-column>
          </el-table>

          <div v-else-if="!batchSplitPreviewLoading" class="empty-tip">
            当前待处理范围内没有达到 200 条以上的章节（可在列表单行点击「拆分」手动处理 &lt;200 条的章节）
          </div>

          <div v-if="batchSplitPlan.skipped_items.length > 0" class="skipped-box">
            <div class="skipped-title">已自动跳过以下 {{ batchSplitPlan.skipped_count }} 个章节（不足 200 条或 JSON 异常，未修改）：</div>
            <div class="skipped-tags">
              <el-tag
                v-for="sk in batchSplitPlan.skipped_items"
                :key="sk.id"
                size="small"
                type="info"
              >
                ID {{ sk.id }}《{{ sk.novel_name }}》{{ sk.chapter_names }} - {{ sk.reason }}
              </el-tag>
            </div>
          </div>
        </template>
      </div>

      <template #footer>
        <el-button @click="batchSplitDialogVisible = false" :disabled="batchSplitSubmitting">取消</el-button>
        <el-button
          type="warning"
          :loading="batchSplitSubmitting"
          :disabled="!batchSplitPlan || batchSplitPlan.eligible_count === 0 || batchSplitPreviewLoading"
          @click="handleConfirmBatchAutoSplit"
        >
          确认一键分割{{ batchSplitPlan ? ` (${batchSplitPlan.eligible_count} 章)` : '' }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, computed, onMounted, onBeforeUnmount } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '@/api'
import ProgressStatusCard from '@/components/ProgressStatusCard.vue'

const loading = ref(false)
const savingThresholds = ref(false)
const novelNamesList = ref([])
const currentPage = ref(1)
const pageSize = ref(20)
const overlimitTableRef = ref(null)
const selectedRows = ref([])

const scanProgress = reactive({
  status: 'idle', // idle | scanning | done | stopped | error
  scanned: 0,
  total: 0,
  percent: 0,
  currentId: 0,
  currentNovel: '',
  currentChapter: '',
  elapsedMs: 0
})

let scanSessionSeq = 0
let scanAbortController = null
let scanTimerId = null
let scanStartAt = 0
let scanDebounceTimer = null

const filters = reactive({
  paragraph_limit: 100,
  char_limit: 5000,
  state_scope: '1',
  novel_name: ''
})

const scanResult = reactive({
  total_scanned: 0,
  overlimit_total: 0,
  novel_count: 0,
  novels_summary: [],
  items: []
})

// 语句明细弹窗
const paragraphDialogVisible = ref(false)
const paragraphLoading = ref(false)
const paragraphKeyword = ref('')
const paragraphDetail = reactive({
  id: null,
  novel_name: '',
  chapter_names: '',
  json_valid: true,
  paragraph_count: 0,
  char_count: 0,
  paragraphs: []
})
const lastViewedRow = ref(null)

// 拆分弹窗
const splitDialogVisible = ref(false)
const splitTargetRow = ref(null)
const splitPreviewLoading = ref(false)
const splitPreviewError = ref('')
const splitSubmitting = ref(false)
const splitPlan = ref(null)
const splitForm = reactive({
  mode: 'by_limit',
  max_paragraphs: 60,
  max_chars: 2500,
  split_count: 2
})

// 编辑弹窗
const editDialogVisible = ref(false)
const editSaving = ref(false)
const editForm = reactive({
  id: null,
  novel_name: '',
  chapter_names: '',
  section_data_json: '',
  after_analysis_data_json: '',
  current_state: 1
})

// 一键批量分割弹窗
const batchSplitDialogVisible = ref(false)
const batchSplitPreviewLoading = ref(false)
const batchSplitSubmitting = ref(false)
const batchSplitPlan = ref(null)
const batchPreviewProgress = reactive({
  status: 'idle',
  scanned: 0,
  total: 0,
  percent: 0,
  currentId: 0,
  currentNovel: '',
  currentChapter: '',
  elapsedMs: 0
})

let splitPreviewTimer = null
let batchPreviewSeq = 0
let batchPreviewAbortController = null
let batchPreviewTimerId = null
let batchPreviewStartAt = 0

const availableNovelNames = computed(() => {
  const merged = new Set(novelNamesList.value || [])
  scanResult.novels_summary.forEach(s => merged.add(s.novel_name))
  return Array.from(merged)
})

const pagedItems = computed(() => {
  const start = (currentPage.value - 1) * pageSize.value
  return scanResult.items.slice(start, start + pageSize.value)
})

const filteredParagraphs = computed(() => {
  const list = paragraphDetail.paragraphs || []
  const kw = paragraphKeyword.value.trim().toLowerCase()
  if (!kw) return list
  return list.filter(p => (p.text || '').toLowerCase().includes(kw))
})

const overlimitBreakdown = computed(() => {
  let paragraph = 0
  let char = 0
  let broken = 0
  scanResult.items.forEach(item => {
    if (!item.json_valid) broken += 1
    if (item.paragraph_excess > 0) paragraph += 1
    if (item.char_excess > 0) char += 1
  })
  return { paragraph, char, broken }
})

const getStateName = (state) => {
  const map = { 1: '已分片待解析', 2: '已解析待合成', 3: '已合成语音' }
  return map[state] || '未知'
}

const getStateType = (state) => {
  const map = { 1: 'info', 2: 'warning', 3: 'success' }
  return map[state] || ''
}

const initThresholdsFromSettings = async () => {
  try {
    const settings = await api.getSettings()
    if (settings.overlimit_paragraph_limit !== undefined && settings.overlimit_paragraph_limit !== null) {
      filters.paragraph_limit = Number(settings.overlimit_paragraph_limit)
    }
    if (settings.overlimit_char_limit !== undefined && settings.overlimit_char_limit !== null) {
      filters.char_limit = Number(settings.overlimit_char_limit)
    }
  } catch (err) {
    console.error('加载超限阈值配置失败:', err)
  }
}

const loadNovelNames = async () => {
  try {
    novelNamesList.value = await api.getNovelNamesList()
  } catch (err) {
    console.error('加载小说名列表失败:', err)
  }
}

const stopElapsedTimer = () => {
  if (scanTimerId) {
    clearInterval(scanTimerId)
    scanTimerId = null
  }
}

const abortOngoingScan = () => {
  scanSessionSeq += 1
  if (scanAbortController) {
    scanAbortController.abort()
    scanAbortController = null
  }
  stopElapsedTimer()
}

const handleStopScan = () => {
  abortOngoingScan()
  scanProgress.elapsedMs = scanStartAt ? (Date.now() - scanStartAt) : scanProgress.elapsedMs
  scanProgress.status = 'stopped'
  loading.value = false
  ElMessage.info(`已停止扫描，当前保留已发现的 ${scanResult.overlimit_total} 条超限结果`)
}

const scheduleOverlimitScan = () => {
  if (scanDebounceTimer) clearTimeout(scanDebounceTimer)
  scanDebounceTimer = setTimeout(() => {
    loadOverlimitData()
  }, 240)
}

const loadOverlimitData = async () => {
  if (scanDebounceTimer) {
    clearTimeout(scanDebounceTimer)
    scanDebounceTimer = null
  }
  abortOngoingScan()

  const mySession = scanSessionSeq
  scanAbortController = new AbortController()
  const signal = scanAbortController.signal

  loading.value = true
  scanStartAt = Date.now()
  Object.assign(scanProgress, {
    status: 'scanning',
    scanned: 0,
    total: 0,
    percent: 0,
    currentId: 0,
    currentNovel: '',
    currentChapter: '',
    elapsedMs: 0
  })

  scanResult.total_scanned = 0
  scanResult.overlimit_total = 0
  scanResult.novel_count = 0
  scanResult.novels_summary = []
  scanResult.items = []
  selectedRows.value = []
  currentPage.value = 1

  scanTimerId = setInterval(() => {
    if (scanProgress.status === 'scanning') {
      scanProgress.elapsedMs = Date.now() - scanStartAt
    }
  }, 100)

  const summaryMap = new Map()
  let afterId = 0
  let isFirstBatch = true
  let totalMatching = 0

  try {
    while (mySession === scanSessionSeq) {
      const batchSize = isFirstBatch
        ? 50
        : Math.max(50, Math.min(300, Math.ceil((totalMatching || 500) / 20)))

      const params = {
        paragraph_limit: filters.paragraph_limit ?? 0,
        char_limit: filters.char_limit ?? 0,
        all_states: filters.state_scope === 'all',
        after_id: afterId,
        batch_size: batchSize,
        include_total: isFirstBatch
      }
      if (filters.state_scope !== 'all') {
        params.current_state = Number(filters.state_scope)
      }
      if (filters.novel_name) {
        params.novel_name = filters.novel_name
      }

      const res = await api.getOverlimitNovels(params, { signal, silent: true })
      if (mySession !== scanSessionSeq) return

      if (isFirstBatch) {
        totalMatching = Number(res.total_matching ?? res.total_scanned ?? 0)
        scanProgress.total = totalMatching
        isFirstBatch = false
      }

      scanProgress.scanned += Number(res.total_scanned || 0)
      scanResult.total_scanned = scanProgress.scanned

      if (res.last_id) {
        scanProgress.currentId = res.last_id
        scanProgress.currentNovel = res.last_novel_name || ''
        scanProgress.currentChapter = res.last_chapter_names || ''
      }

      if (Array.isArray(res.items) && res.items.length > 0) {
        scanResult.items.push(...res.items)
        res.items.forEach(item => {
          let entry = summaryMap.get(item.novel_name)
          if (!entry) {
            entry = {
              novel_name: item.novel_name,
              overlimit_count: 0,
              max_paragraph_count: 0,
              max_char_count: 0,
              overlimit_ids: []
            }
            summaryMap.set(item.novel_name, entry)
          }
          entry.overlimit_count += 1
          entry.max_paragraph_count = Math.max(entry.max_paragraph_count, item.paragraph_count)
          entry.max_char_count = Math.max(entry.max_char_count, item.char_count)
          entry.overlimit_ids.push(item.id)
        })
        scanResult.novels_summary = Array.from(summaryMap.values()).sort(
          (a, b) => (b.overlimit_count - a.overlimit_count) ||
            (b.max_paragraph_count - a.max_paragraph_count) ||
            a.novel_name.localeCompare(b.novel_name)
        )
        scanResult.overlimit_total = scanResult.items.length
        scanResult.novel_count = scanResult.novels_summary.length
      }

      if (scanProgress.total > 0) {
        scanProgress.percent = Math.min(99, Math.round((scanProgress.scanned / scanProgress.total) * 100))
      }

      if (!res.has_more || !res.total_scanned) {
        break
      }
      afterId = res.last_id
    }

    if (mySession !== scanSessionSeq) return
    scanProgress.elapsedMs = Date.now() - scanStartAt
    if (scanProgress.total === 0) {
      scanProgress.total = scanProgress.scanned
    }
    scanProgress.percent = 100
    scanProgress.status = 'done'
  } catch (err) {
    if (mySession !== scanSessionSeq) return
    scanProgress.elapsedMs = Date.now() - scanStartAt
    scanProgress.status = 'error'
    console.error('扫描超限章节失败:', err)
    ElMessage.error(err.response?.data?.detail || err.message || '扫描超限章节失败')
  } finally {
    if (mySession === scanSessionSeq) {
      stopElapsedTimer()
      loading.value = false
    }
  }
}

const handleSaveThresholds = async () => {
  savingThresholds.value = true
  try {
    await api.saveSettings({
      overlimit_paragraph_limit: Number(filters.paragraph_limit ?? 100),
      overlimit_char_limit: Number(filters.char_limit ?? 5000)
    })
    ElMessage.success('默认超限阈值已保存')
  } catch (err) {
    console.error('保存超限阈值失败:', err)
  } finally {
    savingThresholds.value = false
  }
}

const toggleNovelFilter = (novelName) => {
  filters.novel_name = filters.novel_name === novelName ? '' : novelName
  loadOverlimitData()
}

const clearNovelFilter = () => {
  filters.novel_name = ''
  loadOverlimitData()
}

const handleSelectionChange = (rows) => {
  selectedRows.value = rows || []
}

const buildBatchAutoSplitPayload = (dryRun) => {
  const payload = {
    paragraph_limit: filters.paragraph_limit ?? 0,
    char_limit: filters.char_limit ?? 0,
    all_states: filters.state_scope === 'all',
    dry_run: Boolean(dryRun)
  }
  if (filters.state_scope !== 'all') {
    payload.current_state = Number(filters.state_scope)
  }
  if (filters.novel_name) {
    payload.novel_name = filters.novel_name
  }
  if (selectedRows.value.length > 0) {
    payload.novel_ids = selectedRows.value.map(r => r.id)
  }
  return payload
}

const stopBatchPreviewTimer = () => {
  if (batchPreviewTimerId) {
    clearInterval(batchPreviewTimerId)
    batchPreviewTimerId = null
  }
}

const abortBatchPreview = () => {
  batchPreviewSeq += 1
  if (batchPreviewAbortController) {
    batchPreviewAbortController.abort()
    batchPreviewAbortController = null
  }
  stopBatchPreviewTimer()
}

const handleStopBatchPreview = () => {
  abortBatchPreview()
  batchPreviewProgress.elapsedMs = batchPreviewStartAt ? (Date.now() - batchPreviewStartAt) : batchPreviewProgress.elapsedMs
  batchPreviewProgress.status = 'stopped'
  batchSplitPreviewLoading.value = false
  ElMessage.info(`已停止预览计算，保留已演算出的 ${batchSplitPlan.value?.eligible_count || 0} 章方案`)
}

const handleCloseBatchPreviewDialog = () => {
  abortBatchPreview()
  batchSplitPreviewLoading.value = false
}

const handleOpenBatchAutoSplit = async () => {
  abortBatchPreview()
  batchSplitDialogVisible.value = true
  batchSplitPreviewLoading.value = true
  batchSplitPlan.value = {
    eligible_count: 0,
    skipped_count: 0,
    total_new_parts: 0,
    total_shift_delta: 0,
    state3_after_count: 0,
    eligible_items: [],
    skipped_items: []
  }

  const candidateRows = (selectedRows.value.length > 0 ? [...selectedRows.value] : [...scanResult.items])
    .sort((a, b) => a.id - b.id)

  const mySeq = batchPreviewSeq
  batchPreviewAbortController = new AbortController()
  const signal = batchPreviewAbortController.signal

  batchPreviewStartAt = Date.now()
  Object.assign(batchPreviewProgress, {
    status: 'scanning',
    scanned: 0,
    total: candidateRows.length,
    percent: 0,
    currentId: 0,
    currentNovel: '',
    currentChapter: '',
    elapsedMs: 0
  })

  batchPreviewTimerId = setInterval(() => {
    if (batchPreviewProgress.status === 'scanning') {
      batchPreviewProgress.elapsedMs = Date.now() - batchPreviewStartAt
    }
  }, 100)

  try {
    if (candidateRows.length === 0) {
      const res = await api.batchAutoSplitOverlimit(buildBatchAutoSplitPayload(true), { signal, silent: true })
      if (mySeq !== batchPreviewSeq) return
      batchSplitPlan.value = res
      batchPreviewProgress.total = res.scanned_count || 0
      batchPreviewProgress.scanned = res.scanned_count || 0
    } else {
      const chunkSize = Math.max(5, Math.min(25, Math.ceil(candidateRows.length / 12)))
      let cumulativeDelta = 0
      let isLastChunk = false

      for (let i = 0; i < candidateRows.length; i += chunkSize) {
        if (mySeq !== batchPreviewSeq) return
        const chunkRows = candidateRows.slice(i, i + chunkSize)
        isLastChunk = (i + chunkSize >= candidateRows.length)

        const payload = buildBatchAutoSplitPayload(true)
        payload.novel_ids = chunkRows.map(r => r.id)
        payload.initial_cumulative_delta = cumulativeDelta
        payload.include_state3_count = false

        const res = await api.batchAutoSplitOverlimit(payload, { signal, silent: true })
        if (mySeq !== batchPreviewSeq) return

        const lastRow = chunkRows[chunkRows.length - 1]
        batchPreviewProgress.scanned += chunkRows.length
        batchPreviewProgress.currentId = lastRow.id
        batchPreviewProgress.currentNovel = lastRow.novel_name || ''
        batchPreviewProgress.currentChapter = lastRow.chapter_names || ''
        batchPreviewProgress.percent = isLastChunk
          ? 99
          : Math.min(99, Math.round((batchPreviewProgress.scanned / candidateRows.length) * 100))

        cumulativeDelta = Number(res.total_shift_delta ?? (cumulativeDelta + (res.batch_shift_delta || 0)))
        batchSplitPlan.value.eligible_items.push(...(res.eligible_items || []))
        batchSplitPlan.value.skipped_items.push(...(res.skipped_items || []))
        batchSplitPlan.value.eligible_count = batchSplitPlan.value.eligible_items.length
        batchSplitPlan.value.skipped_count = batchSplitPlan.value.skipped_items.length
        batchSplitPlan.value.total_new_parts += Number(res.total_new_parts || 0)
        batchSplitPlan.value.total_shift_delta = cumulativeDelta
      }

      // 仅对最终确认到的最小待拆 ID 查一次下游已合成语音章节数
      if (batchSplitPlan.value.eligible_items.length > 0) {
        const checkStateRes = await api.batchAutoSplitOverlimit({
          novel_ids: [batchSplitPlan.value.eligible_items[0].original_id],
          dry_run: true,
          include_state3_count: true
        }, { signal, silent: true })
        if (mySeq !== batchPreviewSeq) return
        batchSplitPlan.value.state3_after_count = Number(checkStateRes.state3_after_count || 0)
      }
    }

    if (mySeq !== batchPreviewSeq) return
    batchPreviewProgress.elapsedMs = Date.now() - batchPreviewStartAt
    batchPreviewProgress.percent = 100
    batchPreviewProgress.status = 'done'
  } catch (err) {
    if (mySeq !== batchPreviewSeq) return
    batchPreviewProgress.elapsedMs = Date.now() - batchPreviewStartAt
    batchPreviewProgress.status = 'error'
    console.error('预览一键分割方案失败:', err)
    ElMessage.error(err.response?.data?.detail || err.message || '预览一键分割方案失败')
  } finally {
    if (mySeq === batchPreviewSeq) {
      stopBatchPreviewTimer()
      batchSplitPreviewLoading.value = false
    }
  }
}

const handleConfirmBatchAutoSplit = async () => {
  if (!batchSplitPlan.value || batchSplitPlan.value.eligible_count === 0) return
  batchSplitSubmitting.value = true
  try {
    const payload = buildBatchAutoSplitPayload(false)
    payload.novel_ids = batchSplitPlan.value.eligible_items.map(it => it.original_id)
    const res = await api.batchAutoSplitOverlimit(payload)
    ElMessage.success(
      `一键分割成功！已处理 ${res.eligible_count} 章 → 共生成 ${res.total_new_parts} 条记录，后续累计顺延 +${res.total_shift_delta}` +
      (res.skipped_count > 0 ? `（跳过 ${res.skipped_count} 章不足200条）` : '')
    )
    batchSplitDialogVisible.value = false
    await loadOverlimitData()
  } catch (err) {
    console.error('执行一键分割失败:', err)
  } finally {
    batchSplitSubmitting.value = false
  }
}

const handleViewParagraphs = async (row) => {
  lastViewedRow.value = row
  paragraphKeyword.value = ''
  paragraphDialogVisible.value = true
  paragraphLoading.value = true
  try {
    const data = await api.getNovelParagraphs(row.id)
    Object.assign(paragraphDetail, data)
  } catch (err) {
    console.error('获取章节语句明细失败:', err)
  } finally {
    paragraphLoading.value = false
  }
}

const handleSplitFromDetail = () => {
  paragraphDialogVisible.value = false
  if (lastViewedRow.value) {
    handleOpenSplit(lastViewedRow.value)
  }
}

const handleOpenSplit = (row) => {
  splitTargetRow.value = row
  splitForm.mode = 'by_limit'
  const pCap = filters.paragraph_limit > 0
    ? Math.max(10, Math.min(row.paragraph_count - 1, Math.floor(filters.paragraph_limit * 0.75)))
    : Math.max(10, Math.floor(row.paragraph_count / 2))
  splitForm.max_paragraphs = pCap
  splitForm.max_chars = filters.char_limit > 0 ? Math.max(500, Math.floor(filters.char_limit * 0.75)) : 0
  splitForm.split_count = 2
  splitPlan.value = null
  splitPreviewError.value = ''
  splitDialogVisible.value = true
  fetchSplitPreview()
}

const scheduleSplitPreview = () => {
  if (splitPreviewTimer) clearTimeout(splitPreviewTimer)
  splitPreviewTimer = setTimeout(fetchSplitPreview, 220)
}

const fetchSplitPreview = async () => {
  if (!splitTargetRow.value) return
  splitPreviewLoading.value = true
  splitPreviewError.value = ''
  try {
    const res = await api.splitOverlimitNovel(splitTargetRow.value.id, {
      mode: splitForm.mode,
      max_paragraphs: Number(splitForm.max_paragraphs || 60),
      max_chars: Number(splitForm.max_chars || 0),
      split_count: Number(splitForm.split_count || 2),
      dry_run: true
    })
    splitPlan.value = res
  } catch (err) {
    splitPlan.value = null
    splitPreviewError.value = err.response?.data?.detail || err.message || '无法生成拆分方案'
  } finally {
    splitPreviewLoading.value = false
  }
}

const handleConfirmSplit = async () => {
  if (!splitTargetRow.value || !splitPlan.value) return
  splitSubmitting.value = true
  try {
    const res = await api.splitOverlimitNovel(splitTargetRow.value.id, {
      mode: splitForm.mode,
      max_paragraphs: Number(splitForm.max_paragraphs || 60),
      max_chars: Number(splitForm.max_chars || 0),
      split_count: Number(splitForm.split_count || 2),
      dry_run: false
    })
    ElMessage.success(
      `拆分成功！已插入 ID ${res.inserted_ids.join('、')}，后续 ${res.shifted_count} 条记录 ID 已顺延 +${res.shift_delta}`
    )
    splitDialogVisible.value = false
    await loadOverlimitData()
  } catch (err) {
    console.error('执行拆分失败:', err)
  } finally {
    splitSubmitting.value = false
  }
}

const handleOpenEdit = async (row) => {
  try {
    const full = await api.getNovel(row.id)
    Object.assign(editForm, {
      id: full.id,
      novel_name: full.novel_name,
      chapter_names: full.chapter_names,
      section_data_json: full.section_data_json,
      after_analysis_data_json: full.after_analysis_data_json || '',
      current_state: full.current_state
    })
    editDialogVisible.value = true
  } catch (err) {
    console.error('加载章节详情失败:', err)
  }
}

const handleSaveEdit = async () => {
  editSaving.value = true
  try {
    await api.updateNovel(editForm.id, {
      novel_name: editForm.novel_name,
      chapter_names: editForm.chapter_names,
      section_data_json: editForm.section_data_json,
      after_analysis_data_json: editForm.after_analysis_data_json,
      current_state: editForm.current_state
    })
    ElMessage.success('章节更新成功')
    editDialogVisible.value = false
    await loadOverlimitData()
  } catch (err) {
    console.error('保存章节编辑失败:', err)
  } finally {
    editSaving.value = false
  }
}

const handleDeleteRow = async (row) => {
  try {
    await ElMessageBox.confirm(
      `确定删除 ID 为 ${row.id}（《${row.novel_name}》· ${row.chapter_names}）的章节吗？`,
      '删除确认',
      {
        confirmButtonText: '确定删除',
        cancelButtonText: '取消',
        type: 'warning'
      }
    )
    await api.deleteNovel(row.id)
    ElMessage.success('删除成功')
    await loadOverlimitData()
  } catch (err) {
    if (err !== 'cancel') {
      console.error('删除章节失败:', err)
    }
  }
}

onMounted(async () => {
  await initThresholdsFromSettings()
  await loadNovelNames()
  loadOverlimitData()
})

onBeforeUnmount(() => {
  abortOngoingScan()
  abortBatchPreview()
  if (scanDebounceTimer) {
    clearTimeout(scanDebounceTimer)
    scanDebounceTimer = null
  }
  if (splitPreviewTimer) {
    clearTimeout(splitPreviewTimer)
    splitPreviewTimer = null
  }
})
</script>

<style scoped>
.overlimit-manage {
  padding: 20px;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.header-title-wrap {
  display: flex;
  align-items: center;
  gap: 12px;
}

.page-title {
  font-size: 16px;
  font-weight: 600;
}

.header-actions {
  display: flex;
  gap: 8px;
}

.filter-panel {
  background: #f5f7fa;
  border-radius: 6px;
  padding: 12px 16px 10px;
  margin-bottom: 16px;
}

.filter-form {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 16px;
}

.filter-form :deep(.el-form-item) {
  margin-bottom: 8px;
  margin-right: 0;
}

.unit-hint {
  margin-left: 6px;
  font-size: 12px;
  color: #909399;
}

.helper-tip {
  font-size: 12px;
  color: #909399;
  line-height: 1.5;
}

.pill-label {
  color: #909399;
  flex-shrink: 0;
}

.pill-value {
  color: #303133;
}

.danger-num {
  color: #f56c6c;
}

.novel-summary-box {
  border: 1px solid #ebeef5;
  border-radius: 6px;
  padding: 10px 14px;
  margin-bottom: 16px;
  background: #fafafa;
}

.summary-title-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 13px;
  color: #606266;
  margin-bottom: 8px;
}

.summary-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.novel-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  background: #fff;
  border: 1px solid #dcdfe6;
  border-radius: 6px;
  padding: 5px 10px;
  cursor: pointer;
  transition: all 0.15s;
}

.novel-chip:hover {
  border-color: #409eff;
}

.novel-chip.is-selected {
  border-color: #409eff;
  background: #ecf5ff;
}

.chip-name {
  font-size: 13px;
  font-weight: 600;
  color: #303133;
}

.chip-stat {
  font-size: 12px;
  color: #909399;
}

.over-text {
  color: #f56c6c;
  font-weight: 600;
}

.excess-badge {
  margin-left: 4px;
  font-size: 12px;
  color: #f56c6c;
}

.reasons-wrap {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.pagination-wrap {
  margin-top: 16px;
  display: flex;
  justify-content: flex-end;
}

.detail-meta-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 16px;
  padding: 8px 12px;
  background: #f5f7fa;
  border-radius: 6px;
  margin-bottom: 12px;
  font-size: 13px;
  color: #606266;
}

.paragraph-list-scroll {
  max-height: 55vh;
  overflow-y: auto;
  border: 1px solid #ebeef5;
  border-radius: 6px;
  padding: 6px 10px;
}

.paragraph-item {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 7px 4px;
  border-bottom: 1px solid #f2f6fc;
  font-size: 13px;
  line-height: 1.6;
}

.p-index {
  color: #909399;
  font-family: monospace;
  flex-shrink: 0;
  min-width: 44px;
}

.p-len {
  color: #409eff;
  font-size: 12px;
  flex-shrink: 0;
  min-width: 46px;
}

.p-text {
  color: #303133;
  word-break: break-word;
}

.empty-tip {
  text-align: center;
  color: #909399;
  padding: 30px 0;
  font-size: 13px;
}

.split-preview-box {
  min-height: 120px;
  border: 1px solid #ebeef5;
  border-radius: 6px;
  padding: 12px;
  background: #fafafa;
}

.split-error-tip {
  color: #f56c6c;
  font-size: 13px;
  padding: 10px 0;
}

.id-shift-notice {
  font-size: 13px;
  color: #303133;
  line-height: 1.6;
}

.shift-sample {
  color: #606266;
}

.state3-warn {
  margin-top: 6px;
  color: #e6a23c;
  font-size: 12px;
}

.batch-summary-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 10px;
}

.chunk-dist {
  font-size: 12px;
  color: #303133;
}

.parts-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.skipped-box {
  margin-top: 12px;
  padding: 8px 12px;
  background: #f5f7fa;
  border-radius: 6px;
}

.skipped-title {
  font-size: 12px;
  color: #606266;
  margin-bottom: 6px;
}

.skipped-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
</style>

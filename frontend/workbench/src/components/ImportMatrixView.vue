<script setup lang="ts">
import { computed, nextTick, ref } from 'vue';
import { NButton, NInput, NSelect, NTag, useMessage } from 'naive-ui';
import { api } from '../api';

export type MatrixColumn = {
  column: number;
  raw: string;
  label: string;
  planned_date: string;
  signed_status: string;
};

export type MatrixCell = {
  candidate_id: string;
  coordinate: string;
  row: number;
  column: number;
  raw_text: string;
  display_text: string;
  existing_text: string;
  lifecycle: string;
  status: string;
  has_issue: boolean;
  issue_title: string;
  risk_level: string;
  task_id?: string | null;
  is_stray_footer: boolean;
  is_modified: boolean;
  is_excluded: boolean;
  modifications_summary: string;
  has_comment: boolean;
  comment: string;
  committed_version_id?: string | null;
  worksheet_id?: string | null;
  is_invalidated?: boolean;
  invalidation_reason?: string;
};

export type MatrixRow = {
  row: number;
  test_item: string;
  interpreted_item: string;
  method: string;
  criterion: string;
  is_stray_note: boolean;
  has_issue: boolean;
  has_modified: boolean;
  all_excluded: boolean;
  cells: Record<string, MatrixCell>;
};

export type MatrixSubTable = {
  block_id: string;
  index: number;
  batch: string;
  study_title: string;
  sample_type: string;
  study: string;
  study_label: string;
  condition: string;
  temperature: string;
  humidity: string;
  orientation: string;
  light: string;
  presentation: string;
  study_id: string;
  start_date: string;
  storage_location: string;
  equipment: string;
  location: string;
  material_stage: string;
  process_scale: string;
  batch_phase: string;
  linked_worksheet_id?: string | null;
  linked_worksheet_name?: string;
  linked_sample_id?: string | null;
  missing_template_fields: string[];
  columns: MatrixColumn[];
  rows: MatrixRow[];
  candidate_ids: string[];
  draft_candidate_ids: string[];
  candidate_count: number;
  issue_count: number;
  modified_count: number;
  excluded_count: number;
};

const props = defineProps<{
  previewId: string;
  section: string;
  project: string;
  baseRevision: number;
  isCommitted: boolean;
  subTables: MatrixSubTable[];
  activeCandidateId?: string;
  disabled?: boolean;
}>();

const emit = defineEmits<{
  selectCell: [candidateId: string];
  updated: [];
}>();

const message = useMessage();

type FilterMode = 'all' | 'issues' | 'modified' | 'excluded';
const filterMode = ref<FilterMode>('all');
const flashedCellId = ref('');

// Per-subtable inline metadata quick-fill
const editingBlockId = ref<string | null>(null);
const savingBlock = ref(false);
const blockDraft = ref({
  orientation: '',
  presentation: '',
  study_id: '',
  storage_location: '',
  process_scale: '',
  batch_phase: '',
  reason: '',
});

const orientationOptions = [
  { label: '未注明', value: '' },
  { label: '正置', value: '正置' },
  { label: '倒置', value: '倒置' },
  { label: '平放', value: '平放' },
];
const scaleOptions = ['15L', '50L', '200L', '500L', '2000L', '6000L'].map(v => ({ label: v, value: v }));
const phaseOptions = ['研发/小试', '中试', '毒理批', '临床批(GMP)', '工艺验证(PPQ)', '商业化'].map(v => ({ label: v, value: v }));

const totals = computed(() => {
  let issues = 0, modified = 0, excluded = 0;
  for (const st of props.subTables) {
    issues += st.issue_count;
    modified += st.modified_count;
    excluded += st.excluded_count;
  }
  return { issues, modified, excluded };
});

function visibleRows(st: MatrixSubTable): MatrixRow[] {
  if (filterMode.value === 'all') return st.rows;
  if (filterMode.value === 'issues') return st.rows.filter(r => r.has_issue || r.is_stray_note);
  if (filterMode.value === 'modified') return st.rows.filter(r => r.has_modified);
  if (filterMode.value === 'excluded') {
    return st.rows.filter(r => Object.values(r.cells).some(c => c.is_excluded));
  }
  return st.rows;
}

function openBlockEdit(st: MatrixSubTable) {
  if (editingBlockId.value === st.block_id) {
    editingBlockId.value = null;
    return;
  }
  editingBlockId.value = st.block_id;
  blockDraft.value = {
    orientation: st.orientation || '',
    presentation: st.presentation || '',
    study_id: st.study_id || '',
    storage_location: st.storage_location || '',
    process_scale: st.process_scale || '',
    batch_phase: st.batch_phase || '',
    reason: `补全小表 ${st.batch} 的模板缺失信息`,
  };
}

async function saveBlockEdit(st: MatrixSubTable) {
  if (savingBlock.value) return;
  savingBlock.value = true;
  try {
    if (!props.isCommitted) {
      const fields: Record<string, string> = {};
      if (blockDraft.value.presentation.trim()) fields.presentation = blockDraft.value.presentation.trim();
      if (blockDraft.value.study_id.trim()) fields.study_id = blockDraft.value.study_id.trim();
      if (blockDraft.value.orientation !== st.orientation) {
        const parts = [st.temperature, st.humidity, st.light, blockDraft.value.orientation].filter(Boolean);
        if (parts.length) fields.condition = parts.join(' · ');
      }
      if (!Object.keys(fields).length) {
        message.warning('请填写至少一项需要补全的信息。');
        return;
      }
      await api(`/previews/${encodeURIComponent(props.previewId)}/shared`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          base_revision: props.baseRevision,
          idempotency_key: crypto.randomUUID(),
          reason: blockDraft.value.reason.trim() || `补全批次 ${st.batch} 身份信息`,
          candidate_ids: st.draft_candidate_ids,
          fields,
        }),
      });
      message.success(`已更新小表 ${st.batch} 的身份信息`);
    } else {
      await api(`/previews/${encodeURIComponent(props.previewId)}/v5/committed-metadata`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          section: props.section,
          batch: st.batch,
          orientation: blockDraft.value.orientation,
          specification_text: blockDraft.value.presentation.trim() || undefined,
          protocol_number: blockDraft.value.study_id.trim() || undefined,
          storage_location: blockDraft.value.storage_location.trim() || undefined,
          process_scale: blockDraft.value.process_scale.trim() || undefined,
          batch_phase: blockDraft.value.batch_phase.trim() || undefined,
          reason: blockDraft.value.reason.trim() || `补全批次 ${st.batch} 元数据`,
        }),
      });
      message.success(`已更新 ${st.batch} 对应研究表的元数据与显示名称`);
    }
    editingBlockId.value = null;
    emit('updated');
  } catch (e) {
    message.error((e as Error).message);
  } finally {
    savingBlock.value = false;
  }
}

function jumpToBlock(blockId: string) {
  const el = document.getElementById('matrix-block-' + blockId);
  el?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

async function locateCandidate(candidateId: string) {
  filterMode.value = 'all';
  await nextTick();
  const el = document.getElementById('matrix-cell-' + candidateId);
  if (el) {
    el.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'center' });
    flashedCellId.value = candidateId;
    window.setTimeout(() => {
      if (flashedCellId.value === candidateId) flashedCellId.value = '';
    }, 2200);
  }
}

defineExpose({ locateCandidate });

function cellClass(cell?: MatrixCell) {
  if (!cell) return 'cell-empty';
  return {
    'cell-clickable': true,
    'cell-active': cell.candidate_id === props.activeCandidateId,
    'cell-flashed': cell.candidate_id === flashedCellId.value,
    'cell-issue': cell.has_issue && !cell.is_excluded && !cell.is_invalidated,
    'cell-stray': cell.is_stray_footer && !cell.is_excluded && !cell.is_invalidated,
    'cell-modified': cell.is_modified && !cell.has_issue && !cell.is_excluded && !cell.is_invalidated,
    'cell-excluded': cell.is_excluded || cell.is_invalidated,
    'cell-committed': cell.lifecycle === 'submitted' && !cell.is_modified && !cell.is_stray_footer && !cell.is_invalidated,
  };
}

function firstRowCandidateId(row: MatrixRow): string | undefined {
  const cells = Object.values(row.cells);
  const flagged = cells.find(c => c.has_issue || c.is_stray_footer || c.is_modified);
  return (flagged || cells[0])?.candidate_id;
}

function cellTooltip(cell: MatrixCell): string {
  const lines = [`${cell.coordinate}`];
  if (cell.is_invalidated) lines.push(`已留痕作废：${cell.invalidation_reason || '已取消采用'}`);
  if (cell.has_issue) lines.push(`待核对：${cell.issue_title}`);
  if (cell.is_stray_footer) lines.push('原表未标检项（疑似表底备注）');
  if (cell.is_modified) lines.push(`已修改：${cell.modifications_summary}`);
  if (cell.is_excluded) lines.push('已排除（不入库）');
  if (cell.has_comment) lines.push(`原件批注：${cell.comment}`);
  if (cell.raw_text && cell.raw_text !== cell.display_text) lines.push(`原文：${cell.raw_text}`);
  return lines.join('\n');
}
</script>

<template>
  <section class="import-matrix-root">
    <!-- Quick Sub-table Jump Bar + Status Filter Bar -->
    <div class="matrix-nav-bar">
      <div class="block-pills">
        <span class="nav-label">本表包含 {{ subTables.length }} 个小表：</span>
        <button
          v-for="st in subTables"
          :key="st.block_id"
          type="button"
          class="block-pill"
          @click="jumpToBlock(st.block_id)"
        >
          <span>#{{ st.index }} {{ st.batch }}</span>
          <span v-if="st.issue_count" class="pill-badge pill-red">{{ st.issue_count }} 异常</span>
          <span v-else-if="st.modified_count" class="pill-badge pill-blue">{{ st.modified_count }} 改</span>
          <span v-else class="pill-badge pill-green">正常</span>
        </button>
      </div>

      <div class="filter-pills">
        <NButton size="tiny" :type="filterMode === 'all' ? 'primary' : 'default'" :secondary="filterMode !== 'all'" @click="filterMode = 'all'">
          全部行
        </NButton>
        <NButton size="tiny" :type="filterMode === 'issues' ? 'warning' : 'default'" :secondary="filterMode !== 'issues'" @click="filterMode = 'issues'">
          仅看异常 ({{ totals.issues }})
        </NButton>
        <NButton size="tiny" :type="filterMode === 'modified' ? 'info' : 'default'" :secondary="filterMode !== 'modified'" @click="filterMode = 'modified'">
          仅看已改 ({{ totals.modified }})
        </NButton>
        <NButton v-if="totals.excluded > 0" size="tiny" :type="filterMode === 'excluded' ? 'default' : 'default'" :secondary="filterMode !== 'excluded'" @click="filterMode = 'excluded'">
          已排除 ({{ totals.excluded }})
        </NButton>
      </div>
    </div>

    <!-- Legend -->
    <div class="matrix-legend">
      <span class="legend-item"><i class="dot dot-issue"></i>红/黄格：待核对异常（点击打开右侧抽屉处理）</span>
      <span class="legend-item"><i class="dot dot-mod"></i>蓝格：已人工修改</span>
      <span class="legend-item"><i class="dot dot-excl"></i>灰删格：已排除不入库</span>
      <span class="legend-item"><i class="dot dot-ok"></i>白/浅绿格：正常解析（点击任意格可核对原件）</span>
    </div>

    <!-- Sub-table Cards in Original Excel Layout -->
    <article
      v-for="st in subTables"
      :id="'matrix-block-' + st.block_id"
      :key="st.block_id"
      class="subtable-card"
    >
      <!-- Original-style Sub-table Header Banner -->
      <div class="subtable-header">
        <div class="subtable-title-row">
          <div class="subtable-title-left">
            <span class="subtable-idx">小表 {{ st.index }} / {{ subTables.length }}</span>
            <strong class="subtable-batch">{{ st.batch }}</strong>
            <NTag size="small" type="info" :bordered="false">
              {{ [st.sample_type, st.study_label, st.orientation].filter(Boolean).join('') || '待确认类型' }}
            </NTag>
            <NTag v-if="st.temperature || st.humidity" size="small" :bordered="false">
              {{ [st.temperature, st.humidity].filter(Boolean).join(' · ') }}
            </NTag>
            <NTag v-if="st.material_stage" size="small" type="success" :bordered="false">{{ st.material_stage }}</NTag>
            <NTag v-if="st.process_scale" size="small" type="primary" :bordered="false">{{ st.process_scale }}</NTag>
            <NTag v-if="st.batch_phase" size="small" type="primary" :bordered="false">{{ st.batch_phase }}</NTag>
          </div>
          <div class="subtable-title-right">
            <RouterLink
              v-if="st.linked_worksheet_id"
              class="ws-jump-link"
              :to="'/worksheets/' + encodeURIComponent(st.linked_worksheet_id)"
            >
              打开研究表：{{ st.linked_worksheet_name || st.batch }} →
            </RouterLink>
            <NButton
              v-if="!isCommitted || st.linked_worksheet_id"
              size="tiny"
              secondary
              type="primary"
              :disabled="disabled || savingBlock"
              @click="openBlockEdit(st)"
            >
              {{ editingBlockId === st.block_id ? '收起' : '补齐小表信息' }}
            </NButton>
          </div>
        </div>

        <!-- Original Meta Strip (Storage Location, Start Date, Spec, Protocol) -->
        <div class="subtable-meta-grid">
          <span><b>存放位置：</b>{{ st.storage_location || '—' }}</span>
          <span><b>放入时间：</b>{{ st.start_date || '—' }}</span>
          <span><b>规格：</b>{{ st.presentation || '未注明' }}</span>
          <span><b>方案编号：</b>{{ st.study_id || '未注明' }}</span>
          <span v-if="st.study_title"><b>原表标题：</b>{{ st.study_title }}</span>
        </div>

        <!-- Template Gap Strip -->
        <div v-if="st.missing_template_fields.length" class="template-gap-strip">
          <span class="gap-label">距最新标准模板（T1–T5）还缺：</span>
          <NTag v-for="field in st.missing_template_fields" :key="field" size="tiny" type="warning" :bordered="false">
            {{ field }}
          </NTag>
        </div>

        <!-- Inline Quick-Fill for this Sub-table -->
        <div v-if="editingBlockId === st.block_id" class="block-edit-box">
          <div class="block-edit-grid">
            <label>
              <span>放置方式</span>
              <NSelect v-model:value="blockDraft.orientation" size="small" :options="orientationOptions" />
            </label>
            <label>
              <span>规格</span>
              <NInput v-model:value="blockDraft.presentation" size="small" placeholder="如：30 mg/mL，4 mL/瓶" />
            </label>
            <label>
              <span>方案编号</span>
              <NInput v-model:value="blockDraft.study_id" size="small" placeholder="如：STB(C)-QC-..." />
            </label>
            <label v-if="isCommitted">
              <span>存放位置</span>
              <NInput v-model:value="blockDraft.storage_location" size="small" placeholder="如：A-8111N" />
            </label>
            <label v-if="isCommitted">
              <span>工艺规模</span>
              <NSelect v-model:value="blockDraft.process_scale" size="small" filterable tag clearable :options="scaleOptions" placeholder="15L / 200L / 2000L" />
            </label>
            <label v-if="isCommitted">
              <span>批次阶段</span>
              <NSelect v-model:value="blockDraft.batch_phase" size="small" filterable tag clearable :options="phaseOptions" placeholder="毒理批 / 临床批(GMP)" />
            </label>
          </div>
          <div class="block-edit-actions">
            <NInput v-model:value="blockDraft.reason" size="small" placeholder="修改依据" style="max-width: 340px;" />
            <NButton size="small" type="primary" :loading="savingBlock" @click="saveBlockEdit(st)">保存本小表信息</NButton>
            <NButton size="small" :disabled="savingBlock" @click="editingBlockId = null">取消</NButton>
          </div>
        </div>
      </div>

      <!-- Original-Layout Data Table -->
      <div class="excel-table-wrap">
        <table class="excel-matrix-table">
          <thead>
            <tr>
              <th class="col-row">行</th>
              <th class="col-item">检测项目</th>
              <th class="col-method">方法</th>
              <th class="col-crit">质量标准</th>
              <th v-for="col in st.columns" :key="col.column" class="col-tp">
                <div class="tp-main">{{ col.label }}</div>
                <div v-if="col.planned_date" class="tp-sub">{{ col.planned_date }}</div>
                <div v-if="col.signed_status" class="tp-signed">{{ col.signed_status }}</div>
              </th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!visibleRows(st).length">
              <td :colspan="4 + st.columns.length" class="empty-filter-row">
                当前筛选条件下本小表无匹配行。
              </td>
            </tr>
            <tr
              v-for="row in visibleRows(st)"
              :key="row.row"
              :class="{ 'row-stray': row.is_stray_note, 'row-excluded': row.all_excluded }"
            >
              <td class="col-row">{{ row.row }}</td>
              <td
                class="col-item"
                :class="{ 'cell-clickable': Boolean(firstRowCandidateId(row)) }"
                @click="firstRowCandidateId(row) && emit('selectCell', firstRowCandidateId(row)!)"
              >
                <div class="item-text">{{ row.test_item }}</div>
                <NTag v-if="row.is_stray_note" size="tiny" type="warning" :bordered="false" style="margin-top: 2px;">
                  无检项·疑似表底备注（点击处理）
                </NTag>
              </td>
              <td class="col-method">{{ row.method || '—' }}</td>
              <td class="col-crit">{{ row.criterion || '—' }}</td>
              <td
                v-for="col in st.columns"
                :id="row.cells[String(col.column)] ? 'matrix-cell-' + row.cells[String(col.column)].candidate_id : undefined"
                :key="col.column"
                class="col-val"
                :class="cellClass(row.cells[String(col.column)])"
                :title="row.cells[String(col.column)] ? cellTooltip(row.cells[String(col.column)]) : ''"
                @click="row.cells[String(col.column)] && emit('selectCell', row.cells[String(col.column)].candidate_id)"
              >
                <template v-if="row.cells[String(col.column)]">
                  <div class="val-badges">
                    <span v-if="row.cells[String(col.column)].is_invalidated" class="mini-badge badge-excl">已作废</span>
                    <span v-else-if="row.cells[String(col.column)].has_issue && !row.cells[String(col.column)].is_excluded" class="mini-badge badge-issue">
                      {{ row.cells[String(col.column)].is_stray_footer ? '备注?' : '待核' }}
                    </span>
                    <span v-if="row.cells[String(col.column)].is_modified && !row.cells[String(col.column)].is_invalidated" class="mini-badge badge-mod">已改</span>
                    <span v-if="row.cells[String(col.column)].is_excluded" class="mini-badge badge-excl">已排</span>
                    <span v-if="row.cells[String(col.column)].has_comment" class="mini-badge badge-comment">注</span>
                  </div>
                  <div class="val-text">{{ row.cells[String(col.column)].display_text || '—' }}</div>
                </template>
                <span v-else class="val-blank">—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </article>
  </section>
</template>

<style scoped>
.import-matrix-root {
  display: flex;
  flex-direction: column;
  gap: 14px;
  width: 100%;
}
.matrix-nav-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 14px;
  background: #ffffff;
  border: 1px solid #d8e2ee;
  border-radius: 10px;
}
.block-pills {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.nav-label {
  font-size: 12.5px;
  font-weight: 700;
  color: #334155;
}
.block-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border: 1px solid #cbd5e1;
  border-radius: 999px;
  background: #f8fafc;
  color: #1e293b;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.block-pill:hover {
  border-color: #2563eb;
  background: #eff6ff;
}
.pill-badge {
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
}
.pill-red { background: #fee2e2; color: #b91c1c; }
.pill-blue { background: #dbeafe; color: #1d4ed8; }
.pill-green { background: #dcfce7; color: #15803d; }

.filter-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.matrix-legend {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  font-size: 12px;
  color: #64748b;
  padding: 0 4px;
}
.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.dot {
  display: inline-block;
  width: 10px;
  height: 10px;
  border-radius: 2px;
  border: 1px solid rgba(0, 0, 0, 0.15);
}
.dot-issue { background: #fef3c7; border-color: #d97706; }
.dot-mod { background: #dbeafe; border-color: #2563eb; }
.dot-excl { background: #e2e8f0; border-color: #94a3b8; }
.dot-ok { background: #f0fdf4; border-color: #86efac; }

.subtable-card {
  background: #ffffff;
  border: 1px solid #cfdbe8;
  border-radius: 12px;
  overflow: hidden;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.05);
}
.subtable-header {
  background: #f8fafc;
  border-bottom: 1px solid #dbe4ef;
  padding: 12px 16px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.subtable-title-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.subtable-title-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
}
.subtable-idx {
  font-size: 11.5px;
  font-weight: 700;
  padding: 2px 7px;
  border-radius: 4px;
  background: #1e3a5f;
  color: #ffffff;
}
.subtable-batch {
  font-size: 15px;
  color: #0f172a;
  font-family: ui-monospace, SFMono-Regular, monospace;
}
.subtable-title-right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
.ws-jump-link {
  font-size: 12.5px;
  font-weight: 600;
  color: #0369a1;
  text-decoration: none;
}
.ws-jump-link:hover {
  text-decoration: underline;
}
.subtable-meta-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 18px;
  font-size: 12.5px;
  color: #334155;
}
.subtable-meta-grid b {
  color: #64748b;
  font-weight: 600;
}
.template-gap-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
  padding-top: 2px;
}
.gap-label {
  font-size: 12px;
  color: #92400e;
  font-weight: 600;
}
.block-edit-box {
  margin-top: 4px;
  padding: 10px 12px;
  background: #ffffff;
  border: 1px dashed #93c5fd;
  border-radius: 8px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.block-edit-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 8px;
}
.block-edit-grid label {
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.block-edit-grid label span {
  font-size: 11.5px;
  font-weight: 600;
  color: #475569;
}
.block-edit-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.excel-table-wrap {
  overflow-x: auto;
  width: 100%;
}
.excel-matrix-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
  line-height: 1.4;
}
.excel-matrix-table th,
.excel-matrix-table td {
  border: 1px solid #e2e8f0;
  padding: 6px 8px;
  vertical-align: middle;
}
.excel-matrix-table thead th {
  background: #eef4fa;
  color: #1e293b;
  font-weight: 700;
  text-align: center;
  white-space: nowrap;
}
.col-row {
  width: 38px;
  text-align: center;
  color: #94a3b8;
  font-family: ui-monospace, SFMono-Regular, monospace;
  font-size: 11.5px;
  background: #fafbfc;
}
.col-item {
  min-width: 135px;
  max-width: 185px;
  font-weight: 600;
  color: #0f172a;
  background: #ffffff;
}
.col-method {
  min-width: 105px;
  max-width: 150px;
  color: #334155;
  font-size: 12px;
}
.col-crit {
  min-width: 145px;
  max-width: 210px;
  color: #475569;
  font-size: 12px;
  white-space: pre-wrap;
}
.col-tp {
  min-width: 96px;
}
.tp-main { font-weight: 700; color: #0f172a; }
.tp-sub { font-size: 11px; color: #64748b; font-weight: 400; }
.tp-signed { font-size: 10.5px; color: #15803d; font-weight: 600; }

.col-val {
  text-align: center;
  min-width: 92px;
  max-width: 150px;
  position: relative;
  transition: background-color 0.15s ease, box-shadow 0.15s ease;
}
.cell-clickable {
  cursor: pointer;
}
.cell-clickable:hover {
  box-shadow: inset 0 0 0 2px #2563eb;
}
.cell-active {
  box-shadow: inset 0 0 0 2.5px #1d4ed8 !important;
  background: #e0f2fe !important;
}
.cell-flashed {
  animation: cellFlash 2s ease;
}
@keyframes cellFlash {
  0%, 40% { box-shadow: inset 0 0 0 3px #f59e0b; background: #fef08a; }
  100% { box-shadow: inset 0 0 0 1px #cbd5e1; }
}
.cell-issue {
  background: #fef3c7;
  color: #92400e;
}
.cell-stray {
  background: #fff7ed;
  border-color: #fdba74 !important;
}
.cell-modified {
  background: #eff6ff;
  color: #1e3a8a;
}
.cell-excluded {
  background: #f1f5f9;
  color: #94a3b8;
  text-decoration: line-through;
}
.cell-committed {
  background: #f7fdf9;
}
.row-stray td {
  border-top: 2px dashed #f59e0b;
  border-bottom: 2px dashed #f59e0b;
}
.row-excluded {
  opacity: 0.65;
}
.val-badges {
  display: flex;
  justify-content: center;
  flex-wrap: wrap;
  gap: 3px;
  margin-bottom: 2px;
}
.mini-badge {
  font-size: 10px;
  font-weight: 700;
  padding: 0 4px;
  border-radius: 3px;
  line-height: 1.45;
}
.badge-issue { background: #dc2626; color: #ffffff; }
.badge-mod { background: #2563eb; color: #ffffff; }
.badge-excl { background: #64748b; color: #ffffff; }
.badge-comment { background: #d97706; color: #ffffff; }

.val-text {
  white-space: pre-wrap;
  word-break: break-word;
}
.val-blank {
  color: #cbd5e1;
}
.empty-filter-row {
  text-align: center;
  padding: 20px !important;
  color: #94a3b8;
}
</style>

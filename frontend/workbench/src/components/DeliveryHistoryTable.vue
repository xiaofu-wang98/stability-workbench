<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { NButton, NInput, NSelect, NTag } from 'naive-ui';
import { api } from '../api';

export type DeliveryHistoryItem = {
  id: string;
  project: string;
  revision?: number;
  created_at: string;
  filename: string;
  download_filename: string;
  delivery_kind: string;
  kind_label: string;
  is_draft?: boolean;
  batches: string[];
  scope_summary: string;
  attachment_filename?: string | null;
  report_version?: string | null;
  report_changes?: string | null;
  reuse_params?: Record<string, unknown> | null;
};

type ResultDifference = {
  slot_id: string;
  change: 'added' | 'removed' | 'changed';
  batch: string;
  condition: string;
  study_id: string;
  point: string;
  item: string;
  method: string;
  method_version: string;
  before: string | null;
  after: string | null;
};

const props = defineProps<{
  deliveries: DeliveryHistoryItem[];
  activeProject: string;
  busy?: boolean;
}>();

const emit = defineEmits<{
  reuse: [params: Record<string, unknown>];
  error: [message: string];
}>();

const onlyCurrentProject = ref(Boolean(props.activeProject));
watch(() => props.activeProject, (p) => {
  if (p) onlyCurrentProject.value = true;
});

const kindFilter = ref('');
const keyword = ref('');

const kindFilterOptions = [
  { value: '', label: '全部类型' },
  { value: 'coa', label: '放行 CoA' },
  { value: 'controlled', label: '受控汇总表' },
  { value: 'confirmation', label: '阶段性确认表' },
  { value: 'xlsx', label: '原始明细表' },
  { value: 'stability', label: '稳定性考察报告' },
  { value: 'quick', label: '跨批对比报告' },
  { value: 'protocol', label: '稳定性研究方案' },
];

const filtered = computed(() => {
  const kw = keyword.value.trim().toLowerCase();
  return props.deliveries.filter(item => {
    if (onlyCurrentProject.value && props.activeProject && item.project !== props.activeProject) return false;
    if (kindFilter.value && item.delivery_kind !== kindFilter.value) return false;
    if (!kw) return true;
    const hay = [
      item.project,
      item.download_filename,
      item.kind_label,
      ...(item.batches || []),
      item.scope_summary,
      item.report_version || '',
    ].join(' ').toLowerCase();
    return hay.includes(kw);
  });
});

function kindTagType(kind: string): 'primary' | 'info' | 'success' | 'warning' | 'default' {
  if (kind === 'coa') return 'success';
  if (kind === 'controlled') return 'primary';
  if (kind === 'confirmation') return 'info';
  if (kind === 'stability' || kind === 'quick' || kind === 'protocol') return 'warning';
  return 'default';
}

function mainHref(item: DeliveryHistoryItem): string {
  return '/api/v1/' + (item.filename === 'report.zip' ? 'reports/' : 'exports/') + encodeURIComponent(item.id) + '/file';
}

// Word report version comparison
const baseline = ref<string | null>(null);
const compared = ref<string | null>(null);
const comparing = ref(false);
const comparison = ref<{ added: number; removed: number; changed: number; differences: ResultDifference[] }>();
const comparisonLimit = ref(50);
const differenceLabels = { added: '纳入范围', removed: '移出范围', changed: '采用版本变化' };

const reports = computed(() => props.deliveries.filter(item => item.filename === 'report.zip'));
const sameProjectReports = computed(() => {
  const first = reports.value.find(item => item.id === baseline.value);
  return first ? reports.value.filter(item => item.project === first.project && item.id !== first.id) : [];
});

function reportOption(item: DeliveryHistoryItem) {
  return {
    value: item.id,
    label: [item.project, item.batches.slice(0, 2).join('/'), item.report_version || item.kind_label, item.created_at]
      .filter(Boolean)
      .join(' · '),
  };
}

watch(baseline, () => { compared.value = null; });
watch([baseline, compared], () => { comparison.value = undefined; });

async function compareReports() {
  if (!baseline.value || !compared.value || comparing.value) return;
  comparing.value = true;
  try {
    comparisonLimit.value = 50;
    comparison.value = await api(
      '/deliveries/' + encodeURIComponent(compared.value) + '/compare?baseline=' + encodeURIComponent(baseline.value),
    );
  } catch (e) {
    emit('error', (e as Error).message);
  } finally {
    comparing.value = false;
  }
}
</script>

<template>
  <section class="panel history-panel">
    <div class="history-header">
      <div class="history-title-group">
        <h2>已生成文件历史（{{ filtered.length }}）</h2>
        <div v-if="activeProject" class="scope-switch">
          <NButton
            size="tiny"
            :type="onlyCurrentProject ? 'primary' : 'default'"
            :secondary="!onlyCurrentProject"
            @click="onlyCurrentProject = true"
          >
            仅看 {{ activeProject }}
          </NButton>
          <NButton
            size="tiny"
            :type="!onlyCurrentProject ? 'primary' : 'default'"
            :secondary="onlyCurrentProject"
            @click="onlyCurrentProject = false"
          >
            查看全部项目
          </NButton>
        </div>
      </div>
      <NInput
        v-model:value="keyword"
        size="small"
        clearable
        placeholder="按批号、文件名、条件或版本搜索..."
        style="max-width: 280px;"
      />
    </div>

    <!-- Type Filter Pills -->
    <div class="kind-pills-row">
      <NButton
        v-for="opt in kindFilterOptions"
        :key="opt.value"
        size="tiny"
        :type="kindFilter === opt.value ? 'primary' : 'default'"
        :secondary="kindFilter !== opt.value"
        @click="kindFilter = opt.value"
      >
        {{ opt.label }}
      </NButton>
    </div>

    <!-- Optional Word Report Diff Panel -->
    <details v-if="reports.length > 1" class="delivery-comparison">
      <summary>对比两份 Word 报告的结果差异（GMP 版本追溯）</summary>
      <div class="compare-controls">
        <label>
          <span>基准报告</span>
          <NSelect
            v-model:value="baseline"
            size="small"
            :disabled="busy || comparing"
            filterable
            clearable
            placeholder="选择基准 Word 报告..."
            style="min-width: 260px;"
            :options="reports.map(reportOption)"
          />
        </label>
        <label>
          <span>对比报告</span>
          <NSelect
            v-model:value="compared"
            size="small"
            :disabled="busy || comparing || !baseline"
            filterable
            clearable
            placeholder="选择同项目对比报告..."
            style="min-width: 260px;"
            :options="sameProjectReports.map(reportOption)"
          />
        </label>
        <NButton size="small" type="primary" :loading="comparing" :disabled="busy || !compared" @click="compareReports">
          开始对比
        </NButton>
      </div>
      <p v-if="comparison" role="status" class="compare-summary">
        纳入范围 {{ comparison.added }} 条 · 移出范围 {{ comparison.removed }} 条 · 采用版本变化 {{ comparison.changed }} 条
      </p>
      <div v-if="comparison?.differences.length" class="matrix">
        <table aria-label="Word 报告结果差异">
          <thead>
            <tr>
              <th>变化</th><th>批号</th><th>方案及条件</th><th>时间点</th><th>检项及方法</th><th>基准采用值</th><th>对比采用值</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in comparison.differences.slice(0, comparisonLimit)" :key="row.slot_id">
              <td>{{ differenceLabels[row.change] }}</td>
              <td>{{ row.batch }}</td>
              <td>{{ row.study_id }} · {{ row.condition }}</td>
              <td>{{ row.point || '放行' }}</td>
              <td>{{ row.item }} · {{ row.method }}<template v-if="row.method_version !== 'not_reported'"> · {{ row.method_version }}</template></td>
              <td>{{ row.change === 'added' ? '未纳入' : row.before ?? '尚无采用值' }}</td>
              <td>{{ row.change === 'removed' ? '未纳入' : row.after ?? '尚无采用值' }}</td>
            </tr>
          </tbody>
        </table>
        <NButton v-if="comparison.differences.length > comparisonLimit" size="small" @click="comparisonLimit += 50">显示更多</NButton>
      </div>
    </details>

    <!-- Structured History Table -->
    <div v-if="filtered.length" class="history-table-wrap">
      <table class="history-table">
        <thead>
          <tr>
            <th>文件类型</th>
            <th>项目与涵盖批号</th>
            <th>范围摘要与文件名</th>
            <th>数据版本</th>
            <th>生成时间</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in filtered" :key="item.id">
            <td class="col-type">
              <div class="type-badges">
                <NTag size="small" :type="kindTagType(item.delivery_kind)" :bordered="false">
                  {{ item.kind_label }}
                </NTag>
                <NTag v-if="item.is_draft" size="tiny" type="warning">草稿 · 0M</NTag>
                <NTag v-if="item.report_version" size="tiny" :bordered="false">{{ item.report_version }}</NTag>
              </div>
            </td>
            <td class="col-batches">
              <div class="proj-code">{{ item.project }}</div>
              <div v-if="item.batches.length" class="batch-chips">
                <span v-for="b in item.batches.slice(0, 4)" :key="b" class="batch-chip">{{ b }}</span>
                <span v-if="item.batches.length > 4" class="batch-more">+{{ item.batches.length - 4 }} 批</span>
              </div>
              <span v-else class="muted-text">全项目</span>
            </td>
            <td class="col-scope">
              <div class="filename-line" :title="item.download_filename">{{ item.download_filename }}</div>
              <div class="scope-sub">{{ item.scope_summary }}</div>
              <details v-if="item.report_changes" class="changes-note">
                <summary>变更说明</summary>
                <p>{{ item.report_changes }}</p>
              </details>
            </td>
            <td class="col-rev">
              <span v-if="item.revision != null" class="rev-pill">v{{ item.revision }}</span>
              <span v-else class="muted-text">—</span>
            </td>
            <td class="col-time">{{ item.created_at }}</td>
            <td class="col-actions">
              <div class="action-links">
                <a class="dl-btn primary" :href="mainHref(item)">
                  {{ item.filename === 'report.zip' ? '下载完整包' : '下载文件' }}
                </a>
                <a v-if="item.filename === 'report.zip'" class="dl-btn" :href="'/api/v1/reports/' + encodeURIComponent(item.id) + '/word'">
                  下载 Word
                </a>
                <a v-if="item.attachment_filename" class="dl-btn" :href="'/api/v1/exports/' + encodeURIComponent(item.id) + '/attachment'">
                  附件
                </a>
                <NButton
                  v-if="item.reuse_params"
                  size="tiny"
                  secondary
                  type="primary"
                  :disabled="busy"
                  @click="emit('reuse', item.reuse_params)"
                >
                  复用参数
                </NButton>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else class="empty-history">
      {{ onlyCurrentProject && activeProject ? `项目 ${activeProject} 暂无符合筛选条件的生成记录。` : '暂无匹配的生成记录。' }}
    </p>
  </section>
</template>

<style scoped>
.history-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.history-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
.history-title-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
.history-title-group h2 {
  margin: 0;
  font-size: 16px;
}
.scope-switch {
  display: flex;
  gap: 4px;
}
.kind-pills-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.delivery-comparison {
  background: #f8fafc;
  border: 1px solid #dbe4ef;
  border-radius: 8px;
  padding: 10px 14px;
}
.delivery-comparison summary {
  font-size: 13px;
  font-weight: 600;
  color: #1e3a5f;
  cursor: pointer;
}
.compare-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px;
  margin-top: 10px;
}
.compare-controls label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  font-weight: 600;
  color: #475569;
}
.compare-summary {
  margin: 10px 0 6px;
  font-size: 13px;
  color: #0f4c81;
  font-weight: 600;
}
.history-table-wrap {
  overflow-x: auto;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
}
.history-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}
.history-table th,
.history-table td {
  padding: 9px 10px;
  border-bottom: 1px solid #f1f5f9;
  text-align: left;
  vertical-align: top;
}
.history-table thead th {
  background: #f8fafc;
  color: #475569;
  font-weight: 700;
  white-space: nowrap;
}
.type-badges {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
}
.proj-code {
  font-weight: 700;
  color: #0f172a;
  margin-bottom: 3px;
}
.batch-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.batch-chip {
  font-family: ui-monospace, SFMono-Regular, monospace;
  font-size: 11.5px;
  padding: 1px 6px;
  border-radius: 4px;
  background: #eef4fa;
  color: #1e3a5f;
}
.batch-more {
  font-size: 11.5px;
  color: #64748b;
}
.filename-line {
  font-weight: 600;
  color: #0f172a;
  word-break: break-all;
}
.scope-sub {
  font-size: 12px;
  color: #64748b;
  margin-top: 2px;
}
.changes-note {
  margin-top: 4px;
  font-size: 12px;
  color: #475569;
}
.changes-note p {
  margin: 4px 0 0;
  white-space: pre-wrap;
}
.rev-pill {
  font-family: ui-monospace, SFMono-Regular, monospace;
  font-size: 11.5px;
  padding: 2px 6px;
  border-radius: 4px;
  background: #f1f5f9;
  color: #475569;
}
.col-time {
  white-space: nowrap;
  color: #64748b;
  font-size: 12px;
}
.action-links {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.dl-btn {
  display: inline-flex;
  align-items: center;
  padding: 3px 9px;
  border-radius: 5px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #1e293b;
  font-size: 12px;
  font-weight: 600;
  text-decoration: none;
  white-space: nowrap;
}
.dl-btn.primary {
  background: #0f4c81;
  border-color: #0f4c81;
  color: #ffffff;
}
.dl-btn:hover {
  opacity: 0.9;
}
.muted-text {
  color: #94a3b8;
  font-size: 12px;
}
.empty-history {
  margin: 8px 0;
  color: #64748b;
  font-size: 13px;
}
</style>

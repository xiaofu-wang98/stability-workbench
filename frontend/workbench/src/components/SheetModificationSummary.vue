<script setup lang="ts">
import { computed, ref } from 'vue';
import { NButton, NTag } from 'naive-ui';

export type ModificationItem = {
  sequence: number;
  candidate_id: string | null;
  coordinate: string;
  row: number;
  column: number;
  batch: string;
  item: string;
  time_point: string;
  raw_result: string;
  action: string;
  action_label: string;
  summary: string;
  reason: string;
  created_at: string;
  lifecycle: string;
  committed_version_id?: string | null;
  worksheet_id?: string | null;
  worksheet_name?: string;
  is_manual_cell_edit?: boolean;
};

const props = defineProps<{
  modifications: ModificationItem[];
}>();

const emit = defineEmits<{
  locate: [candidateId: string];
}>();

const expanded = ref(false);

const manualEditCount = computed(() =>
  props.modifications.filter(m => m.action === 'correct_extraction' || m.action === 'edit_candidate').length
);
const excludedCount = computed(() =>
  props.modifications.filter(m => m.action === 'withdraw_candidate' || m.action === 'classify_region' || m.lifecycle === 'withdrawn').length
);
const resolvedIssueCount = computed(() =>
  props.modifications.filter(m => m.action === 'resolve_issue').length
);
</script>

<template>
  <section v-if="modifications.length" class="mod-summary-strip">
    <div class="mod-header" @click="expanded = !expanded">
      <div class="mod-header-left">
        <span class="mod-title">本表改动与核对留痕（共 {{ modifications.length }} 条）</span>
        <NTag v-if="manualEditCount" size="small" type="info" :bordered="false">单格/批量修改 {{ manualEditCount }}</NTag>
        <NTag v-if="resolvedIssueCount" size="small" type="success" :bordered="false">异常核对 {{ resolvedIssueCount }}</NTag>
        <NTag v-if="excludedCount" size="small" type="warning" :bordered="false">排除/表外 {{ excludedCount }}</NTag>
      </div>
      <NButton size="tiny" text type="primary">
        {{ expanded ? '收起明细 ▲' : '展开查看每处改了什么 / 入库去哪了 ▼' }}
      </NButton>
    </div>

    <div v-if="expanded" class="mod-table-wrap">
      <table class="mod-table">
        <thead>
          <tr>
            <th>原件位置</th>
            <th>操作</th>
            <th>批号 / 检项 / 时间点</th>
            <th>修改内容</th>
            <th>依据</th>
            <th>入库去向与定位</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="m in modifications" :key="m.sequence + ':' + (m.candidate_id || '')" :class="{ 'is-highlight': m.is_manual_cell_edit }">
            <td class="coord-cell">{{ m.coordinate }}</td>
            <td>
              <NTag
                size="tiny"
                :type="m.action === 'correct_extraction' ? 'info' : m.lifecycle === 'withdrawn' ? 'warning' : 'success'"
              >
                {{ m.action_label }}
              </NTag>
            </td>
            <td>
              <div class="meta-main">{{ m.item }}</div>
              <div class="meta-sub">{{ [m.batch, m.time_point].filter(Boolean).join(' · ') }}</div>
            </td>
            <td class="summary-cell">{{ m.summary }}</td>
            <td class="reason-cell">{{ m.reason || '—' }}</td>
            <td class="action-cell">
              <NButton v-if="m.candidate_id" size="tiny" secondary type="primary" @click="emit('locate', m.candidate_id)">
                定位原格
              </NButton>
              <RouterLink v-if="m.worksheet_id" class="ws-link" :to="'/worksheets/' + encodeURIComponent(m.worksheet_id)">
                {{ m.worksheet_name || '打开研究表' }} →
              </RouterLink>
              <span v-else-if="m.lifecycle === 'withdrawn'" class="muted-tag">未入库</span>
              <span v-else-if="m.lifecycle === 'draft'" class="muted-tag">草稿待写入</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<style scoped>
.mod-summary-strip {
  width: 100%;
  background: #f6f9fe;
  border: 1px solid #c9dcf5;
  border-radius: 10px;
  padding: 9px 14px;
}
.mod-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  cursor: pointer;
}
.mod-header-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.mod-title {
  font-size: 13px;
  font-weight: 700;
  color: #1e3a5f;
}
.mod-table-wrap {
  margin-top: 10px;
  max-height: 290px;
  overflow: auto;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
}
.mod-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}
.mod-table th, .mod-table td {
  padding: 7px 10px;
  border-bottom: 1px solid #f1f5f9;
  text-align: left;
  vertical-align: top;
}
.mod-table th {
  background: #f8fafc;
  color: #475569;
  position: sticky;
  top: 0;
  z-index: 1;
}
.mod-table tr.is-highlight {
  background: #eff6ff;
}
.coord-cell {
  font-family: ui-monospace, SFMono-Regular, monospace;
  font-weight: 700;
  color: #0f4c81;
  white-space: nowrap;
}
.meta-main {
  font-weight: 600;
  color: #0f172a;
}
.meta-sub {
  font-size: 11.5px;
  color: #64748b;
}
.summary-cell {
  white-space: pre-wrap;
  color: #1e293b;
  max-width: 280px;
}
.reason-cell {
  color: #475569;
  max-width: 220px;
}
.action-cell {
  display: flex;
  flex-direction: column;
  gap: 4px;
  align-items: flex-start;
  min-width: 140px;
}
.ws-link {
  font-size: 12px;
  color: #0369a1;
  text-decoration: none;
  font-weight: 600;
}
.ws-link:hover {
  text-decoration: underline;
}
.muted-tag {
  font-size: 11.5px;
  color: #94a3b8;
}
</style>

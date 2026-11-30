<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { NButton, NCollapse, NCollapseItem, NInput, NModal, NSelect, NTag, useMessage } from 'naive-ui';
import { api } from '../api';

type AuditSample = {
  rule_code: string;
  rule_label: string;
  field: string;
  section: string;
  row: number;
  column: number;
  raw_value: string;
  cleaned_value: string;
  reason: string;
};
type CleaningAuditPayload = {
  total: number;
  by_rule: { rule_code: string; rule_label: string; count: number }[];
  samples: AuditSample[];
};

const props = defineProps<{
  previewId: string;
  section?: string | null;
  project: string;
}>();

const message = useMessage();
const audit = ref<CleaningAuditPayload | null>(null);
const promoteModal = ref(false);
const promoting = ref(false);
const promoteForm = ref({
  name_zh: '',
  name_en: '',
  method: '',
  unit: '',
  category_code: 'purity_impurity',
  aliases_text: '',
});

const categoryOptions = [
  { label: '1.鉴别 / Identification', value: 'identification' },
  { label: '2.纯度和杂质 / Purity and Impurities', value: 'purity_impurity' },
  { label: '3.效价 / Potency', value: 'potency' },
  { label: '4.含量 / Content', value: 'content' },
  { label: '5.安全性 / Safety', value: 'safety' },
  { label: '6.理化与其它 / General Tests', value: 'physicochemical_other' },
];

const realSamples = computed(() =>
  (audit.value?.samples || []).filter(s => s.raw_value !== s.cleaned_value || s.rule_code === 'exception_ref_extraction')
);

function formatVisibleWhitespace(value: string): string {
  return (value || '').replace(/\r?\n/g, ' ↵ ');
}

function cellCoord(row: number, col: number): string {
  let name = '';
  for (let v = col; v > 0; v = Math.floor((v - 1) / 26)) {
    name = String.fromCharCode(65 + ((v - 1) % 26)) + name;
  }
  return `${name}${row}`;
}

async function loadAudit() {
  if (!props.previewId) {
    audit.value = null;
    return;
  }
  try {
    const qs = props.section ? '?section=' + encodeURIComponent(props.section) : '';
    audit.value = await api<CleaningAuditPayload>(
      '/previews/' + encodeURIComponent(props.previewId) + '/cleaning-audit' + qs,
    );
  } catch {
    audit.value = null;
  }
}

async function submitPromote() {
  if (!promoteForm.value.name_zh.trim() || !props.project) {
    message.warning('请填写中文标准检项名称');
    return;
  }
  promoting.value = true;
  try {
    const aliases = promoteForm.value.aliases_text
      .split(/[,，、\n]/)
      .map(s => s.trim())
      .filter(Boolean);
    await api('/projects/' + encodeURIComponent(props.project) + '/catalog/promote', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name_zh: promoteForm.value.name_zh.trim(),
        name_en: promoteForm.value.name_en.trim(),
        method: promoteForm.value.method.trim(),
        unit: promoteForm.value.unit.trim(),
        category_code: promoteForm.value.category_code,
        aliases,
        also_add_to_project: true,
      }),
    });
    message.success(`已收入项目与平台总词典：${promoteForm.value.name_zh.trim()}`);
    promoteModal.value = false;
    promoteForm.value = { name_zh: '', name_en: '', method: '', unit: '', category_code: 'purity_impurity', aliases_text: '' };
  } catch (e) {
    message.error((e as Error).message);
  } finally {
    promoting.value = false;
  }
}

watch(() => [props.previewId, props.section], () => { void loadAudit(); }, { immediate: true });
</script>

<template>
  <div v-if="(audit && audit.total > 0) || project" class="audit-strip" :class="{ 'audit-strip-minimal': !audit || audit.total === 0 }">
    <div class="audit-strip-header">
      <div class="audit-badges">
        <template v-if="audit && audit.total > 0">
          <NTag type="success" size="small" :bordered="false">
            系统已自动统一格式 {{ audit.total }} 处（仅留痕备查，无需你处理）
          </NTag>
          <NTag v-for="rule in audit.by_rule" :key="rule.rule_code" size="small" :bordered="false">
            {{ rule.rule_label }}：{{ rule.count }}
          </NTag>
        </template>
        <span v-else class="minimal-hint">本工作表无自动格式改写，原值直接进入解析。</span>
      </div>
      <NButton v-if="project" size="tiny" secondary type="primary" @click="promoteModal = true">
        + 未收录检项一键收入词典
      </NButton>
    </div>

    <NCollapse v-if="audit && audit.total > 0 && realSamples.length" style="margin-top: 8px;">
      <NCollapseItem :title="`展开查看格式统一对照（展示 ${realSamples.length} 条实质改写 · 仅作审计留痕）`" name="samples">
        <div class="audit-table-wrap">
          <table class="audit-table">
            <thead>
              <tr>
                <th>坐标</th>
                <th>统一规则与说明</th>
                <th>原文（↵ 表示原格换行）</th>
                <th>规范后值</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(s, idx) in realSamples" :key="idx">
                <td class="coord-col">{{ cellCoord(s.row, s.column) }} <small>({{ s.field }})</small></td>
                <td>
                  <div class="rule-title">{{ s.rule_label }}</div>
                  <div class="rule-reason">{{ s.reason }}</div>
                </td>
                <td class="mono-raw"><span class="diff-old">{{ formatVisibleWhitespace(s.raw_value) }}</span></td>
                <td class="mono-clean"><span class="diff-new">{{ formatVisibleWhitespace(s.cleaned_value) }}</span></td>
              </tr>
            </tbody>
          </table>
        </div>
      </NCollapseItem>
    </NCollapse>

    <NModal v-model:show="promoteModal" preset="card" title="一键收入本项目词典并提升至平台总词典" style="width: 500px;">
      <div class="promote-form">
        <label>一级大类</label>
        <NSelect v-model:value="promoteForm.category_code" :options="categoryOptions" />
        <label>标准中文检项名（必填）</label>
        <NInput v-model:value="promoteForm.name_zh" placeholder="例如：聚山梨酯80含量" />
        <label>英文名（可选）</label>
        <NInput v-model:value="promoteForm.name_en" placeholder="例如：Polysorbate 80 Content" />
        <label>分析方法（可选）</label>
        <NInput v-model:value="promoteForm.method" placeholder="例如：HPLC-CAD法" />
        <label>标准单位（可选）</label>
        <NInput v-model:value="promoteForm.unit" placeholder="例如：mg/mL" />
        <label>原表别名（逗号分隔，下次导入自动归一化命中）</label>
        <NInput v-model:value="promoteForm.aliases_text" placeholder="例如：PS80, 吐温80" />
      </div>
      <template #footer>
        <div style="display: flex; justify-content: flex-end; gap: 8px;">
          <NButton @click="promoteModal = false">取消</NButton>
          <NButton type="primary" :loading="promoting" @click="submitPromote">确认收入词典</NButton>
        </div>
      </template>
    </NModal>
  </div>
</template>

<style scoped>
.audit-strip {
  background: #f8fafc;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  padding: 9px 14px;
  margin-bottom: 10px;
}
.audit-strip-minimal {
  background: #fafbfc;
  border-color: #e2e8f0;
  padding: 6px 12px;
}
.minimal-hint {
  font-size: 12px;
  color: #64748b;
}
.audit-strip-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.audit-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.audit-table-wrap {
  max-height: 240px;
  overflow: auto;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
}
.audit-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}
.audit-table th, .audit-table td {
  padding: 6px 10px;
  border-bottom: 1px solid #f1f5f9;
  text-align: left;
  vertical-align: top;
}
.audit-table th {
  background: #f8fafc;
  color: #475569;
}
.coord-col {
  font-family: ui-monospace, SFMono-Regular, monospace;
  font-weight: 700;
  white-space: nowrap;
}
.coord-col small {
  font-weight: 400;
  color: #94a3b8;
}
.rule-title { font-weight: 600; color: #334155; }
.rule-reason { font-size: 11.5px; color: #64748b; }
.mono-raw, .mono-clean {
  font-family: ui-monospace, SFMono-Regular, monospace;
}
.diff-old {
  background: #fef2f2;
  color: #991b1b;
  padding: 1px 5px;
  border-radius: 4px;
}
.diff-new {
  background: #f0fdf4;
  color: #15803d;
  font-weight: 600;
  padding: 1px 5px;
  border-radius: 4px;
}
.promote-form {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.promote-form label {
  font-size: 13px;
  font-weight: 600;
  color: #334155;
  margin-top: 2px;
}
</style>

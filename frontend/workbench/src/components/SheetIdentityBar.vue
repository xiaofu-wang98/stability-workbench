<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { NButton, NInput, NSelect, NTag, useMessage } from 'naive-ui';
import { api } from '../api';

export type SheetIdentitySummary = {
  sample_type: string;
  study: string;
  study_label: string;
  condition: string;
  temperature: string;
  humidity: string;
  orientation: string;
  light: string;
  draft_candidate_ids: string[];
  total_candidates: number;
  sub_table_count: number;
};

const props = defineProps<{
  previewId: string;
  section: string;
  baseRevision: number;
  isCommitted: boolean;
  identity: SheetIdentitySummary;
  hasLinkedWorksheets: boolean;
  disabled?: boolean;
}>();

const emit = defineEmits<{ updated: [] }>();
const message = useMessage();

const editing = ref(false);
const saving = ref(false);

const sampleType = ref('');
const study = ref('');
const orientation = ref('');
const temperature = ref('');
const humidity = ref('');
const specificationText = ref('');
const protocolNumber = ref('');
const processScale = ref('');
const batchPhase = ref('');
const reason = ref('');

const sampleTypeOptions = [
  { label: 'DS（原液）', value: 'DS' },
  { label: 'DP（制剂）', value: 'DP' },
  { label: 'placebo（安慰剂）', value: 'placebo' },
];
const studyOptions = [
  { label: '长期（Long-term）', value: 'long_term' },
  { label: '加速（Accelerated）', value: 'accelerated' },
  { label: '强力破坏（Stress）', value: 'stress' },
];
const orientationOptions = [
  { label: '未注明', value: '' },
  { label: '正置（Upright）', value: '正置' },
  { label: '倒置（Inverted）', value: '倒置' },
  { label: '平放（Horizontal）', value: '平放' },
];
const scaleOptions = ['15L', '50L', '200L', '500L', '2000L', '6000L'].map(v => ({ label: v, value: v }));
const phaseOptions = ['研发/小试', '中试', '毒理批', '临床批(GMP)', '工艺验证(PPQ)', '商业化'].map(v => ({ label: v, value: v }));

const sampleTypeLabel = computed(() => {
  const map: Record<string, string> = { DS: 'DS 原液', DP: 'DP 制剂', placebo: '安慰剂' };
  return map[props.identity.sample_type] || props.identity.sample_type || '未识别';
});

function syncFromProps() {
  sampleType.value = props.identity.sample_type || '';
  study.value = props.identity.study || '';
  orientation.value = props.identity.orientation || '';
  temperature.value = props.identity.temperature || '';
  humidity.value = props.identity.humidity || '';
  specificationText.value = '';
  protocolNumber.value = '';
  processScale.value = '';
  batchPhase.value = '';
  reason.value = props.isCommitted ? '在导入页补全已入库工作表元数据并刷新研究表名称' : '在导入页核对并修正整张工作表的研究条件';
}

watch(() => [props.section, props.identity], () => {
  editing.value = false;
  syncFromProps();
}, { immediate: true, deep: true });

function composeCondition(): string {
  const parts = [temperature.value.trim(), humidity.value.trim(), props.identity.light.trim(), orientation.value.trim()].filter(Boolean);
  return parts.join(' · ');
}

async function saveChanges() {
  if (saving.value) return;
  saving.value = true;
  try {
    if (!props.isCommitted) {
      if (!props.identity.draft_candidate_ids.length) {
        message.warning('当前工作表没有可修改的草稿记录。');
        return;
      }
      const fields: Record<string, string> = {};
      if (sampleType.value) fields.sample_type = sampleType.value;
      if (study.value) fields.study = study.value;
      const composed = composeCondition();
      if (composed) fields.condition = composed;
      if (specificationText.value.trim()) fields.presentation = specificationText.value.trim();
      if (protocolNumber.value.trim()) fields.study_id = protocolNumber.value.trim();
      if (!Object.keys(fields).length) {
        message.warning('请至少修改一项条件或身份信息。');
        return;
      }
      await api(`/previews/${encodeURIComponent(props.previewId)}/shared`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          base_revision: props.baseRevision,
          idempotency_key: crypto.randomUUID(),
          reason: reason.value.trim() || '批量修正整张工作表研究条件',
          candidate_ids: props.identity.draft_candidate_ids,
          fields,
        }),
      });
      message.success(`已将修改同步应用至本工作表全部 ${props.identity.draft_candidate_ids.length} 条记录`);
    } else {
      const payload: Record<string, unknown> = {
        section: props.section,
        reason: reason.value.trim() || '在导入页补全已入库研究表元数据',
      };
      if (orientation.value !== props.identity.orientation) payload.orientation = orientation.value;
      else if (orientation.value) payload.orientation = orientation.value;
      if (specificationText.value.trim()) payload.specification_text = specificationText.value.trim();
      if (protocolNumber.value.trim()) payload.protocol_number = protocolNumber.value.trim();
      if (processScale.value.trim()) payload.process_scale = processScale.value.trim();
      if (batchPhase.value.trim()) payload.batch_phase = batchPhase.value.trim();
      await api(`/previews/${encodeURIComponent(props.previewId)}/v5/committed-metadata`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      message.success('已更新本工作表关联研究表的元数据与显示名称');
    }
    editing.value = false;
    emit('updated');
  } catch (e) {
    message.error((e as Error).message);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <section class="sheet-identity-card">
    <div class="identity-summary-row">
      <div class="identity-chips">
        <span class="card-kicker">本表研究条件</span>
        <NTag size="small" :type="identity.sample_type ? 'info' : 'error'" :bordered="false">
          材料：{{ sampleTypeLabel }}
        </NTag>
        <NTag size="small" :type="identity.study ? 'primary' : 'error'" :bordered="false">
          类型：{{ identity.study_label }}
        </NTag>
        <NTag size="small" :type="identity.orientation ? 'success' : 'warning'" :bordered="false">
          放置：{{ identity.orientation || '未注明（建议补全）' }}
        </NTag>
        <NTag size="small" :type="identity.temperature ? 'default' : 'error'" :bordered="false">
          温度：{{ identity.temperature || '未识别' }}
        </NTag>
        <NTag v-if="identity.humidity" size="small" :bordered="false">
          湿度：{{ identity.humidity }}
        </NTag>
        <span class="subtable-count-hint">共识别 {{ identity.sub_table_count }} 个批号小表</span>
      </div>
      <div class="identity-actions">
        <NButton
          v-if="!isCommitted || hasLinkedWorksheets"
          size="tiny"
          secondary
          type="primary"
          :disabled="disabled || saving"
          @click="editing = !editing"
        >
          {{ editing ? '收起编辑' : (isCommitted ? '补全本表元数据 / 刷新表名' : '修改整张工作表条件') }}
        </NButton>
      </div>
    </div>

    <div v-if="editing" class="identity-edit-panel">
      <div class="edit-note">
        <template v-if="!isCommitted">
          修改后会立即应用到 <strong>{{ section }}</strong> 整张工作表的全部 {{ identity.draft_candidate_ids.length }} 条草稿记录（支持纠正识别错误的长期/加速、正置/倒置与温湿度）。
        </template>
        <template v-else>
          本工作表数据已入库（数值只读留痕）。可在此就地补全<strong>放置方式、规格、方案号、工艺规模、批次阶段</strong>，保存后同步更新全部关联研究表并清除名称中的内部占位符。
        </template>
      </div>

      <div class="edit-fields-grid">
        <label v-if="!isCommitted">
          <span>材料类别</span>
          <NSelect v-model:value="sampleType" size="small" :options="sampleTypeOptions" />
        </label>
        <label v-if="!isCommitted">
          <span>考察类型</span>
          <NSelect v-model:value="study" size="small" :options="studyOptions" />
        </label>
        <label>
          <span>放置方式</span>
          <NSelect v-model:value="orientation" size="small" :options="orientationOptions" />
        </label>
        <label v-if="!isCommitted">
          <span>温度条件</span>
          <NInput v-model:value="temperature" size="small" placeholder="如：5℃±3℃ / 25℃±2℃" />
        </label>
        <label v-if="!isCommitted">
          <span>相对湿度（可选）</span>
          <NInput v-model:value="humidity" size="small" placeholder="如：60%RH±5%RH（无则留空）" />
        </label>
        <label>
          <span>规格（可选，留空不改）</span>
          <NInput v-model:value="specificationText" size="small" placeholder="如：30 mg/mL，4 mL/瓶" />
        </label>
        <label>
          <span>方案编号（可选，留空不改）</span>
          <NInput v-model:value="protocolNumber" size="small" placeholder="如：STB(C)-QC-IP180-P-2-001" />
        </label>
        <label v-if="isCommitted">
          <span>工艺规模（可选，同批号自动记忆）</span>
          <NSelect v-model:value="processScale" size="small" filterable tag clearable :options="scaleOptions" placeholder="15L / 200L / 500L / 2000L" />
        </label>
        <label v-if="isCommitted">
          <span>批次阶段（可选，同批号自动记忆）</span>
          <NSelect v-model:value="batchPhase" size="small" filterable tag clearable :options="phaseOptions" placeholder="毒理批 / 临床批(GMP) / 中试" />
        </label>
      </div>

      <div class="edit-footer-row">
        <NInput v-model:value="reason" size="small" placeholder="修改依据（必填）" style="max-width: 420px;" />
        <NButton size="small" type="primary" :loading="saving" :disabled="saving || !reason.trim()" @click="saveChanges">
          {{ isCommitted ? '保存元数据并刷新关联研究表' : '应用到整张工作表' }}
        </NButton>
        <NButton size="small" :disabled="saving" @click="editing = false">取消</NButton>
      </div>
    </div>
  </section>
</template>

<style scoped>
.sheet-identity-card {
  width: 100%;
  background: #f8fbff;
  border: 1px solid #cbd9ec;
  border-radius: 10px;
  padding: 10px 14px;
}
.identity-summary-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
}
.identity-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.card-kicker {
  font-size: 12.5px;
  font-weight: 700;
  color: #1e3a5f;
  margin-right: 4px;
}
.subtable-count-hint {
  font-size: 12px;
  color: #64748b;
  margin-left: 4px;
}
.identity-edit-panel {
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px dashed #cbd5e1;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.edit-note {
  font-size: 12.5px;
  color: #334155;
  background: #ffffff;
  border-left: 3px solid #2563eb;
  padding: 7px 10px;
  border-radius: 4px;
}
.edit-fields-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(190px, 1fr));
  gap: 10px;
}
.edit-fields-grid label {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.edit-fields-grid label span {
  font-size: 12px;
  font-weight: 600;
  color: #475569;
}
.edit-footer-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
</style>

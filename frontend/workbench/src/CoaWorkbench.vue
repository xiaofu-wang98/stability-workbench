<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { NAlert, NButton, NInput, NModal, NRadioButton, NRadioGroup, NSelect, NTag, useMessage } from 'naive-ui';
import { api, triggerDownload, type Project, type SampleEntry } from './api';
import { useWorkbenchContextStore } from './stores/workbenchContext';

const props = defineProps<{ projects: Project[] }>();
const route = useRoute();
const router = useRouter();
const ctx = useWorkbenchContextStore();
const message = useMessage();

type SpecSummary = { id: string; filename: string; material_scope?: string; registered_projects?: string[] };
type SpecRow = {
  table: number;
  row: number;
  column: number;
  category?: string;
  category_name_zh?: string;
  subcategory_name_zh?: string;
  item: string;
  method: string;
  sop?: string;
  criterion: string;
};
type SpecDetail = {
  id: string;
  filename: string;
  material_scope: string;
  scope?: string;
  rows: SpecRow[];
};
type CoaSheetSummary = {
  sample_id: string;
  specification_id: string;
  spec_filename: string;
  version: number;
  batch: string;
  product_name: string;
  material_stage: string;
  sample_type: string;
  presentation: string;
  filled_count: number;
  total_rows: number;
  published_release_count: number;
  updated_at: string;
};

const project = ref(String(route.query.project || ctx.activeProject || ''));
const specs = ref<SpecSummary[]>([]);
const specId = ref<string>(String(route.query.specification || ''));
const specDetail = ref<SpecDetail | null>(null);
const samples = ref<SampleEntry[]>([]);
const sampleId = ref<string>(String(route.query.sample || ''));
const projectCoaSheets = ref<CoaSheetSummary[]>([]);

const values = ref<Record<string, string>>({});
const savedValues = ref<Record<string, string>>({});
const coaVersion = ref(0);
const projectRevision = ref(0);
const exportLang = ref<'bilingual' | 'zh' | 'en'>('bilingual');
const busy = ref(false);
const savingMeta = ref(false);
const error = ref('');
const statusMsg = ref('');

// Editable controlled sample header metadata
const metaForm = ref({
  product_name: '',
  material_stage: '',
  presentation: '',
  packaging: '',
  process_scale: '',
  batch_phase: '',
  manufacture_date: '',
  expiry_date: '',
  storage_condition: '',
});

// New sample modal
const newSampleModal = ref(false);
const newSampleForm = ref({
  batch: String(route.query.batch || ''),
  sample_type: 'DP' as 'DS' | 'DP' | 'placebo',
  material_stage: '制剂',
  product_name: '',
  presentation: '',
  packaging: '',
  process_scale: '',
  batch_phase: '',
  manufacture_date: '',
  expiry_date: '',
  storage_condition: '2~8℃避光保存',
});

const docxInputRef = ref<HTMLInputElement | null>(null);
const importedDocx = ref<{ sourceId: string; date?: string; raw?: string }>();

const selectedSample = computed(() => samples.value.find(s => s.id === sampleId.value) || null);
const hasUnsavedChanges = computed(() => {
  if (importedDocx.value) return true;
  const keys = new Set([...Object.keys(values.value), ...Object.keys(savedValues.value)]);
  for (const k of keys) {
    if ((values.value[k] || '').trim() !== (savedValues.value[k] || '').trim()) return true;
  }
  return false;
});
const filledCount = computed(() =>
  (specDetail.value?.rows || []).filter(r => (values.value[rowKey(r)] || '').trim().length > 0).length,
);

function rowKey(r: SpecRow): string {
  return `${r.table}:${r.row}`;
}

function inferCriterionDecimals(criterion: string): number | null {
  const s = criterion || '';
  const matches = [...s.matchAll(/(\d+)\.(\d+)/g)];
  if (!matches.length) return null;
  return Math.max(...matches.map(m => m[2].length));
}

function decimalPreviewHint(raw: string, criterion: string): string {
  const txt = (raw || '').trim();
  if (!txt) return '';
  const m = txt.match(/^([<>≤≥]?\s*)(\d+(?:\.\d+)?)\s*(%?)$/);
  if (!m) return '';
  const targetDec = inferCriterionDecimals(criterion);
  if (targetDec === null) return '';
  const numPart = m[2];
  const curDec = numPart.includes('.') ? numPart.split('.')[1].length : 0;
  const needPct = !m[3] && criterion.includes('%');
  if (curDec >= targetDec && !needPct) return '';
  const padded = curDec < targetDec ? Number(numPart).toFixed(targetDec) : numPart;
  const formatted = `${m[1]}${padded}${m[3] || (needPct ? '%' : '')}`;
  return formatted !== txt ? `导出规范：${formatted}` : '';
}

function evaluateRow(raw: string, criterion: string): { status: 'pass' | 'fail' | 'info' | 'empty'; label: string } {
  const v = (raw || '').trim();
  if (!v) return { status: 'empty', label: '未填' };
  const c = (criterion || '').trim();
  if (!c || /报告结果|report\s*result|实测|for\s*information/i.test(c)) {
    return { status: 'info', label: '报告结果' };
  }
  if (/^(符合规定|符合|合格|complies|conforms|pass|positive|阴性|未检出|nd)$/i.test(v)) {
    return { status: 'pass', label: '符合 / Pass' };
  }
  if (/^(不符合|不合格|fail|oos|阳性)$/i.test(v)) {
    return { status: 'fail', label: '不符合 / OOS' };
  }
  // Extract numeric value from input
  const numMatch = v.match(/^([<>≤≥])?\s*(-?\d+(?:\.\d+)?)/);
  if (!numMatch) return { status: 'info', label: '人工复核' };
  const cmp = numMatch[1] || '=';
  const num = Number(numMatch[2]);
  if (Number.isNaN(num)) return { status: 'info', label: '人工复核' };

  // Range: a ~ b or a - b
  const rangeM = c.match(/(-?\d+(?:\.\d+)?)\s*(?:~|～|至|to|-|—)\s*(-?\d+(?:\.\d+)?)/i);
  if (rangeM && !/±/.test(c)) {
    const lo = Number(rangeM[1]);
    const hi = Number(rangeM[2]);
    if (!Number.isNaN(lo) && !Number.isNaN(hi) && hi >= lo) {
      return num >= lo && num <= hi
        ? { status: 'pass', label: '符合 / Pass' }
        : { status: 'fail', label: '超标 / OOS' };
    }
  }
  // Plus-minus: a ± b
  const pmM = c.match(/(-?\d+(?:\.\d+)?)\s*±\s*(\d+(?:\.\d+)?)/);
  if (pmM) {
    const mid = Number(pmM[1]);
    const tol = Number(pmM[2]);
    return num >= mid - tol && num <= mid + tol
      ? { status: 'pass', label: '符合 / Pass' }
      : { status: 'fail', label: '超标 / OOS' };
  }
  // Upper limit: <= / ≤ / < / NMT / 不得过
  const upM = c.match(/(?:≤|<=|<|NMT|不得过|不超过)\s*(-?\d+(?:\.\d+)?)/i);
  if (upM) {
    const lim = Number(upM[1]);
    const strict = c.includes('<') && !c.includes('<=');
    const ok = strict ? num < lim || cmp === '<' : num <= lim;
    return ok ? { status: 'pass', label: '符合 / Pass' } : { status: 'fail', label: '超标 / OOS' };
  }
  // Lower limit: >= / ≥ / > / NLT / 应不低于
  const loM = c.match(/(?:≥|>=|>|NLT|应不低于|不低于|不得少于)\s*(-?\d+(?:\.\d+)?)/i);
  if (loM) {
    const lim = Number(loM[1]);
    const strict = c.includes('>') && !c.includes('>=');
    const ok = strict ? num > lim : num >= lim;
    return ok ? { status: 'pass', label: '符合 / Pass' } : { status: 'fail', label: '超标 / OOS' };
  }
  return { status: 'info', label: '人工复核' };
}

const groupedRows = computed(() => {
  const rows = specDetail.value?.rows || [];
  const groups: { category: string; rows: (SpecRow & { idx: number })[] }[] = [];
  const byCat = new Map<string, (SpecRow & { idx: number })[]>();
  rows.forEach((r, i) => {
    const cat = r.category_name_zh || r.category || '常规检验项目';
    let arr = byCat.get(cat);
    if (!arr) {
      arr = [];
      byCat.set(cat, arr);
      groups.push({ category: cat, rows: arr });
    }
    arr.push({ ...r, idx: i + 1 });
  });
  return groups;
});

async function loadSpecs() {
  specs.value = await api<SpecSummary[]>('/specifications');
  if (!specId.value && project.value) {
    const matched = specs.value.find(s => s.registered_projects?.includes(project.value));
    if (matched) specId.value = matched.id;
  }
  if (!specId.value && specs.value.length) {
    specId.value = specs.value[0].id;
  }
}

async function loadProjectData(proj: string) {
  samples.value = [];
  projectCoaSheets.value = [];
  if (!proj) return;
  const [smp, sheets] = await Promise.all([
    api<SampleEntry[]>('/projects/' + encodeURIComponent(proj) + '/samples?limit=200'),
    api<CoaSheetSummary[]>('/projects/' + encodeURIComponent(proj) + '/coa-sheets').catch(() => []),
  ]);
  samples.value = smp;
  projectCoaSheets.value = sheets;

  const qSample = String(route.query.sample || '');
  const qBatch = String(route.query.batch || '');
  if (qSample && smp.some(s => s.id === qSample)) {
    sampleId.value = qSample;
  } else if (qBatch && smp.some(s => s.batch === qBatch)) {
    sampleId.value = smp.find(s => s.batch === qBatch)!.id;
  } else if (!sampleId.value || !smp.some(s => s.id === sampleId.value)) {
    sampleId.value = smp[0]?.id || '';
  }
}

async function loadSpecDetail(id: string) {
  specDetail.value = null;
  if (!id) return;
  specDetail.value = await api<SpecDetail>('/specifications/' + encodeURIComponent(id));
}

async function loadCoaValues() {
  importedDocx.value = undefined;
  values.value = {};
  savedValues.value = {};
  coaVersion.value = 0;
  error.value = '';
  if (!sampleId.value || !specId.value) return;
  try {
    const res = await api<{ version: number; values: Record<string, string>; revision: number }>(
      `/samples/${encodeURIComponent(sampleId.value)}/coa/${encodeURIComponent(specId.value)}`,
    );
    coaVersion.value = res.version;
    projectRevision.value = res.revision;
    values.value = { ...res.values };
    savedValues.value = { ...res.values };
  } catch (e) {
    error.value = (e as Error).message;
  }
}

function syncMetaForm() {
  const s = selectedSample.value;
  if (!s) return;
  metaForm.value = {
    product_name: s.product_name || '',
    material_stage: s.material_stage || '',
    presentation: s.presentation || '',
    packaging: s.packaging || '',
    process_scale: s.process_scale || '',
    batch_phase: s.batch_phase || '',
    manufacture_date: s.manufacture_date || '',
    expiry_date: s.expiry_date || '',
    storage_condition: s.storage_condition || '',
  };
}

watch(selectedSample, syncMetaForm, { immediate: true });

watch(project, async (proj) => {
  if (proj) ctx.setActiveProject(proj, true);
  error.value = '';
  try {
    await loadProjectData(proj);
  } catch (e) {
    error.value = (e as Error).message;
  }
});

watch(specId, async (id) => {
  error.value = '';
  try {
    await loadSpecDetail(id);
    await loadCoaValues();
  } catch (e) {
    error.value = (e as Error).message;
  }
});

watch(sampleId, () => {
  void loadCoaValues();
});

onMounted(async () => {
  busy.value = true;
  try {
    await loadSpecs();
    if (project.value) await loadProjectData(project.value);
    if (specId.value) await loadSpecDetail(specId.value);
    if (sampleId.value && specId.value) await loadCoaValues();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
});

async function saveMetadata() {
  if (!project.value || !sampleId.value || savingMeta.value) return;
  savingMeta.value = true;
  error.value = '';
  try {
    const updated = await api<SampleEntry>(
      `/projects/${encodeURIComponent(project.value)}/samples/${encodeURIComponent(sampleId.value)}`,
      {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(metaForm.value),
      },
    );
    const idx = samples.value.findIndex(s => s.id === updated.id);
    if (idx !== -1) samples.value[idx] = { ...samples.value[idx], ...updated };
    message.success('样品表头元数据已保存');
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    savingMeta.value = false;
  }
}

async function createNewSample() {
  if (!project.value || !newSampleForm.value.batch.trim()) {
    message.warning('请填写样品批号');
    return;
  }
  busy.value = true;
  error.value = '';
  try {
    const created = await api<SampleEntry>(`/projects/${encodeURIComponent(project.value)}/samples`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        batch: newSampleForm.value.batch.trim(),
        sample_type: newSampleForm.value.sample_type,
        material_stage: newSampleForm.value.material_stage.trim() || newSampleForm.value.sample_type,
        product_name: newSampleForm.value.product_name.trim(),
        presentation: newSampleForm.value.presentation.trim(),
        packaging: newSampleForm.value.packaging.trim(),
        process_scale: newSampleForm.value.process_scale.trim(),
        batch_phase: newSampleForm.value.batch_phase.trim(),
        manufacture_date: newSampleForm.value.manufacture_date.trim(),
        expiry_date: newSampleForm.value.expiry_date.trim(),
        storage_condition: newSampleForm.value.storage_condition.trim(),
        purpose: 'routine',
      }),
    });
    newSampleModal.value = false;
    await loadProjectData(project.value);
    sampleId.value = created.id;
    message.success(`已创建样品批号 ${created.batch}`);
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}

async function saveCoaDraft(silent = false): Promise<boolean> {
  if (!sampleId.value || !specId.value) return false;
  busy.value = true;
  error.value = '';
  try {
    const cleanVals = Object.fromEntries(
      Object.entries(values.value).map(([k, v]) => [k, (v || '').trim()]).filter(([, v]) => v),
    );
    const res = await api<{ version: number; revision: number; values: Record<string, string>; changed: number; manufacture_date?: string }>(
      `/samples/${encodeURIComponent(sampleId.value)}/coa/${encodeURIComponent(specId.value)}`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          revision: projectRevision.value,
          version: coaVersion.value,
          idempotency_key: crypto.randomUUID(),
          values: cleanVals,
          docx_source_id: importedDocx.value?.sourceId,
        }),
      },
    );
    coaVersion.value = res.version;
    projectRevision.value = res.revision;
    values.value = { ...res.values };
    savedValues.value = { ...res.values };
    importedDocx.value = undefined;
    if (res.manufacture_date && selectedSample.value) {
      selectedSample.value.manufacture_date = res.manufacture_date;
      metaForm.value.manufacture_date = res.manufacture_date;
    }
    if (project.value) {
      projectCoaSheets.value = await api<CoaSheetSummary[]>('/projects/' + encodeURIComponent(project.value) + '/coa-sheets').catch(() => projectCoaSheets.value);
    }
    if (!silent) {
      statusMsg.value = `已保存 0M 放行 CoA（版本 v${res.version}，本次更新 ${res.changed} 项）`;
      message.success(statusMsg.value);
    }
    return true;
  } catch (e) {
    error.value = (e as Error).message;
    return false;
  } finally {
    busy.value = false;
  }
}

async function publishToRelease() {
  if (!sampleId.value || !specId.value) return;
  if (hasUnsavedChanges.value) {
    const ok = await saveCoaDraft(true);
    if (!ok) return;
  }
  busy.value = true;
  error.value = '';
  try {
    const res = await api<{ published_count: number; skipped_same: number; base_revision: number }>(
      `/samples/${encodeURIComponent(sampleId.value)}/coa/${encodeURIComponent(specId.value)}/publish-release`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ reason: '从 0M 放行 CoA 工作台发布正式放行结果' }),
      },
    );
    projectRevision.value = res.base_revision;
    if (project.value) {
      projectCoaSheets.value = await api<CoaSheetSummary[]>('/projects/' + encodeURIComponent(project.value) + '/coa-sheets').catch(() => projectCoaSheets.value);
    }
    statusMsg.value = `已正式发布 ${res.published_count} 项放行结果（另有 ${res.skipped_same} 项与库内一致未重复写入），现可供稳定性研究表 0M 引用！`;
    message.success(statusMsg.value);
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}

async function handleImportDocx(event: Event) {
  const input = event.target as HTMLInputElement;
  const f = input.files?.[0];
  input.value = '';
  if (!f || !sampleId.value || !specId.value) return;
  busy.value = true;
  error.value = '';
  try {
    const form = new FormData();
    form.set('file', f);
    const res = await api<{
      filename: string;
      parsed_count: number;
      matched_count: number;
      mapped_values: Record<string, string>;
      unmatched: { item: string; result: string }[];
      source_id: string;
      manufacture_date: { value?: string; warning?: string; candidates?: { raw: string }[] };
    }>(`/samples/${encodeURIComponent(sampleId.value)}/coa/${encodeURIComponent(specId.value)}/import-docx`, {
      method: 'POST',
      body: form,
    });
    if (res.manufacture_date.warning) {
      error.value = res.manufacture_date.warning;
      return;
    }
    importedDocx.value = {
      sourceId: res.source_id,
      date: res.manufacture_date.value,
      raw: res.manufacture_date.candidates?.[0]?.raw,
    };
    values.value = { ...values.value, ...res.mapped_values };
    statusMsg.value = `已从「${res.filename}」解析 ${res.parsed_count} 项，成功自动回填 ${res.matched_count} 项（未匹配 ${res.unmatched.length} 项）。请核对后点击保存。`;
    message.success(statusMsg.value);
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}

async function exportCoa(fmt: 'docx' | 'xlsx') {
  if (!project.value || !selectedSample.value || !specId.value) return;
  if (hasUnsavedChanges.value) {
    const ok = await saveCoaDraft(true);
    if (!ok) return;
  }
  busy.value = true;
  error.value = '';
  try {
    const res = await api<{ download_url: string; download_filename?: string }>(
      `/projects/${encodeURIComponent(project.value)}/deliveries/coa`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          batch: selectedSample.value.batch,
          source_mode: 'formal_coa',
          format: fmt,
          sample_id: selectedSample.value.id,
          specification_id: specId.value,
          language: exportLang.value,
        }),
      },
    );
    if (res.download_url) triggerDownload(res.download_url, res.download_filename);
    message.success(`已导出受控 ${fmt.toUpperCase()} CoA：${res.download_filename || ''}`);
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}

function openExistingCoaSheet(sheet: CoaSheetSummary) {
  specId.value = sheet.specification_id;
  sampleId.value = sheet.sample_id;
  void router.replace({ path: '/coa', query: { project: project.value, specification: sheet.specification_id, sample: sheet.sample_id } });
}
</script>

<template>
  <div class="coa-workbench">
    <NAlert v-if="error" type="error" role="alert" style="margin-bottom: 12px;">{{ error }}</NAlert>
    <NAlert v-if="importedDocx?.date" type="info" style="margin-bottom: 12px;">
      识别到生产日期 {{ importedDocx.date }}（原件 {{ importedDocx.raw }}），核对后随 CoA 保存。
    </NAlert>
    <NAlert v-if="statusMsg" type="success" closable style="margin-bottom: 12px;" @close="statusMsg = ''">{{ statusMsg }}</NAlert>

    <!-- Selector Bar -->
    <section class="panel coa-selector-bar">
      <div class="coa-bar-grid">
        <label>
          <span>目标项目</span>
          <NSelect
            v-model:value="project"
            size="small"
            filterable
            placeholder="选择项目..."
            :options="projects.map(p => ({ value: p.project, label: p.project + (p.name ? ' · ' + p.name : '') }))"
          />
        </label>
        <label>
          <span>检验依据（质量标准）</span>
          <NSelect
            v-model:value="specId"
            size="small"
            filterable
            placeholder="选择质量标准..."
            :options="specs.map(s => ({ value: s.id, label: s.filename }))"
          />
        </label>
        <label>
          <span>样品批号</span>
          <div style="display: flex; gap: 6px;">
            <NSelect
              v-model:value="sampleId"
              size="small"
              filterable
              placeholder="选择批号..."
              style="flex: 1;"
              :options="samples.map(s => ({ value: s.id, label: `${s.batch} · ${s.material_stage || s.sample_type}${s.presentation ? ' · ' + s.presentation : ''}` }))"
            />
            <NButton size="small" type="primary" secondary :disabled="!project" @click="newSampleModal = true">
              + 新建批号
            </NButton>
          </div>
        </label>
      </div>

      <!-- Existing CoA Sheets Quick Strip -->
      <div v-if="projectCoaSheets.length" class="coa-quick-strip">
        <span class="strip-label">本项目已有 0M CoA 表：</span>
        <button
          v-for="item in projectCoaSheets"
          :key="item.sample_id + ':' + item.specification_id"
          type="button"
          class="coa-sheet-pill"
          :class="{ active: item.sample_id === sampleId && item.specification_id === specId }"
          @click="openExistingCoaSheet(item)"
        >
          <strong>{{ item.batch }}</strong>
          <span>v{{ item.version }} ({{ item.filled_count }}/{{ item.total_rows }})</span>
          <NTag v-if="item.published_release_count > 0" size="tiny" type="success" :bordered="false">已发布</NTag>
        </button>
      </div>
    </section>

    <!-- Controlled Header Metadata Card -->
    <section v-if="selectedSample" class="panel coa-meta-card">
      <div class="meta-card-head">
        <div>
          <h3>放行样品受控表头 · 批号 {{ selectedSample.batch }}</h3>
          <span class="meta-sub">表头信息将自动写入受控 Word/Excel CoA 及稳定性 0M 关联台账</span>
        </div>
        <NButton size="small" secondary type="primary" :loading="savingMeta" @click="saveMetadata">
          保存表头信息
        </NButton>
      </div>
      <div class="meta-fields-grid">
        <label>品名 (Product Name)<NInput v-model:value="metaForm.product_name" size="small" placeholder="如：IP294 原液 / 注射液" /></label>
        <label>材料阶段<NInput v-model:value="metaForm.material_stage" size="small" placeholder="原液 / 制剂 / 安慰剂" /></label>
        <label>规格 (Strength)<NInput v-model:value="metaForm.presentation" size="small" placeholder="如：100mg/支" /></label>
        <label>内包装 (Packaging)<NInput v-model:value="metaForm.packaging" size="small" placeholder="如：西林瓶 / 冻存袋" /></label>
        <label>工艺规模<NInput v-model:value="metaForm.process_scale" size="small" placeholder="如：2000L" /></label>
        <label>批次阶段<NInput v-model:value="metaForm.batch_phase" size="small" placeholder="如：临床批(GMP)" /></label>
        <label>生产日期 (Mfg. Date)<NInput v-model:value="metaForm.manufacture_date" size="small" placeholder="YYYY-MM-DD" /></label>
        <label>有效期至 (Expiry Date)<NInput v-model:value="metaForm.expiry_date" size="small" placeholder="YYYY-MM-DD" /></label>
        <label>贮存条件 (Storage)<NInput v-model:value="metaForm.storage_condition" size="small" placeholder="如：2~8℃避光保存" /></label>
      </div>
    </section>

    <!-- Main 0M Release CoA Spreadsheet -->
    <section v-if="specDetail && selectedSample" class="panel coa-sheet-panel">
      <div class="sheet-toolbar">
        <div class="toolbar-left">
          <h2>0M 放行检验表（仅 0M）</h2>
          <NTag size="small" type="info">当前版本 v{{ coaVersion }}</NTag>
          <NTag size="small" :type="filledCount === specDetail.rows.length ? 'success' : 'warning'">
            已填 {{ filledCount }} / {{ specDetail.rows.length }} 项
          </NTag>
          <NTag v-if="hasUnsavedChanges" size="small" type="warning">有未保存更改</NTag>
        </div>
        <div class="toolbar-right">
          <input ref="docxInputRef" type="file" accept=".docx" style="display: none;" @change="handleImportDocx" />
          <NButton size="small" secondary type="info" :disabled="busy" @click="docxInputRef?.click()">
            导入中/英文 Word CoA 自动回填
          </NButton>
          <NButton size="small" type="primary" :loading="busy" :disabled="busy" @click="saveCoaDraft(false)">
            保存 0M 草稿
          </NButton>
          <NButton size="small" type="success" :loading="busy" :disabled="busy || filledCount === 0" @click="publishToRelease">
            发布为正式放行（供 0M 引用）
          </NButton>
        </div>
      </div>

      <!-- Export Strip -->
      <div class="export-strip">
        <span class="strip-label">导出受控 CoA 语言：</span>
        <NRadioGroup v-model:value="exportLang" size="small" :disabled="busy">
          <NRadioButton value="bilingual">中英双语</NRadioButton>
          <NRadioButton value="zh">仅中文</NRadioButton>
          <NRadioButton value="en">仅英文</NRadioButton>
        </NRadioGroup>
        <NButton size="small" secondary :disabled="busy || filledCount === 0" @click="exportCoa('docx')">导出 Word CoA (.docx)</NButton>
        <NButton size="small" secondary :disabled="busy || filledCount === 0" @click="exportCoa('xlsx')">导出 Excel CoA (.xlsx)</NButton>
      </div>

      <!-- Spreadsheet Table -->
      <div class="coa-grid-wrap">
        <table class="coa-grid-table">
          <thead>
            <tr>
              <th style="width: 48px;">#</th>
              <th style="width: 130px;">大类</th>
              <th style="width: 240px;">检验项目（分析方法）</th>
              <th style="width: 260px;">质量标准 / Specification</th>
              <th style="width: 220px;">0M 放行结果 / 0M Result</th>
              <th style="width: 115px;">实时判定</th>
            </tr>
          </thead>
          <tbody>
            <template v-for="grp in groupedRows" :key="grp.category">
              <tr v-for="(r, rIdx) in grp.rows" :key="rowKey(r)">
                <td class="num-col">{{ r.idx }}</td>
                <td v-if="rIdx === 0" :rowspan="grp.rows.length" class="cat-col">{{ grp.category }}</td>
                <td class="item-col">
                  <div class="item-title">{{ r.item }}</div>
                  <div v-if="r.method" class="item-method">{{ r.method }}</div>
                </td>
                <td class="crit-col">{{ r.criterion || '—' }}</td>
                <td class="input-col">
                  <NInput
                    v-model:value="values[rowKey(r)]"
                    size="small"
                    placeholder="输入 0M 检测结果..."
                    :disabled="busy"
                  />
                  <div v-if="decimalPreviewHint(values[rowKey(r)], r.criterion)" class="dec-hint">
                    {{ decimalPreviewHint(values[rowKey(r)], r.criterion) }}
                  </div>
                </td>
                <td class="eval-col">
                  <NTag
                    size="small"
                    :type="evaluateRow(values[rowKey(r)], r.criterion).status === 'pass'
                      ? 'success'
                      : evaluateRow(values[rowKey(r)], r.criterion).status === 'fail'
                        ? 'error'
                        : evaluateRow(values[rowKey(r)], r.criterion).status === 'info'
                          ? 'info'
                          : 'default'"
                    :bordered="false"
                  >
                    {{ evaluateRow(values[rowKey(r)], r.criterion).label }}
                  </NTag>
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>
    </section>

    <NAlert v-else type="info">
      请先在上方选择「目标项目」「质量标准」及「样品批号」（若尚无批号可点击右上角「+ 新建批号」），即可进入类稳定性研究表的 0M 放行 CoA 电子表界面。
    </NAlert>

    <!-- New Sample Modal -->
    <NModal v-model:show="newSampleModal" preset="dialog" title="新建 0M 放行样品批号" positive-text="确认创建" negative-text="取消" @positive-click="createNewSample">
      <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 10px;">
        <label>批号（必填）<NInput v-model:value="newSampleForm.batch" size="small" placeholder="如 E202601001" /></label>
        <label>类别
          <NSelect
            v-model:value="newSampleForm.sample_type"
            size="small"
            :options="[{ label: 'DS 原液', value: 'DS' }, { label: 'DP 制剂', value: 'DP' }, { label: '安慰剂', value: 'placebo' }]"
            @update:value="(v: 'DS' | 'DP' | 'placebo') => { newSampleForm.material_stage = v === 'DS' ? '原液' : v === 'placebo' ? '安慰剂' : '制剂'; }"
          />
        </label>
        <label>品名<NInput v-model:value="newSampleForm.product_name" size="small" placeholder="产品中英文名称" /></label>
        <label>规格<NInput v-model:value="newSampleForm.presentation" size="small" placeholder="如 100mg/支" /></label>
        <label>内包装<NInput v-model:value="newSampleForm.packaging" size="small" placeholder="如 西林瓶" /></label>
        <label>生产日期<NInput v-model:value="newSampleForm.manufacture_date" size="small" placeholder="YYYY-MM-DD" /></label>
        <label>有效期至<NInput v-model:value="newSampleForm.expiry_date" size="small" placeholder="YYYY-MM-DD" /></label>
        <label>贮存条件<NInput v-model:value="newSampleForm.storage_condition" size="small" placeholder="如 2~8℃避光保存" /></label>
      </div>
    </NModal>
  </div>
</template>

<style scoped>
.coa-workbench { display: flex; flex-direction: column; gap: 16px; }
.coa-selector-bar { margin-top: 0; display: flex; flex-direction: column; gap: 12px; }
.coa-bar-grid { display: grid; grid-template-columns: 1fr 1.4fr 1.4fr; gap: 14px; }
@media (max-width: 960px) { .coa-bar-grid { grid-template-columns: 1fr; } }
.coa-bar-grid label { display: flex; flex-direction: column; gap: 5px; font-size: 13px; font-weight: 600; color: var(--text-secondary); }
.coa-quick-strip { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; padding-top: 8px; border-top: 1px solid var(--border); }
.strip-label { font-size: 12.5px; font-weight: 600; color: var(--text-secondary); }
.coa-sheet-pill {
  display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px;
  border-radius: 999px; border: 1px solid var(--border); background: var(--bg-subtle);
  cursor: pointer; font-size: 12.5px; color: var(--text-primary);
}
.coa-sheet-pill.active { border-color: var(--brand); background: var(--brand-soft); color: var(--brand); }

.coa-meta-card { margin-top: 0; }
.meta-card-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; gap: 12px; flex-wrap: wrap; }
.meta-card-head h3 { margin: 0; font-size: 15px; }
.meta-sub { font-size: 12.5px; color: var(--text-secondary); }
.meta-fields-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(195px, 1fr)); gap: 10px; }
.meta-fields-grid label { display: flex; flex-direction: column; gap: 4px; font-size: 12.5px; color: var(--text-secondary); font-weight: 500; }

.coa-sheet-panel { margin-top: 0; display: flex; flex-direction: column; gap: 12px; }
.sheet-toolbar { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
.toolbar-left { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.toolbar-left h2 { margin: 0; font-size: 16px; }
.toolbar-right { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.export-strip { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; padding: 8px 12px; background: var(--bg-subtle); border-radius: 8px; border: 1px solid var(--border); }

.coa-grid-wrap { overflow-x: auto; border: 1px solid var(--border); border-radius: 8px; }
.coa-grid-table { width: 100%; border-collapse: collapse; font-size: 13.5px; }
.coa-grid-table th {
  background: #1e3a5f; color: #ffffff; padding: 9px 10px; text-align: left;
  font-weight: 600; border: 1px solid #334e70; white-space: nowrap;
}
.coa-grid-table td { padding: 8px 10px; border: 1px solid var(--border); vertical-align: middle; }
.coa-grid-table tbody tr:nth-child(even) td:not(.cat-col) { background: #fafcff; }
.num-col { text-align: center; color: var(--text-secondary); font-variant-numeric: tabular-nums; }
.cat-col { background: #f1f5f9; font-weight: 600; color: #1e3a5f; text-align: center; }
.item-title { font-weight: 600; color: var(--text-primary); }
.item-method { font-size: 12px; color: var(--text-secondary); margin-top: 2px; }
.crit-col { font-size: 13px; color: var(--text-primary); white-space: pre-wrap; }
.eval-col { text-align: center; }
.dec-hint { font-size: 11.5px; color: var(--brand); margin-top: 3px; }
</style>

<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { NAlert, NButton, NCheckbox, NInput, NRadioButton, NRadioGroup, NSelect, NTag, useMessage } from 'naive-ui';
import { api, triggerDownload, type Project, type Worksheet } from './api';
import { useWorkbenchContextStore } from './stores/workbenchContext';
import ActionNextStepBanner from './components/ActionNextStepBanner.vue';
import DeliveryHistoryTable, { type DeliveryHistoryItem } from './components/DeliveryHistoryTable.vue';

const props = defineProps<{ projects: Project[] }>();
const route = useRoute();
const ctx = useWorkbenchContextStore();
const message = useMessage();

type DeliveryKind = 'coa' | 'controlled' | 'confirmation' | 'xlsx' | 'stability' | 'quick' | 'protocol' | 'summary' | 'docx';
type DeliveryLanguage = 'bilingual' | 'zh' | 'en';

type FormalCoaSource = {
  id: string;
  sample_id: string | null;
  specification_id: string | null;
  label: string;
  item_count: number;
};

type CatalogBatch = {
  batch: string;
  sample_type: string;
  material_stage: string;
  process_scale: string;
  batch_phase: string;
  presentation: string;
  sample_ids: string[];
  formal_coas: FormalCoaSource[];
  formal_coa_sources: FormalCoaSource[];
  zero_m_result_count: number;
  zero_m_dates: string[];
  studies: string[];
  conditions: string[];
  orientations: string[];
  worksheet_ids: string[];
  worksheet_count: number;
  result_count: number;
  has_formal_coa: boolean;
  can_0m_draft: boolean;
};

type CatalogWorksheet = {
  id: string;
  name: string;
  batch: string;
  sample_type: string;
  study: string;
  study_label: string;
  condition: string;
  orientation: string;
  start_date: string;
  specification_text: string;
  protocol_number: string;
  storage_location: string;
  material_stage: string;
  process_scale: string;
  batch_phase: string;
  point_labels: string[];
  row_count: number;
  plan_version: number;
  revision: number;
  display_filter_label?: string;
};

type DeliveryCatalog = {
  project: string;
  project_name: string;
  base_revision: number;
  batches: CatalogBatch[];
  worksheets: CatalogWorksheet[];
  specifications: { id: string; filename: string; project: string; material_scope: string; word_supported: boolean }[];
  filter_options: { sample_types: string[]; studies: string[]; orientations: string[]; conditions: string[] };
};

type ExportResult = {
  download_url: string;
  word_download_url?: string;
  download_filename?: string;
};

type Sample = { id: string; batch: string; presentation: string; sample_type: string; purpose: string };
type SampleRole = 'selected' | 'before' | 'after';
type AlignmentField = 'presentation' | 'study_id';
type AlignmentCandidate = { field: AlignmentField; values: string[] };
type QuickScope = {
  base_revision: number;
  sample_ids: string[];
  filters: Record<string, string>;
  members: { sample_id: string; role: SampleRole }[];
  aligned_fields: AlignmentField[];
  alignment_reason: string;
};
type QuickGroup = { id: string; label: string; key: { condition: string; method: string; method_version: string }; slot_ids: string[] };

const validKinds: DeliveryKind[] = ['coa', 'controlled', 'confirmation', 'xlsx', 'stability', 'quick', 'protocol', 'summary', 'docx'];
const initialKind = validKinds.includes(String(route.query.format) as DeliveryKind)
  ? (String(route.query.format) as DeliveryKind)
  : 'controlled';

const project = ref(String(route.query.project || ctx.activeProject || ''));
const kind = ref<DeliveryKind>(initialKind);
const language = ref<DeliveryLanguage>('bilingual');

// Unified project catalog
const catalog = ref<DeliveryCatalog | null>(null);
const loadingCatalog = ref(false);

// Shared / per-scene selections
const batch = ref<string | null>(route.query.batch ? String(route.query.batch) : null);
const stabilityBatches = ref<string[]>(batch.value ? [batch.value] : []);
const study = ref<string | null>(typeof route.query.study === 'string' ? route.query.study : null);
const studyId = ref('');
const condition = ref('');

// CoA delivery selections
const coaSourceMode = ref<'formal_coa' | 'stability_0m_draft'>('formal_coa');
const coaFormat = ref<'xlsx' | 'docx'>('xlsx');
const coaSourceId = ref<string | null>(null);
const coaDraftConfirmed = ref(false);

// Controlled workbook filters & selection
const filterSampleType = ref<string | null>(null);
const filterStudy = ref<string | null>(null);
const filterOrientation = ref<string | null>(null);
const filterBatches = ref<string[]>([]);
const controlledIds = ref<string[]>([]);
const includeComparability = ref(false);

// Confirmation sheet selection
const sheetId = ref<string | null>(null);
const confirmation = ref<Worksheet>();
const loadingConfirmation = ref(false);
const pointIds = ref<string[]>([]);
const scanId = ref<string | null>(null);
const scans = ref<{ id: string; filename: string }[]>([]);
const confirmationFormat = ref<'docx' | 'xlsx'>('docx');
const confirmationSummary = ref('');
const confirmationDocVersion = ref('00');

// Protocol Word export selection (IP501 single-batch & FX01 multi-batch 12-chapter template)
type ProtocolSampleDraft = {
  product_name: string;
  batch: string;
  packaging_spec: string;
  purpose: string;
};
type ProtocolRefDraft = {
  name: string;
  lot_no: string;
  strength: string;
  packaging: string;
  storage_condition: string;
};
type ProtocolItemVolumeDraft = {
  key: string;
  category: string;
  item: string;
  method: string;
  criterion: string;
  sample_volume_ml: string;
  full_test_vials: string;
};
type ProtocolStudyConfigDraft = {
  sheet_id: string;
  section: string;
  study: 'long_term' | 'accelerated' | 'stress';
  condition: string;
  orientation: string;
  points: string[];
  point_testing_qty: Record<string, string>;
  point_backup_qty: Record<string, string>;
  backup_mode: 'pooled' | 'per_point';
  backup_qty: string;
  criteria_mode: 'specification' | 'report_result';
  criteria_text: string;
  zero_month_from_release: boolean;
  items: { category: string; item: string; method: string; criterion: string; required_points: string[] }[];
};

const initialProtocolSheetIds = typeof route.query.worksheets === 'string' && route.query.worksheets.trim()
  ? route.query.worksheets.split(',').map(s => s.trim()).filter(Boolean)
  : [];
const protocolSheetIds = ref<string[]>(initialProtocolSheetIds);
const loadingProtocolSheets = ref(false);
const protocolForm = ref({
  protocol_number: '',
  document_version: '1.0',
  product_name: '',
  batch: '',
  sample_type: 'DS',
  presentation: '',
  packaging: '',
  purpose: '临床批 / Clinical batch',
  manufacture_date: '',
  start_date: '',
  specification_name: '',
  specification_number: '',
  temp_storage_condition: '',
  reference_remark: '',
  purpose_text: '',
  responsibility_text: '',
});
const protocolSamples = ref<ProtocolSampleDraft[]>([]);
const protocolReferences = ref<ProtocolRefDraft[]>([
  { name: '', lot_no: '', strength: '', packaging: '', storage_condition: '' },
]);
const protocolItemVolumes = ref<ProtocolItemVolumeDraft[]>([]);
const protocolStudyConfigs = ref<ProtocolStudyConfigDraft[]>([]);

function extractSpecMetaFromFilename(filename: string): { name: string; number: string } {
  const stem = (filename || '').trim().replace(/\.(?:docx|pdf|xlsx)$/i, '');
  if (!stem) return { name: '', number: '' };
  const m = stem.match(/((?:STP|SOP|STB)\([A-Z]\)-[A-Z0-9-]+?)(?:-\d+\.\d+)?(?:\s+|$)/);
  const number = m ? m[1] : '';
  const name = m ? stem.slice((m.index ?? 0) + m[0].length).replace(/^[\s\-—–_]+/, '').trim() : stem;
  return { name: name || stem, number };
}

function applySpecOptionToProtocol(filename: string | null) {
  if (!filename) return;
  const meta = extractSpecMetaFromFilename(filename);
  if (meta.name) protocolForm.value.specification_name = meta.name;
  if (meta.number) protocolForm.value.specification_number = meta.number;
}

function parseQtyNum(v: string | undefined): number {
  const m = String(v || '').match(/\d+/);
  return m ? Number(m[0]) : 0;
}

function calcProtocolStudyTotals(sc: ProtocolStudyConfigDraft) {
  const testing = sc.points.reduce((sum, pt) => sum + parseQtyNum(sc.point_testing_qty[pt]), 0);
  const backup = sc.backup_mode === 'per_point'
    ? sc.points.reduce((sum, pt) => sum + parseQtyNum(sc.point_backup_qty[pt]), 0)
    : parseQtyNum(sc.backup_qty);
  return { testing, backup, total: testing + backup };
}

function addProtocolSampleRow() {
  const prev = protocolSamples.value[protocolSamples.value.length - 1];
  protocolSamples.value.push({
    product_name: prev?.product_name || protocolForm.value.product_name || '',
    batch: '',
    packaging_spec: prev?.packaging_spec || [protocolForm.value.packaging, protocolForm.value.presentation].filter(Boolean).join('，'),
    purpose: prev?.purpose || protocolForm.value.purpose || '',
  });
}

function removeProtocolSampleRow(idx: number) {
  protocolSamples.value.splice(idx, 1);
}

function addProtocolReferenceRow() {
  protocolReferences.value.push({ name: '', lot_no: '', strength: '', packaging: '', storage_condition: '' });
}

function removeProtocolReferenceRow(idx: number) {
  if (protocolReferences.value.length <= 1) {
    protocolReferences.value[0] = { name: '', lot_no: '', strength: '', packaging: '', storage_condition: '' };
    return;
  }
  protocolReferences.value.splice(idx, 1);
}

async function syncProtocolFromSheets(ids: string[]) {
  if (!ids.length) {
    protocolItemVolumes.value = [];
    protocolStudyConfigs.value = [];
    return;
  }
  loadingProtocolSheets.value = true;
  try {
    const sheets = await Promise.all(ids.map(id => api<Worksheet>('/worksheets/' + encodeURIComponent(id))));
    const studyOrder: Record<string, number> = { long_term: 0, accelerated: 1, stress: 2 };
    sheets.sort((a, b) => (studyOrder[a.identity.study] ?? 9) - (studyOrder[b.identity.study] ?? 9));

    const first = sheets[0];
    if (first) {
      if (!protocolForm.value.product_name && first.product_name) protocolForm.value.product_name = first.product_name;
      if (!protocolForm.value.protocol_number && first.protocol_number) protocolForm.value.protocol_number = first.protocol_number;
      if (!protocolForm.value.presentation && first.identity.presentation) protocolForm.value.presentation = first.identity.presentation;
      if (!protocolForm.value.start_date && first.start_date) protocolForm.value.start_date = first.start_date;
      if (first.identity.sample_type) protocolForm.value.sample_type = first.identity.sample_type;
      const batches = [...new Set(sheets.map(s => s.identity.batch).filter(Boolean))];
      protocolForm.value.batch = batches.join('、');
    }

    // Auto-detect linked quality standard filename/number
    if (!protocolForm.value.specification_name && !protocolForm.value.specification_number) {
      for (const sh of sheets) {
        const stdFile = sh.rows.find(r => r.standards && r.standards.length > 0)?.standards?.[0]?.filename;
        if (stdFile) {
          applySpecOptionToProtocol(stdFile);
          break;
        }
      }
    }

    // Auto-fill temporary storage condition from long-term condition temperature
    const ltSheet = sheets.find(s => s.identity.study === 'long_term') || first;
    if (ltSheet && !protocolForm.value.temp_storage_condition && ltSheet.identity.condition) {
      protocolForm.value.temp_storage_condition = ltSheet.identity.condition;
    }

    // Sync Samples table (auto-supports single-batch IP501 & multi-batch FX01)
    const existingSamplesByBatch = new Map(protocolSamples.value.map(s => [s.batch.trim(), s]));
    const seenBatches = new Set<string>();
    const nextSamples: ProtocolSampleDraft[] = [];
    for (const sh of sheets) {
      const b = (sh.identity.batch || '').trim();
      if (!b || seenBatches.has(b)) continue;
      seenBatches.add(b);
      const prev = existingSamplesByBatch.get(b);
      nextSamples.push(prev || {
        product_name: sh.product_name || protocolForm.value.product_name || '',
        batch: b,
        packaging_spec: [protocolForm.value.packaging, sh.identity.presentation || protocolForm.value.presentation].filter(Boolean).join('，'),
        purpose: sh.identity.purpose || protocolForm.value.purpose || '临床批 / Clinical batch',
      });
    }
    if (nextSamples.length) protocolSamples.value = nextSamples;

    // Sync Section 7 unique test items (preserve already-edited sample_volume_ml & full_test_vials)
    const existingVols = new Map(protocolItemVolumes.value.map(v => [v.key, v]));
    const nextVols: ProtocolItemVolumeDraft[] = [];
    const seenVolKeys = new Set<string>();
    for (const sh of sheets) {
      for (const r of sh.rows) {
        const key = `${r.label}||${r.method || ''}`;
        if (seenVolKeys.has(key)) continue;
        seenVolKeys.add(key);
        const prev = existingVols.get(key);
        nextVols.push(prev || {
          key,
          category: r.category_name_zh || '',
          item: r.label,
          method: r.method || '',
          criterion: r.criteria_text || r.standards?.[0]?.criterion || '',
          sample_volume_ml: '',
          full_test_vials: '',
        });
      }
    }
    protocolItemVolumes.value = nextVols;

    // Sync Section 8 per-study sampling & criteria config (preserve user edits per sheet_id)
    const existingStudies = new Map(protocolStudyConfigs.value.map(s => [s.sheet_id, s]));
    protocolStudyConfigs.value = sheets.map(sh => {
      const prev = existingStudies.get(sh.id);
      const pts = sh.points.map(p => p.label);
      const items = sh.rows.map(r => {
        const reqPts = sh.points
          .filter(p => !p.required_row_ids?.length || p.required_row_ids.includes(r.id))
          .map(p => p.label);
        return {
          category: r.category_name_zh || '',
          item: r.label,
          method: r.method || '',
          criterion: r.criteria_text || r.standards?.[0]?.criterion || '',
          required_points: reqPts,
        };
      });
      const pointTesting: Record<string, string> = {};
      const pointBackup: Record<string, string> = {};
      for (const pt of pts) {
        const isZero = /^0\s*[MD]$/i.test(pt.trim());
        pointTesting[pt] = prev?.point_testing_qty?.[pt] ?? (isZero ? '0' : '');
        pointBackup[pt] = prev?.point_backup_qty?.[pt] ?? '';
      }
      const studyVal = (sh.identity.study === 'accelerated' || sh.identity.study === 'stress'
        ? sh.identity.study
        : 'long_term') as 'long_term' | 'accelerated' | 'stress';
      return {
        sheet_id: sh.id,
        section: sh.name,
        study: studyVal,
        condition: sh.identity.condition || '',
        orientation: sh.identity.orientation || '',
        points: pts,
        point_testing_qty: pointTesting,
        point_backup_qty: pointBackup,
        backup_mode: prev?.backup_mode ?? 'pooled',
        backup_qty: prev?.backup_qty ?? '',
        criteria_mode: prev?.criteria_mode ?? 'specification',
        criteria_text: prev?.criteria_text ?? '',
        zero_month_from_release: prev?.zero_month_from_release ?? true,
        items,
      };
    });
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loadingProtocolSheets.value = false;
  }
}

// Stability report fields
type ReportEquipment = { study: string; batch: string; name: string; site: string; number: string; temperature: string };
type ReportEvent = { number: string; name: string; root_cause: string; conclusion: string; closed: '' | '是' | '否' };
type StabilityPreview = {
  base_revision: number;
  result_count: number;
  samples: Record<string, { product_name: string; packaging: string; manufacture_date: string }>;
  warnings: string[];
};
const stabilityPreview = ref<StabilityPreview>();
const equipmentRows = ref<ReportEquipment[]>([]);
const reportEvents = ref<ReportEvent[]>([]);
const newStabilityDocument = () => ({
  document_number: '',
  distribution: 'QC',
  product_name: '',
  packaging: '',
  manufacture_date: '',
  start_date: '',
  packaging_confirmed: false,
  equipment: '',
  events: '',
  evaluation: '',
  version: '1.0',
  change_history: '',
});
const stabilityDocument = ref(newStabilityDocument());
const reportFields = [
  ['equipment', '设备说明'],
  ['events', '异常事件补充说明'],
  ['evaluation', '结论'],
  ['change_history', '变更历史'],
] as const;

// Cross-batch comparison (quick)
const samples = ref<Sample[]>([]);
const sampleStudies = ref<{ sample_id: string; study: string; condition?: string }[]>([]);
const sampleIds = ref<string[]>([]);
const quickConditionFilter = ref<string | null>(null);
const quickOrientationFilter = ref<string | null>(null);
const sampleRoles = ref<Record<string, SampleRole>>({});
const alignmentCandidates = ref<AlignmentCandidate[]>([]);
const alignedFields = ref<AlignmentField[]>([]);
const alignmentReason = ref('');
const alignmentLabels = { presentation: '规格', study_id: '原研究编号' };
const loadingSamples = ref(false);
const quickScope = ref<QuickScope>();
const quickGroups = ref<QuickGroup[]>([]);
const quickGroupIds = ref<string[]>([]);
const quickSlotIds = computed(() => [...new Set(quickGroups.value.filter(g => quickGroupIds.value.includes(g.id)).flatMap(g => g.slot_ids))]);

// Live preview state
const liveScope = ref<{ revision: number; count: number; filters: Record<string, string> } | null>(null);
const previewing = ref(false);
const output = ref<ExportResult>();
const deliveries = ref<DeliveryHistoryItem[]>([]);
const busy = ref(false);
const error = ref('');

const studyLabels: Record<string, string> = {
  long_term: '长期',
  accelerated: '加速',
  stress: '强力破坏',
  release: '放行',
};

const deliveryGroups: {
  group: string;
  items: { value: DeliveryKind; label: string; desc: string; tag: string; ext: string }[];
}[] = [
  {
    group: '① 放行检验报告',
    items: [
      { value: 'coa', label: '放行检验报告 / CoA', desc: '优先读取正式放行数据；暂无正式放行时可显式生成 0M 草稿 CoA', tag: 'CoA', ext: 'Excel / Word' },
    ],
  },
  {
    group: '② 稳定性常用表（Excel）',
    items: [
      { value: 'controlled', label: '稳定性受控汇总表', desc: '按常熟受控版式合并多批/多条件研究表，可选附带批间对比页', tag: '受控汇总', ext: 'Excel' },
      { value: 'confirmation', label: '阶段性确认表', desc: '按受控 Word 或 Excel 输出无日期栏签核确认表（支持中英双语与小数点统一）', tag: '单表签核', ext: 'Word / Excel' },
      { value: 'xlsx', label: '原始数据明细表', desc: '扁平长表导出已确认结果，适合二次统计与台账核对', tag: '明细台账', ext: 'Excel' },
    ],
  },
  {
    group: '③ Word 方案与报告',
    items: [
      { value: 'stability', label: '稳定性考察报告', desc: '按 IP128 格式生成单批或多批考察报告，附可编辑趋势图和异常事件表', tag: '正式报告', ext: 'Word + 包' },
      { value: 'quick', label: '跨批对比报告', desc: '多批次及变更前后分组的对比分析报告与高分多批趋势图', tag: '批间对比', ext: 'Word + 包' },
      { value: 'protocol', label: '稳定性研究方案', desc: '由项目研究表自动生成含批号/品名/规格/用途与考察矩阵的受控方案草案', tag: '方案草案', ext: 'Word' },
    ],
  },
];

function cleanDisplay(val?: string | null): string {
  const s = (val || '').trim();
  if (!s || s.startsWith('原文未注明')) return '';
  return s;
}

// Computed options from delivery catalog
const batchOptions = computed(() =>
  (catalog.value?.batches || []).map(b => {
    const tags = [b.material_stage || b.sample_type, b.process_scale, b.batch_phase].filter(Boolean).join('·');
    const coaBadge = b.has_formal_coa ? '正式放行' : b.can_0m_draft ? `仅0M(${b.zero_m_result_count}项)` : '无0M';
    const label = kind.value === 'coa'
      ? `${b.batch}${tags ? ' · ' + tags : ''} [${coaBadge}]`
      : `${b.batch}${tags ? ' · ' + tags : ''} (${b.worksheet_count}张表 / ${b.result_count}条)`;
    return { value: b.batch, label };
  }),
);

const availableReportBatches = computed(() => batchOptions.value.filter(option => !stabilityBatches.value.includes(option.value)));

function addReportBatch(batchNumber: string | null) {
  if (batchNumber && !stabilityBatches.value.includes(batchNumber)) {
    stabilityBatches.value = [...stabilityBatches.value, batchNumber];
  }
}

const selectedBatchMeta = computed(() =>
  (catalog.value?.batches || []).find(b => b.batch === batch.value) || null,
);
const formalCoaSources = computed(() => selectedBatchMeta.value?.formal_coa_sources || []);
const selectedFormalSource = computed(() => {
  const sources = formalCoaSources.value;
  if (coaSourceId.value) return sources.find(source => source.id === coaSourceId.value);
  return sources.length === 1 ? sources[0] : undefined;
});

const sampleTypeOptions = computed(() => {
  const labels: Record<string, string> = { DS: 'DS 原液', DP: 'DP 制剂', placebo: '安慰剂' };
  return (catalog.value?.filter_options.sample_types || []).map(v => ({ value: v, label: labels[v] || v }));
});

const studyFilterOptions = computed(() => {
  const raw = catalog.value?.filter_options.studies || ['long_term', 'accelerated', 'stress'];
  return raw
    .filter(s => !(kind.value === 'stability' && s === 'release'))
    .map(v => ({ value: v, label: studyLabels[v] || v }));
});

const orientationOptions = computed(() =>
  (catalog.value?.filter_options.orientations || ['正置', '倒置', '平放']).map(v => ({ value: v, label: v })),
);

const filteredControlledSheets = computed(() => {
  const all = catalog.value?.worksheets || [];
  return all.filter(ws => {
    if (filterSampleType.value && ws.sample_type !== filterSampleType.value) return false;
    if (filterStudy.value && ws.study !== filterStudy.value) return false;
    if (filterOrientation.value && ws.orientation !== filterOrientation.value) return false;
    if (filterBatches.value.length && !filterBatches.value.includes(ws.batch)) return false;
    return true;
  });
});

const selectedControlledSheets = computed(() => {
  const byId = new Map((catalog.value?.worksheets || []).map(w => [w.id, w]));
  return controlledIds.value.map(id => byId.get(id)).filter((w): w is CatalogWorksheet => Boolean(w));
});

const confirmationSheets = computed(() => {
  const all = catalog.value?.worksheets || [];
  if (!batch.value) return all;
  return all.filter(ws => ws.batch === batch.value);
});

function inferOrient(text?: string): string {
  const s = (text || '').toLowerCase();
  if (s.includes('倒置') || s.includes('inverted')) return '倒置';
  if (s.includes('正置') || s.includes('upright')) return '正置';
  if (s.includes('平放') || s.includes('horizontal')) return '平放';
  return '';
}

const sampleConditionMeta = computed(() => {
  const map = new Map<string, { studies: Set<string>; conditions: Set<string>; orientations: Set<string> }>();
  const ensure = (sid: string) => {
    let entry = map.get(sid);
    if (!entry) {
      entry = { studies: new Set(), conditions: new Set(), orientations: new Set() };
      map.set(sid, entry);
    }
    return entry;
  };
  for (const opt of sampleStudies.value) {
    const e = ensure(opt.sample_id);
    if (opt.study) e.studies.add(opt.study);
    if (opt.condition && opt.condition !== 'release') {
      e.conditions.add(opt.condition);
      const o = inferOrient(opt.condition);
      if (o) e.orientations.add(o);
    }
  }
  for (const ws of catalog.value?.worksheets || []) {
    for (const s of samples.value) {
      if (s.batch === ws.batch && (!ws.sample_type || s.sample_type === ws.sample_type)) {
        const e = ensure(s.id);
        if (ws.study) e.studies.add(ws.study);
        if (ws.condition) e.conditions.add(ws.condition);
        if (ws.orientation) e.orientations.add(ws.orientation);
      }
    }
  }
  return map;
});

const quickConditionOptions = computed(() => {
  const set = new Set<string>();
  for (const e of sampleConditionMeta.value.values()) {
    for (const c of e.conditions) set.add(c);
  }
  return [...set].sort().map(v => ({ value: v, label: v }));
});

const availableSamples = computed(() => {
  return samples.value.filter(s => {
    const meta = sampleConditionMeta.value.get(s.id);
    if (study.value) {
      const hasStudy = sampleStudies.value.some(o => o.sample_id === s.id && o.study === study.value);
      if (!hasStudy) return false;
    }
    if (quickConditionFilter.value && !(meta?.conditions.has(quickConditionFilter.value))) return false;
    if (quickOrientationFilter.value && !(meta?.orientations.has(quickOrientationFilter.value))) return false;
    return true;
  });
});

function formatQuickSampleLabel(s: Sample): string {
  const meta = sampleConditionMeta.value.get(s.id);
  const stLabels = [...(meta?.studies || [])].filter(x => x !== 'release').map(x => studyLabels[x] || x).join('/');
  const conds = [...(meta?.conditions || [])].slice(0, 2).join('、');
  const orients = [...(meta?.orientations || [])].join('/');
  return [s.batch, s.sample_type, stLabels, conds, orients, cleanDisplay(s.presentation)].filter(Boolean).join(' · ');
}
const selectedSamples = computed(() => availableSamples.value.filter(s => sampleIds.value.includes(s.id)));
const selectedBatchCount = computed(() => new Set(selectedSamples.value.map(s => s.batch)).size);

// Data loaders
async function loadHistory() {
  deliveries.value = await api<DeliveryHistoryItem[]>('/deliveries?limit=100');
}

async function loadCatalog(proj: string) {
  if (!proj) {
    catalog.value = null;
    return;
  }
  loadingCatalog.value = true;
  error.value = '';
  try {
    catalog.value = await api<DeliveryCatalog>('/projects/' + encodeURIComponent(proj) + '/delivery-catalog');
    // Auto-select valid defaults if current selection doesn't exist in this project
    if (batch.value && !catalog.value.batches.some(b => b.batch === batch.value)) {
      batch.value = null;
    }
    if (kind.value === 'coa' && !batch.value && catalog.value.batches.length) {
      batch.value = catalog.value.batches[0].batch;
    }
  } catch (e) {
    error.value = (e as Error).message;
    catalog.value = null;
  } finally {
    loadingCatalog.value = false;
  }
}

async function loadQuickCatalog(proj: string) {
  samples.value = [];
  sampleStudies.value = [];
  sampleIds.value = [];
  sampleRoles.value = {};
  if (!proj || kind.value !== 'quick') return;
  loadingSamples.value = true;
  try {
    const res = await api<{ samples: Sample[]; options: typeof sampleStudies.value }>(
      '/projects/' + encodeURIComponent(proj) + '/comparison-catalog',
    );
    samples.value = res.samples;
    sampleStudies.value = res.options;
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loadingSamples.value = false;
  }
}

async function loadConfirmationSheet(id: string | null) {
  confirmation.value = undefined;
  pointIds.value = [];
  if (!id || kind.value !== 'confirmation') return;
  loadingConfirmation.value = true;
  error.value = '';
  try {
    const sheet = await api<Worksheet>('/worksheets/' + encodeURIComponent(id));
    confirmation.value = sheet;
    pointIds.value = sheet.points.map(p => p.id);
    if (!scans.value.length) {
      scans.value = await api<{ id: string; filename: string }[]>('/pdf-ocr').catch(() => []);
    }
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loadingConfirmation.value = false;
  }
}

// Live preview refresher (debounced) for result-based & quick comparison exports
let previewTimer: number | undefined;
let lastAutoAlignedKey = '';
let stabilityPreviewSequence = 0;
function scheduleLivePreview() {
  window.clearTimeout(previewTimer);
  stabilityPreviewSequence += 1;
  stabilityPreview.value = undefined;
  if (kind.value === 'stability') liveScope.value = null;
  output.value = undefined;
  if (!project.value) {
    liveScope.value = null;
    return;
  }
  if (kind.value === 'coa' || kind.value === 'controlled' || kind.value === 'confirmation' || kind.value === 'protocol') {
    liveScope.value = null;
    return;
  }
  previewTimer = window.setTimeout(() => { void refreshLivePreview(); }, 220);
}

async function refreshLivePreview() {
  if (!project.value) return;
  if (kind.value === 'quick') {
    quickScope.value = undefined;
    quickGroups.value = [];
    quickGroupIds.value = [];
    liveScope.value = null;
    if (selectedBatchCount.value < 2) {
      lastAutoAlignedKey = '';
      return;
    }
    if (alignedFields.value.length > 0 && !alignmentReason.value.trim()) return;
    previewing.value = true;
    error.value = '';
    try {
      const pPath = '/projects/' + encodeURIComponent(project.value);
      const cat = await api<{ base_revision: number }>(pPath + '/comparison-catalog');
      const flt: Record<string, string> = {};
      if (study.value) flt.study = study.value;
      const selectionKey = [...sampleIds.value].sort().join(',') + '|' + (study.value || '');
      let activeAligned = [...alignedFields.value];
      let activeReason = activeAligned.length ? alignmentReason.value.trim() : '';
      let quick: QuickScope = {
        base_revision: cat.base_revision,
        sample_ids: [...sampleIds.value],
        filters: flt,
        members: sampleIds.value.map(id => ({ sample_id: id, role: sampleRoles.value[id] ?? 'selected' })),
        aligned_fields: activeAligned,
        alignment_reason: activeReason,
      };
      let view = await api<{ total_slots: number; groups: QuickGroup[]; alignment_candidates: AlignmentCandidate[] }>(
        pPath + '/comparison-preview',
        { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(quick) },
      );
      // Automatically align cross-batch presentation / study_id when user selects 2+ batches
      // so multiple batches plot together on ONE combined trend chart per test item by default.
      if (view.alignment_candidates.length > 0 && lastAutoAlignedKey !== selectionKey && activeAligned.length === 0) {
        lastAutoAlignedKey = selectionKey;
        activeAligned = view.alignment_candidates.map(c => c.field);
        activeReason = alignmentReason.value.trim() || '跨批次同条件趋势对比分析';
        alignmentCandidates.value = view.alignment_candidates;
        alignedFields.value = activeAligned;
        alignmentReason.value = activeReason;
        quick = { ...quick, aligned_fields: activeAligned, alignment_reason: activeReason };
        view = await api<{ total_slots: number; groups: QuickGroup[]; alignment_candidates: AlignmentCandidate[] }>(
          pPath + '/comparison-preview',
          { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(quick) },
        );
      } else {
        alignmentCandidates.value = [
          ...alignmentCandidates.value.filter(opt => activeAligned.includes(opt.field)),
          ...view.alignment_candidates.filter(opt => !activeAligned.includes(opt.field)),
        ];
      }
      quickScope.value = quick;
      quickGroups.value = view.groups;
      quickGroupIds.value = view.groups.map(g => g.id);
      liveScope.value = { revision: quick.base_revision, count: view.total_slots, filters: flt };
    } catch (e) {
      error.value = (e as Error).message;
    } finally {
      previewing.value = false;
    }
    return;
  }

  if (kind.value === 'stability') {
    const sequence = stabilityPreviewSequence;
    const scopeProject = project.value;
    const batches = [...stabilityBatches.value];
    const filters: Record<string, string> = study.value && study.value !== 'release' ? { study: study.value } : {};
    previewing.value = true;
    error.value = '';
    try {
      const config = await api<{ base_revision: number }>('/projects/' + encodeURIComponent(scopeProject) + '/configuration');
      if (sequence !== stabilityPreviewSequence) return;
      const preview = await api<StabilityPreview>('/reports/stability-preview', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project: scopeProject, base_revision: config.base_revision, filters,
          stability_document: { batch_numbers: batches },
        }),
      });
      if (sequence !== stabilityPreviewSequence) return;
      stabilityPreview.value = preview;
      liveScope.value = { revision: preview.base_revision, count: preview.result_count, filters };
    } catch (e) {
      if (sequence === stabilityPreviewSequence) error.value = (e as Error).message;
    } finally {
      if (sequence === stabilityPreviewSequence) previewing.value = false;
    }
    return;
  }

  if (['xlsx', 'summary', 'docx'].includes(kind.value)) {
    previewing.value = true;
    error.value = '';
    try {
      const flt: Record<string, string> = {};
      if (batch.value) flt.batch = batch.value;
      if (study.value) flt.study = study.value;
      if (kind.value === 'summary') {
        if (studyId.value.trim()) flt.study_id = studyId.value.trim();
        if (condition.value.trim()) flt.condition = condition.value.trim();
      }
      const page = await api<{ base_revision: number; total: number }>(
        '/projects/' + encodeURIComponent(project.value) + '/result-cells?' + new URLSearchParams({ ...flt, limit: '1' }),
      );
      liveScope.value = {
        revision: page.base_revision,
        count: page.total,
        filters: flt,
      };
    } catch (e) {
      error.value = (e as Error).message;
      liveScope.value = null;
    } finally {
      previewing.value = false;
    }
  }
}

// Reactive watchers
let initialProjectBoot = true;
watch(project, (proj) => {
  if (proj) ctx.setActiveProject(proj, true);
  controlledIds.value = [];
  sheetId.value = null;
  confirmation.value = undefined;
  output.value = undefined;
  filterSampleType.value = null;
  filterStudy.value = null;
  filterOrientation.value = null;
  filterBatches.value = [];
  if (!initialProjectBoot) {
    stabilityBatches.value = [];
    equipmentRows.value = [];
    reportEvents.value = [];
    stabilityDocument.value = newStabilityDocument();
    protocolSheetIds.value = [];
    protocolSamples.value = [];
    protocolItemVolumes.value = [];
    protocolStudyConfigs.value = [];
    protocolForm.value.specification_name = '';
    protocolForm.value.specification_number = '';
    protocolForm.value.temp_storage_condition = '';
  }
  initialProjectBoot = false;
  void loadCatalog(proj);
  if (kind.value === 'quick') void loadQuickCatalog(proj);
  scheduleLivePreview();
}, { immediate: true });

watch(protocolSheetIds, (ids) => {
  if (kind.value === 'protocol' || ids.length) {
    void syncProtocolFromSheets(ids);
  }
}, { immediate: true, deep: true });

watch(kind, (nextKind) => {
  output.value = undefined;
  error.value = '';
  if (nextKind === 'stability' && study.value === 'release') study.value = null;
  if (nextKind === 'coa' && !batch.value && catalog.value?.batches.length) {
    batch.value = catalog.value.batches[0].batch;
  }
  if (nextKind === 'quick' && project.value) {
    void loadQuickCatalog(project.value);
  }
  if (nextKind === 'confirmation' && !sheetId.value && confirmationSheets.value.length === 1) {
    sheetId.value = confirmationSheets.value[0].id;
  }
  scheduleLivePreview();
});

watch([project, batch], () => {
  coaSourceId.value = null;
  if (kind.value === 'coa') output.value = undefined;
});

watch(coaSourceId, () => {
  if (kind.value === 'coa') output.value = undefined;
});

watch(selectedBatchMeta, (meta) => {
  coaDraftConfirmed.value = false;
  if (!meta) return;
  if (meta.has_formal_coa) {
    coaSourceMode.value = 'formal_coa';
  } else if (meta.can_0m_draft) {
    coaSourceMode.value = 'stability_0m_draft';
  } else {
    coaSourceMode.value = 'formal_coa';
  }
});

watch(confirmationSheets, (list) => {
  if (sheetId.value && !list.some(s => s.id === sheetId.value)) {
    sheetId.value = list.length === 1 ? list[0].id : null;
  }
});

watch(sheetId, (id) => {
  output.value = undefined;
  void loadConfirmationSheet(id);
});

watch(availableSamples, list => {
  sampleIds.value = sampleIds.value.filter(id => list.some(s => s.id === id));
});

watch([batch, stabilityBatches, study, studyId, condition], () => { scheduleLivePreview(); });
watch([sampleIds, sampleRoles, alignedFields, alignmentReason], () => { scheduleLivePreview(); }, { deep: true });

onMounted(() => { void loadHistory(); });

// Controlled workbook quick actions
function selectAllFilteredSheets() {
  const next = new Set(controlledIds.value);
  for (const ws of filteredControlledSheets.value) next.add(ws.id);
  controlledIds.value = [...next];
}
function clearControlledSheets() {
  controlledIds.value = [];
  includeComparability.value = false;
}

// Can-generate validation + plain-language reason
const canGenerate = computed(() => {
  if (!project.value || busy.value || previewing.value) return false;
  if (kind.value === 'coa') {
    if (!selectedBatchMeta.value || loadingCatalog.value) return false;
    if (coaSourceMode.value === 'formal_coa') return Boolean(selectedFormalSource.value);
    return selectedBatchMeta.value.can_0m_draft && coaDraftConfirmed.value;
  }
  if (kind.value === 'controlled') return controlledIds.value.length > 0 && Boolean(catalog.value);
  if (kind.value === 'confirmation') return Boolean(confirmation.value && pointIds.value.length > 0);
  if (kind.value === 'protocol') return protocolSheetIds.value.length > 0;
  if (kind.value === 'quick') return Boolean(quickScope.value && quickSlotIds.value.length > 0 && selectedBatchCount.value >= 2);
  return Boolean(liveScope.value && liveScope.value.count > 0);
});

const missingMetaWarnings = computed(() => {
  const warns: string[] = [];
  if (kind.value === 'controlled' && selectedControlledSheets.value.length) {
    const noOrient = selectedControlledSheets.value.filter(s => !s.orientation).length;
    const noSpec = selectedControlledSheets.value.filter(s => !s.specification_text).length;
    if (noOrient) warns.push(`${noOrient} 张研究表未注明放置方式（正/倒置）`);
    if (noSpec) warns.push(`${noSpec} 张研究表未补全规格`);
  }
  if (kind.value === 'coa' && selectedBatchMeta.value) {
    if (!selectedBatchMeta.value.presentation) warns.push('该批号尚未填写规格（表头将留空）');
    if (!selectedBatchMeta.value.process_scale && !selectedBatchMeta.value.batch_phase) {
      warns.push('尚未填写工艺规模 / 批次阶段（可在入库页或样品档案补全）');
    }
  }
  return warns;
});

async function generate() {
  if (!canGenerate.value || busy.value) return;
  busy.value = true;
  error.value = '';
  output.value = undefined;
  try {
    if (kind.value === 'coa' && selectedBatchMeta.value) {
      const draft = coaSourceMode.value === 'stability_0m_draft';
      const draftSample = selectedFormalSource.value?.sample_id || selectedBatchMeta.value.formal_coas[0]?.sample_id
        || selectedBatchMeta.value.sample_ids[0] || null;
      const res = await api<ExportResult>('/projects/' + encodeURIComponent(project.value) + '/deliveries/coa', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          batch: selectedBatchMeta.value.batch,
          source_mode: coaSourceMode.value,
          format: coaFormat.value,
          ...(draft
            ? { sample_id: draftSample, confirm_draft_disclaimer: coaDraftConfirmed.value }
            : { formal_source_id: selectedFormalSource.value?.id }),
          language: language.value,
        }),
      });
      output.value = res;
      if (res.download_url) triggerDownload(res.download_url, res.download_filename);
      message.success(`CoA 文件已生成：${res.download_filename || '下载已开始'}`);
      await loadHistory();
      return;
    }

    if (kind.value === 'controlled') {
      // Refresh latest revision right before export so user never hits stale revision error
      const latest = await api<{ base_revision: number }>('/projects/' + encodeURIComponent(project.value) + '/configuration');
      const res = await api<ExportResult>('/projects/' + encodeURIComponent(project.value) + '/controlled-workbook', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          base_revision: latest.base_revision,
          sheet_ids: controlledIds.value,
          include_comparability_sheet: controlledIds.value.length > 1 && includeComparability.value,
        }),
      });
      output.value = res;
      if (res.download_url) triggerDownload(res.download_url, res.download_filename);
      message.success('稳定性受控汇总表已生成并开始下载');
      await loadHistory();
      return;
    }

    if (kind.value === 'confirmation' && confirmation.value) {
      const sheet = confirmation.value;
      const query = new URLSearchParams({
        revision: String(sheet.revision),
        selection_id: sheet.selection_id,
        format: confirmationFormat.value,
        language: language.value,
      });
      if (confirmationSummary.value.trim()) query.set('stability_summary', confirmationSummary.value.trim());
      if (confirmationDocVersion.value.trim()) query.set('document_version', confirmationDocVersion.value.trim());
      if (pointIds.value.length !== sheet.points.length) {
        pointIds.value.forEach(id => query.append('point_ids', id));
      }
      if (scanId.value) query.set('scan_id', scanId.value);
      const res = await api<ExportResult>('/worksheets/' + encodeURIComponent(sheet.id) + '/confirmation?' + query, { method: 'POST' });
      output.value = res;
      if (res.download_url) triggerDownload(res.download_url, res.download_filename);
      message.success(`阶段性确认表（${confirmationFormat.value.toUpperCase()}）已生成并开始下载`);
      await loadHistory();
      return;
    }

    if (kind.value === 'protocol') {
      const volMap = new Map(protocolItemVolumes.value.map(v => [v.key, v]));
      const studiesPayload = protocolStudyConfigs.value.map(sc => {
        const totals = calcProtocolStudyTotals(sc);
        return {
          section: sc.section,
          study: sc.study,
          condition: sc.condition,
          orientation: sc.orientation,
          points: sc.points,
          point_testing_qty: sc.point_testing_qty,
          point_backup_qty: sc.point_backup_qty,
          backup_mode: sc.backup_mode,
          testing_qty: totals.testing > 0 ? String(totals.testing) : '',
          backup_qty: sc.backup_mode === 'per_point'
            ? (totals.backup > 0 ? String(totals.backup) : '')
            : sc.backup_qty,
          total_qty: totals.total > 0 ? String(totals.total) : '',
          criteria_mode: sc.criteria_mode,
          criteria_text: sc.criteria_text,
          zero_month_from_release: sc.zero_month_from_release,
          items: sc.items.map(it => {
            const vol = volMap.get(`${it.item}||${it.method || ''}`);
            return {
              ...it,
              sample_volume_ml: vol?.sample_volume_ml || '',
              full_test_vials: vol?.full_test_vials || '',
            };
          }),
        };
      });
      const validSamples = protocolSamples.value.filter(s => s.batch.trim() || s.product_name.trim());
      const validRefs = protocolReferences.value.filter(
        r => r.name.trim() || r.lot_no.trim() || r.strength.trim() || r.packaging.trim() || r.storage_condition.trim(),
      );
      const res = await api<ExportResult>('/projects/' + encodeURIComponent(project.value) + '/deliveries/protocol', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ...protocolForm.value,
          language: language.value,
          worksheet_ids: protocolSheetIds.value,
          samples: validSamples,
          reference_standards: validRefs,
          studies: studiesPayload,
        }),
      });
      output.value = res;
      if (res.download_url) triggerDownload(res.download_url, res.download_filename);
      message.success(`稳定性考察方案 Word（12 章节受控版）已生成：${res.download_filename || ''}`);
      await loadHistory();
      return;
    }

    const selection = liveScope.value;
    if (!selection?.count) return;
    const body = { project: project.value, base_revision: selection.revision, filters: selection.filters };
    const payload = kind.value === 'summary'
      ? { ...body, format: 'stability_summary' }
      : kind.value === 'stability'
      ? { ...body, language: language.value, stability_document: {
        ...stabilityDocument.value, language: language.value, batch_numbers: stabilityBatches.value,
        equipment_rows: equipmentRows.value.filter(row => Object.values(row).some(value => value.trim())),
        abnormal_events: reportEvents.value.filter(row => row.name.trim()),
      } }
      : kind.value === 'quick'
      ? { ...body, kind: 'quick', language: language.value, require_multi_batch: true, quick: quickScope.value, slot_ids: quickSlotIds.value }
      : { ...body, language: language.value };
    const res = await api<ExportResult>(['xlsx', 'summary'].includes(kind.value) ? '/exports' : '/reports', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    output.value = res;
    const target = res.word_download_url || res.download_url;
    if (target) triggerDownload(target);
    message.success('文件已生成并开始下载');
    await loadHistory();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}

async function applyReuseParams(params: Record<string, unknown>) {
  const targetProject = String(params.project || '');
  const targetKind = String(params.kind || 'controlled') as DeliveryKind;
  if (targetProject && targetProject !== project.value) {
    project.value = targetProject;
    await loadCatalog(targetProject);
  }
  if (validKinds.includes(targetKind)) {
    kind.value = targetKind;
  }
  await nextTick();
  if (params.batch !== undefined) batch.value = params.batch ? String(params.batch) : null;
  if (targetKind === 'stability') {
    stabilityBatches.value = Array.isArray(params.batch_numbers) ? params.batch_numbers.map(String) : batch.value ? [batch.value] : [];
  }
  if (params.study !== undefined) study.value = params.study ? String(params.study) : null;
  if (params.condition !== undefined) condition.value = String(params.condition || '');
  if (params.study_id !== undefined) studyId.value = String(params.study_id || '');
  if (targetKind === 'controlled' && Array.isArray(params.sheet_ids)) {
    controlledIds.value = params.sheet_ids.map(String);
    includeComparability.value = Boolean(params.include_comparability_sheet);
  }
  if (targetKind === 'confirmation' && params.sheet_id) {
    sheetId.value = String(params.sheet_id);
  }
  if (targetKind === 'coa') {
    await nextTick();
    if (params.coa_source_mode === 'formal_coa' || params.coa_source_mode === 'stability_0m_draft') {
      coaSourceMode.value = params.coa_source_mode;
    }
    if (params.coa_format === 'xlsx' || params.coa_format === 'docx') {
      coaFormat.value = params.coa_format;
    }
    const legacySources = params.specification_id ? formalCoaSources.value.filter(source =>
      source.specification_id === params.specification_id && (!params.sample_id || source.sample_id === params.sample_id),
    ) : [];
    coaSourceId.value = params.formal_source_id ? String(params.formal_source_id)
      : legacySources.length === 1 ? legacySources[0].id : params.specification_id ? String(params.specification_id) : null;
    if (params.language === 'zh' || params.language === 'en' || params.language === 'bilingual') {
      language.value = params.language;
    }
  }
  window.scrollTo({ top: 0, behavior: 'smooth' });
  message.info('已按历史记录回填交付范围，核对无误后可直接用最新数据重新生成');
}
</script>

<template>
  <NAlert v-if="error" type="error" role="alert" style="margin-bottom: 14px;">{{ error }}</NAlert>

  <!-- Step 1: 3-Category 6-Scenario Delivery Picker -->
  <section class="panel delivery-picker-panel" aria-label="选择交付文件类型">
    <div class="picker-head">
      <div>
        <h2>第一步：选择要生成的文件类型</h2>
        <p class="picker-sub">放行报告（CoA）与稳定性交付已彻底分流，不再混选；点选卡片后下方只展示该场景真正需要的筛选条件。</p>
      </div>
      <div class="project-bar" style="flex-wrap: wrap;">
        <span>当前项目</span>
        <NSelect
          v-model:value="project"
          size="small"
          :disabled="busy"
          placeholder="选择项目"
          filterable
          style="min-width: 220px;"
          :options="projects.map(p => ({ value: p.project, label: p.project + (p.name ? ' · ' + p.name : '') }))"
        />
        <span style="margin-left: 6px;">交付语言</span>
        <NRadioGroup v-model:value="language" size="small" :disabled="busy">
          <NRadioButton value="bilingual">中英双语</NRadioButton>
          <NRadioButton value="zh">仅中文</NRadioButton>
          <NRadioButton value="en">仅英文</NRadioButton>
        </NRadioGroup>
      </div>
    </div>

    <div class="groups-grid">
      <div v-for="group in deliveryGroups" :key="group.group" class="delivery-group-block">
        <div class="delivery-group-title">{{ group.group }}</div>
        <div class="delivery-card-row">
          <button
            v-for="card in group.items"
            :key="card.value"
            type="button"
            class="delivery-card"
            :class="{ 'is-active': kind === card.value }"
            :disabled="busy"
            @click="kind = card.value"
          >
            <div class="dc-top">
              <strong>{{ card.label }}</strong>
              <NTag size="tiny" :type="kind === card.value ? 'primary' : 'default'" :bordered="false">{{ card.ext }}</NTag>
            </div>
            <small>{{ card.desc }}</small>
          </button>
        </div>
      </div>
    </div>

    <details class="legacy-drawer">
      <summary>更多兼容导出工具（旧版矩阵汇总 Excel / 检测结果简表 Word）</summary>
      <div class="legacy-btns">
        <NButton size="tiny" :type="kind === 'summary' ? 'primary' : 'default'" secondary @click="kind = 'summary'">
          稳定性矩阵汇总 Excel（不依赖研究表）
        </NButton>
        <NButton size="tiny" :type="kind === 'docx' ? 'primary' : 'default'" secondary @click="kind = 'docx'">
          检测结果简表 Word
        </NButton>
      </div>
    </details>
  </section>

  <!-- Step 2: Scene-Tailored Cascading Selector + Live Preview -->
  <section class="panel delivery-config-panel">
    <div class="config-head">
      <h2>第二步：选择批次与范围</h2>
      <span v-if="loadingCatalog" class="loading-hint">正在读取项目批次与研究表…</span>
      <span v-else-if="catalog" class="catalog-stats">
        该项目共有 <strong>{{ catalog.batches.length }}</strong> 个批号 · <strong>{{ catalog.worksheets.length }}</strong> 张研究表 · 数据版本 v{{ catalog.base_revision }}
      </span>
    </div>

    <NAlert v-if="!project" type="info">请先在上方选择目标项目。</NAlert>

    <!-- Scene A: CoA (Formal + 0M Draft) -->
    <template v-else-if="kind === 'coa'">
      <div class="form-grid">
        <label class="span-2">
          <span>选择批号（带材料、规模/阶段与放行状态）</span>
          <NSelect
            v-model:value="batch"
            filterable
            clearable
            :loading="loadingCatalog"
            :disabled="busy"
            placeholder="请选择要出 CoA 的批号"
            :options="batchOptions"
          />
        </label>
        <label>
          <span>输出格式</span>
          <NRadioGroup v-model:value="coaFormat" :disabled="busy">
            <NRadioButton value="xlsx">Excel（TPL-03 标准版）</NRadioButton>
            <NRadioButton value="docx">Word（受控表式）</NRadioButton>
          </NRadioGroup>
        </label>
      </div>

      <div v-if="selectedBatchMeta" class="coa-source-box">
        <div class="coa-batch-chips">
          <strong>{{ selectedBatchMeta.batch }}</strong>
          <NTag size="small" type="info" :bordered="false">{{ selectedBatchMeta.material_stage || selectedBatchMeta.sample_type || '材料待补' }}</NTag>
          <NTag v-if="selectedBatchMeta.process_scale" size="small" type="primary" :bordered="false">{{ selectedBatchMeta.process_scale }}</NTag>
          <NTag v-if="selectedBatchMeta.batch_phase" size="small" type="primary" :bordered="false">{{ selectedBatchMeta.batch_phase }}</NTag>
          <NTag v-if="selectedBatchMeta.has_formal_coa" size="small" type="success">已有正式放行数据</NTag>
          <NTag v-else-if="selectedBatchMeta.can_0m_draft" size="small" type="warning">暂无正式放行 · 有稳定性 0M（{{ selectedBatchMeta.zero_m_result_count }} 项）</NTag>
          <NTag v-else size="small" type="error">无放行数据且无稳定性 0M</NTag>
        </div>

        <div class="coa-mode-picker">
          <NRadioGroup v-model:value="coaSourceMode" :disabled="busy">
            <NRadioButton value="formal_coa" :disabled="!selectedBatchMeta.has_formal_coa">
              正式放行 CoA（{{ formalCoaSources.length }} 份依据）
            </NRadioButton>
            <NRadioButton value="stability_0m_draft" :disabled="!selectedBatchMeta.can_0m_draft">
              基于稳定性 0M 生成 CoA 草稿（{{ selectedBatchMeta.zero_m_result_count }} 项）
            </NRadioButton>
          </NRadioGroup>
        </div>

        <label v-if="coaSourceMode === 'formal_coa' && formalCoaSources.length && (formalCoaSources.length > 1 || !selectedFormalSource)" style="max-width: 680px;">
          <span>选择正式 CoA 的放行依据</span>
          <NSelect
            :value="selectedFormalSource?.id || null"
            @update:value="coaSourceId = $event"
            size="small"
            aria-label="选择正式 CoA 的放行依据"
            placeholder="请选择一份放行来源"
            :disabled="busy || loadingCatalog"
            :options="formalCoaSources.map(c => ({ value: c.id, label: c.label }))"
          />
        </label>

        <NAlert v-if="!selectedBatchMeta.has_formal_coa" type="warning" title="该批号尚未录入正式放行 CoA">
          <div>
            目前库内仅有该批号的稳定性数据（0M 共 {{ selectedBatchMeta.zero_m_result_count }} 项）。如需正式放行 CoA，请先去
            <RouterLink :to="{ path: '/specifications', query: { project } }">标准与 CoA 中心</RouterLink>
            录入，或前往
            <RouterLink :to="{ path: '/import', query: { project, mode: 'release_coa' } }">导入放行 CoA</RouterLink>。
          </div>
          <div v-if="selectedBatchMeta.can_0m_draft && coaSourceMode === 'stability_0m_draft'" class="draft-confirm-line">
            <NCheckbox v-model:checked="coaDraftConfirmed">
              <strong>我已知悉并确认：以稳定性 0M 数据生成 CoA 草稿（文件表头与历史记录将显式标注「草稿 · 非正式放行」）</strong>
            </NCheckbox>
          </div>
        </NAlert>
      </div>
    </template>

    <!-- Scene B: Controlled Stability Summary Workbook -->
    <template v-else-if="kind === 'controlled'">
      <div class="filter-strip">
        <label>
          <span>按材料筛选</span>
          <NSelect v-model:value="filterSampleType" size="small" clearable placeholder="全部材料" :options="sampleTypeOptions" />
        </label>
        <label>
          <span>按考察类型筛选</span>
          <NSelect v-model:value="filterStudy" size="small" clearable placeholder="全部类型" :options="studyFilterOptions" />
        </label>
        <label>
          <span>按放置方式筛选</span>
          <NSelect v-model:value="filterOrientation" size="small" clearable placeholder="全部方向" :options="orientationOptions" />
        </label>
        <label>
          <span>按批号筛选</span>
          <NSelect v-model:value="filterBatches" size="small" multiple filterable clearable placeholder="全部批号" :options="batchOptions" />
        </label>
      </div>

      <div class="sheet-picker-header">
        <span>选择要合并导出的研究表（已筛出 {{ filteredControlledSheets.length }} 张，已选 {{ controlledIds.length }} 张）</span>
        <div class="sheet-picker-btns">
          <NButton size="tiny" secondary type="primary" :disabled="!filteredControlledSheets.length" @click="selectAllFilteredSheets">
            全选当前筛选（{{ filteredControlledSheets.length }}）
          </NButton>
          <NButton size="tiny" secondary :disabled="!controlledIds.length" @click="clearControlledSheets">清空已选</NButton>
        </div>
      </div>

      <NSelect
        v-model:value="controlledIds"
        multiple
        filterable
        :loading="loadingCatalog"
        :disabled="busy"
        placeholder="勾选一张或多张研究表..."
        :options="filteredControlledSheets.map(ws => ({
          value: ws.id,
          label: `${ws.name}（${ws.point_labels.length}个时间点 / ${ws.row_count}项）`,
        }))"
      />

      <div v-if="controlledIds.length > 1" class="extra-option-row">
        <NCheckbox v-model:checked="includeComparability">
          <strong>附带「批间对比 Sheet」</strong>（在同一个受控 Excel 里额外生成多批并排对比页）
        </NCheckbox>
      </div>
    </template>

    <!-- Scene C: Stage Confirmation Sheet -->
    <template v-else-if="kind === 'confirmation'">
      <div class="form-grid">
        <label>
          <span>1. 按批号筛选（推荐先选批号）</span>
          <NSelect v-model:value="batch" filterable clearable :options="batchOptions" placeholder="全部批号" />
        </label>
        <label class="span-2">
          <span>2. 选择单张研究表</span>
          <NSelect
            v-model:value="sheetId"
            filterable
            clearable
            :loading="loadingCatalog"
            :disabled="busy"
            placeholder="请选择要出具确认表的研究表"
            :options="confirmationSheets.map(ws => ({
              value: ws.id,
              label: `${ws.name}（${ws.point_labels.join('/')}）`,
            }))"
          />
        </label>
      </div>

      <div v-if="confirmation" class="form-grid" style="margin-top: 8px;">
        <label>
          <span>3. 输出格式（已按要求去除计划日期行）</span>
          <NRadioGroup v-model:value="confirmationFormat" :disabled="busy">
            <NRadioButton value="docx">受控 Word (.docx)</NRadioButton>
            <NRadioButton value="xlsx">受控 Excel (.xlsx)</NRadioButton>
          </NRadioGroup>
        </label>
        <label>
          <span>版本号（如 00 / 01）</span>
          <NInput v-model:value="confirmationDocVersion" placeholder="00" :maxlength="20" :disabled="busy" />
        </label>
        <label class="span-2">
          <span>4. 选择本次签核包含的时间点（已默认全选）</span>
          <NSelect
            v-model:value="pointIds"
            multiple
            :disabled="busy"
            :options="confirmation.points.map(p => ({ value: p.id, label: p.label + (p.signed_status ? ` (${p.signed_status})` : '') }))"
          />
        </label>
        <label class="span-2">
          <span>稳定性总结（可选，将直接写入确认表底部“稳定性总结”栏位）</span>
          <NInput v-model:value="confirmationSummary" type="textarea" :rows="2" placeholder="例：本批样品在考察条件下各检项均符合质量标准，未见明显变化趋势。" :disabled="busy" />
        </label>
        <label v-if="scans.length">
          <span>附带扫描件 PDF（可选）</span>
          <NSelect
            v-model:value="scanId"
            clearable
            filterable
            :disabled="busy"
            placeholder="不附带"
            :options="scans.map(s => ({ value: s.id, label: s.filename }))"
          />
        </label>
      </div>
      <p v-else-if="loadingConfirmation" class="loading-hint">正在读取研究表时间点…</p>
    </template>

    <!-- Scene D: Raw Details / Stability Report / Legacy Summary & Docx -->
    <template v-else-if="['xlsx', 'stability', 'summary', 'docx'].includes(kind)">
      <div class="form-grid">
        <div v-if="kind === 'stability'" class="report-batch-field">
          <label for="stability-report-batches">批号（可选择多个同类批次）</label>
          <NSelect :value="null" filterable :options="availableReportBatches"
            :input-props="{ id: 'stability-report-batches', 'aria-label': '选择报告批次' }"
            placeholder="添加批次" @update:value="addReportBatch" />
          <div v-if="stabilityBatches.length" class="report-batch-tags" aria-label="已选择的报告批次">
            <NTag v-for="b in stabilityBatches" :key="b" closable size="small"
              @close="stabilityBatches = stabilityBatches.filter(value => value !== b)">{{ b }}</NTag>
          </div>
        </div>
        <label v-else>
          <span>批号（留空包含全部批次）</span>
          <NSelect v-model:value="batch" filterable clearable :options="batchOptions" placeholder="全部批号" />
        </label>
        <label>
          <span>考察类型</span>
          <NSelect v-model:value="study" clearable :options="studyFilterOptions" placeholder="全部稳定性类型" />
        </label>
        <label v-if="kind === 'summary'">
          <span>方案编号（可选）</span>
          <NInput v-model:value="studyId" placeholder="按方案编号过滤" />
        </label>
        <label v-if="kind === 'summary'">
          <span>考察条件（可选）</span>
          <NInput v-model:value="condition" placeholder="如：5℃±3℃" />
        </label>
      </div>

      <fieldset v-if="kind === 'stability'" class="report-settings" :disabled="busy">
        <legend>稳定性考察报告</legend>
        <div v-if="stabilityPreview" class="proto-table-wrap">
          <table class="proto-mini-table">
            <thead><tr><th>批号</th><th>品名</th><th>包装信息</th><th>生产日期</th></tr></thead>
            <tbody>
              <tr v-for="(sample, b) in stabilityPreview.samples" :key="b">
                <td>{{ b }}</td><td>{{ sample.product_name || '—' }}</td>
                <td>{{ sample.packaging || '—' }}</td><td>{{ sample.manufacture_date || '—' }}</td>
              </tr>
            </tbody>
          </table>
          <NAlert v-if="stabilityPreview.warnings.length" type="warning">
            <div v-for="warning in stabilityPreview.warnings" :key="warning">{{ warning }}</div>
          </NAlert>
        </div>
        <div class="form-grid" style="margin-bottom: 10px;">
          <label>
            <span>文件编号（Document Number，页眉显示）</span>
            <NInput v-model:value="stabilityDocument.document_number" placeholder="如：STB(C)-QC-IP281-R-2-006（留空自动生成）" :maxlength="120" />
          </label>
          <label>
            <span>版本号（Version Number）</span>
            <NInput v-model:value="stabilityDocument.version" placeholder="1.0" :maxlength="50" />
          </label>
          <label>
            <span>分发部门（Distribution）</span>
            <NInput v-model:value="stabilityDocument.distribution" placeholder="QC" :maxlength="200" />
          </label>
          <label>
            <span>品名补录（方案缺项时）</span>
            <NInput v-model:value="stabilityDocument.product_name" placeholder="如：IP294 注射液" :maxlength="200" />
          </label>
          <label>
            <span>单批包装补录（方案缺项时）</span>
            <NInput v-model:value="stabilityDocument.packaging" placeholder="如：西林瓶 / 预充针" :maxlength="200" />
          </label>
          <label>
            <span>单批生产日期补录（COA 缺项时）</span>
            <NInput v-model:value="stabilityDocument.manufacture_date" placeholder="YYYY-MM-DD" :maxlength="50" />
          </label>
          <label>
            <span>单批放样日期补录（来源缺项时）</span>
            <NInput v-model:value="stabilityDocument.start_date" placeholder="YYYY-MM-DD" :maxlength="50" />
          </label>
        </div>
        <NCheckbox v-model:checked="stabilityDocument.packaging_confirmed">
          已核对稳定性样品包装与规模化生产样品的储存包装一致
        </NCheckbox>
        <details class="protocol-section-box">
          <summary>设备信息表</summary>
          <div v-for="(row, index) in equipmentRows" :key="index" class="form-grid">
            <label>类别<NInput v-model:value="row.study" /></label>
            <label>批号<NInput v-model:value="row.batch" /></label>
            <label>设备名称<NInput v-model:value="row.name" /></label>
            <label>厂区<NInput v-model:value="row.site" /></label>
            <label>设备编号<NInput v-model:value="row.number" /></label>
            <label>温度范围<NInput v-model:value="row.temperature" /></label>
            <NButton size="tiny" quaternary @click="equipmentRows.splice(index, 1)">删除设备</NButton>
          </div>
          <NButton size="tiny" secondary @click="equipmentRows.push({ study: '', batch: '', name: '', site: '', number: '', temperature: '' })">添加设备</NButton>
        </details>
        <details class="protocol-section-box">
          <summary>异常事件表</summary>
          <div v-for="(row, index) in reportEvents" :key="index" class="form-grid">
            <label>异常事件编号<NInput v-model:value="row.number" /></label>
            <label>异常事件名称<NInput v-model:value="row.name" /></label>
            <label>根本原因<NInput v-model:value="row.root_cause" type="textarea" /></label>
            <label>异常事件结论<NInput v-model:value="row.conclusion" type="textarea" /></label>
            <label>是否关闭<NSelect v-model:value="row.closed" :options="[{ label: '未注明', value: '' }, { label: '是', value: '是' }, { label: '否', value: '否' }]" /></label>
            <NButton size="tiny" quaternary @click="reportEvents.splice(index, 1)">删除事件</NButton>
          </div>
          <NButton size="tiny" secondary @click="reportEvents.push({ number: '', name: '', root_cause: '', conclusion: '', closed: '' })">添加异常事件</NButton>
        </details>
        <label v-for="[key, label] in reportFields" :key="key">
          <span>{{ label }}</span>
          <NInput v-model:value="stabilityDocument[key]" type="textarea" :rows="2" :maxlength="4000" />
        </label>
      </fieldset>
    </template>

    <!-- Scene E: Stability Study Protocol Word (IP501 Single-Batch & FX01 Multi-Batch 12-Chapter Template) -->
    <template v-else-if="kind === 'protocol'">
      <div class="form-grid">
        <label class="span-2">
          <span>1. 选择纳入方案的稳定性研究表（支持同时勾选长期 + 加速 + 强力破坏，或多批研究表自动合并为多批次方案）</span>
          <NSelect
            v-model:value="protocolSheetIds"
            multiple
            filterable
            :loading="loadingCatalog || loadingProtocolSheets"
            :disabled="busy"
            placeholder="请选择一张或多张研究表..."
            :options="(catalog?.worksheets || []).map(ws => ({
              value: ws.id,
              label: ws.display_filter_label || `${ws.name}（${ws.point_labels.join('/')}）`,
            }))"
          />
        </label>
        <label>
          <span>方案编号（受控页眉）</span>
          <NInput v-model:value="protocolForm.protocol_number" placeholder="如 STB(C)-QC-IP501-P-2-003" :disabled="busy" />
        </label>
        <label>
          <span>版本号</span>
          <NInput v-model:value="protocolForm.document_version" placeholder="1.0" :disabled="busy" />
        </label>
        <label>
          <span>样品类型（自动写入第1章 目的）</span>
          <NSelect
            v-model:value="protocolForm.sample_type"
            :disabled="busy"
            :options="[
              { value: 'DS', label: 'DS 原液' },
              { value: 'DP', label: 'DP 制剂' },
              { value: 'Placebo', label: 'Placebo 安慰剂' },
            ]"
          />
        </label>
        <label>
          <span>样品暂存条件（第8章 样品管理，默认取长期条件）</span>
          <NInput v-model:value="protocolForm.temp_storage_condition" placeholder="如 -40℃±5℃ 或 -80℃±10℃" :disabled="busy" />
        </label>
        <label class="span-2">
          <span>快速套用已上传质量标准（自动填充下方标准名称与编号，写入第7章、第8章判定标准及第11章参考文件）</span>
          <NSelect
            clearable
            filterable
            :disabled="busy"
            placeholder="从本项目已导入的质量标准中选择（也可在下方手动修改）"
            :options="(catalog?.specifications || []).map(sp => ({ value: sp.filename, label: sp.filename }))"
            @update:value="applySpecOptionToProtocol"
          />
        </label>
        <label>
          <span>质量标准名称（判定标准与参考文件）</span>
          <NInput v-model:value="protocolForm.specification_name" placeholder="如 IP501原液质量标准" :disabled="busy" />
        </label>
        <label>
          <span>质量标准编号（如 STP(C)-QC-IP501-2-001）</span>
          <NInput v-model:value="protocolForm.specification_number" placeholder="如 STP(C)-QC-IP501-2-001" :disabled="busy" />
        </label>
      </div>

      <!-- Section 3: Samples (Auto-switches single-batch IP501 vs multi-batch FX01) -->
      <fieldset v-if="protocolSheetIds.length" class="protocol-section-box">
        <legend>
          第3章 样品信息（已关联的方案原件优先）
        </legend>
        <div class="proto-table-wrap">
          <table class="proto-mini-table">
            <thead>
              <tr>
                <th>品名</th>
                <th>批号</th>
                <th>包装及规格</th>
                <th>用途</th>
                <th style="width: 54px;">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(smp, idx) in protocolSamples" :key="idx">
                <td><NInput v-model:value="smp.product_name" size="small" placeholder="如 IP501原液" :disabled="busy" /></td>
                <td><NInput v-model:value="smp.batch" size="small" placeholder="批号" :disabled="busy" /></td>
                <td><NInput v-model:value="smp.packaging_spec" size="small" placeholder="如 100mL PETG瓶，50mL/瓶" :disabled="busy" /></td>
                <td><NInput v-model:value="smp.purpose" size="small" placeholder="临床批 / PPQ批" :disabled="busy" /></td>
                <td><NButton size="tiny" quaternary type="error" :disabled="busy || protocolSamples.length <= 1" @click="removeProtocolSampleRow(idx)">删除</NButton></td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="proto-box-actions">
          <NButton size="tiny" secondary :disabled="busy" @click="addProtocolSampleRow">+ 添加批次行</NButton>
        </div>
      </fieldset>

      <!-- Section 5: Reference Standard (placed above Section 6 Responsibilities) -->
      <fieldset v-if="protocolSheetIds.length" class="protocol-section-box">
        <legend>参考品 Reference Standard</legend>
        <div class="proto-table-wrap">
          <table class="proto-mini-table">
            <thead>
              <tr>
                <th>参考品名称</th>
                <th>参考品批号</th>
                <th>参考品规格</th>
                <th>包装形式</th>
                <th>储存条件</th>
                <th style="width: 54px;">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(refRow, idx) in protocolReferences" :key="idx">
                <td><NInput v-model:value="refRow.name" size="small" placeholder="如 IP501参考品" :disabled="busy" /></td>
                <td><NInput v-model:value="refRow.lot_no" size="small" placeholder="批号" :disabled="busy" /></td>
                <td><NInput v-model:value="refRow.strength" size="small" placeholder="如 10mg/mL, 0.5mL/支" :disabled="busy" /></td>
                <td><NInput v-model:value="refRow.packaging" size="small" placeholder="如 2mL冻存管" :disabled="busy" /></td>
                <td><NInput v-model:value="refRow.storage_condition" size="small" placeholder="如 -80℃±10℃" :disabled="busy" /></td>
                <td><NButton size="tiny" quaternary type="error" :disabled="busy" @click="removeProtocolReferenceRow(idx)">清空</NButton></td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="proto-box-actions">
          <NButton size="tiny" secondary :disabled="busy" @click="addProtocolReferenceRow">+ 添加参考品</NButton>
          <NInput
            v-model:value="protocolForm.reference_remark"
            size="small"
            style="flex: 1; min-width: 220px;"
            placeholder="参考品备注（留空自动采用模板默认备注：如有新增或变更参考品批次则按实际检验记录）"
            :disabled="busy"
          />
        </div>
      </fieldset>

      <!-- Section 7: Test Items and Sampling Regulations -->
      <details v-if="protocolItemVolumes.length" class="protocol-details-box" open>
        <summary>第7章 检测项目和取样规定（{{ protocolItemVolumes.length }} 项 · 可选填各检项检验分装量 mL 与全检量 瓶）</summary>
        <div class="proto-table-wrap">
          <table class="proto-mini-table">
            <thead>
              <tr>
                <th>检验项目</th>
                <th>分析方法</th>
                <th style="width: 130px;">检验分装量 (mL)</th>
                <th style="width: 110px;">全检量 (瓶)</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="vol in protocolItemVolumes" :key="vol.key">
                <td>{{ vol.item }}</td>
                <td class="muted-text">{{ vol.method || '-' }}</td>
                <td><NInput v-model:value="vol.sample_volume_ml" size="small" placeholder="如 2.0" :disabled="busy" /></td>
                <td><NInput v-model:value="vol.full_test_vials" size="small" placeholder="如 1" :disabled="busy" /></td>
              </tr>
            </tbody>
          </table>
        </div>
      </details>

      <!-- Section 8: Per-study Sampling Quantity Table & Criteria Mode -->
      <fieldset v-for="(sc, sIdx) in protocolStudyConfigs" :key="sc.sheet_id" class="protocol-section-box">
        <legend>
          第8.{{ sIdx + 1 }}节 {{ studyLabels[sc.study] || sc.study }}考察（{{ sc.condition || sc.section }}）· 取样量统计表与判定标准
        </legend>
        <div class="proto-study-bar">
          <div class="proto-bar-item">
            <span>判定标准模式：</span>
            <NRadioGroup v-model:value="sc.criteria_mode" size="small" :disabled="busy">
              <NRadioButton value="specification">引用质量标准（默认）</NRadioButton>
              <NRadioButton value="report_result">报告数据（加速/强力破坏可选）</NRadioButton>
            </NRadioGroup>
          </div>
          <div class="proto-bar-item">
            <span>备用样计法：</span>
            <NRadioGroup v-model:value="sc.backup_mode" size="small" :disabled="busy">
              <NRadioButton value="pooled">按总备用量（合并单元格）</NRadioButton>
              <NRadioButton value="per_point">按各时间点分列</NRadioButton>
            </NRadioGroup>
          </div>
          <NCheckbox v-model:checked="sc.zero_month_from_release" :disabled="busy">0月引用放行检测数据</NCheckbox>
        </div>

        <div class="proto-table-wrap">
          <table class="proto-mini-table">
            <thead>
              <tr>
                <th style="min-width: 96px;">节点 \ 数量(瓶)</th>
                <th v-for="pt in sc.points" :key="pt">{{ pt }}</th>
                <th>合计</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td><strong>检验量</strong></td>
                <td v-for="pt in sc.points" :key="pt">
                  <NInput v-model:value="sc.point_testing_qty[pt]" size="small" placeholder="0" :disabled="busy" />
                </td>
                <td><strong>{{ calcProtocolStudyTotals(sc).testing }}</strong></td>
              </tr>
              <tr>
                <td><strong>备用量</strong></td>
                <template v-if="sc.backup_mode === 'per_point'">
                  <td v-for="pt in sc.points" :key="pt">
                    <NInput v-model:value="sc.point_backup_qty[pt]" size="small" placeholder="0" :disabled="busy" />
                  </td>
                </template>
                <template v-else>
                  <td :colspan="Math.max(1, sc.points.length)">
                    <NInput v-model:value="sc.backup_qty" size="small" placeholder="总备用量（瓶），如 10" :disabled="busy" />
                  </td>
                </template>
                <td><strong>{{ calcProtocolStudyTotals(sc).backup }}</strong></td>
              </tr>
              <tr class="proto-total-row">
                <td><strong>总量</strong></td>
                <td :colspan="Math.max(1, sc.points.length)" class="muted-text">
                  自动汇总至方案第8.{{ sIdx + 1 }}.1节「取样量统计表」及矩阵底部汇总行
                </td>
                <td><strong>{{ calcProtocolStudyTotals(sc).total }}</strong></td>
              </tr>
            </tbody>
          </table>
        </div>
      </fieldset>
    </template>

    <!-- Scene F: Cross-Batch Comparison (Quick) -->
    <template v-else-if="kind === 'quick'">
      <div class="form-grid">
        <label>
          <span>考察类型筛选（可选）</span>
          <NSelect v-model:value="study" clearable :options="studyFilterOptions" placeholder="全部类型" />
        </label>
        <label>
          <span>考察条件筛选（温度/湿度）</span>
          <NSelect v-model:value="quickConditionFilter" clearable filterable :options="quickConditionOptions" placeholder="全部条件" />
        </label>
        <label>
          <span>放置方向筛选（正置/倒置）</span>
          <NSelect v-model:value="quickOrientationFilter" clearable :options="orientationOptions" placeholder="全部方向" />
        </label>
        <label class="span-2">
          <span>参与对比的样品（至少选择两个不同批号 · 下拉项已展示类型/温湿度/正倒置/规格）</span>
          <NSelect
            v-model:value="sampleIds"
            multiple
            filterable
            :loading="loadingSamples"
            :disabled="busy"
            placeholder="请选择至少两个不同批次"
            :options="availableSamples.map(s => ({
              value: s.id,
              label: formatQuickSampleLabel(s),
            }))"
          />
        </label>
      </div>
      <NAlert v-if="sampleIds.length > 0 && selectedBatchCount < 2" type="warning" style="margin-top: 8px;">
        当前仅覆盖 {{ selectedBatchCount }} 个批号，跨批对比报告要求至少选择 <strong>2 个不同批号</strong>。
      </NAlert>

      <details v-if="selectedSamples.length" class="quick-groups">
        <summary>变更前后分组（可选，默认按批次并排对比）</summary>
        <ul>
          <li v-for="s in selectedSamples" :key="s.id">
            <span>{{ s.batch }} · {{ s.sample_type }} {{ cleanDisplay(s.presentation) }}</span>
            <select
              :value="sampleRoles[s.id] ?? 'selected'"
              :disabled="busy"
              @change="sampleRoles[s.id] = ($event.target as HTMLSelectElement).value as SampleRole"
            >
              <option value="selected">按批次对比</option>
              <option value="before">变更前</option>
              <option value="after">变更后</option>
            </select>
          </li>
        </ul>
      </details>

      <details v-if="alignmentCandidates.length" class="quick-groups" open>
        <summary>跨批字段对齐（已默认勾选以将多批次合并至同一趋势图）</summary>
        <ul>
          <li v-for="opt in alignmentCandidates" :key="opt.field">
            <label>
              <input v-model="alignedFields" type="checkbox" :value="opt.field" :disabled="busy" />
              {{ alignmentLabels[opt.field] }}：{{ opt.values.map(v => cleanDisplay(v) || '未注明').join('、') }}
            </label>
          </li>
        </ul>
        <label v-if="alignedFields.length" style="margin-top: 6px; display: block;">
          对齐依据 <NInput v-model:value="alignmentReason" size="small" placeholder="请输入跨批对齐依据（必填）" />
        </label>
      </details>

      <details v-if="quickGroups.length" class="quick-groups" open>
        <summary>纳入对比的检项组（已选 {{ quickGroupIds.length }} / {{ quickGroups.length }}）</summary>
        <div style="display: flex; gap: 6px; margin: 6px 0;">
          <NButton size="tiny" secondary @click="quickGroupIds = quickGroups.map(g => g.id)">全选</NButton>
          <NButton size="tiny" secondary @click="quickGroupIds = []">清空</NButton>
        </div>
        <ul class="quick-group-list">
          <li v-for="g in quickGroups" :key="g.id">
            <label>
              <input v-model="quickGroupIds" type="checkbox" :value="g.id" :disabled="busy" />
              {{ g.label }} · {{ g.key.method }} · {{ g.key.condition }}（{{ g.slot_ids.length }} 条）
            </label>
          </li>
        </ul>
      </details>
    </template>

    <!-- Live Generation Preview Card -->
    <div v-if="project" class="live-preview-card">
      <div class="preview-left">
        <div class="preview-kicker">即将生成的内容预览</div>
        <div class="preview-body">
          <template v-if="kind === 'coa'">
            <template v-if="selectedBatchMeta">
              <strong>{{ selectedBatchMeta.batch }}</strong> ·
              {{ coaSourceMode === 'formal_coa' ? '正式放行 CoA' : '草稿 CoA（数据源自稳定性 0M）' }} ·
              格式 <strong>{{ coaFormat.toUpperCase() }}</strong>
              <template v-if="coaSourceMode === 'stability_0m_draft'"> · 共 {{ selectedBatchMeta.zero_m_result_count }} 项</template>
              <template v-else-if="selectedFormalSource"> · 共 {{ selectedFormalSource.item_count }} 项 · {{ selectedFormalSource.label }}</template>
              <template v-else-if="formalCoaSources.length"> · 请先选择一份放行依据</template>
            </template>
            <span v-else class="muted-text">请在上方选择批号。</span>
          </template>
          <template v-else-if="kind === 'controlled'">
            <template v-if="selectedControlledSheets.length">
              已选 <strong>{{ selectedControlledSheets.length }}</strong> 张研究表（覆盖 {{ new Set(selectedControlledSheets.map(s => s.batch)).size }} 个批号）
              <span v-if="selectedControlledSheets.length > 1 && includeComparability"> · 含批间对比 Sheet</span>
              <div class="preview-sub-chips">
                <NTag v-for="ws in selectedControlledSheets.slice(0, 6)" :key="ws.id" size="tiny" :bordered="false">{{ ws.name }}</NTag>
                <span v-if="selectedControlledSheets.length > 6" class="muted-text">+{{ selectedControlledSheets.length - 6 }} 张</span>
              </div>
            </template>
            <span v-else class="muted-text">请在上方勾选至少一张研究表（可点「全选当前筛选」一键选中）。</span>
          </template>
          <template v-else-if="kind === 'confirmation'">
            <template v-if="confirmation">
              <strong>{{ confirmation.identity.batch }}</strong> · {{ confirmation.identity.condition }} ·
              {{ confirmation.rows.length }} 个检项 · 已选 <strong>{{ pointIds.length }}</strong> 个时间点 · 计划版本 v{{ confirmation.plan_version }}
            </template>
            <span v-else class="muted-text">请在上方选择一张研究表。</span>
          </template>
          <template v-else-if="kind === 'protocol'">
            <template v-if="protocolSheetIds.length">
              已选 <strong>{{ protocolSheetIds.length }}</strong> 张研究表 · 语言 <strong>{{ language === 'bilingual' ? '中英双语' : language === 'en' ? '仅英文' : '仅中文' }}</strong> · 将输出受控稳定性研究方案 Word (.docx)
            </template>
            <span v-else class="muted-text">请在上方选择至少一张研究表。</span>
          </template>
          <template v-else-if="previewing">
            正在实时统计范围…
          </template>
          <template v-else-if="liveScope">
            范围内共 <strong>{{ kind === 'quick' ? quickSlotIds.length : liveScope.count }}</strong> 条已确认结果 · 数据版本 v{{ liveScope.revision }}
          </template>
          <template v-else>
            <span class="muted-text">{{ kind === 'quick' ? '请选择至少两个不同批次参与对比。' : '请确认上方筛选条件。' }}</span>
          </template>
        </div>
        <div v-if="missingMetaWarnings.length" class="preview-warns">
          <span>提示：{{ missingMetaWarnings.join('；') }}</span>
        </div>
      </div>

      <div class="preview-cta">
        <NButton type="primary" size="large" :loading="busy" :disabled="!canGenerate" @click="generate">
          生成并下载
        </NButton>
      </div>
    </div>

    <!-- Download Receipt Banner -->
    <div v-if="output" class="output-receipt">
      <div class="output-links">
        <span class="output-ok">✓ 文件已生成并开始下载：</span>
        <a v-if="output.word_download_url" class="out-link" :href="output.word_download_url">下载 Word</a>
        <a class="out-link" :href="output.download_url">{{ output.download_filename || (output.word_download_url ? '下载完整报告包' : '重新下载文件') }}</a>
      </div>
      <ActionNextStepBanner
        title="交付文件已归档至下方历史表"
        summary="文件快照与 GMP 追溯版本号已自动保存，随时可从历史表重下或一键复用参数重生成。"
        :steps="[
          ...(project ? [{ label: `1. 返回 ${project} 项目台账`, primary: true, to: '/projects/' + encodeURIComponent(project) }] : []),
          ...(project ? [{ label: '2. 查看批间趋势图', to: { path: '/trends', query: { project } } }] : []),
        ]"
      />
    </div>
  </section>

  <!-- Step 3: Structured Delivery History Table -->
  <DeliveryHistoryTable
    :deliveries="deliveries"
    :active-project="project"
    :busy="busy"
    @reuse="applyReuseParams"
    @error="msg => { error = msg; }"
  />
</template>

<style scoped>
.delivery-picker-panel {
  margin-top: 0;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.picker-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 12px;
}
.picker-head h2 {
  margin: 0 0 4px;
  font-size: 16.5px;
}
.picker-sub {
  margin: 0;
  font-size: 12.5px;
  color: var(--text-muted);
}
.project-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-secondary);
}
.groups-grid {
  display: grid;
  grid-template-columns: 1fr 2.4fr 1.6fr;
  gap: 14px;
}
@media (max-width: 1120px) {
  .groups-grid {
    grid-template-columns: 1fr;
  }
}
.delivery-group-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
}
.delivery-group-title {
  font-size: 12.5px;
  font-weight: 700;
  color: #1e3a5f;
}
.delivery-card-row {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 8px;
  flex: 1;
}
.delivery-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  text-align: left;
  padding: 11px 12px;
  border-radius: 8px;
  border: 1.5px solid #dbe4ef;
  background: #ffffff;
  cursor: pointer;
  font: inherit;
  transition: all 0.15s ease;
}
.delivery-card:hover {
  border-color: #60a5fa;
  background: #f8fbff;
}
.delivery-card.is-active {
  background: #eff6ff;
  border-color: #2563eb;
  box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.15);
}
.dc-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 13.5px;
  color: #0f172a;
}
.delivery-card.is-active .dc-top strong {
  color: #1d4ed8;
}
.delivery-card small {
  font-size: 12px;
  color: #475569;
  line-height: 1.45;
}
.legacy-drawer {
  font-size: 12.5px;
  color: #64748b;
  padding-top: 6px;
  border-top: 1px dashed #dbe4ef;
}
.legacy-drawer summary {
  cursor: pointer;
  font-weight: 600;
}
.legacy-btns {
  display: flex;
  gap: 8px;
  margin-top: 8px;
  flex-wrap: wrap;
}

.delivery-config-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.config-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
.config-head h2 {
  margin: 0;
  font-size: 16px;
}
.catalog-stats {
  font-size: 12.5px;
  color: #475569;
}
.loading-hint {
  font-size: 12.5px;
  color: #64748b;
}

.form-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px 14px;
}
.form-grid .span-2 {
  grid-column: span 2;
}
@media (max-width: 820px) {
  .form-grid {
    grid-template-columns: 1fr;
  }
  .form-grid .span-2 {
    grid-column: span 1;
  }
}
.report-batch-tags {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.form-grid label,
.report-batch-field,
.filter-strip label {
  display: flex;
  flex-direction: column;
  gap: 5px;
  font-size: 12.5px;
  font-weight: 600;
  color: #334155;
}
.filter-strip {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
  padding: 10px 12px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
}
@media (max-width: 900px) {
  .filter-strip {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

.coa-source-box {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px;
  background: #f8fbff;
  border: 1px solid #cbd9ec;
  border-radius: 10px;
}
.coa-batch-chips {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
}
.draft-confirm-line {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px dashed #f59e0b;
}

.sheet-picker-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 13px;
  font-weight: 600;
  color: #334155;
}
.sheet-picker-btns {
  display: flex;
  gap: 6px;
}
.extra-option-row {
  padding: 8px 12px;
  background: #f0f9ff;
  border: 1px solid #bae6fd;
  border-radius: 8px;
}

.report-settings {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
  gap: 12px;
  padding: 12px 14px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
}
.report-settings label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12.5px;
  font-weight: 600;
  color: #334155;
}

.quick-groups {
  padding: 10px 12px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  font-size: 13px;
}
.quick-groups summary {
  cursor: pointer;
  font-weight: 600;
  color: #1e3a5f;
}
.quick-groups ul {
  margin: 8px 0 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.quick-groups li {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.quick-group-list {
  list-style: none;
  padding-left: 0 !important;
}

.live-preview-card {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px 18px;
  padding: 14px 16px;
  background: #f0f6ff;
  border: 1.5px solid #93c5fd;
  border-radius: 10px;
}
.preview-left {
  flex: 1;
  min-width: 260px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.preview-kicker {
  font-size: 11.5px;
  font-weight: 700;
  color: #1d4ed8;
  text-transform: uppercase;
  letter-spacing: 0.03em;
}
.preview-body {
  font-size: 13.5px;
  color: #0f172a;
}
.preview-sub-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: 6px;
}
.preview-warns {
  font-size: 12px;
  color: #92400e;
  margin-top: 2px;
}
.muted-text {
  color: #64748b;
  font-size: 12.5px;
}

.output-receipt {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.output-links {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 14px;
  background: #f0fdf4;
  border: 1px solid #86efac;
  border-radius: 8px;
}
.output-ok {
  font-weight: 700;
  color: #15803d;
  font-size: 13px;
}
.out-link {
  font-weight: 600;
  color: #0f4c81;
  text-decoration: underline;
  font-size: 13px;
}
.protocol-section-box {
  border: 1px solid #cbd5e1;
  border-radius: 10px;
  padding: 12px 14px;
  margin-top: 12px;
  background: #f8fafc;
}
.protocol-section-box legend {
  font-size: 13px;
  font-weight: 700;
  color: #1e3a5f;
  padding: 0 6px;
}
.protocol-details-box {
  border: 1px solid #cbd5e1;
  border-radius: 10px;
  padding: 10px 14px;
  margin-top: 12px;
  background: #f8fafc;
}
.protocol-details-box summary {
  cursor: pointer;
  font-size: 13px;
  font-weight: 700;
  color: #1e3a5f;
}
.proto-table-wrap {
  overflow-x: auto;
  margin-top: 8px;
}
.proto-mini-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
  background: #fff;
}
.proto-mini-table th,
.proto-mini-table td {
  border: 1px solid #e2e8f0;
  padding: 5px 6px;
  text-align: left;
  vertical-align: middle;
}
.proto-mini-table th {
  background: #eff6ff;
  color: #1e3a5f;
  font-weight: 600;
  white-space: nowrap;
}
.proto-total-row td {
  background: #f1f5f9;
}
.proto-box-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 8px;
}
.proto-study-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px 16px;
  margin-top: 4px;
  font-size: 12.5px;
}
.proto-bar-item {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
</style>

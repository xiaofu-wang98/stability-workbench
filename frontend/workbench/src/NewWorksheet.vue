<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router';
import { NAlert, NButton, NSelect, NTag } from 'naive-ui';
import { api, headerFieldLabels, type HeaderField, type Project, type Worksheet, type WorksheetSummary, type HeaderMetadataPreview } from './api';
import { WORKSHEET_KINDS } from './domains/domainRegistry';
import { useWorkbenchContextStore } from './stores/workbenchContext';
import ActionNextStepBanner from './components/ActionNextStepBanner.vue';
import SpecificationPicker from './SpecificationPicker.vue';
import WorksheetHeaderSources from './WorksheetHeaderSources.vue';

const props = defineProps<{ projects: Project[] }>();
const route = useRoute();
const router = useRouter();
const ctx = useWorkbenchContextStore();

type CreationOrigin = 'blank' | 'protocol' | 'standard' | 'copy' | 'results';
const initialOrigin: CreationOrigin = route.query.slot
  ? 'results'
  : route.query.copy
    ? 'copy'
    : route.query.draft
      ? 'protocol'
      : route.query.specification
        ? 'standard'
        : (['protocol', 'standard', 'copy'].includes(String(route.query.start)) ? (String(route.query.start) as CreationOrigin) : 'blank');
const creationOrigin = ref<CreationOrigin>(initialOrigin);
const originPlanDrafts = ref<{ id: string; filename: string }[]>([]);
const originSpecs = ref<{ id: string; filename: string }[]>([]);
const originSheets = ref<WorksheetSummary[]>([]);
const chosenOriginId = ref<string | null>(null);
const loadingOriginOptions = ref(false);

async function selectOrigin(mode: CreationOrigin) {
  creationOrigin.value = mode;
  chosenOriginId.value = null;
  if (mode === 'blank' || mode === 'results') return;
  loadingOriginOptions.value = true;
  try {
    if (mode === 'protocol') {
      originPlanDrafts.value = await api('/plan-drafts');
    } else if (mode === 'standard') {
      originSpecs.value = await api('/specifications');
    } else if (mode === 'copy' && project.value) {
      originSheets.value = await api('/projects/' + encodeURIComponent(project.value) + '/worksheets');
    }
  } catch {
    // Non-blocking quick picker read
  } finally {
    loadingOriginOptions.value = false;
  }
}

function applyOriginSelection() {
  if (!chosenOriginId.value) return;
  const qProject = project.value || undefined;
  if (creationOrigin.value === 'protocol') {
    void router.push({ path: '/import', query: { project: qProject, mode: 'protocol', planDraft: chosenOriginId.value } });
  } else if (creationOrigin.value === 'standard') {
    void router.push({ path: '/new', query: { project: qProject, specification: chosenOriginId.value } });
  } else if (creationOrigin.value === 'copy' && qProject) {
    void router.push({ path: '/new', query: { project: qProject, copy: chosenOriginId.value } });
  }
}
type Item = { id: string; label: string; method: string; unit: string; reporting_basis?: string };
type CustomItem = Item & { result_type: 'numeric' | 'qualitative'; criteria_text: string; specification_links?: { specification_id: string; table: number; row: number }[] };
type RowCriteria = { criteria_text: string; specification_links: NonNullable<CustomItem['specification_links']> };
const customItems = ref<CustomItem[]>([]);
const rowCriteria = ref<Record<string, RowCriteria>>({});
const editingCriteria = ref<{ id: string; value: RowCriteria }>();
const showSpecifications = ref(Boolean(route.query.specification));
const standardTarget = ref<string>();
const standardTexts = ref<Record<string, string>>({});
const standardKey = (link: { specification_id: string; table: number; row: number }) => link.specification_id + ':' + link.table + ':' + link.row;
function criteriaFor(id: string): RowCriteria {
  if (rowCriteria.value[id]) return rowCriteria.value[id];
  const custom = customItems.value.find(item => item.id === id);
  const links = [...(seed.value?.item_standards[id] ?? []), ...(custom?.specification_links ?? [])];
  for (const standard of protocolStandards.value?.found ?? []) {
    if (!chosenProtocolStandards.value.includes(standard.id)) continue;
    for (const link of standard.links) {
      if (link.item_id === id) links.push({ specification_id: standard.id, table: link.table, row: link.row });
    }
  }
  return { criteria_text: custom?.criteria_text ?? '', specification_links: [...new Map(links.map(link => [standardKey(link), link])).values()] };
}
function editCriteria(id: string) {
  const current = criteriaFor(id);
  editingCriteria.value = { id, value: { ...current, specification_links: [...current.specification_links] } };
}
function applyCriteria() {
  const edit = editingCriteria.value;
  if (!edit) return;
  rowCriteria.value[edit.id] = { ...edit.value, criteria_text: edit.value.criteria_text.trim() };
  editingCriteria.value = undefined;
}
async function refreshStandardTexts() {
  const seedIds = Object.values(seed.value?.item_standards ?? {}).flatMap(links => links.map(l => l.specification_id));
  const customIds = customItems.value.flatMap(item => item.specification_links ?? []).map(link => link.specification_id);
  const editedIds = Object.values(rowCriteria.value).flatMap(value => value.specification_links.map(link => link.specification_id));
  const ids = [...new Set([...seedIds, ...customIds, ...editedIds])].filter(Boolean);
  for (const id of ids) {
    const source = await api<{ rows: { table: number; row: number; criterion: string }[] }>('/specifications/' + id);
    for (const row of source.rows) standardTexts.value[id + ':' + row.table + ':' + row.row] = row.criterion;
  }
}
async function addStandardItems(items: Omit<CustomItem, 'id'>[]) {
  if (standardTarget.value) {
    if (!selected.value.includes(standardTarget.value)) { error.value = '目标检项已移除，请重新选择。'; return; }
    const criteria = criteriaFor(standardTarget.value);
    const links = [...criteria.specification_links, ...items.flatMap(item => item.specification_links ?? [])];
    rowCriteria.value[standardTarget.value] = { ...criteria, specification_links: [...new Map(links.map(link => [standardKey(link), link])).values()] };
    standardTarget.value = undefined;
    showSpecifications.value = false;
    try { await refreshStandardTexts(); } catch (e) { error.value = (e as Error).message; }
    return;
  }
  for (const item of items) {
    const link = item.specification_links?.[0];
    if (link) {
      const registered = Object.entries(seed.value?.item_standards ?? {}).filter(([, links]) =>
        links.some(value => standardKey(value) === standardKey(link)));
      if (registered.length) {
        for (const [id] of registered) {
          if (!selected.value.includes(id)) selected.value.push(id);
        }
        continue;
      }
    }
    const existing = link && customItems.value.find(candidate => candidate.specification_links?.some(value => standardKey(value) === standardKey(link)));
    if (existing) { if (!selected.value.includes(existing.id)) selected.value.push(existing.id); continue; }
    const added = { ...item, id: 'local_' + crypto.randomUUID() };
    customItems.value.push(added); selected.value.push(added.id);
  }
  showSpecifications.value = false;
  try { await refreshStandardTexts(); } catch (e) { error.value = (e as Error).message; }
}
const editingItem = ref<CustomItem>();
const editingIndex = ref<number>();
const replacingId = ref<string>();
const removedItem = ref<{ id: string; index: number }>();
type Configuration = { base_revision: number; config: { items: Item[] } };
const project = ref(String(route.query.project || ''));
const configuration = ref<Configuration>();
const selected = ref<string[]>([]);
const error = ref('');
const busy = ref(false);
const reading = ref(false);
const draftForm = ref<HTMLFormElement>();
const resumed = String(route.query.resume || '');
const draftLink = ref('');
const setupReady = ref(false);
let savedPlan = '';
type Draft = { custom_items?: CustomItem[]; row_criteria?: Record<string, RowCriteria>; fields: Record<string, string>; selected: string[]; row_items: Record<number, string | string[]>;
  required: Record<number, string[]>; protocol_draft: string; protocol_table: string; copy_source: string };
const restored = ref<Draft>();
type Matrix = { table: number; caption: string; study: string; warnings: string[];
  conditions: { text: string; location: string; tracked_changes?: boolean }[];
  points: { column: number; amount: number; unit: string }[];
  items: { row: number; label: string; suggested_component_ids?: string[];
    method_evidence?: { table: number; row: number; column: number; raw: string }[];
    cells: { column: number; state: string; raw: string }[] }[] };
const draftId = String(route.query.draft || '');
const protocolLoaded = ref(false);
type ProtocolStandards = { missing: string[];
  references?: { number: string; state: 'missing' | 'ambiguous' | 'unregistered' | 'scope_review' | 'available'; registered_links: number }[];
  found: { number: string; id: string; filename: string; page?: number | null;
  links: { table: number; row: number; item_id: string }[] }[] };
const chosenProtocolStandards = ref<string[]>([]);
const referenceMessages = {
  missing: '未找到原件，可暂缺保存。',
  ambiguous: '找到多个可能版本，请核对后选择适用版本。',
  unregistered: '已找到原件，请在质量标准页登记本项目的适用条款。',
  scope_review: '已登记条款，材料或用途待核对。',
  available: '已登记条款，可按检项和方法核对关联。',
};
const copyId = String(route.query.copy || '');
let seedSlot = String(route.query.slot || '');
const seed = ref<{ identity: Partial<Worksheet['identity']> & { sample_id?: string | null }; items: Item[];
  points: { label: string; items: string[] }[]; matrix?: Matrix; protocol_standards?: ProtocolStandards;
  custom_items?: CustomItem[]; protocol_row_items?: Record<number, string[]>;
  standard_candidate_count?: number;
  item_standards: Record<string, { specification_id: string; table: number; row: number }[]>;
  start_date?: string; source_timepoints?: string[]; material_stage?: string; packaging?: string;
  point_metadata?: Record<string, { planned_date: string | null; signed_status: string }>;
  copy?: { id: string; name: string; plan_version: number; has_standards: boolean } } & Partial<HeaderMetadataPreview>>();
const headerFields = Object.keys(headerFieldLabels) as HeaderField[];
const additionalHeaderFields = ['product_name', 'protocol_number', 'specification_text', 'storage_location'] as const;
const metadataPreview = computed(() => {
  const data = seed.value;
  if (!data?.metadata_sources || !data.metadata_fingerprint) return;
  const fields = Object.fromEntries(headerFields.map(field => [field, data[field] ?? ''])) as Record<HeaderField, string>;
  return { ...fields, metadata_sources: data.metadata_sources, metadata_fingerprint: data.metadata_fingerprint };
});
const metadataConfirmed = ref(false);
const copied = computed(() => seed.value?.copy);
const protocolStandards = computed(() => seed.value?.protocol_standards);
const matrix = ref<Matrix>();
const suggestedBatch = ref(String(route.query.batch || ''));
const sampleId = String(route.query.sample || '');
const linkedSample = ref<{ id: string; batch: string; sample_type: string; material_stage: string; presentation: string }>();
const rowItems = ref<Record<number, string[]>>({});
const mappedItems = computed(() => [...new Set(Object.values(rowItems.value).flat().filter(id => id !== ':exclude'))]);
const itemOptions = computed(() => {
  const items = new Map((configuration.value?.config.items ?? []).map(item => [item.id, item]));
  for (const item of seed.value?.items ?? []) items.set(item.id, item);
  for (const item of customItems.value) items.set(item.id, item);
  return Array.from(items.values(), i => ({ value: i.id, label: [i.label, i.method, i.reporting_basis].filter(Boolean).join(' · ') }));
});
const pointText = ref('');
const material = ref('');
const formValues = ref<Record<string, string>>({ presentation: '', start_date: '', equipment: '', product_name: '', protocol_number: '', specification_text: '', storage_location: '', header_remark: '', study_id: '', study: '', orientation: '', purpose: 'unknown', reporting_basis: '', name: '', basis: '', material_stage: '', packaging: '' });
const detailsOpen = ref(false);
const conditionValue = ref('');
const locationValue = ref('');

// SME #2: Multi-study & multi-batch creation support (single/multi batch × long_term/accelerated/stress + header_remark)
type StudyTypeKey = 'long_term' | 'accelerated' | 'stress';
type StudyPlanCard = {
  key: string;
  study: StudyTypeKey;
  condition: string;
  orientation: string;
  pointsText: string;
  name: string;
  header_remark: string;
  excluded: Record<string, string[]>;
};
const isMultiCreateMode = computed(() => !seedSlot && !draftId && !copyId && !resumed);
function defaultConditionFor(st: StudyTypeKey, mat: string): string {
  if (st === 'long_term') return mat === 'DS' ? '-80℃±10℃' : '5℃±3℃';
  if (st === 'accelerated') return mat === 'DS' ? '5℃±3℃' : '25℃±2℃ · 60%RH±5%RH';
  return mat === 'DS' ? '25℃±2℃ · 60%RH±5%RH' : '40℃±2℃ · 75%RH±5%RH';
}
function defaultPointsFor(st: StudyTypeKey): string {
  if (st === 'long_term') return '0M, 3M, 6M, 9M, 12M, 18M, 24M, 36M';
  if (st === 'accelerated') return '0M, 1M, 3M, 6M';
  return '0M, 1M, 2M, 3M';
}
function defaultRemarkFor(st: StudyTypeKey): string {
  if (st === 'long_term') return '长期稳定性考察，0M 数据引用放行检测结果（入箱间隔不超过 1 个月）。';
  if (st === 'accelerated') return '加速稳定性考察，0M 数据引用放行检测结果。';
  return '强力破坏/影响因素考察。';
}
function makeStudyCard(st: StudyTypeKey): StudyPlanCard {
  return {
    key: 'sp_' + crypto.randomUUID(),
    study: st,
    condition: defaultConditionFor(st, material.value),
    orientation: '',
    pointsText: defaultPointsFor(st),
    name: '',
    header_remark: defaultRemarkFor(st),
    excluded: {},
  };
}
const studyPlans = ref<StudyPlanCard[]>([makeStudyCard('long_term')]);
const activeStudyPlanIdx = ref(0);
const activeStudyPlan = computed(() => studyPlans.value[activeStudyPlanIdx.value] ?? studyPlans.value[0]);
const batchCreatedSheets = ref<{ id: string; name: string; batch: string; study: string; condition: string }[]>([]);
const parsedBatches = computed(() =>
  suggestedBatch.value.split(/[\r\n,，;；]+/).map(s => s.trim()).filter(Boolean),
);
function toggleStudyTypeCard(st: StudyTypeKey, checked: boolean) {
  if (checked) {
    if (!studyPlans.value.some(c => c.study === st)) {
      studyPlans.value.push(makeStudyCard(st));
      activeStudyPlanIdx.value = studyPlans.value.length - 1;
    }
  } else if (studyPlans.value.length > 1) {
    studyPlans.value = studyPlans.value.filter(c => c.study !== st);
    if (!studyPlans.value.length) studyPlans.value = [makeStudyCard('long_term')];
    if (activeStudyPlanIdx.value >= studyPlans.value.length) activeStudyPlanIdx.value = studyPlans.value.length - 1;
  }
}
function addStudyPlanCard(st: StudyTypeKey = 'long_term') {
  studyPlans.value.push(makeStudyCard(st));
  activeStudyPlanIdx.value = studyPlans.value.length - 1;
}
function removeStudyPlanCard(idx: number) {
  if (studyPlans.value.length <= 1) return;
  studyPlans.value.splice(idx, 1);
  if (activeStudyPlanIdx.value >= studyPlans.value.length) activeStudyPlanIdx.value = studyPlans.value.length - 1;
}
function setCardTemp(card: StudyPlanCard, temp: string) {
  const parts = card.condition.split(/\s*·\s*/).filter(Boolean);
  card.condition = [temp, ...parts.filter(part => !/^-?\d+(?:\.\d+)?\s*(?:℃|°C)/i.test(part))].join(' · ');
}
function toggleCardCond(card: StudyPlanCard, val: string) {
  const parts = card.condition.split(/\s*·\s*/).filter(Boolean);
  card.condition = (parts.includes(val) ? parts.filter(p => p !== val) : [...parts.filter(p => !val.includes('RH') || !p.includes('RH')), val]).join(' · ');
}

const requiresHeaderBasis = computed(() => seedSlot
  ? metadataConfirmed.value && Boolean(locationValue.value || headerFields.some(field => formValues.value[field]?.trim()))
  : additionalHeaderFields.some(field => formValues.value[field]?.trim()));
const temperatureOptions = ['-80℃±10℃', '-40℃±10℃', '-40℃±5℃', '5℃±3℃', '25℃±2℃', '40℃±2℃'];
const conditionOptions = ['60%RH±5%RH', '75%RH±5%RH', '避光'];
const locationOptions = ['相城工厂', '常熟工厂', '智享生物技术（苏州）有限公司'];
const conditionParts = computed(() => conditionValue.value.split(/\s*·\s*/).filter(Boolean));
function chooseTemperature(value: string) {
  conditionValue.value = [value, ...conditionParts.value.filter(part => !/^-?\d+(?:\.\d+)?\s*(?:℃|°C)/i.test(part))].join(' · ');
}
function toggleCondition(value: string) {
  const parts = conditionParts.value;
  conditionValue.value = (parts.includes(value) ? parts.filter(part => part !== value)
    : [...parts.filter(part => !value.includes('RH') || !part.includes('RH')), value]).join(' · ');
}

const dismissedCandidates = ref<string[]>([]);
function dismissCandidate(name: string) {
  if (!dismissedCandidates.value.includes(name)) {
    dismissedCandidates.value.push(name);
  }
}
const templatePoints = computed(() => {
  const raw = isMultiCreateMode.value ? (activeStudyPlan.value?.pointsText ?? '') : pointText.value;
  return raw.split(/[\s,，、]+/).filter(Boolean);
});
const excluded = ref<Record<string, string[]>>({});
const activeExcluded = computed(() => (isMultiCreateMode.value ? (activeStudyPlan.value?.excluded ?? {}) : excluded.value));
const commonItems = ['肽图', 'SEC', 'CE-SDS', '电荷变异体', '效价', '生物学活性', '蛋白浓度', '外观', '颜色', '澄清度', 'pH', '内毒素'];
const materialItems: Record<string, string[]> = {
  DS: [...commonItems, '微生物限度'],
  DP: [...commonItems, '渗透压', '可见异物', '不溶性微粒', '无菌'],
};
const projectSpecific = ['DAR', '游离小分子', '未偶联蛋白', '糖谱'];
const freezeDriedItems = ['复溶时间', '水分', '剂量均匀度', '海藻糖含量', '甲硫氨酸含量', '聚山梨酯80含量'];
const injectionDeviceItems = ['给药剂量', '注射时间', '灌装量', '装置外观', '针头', '容器密封完整性'];
const formulationSpecific = [...freezeDriedItems, ...injectionDeviceItems];
const candidateNames = computed(() => materialItems[material.value] ? [
  ...materialItems[material.value], ...projectSpecific, ...(material.value === 'DP' ? formulationSpecific : []),
] : commonItems);
const candidates = computed(() => (configuration.value?.config.items ?? []).filter(item =>
  candidateNames.value.some(name =>
    (item.label + ' ' + item.method).toLowerCase().includes(name.toLowerCase()))));
// SME #1: Check ALL selected items (including customItems quoted from SpecificationPicker!), never leave stale '肽图' placeholders
const unmatchedCandidateNames = computed(() => {
  const allPool = [
    ...(configuration.value?.config.items ?? []),
    ...customItems.value,
    ...(seed.value?.items ?? []),
  ];
  const activeTexts = allPool
    .filter(it => selected.value.includes(it.id))
    .map(it => (it.label + ' ' + it.method).toLowerCase());
  return candidateNames.value.filter(name =>
    !dismissedCandidates.value.includes(name)
    && !activeTexts.some(t => t.includes(name.toLowerCase()))
    && !candidates.value.some(it => selected.value.includes(it.id) && (it.label + ' ' + it.method).toLowerCase().includes(name.toLowerCase())),
  );
});
function chooseMaterial(event: Event) {
  if (matrix.value || copied.value || seedSlot) return;
  material.value = (event.target as HTMLSelectElement).value;
  if (route.query.specification) return;
  const names = materialItems[material.value];
  if (!names) return;
  const matches = (item: Item, terms: string[]) => terms.some(name =>
    (item.label + ' ' + item.method).toLowerCase().includes(name.toLowerCase()));
  const otherMaterial = material.value === 'DS' ? [...materialItems.DP, ...formulationSpecific] : materialItems.DS;
  selected.value = [...customItems.value.filter(item => selected.value.includes(item.id)).map(item => item.id), ...(configuration.value?.config.items ?? [])
    .filter(item => matches(item, names) || (selected.value.includes(item.id) && !matches(item, otherMaterial)))
    .map(item => item.id)];
}
function insertItem(label = '', method = '', unit = '', index?: number) {
  editingIndex.value = index;
  replacingId.value = undefined;
  editingItem.value = { id: 'local_' + crypto.randomUUID(), label, method, unit, result_type: 'numeric', criteria_text: '' };
}
function applyItem() {
  const item = editingItem.value;
  if (!item || !item.label.trim() || !item.method.trim()) return;
  const next = { ...item, label: item.label.trim(), method: item.method.trim(), unit: item.unit.trim(),
    criteria_text: item.criteria_text.trim() };
  const index = editingIndex.value;
  customItems.value = [...customItems.value.filter(value => value.id !== next.id), next];
  if (index !== undefined && replacingId.value && replacingId.value !== next.id) {
    for (const ids of Object.values(excluded.value)) {
      const at = ids.indexOf(replacingId.value);
      if (at >= 0) ids[at] = next.id;
    }
    for (const ids of Object.values(rowItems.value)) {
      const at = ids.indexOf(replacingId.value);
      if (at >= 0) ids[at] = next.id;
    }
    selected.value.splice(index, 1, next.id);
  } else if (!selected.value.includes(next.id)) {
    if (index === undefined) selected.value.push(next.id);
    else selected.value.splice(index, 0, next.id);
  }
  editingItem.value = undefined;
}
function editItem(id: string, index: number) {
  const local = customItems.value.find(item => item.id === id);
  const item = local ?? configuration.value?.config.items.find(item => item.id === id);
  if (!item) return;
  editingIndex.value = index;
  replacingId.value = id;
  editingItem.value = { ...item, specification_links: local?.specification_links?.map(link => ({ ...link })), id: local ? id : 'local_' + crypto.randomUUID(),
    result_type: ('result_type' in item && item.result_type === 'qualitative') ? 'qualitative' : 'numeric',
    criteria_text: local?.criteria_text ?? '' };
}
function removeItem(id: string, index: number) {
  removedItem.value = { id, index };
  selected.value.splice(index, 1);
}
function undoRemoveItem() {
  const item = removedItem.value;
  if (item && !selected.value.includes(item.id)) selected.value.splice(item.index, 0, item.id);
  removedItem.value = undefined;
}
const purityGroups = {
  nr: { method: '非还原型 CE-SDS 法 / NR CE-SDS Method', labels: ['主峰纯度 / Purity', '总体小峰 / Total Minor Species'] },
  sec: { method: 'SEC-HPLC 法 / SEC-HPLC Method', labels: ['单体 / Monomer', '高分子量组分 / HMW', '低分子量组分 / LMW'] },
};
function insertPurityGroup(group: keyof typeof purityGroups) {
  const { method, labels } = purityGroups[group];
  for (const label of labels) {
    const existing = [...customItems.value, ...(configuration.value?.config.items ?? [])].find(
      item => item.label === label && item.method.toLowerCase().replace(/[\s‑–-]/g, '') === method.toLowerCase().replace(/[\s‑–-]/g, ''));
    if (existing) {
      if (!selected.value.includes(existing.id)) selected.value.push(existing.id);
      continue;
    }
    const item: CustomItem = { id: 'local_' + crypto.randomUUID(), label, method, unit: '%',
      result_type: 'numeric', criteria_text: '' };
    customItems.value.push(item);
    selected.value.push(item.id);
  }
}
function editPoint(index: number, label: string) {
  const points = [...templatePoints.value];
  const old = points[index];
  if (old === label) return;
  if (label) points[index] = label;
  else points.splice(index, 1);
  const exclTarget = isMultiCreateMode.value && activeStudyPlan.value ? activeStudyPlan.value.excluded : excluded.value;
  if (label && exclTarget[old] && !exclTarget[label]) exclTarget[label] = exclTarget[old];
  delete exclTarget[old];
  if (isMultiCreateMode.value && activeStudyPlan.value) {
    activeStudyPlan.value.pointsText = points.join(', ');
  } else {
    pointText.value = points.join(', ');
  }
}
function toggleRequired(label: string, item: string, enabled: boolean) {
  const exclTarget = isMultiCreateMode.value && activeStudyPlan.value ? activeStudyPlan.value.excluded : excluded.value;
  const ids = new Set(exclTarget[label] ?? []);
  if (enabled) ids.delete(item);
  else ids.add(item);
  exclTarget[label] = [...ids];
}
function addNextPoint() {
  const next = [0, 3, 6, 9, 12, 18, 24, 36].map(n => n + 'M').find(lbl => !templatePoints.value.includes(lbl))
    || (Math.max(0, ...templatePoints.value.map(lbl => Number.parseInt(lbl) || 0)) + 1) + 'M';
  if (isMultiCreateMode.value && activeStudyPlan.value) {
    activeStudyPlan.value.pointsText += (activeStudyPlan.value.pointsText ? ', ' : '') + next;
  } else {
    pointText.value += (pointText.value ? ', ' : '') + next;
  }
}
function prefillPoints(points: { label: string; items: string[] }[]) {
  pointText.value = points.map(point => point.label).join(', ');
  excluded.value = Object.fromEntries(points.map(point => [point.label,
    selected.value.filter(item => !point.items.includes(item))]));
}

async function loadSource() {
  if (sampleId) {
    try {
      const samples = await api<NonNullable<typeof linkedSample.value>[]>('/projects/' + encodeURIComponent(project.value)
        + '/samples?batch=' + encodeURIComponent(suggestedBatch.value));
      linkedSample.value = samples.find(sample => sample.id === sampleId);
      if (!linkedSample.value) throw new Error('所选样品不存在，请从批号页面重新打开。');
      material.value = linkedSample.value.sample_type;
    } catch (e) { error.value = (e as Error).message; }
  }
  if (!project.value) return;
  try {
    const standard = String(route.query.specification || '');
    const source = seedSlot ? 'results' : copyId ? 'copy' : draftId ? 'protocol' : standard ? 'standard' : 'blank';
    const query = new URLSearchParams({ source, batch: suggestedBatch.value, slot_id: seedSlot, source_id: copyId || draftId || standard });
    if (route.query.table) query.set('table', String(route.query.table));
    const data = await api<NonNullable<typeof seed.value>>('/projects/' + encodeURIComponent(project.value) + '/worksheet-seed?' + query);
    seed.value = data;
    Object.assign(formValues.value, { presentation: linkedSample.value?.presentation ?? data.identity.presentation ?? '', start_date: data.start_date ?? '', equipment: data.equipment ?? '', study_id: data.identity.study_id ?? '', study: data.identity.study ?? '', orientation: data.identity.orientation ?? '', purpose: data.identity.purpose || (linkedSample.value?.material_stage === '参考品' ? 'reference' : 'unknown'), reporting_basis: data.identity.reporting_basis ?? '' });
    for (const field of additionalHeaderFields) formValues.value[field] = data[field] ?? '';
    formValues.value.material_stage = data.material_stage ?? formValues.value.material_stage;
    formValues.value.packaging = data.packaging ?? formValues.value.packaging;
    material.value = linkedSample.value?.sample_type || data.identity.sample_type || material.value;
    matrix.value = data.matrix;
    customItems.value = data.custom_items ?? [];
    rowItems.value = data.protocol_row_items ?? {};
    await refreshStandardTexts();
    protocolLoaded.value = source === 'protocol';
    suggestedBatch.value = data.identity.batch || '';
    selected.value = data.items.map(item => item.id);
    prefillPoints(data.points);
    conditionValue.value = data.identity.condition || '';
    locationValue.value = data.location ?? '';
    const spec = String(route.query.specification || '');
    if (source === 'standard' && data.items.length) {
      const original = await api<{ rows: { table: number; row: number; criterion: string }[] }>('/specifications/' + spec);
      for (const row of original.rows) standardTexts.value[spec + ':' + row.table + ':' + row.row] = row.criterion;
    }
  } catch (e) { error.value = (e as Error).message; }
}
onMounted(async () => {
  if (resumed) {
    try {
      const value = await api<Draft>('/projects/' + encodeURIComponent(project.value) + '/worksheet-drafts/' + encodeURIComponent(resumed));
      if (value.protocol_draft !== draftId || value.protocol_table !== String(route.query.table || '') || value.copy_source !== copyId) {
        throw new Error('草稿来源与当前页面不一致，请从项目重新打开。');
      }
      if (value.fields.seed_slot_id) {
        seedSlot = value.fields.seed_slot_id;
        suggestedBatch.value = value.fields.batch;
      }
      restored.value = value;
    } catch (e) { error.value = (e as Error).message; }
  }
  await loadSource();
  setupReady.value = true;
  if (['protocol', 'standard', 'copy'].includes(creationOrigin.value) && !draftId && !copyId && !route.query.specification) {
    void selectOrigin(creationOrigin.value);
  }
});

watch([setupReady, draftForm], async ([ready, form]) => {
  const draft = restored.value;
  if (!ready || !form) return;
  if (!draft) {
    savedPlan = planSignature(form);
    return;
  }
  Object.assign(formValues.value, draft.fields);
  customItems.value = draft.custom_items ?? [];
  rowCriteria.value = draft.row_criteria ?? {};
  try { await refreshStandardTexts(); } catch (e) { error.value = (e as Error).message; }
  selected.value = draft.selected;
  rowItems.value = Object.fromEntries(Object.entries(draft.row_items).map(([row, items]) => [row, Array.isArray(items) ? items : [items]]));
  {
    pointText.value = draft.fields.points ?? (Object.entries(draft.fields).filter(([key]) => /^point_\d+$/.test(key)).map(([, label]) => label).join(", ") || pointText.value);
    conditionValue.value = draft.fields.condition ?? '';
    locationValue.value = draft.fields.location ?? '';
    material.value = draft.fields.sample_type ?? '';
    excluded.value = {};
    templatePoints.value.forEach((label, index) => {
      if (draft.required[index + 1]) {
        excluded.value[label] = draft.selected.filter(item => !draft.required[index + 1].includes(item));
      }
    });
  }
  await nextTick();
  for (const [name, value] of Object.entries(draft.fields)) {
    if (name === "confirm_header_metadata") continue;
    const element = form.elements.namedItem(name);
    if (element instanceof RadioNodeList) element.value = value;
    else if (element instanceof HTMLInputElement && element.type === 'checkbox') element.checked = Boolean(value);
    else if (element instanceof HTMLInputElement || element instanceof HTMLSelectElement || element instanceof HTMLTextAreaElement) element.value = value;
  }
  savedPlan = planSignature(form);
}, { flush: 'post' });
function availableSuggestions(row: Matrix['items'][number]) {
  const current = rowItems.value[row.row] ?? [];
  if (current.includes(':exclude')) return [];
  return (row.suggested_component_ids ?? []).filter(id =>
    !current.includes(id) && !Object.values(rowItems.value).some(items => items.includes(id)));
}
function mapRow(row: Matrix['items'][number], items: string[]) {
  const previous = rowItems.value[row.row] || [];
  if (!items.length) delete rowItems.value[row.row];
  else rowItems.value[row.row] = items.includes(':exclude') ? [':exclude'] : items;
  selected.value = [...new Set([...selected.value.filter(id => !previous.includes(id)), ...mappedItems.value])];
  for (const point of matrix.value?.points ?? []) {
    const cell = row.cells.find(value => value.column === point.column);
    for (const id of items.filter(item => item !== ':exclude')) {
      toggleRequired(point.amount + point.unit, id, cell?.state === 'required' || cell?.state === 'release_reference');
    }
  }
}
function excludeUnmappedRows() {
  for (const row of matrix.value?.items ?? []) {
    if (!rowItems.value[row.row]) rowItems.value[row.row] = [':exclude'];
  }
}
let lastAttempt: { body: string; key: string } | undefined;

function post<T>(path: string, body: unknown) {
  return api<T>(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
}

async function loadItems() {
  configuration.value = await api<Configuration>('/projects/' + encodeURIComponent(project.value) + '/configuration');
}

watch(project, async (value, _, cleanup) => {
  const controller = new AbortController();
  cleanup(() => controller.abort());
  error.value = '';
  selected.value = [];
  customItems.value = [];
  rowCriteria.value = {};
  editingCriteria.value = undefined;
  removedItem.value = undefined;
  editingItem.value = undefined;
  rowItems.value = {};
  configuration.value = undefined;
  reading.value = Boolean(value);
  if (!value) return;
  try {
    configuration.value = await api('/projects/' + encodeURIComponent(value) + '/configuration', { signal: controller.signal });
  } catch (e) {
    if (!controller.signal.aborted) error.value = (e as Error).message;
  } finally {
    if (!controller.signal.aborted) reading.value = false;
  }
}, { immediate: true });

async function perform(action: () => Promise<void>) {
  busy.value = true;
  error.value = '';
  try { await action(); }
  catch (e) { error.value = (e as Error).message; }
  finally { busy.value = false; }
}

function readFields(form: HTMLFormElement) {
  return Object.fromEntries([...new FormData(form)].map(([key, value]) => [key, String(value).trim()]));
}
const fields = (event: Event) => readFields(event.target as HTMLFormElement);

function planSignature(form: HTMLFormElement) {
  return JSON.stringify([readFields(form), selected.value, rowItems.value, excluded.value, customItems.value, chosenProtocolStandards.value, rowCriteria.value]);
}
function hasUnsavedPlan() {
  return Boolean(savedPlan && draftForm.value && savedPlan !== planSignature(draftForm.value));
}
function confirmLeavingPlan() {
  return !hasUnsavedPlan() || window.confirm('研究计划有未保存的改动。确定离开吗？');
}
onBeforeRouteLeave(confirmLeavingPlan);
onBeforeRouteUpdate(confirmLeavingPlan);
function switchProject(value: string) {
  if (value === project.value) return;
  return router.replace({ path: '/new', query: { ...route.query, project: value } });
}
function beforeUnload(event: BeforeUnloadEvent) {
  if (!hasUnsavedPlan()) return;
  event.preventDefault();
  event.returnValue = '';
}
onMounted(() => window.addEventListener('beforeunload', beforeUnload));
onBeforeUnmount(() => window.removeEventListener('beforeunload', beforeUnload));

function saveDraft() {
  const form = draftForm.value;
  if (!form || !project.value) return;
  const criteria = selected.value.flatMap(id => {
    const value = criteriaFor(id);
    return rowCriteria.value[id] || value.specification_links.length || value.criteria_text ? [[id, value]] : [];
  });
  const draftFields = readFields(form);
  delete draftFields.confirm_header_metadata;
  const draft: Draft = { custom_items: customItems.value.filter(item => selected.value.includes(item.id)), fields: draftFields, selected: selected.value, row_items: rowItems.value,
    row_criteria: Object.fromEntries(criteria),
    required: Object.fromEntries(templatePoints.value.map((label, i) =>
      [i + 1, selected.value.filter(item => !excluded.value[label]?.includes(item))])), protocol_draft: draftId, protocol_table: String(route.query.table || ''), copy_source: copyId };
  return perform(async () => {
    const signature = planSignature(form);
    const result = await post<{ id: string }>('/projects/' + encodeURIComponent(project.value) + '/worksheet-drafts', draft);
    savedPlan = signature;
    draftLink.value = router.resolve({ path: '/new', query: { ...route.query, project: project.value, resume: result.id } }).href;
  });
}

function createProject(event: Event) {
  const data = fields(event);
  if (!confirmLeavingPlan()) return;
  return perform(async () => {
    await post('/projects', data);
    savedPlan = '';
    await ctx.loadProjects(true);
    ctx.setActiveProject(data.project, true);
    await switchProject(data.project);
  });
}

function addItems(event: Event) {
  const data = fields(event);
  return perform(async () => {
    const items = data.items.split(/\r?\n/).filter(line => line.trim()).map(line => {
      const [label, method, unit = '', type = '数值', ...extra] = line.split('\t').map(value => value.trim());
      if (!label || !method || extra.length || !['数值', '文字'].includes(type)) {
        throw new Error('每行填写检项和方法，可再填单位与结果类型。各列用 Tab 分隔，结果类型填写数值或文字。');
      }
      return { label, method, unit, result_type: type === '文字' ? 'qualitative' : 'numeric' };
    });
    const previous = new Set(configuration.value?.config.items.map(item => item.id));
    await post('/projects/' + encodeURIComponent(project.value) + '/items', {
      base_revision: configuration.value?.base_revision,
      idempotency_key: crypto.randomUUID(), reason: '新建研究表时添加检项', items,
    });
    await loadItems();
    selected.value = [...new Set([...selected.value, ...(configuration.value?.config.items ?? [])
      .filter(item => !previous.has(item.id)).map(item => item.id)])];
    (event.target as HTMLFormElement).reset();
  });
}

async function save(event: Event) {
  const form = event.target as HTMLFormElement;
  const names: Record<string, string> = { batch: '批号', sample_type: '材料类别', material_stage: '材料阶段',
    presentation: '规格', start_date: '开始日期', study_id: '方案编号或内部研究名称', study: '研究类型',
    condition: '条件', basis: '计划依据', reviewed: '方案和应检范围核对', reviewed_history: '历史应检范围核对' };
  const invalid = [...form.elements].filter((input): input is HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement =>
    (input instanceof HTMLInputElement || input instanceof HTMLSelectElement || input instanceof HTMLTextAreaElement)
    && input.willValidate && (!input.validity.valid || (input.required && input.type === 'text' && !input.value.trim())));
  const missing = [...new Set([...(project.value ? [] : ['项目编号']),
    ...invalid.map(input => names[input.name] || input.name), ...(!selected.value.length ? ['应检项目'] : []),
    ...(!templatePoints.value.length ? ['时间点'] : [])])];
  if (missing.length) {
    error.value = '请补齐或核对：' + missing.join('、') + '。';
    const first = !project.value ? form.querySelector<HTMLElement>('[aria-label="项目"]')
      : invalid[0] || form.querySelector<HTMLElement>(!selected.value.length ? '[aria-label="应检项目"]' : '[name="points"]');
    if (first?.closest('.study-details')) detailsOpen.value = true;
    for (let details = first?.closest('details'); details; details = details.parentElement?.closest('details')) details.open = true;
    await nextTick();
    first?.focus();
    first?.scrollIntoView({ block: 'center' });
    return;
  }
  const data = fields(event);
  return perform(async () => {
    if (draftId && !protocolLoaded.value) throw new Error('请重新打开原方案。');
    if (copyId && !copied.value) throw new Error('请重新打开来源研究表。');
    if (seedSlot && !seed.value) throw new Error('请重新从项目数据打开采用结果。');
    if (sampleId && !linkedSample.value) throw new Error('请从批号页面重新选择样品。');
    if (!templatePoints.value.length) throw new Error('请添加至少一个时间点。');
    if (matrix.value && !data.reviewed) throw new Error('请先核对方案和应检范围。');
    if (matrix.value && matrix.value.items.some(row => !rowItems.value[row.row]?.some(id => id === ':exclude' || selected.value.includes(id)))) {
      throw new Error('请为每个原方案行选择当前研究的检项，或明确不纳入。');
    }
    const items = selected.value;
    if (!items.length) throw new Error('请选择至少一个应检项目。');
    const incomplete = customItems.value.find(item => items.includes(item.id) && (!item.label.trim() || !item.method.trim()));
    if (incomplete) throw new Error('请编辑检项“' + (incomplete.label || '未命名') + '”，补全名称和检测方法；也可先保存草稿。');
    const { start_date, basis } = data;
    const saveMetadata = !seedSlot || Boolean(data.confirm_header_metadata);
    const metadata = Object.fromEntries(headerFields.map(field => [field, saveMetadata ? data[field] : '']));
    const preview = metadataPreview.value;
    const useSource = preview && headerFields.some(field => metadata[field] && metadata[field] === preview[field]);
    const item_standards: Record<string, { specification_id: string; table: number; row: number }[]> = {};
    for (const [id, links] of Object.entries(seed.value?.item_standards || {})) {
      if (items.includes(id)) item_standards[id] = [...links];
    }
    for (const standard of protocolStandards.value?.found || []) {
      if (!chosenProtocolStandards.value.includes(standard.id)) continue;
      for (const link of standard.links) {
        if (items.includes(link.item_id)) (item_standards[link.item_id] ??= []).push({
          specification_id: standard.id, table: link.table, row: link.row,
        });
      }
    }
    const baseCommon = {
      start_date,
      basis,
      items,
      custom_items: customItems.value.filter(item => items.includes(item.id)),
      ...metadata,
      ...(useSource ? { metadata_fingerprint: preview.metadata_fingerprint } : {}),
      row_criteria: Object.fromEntries(Object.entries(rowCriteria.value).filter(([id]) => items.includes(id))),
      item_standards: Object.fromEntries(Object.entries(item_standards).map(([id, links]) =>
        [id, [...new Map(links.map(link => [standardKey(link), link])).values()]])),
      ...(data.material_stage ? { material_stage: data.material_stage, packaging: data.packaging || '' } : {}),
    };

    // SME #2: Multi-study & multi-batch creation loop (handles single batch × 1 study seamlessly too!)
    if (isMultiCreateMode.value) {
      const batches = parsedBatches.value;
      if (!batches.length) throw new Error('请至少填写一个样品批号。');
      if (!studyPlans.value.length) throw new Error('请至少勾选或添加一组稳定性研究条件。');
      const studyZhMap: Record<StudyTypeKey, string> = { long_term: '长期', accelerated: '加速', stress: '强力破坏' };
      const created: { id: string; name: string; batch: string; study: string; condition: string }[] = [];
      for (const batchItem of batches) {
        for (const card of studyPlans.value) {
          if (!card.condition.trim()) throw new Error(`请为「${studyZhMap[card.study]}」研究表填写考察条件。`);
          const cardPts = card.pointsText.split(/[\s,，、]+/).filter(Boolean);
          if (!cardPts.length) throw new Error(`请为「${studyZhMap[card.study]}」研究表填写至少一个时间点。`);
          const points = cardPts.map(text => {
            const match = /^(\d+)([MD])$/i.exec(text);
            if (!match) throw new Error('请使用 0M、3M 或 7D 这样的时间点格式。');
            return { amount: Number(match[1]), unit: match[2].toUpperCase(),
              required_items: items.filter(item => !card.excluded[text]?.includes(item)) };
          });
          const sheetName = card.name.trim()
            ? (batches.length > 1 ? `${batchItem} · ${card.name.trim()}` : card.name.trim())
            : `${batchItem} · ${material.value || ''}${studyZhMap[card.study]}${card.orientation ? card.orientation : ''} · ${card.condition.trim()}`;
          const identity = {
            batch: batchItem,
            sample_type: data.sample_type,
            presentation: data.presentation,
            study: card.study,
            study_id: data.study_id,
            condition: card.condition.trim(),
            orientation: card.orientation,
            purpose: data.purpose || 'unknown',
            reporting_basis: data.reporting_basis || '',
          };
          const body = {
            ...baseCommon,
            name: sheetName,
            identity,
            points,
            header_remark: card.header_remark.trim(),
            ...(linkedSample.value && batches.length === 1 ? { sample_id: linkedSample.value.id } : {}),
          };
          const res = await post<{ id: string }>('/projects/' + encodeURIComponent(project.value) + '/worksheets', {
            ...body, idempotency_key: crypto.randomUUID(),
          });
          created.push({ id: res.id, name: sheetName, batch: batchItem, study: studyZhMap[card.study], condition: card.condition.trim() });
        }
      }
      savedPlan = '';
      ctx.recordProjectVisit(project.value);
      if (created.length === 1) {
        ctx.markJustCreatedSheet(created[0].id);
        await router.push('/worksheets/' + encodeURIComponent(created[0].id));
      } else {
        batchCreatedSheets.value = created;
      }
      return;
    }

    const points = templatePoints.value.map(text => {
      const match = /^(\d+)([MD])$/i.exec(text);
      if (!match) throw new Error('请使用 0M、3M 或 7D 这样的时间点格式。');
      return { ...seed.value?.point_metadata?.[text], amount: Number(match[1]), unit: match[2].toUpperCase(),
        required_items: items.filter(item => !excluded.value[text]?.includes(item)) };
    });
    const name = data.name || data.batch;
    const identity = Object.fromEntries(['batch', 'sample_type', 'presentation', 'study', 'study_id', 'condition', 'orientation', 'purpose', 'reporting_basis'].map(key => [key, data[key]]));
    const body = {
      ...baseCommon,
      name,
      identity,
      points,
      header_remark: (formValues.value.header_remark || '').trim(),
      ...(seedSlot ? { seed_slot_id: seedSlot } : {}),
      ...(linkedSample.value || seed.value?.identity.sample_id ? { sample_id: linkedSample.value?.id || seed.value?.identity.sample_id } : {}),
      ...(resumed ? { worksheet_draft_id: resumed } : {}),
      ...(draftId ? { protocol_draft_id: draftId, protocol_table: matrix.value?.table,
        protocol_row_items: Object.fromEntries(Object.entries(rowItems.value).map(([row, ids]) =>
          [row, ids.filter(id => items.includes(id))])) } : {}),
      ...(copied.value ? { copy_source_id: copyId, copy_source_plan_version: copied.value.plan_version,
        copy_standards: Boolean(data.copy_standards) } : {}),
    };
    const fingerprint = JSON.stringify([project.value, body]);
    if (lastAttempt?.body !== fingerprint) lastAttempt = { body: fingerprint, key: crypto.randomUUID() };
    const result = await post<{ id: string }>('/projects/' + encodeURIComponent(project.value) + '/worksheets', {
      ...body, idempotency_key: lastAttempt.key,
    });
    savedPlan = '';
    ctx.markJustCreatedSheet(result.id);
    ctx.recordProjectVisit(project.value);
    await router.push('/worksheets/' + encodeURIComponent(result.id));
  });
}
</script>

<template>
  <NAlert v-if="error" type="error" role="alert" style="margin-bottom: 14px;">{{ error }}</NAlert>

  <!-- Unified Creation Guide: Worksheet Kind + Creation Origin -->
  <section v-if="!resumed && !seedSlot" class="panel entry-panel create-guide-panel" aria-label="新建类型与创建起点">
    <div class="create-guide-head">
      <div>
        <h2>选择新建类型与起点</h2>
        <p class="guide-sub">统一新建骨架支持稳定性研究表，并提前预留影响因素、水系统及空气系统监测表扩展位。</p>
      </div>
      <div v-if="draftId || copyId || route.query.specification" class="active-origin-badge">
        <NTag type="info" size="small">
          {{ draftId ? '当前起点：从稳定性方案矩阵建表' : copyId ? '当前起点：复制已有研究表结构' : '当前起点：按质量标准建表' }}
        </NTag>
      </div>
    </div>

    <div class="worksheet-kind-grid">
      <div
        v-for="wk in WORKSHEET_KINDS"
        :key="wk.id"
        class="wk-card"
        :class="{ 'is-active': wk.status === 'active', 'is-planned': wk.status === 'planned' }"
      >
        <div class="wk-top">
          <strong>{{ wk.title }}</strong>
          <NTag v-if="wk.status === 'active'" type="info" size="tiny">当前启用</NTag>
          <NTag v-else size="tiny">规划预留</NTag>
        </div>
        <small>{{ wk.subtitle }}</small>
      </div>
    </div>

    <div v-if="!draftId && !copyId && !route.query.specification" class="origin-switcher">
      <span class="origin-label">创建起点：</span>
      <div class="origin-pills">
        <button type="button" class="origin-pill" :class="{ active: creationOrigin === 'blank' }" @click="selectOrigin('blank')">从空白模板新建</button>
        <button type="button" class="origin-pill" :class="{ active: creationOrigin === 'protocol' }" @click="selectOrigin('protocol')">从已上传方案建表</button>
        <button type="button" class="origin-pill" :class="{ active: creationOrigin === 'standard' }" @click="selectOrigin('standard')">按质量标准建表</button>
        <button type="button" class="origin-pill" :class="{ active: creationOrigin === 'copy' }" @click="selectOrigin('copy')">复制已有研究表结构</button>
      </div>
    </div>

    <div v-if="!draftId && !copyId && !route.query.specification && ['protocol', 'standard', 'copy'].includes(creationOrigin)" class="origin-picker-bar">
      <template v-if="creationOrigin === 'protocol'">
        <NSelect
          v-model:value="chosenOriginId"
          filterable
          clearable
          :loading="loadingOriginOptions"
          placeholder="选择已上传的稳定性方案 Word..."
          :options="originPlanDrafts.map(d => ({ value: d.id, label: d.filename }))"
          style="max-width: 460px;"
        />
        <NButton type="primary" size="small" :disabled="!chosenOriginId" @click="applyOriginSelection">打开方案矩阵建表</NButton>
        <RouterLink class="origin-extra-link" :to="{ path: '/import', query: { project: project || undefined, mode: 'protocol' } }">去上传新方案 Word →</RouterLink>
      </template>
      <template v-else-if="creationOrigin === 'standard'">
        <NSelect
          v-model:value="chosenOriginId"
          filterable
          clearable
          :loading="loadingOriginOptions"
          placeholder="选择已归档的质量标准原件..."
          :options="originSpecs.map(s => ({ value: s.id, label: s.filename }))"
          style="max-width: 460px;"
        />
        <NButton type="primary" size="small" :disabled="!chosenOriginId || !project" @click="applyOriginSelection">按此标准带入检项</NButton>
        <span v-if="!project" class="muted" style="font-size: 13px;">请先在下方或顶栏选定项目</span>
        <RouterLink class="origin-extra-link" :to="{ path: '/import', query: { project: project || undefined, mode: 'specification' } }">去上传新标准 →</RouterLink>
      </template>
      <template v-else-if="creationOrigin === 'copy'">
        <NSelect
          v-model:value="chosenOriginId"
          filterable
          clearable
          :loading="loadingOriginOptions"
          :disabled="!project"
          :placeholder="project ? '选择该项目下要复制结构的历史研究表...' : '请先选定项目后再选择来源研究表'"
          :options="originSheets.map(s => ({ value: s.id, label: [s.name, s.batch, s.condition].filter(Boolean).join(' · ') }))"
          style="max-width: 460px;"
        />
        <NButton type="primary" size="small" :disabled="!chosenOriginId || !project" @click="applyOriginSelection">复制此表结构</NButton>
      </template>
    </div>
  </section>

  <section v-if="!configuration" class="panel entry-panel">
    <h2>选择项目</h2>
    <p style="margin: 0 0 8px 0; color: #606266; font-size: 13px;">
      共 {{ projects.length }} 个项目可用，支持输入项目编号（如 501 / IP281）或名称关键字模糊检索：
    </p>
    <NSelect :value="project || null" :disabled="busy || Boolean(copyId || resumed || seedSlot)" placeholder="输入项目编号或名称快速搜索 (如 501 / IP281)..." aria-label="项目"
      filterable clearable
      @update:value="switchProject"
      :options="projects.map(p => ({ value: p.project, label: p.project + (p.name ? ' · ' + p.name : '') }))" />
    <details v-if="!copyId && !resumed && !seedSlot" :open="projects.length === 0" style="margin-top: 10px;">
      <summary>新建项目</summary>
      <form class="fields" @submit.prevent="createProject">
        <label>项目编号 <input name="project" required></label>
        <label>项目名称 <input name="name" required></label>
        <NButton attr-type="submit" :loading="busy">创建项目</NButton>
      </form>
    </details>
  </section>
  <section v-if="copied" class="panel">
    来源研究表 <RouterLink :to="'/worksheets/' + copied.id">{{ copied.name }}</RouterLink> · 计划版本 {{ copied.plan_version }}
  </section>
  <template v-if="configuration && !reading">
    <p v-if="protocolLoaded && !matrix"><a :href="'/api/v1/plan-drafts/' + draftId + '/file'">下载方案原件</a> · 对照原件填写检项和时间点。</p>
    <details v-if="matrix" class="panel">
      <summary>核对原方案检项</summary>
      <a :href="'/api/v1/plan-drafts/' + draftId + '/file'">下载方案原件</a>
      <NButton :disabled="busy || matrix.items.every(row => rowItems[row.row])" @click="excludeUnmappedRows">未映射行不纳入本表</NButton>
      <p v-for="warning in matrix.warnings" :key="warning" class="pending">{{ warning }}</p>
      <p v-if="matrix.warnings.some(warning => warning.includes('相对湿度'))" class="pending">请在研究资料的计划依据中注明采用的原件位置及理由。可先保存草稿。</p>
      <div v-for="standard in protocolStandards?.found" :key="standard.number + standard.id">
        <label><input v-model="chosenProtocolStandards" type="checkbox" :value="standard.id" :disabled="!standard.links.length">
          引用 {{ standard.filename }}<template v-if="standard.page"> · PDF 第 {{ standard.page }} 页</template></label>
        <span v-if="!standard.links.length"> · 请先到质量标准页确认条款对应的项目检项。</span>
      </div>
      <details v-if="matrix.conditions.length">
        <summary>查看方案中的考察条件</summary>
        <p v-for="condition in matrix.conditions" :key="condition.location">{{ condition.location }} · {{ condition.text }}</p>
      </details>
      <div class="matrix"><table>
        <thead><tr><th>原方案检项</th><th>项目检项</th><th v-for="point in matrix.points" :key="point.column">{{ point.amount }}{{ point.unit }}</th></tr></thead>
        <tbody><tr v-for="row in matrix.items" :key="row.row">
          <th scope="row">{{ row.label || '未识别检项' }}
            <details v-if="row.method_evidence?.length">
              <summary>查看原件方法依据</summary>
              <p v-for="source in row.method_evidence" :key="source.table + ':' + source.row + ':' + source.column">
                表 {{ source.table }} · 行 {{ source.row }} · 列 {{ source.column }}<br>{{ source.raw }}
              </p>
            </details>
          </th>
          <td><NSelect class="matrix-mapping" :aria-label="'原方案第 ' + row.row + ' 行对应检项'"
            multiple filterable :value="rowItems[row.row] || []" :disabled="busy" placeholder="选择检项或子结果"
            :options="[{ value: ':exclude', label: '不纳入本表' }, ...itemOptions.map(item => ({ ...item,
              disabled: Object.entries(rowItems).some(([r, ids]) => Number(r) !== row.row && ids.includes(item.value)) }))]"
            @update:value="mapRow(row, $event)" />
            <NButton v-if="availableSuggestions(row).length" text :disabled="busy"
              @click="mapRow(row, [...(rowItems[row.row] || []), ...availableSuggestions(row)])">带入标准匹配建议（{{ availableSuggestions(row).length }}）</NButton>
            <NButton v-if="rowItems[row.row]?.includes(':exclude')" text :disabled="busy"
              @click="mapRow(row, [])">恢复核对本行</NButton>
            <NButton v-else text :disabled="busy" @click="mapRow(row, [':exclude'])">本行不纳入本表</NButton>
          </td>
          <td v-for="cell in row.cells" :key="cell.column">{{ cell.raw || '待核对' }}</td>
        </tr></tbody>
      </table></div>
    </details>
    <ul v-if="protocolStandards?.references?.length" class="list">
      <li v-for="reference in protocolStandards.references" :key="reference.number" :class="{ pending: reference.state !== 'available' }">
        方案引用 {{ reference.number }} · {{ referenceMessages[reference.state] }}
        <span v-if="reference.registered_links">已登记 {{ reference.registered_links }} 处关联。</span>
      </li>
    </ul>
    <p v-if="seed?.source_timepoints?.length" class="pending">已带入原表时间点 {{ seed.source_timepoints.join('、') }}。历史空格的应检状态请对照方案核对。</p>
    <section class="panel entry-panel">
      <h2>稳定性研究通用表</h2>
      <form ref="draftForm" class="fields ip281-template" novalidate @submit.prevent="save">
        <div class="wide form-section-banner"><span>①</span> 项目、批号与样品基础信息</div>
        <input v-if="seedSlot" type="hidden" name="seed_slot_id" :value="seedSlot">
        <div class="template-header-value"><b>项目编号</b><NSelect :value="project || null" aria-label="项目" filterable clearable placeholder="输入项目编号或名称搜索..." :disabled="busy || Boolean(resumed || sampleId || copyId || seedSlot)" @update:value="switchProject"
          :options="projects.map(p => ({ value: p.project, label: p.project + (p.name ? ' · ' + p.name : '') }))" /></div>
        <label>产品中英文名称 <textarea name="product_name" v-model="formValues.product_name" maxlength="500" rows="2"
          placeholder="待确认"></textarea></label>
        <label>{{ isMultiCreateMode ? '批号（单批直接填；多批次用逗号分隔）' : '批号' }}
          <input name="batch" v-model="suggestedBatch" :readonly="Boolean(linkedSample)" required :placeholder="isMultiCreateMode ? '单批如 IP501ADCC20261101；多批如 FX0101, FX0102, FX0103' : '例如：20260301'">
        </label>
        <label>材料类别 <select name="sample_type" v-model="material" @change="chooseMaterial" required><option value="">请选择</option><option value="DS">原液</option><option value="DP">制剂</option><option value="placebo">安慰剂</option></select></label>
        <template v-if="!linkedSample && !seed?.identity.sample_id && projects.find(item => item.project === project)?.purpose !== 'sandbox'">
          <label>材料阶段 <input name="material_stage" v-model="formValues.material_stage" required maxlength="250" placeholder="如裸抗、ADC、参考品" :aria-describedby="formValues.purpose === 'reference' ? 'reference-material-stage' : undefined">
            <small v-if="formValues.purpose === 'reference'" id="reference-material-stage">样品用途为参考品时，材料阶段填写「参考品」。</small>
          </label>
          <label>包装 <input name="packaging" v-model="formValues.packaging" maxlength="250"></label>
        </template>
          <label v-if="!seedSlot">规格 <input name="presentation" v-model="formValues.presentation" required></label>
          <input v-else type="hidden" name="presentation" :value="formValues.presentation">
          <label>开始日期 <input name="start_date" type="date" v-model="formValues.start_date" required></label>
          <label>设备名称及编号 <input name="equipment" v-model="formValues.equipment" maxlength="500"></label>
          <label v-if="!seedSlot">方案编号或内部研究名称 <input name="study_id" v-model="formValues.study_id" required></label>
          <input v-else type="hidden" name="study_id" :value="formValues.study_id">
          <label v-for="field in additionalHeaderFields.slice(1)" :key="field">{{ headerFieldLabels[field] }}
            <input :name="field" v-model="formValues[field]" maxlength="500" placeholder="待确认">
          </label>
          <div class="wide form-section-banner"><span>②</span> 考察类型、条件、表头备注与开展地点</div>

          <!-- SME #2: Multi-study checkboxes + per-study card with condition, points, orientation & clear header_remark -->
          <template v-if="isMultiCreateMode">
            <fieldset class="header-options wide">
              <legend>稳定性类型（支持同时勾选长期 + 加速 + 强力破坏一键批量建表）</legend>
              <div class="header-choices" style="justify-content: space-between;">
                <div class="header-choices">
                  <label v-for="[val, lbl] in ([['long_term', '长期稳定性'], ['accelerated', '加速稳定性'], ['stress', '强力破坏']] as [StudyTypeKey, string][])" :key="val">
                    <input type="checkbox" :checked="studyPlans.some(c => c.study === val)" @change="toggleStudyTypeCard(val, ($event.target as HTMLInputElement).checked)"> {{ lbl }}
                  </label>
                </div>
                <NButton size="small" secondary @click="addStudyPlanCard('long_term')">+ 添加一张考察表（如倒置/第二条件）</NButton>
              </div>
              <p v-if="parsedBatches.length > 0" style="margin: 8px 0 0; font-size: 12.5px; color: var(--brand);">
                当前将批量生成：<strong>{{ parsedBatches.length }} 个批号 × {{ studyPlans.length }} 组考察条件 = {{ parsedBatches.length * studyPlans.length }} 张研究表</strong>
              </p>
            </fieldset>

            <div v-for="(card, cIdx) in studyPlans" :key="card.key" class="wide study-plan-card">
              <div class="study-plan-card-head">
                <strong>表 {{ cIdx + 1 }}：{{ card.study === 'long_term' ? '长期稳定性' : card.study === 'accelerated' ? '加速稳定性' : '强力破坏' }}</strong>
                <div style="display: flex; gap: 8px; align-items: center;">
                  <select v-model="card.study" aria-label="研究表类型" style="padding: 3px 8px;">
                    <option value="long_term">长期稳定性</option>
                    <option value="accelerated">加速稳定性</option>
                    <option value="stress">强力破坏</option>
                  </select>
                  <NButton v-if="studyPlans.length > 1" size="tiny" tertiary type="error" @click="removeStudyPlanCard(cIdx)">移除此表</NButton>
                </div>
              </div>
              <div class="header-choices" style="margin: 6px 0;">
                <button v-for="tVal in temperatureOptions" :key="tVal" type="button" :aria-pressed="card.condition.includes(tVal)" @click="setCardTemp(card, tVal)">{{ tVal }}</button>
                <label v-for="cVal in conditionOptions" :key="cVal">
                  <input type="checkbox" :checked="card.condition.includes(cVal)" @change="toggleCardCond(card, cVal)"> {{ cVal }}
                </label>
              </div>
              <div class="fields" style="margin-top: 6px;">
                <label>考察条件（必填） <input v-model="card.condition" placeholder="如：-80℃±10℃ 或 5℃±3℃" /></label>
                <label>放置方向
                  <select v-model="card.orientation">
                    <option value="">方向未注明</option>
                    <option value="正置">正置</option>
                    <option value="倒置">倒置</option>
                    <option value="平放">平放</option>
                  </select>
                </label>
                <label>考察时间点 <input v-model="card.pointsText" placeholder="0M, 3M, 6M, 12M" /></label>
                <label>表名称（可选） <input v-model="card.name" placeholder="留空自动按批号+类型+条件命名" /></label>
                <label class="wide">表头备注（清晰说明 0M 引用、放样/分装或特殊条件）
                  <input v-model="card.header_remark" maxlength="1000" placeholder="如：长期稳定性考察，0M引用放行检测数据" />
                </label>
              </div>
            </div>
          </template>

          <template v-else>
            <fieldset class="header-options wide">
              <legend>稳定性类型</legend>
              <label v-for="[value, label] in [['long_term', '长期'], ['accelerated', '加速'], ['stress', '强力破坏']]" :key="value">
                <input type="radio" name="study" :value="value" v-model="formValues.study" required>{{ label }}
              </label>
            </fieldset>
            <fieldset class="header-options wide">
              <legend>考察条件</legend>
              <div class="header-choices">
                <button v-for="value in temperatureOptions" :key="value" type="button"
                  :aria-pressed="conditionParts.includes(value)" @click="chooseTemperature(value)">{{ value }}</button>
                <label v-for="value in conditionOptions" :key="value">
                  <input type="checkbox" :checked="conditionParts.includes(value)" @change="toggleCondition(value)">{{ value }}
                </label>
              </div>
              <label class="header-custom">条件 <input name="condition" v-model="conditionValue" required placeholder="可直接修改或填写其他条件"></label>
              <div class="header-choices" role="group" aria-label="放置方向">
                <label v-for="value in ['', '正置', '倒置', '平放']" :key="value">
                  <input type="radio" name="orientation" :value="value" v-model="formValues.orientation">{{ value || '方向未注明' }}
                </label>
              </div>
            </fieldset>
            <label class="wide">表头备注 <input name="header_remark" v-model="formValues.header_remark" maxlength="1000" placeholder="填写表头备注（如 0M 引用放行数据、特殊考察说明等）" /></label>
          </template>

          <fieldset class="header-options wide">
            <legend>稳定性开展地点</legend>
            <div class="header-choices">
              <button v-for="value in locationOptions" :key="value" type="button"
                :aria-pressed="locationValue === value" @click="locationValue = value">{{ value }}</button>
            </div>
            <label class="header-custom">地点 <input name="location" v-model="locationValue" maxlength="500" placeholder="可直接填写其他地点"></label>
          </fieldset>
        <div v-if="seedSlot" class="wide">
          <WorksheetHeaderSources v-if="metadataPreview" :preview="metadataPreview" />
          <label class="review"><input name="confirm_header_metadata" type="checkbox" v-model="metadataConfirmed">
            已核对研究表头，将当前填写值保存到研究表。
          </label>

        </div>
        <div class="wide form-section-banner"><span>③</span> 应检项目、可接受标准与时间点矩阵</div>
        <div class="wide template-table">
          <p class="template-legend"><span>固定表头</span><span>可选或可改</span><span>填写区</span></p>
          <div class="template-options">
            <NSelect v-model:value="selected" multiple filterable aria-label="应检项目" placeholder="添加检验项目"
              :options="itemOptions" />
            <NButton v-if="(configuration?.config.items ?? []).some(item => !selected.includes(item.id))"
              type="primary"
              @click="selected = [...new Set([...selected, ...(configuration?.config.items ?? []).map(item => item.id)])]">
              一键添加项目全部字典检项 ({{ (configuration?.config.items ?? []).length }}项)
            </NButton>
            <NButton v-if="candidates.some(item => !selected.includes(item.id))"
              @click="selected = [...new Set([...selected, ...candidates.map(item => item.id)])]">添加候选检项</NButton>
            <NButton @click="standardTarget = undefined; showSpecifications = !showSpecifications">引用质量标准</NButton>
            <NButton @click="insertItem()">插入检项行</NButton>
            <NButton @click="insertPurityGroup('nr')">加入 NR CE-SDS 两行</NButton>
            <NButton @click="insertPurityGroup('sec')">加入 SEC-HPLC 三行</NButton>
            <NButton v-if="removedItem" @click="undoRemoveItem">撤销移除</NButton>
            <NButton @click="addNextPoint">添加时间点</NButton>
          </div>
          <!-- Multi-study tab switcher for independent per-study timepoint checkmarks -->
          <div v-if="isMultiCreateMode && studyPlans.length > 1" class="origin-pills" style="margin-bottom: 10px;">
            <span style="font-size: 13px; font-weight: 600; color: var(--text-secondary); align-self: center;">配置各表时间点应检矩阵：</span>
            <button
              v-for="(card, idx) in studyPlans"
              :key="card.key"
              type="button"
              class="origin-pill"
              :class="{ active: activeStudyPlanIdx === idx }"
              @click="activeStudyPlanIdx = idx"
            >
              表 {{ idx + 1 }} · {{ card.study === 'long_term' ? '长期' : card.study === 'accelerated' ? '加速' : '强力破坏' }}（{{ card.condition || '未填条件' }}）
            </button>
          </div>
          <p v-if="seed?.standard_candidate_count && !seed.items.length">
            此标准已识别 {{ seed.standard_candidate_count }} 条候选条款，当前项目没有已确认的关联检项。请在下方对照原文选择本表条款，或返回质量标准页登记项目检项。
          </p>
          <p v-if="showSpecifications && standardTarget">将条款关联到：{{ itemOptions.find(item => item.value === standardTarget)?.label }}</p>
          <SpecificationPicker :link-only="Boolean(standardTarget)" v-if="showSpecifications" :initial="String(route.query.specification || '')"
            :project="project" :material="material" :purpose="formValues.purpose" @add="addStandardItems" @close="showSpecifications = false" />
          <div v-if="editingItem" class="item-editor">
            <label>检项名称 <input v-model="editingItem.label"></label>
            <label>检测方法 <input v-model="editingItem.method"></label>
            <label>单位 <input v-model="editingItem.unit"></label>
            <label>结果类型 <select v-model="editingItem.result_type"><option value="numeric">数值</option><option value="qualitative">文字</option></select></label>
            <div v-for="(link, index) in editingItem.specification_links" :key="standardKey(link)" class="wide">引用标准：{{ standardTexts[standardKey(link)] }} <NButton text @click="editingItem.specification_links?.splice(index, 1)">移除引用</NButton></div>
            <label class="wide">可接受标准 <textarea v-model="editingItem.criteria_text" rows="2" maxlength="4000" placeholder="填写本结果行的适用标准，多条可分行"></textarea></label>
            <div class="wide entry-actions">
              <NButton type="primary" :disabled="!editingItem.label.trim() || !editingItem.method.trim()" @click="applyItem">应用到表格</NButton>
              <NButton @click="editingItem = undefined">取消</NButton>
            </div>
          </div>
          <!-- SME #1: Candidate quick-add chips stay neatly in this collapsible bar and NEVER pollute the matrix table with incomplete '肽图' rows! -->
          <details v-if="unmatchedCandidateNames.length" class="template-candidates">
            <summary>{{ material === 'DS' ? '原液' : material === 'DP' ? '制剂' : '通用' }}常用检项快捷添加（{{ unmatchedCandidateNames.length }} 项未加入）</summary>
            <div class="header-choices" style="margin-top: 8px;">
              <button
                v-for="name in unmatchedCandidateNames"
                :key="'chip-' + name"
                type="button"
                @click="insertItem(name, name === '肽图' ? 'RP-UPLC法' : '')"
              >+ {{ name }}</button>
            </div>
          </details>
          <div class="matrix"><table>
            <thead><tr><th rowspan="2">检验项目</th><th rowspan="2">可接受标准</th>
              <th :colspan="Math.max(1, templatePoints.length)">考察时间</th></tr>
              <tr><th v-for="(label, index) in templatePoints" :key="index" class="template-option">
                <input :aria-label="'时间点 ' + (index + 1)" :value="label"
                  @change="editPoint(index, ($event.target as HTMLInputElement).value.trim().toUpperCase())">
                <NButton text :aria-label="'移除时间点 ' + label" @click="editPoint(index, '')">移除</NButton>
              </th></tr></thead>
            <tbody>
            <tr v-if="!selected.length">
              <th scope="row" class="template-option">尚未添加检验项目</th>
              <td class="template-option">请点击上方「引用质量标准」「一键添加项目全部字典检项」或「插入检项行」</td>
              <td v-for="(_, index) in templatePoints" :key="index"></td>
            </tr>
            <tr v-for="(id, index) in selected" :key="id">
              <th class="template-option">{{ itemOptions.find(item => item.value === id)?.label }}
                <div class="row-actions">
                  <NButton text @click="editItem(id, index)">编辑</NButton>
                  <NButton text @click="insertItem('', '', '', index + 1)">下方插入</NButton>
                  <NButton text :aria-label="'移除检项 ' + id" @click="removeItem(id, index)">移除</NButton>
                </div></th>
              <td class="template-option">
                <div class="criterion-text">{{ criteriaFor(id).criteria_text }}</div>
                <p v-for="link in criteriaFor(id).specification_links" :key="standardKey(link)" class="criterion-text">{{ standardTexts[standardKey(link)] }} <a :href="'/api/v1/specifications/' + link.specification_id + '/file'">标准原件</a></p>
                <template v-if="editingCriteria?.id === id">
                  <label>可接受标准 <textarea v-model="editingCriteria.value.criteria_text" rows="2" maxlength="4000"></textarea></label>
                  <div v-for="(link, linkIndex) in editingCriteria.value.specification_links" :key="standardKey(link)">
                    {{ standardTexts[standardKey(link)] }}
                    <NButton text @click="editingCriteria.value.specification_links.splice(linkIndex, 1)">移除引用</NButton>
                  </div>
                  <NButton @click="applyCriteria">应用标准</NButton>
                  <NButton @click="editingCriteria = undefined">取消</NButton>
                </template>
                <NButton v-else text @click="editCriteria(id)">编辑标准</NButton>
                <NButton text @click="standardTarget = id; showSpecifications = true">关联标准条款</NButton>
              </td>
              <td v-for="(label, index) in templatePoints" :key="index">
                <label class="required-cell"><input type="checkbox" :checked="!activeExcluded[label]?.includes(id)"
                  @change="toggleRequired(label, id, ($event.target as HTMLInputElement).checked)">
                  {{ activeExcluded[label]?.includes(id) ? '不要求' : '应检' }}</label>
              </td>
            </tr></tbody>
          </table></div>
        </div>
        <div class="wide form-section-banner"><span>④</span> 补充研究资料与建表确认</div>
        <details class="wide study-details" :open="detailsOpen">
          <summary>研究资料 · 正式建表前补齐</summary>
          <div class="fields">
            <label>时间点 <input name="points" v-model="pointText" placeholder="0M, 3M, 6M"></label>
            <label>工作表名称 <input name="name" v-model="formValues.name" placeholder="默认使用批号"></label>
            <label>样品用途 <select name="purpose" v-model="formValues.purpose"><option value="unknown">未注明</option><option value="routine">常规样品</option><option value="reference">参考品</option></select></label>
            <label>报告体系 <input name="reporting_basis" v-model="formValues.reporting_basis"></label>
            <label class="wide">计划依据 <input name="basis" v-model="formValues.basis" :required="requiresHeaderBasis"></label>
          </div>
        </details>
        <label v-if="matrix" class="wide review"><input name="reviewed" type="checkbox" required>已核对原件、研究条件和各时间点的应检项目。</label>
        <label v-if="seed?.source_timepoints?.length" class="wide review"><input name="reviewed_history" type="checkbox" required>已对照原件或方案核对各时间点的应检范围。</label>
        <label v-if="copied?.has_standards" class="wide review"><input name="copy_standards" type="checkbox">已核对标准仍适用，沿用来源表标准</label>
        <div class="wide entry-actions">
          <NButton attr-type="submit" type="primary" :loading="busy">
            {{ isMultiCreateMode && parsedBatches.length * studyPlans.length > 1 ? `批量创建 ${parsedBatches.length * studyPlans.length} 张研究表` : '创建研究表' }}
          </NButton>
          <NButton :disabled="busy || !setupReady" @click="saveDraft">保存草稿</NButton>
        </div>
        <div v-if="batchCreatedSheets.length" class="wide" style="margin-top: 12px;">
          <NAlert type="success" :title="`已成功批量创建 ${batchCreatedSheets.length} 张稳定性研究表`">
            <ul style="margin: 6px 0 10px; padding-left: 18px;">
              <li v-for="s in batchCreatedSheets" :key="s.id">
                <RouterLink :to="'/worksheets/' + encodeURIComponent(s.id)">{{ s.name }}</RouterLink>
                （{{ s.batch }} · {{ s.study }} · {{ s.condition }}）
              </li>
            </ul>
            <NButton
              type="primary"
              size="small"
              @click="router.push({ path: '/deliveries', query: { project, format: 'protocol', worksheets: batchCreatedSheets.map(s => s.id).join(',') } })"
            >
              直接用这些研究表生成受控稳定性方案 Word →
            </NButton>
          </NAlert>
        </div>
        <p v-if="draftLink" role="status" class="wide">待补全计划已保存。<a :href="draftLink">重新打开已保存版本</a></p>
        <div v-if="draftLink" class="wide">
          <ActionNextStepBanner
            title="研究计划草稿已保存至项目待补全列表"
            summary="草稿已自动同步至首页「待办与续做队列」和项目台账，随时可一键续做建表。"
            :steps="[
              { label: '1. 查看该项目台账', primary: true, to: '/projects/' + encodeURIComponent(project) },
              { label: '2. 返回工作台待办队列', to: '/' },
              { label: '3. 继续留在本页补全', onClick: () => { draftLink = ''; } },
            ]"
          />
        </div>
      </form>
    </section>
    <section class="panel entry-panel" >
      <details>
        <summary>添加项目检项</summary>
        <form class="fields" @submit.prevent="addItems">
          <label class="wide">粘贴检项、方法、单位、结果类型
            <textarea name="items" required rows="4" placeholder="从 Excel 复制，每行一个检项，单位和结果类型可省略"></textarea>
          </label>
          <NButton attr-type="submit" :loading="busy">添加检项</NButton>
        </form>
      </details>
    </section>
  </template>
</template>

<style scoped>
.create-guide-panel { margin-top: 0; margin-bottom: 18px; }
.create-guide-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; margin-bottom: 14px; }
.create-guide-head h2 { margin: 0 0 4px; font-size: 17px; }
.guide-sub { margin: 0; font-size: 13.5px; color: var(--text-secondary); }
.worksheet-kind-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-bottom: 14px; }
.wk-card { padding: 12px 14px; border-radius: var(--radius-md); border: 1.5px solid var(--border); background: var(--bg-subtle); display: grid; gap: 5px; }
.wk-card.is-active { background: var(--brand-soft); border-color: var(--brand); }
.wk-card.is-planned { opacity: 0.72; }
.wk-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: 14.5px; color: var(--text-primary); }
.wk-card.is-active .wk-top strong { color: var(--brand); }
.wk-card small { font-size: 12.5px; color: var(--text-secondary); line-height: 1.45; }
.origin-switcher { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; padding-top: 12px; border-top: 1px solid var(--border); }
.origin-label { font-size: 13.5px; font-weight: 600; color: var(--text-secondary); }
.origin-pills { display: flex; flex-wrap: wrap; gap: 8px; }
.origin-pill { padding: 6px 14px; border-radius: 999px; border: 1px solid var(--border-strong); background: var(--bg-surface); color: var(--text-secondary); font: inherit; font-size: 13.5px; font-weight: 500; cursor: pointer; transition: all 0.15s ease; }
.origin-pill:hover { border-color: var(--brand); color: var(--brand); }
.origin-pill.active { background: var(--brand); border-color: var(--brand); color: #ffffff; font-weight: 600; }
.origin-picker-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; margin-top: 12px; padding: 12px 14px; border-radius: var(--radius-md); background: var(--bg-subtle); border: 1px solid var(--border); }
.origin-extra-link { font-size: 13.5px; font-weight: 600; color: var(--brand); margin-left: auto; }
.form-section-banner { display: flex; align-items: center; gap: 8px; padding: 8px 12px; margin-top: 8px; border-radius: var(--radius-sm); background: var(--bg-subtle); border-left: 3px solid var(--brand); font-size: 14.5px; font-weight: 600; color: var(--text-primary); }
.form-section-banner span { color: var(--brand); font-weight: 700; }

details { margin-top: 16px; }
summary { cursor: pointer; }
.fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px 16px; align-items: end; margin-top: 12px; }
label { display: grid; gap: 5px; font-size: 13px; font-weight: 600; color: var(--text-secondary); }
.point-scope { display: grid; gap: 6px; }
.matrix-mapping { width: 220px; }
.review { display: flex; align-items: center; }
.wide { grid-column: 1 / -1; }

.template-header-value { display: grid; gap: 5px; background: var(--bg-subtle); border: 1px solid var(--border); padding: 10px 12px; border-radius: var(--radius-md); }
.template-header-value span { background: var(--brand-soft); color: var(--text-primary); padding: 6px 10px; border-radius: var(--radius-sm); font-weight: 500; }
.ip281-template > label { padding: 8px 10px; background: var(--bg-subtle); border: 1px solid var(--border); border-radius: var(--radius-sm); color: var(--text-primary); }
.ip281-template > label select, .template-option { background: var(--brand-soft); }
.template-table { min-width: 0; }
.item-editor { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 10px; padding: 14px; margin-bottom: 12px; background: var(--bg-subtle); border: 1px solid var(--border); border-radius: var(--radius-md); }
.row-actions { display: flex; flex-wrap: wrap; gap: 6px 10px; }
.criterion-text { white-space: pre-wrap; }
.header-options { min-width: 0; margin: 0; padding: 10px 14px 12px; border: 1px solid var(--brand-border); border-radius: var(--radius-md); background: var(--brand-soft); }
.study-plan-card { padding: 12px 14px; border: 1px solid var(--border-strong); border-radius: var(--radius-md); background: var(--bg-surface); }
.study-plan-card-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 6px; padding-bottom: 6px; border-bottom: 1px dashed var(--border); }
.header-options legend { padding: 2px 10px; border-radius: var(--radius-sm); background: var(--bg-surface); border: 1px solid var(--brand-border); color: var(--brand); font-weight: 600; font-size: 12.5px; }
.header-options > label { display: inline-flex; align-items: center; margin-right: 16px; }
.header-choices { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 10px; }
.header-choices label { display: inline-flex; align-items: center; }
.header-options input:is([type=checkbox], [type=radio]) { width: auto; min-height: auto; accent-color: var(--brand); }
.header-choices button { font: inherit; font-size: 13px; color: var(--text-primary); background: var(--bg-surface); border: 1px solid var(--border-strong); border-radius: var(--radius-sm); padding: 5px 10px; cursor: pointer; transition: all 0.15s ease; }
.header-choices button:hover { border-color: var(--brand); color: var(--brand); }
.header-choices button[aria-pressed=true] { background: var(--brand); color: #ffffff; border-color: var(--brand); }
.header-options .header-custom { display: grid; grid-template-columns: auto minmax(0, 1fr); align-items: center; gap: 8px; margin: 8px 0; max-width: 680px; }
.template-legend { display: flex; gap: 8px; margin: 6px 0 12px; font-size: 12.5px; }
.template-legend span { padding: 3px 10px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--bg-surface); color: var(--text-secondary); }
.template-legend span:first-child { background: var(--bg-subtle); font-weight: 600; }
.template-legend span:nth-child(2) { background: var(--brand-soft); border-color: var(--brand-border); color: var(--brand); }
.study-details { margin-top: 0; }
.study-details > .fields { margin-top: 10px; }
.study-details > summary { padding: 8px 0; }

.template-item-settings { padding: 12px 18px; margin-top: 14px; }
.template-item-settings details { margin: 0; }
.ip281-template { gap: 10px; grid-template-columns: repeat(4, minmax(0, 1fr)); }
.template-candidates { margin: 6px 0 14px; }
.template-options { display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 12px; }
.template-options .n-select { width: 390px; }
.template-table thead th { background: var(--bg-subtle); color: var(--text-secondary); }
.template-table th.template-option, .template-table .template-option { background: var(--brand-soft); }
.template-table td { background-color: var(--bg-surface); }
.template-table td.template-option { background-color: var(--brand-soft); }
.required-cell { display: flex; align-items: center; font-weight: normal; }
</style>

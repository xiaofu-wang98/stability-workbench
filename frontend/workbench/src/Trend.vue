<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue';
import { NAlert, NButton, NCheckbox, NInputNumber, NRadioButton, NRadioGroup, NSelect, NTag } from 'naive-ui';
import { Chart } from 'chart.js/auto';
import { api } from './api';

const props = defineProps<{ project: string; batch?: string; study?: string }>();
type AxisMode = 'overview' | 'detail' | 'manual';
type Group = {
  id: string;
  label: string;
  batches: string[];
  numeric_batches?: string[];
  unit?: string;
  numeric_count?: number;
  exact_numeric_count?: number;
  key: {
    sample_type?: string;
    method: string;
    condition: string;
    study: string;
    study_id: string;
    presentation: string;
    reporting_basis: string;
  };
  time_unit: string;
};
type Limits = { lower: number | null; upper: number | null; unit: string };
type AxisState = { mode: AxisMode; min: number; max: number; family?: string; note?: string };
type TrendData = {
  axis: AxisState;
  series: { batch: string; values: { x: number; value: string | null; raw?: string; slot_id: string | null }[] }[];
  times?: number[];
  omitted: unknown[];
  batches: string[];
  standard_limits?: Limits | null;
};

const STUDY_LABELS: Record<string, string> = {
  long_term: '长期',
  accelerated: '加速',
  stress: '强力破坏',
  release: '放行',
};
const SAMPLE_TYPE_LABELS: Record<string, string> = {
  DS: 'DS 原液',
  DP: 'DP 制剂',
  placebo: '安慰剂',
};
const PALETTE = [
  '#1d4ed8', // deep blue
  '#dc2626', // crimson
  '#059669', // emerald
  '#d97706', // amber
  '#7c3aed', // violet
  '#0891b2', // cyan
  '#be185d', // magenta
  '#4f46e5', // indigo
];
const POINT_STYLES: ('circle' | 'rect' | 'triangle' | 'rectRot')[] = ['circle', 'rect', 'triangle', 'rectRot'];

const groups = ref<Group[]>([]);
const selectedSampleType = ref<string | null>(null);
const selectedStudy = ref<string | null>(props.study || null);
const selectedCondition = ref<string | null>(null);
const filterBatches = ref<string[]>(props.batch ? [props.batch] : []);
const showQualitative = ref(false);

const selected = ref<string | null>(null);
const batches = ref<string[]>([]);
// Default to 'detail' so multi-batch curves in a tight range (e.g. 94.8%~98.9%) separate clearly instead of overlapping into one flat line
const axisMode = ref<AxisMode>('detail');
const axisMinInput = ref<number | null>(null);
const axisMaxInput = ref<number | null>(null);
const appliedManual = ref<{ min: number | null; max: number | null; nonce: number }>({ min: null, max: null, nonce: 0 });
const currentAxis = ref<AxisState | null>(null);
const lastTrendData = ref<TrendData | null>(null);
const plottedSlots = ref<string[]>([]);
const error = ref('');
const loading = ref(false);
const omitted = ref<number>();
const exporting = ref(false);
const imageUrl = ref('');
const ready = ref(false);
const standard = ref<Limits | null>(null);
const canvas = ref<HTMLCanvasElement>();
let revision = 0;
let chart: Chart | undefined;
let staleReloaded = false;

function plottableBatches(g: Group): string[] {
  if (!showQualitative.value && g.numeric_batches && g.numeric_batches.length) {
    return g.numeric_batches;
  }
  return g.batches;
}

function isPlaceholder(v?: string): boolean {
  const s = (v || '').trim();
  return !s || s.startsWith('原文未注明') || s === '未注明' || s === 'not_reported';
}

function cleanCond(v?: string): string {
  const s = (v || '').trim();
  return isPlaceholder(s) ? '默认条件' : s;
}

/** Produce a concise, human-friendly test item display name without noisy placeholders or repeated method names. */
function shortItemLabel(g: Group): string {
  const raw = (g.label || '').trim();
  const method = (g.key.method || '').trim();
  const parts = raw.split(/\s*·\s*/).map(p => p.trim()).filter(Boolean);
  const cleaned: string[] = [];
  for (const p of parts) {
    if (isPlaceholder(p)) continue;
    // Compress verbose subvisible particle specs into compact labels
    const particle10 = p.match(/(?:含|≥|>=)\s*10\s*[uμ]?m/i);
    const particle25 = p.match(/(?:含|≥|>=)\s*25\s*[uμ]?m/i);
    if (particle10 && p.length > 12) {
      cleaned.push('≥10μm');
      continue;
    }
    if (particle25 && p.length > 12) {
      cleaned.push('≥25μm');
      continue;
    }
    // Skip redundant method segment if already represented or very similar
    if (method && p.toLowerCase() === method.toLowerCase() && cleaned.length > 0) {
      continue;
    }
    if (!cleaned.some(c => c.toLowerCase() === p.toLowerCase())) {
      cleaned.push(p);
    }
  }
  let name = cleaned.join(' · ') || raw || '未命名检项';
  // Tidy common long Chinese assay prefixes while keeping unmistakable meaning
  name = name
    .replace(/^体积排阻色谱\s*·\s*/i, 'SEC ')
    .replace(/^非还原性毛细管凝胶电泳\s*·\s*/i, 'nrCE-SDS ')
    .replace(/^还原型毛细管凝胶电泳\s*·\s*/i, 'rCE-SDS ')
    .replace(/^还原性毛细管凝胶电泳\s*·\s*/i, 'rCE-SDS ')
    .replace(/^成像毛细管等电聚焦(?:电泳)?\s*·\s*/i, 'icIEF ')
    .replace(/^聚山梨酯80[（(]Ⅱ[）)]含量$/i, '聚山梨酯80')
    .replace(/^PH$/i, 'pH');
  if (name.length > 28) name = name.slice(0, 27) + '…';
  return name;
}

function shortContextTag(g: Group): string {
  const parts = [
    g.key.sample_type ? g.key.sample_type : '',
    STUDY_LABELS[g.key.study] || g.key.study,
    cleanCond(g.key.condition),
  ].filter(Boolean);
  return parts.join(' · ');
}

function shortOptionLabel(g: Group): string {
  const name = shortItemLabel(g);
  const ctx = shortContextTag(g);
  const unitPart = g.unit ? ` (${g.unit})` : '';
  return `${name}${unitPart}  [${ctx} · ${plottableBatches(g).length}批]`;
}

// Base pool: numeric-only unless user toggles qualitative
const baseGroups = computed(() => {
  return groups.value.filter(g => {
    if (!showQualitative.value) {
      const cnt = g.exact_numeric_count ?? g.numeric_count ?? 1;
      if (cnt <= 0) return false;
    }
    return true;
  });
});

// Filter options derived cleanly from available data
const sampleTypeOptions = computed(() => {
  const types = [...new Set(baseGroups.value.map(g => g.key.sample_type || '').filter(Boolean))].sort();
  return types.map(t => ({ value: t, label: SAMPLE_TYPE_LABELS[t] || t }));
});

const studyOptions = computed(() => {
  const list = baseGroups.value.filter(g => !selectedSampleType.value || g.key.sample_type === selectedSampleType.value);
  const order: Record<string, number> = { long_term: 0, accelerated: 1, stress: 2, release: 3 };
  const studies = [...new Set(list.map(g => g.key.study).filter(Boolean))].sort((a, b) => (order[a] ?? 9) - (order[b] ?? 9));
  return studies.map(s => ({ value: s, label: STUDY_LABELS[s] || s }));
});

const conditionOptions = computed(() => {
  const list = baseGroups.value.filter(g =>
    (!selectedSampleType.value || g.key.sample_type === selectedSampleType.value)
    && (!selectedStudy.value || g.key.study === selectedStudy.value),
  );
  const conds = [...new Set(list.map(g => cleanCond(g.key.condition)))].sort();
  return conds.map(c => ({ value: c, label: c }));
});

// All available samples (batches) under current sampleType/study/condition scope
const allSelectableBatches = computed(() => {
  const map = new Map<string, { batch: string; sampleType: string; studies: Set<string> }>();
  for (const g of baseGroups.value) {
    if (selectedSampleType.value && g.key.sample_type !== selectedSampleType.value) continue;
    if (selectedStudy.value && g.key.study !== selectedStudy.value) continue;
    if (selectedCondition.value && cleanCond(g.key.condition) !== selectedCondition.value) continue;
    for (const b of g.batches) {
      const entry = map.get(b) || { batch: b, sampleType: g.key.sample_type || '', studies: new Set<string>() };
      entry.studies.add(STUDY_LABELS[g.key.study] || g.key.study);
      map.set(b, entry);
    }
  }
  return [...map.values()].sort((a, b) => a.batch.localeCompare(b.batch));
});

// Filtered test-item groups sorted so multi-batch comparable items appear first!
const filteredGroups = computed(() => {
  const list = baseGroups.value.filter(g => {
    if (selectedSampleType.value && g.key.sample_type !== selectedSampleType.value) return false;
    if (selectedStudy.value && g.key.study !== selectedStudy.value) return false;
    if (selectedCondition.value && cleanCond(g.key.condition) !== selectedCondition.value) return false;
    if (filterBatches.value.length && !plottableBatches(g).some(b => filterBatches.value.includes(b))) return false;
    return true;
  });
  return [...list].sort((a, b) => {
    const diff = plottableBatches(b).length - plottableBatches(a).length;
    if (diff !== 0) return diff;
    return shortItemLabel(a).localeCompare(shortItemLabel(b), 'zh-CN');
  });
});

const activeGroup = computed(() => groups.value.find(group => group.id === selected.value));

function clearChart() {
  chart?.destroy();
  chart = undefined;
  omitted.value = undefined;
  lastTrendData.value = null;
  imageUrl.value = '';
  ready.value = false;
  standard.value = null;
  plottedSlots.value = [];
}

onBeforeUnmount(clearChart);

function selectGroup(id: string | null) {
  selected.value = id;
  staleReloaded = false;
  const g = groups.value.find(item => item.id === id);
  if (g) {
    const pool = plottableBatches(g);
    if (filterBatches.value.length) {
      const matched = pool.filter(b => filterBatches.value.includes(b));
      batches.value = matched.length ? matched : [...pool];
    } else {
      batches.value = [...pool];
    }
  } else {
    batches.value = [];
  }
  if (axisMode.value === 'manual') axisMode.value = 'detail';
  axisMinInput.value = null;
  axisMaxInput.value = null;
  currentAxis.value = null;
}

// Auto-select the first available multi-batch numeric group whenever filters change and current selection drops out
watch(filteredGroups, (list) => {
  if (!list.length) {
    selected.value = null;
    batches.value = [];
    return;
  }
  if (!selected.value || !list.some(g => g.id === selected.value)) {
    selectGroup(list[0].id);
  }
});

// Sync top-level sample/batch filter into the active chart's batch lines automatically
watch(filterBatches, (picked) => {
  const g = activeGroup.value;
  if (!g) return;
  const pool = plottableBatches(g);
  if (!picked.length) {
    batches.value = [...pool];
  } else {
    const matched = pool.filter(b => picked.includes(b));
    if (matched.length) batches.value = matched;
  }
}, { deep: true });

// Clear stale condition/study filters if sample type changes
watch(selectedSampleType, () => {
  if (selectedStudy.value && !studyOptions.value.some(o => o.value === selectedStudy.value)) {
    selectedStudy.value = null;
  }
  if (selectedCondition.value && !conditionOptions.value.some(o => o.value === selectedCondition.value)) {
    selectedCondition.value = null;
  }
});

async function loadDisplayGroups(
  project: string,
  batch?: string,
  study?: string,
  signal?: AbortSignal,
  preferMatch?: { label: string; condition: string; study: string } | null,
) {
  const query = new URLSearchParams();
  if (batch) query.set('batch', batch);
  if (study) query.set('study', study);
  const data = await api<{ base_revision: number; analysis_groups: Group[] }>(
    '/projects/' + encodeURIComponent(project) + '/result-display?' + query,
    signal ? { signal } : undefined,
  );
  revision = data.base_revision;
  groups.value = data.analysis_groups;
  await nextTick();
  if (preferMatch) {
    const matched = groups.value.find(
      g => g.label === preferMatch.label && g.key.study === preferMatch.study && cleanCond(g.key.condition) === cleanCond(preferMatch.condition),
    );
    if (matched) {
      selectGroup(matched.id);
      return;
    }
  }
  if ((!selected.value || !filteredGroups.value.some(g => g.id === selected.value)) && filteredGroups.value.length) {
    selectGroup(filteredGroups.value[0].id);
  }
}

watch([() => props.project, () => props.batch, () => props.study], async ([project, batch, study], _, cleanup) => {
  const controller = new AbortController();
  cleanup(() => controller.abort());
  selected.value = null;
  batches.value = [];
  groups.value = [];
  selectedSampleType.value = null;
  selectedStudy.value = study || null;
  selectedCondition.value = null;
  filterBatches.value = batch ? [batch] : [];
  axisMode.value = 'detail';
  axisMinInput.value = null;
  axisMaxInput.value = null;
  currentAxis.value = null;
  error.value = '';
  loading.value = true;
  try {
    await loadDisplayGroups(project, batch, study, controller.signal);
  } catch (e) {
    if (!controller.signal.aborted) error.value = (e as Error).message;
  } finally {
    if (!controller.signal.aborted) loading.value = false;
  }
}, { immediate: true });

function handleAxisModeChange(mode: AxisMode) {
  axisMode.value = mode;
  imageUrl.value = '';
  if (mode === 'manual') {
    if (axisMinInput.value === null && currentAxis.value) axisMinInput.value = currentAxis.value.min;
    if (axisMaxInput.value === null && currentAxis.value) axisMaxInput.value = currentAxis.value.max;
    if (axisMinInput.value !== null && axisMaxInput.value !== null) {
      appliedManual.value = { min: axisMinInput.value, max: axisMaxInput.value, nonce: appliedManual.value.nonce + 1 };
    }
  }
}

function applyManualAxis() {
  if (axisMinInput.value === null || axisMaxInput.value === null) {
    error.value = '请同时填写 Y 轴下限与上限。';
    return;
  }
  if (axisMinInput.value >= axisMaxInput.value) {
    error.value = 'Y 轴下限必须小于上限。';
    return;
  }
  error.value = '';
  imageUrl.value = '';
  appliedManual.value = { min: axisMinInput.value, max: axisMaxInput.value, nonce: appliedManual.value.nonce + 1 };
}

function selectAllBatchesInGroup() {
  if (activeGroup.value) batches.value = [...plottableBatches(activeGroup.value)];
}

watch(
  [selected, batches, axisMode, () => appliedManual.value.nonce],
  async ([id, selection, mode], _, cleanup) => {
    const controller = new AbortController();
    cleanup(() => controller.abort());
    clearChart();
    error.value = '';
    const group = activeGroup.value;
    if (!group || group.id !== id || !selection.length) return;
    if (mode === 'manual' && (appliedManual.value.min === null || appliedManual.value.max === null)) return;
    const query = new URLSearchParams({
      group_id: group.id,
      base_revision: String(revision),
      axis_mode: mode,
    });
    if (mode === 'manual' && appliedManual.value.min !== null && appliedManual.value.max !== null) {
      query.set('axis_min', String(appliedManual.value.min));
      query.set('axis_max', String(appliedManual.value.max));
    }
    if (props.batch) query.set('batch', props.batch);
    if (props.study) query.set('study', props.study);
    selection.forEach(batch => query.append('batches', batch));
    try {
      const data = await api<TrendData>(
        '/projects/' + encodeURIComponent(props.project) + '/result-trend?' + query,
        { signal: controller.signal },
      );
      if (controller.signal.aborted) return;
      staleReloaded = false;
      omitted.value = data.omitted.length;
      currentAxis.value = data.axis;
      lastTrendData.value = data;
      await nextTick();
      if (!canvas.value || controller.signal.aborted) return;
      const release = group.time_unit === 'release';
      const limits = data.standard_limits;
      standard.value = limits ?? null;
      const unitStr = group.unit || limits?.unit || '';
      const xTitle = release ? '批次' : group.time_unit === 'D' ? '考察时间（天）' : '考察时间（月）';
      const yTitle = unitStr ? `${shortItemLabel(group)} (${unitStr})` : shortItemLabel(group);
      const activeSeries = data.series.filter(s => s.values.some(v => v.value !== null));
      const plottedCount = activeSeries.length || data.series.length;
      chart = new Chart(canvas.value, {
        type: release ? 'bar' : 'line',
        data: {
          datasets: data.series.map((series, idx) => {
            const color = PALETTE[idx % PALETTE.length];
            const dashPatterns: number[][] = [[], [6, 3], [2, 2], [8, 3, 2, 3]];
            return {
              label: series.batch,
              data: series.values.map(p => ({ x: p.x, y: p.value === null ? null : Number(p.value) })),
              borderColor: color,
              backgroundColor: release ? color + 'cc' : color,
              borderDash: data.series.length > 1 ? dashPatterns[idx % dashPatterns.length] : [],
              pointBackgroundColor: '#ffffff',
              pointBorderColor: color,
              pointBorderWidth: 2.2,
              pointRadius: 5,
              pointHoverRadius: 7,
              pointStyle: POINT_STYLES[idx % POINT_STYLES.length],
              borderWidth: 2.4,
              tension: 0.1,
              spanGaps: false,
            };
          }),
        },
        plugins: [{
          id: 'worksheet-standard-limits',
          afterDatasetsDraw(instance) {
            if (!limits) return;
            const { ctx, chartArea, scales } = instance;
            ctx.save();
            ctx.strokeStyle = '#dc2626';
            ctx.lineWidth = 1.5;
            ctx.setLineDash([6, 4]);
            ctx.fillStyle = '#b91c1c';
            ctx.font = '11px sans-serif';
            const entries: [string, number | null][] = [
              ['下限', limits.lower],
              ['上限', limits.upper],
            ];
            for (const [lbl, value] of entries) {
              if (value === null) continue;
              const y = scales.y.getPixelForValue(value);
              if (y < chartArea.top - 4 || y > chartArea.bottom + 4) continue;
              ctx.beginPath();
              ctx.moveTo(chartArea.left, y);
              ctx.lineTo(chartArea.right, y);
              ctx.stroke();
              ctx.fillText(`${lbl} ${value}${limits.unit ? ' ' + limits.unit : ''}`, chartArea.right - 92, Math.max(chartArea.top + 12, y - 4));
            }
            ctx.restore();
          },
        }],
        options: {
          responsive: true,
          maintainAspectRatio: false,
          interaction: { mode: 'index', intersect: false },
          plugins: {
            legend: {
              position: 'top',
              labels: { usePointStyle: true, padding: 16, font: { size: 12.5, weight: 'bold' as const } },
            },
            title: {
              display: true,
              text: shortItemLabel(group) + (unitStr ? ` (${unitStr})` : ''),
              font: { size: 15, weight: 'bold' as const },
              color: '#0f172a',
              padding: { top: 4, bottom: 2 },
            },
            subtitle: {
              display: true,
              text: `${shortContextTag(group)}${group.key.method ? ` · ${group.key.method}` : ''} · 共 ${plottedCount} 批实测对比`,
              font: { size: 12 },
              color: '#475569',
              padding: { bottom: 10 },
            },
            tooltip: {
              backgroundColor: 'rgba(15, 23, 42, 0.92)',
              padding: 10,
              callbacks: {
                title: (items) => {
                  const xVal = items[0]?.parsed?.x;
                  if (xVal === undefined || xVal === null) return '';
                  return release ? (data.batches[Number(xVal)] || '') : `${xVal}${group.time_unit}`;
                },
                label: (ctx) => `${ctx.dataset.label}: ${ctx.parsed.y}${unitStr ? ' ' + unitStr : ''}`,
              },
            },
          },
          scales: {
            x: {
              type: 'linear',
              title: { display: true, text: xTitle, color: '#334155', font: { size: 12.5, weight: 'bold' as const } },
              grid: { color: '#f1f5f9' },
              ticks: {
                precision: 0,
                callback: value => (release ? (data.batches[Number(value)] || '') : String(value) + group.time_unit),
              },
            },
            y: {
              min: data.axis.min,
              max: data.axis.max,
              title: { display: true, text: yTitle, color: '#334155', font: { size: 12 } },
              grid: { color: '#e2e8f0' },
            },
          },
        },
      });
      plottedSlots.value = [
        ...new Set(data.series.flatMap(series => series.values.flatMap(point => (point.slot_id ? [point.slot_id] : [])))),
      ];
      ready.value = true;
    } catch (e) {
      if (controller.signal.aborted) return;
      const msg = (e as Error).message || '';
      // Auto-heal stale group IDs or bumped project revisions (e.g. after data update / service restart)
      if (!staleReloaded && (msg.includes('已不在当前范围') || msg.includes('revision') || msg.includes('版本'))) {
        staleReloaded = true;
        try {
          await loadDisplayGroups(props.project, props.batch, props.study, controller.signal, {
            label: group.label,
            condition: group.key.condition,
            study: group.key.study,
          });
          return;
        } catch {
          // Fall through to show error if reload also fails
        }
      }
      error.value = msg;
    }
  },
);

async function exportImage() {
  const group = groups.value.find(item => item.id === selected.value);
  if (!group || !ready.value || !plottedSlots.value.length || exporting.value) return;
  const project = props.project;
  const slots = plottedSlots.value;
  exporting.value = true;
  error.value = '';
  try {
    const payload: Record<string, unknown> = {
      project,
      base_revision: revision,
      slot_ids: slots,
      include_png: true,
      axis_mode: axisMode.value,
    };
    if (axisMode.value === 'manual' && appliedManual.value.min !== null && appliedManual.value.max !== null) {
      payload.axis_min = appliedManual.value.min;
      payload.axis_max = appliedManual.value.max;
    }
    const result = await api<{ image_download_url: string }>('/exports', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (props.project === project && selected.value === group.id && plottedSlots.value === slots) {
      imageUrl.value = result.image_download_url;
    }
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    exporting.value = false;
  }
}
</script>

<template>
  <div class="trend">
    <NAlert v-if="error" type="error" style="margin-bottom: 10px;">{{ error }}</NAlert>

    <!-- Step 1: Clean Sample / Condition Filter Bar -->
    <div class="filter-card">
      <div class="filter-row">
        <label class="filter-item">
          <span>样品类型</span>
          <NSelect
            v-model:value="selectedSampleType"
            clearable
            size="small"
            placeholder="全部（DS/DP）"
            :options="sampleTypeOptions"
          />
        </label>
        <label class="filter-item">
          <span>考察类型</span>
          <NSelect
            v-model:value="selectedStudy"
            clearable
            size="small"
            placeholder="全部类型"
            :options="studyOptions"
          />
        </label>
        <label class="filter-item filter-wide">
          <span>考察条件</span>
          <NSelect
            v-model:value="selectedCondition"
            clearable
            filterable
            size="small"
            placeholder="全部温湿度条件"
            :options="conditionOptions"
          />
        </label>
        <label class="filter-item filter-batches">
          <span>筛选样品 / 批号（可多选对比）</span>
          <NSelect
            v-model:value="filterBatches"
            multiple
            clearable
            filterable
            size="small"
            max-tag-count="responsive"
            placeholder="默认全部批号（支持多选）"
            :options="allSelectableBatches.map(b => ({
              value: b.batch,
              label: `${b.batch}${b.sampleType ? ` · ${b.sampleType}` : ''}`,
            }))"
          />
        </label>
      </div>

      <!-- Step 2: Compact, Easy-to-Read Test Item Selector (Quick Chips + Searchable Dropdown) -->
      <div class="item-picker-section">
        <div class="item-picker-head">
          <span class="picker-title">
            选择检测项（共 {{ filteredGroups.length }} 项{{ filteredGroups.some(g => g.batches.length > 1) ? ' · 多批次项已置顶' : '' }}）
          </span>
          <div class="item-picker-tools">
            <NCheckbox v-model:checked="showQualitative" size="small">显示定性/无数值项</NCheckbox>
            <NSelect
              :value="selected"
              :loading="loading"
              filterable
              size="small"
              style="width: 340px;"
              placeholder="快速搜索检项..."
              @update:value="selectGroup"
              :options="filteredGroups.map(g => ({ value: g.id, label: shortOptionLabel(g) }))"
            />
          </div>
        </div>
        <div v-if="filteredGroups.length" class="item-chips">
          <button
            v-for="g in filteredGroups.slice(0, 36)"
            :key="g.id"
            type="button"
            class="item-chip"
            :class="{ active: selected === g.id, multi: g.batches.length > 1 }"
            :title="shortOptionLabel(g)"
            @click="selectGroup(g.id)"
          >
            <span class="chip-name">{{ shortItemLabel(g) }}</span>
            <span class="chip-ctx">{{ STUDY_LABELS[g.key.study] || g.key.study }} {{ cleanCond(g.key.condition) }}</span>
            <span v-if="plottableBatches(g).length > 1" class="chip-badge">{{ plottableBatches(g).length }}批</span>
          </button>
          <span v-if="filteredGroups.length > 36" class="more-hint">
            其余 {{ filteredGroups.length - 36 }} 项请通过上方搜索框或条件筛选查看
          </span>
        </div>
        <p v-else-if="!loading" class="empty-hint">当前筛选条件下暂无可绘制数值检项，可放宽条件或勾选「显示定性/无数值项」。</p>
      </div>
    </div>

    <!-- Step 3: Active Multi-Batch Chart Card -->
    <div v-if="activeGroup" class="chart-card">
      <div class="chart-toolbar">
        <div class="batch-bar">
          <span class="bar-label">同图对比样品（{{ batches.length }}/{{ plottableBatches(activeGroup).length }} 批）：</span>
          <NSelect
            v-model:value="batches"
            multiple
            filterable
            size="small"
            style="min-width: 280px; flex: 1;"
            placeholder="选择一个或多个批号"
            :options="plottableBatches(activeGroup).map(batch => ({ value: batch, label: batch }))"
          />
          <NButton
            v-if="batches.length < plottableBatches(activeGroup).length"
            size="small"
            secondary
            @click="selectAllBatchesInGroup"
          >全选 {{ plottableBatches(activeGroup).length }} 批</NButton>
          <NTag v-if="plottableBatches(activeGroup).length > 1" type="success" size="small" :bordered="false">
            支持多批次同图对比
          </NTag>
        </div>

        <div v-if="batches.length" class="axis-controls">
          <span class="axis-label">Y 轴刻度：</span>
          <NRadioGroup :value="axisMode" size="small" @update:value="handleAxisModeChange">
            <NRadioButton value="detail">细节放大（推荐）</NRadioButton>
            <NRadioButton value="overview">全局总览</NRadioButton>
            <NRadioButton value="manual">手动</NRadioButton>
          </NRadioGroup>
          <template v-if="axisMode === 'manual'">
            <NInputNumber v-model:value="axisMinInput" size="small" placeholder="下限" class="axis-num" />
            <span class="axis-sep">~</span>
            <NInputNumber v-model:value="axisMaxInput" size="small" placeholder="上限" class="axis-num" />
            <NButton size="small" type="primary" secondary @click="applyManualAxis">应用</NButton>
          </template>
          <span v-if="currentAxis" class="axis-hint">范围 {{ currentAxis.min }} ~ {{ currentAxis.max }}</span>
          <span v-if="standard" class="std-hint">
            标准线：
            <template v-if="standard.lower !== null">下限 {{ standard.lower }}{{ standard.unit }} </template>
            <template v-if="standard.upper !== null">上限 {{ standard.upper }}{{ standard.unit }}</template>
          </span>
          <span v-if="omitted" class="omitted-hint">（未绘制 {{ omitted }} 条非数值/缺失点）</span>
        </div>
      </div>

      <p v-if="!batches.length" class="empty-hint">请至少选择一个样品批号以绘制趋势图。</p>

      <div v-show="omitted !== undefined && batches.length" class="canvas-wrap">
        <canvas ref="canvas" aria-label="多批次结果趋势图" role="img" />
      </div>

      <!-- Compact Multi-Batch Exact Values Table right below chart so overlapping points are 100% transparent -->
      <div v-if="lastTrendData && lastTrendData.series.length" class="series-table-wrap">
        <table class="series-table">
          <thead>
            <tr>
              <th>对比批号</th>
              <th v-for="pt in lastTrendData.series[0].values" :key="pt.x">
                {{ activeGroup.time_unit === 'release' ? (lastTrendData.batches[pt.x] || pt.x) : `${pt.x}${activeGroup.time_unit}` }}
              </th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(s, idx) in lastTrendData.series" :key="s.batch">
              <td class="batch-col">
                <span class="legend-dot" :style="{ backgroundColor: PALETTE[idx % PALETTE.length] }" />
                {{ s.batch }}
              </td>
              <td v-for="pt in s.values" :key="pt.x">
                {{ pt.value !== null ? `${pt.value}${activeGroup.unit || ''}` : (pt.raw || '—') }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="ready" class="trend-action-bar">
        <NButton :loading="exporting" type="primary" size="small" @click="exportImage">生成高清趋势 PNG</NButton>
        <a v-if="imageUrl" :href="imageUrl" class="trend-dl-link">下载趋势 PNG</a>
        <RouterLink class="trend-next-link" :to="{ path: '/deliveries', query: { project: props.project, format: 'quick' } }">前往生成跨批对比 Word →</RouterLink>
        <RouterLink class="trend-next-link" :to="{ path: '/deliveries', query: { project: props.project, batch: batches.length === 1 ? batches[0] : undefined, format: 'stability' } }">前往生成稳定性考察报告 →</RouterLink>
      </div>
    </div>
  </div>
</template>

<style scoped>
.trend {
  margin-top: 12px;
  max-width: 1260px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.filter-card,
.chart-card {
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 12px;
  padding: 14px 16px;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.04);
}
.filter-row {
  display: flex;
  flex-wrap: wrap;
  gap: 10px 12px;
  align-items: flex-end;
}
.filter-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 145px;
  flex: 1 1 155px;
  font-size: 12px;
  font-weight: 600;
  color: #475569;
}
.filter-wide {
  flex: 1.4 1 200px;
}
.filter-batches {
  flex: 2 1 260px;
}
.item-picker-section {
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid #f1f5f9;
}
.item-picker-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 8px;
}
.picker-title {
  font-size: 12.5px;
  font-weight: 700;
  color: #1e293b;
}
.item-picker-tools {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
.item-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  max-height: 156px;
  overflow-y: auto;
  padding: 2px 0;
}
.item-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border-radius: 999px;
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  color: #1e293b;
  font-size: 12.5px;
  cursor: pointer;
  transition: all 0.14s ease;
}
.item-chip:hover {
  border-color: #3b82f6;
  background: #eff6ff;
}
.item-chip.active {
  border-color: #1d4ed8;
  background: #1d4ed8;
  color: #ffffff;
}
.chip-name {
  font-weight: 600;
}
.chip-ctx {
  font-size: 11px;
  opacity: 0.72;
}
.item-chip.active .chip-ctx {
  opacity: 0.9;
}
.chip-badge {
  font-size: 10.5px;
  font-weight: 700;
  padding: 1px 5px;
  border-radius: 999px;
  background: #dcfce7;
  color: #15803d;
}
.item-chip.active .chip-badge {
  background: rgba(255, 255, 255, 0.22);
  color: #ffffff;
}
.more-hint,
.empty-hint {
  font-size: 12.5px;
  color: #64748b;
  margin: 6px 0 0;
}
.chart-toolbar {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-bottom: 12px;
}
.batch-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.bar-label,
.axis-label {
  font-size: 12.5px;
  font-weight: 600;
  color: #334155;
  white-space: nowrap;
}
.axis-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.axis-num {
  width: 96px;
}
.axis-sep {
  color: #64748b;
}
.axis-hint,
.omitted-hint {
  font-size: 12px;
  color: #64748b;
}
.std-hint {
  font-size: 12px;
  font-weight: 600;
  color: #b91c1c;
}
.canvas-wrap {
  position: relative;
  height: 430px;
  width: 100%;
  padding: 6px 4px;
}
.series-table-wrap {
  margin-top: 10px;
  overflow-x: auto;
}
.series-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}
.series-table th,
.series-table td {
  border: 1px solid #e2e8f0;
  padding: 5px 8px;
  text-align: center;
  white-space: nowrap;
}
.series-table th {
  background: #f8fafc;
  color: #334155;
  font-weight: 600;
}
.series-table .batch-col {
  text-align: left;
  font-weight: 600;
  color: #0f172a;
}
.legend-dot {
  display: inline-block;
  width: 9px;
  height: 9px;
  border-radius: 50%;
  margin-right: 6px;
  vertical-align: middle;
}
.trend-action-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px solid #f1f5f9;
}
.trend-dl-link {
  font-weight: 600;
  color: var(--success-fg, #15803d);
}
.trend-next-link {
  font-size: 13px;
  font-weight: 600;
  color: var(--brand, #1d4ed8);
  padding: 4px 10px;
  border-radius: 6px;
  border: 1px solid var(--brand-border, #bfdbfe);
  background: var(--brand-soft, #eff6ff);
}
.trend-next-link:hover {
  text-decoration: none;
  background: var(--brand, #1d4ed8);
  color: #ffffff;
}
</style>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';

import { resolveLocale, t } from '../i18n';
import { buildLineChartModel } from '../utils/chartHelpers';
import { formatNumber } from '../utils/format';

const props = defineProps({
  taskItems: {
    type: Array,
    default: () => [],
  },
  variant: {
    type: String,
    default: 'line',
  },
});

const hoverIndex = ref(null);
const chartRef = ref(null);
const svgBox = ref({ width: 0, height: 0 });
const range = ref('week');
let resizeObserver;

const ranges = [
  { id: 'day', labelKey: 'dashboard.rangeDay' },
  { id: 'week', labelKey: 'dashboard.rangeWeek' },
  { id: 'month', labelKey: 'dashboard.rangeMonth' },
];

const model = computed(() => buildLineChartModel(props.taskItems, resolveLocale(), range.value));
const drawBars = computed(() => props.variant === 'bar' || model.value.range === 'month');
const stretchMonth = computed(() => props.variant !== 'bar' && model.value.range === 'month');
const monthSpan = computed(() => {
  const points = model.value.points;
  if (model.value.range !== 'month' || points.length < 2) {
    return '';
  }
  return `${points[0].label.compact} – ${points.at(-1).label.compact}`;
});
const marks = computed(() => {
  const points = model.value.points;
  const plot = model.value.plot;
  if (!drawBars.value || !points.length) {
    return points.map((point) => ({ ...point, anchorX: point.x, isPeak: false }));
  }
  const slot = plot.width / points.length;
  const barWidth = Math.max(slot * (model.value.range === 'month' ? 0.62 : 0.54), 2);
  let peakIndex = -1;
  for (const point of points) {
    if (point.value > 0 && (peakIndex < 0 || point.value >= points[peakIndex].value)) {
      peakIndex = point.index;
    }
  }
  return points.map((point) => {
    const slotX = plot.left + point.index * slot;
    const barX = slotX + (slot - barWidth) / 2;
    const barHeight = Math.max(plot.baseline - point.y, point.value > 0 ? 4 : 0);
    return {
      ...point,
      slotX,
      slot,
      barX,
      barY: plot.baseline - barHeight,
      barWidth,
      barHeight,
      anchorX: barX + barWidth / 2,
      isPeak: point.index === peakIndex,
    };
  });
});
const summaryKey = computed(() => {
  if (range.value === 'day') return 'dashboard.usageTrendToday';
  if (range.value === 'month') return 'dashboard.usageTrendLast30Days';
  return 'dashboard.usageTrendLast7Days';
});
const averageKey = computed(() =>
  range.value === 'day' ? 'dashboard.usageTrendAverageHourly' : 'dashboard.usageTrendAverage',
);
const peakKey = computed(() =>
  range.value === 'day' ? 'dashboard.usageTrendPeakHour' : 'dashboard.usageTrendPeak',
);
const activePoint = computed(() =>
  hoverIndex.value == null ? null : marks.value[hoverIndex.value] ?? null,
);
function anchorPercent(anchorX) {
  const { viewWidth, viewHeight } = model.value.plot;
  const { width, height } = svgBox.value;
  const fitted = width > 0 && height > 0 && !stretchMonth.value;
  if (!fitted) {
    return (anchorX / viewWidth) * 100;
  }
  const scale = Math.min(width / viewWidth, height / viewHeight);
  const offsetX = (width - viewWidth * scale) / 2;
  return ((offsetX + anchorX * scale) / width) * 100;
}

const xLabels = computed(() =>
  marks.value
    .filter((point) => point.showLabel)
    .map((point) => ({
      index: point.index,
      label: point.label,
      left: anchorPercent(point.anchorX),
    })),
);
const tooltipStyle = computed(() => {
  if (!activePoint.value) {
    return null;
  }
  const left = Math.min(Math.max(anchorPercent(activePoint.value.anchorX), 8), 92);
  const top = (activePoint.value.y / model.value.plot.viewHeight) * 100;
  return { left: `${left}%`, top: `${top}%` };
});

function formatAverage(value) {
  return value >= 10 ? Math.round(value).toString() : value.toFixed(1);
}

function selectRange(next) {
  range.value = next;
  hoverIndex.value = null;
}

function onPointerMove(event) {
  const svg = chartRef.value;
  if (!svg || !marks.value.length) {
    return;
  }
  const rect = svg.getBoundingClientRect();
  const scaleX = model.value.plot.viewWidth / rect.width;
  const pointerX = (event.clientX - rect.left) * scaleX;
  let nearest = 0;
  let nearestDistance = Number.POSITIVE_INFINITY;
  for (const point of marks.value) {
    const distance = Math.abs(point.anchorX - pointerX);
    if (distance < nearestDistance) {
      nearest = point.index;
      nearestDistance = distance;
    }
  }
  hoverIndex.value = nearest;
}

function onPointerLeave() {
  hoverIndex.value = null;
}

function measureSvg() {
  const svg = chartRef.value;
  if (!svg) {
    return;
  }
  const rect = svg.getBoundingClientRect();
  if (rect.width === svgBox.value.width && rect.height === svgBox.value.height) {
    return;
  }
  svgBox.value = { width: rect.width, height: rect.height };
}

onMounted(() => {
  measureSvg();
  if (typeof ResizeObserver === 'undefined' || !chartRef.value) {
    return;
  }
  resizeObserver = new ResizeObserver(() => measureSvg());
  resizeObserver.observe(chartRef.value);
});

onBeforeUnmount(() => {
  resizeObserver?.disconnect();
});
</script>

<template>
  <article
    class="md-card em-chart-card em-usage-trend"
    :class="{ 'em-usage-trend--bar': variant === 'bar', 'em-usage-trend--month': stretchMonth }"
  >
    <div class="em-chart-card__header">
      <div>
        <h2 class="em-section-title">
          {{ variant === 'bar' ? t('dashboard.taskActivity') : t('dashboard.usageTrend') }}
        </h2>
        <p v-if="variant !== 'bar'" class="em-chart-card__summary">
          {{ t(summaryKey) }}
          <span v-if="monthSpan"> · {{ monthSpan }}</span>
          <span v-if="model.isEstimated" class="em-chart-card__note">
            · {{ t('dashboard.usageTrendEstimated') }}
          </span>
        </p>
      </div>
      <div v-if="variant !== 'bar'" class="em-range-switch" role="group" :aria-label="t('dashboard.usageTrend')">
        <button
          v-for="item in ranges"
          :key="item.id"
          type="button"
          class="em-range-switch__btn"
          :class="{ 'em-range-switch__btn--active': range === item.id }"
          :aria-pressed="range === item.id"
          @click="selectRange(item.id)"
        >
          {{ t(item.labelKey) }}
        </button>
      </div>
    </div>

    <div v-if="variant === 'bar'" class="em-chart-controls">
      <div class="em-chart-summary">
        <strong>{{ formatNumber(model.total) }}</strong>
        <span>{{ t('dashboard.taskRuns') }}</span>
        <span class="em-chart-average">{{ formatAverage(model.average) }}</span>
      </div>
      <div class="em-range-switch" role="group" :aria-label="t('dashboard.taskActivity')">
        <button
          v-for="item in ranges"
          :key="item.id"
          type="button"
          class="em-range-switch__btn"
          :class="{ 'em-range-switch__btn--active': range === item.id }"
          :aria-pressed="range === item.id"
          @click="selectRange(item.id)"
        >
          {{ t(item.labelKey) }}
        </button>
      </div>
    </div>

    <div v-else class="em-usage-trend__stats">
      <div class="em-usage-trend__stat">
        <span class="em-usage-trend__stat-label">{{ t('dashboard.usageTrendTotal') }}</span>
        <strong class="em-usage-trend__stat-value">{{ formatNumber(model.total) }}</strong>
      </div>
      <div class="em-usage-trend__stat">
        <span class="em-usage-trend__stat-label">{{ t(averageKey) }}</span>
        <strong class="em-usage-trend__stat-value">{{ formatAverage(model.average) }}</strong>
      </div>
      <div class="em-usage-trend__stat">
        <span class="em-usage-trend__stat-label">{{ t(peakKey) }}</span>
        <strong class="em-usage-trend__stat-value">{{ formatNumber(model.peak) }}</strong>
      </div>
    </div>

    <div class="em-usage-trend__canvas">
      <div class="em-line-chart__plot">
      <svg
        ref="chartRef"
        class="em-line-chart"
        :class="{ 'em-bar-chart': variant === 'bar' }"
        :viewBox="`0 0 ${model.plot.viewWidth} ${model.plot.viewHeight}`"
        :preserveAspectRatio="stretchMonth ? 'none' : 'xMidYMid meet'"
        role="img"
        :aria-label="variant === 'bar' ? t('dashboard.taskActivity') : t('dashboard.usageTrend')"
        @mousemove="onPointerMove"
        @mouseleave="onPointerLeave"
      >
        <line
          v-for="tick in model.yTicks"
          :key="`grid-${tick.value}`"
          class="em-line-chart__grid"
          :class="{ 'em-line-chart__grid--solid': variant === 'bar' }"
          :x1="model.plot.left"
          :x2="model.plot.left + model.plot.width"
          :y1="tick.y"
          :y2="tick.y"
        />

        <text
          v-for="tick in model.yTicks"
          v-show="!stretchMonth"
          :key="`ylabel-${tick.value}`"
          class="em-line-chart__ylabel"
          :x="model.plot.left - 8"
          :y="tick.y + 3"
        >
          {{ tick.value }}
        </text>

        <path
          v-if="!drawBars"
          class="em-line-chart__line"
          :d="model.linePath"
          fill="none"
          stroke="var(--em-accent)"
          stroke-width="2.3"
        />

        <g v-if="drawBars">
          <g v-for="bar in marks" :key="`bar-${bar.index}`">
            <rect
              class="em-bar-chart__hit"
              :x="bar.slotX"
              :y="model.plot.top"
              :width="bar.slot"
              :height="model.plot.height"
              @mouseenter="hoverIndex = bar.index"
            />
            <rect
              v-if="bar.barHeight > 0"
              class="em-bar-chart__bar"
              :class="{
                'em-bar-chart__bar--active': hoverIndex === bar.index,
                'em-bar-chart__bar--peak': bar.isPeak && hoverIndex !== bar.index,
              }"
              :x="bar.barX"
              :y="bar.barY"
              :width="bar.barWidth"
              :height="bar.barHeight"
              rx="3"
            />
          </g>
        </g>
        <g v-else v-for="point in model.points" :key="`point-${point.index}`">
          <circle
            class="em-line-chart__hit"
            :cx="point.x"
            :cy="point.y"
            r="12"
            @mouseenter="hoverIndex = point.index"
          />
          <circle
            class="em-line-chart__dot"
            :class="{ 'em-line-chart__dot--active': hoverIndex === point.index }"
            :cx="point.x"
            :cy="point.y"
            :r="hoverIndex === point.index ? 5 : 3.5"
          />
        </g>

        <g v-if="activePoint" class="em-line-chart__tooltip">
          <line
            class="em-line-chart__crosshair"
            :x1="activePoint.anchorX"
            :x2="activePoint.anchorX"
            :y1="model.plot.top"
            :y2="model.plot.baseline"
          />
          <rect
            v-if="!stretchMonth"
            class="em-line-chart__tooltip-box"
            :x="Math.min(Math.max(activePoint.anchorX - 42, model.plot.left), model.plot.left + model.plot.width - 84)"
            :y="Math.max(activePoint.y - 44, model.plot.top)"
            width="84"
            height="34"
            rx="8"
          />
          <text
            v-if="!stretchMonth"
            class="em-line-chart__tooltip-value"
            :x="Math.min(Math.max(activePoint.anchorX, model.plot.left + 42), model.plot.left + model.plot.width - 42)"
            :y="Math.max(activePoint.y - 26, model.plot.top + 14)"
          >
            {{ activePoint.value }} {{ t('dashboard.taskRuns') }}
          </text>
          <text
            v-if="!stretchMonth"
            class="em-line-chart__tooltip-day"
            :x="Math.min(Math.max(activePoint.anchorX, model.plot.left + 42), model.plot.left + model.plot.width - 42)"
            :y="Math.max(activePoint.y - 14, model.plot.top + 26)"
          >
            {{ activePoint.label.compact }}
          </text>
        </g>
      </svg>
      <div v-if="stretchMonth" class="em-line-chart__yaxis">
        <span
          v-for="tick in model.yTicks"
          :key="`ytick-${tick.value}`"
          class="em-line-chart__ytick"
          :style="{
            top: `${(tick.y / model.plot.viewHeight) * 100}%`,
            left: `${(model.plot.left / model.plot.viewWidth) * 100}%`,
          }"
        >{{ tick.value }}</span>
      </div>
      <div v-if="stretchMonth && activePoint && tooltipStyle" class="em-line-chart__html-tooltip" :style="tooltipStyle">
        <strong>{{ activePoint.value }} {{ t('dashboard.taskRuns') }}</strong>
        <span>{{ activePoint.label.compact }}</span>
      </div>
      </div>
      <div class="em-line-chart__xaxis">
        <span
          v-for="point in xLabels"
          :key="`xlabel-${point.index}`"
          class="em-line-chart__xtick"
          :style="{ left: `${point.left}%` }"
        >
          <span class="em-line-chart__xlabel">{{ point.label.weekday }}</span>
          <span v-if="point.label.day" class="em-line-chart__xsub">{{ point.label.day }}</span>
        </span>
      </div>
    </div>
  </article>
</template>

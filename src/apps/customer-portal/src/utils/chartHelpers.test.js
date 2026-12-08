import { describe, expect, it } from 'vitest';

import { buildDonutGradient, buildLineChartModel, buildTrendSeries } from './chartHelpers.js';

describe('chartHelpers', () => {
  it('builds a chart model with smooth paths and axis ticks', () => {
    const tasks = [
      { createdAt: new Date().toISOString() },
      { createdAt: new Date().toISOString() },
      { createdAt: new Date(Date.now() - 86_400_000).toISOString() },
    ];
    const model = buildLineChartModel(tasks, 'en');
    expect(model.linePath).toMatch(/^M /);
    expect(model.areaPath).toContain('Z');
    expect(model.points).toHaveLength(7);
    expect(model.yTicks.length).toBeGreaterThan(1);
    expect(model.total).toBeGreaterThan(0);
  });

  it('builds conic gradient stops for donut slices', () => {
    const gradient = buildDonutGradient([
      { label: 'text', pct: 60, color: '#7c4dff' },
      { label: 'ocr', pct: 40, color: '#34d399' },
    ]);
    expect(gradient).toContain('conic-gradient');
    expect(gradient).toContain('#7c4dff 0% 60%');
    expect(gradient).toContain('#34d399 60% 100%');
  });

  it('falls back to demo trend when no dated tasks exist', () => {
    const series = buildTrendSeries([]);
    expect(series.counts).toEqual([1, 2, 1, 3, 2, 4, 2]);
    expect(series.isEstimated).toBe(true);
    expect(series.dates).toHaveLength(7);
  });

  it('builds hourly day buckets and daily month buckets', () => {
    const now = new Date();
    const tasks = [{ createdAt: now.toISOString() }];
    const day = buildLineChartModel(tasks, 'en', 'day');
    const month = buildLineChartModel(tasks, 'en', 'month');

    expect(day.points).toHaveLength(24);
    expect(day.range).toBe('day');
    expect(day.points[now.getHours()].value).toBe(1);
    expect(day.points.filter((point) => point.showLabel).map((point) => point.index)).toEqual([0, 6, 12, 18, 23]);
    expect(day.points[0].label.day).toBe('');
    expect(day.points[0].label.compact.length).toBeGreaterThan(day.points[0].label.weekday.length);
    expect(month.points).toHaveLength(30);
    expect(month.range).toBe('month');
    expect(month.points.at(-1).value).toBe(1);
    const labeled = month.points.filter((point) => point.showLabel);
    expect(labeled.map((point) => point.index)).toEqual([0, 7, 15, 22, 29]);
    expect(labeled[0].label.weekday).toMatch(/\d/);
    expect(labeled[0].label.day).not.toBe('');
    expect(labeled[0].label.compact).toContain(labeled[0].label.weekday);
    expect(labeled.at(-1).label.compact).toContain(labeled.at(-1).label.weekday);
    const visibleMonths = labeled.map((point) => point.label.day).filter(Boolean);
    expect(new Set(visibleMonths).size).toBe(visibleMonths.length);
    expect(labeled.some((point) => point.label.day === '')).toBe(true);
  });
});

<script lang="ts">
	import * as Plot from '@observablehq/plot';
	import * as echarts from 'echarts';
	import type { AxisPlacement, ColumnMeta, HavingCondition, QualifierRule, ShelfConfig } from '$lib/types/query';
	import { Crosshair, Eye, EyeOff, RotateCcw, SlidersHorizontal, Tag } from 'lucide-svelte';

	interface Props {
		columns: ColumnMeta[];
		rows: Record<string, unknown>[];
		shelf: ShelfConfig;
		qualifiers?: QualifierRule[];
		serverHaving?: HavingCondition[];
		totalRows?: number;
		onQualifierChange?: (needsBackendRefetch: boolean) => void;
		onDrilldown?: (row: Record<string, unknown>) => void;
	}

	let {
		columns,
		rows,
		shelf,
		qualifiers = [],
		serverHaving = [],
		totalRows = 0,
		onQualifierChange,
		onDrilldown
	}: Props = $props();

	let plotHost = $state<HTMLDivElement | null>(null);
	let echartsHost = $state<HTMLDivElement | null>(null);
	let chartInstance: echarts.ECharts | null = null;

	// Hover badge & rich glass tooltip state
	let hoverRow = $state<Record<string, unknown> | null>(null);
	let hoverPos = $state<{ x: number; y: number }>({ x: 0, y: 0 });
	let containerEl = $state<HTMLDivElement | null>(null);
	let hostEl = $state<HTMLDivElement | null>(null);
	let hostSize = $state<{ width: number; height: number }>({ width: 0, height: 0 });

	$effect(() => {
		const el = hostEl ?? containerEl;
		if (!el) return;
		const updateSize = () => {
			hostSize = { width: el.clientWidth, height: el.clientHeight };
			if (chartInstance) chartInstance.resize();
		};
		updateSize();
		const ro = new ResizeObserver(() => updateSize());
		ro.observe(el);
		return () => ro.disconnect();
	});

	// Interactive Color Key & Live Qualifier Sliders state
	let hiddenColorKeys = $state<Set<string>>(new Set());
	let showSliders = $state(true);
	let lastColorChannel = $state('');

	$effect(() => {
		if (shelf.color !== lastColorChannel) {
			lastColorChannel = shelf.color;
			hiddenColorKeys = new Set();
		}
	});

	// Colorblind-safe Okabe-Ito inspired palette
	const PALETTE = ['#10b981', '#38bdf8', '#f59e0b', '#f43f5e', '#a78bfa', '#fb923c', '#2dd4bf'];

	const OP_LABELS: Record<string, string> = {
		gte: '≥',
		gt: '>',
		lte: '≤',
		lt: '<',
		eq: '='
	};

	const dimCols = $derived(columns.filter((c) => c.role === 'dimension' && !c.key.endsWith('_id')));
	const colorCol = $derived(shelf.color ? columns.find((c) => c.key === shelf.color) : undefined);
	const isCategoricalColor = $derived(
		Boolean(
			shelf.color &&
				colorCol &&
				(colorCol.type === 'string' ||
					colorCol.type === 'id' ||
					colorCol.role === 'dimension' ||
					colorCol.type === 'date')
		)
	);
	const sliderQualifiers = $derived(
		qualifiers.filter((q) => q.enabled && q.metric && q.operator !== 'between')
	);

	function colLabel(key: string): string {
		return columns.find((c) => c.key === key)?.label ?? key;
	}

	function effectiveLabelKey(): string {
		if (shelf.labelField === '__combined__' && dimCols.length > 1) return '__combined__';
		if (shelf.labelField && dimCols.some((c) => c.key === shelf.labelField)) return shelf.labelField;
		return dimCols[0]?.key ?? columns[0]?.key ?? 'player_name';
	}

	function formatRowLabel(row: Record<string, unknown>): string {
		const k = effectiveLabelKey();
		if (k === '__combined__' && dimCols.length > 1) {
			const parts = dimCols
				.map((c) => row[c.key])
				.filter((v) => v !== null && v !== undefined && String(v).trim() !== '')
				.map(String);
			return parts.length > 0 ? parts.join(' · ') : 'Entity';
		}
		const val = row[k];
		return val !== null && val !== undefined && String(val).trim() !== '' ? String(val) : 'Entity';
	}

	function secondaryDims(row: Record<string, unknown>): Array<{ label: string; value: string }> {
		const k = effectiveLabelKey();
		if (k === '__combined__') return [];
		return dimCols
			.filter((c) => c.key !== k)
			.map((c) => ({
				label: c.label,
				value: row[c.key] === null || row[c.key] === undefined ? '—' : String(row[c.key])
			}));
	}

	function rowMatchesClientQualifiers(row: Record<string, unknown>): boolean {
		for (const q of sliderQualifiers) {
			if (q.phase || q.source_domain) continue;
			if (!columns.some((c) => c.key === q.metric)) continue;
			if (q.value === '') continue;
			const tv = Number(q.value);
			if (!Number.isFinite(tv)) continue;
			const rv = Number(row[q.metric]);
			if (!Number.isFinite(rv)) return false;
			if (q.operator === 'gte' && rv < tv) return false;
			if (q.operator === 'gt' && rv <= tv) return false;
			if (q.operator === 'lte' && rv > tv) return false;
			if (q.operator === 'lt' && rv >= tv) return false;
			if (q.operator === 'eq' && rv !== tv) return false;
		}
		return true;
	}

	function computeSliderBounds(q: QualifierRule) {
		const srv = serverHaving.find(
			(h) => h.metric === q.metric && h.operator === q.operator && !h.phase && !h.source_domain
		);
		const srvVal = srv && typeof srv.value === 'number' ? srv.value : null;
		const colLoaded = !q.phase && !q.source_domain && columns.some((c) => c.key === q.metric);
		const allRowsLoaded = totalRows === 0 || totalRows <= rows.length;
		const canFilterClientSide = colLoaded && allRowsLoaded;

		const vals = rows.map((r) => Number(r[q.metric])).filter(Number.isFinite);
		const curVal = Number(q.value);
		const safeCur = Number.isFinite(curVal) ? curVal : 0;
		const dataMin = vals.length ? Math.min(...vals, safeCur, srvVal ?? safeCur) : Math.min(0, safeCur);
		const dataMax = vals.length
			? Math.max(...vals, safeCur, srvVal ?? safeCur)
			: Math.max(safeCur * 2.5, 100);

		const isCountMetric =
			['matches', 'innings', 'runs', 'wickets', 'balls_faced', 'balls_bowled', 'bat_innings', 'bowl_innings', 'bat_runs', 'bowl_wickets', 'hundreds', 'fifties', 'five_wickets'].includes(q.metric) ||
			(vals.length > 0 && vals.every((v) => Number.isInteger(v)) && Number.isInteger(safeCur) && dataMax >= 5);

		if (isCountMetric) {
			const min = Math.max(0, Math.floor(Math.min(0, dataMin)));
			const max = Math.max(Math.ceil(dataMax), Math.ceil(safeCur * 1.25), 10);
			return { min, max, step: 1, srvVal, canFilterClientSide, curVal: safeCur };
		}
		const span = Math.max(dataMax - dataMin, 1);
		const step = span <= 10 ? 0.1 : span <= 50 ? 0.5 : 1;
		const min = Math.floor(Math.min(dataMin, safeCur * 0.5) * 10) / 10;
		const max = Math.ceil(Math.max(dataMax, safeCur * 1.25) * 10) / 10;
		return { min, max, step, srvVal, canFilterClientSide, curVal: safeCur };
	}

	function needsBackendForSlider(q: QualifierRule, nextVal: number): boolean {
		const b = computeSliderBounds(q);
		if (!b.canFilterClientSide) return true;
		if (b.srvVal === null) return false;
		if ((q.operator === 'gte' || q.operator === 'gt') && nextVal < b.srvVal) return true;
		if ((q.operator === 'lte' || q.operator === 'lt') && nextVal > b.srvVal) return true;
		if (q.operator === 'eq' && nextVal !== b.srvVal) return true;
		return false;
	}

	function onSliderInput(q: QualifierRule, rawVal: string) {
		const num = Number(rawVal);
		if (!Number.isFinite(num)) return;
		q.value = String(num);
		onQualifierChange?.(needsBackendForSlider(q, num));
	}

	function toggleColorCategory(cat: string) {
		const next = new Set(hiddenColorKeys);
		if (next.has(cat)) {
			next.delete(cat);
		} else {
			next.add(cat);
		}
		hiddenColorKeys = next;
	}

	const qualifierFilteredRows = $derived(rows.filter(rowMatchesClientQualifiers));

	const colorCategories = $derived.by(() => {
		if (!isCategoricalColor || !shelf.color) return [];
		const ordered: string[] = [];
		const totals = new Map<string, number>();
		const visibleCounts = new Map<string, number>();
		for (const r of rows) {
			const k = String(r[shelf.color] ?? '—');
			if (!totals.has(k)) ordered.push(k);
			totals.set(k, (totals.get(k) ?? 0) + 1);
		}
		for (const r of qualifierFilteredRows) {
			const k = String(r[shelf.color] ?? '—');
			visibleCounts.set(k, (visibleCounts.get(k) ?? 0) + 1);
		}
		return ordered.map((val, idx) => ({
			value: val,
			color: PALETTE[idx % PALETTE.length],
			count: visibleCounts.get(val) ?? 0,
			total: totals.get(val) ?? 0,
			hidden: hiddenColorKeys.has(val)
		}));
	});

	const visibleRows = $derived.by(() => {
		if (!isCategoricalColor || !shelf.color || hiddenColorKeys.size === 0) {
			return qualifierFilteredRows;
		}
		return qualifierFilteredRows.filter((r) => !hiddenColorKeys.has(String(r[shelf.color] ?? '—')));
	});

	function formatMetricVal(col: ColumnMeta | undefined, raw: unknown): string {
		if (raw === null || raw === undefined) return '—';
		const v = Number(raw);
		if (!Number.isFinite(v)) return String(raw);
		if (col?.format?.includes('%')) return `${v.toFixed(1)}%`;
		if (col?.format?.includes('0.00')) return v.toFixed(2);
		if (col?.format?.includes('0.0')) return v.toFixed(1);
		return v.toLocaleString();
	}

	function setCrossPreset(preset: '100' | '0' | 'mean' | 'clear') {
		if (preset === 'clear') {
			shelf.axisPlacement = 'edges';
			shelf.xCross = null;
			shelf.yCross = null;
			return;
		}
		shelf.axisPlacement = 'origin';
		if (preset === '100') {
			shelf.xCross = 100;
			shelf.yCross = 100;
		} else if (preset === '0') {
			shelf.xCross = 0;
			shelf.yCross = 0;
		} else {
			const xs = rows.map((r) => Number(r[shelf.x])).filter(Number.isFinite);
			const ys = rows.map((r) => Number(r[shelf.y])).filter(Number.isFinite);
			shelf.xCross = xs.length ? Number((xs.reduce((a, b) => a + b, 0) / xs.length).toFixed(1)) : 0;
			shelf.yCross = ys.length ? Number((ys.reduce((a, b) => a + b, 0) / ys.length).toFixed(1)) : 0;
		}
	}

	function bindMarkInteractions(
		dataset: Record<string, unknown>[]
	): Plot.RenderFunction {
		return (index, scales, values, dimensions, context, next) => {
			const g = next ? next(index, scales, values, dimensions, context) : null;
			if (!g) return g;
			const children = Array.from(g.children);
			for (let k = 0; k < children.length && k < index.length; k++) {
				const el = children[k] as SVGElement;
				const datum = dataset[index[k]];
				if (!datum) continue;
				el.style.cursor = onDrilldown ? 'pointer' : 'default';
				el.style.transition = 'opacity 120ms ease, transform 120ms ease';
				el.addEventListener('mouseenter', (ev: MouseEvent) => {
					hoverRow = datum;
					if (containerEl) {
						const rect = containerEl.getBoundingClientRect();
						hoverPos = {
							x: ev.clientX - rect.left + 14,
							y: Math.max(12, ev.clientY - rect.top - 14)
						};
					}
					el.style.stroke = '#ffffff';
					el.style.strokeWidth = '2';
				});
				el.addEventListener('mousemove', (ev: MouseEvent) => {
					if (containerEl) {
						const rect = containerEl.getBoundingClientRect();
						hoverPos = {
							x: ev.clientX - rect.left + 14,
							y: Math.max(12, ev.clientY - rect.top - 14)
						};
					}
				});
				el.addEventListener('mouseleave', () => {
					hoverRow = null;
					el.style.stroke = '';
					el.style.strokeWidth = '';
				});
				if (onDrilldown) {
					el.addEventListener('click', (ev) => {
						ev.stopPropagation();
						onDrilldown(datum);
					});
				}
			}
			return g;
		};
	}

	/** Filter scatter labels with greedy 2D bounding-box collision avoidance when Labels: ON. */
	function nonCollidingLabels(
		dataset: Record<string, unknown>[],
		xKey: string,
		yKey: string,
		xDomain: [number, number],
		yDomain: [number, number],
		width: number,
		height: number
	): Record<string, unknown>[] {
		const placed: Array<{ x1: number; y1: number; x2: number; y2: number }> = [];
		const out: Record<string, unknown>[] = [];
		const dx = Math.max(1e-6, xDomain[1] - xDomain[0]);
		const dy = Math.max(1e-6, yDomain[1] - yDomain[0]);
		for (const d of dataset) {
			const xv = Number(d[xKey]);
			const yv = Number(d[yKey]);
			if (!Number.isFinite(xv) || !Number.isFinite(yv)) continue;
			const px = ((xv - xDomain[0]) / dx) * (width - 100) + 64;
			const py = height - 48 - ((yv - yDomain[0]) / dy) * (height - 80);
			const textW = Math.max(42, formatRowLabel(d).length * 6.2 + 8);
			const box = { x1: px - textW / 2, y1: py - 20, x2: px + textW / 2, y2: py - 4 };
			const overlaps = placed.some(
				(b) => !(box.x2 < b.x1 || box.x1 > b.x2 || box.y2 < b.y1 || box.y1 > b.y2)
			);
			if (!overlaps) {
				placed.push(box);
				out.push(d);
			}
		}
		return out;
	}

	$effect(() => {
		const mode = shelf.chartMode;
		const _lblField = shelf.labelField;
		const data = visibleRows.slice(0, mode === 'bar' ? 30 : mode === 'radar' ? 6 : 500);

		if (mode === 'radar') {
			if (!echartsHost) return;
			if (!chartInstance) {
				chartInstance = echarts.init(echartsHost, 'dark');
			}
			const axes =
				shelf.radarAxes.length >= 3
					? shelf.radarAxes
					: columns
							.filter((c) => c.role === 'metric')
							.slice(0, 6)
							.map((c) => c.key);
			if (axes.length < 3 || data.length === 0) {
				chartInstance.clear();
				return;
			}
			const isIndexMode = shelf.radarScaleMode === 'index_100';

			const bounds = axes.map((k) => {
				const vals = data.map((r) => Number(r[k])).filter(Number.isFinite);
				const col = columns.find((c) => c.key === k);
				const minRaw = Math.min(...vals, isIndexMode ? 70 : 0);
				const maxRaw = Math.max(...vals, isIndexMode ? 130 : 1);
				const isIndexMetric = col?.label.toLowerCase().includes('index') || k.endsWith('_index');
				const lowerBetter = col?.higher_is_better === false;
				return {
					key: k,
					label: colLabel(k),
					col,
					isIndexMetric,
					lowerBetter,
					min: isIndexMode && isIndexMetric ? Math.min(60, Math.floor(minRaw / 10) * 10) : minRaw,
					max: isIndexMode && isIndexMetric ? Math.max(140, Math.ceil(maxRaw / 10) * 10) : maxRaw === minRaw ? minRaw + 1 : maxRaw
				};
			});

			// Map raw value onto [0, 100] ring scale where 50 = 100-baseline in Index mode!
			const toRing = (v: number, b: (typeof bounds)[number]): number => {
				if (!Number.isFinite(v)) return 0;
				if (isIndexMode && b.isIndexMetric) {
					// Keep 100 centered at ring radius 50 for balanced comparison
					const halfSpan = Math.max(100 - b.min, b.max - 100, 25);
					const norm = 50 + ((v - 100) / halfSpan) * 50;
					return Number(Math.max(0, Math.min(100, norm)).toFixed(1));
				}
				const ratio = (v - b.min) / Math.max(1e-6, b.max - b.min);
				const directed = b.lowerBetter ? 1 - ratio : ratio;
				return Number(Math.max(5, Math.min(100, directed * 100)).toFixed(1));
			};

			const primaryCounts = new Map<string, number>();
			for (const r of data) {
				const base = formatRowLabel(r);
				primaryCounts.set(base, (primaryCounts.get(base) ?? 0) + 1);
			}
			const seriesData: Array<Record<string, unknown>> = data.map((r, idx) => {
				const base = formatRowLabel(r);
				const extra = secondaryDims(r);
				const seriesName =
					(primaryCounts.get(base) ?? 0) > 1 && extra.length > 0
						? `${base} (${extra.map((e) => e.value).join(', ')})`
						: base;
				return {
					name: seriesName || `Entity ${idx + 1}`,
					value: bounds.map((b) => toRing(Number(r[b.key]), b)),
					itemStyle: { color: PALETTE[idx % PALETTE.length] },
					lineStyle: { width: 2.5, color: PALETTE[idx % PALETTE.length] },
					areaStyle: { opacity: 0.14, color: PALETTE[idx % PALETTE.length] }
				};
			});

			// Add dashed 100-Baseline Reference Ring in Index-Centered mode
			if (isIndexMode && bounds.some((b) => b.isIndexMetric)) {
				seriesData.push({
					name: '100 = Context Baseline',
					value: bounds.map((b) => (b.isIndexMetric ? 50 : 50)),
					symbol: 'none',
					itemStyle: { color: '#f59e0b' },
					lineStyle: { width: 1.6, type: 'dashed', color: '#f59e0b', opacity: 0.85 },
					areaStyle: { opacity: 0 }
				});
			}

			chartInstance.setOption(
				{
					backgroundColor: 'transparent',
					tooltip: {
						trigger: 'item',
						backgroundColor: 'rgba(9, 14, 26, 0.94)',
						borderColor: 'rgba(16, 185, 129, 0.35)',
						textStyle: { color: '#f1f5f9', fontSize: 12 },
						formatter: (params: { seriesIndex?: number; dataIndex?: number; name?: string }) => {
							const rIdx = typeof params.dataIndex === 'number' ? params.dataIndex : -1;
							if (rIdx < 0 || rIdx >= data.length) {
								return `<strong>${params.name ?? '100 Baseline'}</strong><br/>100 = Era, Pitch & Phase Par`;
							}
							const row = data[rIdx];
							const extraHtml = secondaryDims(row)
								.map(
									(d) =>
										`<span style="display:inline-block;background:rgba(30,41,59,0.9);border:1px solid rgba(51,65,85,0.8);border-radius:4px;padding:1px 5px;font-size:10px;color:#cbd5e1;margin:0 4px 4px 0;">${d.label}: <strong>${d.value}</strong></span>`
								)
								.join('');
							const lines = bounds.map(
								(b) =>
									`<div style="display:flex;justify-content:space-between;gap:14px;">` +
									`<span style="color:#94a3b8">${b.label}</span>` +
									`<strong style="font-family:JetBrains Mono,monospace;color:#f8fafc">${formatMetricVal(b.col, row[b.key])}</strong>` +
									`</div>`
							);
							return `<div style="min-width:210px"><div style="font-weight:700;margin-bottom:4px;color:#34d399">${formatRowLabel(row)}</div>${extraHtml ? `<div style="margin-bottom:6px">${extraHtml}</div>` : ''}${lines.join('')}</div>`;
						}
					},
					legend: {
						bottom: 6,
						selectedMode: true,
						inactiveColor: '#475569',
						textStyle: { color: '#cbd5e1', fontSize: 11 }
					},
					radar: {
						radius: '66%',
						indicator: bounds.map((b) => ({ name: b.label, max: 100 })),
						splitNumber: 4,
						splitArea: { areaStyle: { color: ['rgba(15,23,42,0.55)', 'rgba(15,23,42,0.28)'] } },
						axisName: { color: '#e2e8f0', fontSize: 11, fontWeight: 600 },
						splitLine: { lineStyle: { color: 'rgba(51, 65, 85, 0.7)' } },
						axisLine: { lineStyle: { color: 'rgba(51, 65, 85, 0.7)' } }
					},
					series: [{ type: 'radar', data: seriesData }]
				},
				true
			);
			chartInstance.off('click');
			if (onDrilldown) {
				const cb = onDrilldown;
				chartInstance.on('click', (params: { dataIndex?: number }) => {
					if (typeof params.dataIndex === 'number' && data[params.dataIndex]) {
						cb(data[params.dataIndex]);
					}
				});
			}
			return;
		}

		if (chartInstance) {
			chartInstance.dispose();
			chartInstance = null;
		}

		if (!plotHost) return;
		plotHost.innerHTML = '';
		if (data.length === 0 || !shelf.x || !shelf.y) return;

		const width = Math.max((hostSize.width || plotHost.clientWidth) - 24, 480);
		const height = Math.max(240, (hostSize.height || 360) - 10);
		const xCol = columns.find((c) => c.key === shelf.x);
		const isXString = xCol?.type === 'string' || xCol?.type === 'id';

		const marks: Plot.Markish[] = [
			Plot.gridX({ stroke: '#1e293b', strokeOpacity: 0.7 }),
			Plot.gridY({ stroke: '#1e293b', strokeOpacity: 0.7 })
		];

		// Axis placement & custom crossing origin rules
		const showOriginCross = !isXString && (shelf.axisPlacement === 'origin' || shelf.xCross !== null || shelf.yCross !== null);
		const effXCross = shelf.xCross ?? 0;
		const effYCross = shelf.yCross ?? 0;

		if (showOriginCross) {
			marks.push(
				Plot.ruleX([effXCross], {
					stroke: '#94a3b8',
					strokeWidth: 1.5,
					strokeDasharray: '5,4'
				}),
				Plot.ruleY([effYCross], {
					stroke: '#94a3b8',
					strokeWidth: 1.5,
					strokeDasharray: '5,4'
				})
			);
		}

		const xAnchor = shelf.axisPlacement === 'top_right' ? 'top' : 'bottom';
		const yAnchor = shelf.axisPlacement === 'top_right' ? 'right' : 'left';
		marks.push(
			Plot.axisX({ anchor: xAnchor, label: isXString && mode === 'bar' ? colLabel(shelf.y) : colLabel(shelf.x) }),
			Plot.axisY({ anchor: yAnchor, label: isXString && mode === 'bar' ? colLabel(shelf.x) : colLabel(shelf.y) })
		);

		void _lblField;

		if (mode === 'bar') {
			if (isXString) {
				marks.push(
					Plot.barX(data, {
						y: shelf.x,
						x: shelf.y,
						fill: shelf.color || '#10b981',
						sort: { y: '-x' },
						rx: 4,
						render: bindMarkInteractions(data)
					}),
					Plot.ruleX([0], { stroke: '#475569' })
				);
				if (shelf.showLabels) {
					marks.push(
						Plot.text(data, {
							y: shelf.x,
							x: shelf.y,
							text: (d) => String(d[shelf.y] ?? ''),
							dx: 16,
							fontSize: 10,
							fill: '#cbd5e1'
						})
					);
				}
			} else {
				marks.push(
					Plot.barY(data, {
						x: shelf.x,
						y: shelf.y,
						fill: shelf.color || '#10b981',
						rx: 4,
						render: bindMarkInteractions(data)
					}),
					Plot.ruleY([0], { stroke: '#475569' })
				);
			}
		} else if (mode === 'scatter') {
			const xVals = data.map((d) => Number(d[shelf.x])).filter(Number.isFinite);
			const yVals = data.map((d) => Number(d[shelf.y])).filter(Number.isFinite);
			const xDom: [number, number] = xVals.length
				? [Math.min(...xVals, showOriginCross ? effXCross : Infinity), Math.max(...xVals, showOriginCross ? effXCross : -Infinity)]
				: [0, 1];
			const yDom: [number, number] = yVals.length
				? [Math.min(...yVals, showOriginCross ? effYCross : Infinity), Math.max(...yVals, showOriginCross ? effYCross : -Infinity)]
				: [0, 1];

			marks.push(
				Plot.dot(data, {
					x: shelf.x,
					y: shelf.y,
					fill: shelf.color || '#10b981',
					r: shelf.size || 7,
					fillOpacity: 0.82,
					stroke: '#060911',
					strokeWidth: 1.25,
					render: bindMarkInteractions(data)
				})
			);

			if (shelf.showLabels) {
				const visibleLabelRows = nonCollidingLabels(data, shelf.x, shelf.y, xDom, yDom, width, height);
				marks.push(
					Plot.text(visibleLabelRows, {
						x: shelf.x,
						y: shelf.y,
						text: (d: Record<string, unknown>) => formatRowLabel(d),
						dy: -13,
						fontSize: 10.5,
						fontWeight: 600,
						fill: '#f1f5f9',
						stroke: '#060911',
						strokeWidth: 3.5
					})
				);
			}

			if (showOriginCross) {
				marks.push(
					Plot.text([effYCross], {
						x: xDom[1],
						y: effYCross,
						text: () => `Y = ${effYCross}`,
						dx: -24,
						dy: -9,
						fontSize: 10,
						fill: '#f59e0b'
					}),
					Plot.text([effXCross], {
						x: effXCross,
						y: yDom[1],
						text: () => `X = ${effXCross}`,
						dx: 24,
						dy: 10,
						fontSize: 10,
						fill: '#f59e0b'
					})
				);
			}
		} else if (mode === 'line') {
			const sortedData = [...data].sort((a, b) => Number(a[shelf.x]) - Number(b[shelf.x]));
			if (shelf.strokeWidth) {
				const segments: Array<Record<string, unknown>> = [];
				const bySeries = new Map<string, Record<string, unknown>[]>();
				for (const r of sortedData) {
					const sk = shelf.color ? String(r[shelf.color]) : 'all';
					const arr = bySeries.get(sk) ?? [];
					arr.push(r);
					bySeries.set(sk, arr);
				}
				const swVals = sortedData.map((r) => Number(r[shelf.strokeWidth])).filter(Number.isFinite);
				const swMin = Math.min(...swVals, 0);
				const swMax = Math.max(...swVals, 1);
				for (const [, pts] of bySeries) {
					for (let i = 0; i < pts.length - 1; i++) {
						const p1 = pts[i];
						const p2 = pts[i + 1];
						const swRaw = Number(p2[shelf.strokeWidth]);
						const norm = swMax > swMin ? (swRaw - swMin) / (swMax - swMin) : 0.5;
						segments.push({
							...p2,
							x1: p1[shelf.x],
							y1: p1[shelf.y],
							x2: p2[shelf.x],
							y2: p2[shelf.y],
							_sw: 1.5 + norm * 7.5
						});
					}
				}
				marks.push(
					Plot.link(segments, {
						x1: 'x1',
						y1: 'y1',
						x2: 'x2',
						y2: 'y2',
						stroke: shelf.color || '#10b981',
						strokeWidth: '_sw',
						strokeLinecap: 'round'
					})
				);
			} else {
				marks.push(
					Plot.line(sortedData, {
						x: shelf.x,
						y: shelf.y,
						stroke: shelf.color || '#10b981',
						strokeWidth: 2.5,
						curve: 'monotone-x'
					})
				);
			}
			marks.push(
				Plot.dot(sortedData, {
					x: shelf.x,
					y: shelf.y,
					fill: shelf.color || '#10b981',
					r: 5,
					stroke: '#060911',
					strokeWidth: 1.2,
					render: bindMarkInteractions(sortedData)
				})
			);
			if (shelf.showLabels) {
				marks.push(
					Plot.text(sortedData, {
						x: shelf.x,
						y: shelf.y,
						text: (d) => `${d[shelf.y] ?? ''}`,
						dy: -11,
						fontSize: 10,
						fill: '#e2e8f0',
						stroke: '#060911',
						strokeWidth: 3
					})
				);
			}
		}

		const plot = Plot.plot({
			width,
			height,
			marginLeft: isXString && mode === 'bar' ? 155 : shelf.axisPlacement === 'top_right' ? 28 : 66,
			marginRight: shelf.axisPlacement === 'top_right' ? 66 : 32,
			marginTop: shelf.axisPlacement === 'top_right' ? 44 : 28,
			marginBottom: shelf.axisPlacement === 'top_right' ? 24 : 48,
			style: {
				background: 'transparent',
				color: '#cbd5e1',
				fontSize: '11.5px',
				fontFamily: 'Inter, sans-serif'
			},
			r: shelf.size ? { range: [5, 22] } : undefined,
			color: shelf.color
				? isCategoricalColor
					? {
							domain: colorCategories.map((c) => c.value),
							range: colorCategories.map((c) => c.color),
							legend: false
						}
					: { legend: true, range: PALETTE }
				: undefined,
			facet: shelf.facet ? { data, x: shelf.facet } : undefined,
			marks
		});
		plotHost.appendChild(plot);
	});
</script>

<div bind:this={containerEl} class="relative flex h-full w-full flex-col px-4 py-2.5">
	<!-- QoL Chart Controls Toolbar -->
	{#if rows.length > 0}
		<div
			class="mb-2 flex shrink-0 flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800/80 bg-[#0b1120] px-3 py-1.5 text-xs"
		>
			<div class="flex flex-wrap items-center gap-2">
				<!-- Global Labels ON/OFF Toggle -->
				<button
					type="button"
					onclick={() => (shelf.showLabels = !shelf.showLabels)}
					class="inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] font-semibold transition {shelf.showLabels
						? 'border-emerald-500/50 bg-emerald-500/15 text-emerald-200'
						: 'border-slate-700 bg-slate-900 text-slate-300 hover:border-slate-600'}"
				>
					{#if shelf.showLabels}
						<Eye class="h-3.5 w-3.5" /> Labels: ON
					{:else}
						<EyeOff class="h-3.5 w-3.5" /> Labels: OFF
					{/if}
				</button>

				{#if dimCols.length > 0}
					<label class="flex items-center gap-1.5">
						<Tag class="h-3.5 w-3.5 text-emerald-400" />
						<span class="text-[10px] font-semibold text-slate-400 uppercase">Label</span>
						<select
							value={effectiveLabelKey()}
							onchange={(e) => (shelf.labelField = e.currentTarget.value)}
							aria-label="Primary label dimension"
							class="rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-100"
						>
							{#each dimCols as dc}
								<option value={dc.key}>{dc.label}</option>
							{/each}
							{#if dimCols.length > 1}
								<option value="__combined__">Combined (All)</option>
							{/if}
						</select>
					</label>
				{/if}

				{#if sliderQualifiers.length > 0}
					<button
						type="button"
						onclick={() => (showSliders = !showSliders)}
						class="inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] font-semibold transition {showSliders
							? 'border-sky-500/50 bg-sky-500/15 text-sky-200'
							: 'border-slate-700 bg-slate-900 text-slate-300 hover:border-slate-600'}"
					>
						<SlidersHorizontal class="h-3.5 w-3.5" />
						Sliders ({sliderQualifiers.length})
					</button>
				{/if}

				{#if shelf.chartMode !== 'radar'}
					<span class="h-4 w-px bg-slate-800"></span>

					<!-- Axis Placement Selector -->
					<label class="flex items-center gap-1.5">
						<span class="text-[10px] font-semibold text-slate-400 uppercase">Axes</span>
						<select
							bind:value={shelf.axisPlacement}
							aria-label="Axis placement"
							class="rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-100"
						>
							<option value="edges">Edges (Bottom / Left)</option>
							<option value="origin">Centered / Origin Crossing</option>
							<option value="top_right">Top / Right Edges</option>
						</select>
					</label>

					<!-- Custom Axis Crossing Inputs -->
					<div class="flex items-center gap-1.5">
						<Crosshair class="h-3.5 w-3.5 text-amber-400" />
						<span class="text-[10px] text-slate-400">Cross X@</span>
						<input
							type="number"
							step="any"
							placeholder="auto"
							value={shelf.xCross ?? ''}
							oninput={(e) => {
								const v = e.currentTarget.value.trim();
								shelf.xCross = v === '' ? null : Number(v);
								if (v !== '') shelf.axisPlacement = 'origin';
							}}
							aria-label="X-axis crossing value"
							class="font-mono-num w-16 rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 text-[11px] text-slate-100"
						/>
						<span class="text-[10px] text-slate-400">Y@</span>
						<input
							type="number"
							step="any"
							placeholder="auto"
							value={shelf.yCross ?? ''}
							oninput={(e) => {
								const v = e.currentTarget.value.trim();
								shelf.yCross = v === '' ? null : Number(v);
								if (v !== '') shelf.axisPlacement = 'origin';
							}}
							aria-label="Y-axis crossing value"
							class="font-mono-num w-16 rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 text-[11px] text-slate-100"
						/>
					</div>

					<!-- One-Click Center Presets -->
					<div class="flex items-center gap-1">
						<button
							type="button"
							onclick={() => setCrossPreset('100')}
							class="rounded-md border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-[10px] font-semibold text-amber-200 hover:bg-amber-500/20"
						>
							Center at 100
						</button>
						<button
							type="button"
							onclick={() => setCrossPreset('mean')}
							class="rounded-md border border-slate-700 bg-slate-900 px-2 py-0.5 text-[10px] text-slate-300 hover:border-slate-500"
						>
							Center at Mean
						</button>
						<button
							type="button"
							onclick={() => setCrossPreset('0')}
							class="rounded-md border border-slate-700 bg-slate-900 px-2 py-0.5 text-[10px] text-slate-300 hover:border-slate-500"
						>
							Center at 0
						</button>
						{#if shelf.axisPlacement !== 'edges' || shelf.xCross !== null || shelf.yCross !== null}
							<button
								type="button"
								onclick={() => setCrossPreset('clear')}
								class="rounded-md px-1.5 py-0.5 text-[10px] text-slate-500 hover:text-slate-200"
							>
								Reset
							</button>
						{/if}
					</div>
				{/if}
			</div>

			{#if onDrilldown}
				<span class="text-[11px] text-slate-500">Click any mark to drill into matches</span>
			{/if}
		</div>

		<!-- Interactive Color Key Bar (Click swatches to temporarily hide/show groups) -->
		{#if shelf.chartMode !== 'radar' && isCategoricalColor && colorCategories.length > 0}
			<div
				class="mb-2 flex shrink-0 flex-wrap items-center gap-1.5 rounded-xl border border-slate-800/70 bg-[#080d19] px-3 py-1.5 text-xs"
			>
				<span class="mr-1 text-[10px] font-semibold tracking-wider text-slate-400 uppercase">
					Color Key ({colLabel(shelf.color)}):
				</span>
				{#each colorCategories as cat}
					<button
						type="button"
						onclick={() => toggleColorCategory(cat.value)}
						aria-pressed={!cat.hidden}
						title={cat.hidden ? `Show ${cat.value}` : `Click to hide ${cat.value}`}
						class="inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition {cat.hidden
							? 'border-slate-800 bg-slate-950/60 text-slate-500 line-through opacity-55 hover:border-slate-700 hover:opacity-80'
							: 'border-slate-700 bg-slate-900 text-slate-100 hover:border-slate-500'}"
					>
						<span
							class="h-2.5 w-2.5 shrink-0 rounded-full"
							style="background-color: {cat.color}; opacity: {cat.hidden ? 0.35 : 1};"
						></span>
						<span>{cat.value}</span>
						<span class="font-mono-num text-[10px] text-slate-400">{cat.count}</span>
					</button>
				{/each}
				{#if hiddenColorKeys.size > 0}
					<button
						type="button"
						onclick={() => (hiddenColorKeys = new Set())}
						class="ml-auto inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2 py-0.5 text-[10px] font-semibold text-emerald-300 hover:border-emerald-500/50"
					>
						<RotateCcw class="h-3 w-3" /> Show All
					</button>
				{/if}
			</div>
		{/if}

		<!-- Live Qualifier Sliders Strip -->
		{#if showSliders && sliderQualifiers.length > 0}
			<div
				class="mb-2 flex shrink-0 flex-wrap items-center gap-4 rounded-xl border border-slate-800/70 bg-[#080d19] px-3 py-2 text-xs"
			>
				<div class="flex items-center gap-1.5 text-[10px] font-semibold tracking-wider text-sky-400 uppercase">
					<SlidersHorizontal class="h-3.5 w-3.5" />
					<span>Live Qualifiers</span>
					<span class="font-mono-num rounded bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300">
						{visibleRows.length}/{rows.length} shown
					</span>
				</div>
				{#each sliderQualifiers as q (q.id)}
					{@const b = computeSliderBounds(q)}
					{@const opSym = OP_LABELS[q.operator] ?? q.operator}
					<label class="flex min-w-[230px] flex-1 items-center gap-2 rounded-lg border border-slate-800/80 bg-slate-950/60 px-2.5 py-1">
						<span class="shrink-0 text-[11px] font-medium text-slate-300">
							{colLabel(q.metric)} <span class="text-sky-400">{opSym}</span>
						</span>
						<input
							type="range"
							min={b.min}
							max={b.max}
							step={b.step}
							value={b.curVal}
							oninput={(e) => onSliderInput(q, e.currentTarget.value)}
							aria-label={`Live threshold for ${colLabel(q.metric)}`}
							class="h-1.5 flex-1 cursor-pointer accent-emerald-400"
						/>
						<span class="font-mono-num min-w-[42px] text-right text-[11px] font-bold text-emerald-300">
							{q.value === '' ? b.curVal : q.value}
						</span>
					</label>
				{/each}
			</div>
		{/if}
	{/if}

	<!-- Visualization Host -->
	<div bind:this={hostEl} class="relative flex min-h-0 w-full flex-1 items-center justify-center overflow-hidden">
		{#if rows.length === 0}
			<p class="text-sm text-slate-500">No rows match the current filter selection.</p>
		{:else if visibleRows.length === 0}
			<div class="text-center">
				<p class="text-sm text-slate-400">
					All {rows.length} loaded rows are currently hidden by active Color Key or Slider thresholds.
				</p>
				{#if hiddenColorKeys.size > 0}
					<button
						type="button"
						onclick={() => (hiddenColorKeys = new Set())}
						class="mt-2 inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-1 text-xs font-semibold text-emerald-300 hover:bg-emerald-500/20"
					>
						<RotateCcw class="h-3.5 w-3.5" /> Restore Hidden Color Groups
					</button>
				{/if}
			</div>
		{:else if shelf.chartMode === 'radar'}
			<div bind:this={echartsHost} class="h-full min-h-[340px] w-full"></div>
		{:else}
			<div bind:this={plotHost} class="flex h-full w-full items-center justify-center overflow-x-auto overflow-y-hidden"></div>
		{/if}
	</div>

	<!-- Hover-to-Reveal Label Badge + Frosted Glass Tooltip -->
	{#if hoverRow && shelf.chartMode !== 'radar'}
		{@const extraDims = secondaryDims(hoverRow)}
		<div
			style="left: {Math.min(hoverPos.x, 760)}px; top: {hoverPos.y}px;"
			class="pointer-events-none absolute z-30 min-w-[220px] rounded-xl border border-emerald-500/40 bg-slate-950/95 p-3 text-xs shadow-2xl shadow-black/70 backdrop-blur-md"
		>
			<div class="font-display mb-1.5 border-b border-slate-800 pb-1.5">
				<div class="font-bold text-emerald-300">{formatRowLabel(hoverRow)}</div>
				{#if extraDims.length > 0}
					<div class="mt-1 flex flex-wrap gap-1">
						{#each extraDims as ed}
							<span class="rounded bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300 ring-1 ring-slate-700/80">
								<span class="text-slate-500">{ed.label}:</span> {ed.value}
							</span>
						{/each}
					</div>
				{/if}
			</div>
			<div class="space-y-1">
				{#each columns.filter((c) => c.role === 'metric').slice(0, 7) as mc}
					<div class="flex items-center justify-between gap-4 text-[11px]">
						<span class="text-slate-400">{mc.label}</span>
						<span class="font-mono-num font-semibold text-white">
							{formatMetricVal(mc, hoverRow[mc.key])}
						</span>
					</div>
				{/each}
			</div>
		</div>
	{/if}
</div>

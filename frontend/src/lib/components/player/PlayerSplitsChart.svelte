<script lang="ts">
	import * as Plot from '@observablehq/plot';

	interface Props {
		rows: Record<string, unknown>[];
		xKey: string;
		xLabel: string;
		yKey: string;
		yLabel: string;
		mode: 'line' | 'bar';
		referenceLine?: number | null;
		onSelectRow?: (row: Record<string, unknown>) => void;
	}

	let {
		rows,
		xKey,
		xLabel,
		yKey,
		yLabel,
		mode,
		referenceLine = null,
		onSelectRow
	}: Props = $props();

	let host = $state<HTMLDivElement | null>(null);

	function makeClickRender(dataset: Record<string, unknown>[]): Plot.RenderFunction | undefined {
		if (!onSelectRow) return undefined;
		const cb = onSelectRow;
		return (index, scales, values, dimensions, context, next) => {
			const g = next ? next(index, scales, values, dimensions, context) : null;
			if (!g) return g;
			const children = Array.from(g.children);
			for (let k = 0; k < children.length && k < index.length; k++) {
				const el = children[k] as SVGElement;
				const datum = dataset[index[k]];
				if (datum) {
					el.style.cursor = 'pointer';
					el.addEventListener('click', (ev) => {
						ev.stopPropagation();
						cb(datum);
					});
				}
			}
			return g;
		};
	}

	function cleanLabel(val: unknown): string {
		if (val === null || val === undefined) return '—';
		return String(val).replace(/^(test_|wb_)/, '').replaceAll('_', ' ');
	}

	$effect(() => {
		if (!host) return;
		host.innerHTML = '';
		const valid = rows.filter((r) => r[xKey] !== null && r[xKey] !== undefined && Number.isFinite(Number(r[yKey])));
		if (valid.length === 0) return;

		const prepared: Array<Record<string, unknown> & { _xLabel: string; _yVal: number }> = valid
			.slice(0, 35)
			.map((r) => ({
				...r,
				_xLabel: xKey === 'batting_position' ? `#${r[xKey]}` : cleanLabel(r[xKey]),
				_yVal: Number(r[yKey])
			}));

		const width = Math.max(host.clientWidth - 12, 520);
		const height = 270;
		const marks: Plot.Markish[] = [
			Plot.gridY({ stroke: '#1e293b' }),
			Plot.gridX({ stroke: '#1e293b' })
		];

		if (referenceLine !== null && Number.isFinite(referenceLine)) {
			marks.push(
				Plot.ruleY([referenceLine], {
					stroke: '#f59e0b',
					strokeDasharray: '4,4',
					strokeOpacity: 0.7
				})
			);
		}

		if (mode === 'line') {
			const sorted = [...prepared].sort((a, b) => Number(a[xKey]) - Number(b[xKey]));
			marks.push(
				Plot.line(sorted, {
					x: xKey,
					y: '_yVal',
					stroke: '#10b981',
					strokeWidth: 2.5,
					curve: 'monotone-x'
				}),
				Plot.dot(sorted, {
					x: xKey,
					y: '_yVal',
					fill: '#10b981',
					r: 4.5,
					stroke: '#020617',
					strokeWidth: 1,
					title: (d) => `${xLabel}: ${d._xLabel}\n${yLabel}: ${d._yVal}`,
					render: makeClickRender(sorted)
				})
			);
			const plot = Plot.plot({
				width,
				height,
				marginLeft: 56,
				marginBottom: 40,
				marginRight: 20,
				style: { background: 'transparent', color: '#cbd5e1', fontSize: '11px' },
				x: { label: xLabel, tickFormat: (d) => String(d) },
				y: { label: yLabel },
				marks
			});
			host.appendChild(plot);
		} else {
			marks.push(
				Plot.barY(prepared, {
					x: '_xLabel',
					y: '_yVal',
					fill: (d) =>
						referenceLine !== null
							? d._yVal >= referenceLine
								? '#10b981'
								: '#f43f5e'
							: '#10b981',
					rx: 3,
					title: (d) => `${xLabel}: ${d._xLabel}\n${yLabel}: ${d._yVal}`,
					render: makeClickRender(prepared)
				}),
				Plot.ruleY([0], { stroke: '#475569' })
			);
			const plot = Plot.plot({
				width,
				height,
				marginLeft: 56,
				marginBottom: 56,
				marginRight: 20,
				style: { background: 'transparent', color: '#cbd5e1', fontSize: '11px' },
				x: { label: xLabel, tickRotate: prepared.length > 7 ? -25 : 0 },
				y: { label: yLabel },
				marks
			});
			host.appendChild(plot);
		}
	});
</script>

<div class="w-full">
	{#if rows.length === 0}
		<div class="flex h-40 items-center justify-center text-xs text-slate-500">
			No data available for this split under the active filters.
		</div>
	{:else}
		<div bind:this={host} class="w-full overflow-x-auto"></div>
	{/if}
</div>

<script lang="ts">
	import type { ColumnMeta, SortSpec } from '$lib/types/query';
	import { ArrowDown, ArrowUp, Download, HelpCircle, ListTree } from 'lucide-svelte';

	interface Props {
		columns: ColumnMeta[];
		rows: Record<string, unknown>[];
		sort: SortSpec[];
		heatmapEnabled: boolean;
		onSort: (field: string) => void;
		onDrilldown?: (row: Record<string, unknown>, colKey?: string) => void;
	}

	let { columns, rows, sort, heatmapEnabled, onSort, onDrilldown }: Props = $props();

	let visibleColumns = $derived(columns.filter((c) => !c.key.endsWith('_id') || columns.length <= 2));

	let metricBounds = $derived.by(() => {
		const bounds: Record<string, { min: number; max: number }> = {};
		for (const col of visibleColumns) {
			if (col.role !== 'metric') continue;
			let min = Infinity;
			let max = -Infinity;
			for (const r of rows) {
				const v = Number(r[col.key]);
				if (Number.isFinite(v)) {
					if (v < min) min = v;
					if (v > max) max = v;
				}
			}
			if (min < Infinity && max > min) {
				bounds[col.key] = { min, max };
			}
		}
		return bounds;
	});

	function cellHeatStyle(col: ColumnMeta, raw: unknown): string {
		if (!heatmapEnabled || col.role !== 'metric' || col.higher_is_better === null) return '';
		const b = metricBounds[col.key];
		const v = Number(raw);
		if (!b || !Number.isFinite(v)) return '';
		let ratio = (v - b.min) / (b.max - b.min);
		if (col.higher_is_better === false) ratio = 1 - ratio;
		if (ratio >= 0.5) {
			const alpha = ((ratio - 0.5) * 2 * 0.24).toFixed(3);
			return `background-color: rgba(16, 185, 129, ${alpha});`;
		}
		const alpha = ((0.5 - ratio) * 2 * 0.18).toFixed(3);
		return `background-color: rgba(244, 63, 94, ${alpha});`;
	}

	function formatCell(col: ColumnMeta, val: unknown): string {
		if (val === null || val === undefined) return '—';
		if (col.role === 'metric' && typeof val === 'number') {
			if (col.format?.includes('%')) return `${val.toFixed(1)}%`;
			if (col.format?.includes('0.00')) return val.toFixed(2);
			if (col.format?.includes('0.0')) return val.toFixed(1);
			return val.toLocaleString();
		}
		if (col.key === 'bowling_role' || col.key === 'phase_group') {
			return String(val).replace(/^(test_|wb_)/, '').replaceAll('_', ' ');
		}
		return String(val);
	}

	function playerHrefForCell(colKey: string, row: Record<string, unknown>): string | null {
		if (colKey === 'player_name' && typeof row.player_id === 'string') {
			return `/players/${encodeURIComponent(row.player_id)}`;
		}
		if (colKey === 'batter_name' && typeof row.batter_id === 'string') {
			return `/players/${encodeURIComponent(row.batter_id)}`;
		}
		if (colKey === 'bowler_name' && typeof row.bowler_id === 'string') {
			return `/players/${encodeURIComponent(row.bowler_id)}`;
		}
		return null;
	}

	function exportCsv() {
		const header = visibleColumns.map((c) => `"${c.label}"`).join(',');
		const lines = rows.map((r) =>
			visibleColumns
				.map((c) => {
					const val = r[c.key];
					if (val === null || val === undefined) return '';
					return `"${String(val).replaceAll('"', '""')}"`;
				})
				.join(',')
		);
		const blob = new Blob([[header, ...lines].join('\n')], { type: 'text/csv;charset=utf-8;' });
		const url = URL.createObjectURL(blob);
		const a = document.createElement('a');
		a.href = url;
		a.download = 'cricwar_query_export.csv';
		a.click();
		URL.revokeObjectURL(url);
	}
</script>

<div class="flex h-full flex-col">
	<div class="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 px-4 py-2">
		<span class="text-xs text-slate-400">
			Showing <strong class="font-mono-num text-slate-100">{rows.length.toLocaleString()}</strong> rows ·
			click any player to open profile{#if onDrilldown} · click any stat cell to drill into matches{/if}
		</span>
		<button
			type="button"
			onclick={exportCsv}
			disabled={rows.length === 0}
			class="inline-flex items-center gap-1.5 rounded-lg border border-slate-700/80 bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-200 transition hover:border-emerald-500/60 hover:text-white disabled:opacity-40"
		>
			<Download class="h-3.5 w-3.5" /> Export CSV
		</button>
	</div>

	<div class="flex-1 overflow-auto">
		<table class="w-full border-collapse text-left text-xs">
			<thead class="sticky top-0 z-10 bg-[#0c1322] text-[10.5px] text-slate-400 uppercase shadow">
				<tr>
					<th class="border-b border-slate-800 px-3 py-2.5 text-right font-medium text-slate-500"
						>#</th
					>
					{#each visibleColumns as col, i}
						{@const activeSort = sort.find((s) => s.field === col.key)}
						<th
							class="border-b border-slate-800 px-3 py-2.5 font-semibold whitespace-nowrap {i === 0
								? 'sticky left-0 z-20 bg-[#0c1322]'
								: ''} {col.role === 'metric' ? 'text-right' : 'text-left'}"
						>
							<div class="inline-flex items-center gap-1">
								<button
									type="button"
									onclick={() => onSort(col.key)}
									class="inline-flex items-center gap-1 hover:text-emerald-300"
								>
									<span>{col.label}</span>
									{#if activeSort}
										{#if activeSort.direction === 'desc'}
											<ArrowDown class="h-3 w-3 text-emerald-400" />
										{:else}
											<ArrowUp class="h-3 w-3 text-emerald-400" />
										{/if}
									{/if}
								</button>
								{#if col.role === 'metric' && col.category && col.category !== 'traditional'}
									<a
										href="/metrics#{col.key.replace(/^qm_.*_/, '')}"
										title="View formula"
										class="text-slate-600 hover:text-emerald-300"
									>
										<HelpCircle class="h-3 w-3" />
									</a>
								{/if}
							</div>
						</th>
					{/each}
					{#if onDrilldown}
						<th class="border-b border-slate-800 px-2.5 py-2.5 text-right font-medium text-slate-500">
							Matches
						</th>
					{/if}
				</tr>
			</thead>
			<tbody class="divide-y divide-slate-800/50">
				{#each rows as row, idx}
					<tr class="transition hover:bg-slate-800/40">
						<td class="font-mono-num px-3 py-2 text-right text-[11px] text-slate-500"
							>{idx + 1}</td
						>
						{#each visibleColumns as col, i}
							{@const playerHref = playerHrefForCell(col.key, row)}
							<td
								style={cellHeatStyle(col, row[col.key])}
								class="px-3 py-2 whitespace-nowrap {i === 0
									? 'sticky left-0 bg-[#060911]/95 font-medium text-slate-100'
									: ''} {col.role === 'metric'
									? 'font-mono-num text-right text-slate-200'
									: 'text-slate-300'}"
							>
								{#if playerHref}
									<a
										href={playerHref}
										class="font-semibold text-emerald-300 transition hover:text-emerald-200 hover:underline"
									>
										{formatCell(col, row[col.key])}
									</a>
								{:else if col.role === 'metric' && onDrilldown}
									<button
										type="button"
										onclick={() => onDrilldown(row, col.key)}
										title="Click to inspect contributing matches"
										class="w-full cursor-pointer text-right decoration-emerald-400/60 underline-offset-2 hover:text-white hover:underline"
									>
										{formatCell(col, row[col.key])}
									</button>
								{:else}
									{formatCell(col, row[col.key])}
								{/if}
							</td>
						{/each}
						{#if onDrilldown}
							<td class="px-2.5 py-1.5 text-right">
								<button
									type="button"
									onclick={() => onDrilldown(row)}
									title="Inspect contributing matches"
									class="inline-flex items-center gap-1 rounded-md border border-slate-800 bg-slate-900/80 px-2 py-0.5 text-[10px] font-medium text-slate-300 transition hover:border-emerald-500/60 hover:text-emerald-300"
								>
									<ListTree class="h-3 w-3" />
									<span>Drill</span>
								</button>
							</td>
						{/if}
					</tr>
				{/each}
			</tbody>
		</table>
	</div>
</div>

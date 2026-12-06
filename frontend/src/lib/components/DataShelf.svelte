<script lang="ts">
	import type {
		ChartMode,
		ColumnMeta,
		DimensionsCatalog,
		Domain,
		QualifiedMetricSpec,
		ShelfConfig,
		SourceDomain
	} from '$lib/types/query';
	import {
		BarChart3,
		ChevronDown,
		Flame,
		HelpCircle,
		LineChart,
		Plus,
		Radar,
		ScatterChart,
		Table2,
		X
	} from 'lucide-svelte';

	interface Props {
		domain: Domain;
		catalog: DimensionsCatalog | null;
		groupBy: string[];
		selectedMetrics: string[];
		qualifiedMetrics: QualifiedMetricSpec[];
		columns: ColumnMeta[];
		shelf: ShelfConfig;
		section?: 'controls' | 'builder' | 'all';
		onGroupByChange: (gb: string[]) => void;
		onMetricsChange: (m: string[]) => void;
		onQualifiedChange: (qm: QualifiedMetricSpec[]) => void;
	}

	let {
		domain,
		catalog,
		groupBy,
		selectedMetrics,
		qualifiedMetrics,
		columns,
		shelf,
		section = 'all',
		onGroupByChange,
		onMetricsChange,
		onQualifiedChange
	}: Props = $props();

	const GROUP_OPTIONS = [
		{ key: 'player', label: 'Player' },
		{ key: 'team', label: 'Team' },
		{ key: 'opposition', label: 'Opposition' },
		{ key: 'venue', label: 'Ground' },
		{ key: 'host_country', label: 'Country' },
		{ key: 'calendar_year', label: 'Year' },
		{ key: 'season', label: 'Season' },
		{ key: 'competition', label: 'Competition' },
		{ key: 'format', label: 'Format' },
		{ key: 'batting_position', label: 'Bat Pos' },
		{ key: 'bowling_role', label: 'Bowl Role' },
		{ key: 'phase_group', label: 'Phase / PP' },
		{ key: 'bowler_category', label: 'Pace/Spin' },
		{ key: 'innings_number', label: 'Innings #' }
	];

	const CHART_MODES: Array<{ id: ChartMode; label: string }> = [
		{ id: 'table', label: 'Table' },
		{ id: 'bar', label: 'Bar' },
		{ id: 'line', label: 'Line' },
		{ id: 'scatter', label: 'Scatter / Bubble' },
		{ id: 'radar', label: 'Radar / Spider' }
	];

	const PHASE_CHOICES: Array<[string, string]> = [
		['', 'All Overs'],
		['any_powerplay', 'Powerplay (Any)'],
		['mandatory_pp', 'Mandatory PP (PP1)'],
		['batting_pp', 'Batting PP'],
		['bowling_pp', 'Bowling PP'],
		['middle', 'Middle Overs'],
		['death', 'Death Overs'],
		['new_ball', 'Test New Ball (1–15)'],
		['first_change', 'Test 1st Change (16–35)'],
		['old_ball', 'Test Old Ball (36–60)'],
		['worn_ball', 'Test Worn Ball (61–80)'],
		['second_new_ball', 'Test 2nd New Ball (81+)']
	];

	// Inline phase/domain qualifier builder state
	let qSource = $state<SourceDomain>('batting');
	let qPhase = $state<string>('death');
	let qBowlerCat = $state<'' | 'pace' | 'spin'>('');
	let qMetric = $state<string>('true_sr_index');

	$effect(() => {
		if (domain === 'team') {
			if (qSource !== 'team_bat' && qSource !== 'team_bowl') qSource = 'team_bat';
		} else if (domain === 'bowling') {
			qSource = 'bowling';
		} else if (domain === 'batting') {
			qSource = 'batting';
		}
	});

	let qMetricPool = $derived.by(() => {
		if (!catalog) return [];
		const isBowl = qSource === 'bowling' || qSource === 'team_bowl';
		const raw = isBowl ? catalog.metrics.bowling ?? [] : catalog.metrics.batting ?? [];
		return raw.filter((m) => m.key !== 'matches' && m.key !== 'innings');
	});

	$effect(() => {
		const validKeys = new Set(qMetricPool.map((m) => m.key));
		if (qMetricPool.length > 0 && !validKeys.has(qMetric)) {
			qMetric = qMetricPool.find((m) => m.key.startsWith('true_'))?.key ?? qMetricPool[0].key;
		}
	});

	let domainMetrics = $derived(catalog?.metrics[domain] ?? []);
	let metricCategories = $derived.by(() => {
		const groups: Array<{ id: string; title: string; items: typeof domainMetrics }> = [
			{ id: 'positional', title: 'Positional', items: [] },
			{ id: 'true', title: 'True (Ball)', items: [] },
			{ id: 'composite', title: 'Impact / AR', items: [] },
			{ id: 'traditional', title: 'Standard', items: [] }
		];
		for (const m of domainMetrics) {
			const cat = m.category ?? 'traditional';
			const g = groups.find((x) => x.id === cat) ?? groups[3];
			g.items.push(m);
		}
		return groups.filter((g) => g.items.length > 0);
	});

	let dimCols = $derived(columns.filter((c) => c.role === 'dimension' && !c.key.endsWith('_id')));
	let metricCols = $derived(columns.filter((c) => c.role === 'metric'));
	let allPlotCols = $derived([...dimCols, ...metricCols]);

	function selectChartMode(modeId: ChartMode) {
		shelf.chartMode = modeId;
		if (modeId === 'bar') {
			const curX = columns.find((c) => c.key === shelf.x);
			if (curX?.role === 'metric' && dimCols.length > 0) {
				shelf.x = dimCols[0].key;
			}
		} else if (modeId === 'scatter') {
			const curX = columns.find((c) => c.key === shelf.x);
			if (curX?.role === 'dimension' && metricCols.length >= 2) {
				shelf.x = metricCols[0].key;
				if (shelf.y === shelf.x) shelf.y = metricCols[1].key;
			}
		}
	}

	function toggleGroup(k: string) {
		if (groupBy.includes(k)) {
			if (groupBy.length > 1) onGroupByChange(groupBy.filter((x) => x !== k));
		} else {
			onGroupByChange([...groupBy, k]);
		}
	}

	function toggleMetric(k: string) {
		if (selectedMetrics.includes(k)) {
			if (selectedMetrics.length + qualifiedMetrics.length > 1) {
				onMetricsChange(selectedMetrics.filter((x) => x !== k));
			}
		} else {
			onMetricsChange([...selectedMetrics, k]);
		}
	}

	function addQualifiedMetric() {
		const mObj = qMetricPool.find((m) => m.key === qMetric);
		if (!mObj) return;
		const pLbl = PHASE_CHOICES.find((p) => p[0] === qPhase)?.[1] ?? '';
		const catLbl = qBowlerCat ? (qBowlerCat === 'spin' ? 'vs Spin' : 'vs Pace') : '';
		const prefix = [pLbl && qPhase ? pLbl.replace(' (Any)', '').replace('Test ', '') : '', catLbl]
			.filter(Boolean)
			.join(' ');
		const alias = `qm_${qSource}_${qPhase || 'all'}_${qBowlerCat || 'all'}_${qMetric}`.replace(/[^A-Za-z0-9_]/g, '_');
		if (qualifiedMetrics.some((q) => q.alias === alias)) return;
		const next: QualifiedMetricSpec = {
			alias,
			metric: qMetric,
			source_domain: qSource,
			phase: qPhase || null,
			bowler_category: qBowlerCat || null,
			label: prefix ? `${prefix} ${mObj.label}` : mObj.label
		};
		onQualifiedChange([...qualifiedMetrics, next]);
	}

	function removeQualifiedMetric(alias: string) {
		if (selectedMetrics.length + qualifiedMetrics.length <= 1) return;
		onQualifiedChange(qualifiedMetrics.filter((q) => q.alias !== alias));
	}

	function toggleRadarAxis(k: string) {
		if (shelf.radarAxes.includes(k)) {
			if (shelf.radarAxes.length > 3) {
				shelf.radarAxes = shelf.radarAxes.filter((x) => x !== k);
			}
		} else {
			shelf.radarAxes = [...shelf.radarAxes, k];
		}
	}
</script>

<div
	class="{section === 'controls'
		? 'border-b border-slate-800/80 bg-[#0a101d]/95 px-4 py-2'
		: section === 'builder'
			? 'space-y-2.5 border-t border-slate-800/80 bg-[#0a101d]/95 px-4 py-3'
			: 'space-y-2.5 border-b border-slate-800/80 bg-[#0a101d]/95 px-4 py-3'}"
>
	{#if section === 'controls' || section === 'all'}
		<!-- Row 1: Compact Mode Switcher, Inline Axis / Scaling Encodings & Quick Jump -->
		<div class="flex flex-wrap items-center justify-between gap-2 text-xs">
			<div class="flex flex-wrap items-center gap-2">
				<div class="flex flex-wrap items-center gap-1 rounded-xl border border-slate-800/90 bg-slate-950 p-0.5">
					{#each CHART_MODES as mode}
						<button
							type="button"
							onclick={() => selectChartMode(mode.id)}
							class="inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1 text-xs font-semibold transition {shelf.chartMode ===
							mode.id
								? 'bg-emerald-500 text-slate-950 shadow'
								: 'text-slate-400 hover:text-slate-100'}"
						>
							{#if mode.id === 'table'}
								<Table2 class="h-3.5 w-3.5" />
							{:else if mode.id === 'bar'}
								<BarChart3 class="h-3.5 w-3.5" />
							{:else if mode.id === 'line'}
								<LineChart class="h-3.5 w-3.5" />
							{:else if mode.id === 'scatter'}
								<ScatterChart class="h-3.5 w-3.5" />
							{:else}
								<Radar class="h-3.5 w-3.5" />
							{/if}
							{mode.label}
						</button>
					{/each}
				</div>

				{#if shelf.chartMode === 'table'}
					<button
						type="button"
						onclick={() => (shelf.heatmapEnabled = !shelf.heatmapEnabled)}
						class="inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-medium transition {shelf.heatmapEnabled
							? 'border-emerald-500/50 bg-emerald-500/15 text-emerald-200'
							: 'border-slate-700 bg-slate-900 text-slate-400'}"
					>
						<Flame class="h-3.5 w-3.5" /> Heatmap: {shelf.heatmapEnabled ? 'ON' : 'OFF'}
					</button>
				{:else if shelf.chartMode === 'radar'}
					<div class="inline-flex items-center gap-1.5">
						<span class="text-[10px] font-bold tracking-wider text-slate-400 uppercase"
							>Scale:</span
						>
						<div class="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-0.5 text-[11px]">
							<button
								type="button"
								onclick={() => (shelf.radarScaleMode = 'index_100')}
								class="rounded-md px-2 py-0.5 font-medium transition {shelf.radarScaleMode ===
								'index_100'
									? 'bg-emerald-500 text-slate-950'
									: 'text-slate-400 hover:text-white'}"
							>
								Index-Centered (100)
							</button>
							<button
								type="button"
								onclick={() => (shelf.radarScaleMode = 'percentile')}
								class="rounded-md px-2 py-0.5 font-medium transition {shelf.radarScaleMode ===
								'percentile'
									? 'bg-sky-500 text-slate-950'
									: 'text-slate-400 hover:text-white'}"
							>
								Cohort Percentile
							</button>
						</div>
					</div>
				{:else}
					<div class="flex flex-wrap items-center gap-1.5">
						<label class="flex items-center gap-1">
							<span class="text-[10px] font-semibold text-slate-400 uppercase">X</span>
							<select
								bind:value={shelf.x}
								aria-label="X Axis"
								class="max-w-[165px] rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-100"
							>
								{#each allPlotCols as c}
									<option value={c.key}>{c.label}</option>
								{/each}
							</select>
						</label>

						<label class="flex items-center gap-1">
							<span class="text-[10px] font-semibold text-slate-400 uppercase">Y</span>
							<select
								bind:value={shelf.y}
								aria-label="Y Axis"
								class="max-w-[165px] rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-100"
							>
								{#each metricCols as c}
									<option value={c.key}>{c.label}</option>
								{/each}
							</select>
						</label>

						<label class="flex items-center gap-1">
							<span class="text-[10px] font-semibold text-slate-400 uppercase">Color</span>
							<select
								bind:value={shelf.color}
								aria-label="Color channel"
								class="max-w-[120px] rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-100"
							>
								<option value="">None</option>
								{#each allPlotCols as c}
									<option value={c.key}>{c.label}</option>
								{/each}
							</select>
						</label>

						{#if shelf.chartMode === 'scatter'}
							<label class="flex items-center gap-1">
								<span class="text-[10px] font-semibold text-amber-400 uppercase">Size</span>
								<select
									bind:value={shelf.size}
									aria-label="Bubble Size"
									class="max-w-[130px] rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-100"
								>
									<option value="">Uniform</option>
									{#each metricCols as c}
										<option value={c.key}>{c.label}</option>
									{/each}
								</select>
							</label>
						{/if}

						{#if shelf.chartMode === 'line'}
							<label class="flex items-center gap-1">
								<span class="text-[10px] font-semibold text-amber-400 uppercase">Width</span>
								<select
									bind:value={shelf.strokeWidth}
									aria-label="Line Width"
									class="max-w-[130px] rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-100"
								>
									<option value="">Uniform</option>
									{#each metricCols as c}
										<option value={c.key}>{c.label}</option>
									{/each}
								</select>
							</label>
						{/if}

						<label class="flex items-center gap-1">
							<span class="text-[10px] font-semibold text-slate-400 uppercase">Facet</span>
							<select
								bind:value={shelf.facet}
								aria-label="Facet"
								class="max-w-[115px] rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-100"
							>
								<option value="">None</option>
								{#each dimCols as c}
									<option value={c.key}>{c.label}</option>
								{/each}
							</select>
						</label>
					</div>
				{/if}
			</div>

			{#if section === 'controls'}
				<button
					type="button"
					onclick={() =>
						document.getElementById('data-shelf-builder')?.scrollIntoView({ behavior: 'smooth' })}
					class="inline-flex items-center gap-1.5 rounded-lg border border-slate-700/80 bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-slate-300 transition hover:border-emerald-500/50 hover:text-emerald-200"
				>
					<span>Metrics &amp; Phases</span>
					<span
						class="font-mono-num rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-300"
					>
						{selectedMetrics.length + qualifiedMetrics.length}
					</span>
					<ChevronDown class="h-3.5 w-3.5" />
				</button>
			{/if}
		</div>
	{/if}

	{#if section === 'builder' || section === 'all'}
		<div id="data-shelf-builder" class="space-y-2.5">
			<!-- Group By + Categorized Metrics Selector -->
			<div class="grid gap-2 xl:grid-cols-12">
				<div
					class="flex flex-wrap items-center gap-1 rounded-xl border border-slate-800/80 bg-slate-950/75 px-2.5 py-1.5 xl:col-span-4"
				>
					<span class="mr-1 text-[10px] font-bold tracking-wider text-slate-500 uppercase"
						>Group</span
					>
					{#each GROUP_OPTIONS as g}
						<button
							type="button"
							onclick={() => toggleGroup(g.key)}
							class="rounded-md px-2 py-0.5 text-[11px] font-medium transition {groupBy.includes(
								g.key
							)
								? 'bg-sky-500/20 text-sky-200 ring-1 ring-sky-500/50'
								: 'bg-slate-900 text-slate-400 hover:text-slate-200'}"
						>
							{g.label}
						</button>
					{/each}
				</div>

				<div
					class="space-y-1.5 rounded-xl border border-slate-800/80 bg-slate-950/75 px-2.5 py-1.5 xl:col-span-8"
				>
					{#each metricCategories as cat}
						<div class="flex flex-wrap items-center gap-1">
							<span
								class="w-16 shrink-0 text-[9px] font-bold tracking-wider uppercase {cat.id ===
								'true'
									? 'text-cyan-400'
									: cat.id === 'positional'
										? 'text-emerald-400'
										: cat.id === 'composite'
											? 'text-amber-400'
											: 'text-slate-500'}"
							>
								{cat.title}
							</span>
							{#each cat.items as m}
								<div class="inline-flex items-center">
									<button
										type="button"
										onclick={() => toggleMetric(m.key)}
										class="rounded-md px-2 py-0.5 text-[11px] font-medium transition {selectedMetrics.includes(
											m.key
										)
											? cat.id === 'true'
												? 'bg-cyan-500/20 text-cyan-200 ring-1 ring-cyan-500/50'
												: cat.id === 'composite'
													? 'bg-amber-500/20 text-amber-200 ring-1 ring-amber-500/50'
													: 'bg-emerald-500/20 text-emerald-200 ring-1 ring-emerald-500/50'
											: 'bg-slate-900 text-slate-400 hover:text-slate-200'}"
									>
										{m.label}
									</button>
									{#if cat.id !== 'traditional' || m.key.includes('match_factor')}
										<a
											href="/metrics#{m.key}"
											title="Formula & explanation for {m.label}"
											class="ml-0.5 text-slate-600 transition hover:text-emerald-300"
										>
											<HelpCircle class="h-3 w-3" />
										</a>
									{/if}
								</div>
							{/each}
						</div>
					{/each}
				</div>
			</div>

			<!-- Unrestricted Inline Phase & Cross-Domain Metric Qualifier Builder -->
			<div
				class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800/80 bg-slate-950/75 px-3 py-2 text-xs"
			>
				<div class="flex flex-wrap items-center gap-1.5">
					<span class="text-[10px] font-bold tracking-wider text-violet-300 uppercase">
						Inline Phase / Cross-Axis:
					</span>

					<select
						bind:value={qSource}
						aria-label="Inline metric domain"
						class="rounded-md border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-100"
					>
						{#if domain === 'team'}
							<option value="team_bat">Team Batting</option>
							<option value="team_bowl">Team Bowling</option>
						{:else}
							<option value="batting">Batting</option>
							<option value="bowling">Bowling</option>
						{/if}
					</select>

					<select
						bind:value={qPhase}
						aria-label="Inline metric phase"
						class="rounded-md border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-amber-200"
					>
						{#each PHASE_CHOICES as [pk, plbl]}
							<option value={pk}>{plbl}</option>
						{/each}
					</select>

					<select
						bind:value={qBowlerCat}
						aria-label="Inline bowler type"
						class="rounded-md border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-200"
					>
						<option value="">All Bowlers</option>
						<option value="pace">vs Pace</option>
						<option value="spin">vs Spin</option>
					</select>

					<select
						bind:value={qMetric}
						aria-label="Inline metric choice"
						class="max-w-[230px] rounded-md border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-100"
					>
						{#each qMetricPool as m}
							<option value={m.key}>{m.label}</option>
						{/each}
					</select>

					<button
						type="button"
						onclick={addQualifiedMetric}
						class="inline-flex items-center gap-1 rounded-md border border-violet-500/40 bg-violet-500/15 px-2.5 py-1 text-[11px] font-semibold text-violet-200 transition hover:bg-violet-500/25"
					>
						<Plus class="h-3 w-3" /> Add Column / Spoke
					</button>
				</div>

				{#if qualifiedMetrics.length > 0}
					<div class="flex flex-wrap items-center gap-1">
						{#each qualifiedMetrics as qm}
							<span
								class="inline-flex items-center gap-1 rounded-full border border-violet-500/40 bg-violet-500/15 px-2 py-0.5 text-[10px] font-medium text-violet-200"
							>
								{qm.label ?? qm.metric}
								<button
									type="button"
									onclick={() => removeQualifiedMetric(qm.alias)}
									class="rounded-full p-0.5 hover:bg-violet-400/20 hover:text-white"
								>
									<X class="h-2.5 w-2.5" />
								</button>
							</span>
						{/each}
					</div>
				{/if}
			</div>

			{#if shelf.chartMode === 'radar'}
				<div
					class="flex flex-wrap items-center gap-1.5 rounded-xl border border-slate-800/80 bg-slate-950/85 px-3 py-2 text-xs"
				>
					<span class="mr-1 text-[10px] font-bold tracking-wider text-slate-400 uppercase"
						>Spider Spokes (3–8):</span
					>
					{#each metricCols as mc}
						<button
							type="button"
							onclick={() => toggleRadarAxis(mc.key)}
							class="rounded-md px-2 py-0.5 text-[11px] font-medium transition {shelf.radarAxes.includes(
								mc.key
							)
								? 'bg-violet-500/25 text-violet-200 ring-1 ring-violet-400/60'
								: 'bg-slate-900 text-slate-400 hover:text-slate-200'}"
						>
							{mc.label}
						</button>
					{/each}
				</div>
			{/if}
		</div>
	{/if}
</div>

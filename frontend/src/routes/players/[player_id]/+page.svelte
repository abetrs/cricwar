<script lang="ts">
	import { page } from '$app/stores';
	import {
		fetchPlayerAppearances,
		fetchPlayerProfile,
		fetchPlayerSplits,
		runDrilldown
	} from '$lib/api/client';
	import MatchDrilldownDrawer from '$lib/components/MatchDrilldownDrawer.svelte';
	import PlayerSplitsChart from '$lib/components/player/PlayerSplitsChart.svelte';
	import {
		getSavedPlayerView,
		setSavedPlayerView,
		type PlayerSplitTab as SplitTab
	} from '$lib/stores/workspace.svelte';
	import type {
		DrilldownResponse,
		FilterCondition,
		PlayerFilterState,
		PlayerProfileResponse,
		PlayerSplitsResponse
	} from '$lib/types/query';
	import {
		AlertTriangle,
		ArrowLeft,
		ExternalLink,
		Filter,
		HelpCircle,
		ListTree,
		Loader2,
		RotateCcw,
		Sparkles
	} from 'lucide-svelte';

	let playerId = $derived($page.params.player_id ?? '');

	function defaultFilters(): PlayerFilterState {
		return {
			format: 'ALL',
			year_min: '',
			year_max: '',
			opposition_id: '',
			host_country: '',
			home_away_neutral: '',
			powerplay_filter: '',
			over_min: '',
			over_max: ''
		};
	}

	let filters = $state<PlayerFilterState>(defaultFilters());
	let discipline = $state<'batting' | 'bowling'>('batting');
	let activeTab = $state<SplitTab>('year');
	let chartMetric = $state<string>('runs');

	let profile = $state<PlayerProfileResponse | null>(null);
	let splits = $state<PlayerSplitsResponse | null>(null);
	let appearances = $state<DrilldownResponse | null>(null);
	let loading = $state(true);
	let error = $state<string | null>(null);
	let initializedForPlayer = '';

	// Drill-Down Drawer state
	let drillOpen = $state(false);
	let drillTitle = $state('');
	let drillSubtitle = $state('');
	let drillLoading = $state(false);
	let drillError = $state<string | null>(null);
	let drillData = $state<DrilldownResponse | null>(null);

	const PHASE_PILLS: Array<[string, string]> = [
		['', 'All Overs'],
		['any_powerplay', 'Any PP'],
		['mandatory_pp', 'Mandatory PP'],
		['batting_pp', 'Batting PP'],
		['bowling_pp', 'Bowling PP'],
		['middle', 'Middle'],
		['death', 'Death'],
		['new_ball', 'New Ball (1–15)'],
		['first_change', '1st Change (16–35)'],
		['old_ball', 'Old Ball (36–60)'],
		['worn_ball', 'Worn Ball (61–80)'],
		['second_new_ball', '2nd New Ball (81+)']
	];

	function isBallLevel(): boolean {
		return Boolean(filters.powerplay_filter || filters.over_min || filters.over_max);
	}

	async function loadAll(autoPickDiscipline = false) {
		if (!playerId) return;
		loading = true;
		error = null;
		try {
			const prof = await fetchPlayerProfile(playerId, filters);
			profile = prof;

			if (autoPickDiscipline) {
				const batRuns = Number(prof.active_batting?.runs ?? 0);
				const bowlWkts = Number(prof.active_bowling?.wickets ?? 0);
				if (bowlWkts > 50 && batRuns < bowlWkts * 8) {
					discipline = 'bowling';
					chartMetric = 'wickets';
				} else {
					discipline = 'batting';
					chartMetric = 'runs';
				}
			}

			const [sp, app] = await Promise.all([
				fetchPlayerSplits(playerId, discipline, filters),
				fetchPlayerAppearances(playerId, discipline, filters, 120, 0)
			]);
			splits = sp;
			appearances = app;
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
		} finally {
			loading = false;
		}
	}

	$effect(() => {
		const pid = playerId;
		if (pid && pid !== initializedForPlayer) {
			initializedForPlayer = pid;
			const saved = getSavedPlayerView(pid);
			if (saved) {
				filters = { ...saved.filters };
				discipline = saved.discipline;
				activeTab = saved.activeTab;
				chartMetric = saved.chartMetric;
				profile = saved.profile;
				splits = saved.splits;
				appearances = saved.appearances;
				loading = false;
				error = null;
			} else {
				filters = defaultFilters();
				activeTab = 'year';
				loadAll(true);
			}
		}
	});

	$effect(() => {
		const pid = initializedForPlayer;
		if (!pid || pid !== playerId || !profile) return;
		setSavedPlayerView(pid, {
			filters: { ...filters },
			discipline,
			activeTab,
			chartMetric,
			profile,
			splits,
			appearances
		});
	});

	async function onDisciplineSwitch(next: 'batting' | 'bowling') {
		if (discipline === next) return;
		discipline = next;
		chartMetric = next === 'batting' ? 'runs' : 'wickets';
		loading = true;
		try {
			const [sp, app] = await Promise.all([
				fetchPlayerSplits(playerId, discipline, filters),
				fetchPlayerAppearances(playerId, discipline, filters, 120, 0)
			]);
			splits = sp;
			appearances = app;
		} finally {
			loading = false;
		}
	}

	function resetRibbon() {
		filters = defaultFilters();
		loadAll(false);
	}

	function num(v: unknown, digits = 0): string {
		if (v === null || v === undefined) return '—';
		const n = Number(v);
		if (!Number.isFinite(n)) return '—';
		return digits > 0 ? n.toFixed(digits) : n.toLocaleString();
	}

	function indexColor(val: unknown): string {
		const n = Number(val);
		if (!Number.isFinite(n)) return 'text-slate-300';
		if (n >= 120) return 'text-emerald-300';
		if (n >= 100) return 'text-sky-300';
		if (n >= 85) return 'text-amber-300';
		return 'text-rose-300';
	}

	function cleanDim(val: unknown): string {
		if (val === null || val === undefined) return '—';
		return String(val).replace(/^(test_|wb_)/, '').replaceAll('_', ' ');
	}

	let activeSplitRows = $derived.by(() => {
		if (!splits) return [];
		if (activeTab === 'year') return splits.by_year;
		if (activeTab === 'country') return splits.by_country;
		if (activeTab === 'opposition') return splits.by_opposition;
		if (activeTab === 'home_away') return splits.by_home_away;
		if (activeTab === 'position_role') return splits.by_position_or_role;
		if (activeTab === 'phase_pp') return splits.by_phase_powerplay;
		return [];
	});

	let splitDimMeta = $derived.by((): { key: string; idKey: string; label: string; mode: 'line' | 'bar' } => {
		if (activeTab === 'year')
			return { key: 'calendar_year', idKey: 'calendar_year', label: 'Year', mode: 'line' };
		if (activeTab === 'country')
			return { key: 'host_country', idKey: 'host_country', label: 'Host Country', mode: 'bar' };
		if (activeTab === 'opposition')
			return { key: 'opposition_name', idKey: 'opposition_id', label: 'Opposition', mode: 'bar' };
		if (activeTab === 'home_away')
			return { key: 'home_away_neutral', idKey: 'home_away_neutral', label: 'Venue Status', mode: 'bar' };
		if (activeTab === 'position_role') {
			return discipline === 'batting'
				? { key: 'batting_position', idKey: 'batting_position', label: 'Batting Position', mode: 'bar' }
				: { key: 'bowling_role', idKey: 'bowling_role', label: 'Bowling Role', mode: 'bar' };
		}
		return { key: 'phase_group', idKey: 'phase_group', label: 'Phase / Ball Age', mode: 'bar' };
	});

	let availableChartMetrics = $derived.by((): Array<[string, string, number | null]> => {
		if (activeTab === 'phase_pp' || isBallLevel()) {
			return discipline === 'batting'
				? [
						['runs', 'Runs', null],
						['true_avg_index', 'True Avg Index (100)', 100],
						['true_adj_avg', 'True Adj Avg', null],
						['true_sr_index', 'True SR Index (100)', 100],
						['true_adj_sr', 'True Adj SR', null],
						['true_boundary_pct_index', 'True Bdry % Index (100)', 100],
						['true_dot_pct_index', 'True Dot % Index (100)', 100]
					]
				: [
						['wickets', 'Wickets', null],
						['true_bowl_avg_index', 'True Bowl Avg Index (100)', 100],
						['true_adj_bowl_avg', 'True Adj Bowl Avg', null],
						['true_econ_index', 'True Econ Index (100)', 100],
						['true_adj_econ', 'True Adj Econ', null],
						['true_bowl_dot_pct_index', 'True Bowl Dot Index (100)', 100]
					];
		}
		return discipline === 'batting'
			? [
					['runs', 'Runs', null],
					['batting_average', 'Average', null],
					['pos_avg_index', 'Positional Avg Index (100)', 100],
					['pos_adj_avg', 'Positional Adj Avg', null],
					['pos_sr_index', 'Positional SR Index (100)', 100],
					['cricwar', 'CricWAR', 0]
				]
			: [
					['wickets', 'Wickets', null],
					['bowling_average', 'Bowling Avg', null],
					['pos_bowl_avg_index', 'Positional Bowl Avg Index (100)', 100],
					['pos_adj_bowl_avg', 'Positional Adj Bowl Avg', null],
					['pos_econ_index', 'Positional Econ Index (100)', 100],
					['cricwar', 'CricWAR', 0]
				];
	});

	$effect(() => {
		const keys = availableChartMetrics.map((m) => m[0]);
		if (!keys.includes(chartMetric)) {
			chartMetric = keys[0];
		}
	});

	async function openSplitDrilldown(row: Record<string, unknown>) {
		if (!profile) return;
		const conds: FilterCondition[] = [{ field: 'player_id', operator: 'eq', value: playerId }];
		if (filters.format && filters.format !== 'ALL')
			conds.push({ field: 'format', operator: 'eq', value: filters.format });
		if (filters.year_min && filters.year_max) {
			conds.push({
				field: 'calendar_year',
				operator: 'between',
				value: [Number(filters.year_min), Number(filters.year_max)]
			});
		} else if (filters.year_min) {
			conds.push({ field: 'calendar_year', operator: 'gte', value: Number(filters.year_min) });
		} else if (filters.year_max) {
			conds.push({ field: 'calendar_year', operator: 'lte', value: Number(filters.year_max) });
		}
		if (filters.opposition_id)
			conds.push({ field: 'opposition_id', operator: 'eq', value: filters.opposition_id });
		if (filters.host_country)
			conds.push({ field: 'host_country', operator: 'eq', value: filters.host_country });
		if (filters.home_away_neutral)
			conds.push({ field: 'home_away_neutral', operator: 'eq', value: filters.home_away_neutral });
		if (filters.powerplay_filter)
			conds.push({ field: 'powerplay_filter', operator: 'eq', value: filters.powerplay_filter });
		if (filters.over_min && filters.over_max) {
			conds.push({
				field: 'over_number',
				operator: 'between',
				value: [Number(filters.over_min), Number(filters.over_max)]
			});
		}

		const sliceKey = splitDimMeta.idKey;
		const sliceVal = row[sliceKey];
		const sliceFilters: Record<string, unknown> = {};
		if (sliceVal !== null && sliceVal !== undefined) {
			sliceFilters[sliceKey] = sliceVal;
		}

		drillOpen = true;
		drillTitle = `${profile.bio.name} · ${splitDimMeta.label}: ${cleanDim(row[splitDimMeta.key])}`;
		drillSubtitle = `${discipline === 'batting' ? 'Batting' : 'Bowling'} appearances in selected split`;
		drillLoading = true;
		drillError = null;
		drillData = null;

		try {
			drillData = await runDrilldown({
				query: {
					domain: discipline,
					view_mode: 'aggregate',
					group_by: ['player'],
					metrics: [],
					filters: { op: 'AND', conditions: conds },
					having: [],
					sort: [],
					limit: 200,
					offset: 0
				},
				slice_filters: sliceFilters,
				limit: 200
			});
		} catch (e) {
			drillError = e instanceof Error ? e.message : String(e);
		} finally {
			drillLoading = false;
		}
	}
</script>

<div class="mx-auto w-full max-w-7xl space-y-5 px-5 py-5">
	<!-- Breadcrumb -->
	<div class="flex items-center justify-between">
		<a
			href="/players"
			class="inline-flex items-center gap-1.5 text-xs text-slate-400 transition hover:text-emerald-300"
		>
			<ArrowLeft class="h-3.5 w-3.5" /> Back to Player Directory
		</a>
		{#if loading}
			<span class="inline-flex items-center gap-1.5 text-xs text-emerald-300">
				<Loader2 class="h-3.5 w-3.5 animate-spin" /> Refreshing analytics...
			</span>
		{/if}
	</div>

	{#if error}
		<div class="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-sm text-rose-200">
			{error}
		</div>
	{:else if !profile}
		<div class="flex h-64 items-center justify-center text-sm text-slate-400">
			Loading player profile...
		</div>
	{:else}
		{@const bio = profile.bio}
		{@const bat = profile.active_batting}
		{@const bowl = profile.active_bowling}

		<!-- Hero Bio Card -->
		<section class="cw-surface rounded-2xl p-5">
			<div class="flex flex-wrap items-start justify-between gap-4">
				<div>
					<div class="flex flex-wrap items-center gap-2.5">
						<h1 class="font-display text-2xl font-black tracking-tight text-white">{bio.name}</h1>
						{#if bio.country}
							<span
								class="rounded-full border border-emerald-500/30 bg-emerald-500/15 px-2.5 py-0.5 text-xs font-semibold text-emerald-300"
							>
								{bio.country}
							</span>
						{/if}
						{#if bio.debut_year && bio.last_year}
							<span class="font-mono-num rounded-full bg-slate-800 px-2.5 py-0.5 text-xs text-slate-300">
								{bio.debut_year}–{bio.last_year}
							</span>
						{/if}
					</div>
					{#if bio.full_name && bio.full_name !== bio.name}
						<p class="mt-0.5 text-xs text-slate-400">{bio.full_name}</p>
					{/if}
					<div class="mt-3 flex flex-wrap items-center gap-2 text-xs text-slate-300">
						{#if bio.batting_hand}
							<span class="rounded-md bg-slate-800/90 px-2 py-0.5">Bat: <strong>{bio.batting_hand}</strong></span>
						{/if}
						{#if bio.bowling_style}
							<span class="rounded-md bg-slate-800/90 px-2 py-0.5"
								>Bowl: <strong>{bio.bowling_style}</strong>
								{#if bio.bowling_category}({bio.bowling_category}){/if}
							</span>
						{/if}
						<span class="font-mono-num rounded-md bg-slate-800/90 px-2 py-0.5">
							<strong>{bio.total_matches.toLocaleString()}</strong> career matches
						</span>
						{#if bio.cricsheet_id}
							<span class="font-mono rounded-md bg-slate-950 px-2 py-0.5 text-[10px] text-slate-500">
								ID: {bio.cricsheet_id}
							</span>
						{/if}
					</div>
				</div>

				<div class="flex flex-wrap items-center gap-2">
					{#if bio.espn_player_url}
						<a
							href={bio.espn_player_url}
							target="_blank"
							rel="noopener noreferrer"
							class="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-1.5 text-xs font-semibold text-emerald-300 transition hover:bg-emerald-500/20 hover:text-white"
						>
							<span>ESPNcricinfo Profile</span>
							<ExternalLink class="h-3.5 w-3.5" />
						</a>
					{/if}
				</div>
			</div>

			<!-- All-Format Career Matrix -->
			{#if profile.format_batting.length > 0 || profile.format_bowling.length > 0}
				<div class="mt-4 grid gap-3 border-t border-slate-800/80 pt-4 lg:grid-cols-2">
					{#if profile.format_batting.length > 0}
						<div class="overflow-x-auto rounded-xl border border-slate-800/80 bg-slate-950/70">
							<div class="border-b border-slate-800/80 px-3 py-1.5 text-[10px] font-bold tracking-wider text-slate-400 uppercase">
								Career Batting by Format (Click format to filter)
							</div>
							<table class="w-full text-left text-[11px]">
								<thead class="text-[10px] text-slate-500 uppercase">
									<tr>
										<th class="px-2.5 py-1.5">Fmt</th>
										<th class="px-2 py-1.5 text-right">Mat</th>
										<th class="px-2 py-1.5 text-right">Runs</th>
										<th class="px-2 py-1.5 text-right">Avg</th>
										<th class="px-2 py-1.5 text-right">SR</th>
										<th class="px-2 py-1.5 text-right">100/50</th>
										<th class="px-2 py-1.5 text-right text-emerald-400">Pos Avg Idx</th>
										<th class="px-2 py-1.5 text-right text-sky-400">Pos Adj Avg</th>
										<th class="px-2.5 py-1.5 text-right">WAR</th>
									</tr>
								</thead>
								<tbody class="font-mono-num divide-y divide-slate-800/60">
									{#each profile.format_batting as row}
										<tr
											onclick={() => {
												filters.format = String(row.format);
												discipline = 'batting';
												loadAll(false);
											}}
											class="cursor-pointer transition hover:bg-emerald-500/10 {filters.format === row.format
												? 'bg-emerald-500/15'
												: ''}"
										>
											<td class="px-2.5 py-1.5 font-sans font-semibold text-emerald-300"
												>{String(row.format).replace('FRANCHISE_', '')}</td
											>
											<td class="px-2 py-1.5 text-right text-slate-300">{num(row.matches)}</td>
											<td class="px-2 py-1.5 text-right font-semibold text-white">{num(row.runs)}</td>
											<td class="px-2 py-1.5 text-right text-slate-200">{num(row.batting_average, 2)}</td>
											<td class="px-2 py-1.5 text-right text-slate-300">{num(row.strike_rate, 1)}</td>
											<td class="px-2 py-1.5 text-right text-slate-400"
												>{num(row.hundreds)}/{num(row.fifties)}</td
											>
											<td class="px-2 py-1.5 text-right font-semibold {indexColor(row.pos_avg_index)}"
												>{num(row.pos_avg_index, 1)}</td
											>
											<td class="px-2 py-1.5 text-right text-sky-300">{num(row.pos_adj_avg, 2)}</td>
											<td class="px-2.5 py-1.5 text-right text-slate-200">{num(row.cricwar, 1)}</td>
										</tr>
									{/each}
								</tbody>
							</table>
						</div>
					{/if}

					{#if profile.format_bowling.length > 0}
						<div class="overflow-x-auto rounded-xl border border-slate-800/80 bg-slate-950/70">
							<div class="border-b border-slate-800/80 px-3 py-1.5 text-[10px] font-bold tracking-wider text-slate-400 uppercase">
								Career Bowling by Format (Click format to filter)
							</div>
							<table class="w-full text-left text-[11px]">
								<thead class="text-[10px] text-slate-500 uppercase">
									<tr>
										<th class="px-2.5 py-1.5">Fmt</th>
										<th class="px-2 py-1.5 text-right">Mat</th>
										<th class="px-2 py-1.5 text-right">Wkts</th>
										<th class="px-2 py-1.5 text-right">Avg</th>
										<th class="px-2 py-1.5 text-right">Econ</th>
										<th class="px-2 py-1.5 text-right">5w</th>
										<th class="px-2 py-1.5 text-right text-emerald-400">Pos Avg Idx</th>
										<th class="px-2 py-1.5 text-right text-sky-400">Pos Adj Avg</th>
										<th class="px-2.5 py-1.5 text-right">WAR</th>
									</tr>
								</thead>
								<tbody class="font-mono-num divide-y divide-slate-800/60">
									{#each profile.format_bowling as row}
										<tr
											onclick={() => {
												filters.format = String(row.format);
												discipline = 'bowling';
												loadAll(false);
											}}
											class="cursor-pointer transition hover:bg-sky-500/10 {filters.format === row.format &&
											discipline === 'bowling'
												? 'bg-sky-500/15'
												: ''}"
										>
											<td class="px-2.5 py-1.5 font-sans font-semibold text-sky-300"
												>{String(row.format).replace('FRANCHISE_', '')}</td
											>
											<td class="px-2 py-1.5 text-right text-slate-300">{num(row.matches)}</td>
											<td class="px-2 py-1.5 text-right font-semibold text-white">{num(row.wickets)}</td>
											<td class="px-2 py-1.5 text-right text-slate-200">{num(row.bowling_average, 2)}</td>
											<td class="px-2 py-1.5 text-right text-slate-300">{num(row.economy_rate, 2)}</td>
											<td class="px-2 py-1.5 text-right text-slate-400">{num(row.five_wickets)}</td>
											<td class="px-2 py-1.5 text-right font-semibold {indexColor(row.pos_bowl_avg_index)}"
												>{num(row.pos_bowl_avg_index, 1)}</td
											>
											<td class="px-2 py-1.5 text-right text-sky-300"
												>{num(row.pos_adj_bowl_avg, 2)}</td
											>
											<td class="px-2.5 py-1.5 text-right text-slate-200">{num(row.cricwar, 1)}</td>
										</tr>
									{/each}
								</tbody>
							</table>
						</div>
					{/if}
				</div>
			{/if}
		</section>

		<!-- Live Interactive Filter Ribbon -->
		<section class="cw-surface rounded-2xl p-4">
			<div class="mb-3 flex flex-wrap items-center justify-between gap-2">
				<div class="flex items-center gap-3">
					<span class="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-200">
						<Filter class="h-3.5 w-3.5 text-emerald-400" /> Live Filter Ribbon
					</span>
					<div class="inline-flex rounded-lg border border-slate-800 bg-slate-950 p-0.5 text-xs">
						<button
							type="button"
							onclick={() => onDisciplineSwitch('batting')}
							class="rounded-md px-3 py-1 font-semibold transition {discipline === 'batting'
								? 'bg-emerald-500 text-slate-950'
								: 'text-slate-400 hover:text-white'}"
						>
							Batting
						</button>
						<button
							type="button"
							onclick={() => onDisciplineSwitch('bowling')}
							class="rounded-md px-3 py-1 font-semibold transition {discipline === 'bowling'
								? 'bg-sky-500 text-slate-950'
								: 'text-slate-400 hover:text-white'}"
						>
							Bowling
						</button>
					</div>
				</div>

				<div class="flex items-center gap-2">
					<button
						type="button"
						onclick={resetRibbon}
						class="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 text-[11px] text-slate-300 hover:border-slate-500 hover:text-white"
					>
						<RotateCcw class="h-3 w-3" /> Reset
					</button>
					<button
						type="button"
						onclick={() => loadAll(false)}
						class="inline-flex items-center gap-1 rounded-md bg-emerald-500 px-3 py-1 text-[11px] font-semibold text-slate-950 hover:bg-emerald-400"
					>
						<Sparkles class="h-3 w-3" /> Apply
					</button>
				</div>
			</div>

			<div class="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-6">
				<div>
					<label for="pf-fmt" class="mb-1 block text-[10px] text-slate-400 uppercase">Format</label>
					<select
						id="pf-fmt"
						bind:value={filters.format}
						onchange={() => loadAll(false)}
						class="w-full rounded-md border border-slate-800 bg-slate-950 px-2 py-1.5 text-xs text-slate-100"
					>
						<option value="ALL">All Formats</option>
						{#each profile.filter_options.formats as f}
							<option value={f}>{f.replace('_', ' ')}</option>
						{/each}
					</select>
				</div>

				<div>
					<label for="pf-opp" class="mb-1 block text-[10px] text-slate-400 uppercase">Opposition</label>
					<select
						id="pf-opp"
						bind:value={filters.opposition_id}
						onchange={() => loadAll(false)}
						class="w-full rounded-md border border-slate-800 bg-slate-950 px-2 py-1.5 text-xs text-slate-100"
					>
						<option value="">All Oppositions</option>
						{#each profile.filter_options.oppositions as opp}
							<option value={opp.id}>{opp.label}</option>
						{/each}
					</select>
				</div>

				<div>
					<label for="pf-country" class="mb-1 block text-[10px] text-slate-400 uppercase"
						>Host Country</label
					>
					<select
						id="pf-country"
						bind:value={filters.host_country}
						onchange={() => loadAll(false)}
						class="w-full rounded-md border border-slate-800 bg-slate-950 px-2 py-1.5 text-xs text-slate-100"
					>
						<option value="">All Countries</option>
						{#each profile.filter_options.host_countries as hc}
							<option value={hc}>{hc}</option>
						{/each}
					</select>
				</div>

				<div>
					<label for="pf-han" class="mb-1 block text-[10px] text-slate-400 uppercase"
						>Home / Away</label
					>
					<select
						id="pf-han"
						bind:value={filters.home_away_neutral}
						onchange={() => loadAll(false)}
						class="w-full rounded-md border border-slate-800 bg-slate-950 px-2 py-1.5 text-xs text-slate-100"
					>
						<option value="">Any Venue</option>
						<option value="home">Home</option>
						<option value="away">Away</option>
						<option value="neutral">Neutral</option>
					</select>
				</div>

				<div class="grid grid-cols-2 gap-1.5">
					<div>
						<label for="pf-ymin" class="mb-1 block text-[10px] text-slate-400 uppercase">From Yr</label>
						<input
							id="pf-ymin"
							type="number"
							placeholder={String(bio.debut_year ?? 1877)}
							bind:value={filters.year_min}
							class="font-mono-num w-full rounded-md border border-slate-800 bg-slate-950 px-2 py-1.5 text-xs text-slate-100"
						/>
					</div>
					<div>
						<label for="pf-ymax" class="mb-1 block text-[10px] text-slate-400 uppercase">To Yr</label>
						<input
							id="pf-ymax"
							type="number"
							placeholder={String(bio.last_year ?? 2026)}
							bind:value={filters.year_max}
							class="font-mono-num w-full rounded-md border border-slate-800 bg-slate-950 px-2 py-1.5 text-xs text-slate-100"
						/>
					</div>
				</div>

				<div class="grid grid-cols-2 gap-1.5">
					<div>
						<label for="pf-omin" class="mb-1 block text-[10px] text-slate-400 uppercase">Over Min</label>
						<input
							id="pf-omin"
							type="number"
							min="1"
							placeholder="1"
							bind:value={filters.over_min}
							class="font-mono-num w-full rounded-md border border-slate-800 bg-slate-950 px-2 py-1.5 text-xs text-slate-100"
						/>
					</div>
					<div>
						<label for="pf-omax" class="mb-1 block text-[10px] text-slate-400 uppercase">Over Max</label>
						<input
							id="pf-omax"
							type="number"
							min="1"
							placeholder="50"
							bind:value={filters.over_max}
							class="font-mono-num w-full rounded-md border border-slate-800 bg-slate-950 px-2 py-1.5 text-xs text-slate-100"
						/>
					</div>
				</div>
			</div>

			<!-- Historical Powerplay & Test Ball-Age Pills -->
			<div class="mt-3 flex flex-wrap items-center gap-1.5 border-t border-slate-800/80 pt-3">
				<span class="mr-1 text-[10px] font-semibold tracking-wider text-slate-400 uppercase">
					Phase / Ball Age:
				</span>
				{#each PHASE_PILLS as [pk, plbl]}
					<button
						type="button"
						onclick={() => {
							filters.powerplay_filter = pk;
							loadAll(false);
						}}
						class="rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition {filters.powerplay_filter ===
						pk
							? 'border-amber-400 bg-amber-500/20 text-amber-200'
							: 'border-slate-800 bg-slate-950 text-slate-400 hover:border-slate-700 hover:text-slate-200'}"
					>
						{plbl}
					</button>
				{/each}
			</div>
		</section>

		{#if profile.granularity_scope === 'ball_by_ball_only' && profile.granularity_notice}
			<div
				class="flex items-center gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-4 py-2 text-xs text-amber-200"
			>
				<AlertTriangle class="h-4 w-4 shrink-0" />
				<span>{profile.granularity_notice}</span>
			</div>
		{/if}

		<!-- Filtered Overview KPI Cards (Exact 1-to-1 Streamlined Positional & True Pairs) -->
		<section>
			{#if discipline === 'batting'}
				{#if bat}
					<div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
						<div class="cw-surface rounded-xl p-3.5">
							<div class="text-[10px] font-semibold text-slate-400 uppercase">Runs / Innings</div>
							<div class="font-mono-num mt-1 text-2xl font-black text-white">{num(bat.runs)}</div>
							<div class="mt-0.5 text-[11px] text-slate-400">
								{num(bat.innings)} inn · {num(bat.not_outs)} NO · HS {num(bat.high_score)}
							</div>
						</div>

						<div class="cw-surface rounded-xl p-3.5">
							<div class="text-[10px] font-semibold text-slate-400 uppercase">Avg / Strike Rate</div>
							<div class="font-mono-num mt-1 text-2xl font-black text-white">
								{num(bat.batting_average, 2)}
							</div>
							<div class="mt-0.5 text-[11px] text-slate-400">
								SR <strong class="text-slate-200">{num(bat.strike_rate, 2)}</strong>
								{#if !isBallLevel()} · {num(bat.hundreds)}×100, {num(bat.fifties)}×50{/if}
							</div>
						</div>

						{#if !isBallLevel()}
							<div class="rounded-xl border border-emerald-500/30 bg-emerald-500/5 p-3.5">
								<div class="flex items-center justify-between text-[10px] font-semibold text-emerald-300 uppercase">
									<span>Positional Avg Index</span>
									<a href="/metrics#pos_avg_index" title="Formula"><HelpCircle class="h-3 w-3" /></a>
								</div>
								<div class="font-mono-num mt-1 text-2xl font-black {indexColor(bat.pos_avg_index)}">
									{num(bat.pos_avg_index, 1)}
								</div>
								<div class="mt-0.5 text-[11px] text-slate-400">
									Pos Adj Avg: <strong class="text-sky-300">{num(bat.pos_adj_avg, 2)}</strong>
								</div>
							</div>

							<div class="rounded-xl border border-sky-500/30 bg-sky-500/5 p-3.5">
								<div class="flex items-center justify-between text-[10px] font-semibold text-sky-300 uppercase">
									<span>Positional SR Index</span>
									<a href="/metrics#pos_sr_index" title="Formula"><HelpCircle class="h-3 w-3" /></a>
								</div>
								<div class="font-mono-num mt-1 text-2xl font-black {indexColor(bat.pos_sr_index)}">
									{num(bat.pos_sr_index, 1)}
								</div>
								<div class="mt-0.5 text-[11px] text-slate-400">
									Pos Adj SR: <strong class="text-sky-300">{num(bat.pos_adj_sr, 2)}</strong>
								</div>
							</div>

							<div class="cw-surface rounded-xl p-3.5">
								<div class="flex items-center justify-between text-[10px] font-semibold text-slate-400 uppercase">
									<span>Positional RPI Index</span>
									<a href="/metrics#pos_rpi_index" title="Formula"><HelpCircle class="h-3 w-3" /></a>
								</div>
								<div class="font-mono-num mt-1 text-2xl font-black {indexColor(bat.pos_rpi_index)}">
									{num(bat.pos_rpi_index, 1)}
								</div>
								<div class="mt-0.5 text-[11px] text-slate-400">
									Pos Adj RPI: <strong class="text-slate-200">{num(bat.pos_adj_rpi, 2)}</strong>
								</div>
							</div>

							<div class="rounded-xl border border-amber-500/30 bg-amber-500/5 p-3.5">
								<div class="flex items-center justify-between text-[10px] font-semibold text-amber-300 uppercase">
									<span>CricWAR (Bat)</span>
									<a href="/metrics#cricwar" title="Formula"><HelpCircle class="h-3 w-3" /></a>
								</div>
								<div class="font-mono-num mt-1 text-2xl font-black text-amber-300">
									{num(bat.cricwar, 2)}
								</div>
								<div class="mt-0.5 text-[11px] text-slate-400">Wins above positional par</div>
							</div>
						{:else}
							<div class="rounded-xl border border-cyan-500/30 bg-cyan-500/5 p-3.5">
								<div class="flex items-center justify-between text-[10px] font-semibold text-cyan-300 uppercase">
									<span>True Avg Index</span>
									<a href="/metrics#true_avg_index" title="Formula"><HelpCircle class="h-3 w-3" /></a>
								</div>
								<div class="font-mono-num mt-1 text-2xl font-black {indexColor(bat.true_avg_index)}">
									{num(bat.true_avg_index, 1)}
								</div>
								<div class="mt-0.5 text-[11px] text-slate-400">
									True Adj Avg: <strong class="text-sky-300">{num(bat.true_adj_avg, 2)}</strong>
								</div>
							</div>

							<div class="rounded-xl border border-emerald-500/30 bg-emerald-500/5 p-3.5">
								<div class="flex items-center justify-between text-[10px] font-semibold text-emerald-300 uppercase">
									<span>True SR Index</span>
									<a href="/metrics#true_sr_index" title="Formula"><HelpCircle class="h-3 w-3" /></a>
								</div>
								<div class="font-mono-num mt-1 text-2xl font-black {indexColor(bat.true_sr_index)}">
									{num(bat.true_sr_index, 1)}
								</div>
								<div class="mt-0.5 text-[11px] text-slate-400">
									True Adj SR: <strong class="text-sky-300">{num(bat.true_adj_sr, 2)}</strong>
								</div>
							</div>

							<div class="rounded-xl border border-amber-500/30 bg-amber-500/5 p-3.5">
								<div class="text-[10px] font-semibold text-amber-300 uppercase">True Bdry % Idx</div>
								<div class="font-mono-num mt-1 text-2xl font-black {indexColor(bat.true_boundary_pct_index)}">
									{num(bat.true_boundary_pct_index, 1)}
								</div>
								<div class="mt-0.5 text-[11px] text-slate-400">
									Adj: <strong class="text-amber-200">{num(bat.true_adj_boundary_pct, 1)}%</strong> ({num(bat.fours)}×4, {num(bat.sixes)}×6)
								</div>
							</div>

							<div class="cw-surface rounded-xl p-3.5">
								<div class="text-[10px] font-semibold text-slate-400 uppercase">True Dot % Idx</div>
								<div class="font-mono-num mt-1 text-2xl font-black {indexColor(bat.true_dot_pct_index)}">
									{num(bat.true_dot_pct_index, 1)}
								</div>
								<div class="mt-0.5 text-[11px] text-slate-400">
									Adj Dot: <strong class="text-slate-200">{num(bat.true_adj_dot_pct, 1)}%</strong> ({num(bat.balls_faced)}b)
								</div>
							</div>
						{/if}
					</div>
				{:else}
					<div class="rounded-xl border border-slate-800 bg-slate-900/50 p-5 text-center text-xs text-slate-400">
						No batting innings found under the active filter selection.
					</div>
				{/if}
			{:else if bowl}
				<div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
					<div class="cw-surface rounded-xl p-3.5">
						<div class="text-[10px] font-semibold text-slate-400 uppercase">Wickets / Overs</div>
						<div class="font-mono-num mt-1 text-2xl font-black text-white">{num(bowl.wickets)}</div>
						<div class="mt-0.5 text-[11px] text-slate-400">
							{num(bowl.overs, 1)} ov · {num(bowl.runs_conceded)} runs
						</div>
					</div>

					<div class="cw-surface rounded-xl p-3.5">
						<div class="text-[10px] font-semibold text-slate-400 uppercase">Avg / Economy</div>
						<div class="font-mono-num mt-1 text-2xl font-black text-white">
							{num(bowl.bowling_average, 2)}
						</div>
						<div class="mt-0.5 text-[11px] text-slate-400">
							Econ <strong class="text-slate-200">{num(bowl.economy_rate, 2)}</strong> · SR
							<strong class="text-slate-200">{num(bowl.bowling_strike_rate, 1)}</strong>
						</div>
					</div>

					{#if !isBallLevel()}
						<div class="rounded-xl border border-emerald-500/30 bg-emerald-500/5 p-3.5">
							<div class="flex items-center justify-between text-[10px] font-semibold text-emerald-300 uppercase">
								<span>Pos Bowl Avg Idx</span>
								<a href="/metrics#pos_bowl_avg_index" title="Formula"><HelpCircle class="h-3 w-3" /></a>
							</div>
							<div class="font-mono-num mt-1 text-2xl font-black {indexColor(bowl.pos_bowl_avg_index)}">
								{num(bowl.pos_bowl_avg_index, 1)}
							</div>
							<div class="mt-0.5 text-[11px] text-slate-400">
								Pos Adj Avg: <strong class="text-sky-300">{num(bowl.pos_adj_bowl_avg, 2)}</strong>
							</div>
						</div>

						<div class="rounded-xl border border-sky-500/30 bg-sky-500/5 p-3.5">
							<div class="flex items-center justify-between text-[10px] font-semibold text-sky-300 uppercase">
								<span>Pos Economy Idx</span>
								<a href="/metrics#pos_econ_index" title="Formula"><HelpCircle class="h-3 w-3" /></a>
							</div>
							<div class="font-mono-num mt-1 text-2xl font-black {indexColor(bowl.pos_econ_index)}">
								{num(bowl.pos_econ_index, 1)}
							</div>
							<div class="mt-0.5 text-[11px] text-slate-400">
								Pos Adj Econ: <strong class="text-sky-300">{num(bowl.pos_adj_econ, 2)}</strong>
							</div>
						</div>

						<div class="cw-surface rounded-xl p-3.5">
							<div class="text-[10px] font-semibold text-slate-400 uppercase">Pos Bowl SR Idx</div>
							<div class="font-mono-num mt-1 text-2xl font-black {indexColor(bowl.pos_bowl_sr_index)}">
								{num(bowl.pos_bowl_sr_index, 1)}
							</div>
							<div class="mt-0.5 text-[11px] text-slate-400">
								Pos Adj SR: <strong class="text-slate-200">{num(bowl.pos_adj_bowl_sr, 1)}</strong>
							</div>
						</div>

						<div class="rounded-xl border border-amber-500/30 bg-amber-500/5 p-3.5">
							<div class="text-[10px] font-semibold text-amber-300 uppercase">CricWAR (Bowl)</div>
							<div class="font-mono-num mt-1 text-2xl font-black text-amber-300">
								{num(bowl.cricwar, 2)}
							</div>
							<div class="mt-0.5 text-[11px] text-slate-400">Wins above role par</div>
						</div>
					{:else}
						<div class="rounded-xl border border-cyan-500/30 bg-cyan-500/5 p-3.5">
							<div class="text-[10px] font-semibold text-cyan-300 uppercase">True Bowl Avg Idx</div>
							<div class="font-mono-num mt-1 text-2xl font-black {indexColor(bowl.true_bowl_avg_index)}">
								{num(bowl.true_bowl_avg_index, 1)}
							</div>
							<div class="mt-0.5 text-[11px] text-slate-400">
								True Adj Avg: <strong class="text-sky-300">{num(bowl.true_adj_bowl_avg, 2)}</strong>
							</div>
						</div>

						<div class="rounded-xl border border-emerald-500/30 bg-emerald-500/5 p-3.5">
							<div class="text-[10px] font-semibold text-emerald-300 uppercase">True Economy Idx</div>
							<div class="font-mono-num mt-1 text-2xl font-black {indexColor(bowl.true_econ_index)}">
								{num(bowl.true_econ_index, 1)}
							</div>
							<div class="mt-0.5 text-[11px] text-slate-400">
								True Adj Econ: <strong class="text-sky-300">{num(bowl.true_adj_econ, 2)}</strong>
							</div>
						</div>

						<div class="rounded-xl border border-sky-500/30 bg-sky-500/5 p-3.5">
							<div class="text-[10px] font-semibold text-sky-300 uppercase">True Bowl SR Idx</div>
							<div class="font-mono-num mt-1 text-2xl font-black {indexColor(bowl.true_bowl_sr_index)}">
								{num(bowl.true_bowl_sr_index, 1)}
							</div>
							<div class="mt-0.5 text-[11px] text-slate-400">
								True Adj SR: <strong class="text-sky-300">{num(bowl.true_adj_bowl_sr, 1)}</strong>
							</div>
						</div>

						<div class="cw-surface rounded-xl p-3.5">
							<div class="text-[10px] font-semibold text-slate-400 uppercase">True Bowl Dot Idx</div>
							<div class="font-mono-num mt-1 text-2xl font-black {indexColor(bowl.true_bowl_dot_pct_index)}">
								{num(bowl.true_bowl_dot_pct_index, 1)}
							</div>
							<div class="mt-0.5 text-[11px] text-slate-400">
								Adj Dot: <strong class="text-slate-200">{num(bowl.true_adj_bowl_dot_pct, 1)}%</strong>
							</div>
						</div>
					{/if}
				</div>
			{:else}
				<div class="rounded-xl border border-slate-800 bg-slate-900/50 p-5 text-center text-xs text-slate-400">
					No bowling spells found under the active filter selection.
				</div>
			{/if}
		</section>

		<!-- Tabbed Splits & Appearance Log -->
		<section class="cw-surface overflow-hidden rounded-2xl">
			<div class="flex flex-wrap items-center gap-1 border-b border-slate-800 bg-slate-900/90 px-4 py-2.5">
				{#each [
					['year', 'Year / Era'],
					['country', 'Host Country'],
					['opposition', 'Opposition'],
					['home_away', 'Home / Away'],
					['position_role', discipline === 'batting' ? 'Batting Position' : 'Bowling Role'],
					['phase_pp', 'Phase & Ball Age'],
					['appearances', `Appearance Log (${appearances?.total_items ?? 0})`]
				] as [tk, tlbl]}
					<button
						type="button"
						onclick={() => (activeTab = tk as SplitTab)}
						class="rounded-lg px-3 py-1.5 text-xs font-medium transition {activeTab === tk
							? 'bg-emerald-500 font-semibold text-slate-950 shadow'
							: 'text-slate-400 hover:bg-slate-800 hover:text-slate-100'}"
					>
						{tlbl}
					</button>
				{/each}
			</div>

			{#if activeTab === 'appearances'}
				<div class="overflow-x-auto">
					<table class="w-full border-collapse text-left text-xs">
						<thead class="bg-slate-900/80 text-[10px] text-slate-400 uppercase">
							<tr>
								<th class="border-b border-slate-800 px-4 py-2.5">Date</th>
								<th class="border-b border-slate-800 px-3 py-2.5">Format</th>
								<th class="border-b border-slate-800 px-3 py-2.5">Opposition &amp; Ground</th>
								<th class="border-b border-slate-800 px-3 py-2.5">Pos / Role</th>
								<th class="border-b border-slate-800 px-3 py-2.5 text-right">Performance</th>
								<th class="border-b border-slate-800 px-3 py-2.5">Match Result</th>
								<th class="border-b border-slate-800 px-4 py-2.5 text-right">Scorecard</th>
							</tr>
						</thead>
						<tbody class="divide-y divide-slate-800/60">
							{#if !appearances || appearances.items.length === 0}
								<tr>
									<td colspan="7" class="px-4 py-10 text-center text-slate-500">
										No appearances match the active filters.
									</td>
								</tr>
							{:else}
								{#each appearances.items as item}
									<tr class="hover:bg-slate-800/35">
										<td class="font-mono-num px-4 py-2.5 whitespace-nowrap text-slate-200">
											{item.start_date ?? '—'}
										</td>
										<td class="px-3 py-2.5 whitespace-nowrap">
											<span class="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-300">
												{item.format}
											</span>
											{#if item.innings_number}
												<span class="ml-1 text-[10px] text-slate-500">Inn {item.innings_number}</span>
											{/if}
										</td>
										<td class="px-3 py-2.5">
											<div class="font-medium text-slate-100">
												vs {item.opposition_name ?? '—'}
											</div>
											<div class="text-[11px] text-slate-400">
												{item.venue_name ?? 'Unknown Ground'}{#if item.host_country}, {item.host_country}{/if}
											</div>
										</td>
										<td class="px-3 py-2.5 text-slate-300">
											{#if item.batting_position}
												#{item.batting_position}
											{:else if item.bowling_role}
												<span class="capitalize">{cleanDim(item.bowling_role)}</span>
											{:else}
												—
											{/if}
										</td>
										<td class="font-mono-num px-3 py-2.5 text-right font-semibold text-white">
											{item.stat_summary}
										</td>
										<td class="px-3 py-2.5 text-[11px] text-slate-300">
											{item.result_text ?? '—'}
										</td>
										<td class="px-4 py-2.5 text-right whitespace-nowrap">
											{#if item.external_match_url}
												<a
													href={item.external_match_url}
													target="_blank"
													rel="noopener noreferrer"
													class="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/10 px-2 py-1 text-[11px] font-medium text-emerald-300 hover:bg-emerald-500/20 hover:text-white"
												>
													<span>ESPNcricinfo</span>
													<ExternalLink class="h-3 w-3" />
												</a>
											{:else}
												<span class="rounded bg-slate-800 px-2 py-0.5 text-[10px] text-slate-500">
													Historical SC
												</span>
											{/if}
										</td>
									</tr>
								{/each}
							{/if}
						</tbody>
					</table>
				</div>
			{:else}
				<div class="space-y-4 p-4">
					<div class="flex flex-wrap items-center justify-between gap-2">
						<div class="text-xs text-slate-400">
							Click any bar, point, or row to open contributing matches &amp; ESPNcricinfo scorecards.
						</div>
						<div class="flex flex-wrap items-center gap-1">
							{#each availableChartMetrics as [mk, mlbl]}
								<button
									type="button"
									onclick={() => (chartMetric = mk)}
									class="rounded-md border px-2 py-1 text-[11px] font-medium transition {chartMetric ===
									mk
										? 'border-emerald-500 bg-emerald-500/20 text-emerald-200'
										: 'border-slate-800 bg-slate-950 text-slate-400 hover:border-slate-700'}"
								>
									{mlbl}
								</button>
							{/each}
						</div>
					</div>

					<div class="rounded-xl border border-slate-800/80 bg-slate-950/60 p-3">
						<PlayerSplitsChart
							rows={activeSplitRows}
							xKey={splitDimMeta.key}
							xLabel={splitDimMeta.label}
							yKey={chartMetric}
							yLabel={availableChartMetrics.find((m) => m[0] === chartMetric)?.[1] ?? chartMetric}
							mode={splitDimMeta.mode}
							referenceLine={availableChartMetrics.find((m) => m[0] === chartMetric)?.[2] ?? null}
							onSelectRow={openSplitDrilldown}
						/>
					</div>

					<div class="overflow-x-auto rounded-xl border border-slate-800/80">
						<table class="w-full border-collapse text-left text-xs">
							<thead class="bg-slate-900 text-[10px] text-slate-400 uppercase">
								<tr>
									<th class="border-b border-slate-800 px-3 py-2.5">{splitDimMeta.label}</th>
									<th class="border-b border-slate-800 px-2.5 py-2.5 text-right">Mat</th>
									<th class="border-b border-slate-800 px-2.5 py-2.5 text-right">Inn</th>
									{#if discipline === 'batting'}
										<th class="border-b border-slate-800 px-2.5 py-2.5 text-right">Runs</th>
										<th class="border-b border-slate-800 px-2.5 py-2.5 text-right">Avg</th>
										<th class="border-b border-slate-800 px-2.5 py-2.5 text-right">SR</th>
										{#if activeTab === 'phase_pp' || isBallLevel()}
											<th class="border-b border-slate-800 px-2.5 py-2.5 text-right">Balls</th>
											<th class="border-b border-slate-800 px-2.5 py-2.5 text-right text-cyan-300">True Avg Idx</th>
											<th class="border-b border-slate-800 px-2.5 py-2.5 text-right text-emerald-300">True SR Idx</th>
											<th class="border-b border-slate-800 px-2.5 py-2.5 text-right text-sky-300">True Adj SR</th>
											<th class="border-b border-slate-800 px-2.5 py-2.5 text-right">True Bdry Idx</th>
										{:else}
											<th class="border-b border-slate-800 px-2.5 py-2.5 text-right">100/50</th>
											<th class="border-b border-slate-800 px-2.5 py-2.5 text-right text-emerald-400">Pos Avg Idx</th>
											<th class="border-b border-slate-800 px-2.5 py-2.5 text-right text-sky-400">Pos Adj Avg</th>
											<th class="border-b border-slate-800 px-2.5 py-2.5 text-right">WAR</th>
										{/if}
									{:else}
										<th class="border-b border-slate-800 px-2.5 py-2.5 text-right">Overs</th>
										<th class="border-b border-slate-800 px-2.5 py-2.5 text-right">Wkts</th>
										<th class="border-b border-slate-800 px-2.5 py-2.5 text-right">Avg</th>
										<th class="border-b border-slate-800 px-2.5 py-2.5 text-right">Econ</th>
										{#if activeTab === 'phase_pp' || isBallLevel()}
											<th class="border-b border-slate-800 px-2.5 py-2.5 text-right text-cyan-300">True Avg Idx</th>
											<th class="border-b border-slate-800 px-2.5 py-2.5 text-right text-emerald-300">True Econ Idx</th>
											<th class="border-b border-slate-800 px-2.5 py-2.5 text-right text-sky-300">True Adj Econ</th>
											<th class="border-b border-slate-800 px-2.5 py-2.5 text-right">True Dot Idx</th>
										{:else}
											<th class="border-b border-slate-800 px-2.5 py-2.5 text-right text-emerald-400">Pos Avg Idx</th>
											<th class="border-b border-slate-800 px-2.5 py-2.5 text-right text-sky-400">Pos Econ Idx</th>
											<th class="border-b border-slate-800 px-2.5 py-2.5 text-right">Pos Adj Avg</th>
											<th class="border-b border-slate-800 px-2.5 py-2.5 text-right">WAR</th>
										{/if}
									{/if}
									<th class="border-b border-slate-800 px-3 py-2.5 text-right">Matches</th>
								</tr>
							</thead>
							<tbody class="divide-y divide-slate-800/60">
								{#each activeSplitRows as row}
									<tr
										onclick={() => openSplitDrilldown(row)}
										class="cursor-pointer transition hover:bg-slate-800/50"
									>
										<td class="px-3 py-2 font-medium text-slate-100 capitalize">
											{splitDimMeta.key === 'batting_position'
												? `#${row[splitDimMeta.key]}`
												: cleanDim(row[splitDimMeta.key])}
										</td>
										<td class="font-mono-num px-2.5 py-2 text-right text-slate-300"
											>{num(row.matches)}</td
										>
										<td class="font-mono-num px-2.5 py-2 text-right text-slate-300"
											>{num(row.innings)}</td
										>
										{#if discipline === 'batting'}
											<td class="font-mono-num px-2.5 py-2 text-right font-semibold text-white"
												>{num(row.runs)}</td
											>
											<td class="font-mono-num px-2.5 py-2 text-right text-slate-200"
												>{num(row.batting_average, 2)}</td
											>
											<td class="font-mono-num px-2.5 py-2 text-right text-slate-300"
												>{num(row.strike_rate, 1)}</td
											>
											{#if activeTab === 'phase_pp' || isBallLevel()}
												<td class="font-mono-num px-2.5 py-2 text-right text-slate-400"
													>{num(row.balls_faced)}</td
												>
												<td class="font-mono-num px-2.5 py-2 text-right font-semibold {indexColor(row.true_avg_index)}"
													>{num(row.true_avg_index, 1)}</td
												>
												<td class="font-mono-num px-2.5 py-2 text-right font-semibold {indexColor(row.true_sr_index)}"
													>{num(row.true_sr_index, 1)}</td
												>
												<td class="font-mono-num px-2.5 py-2 text-right text-sky-300"
													>{num(row.true_adj_sr, 1)}</td
												>
												<td class="font-mono-num px-2.5 py-2 text-right text-amber-200"
													>{num(row.true_boundary_pct_index, 1)}</td
												>
											{:else}
												<td class="font-mono-num px-2.5 py-2 text-right text-slate-400"
													>{num(row.hundreds)}/{num(row.fifties)}</td
												>
												<td
													class="font-mono-num px-2.5 py-2 text-right font-semibold {indexColor(row.pos_avg_index)}"
													>{num(row.pos_avg_index, 1)}</td
												>
												<td class="font-mono-num px-2.5 py-2 text-right text-sky-300"
													>{num(row.pos_adj_avg, 2)}</td
												>
												<td class="font-mono-num px-2.5 py-2 text-right text-slate-200"
													>{num(row.cricwar, 2)}</td
												>
											{/if}
										{:else}
											<td class="font-mono-num px-2.5 py-2 text-right text-slate-300"
												>{num(row.overs, 1)}</td
											>
											<td class="font-mono-num px-2.5 py-2 text-right font-semibold text-white"
												>{num(row.wickets)}</td
											>
											<td class="font-mono-num px-2.5 py-2 text-right text-slate-200"
												>{num(row.bowling_average, 2)}</td
											>
											<td class="font-mono-num px-2.5 py-2 text-right text-slate-300"
												>{num(row.economy_rate, 2)}</td
											>
											{#if activeTab === 'phase_pp' || isBallLevel()}
												<td
													class="font-mono-num px-2.5 py-2 text-right font-semibold {indexColor(row.true_bowl_avg_index)}"
													>{num(row.true_bowl_avg_index, 1)}</td
												>
												<td
													class="font-mono-num px-2.5 py-2 text-right font-semibold {indexColor(row.true_econ_index)}"
													>{num(row.true_econ_index, 1)}</td
												>
												<td class="font-mono-num px-2.5 py-2 text-right text-sky-300"
													>{num(row.true_adj_econ, 2)}</td
												>
												<td class="font-mono-num px-2.5 py-2 text-right text-amber-200"
													>{num(row.true_bowl_dot_pct_index, 1)}</td
												>
											{:else}
												<td
													class="font-mono-num px-2.5 py-2 text-right font-semibold {indexColor(row.pos_bowl_avg_index)}"
													>{num(row.pos_bowl_avg_index, 1)}</td
												>
												<td
													class="font-mono-num px-2.5 py-2 text-right font-semibold {indexColor(row.pos_econ_index)}"
													>{num(row.pos_econ_index, 1)}</td
												>
												<td class="font-mono-num px-2.5 py-2 text-right text-sky-300"
													>{num(row.pos_adj_bowl_avg, 2)}</td
												>
												<td class="font-mono-num px-2.5 py-2 text-right text-slate-200"
													>{num(row.cricwar, 2)}</td
												>
											{/if}
										{/if}
										<td class="px-3 py-2 text-right">
											<span
												class="inline-flex items-center gap-1 rounded border border-slate-800 bg-slate-900 px-2 py-0.5 text-[10px] text-emerald-300"
											>
												<ListTree class="h-3 w-3" /> Drill
											</span>
										</td>
									</tr>
								{/each}
							</tbody>
						</table>
					</div>
				</div>
			{/if}
		</section>
	{/if}
</div>

<MatchDrilldownDrawer
	open={drillOpen}
	title={drillTitle}
	subtitle={drillSubtitle}
	loading={drillLoading}
	error={drillError}
	data={drillData}
	onClose={() => (drillOpen = false)}
/>

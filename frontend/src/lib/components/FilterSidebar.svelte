<script lang="ts">
	import EntityPicker from './EntityPicker.svelte';
	import type {
		DimensionsCatalog,
		Domain,
		EntityItem,
		QualifierRule,
		SourceDomain,
		ViewMode
	} from '$lib/types/query';
	import { Filter, Plus, RotateCcw, Sparkles, Trash2 } from 'lucide-svelte';

	export interface FilterFormState {
		domain: Domain;
		viewMode: ViewMode;
		formats: string[];
		gender: '' | 'male' | 'female';
		players: EntityItem[];
		teams: EntityItem[];
		oppositions: EntityItem[];
		venues: EntityItem[];
		series: EntityItem[];
		competitions: EntityItem[];
		hostCountries: EntityItem[];
		continents: string[];
		homeAwayNeutral: string[];
		teamResults: string[];
		inningsNumbers: number[];
		tossDecision: '' | 'bat' | 'field';
		wonToss: '' | 'true' | 'false';
		isCaptain: '' | 'true' | 'false';
		isKeeper: '' | 'true' | 'false';
		isDebut: '' | 'true' | 'false';
		yearMin: string;
		yearMax: string;
		dateStart: string;
		dateEnd: string;
		granularity: '' | 'ball_by_ball' | 'scorecard_only';
		// Positional & role filters
		batPosMin: string;
		batPosMax: string;
		bowlingRoles: string[];
		// Ball-by-ball & historical powerplay / ball-age filters
		powerplayFilters: string[];
		phases: string[];
		bowlerCategory: '' | 'pace' | 'spin';
		bowlerArm: '' | 'right' | 'left';
		bowlingStyles: string[];
		batterHand: '' | 'RHB' | 'LHB';
		overMin: string;
		overMax: string;
		// Unlimited composable qualifying conditions
		qualifiers: QualifierRule[];
	}

	interface Props {
		state: FilterFormState;
		catalog: DimensionsCatalog | null;
		onrun: () => void;
		onreset: () => void;
		loading: boolean;
	}

	let { state: f, catalog, onrun, onreset, loading }: Props = $props();

	const FORMATS = ['TEST', 'ODI', 'T20I', 'FRANCHISE_T20', 'FC', 'LIST_A', 'OTHER_T20'];
	const CONTINENTS = ['Asia', 'Europe', 'Oceania', 'Africa', 'Americas'];
	const HOME_AWAY = ['home', 'away', 'neutral'];
	const RESULTS = ['won', 'lost', 'drawn', 'tied'];

	const WHITE_BALL_PP: Array<[string, string]> = [
		['any_powerplay', 'Any Powerplay'],
		['mandatory_pp', 'Mandatory PP (PP1)'],
		['batting_pp', 'Batting PP'],
		['bowling_pp', 'Bowling PP'],
		['middle', 'Middle Overs'],
		['death', 'Death Overs']
	];

	const TEST_BALL_AGE: Array<[string, string]> = [
		['new_ball', 'New Ball (1–15)'],
		['first_change', '1st Change (16–35)'],
		['old_ball', 'Old Ball (36–60)'],
		['worn_ball', 'Worn Ball (61–80)'],
		['second_new_ball', '2nd New Ball (81+)']
	];

	const BOWLING_ROLES: Array<[string, string]> = [
		['test_new_ball', 'Test New Ball'],
		['test_first_change', 'Test 1st Change'],
		['test_old_ball_pace', 'Test Old Ball'],
		['test_second_new_ball', 'Test 2nd New Ball'],
		['test_primary_spinner', 'Test Primary Spin'],
		['test_support_spinner', 'Test Support Spin'],
		['wb_powerplay_specialist', 'WB Powerplay'],
		['wb_middle_pace', 'WB Middle Pace'],
		['wb_middle_spin', 'WB Middle Spin'],
		['wb_death_bowler', 'WB Death'],
		['wb_all_phase', 'WB All-Phase']
	];
	const BOWLING_STYLES = ['RF', 'RFM', 'RM', 'LF', 'LFM', 'OB', 'LB', 'SLA', 'LWS'];

	let qualifierMetricOptions = $derived.by(() => {
		const dom = f.domain;
		const list = catalog?.metrics[dom] ?? [];
		if (dom === 'team' && catalog) {
			// Also allow cross-domain qualifiers on Team
			return [
				...list,
				...(catalog.metrics.batting ?? []).filter((m) => m.key !== 'matches' && m.key !== 'innings'),
				...(catalog.metrics.bowling ?? []).filter((m) => m.key !== 'matches' && m.key !== 'innings')
			];
		}
		return list;
	});

	function toggleStr(arr: string[], val: string): string[] {
		return arr.includes(val) ? arr.filter((x) => x !== val) : [...arr, val];
	}

	function toggleNum(arr: number[], val: number): number[] {
		return arr.includes(val) ? arr.filter((x) => x !== val) : [...arr, val];
	}

	function addQualifierRule() {
		const defaultMetric =
			f.domain === 'bowling'
				? 'wickets'
				: f.domain === 'team'
					? 'innings'
					: f.domain === 'all_round'
						? 'bat_innings'
						: 'innings';
		const rule: QualifierRule = {
			id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
			enabled: true,
			metric: defaultMetric,
			operator: 'gte',
			value: '10',
			valueMax: '',
			phase: '',
			source_domain: ''
		};
		f.qualifiers = [...f.qualifiers, rule];
	}

	function removeQualifierRule(id: string) {
		f.qualifiers = f.qualifiers.filter((r) => r.id !== id);
	}

	function handleCompetitionChange(items: EntityItem[]) {
		f.competitions = items;
		if (items.length === 0) return;

		const compFormats = new Set<string>();
		const compGenders = new Set<string>();
		for (const it of items) {
			for (const fmt of (it.format ?? '').split('/')) {
				const trimmed = fmt.trim();
				if (trimmed) compFormats.add(trimmed);
			}
			for (const g of (it.gender ?? '').split('/')) {
				const trimmed = g.trim();
				if (trimmed) compGenders.add(trimmed);
			}
		}
		if (
			compFormats.size > 0 &&
			f.formats.length > 0 &&
			!f.formats.some((x) => compFormats.has(x))
		) {
			f.formats = [...compFormats];
		}
		if (compGenders.size === 1) {
			const onlyGender = [...compGenders][0];
			if ((onlyGender === 'male' || onlyGender === 'female') && f.gender && f.gender !== onlyGender) {
				f.gender = onlyGender;
			}
		} else if (compGenders.size > 1 && f.gender) {
			f.gender = '';
		}
	}
</script>

<aside
	class="flex h-[calc(100dvh-64px)] max-h-[85dvh] min-h-0 w-full flex-col overflow-hidden border-b border-slate-800/80 bg-[#080d19] lg:h-full lg:max-h-full lg:w-84 lg:shrink-0 lg:border-r lg:border-b-0"
>
	<!-- Sidebar Header -->
	<div class="flex shrink-0 items-center justify-between border-b border-slate-800/80 px-4 py-3">
		<div class="flex items-center gap-2">
			<Filter class="h-4 w-4 text-emerald-400" />
			<h2 class="font-display text-xs font-bold tracking-wider text-slate-200 uppercase">
				Query Filters
			</h2>
		</div>
		<button
			type="button"
			onclick={onreset}
			class="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] text-slate-400 transition hover:bg-slate-800 hover:text-slate-100"
		>
			<RotateCcw class="h-3 w-3" /> Reset
		</button>
	</div>

	<!-- Scrollable Filter Controls -->
	<div class="min-h-0 flex-1 space-y-4 overflow-y-auto overscroll-contain px-4 py-3">
		<!-- Discipline & View Mode -->
		<section class="space-y-2">
			<span class="block text-[10px] font-semibold tracking-wider text-slate-400 uppercase"
				>Discipline Mode</span
			>
			<div class="grid grid-cols-5 gap-1 rounded-lg border border-slate-800/80 bg-slate-950 p-1">
				{#each [
					['batting', 'Bat'],
					['bowling', 'Bowl'],
					['all_round', 'All-Rnd'],
					['fielding', 'Field'],
					['team', 'Team']
				] as [dom, lbl]}
					<button
						type="button"
						onclick={() => (f.domain = dom as Domain)}
						class="rounded-md py-1 text-[11px] font-semibold transition {f.domain === dom
							? dom === 'all_round'
								? 'bg-gradient-to-r from-emerald-400 to-sky-400 text-slate-950 shadow'
								: 'bg-emerald-500 text-slate-950 shadow'
							: 'text-slate-400 hover:text-slate-100'}"
					>
						{lbl}
					</button>
				{/each}
			</div>

			<div class="grid grid-cols-3 gap-1">
				{#each [
					['aggregate', 'Summary'],
					['innings_list', 'Innings List'],
					['match_list', 'Match List']
				] as [vm, lbl]}
					<button
						type="button"
						onclick={() => (f.viewMode = vm as ViewMode)}
						class="rounded-md border py-1 text-[11px] font-medium transition {f.viewMode === vm
							? 'border-emerald-500/60 bg-emerald-500/15 text-emerald-200'
							: 'border-slate-800 bg-slate-900/60 text-slate-400 hover:border-slate-700'}"
					>
						{lbl}
					</button>
				{/each}
			</div>
		</section>

		<!-- Formats & Gender -->
		<details open class="group border-t border-slate-800/70 pt-3">
			<summary class="cursor-pointer text-xs font-semibold text-slate-200 select-none">
				Format &amp; Match Context
			</summary>
			<div class="mt-2.5 space-y-3">
				<div>
					<span class="mb-1 block text-[10px] text-slate-400 uppercase">Formats</span>
					<div class="flex flex-wrap gap-1">
						{#each FORMATS as fmt}
							<button
								type="button"
								onclick={() => (f.formats = toggleStr(f.formats, fmt))}
								class="rounded-md border px-2 py-0.5 text-[11px] font-medium transition {f.formats.includes(
									fmt
								)
									? 'border-emerald-500 bg-emerald-500/20 text-emerald-200'
									: 'border-slate-800 bg-slate-900 text-slate-400 hover:border-slate-700'}"
							>
								{fmt.replace('_', ' ')}
							</button>
						{/each}
					</div>
				</div>

				<div class="grid grid-cols-2 gap-2">
					<div>
						<label for="f-gender" class="mb-1 block text-[10px] text-slate-400 uppercase"
							>Gender</label
						>
						<select
							id="f-gender"
							bind:value={f.gender}
							class="w-full rounded-md border border-slate-800 bg-slate-900 px-2 py-1 text-xs text-slate-100"
						>
							<option value="">All</option>
							<option value="male">Men's</option>
							<option value="female">Women's</option>
						</select>
					</div>
					<div>
						<label for="f-gran" class="mb-1 block text-[10px] text-slate-400 uppercase"
							>Data Depth</label
						>
						<select
							id="f-gran"
							bind:value={f.granularity}
							class="w-full rounded-md border border-slate-800 bg-slate-900 px-2 py-1 text-xs text-slate-100"
						>
							<option value="">All Eras (Hybrid)</option>
							<option value="ball_by_ball">Ball-by-Ball Only</option>
							<option value="scorecard_only">Scorecard Only</option>
						</select>
					</div>
				</div>

				<div>
					<span class="mb-1 block text-[10px] text-slate-400 uppercase">Innings Number</span>
					<div class="grid grid-cols-4 gap-1">
						{#each [1, 2, 3, 4] as inn}
							<button
								type="button"
								onclick={() => (f.inningsNumbers = toggleNum(f.inningsNumbers, inn))}
								class="rounded-md border py-1 text-xs font-medium {f.inningsNumbers.includes(inn)
									? 'border-emerald-500 bg-emerald-500/20 text-emerald-200'
									: 'border-slate-800 bg-slate-900 text-slate-400'}"
							>
								{inn}{inn === 1 ? 'st' : inn === 2 ? 'nd' : inn === 3 ? 'rd' : 'th'}
							</button>
						{/each}
					</div>
				</div>

				<div>
					<span class="mb-1 block text-[10px] text-slate-400 uppercase">Match Result</span>
					<div class="flex flex-wrap gap-1">
						{#each RESULTS as res}
							<button
								type="button"
								onclick={() => (f.teamResults = toggleStr(f.teamResults, res))}
								class="rounded-md border px-2 py-0.5 text-[11px] capitalize {f.teamResults.includes(res)
									? 'border-emerald-500 bg-emerald-500/20 text-emerald-200'
									: 'border-slate-800 bg-slate-900 text-slate-400'}"
							>
								{res}
							</button>
						{/each}
					</div>
				</div>

				<div class="grid grid-cols-2 gap-2">
					<div>
						<label for="f-toss" class="mb-1 block text-[10px] text-slate-400 uppercase"
							>Won Toss</label
						>
						<select
							id="f-toss"
							bind:value={f.wonToss}
							class="w-full rounded-md border border-slate-800 bg-slate-900 px-2 py-1 text-xs text-slate-100"
						>
							<option value="">Any</option>
							<option value="true">Won Toss</option>
							<option value="false">Lost Toss</option>
						</select>
					</div>
					<div>
						<label for="f-tdec" class="mb-1 block text-[10px] text-slate-400 uppercase"
							>Toss Decision</label
						>
						<select
							id="f-tdec"
							bind:value={f.tossDecision}
							class="w-full rounded-md border border-slate-800 bg-slate-900 px-2 py-1 text-xs text-slate-100"
						>
							<option value="">Any</option>
							<option value="bat">Bat First</option>
							<option value="field">Field First</option>
						</select>
					</div>
				</div>
			</div>
		</details>

		<!-- Entities & Roles -->
		<details open class="group border-t border-slate-800/70 pt-3">
			<summary class="cursor-pointer text-xs font-semibold text-slate-200 select-none">
				Players, Teams &amp; Roles
			</summary>
			<div class="mt-2.5 space-y-2.5">
				<EntityPicker
					label="Player"
					entityType="player"
					selected={f.players}
					placeholder="e.g. Kohli, Bradman, Bumrah..."
					onchange={(v) => (f.players = v)}
				/>
				<EntityPicker
					label="Team"
					entityType="team"
					selected={f.teams}
					placeholder="e.g. India, Australia, CSK..."
					onchange={(v) => (f.teams = v)}
				/>
				<EntityPicker
					label="Opposition"
					entityType="team"
					selected={f.oppositions}
					placeholder="e.g. England, Pakistan..."
					onchange={(v) => (f.oppositions = v)}
				/>

				<div class="grid grid-cols-3 gap-1.5">
					<select
						bind:value={f.isCaptain}
						aria-label="Captain filter"
						class="rounded-md border border-slate-800 bg-slate-900 px-1.5 py-1 text-[11px] text-slate-200"
					>
						<option value="">Captain: Any</option>
						<option value="true">As Captain</option>
						<option value="false">Not Capt.</option>
					</select>
					<select
						bind:value={f.isKeeper}
						aria-label="Wicketkeeper filter"
						class="rounded-md border border-slate-800 bg-slate-900 px-1.5 py-1 text-[11px] text-slate-200"
					>
						<option value="">WK: Any</option>
						<option value="true">As WK</option>
						<option value="false">Not WK</option>
					</select>
					<select
						bind:value={f.isDebut}
						aria-label="Debut filter"
						class="rounded-md border border-slate-800 bg-slate-900 px-1.5 py-1 text-[11px] text-slate-200"
					>
						<option value="">Debut: Any</option>
						<option value="true">Debut Only</option>
					</select>
				</div>

				{#if f.domain === 'batting' || f.domain === 'all_round'}
					<div class="grid grid-cols-2 gap-2">
						<div>
							<label for="f-bpos-min" class="mb-1 block text-[10px] text-slate-400 uppercase"
								>Bat Pos Min</label
							>
							<input
								id="f-bpos-min"
								type="number"
								min="1"
								max="11"
								placeholder="1"
								bind:value={f.batPosMin}
								class="font-mono-num w-full rounded-md border border-slate-800 bg-slate-900 px-2 py-1 text-xs text-slate-100"
							/>
						</div>
						<div>
							<label for="f-bpos-max" class="mb-1 block text-[10px] text-slate-400 uppercase"
								>Bat Pos Max</label
							>
							<input
								id="f-bpos-max"
								type="number"
								min="1"
								max="11"
								placeholder="11"
								bind:value={f.batPosMax}
								class="font-mono-num w-full rounded-md border border-slate-800 bg-slate-900 px-2 py-1 text-xs text-slate-100"
							/>
						</div>
					</div>
				{/if}

				{#if f.domain === 'bowling' || f.domain === 'batting' || f.domain === 'all_round'}
					<div>
						<span class="mb-1 block text-[10px] text-slate-400 uppercase">Bowling Tactical Role</span>
						<div class="flex flex-wrap gap-1">
							{#each BOWLING_ROLES as [rk, rlbl]}
								<button
									type="button"
									onclick={() => (f.bowlingRoles = toggleStr(f.bowlingRoles, rk))}
									class="rounded-md border px-1.5 py-0.5 text-[10px] transition {f.bowlingRoles.includes(
										rk
									)
										? 'border-sky-400 bg-sky-500/20 text-sky-200'
										: 'border-slate-800 bg-slate-900 text-slate-400 hover:border-slate-700'}"
								>
									{rlbl}
								</button>
							{/each}
						</div>
					</div>
				{/if}
			</div>
		</details>

		<!-- Geography & Venues -->
		<details class="group border-t border-slate-800/70 pt-3">
			<summary class="cursor-pointer text-xs font-semibold text-slate-200 select-none">
				Geography &amp; Conditions
			</summary>
			<div class="mt-2.5 space-y-2.5">
				<div>
					<span class="mb-1 block text-[10px] text-slate-400 uppercase">Home / Away / Neutral</span>
					<div class="grid grid-cols-3 gap-1">
						{#each HOME_AWAY as han}
							<button
								type="button"
								onclick={() => (f.homeAwayNeutral = toggleStr(f.homeAwayNeutral, han))}
								class="rounded-md border py-1 text-[11px] capitalize {f.homeAwayNeutral.includes(han)
									? 'border-emerald-500 bg-emerald-500/20 text-emerald-200'
									: 'border-slate-800 bg-slate-900 text-slate-400'}"
							>
								{han}
							</button>
						{/each}
					</div>
				</div>

				<div>
					<span class="mb-1 block text-[10px] text-slate-400 uppercase">Host Continent</span>
					<div class="flex flex-wrap gap-1">
						{#each CONTINENTS as cont}
							<button
								type="button"
								onclick={() => (f.continents = toggleStr(f.continents, cont))}
								class="rounded-md border px-2 py-0.5 text-[11px] {f.continents.includes(cont)
									? 'border-emerald-500 bg-emerald-500/20 text-emerald-200'
									: 'border-slate-800 bg-slate-900 text-slate-400'}"
							>
								{cont}
							</button>
						{/each}
					</div>
				</div>

				<EntityPicker
					label="Host Country"
					entityType="host_country"
					selected={f.hostCountries}
					placeholder="e.g. England, India, Australia..."
					onchange={(v) => (f.hostCountries = v)}
				/>
				<EntityPicker
					label="Ground / Venue"
					entityType="venue"
					selected={f.venues}
					placeholder="e.g. Lord's, MCG, Wankhede..."
					onchange={(v) => (f.venues = v)}
				/>
			</div>
		</details>

		<!-- Temporal -->
		<details open class="group border-t border-slate-800/70 pt-3">
			<summary class="cursor-pointer text-xs font-semibold text-slate-200 select-none">
				Era, Competitions &amp; Series
			</summary>
			<div class="mt-2.5 space-y-2.5">
				<div class="grid grid-cols-2 gap-2">
					<div>
						<label for="f-ymin" class="mb-1 block text-[10px] text-slate-400 uppercase"
							>From Year</label
						>
						<input
							id="f-ymin"
							type="number"
							placeholder="1877"
							bind:value={f.yearMin}
							class="font-mono-num w-full rounded-md border border-slate-800 bg-slate-900 px-2 py-1 text-xs text-slate-100"
						/>
					</div>
					<div>
						<label for="f-ymax" class="mb-1 block text-[10px] text-slate-400 uppercase"
							>To Year</label
						>
						<input
							id="f-ymax"
							type="number"
							placeholder="2026"
							bind:value={f.yearMax}
							class="font-mono-num w-full rounded-md border border-slate-800 bg-slate-900 px-2 py-1 text-xs text-slate-100"
						/>
					</div>
				</div>
				<EntityPicker
					label="Competition (All Years)"
					entityType="competition"
					selected={f.competitions}
					placeholder="e.g. World Cup, BBL, IPL, Ashes..."
					onchange={handleCompetitionChange}
				/>
				<EntityPicker
					label="Specific Series (Single Year)"
					entityType="series"
					selected={f.series}
					placeholder="e.g. IPL 2024, Ashes 2023..."
					onchange={(v) => (f.series = v)}
				/>
			</div>
		</details>

		<!-- Historical Powerplays, Test Ball Age & Ball-by-Ball -->
		<details open class="group border-t border-slate-800/70 pt-3">
			<summary class="flex cursor-pointer items-center gap-2 text-xs font-semibold text-slate-200 select-none">
				<span>Phases, Powerplays &amp; Ball Age</span>
				<span class="rounded bg-amber-500/20 px-1.5 py-0.5 text-[9px] font-bold text-amber-300"
					>BBB</span
				>
			</summary>
			<div class="mt-2.5 space-y-2.5">
				<div>
					<span class="mb-1 block text-[10px] text-slate-400 uppercase">White-Ball Powerplay &amp; Phase</span>
					<div class="flex flex-wrap gap-1">
						{#each WHITE_BALL_PP as [pk, plbl]}
							<button
								type="button"
								onclick={() => (f.powerplayFilters = toggleStr(f.powerplayFilters, pk))}
								class="rounded-md border px-2 py-0.5 text-[11px] font-medium transition {f.powerplayFilters.includes(
									pk
								)
									? 'border-amber-400 bg-amber-500/25 text-amber-200'
									: 'border-slate-800 bg-slate-900 text-slate-400 hover:border-slate-700'}"
							>
								{plbl}
							</button>
						{/each}
					</div>
				</div>

				<div>
					<span class="mb-1 block text-[10px] text-slate-400 uppercase">Test Match Ball Age</span>
					<div class="flex flex-wrap gap-1">
						{#each TEST_BALL_AGE as [pk, plbl]}
							<button
								type="button"
								onclick={() => (f.powerplayFilters = toggleStr(f.powerplayFilters, pk))}
								class="rounded-md border px-2 py-0.5 text-[11px] font-medium transition {f.powerplayFilters.includes(
									pk
								)
									? 'border-cyan-400 bg-cyan-500/20 text-cyan-200'
									: 'border-slate-800 bg-slate-900 text-slate-400 hover:border-slate-700'}"
							>
								{plbl}
							</button>
						{/each}
					</div>
				</div>

				<div class="grid grid-cols-3 gap-1.5">
					<select
						bind:value={f.bowlerCategory}
						aria-label="Bowler Pace or Spin"
						class="rounded-md border border-slate-800 bg-slate-900 px-1.5 py-1 text-[11px] text-slate-200"
					>
						<option value="">Pace/Spin</option>
						<option value="pace">Pace</option>
						<option value="spin">Spin</option>
					</select>
					<select
						bind:value={f.bowlerArm}
						aria-label="Bowler Arm"
						class="rounded-md border border-slate-800 bg-slate-900 px-1.5 py-1 text-[11px] text-slate-200"
					>
						<option value="">Arm: Any</option>
						<option value="right">Right Arm</option>
						<option value="left">Left Arm</option>
					</select>
					<select
						bind:value={f.batterHand}
						aria-label="Batter Hand"
						class="rounded-md border border-slate-800 bg-slate-900 px-1.5 py-1 text-[11px] text-slate-200"
					>
						<option value="">Bat: Any</option>
						<option value="RHB">RHB</option>
						<option value="LHB">LHB</option>
					</select>
				</div>

				<div>
					<span class="mb-1 block text-[10px] text-slate-400 uppercase">Bowling Style</span>
					<div class="flex flex-wrap gap-1">
						{#each BOWLING_STYLES as st}
							<button
								type="button"
								onclick={() => (f.bowlingStyles = toggleStr(f.bowlingStyles, st))}
								class="rounded border px-1.5 py-0.5 font-mono text-[10px] {f.bowlingStyles.includes(st)
									? 'border-amber-400 bg-amber-500/20 text-amber-200'
									: 'border-slate-800 bg-slate-900 text-slate-400'}"
							>
								{st}
							</button>
						{/each}
					</div>
				</div>

				<div class="grid grid-cols-2 gap-2">
					<div>
						<label for="f-omin" class="mb-1 block text-[10px] text-slate-400 uppercase"
							>From Over</label
						>
						<input
							id="f-omin"
							type="number"
							min="1"
							placeholder="1"
							bind:value={f.overMin}
							class="font-mono-num w-full rounded-md border border-slate-800 bg-slate-900 px-2 py-1 text-xs text-slate-100"
						/>
					</div>
					<div>
						<label for="f-omax" class="mb-1 block text-[10px] text-slate-400 uppercase"
							>To Over</label
						>
						<input
							id="f-omax"
							type="number"
							min="1"
							placeholder="20"
							bind:value={f.overMax}
							class="font-mono-num w-full rounded-md border border-slate-800 bg-slate-900 px-2 py-1 text-xs text-slate-100"
						/>
					</div>
				</div>
			</div>
		</details>

		<!-- Unlimited Composable Qualifying Filter Builder (HAVING) -->
		<details open class="group border-t border-slate-800/70 pt-3 pb-4">
			<summary class="flex cursor-pointer items-center justify-between text-xs font-semibold text-slate-200 select-none">
				<span>Qualifying Rules (HAVING)</span>
				<span class="font-mono-num rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-emerald-300">
					{f.qualifiers.filter((q) => q.enabled).length}
				</span>
			</summary>

			<div class="mt-2.5 space-y-2">
				{#each f.qualifiers as rule (rule.id)}
					<div
						class="space-y-1.5 rounded-lg border p-2 text-[11px] transition {rule.enabled
							? 'border-slate-700/80 bg-slate-900/90'
							: 'border-slate-800/60 bg-slate-950/60 opacity-60'}"
					>
						<div class="flex items-center gap-1.5">
							<input
								type="checkbox"
								bind:checked={rule.enabled}
								aria-label="Enable qualifier rule"
								class="h-3.5 w-3.5 accent-emerald-500"
							/>
							<select
								bind:value={rule.metric}
								aria-label="Qualifier metric"
								class="min-w-0 flex-1 rounded border border-slate-700 bg-slate-950 px-1.5 py-1 text-[11px] text-slate-100"
							>
								{#each qualifierMetricOptions as m}
									<option value={m.key}>{m.label}</option>
								{/each}
							</select>
							<button
								type="button"
								onclick={() => removeQualifierRule(rule.id)}
								title="Remove rule"
								class="rounded p-1 text-slate-500 hover:bg-rose-500/15 hover:text-rose-300"
							>
								<Trash2 class="h-3 w-3" />
							</button>
						</div>

						<div class="flex flex-wrap items-center gap-1">
							<select
								bind:value={rule.phase}
								aria-label="Qualifier phase"
								class="min-w-0 flex-1 rounded border border-slate-800 bg-slate-950 px-1.5 py-1 text-[10px] text-slate-300"
							>
								<option value="">All Phases</option>
								<optgroup label="White-Ball Phases">
									{#each WHITE_BALL_PP as [pk, plbl]}
										<option value={pk}>{plbl}</option>
									{/each}
								</optgroup>
								<optgroup label="Test Ball Age">
									{#each TEST_BALL_AGE as [pk, plbl]}
										<option value={pk}>{plbl}</option>
									{/each}
								</optgroup>
							</select>

							{#if f.domain === 'team'}
								<select
									bind:value={rule.source_domain}
									aria-label="Qualifier side"
									class="rounded border border-slate-800 bg-slate-950 px-1.5 py-1 text-[10px] text-slate-300"
								>
									<option value="">Auto</option>
									<option value="team_bat">Bat</option>
									<option value="team_bowl">Bowl</option>
								</select>
							{/if}
						</div>

						<div class="flex items-center gap-1.5">
							<select
								bind:value={rule.operator}
								aria-label="Qualifier operator"
								class="w-20 rounded border border-slate-700 bg-slate-950 px-1.5 py-1 text-[11px] text-emerald-300"
							>
								<option value="gte">&gt;=</option>
								<option value="lte">&lt;=</option>
								<option value="gt">&gt;</option>
								<option value="lt">&lt;</option>
								<option value="eq">=</option>
								<option value="between">Between</option>
							</select>
							<input
								type="number"
								step="any"
								placeholder="Value"
								bind:value={rule.value}
								aria-label="Qualifier value"
								class="font-mono-num min-w-0 flex-1 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-100"
							/>
							{#if rule.operator === 'between'}
								<span class="text-slate-500">–</span>
								<input
									type="number"
									step="any"
									placeholder="Max"
									bind:value={rule.valueMax}
									aria-label="Qualifier max value"
									class="font-mono-num min-w-0 flex-1 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-100"
								/>
							{/if}
						</div>
					</div>
				{/each}

				<button
					type="button"
					onclick={addQualifierRule}
					class="flex w-full items-center justify-center gap-1.5 rounded-lg border border-dashed border-slate-700 bg-slate-900/50 py-1.5 text-[11px] font-semibold text-emerald-300 transition hover:border-emerald-500/60 hover:bg-emerald-500/10"
				>
					<Plus class="h-3.5 w-3.5" /> Add Qualifier Rule
				</button>
			</div>
		</details>
	</div>

	<!-- Sticky Run Button -->
	<div class="shrink-0 border-t border-slate-800/80 bg-[#080d19]/95 p-3 backdrop-blur-sm">
		<button
			type="button"
			disabled={loading}
			onclick={onrun}
			class="flex w-full items-center justify-center gap-2 rounded-lg bg-gradient-to-r from-emerald-500 to-teal-400 px-4 py-2 text-xs font-bold text-slate-950 shadow-lg shadow-emerald-500/20 transition hover:brightness-110 disabled:opacity-50"
		>
			<Sparkles class="h-3.5 w-3.5" />
			{loading ? 'Running Query...' : 'Run Analytical Query'}
		</button>
	</div>
</aside>

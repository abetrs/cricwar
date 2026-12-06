<script lang="ts">
	import { onMount } from 'svelte';
	import {
		fetchCoverage,
		fetchDimensions,
		runAnalyticalQuery,
		runDrilldown
	} from '$lib/api/client';
	import ChartCanvas from '$lib/components/ChartCanvas.svelte';
	import DataShelf from '$lib/components/DataShelf.svelte';
	import DataTable from '$lib/components/DataTable.svelte';
	import FilterSidebar, { type FilterFormState } from '$lib/components/FilterSidebar.svelte';
	import MatchDrilldownDrawer from '$lib/components/MatchDrilldownDrawer.svelte';
	import {
		analysisState,
		makeDefaultFilterState,
		mkQualifier,
		saveWorkspaceSettings
	} from '$lib/stores/workspace.svelte';
	import type {
		DrilldownResponse,
		FilterCondition,
		HavingCondition,
		QualifiedMetricSpec,
		QueryRequest,
		QueryResponse
	} from '$lib/types/query';
	import {
		Activity,
		AlertTriangle,
		Code2,
		Database,
		Layers,
		PanelLeftClose,
		PanelLeftOpen,
		Zap
	} from 'lucide-svelte';

	const QUERY_CACHE_MAX = 25;
	let loading = $state(false);
	let errorMsg = $state<string | null>(null);
	let showCoverageModal = $state(false);
	let activeAbort: AbortController | null = null;
	let activeQuerySeq = 0;

	$effect(() => {
		void JSON.stringify({
			f: analysisState.filters,
			g: analysisState.groupBy,
			m: analysisState.selectedMetrics,
			qm: analysisState.qualifiedMetrics,
			s: analysisState.sort,
			l: analysisState.limit,
			sh: analysisState.shelf,
			sf: analysisState.showFilters,
			ss: analysisState.showSql
		});
		saveWorkspaceSettings();
	});

	function sortRowsClientSide(
		rows: Record<string, unknown>[],
		field: string,
		direction: 'asc' | 'desc'
	): Record<string, unknown>[] {
		const mult = direction === 'asc' ? 1 : -1;
		return [...rows].sort((a, b) => {
			const va = a[field];
			const vb = b[field];
			const aNull = va === null || va === undefined;
			const bNull = vb === null || vb === undefined;
			if (aNull && bNull) return 0;
			if (aNull) return 1;
			if (bNull) return -1;
			if (typeof va === 'number' && typeof vb === 'number') {
				return (va - vb) * mult;
			}
			return (
				String(va).localeCompare(String(vb), undefined, {
					numeric: true,
					sensitivity: 'base'
				}) * mult
			);
		});
	}

	function buildCacheKey(req: QueryRequest): string {
		return JSON.stringify({
			domain: req.domain,
			view_mode: req.view_mode,
			group_by: req.group_by,
			metrics: req.metrics,
			qualified_metrics: req.qualified_metrics ?? [],
			filters: req.filters,
			having: req.having,
			limit: req.limit,
			offset: req.offset
		});
	}

	function syncShelfForColumns(res: QueryResponse) {
		const colKeys = new Set(res.columns.map((c) => c.key));
		const firstDim =
			res.columns.find((c) => c.role === 'dimension' && !c.key.endsWith('_id'))?.key ??
			res.columns[0]?.key ??
			'';
		const metricKeys = res.columns.filter((c) => c.role === 'metric').map((c) => c.key);

		if (!colKeys.has(analysisState.shelf.x)) analysisState.shelf.x = firstDim;
		if (!metricKeys.includes(analysisState.shelf.y)) analysisState.shelf.y = metricKeys[0] ?? '';
		if (analysisState.shelf.color && !colKeys.has(analysisState.shelf.color)) analysisState.shelf.color = '';
		if (analysisState.shelf.size && !metricKeys.includes(analysisState.shelf.size))
			analysisState.shelf.size = metricKeys[1] ?? '';
		if (analysisState.shelf.strokeWidth && !metricKeys.includes(analysisState.shelf.strokeWidth))
			analysisState.shelf.strokeWidth = '';
		if (analysisState.shelf.facet && !colKeys.has(analysisState.shelf.facet)) analysisState.shelf.facet = '';
		const validRadar = analysisState.shelf.radarAxes.filter((k) => metricKeys.includes(k));
		analysisState.shelf.radarAxes = validRadar.length >= 3 ? validRadar : metricKeys.slice(0, 6);
	}

	// Match Drill-Down Drawer state
	let drillOpen = $state(false);
	let drillTitle = $state('');
	let drillSubtitle = $state('');
	let drillLoading = $state(false);
	let drillError = $state<string | null>(null);
	let drillData = $state<DrilldownResponse | null>(null);

	// Auto-adjust metrics when discipline switches
	$effect(() => {
		if (analysisState.filters.domain !== analysisState.prevDomain) {
			analysisState.prevDomain = analysisState.filters.domain;
			analysisState.qualifiedMetrics = [];
			if (analysisState.filters.domain === 'team') {
				analysisState.groupBy = ['team'];
				analysisState.selectedMetrics = [
					'matches',
					'wins',
					'innings',
					'total_runs',
					'runs_per_wicket',
					'run_rate'
				];
				analysisState.filters.qualifiers = [mkQualifier('innings', 'gte', '15')];
				analysisState.sort = [{ field: 'total_runs', direction: 'desc' }];
			} else if (analysisState.filters.domain === 'bowling') {
				analysisState.groupBy = ['player'];
				analysisState.selectedMetrics = [
					'matches',
					'innings',
					'wickets',
					'bowling_average',
					'economy_rate',
					'pos_bowl_avg_index',
					'pos_adj_bowl_avg',
					'pos_econ_index',
					'pos_adj_econ',
					'cricwar'
				];
				analysisState.filters.qualifiers = [mkQualifier('wickets', 'gte', '100')];
				analysisState.sort = [{ field: 'pos_bowl_avg_index', direction: 'desc' }];
			} else if (analysisState.filters.domain === 'all_round') {
				analysisState.groupBy = ['player'];
				analysisState.selectedMetrics = [
					'bat_innings',
					'runs',
					'batting_average',
					'pos_avg_index',
					'overs',
					'wickets',
					'bowling_average',
					'pos_bowl_avg_index',
					'pos_index_diff',
					'combined_cricwar'
				];
				analysisState.filters.batPosMin = '';
				analysisState.filters.batPosMax = '';
				analysisState.filters.qualifiers = [
					mkQualifier('bat_innings', 'gte', '20'),
					mkQualifier('overs', 'gte', '100')
				];
				analysisState.sort = [{ field: 'combined_cricwar', direction: 'desc' }];
			} else if (analysisState.filters.domain === 'fielding') {
				analysisState.groupBy = ['player'];
				analysisState.selectedMetrics = [
					'matches',
					'catches',
					'catches_wk',
					'stumpings',
					'run_outs_direct',
					'total_dismissals'
				];
				analysisState.filters.qualifiers = [];
				analysisState.sort = [{ field: 'total_dismissals', direction: 'desc' }];
			} else {
				analysisState.groupBy = ['player'];
				analysisState.selectedMetrics = [
					'matches',
					'innings',
					'runs',
					'batting_average',
					'pos_avg_index',
					'pos_adj_avg',
					'pos_rpi_index',
					'pos_adj_rpi',
					'cricwar'
				];
				analysisState.filters.qualifiers = [mkQualifier('innings', 'gte', '30')];
				analysisState.sort = [{ field: 'pos_avg_index', direction: 'desc' }];
			}
			execute();
		}
	});

	function hasGlobalBallFilter(): boolean {
		const filters = analysisState.filters;
		return Boolean(
			filters.powerplayFilters.length > 0 ||
				filters.phases.length > 0 ||
				filters.overMin ||
				filters.overMax ||
				(filters.domain === 'batting' &&
					(filters.bowlerCategory ||
						filters.bowlerArm ||
						filters.bowlingStyles.length > 0 ||
						filters.bowlingRoles.length > 0)) ||
				(filters.domain === 'bowling' && filters.batterHand) ||
				analysisState.groupBy.some((g) =>
					['phase', 'phase_group', 'powerplay_type', 'powerplay_era_regime'].includes(g)
				)
		);
	}

	function buildQueryRequest(): QueryRequest {
		const filters = analysisState.filters;
		const conds: FilterCondition[] = [];

		if (filters.formats.length > 0)
			conds.push({ field: 'format', operator: 'in', value: filters.formats });
		if (filters.gender) conds.push({ field: 'gender', operator: 'eq', value: filters.gender });
		if (filters.granularity)
			conds.push({ field: 'data_granularity', operator: 'eq', value: filters.granularity });

		if (filters.players.length > 0)
			conds.push({ field: 'player_id', operator: 'in', value: filters.players.map((p) => p.id) });
		if (filters.teams.length > 0)
			conds.push({ field: 'team_id', operator: 'in', value: filters.teams.map((t) => t.id) });
		if (filters.oppositions.length > 0)
			conds.push({
				field: 'opposition_id',
				operator: 'in',
				value: filters.oppositions.map((t) => t.id)
			});
		if (filters.venues.length > 0)
			conds.push({ field: 'venue_id', operator: 'in', value: filters.venues.map((v) => v.id) });
		if (filters.series.length > 0)
			conds.push({ field: 'series_id', operator: 'in', value: filters.series.map((s) => s.id) });
		if (filters.competitions.length > 0)
			conds.push({
				field: 'competition',
				operator: 'in',
				value: filters.competitions.map((c) => c.id)
			});
		if (filters.hostCountries.length > 0)
			conds.push({
				field: 'host_country',
				operator: 'in',
				value: filters.hostCountries.map((c) => c.id)
			});
		if (filters.continents.length > 0)
			conds.push({ field: 'host_continent', operator: 'in', value: filters.continents });
		if (filters.homeAwayNeutral.length > 0)
			conds.push({ field: 'home_away_neutral', operator: 'in', value: filters.homeAwayNeutral });
		if (filters.teamResults.length > 0)
			conds.push({ field: 'team_result', operator: 'in', value: filters.teamResults });
		if (filters.inningsNumbers.length > 0)
			conds.push({ field: 'innings_number', operator: 'in', value: filters.inningsNumbers });

		if (filters.tossDecision)
			conds.push({ field: 'toss_decision', operator: 'eq', value: filters.tossDecision });
		if (filters.wonToss)
			conds.push({ field: 'won_toss', operator: 'eq', value: filters.wonToss === 'true' });
		if (filters.isCaptain)
			conds.push({ field: 'is_captain', operator: 'eq', value: filters.isCaptain === 'true' });
		if (filters.isKeeper)
			conds.push({ field: 'is_wicketkeeper', operator: 'eq', value: filters.isKeeper === 'true' });
		if (filters.isDebut)
			conds.push({ field: 'is_debut_in_format', operator: 'eq', value: filters.isDebut === 'true' });

		if (filters.domain === 'batting' || filters.domain === 'all_round') {
			if (filters.batPosMin && filters.batPosMax) {
				conds.push({
					field: 'batting_position',
					operator: 'between',
					value: [Number(filters.batPosMin), Number(filters.batPosMax)]
				});
			} else if (filters.batPosMin) {
				conds.push({ field: 'batting_position', operator: 'gte', value: Number(filters.batPosMin) });
			} else if (filters.batPosMax) {
				conds.push({ field: 'batting_position', operator: 'lte', value: Number(filters.batPosMax) });
			}
		}
		if (
			filters.bowlingRoles.length > 0 &&
			(filters.domain === 'bowling' || filters.domain === 'batting' || filters.domain === 'all_round')
		) {
			conds.push({ field: 'bowling_role', operator: 'in', value: filters.bowlingRoles });
		}

		if (filters.yearMin && filters.yearMax) {
			conds.push({
				field: 'calendar_year',
				operator: 'between',
				value: [Number(filters.yearMin), Number(filters.yearMax)]
			});
		} else if (filters.yearMin) {
			conds.push({ field: 'calendar_year', operator: 'gte', value: Number(filters.yearMin) });
		} else if (filters.yearMax) {
			conds.push({ field: 'calendar_year', operator: 'lte', value: Number(filters.yearMax) });
		}

		if (filters.powerplayFilters.length > 0)
			conds.push({ field: 'powerplay_filter', operator: 'in', value: filters.powerplayFilters });
		if (filters.phases.length > 0)
			conds.push({ field: 'phase', operator: 'in', value: filters.phases });
		if (filters.bowlerCategory)
			conds.push({ field: 'bowler_category', operator: 'eq', value: filters.bowlerCategory });
		if (filters.bowlerArm)
			conds.push({ field: 'bowler_arm', operator: 'eq', value: filters.bowlerArm });
		if (filters.bowlingStyles.length > 0)
			conds.push({ field: 'bowling_style', operator: 'in', value: filters.bowlingStyles });
		if (filters.batterHand)
			conds.push({ field: 'batter_hand', operator: 'eq', value: filters.batterHand });
		if (filters.overMin && filters.overMax) {
			conds.push({
				field: 'over_number',
				operator: 'between',
				value: [Number(filters.overMin), Number(filters.overMax)]
			});
		} else if (filters.overMin) {
			conds.push({ field: 'over_number', operator: 'gte', value: Number(filters.overMin) });
		} else if (filters.overMax) {
			conds.push({ field: 'over_number', operator: 'lte', value: Number(filters.overMax) });
		}

		const activeMetrics = analysisState.selectedMetrics;

		// Compile Unlimited Qualifying Rules
		const having: HavingCondition[] = [];
		for (const q of filters.qualifiers) {
			if (!q.enabled || !q.metric || q.value === '') continue;
			const v1 = Number(q.value);
			if (!Number.isFinite(v1)) continue;
			if (q.operator === 'between') {
				const v2 = Number(q.valueMax);
				if (!Number.isFinite(v2)) continue;
				having.push({
					metric: q.metric,
					operator: 'between',
					value: [v1, v2],
					phase: q.phase || null,
					source_domain: q.source_domain || null
				});
			} else {
				having.push({
					metric: q.metric,
					operator: q.operator,
					value: v1,
					phase: q.phase || null,
					source_domain: q.source_domain || null
				});
			}
		}

		const validOutputKeys = new Set([
			...activeMetrics,
			...analysisState.qualifiedMetrics.map((q) => q.alias)
		]);
		const validSort = analysisState.sort.filter(
			(s) => validOutputKeys.has(s.field) || analysisState.groupBy.some((g) => s.field.startsWith(g))
		);
		const fallbackSort = activeMetrics[0] ?? analysisState.qualifiedMetrics[0]?.alias ?? 'runs';

		return {
			domain: filters.domain,
			view_mode: filters.viewMode,
			group_by: analysisState.groupBy,
			metrics: activeMetrics,
			qualified_metrics: analysisState.qualifiedMetrics,
			filters: conds.length > 0 ? { op: 'AND', conditions: conds } : null,
			having,
			sort: validSort.length > 0 ? validSort : [{ field: fallbackSort, direction: 'desc' }],
			limit: filters.viewMode === 'aggregate' ? analysisState.limit : Math.min(analysisState.limit, 200),
			offset: 0,
			include_sql_debug: true
		};
	}

	let qualifierDebounceTimer: ReturnType<typeof setTimeout> | null = null;

	function handleChartQualifierChange(needsBackendRefetch: boolean) {
		saveWorkspaceSettings();
		if (!needsBackendRefetch) return;
		if (qualifierDebounceTimer) clearTimeout(qualifierDebounceTimer);
		qualifierDebounceTimer = setTimeout(() => {
			qualifierDebounceTimer = null;
			execute();
		}, 240);
	}

	async function execute() {
		const req = buildQueryRequest();
		const cacheKey = buildCacheKey(req);
		const cached = analysisState.queryCache.get(cacheKey);
		if (cached && cached.meta.total_rows <= cached.rows.length) {
			analysisState.queryCache.delete(cacheKey);
			analysisState.queryCache.set(cacheKey, cached);
			const activeSort = req.sort[0];
			const sortedRows = activeSort
				? sortRowsClientSide(cached.rows, activeSort.field, activeSort.direction)
				: cached.rows;
			const nextRes: QueryResponse = {
				...cached,
				rows: sortedRows,
				meta: { ...cached.meta, execution_ms: 0 }
			};
			analysisState.lastQueryRequest = req;
			analysisState.response = nextRes;
			errorMsg = null;
			syncShelfForColumns(nextRes);
			return;
		}

		if (activeAbort) activeAbort.abort();
		const ctrl = new AbortController();
		activeAbort = ctrl;
		const seq = ++activeQuerySeq;

		loading = true;
		errorMsg = null;
		try {
			analysisState.lastQueryRequest = req;
			const res = await runAnalyticalQuery(req, ctrl.signal);
			if (seq !== activeQuerySeq) return;
			if (analysisState.queryCache.size >= QUERY_CACHE_MAX) {
				const oldestKey = analysisState.queryCache.keys().next().value;
				if (oldestKey !== undefined) analysisState.queryCache.delete(oldestKey);
			}
			analysisState.queryCache.set(cacheKey, res);
			analysisState.response = res;
			syncShelfForColumns(res);
		} catch (e) {
			if (e instanceof DOMException && e.name === 'AbortError') return;
			if (seq === activeQuerySeq) {
				errorMsg = e instanceof Error ? e.message : String(e);
			}
		} finally {
			if (seq === activeQuerySeq) {
				loading = false;
			}
		}
	}

	async function openDrilldown(row: Record<string, unknown>, clickedCol?: string) {
		if (!analysisState.lastQueryRequest || !analysisState.response) return;
		const sliceFilters: Record<string, unknown> = {};
		const titleParts: string[] = [];

		for (const col of analysisState.response.columns) {
			if (col.role !== 'dimension') continue;
			const v = row[col.key];
			if (v === null || v === undefined) continue;
			if (
				col.key.endsWith('_id') ||
				[
					'host_country',
					'host_continent',
					'home_away_neutral',
					'calendar_year',
					'season',
					'competition',
					'format',
					'innings_number',
					'batting_position',
					'bowling_role',
					'phase',
					'phase_group',
					'powerplay_type',
					'powerplay_era_regime',
					'bowler_category',
					'bowling_style',
					'batter_hand'
				].includes(col.key)
			) {
				sliceFilters[col.key] = v;
			}
			if (!col.key.endsWith('_id')) {
				titleParts.push(String(v));
			}
		}

		drillOpen = true;
		drillTitle = titleParts.join(' · ') || 'Match Drill-Down';
		drillSubtitle = clickedCol
			? `Contributing matches for ${clickedCol.replaceAll('_', ' ')}`
			: 'All contributing matches in active slice';
		drillLoading = true;
		drillError = null;
		drillData = null;

		try {
			drillData = await runDrilldown({
				query: analysisState.lastQueryRequest,
				slice_filters: sliceFilters,
				limit: 200
			});
		} catch (e) {
			drillError = e instanceof Error ? e.message : String(e);
		} finally {
			drillLoading = false;
		}
	}

	function handleSort(field: string) {
		const cur = analysisState.sort[0];
		const nextDir: 'asc' | 'desc' =
			cur && cur.field === field ? (cur.direction === 'desc' ? 'asc' : 'desc') : 'desc';
		analysisState.sort = [{ field, direction: nextDir }];

		if (analysisState.response && analysisState.response.meta.total_rows <= analysisState.response.rows.length) {
			const sortedRows = sortRowsClientSide(analysisState.response.rows, field, nextDir);
			analysisState.response = {
				...analysisState.response,
				rows: sortedRows,
				meta: { ...analysisState.response.meta, execution_ms: 0 }
			};
			if (analysisState.lastQueryRequest) {
				analysisState.lastQueryRequest = {
					...analysisState.lastQueryRequest,
					sort: [{ field, direction: nextDir }]
				};
			}
			return;
		}
		execute();
	}

	function trySliceColumnsClientSide(
		nextMetrics: string[],
		nextQualified: QualifiedMetricSpec[]
	): boolean {
		const response = analysisState.response;
		if (!response || response.meta.total_rows > response.rows.length) return false;
		// Only slice columns client-side when scope won't widen from ball_by_ball_only to all_eras
		if (response.meta.granularity_scope !== 'all_eras' && !hasGlobalBallFilter()) return false;

		const loadedMetricKeys = new Set(
			response.columns.filter((c) => c.role === 'metric').map((c) => c.key)
		);
		const targetMetricKeys = new Set([...nextMetrics, ...nextQualified.map((q) => q.alias)]);
		if (targetMetricKeys.size === 0) return false;
		for (const k of targetMetricKeys) {
			if (!loadedMetricKeys.has(k)) return false;
		}
		if (
			nextMetrics.length >= analysisState.selectedMetrics.length &&
			nextQualified.length >= analysisState.qualifiedMetrics.length
		) {
			return false;
		}

		const nextCols = response.columns.filter(
			(c) => c.role === 'dimension' || targetMetricKeys.has(c.key)
		);
		let nextRows = response.rows;
		const curSort = analysisState.sort[0];
		if (curSort && !targetMetricKeys.has(curSort.field) && !curSort.field.startsWith('player') && !curSort.field.startsWith('team')) {
			const fallbackField = nextMetrics[0] ?? nextQualified[0]?.alias ?? '';
			if (fallbackField) {
				analysisState.sort = [{ field: fallbackField, direction: 'desc' }];
				nextRows = sortRowsClientSide(nextRows, fallbackField, 'desc');
			}
		}

		const nextRes: QueryResponse = {
			...response,
			columns: nextCols,
			rows: nextRows,
			meta: { ...response.meta, execution_ms: 0 }
		};
		analysisState.response = nextRes;
		syncShelfForColumns(nextRes);
		return true;
	}

	function resetFilters() {
		analysisState.filters = makeDefaultFilterState();
		analysisState.prevDomain = 'batting';
		analysisState.groupBy = ['player'];
		analysisState.qualifiedMetrics = [];
		analysisState.selectedMetrics = [
			'matches',
			'innings',
			'runs',
			'batting_average',
			'pos_avg_index',
			'pos_adj_avg',
			'pos_rpi_index',
			'pos_adj_rpi',
			'cricwar'
		];
		analysisState.sort = [{ field: 'pos_avg_index', direction: 'desc' }];
		analysisState.shelf.axisPlacement = 'edges';
		analysisState.shelf.xCross = null;
		analysisState.shelf.yCross = null;
		analysisState.shelf.showLabels = false;
		analysisState.shelf.labelField = '';
		execute();
	}

	function applyPreset(
		preset:
			| 'test_pos_bat'
			| 'test_pos_bowl'
			| 't20_pp_vs_death'
			| 'team_odi_spider'
			| 'all_round_quadrant'
	) {
		const f = makeDefaultFilterState();
		f.batPosMin = '';
		f.batPosMax = '';
		f.qualifiers = [];
		analysisState.filters = f;
		analysisState.qualifiedMetrics = [];
		analysisState.shelf.axisPlacement = 'edges';
		analysisState.shelf.xCross = null;
		analysisState.shelf.yCross = null;
		analysisState.shelf.showLabels = false;
		analysisState.shelf.labelField = '';

		if (preset === 'test_pos_bat') {
			analysisState.filters.domain = 'batting';
			analysisState.prevDomain = 'batting';
			analysisState.filters.formats = ['TEST'];
			analysisState.filters.batPosMin = '1';
			analysisState.filters.batPosMax = '7';
			analysisState.filters.qualifiers = [mkQualifier('innings', 'gte', '30')];
			analysisState.groupBy = ['player'];
			analysisState.selectedMetrics = [
				'matches',
				'innings',
				'runs',
				'batting_average',
				'pos_avg_index',
				'pos_adj_avg',
				'pos_rpi_index',
				'pos_adj_rpi',
				'cricwar'
			];
			analysisState.sort = [{ field: 'pos_avg_index', direction: 'desc' }];
			analysisState.shelf.chartMode = 'table';
		} else if (preset === 'test_pos_bowl') {
			analysisState.filters.domain = 'bowling';
			analysisState.prevDomain = 'bowling';
			analysisState.filters.formats = ['TEST'];
			analysisState.filters.qualifiers = [mkQualifier('wickets', 'gte', '150')];
			analysisState.groupBy = ['player'];
			analysisState.selectedMetrics = [
				'matches',
				'wickets',
				'bowling_average',
				'economy_rate',
				'pos_bowl_avg_index',
				'pos_adj_bowl_avg',
				'pos_econ_index',
				'pos_adj_econ',
				'pos_bowl_sr_index',
				'pos_adj_bowl_sr',
				'cricwar'
			];
			analysisState.sort = [{ field: 'pos_bowl_avg_index', direction: 'desc' }];
			analysisState.shelf.chartMode = 'table';
		} else if (preset === 't20_pp_vs_death') {
			analysisState.filters.domain = 'batting';
			analysisState.prevDomain = 'batting';
			analysisState.filters.formats = ['T20I', 'FRANCHISE_T20'];
			analysisState.filters.qualifiers = [
				mkQualifier('balls_faced', 'gte', '250', 'mandatory_pp'),
				mkQualifier('balls_faced', 'gte', '200', 'death')
			];
			analysisState.groupBy = ['player'];
			analysisState.selectedMetrics = ['runs', 'strike_rate', 'true_sr_index', 'true_adj_sr'];
			analysisState.qualifiedMetrics = [
				{
					alias: 'pp_true_sr',
					metric: 'true_adj_sr',
					source_domain: 'batting',
					phase: 'mandatory_pp',
					label: 'Powerplay True Adj SR'
				},
				{
					alias: 'death_true_sr',
					metric: 'true_adj_sr',
					source_domain: 'batting',
					phase: 'death',
					label: 'Death True Adj SR'
				},
				{
					alias: 'death_true_avg',
					metric: 'true_avg_index',
					source_domain: 'batting',
					phase: 'death',
					label: 'Death True Avg Index'
				}
			];
			analysisState.sort = [{ field: 'death_true_sr', direction: 'desc' }];
			analysisState.shelf.chartMode = 'scatter';
			analysisState.shelf.x = 'pp_true_sr';
			analysisState.shelf.y = 'death_true_sr';
			analysisState.shelf.size = 'runs';
			analysisState.shelf.showLabels = true;
		} else if (preset === 'team_odi_spider') {
			analysisState.filters.domain = 'team';
			analysisState.prevDomain = 'team';
			analysisState.filters.formats = ['ODI'];
			analysisState.filters.yearMin = '2019';
			analysisState.filters.qualifiers = [mkQualifier('matches', 'gte', '25', '', 'team_bat')];
			analysisState.groupBy = ['team'];
			analysisState.selectedMetrics = [];
			analysisState.qualifiedMetrics = [
				{
					alias: 'sp1_pp_econ_idx',
					metric: 'true_econ_index',
					source_domain: 'team_bowl',
					phase: 'any_powerplay',
					label: 'Powerplay True Economy Index'
				},
				{
					alias: 'sp2_mid_pos_econ',
					metric: 'pos_econ_index',
					source_domain: 'team_bowl',
					phase: 'middle',
					label: 'Middle Positional Economy Index'
				},
				{
					alias: 'sp3_death_bat_sr',
					metric: 'true_sr_index',
					source_domain: 'team_bat',
					phase: 'death',
					label: 'Death True Strike Rate Index'
				},
				{
					alias: 'sp4_pp_bat_avg',
					metric: 'true_avg_index',
					source_domain: 'team_bat',
					phase: 'any_powerplay',
					label: 'Powerplay True Average Index'
				},
				{
					alias: 'sp5_death_bowl_econ',
					metric: 'true_adj_econ',
					source_domain: 'team_bowl',
					phase: 'death',
					label: 'Death True Adjusted Economy'
				}
			];
			analysisState.sort = [{ field: 'sp3_death_bat_sr', direction: 'desc' }];
			analysisState.limit = 1000;
			analysisState.shelf.chartMode = 'radar';
			analysisState.shelf.radarScaleMode = 'index_100';
			analysisState.shelf.radarAxes = [
				'sp1_pp_econ_idx',
				'sp2_mid_pos_econ',
				'sp3_death_bat_sr',
				'sp4_pp_bat_avg',
				'sp5_death_bowl_econ'
			];
		} else if (preset === 'all_round_quadrant') {
			analysisState.filters.domain = 'all_round';
			analysisState.prevDomain = 'all_round';
			analysisState.filters.formats = ['TEST'];
			analysisState.filters.qualifiers = [
				mkQualifier('bat_innings', 'gte', '25'),
				mkQualifier('overs', 'gte', '200')
			];
			analysisState.groupBy = ['player'];
			analysisState.selectedMetrics = [
				'bat_innings',
				'runs',
				'pos_avg_index',
				'pos_adj_avg',
				'overs',
				'wickets',
				'pos_bowl_avg_index',
				'pos_adj_bowl_avg',
				'pos_index_diff',
				'combined_cricwar'
			];
			analysisState.sort = [{ field: 'pos_index_diff', direction: 'desc' }];
			analysisState.shelf.chartMode = 'scatter';
			analysisState.shelf.x = 'pos_avg_index';
			analysisState.shelf.y = 'pos_bowl_avg_index';
			analysisState.shelf.size = 'combined_cricwar';
			analysisState.shelf.showLabels = true;
			analysisState.shelf.axisPlacement = 'origin';
			analysisState.shelf.xCross = 100;
			analysisState.shelf.yCross = 100;
		}
		execute();
	}

	onMount(async () => {
		if (!analysisState.coverage || !analysisState.catalog) {
			try {
				const [cov, cat] = await Promise.all([fetchCoverage(), fetchDimensions()]);
				analysisState.coverage = cov;
				analysisState.catalog = cat;
			} catch (e) {
				errorMsg = e instanceof Error ? e.message : 'Failed to load backend metadata';
			}
		}
		if (!analysisState.response) {
			await execute();
		}
	});
</script>

<div
	class="flex min-h-0 flex-1 flex-col bg-[#060911] lg:h-[calc(100dvh-54px)] lg:max-h-[calc(100dvh-54px)] lg:flex-none lg:overflow-hidden"
>
	<!-- Quick Views & Live Coverage Strip -->
	<div
		class="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 bg-[#0b1120] px-5 py-2 text-xs"
	>
		<div class="flex flex-wrap items-center gap-1.5">
			<button
				type="button"
				onclick={() => (analysisState.showFilters = !analysisState.showFilters)}
				class="mr-1 inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-0.5 text-[11px] font-semibold transition {analysisState.showFilters
					? 'border-slate-700 bg-slate-900 text-slate-200 hover:border-emerald-500/50'
					: 'border-emerald-500/50 bg-emerald-500/15 text-emerald-200 hover:bg-emerald-500/25'}"
			>
				{#if analysisState.showFilters}
					<PanelLeftClose class="h-3.5 w-3.5" /> Hide Filters
				{:else}
					<PanelLeftOpen class="h-3.5 w-3.5" /> Show Filters
				{/if}
			</button>
			<span class="inline-flex items-center gap-1 text-[11px] font-bold text-slate-400">
				<Zap class="h-3 w-3 text-amber-400" /> Quick Views:
			</span>
			<button
				type="button"
				onclick={() => applyPreset('test_pos_bat')}
				class="rounded-full border border-emerald-500/40 bg-emerald-500/12 px-2.5 py-0.5 text-[11px] font-medium text-emerald-200 transition hover:bg-emerald-500/20"
			>
				All-Time Test Positional
			</button>
			<button
				type="button"
				onclick={() => applyPreset('test_pos_bowl')}
				class="rounded-full border border-slate-700/80 bg-slate-900 px-2.5 py-0.5 text-[11px] text-slate-200 transition hover:border-emerald-500/60 hover:text-emerald-200"
			>
				Test Bowlers Positional
			</button>
			<button
				type="button"
				onclick={() => applyPreset('t20_pp_vs_death')}
				class="rounded-full border border-cyan-500/40 bg-cyan-500/10 px-2.5 py-0.5 text-[11px] font-medium text-cyan-200 transition hover:bg-cyan-500/20"
			>
				T20 True Bat (PP vs Death)
			</button>
			<button
				type="button"
				onclick={() => applyPreset('team_odi_spider')}
				class="rounded-full border border-violet-500/40 bg-violet-500/10 px-2.5 py-0.5 text-[11px] font-medium text-violet-200 transition hover:bg-violet-500/20"
			>
				Team ODI Spider (Multi-Phase)
			</button>
			<button
				type="button"
				onclick={() => applyPreset('all_round_quadrant')}
				class="rounded-full border border-amber-500/40 bg-amber-500/10 px-2.5 py-0.5 text-[11px] font-medium text-amber-200 transition hover:bg-amber-500/20"
			>
				All-Rounders Quadrant (100×100)
			</button>
		</div>

		{#if analysisState.coverage}
			<button
				type="button"
				onclick={() => (showCoverageModal = !showCoverageModal)}
				class="flex items-center gap-2 rounded-lg border border-slate-800 bg-slate-950/90 px-2.5 py-1 text-[11px] transition hover:border-emerald-500/50"
			>
				<Database class="h-3 w-3 text-emerald-400" />
				<span class="font-mono-num font-semibold text-slate-100"
					>{analysisState.coverage.totals.matches.toLocaleString()}</span
				>
				<span class="text-slate-400">Matches</span>
				<span class="text-slate-700">|</span>
				<span class="font-mono-num font-semibold text-emerald-300"
					>{(analysisState.coverage.totals.deliveries / 1_000_000).toFixed(2)}M</span
				>
				<span class="text-slate-400">Balls</span>
			</button>
		{/if}
	</div>

	<!-- Coverage Breakdown Drawer -->
	{#if showCoverageModal && analysisState.coverage}
		<div class="border-b border-slate-800 bg-slate-900/95 px-5 py-3 text-xs">
			<div class="mb-2 flex items-center justify-between">
				<span class="font-semibold text-slate-200">
					Live Coverage Breakdown — Ball-by-Ball: {analysisState.coverage.totals.ball_by_ball_matches.toLocaleString()}
					matches · Scorecard-Only: {analysisState.coverage.totals.scorecard_only_matches.toLocaleString()} matches
				</span>
				<button
					type="button"
					onclick={() => (showCoverageModal = false)}
					class="text-slate-400 hover:text-white">Close</button
				>
			</div>
			<div class="flex flex-wrap gap-2">
				{#each analysisState.coverage.by_format as item}
					<div class="rounded-lg border border-slate-800 bg-slate-950 px-2.5 py-1.5">
						<span class="font-semibold text-emerald-300">{item.format}</span>
						<span class="ml-1 text-slate-400">({item.gender})</span>
						<span
							class="ml-1.5 rounded px-1 py-0.5 text-[10px] {item.data_granularity === 'ball_by_ball'
								? 'bg-sky-500/20 text-sky-300'
								: 'bg-amber-500/20 text-amber-300'}"
						>
							{item.data_granularity === 'ball_by_ball' ? 'BBB' : 'SC'}
						</span>
						<div class="font-mono-num mt-0.5 text-[11px] text-slate-200">
							{item.matches.toLocaleString()} matches · {item.min_year}–{item.max_year}
						</div>
					</div>
				{/each}
			</div>
		</div>
	{/if}

	<!-- Main 2-Pane Workspace (Visualization leads first at top across viewports) -->
	<div class="flex min-h-0 flex-1 flex-col lg:flex-row lg:overflow-hidden">
		{#if analysisState.showFilters}
			<div class="order-2 flex min-h-0 flex-col lg:order-1 lg:h-full lg:max-h-full lg:shrink-0 lg:overflow-hidden">
				<FilterSidebar
					state={analysisState.filters}
					catalog={analysisState.catalog}
					onrun={execute}
					onreset={resetFilters}
					{loading}
				/>
			</div>
		{/if}

		<main class="order-1 flex min-h-0 min-w-0 flex-1 flex-col lg:order-2 lg:h-full lg:overflow-y-auto">
			<DataShelf
				section="controls"
				domain={analysisState.filters.domain}
				catalog={analysisState.catalog}
				groupBy={analysisState.groupBy}
				selectedMetrics={analysisState.selectedMetrics}
				qualifiedMetrics={analysisState.qualifiedMetrics}
				columns={analysisState.response?.columns ?? []}
				shelf={analysisState.shelf}
				onGroupByChange={(gb) => {
					analysisState.groupBy = gb;
					execute();
				}}
				onMetricsChange={(m) => {
					const sliced = trySliceColumnsClientSide(m, analysisState.qualifiedMetrics);
					analysisState.selectedMetrics = m;
					if (!sliced) execute();
				}}
				onQualifiedChange={(qm) => {
					const sliced = trySliceColumnsClientSide(analysisState.selectedMetrics, qm);
					analysisState.qualifiedMetrics = qm;
					if (!sliced) execute();
				}}
			/>

			{#if errorMsg}
				<div class="mx-4 mt-3 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
					<strong>Query Error:</strong> {errorMsg}
				</div>
			{/if}

			<!-- Primary Visualization / Table Canvas (Immediately visible at top) -->
			<div
				class="min-h-[420px] shrink-0 border-b border-slate-800/80 bg-[#060911] {analysisState.shelf.chartMode ===
				'table'
					? 'h-[520px] lg:h-[calc(100vh-200px)] lg:min-h-[420px]'
					: 'h-[470px] lg:h-[calc(100vh-195px)] lg:min-h-[400px] lg:max-h-[600px]'}"
			>
				{#if loading && !analysisState.response}
					<div class="flex h-full items-center justify-center text-sm text-slate-400">
						Querying DuckDB analytical engine...
					</div>
				{:else if analysisState.response}
					{#if analysisState.shelf.chartMode === 'table'}
						<DataTable
							columns={analysisState.response.columns}
							rows={analysisState.response.rows}
							sort={analysisState.sort}
							heatmapEnabled={analysisState.shelf.heatmapEnabled}
							onSort={handleSort}
							onDrilldown={openDrilldown}
						/>
					{:else}
						<ChartCanvas
							columns={analysisState.response.columns}
							rows={analysisState.response.rows}
							shelf={analysisState.shelf}
							qualifiers={analysisState.filters.qualifiers}
							serverHaving={analysisState.lastQueryRequest?.having ?? []}
							totalRows={analysisState.response.meta.total_rows}
							onQualifierChange={handleChartQualifierChange}
							onDrilldown={(row) => openDrilldown(row)}
						/>
					{/if}
				{/if}
			</div>

			{#if analysisState.response}
				<div
					class="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 bg-[#070b14] px-4 py-2 text-xs"
				>
					<div class="flex flex-wrap items-center gap-3">
						<span class="inline-flex items-center gap-1.5 text-slate-300">
							<Activity class="h-3.5 w-3.5 text-emerald-400" />
							<strong class="font-mono-num text-white">{analysisState.response.meta.execution_ms}ms</strong>
						</span>
						<span class="inline-flex items-center gap-1.5 text-slate-300">
							<Layers class="h-3.5 w-3.5 text-sky-400" />
							<strong class="font-mono-num text-white"
								>{analysisState.response.meta.matches_included.toLocaleString()}</strong
							>
							matches ·
							<strong class="font-mono-num text-white"
								>{analysisState.response.meta.total_rows.toLocaleString()}</strong
							>
							entities
						</span>
						{#if analysisState.response.meta.granularity_notice}
							<span
								class="inline-flex items-center gap-1 rounded-full bg-amber-500/15 px-2.5 py-0.5 text-[11px] font-medium text-amber-200"
							>
								<AlertTriangle class="h-3 w-3" />
								{analysisState.response.meta.granularity_notice}
							</span>
						{:else if analysisState.response.meta.granularity_scope === 'all_eras'}
							<span
								class="rounded-full bg-emerald-500/15 px-2.5 py-0.5 text-[11px] font-medium text-emerald-300"
							>
								All Eras (1877–2026 Scorecards + Ball-by-Ball)
							</span>
						{/if}
					</div>

					<button
						type="button"
						onclick={() => (analysisState.showSql = !analysisState.showSql)}
						class="inline-flex items-center gap-1 rounded-md border border-slate-800 px-2 py-0.5 text-[11px] text-slate-400 hover:border-slate-600 hover:text-slate-100"
					>
						<Code2 class="h-3 w-3" /> {analysisState.showSql ? 'Hide SQL' : 'Inspect SQL'}
					</button>
				</div>
			{/if}

			{#if analysisState.showSql && analysisState.response?.meta.sql_debug}
				<pre
					class="max-h-40 overflow-auto border-b border-slate-800 bg-slate-950 px-4 py-2 font-mono text-[11px] text-emerald-300/90"
				>{analysisState.response.meta.sql_debug}</pre>
			{/if}

			<DataShelf
				section="builder"
				domain={analysisState.filters.domain}
				catalog={analysisState.catalog}
				groupBy={analysisState.groupBy}
				selectedMetrics={analysisState.selectedMetrics}
				qualifiedMetrics={analysisState.qualifiedMetrics}
				columns={analysisState.response?.columns ?? []}
				shelf={analysisState.shelf}
				onGroupByChange={(gb) => {
					analysisState.groupBy = gb;
					execute();
				}}
				onMetricsChange={(m) => {
					const sliced = trySliceColumnsClientSide(m, analysisState.qualifiedMetrics);
					analysisState.selectedMetrics = m;
					if (!sliced) execute();
				}}
				onQualifiedChange={(qm) => {
					const sliced = trySliceColumnsClientSide(analysisState.selectedMetrics, qm);
					analysisState.qualifiedMetrics = qm;
					if (!sliced) execute();
				}}
			/>
		</main>
	</div>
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

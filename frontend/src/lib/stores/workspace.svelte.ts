import type { FilterFormState } from '$lib/components/FilterSidebar.svelte';
import type {
	CoverageResponse,
	DimensionsCatalog,
	Domain,
	DrilldownResponse,
	GlossaryMetric,
	PlayerDirectoryResponse,
	PlayerFilterState,
	PlayerProfileResponse,
	PlayerSplitsResponse,
	QualifiedMetricSpec,
	QualifierRule,
	QueryRequest,
	QueryResponse,
	ShelfConfig,
	SortSpec
} from '$lib/types/query';

export type PlayerSplitTab =
	| 'year'
	| 'country'
	| 'opposition'
	| 'home_away'
	| 'position_role'
	| 'phase_pp'
	| 'appearances';

export interface PlayerSavedView {
	filters: PlayerFilterState;
	discipline: 'batting' | 'bowling';
	activeTab: PlayerSplitTab;
	chartMetric: string;
	profile: PlayerProfileResponse | null;
	splits: PlayerSplitsResponse | null;
	appearances: DrilldownResponse | null;
}

const SESSION_STORAGE_KEY = 'cricwar_workspace_v1';

export function mkQualifier(
	metric: string,
	operator: QualifierRule['operator'],
	value: string,
	phase = '',
	source_domain: QualifierRule['source_domain'] = ''
): QualifierRule {
	return {
		id: `${metric}-${Math.random().toString(36).slice(2, 7)}`,
		enabled: true,
		metric,
		operator,
		value,
		valueMax: '',
		phase,
		source_domain
	};
}

export function makeDefaultFilterState(): FilterFormState {
	return {
		domain: 'batting',
		viewMode: 'aggregate',
		formats: ['TEST'],
		gender: 'male',
		players: [],
		teams: [],
		oppositions: [],
		venues: [],
		series: [],
		competitions: [],
		hostCountries: [],
		continents: [],
		homeAwayNeutral: [],
		teamResults: [],
		inningsNumbers: [],
		tossDecision: '',
		wonToss: '',
		isCaptain: '',
		isKeeper: '',
		isDebut: '',
		yearMin: '',
		yearMax: '',
		dateStart: '',
		dateEnd: '',
		granularity: '',
		batPosMin: '1',
		batPosMax: '7',
		bowlingRoles: [],
		powerplayFilters: [],
		phases: [],
		bowlerCategory: '',
		bowlerArm: '',
		bowlingStyles: [],
		batterHand: '',
		overMin: '',
		overMax: '',
		qualifiers: [mkQualifier('innings', 'gte', '30')]
	};
}

export function makeDefaultShelfConfig(): ShelfConfig {
	return {
		chartMode: 'table',
		x: 'player_name',
		y: 'pos_avg_index',
		labelField: '',
		color: '',
		size: 'runs',
		strokeWidth: '',
		facet: '',
		radarAxes: ['pos_avg_index', 'pos_sr_index', 'pos_rpi_index', 'cricwar'],
		radarScaleMode: 'index_100',
		heatmapEnabled: true,
		showLabels: false,
		axisPlacement: 'edges',
		xCross: null,
		yCross: null
	};
}

export const analysisState = $state<{
	filters: FilterFormState;
	prevDomain: Domain;
	groupBy: string[];
	selectedMetrics: string[];
	qualifiedMetrics: QualifiedMetricSpec[];
	sort: SortSpec[];
	limit: number;
	shelf: ShelfConfig;
	showFilters: boolean;
	showSql: boolean;
	coverage: CoverageResponse | null;
	catalog: DimensionsCatalog | null;
	response: QueryResponse | null;
	lastQueryRequest: QueryRequest | null;
	queryCache: Map<string, QueryResponse>;
}>({
	filters: makeDefaultFilterState(),
	prevDomain: 'batting',
	groupBy: ['player'],
	selectedMetrics: [
		'matches',
		'innings',
		'runs',
		'batting_average',
		'pos_avg_index',
		'pos_adj_avg',
		'pos_rpi_index',
		'pos_adj_rpi',
		'cricwar'
	],
	qualifiedMetrics: [],
	sort: [{ field: 'pos_avg_index', direction: 'desc' }],
	limit: 1000,
	shelf: makeDefaultShelfConfig(),
	showFilters: true,
	showSql: false,
	coverage: null,
	catalog: null,
	response: null,
	lastQueryRequest: null,
	queryCache: new Map<string, QueryResponse>()
});

export const playersDirState = $state<{
	search: string;
	format: string;
	sortBy: 'matches' | 'runs' | 'wickets' | 'name';
	offset: number;
	data: PlayerDirectoryResponse | null;
}>({
	search: '',
	format: 'ALL',
	sortBy: 'matches',
	offset: 0,
	data: null
});

export const metricsGlossaryState = $state<{
	search: string;
	activeCategory: string;
	items: GlossaryMetric[];
}>({
	search: '',
	activeCategory: 'All',
	items: []
});

const PLAYER_VIEW_CACHE_MAX = 15;
export const playerViewStateMap = new Map<string, PlayerSavedView>();

export function getSavedPlayerView(playerId: string): PlayerSavedView | undefined {
	const existing = playerViewStateMap.get(playerId);
	if (existing) {
		playerViewStateMap.delete(playerId);
		playerViewStateMap.set(playerId, existing);
	}
	return existing;
}

export function setSavedPlayerView(playerId: string, view: PlayerSavedView): void {
	if (!playerId) return;
	if (playerViewStateMap.has(playerId)) {
		playerViewStateMap.delete(playerId);
	} else if (playerViewStateMap.size >= PLAYER_VIEW_CACHE_MAX) {
		const oldest = playerViewStateMap.keys().next().value;
		if (oldest !== undefined) playerViewStateMap.delete(oldest);
	}
	playerViewStateMap.set(playerId, view);
}

let hydrated = false;

export function hydrateWorkspaceSettings(): void {
	if (hydrated || typeof window === 'undefined') return;
	hydrated = true;
	try {
		const raw = window.sessionStorage.getItem(SESSION_STORAGE_KEY);
		if (!raw) return;
		const parsed = JSON.parse(raw) as Record<string, unknown>;
		const a = parsed.analysis as Record<string, unknown> | undefined;
		if (a) {
			if (a.filters && typeof a.filters === 'object') {
				analysisState.filters = {
					...makeDefaultFilterState(),
					...(a.filters as Partial<FilterFormState>)
				};
				analysisState.prevDomain = analysisState.filters.domain;
			}
			if (Array.isArray(a.groupBy) && a.groupBy.length > 0) {
				analysisState.groupBy = a.groupBy as string[];
			}
			if (Array.isArray(a.selectedMetrics)) {
				analysisState.selectedMetrics = a.selectedMetrics as string[];
			}
			if (Array.isArray(a.qualifiedMetrics)) {
				analysisState.qualifiedMetrics = a.qualifiedMetrics as QualifiedMetricSpec[];
			}
			if (Array.isArray(a.sort) && a.sort.length > 0) {
				analysisState.sort = a.sort as SortSpec[];
			}
			if (typeof a.limit === 'number' && Number.isFinite(a.limit)) {
				analysisState.limit = a.limit;
			}
			if (a.shelf && typeof a.shelf === 'object') {
				analysisState.shelf = {
					...makeDefaultShelfConfig(),
					...(a.shelf as Partial<ShelfConfig>)
				};
			}
			if (typeof a.showFilters === 'boolean') {
				analysisState.showFilters = a.showFilters;
			}
			if (typeof a.showSql === 'boolean') {
				analysisState.showSql = a.showSql;
			}
		}

		const p = parsed.playersDir as Record<string, unknown> | undefined;
		if (p) {
			if (typeof p.search === 'string') playersDirState.search = p.search;
			if (typeof p.format === 'string') playersDirState.format = p.format;
			if (
				p.sortBy === 'matches' ||
				p.sortBy === 'runs' ||
				p.sortBy === 'wickets' ||
				p.sortBy === 'name'
			) {
				playersDirState.sortBy = p.sortBy;
			}
			if (typeof p.offset === 'number' && Number.isFinite(p.offset)) {
				playersDirState.offset = p.offset;
			}
		}

		const m = parsed.metricsGlossary as Record<string, unknown> | undefined;
		if (m) {
			if (typeof m.search === 'string') metricsGlossaryState.search = m.search;
			if (typeof m.activeCategory === 'string') {
				metricsGlossaryState.activeCategory = m.activeCategory;
			}
		}
	} catch {
		// ignore malformed sessionStorage data
	}
}

export function saveWorkspaceSettings(): void {
	if (typeof window === 'undefined') return;
	try {
		const payload = {
			analysis: {
				filters: analysisState.filters,
				groupBy: analysisState.groupBy,
				selectedMetrics: analysisState.selectedMetrics,
				qualifiedMetrics: analysisState.qualifiedMetrics,
				sort: analysisState.sort,
				limit: analysisState.limit,
				shelf: analysisState.shelf,
				showFilters: analysisState.showFilters,
				showSql: analysisState.showSql
			},
			playersDir: {
				search: playersDirState.search,
				format: playersDirState.format,
				sortBy: playersDirState.sortBy,
				offset: playersDirState.offset
			},
			metricsGlossary: {
				search: metricsGlossaryState.search,
				activeCategory: metricsGlossaryState.activeCategory
			}
		};
		window.sessionStorage.setItem(SESSION_STORAGE_KEY, JSON.stringify(payload));
	} catch {
		// ignore storage quota errors
	}
}

if (typeof window !== 'undefined') {
	hydrateWorkspaceSettings();
}

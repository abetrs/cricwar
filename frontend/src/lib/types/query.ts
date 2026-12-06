export type Domain = 'batting' | 'bowling' | 'all_round' | 'fielding' | 'team';
export type SourceDomain = 'batting' | 'bowling' | 'team_bat' | 'team_bowl';
export type ViewMode = 'aggregate' | 'innings_list' | 'match_list';
export type ChartMode = 'table' | 'bar' | 'line' | 'scatter' | 'radar';
export type AxisPlacement = 'edges' | 'origin' | 'top_right';
export type RadarScaleMode = 'index_100' | 'percentile';

export type FilterOperator =
	| 'eq'
	| 'neq'
	| 'in'
	| 'not_in'
	| 'between'
	| 'gt'
	| 'gte'
	| 'lt'
	| 'lte'
	| 'is_null'
	| 'not_null';

export interface FilterCondition {
	field: string;
	operator: FilterOperator;
	value?: unknown;
}

export interface FilterGroup {
	op: 'AND' | 'OR' | 'NOT';
	conditions: Array<FilterCondition | FilterGroup>;
}

export interface QualifiedMetricSpec {
	alias: string;
	metric: string;
	source_domain?: SourceDomain | null;
	phase?: string | null;
	bowler_category?: 'pace' | 'spin' | null;
	label?: string | null;
}

export interface HavingCondition {
	metric: string;
	operator: 'eq' | 'neq' | 'gt' | 'gte' | 'lt' | 'lte' | 'between';
	value: number | [number, number];
	phase?: string | null;
	source_domain?: SourceDomain | null;
	bowler_category?: 'pace' | 'spin' | null;
}

export interface QualifierRule {
	id: string;
	enabled: boolean;
	metric: string;
	operator: 'gte' | 'lte' | 'gt' | 'lt' | 'eq' | 'between';
	value: string;
	valueMax: string;
	phase: string;
	source_domain: '' | SourceDomain;
}

export interface SortSpec {
	field: string;
	direction: 'asc' | 'desc';
}

export interface QueryRequest {
	domain: Domain;
	view_mode: ViewMode;
	group_by: string[];
	metrics: string[];
	qualified_metrics?: QualifiedMetricSpec[];
	filters: FilterGroup | null;
	having: HavingCondition[];
	sort: SortSpec[];
	limit: number;
	offset: number;
	include_super_overs?: boolean;
	include_sql_debug?: boolean;
}

export interface ColumnMeta {
	key: string;
	label: string;
	type: 'id' | 'string' | 'number' | 'date' | 'boolean';
	role: 'dimension' | 'metric';
	format?: string | null;
	higher_is_better?: boolean | null;
	category?: string | null;
}

export interface QueryMeta {
	total_rows: number;
	returned_rows: number;
	execution_ms: number;
	granularity_scope: 'all_eras' | 'ball_by_ball_only';
	matches_included: number;
	scorecard_only_excluded: number;
	granularity_notice: string | null;
	sql_debug: string | null;
}

export interface QueryResponse {
	columns: ColumnMeta[];
	rows: Record<string, unknown>[];
	meta: QueryMeta;
}

export interface EntityItem {
	id: string;
	label: string;
	unique_name?: string | null;
	country?: string | null;
	city?: string | null;
	short_name?: string | null;
	batting_hand?: string | null;
	bowling_style?: string | null;
	bowling_category?: string | null;
	matches?: number;
	season?: string | null;
	format?: string | null;
	gender?: string | null;
}

export interface DimensionsCatalog {
	filters: Array<{
		key: string;
		label: string;
		category: string;
		value_type: string;
		description: string;
		allowed_values: string[];
		ball_by_ball_only_for_batting: boolean;
		ball_by_ball_only_for_bowling: boolean;
	}>;
	group_by: Array<{
		key: string;
		label: string;
		category: string;
		output_columns: string[];
		ball_by_ball_only_for_batting: boolean;
	}>;
	metrics: Record<
		Domain,
		Array<{
			key: string;
			label: string;
			domain: Domain;
			format: string;
			higher_is_better: boolean | null;
			granularity: 'scorecard' | 'ball_by_ball';
			category?: string;
			scorecard_only?: boolean;
		}>
	>;
	default_metrics: Record<Domain, string[]>;
}

export interface CoverageResponse {
	totals: {
		matches: number;
		deliveries: number;
		players: number;
		venues: number;
		min_year: number | null;
		max_year: number | null;
		ball_by_ball_matches: number;
		scorecard_only_matches: number;
	};
	by_format: Array<{
		format: string;
		gender: string;
		data_granularity: string;
		matches: number;
		min_year: number | null;
		max_year: number | null;
	}>;
	by_source: Array<{ source: string; matches: number }>;
}

export interface ShelfConfig {
	chartMode: ChartMode;
	x: string;
	y: string;
	labelField: string;
	color: string;
	size: string;
	strokeWidth: string;
	facet: string;
	radarAxes: string[];
	radarScaleMode: RadarScaleMode;
	heatmapEnabled: boolean;
	showLabels: boolean;
	axisPlacement: AxisPlacement;
	xCross: number | null;
	yCross: number | null;
}

export interface DrilldownRequest {
	query: QueryRequest;
	slice_filters: Record<string, unknown>;
	limit?: number;
	offset?: number;
}

export interface DrilldownItem {
	match_id: string;
	start_date: string | null;
	format: string;
	competition: string | null;
	venue_name: string | null;
	host_country: string | null;
	team_name: string | null;
	opposition_name: string | null;
	innings_number: number | null;
	player_id: string | null;
	player_name: string | null;
	stat_summary: string;
	runs: number | null;
	balls: number | null;
	wickets: number | null;
	is_dismissed: boolean | null;
	batting_position: number | null;
	bowling_role: string | null;
	result_text: string | null;
	data_granularity: string;
	cricinfo_match_id: number | null;
	external_match_url: string | null;
}

export interface DrilldownResponse {
	domain: Domain;
	granularity_scope: 'all_eras' | 'ball_by_ball_only';
	total_items: number;
	returned_items: number;
	execution_ms: number;
	items: DrilldownItem[];
}

export interface PlayerDirectoryItem {
	player_id: string;
	name: string;
	unique_name: string | null;
	full_name: string | null;
	country: string | null;
	batting_hand: string | null;
	bowling_style: string | null;
	bowling_category: string | null;
	cricsheet_id: string | null;
	cricinfo_id: number | null;
	matches: number;
	debut_year: number | null;
	last_year: number | null;
	formats: string[];
	runs: number;
	batting_average: number | null;
	wickets: number;
	bowling_average: number | null;
}

export interface PlayerDirectoryResponse {
	total: number;
	limit: number;
	offset: number;
	items: PlayerDirectoryItem[];
}

export interface PlayerBio {
	player_id: string;
	name: string;
	unique_name: string | null;
	full_name: string | null;
	country: string | null;
	batting_hand: string | null;
	bowling_style: string | null;
	bowling_category: string | null;
	bowling_arm: string | null;
	cricsheet_id: string | null;
	cricinfo_id: number | null;
	espn_player_url: string | null;
	total_matches: number;
	debut_year: number | null;
	last_year: number | null;
	teams: string[];
	formats: string[];
}

export interface PlayerProfileResponse {
	bio: PlayerBio;
	granularity_scope: 'all_eras' | 'ball_by_ball_only';
	granularity_notice: string | null;
	active_batting: Record<string, unknown> | null;
	active_bowling: Record<string, unknown> | null;
	format_batting: Record<string, unknown>[];
	format_bowling: Record<string, unknown>[];
	filter_options: {
		formats: string[];
		host_countries: string[];
		oppositions: Array<{ id: string; label: string }>;
	};
}

export interface PlayerSplitsResponse {
	player_id: string;
	discipline: 'batting' | 'bowling';
	granularity_scope: 'all_eras' | 'ball_by_ball_only';
	by_year: Record<string, unknown>[];
	by_country: Record<string, unknown>[];
	by_opposition: Record<string, unknown>[];
	by_home_away: Record<string, unknown>[];
	by_position_or_role: Record<string, unknown>[];
	by_phase_powerplay: Record<string, unknown>[];
}

export interface PlayerFilterState {
	format: string;
	year_min: string;
	year_max: string;
	opposition_id: string;
	host_country: string;
	home_away_neutral: string;
	powerplay_filter: string;
	over_min: string;
	over_max: string;
}

export interface GlossaryMetric {
	key: string;
	label: string;
	category: string;
	domain: string;
	granularity: string;
	higher_is_better: boolean | null;
	paired_key: string | null;
	plain_english: string;
	latex_formula: string;
	data_requirements: string;
	edge_cases: string;
}

import type {
	CoverageResponse,
	DimensionsCatalog,
	DrilldownRequest,
	DrilldownResponse,
	EntityItem,
	GlossaryMetric,
	PlayerDirectoryResponse,
	PlayerFilterState,
	PlayerProfileResponse,
	PlayerSplitsResponse,
	QueryRequest,
	QueryResponse
} from '$lib/types/query';

async function handleJson<T>(res: Response): Promise<T> {
	if (!res.ok) {
		let msg = `Request failed (${res.status})`;
		try {
			const err = await res.json();
			if (err?.detail) msg = typeof err.detail === 'string' ? err.detail : JSON.stringify(err.detail);
		} catch {
			// keep default message
		}
		throw new Error(msg);
	}
	return res.json() as Promise<T>;
}

export async function fetchCoverage(): Promise<CoverageResponse> {
	const res = await fetch('/api/v1/metadata/coverage');
	return handleJson<CoverageResponse>(res);
}

export async function fetchDimensions(): Promise<DimensionsCatalog> {
	const res = await fetch('/api/v1/metadata/dimensions');
	return handleJson<DimensionsCatalog>(res);
}

export async function fetchMetricsGlossary(): Promise<GlossaryMetric[]> {
	const res = await fetch('/api/v1/metadata/metrics-glossary');
	const data = await handleJson<{ items: GlossaryMetric[] }>(res);
	return data.items;
}

export async function searchEntities(
	type: 'player' | 'team' | 'venue' | 'series' | 'competition' | 'host_country' | 'season',
	q: string,
	limit = 20
): Promise<EntityItem[]> {
	const params = new URLSearchParams({ type, q, limit: String(limit) });
	const res = await fetch(`/api/v1/metadata/entities/search?${params.toString()}`);
	const data = await handleJson<{ items: EntityItem[] }>(res);
	return data.items;
}

export async function runAnalyticalQuery(
	payload: QueryRequest,
	signal?: AbortSignal
): Promise<QueryResponse> {
	const res = await fetch('/api/v1/query', {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify(payload),
		signal
	});
	return handleJson<QueryResponse>(res);
}

export async function runDrilldown(payload: DrilldownRequest): Promise<DrilldownResponse> {
	const res = await fetch('/api/v1/query/drilldown', {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify(payload)
	});
	return handleJson<DrilldownResponse>(res);
}

export async function fetchPlayersDirectory(params: {
	q?: string;
	format?: string;
	sort_by?: 'matches' | 'runs' | 'wickets' | 'name';
	limit?: number;
	offset?: number;
}): Promise<PlayerDirectoryResponse> {
	const sp = new URLSearchParams();
	if (params.q) sp.set('q', params.q);
	if (params.format && params.format !== 'ALL') sp.set('format', params.format);
	if (params.sort_by) sp.set('sort_by', params.sort_by);
	if (params.limit !== undefined) sp.set('limit', String(params.limit));
	if (params.offset !== undefined) sp.set('offset', String(params.offset));
	const res = await fetch(`/api/v1/players?${sp.toString()}`);
	return handleJson<PlayerDirectoryResponse>(res);
}

function buildPlayerFilterParams(filters: Partial<PlayerFilterState>): URLSearchParams {
	const sp = new URLSearchParams();
	if (filters.format && filters.format !== 'ALL') sp.set('format', filters.format);
	if (filters.year_min) sp.set('year_min', filters.year_min);
	if (filters.year_max) sp.set('year_max', filters.year_max);
	if (filters.opposition_id) sp.set('opposition_id', filters.opposition_id);
	if (filters.host_country) sp.set('host_country', filters.host_country);
	if (filters.home_away_neutral) sp.set('home_away_neutral', filters.home_away_neutral);
	if (filters.powerplay_filter) sp.set('powerplay_filter', filters.powerplay_filter);
	if (filters.over_min) sp.set('over_min', filters.over_min);
	if (filters.over_max) sp.set('over_max', filters.over_max);
	return sp;
}

export async function fetchPlayerProfile(
	playerId: string,
	filters: Partial<PlayerFilterState>
): Promise<PlayerProfileResponse> {
	const sp = buildPlayerFilterParams(filters);
	const res = await fetch(`/api/v1/players/${encodeURIComponent(playerId)}/profile?${sp.toString()}`);
	return handleJson<PlayerProfileResponse>(res);
}

export async function fetchPlayerSplits(
	playerId: string,
	discipline: 'batting' | 'bowling',
	filters: Partial<PlayerFilterState>
): Promise<PlayerSplitsResponse> {
	const sp = buildPlayerFilterParams(filters);
	sp.set('discipline', discipline);
	const res = await fetch(`/api/v1/players/${encodeURIComponent(playerId)}/splits?${sp.toString()}`);
	return handleJson<PlayerSplitsResponse>(res);
}

export async function fetchPlayerAppearances(
	playerId: string,
	discipline: 'batting' | 'bowling',
	filters: Partial<PlayerFilterState>,
	limit = 100,
	offset = 0
): Promise<DrilldownResponse> {
	const sp = buildPlayerFilterParams(filters);
	sp.set('discipline', discipline);
	sp.set('limit', String(limit));
	sp.set('offset', String(offset));
	const res = await fetch(
		`/api/v1/players/${encodeURIComponent(playerId)}/appearances?${sp.toString()}`
	);
	return handleJson<DrilldownResponse>(res);
}

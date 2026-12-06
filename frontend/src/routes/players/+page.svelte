<script lang="ts">
	import { onMount } from 'svelte';
	import { fetchPlayersDirectory } from '$lib/api/client';
	import { playersDirState, saveWorkspaceSettings } from '$lib/stores/workspace.svelte';
	import { ChevronLeft, ChevronRight, Search, Users } from 'lucide-svelte';

	const limit = 50;

	let loading = $state(false);
	let error = $state<string | null>(null);
	let debounce: ReturnType<typeof setTimeout> | null = null;

	async function load() {
		loading = true;
		error = null;
		saveWorkspaceSettings();
		try {
			playersDirState.data = await fetchPlayersDirectory({
				q: playersDirState.search.trim(),
				format: playersDirState.format,
				sort_by: playersDirState.sortBy,
				limit,
				offset: playersDirState.offset
			});
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
		} finally {
			loading = false;
		}
	}

	function onSearchInput() {
		playersDirState.offset = 0;
		saveWorkspaceSettings();
		if (debounce) clearTimeout(debounce);
		debounce = setTimeout(load, 200);
	}

	function setFormat(f: string) {
		playersDirState.format = f;
		playersDirState.offset = 0;
		load();
	}

	function setSort(s: 'matches' | 'runs' | 'wickets' | 'name') {
		playersDirState.sortBy = s;
		playersDirState.offset = 0;
		load();
	}

	onMount(() => {
		if (!playersDirState.data) {
			load();
		}
	});
</script>

<div class="mx-auto w-full max-w-7xl px-5 py-6">
	<div class="mb-5 flex flex-wrap items-end justify-between gap-4">
		<div>
			<div class="flex items-center gap-2">
				<Users class="h-5 w-5 text-emerald-400" />
				<h1 class="text-xl font-bold tracking-tight text-white">Player Directory</h1>
			</div>
			<p class="mt-1 text-xs text-slate-400">
				Canonical entity-resolved cricket registry spanning 1877–2026. Click any player for full
				career KPIs, positional era indices (PAI / BPI), splits, and match logs.
			</p>
		</div>

		{#if playersDirState.data}
			<div class="font-mono-num rounded-lg border border-slate-800 bg-slate-900 px-3 py-1.5 text-xs text-slate-300">
				<strong class="text-emerald-300">{playersDirState.data.total.toLocaleString()}</strong> players matched
			</div>
		{/if}
	</div>

	<!-- Controls Bar -->
	<div
		class="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/70 p-3"
	>
		<div class="relative min-w-[240px] flex-1">
			<Search
				class="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-slate-400"
			/>
			<input
				type="text"
				bind:value={playersDirState.search}
				oninput={onSearchInput}
				placeholder="Filter players by name (e.g. Tendulkar, Bradman, Kohli, Bumrah, Perry)..."
				class="w-full rounded-lg border border-slate-800 bg-slate-950 py-2 pr-3 pl-10 text-xs text-slate-100 placeholder-slate-500 focus:border-emerald-500 focus:outline-none"
			/>
		</div>

		<div class="flex flex-wrap items-center gap-1.5">
			{#each ['ALL', 'TEST', 'ODI', 'T20I', 'FRANCHISE_T20'] as fmt}
				<button
					type="button"
					onclick={() => setFormat(fmt)}
					class="rounded-md border px-2.5 py-1.5 text-[11px] font-medium transition {playersDirState.format === fmt
						? 'border-emerald-500 bg-emerald-500/20 text-emerald-200'
						: 'border-slate-800 bg-slate-950 text-slate-400 hover:border-slate-700'}"
				>
					{fmt.replace('_', ' ')}
				</button>
			{/each}
		</div>

		<div class="flex items-center gap-1.5 text-xs">
			<span class="text-slate-400">Sort:</span>
			<select
				value={playersDirState.sortBy}
				onchange={(e) => setSort(e.currentTarget.value as 'matches' | 'runs' | 'wickets' | 'name')}
				class="rounded-md border border-slate-800 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200"
			>
				<option value="matches">Most Matches</option>
				<option value="runs">Most Runs</option>
				<option value="wickets">Most Wickets</option>
				<option value="name">Name (A–Z)</option>
			</select>
		</div>
	</div>

	{#if error}
		<div class="mb-4 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
			{error}
		</div>
	{/if}

	<!-- Directory Table -->
	<div class="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/40">
		<div class="overflow-x-auto">
			<table class="w-full border-collapse text-left text-xs">
				<thead class="bg-slate-900 text-[11px] text-slate-400 uppercase">
					<tr>
						<th class="border-b border-slate-800 px-4 py-3">Player</th>
						<th class="border-b border-slate-800 px-3 py-3">Team / Country</th>
						<th class="border-b border-slate-800 px-3 py-3">Span</th>
						<th class="border-b border-slate-800 px-3 py-3">Style</th>
						<th class="border-b border-slate-800 px-3 py-3 text-right">Matches</th>
						<th class="border-b border-slate-800 px-3 py-3 text-right">Runs</th>
						<th class="border-b border-slate-800 px-3 py-3 text-right">Bat Avg</th>
						<th class="border-b border-slate-800 px-3 py-3 text-right">Wickets</th>
						<th class="border-b border-slate-800 px-3 py-3 text-right">Bowl Avg</th>
						<th class="border-b border-slate-800 px-3 py-3">Formats</th>
					</tr>
				</thead>
				<tbody class="divide-y divide-slate-800/60">
					{#if loading && !playersDirState.data}
						<tr>
							<td colspan="10" class="px-4 py-10 text-center text-slate-400">
								Loading player directory...
							</td>
						</tr>
					{:else if playersDirState.data && playersDirState.data.items.length === 0}
						<tr>
							<td colspan="10" class="px-4 py-10 text-center text-slate-500">
								No players found matching "{playersDirState.search}".
							</td>
						</tr>
					{:else if playersDirState.data}
						{#each playersDirState.data.items as p}
							<tr class="transition hover:bg-slate-800/40">
								<td class="px-4 py-2.5">
									<a
										href="/players/{encodeURIComponent(p.player_id)}"
										class="font-semibold text-emerald-300 hover:text-emerald-200 hover:underline"
									>
										{p.name}
									</a>
									{#if p.full_name && p.full_name !== p.name}
										<div class="text-[10px] text-slate-500">{p.full_name}</div>
									{/if}
								</td>
								<td class="px-3 py-2.5 text-slate-300">{p.country ?? '—'}</td>
								<td class="font-mono-num px-3 py-2.5 text-slate-400">
									{#if p.debut_year && p.last_year}
										{p.debut_year}–{p.last_year}
									{:else}
										—
									{/if}
								</td>
								<td class="px-3 py-2.5 text-[11px] text-slate-400">
									{[p.batting_hand, p.bowling_style].filter(Boolean).join(' · ') || '—'}
								</td>
								<td class="font-mono-num px-3 py-2.5 text-right font-medium text-slate-100">
									{p.matches.toLocaleString()}
								</td>
								<td class="font-mono-num px-3 py-2.5 text-right text-slate-200">
									{p.runs.toLocaleString()}
								</td>
								<td class="font-mono-num px-3 py-2.5 text-right text-slate-300">
									{p.batting_average !== null ? p.batting_average.toFixed(2) : '—'}
								</td>
								<td class="font-mono-num px-3 py-2.5 text-right text-slate-200">
									{p.wickets.toLocaleString()}
								</td>
								<td class="font-mono-num px-3 py-2.5 text-right text-slate-300">
									{p.bowling_average !== null ? p.bowling_average.toFixed(2) : '—'}
								</td>
								<td class="px-3 py-2.5">
									<div class="flex flex-wrap gap-1">
										{#each p.formats.slice(0, 4) as fmt}
											<span class="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
												{fmt.replace('FRANCHISE_', '')}
											</span>
										{/each}
									</div>
								</td>
							</tr>
						{/each}
					{/if}
				</tbody>
			</table>
		</div>

		<!-- Pagination -->
		{#if playersDirState.data && playersDirState.data.total > limit}
			<div class="flex items-center justify-between border-t border-slate-800 bg-slate-900/60 px-4 py-2.5 text-xs">
				<span class="text-slate-400">
					Showing {playersDirState.offset + 1}–{Math.min(playersDirState.offset + limit, playersDirState.data.total)} of {playersDirState.data.total.toLocaleString()}
				</span>
				<div class="flex items-center gap-2">
					<button
						type="button"
						disabled={playersDirState.offset === 0}
						onclick={() => {
							playersDirState.offset = Math.max(0, playersDirState.offset - limit);
							load();
						}}
						class="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-200 hover:border-emerald-500 disabled:opacity-40"
					>
						<ChevronLeft class="h-3.5 w-3.5" /> Prev
					</button>
					<button
						type="button"
						disabled={playersDirState.offset + limit >= playersDirState.data.total}
						onclick={() => {
							playersDirState.offset += limit;
							load();
						}}
						class="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-200 hover:border-emerald-500 disabled:opacity-40"
					>
						Next <ChevronRight class="h-3.5 w-3.5" />
					</button>
				</div>
			</div>
		{/if}
	</div>
</div>

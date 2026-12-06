<script lang="ts">
	import { goto } from '$app/navigation';
	import { searchEntities } from '$lib/api/client';
	import type { EntityItem } from '$lib/types/query';
	import { Search, User } from 'lucide-svelte';

	let query = $state('');
	let results = $state<EntityItem[]>([]);
	let open = $state(false);
	let loading = $state(false);
	let activeIndex = $state(-1);
	let debounceTimer: ReturnType<typeof setTimeout> | null = null;

	function onInput() {
		const q = query.trim();
		if (debounceTimer) clearTimeout(debounceTimer);
		if (q.length < 2) {
			results = [];
			open = false;
			return;
		}
		debounceTimer = setTimeout(async () => {
			loading = true;
			try {
				results = await searchEntities('player', q, 10);
				open = true;
				activeIndex = results.length > 0 ? 0 : -1;
			} catch {
				results = [];
			} finally {
				loading = false;
			}
		}, 160);
	}

	function selectPlayer(item: EntityItem) {
		open = false;
		query = '';
		results = [];
		goto(`/players/${encodeURIComponent(item.id)}`);
	}

	function onKeydown(e: KeyboardEvent) {
		if (!open || results.length === 0) return;
		if (e.key === 'ArrowDown') {
			e.preventDefault();
			activeIndex = (activeIndex + 1) % results.length;
		} else if (e.key === 'ArrowUp') {
			e.preventDefault();
			activeIndex = (activeIndex - 1 + results.length) % results.length;
		} else if (e.key === 'Enter' && activeIndex >= 0) {
			e.preventDefault();
			selectPlayer(results[activeIndex]);
		} else if (e.key === 'Escape') {
			open = false;
		}
	}
</script>

<div class="relative w-full max-w-xs sm:w-72">
	<div class="relative">
		<Search
			class="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-slate-400"
		/>
		<input
			type="text"
			bind:value={query}
			oninput={onInput}
			onkeydown={onKeydown}
			onfocus={() => {
				if (results.length > 0) open = true;
			}}
			onblur={() => setTimeout(() => (open = false), 180)}
			placeholder="Jump to player (1877–2026)..."
			aria-label="Global Player Search"
			class="w-full rounded-lg border border-slate-800 bg-slate-900 py-1.5 pr-3 pl-8 text-xs text-slate-100 placeholder-slate-500 transition focus:border-emerald-500/70 focus:ring-1 focus:ring-emerald-500/30 focus:outline-none"
		/>
	</div>

	{#if open}
		<div
			class="absolute right-0 left-0 z-50 mt-1.5 max-h-80 overflow-y-auto rounded-lg border border-slate-700/80 bg-slate-900 shadow-2xl shadow-black/60"
		>
			{#if loading}
				<div class="px-3 py-2.5 text-xs text-slate-400">Searching 19,300+ players...</div>
			{:else if results.length === 0}
				<div class="px-3 py-2.5 text-xs text-slate-500">No players found for "{query}".</div>
			{:else}
				<ul class="divide-y divide-slate-800/80">
					{#each results as item, i}
						<li>
							<button
								type="button"
								onmousedown={() => selectPlayer(item)}
								class="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-xs transition {i ===
								activeIndex
									? 'bg-emerald-500/15 text-white'
									: 'text-slate-200 hover:bg-slate-800/80'}"
							>
								<div class="flex min-w-0 items-center gap-2">
									<User class="h-3.5 w-3.5 shrink-0 text-emerald-400" />
									<div class="min-w-0">
										<div class="truncate font-semibold text-slate-100">{item.label}</div>
										<div class="truncate text-[10px] text-slate-400">
											{item.country ?? 'International'}
											{#if item.batting_hand} · {item.batting_hand}{/if}
											{#if item.bowling_style} · {item.bowling_style}{/if}
										</div>
									</div>
								</div>
								{#if item.matches !== undefined && item.matches > 0}
									<span class="font-mono-num shrink-0 rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
										{item.matches}m
									</span>
								{/if}
							</button>
						</li>
					{/each}
				</ul>
			{/if}
		</div>
	{/if}
</div>

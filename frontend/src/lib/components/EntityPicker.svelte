<script lang="ts">
	import { searchEntities } from '$lib/api/client';
	import type { EntityItem } from '$lib/types/query';
	import { Search, X } from 'lucide-svelte';

	interface Props {
		label: string;
		entityType: 'player' | 'team' | 'venue' | 'series' | 'competition' | 'host_country' | 'season';
		selected: EntityItem[];
		placeholder?: string;
		onchange: (items: EntityItem[]) => void;
	}

	let { label, entityType, selected, placeholder = 'Search...', onchange }: Props = $props();

	let queryText = $state('');
	let results = $state<EntityItem[]>([]);
	let open = $state(false);
	let loading = $state(false);
	let timer: ReturnType<typeof setTimeout> | null = null;

	async function doSearch(q: string) {
		loading = true;
		try {
			results = await searchEntities(entityType, q, 18);
		} catch {
			results = [];
		} finally {
			loading = false;
		}
	}

	function handleInput() {
		open = true;
		if (timer) clearTimeout(timer);
		timer = setTimeout(() => {
			doSearch(queryText);
		}, 160);
	}

	function handleFocus() {
		open = true;
		if (results.length === 0) {
			doSearch(queryText);
		}
	}

	function addEntity(item: EntityItem) {
		if (!selected.some((s) => s.id === item.id)) {
			onchange([...selected, item]);
		}
		queryText = '';
		open = false;
	}

	function removeEntity(id: string) {
		onchange(selected.filter((s) => s.id !== id));
	}
</script>

<div class="relative space-y-1.5">
	<span class="block text-[11px] font-medium tracking-wide text-slate-400 uppercase">{label}</span>

	{#if selected.length > 0}
		<div class="flex flex-wrap gap-1">
			{#each selected as item (item.id)}
				<span
					class="inline-flex items-center gap-1 rounded-md border border-emerald-500/30 bg-emerald-500/15 px-2 py-0.5 text-xs text-emerald-200"
				>
					<span class="max-w-[140px] truncate">{item.label}</span>
					<button
						type="button"
						onclick={() => removeEntity(item.id)}
						class="text-emerald-300/70 hover:text-white"
						aria-label={`Remove ${item.label}`}
					>
						<X class="h-3 w-3" />
					</button>
				</span>
			{/each}
		</div>
	{/if}

	<div class="relative">
		<Search class="pointer-events-none absolute top-2 left-2.5 h-3.5 w-3.5 text-slate-500" />
		<input
			type="text"
			bind:value={queryText}
			oninput={handleInput}
			onfocus={handleFocus}
			onblur={() => setTimeout(() => (open = false), 180)}
			{placeholder}
			class="w-full rounded-md border border-slate-800 bg-slate-900 py-1.5 pr-3 pl-8 text-xs text-slate-100 placeholder-slate-500 focus:border-emerald-500 focus:outline-none"
		/>
	</div>

	{#if open}
		<div
			class="absolute z-40 mt-1 max-h-52 w-full overflow-y-auto rounded-lg border border-slate-700 bg-slate-900 shadow-2xl"
		>
			{#if loading}
				<div class="px-3 py-2 text-xs text-slate-400">Searching...</div>
			{:else if results.length === 0}
				<div class="px-3 py-2 text-xs text-slate-500">No matches</div>
			{:else}
				{#each results as item (item.id)}
					<button
						type="button"
						onmousedown={() => addEntity(item)}
						class="flex w-full items-center justify-between px-3 py-1.5 text-left text-xs hover:bg-slate-800"
					>
						<span class="truncate font-medium text-slate-100">{item.label}</span>
						{#if item.country || item.bowling_style || item.season || item.format}
							<span class="ml-2 shrink-0 text-[10px] text-slate-400">
								{[
									entityType === 'competition' && item.matches ? `${item.matches}m` : null,
									item.country,
									item.bowling_style && item.bowling_style !== 'UNK' ? item.bowling_style : null,
									item.season,
									entityType === 'competition' ? item.format : null
								]
									.filter(Boolean)
									.join(' · ')}
							</span>
						{/if}
					</button>
				{/each}
			{/if}
		</div>
	{/if}
</div>

<script lang="ts">
	import { onMount } from 'svelte';
	import katex from 'katex';
	import { fetchMetricsGlossary } from '$lib/api/client';
	import { metricsGlossaryState, saveWorkspaceSettings } from '$lib/stores/workspace.svelte';
	import { AlertCircle, ArrowUpRight, BookOpen, Database, Search } from 'lucide-svelte';

	const CATEGORIES = [
		'All',
		'Traditional Stats',
		'Positional Stats',
		'True (Delivery-Level) Stats',
		'Phase & Ball-Age Splits',
		'All-Round / WAR Composites'
	];

	let loading = $state(metricsGlossaryState.items.length === 0);
	let error = $state<string | null>(null);

	function renderFormula(latex: string): string {
		try {
			return katex.renderToString(latex, {
				displayMode: true,
				throwOnError: false,
				strict: false
			});
		} catch {
			return latex;
		}
	}

	let filtered = $derived.by(() => {
		const q = metricsGlossaryState.search.trim().toLowerCase();
		return metricsGlossaryState.items.filter((it) => {
			if (
				metricsGlossaryState.activeCategory !== 'All' &&
				it.category !== metricsGlossaryState.activeCategory
			)
				return false;
			if (!q) return true;
			return (
				it.label.toLowerCase().includes(q) ||
				it.key.toLowerCase().includes(q) ||
				it.plain_english.toLowerCase().includes(q) ||
				it.category.toLowerCase().includes(q)
			);
		});
	});

	function badgeClass(cat: string): string {
		if (cat.includes('True')) return 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200';
		if (cat.includes('Positional')) return 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200';
		if (cat.includes('Phase')) return 'border-amber-500/40 bg-amber-500/15 text-amber-200';
		if (cat.includes('All-Round')) return 'border-violet-500/40 bg-violet-500/15 text-violet-200';
		return 'border-slate-700 bg-slate-800/80 text-slate-300';
	}

	onMount(async () => {
		if (metricsGlossaryState.items.length > 0) {
			loading = false;
			return;
		}
		try {
			metricsGlossaryState.items = await fetchMetricsGlossary();
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
		} finally {
			loading = false;
		}
	});
</script>

<div class="mx-auto w-full max-w-6xl space-y-6 px-5 py-6">
	<div class="flex flex-wrap items-end justify-between gap-4">
		<div>
			<div class="flex items-center gap-2.5">
				<BookOpen class="h-5 w-5 text-sky-400" />
				<h1 class="font-display text-2xl font-extrabold tracking-tight text-white">
					Metrics &amp; Formulas Reference
				</h1>
			</div>
			<p class="mt-1 max-w-3xl text-xs leading-relaxed text-slate-400">
				Exact definitions, pitch &amp; era normalization formulas, and data requirements for every
				Traditional, Positional (1877–2026), True (Delivery-Level), Phase, and All-Round metric in
				CricWAR. Every Index uses <strong class="text-emerald-300">100 = context baseline</strong>
				with higher values always indicating stronger performance.
			</p>
		</div>

		<div class="font-mono-num rounded-lg border border-slate-800 bg-slate-900 px-3 py-1.5 text-xs text-slate-300">
			<strong class="text-sky-300">{filtered.length}</strong> / {metricsGlossaryState.items.length} entries
		</div>
	</div>

	<!-- Search & Category Filter Bar -->
	<div class="cw-surface space-y-3 rounded-2xl p-4">
		<div class="relative">
			<Search
				class="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-slate-400"
			/>
			<input
				type="text"
				bind:value={metricsGlossaryState.search}
				oninput={() => saveWorkspaceSettings()}
				placeholder="Search any metric name, symbol, or concept (e.g. True Average, Positional Economy, Ball Age, CricWAR)..."
				class="w-full rounded-xl border border-slate-800 bg-slate-950 py-2 pr-4 pl-10 text-xs text-slate-100 placeholder-slate-500 focus:border-sky-500 focus:outline-none"
			/>
		</div>

		<div class="flex flex-wrap gap-1.5">
			{#each CATEGORIES as cat}
				<button
					type="button"
					onclick={() => {
						metricsGlossaryState.activeCategory = cat;
						saveWorkspaceSettings();
					}}
					class="rounded-lg border px-3 py-1 text-xs font-medium transition {metricsGlossaryState.activeCategory === cat
						? 'border-sky-500 bg-sky-500/20 text-sky-200'
						: 'border-slate-800 bg-slate-950 text-slate-400 hover:border-slate-700 hover:text-slate-200'}"
				>
					{cat}
				</button>
			{/each}
		</div>
	</div>

	{#if error}
		<div class="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-sm text-rose-200">
			{error}
		</div>
	{:else if loading}
		<div class="flex h-48 items-center justify-center text-sm text-slate-400">
			Loading metrics glossary...
		</div>
	{:else if filtered.length === 0}
		<div class="flex h-40 items-center justify-center text-sm text-slate-500">
			No metrics match "{metricsGlossaryState.search}".
		</div>
	{:else}
		<div class="grid gap-4">
			{#each filtered as m (m.key)}
				<article id={m.key} class="cw-surface scroll-mt-20 rounded-2xl p-5">
					<div class="flex flex-wrap items-start justify-between gap-3">
						<div>
							<div class="flex flex-wrap items-center gap-2">
								<h2 class="font-display text-base font-bold text-white">{m.label}</h2>
								<span class="rounded-full border px-2.5 py-0.5 text-[10px] font-semibold {badgeClass(m.category)}">
									{m.category}
								</span>
								<span class="rounded-full bg-slate-800 px-2 py-0.5 text-[10px] font-medium uppercase text-slate-300">
									{m.domain.replace('_', '-')}
								</span>
								{#if m.higher_is_better !== null}
									<span
										class="rounded-full px-2 py-0.5 text-[10px] font-medium {m.higher_is_better
											? 'bg-emerald-500/15 text-emerald-300'
											: 'bg-sky-500/15 text-sky-300'}"
									>
										{m.higher_is_better ? 'Higher is better' : 'Lower is better'}
									</span>
								{/if}
							</div>
							<div class="font-mono mt-1 text-[11px] text-slate-500">Key: {m.key}</div>
						</div>

						{#if m.paired_key}
							<a
								href="#{m.paired_key}"
								class="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-emerald-300 transition hover:border-emerald-500/60"
							>
								<span>Paired with {m.paired_key}</span>
								<ArrowUpRight class="h-3 w-3" />
							</a>
						{/if}
					</div>

					<p class="mt-3 text-xs leading-relaxed text-slate-200">{m.plain_english}</p>

					<!-- Exact KaTeX Formula -->
					<div class="mt-3 text-slate-100">
						{@html renderFormula(m.latex_formula)}
					</div>

					<div class="mt-3 grid gap-2 border-t border-slate-800/70 pt-3 text-[11px] text-slate-400 sm:grid-cols-2">
						<div class="flex items-start gap-2">
							<Database class="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" />
							<div>
								<strong class="text-slate-300">Data Requirements ({m.granularity}):</strong>
								{m.data_requirements}
							</div>
						</div>
						<div class="flex items-start gap-2">
							<AlertCircle class="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-400" />
							<div>
								<strong class="text-slate-300">Edge Cases:</strong>
								{m.edge_cases}
							</div>
						</div>
					</div>
				</article>
			{/each}
		</div>
	{/if}
</div>

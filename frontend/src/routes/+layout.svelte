<script lang="ts">
	import '../app.css';
	import { page } from '$app/stores';
	import GlobalPlayerSearch from '$lib/components/GlobalPlayerSearch.svelte';
	import { BarChart3, BookOpen, Users } from 'lucide-svelte';
	import type { Snippet } from 'svelte';

	interface Props {
		children: Snippet;
	}

	let { children }: Props = $props();

	let pathname = $derived($page.url.pathname);
</script>

<div class="flex min-h-screen flex-col bg-[#060911] text-slate-100">
	<!-- Global Persistent Top Navigation Bar -->
	<header
		class="sticky top-0 z-40 flex flex-wrap items-center justify-between gap-3 border-b border-slate-800/80 bg-[#060911]/95 px-5 py-2.5 backdrop-blur-md"
	>
		<div class="flex items-center gap-6">
			<a href="/" class="group flex items-center gap-2.5 transition">
				<div
					class="font-display flex h-8 w-8 items-center justify-center rounded-lg bg-gradient-to-br from-emerald-400 via-teal-400 to-cyan-500 text-sm font-extrabold text-slate-950 shadow-lg shadow-emerald-500/20 ring-1 ring-white/20 transition group-hover:scale-105"
				>
					CW
				</div>
				<div class="flex items-center gap-2">
					<span class="font-display text-sm font-bold tracking-tight text-white">CricWAR</span>
					<span
						class="font-mono-num rounded-md bg-emerald-500/12 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-300 ring-1 ring-emerald-500/25"
						>1877–2026</span
					>
				</div>
			</a>

			<nav class="flex items-center gap-1 rounded-xl border border-slate-800/70 bg-slate-900/50 p-1">
				<a
					href="/"
					class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1 text-xs font-medium transition {pathname ===
					'/'
						? 'bg-emerald-500/15 text-emerald-300 ring-1 ring-emerald-500/35'
						: 'text-slate-400 hover:bg-slate-800/60 hover:text-slate-100'}"
				>
					<BarChart3 class="h-3.5 w-3.5" />
					Analysis
				</a>
				<a
					href="/players"
					class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1 text-xs font-medium transition {pathname.startsWith(
						'/players'
					)
						? 'bg-emerald-500/15 text-emerald-300 ring-1 ring-emerald-500/35'
						: 'text-slate-400 hover:bg-slate-800/60 hover:text-slate-100'}"
				>
					<Users class="h-3.5 w-3.5" />
					Players
				</a>
				<a
					href="/metrics"
					class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1 text-xs font-medium transition {pathname.startsWith(
						'/metrics'
					)
						? 'bg-sky-500/15 text-sky-300 ring-1 ring-sky-500/35'
						: 'text-slate-400 hover:bg-slate-800/60 hover:text-slate-100'}"
				>
					<BookOpen class="h-3.5 w-3.5" />
					Metrics &amp; Formulas
				</a>
			</nav>
		</div>

		<GlobalPlayerSearch />
	</header>

	<div class="flex min-h-0 flex-1 flex-col">
		{@render children()}
	</div>
</div>

<script lang="ts">
	import type { DrilldownResponse } from '$lib/types/query';
	import { ExternalLink, Layers, Loader2, X } from 'lucide-svelte';

	interface Props {
		open: boolean;
		title: string;
		subtitle?: string;
		loading: boolean;
		error: string | null;
		data: DrilldownResponse | null;
		onClose: () => void;
	}

	let { open, title, subtitle = '', loading, error, data, onClose }: Props = $props();

	function handleKeydown(e: KeyboardEvent) {
		if (open && e.key === 'Escape') onClose();
	}

	function roleLabel(role: string | null): string {
		if (!role) return '';
		return role.replace(/^(test_|wb_)/, '').replaceAll('_', ' ');
	}
</script>

<svelte:window onkeydown={handleKeydown} />

{#if open}
	<div class="fixed inset-0 z-50 flex justify-end">
		<!-- Backdrop -->
		<button
			type="button"
			aria-label="Close drill-down drawer"
			onclick={onClose}
			class="fixed inset-0 bg-black/65 backdrop-blur-[2px]"
		></button>

		<!-- Slide-over Panel -->
		<div
			role="dialog"
			aria-modal="true"
			aria-label={title}
			class="relative z-10 flex h-full w-full max-w-3xl flex-col border-l border-slate-800 bg-slate-950 shadow-2xl"
		>
			<!-- Header -->
			<div class="flex items-start justify-between gap-3 border-b border-slate-800 bg-slate-900/80 px-5 py-4">
				<div class="min-w-0">
					<div class="flex items-center gap-2">
						<Layers class="h-4 w-4 text-emerald-400" />
						<h2 class="truncate text-sm font-bold text-white">{title}</h2>
					</div>
					{#if subtitle}
						<p class="mt-0.5 text-xs text-slate-400">{subtitle}</p>
					{/if}
					{#if data}
						<div class="mt-2 flex flex-wrap items-center gap-2 text-[11px]">
							<span class="rounded-full bg-emerald-500/15 px-2.5 py-0.5 font-medium text-emerald-300">
								{data.total_items.toLocaleString()} contributing {data.total_items === 1 ? 'entry' : 'entries'}
							</span>
							<span
								class="rounded-full px-2.5 py-0.5 font-medium {data.granularity_scope === 'all_eras'
									? 'bg-sky-500/15 text-sky-300'
									: 'bg-amber-500/15 text-amber-200'}"
							>
								{data.granularity_scope === 'all_eras' ? 'All Eras' : 'Ball-by-Ball Slice'}
							</span>
							<span class="font-mono-num text-slate-500">{data.execution_ms}ms</span>
						</div>
					{/if}
				</div>

				<button
					type="button"
					onclick={onClose}
					class="rounded-lg border border-slate-700 bg-slate-900 p-1.5 text-slate-400 transition hover:border-slate-500 hover:text-white"
				>
					<X class="h-4 w-4" />
				</button>
			</div>

			<!-- Body -->
			<div class="flex-1 overflow-y-auto p-4">
				{#if loading}
					<div class="flex h-48 items-center justify-center gap-2 text-xs text-slate-400">
						<Loader2 class="h-4 w-4 animate-spin text-emerald-400" />
						Resolving contributing matches...
					</div>
				{:else if error}
					<div class="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
						{error}
					</div>
				{:else if data && data.items.length === 0}
					<div class="flex h-40 items-center justify-center text-xs text-slate-500">
						No matching innings found for this slice.
					</div>
				{:else if data}
					<div class="overflow-x-auto rounded-lg border border-slate-800/80">
						<table class="w-full border-collapse text-left text-xs">
							<thead class="sticky top-0 bg-slate-900 text-[10px] text-slate-400 uppercase">
								<tr>
									<th class="border-b border-slate-800 px-3 py-2">Date / Format</th>
									<th class="border-b border-slate-800 px-3 py-2">Match &amp; Ground</th>
									<th class="border-b border-slate-800 px-3 py-2 text-right">Contribution</th>
									<th class="border-b border-slate-800 px-3 py-2">Result</th>
									<th class="border-b border-slate-800 px-3 py-2 text-right">Scorecard</th>
								</tr>
							</thead>
							<tbody class="divide-y divide-slate-800/60">
								{#each data.items as item}
									<tr class="hover:bg-slate-900/60">
										<td class="px-3 py-2.5 whitespace-nowrap">
											<div class="font-mono-num text-slate-200">{item.start_date ?? '—'}</div>
											<div class="mt-0.5 flex items-center gap-1">
												<span class="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-300">
													{item.format}
												</span>
												{#if item.innings_number}
													<span class="text-[10px] text-slate-500">Inn {item.innings_number}</span>
												{/if}
											</div>
										</td>
										<td class="px-3 py-2.5">
											<div class="font-medium text-slate-100">
												{#if item.player_id && item.player_name}
													<a
														href="/players/{encodeURIComponent(item.player_id)}"
														onclick={onClose}
														class="text-emerald-300 hover:underline"
													>
														{item.player_name}
													</a>
													<span class="text-slate-500"> · </span>
												{/if}
												<span>{item.team_name ?? '—'}</span>
												<span class="text-slate-500"> vs </span>
												<span>{item.opposition_name ?? '—'}</span>
											</div>
											<div class="mt-0.5 text-[11px] text-slate-400">
												{item.venue_name ?? 'Unknown Ground'}{#if item.host_country}, {item.host_country}{/if}
											</div>
										</td>
										<td class="px-3 py-2.5 text-right whitespace-nowrap">
											<div class="font-mono-num font-semibold text-white">{item.stat_summary}</div>
											<div class="mt-0.5 text-[10px] text-slate-400">
												{#if item.batting_position}
													<span>Pos #{item.batting_position}</span>
												{:else if item.bowling_role}
													<span class="capitalize">{roleLabel(item.bowling_role)}</span>
												{/if}
											</div>
										</td>
										<td class="max-w-[160px] px-3 py-2.5 text-[11px] text-slate-300">
											{item.result_text ?? '—'}
										</td>
										<td class="px-3 py-2.5 text-right whitespace-nowrap">
											{#if item.external_match_url}
												<a
													href={item.external_match_url}
													target="_blank"
													rel="noopener noreferrer"
													class="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/10 px-2 py-1 text-[11px] font-medium text-emerald-300 transition hover:bg-emerald-500/20 hover:text-white"
												>
													<span>ESPNcricinfo</span>
													<ExternalLink class="h-3 w-3" />
												</a>
											{:else}
												<span class="rounded bg-slate-800/80 px-2 py-0.5 text-[10px] text-slate-500">
													Historical SC
												</span>
											{/if}
										</td>
									</tr>
								{/each}
							</tbody>
						</table>
					</div>
				{/if}
			</div>
		</div>
	</div>
{/if}

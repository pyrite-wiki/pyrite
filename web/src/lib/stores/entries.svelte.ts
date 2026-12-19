/** Entry store: current entry, entry list, dirty state */

import { api, ApiError } from '$lib/api/client';
import type { EntryResponse } from '$lib/api/types';

class EntryStore {
	entries = $state<EntryResponse[]>([]);
	current = $state<EntryResponse | null>(null);
	total = $state(0);
	limit = $state(50);
	offset = $state(0);
	loading = $state(false);
	initialized = $state(false);
	listKB = $state<string | undefined>(undefined);
	saving = $state(false);
	error = $state<string | null>(null);
	/** KBs holding the requested id when the API refused it as AMBIGUOUS (#910). */
	ambiguousKbs = $state<string[] | null>(null);
	dirty = $state(false);
	draft = $state<string>();
	changedElsewhere = $state(false);
	/** Recently opened entries, keyed on (kb, id): two KBs' twins stay two rows (#912). */
	recent = $state<{ id: string; kb: string; title: string }[]>([]);
	private loadRequestId = 0;
	private updatedDuringSave = false;

	get recentIds(): string[] {
		return this.recent.map((r) => r.id);
	}
	sortBy = $state('updated_at');
	sortOrder = $state<'asc' | 'desc'>('desc');
	private listRequestId = 0;

	async loadList(options: {
		kb?: string;
		entry_type?: string;
		tag?: string;
		status?: string;
		min_importance?: number;
		offset?: number;
	} = {}) {
		const requestId = ++this.listRequestId;
		this.loading = true;
		this.initialized = false;
		this.listKB = options.kb;
		this.error = null;
		try {
			const res = await api.listEntries({
				kb: options.kb,
				entry_type: options.entry_type,
				tag: options.tag,
				status: options.status,
				min_importance: options.min_importance,
				sort_by: this.sortBy,
				sort_order: this.sortOrder,
				limit: this.limit,
				offset: options.offset ?? this.offset
			});
			if (requestId !== this.listRequestId) return;
			this.entries = res.entries;
			this.total = res.total;
			this.offset = res.offset;
		} catch (e) {
			if (requestId === this.listRequestId) {
				this.error = e instanceof Error ? e.message : 'Failed to load entries';
			}
		} finally {
			if (requestId === this.listRequestId) {
				this.loading = false;
				this.initialized = true;
			}
		}
	}

	async loadEntry(id: string, kb?: string) {
		const requestId = ++this.loadRequestId;
		this.discardDraft();
		this.loading = true;
		this.ambiguousKbs = null;
		try {
			const entry = await api.getEntry(id, { kb, with_links: true });
			if (requestId !== this.loadRequestId) return; // a newer load owns the page
			this.current = entry;
			this.addRecent(id);
		} catch (e) {
			if (requestId !== this.loadRequestId) return;
			if (e instanceof ApiError && e.code === 'AMBIGUOUS' && e.candidateKbs?.length) {
				this.ambiguousKbs = e.candidateKbs;
			}
			this.error = e instanceof Error ? e.message : 'Failed to load entry';
			this.current = null;
		} finally {
			if (requestId === this.loadRequestId) this.loading = false;
		}
	}

	leaveEntry() {
		++this.loadRequestId;
		this.current = null;
		this.discardDraft();
	}

	async onRemoteUpdate({ entry_id, kb_name }: { entry_id: string; kb_name: string }) {
		const entry = this.current;
		if (!entry || this.loading) return 'ignored';
		if (entry.id !== entry_id || (kb_name && entry.kb_name !== kb_name)) return 'ignored';
		if (this.saving) {
			this.updatedDuringSave = true;
			return 'ignored';
		}

		// The socket also echoes our own saves. Check only the version while editing.
		if (this.dirty) {
			const requestId = ++this.loadRequestId;
			const hash = await api.getEntryHash(entry.id, entry.kb_name).catch(() => null);
			if (requestId !== this.loadRequestId || (hash && hash === entry.content_hash)) return 'ignored';
			if (this.dirty) {
				this.changedElsewhere = true;
				return 'conflict';
			}
		}
		return this.refresh();
	}

	async refresh() {
		const entry = this.current;
		if (!entry) return 'ignored';
		const requestId = ++this.loadRequestId;
		const draft = this.draft;
		const latest = await api.getEntry(entry.id, { kb: entry.kb_name, with_links: true });
		if (requestId !== this.loadRequestId) return 'ignored';
		// Even an explicit discard only covers the edits present at the click.
		if (this.dirty && this.draft !== draft) {
			if (latest.content_hash && latest.content_hash === entry.content_hash) return 'ignored';
			this.changedElsewhere = true;
			return 'conflict';
		}
		this.current = latest;
		this.discardDraft();
		return 'reloaded';
	}

	async save(id: string, kb: string, updates: { title?: string; body?: string; tags?: string[] }) {
		if (this.saving) return;
		const requestId = ++this.loadRequestId;
		const entry = this.current;
		const hash = entry?.content_hash;
		this.saving = true;
		this.error = null;
		try {
			await api.updateEntry(id, { kb, ...updates, ...(hash && { content_hash: hash }) });
			if (requestId !== this.loadRequestId) return;
			// PUT returns no hash. The read covers notifications up to its start,
			// but a later one can mean another tab has already changed that version.
			let latest: EntryResponse;
			do {
				this.updatedDuringSave = false;
				latest = await api.getEntry(id, { kb, with_links: true });
				if (requestId !== this.loadRequestId) return;
			} while (this.updatedDuringSave);
			// A tag save or typing during PUT can leave a newer local draft.
			const keepDraft = this.draft !== undefined && this.draft !== updates.body;
			// The frontmatter reader trims the body's surrounding whitespace.
			const submitted = updates.body ?? entry?.body;
			if (keepDraft && latest.body !== submitted && latest.body !== submitted?.trim()) {
				this.changedElsewhere = true;
				return;
			}
			this.current = latest;
			if (keepDraft && this.draft !== latest.body) {
				this.dirty = true;
			} else {
				this.discardDraft();
			}
			return true;
		} catch (e) {
			if (requestId !== this.loadRequestId) return;
			if (e instanceof ApiError && e.code === 'CONFLICT') {
				this.changedElsewhere = true;
			} else {
				this.error = e instanceof Error ? e.message : 'Failed to save';
			}
			throw e;
		} finally {
			this.saving = false;
		}
	}

	markDirty(body?: string) {
		this.draft = body;
		this.dirty = this.saving || body !== (this.current?.body ?? '');
	}

	discardDraft() {
		this.draft = undefined;
		this.dirty = false;
		this.changedElsewhere = false;
		this.error = null;
	}

	private addRecent(id: string) {
		const kb = this.current?.kb_name ?? '';
		const title = this.current?.title ?? id;
		this.recent = [
			{ id, kb, title },
			...this.recent.filter((r) => !(r.id === id && r.kb === kb))
		].slice(0, 10);
	}
}

export const entryStore = new EntryStore();

import { afterEach, describe, expect, it, vi } from 'vitest';
import { EditorState } from '@codemirror/state';
import { EditorView } from '@codemirror/view';

const wsHandlers = vi.hoisted(() => new Set<(event: { type: string; entry_id: string; kb_name: string }) => void>());

vi.mock('$lib/api/websocket', () => ({
	wsClient: {
		follow: vi.fn(),
		onEvent: vi.fn((handler: (event: { type: string; entry_id: string; kb_name: string }) => void) => {
			wsHandlers.add(handler);
			return () => {
				wsHandlers.delete(handler);
			};
		}),
		disconnect: vi.fn()
	}
}));
vi.mock('$lib/api/client', () => ({
	api: {
		resolveEntry: vi.fn().mockResolvedValue({ resolved: false, entry: null }),
		getEntry: vi.fn().mockResolvedValue({ id: '', kb_name: '', body: '' }),
		getCollectionEntries: vi.fn().mockResolvedValue({ entries: [], total: 0 }),
		getEntryTitles: vi.fn().mockResolvedValue({ entries: [] })
	}
}));

import { api } from '$lib/api/client';
import { kbStore } from '$lib/stores/kbs.svelte';
import { wikilinkExtension } from './wikilinks';

let view: EditorView | undefined;
afterEach(() => {
	view?.destroy();
	view = undefined;
	kbStore.kbs = [];
	wsHandlers.clear();
	vi.clearAllMocks();
	vi.mocked(api.resolveEntry).mockResolvedValue({ resolved: false, entry: null } as never);
	vi.mocked(api.getEntry).mockResolvedValue({ id: '', kb_name: '', body: '' } as never);
	vi.mocked(api.getCollectionEntries).mockResolvedValue({ entries: [], total: 0 } as never);
});

const kb = (name: string, shortname: string) => ({
	name,
	shortname,
	type: 'generic',
	path: `/tmp/${name}`,
	entries: 0,
	indexed: true,
	source: 'local',
	description: '',
	read_only: false,
	last_indexed: null,
	default_role: null
});

function mount(doc: string) {
	const parent = document.createElement('div');
	document.body.appendChild(parent);
	view = new EditorView({
		state: EditorState.create({ doc, selection: { anchor: doc.length }, extensions: [wikilinkExtension()] }),
		parent
	});
	return parent;
}

// A KB's shortname in the text is link syntax only (#952): the API takes the
// full name, so the editor resolves the prefix against the KB list first
// (kbStore.resolveName); a prefix the list does not know is passed on as
// written, for the API to refuse by its own rule.
describe('CodeMirror wikilinks name their KB', () => {
	it('an embed ![[kbb:foo]] resolves foo in the KB the shortname names', async () => {
		kbStore.kbs = [kb('kb-a', 'ka'), kb('kb-b', 'kbb')];
		const parent = mount('![[kbb:foo]]\n\nafter');
		await vi.waitFor(() => expect(api.resolveEntry).toHaveBeenCalled());
		expect(api.resolveEntry).toHaveBeenCalledWith('foo', 'kb-b');
		expect(parent.querySelector('a[href="/entries/foo?kb=kb-b"]')).not.toBeNull();
	});

	it('an unknown prefix is passed on as written', async () => {
		const parent = mount('![[kbb:foo]]\n\nafter');
		await vi.waitFor(() => expect(api.resolveEntry).toHaveBeenCalled());
		expect(api.resolveEntry).toHaveBeenCalledWith('foo', 'kbb');
		expect(parent.querySelector('a[href="/entries/foo?kb=kbb"]')).not.toBeNull();
	});

	it('a pill [[kbb:foo]] links with the KB', () => {
		const parent = mount('[[kbb:foo]]\n\nafter');
		const pill = parent.querySelector('.wikilink-pill') as HTMLElement;
		expect(pill).not.toBeNull();
		const assign = vi.fn();
		Object.defineProperty(window, 'location', {
			value: { set href(v: string) { assign(v); } },
			configurable: true
		});
		pill.click();
		expect(assign).toHaveBeenCalledWith('/entries/foo?kb=kbb');
	});

	it('loads 2 concurrent sibling transclusions of foo#sec1 and foo#sec2 without circular reference errors', async () => {
		const resolvers: Array<(v: unknown) => void> = [];
		vi.mocked(api.resolveEntry).mockImplementation(
			() => new Promise((r) => { resolvers.push(r); }) as never
		);
		vi.mocked(api.getEntry).mockResolvedValue({
			id: 'foo',
			kb_name: 'main',
			body: '## sec1\nFirst section\n\n## sec2\nSecond section'
		} as never);

		const parent = mount('![[foo#sec1]]\n![[foo#sec2]]\n\nafter');
		await vi.waitFor(() => expect(api.resolveEntry).toHaveBeenCalledTimes(2));

		for (const resolve of resolvers) {
			resolve({
				resolved: true,
				ambiguous: false,
				entry: { id: 'foo', kb_name: 'main', entry_type: 'note', title: 'Foo' }
			});
		}

		await vi.waitFor(() => {
			expect(parent.textContent).toContain('First section');
			expect(parent.textContent).toContain('Second section');
		});
		expect(parent.textContent).not.toContain('Circular reference');
	});

	it('does not bind duplicate click listeners onto collection cite link across load and WS refresh', async () => {
		vi.mocked(api.resolveEntry).mockResolvedValue({
			resolved: true,
			ambiguous: false,
			entry: { id: 'col-1', kb_name: 'main', entry_type: 'collection', title: 'My Collection' }
		} as never);
		vi.mocked(api.getCollectionEntries).mockResolvedValue({
			entries: [{ id: 'e1', kb_name: 'main', entry_type: 'note', title: 'Item 1' }],
			total: 1
		} as never);

		const parent = mount('![[col-1]]\n\nafter');
		await vi.waitFor(() => expect(parent.textContent).toContain('Item 1'));

		// Trigger a WS refresh of the collection
		for (const handler of wsHandlers) {
			handler({ type: 'entry_updated', entry_id: 'col-1', kb_name: 'main' });
		}
		await vi.waitFor(() => expect(api.getCollectionEntries).toHaveBeenCalledTimes(2));

		const assign = vi.fn();
		Object.defineProperty(window, 'location', {
			value: { set href(v: string) { assign(v); } },
			configurable: true
		});

		const citeLink = parent.querySelector('a[href="/collections/col-1?kb=main"]') as HTMLAnchorElement;
		expect(citeLink).not.toBeNull();
		citeLink.click();

		expect(assign).toHaveBeenCalledTimes(1);
		expect(assign).toHaveBeenCalledWith(expect.stringContaining('/collections/col-1?kb=main'));
	});

	it('ignores stale out-of-order responses when a WS refresh overlaps an in-flight load', async () => {
		let resolveFirstBody!: (v: unknown) => void;
		let resolveSecondBody!: (v: unknown) => void;
		let getEntryCalls = 0;

		vi.mocked(api.resolveEntry).mockResolvedValue({
			resolved: true,
			ambiguous: false,
			entry: { id: 'note-1', kb_name: 'main', entry_type: 'note', title: 'Note 1' }
		} as never);
		vi.mocked(api.getEntry).mockImplementation(() => {
			getEntryCalls += 1;
			if (getEntryCalls === 1) {
				return new Promise((r) => {
					resolveFirstBody = r;
				}) as never;
			}
			return new Promise((r) => {
				resolveSecondBody = r;
			}) as never;
		});

		const parent = mount('![[note-1]]\n\nafter');
		await vi.waitFor(() => expect(api.getEntry).toHaveBeenCalledTimes(1));

		// WS refresh starts an overlapping second load while the first is still pending
		for (const handler of wsHandlers) {
			handler({ type: 'entry_updated', entry_id: 'note-1', kb_name: 'main' });
		}
		await vi.waitFor(() => expect(api.getEntry).toHaveBeenCalledTimes(2));

		// Newer (second) load finishes first
		resolveSecondBody({ id: 'note-1', kb_name: 'main', body: 'Fresh v2' });
		await vi.waitFor(() => expect(parent.textContent).toContain('Fresh v2'));

		// Older (first) load resolves late and must NOT overwrite Fresh v2
		resolveFirstBody({ id: 'note-1', kb_name: 'main', body: 'Stale v1' });
		await Promise.resolve();
		await Promise.resolve();

		expect(parent.textContent).toContain('Fresh v2');
		expect(parent.textContent).not.toContain('Stale v1');
	});
});

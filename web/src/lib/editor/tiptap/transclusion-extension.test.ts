import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Editor } from '@tiptap/core';
import StarterKit from '@tiptap/starter-kit';
import type { WSEvent } from '$lib/api/websocket';

const wsHandlers = vi.hoisted(() => new Set<(event: WSEvent) => void>());

vi.mock('$lib/api/websocket', () => ({
	wsClient: {
		onEvent: vi.fn((handler: (event: WSEvent) => void) => {
			wsHandlers.add(handler);
			return () => {
				wsHandlers.delete(handler);
			};
		})
	}
}));

vi.mock('$lib/api/client', () => ({
	api: {
		resolveEntry: vi.fn(),
		getEntry: vi.fn(),
		getEntryBlocks: vi.fn(),
		getCollectionEntries: vi.fn()
	}
}));

import { api } from '$lib/api/client';
import { kbStore } from '$lib/stores/kbs.svelte';
import { htmlToMarkdown, markdownToHtml } from './markdown';
import { Transclusion } from './transclusion-extension';
import {
	activeTransclusions,
	CIRCULAR_REF_MESSAGE,
	resetDepth
} from '$lib/editor/transclusion-utils';

const mockResolveEntry = vi.mocked(api.resolveEntry);
const mockGetEntry = vi.mocked(api.getEntry);
const mockGetEntryBlocks = vi.mocked(api.getEntryBlocks);

let editor: Editor | undefined;
let container: HTMLDivElement | undefined;

function createEditor(content: string | Record<string, unknown>) {
	container = document.createElement('div');
	document.body.appendChild(container);
	editor = new Editor({
		element: container,
		extensions: [StarterKit, Transclusion],
		content
	});
	// Trigger a no-op transaction so the ProseMirror plugin's update() hook also runs
	// on the pre-fix implementation that only loaded inside update().
	editor.view.dispatch(editor.state.tr.setMeta('test-init', true));
	return editor;
}

function deferred<T>() {
	let resolve!: (value: T) => void;
	let reject!: (reason?: unknown) => void;
	const promise = new Promise<T>((res, rej) => {
		resolve = res;
		reject = rej;
	});
	return { promise, resolve, reject };
}

beforeEach(() => {
	vi.clearAllMocks();
	wsHandlers.clear();
	activeTransclusions.clear();
	resetDepth();
	kbStore.kbs = [];
});

afterEach(() => {
	editor?.destroy();
	editor = undefined;
	container?.remove();
	container = undefined;
	wsHandlers.clear();
	activeTransclusions.clear();
	resetDepth();
});

describe('Tiptap Transclusion extension', () => {
	it('emits data-transclusion-kb and round-trips ![[other-kb:foo]] through htmlToMarkdown', async () => {
		mockResolveEntry.mockResolvedValue({
			resolved: true,
			ambiguous: false,
			entry: { id: 'foo', kb_name: 'other-kb', entry_type: 'note', title: 'Foo' }
		} as never);
		mockGetEntry.mockResolvedValue({ id: 'foo', kb_name: 'other-kb', body: 'Cross-KB body' } as never);

		const ed = createEditor(markdownToHtml('![[other-kb:foo]]'));

		const html = ed.getHTML();
		expect(html).toContain('data-transclusion-kb="other-kb"');
		expect(htmlToMarkdown(html).trim()).toBe('![[other-kb:foo]]');

		await vi.waitFor(() => {
			expect(mockResolveEntry).toHaveBeenCalledWith('foo', 'other-kb');
		});
		await vi.waitFor(() => {
			expect(ed.view.dom.textContent).toContain('Cross-KB body');
		});
	});

	it('loads 5 concurrent sibling transclusions without tripping the depth limit', async () => {
		const pending = new Map<string, ReturnType<typeof deferred<never>>>();
		const ids = ['s1', 's2', 's3', 's4', 's5'];

		mockResolveEntry.mockImplementation((target: string) => {
			const d = deferred<never>();
			pending.set(target, d);
			return d.promise;
		});
		mockGetEntry.mockImplementation((id: string) =>
			Promise.resolve({ id, kb_name: 'main', body: `Body for ${id}` } as never)
		);

		const md = ids.map((id) => `![[${id}]]`).join('\n\n');
		const ed = createEditor(markdownToHtml(md));

		// Wait until all 5 concurrent resolveEntry calls have started
		await vi.waitFor(() => {
			expect(mockResolveEntry).toHaveBeenCalledTimes(5);
		});

		for (const id of ids) {
			pending.get(id)!.resolve({
				resolved: true,
				ambiguous: false,
				entry: { id, kb_name: 'main', entry_type: 'note', title: id }
			} as never);
		}

		await vi.waitFor(() => {
			for (const id of ids) {
				expect(ed.view.dom.textContent).toContain(`Body for ${id}`);
			}
		});
		expect(ed.view.dom.textContent).not.toContain('Maximum transclusion depth exceeded');
	});

	it('loads 2 concurrent sibling transclusions of foo#sec1 and foo#sec2 without false circular reference', async () => {
		const pending: Array<ReturnType<typeof deferred<never>>> = [];
		mockResolveEntry.mockImplementation(() => {
			const d = deferred<never>();
			pending.push(d);
			return d.promise;
		});
		mockGetEntryBlocks.mockImplementation((_id: string, _kb: string, opts?: { heading?: string }) =>
			Promise.resolve({
				blocks: [{ block_id: `blk-${opts?.heading}`, content: `Content for ${opts?.heading}` }]
			} as never)
		);

		const ed = createEditor(markdownToHtml('![[foo#sec1]]\n\n![[foo#sec2]]'));

		await vi.waitFor(() => {
			expect(mockResolveEntry).toHaveBeenCalledTimes(2);
		});

		for (const d of pending) {
			d.resolve({
				resolved: true,
				ambiguous: false,
				entry: { id: 'foo', kb_name: 'main', entry_type: 'note', title: 'Foo' }
			} as never);
		}

		await vi.waitFor(() => {
			expect(ed.view.dom.textContent).toContain('Content for sec1');
			expect(ed.view.dom.textContent).toContain('Content for sec2');
		});
		expect(ed.view.dom.textContent).not.toContain(CIRCULAR_REF_MESSAGE);
	});

	it('still detects genuine nested cycles and nesting depth overflow', async () => {
		mockResolveEntry.mockImplementation((target: string) =>
			Promise.resolve({
				resolved: true,
				ambiguous: false,
				entry: { id: target, kb_name: 'main', entry_type: 'note', title: target }
			} as never)
		);
		mockGetEntry.mockImplementation((id: string) => {
			const bodies: Record<string, string> = {
				'cyc-a': '![[cyc-b]]',
				'cyc-b': '![[cyc-a]]',
				d0: '![[d1]]',
				d1: '![[d2]]',
				d2: '![[d3]]',
				d3: 'too deep'
			};
			return Promise.resolve({ id, kb_name: 'main', body: bodies[id] ?? '' } as never);
		});

		const ed = createEditor(markdownToHtml('![[cyc-a]]\n\n![[d0]]'));

		await vi.waitFor(() => {
			expect(ed.view.dom.textContent).toContain(CIRCULAR_REF_MESSAGE);
			expect(ed.view.dom.textContent).toContain('Maximum transclusion depth exceeded');
		});
		expect(ed.view.dom.textContent).not.toContain('too deep');
	});

	it('handles WS entry_updated with special characters without throwing and triggers a fresh fetch without editor edits', async () => {
		const specialId = 'entry-"quoted"][bracket';
		let version = 1;

		mockResolveEntry.mockImplementation((target: string) =>
			Promise.resolve({
				resolved: true,
				ambiguous: false,
				entry: { id: target, kb_name: 'main', entry_type: 'note', title: 'Special' }
			} as never)
		);
		mockGetEntry.mockImplementation((id: string) =>
			Promise.resolve({ id, kb_name: 'main', body: `Version ${version}` } as never)
		);

		const ed = createEditor({
			type: 'doc',
			content: [
				{
					type: 'transclusion',
					attrs: { target: specialId }
				}
			]
		});

		await vi.waitFor(() => {
			expect(ed.view.dom.textContent).toContain('Version 1');
		});
		const callsBeforeWs = mockResolveEntry.mock.calls.length;

		version = 2;
		expect(() => {
			for (const handler of wsHandlers) {
				handler({ type: 'entry_updated', entry_id: specialId, kb_name: 'main' });
			}
		}).not.toThrow();

		// Must trigger a fresh fetch and update DOM without any ProseMirror transaction/edit
		await vi.waitFor(() => {
			expect(mockResolveEntry.mock.calls.length).toBeGreaterThan(callsBeforeWs);
			expect(ed.view.dom.textContent).toContain('Version 2');
		});
	});

	it('propagates resolved parent KB to unqualified nested embeds with duplicate IDs across KBs', async () => {
		mockResolveEntry.mockImplementation((target: string, kb?: string) => {
			if (target === 'parent' && kb === 'kb-b') {
				return Promise.resolve({
					resolved: true,
					ambiguous: false,
					entry: { id: 'parent', kb_name: 'kb-b', entry_type: 'note', title: 'Parent' }
				} as never);
			}
			if (target === 'dup-child' && kb === 'kb-b') {
				return Promise.resolve({
					resolved: true,
					ambiguous: false,
					entry: { id: 'dup-child', kb_name: 'kb-b', entry_type: 'note', title: 'Child B' }
				} as never);
			}
			if (target === 'dup-child' && kb === 'kb-a') {
				return Promise.resolve({
					resolved: true,
					ambiguous: false,
					entry: { id: 'dup-child', kb_name: 'kb-a', entry_type: 'note', title: 'Child A' }
				} as never);
			}
			// Unqualified dup-child is ambiguous across kb-a and kb-b
			return Promise.resolve({ resolved: false, ambiguous: true, entry: null } as never);
		});
		mockGetEntry.mockImplementation((id: string, opts?: { kb?: string }) => {
			if (id === 'parent' && opts?.kb === 'kb-b') {
				return Promise.resolve({
					id: 'parent',
					kb_name: 'kb-b',
					body: 'Parent text\n\n![[dup-child]]'
				} as never);
			}
			if (id === 'dup-child' && opts?.kb === 'kb-b') {
				return Promise.resolve({ id: 'dup-child', kb_name: 'kb-b', body: 'Child content from kb-b' } as never);
			}
			if (id === 'dup-child' && opts?.kb === 'kb-a') {
				return Promise.resolve({ id: 'dup-child', kb_name: 'kb-a', body: 'Child content from kb-a' } as never);
			}
			return Promise.resolve({ id, kb_name: opts?.kb ?? '', body: '' } as never);
		});

		const ed = createEditor(markdownToHtml('![[kb-b:parent]]'));

		await vi.waitFor(() => {
			expect(ed.view.dom.textContent).toContain('Child content from kb-b');
		});
		expect(mockResolveEntry).toHaveBeenCalledWith('dup-child', 'kb-b');
		expect(ed.view.dom.textContent).not.toContain('Child content from kb-a');
		expect(ed.view.dom.textContent).not.toContain('Entry not found');
	});

	it('WS entry_updated matches resolved KB and skips same-ID embeds in unrelated KBs', async () => {
		let kbBVersion = 1;
		mockResolveEntry.mockImplementation((target: string, kb?: string) =>
			Promise.resolve({
				resolved: true,
				ambiguous: false,
				entry: { id: target, kb_name: kb ?? 'main', entry_type: 'note', title: target }
			} as never)
		);
		mockGetEntry.mockImplementation((id: string, opts?: { kb?: string }) => {
			if (opts?.kb === 'kb-a') {
				return Promise.resolve({ id, kb_name: 'kb-a', body: 'KB-A v1' } as never);
			}
			return Promise.resolve({ id, kb_name: 'kb-b', body: `KB-B v${kbBVersion}` } as never);
		});

		const ed = createEditor(markdownToHtml('![[kb-a:dup]]\n\n![[kb-b:dup]]'));

		await vi.waitFor(() => {
			expect(ed.view.dom.textContent).toContain('KB-A v1');
			expect(ed.view.dom.textContent).toContain('KB-B v1');
		});

		mockResolveEntry.mockClear();
		kbBVersion = 2;

		for (const handler of wsHandlers) {
			handler({ type: 'entry_updated', entry_id: 'dup', kb_name: 'kb-b' });
		}

		await vi.waitFor(() => {
			expect(ed.view.dom.textContent).toContain('KB-B v2');
		});
		expect(mockResolveEntry).toHaveBeenCalledTimes(1);
		expect(mockResolveEntry).toHaveBeenCalledWith('dup', 'kb-b');
		expect(ed.view.dom.textContent).toContain('KB-A v1');
	});

	it('WS entry_updated refreshes an alias embed via its resolved entry ID and KB', async () => {
		let version = 1;
		mockResolveEntry.mockImplementation((target: string, kb?: string) => {
			if (target === 'Friendly Alias' && kb === 'kb-a') {
				return Promise.resolve({
					resolved: true,
					ambiguous: false,
					entry: { id: 'canonical-id', kb_name: 'kb-a', entry_type: 'note', title: 'Canonical' }
				} as never);
			}
			return Promise.resolve({ resolved: false, ambiguous: false, entry: null } as never);
		});
		mockGetEntry.mockImplementation((id: string, opts?: { kb?: string }) =>
			Promise.resolve({ id, kb_name: opts?.kb ?? 'kb-a', body: `Alias body v${version}` } as never)
		);

		const ed = createEditor(markdownToHtml('![[kb-a:Friendly Alias]]'));

		await vi.waitFor(() => {
			expect(ed.view.dom.textContent).toContain('Alias body v1');
		});

		version = 2;
		for (const handler of wsHandlers) {
			handler({ type: 'entry_updated', entry_id: 'canonical-id', kb_name: 'kb-a' });
		}

		await vi.waitFor(() => {
			expect(ed.view.dom.textContent).toContain('Alias body v2');
		});
	});
});

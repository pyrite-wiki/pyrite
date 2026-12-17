import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { tick } from 'svelte';
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/svelte';
import QuickSwitcher from './QuickSwitcher.svelte';
import { keyboard } from '$lib/utils/keyboard';

// Mock the API client
vi.mock('$lib/api/client', () => ({
	api: {
		search: vi.fn()
	}
}));

import { api } from '$lib/api/client';

const mockSearch = vi.mocked(api.search);

beforeEach(() => {
	mockSearch.mockReset();
	keyboard.unregisterAll();
});

afterEach(() => {
	cleanup();
	vi.useRealTimers();
});

async function openSwitcher() {
	window.dispatchEvent(
		new KeyboardEvent('keydown', { key: 'o', ctrlKey: true, bubbles: true })
	);
	await waitFor(() => {
		expect(screen.getByTestId('quick-switcher-backdrop')).toBeInTheDocument();
	});
}

describe('QuickSwitcher', () => {
	it('does not render modal by default', () => {
		render(QuickSwitcher);
		expect(screen.queryByTestId('quick-switcher-backdrop')).not.toBeInTheDocument();
	});

	it('opens on Ctrl+O keyboard shortcut', async () => {
		render(QuickSwitcher);
		await openSwitcher();
		expect(screen.getByTestId('quick-switcher-input')).toBeInTheDocument();
	});

	it('closes on Escape', async () => {
		render(QuickSwitcher);
		await openSwitcher();

		const backdrop = screen.getByTestId('quick-switcher-backdrop');
		await fireEvent.keyDown(backdrop, { key: 'Escape' });

		await waitFor(() => {
			expect(screen.queryByTestId('quick-switcher-backdrop')).not.toBeInTheDocument();
		});
	});

	it('searches entries on input with debounce', async () => {
		vi.useFakeTimers();
		mockSearch.mockResolvedValue({
			query: 'test',
			count: 1,
			results: [
				{
					id: 'entry-1',
					kb_name: 'research',
					entry_type: 'note',
					title: 'Test Entry',
					tags: []
				}
			]
		});

		render(QuickSwitcher);
		await openSwitcher();

		const input = screen.getByTestId('quick-switcher-input');
		await fireEvent.input(input, { target: { value: 'test' } });

		// Before debounce, search should not be called
		expect(mockSearch).not.toHaveBeenCalled();

		// Advance past debounce
		await vi.advanceTimersByTimeAsync(350);

		expect(mockSearch).toHaveBeenCalledWith('test', { limit: 20 });
		vi.useRealTimers();
	});

	it('displays search results', async () => {
		mockSearch.mockResolvedValue({
			query: 'test',
			count: 2,
			results: [
				{ id: 'e1', kb_name: 'kb1', entry_type: 'note', title: 'First', tags: [] },
				{ id: 'e2', kb_name: 'kb2', entry_type: 'event', title: 'Second', tags: [] }
			]
		});

		render(QuickSwitcher);
		await openSwitcher();

		const input = screen.getByTestId('quick-switcher-input');
		await fireEvent.input(input, { target: { value: 'test' } });

		// Wait for debounce and results
		await waitFor(() => {
			expect(screen.getByText('First')).toBeInTheDocument();
		}, { timeout: 2000 });

		expect(screen.getByText('Second')).toBeInTheDocument();
		expect(screen.getByText('note')).toBeInTheDocument();
		expect(screen.getByText('event')).toBeInTheDocument();
		expect(screen.getByText('kb1')).toBeInTheDocument();
		expect(screen.getByText('kb2')).toBeInTheDocument();
	});

	it('navigates results with arrow keys', async () => {
		mockSearch.mockResolvedValue({
			query: 'test',
			count: 2,
			results: [
				{ id: 'e1', kb_name: 'kb1', entry_type: 'note', title: 'First', tags: [] },
				{ id: 'e2', kb_name: 'kb2', entry_type: 'event', title: 'Second', tags: [] }
			]
		});

		render(QuickSwitcher);
		await openSwitcher();

		const input = screen.getByTestId('quick-switcher-input');
		await fireEvent.input(input, { target: { value: 'test' } });

		await waitFor(() => {
			expect(screen.getByTestId('quick-switcher-results')).toBeInTheDocument();
		}, { timeout: 2000 });

		const backdrop = screen.getByTestId('quick-switcher-backdrop');

		// First item should be selected
		let items = screen.getAllByTestId('quick-switcher-result');
		expect(items[0].getAttribute('aria-selected')).toBe('true');

		// Arrow down
		await fireEvent.keyDown(backdrop, { key: 'ArrowDown' });
		await waitFor(() => {
			items = screen.getAllByTestId('quick-switcher-result');
			expect(items[1].getAttribute('aria-selected')).toBe('true');
		});
	});

	it('shows empty state when query has no results', async () => {
		vi.useFakeTimers();
		type SearchResponse = Awaited<ReturnType<typeof api.search>>;
		let resolveSearch!: (value: SearchResponse) => void;
		mockSearch.mockReturnValue(new Promise<SearchResponse>((resolve) => {
			resolveSearch = resolve;
		}));

		render(QuickSwitcher);
		await openSwitcher();

		const input = screen.getByTestId('quick-switcher-input');
		await fireEvent.input(input, { target: { value: 'zzz' } });
		expect(screen.queryByTestId('quick-switcher-empty')).not.toBeInTheDocument();
		expect(screen.getByText('Searching...')).toBeInTheDocument();
		expect(mockSearch).not.toHaveBeenCalled();

		await vi.advanceTimersByTimeAsync(300);
		expect(mockSearch).toHaveBeenCalledWith('zzz', { limit: 20 });
		expect(screen.queryByTestId('quick-switcher-empty')).not.toBeInTheDocument();

		resolveSearch({ query: 'zzz', count: 0, results: [] });
		await Promise.resolve();
		await tick();
		expect(screen.getByTestId('quick-switcher-empty')).toBeInTheDocument();
	});

	it('registers keyboard shortcut on mount', () => {
		render(QuickSwitcher);
		expect(keyboard.has('o', ['mod'])).toBe(true);
	});

	it('cancels pending debounced search when closed within 300ms', async () => {
		vi.useFakeTimers();
		mockSearch.mockResolvedValue({
			query: 'draft',
			count: 1,
			results: [
				{ id: 'e1', kb_name: 'kb1', entry_type: 'note', title: 'Draft Entry', tags: [] }
			]
		});

		render(QuickSwitcher);
		await openSwitcher();

		const input = screen.getByTestId('quick-switcher-input');
		await fireEvent.input(input, { target: { value: 'draft' } });

		await vi.advanceTimersByTimeAsync(150);
		const backdrop = screen.getByTestId('quick-switcher-backdrop');
		await fireEvent.keyDown(backdrop, { key: 'Escape' });

		await vi.advanceTimersByTimeAsync(500);
		expect(mockSearch).not.toHaveBeenCalled();
	});

	it('cancels pending debounced search when unmounted within 300ms', async () => {
		vi.useFakeTimers();
		mockSearch.mockResolvedValue({
			query: 'draft',
			count: 1,
			results: [
				{ id: 'e1', kb_name: 'kb1', entry_type: 'note', title: 'Draft Entry', tags: [] }
			]
		});

		const { unmount } = render(QuickSwitcher);
		await openSwitcher();

		const input = screen.getByTestId('quick-switcher-input');
		await fireEvent.input(input, { target: { value: 'draft' } });

		await vi.advanceTimersByTimeAsync(150);
		unmount();

		await vi.advanceTimersByTimeAsync(500);
		expect(mockSearch).not.toHaveBeenCalled();
	});

	it('ignores stale out-of-order search responses', async () => {
		vi.useFakeTimers();
		type SearchResponse = Awaited<ReturnType<typeof api.search>>;
		let resolveFirst!: (value: SearchResponse) => void;
		let resolveSecond!: (value: SearchResponse) => void;
		const firstPromise = new Promise<SearchResponse>((r) => {
			resolveFirst = r;
		});
		const secondPromise = new Promise<SearchResponse>((r) => {
			resolveSecond = r;
		});

		mockSearch.mockImplementation((q: string) => {
			if (q === 'alpha') return firstPromise;
			if (q === 'beta') return secondPromise;
			return Promise.resolve({ query: q, count: 0, results: [] });
		});

		render(QuickSwitcher);
		await openSwitcher();

		const input = screen.getByTestId('quick-switcher-input');
		await fireEvent.input(input, { target: { value: 'alpha' } });
		await vi.advanceTimersByTimeAsync(300);
		expect(mockSearch).toHaveBeenCalledWith('alpha', { limit: 20 });

		await fireEvent.input(input, { target: { value: 'beta' } });
		await vi.advanceTimersByTimeAsync(300);
		expect(mockSearch).toHaveBeenCalledWith('beta', { limit: 20 });

		// Newer request resolves first
		resolveSecond({
			query: 'beta',
			count: 1,
			results: [{ id: 'b1', kb_name: 'kb1', entry_type: 'note', title: 'Beta Result', tags: [] }]
		});
		await Promise.resolve();
		await tick();
		expect(screen.getByText('Beta Result')).toBeInTheDocument();

		// Older slow request resolves later and must not overwrite newer results
		resolveFirst({
			query: 'alpha',
			count: 1,
			results: [{ id: 'a1', kb_name: 'kb1', entry_type: 'note', title: 'Alpha Result', tags: [] }]
		});
		await Promise.resolve();
		await tick();

		expect(screen.getByText('Beta Result')).toBeInTheDocument();
		expect(screen.queryByText('Alpha Result')).not.toBeInTheDocument();
	});

	it('keeps selectedIndex at 0 when pressing ArrowDown with an empty result list', async () => {
		render(QuickSwitcher);
		await openSwitcher();

		const backdrop = screen.getByTestId('quick-switcher-backdrop');
		const input = screen.getByTestId('quick-switcher-input');

		await fireEvent.keyDown(backdrop, { key: 'ArrowDown' });
		await tick();

		expect(input.getAttribute('data-selected-index')).toBe('0');
	});

	it('clears prior results and resets selection during debounce when typing a third query while a second is loading', async () => {
		vi.useFakeTimers();
		type SearchResponse = Awaited<ReturnType<typeof api.search>>;
		let resolveB!: (value: SearchResponse) => void;
		const promiseB = new Promise<SearchResponse>((r) => {
			resolveB = r;
		});

		mockSearch.mockImplementation((q: string) => {
			if (q === 'alpha') {
				return Promise.resolve({
					query: 'alpha',
					count: 2,
					results: [
						{ id: 'a1', kb_name: 'kb1', entry_type: 'note', title: 'Alpha One', tags: [] },
						{ id: 'a2', kb_name: 'kb1', entry_type: 'note', title: 'Alpha Two', tags: [] }
					]
				});
			}
			if (q === 'beta') return promiseB;
			if (q === 'gamma') {
				return Promise.resolve({
					query: 'gamma',
					count: 1,
					results: [
						{ id: 'c1', kb_name: 'kb1', entry_type: 'note', title: 'Gamma Result', tags: [] }
					]
				});
			}
			return Promise.resolve({ query: q, count: 0, results: [] });
		});

		render(QuickSwitcher);
		await openSwitcher();

		const input = screen.getByTestId('quick-switcher-input');
		const backdrop = screen.getByTestId('quick-switcher-backdrop');

		// 1. Query A returns results and user moves selection to index 1
		await fireEvent.input(input, { target: { value: 'alpha' } });
		await vi.advanceTimersByTimeAsync(300);
		await Promise.resolve();
		await tick();
		expect(screen.getByText('Alpha One')).toBeInTheDocument();

		await fireEvent.keyDown(backdrop, { key: 'ArrowDown' });
		await tick();
		expect(input.getAttribute('data-selected-index')).toBe('1');

		// 2. Query B starts loading (in-flight)
		await fireEvent.input(input, { target: { value: 'beta' } });
		await vi.advanceTimersByTimeAsync(300);
		await tick();
		expect(mockSearch).toHaveBeenCalledWith('beta', { limit: 20 });
		expect(screen.getByText('Searching...')).toBeInTheDocument();

		// 3. While B is still loading, user types query C; old A results must NOT reappear during debounce
		await fireEvent.input(input, { target: { value: 'gamma' } });
		await tick();

		expect(screen.queryByText('Alpha One')).not.toBeInTheDocument();
		expect(screen.queryByText('Alpha Two')).not.toBeInTheDocument();
		expect(screen.queryByTestId('quick-switcher-results')).not.toBeInTheDocument();
		expect(input.getAttribute('data-selected-index')).toBe('0');

		// Stale B response arriving during C debounce must also be ignored
		resolveB({
			query: 'beta',
			count: 1,
			results: [{ id: 'b1', kb_name: 'kb1', entry_type: 'note', title: 'Beta Stale', tags: [] }]
		});
		await Promise.resolve();
		await tick();
		expect(screen.queryByText('Beta Stale')).not.toBeInTheDocument();
		expect(screen.queryByTestId('quick-switcher-empty')).not.toBeInTheDocument();

		// After debounce, C loads cleanly
		await vi.advanceTimersByTimeAsync(300);
		await Promise.resolve();
		await tick();
		expect(screen.getByText('Gamma Result')).toBeInTheDocument();
		expect(input.getAttribute('data-selected-index')).toBe('0');
	});
});

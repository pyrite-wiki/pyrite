import { describe, it, expect, vi, afterEach } from 'vitest';
import { tick } from 'svelte';
import { render, screen, cleanup, fireEvent, waitFor } from '@testing-library/svelte';

const mockKbStore = vi.hoisted(() => ({ activeKB: 'test-kb' as string | null }));

// Mock API and kbStore before importing Calendar
vi.mock('$lib/api/client', () => ({
	api: {
		getDailyDates: vi.fn().mockResolvedValue({ dates: [] })
	}
}));

vi.mock('$lib/stores/kbs.svelte', () => ({
	kbStore: mockKbStore
}));

import { api } from '$lib/api/client';
import Calendar from './Calendar.svelte';

afterEach(() => {
	cleanup();
	vi.useRealTimers();
	mockKbStore.activeKB = 'test-kb';
	vi.clearAllMocks();
	vi.mocked(api.getDailyDates).mockResolvedValue({ dates: [] });
});

describe('Calendar', () => {
	it('renders 7 day header letters', () => {
		render(Calendar, { props: { selectedDate: '2026-03-04', onselect: vi.fn() } });
		const headers = ['S', 'M', 'T', 'W', 'T', 'F', 'S'];
		for (const letter of headers) {
			const matches = screen.getAllByText(letter);
			expect(matches.length).toBeGreaterThanOrEqual(1);
		}
		// Specifically, there should be at least 7 single-letter day header elements
		const allHeaders = screen.getAllByText(/^[SMTWF]$/);
		expect(allHeaders.length).toBeGreaterThanOrEqual(7);
	});

	it('displays the current month name in the header', () => {
		render(Calendar, { props: { selectedDate: '2026-03-04', onselect: vi.fn() } });
		expect(screen.getByText('March 2026')).toBeInTheDocument();
	});

	it('previous month button has aria-label "Previous month"', () => {
		render(Calendar, { props: { selectedDate: '2026-03-04', onselect: vi.fn() } });
		expect(screen.getByLabelText('Previous month')).toBeInTheDocument();
	});

	it('next month button has aria-label "Next month"', () => {
		render(Calendar, { props: { selectedDate: '2026-03-04', onselect: vi.fn() } });
		expect(screen.getByLabelText('Next month')).toBeInTheDocument();
	});

	it('clicking previous month button navigates back', async () => {
		vi.useFakeTimers({ toFake: ['Date'] });
		vi.setSystemTime(new Date(2026, 2, 15, 12));
		// Use empty selectedDate so the $effect does not reset the view month
		render(Calendar, { props: { selectedDate: '', onselect: vi.fn() } });
		expect(screen.getByText('March 2026')).toBeInTheDocument();
		await fireEvent.click(screen.getByLabelText('Previous month'));
		await waitFor(() => {
			expect(screen.getByText('February 2026')).toBeInTheDocument();
		});
	});

	it('clicking next month button navigates forward', async () => {
		vi.useFakeTimers({ toFake: ['Date'] });
		vi.setSystemTime(new Date(2026, 2, 15, 12));
		render(Calendar, { props: { selectedDate: '', onselect: vi.fn() } });
		expect(screen.getByText('March 2026')).toBeInTheDocument();
		await fireEvent.click(screen.getByLabelText('Next month'));
		await waitFor(() => {
			expect(screen.getByText('April 2026')).toBeInTheDocument();
		});
	});

	it('from January clicking prev goes to December of previous year', async () => {
		vi.useFakeTimers({ toFake: ['Date'] });
		vi.setSystemTime(new Date(2026, 0, 15, 12));
		render(Calendar, { props: { selectedDate: '', onselect: vi.fn() } });
		expect(screen.getByText('January 2026')).toBeInTheDocument();
		await fireEvent.click(screen.getByLabelText('Previous month'));
		await waitFor(() => {
			expect(screen.getByText('December 2025')).toBeInTheDocument();
		});
	});

	it('from December clicking next goes to January of next year', async () => {
		vi.useFakeTimers({ toFake: ['Date'] });
		vi.setSystemTime(new Date(2026, 11, 15, 12));
		render(Calendar, { props: { selectedDate: '', onselect: vi.fn() } });
		expect(screen.getByText('December 2026')).toBeInTheDocument();
		await fireEvent.click(screen.getByLabelText('Next month'));
		await waitFor(() => {
			expect(screen.getByText('January 2027')).toBeInTheDocument();
		});
	});

	it('navigates cleanly on 2026-12-31 without month-end rollover', async () => {
		vi.useFakeTimers({ toFake: ['Date'] });
		vi.setSystemTime(new Date(2026, 11, 31, 12));
		render(Calendar, { props: { selectedDate: '', onselect: vi.fn() } });
		expect(screen.getByText('December 2026')).toBeInTheDocument();
		await fireEvent.click(screen.getByLabelText('Previous month'));
		await waitFor(() => {
			expect(screen.getByText('November 2026')).toBeInTheDocument();
		});
		await fireEvent.click(screen.getByLabelText('Next month'));
		await waitFor(() => {
			expect(screen.getByText('December 2026')).toBeInTheDocument();
		});
		await fireEvent.click(screen.getByLabelText('Next month'));
		await waitFor(() => {
			expect(screen.getByText('January 2027')).toBeInTheDocument();
		});
	});

	it('navigates cleanly on 2027-01-31 without day-of-month rollover into March', async () => {
		vi.useFakeTimers({ toFake: ['Date'] });
		vi.setSystemTime(new Date(2027, 0, 31, 12));
		render(Calendar, { props: { selectedDate: '', onselect: vi.fn() } });
		expect(screen.getByText('January 2027')).toBeInTheDocument();
		await fireEvent.click(screen.getByLabelText('Next month'));
		await waitFor(() => {
			expect(screen.getByText('February 2027')).toBeInTheDocument();
		});
		await fireEvent.click(screen.getByLabelText('Previous month'));
		await waitFor(() => {
			expect(screen.getByText('January 2027')).toBeInTheDocument();
		});
		await fireEvent.click(screen.getByLabelText('Previous month'));
		await waitFor(() => {
			expect(screen.getByText('December 2026')).toBeInTheDocument();
		});
	});

	it('day buttons render day numbers', () => {
		render(Calendar, { props: { selectedDate: '2026-03-15', onselect: vi.fn() } });
		// Day 15 should be visible as a button
		const buttons = screen.getAllByRole('button');
		const day15 = buttons.find((btn) => btn.textContent?.trim() === '15');
		expect(day15).toBeDefined();
	});

	it('clicking a day button calls onselect', async () => {
		const onselectFn = vi.fn();
		render(Calendar, { props: { selectedDate: '2026-03-15', onselect: onselectFn } });
		const buttons = screen.getAllByRole('button');
		const day20 = buttons.find((btn) => btn.textContent?.trim() === '20');
		expect(day20).toBeDefined();
		await fireEvent.click(day20!);
		expect(onselectFn).toHaveBeenCalled();
		// The argument should be a date string for the 20th
		expect(onselectFn.mock.calls[0][0]).toMatch(/2026-03-20/);
	});

	it('selected date has highlight class bg-blue-600', () => {
		render(Calendar, { props: { selectedDate: '2026-03-15', onselect: vi.fn() } });
		const buttons = screen.getAllByRole('button');
		const day15 = buttons.find((btn) => btn.textContent?.trim() === '15');
		expect(day15).toBeDefined();
		expect(day15!.className).toContain('bg-blue-600');
	});

	it('calendar navigates to selectedDate month', () => {
		render(Calendar, { props: { selectedDate: '2025-06-15', onselect: vi.fn() } });
		expect(screen.getByText('June 2025')).toBeInTheDocument();
	});

	it('renders correct number of day cells (always multiple of 7)', () => {
		const { container } = render(Calendar, {
			props: { selectedDate: '2026-03-15', onselect: vi.fn() }
		});
		// Day grid buttons: all buttons minus the 2 navigation buttons
		const allButtons = container.querySelectorAll('button');
		const navButtons = 2; // prev and next
		const dayButtons = allButtons.length - navButtons;
		expect(dayButtons).toBeGreaterThan(0);
		expect(dayButtons % 7).toBe(0);
	});

	it('non-current-month days have dimmed styling', () => {
		const { container } = render(Calendar, {
			props: { selectedDate: '2026-03-15', onselect: vi.fn() }
		});
		// March 2026 starts on Sunday, so there are no prev-month fillers at the start.
		// But there will be next-month filler days at the end.
		// Get all day buttons (skip first 2 nav buttons)
		const allButtons = Array.from(container.querySelectorAll('button'));
		const dayButtons = allButtons.slice(2);
		// Days in March 2026: 31. March 1 is Sunday (index 0).
		// Total grid = 35 cells. Last 4 are April 1-4 (filler days).
		// Find a filler day - look for buttons after the 31st day of the month
		const fillerDays = dayButtons.filter((btn) => {
			const text = btn.textContent?.trim();
			const cls = btn.className;
			// Filler days have text-zinc-300 (light mode dimmed) and small numbers
			return cls.includes('text-zinc-300');
		});
		expect(fillerDays.length).toBeGreaterThan(0);
		expect(fillerDays[0].className).toContain('text-zinc-300');
	});

	it('allows browsing other months when selectedDate is set and syncs when selectedDate changes', async () => {
		const onselect = vi.fn();
		const { rerender } = render(Calendar, {
			props: { selectedDate: '2026-03-15', onselect }
		});
		expect(screen.getByText('March 2026')).toBeInTheDocument();

		await fireEvent.click(screen.getByLabelText('Previous month'));
		await waitFor(() => {
			expect(screen.getByText('February 2026')).toBeInTheDocument();
		});

		await fireEvent.click(screen.getByLabelText('Next month'));
		await waitFor(() => {
			expect(screen.getByText('March 2026')).toBeInTheDocument();
		});

		await fireEvent.click(screen.getByLabelText('Next month'));
		await waitFor(() => {
			expect(screen.getByText('April 2026')).toBeInTheDocument();
		});

		await rerender({ selectedDate: '2025-11-02', onselect });
		await waitFor(() => {
			expect(screen.getByText('November 2025')).toBeInTheDocument();
		});
	});

	it('ignores stale out-of-order getDailyDates responses during rapid month navigation', async () => {
		let resolveMarch!: (value: { dates: string[] }) => void;
		let resolveApril!: (value: { dates: string[] }) => void;
		const marchPromise = new Promise<{ dates: string[] }>((r) => {
			resolveMarch = r;
		});
		const aprilPromise = new Promise<{ dates: string[] }>((r) => {
			resolveApril = r;
		});

		vi.mocked(api.getDailyDates).mockImplementation((_kb: string, month?: string) => {
			if (month === '2026-03') return marchPromise;
			if (month === '2026-04') return aprilPromise;
			return Promise.resolve({ dates: [] });
		});

		render(Calendar, { props: { selectedDate: '2026-03-15', onselect: vi.fn() } });
		expect(screen.getByText('March 2026')).toBeInTheDocument();

		await fireEvent.click(screen.getByLabelText('Next month'));
		await waitFor(() => {
			expect(screen.getByText('April 2026')).toBeInTheDocument();
		});

		// Resolve newer (April) request before older (March) request
		resolveApril({ dates: ['2026-04-12'] });
		await waitFor(() => {
			const april12 = screen.getByTestId('calendar-day-2026-04-12');
			expect(april12.querySelector('.rounded-full')).not.toBeNull();
		});

		// Now resolve stale March request; it must NOT overwrite April's note dates
		resolveMarch({ dates: ['2026-03-10'] });
		await Promise.resolve();
		await tick();

		const april12 = screen.getByTestId('calendar-day-2026-04-12');
		expect(april12.querySelector('.rounded-full')).not.toBeNull();
	});

	it('clears note indicator dots when activeKB becomes null', async () => {
		vi.mocked(api.getDailyDates).mockResolvedValue({ dates: ['2026-03-10'] });

		render(Calendar, { props: { selectedDate: '2026-03-15', onselect: vi.fn() } });
		await waitFor(() => {
			const mar10 = screen.getByTestId('calendar-day-2026-03-10');
			expect(mar10.querySelector('.rounded-full')).not.toBeNull();
		});

		mockKbStore.activeKB = null;
		await fireEvent.click(screen.getByLabelText('Next month'));
		await fireEvent.click(screen.getByLabelText('Previous month'));

		await waitFor(() => {
			const mar10 = screen.getByTestId('calendar-day-2026-03-10');
			expect(mar10.querySelector('.rounded-full')).toBeNull();
		});
	});

	it('invalidates in-flight getDailyDates fetches when activeKB becomes null', async () => {
		let resolveMarch!: (value: { dates: string[] }) => void;
		const marchPromise = new Promise<{ dates: string[] }>((r) => {
			resolveMarch = r;
		});

		vi.mocked(api.getDailyDates).mockImplementation((_kb: string, month?: string) => {
			if (month === '2026-03') return marchPromise;
			return Promise.resolve({ dates: [] });
		});

		render(Calendar, { props: { selectedDate: '2026-03-15', onselect: vi.fn() } });
		expect(screen.getByText('March 2026')).toBeInTheDocument();

		// Clear activeKB while March's fetch is still in flight, then trigger the effect
		mockKbStore.activeKB = null;
		await fireEvent.click(screen.getByLabelText('Next month'));
		await fireEvent.click(screen.getByLabelText('Previous month'));
		await waitFor(() => {
			expect(screen.getByText('March 2026')).toBeInTheDocument();
		});

		// Resolving the stale pre-clear request must NOT repopulate dots
		resolveMarch({ dates: ['2026-03-10'] });
		await Promise.resolve();
		await tick();

		const mar10 = screen.getByTestId('calendar-day-2026-03-10');
		expect(mar10.querySelector('.rounded-full')).toBeNull();
	});
});

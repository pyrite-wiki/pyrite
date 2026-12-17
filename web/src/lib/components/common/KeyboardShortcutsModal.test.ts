import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/svelte';
import KeyboardShortcutsModal from './KeyboardShortcutsModal.svelte';

afterEach(() => {
	cleanup();
});

describe('KeyboardShortcutsModal', () => {
	it('ignores Escape on window when closed without calling preventDefault or onclose', () => {
		const onclose = vi.fn();
		render(KeyboardShortcutsModal, { props: { open: false, onclose } });

		const event = new KeyboardEvent('keydown', {
			key: 'Escape',
			cancelable: true,
			bubbles: true
		});
		window.dispatchEvent(event);

		expect(event.defaultPrevented).toBe(false);
		expect(onclose).not.toHaveBeenCalled();
	});

	it('calls preventDefault and invokes onclose once on window Escape when open', () => {
		const onclose = vi.fn();
		render(KeyboardShortcutsModal, { props: { open: true, onclose } });

		const event = new KeyboardEvent('keydown', {
			key: 'Escape',
			cancelable: true,
			bubbles: true
		});
		window.dispatchEvent(event);

		expect(event.defaultPrevented).toBe(true);
		expect(onclose).toHaveBeenCalledTimes(1);
	});

	it('invokes onclose only once when Escape is pressed inside the open dialog', () => {
		const onclose = vi.fn();
		render(KeyboardShortcutsModal, { props: { open: true, onclose } });

		const dialog = screen.getByRole('dialog', { name: 'Keyboard shortcuts' });
		const event = new KeyboardEvent('keydown', {
			key: 'Escape',
			cancelable: true,
			bubbles: true
		});
		dialog.dispatchEvent(event);

		expect(event.defaultPrevented).toBe(true);
		expect(onclose).toHaveBeenCalledTimes(1);
	});
});

/** AI chat store: manages chat messages and SSE streaming */

import { api } from '$lib/api/client';
import type { ChatMessage, ChatSourceEntry } from '$lib/api/types';

interface EntryContext {
	id: string;
	kb: string;
	title: string;
}

class AIChatStore {
	messages = $state<ChatMessage[]>([]);
	loading = $state(false);
	error = $state<string | null>(null);
	sources = $state<ChatSourceEntry[]>([]);
	entryContext = $state<EntryContext | null>(null);
	private abortController: AbortController | null = null;

	private processLine(line: string) {
		const trimmed = line.endsWith('\r') ? line.slice(0, -1) : line;
		if (!trimmed.startsWith('data: ')) return;
		const jsonStr = trimmed.slice(6);
		try {
			const event = JSON.parse(jsonStr);
			if (event.type === 'token') {
				const msgs = [...this.messages];
				if (msgs.length === 0) return;
				const last = msgs[msgs.length - 1];
				msgs[msgs.length - 1] = { ...last, content: last.content + event.content };
				this.messages = msgs;
			} else if (event.type === 'sources') {
				this.sources = event.entries ?? [];
			} else if (event.type === 'error') {
				this.error = event.message;
			}
		} catch {
			// skip malformed events
		}
	}

	async send(content: string, kb?: string) {
		// Abort any in-flight stream before starting a new request (#2151).
		this.abortController?.abort();
		const controller = new AbortController();
		this.abortController = controller;

		this.error = null;
		this.sources = [];

		// A turn that ended before its first token (stopped, superseded, or a
		// stream with no tokens) can leave its empty placeholder behind. Drop it
		// so it is neither shown nor sent as history (#2228).
		this.dropEmptyReplies();

		// Add user message
		this.messages = [...this.messages, { role: 'user', content }];
		// Add empty assistant message to stream into
		this.messages = [...this.messages, { role: 'assistant', content: '' }];
		this.loading = true;

		let onAbort: (() => void) | null = null;
		try {
			const body: Record<string, unknown> = {
				messages: this.messages.slice(0, -1) // exclude the empty assistant msg
			};
			if (kb) body.kb = kb;
			if (this.entryContext) {
				body.entry_id = this.entryContext.id;
				if (!kb) body.kb = this.entryContext.kb;
			}

			const res = await api.aiChatStream(body, controller.signal);
			if (this.abortController !== controller || controller.signal.aborted) {
				res.body?.cancel().catch(() => {});
				return;
			}

			const reader = res.body?.getReader();
			if (!reader) throw new Error('No response body');

			onAbort = () => {
				reader.cancel().catch(() => {});
			};
			controller.signal.addEventListener('abort', onAbort, { once: true });

			const decoder = new TextDecoder();
			let buffer = '';

			while (true) {
				const { done, value } = await reader.read();
				if (this.abortController !== controller || controller.signal.aborted) return;
				if (done) break;

				buffer += decoder.decode(value, { stream: true });
				const lines = buffer.split('\n');
				buffer = lines.pop() ?? '';

				for (const line of lines) {
					this.processLine(line);
				}
			}

			if (this.abortController !== controller || controller.signal.aborted) return;
			buffer += decoder.decode();
			if (buffer) {
				for (const line of buffer.split('\n')) {
					this.processLine(line);
				}
			}
		} catch (e) {
			if (controller.signal.aborted || this.abortController !== controller) return;
			if (e instanceof DOMException && e.name === 'AbortError') return;
			this.error = e instanceof Error ? e.message : 'Chat failed';
		} finally {
			if (onAbort) controller.signal.removeEventListener('abort', onAbort);
			// Only the current turn may edit messages here. A superseded turn's
			// placeholder was already dropped by the newer send(), and the last
			// message now belongs to that newer turn (#2228).
			if (this.abortController === controller) {
				this.dropEmptyReplies();
				this.loading = false;
				this.abortController = null;
			}
		}
	}

	/** Remove assistant messages that never received a token. */
	private dropEmptyReplies() {
		if (this.messages.some(isEmptyReply)) {
			this.messages = this.messages.filter((m) => !isEmptyReply(m));
		}
	}

	stop() {
		this.abortController?.abort();
	}

	clear() {
		this.abortController?.abort();
		this.abortController = null;
		this.loading = false;
		this.messages = [];
		this.sources = [];
		this.error = null;
		this.entryContext = null;
	}
}

function isEmptyReply(m: ChatMessage): boolean {
	return m.role === 'assistant' && m.content === '';
}

export const aiChatStore = new AIChatStore();

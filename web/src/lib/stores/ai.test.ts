import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { api } from '$lib/api/client';
import { aiChatStore } from './ai.svelte';

const mockFetch = vi.fn();
vi.stubGlobal('fetch', mockFetch);

const encoder = new TextEncoder();

function streamResponse(chunks: Array<string | Uint8Array>): Response {
	const stream = new ReadableStream<Uint8Array>({
		start(controller) {
			for (const chunk of chunks) {
				controller.enqueue(typeof chunk === 'string' ? encoder.encode(chunk) : chunk);
			}
			controller.close();
		}
	});
	return new Response(stream, { status: 200 });
}

interface ControlledStream {
	response: Response;
	push: (chunk: string) => void;
	close: () => void;
}

function controlledStreamResponse(): ControlledStream {
	let ctrl!: ReadableStreamDefaultController<Uint8Array>;
	const stream = new ReadableStream<Uint8Array>({
		start(controller) {
			ctrl = controller;
		}
	});
	return {
		response: new Response(stream, { status: 200 }),
		push(chunk: string) {
			try {
				ctrl.enqueue(encoder.encode(chunk));
			} catch {
				// stream already cancelled or closed
			}
		},
		close() {
			try {
				ctrl.close();
			} catch {
				// stream already cancelled or closed
			}
		}
	};
}

beforeEach(() => {
	mockFetch.mockReset();
	aiChatStore.clear();
});

afterEach(() => {
	aiChatStore.clear();
	api.onUnauthorized(() => {});
});

describe('AIChatStore (#2151)', () => {
	describe('ApiClient / 401 handling', () => {
		it('fires api.onUnauthorized and sends credentials on a 401 response', async () => {
			const onUnauthorized = vi.fn();
			api.onUnauthorized(onUnauthorized);
			mockFetch.mockResolvedValueOnce(
				new Response(JSON.stringify({ detail: 'Session expired' }), {
					status: 401,
					statusText: 'Unauthorized',
					headers: { 'Content-Type': 'application/json' }
				})
			);

			await aiChatStore.send('Hello');

			expect(onUnauthorized).toHaveBeenCalledTimes(1);
			expect(mockFetch).toHaveBeenCalledWith(
				'/api/ai/chat',
				expect.objectContaining({
					method: 'POST',
					credentials: 'include'
				})
			);
			expect(aiChatStore.error).toContain('Session expired');
			expect(aiChatStore.loading).toBe(false);
			// Empty assistant placeholder should be removed on error
			expect(aiChatStore.messages).toEqual([{ role: 'user', content: 'Hello' }]);
		});

		it('does not fire api.onUnauthorized on non-401 errors', async () => {
			const onUnauthorized = vi.fn();
			api.onUnauthorized(onUnauthorized);
			mockFetch.mockResolvedValueOnce(
				new Response(JSON.stringify({ detail: 'Model unavailable' }), {
					status: 503,
					statusText: 'Service Unavailable',
					headers: { 'Content-Type': 'application/json' }
				})
			);

			await aiChatStore.send('Hello');

			expect(onUnauthorized).not.toHaveBeenCalled();
			expect(aiChatStore.error).toContain('Model unavailable');
			expect(aiChatStore.loading).toBe(false);
		});
	});

	describe('trailing SSE buffer on stream completion', () => {
		it('parses a final data line that has no trailing newline', async () => {
			mockFetch.mockResolvedValueOnce(
				streamResponse([
					'data: {"type":"token","content":"Hello "}\n',
					'data: {"type":"token","content":"world"}'
				])
			);

			await aiChatStore.send('Greet me');

			expect(aiChatStore.error).toBeNull();
			expect(aiChatStore.loading).toBe(false);
			expect(aiChatStore.messages).toEqual([
				{ role: 'user', content: 'Greet me' },
				{ role: 'assistant', content: 'Hello world' }
			]);
		});

		it('parses a trailing sources event without a trailing newline and handles split UTF-8', async () => {
			// Split the 4-byte UTF-8 sequence for 🚀 (F0 9F 9A 80) across two chunks
			const prefix = encoder.encode('data: {"type":"token","content":"Go ');
			const rocket = encoder.encode('🚀');
			const suffix = encoder.encode(
				'"}\ndata: {"type":"sources","entries":[{"id":"e1","kb":"kb","title":"Doc","score":0.9}]}'
			);
			const chunk1 = new Uint8Array(prefix.length + 2);
			chunk1.set(prefix, 0);
			chunk1.set(rocket.slice(0, 2), prefix.length);

			const chunk2 = new Uint8Array(2 + suffix.length);
			chunk2.set(rocket.slice(2), 0);
			chunk2.set(suffix, 2);

			mockFetch.mockResolvedValueOnce(streamResponse([chunk1, chunk2]));

			await aiChatStore.send('Launch');

			expect(aiChatStore.messages[1].content).toBe('Go 🚀');
			expect(aiChatStore.sources).toEqual([{ id: 'e1', kb: 'kb', title: 'Doc', score: 0.9 }]);
		});
	});

	describe('aborting in-flight streams', () => {
		it('aborts the previous stream when send() is called again and ignores late chunks', async () => {
			const stream1 = controlledStreamResponse();
			const stream2 = controlledStreamResponse();
			const signals: AbortSignal[] = [];

			mockFetch.mockImplementation((_url: string, init?: RequestInit) => {
				if (init?.signal) signals.push(init.signal);
				return Promise.resolve(signals.length === 1 ? stream1.response : stream2.response);
			});

			const p1 = aiChatStore.send('first question');
			await vi.waitFor(() => expect(signals).toHaveLength(1));

			const p2 = aiChatStore.send('second question');
			await vi.waitFor(() => expect(signals).toHaveLength(2));

			expect(signals[0].aborted).toBe(true);
			expect(signals[1].aborted).toBe(false);

			// Late chunk on the aborted first stream must not leak into the second answer
			stream1.push('data: {"type":"token","content":"STALE"}\n');
			stream1.close();
			await p1;

			// Second stream is still active, so loading must still be true
			expect(aiChatStore.loading).toBe(true);

			stream2.push('data: {"type":"token","content":"Fresh answer"}\n');
			stream2.close();
			await p2;

			expect(aiChatStore.loading).toBe(false);
			const assistantContents = aiChatStore.messages
				.filter((m) => m.role === 'assistant')
				.map((m) => m.content);
			expect(assistantContents.join('')).not.toContain('STALE');
			expect(aiChatStore.messages[aiChatStore.messages.length - 1]).toEqual({
				role: 'assistant',
				content: 'Fresh answer'
			});
		});

		it('aborts the active stream when clear() is called and ignores late chunks', async () => {
			const stream = controlledStreamResponse();
			let capturedSignal: AbortSignal | undefined;

			mockFetch.mockImplementationOnce((_url: string, init?: RequestInit) => {
				capturedSignal = init?.signal ?? undefined;
				return Promise.resolve(stream.response);
			});

			const sendPromise = aiChatStore.send('question before clear');
			await vi.waitFor(() => expect(capturedSignal).toBeDefined());
			expect(capturedSignal?.aborted).toBe(false);

			aiChatStore.clear();

			expect(capturedSignal?.aborted).toBe(true);
			expect(aiChatStore.messages).toEqual([]);
			expect(aiChatStore.loading).toBe(false);

			// Late chunk arriving after clear() must not populate messages or sources
			stream.push('data: {"type":"token","content":"Ghost token"}\n');
			stream.push('data: {"type":"sources","entries":[{"id":"s1","kb":"kb","title":"S","score":1}]}\n');
			stream.close();
			await sendPromise;

			expect(aiChatStore.messages).toEqual([]);
			expect(aiChatStore.sources).toEqual([]);
			expect(aiChatStore.error).toBeNull();
			expect(aiChatStore.loading).toBe(false);
		});

		it('stops an active stream cleanly via stop()', async () => {
			const stream = controlledStreamResponse();
			let capturedSignal: AbortSignal | undefined;

			mockFetch.mockImplementationOnce((_url: string, init?: RequestInit) => {
				capturedSignal = init?.signal ?? undefined;
				return Promise.resolve(stream.response);
			});

			const sendPromise = aiChatStore.send('long answer');
			await vi.waitFor(() => expect(capturedSignal).toBeDefined());

			stream.push('data: {"type":"token","content":"Partial"}\n');
			await vi.waitFor(() => expect(aiChatStore.messages[1].content).toBe('Partial'));

			aiChatStore.stop();
			expect(capturedSignal?.aborted).toBe(true);

			stream.push('data: {"type":"token","content":" ignored"}\n');
			stream.close();
			await sendPromise;

			expect(aiChatStore.loading).toBe(false);
			expect(aiChatStore.error).toBeNull();
			expect(aiChatStore.messages[1].content).toBe('Partial');
		});
	});
});

describe('empty assistant placeholder (#2228)', () => {
	const isEmptyReply = (m: { role: string; content: string }) =>
		m.role === 'assistant' && m.content === '';

	/** Body of the n-th fetch call, parsed. */
	function sentBody(n: number): { messages: Array<{ role: string; content: string }> } {
		const init = mockFetch.mock.calls[n][1] as RequestInit;
		return JSON.parse(init.body as string);
	}

	/** Start a send() whose stream we control; resolves once fetch was called. */
	async function startControlled(question: string) {
		const stream = controlledStreamResponse();
		const callsBefore = mockFetch.mock.calls.length;
		mockFetch.mockImplementationOnce(() => Promise.resolve(stream.response));
		const done = aiChatStore.send(question);
		await vi.waitFor(() => expect(mockFetch.mock.calls.length).toBe(callsBefore + 1));
		return { stream, done };
	}

	const endings: Array<[string, () => Promise<void>]> = [
		[
			'done, with tokens',
			async () => {
				mockFetch.mockResolvedValueOnce(
					streamResponse(['data: {"type":"token","content":"Hi"}\n'])
				);
				await aiChatStore.send('q');
			}
		],
		[
			'done, zero tokens (server error event only)',
			async () => {
				mockFetch.mockResolvedValueOnce(
					streamResponse(['data: {"type":"error","message":"model down"}\n'])
				);
				await aiChatStore.send('q');
				expect(aiChatStore.error).toBe('model down');
			}
		],
		[
			'thrown error / non-OK response',
			async () => {
				mockFetch.mockResolvedValueOnce(
					new Response(JSON.stringify({ detail: 'boom' }), {
						status: 500,
						headers: { 'Content-Type': 'application/json' }
					})
				);
				await aiChatStore.send('q');
			}
		],
		[
			'stop() before any token',
			async () => {
				const { stream, done } = await startControlled('q');
				aiChatStore.stop();
				stream.close();
				await done;
			}
		],
		[
			'superseded by a new send() before any token',
			async () => {
				const first = await startControlled('first');
				const second = await startControlled('second');
				first.stream.close();
				await first.done;
				second.stream.push('data: {"type":"token","content":"Answer"}\n');
				second.stream.close();
				await second.done;
			}
		],
		[
			'clear()',
			async () => {
				const { stream, done } = await startControlled('q');
				aiChatStore.clear();
				stream.close();
				await done;
			}
		]
	];

	it.each(endings)('leaves no empty assistant message after: %s', async (_name, end) => {
		await end();
		expect(aiChatStore.messages.filter(isEmptyReply)).toEqual([]);
		expect(aiChatStore.loading).toBe(false);
	});

	it('does not send the superseded empty placeholder as history', async () => {
		const first = await startControlled('first');
		const second = await startControlled('second');

		expect(sentBody(1).messages).toEqual([
			{ role: 'user', content: 'first' },
			{ role: 'user', content: 'second' }
		]);

		first.stream.close();
		second.stream.close();
		await Promise.all([first.done, second.done]);
	});

	it("does not remove the newer turn's placeholder when a superseded turn ends", async () => {
		const first = await startControlled('first');
		const second = await startControlled('second');

		// The first turn finishes while the second is still waiting for its first token.
		first.stream.close();
		await first.done;
		expect(aiChatStore.messages[aiChatStore.messages.length - 1]).toEqual({
			role: 'assistant',
			content: ''
		});
		expect(aiChatStore.loading).toBe(true);

		second.stream.push('data: {"type":"token","content":"Fresh"}\n');
		second.stream.close();
		await second.done;
		expect(aiChatStore.messages).toEqual([
			{ role: 'user', content: 'first' },
			{ role: 'user', content: 'second' },
			{ role: 'assistant', content: 'Fresh' }
		]);
	});

	it('keeps partial text after stop()', async () => {
		const { stream, done } = await startControlled('q');
		stream.push('data: {"type":"token","content":"Partial"}\n');
		await vi.waitFor(() => expect(aiChatStore.messages[1].content).toBe('Partial'));
		aiChatStore.stop();
		stream.close();
		await done;
		expect(aiChatStore.messages).toEqual([
			{ role: 'user', content: 'q' },
			{ role: 'assistant', content: 'Partial' }
		]);
	});

	it('keeps partial text when a new send() supersedes the turn', async () => {
		const first = await startControlled('first');
		first.stream.push('data: {"type":"token","content":"Partial"}\n');
		await vi.waitFor(() => expect(aiChatStore.messages[1].content).toBe('Partial'));

		const second = await startControlled('second');
		expect(sentBody(1).messages).toEqual([
			{ role: 'user', content: 'first' },
			{ role: 'assistant', content: 'Partial' },
			{ role: 'user', content: 'second' }
		]);

		first.stream.close();
		second.stream.push('data: {"type":"token","content":"Next"}\n');
		second.stream.close();
		await Promise.all([first.done, second.done]);
		expect(aiChatStore.messages.map((m) => m.content)).toEqual([
			'first',
			'Partial',
			'second',
			'Next'
		]);
	});
});

# Lessons

One per entry, written when learned. Dead ends included.

**L1. The port line in ADR-0058 is too low for a second engine.** Entry files, index, meta and
lock as separate ports describe how the Python engine is built. fes2's write is one operation
that does all four atomically. Asking it for a lock port would mean two processes sharing a lock
protocol, which is a format matter (ADR-0055), not an engine interface.

**L2. Extensions, not surfaces, are what goes around the engine.** The CLI and server make 134
calls on `KBService` and 7 on the DB. Extensions make 24 on `KBService`, 78 on `ctx.db` and 51
through `_raw_conn`. Fixing the plugin context fixes most of invariant 1.

- **The server no longer emits FastAPI's `on_event` deprecation warnings.**
  Startup and shutdown work now runs from one `lifespan` context, in the same
  order as before. Code that added hooks to `app.router.on_startup` or
  `on_shutdown` after `create_app()` will no longer have them run. (#2940)

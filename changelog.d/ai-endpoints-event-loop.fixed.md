- AI provider calls and knowledge-base searches in AI chat and link
  suggestions now run off the server event loop. Chat still streams tokens
  as they arrive, and health checks can respond during AI requests (#2143).
  Anthropic streaming also no longer passes a redundant `stream` argument
  to `messages.stream`.

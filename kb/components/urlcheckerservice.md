---
id: urlcheckerservice
title: URL Checker
type: component
tags:
- core
- qa
kind: service
path: pyrite/services/url_checker.py
owner: core
---

URL liveness checking for entry sources. `URLChecker.collect_urls` gathers source URLs from a KB's entries, `check_url`/`check_urls` check them and return `URLCheckResult` values, and `save_cache`/`load_cache` cache the results. Redirects are followed only to public destinations (`_PublicDestinationRedirects`). The only caller is the CLI command `pyrite qa check-urls` (`pyrite/cli/qa_commands.py`); `qa_service` does not use it.

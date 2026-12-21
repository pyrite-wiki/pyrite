---
id: clipper-service
title: Clipper Service
type: component
kind: service
path: pyrite/services/clipper.py
owner: core
tags:
- core
- service
---

Web clipper service for URL content extraction. `ClipperService.clip_url` fetches a web page, converts the HTML to Markdown via markdownify, and returns a `ClipResult`; it does not create KB entries. The `POST /api/clip` endpoint (`pyrite/server/endpoints/clipper.py`, write tier required) creates the entry from the result and broadcasts `entry_created`. The web page is `web/src/routes/entries/clip/`. Fetches go only to public destinations through a pinned transport, and a response over the size limit raises `ClipperTooLargeError`.

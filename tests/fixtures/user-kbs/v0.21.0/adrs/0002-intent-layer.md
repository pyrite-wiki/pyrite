---
id: adr-0002
title: Intent Layer for KB Schemas
type: adr
status: accepted
tags:
  - schema
---

# Intent Layer for KB Schemas

## Problem

Agents need KB-level guidelines, goals, and rubrics declared alongside types.

## Alternatives

Keep guidelines only in free-form README files.

## Rationale

Declaring intent in `kb.yaml` makes it inspectable by [[kb-service]].

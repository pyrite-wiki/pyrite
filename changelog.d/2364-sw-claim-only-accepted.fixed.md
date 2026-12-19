`pyrite sw claim` and the MCP `sw_claim` start only from `accepted`, the status
`pull-next` offers. A claim on an item in `review` used to move it back to
`in_progress` and replace its assignee; it is now refused like a claim from any
other status, and the item is left unchanged. Sending work back stays with
`sw review -o changes_requested` and `sw transition --reason` (#2364).

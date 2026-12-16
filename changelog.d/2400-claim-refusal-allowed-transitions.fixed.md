The refusal of MCP `sw_claim` no longer lists `in_progress` in its
`allowed_transitions`: a claim cannot make that move. The message names
`sw review -o changes_requested` and `sw transition` with a reason as the way
to send work back from review (#2364).

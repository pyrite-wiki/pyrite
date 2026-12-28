- **Large graphs load faster (#2838).** Pyrite now counts links as it builds
  the graph instead of scanning every edge for each node. A self-loop still
  counts once.

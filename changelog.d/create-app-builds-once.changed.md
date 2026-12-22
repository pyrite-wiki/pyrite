- The REST server answers each request with less work: it no longer re-reads
  every dependency of a route on each request. A process that builds several
  apps resolves their routes once, and an app that is dropped is freed (#2695).

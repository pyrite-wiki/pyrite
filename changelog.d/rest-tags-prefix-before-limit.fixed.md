- **`GET /api/tags` applies the prefix before the limit (#1972).** A tag
  matching the requested prefix can appear even when higher-frequency
  nonmatching tags fill the unfiltered page. Prefix matching is literal
  and case-sensitive.

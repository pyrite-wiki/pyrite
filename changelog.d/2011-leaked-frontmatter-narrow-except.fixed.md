Narrow `leaked_frontmatter_line()` exception handling from broad `Exception` to `(FrontmatterError, ValueError)` so unexpected runtime errors propagate (#2011).

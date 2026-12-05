Narrow `parse_datetime()` exception handling from broad `Exception` to `ValueError` so unexpected runtime errors are not silently swallowed (#2011).

`pyrite db restore` now refuses empty files, corrupt SQLite databases, and SQLite files lacking Pyrite's `schema_version` table before modifying the index (#2270).

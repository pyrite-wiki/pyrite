- **SQLite index migration rollbacks are atomic (#2229).** If a rollback step
  fails, its schema changes are undone and its recorded version stays intact.

# Desktop Data Layout

`DesktopWorkspace(root)` owns exactly four directories below the caller-selected root:

```text
root/
├── staging/<opaque-task-id>/
├── snapshots/<opaque-snapshot-id>/
├── exports/<opaque-snapshot-id>/
└── trash/<opaque-snapshot-id>/
```

Task staging is disposable working space. A publish request must use the
directory returned by `task_staging(task_id)`. The request manifest declares
every evidence file by a validated relative path and its SHA-256. Publication
rejects absolute paths, `.`/`..` path components, symlinks, undeclared files,
missing hashes, and hash mismatches.

Publishing creates `snapshot-manifest.json` with desktop manifest version 1,
the repository, branch, UTC half-open bounds, collection time, dataset
completeness, original raw hashes, analyzer version, raw manifest schema
version, app version, actual budget, and triggered limits. The manifest contains
only whitelisted metadata and relative paths; it does not copy raw API payloads,
authorization headers, tokens, machine paths, or machine identifiers. The
manifest and all evidence files are checked again before `os.replace` moves the
staging directory to a new generated snapshot ID. Existing snapshots are never
overwritten.

`verify_snapshot(id)` is non-destructive. It returns `verified=False` for a
missing, malformed, or byte-tampered evidence file, while leaving the snapshot
available to read. `export_snapshot(id)` exports only a verified snapshot into
the controlled `exports` directory and never overwrites an existing export.
`move_snapshot_to_trash(id)` uses an atomic move into `trash`; deletion is
recoverable and never recursively deletes a caller-provided path.

# Desktop Data Layout

`DesktopWorkspace(root)` owns exactly four directories below the caller-selected root:

```text
root/
├── staging/<opaque-task-id>/
├── snapshots/<opaque-snapshot-id>/
├── exports/<opaque-snapshot-id>/
└── trash/<opaque-snapshot-id>/
```

The workspace root and each managed child must be an ordinary directory, not a
symbolic link or special filesystem entry. The selected root is traversed one
component at a time with no-follow directory opens, and the root plus each
managed child is pinned to its original device/inode identity. Every workspace
mutation, nested export write, cleanup, and final placement is relative to those
checked descriptors; path checks are never the authority for a write. Platforms
without the required descriptor-relative operations and atomic no-replace
rename primitive fail closed instead of using a path-based fallback.

Task staging is disposable working space. A publish request must use the
directory returned by `task_staging(task_id)`. The request manifest declares
every evidence file by a validated relative path and its SHA-256. Publication
rejects absolute paths, `.`/`..` path components, symlinks, special filesystem
entries, undeclared files, missing hashes, and hash mismatches.

Publishing creates `snapshot-manifest.json` with desktop manifest version 1,
the repository, branch, UTC half-open bounds, collection time, dataset
completeness, original raw hashes, analyzer version, raw manifest schema
version, app version, actual budget, and triggered limits. The manifest contains
only whitelisted metadata and relative paths; it does not copy raw API payloads,
authorization headers, tokens, machine paths, or machine identifiers. The
manifest is serialized as standard JSON with non-finite numbers disabled and
created through an exclusive, no-follow descriptor, so a file introduced after
the preflight check is never replaced. The manifest and all evidence files are
checked again before an atomic no-replace move publishes the staging directory
under a new generated snapshot ID.
Existing snapshots are never overwritten. If publication fails, only the
workspace-generated manifest or temporary artifacts are removed; evidence
files remain in staging for a retry.

`verify_snapshot(id)` is non-destructive. It returns `verified=False` for a
missing, malformed, invalid-UTF-8, structurally invalid, or byte-tampered
manifest or evidence file, while leaving the snapshot available to read. JSON
objects with duplicate keys at any depth, non-standard numeric constants, and
non-finite numeric values are invalid.

Task 3 directory export contains `snapshot-manifest.json` plus every and only
the evidence files declared by that manifest. Export reads those entries and
creates all destination directories and files through checked no-follow
descriptors, checks hashes while copying, verifies the completed temporary
export, and then atomically places it in the controlled `exports` directory
without overwriting an existing destination. It excludes
database rows, application or diagnostic logs, workspace roots, unrelated
files, authorization headers, credentials, tokens, machine identifiers, and
absolute machine paths. ZIP archive packaging is deferred to Task 7 and is not
part of this directory-export contract.

`move_snapshot_to_trash(id)` uses an atomic no-replace move into `trash`;
deletion is recoverable and never recursively deletes a caller-provided path.

# Desktop Data Layout

> Current implementation contract for the controlled desktop evidence workspace.
> Product status and near-term scope are maintained in `docs/next-iteration.md`.

`DesktopWorkspace(root)` owns exactly four directories below the caller-selected root:

```text
root/
├── staging/<opaque-task-id>/
├── snapshots/<opaque-snapshot-id>/
├── exports/
│   ├── <opaque-snapshot-id>/
│   └── <opaque-snapshot-id>-<random-id>.zip
└── trash/<opaque-snapshot-id>-<UTC timestamp>/
```

The workspace root and each managed child must be an ordinary directory, not a
symbolic link or special filesystem entry. The selected root is traversed one
component at a time with no-follow directory opens, and the root plus each
managed child is pinned to its original device/inode identity. Every workspace
mutation, nested export write, cleanup, and final placement is relative to those
checked descriptors; path checks are never the authority for a write. Platforms
without the required descriptor-relative operations and atomic no-replace
rename primitive, including descriptor-based permission changes, fail closed
instead of using a path-based fallback. Callers should use
`DesktopWorkspace(...)` as a context manager or call its idempotent `close()`;
`__del__` is only a fallback for releasing the pinned descriptors.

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
the preflight check is never replaced. Its one accepted physical encoding is
UTF-8 JSON with keys sorted at every object depth, non-ASCII text represented by
standard JSON escapes, compact `,` and `:` separators, no insignificant
whitespace, and no trailing newline. `manifest_sha256` hashes that same canonical
encoding with the `manifest_sha256` field omitted.

After the initial verification, publication recursively clears every write bit
from ordinary files and directories through pinned descriptors and performs a
fresh manifest read, inventory, and evidence-hash verification immediately at
the commit boundary. Regular evidence files with more than one hard link are
rejected so sealing cannot change an inode also named outside the controlled
tree. On macOS, whose rename primitive rejects a write-disabled source
directory, only the sealed root is changed for the rename syscall to an
owner-write/no-search mode; normal path and descriptor traversal remains blocked,
all descendants stay read-only, and the pinned root descriptor restores the
read-only mode immediately after rename. Existing snapshots are never
overwritten. A successful atomic rename is the commit point and is not rolled
back because of a later path or managed-root identity failure. Before that point,
a failed publication restores owner access to staging, removes only the
workspace-generated manifest or temporary artifact, and leaves evidence files
available for retry.

This permission sealing is a controlled normal-process integrity barrier. It
does not claim protection from an active malicious process running as the same
user that deliberately restores permissions or retains and writes through an
already-open writable descriptor.

`verify_snapshot(id)` is non-destructive. It returns `verified=False` for a
missing, malformed, invalid-UTF-8, structurally invalid, noncanonical, or
byte-tampered manifest or evidence file, while leaving the snapshot available
to read. Equivalent JSON object forms with changed whitespace, key order, or
escaping are rejected because their physical bytes are not the canonical
encoding. JSON objects with duplicate keys at any depth, non-standard numeric
constants, and non-finite numeric values are invalid.

The controlled directory export contains `snapshot-manifest.json` plus every
and only the evidence files declared by that manifest. Export reads those
entries and creates all destination directories and files through checked no-follow
descriptors, checks hashes while copying, verifies the completed temporary
export, recursively finalizes the temporary tree read-only, and performs one
more descriptor-based manifest, inventory, and evidence verification immediately
before atomically placing it in the controlled `exports` directory without
overwriting an existing destination. Invalid temporary trees are cleaned through
pinned descriptors. A successful rename is the export commit point and its path
is returned without a post-commit rollback. It excludes
database rows, application or diagnostic logs, workspace roots, unrelated
files, authorization headers, credentials, tokens, machine identifiers, and
absolute machine paths. `export_snapshot_archive(id)` builds a ZIP only from
that verified controlled export, rechecks the allowed inventory, and atomically
places the archive under `exports` without accepting a caller-provided path.

`move_snapshot_to_timestamped_trash(id)` uses an atomic no-replace move into
`trash`; deletion is recoverable and never recursively deletes a caller-provided
path. If removing the SQLite index fails, the snapshot service restores that
exact timestamped entry instead of guessing a path.

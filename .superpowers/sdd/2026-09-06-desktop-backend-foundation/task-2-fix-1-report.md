# Task 2 Fix Report

Date: 2026-09-06
Base commit: `e6450ceecd426fb92490bd17f1f630df321342d4`

## Modification Summary

- Changed `TaskEvent` from lifecycle `state` to an explicit fact-execution `phase` contract.
- Allowed the planned phases: `validating`, `running`, `collecting`, `collected`, `analyzing`, `publishing`, `completed`, `partial`, `failed`, `cancelled`, and `interrupted`.
- Added rejection of unknown phases with `InputError`.
- Added canonical lowercase UUID4 validation for explicit `TaskRecord.id` and `SnapshotRecord.id` values while preserving generated UUID4 defaults.
- Added regressions for the exact 24-calendar-month boundary, leap-day/month-end calendar clamping, invalid budget choices, phase construction/rejection, and invalid record IDs.
- No SQLite, SSE, worker, filesystem, API, frontend, Tauri, or unrelated application changes were made.

## RED Evidence

After adding the regression tests and correcting the inclusive `to_date` fixture to match the existing exclusive-end normalization, the focused test command produced:

```text
7 failed, 16 passed
```

The failures were the expected current-contract failures: `TaskEvent` rejected the `phase` constructor keyword, and explicit non-canonical/non-UUID4 record IDs were accepted.

## GREEN Evidence

The focused tests passed after the minimal implementation:

```text
23 passed in 0.02s
```

## Required Verification

1. `/tmp/repobrief-desktop-backend-foundation-py314/bin/python -m pytest tests/test_desktop_models.py -q`
   Result: `23 passed in 0.02s`
2. `/tmp/repobrief-desktop-backend-foundation-py314/bin/python -m pytest tests/test_desktop_models.py tests/test_application.py -q`
   Result: `34 passed in 0.05s`
3. `/tmp/repobrief-desktop-backend-foundation-py314/bin/python -m ruff check repobrief/application/desktop/models.py tests/test_desktop_models.py`
   Result: `All checks passed!`
4. `/tmp/repobrief-desktop-backend-foundation-py314/bin/python -m pytest -q`
   Result: `154 passed in 3.16s`
5. `/tmp/repobrief-desktop-backend-foundation-py314/bin/python -m ruff format --check repobrief/application/desktop/models.py tests/test_desktop_models.py`
   Result: `2 files already formatted`

## Changed Files

- `repobrief/application/desktop/models.py`
- `tests/test_desktop_models.py`
- `.superpowers/sdd/2026-09-06-desktop-backend-foundation/task-2-fix-1-report.md`

## Self-Review

- `TaskRecord` and `SnapshotRecord` still generate UUID4 IDs by default and accept only canonical UUID4 strings when explicitly rehydrated.
- `TaskEvent` is immutable and contains no lifecycle state substitution or persistence/runtime implementation.
- Calendar-range validation continues to compare the normalized UTC exclusive end against `add_calendar_months(start, 24)`, including clamp behavior.
- The final diff is limited to the requested DTO/test changes and this required report.

## Risks / Open Items

- No downstream Task 4 implementation exists in this task, so integration is covered at the DTO construction-contract level only.
- `TaskEvent.task_id` remains a logical task reference and is intentionally not treated as a record ID; the UUID4 restriction applies to `TaskRecord.id` and `SnapshotRecord.id` as requested.

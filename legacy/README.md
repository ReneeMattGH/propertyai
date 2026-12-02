# Legacy code (moved, not deleted)

Moved here on 2026-12-02 by the Electron admin migration (Phase 1).

| Directory | Was | Why it is legacy |
|---|---|---|
| `legacy/backend/` | `propertyai/backend/` | Old FastAPI + Alembic API (port 8000) with its own Supabase service-role config. Nothing in WorldSmith or propertyai imports it, `render.yaml` and `scripts/start-creston.ps1` never start it. |
| `legacy/reconstruction/` | `propertyai/reconstruction/` | Photo/COLMAP video reconstruction prototype. Only imports its own siblings; nothing references it. |

Evidence: AUDIT.md section 4 (WorldSmith root). `legacy/backend/venv/` is a
committed virtualenv (10,581 files); it is kept as-is.

To restore either directory: `git mv legacy/backend backend` (or
`legacy/reconstruction reconstruction`). Delete only after a release has run
without them and someone has checked the deployed environments too.

`propertyai/backend/.env` (gitignored, on the laptop) was not moved or read.

Status: index only. Each audit lives in its own folder; there are no loose audit files at this level.

# Audits

| Folder | Contents |
| --- | --- |
| `codebase-f9f0769f/` | Codebase audit of `main` at `f9f0769f` (2026-11-30): `audit/CODEBASE_AUDIT_REPORT.md` and its independent review `audit_review/AUDIT_REVIEW.md`. |
| `sha-f96eb5ca/` | Narrative audit at baseline `f96eb5ca` (`audit/`, with docx and pdf), its review (`audit_review/`), and the aggregate dataset `findings_all.json` with the provenance record `README.md`. |
| `marina-wave1/` | Marina wave 1 review notes (`source/`) and the master bug list. |

Findings are triaged in the root `TODO.md` and the remediation register in `docs/remediation/README.md`. Audit paths and line numbers are baseline-relative; revalidate a finding against the current tree before treating it as a live defect.

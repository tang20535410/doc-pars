# Changelog

## Unreleased — audit hardening
- Protect preview and processed assets with API authentication when configured.
- Harden file and ZIP path boundaries; stream uploads and downloads with size limits.
- Save UDM atomically; retain review flags and export repaired Markdown.
- Improve SQLite connection handling and serialize enqueue operations within a process.
- Bound Office parsing and AI repair workload; improve temporary image handling.
- Sanitize preview HTML and fail closed if the sanitizer is unavailable.
- Improve portable startup, listener checks, batch registration and quality refresh.
- Add bilingual documentation, four regression tests, Python/JavaScript checks and dependency auditing.

Verification: see AUDIT_REPORT.md. External provider integration and production readiness are not yet validated.

# Repository workflow

- After completing user-requested code or documentation changes, run the relevant checks, commit the intended source files, and push to `origin/main` without asking again.
- Use the Git proxy configured for the Codex environment. Check the current Git proxy setting instead of hardcoding an address.
- Keep `input_file/`, `data/`, `output_file/`, generated test files, and local runtime dependencies out of Git. Review staged files before every public push.
- If authentication, network access, or branch rules prevent a push, report the exact blocker and leave the local commit intact.

## Department portal access

- Department members can maintain plans. Renaming an existing model or retiring the entire model requires model administration, checked for the authenticated employee in the private runtime allowlist.
- Keep trusted identity for audit, same-origin/proxy validation, and the department access boundary. AllowWrites/allow_writes is a service-wide maintenance switch, not a user role.
- Do not apply IIS/security configuration or deploy automatically. Portal preview uses the configured persistent database by default; saved changes survive restart. Only explicit --snapshot testing uses an isolated copy without writing back to original business data. Server-side maintenance workbooks are legacy files; current plan Excel edits go through page export/import.

- Do not show a full-width current-user or permission-success banner during normal portal use. Keep audit identity internally; show service-access problems only when needed.

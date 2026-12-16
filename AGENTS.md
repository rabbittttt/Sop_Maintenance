# Repository workflow

- After completing user-requested code or documentation changes, run the relevant checks, commit the intended source files, and push to `origin/main` without asking again.
- Use the Git proxy configured for the Codex environment. Check the current Git proxy setting instead of hardcoding an address.
- Keep `input_file/`, `data/`, `output_file/`, generated test files, and local runtime dependencies out of Git. Review staged files before every public push.
- If authentication, network access, or branch rules prevent a push, report the exact blocker and leave the local commit intact.

## Department portal access

- Department members can maintain plans. Renaming an existing model or retiring the entire model requires model administration, checked against the verified gateway and frame identities. The workbench supplies the current administrator role on each authenticated request. Local lists and release defaults no longer grant this role.
- Keep trusted identity for audit, same-origin/proxy validation, and the department access boundary. AllowWrites/allow_writes is a service-wide maintenance switch, not a user role.
- Do not apply IIS/security configuration or deploy automatically. Portal preview uses the configured persistent database by default; saved changes survive restart. Only explicit --snapshot testing uses an isolated copy without writing back to original business data. Server-side maintenance workbooks are legacy files; current plan Excel edits go through page export/import.

- Do not show a full-width current-user or permission-success banner during normal portal use. Keep audit identity internally; show service-access problems only when needed.

## GitHub 同步完成条件

本次修改（含文档和配置）通过相应验证后，只提交本任务应纳入版本控制的文件，并推送到当前分支配置的 GitHub 上游。结束任务前逐个核对本次涉及的仓库：用 git ls-remote 查询实际上游分支，确认远端包含本次提交。仅有本地提交或工作区干净不能作为已同步的依据。同步失败时保留本地提交，并报告仓库、提交号和原因。

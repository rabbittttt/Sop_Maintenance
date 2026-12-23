# 项目协作约定

## GitHub 自动同步

- 用户要求的源码、配置、测试或文档修改通过相关验证后，审查暂存内容，自动提交本次改动并推送到当前分支的 GitHub 上游（当前为 `origin/main`），无需逐次询问。
- 保留无关改动。`input_file/`、`data/`、`output_file/`、生成的测试文件和本地运行依赖不得提交到公开仓库。
- Git 网络操作沿用目标远端当前生效的代理，先核对配置来源，不写死地址、不清空代理或绕过代理直连。
- 推送后用 `git ls-remote` 核对实际 GitHub 上游分支包含本次提交。同步受阻时保留本地提交，报告仓库、提交号和原因。

## Department portal access

- Department members can maintain plans. Renaming an existing model or retiring the entire model requires model administration, checked against the verified gateway and frame identities. The workbench supplies the current administrator role on each authenticated request. Local lists and release defaults no longer grant this role.
- Keep trusted identity for audit, same-origin/proxy validation, and the department access boundary. AllowWrites/allow_writes is a service-wide maintenance switch, not a user role.
- Do not apply IIS/security configuration or deploy automatically. Portal preview uses the configured persistent database by default; saved changes survive restart. Only explicit --snapshot testing uses an isolated copy without writing back to original business data. Server-side maintenance workbooks are legacy files; current plan Excel edits go through page export/import.

- Do not show a full-width current-user or permission-success banner during normal portal use. Keep audit identity internally; show service-access problems only when needed.

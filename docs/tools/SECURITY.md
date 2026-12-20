# Tool Fabric Security Model

- **Permission classes:** `read_only`, `local_dev`, `external_request`, `file_mutation`, `command_exec`, `git_integration`, `credential_ops`.
- **Inference-worker sandbox:** `INFERENCE_WORKER` callers are unconditionally denied `command_exec`, `file_mutation`, and `credential_ops` (even if `approved_actions` is populated). They may propose patches (`submit_patch_proposal`) or request reviews (`request_code_review`).
- **Approval gating:** `file_mutation`, `command_exec`, and `git_integration` require explicit scoped approval in `ToolCallContext.approved_actions`.
- **Credential isolation:** `credential_ops` is limited to `ORCHESTRATOR` and `CLI` callers.
- **FREE_ONLY default:** `PAID_METERED` and `UNKNOWN` tools are denied unless `allow_paid_tools=True` and within `max_cost_usd`. Zero paid spend by default.
- **Path & secret hygiene:** `SharedDevToolService` and `CodeIntelligenceService` enforce project-root containment via `normalize_project_path()` and exclude `.venv`, `.git`, `node_modules`, `.env*`, `.pem`, `.key`, `.db`, and `.lbdb`.
- **Redaction & audit:** `ToolResultNormalizer` and `ToolAuditService` redact secrets via `SecretRedactor` before returning text or persisting to `audit_logs`.

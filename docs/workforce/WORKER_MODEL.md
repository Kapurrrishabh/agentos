# Workforce Worker Model

`WorkforceManager` (`backend/app/workforce/manager.py`) manages 12 specialised roles mapped to capability tiers (not hardcoded provider names):

- **Senior coding agents:** `senior_architect`, `backend_developer`, `frontend_developer`, `database_engineer`, `devops_engineer`, `security_reviewer`, `code_reviewer`
- **Inference workers:** `test_engineer`, `research_analyst`, `documentation_writer`, `code_analysis_worker`, `general_inference_worker`

Every worker corresponds to real persisted SQLite records (`Agent`, `Session`, `Task`, `Artifact`, `AuditLog`) and supports create, assign, reassign, inspect, pause, resume, cancel, terminate, message exchange, and `WorkerOutputValidator` quality gating.

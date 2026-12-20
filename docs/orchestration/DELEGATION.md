# Hierarchical Role-Based Delegation

`IntelligentTaskAllocator` (`backend/app/orchestration/roles.py`) routes tasks across 9 roles (capability profiles, not hardcoded provider names):

| Role | Tier | Typical Task |
| --- | --- | --- |
| `chief_orchestrator` | `deterministic_tool` | Overhead-saving direct lookups |
| `senior_architect` | `senior_coding_agent` | System architecture + review |
| `senior_implementation` | `senior_coding_agent` | File mutation, complex/security implementation |
| `senior_reviewer` | `senior_coding_agent` | Independent diff review |
| `research_worker` | `inference_worker` | Simple research via ToolBroker |
| `code_analysis_worker` | `inference_worker` | Code explanation via LadybugDB graph |
| `documentation_worker` | `inference_worker` | Doc summaries via PageRetriever |
| `test_generation_worker` | `inference_worker` | Test generation + mandatory real test run |
| `general_inference_worker` | `inference_worker` | Bounded routine tasks |

Autonomous file mutation and high-risk security work never go to small text-only inference workers. Mechanical lookups skip delegation whenever orchestration overhead exceeds direct execution cost.

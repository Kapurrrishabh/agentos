"""Roles whose result is text. They read, and never get write access or a branch to merge."""

REVIEWER_ROLES = frozenset({"code_reviewer", "security_reviewer"})
READ_ONLY_ROLES = frozenset(
    {
        "code_analysis_worker",
        "code_reviewer",
        "general_inference_worker",
        "research_analyst",
        "security_reviewer",
        "senior_architect",
    }
)
# Agents that AgentOS lets only read. They can lead a change all the same: they answer with exact
# edits, and AgentOS checks and applies them like those of a free model.
WORKS_BY_PATCH = frozenset({"codex"})

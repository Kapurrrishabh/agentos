"""Roles whose result is text. They read, and never get write access or a branch to merge."""

REVIEWER_ROLES = frozenset({"code_reviewer", "security_reviewer"})
READ_ONLY_ROLES = frozenset(
    {
        "code_analysis_worker",
        "code_reviewer",
        "research_analyst",
        "security_reviewer",
        "senior_architect",
    }
)

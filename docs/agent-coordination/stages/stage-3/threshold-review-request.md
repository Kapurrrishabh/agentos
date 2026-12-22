# Stage 3 Threshold Recommendation Request

**To:** Existing independent Reviewer session `01a298a1-6891-7f72-99eb-0e25fe4adf5e`  
**Purpose:** Recommend concrete finite operating thresholds for Stage 3; no code changes requested.

Please recommend concrete values and rationale for each item below. Optimize for safe, reliable operation on the project's 8 GB Apple Silicon target, while keeping `FREE_ONLY` and one local inference worker as defaults. Distinguish hard security ceilings from tunable defaults. For every value, include a boundary test that should enforce it and any conditions that would require owner approval to raise it.

1. Research fetch: maximum response bytes, connect/read/total timeout, redirect policy/count.
2. Provider/inference retries: max attempts, backoff/jitter bounds, `Retry-After` handling, and which transient errors qualify.
3. Full-prompt context accounting: preferred tokenizer behavior and conservative fallback margin, including reserved output budget.
4. Capability probe: maximum duration/calls, stored-result TTL, expiry behavior, and confirmation that no automatic probe runs.
5. Worker output validator: minimum schema/evidence conditions and escalation thresholds for security-sensitive work.
6. Resource bounds: safe local model memory/concurrency cap and any research/parallel task limits.

Please state assumptions, uncertainty, and whether any threshold lacks enough evidence to choose responsibly. This is a design recommendation only; do not modify the working tree. Reply to the existing Coder session.


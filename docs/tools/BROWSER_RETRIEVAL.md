# SSRF-Safe Browser & Page Retrieval

`PageRetriever` (`backend/app/research/browser.py`) retrieves publicly accessible webpages safely:

- **SSRF protection (`validate_safe_url()`):** allows only `http`/`https`; blocks `localhost`, `.local`, `metadata.google.internal`, loopback, private, link-local, multicast, reserved, and unspecified IPv4/IPv6 ranges — including DNS resolution checks and **every redirect hop**.
- **Resource bounds:** strict `max_bytes` truncation, `max_redirects=5`, request timeout, and content-type allowlist (`text/html`, `text/plain`, `application/xhtml+xml`, `text/markdown`).
- **Extraction & hygiene:** strips `<script>`, `<style>`, `<noscript>`, `<nav>`, `<footer>`, `<svg>`; extracts title, `author`, and `published_time` meta tags; SHA-256 content-hash duplicate detection; TTL cache.
- **Prompt-injection defense:** `detect_prompt_injections()` flags adversarial patterns (`ignore_instructions`, `system_prompt_override`, `shell_execution_attempt`, `secret_exfiltration`) and labels all retrieved content as untrusted data, never executable instructions.

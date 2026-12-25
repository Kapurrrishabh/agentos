# Adaptive Resource Management

`AdaptiveResourceManager` (`backend/app/core/resources.py`) separates four execution categories (`local_ollama`, `hosted_inference`, `coding_agent`, `browser_search`) and monitors macOS free memory (`vm_stat`), process RSS (`ru_maxrss`), 1-minute CPU load, loaded Ollama models, active provider/model/project slots, queue depth, and rate-limit cooldowns.

Conservative 8 GB Mac defaults (configurable, NOT permanent caps):
- `max_coding_agents = 3` since 2026-12-25, before that `1`. They run in windows of their own, and one account can have a session in each of them. A further agent begins only with 1,024 MB of memory free, and 256 MB more for each one that began a moment ago, because its memory does not show yet. A step for which there is no room waits up to 15 minutes in the terminal and then begins by itself. `AGENTOS_CODING_AGENTS=1` goes back to one.
- `max_local_ollama_workers = 1`
- `max_loaded_ollama_models = 1`
- `min_free_memory_mb = 512`, `pressure_memory_mb = 768`

Under memory pressure, local concurrency is reduced and idle Ollama model unloads (`unload_ollama_models`) are requested.

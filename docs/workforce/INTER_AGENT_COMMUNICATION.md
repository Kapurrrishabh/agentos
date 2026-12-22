# Inter-Agent Communication

All worker communication reuses the existing SQLite `Message` table and `MessageService` (no duplicate message bus). Every message records sender/recipient sessions, task ID, parent task ID, message type, delivery state, retry metadata, and structured payload/artifact references. Full chat histories are never broadcast across workers. All worker outputs pass `WorkerOutputValidator` before acceptance by the parent task or Chief Orchestrator.

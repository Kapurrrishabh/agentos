from sqlalchemy.orm import Session

from app.database.models import Session as SessionRow


class SessionService:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create(
        self,
        *,
        agent_id: str,
        provider_id: str,
        project_id: str,
        task_id: str | None = None,
        provider_session_id: str | None = None,
    ) -> SessionRow:
        session = SessionRow(
            agent_id=agent_id,
            provider_id=provider_id,
            provider_session_id=provider_session_id,
            project_id=project_id,
            task_id=task_id,
        )
        self.db.add(session)
        self.db.commit()
        self.db.refresh(session)
        return session

    def get(self, session_id: str) -> SessionRow | None:
        return self.db.get(SessionRow, session_id)

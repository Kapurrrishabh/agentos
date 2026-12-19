from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.models import Agent, Base, Project, Provider
from app.database.models import Session as SessionRow


def test_session_internal_id_is_stable(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    db.add_all(
        [
            Project(id="project-1", name="P", root_path="/tmp"),
            Provider(id="provider-1", provider_type="mock-a", display_name="Mock A"),
            Agent(id="agent-1", logical_role="implementer", display_name="Impl"),
        ]
    )
    db.commit()
    session = SessionRow(
        agent_id="agent-1",
        provider_id="provider-1",
        provider_session_id="provider-session-1",
        project_id="project-1",
        status="created",
    )
    db.add(session)
    db.commit()
    internal_id = session.id
    db.expunge_all()
    restored = db.get(SessionRow, internal_id)
    assert restored is not None
    assert restored.id == internal_id
    assert restored.provider_session_id == "provider-session-1"

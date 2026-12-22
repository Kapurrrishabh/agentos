import json
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core.liveness import is_owner_alive, process_token
from app.database.models import AuditLog, Message, Provider, Task
from app.database.models import Session as SessionRow
from app.providers.manager import ProviderManager
from app.security.redaction import SecretRedactor


class MessageService:
    def __init__(self, db: Session) -> None:
        self.db = db

    def send(
        self,
        *,
        project_id: str,
        task_id: str | None,
        from_session_id: str,
        to_session_id: str,
        message_type: str,
        payload: dict[str, object],
    ) -> Message:
        sender = self.db.get(SessionRow, from_session_id)
        if sender is None:
            raise ValueError("Sender session not found")
        recipient = self.db.get(SessionRow, to_session_id)
        if recipient is None:
            raise ValueError("Recipient session not found")
        if sender.project_id != project_id or recipient.project_id != project_id:
            raise ValueError("Message sessions must belong to the requested project")
        if task_id is not None:
            task = self.db.get(Task, task_id)
            if task is None or task.project_id != project_id:
                raise ValueError("Message task must belong to the requested project")
        message = Message(
            project_id=project_id,
            task_id=task_id,
            from_session_id=from_session_id,
            to_session_id=to_session_id,
            message_type=message_type,
            payload_json=payload,
            delivery_status="pending",
        )
        self.db.add(message)
        self.db.commit()
        self.db.refresh(message)
        return message

    def mark_delivered(self, message: Message) -> Message:
        if message.delivery_status not in {"pending", "delivering"}:
            return message
        message.delivery_status = "delivered"
        message.delivered_at = datetime.now(UTC)
        self.db.add(message)
        self.db.commit()
        self.db.refresh(message)
        return message

    def acknowledge(
        self,
        message_id: str,
        *,
        from_session_id: str,
        payload: dict[str, object],
    ) -> Message:
        message = self.db.get(Message, message_id)
        if message is None:
            raise ValueError("Message not found")
        if message.to_session_id != from_session_id:
            raise PermissionError("Only the addressed session can acknowledge this message")
        if message.delivery_status == "acknowledged":
            response = (
                self.db.query(Message)
                .filter(Message.reply_to_message_id == message.id)
                .one_or_none()
            )
            if response is None:
                raise RuntimeError("Acknowledged message has no persisted response")
            return response
        if message.delivery_status != "delivered":
            raise ValueError("Message must be delivered before it can be acknowledged")

        response = Message(
            project_id=message.project_id,
            task_id=message.task_id,
            from_session_id=message.to_session_id,
            to_session_id=message.from_session_id,
            message_type="response",
            payload_json=payload,
            reply_to_message_id=message.id,
            delivery_status="pending",
        )
        message.delivery_status = "acknowledged"
        self.db.add_all([message, response])
        self.db.commit()
        self.db.refresh(response)
        return response

    def recover_interrupted(self) -> int:
        """Requeue messages whose delivering process has gone away."""
        stuck = self.db.query(Message).filter(Message.delivery_status == "delivering").all()
        recovered = 0
        for message in stuck:
            owner = (message.last_delivery_error or "").removeprefix("owner:")
            if is_owner_alive(owner):
                continue
            message.delivery_status = "pending"
            message.last_delivery_error = "Delivery was interrupted and will be retried"
            recovered += 1
        if recovered:
            self.db.commit()
        return recovered

    def pending(self, *, limit: int = 100) -> list[Message]:
        if limit < 1:
            raise ValueError("Message queue limit must be positive")
        return (
            self.db.query(Message)
            .filter(Message.delivery_status == "pending")
            .order_by(Message.created_at.asc(), Message.id.asc())
            .limit(limit)
            .all()
        )

    async def deliver_pending(
        self,
        *,
        provider_manager: ProviderManager | None = None,
        limit: int = 100,
    ) -> dict[str, list[str]]:
        summary = {"delivered": [], "blocked": [], "failed": []}
        for message in self.pending(limit=limit):
            try:
                response = await self.deliver(
                    message.id,
                    provider_manager=provider_manager,
                )
            except Exception:
                summary["failed"].append(message.id)
            else:
                summary["blocked" if response is None else "delivered"].append(message.id)
        return summary

    async def deliver(
        self,
        message_id: str,
        *,
        provider_manager: ProviderManager | None = None,
        max_attempts: int = 3,
    ) -> Message | None:
        message = self.db.get(Message, message_id)
        if message is None:
            raise ValueError("Message not found")
        if message.delivery_status != "pending":
            raise ValueError(f"Message is not pending delivery: {message.delivery_status}")
        recipient = self.db.get(SessionRow, message.to_session_id)
        if recipient is None:
            raise ValueError("Recipient session not found")
        if recipient.status == "blocked":
            message.delivery_status = "blocked"
            message.last_delivery_error = "Recipient session is blocked"
            self.db.add(
                AuditLog(
                    actor_type="system",
                    action="message_delivery_blocked",
                    resource_type="message",
                    resource_id=message.id,
                    result="blocked",
                    metadata_json={
                        "sender_session_id": message.from_session_id,
                        "recipient_session_id": recipient.id,
                    },
                )
            )
            self.db.commit()
            return None
        provider = self.db.get(Provider, recipient.provider_id)
        if provider is None or not recipient.provider_session_id:
            raise ValueError("Recipient provider session is unavailable")

        manager = provider_manager or ProviderManager()
        adapter = manager.get(provider.provider_type)
        # Atomic conditional claim ensures concurrent deliver() calls cannot double-deliver.
        from sqlalchemy import update

        claim = self.db.execute(
            update(Message)
            .where(Message.id == message.id, Message.delivery_status == "pending")
            .values(delivery_status="delivering", last_delivery_error=f"owner:{process_token()}")
        )
        if claim.rowcount != 1:
            self.db.rollback()
            self.db.expire(message)
            raise ValueError(
                f"Message {message.id} is already being delivered or not pending"
            )
        self.db.commit()
        self.db.refresh(message)
        try:
            await adapter.resume_session(recipient.provider_session_id)
            result = await adapter.send_message(
                recipient.provider_session_id,
                self._context_packet(message),
            )
        except Exception as exc:
            message.retry_count += 1
            message.last_delivery_error = SecretRedactor().redact_text(str(exc))
            message.delivery_status = "pending" if message.retry_count < max_attempts else "failed"
            self.db.add(message)
            self.db.commit()
            raise

        message.last_delivery_error = None
        delivered = self.mark_delivered(message)
        if message.message_type == "response":
            return delivered
        return self.acknowledge(
            message.id,
            from_session_id=recipient.id,
            payload={"response": result.output},
        )

    @staticmethod
    def _context_packet(message: Message) -> str:
        return "AgentOS message:\n" + json.dumps(
            {
                "message_id": message.id,
                "message_type": message.message_type,
                "task_id": message.task_id,
                "payload": message.payload_json,
            },
            sort_keys=True,
        )

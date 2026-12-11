import json

from sqlalchemy.orm import Session

from .models import AuditLog, User


def record_audit(
    db: Session,
    *,
    action: str,
    entity: str,
    entity_id: str | int = "",
    actor: User | None = None,
    actor_role: str | None = None,
    gym_id: int | None = None,
    before: dict | None = None,
    after: dict | None = None,
) -> None:
    db.add(
        AuditLog(
            actor_user_id=actor.id if actor else None,
            actor_role=actor_role or (actor.role if actor else "SYSTEM"),
            gym_id=gym_id,
            action=action,
            entity=entity,
            entity_id=str(entity_id),
            before_json=json.dumps(before or {}, sort_keys=True),
            after_json=json.dumps(after or {}, sort_keys=True),
        )
    )

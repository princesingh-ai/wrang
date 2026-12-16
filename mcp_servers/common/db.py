from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog
from mcp_servers.common.scope import business_id


async def audit(
    session: AsyncSession,
    action: str,
    *,
    actor_type: str = "tool",
    actor_id: str | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    details: dict | None = None,
) -> None:
    session.add(
        AuditLog(
            business_id=business_id(),
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            details_json=details or {},
        )
    )

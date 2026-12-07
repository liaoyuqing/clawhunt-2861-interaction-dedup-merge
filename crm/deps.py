"""Authentication / authorisation seam.

The IAM ticket (S2-IAM) has not landed yet. Until it does, the actor and the
granted permission codes are read from request headers:

* ``X-Actor-Id``      - UUID of the operator (optional)
* ``X-Org-Id``        - UUID of the tenant; required by every business route
* ``X-Permissions``   - comma separated permission codes

Replacing this file (``get_actor``) with the real IAM dependency is the
single integration point; the routers only depend on the :class:`Actor`
shape and on :func:`require_permission`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from fastapi import Header, HTTPException, status

#: Permission code required by the merge endpoint.
MERGE_PERMISSION = "crm.interaction.merge"


@dataclass(frozen=True)
class Actor:
    actor_id: uuid.UUID | None
    org_id: uuid.UUID
    permissions: frozenset[str] = field(default_factory=frozenset)

    def can(self, code: str) -> bool:
        return code in self.permissions or "*" in self.permissions


def _uuid_or_none(raw: str | None) -> uuid.UUID | None:
    if raw is None or raw.strip() == "":
        return None
    try:
        return uuid.UUID(raw.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "IDENTITY_HEADER_INVALID", "message": "X-Actor-Id is not a UUID"},
        ) from exc


def get_actor(
    x_actor_id: str | None = Header(default=None, alias="X-Actor-Id"),
    x_org_id: str | None = Header(default=None, alias="X-Org-Id"),
    x_permissions: str | None = Header(default=None, alias="X-Permissions"),
) -> Actor:
    """Resolve the caller. Stub for S2-IAM; see the module docstring."""
    if x_org_id is None or x_org_id.strip() == "":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "ORG_REQUIRED", "message": "X-Org-Id header is required"},
        )
    try:
        org_id = uuid.UUID(x_org_id.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "IDENTITY_HEADER_INVALID", "message": "X-Org-Id is not a UUID"},
        ) from exc
    permissions = frozenset(
        code.strip() for code in (x_permissions or "").split(",") if code.strip()
    )
    return Actor(actor_id=_uuid_or_none(x_actor_id), org_id=org_id, permissions=permissions)


def require_permission(actor: Actor, code: str) -> None:
    if not actor.can(code):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "PERMISSION_DENIED", "message": f"missing permission {code}"},
        )

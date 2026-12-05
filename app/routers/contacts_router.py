import datetime
import os
import secrets
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from .. import auth, models, schemas
from ..database import get_db

router = APIRouter(prefix="/contacts", tags=["contacts"])


def _get_public_base(request: Request) -> str:
    env_base = os.getenv("AARISE_PUBLIC_BASE", "").strip().rstrip("/")
    if env_base:
        return env_base
    return str(request.base_url).rstrip("/")


def _generate_unique_6_digit_code(db: Session) -> str:
    now = datetime.datetime.utcnow()
    for _ in range(30):
        code = f"{secrets.randbelow(900000) + 100000}"
        conflict = (
            db.query(models.ContactInvite.id)
            .filter(
                models.ContactInvite.code == code,
                models.ContactInvite.used.is_(False),
                models.ContactInvite.declined.is_(False),
                models.ContactInvite.expires_at > now,
            )
            .first()
        )
        if not conflict:
            return code
    return f"{secrets.randbelow(900000) + 100000}"


def _compute_contact_status(c: models.Contact) -> str:
    devices = c.devices or []
    invite = c.invite
    if devices:
        if any(d.paused for d in devices):
            return "paused"
        return "consented"
    if invite:
        if invite.declined:
            return "declined"
        if invite.used and not invite.consent:
            return "removed"
        if invite.consent:
            return "consented"
        return "invited"
    return "removed"


def _to_out(c: models.Contact, public_base: str) -> schemas.ContactOut:
    invite = c.invite
    return schemas.ContactOut(
        id=c.id,
        name=c.name,
        phone=c.phone,
        relationship=c.relationship_label,
        invite_code=invite.code if invite else None,
        invite_link=f"{public_base}/c/{invite.token}" if invite else None,
        status=_compute_contact_status(c),
    )


@router.get("", response_model=List[schemas.ContactOut])
def list_contacts(
    request: Request,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    public_base = _get_public_base(request)
    contacts = (
        db.query(models.Contact)
        .filter(models.Contact.user_id == current_user.id)
        .order_by(models.Contact.name)
        .all()
    )
    created_any = False
    now = datetime.datetime.utcnow()
    for c in contacts:
        if c.invite is None:
            invite = models.ContactInvite(
                contact_id=c.id,
                token=secrets.token_urlsafe(18),
                code=_generate_unique_6_digit_code(db),
                consent=False,
                declined=False,
                used=False,
                created_at=now,
                expires_at=now + datetime.timedelta(days=7),
            )
            db.add(invite)
            db.flush()
            c.invite = invite
            created_any = True
    if created_any:
        db.commit()
    return [_to_out(c, public_base) for c in contacts]


@router.post("", response_model=schemas.ContactOut, status_code=201)
def add_contact(
    payload: schemas.ContactIn,
    request: Request,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    contact = models.Contact(
        user_id=current_user.id,
        name=payload.name,
        phone=payload.phone,
        relationship_label=payload.relationship,
    )
    db.add(contact)
    db.flush()

    now = datetime.datetime.utcnow()
    invite = models.ContactInvite(
        contact_id=contact.id,
        token=secrets.token_urlsafe(18),
        code=_generate_unique_6_digit_code(db),
        consent=False,
        declined=False,
        used=False,
        created_at=now,
        expires_at=now + datetime.timedelta(days=7),
    )
    db.add(invite)
    db.commit()
    db.refresh(contact)

    return _to_out(contact, _get_public_base(request))


@router.delete("/{contact_id}", status_code=204)
def delete_contact(
    contact_id: str,
    current_user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    contact = (
        db.query(models.Contact)
        .filter(models.Contact.id == contact_id, models.Contact.user_id == current_user.id)
        .first()
    )
    if not contact:
        raise HTTPException(status_code=404, detail="Contact not found")

    # Explicitly delete devices/locations & invite via ORM cascade
    db.delete(contact)
    db.commit()
    return None

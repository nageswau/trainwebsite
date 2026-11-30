"""tel-005 (DEC-SCOPE-088, spec §3): lead intake -- the duplicate match (T12), manual lead creation, "Add enquiry to this lead" and the
website enquiry that attaches to a person who is already a lead, and tel-006's CSV import row.

A person is their normalised mobile OR their lower-cased email, matched across every lead (closed ones too, R1). Each intake path takes
the person's advisory locks before it matches (R7), so two intakes of one person serialise and the second sees the first. Functions only;
nothing here commits -- the route owns the transaction. Logs and audit rows carry ids, never a name, email or phone.
csc-004 (DEC-SCOPE-229, W4) / itc-034 (DEC-SCOPE-444, IW1): an overseas or IT counselor's walk-in lead is created here too -- owned by the counselor, in their division, and
distributed like a manager's lead."""

import logging
from uuid import UUID

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.lead_stages import label as stage_label
from app.models import AuditLog, Enquiry, LeadEnquiry, LeadQualification, TelCampaign, TelProduct, User
from app.notifications.phone import normalise_phone
from app.schemas import EnquiryIn, LeadContactFields, LeadEnquiryCreate, LeadImportRow, TelecallerLeadCreate
from app.services import lead_distribution, lead_handover, lead_pipeline
from app.services.telecaller_catalogue import locked_active_product

logger = logging.getLogger("app.leads")

DUPLICATE = "Lead already exists."
MATCH_LIMIT = 5  # R2
ENQUIRY_LIMIT = 5
TEAM_LABEL = {"it": "IT", "overseas": "Overseas"}
INTAKE_OVERSEAS_ONLY = "The intake is asked for overseas study leads only"


def identity(phone: str | None, email: str | None) -> tuple[str | None, str | None]:
    """The match keys: the E.164 mobile (None when unparseable) and the trimmed, lower-cased email."""
    return normalise_phone(phone), (email.strip().lower() or None) if email else None


async def lock_identity(db: AsyncSession, phone_key: str | None, email_key: str | None) -> None:
    """R7: transaction-scoped locks on the person's keys, taken in sorted order so two intakes never deadlock."""
    keys = sorted(key for key in (phone_key and f"lead:phone:{phone_key}", email_key and f"lead:email:{email_key}") if key)
    for key in keys:
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key})


async def matching_leads(db: AsyncSession, phone_key: str | None, email_key: str | None, limit: int = MATCH_LIMIT) -> list[Enquiry]:
    """Every lead with the mobile or the email (both indexed), newest first."""
    conditions = []
    if phone_key:
        conditions.append(Enquiry.phone_normalized == phone_key)
    if email_key:
        conditions.append(func.lower(Enquiry.email) == email_key)
    if not conditions:
        return []
    stmt = select(Enquiry).where(or_(*conditions)).order_by(Enquiry.created_at.desc(), Enquiry.id.desc()).limit(limit)
    return list((await db.scalars(stmt)).all())


async def panel(db: AsyncSession, user: User, leads: list[Enquiry], phone_key: str | None, email_key: str | None) -> list[dict]:
    """The EVID-019 §18 panel (R2, R3): who has each matching lead and where it stands -- never its phone, email or messages."""
    if not leads:
        return []
    ids = [lead.id for lead in leads]
    # csc-004: a counselor's "in scope" is their own leads (tel-018); everyone else's is the /telecaller pipeline scope.
    filters = lead_handover.counselor_scope(user) if user.role == "counselor" else lead_pipeline.scope(user)[1]
    in_scope = set((await db.scalars(select(Enquiry.id).where(Enquiry.id.in_(ids), *filters))).all())
    people = {lead.telecaller_user_id for lead in leads} | {lead.owner_id for lead in leads}
    names = dict((await db.execute(select(User.id, User.full_name).where(User.id.in_(people - {None})))).all())
    later = (await db.scalars(select(LeadEnquiry).where(LeadEnquiry.lead_id.in_(ids)).order_by(LeadEnquiry.created_at.desc()))).all()

    def person(user_id):
        return {"id": user_id, "full_name": names.get(user_id)} if user_id else None

    def enquiries(lead: Enquiry) -> list[dict]:
        rows = [{"subject": e.subject, "source": e.source, "at": e.created_at} for e in later if e.lead_id == lead.id]
        rows.append({"subject": lead.subject, "source": lead.source, "at": lead.created_at})  # the lead's own, first enquiry
        return sorted(rows, key=lambda row: row["at"], reverse=True)[:ENQUIRY_LIMIT]

    return [
        {
            "id": lead.id, "lead_code": lead.lead_code, "name": lead.name, "status": lead.status, "status_label": stage_label(lead.status),
            "telecaller": person(lead.telecaller_user_id), "counselor": person(lead.owner_id),
            "last_contact_at": None,  # R3: tel-010 (calls) / tel-013 (messages) fill this
            "matched_on": [key for key, hit in (("phone", phone_key and lead.phone_normalized == phone_key),
                                                ("email", email_key and (lead.email or "").lower() == email_key)) if hit],
            "enquiries": enquiries(lead), "in_scope": lead.id in in_scope,
        }
        for lead in leads
    ]


async def duplicate_matches(db: AsyncSession, user: User, phone: str | None, email: str | None) -> list[dict]:
    """tel-005 (T12, R2): the §18 panel for a mobile and/or email before a lead is created -- across every lead, closed ones too. Shared by
    the telecaller/manager check and the counselor's walk-in check (csc-004); the caller has already checked the role."""
    phone_key, email_key = identity(phone, email)
    if phone and not phone_key:
        raise HTTPException(422, "Enter a valid mobile number")
    if not phone_key and not email_key:
        raise HTTPException(422, "Enter a mobile number or an email")
    return await panel(db, user, await matching_leads(db, phone_key, email_key), phone_key, email_key)


async def _campaign(db: AsyncSession, campaign_id: UUID) -> TelCampaign:
    campaign = await db.get(TelCampaign, campaign_id)
    if not campaign or not campaign.active:
        raise HTTPException(422, "Choose an active campaign")
    return campaign


def lead_team(product: TelProduct, division: str | None) -> str:
    """R5 (tel-006 R2): the product's team, or the chosen division for an `other` product without one."""
    if product.team and division and division != product.team:
        raise HTTPException(422, f"{product.name} belongs to the {TEAM_LABEL[product.team]} team")
    team = product.team or division
    if team is None:
        raise HTTPException(422, "Choose the division (IT or Overseas) for this product")
    return team


async def create_lead(db: AsyncSession, user: User, payload: TelecallerLeadCreate) -> Enquiry:
    """I2 / R5 / R6: validate the catalogue choices, block a known person (409 with the panel), insert. A telecaller's lead is theirs
    (`assigned` event); a manager's goes through tel-007's distribution (I6), else waits in its team's unassigned queue."""
    product = await locked_active_product(db, payload.product_id)
    walk_in = user.role == "counselor"  # csc-004: the counselor's division, and the lead is theirs
    division = lead_team(product, payload.division or (user.division if walk_in else None))
    if walk_in and division != user.division:
        raise HTTPException(422, f"Walk-in leads are for the {TEAM_LABEL[user.division]} team")
    if payload.intake and product.product_group != "overseas":  # ccrm-047: the qualification asks the intake of overseas leads only
        raise lead_pipeline.invalid("intake", INTAKE_OVERSEAS_ONLY, payload.intake)
    if payload.campaign_id:
        campaign = await _campaign(db, payload.campaign_id)
        if campaign.product_id != product.id:
            raise HTTPException(422, "This campaign is for another product")
        if campaign.source != payload.source:
            raise HTTPException(422, "This campaign belongs to another lead source")

    phone_key, email_key = identity(payload.phone, payload.email)
    await lock_identity(db, phone_key, email_key)
    matches = await matching_leads(db, phone_key, email_key)
    if matches:
        logger.info("lead_duplicate_blocked", extra={"extra_fields": {"actor_id": str(user.id), "lead_ids": [str(m.id) for m in matches]}})
        detail = {"message": DUPLICATE, "code": "duplicate_lead", "matches": await panel(db, user, matches, phone_key, email_key)}
        raise HTTPException(409, jsonable_encoder(detail))  # an exception's detail is serialised as is: ids and dates become text

    fields = payload.model_dump(include={"name", "phone", "email", "whatsapp_number", "city", "state", "qualification", "passing_year",
                                         "institution", "product_id", "campaign_id", "source", "priority", *LeadContactFields.model_fields})
    if fields["enquiry_date"] is None:
        del fields["enquiry_date"]  # ccrm-005 LF4: the column's default, the created date in IST
    assigned = user.role == "telecaller"
    lead = Enquiry(**fields, division=division, subject=payload.subject or product.name, message=payload.message or "",
                   telecaller_user_id=user.id if assigned else None, owner_id=user.id if walk_in else None)
    db.add(lead)
    await db.flush()
    if payload.intake:
        db.add(LeadQualification(lead_id=lead.id, intake=payload.intake, updated_by_user_id=user.id))
    if assigned:
        await lead_pipeline.apply_event(db, lead, "assigned", user)
    else:
        await lead_distribution.on_intake(db, lead)  # I6: a manager's lead is distributed like website and BDM leads (tel-007)
    db.add(AuditLog(user_id=user.id, action="lead.create", entity_type="enquiry", entity_id=str(lead.id),
                    metadata_json={"source": lead.source, "product_id": str(product.id), "assigned": assigned} | ({"walk_in": True} if walk_in else {})))
    logger.info("lead_created", extra={"extra_fields": {"actor_id": str(user.id), "lead_id": str(lead.id), "assigned": assigned}})
    return lead


async def add_enquiry(db: AsyncSession, user: User, lead_id: UUID, payload: LeadEnquiryCreate) -> dict:
    """I5: append an enquiry to any lead -- it doesn't move the stage (a closed lead stays closed until a manager reopens it, T13)."""
    lead = await db.get(Enquiry, lead_id)
    if lead is None:
        raise HTTPException(404, lead_pipeline.LEAD_NOT_FOUND)
    if payload.campaign_id:
        await _campaign(db, payload.campaign_id)
    row = LeadEnquiry(lead_id=lead.id, subject=payload.subject, message=payload.message or "", source=payload.source,
                      campaign_id=payload.campaign_id, created_by_user_id=user.id)
    db.add(row)
    await db.flush()
    db.add(AuditLog(user_id=user.id, action="lead.enquiry_add", entity_type="enquiry", entity_id=str(lead.id),
                    metadata_json={"lead_enquiry_id": str(row.id), "source": row.source}))
    logger.info("lead_enquiry_added", extra={"extra_fields": {"actor_id": str(user.id), "lead_id": str(lead.id)}})
    return {"id": row.id, "lead_id": lead.id, "lead_code": lead.lead_code, "subject": row.subject, "source": row.source, "created_at": row.created_at}


async def website_intake(db: AsyncSession, payload: EnquiryIn) -> tuple[Enquiry, bool]:
    """T12 / R4 / R9: a known person's enquiry attaches to their newest lead; anyone else is a new lead exactly as before.
    Returns the lead and whether the enquiry attached."""
    phone_key, email_key = identity(payload.phone, payload.email)
    await lock_identity(db, phone_key, email_key)
    known = await matching_leads(db, phone_key, email_key, limit=1)
    if known:
        db.add(LeadEnquiry(lead_id=known[0].id, subject=payload.subject, message=payload.message, source=payload.source,
                           metadata_json=payload.metadata))
        logger.info("website_enquiry_attached", extra={"extra_fields": {"lead_id": str(known[0].id)}})
        return known[0], True
    lead = Enquiry(division=payload.division, name=payload.name, email=payload.email, phone=payload.phone, subject=payload.subject,
                   message=payload.message, source=payload.source, metadata_json=payload.metadata, crm_sync_status="pending")
    db.add(lead)
    await db.flush()
    await lead_distribution.on_intake(db, lead)  # tel-007 DI2: in this transaction; an error leaves the lead unassigned, never lost
    return lead, False


async def import_row(db: AsyncSession, user: User, campaign: TelCampaign, product: TelProduct, division: str, row: LeadImportRow,
                     batch_id: UUID) -> tuple[Enquiry, bool]:
    """tel-006 (IM1, R3-R5): one CSV row. A known person's row attaches to their newest lead (the website rule, R4) -- a person from an
    earlier row of the same file is already flushed, so they match too. Anyone else is a manager's new lead for the campaign, distributed
    on arrival (I6). Returns the lead and whether the row attached."""
    phone_key, email_key = identity(row.phone, row.email)
    await lock_identity(db, phone_key, email_key)
    known = await matching_leads(db, phone_key, email_key, limit=1)
    subject, message, trace = row.subject or product.name, row.message or "", {"import_batch_id": str(batch_id)}
    if known:
        db.add(LeadEnquiry(lead_id=known[0].id, subject=subject, message=message, source=campaign.source, campaign_id=campaign.id,
                           metadata_json=trace, created_by_user_id=user.id))
        await db.flush()
        return known[0], True
    # exclude_none: an omitted enquiry date takes the column's default (ccrm-005 LF4) instead of an explicit NULL
    lead = Enquiry(**row.model_dump(exclude={"subject", "message"}, exclude_none=True), division=division, product_id=product.id, campaign_id=campaign.id,
                   source=campaign.source, subject=subject, message=message, metadata_json=trace)
    db.add(lead)
    await db.flush()
    await lead_distribution.on_intake(db, lead)
    return lead, False

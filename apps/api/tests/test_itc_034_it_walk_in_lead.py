"""itc-034 (DEC-SCOPE-444; IW1, IW2) -- the IT counselor records a walk-in lead on csc-004's terms, in the IT team: it is theirs
(`owner_id`), an IT telecaller is distributed (tel-007) and is read-only (D1/T19), and the counselor works it from My Leads. The
overseas counselor is unchanged (tests/test_csc_004_walk_in_leads.py). The shared database is never truncated, so every test uses a
fresh mobile, email and product."""

import uuid

import pytest
from sqlalchemy import select

from app.models import AuditLog, Enquiry, LeadEnquiry
from tests.bdm017_helpers import as_user
from tests.tel004_helpers import stage_url
from tests.tel007_helpers import make_telecaller, make_tl_manager, make_user, product, rule

URL = "/api/v1/counselor/walk-in-leads"
CHECK = f"{URL}/duplicate-check"
MY_LEADS = "/api/v1/counselor/leads"


@pytest.fixture(autouse=True)
def no_crm(monkeypatch):
    from app.api import counselor_walk_in_leads

    monkeypatch.setattr(counselor_walk_in_leads.sync_enquiry_to_crm_task, "delay", lambda _id: None)


def mobile() -> str:
    return f"9{uuid.uuid4().int % 10**9:09d}"


def mail() -> str:
    return f"i34-{uuid.uuid4().hex[:10]}@example.com"


async def setup(db):
    """An IT counselor, an IT telecaller with a product rule (deterministic distribution) and that IT product."""
    counselor = await make_user(db, "counselor", "it")
    telecaller = await make_telecaller(db, await make_tl_manager(db), team="it")
    item = await product(db, group="it", team="it")
    await rule(db, telecaller, team="it", product_id=item.id)
    return counselor, telecaller, item


def body(item, **over) -> dict:
    return {"name": "IT Walk-in", "phone": mobile(), "email": mail(), "product_id": str(item.id), "source": "walk_in"} | over


@pytest.mark.asyncio
async def test_the_it_counselor_creates_a_walk_in_lead_that_is_theirs_and_distributed_in_it(client, db_session):
    counselor, telecaller, item = await setup(db_session)
    await as_user(client, counselor)
    response = await client.post(URL, json=body(item, city="Hyderabad"))
    assert response.status_code == 201, response.text
    out = response.json()
    assert out["in_scope"] is True and out["source"] == "walk_in"
    row = await db_session.get(Enquiry, uuid.UUID(out["id"]), populate_existing=True)
    # owner_id set also keeps it out of the telecaller "not contacted" alerts (telecaller_alerts._own_open)
    assert (row.owner_id, row.division, row.telecaller_user_id, row.status) == (counselor.id, "it", telecaller.id, "assigned")
    audit = await db_session.scalar(select(AuditLog).where(AuditLog.action == "lead.create", AuditLog.entity_id == out["id"]))
    assert audit.user_id == counselor.id and audit.metadata_json["walk_in"] is True and row.phone not in str(audit.metadata_json)
    assert out["id"] in [lead["id"] for lead in (await client.get(MY_LEADS)).json()["items"]]
    assert (await client.get(f"{MY_LEADS}/{out['id']}")).status_code == 200


@pytest.mark.asyncio
async def test_the_it_counselor_works_the_lead_and_the_it_telecaller_only_reads_it(client, db_session):
    counselor, telecaller, item = await setup(db_session)
    await as_user(client, counselor)
    lead_id = (await client.post(URL, json=body(item))).json()["id"]
    counseling = await client.post(f"{MY_LEADS}/{lead_id}/counseling", json={"outcome": "interested"})  # itc-010 on the walk-in lead
    assert counseling.status_code == 201, counseling.text
    await as_user(client, telecaller)
    assert (await client.get(f"/api/v1/telecaller/leads/{lead_id}")).json()["read_only"] is True
    assert (await client.post(stage_url(lead_id), json={"to_stage": "interested"})).status_code == 403


@pytest.mark.asyncio
async def test_an_overseas_product_or_division_is_422_for_the_it_counselor(client, db_session):
    counselor, _, item = await setup(db_session)
    overseas_product = await product(db_session, group="overseas", team="overseas")
    await as_user(client, counselor)
    assert (await client.post(URL, json=body(overseas_product))).status_code == 422
    assert (await client.post(URL, json=body(item, division="overseas"))).status_code == 422
    inactive = await product(db_session, group="it", team="it", active=False)
    assert (await client.post(URL, json=body(inactive))).status_code == 422


@pytest.mark.asyncio
async def test_a_known_person_is_409_with_the_panel_and_the_enquiry_can_be_added(client, db_session):
    counselor, _, item = await setup(db_session)
    await as_user(client, counselor)
    first = body(item)
    mine = (await client.post(URL, json=first)).json()["id"]
    response = await client.post(URL, json=body(item, email=first["email"], phone=mobile()))
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "duplicate_lead" and [(m["id"], m["in_scope"]) for m in detail["matches"]] == [(mine, True)]
    assert first["phone"] not in str(detail) and first["email"] not in str(detail)
    check = await client.get(CHECK, params={"phone": first["phone"]})
    assert check.status_code == 200 and [m["id"] for m in check.json()["matches"]] == [mine]
    added = await client.post(f"{URL}/{mine}/enquiries", json={"subject": "Came back", "source": "walk_in"})
    assert added.status_code == 201, added.text
    row = await db_session.scalar(select(LeadEnquiry).where(LeadEnquiry.lead_id == uuid.UUID(mine)))
    assert (row.source, row.created_by_user_id) == ("walk_in", counselor.id)


@pytest.mark.asyncio
async def test_an_it_walk_in_lead_is_not_in_an_overseas_counselors_leads(client, db_session):
    counselor, _, item = await setup(db_session)
    await as_user(client, counselor)
    lead_id = (await client.post(URL, json=body(item))).json()["id"]
    await as_user(client, await make_user(db_session, "counselor", "overseas"))
    assert lead_id not in [lead["id"] for lead in (await client.get(MY_LEADS)).json()["items"]]
    assert (await client.get(f"{MY_LEADS}/{lead_id}")).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(("role", "division"), [("telecaller", "it"), ("it_admin", "it"), ("it_student", "it"), ("trainer", "it")])
async def test_other_it_roles_are_still_403(client, db_session, role, division):
    _, _, item = await setup(db_session)
    await as_user(client, await make_user(db_session, role, division))
    assert (await client.post(URL, json=body(item))).status_code == 403
    assert (await client.get(CHECK, params={"phone": mobile()})).status_code == 403
    assert (await client.post(f"{URL}/{uuid.uuid4()}/enquiries", json={"subject": "x", "source": "walk_in"})).status_code == 403

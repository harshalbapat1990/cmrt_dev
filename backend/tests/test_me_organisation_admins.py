from types import SimpleNamespace
from uuid import uuid4

import pytest


class _Result:
    def __init__(self, scalar=None, rows=()):
        self.scalar = scalar
        self.rows = list(rows)

    def scalar_one_or_none(self):
        return self.scalar

    def all(self):
        return self.rows


class _Session:
    def __init__(self, results=()):
        self.results = list(results)
        self.queries = []

    async def execute(self, query):
        self.queries.append(query)
        return self.results.pop(0)


@pytest.mark.asyncio
async def test_owning_org_user_gets_all_active_admin_contacts_scoped_to_own_org():
    import routers.me as me_router

    organisation_id = uuid4()
    current_user_id = uuid4()
    session = _Session(
        [
            _Result(scalar=True),
            _Result(
                rows=[
                    SimpleNamespace(first_name="Alex", last_name="Admin", email="alex@example.com"),
                    SimpleNamespace(first_name="Sam", last_name="Admin", email="sam@example.com"),
                ]
            ),
        ]
    )

    result = await me_router.get_my_organisation_admins(
        principal=SimpleNamespace(
            user_id=current_user_id,
            organization_id=organisation_id,
        ),
        db=session,
    )

    assert result.available is True
    assert [(contact.display_name, contact.email) for contact in result.admins] == [
        ("Alex Admin", "alex@example.com"),
        ("Sam Admin", "sam@example.com"),
    ]
    assert len(session.queries) == 2
    admin_query = str(session.queries[1])
    assert "SELECT DISTINCT" not in admin_query
    assert "ORDER BY lower(users.last_name)" in admin_query
    assert "users.id !=" in admin_query
    assert "user_roles.scope_id =" in admin_query
    assert "user_roles.scope_type =" in admin_query
    assert "user_roles.is_active IS true" in admin_query
    assert "roles.name =" in admin_query
    assert "roles.is_active IS true" in admin_query
    assert "users.is_active IS true" in admin_query


@pytest.mark.asyncio
async def test_user_without_organisation_gets_no_contacts_without_database_lookup():
    import routers.me as me_router

    session = _Session()
    result = await me_router.get_my_organisation_admins(
        principal=SimpleNamespace(organization_id=None),
        db=session,
    )

    assert result.model_dump() == {"available": False, "admins": []}
    assert session.queries == []


@pytest.mark.asyncio
async def test_non_owning_organisation_gets_no_admin_contacts():
    import routers.me as me_router

    session = _Session([_Result(scalar=False)])
    result = await me_router.get_my_organisation_admins(
        principal=SimpleNamespace(user_id=uuid4(), organization_id=uuid4()),
        db=session,
    )

    assert result.model_dump() == {"available": False, "admins": []}
    assert len(session.queries) == 1


@pytest.mark.asyncio
async def test_owning_organisation_with_no_active_admins_returns_empty_contacts():
    import routers.me as me_router

    session = _Session([_Result(scalar=True), _Result(rows=[])])
    result = await me_router.get_my_organisation_admins(
        principal=SimpleNamespace(user_id=uuid4(), organization_id=uuid4()),
        db=session,
    )

    assert result.available is True
    assert result.admins == []

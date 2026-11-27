"""The admin API (M8): sign-in through the company identity provider, the three roles scoped to tenants, and an
audit entry for every change. Against PostgreSQL and a stand-in identity provider on a real port; the same sign-in
runs against a real Keycloak in the pipeline (tests/test_keycloak.py)."""

import asyncio
import hashlib
import json
import secrets
import time

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.test_pf import profile as pf_profile
from tests.test_provider import provider  # noqa: F401  (the stand-in identity provider, as a fixture)
from tests.test_public import PUBLIC, document
from tests.test_sessions import KEYS
from ucp.admin import app as admin
from ucp.admin.__main__ import main as command
from ucp.admin.records import Records
from ucp.gateway.app import create_app as gateway
from ucp.settings import Settings
from ucp.store import Owner, Store
from ucp.vault import Vault, new_key

CONSOLE = "https://console.example.org"
AUDIENCE = "ucp-console"
KEY = new_key()
FAKE = {"base_url": "https://pf.invalid", "tenant": "x", "workspace_id": "x", "agent_version_id": "x", "username": "x"}
OWN_PROFILE = json.dumps({**FAKE, "api_key": "k", "password": "p"})


def run(database_url, work):
    async def go():
        engine = create_async_engine(database_url)
        try:
            return await work(Records(engine))
        finally:
            await engine.dispose()

    return asyncio.run(go())


@pytest.fixture
def world(database_url, provider):  # noqa: F811
    """Two tenants, A and B, with a platform administrator, and a tenant administrator and a viewer in each; and an
    empty tenant, C."""
    tag = secrets.token_hex(3)
    people = {
        "platform": ("platform", None),
        "admin_a": ("tenant", f"t_a{tag}"),
        "viewer_a": ("viewer", f"t_a{tag}"),
        "admin_b": ("tenant", f"t_b{tag}"),
        "viewer_b": ("viewer", f"t_b{tag}"),
    }

    async def make(records):
        for tenant in (f"t_a{tag}", f"t_b{tag}"):
            await records.create_tenant(tenant, f"Tenant {tenant}", "setup")
            # Each tenant's own profile of the name the widgets use, so its own administrators may use it.
            await records.put_secret(Vault(KEY), tenant, "profile", "pf-staging", OWN_PROFILE, "setup", None)
            await Store(records.engine).publish_widget(f"w_{tenant}", tenant, document(tenant_id=tenant), "setup")
        for who, (role, tenant) in people.items():
            await records.add_administrator(provider.base_url, f"{who}-{tag}", role, tenant, who, "setup")
        await records.create_tenant(f"t_c{tag}", "Empty", "setup")

    run(database_url, make)
    settings = Settings(
        database_url=database_url,
        admin_issuer=provider.base_url,
        admin_audience=AUDIENCE,
        admin_origins=CONSOLE,
        secrets_key=KEY,
        agent_profiles=json.dumps({"platform-only": {}}),
    )
    with TestClient(admin.create_app(settings)) as client:
        client.tag, client.provider = tag, provider
        client.a, client.b = f"t_a{tag}", f"t_b{tag}"
        yield client


def bearer(client, who: str, **claims) -> dict:
    token = client.provider.token(audience=AUDIENCE, sub=f"{who}-{client.tag}", **claims)
    return {"authorization": f"Bearer {token}"}


def test_sign_in_needs_the_company_providers_token_for_this_api_and_a_role(world):
    assert world.get("/admin/v1/me").json()["code"] == "sign_in_required"
    assert world.get("/admin/v1/me", headers={"authorization": "Bearer nonsense"}).status_code == 401
    elsewhere = {"authorization": f"Bearer {world.provider.token(audience='another-app', sub=f'platform-{world.tag}')}"}
    assert world.get("/admin/v1/me", headers=elsewhere).status_code == 401
    assert world.get("/admin/v1/me", headers=bearer(world, "stranger")).json()["code"] == "forbidden"

    me = world.get("/admin/v1/me", headers=bearer(world, "viewer_a"))
    assert me.json() == {
        "subject": f"viewer_a-{world.tag}",
        "role": "viewer",
        "tenant_id": f"t_a{world.tag}",
        "gateway": None,
    }


def test_a_browser_may_call_it_only_from_the_consoles_own_address(world):
    signed = bearer(world, "platform")

    assert world.get("/admin/v1/me", headers={**signed, "origin": "https://evil.example"}).json()["code"] == "forbidden"
    assert world.get("/admin/v1/me", headers={**signed, "origin": CONSOLE}).status_code == 200
    assert "access-control-allow-origin" not in world.get("/admin/v1/me", headers=signed).headers


def test_each_administrator_is_limited_per_minute(world, monkeypatch):
    monkeypatch.setattr(admin, "PER_MINUTE", 3)
    signed = bearer(world, "admin_b")

    assert [world.get("/admin/v1/me", headers=signed).status_code for _ in range(4)] == [200, 200, 200, 429]
    assert world.get("/admin/v1/me", headers=bearer(world, "viewer_b")).status_code == 200


def test_the_public_gateway_serves_no_part_of_the_admin_api(database_url):
    with TestClient(gateway(Settings(database_url=database_url))) as client:
        assert client.get("/admin/v1/me").status_code == 404
        assert client.post("/admin/v1/tenants", json={"name": "x"}).status_code == 404


def test_the_first_administrator_comes_from_the_command_and_is_audited(database_url, provider, monkeypatch):  # noqa: F811
    monkeypatch.setenv("UCP_ADMIN_ISSUER", provider.base_url)
    monkeypatch.setenv("UCP_DATABASE_URL", database_url)
    subject = f"first-{secrets.token_hex(3)}"

    assert asyncio.run(command(["first-administrator", subject, "--label", "Ana", "--by", "ops"])).endswith(
        "is a platform administrator"
    )
    with pytest.raises(SystemExit, match="already an administrator"):
        asyncio.run(command(["first-administrator", subject]))
    found = run(database_url, lambda records: records.audit("*", None, 50))
    assert any(e.actor == "ops" and e.detail["subject"] == subject for e in found)


# The role-by-operation-by-tenant matrix: what each administrator gets, in their own tenant (A) and another (B).
ROLES = ["platform", "admin_a", "viewer_a"]


def newcomer(role: str, tenant_id: str | None = None) -> dict:
    return {"subject": f"new-{secrets.token_hex(3)}", "role": role, "tenant_id": tenant_id}


def operations(tag: str) -> dict:
    a, b = f"t_a{tag}", f"t_b{tag}"
    return {
        "list A's administrators": ("GET", f"/admin/v1/administrators?tenant={a}", None),
        "list B's administrators": ("GET", f"/admin/v1/administrators?tenant={b}", None),
        "read A's audit": ("GET", f"/admin/v1/audit?tenant={a}", None),
        "read B's audit": ("GET", f"/admin/v1/audit?tenant={b}", None),
        "create a tenant": ("POST", "/admin/v1/tenants", {"name": "New"}),
        "add a viewer to A": ("POST", "/admin/v1/administrators", newcomer("viewer", a)),
        "add a viewer to B": ("POST", "/admin/v1/administrators", newcomer("viewer", b)),
        "add a platform administrator": ("POST", "/admin/v1/administrators", newcomer("platform")),
        "remove B's viewer": ("DELETE", f"/admin/v1/administrators/viewer_b-{tag}", None),
        "list A's widgets": ("GET", f"/admin/v1/tenants/{a}/widgets", None),
        "list B's widgets": ("GET", f"/admin/v1/tenants/{b}/widgets", None),
        "create a widget in A": ("POST", f"/admin/v1/tenants/{a}/widgets", {"document": document(tenant_id=a)}),
        "create a widget in B": ("POST", f"/admin/v1/tenants/{b}/widgets", {"document": document(tenant_id=b)}),
        "read A's draft": ("GET", f"/admin/v1/widgets/w_{a}/draft", None),
        "read B's draft": ("GET", f"/admin/v1/widgets/w_{b}/draft", None),
        "save A's draft": ("PUT", f"/admin/v1/widgets/w_{a}/draft", {"revision": 0, "document": document(tenant_id=a)}),
        "save B's draft": ("PUT", f"/admin/v1/widgets/w_{b}/draft", {"revision": 0, "document": document(tenant_id=b)}),
        "publish A's draft": ("POST", f"/admin/v1/widgets/w_{a}/publish", {"revision": 1}),
        "roll A back": ("POST", f"/admin/v1/widgets/w_{a}/rollback", {"version": 1}),
        "list A's versions": ("GET", f"/admin/v1/widgets/w_{a}/versions", None),
        "list B's versions": ("GET", f"/admin/v1/widgets/w_{b}/versions", None),
        "compare A's versions": ("GET", f"/admin/v1/widgets/w_{a}/compare?from=1&to=1", None),
        "list A's secrets": ("GET", f"/admin/v1/tenants/{a}/secrets", None),
        "list B's secrets": ("GET", f"/admin/v1/tenants/{b}/secrets", None),
        "set A's profile": ("PUT", f"/admin/v1/tenants/{a}/agent-profiles/pf-new", json.loads(OWN_PROFILE)),
        "set B's profile": ("PUT", f"/admin/v1/tenants/{b}/agent-profiles/pf-new", json.loads(OWN_PROFILE)),
        "read A's profile": ("GET", f"/admin/v1/tenants/{a}/agent-profiles/pf-new", None),
        "read B's profile": ("GET", f"/admin/v1/tenants/{b}/agent-profiles/pf-new", None),
        "change A's profile": ("PATCH", f"/admin/v1/tenants/{a}/agent-profiles/pf-new", {"agent_version_id": "v2"}),
        "change B's profile": ("PATCH", f"/admin/v1/tenants/{b}/agent-profiles/pf-new", {"agent_version_id": "v2"}),
        "make A a shared secret": ("POST", f"/admin/v1/tenants/{a}/host-secrets/portal", None),
        "make B a shared secret": ("POST", f"/admin/v1/tenants/{b}/host-secrets/portal", None),
        # Last, as they take things away.
        "delete empty tenant C": ("DELETE", f"/admin/v1/tenants/t_c{tag}", None),
        "delete A's widget": ("DELETE", f"/admin/v1/widgets/w_{a}", None),
        "delete B's widget": ("DELETE", f"/admin/v1/widgets/w_{b}", None),
    }  # fmt: skip


EXPECTED = {
    #                                platform  admin_a  viewer_a
    "list A's administrators":       (200,     200,     200),
    "list B's administrators":       (200,     404,     404),
    "read A's audit":                (200,     200,     200),
    "read B's audit":                (200,     404,     404),
    "create a tenant":               (201,     403,     403),
    "add a viewer to A":             (201,     201,     403),
    "add a viewer to B":             (201,     404,     404),
    "add a platform administrator":  (201,     403,     403),
    "remove B's viewer":             (204,     404,     404),
    "list A's widgets":              (200,     200,     200),
    "list B's widgets":              (200,     404,     404),
    "create a widget in A":          (201,     201,     403),
    "create a widget in B":          (201,     404,     404),
    "read A's draft":                (200,     200,     200),
    "read B's draft":                (200,     404,     404),
    "save A's draft":                (200,     200,     403),
    "save B's draft":                (200,     404,     404),
    "publish A's draft":             (200,     200,     403),
    "roll A back":                   (200,     200,     403),
    "list A's versions":             (200,     200,     200),
    "list B's versions":             (200,     404,     404),
    "compare A's versions":          (200,     200,     200),
    "list A's secrets":              (200,     200,     200),
    "list B's secrets":              (200,     404,     404),
    "set A's profile":               (200,     200,     403),
    "set B's profile":               (200,     404,     404),
    "read A's profile":              (200,     200,     403),
    "read B's profile":              (200,     404,     404),
    "change A's profile":            (200,     200,     403),
    "change B's profile":            (200,     404,     404),
    "make A a shared secret":        (201,     201,     403),
    "make B a shared secret":        (201,     404,     404),
    "delete empty tenant C":         (204,     403,     403),
    "delete A's widget":             (204,     204,     403),
    "delete B's widget":             (204,     404,     404),
}  # fmt: skip


@pytest.mark.parametrize("role", ROLES)
def test_the_role_matrix(world, role):
    got = {}
    for name, (method, path, body) in operations(world.tag).items():
        got[name] = world.request(method, path, json=body, headers=bearer(world, role)).status_code
    assert got == {name: statuses[ROLES.index(role)] for name, statuses in EXPECTED.items()}


def test_the_overview_counts_each_tenants_widgets_by_state_and_shows_people_only_their_own(world):
    a, b, platform = world.a, world.b, bearer(world, "platform")
    world.post(f"/admin/v1/tenants/{a}/widgets", json={"document": document(tenant_id=a)}, headers=platform)  # in setup
    changed = {"revision": 0, "document": document(tenant_id=b, public={**PUBLIC, "title": "Changed"})}
    world.put(f"/admin/v1/widgets/w_{b}/draft", json=changed, headers=platform)  # live, with changes waiting

    seen = {row["tenant_id"]: row for row in world.get("/admin/v1/overview", headers=platform).json()}
    assert {key: seen[a][key] for key in ("live", "waiting", "setup")} == {"live": 1, "waiting": 0, "setup": 1}
    assert {key: seen[b][key] for key in ("live", "waiting", "setup")} == {"live": 0, "waiting": 1, "setup": 0}
    assert seen[f"t_c{world.tag}"] == {"tenant_id": f"t_c{world.tag}", "live": 0, "waiting": 0, "setup": 0}
    theirs = world.get("/admin/v1/overview", headers=bearer(world, "viewer_a")).json()
    assert [row["tenant_id"] for row in theirs] == [a]


def test_a_tenants_people_see_only_their_own_tenant_and_audit(world):
    a, b = f"t_a{world.tag}", f"t_b{world.tag}"

    assert [t["tenant_id"] for t in world.get("/admin/v1/tenants", headers=bearer(world, "viewer_a")).json()] == [a]
    platform = [t["tenant_id"] for t in world.get("/admin/v1/tenants", headers=bearer(world, "platform")).json()]
    assert {a, b} <= set(platform)
    entries = world.get("/admin/v1/audit", headers=bearer(world, "admin_a")).json()
    assert entries and {entry["tenant_id"] for entry in entries} == {a}
    people = world.get("/admin/v1/administrators", headers=bearer(world, "viewer_a")).json()
    assert {person["tenant_id"] for person in people} == {a}


def test_every_change_is_audited_with_who_made_it(world):
    a = f"t_a{world.tag}"
    body = newcomer("viewer", a)
    subject = body["subject"]
    world.post("/admin/v1/administrators", json=body, headers=bearer(world, "admin_a"))
    world.delete(f"/admin/v1/administrators/{subject}", headers=bearer(world, "admin_a"))
    made = world.post("/admin/v1/tenants", json={"name": "Audited"}, headers=bearer(world, "platform")).json()

    mine = world.get(f"/admin/v1/audit?tenant={a}&limit=5", headers=bearer(world, "platform")).json()
    assert [(e["action"], e["actor"], e["detail"]["subject"]) for e in mine[:2]] == [
        ("administrator.remove", f"admin_a-{world.tag}", subject),
        ("administrator.add", f"admin_a-{world.tag}", subject),
    ]
    created = world.get(f"/admin/v1/audit?tenant={made['tenant_id']}", headers=bearer(world, "platform")).json()
    assert [(e["action"], e["actor"]) for e in created] == [("tenant.create", f"platform-{world.tag}")]


def test_roles_and_tenants_must_agree(world):
    a = f"t_a{world.tag}"

    def add(body):
        return world.post("/admin/v1/administrators", json=body, headers=bearer(world, "platform"))

    assert add(newcomer("platform", a)).status_code == 400
    assert add(newcomer("viewer")).status_code == 400
    assert add(newcomer("viewer", "t_nobody")).json()["code"] == "conflict"  # no such tenant
    assert add({"subject": f"viewer_a-{world.tag}", "role": "viewer", "tenant_id": a}).json()["code"] == "conflict"


# Widgets, drafts and versions (M8-T3, T7)


def titled(world, title: str) -> dict:
    return document(tenant_id=world.a, public={**PUBLIC, "title": title})


def test_a_new_widget_is_a_draft_until_published_then_the_gateway_serves_it(world, database_url):
    signed = bearer(world, "admin_a")
    made = world.post(f"/admin/v1/tenants/{world.a}/widgets", json={"document": titled(world, "Draft")}, headers=signed)
    widget_id = made.json()["widget_id"]
    assert made.status_code == 201 and made.json()["revision"] == 1
    with TestClient(gateway(Settings(database_url=database_url))) as chat:
        assert chat.get(f"/v1/widgets/{widget_id}/config").status_code == 404

    assert world.post(f"/admin/v1/widgets/{widget_id}/publish", json={"revision": 1}, headers=signed).json() == {
        "version": 1
    }
    with TestClient(gateway(Settings(database_url=database_url))) as chat:
        assert chat.get(f"/v1/widgets/{widget_id}/config").json()["title"] == "Draft"
    listed = world.get(f"/admin/v1/tenants/{world.a}/widgets", headers=signed).json()
    entry = next(widget for widget in listed if widget["widget_id"] == widget_id)
    assert (entry["title"], entry["version"], entry["draft"]["revision"], entry["unpublished"]) == (
        "Draft",
        1,
        1,
        False,
    )
    world.put(
        f"/admin/v1/widgets/{widget_id}/draft",
        json={"revision": 1, "document": titled(world, "Changed")},
        headers=signed,
    )
    listed = world.get(f"/admin/v1/tenants/{world.a}/widgets", headers=signed).json()
    entry = next(widget for widget in listed if widget["widget_id"] == widget_id)
    assert (entry["title"], entry["unpublished"]) == ("Changed", True)  # the draft's title, ahead of the live one


def served(database_url, widget_id: str) -> int:
    with TestClient(gateway(Settings(database_url=database_url))) as chat:
        return chat.get(f"/v1/widgets/{widget_id}/config").status_code


def test_a_draft_may_wait_for_its_sites_but_is_not_published_without_one(world, database_url):
    signed = bearer(world, "admin_a")
    siteless = document(tenant_id=world.a, allowed_domains=[])
    made = world.post(f"/admin/v1/tenants/{world.a}/widgets", json={"document": siteless}, headers=signed)
    widget_id = made.json()["widget_id"]
    assert made.status_code == 201

    refused = world.post(f"/admin/v1/widgets/{widget_id}/publish", json={"revision": 1}, headers=signed)
    assert refused.status_code == 400 and refused.json()["faults"][0].startswith(f"{widget_id}: allowed_domains: ")
    assert served(database_url, widget_id) == 404
    draft = f"/admin/v1/widgets/{widget_id}/draft"
    renamed = {**siteless, "public": {**PUBLIC, "title": "Still no site"}}
    assert world.put(draft, json={"revision": 1, "document": renamed}, headers=signed).json() == {"revision": 2}

    sited = {**renamed, "allowed_domains": ["https://www.example.org"]}
    assert world.put(draft, json={"revision": 2, "document": sited}, headers=signed).json() == {"revision": 3}
    assert world.post(f"/admin/v1/widgets/{widget_id}/publish", json={"revision": 3}, headers=signed).json() == {
        "version": 1
    }
    assert served(database_url, widget_id) == 200


def test_the_page_check_says_whether_visitors_can_get_the_chat_there_yet(world, monkeypatch):
    signed = bearer(world, "admin_a")
    world.app.state.gateway = "https://chat.example.net"

    async def fetched(client, page, sites):  # the fence and the reading are tested in test_install.py
        if not admin.install.allowed_by(page, sites):
            raise admin.install.Refused("the page is not on one of this widget's allowed sites")
        return page, {}, ""

    monkeypatch.setattr(admin.install, "fetch", fetched)
    made = world.post(f"/admin/v1/tenants/{world.a}/widgets", json={"document": titled(world, "Draft")}, headers=signed)
    widget_id = made.json()["widget_id"]

    def checked(page: str) -> list[tuple[str, bool]]:
        body = world.post(f"/admin/v1/widgets/{widget_id}/install-check", json={"page": page}, headers=signed).json()
        return [(check["check"], check["ok"]) for check in body["checks"]]

    assert checked("https://www.example.org/")[-1] == ("live", False)  # the page may be ready; nothing shows yet
    world.post(f"/admin/v1/widgets/{widget_id}/publish", json={"revision": 1}, headers=signed)
    assert checked("https://www.example.org/")[-1] == ("live", True)

    wider = {**titled(world, "Draft"), "allowed_domains": ["https://www.example.org", "https://new.example.org"]}
    world.put(f"/admin/v1/widgets/{widget_id}/draft", json={"revision": 1, "document": wider}, headers=signed)
    assert checked("https://new.example.org/")[-1] == ("live", False)  # allowed in the draft only
    assert checked("https://elsewhere.example/") == [("page", False), ("live", True)]


def test_a_deleted_widget_is_not_served_nor_shown_and_a_release_does_not_bring_it_back(world, database_url):
    signed, widget = bearer(world, "admin_a"), f"w_{world.a}"
    assert served(database_url, widget) == 200
    assert world.delete(f"/admin/v1/widgets/{widget}", headers=signed).status_code == 204

    assert served(database_url, widget) == 404
    listed = world.get(f"/admin/v1/tenants/{world.a}/widgets", headers=signed).json()
    assert widget not in [entry["widget_id"] for entry in listed]
    for path in ("draft", "versions", "versions/1"):
        assert world.get(f"/admin/v1/widgets/{widget}/{path}", headers=signed).status_code == 404
    assert world.delete(f"/admin/v1/widgets/{widget}", headers=signed).status_code == 404

    # A release publishes the widget file again, here with a change: a new version, still not served.
    publish = Store.publish_widget
    run(database_url, lambda records: publish(Store(records.engine), widget, world.a, titled(world, "Again"), "seed"))
    assert served(database_url, widget) == 404
    entries = world.get(f"/admin/v1/audit?tenant={world.a}&widget={widget}", headers=signed).json()
    assert ("widget.delete", f"admin_a-{world.tag}") in [(e["action"], e["actor"]) for e in entries]


def test_a_tenant_is_deleted_once_its_widgets_are_and_takes_its_people_and_secrets_with_it(world, database_url):
    platform = bearer(world, "platform")
    assert world.delete(f"/admin/v1/tenants/{world.a}", headers=platform).status_code == 409  # its widget is there
    assert world.delete(f"/admin/v1/widgets/w_{world.a}", headers=platform).status_code == 204
    assert world.delete(f"/admin/v1/tenants/{world.a}", headers=platform).status_code == 204

    assert world.a not in [t["tenant_id"] for t in world.get("/admin/v1/tenants", headers=platform).json()]
    for person in ("admin_a", "viewer_a"):
        assert world.get("/admin/v1/me", headers=bearer(world, person)).status_code == 403  # no longer one of ours
    assert world.get("/admin/v1/me", headers=bearer(world, "admin_b")).status_code == 200
    assert run(database_url, lambda records: records.secret_names(world.a)) == []
    made = {"document": document(tenant_id=world.a)}
    assert world.post(f"/admin/v1/tenants/{world.a}/widgets", json=made, headers=platform).status_code == 404
    assert world.delete(f"/admin/v1/tenants/{world.a}", headers=platform).status_code == 404

    # The widget file names the tenant again at a release: it stays deleted, and the widget is not served.
    widget, publish = f"w_late{world.tag}", Store.publish_widget
    run(database_url, lambda records: publish(Store(records.engine), widget, world.a, document(tenant_id=world.a)))
    assert served(database_url, widget) == 404
    assert world.a not in [t["tenant_id"] for t in world.get("/admin/v1/tenants", headers=platform).json()]
    deleted = world.get(f"/admin/v1/audit?tenant={world.a}", headers=platform).json()
    entry = next(e for e in deleted if e["action"] == "tenant.delete")
    assert (entry["actor"], entry["detail"]) == (
        f"platform-{world.tag}",
        {"name": f"Tenant {world.a}", "administrators": 2, "secrets": 1},
    )


def test_two_people_editing_one_draft_cannot_overwrite_each_other_unseen(world):
    path = f"/admin/v1/widgets/w_{world.a}/draft"
    ana, ben = bearer(world, "admin_a"), bearer(world, "platform")
    assert world.get(path, headers=ana).json()["revision"] == 0  # never edited: the live version

    assert world.put(path, json={"revision": 0, "document": titled(world, "Ana's")}, headers=ana).json() == {
        "revision": 1
    }
    late = world.put(path, json={"revision": 0, "document": titled(world, "Ben's")}, headers=ben)
    assert late.status_code == 409 and late.json()["code"] == "conflict"
    current = world.get(path, headers=ben).json()
    assert (current["revision"], current["document"]["public"]["title"]) == (1, "Ana's")
    assert world.put(path, json={"revision": 1, "document": titled(world, "Ben's")}, headers=ben).json() == {
        "revision": 2
    }
    stale = world.post(f"/admin/v1/widgets/w_{world.a}/publish", json={"revision": 1}, headers=ana)
    assert stale.json()["code"] == "conflict"  # Ana publishes what she saw, or nothing


def test_a_draft_with_faults_is_refused_with_every_fault_named(world):
    bad = document(tenant_id=world.a, allowed_domains=["http://example.org", "https://*.ac.uk"])
    bad["public"] = {**PUBLIC, "brand_color": "purple"}
    reply = world.put(
        f"/admin/v1/widgets/w_{world.a}/draft", json={"revision": 0, "document": bad}, headers=bearer(world, "admin_a")
    )

    assert reply.status_code == 400 and reply.json()["code"] == "invalid_request"
    faults = reply.json()["faults"]
    assert len(faults) == 3 and any("brand_color" in f for f in faults) and any("*.ac.uk" in f for f in faults)
    moved = world.put(
        f"/admin/v1/widgets/w_{world.a}/draft",
        json={"revision": 0, "document": document(tenant_id=world.b)},
        headers=bearer(world, "platform"),
    )
    assert "stays in its own tenant" in moved.json()["faults"][0]


def test_rollback_and_comparing_versions(world):
    signed = bearer(world, "admin_a")
    widget = f"/admin/v1/widgets/w_{world.a}"
    world.put(f"{widget}/draft", json={"revision": 0, "document": titled(world, "Two")}, headers=signed)
    assert world.post(f"{widget}/publish", json={"revision": 1}, headers=signed).json() == {"version": 2}

    assert world.get(f"{widget}/compare?from=1&to=2", headers=signed).json() == [
        {"path": "public.title", "from": PUBLIC["title"], "to": "Two"}
    ]
    assert world.post(f"{widget}/rollback", json={"version": 1}, headers=signed).json() == {"version": 3}
    assert world.get(f"{widget}/compare?from=1&to=3", headers=signed).json() == []
    assert [v["version"] for v in world.get(f"{widget}/versions", headers=signed).json()] == [3, 2, 1]
    assert world.get(f"{widget}/versions/9", headers=signed).status_code == 404
    entries = world.get(f"/admin/v1/audit?widget=w_{world.a}", headers=signed).json()
    assert [(e["action"], e["version"]) for e in entries[:3]] == [("rollback", 3), ("publish", 2), ("draft.save", None)]


# Feedback (M10): visitors' ratings read in the console, by the widget's own tenant


def test_a_widgets_feedback_is_read_with_its_question_and_answer_by_its_own_tenant_only(world, database_url):
    widget = f"w_{world.a}"
    ratings = [("like", None, "signed_in"), ("dislike", "Too vague.", "anonymous"), ("dislike", None, "anonymous")]

    async def rate(records):
        store = Store(records.engine)
        for n, (rating, comment, kind) in enumerate(ratings):
            owner = Owner(world.a, widget, f"u_{secrets.token_hex(4)}")
            chat = await store.create_conversation(owner)
            turn = await store.start_turn(owner, chat.id, f"k_{n}", f"Question {n}?", 1)
            await store.finish(turn.answer_id, "complete", [{"type": "markdown", "text": f"Answer {n}."}], None)
            await store.rate(owner, kind, chat.id, turn.answer_id, rating, comment)

    run(database_url, rate)
    signed, url = bearer(world, "viewer_a"), f"/admin/v1/widgets/{widget}/feedback"  # a viewer may read it

    page = world.get(url, headers=signed).json()
    assert page["counts"] == {"like": 1, "dislike": 2} and page["next"] is None
    assert [(i["question"], i["answer"], i["rating"], i["comment"], i["visitor"]) for i in page["items"]] == [
        ("Question 2?", "Answer 2.", "dislike", None, "anonymous"),
        ("Question 1?", "Answer 1.", "dislike", "Too vague.", "anonymous"),
        ("Question 0?", "Answer 0.", "like", None, "signed_in"),
    ]
    assert "u_" not in json.dumps(page)  # whether a visitor was signed in, never who

    first = world.get(f"{url}?rating=dislike&limit=1", headers=signed).json()
    rest = world.get(f"{url}?rating=dislike&limit=1&before={first['next']}", headers=signed).json()
    assert [i["question"] for i in first["items"] + rest["items"]] == ["Question 2?", "Question 1?"]
    assert rest["next"] is None
    assert world.get(url, headers=bearer(world, "admin_b")).json()["code"] == "not_found"


# Secrets (M8-T4, T5): sealed, never returned, scoped to their tenant


def test_profiles_and_shared_secrets_are_never_returned_nor_stored_in_clear(world, database_url):
    signed = bearer(world, "admin_a")
    body = {**FAKE, "api_key": "key-only-pf-knows", "password": "password-only-pf-knows"}
    profile = world.put(f"/admin/v1/tenants/{world.a}/agent-profiles/pf-college", json=body, headers=signed)
    assert profile.json() == {"name": "pf-college"}
    made = world.post(f"/admin/v1/tenants/{world.a}/host-secrets/portal", headers=signed).json()

    listed = world.get(f"/admin/v1/tenants/{world.a}/secrets", headers=signed)
    assert {(s["kind"], s["name"]) for s in listed.json()} >= {("profile", "pf-college"), ("host", "portal")}
    stored = run(database_url, raw_secrets)
    for words in ("key-only-pf-knows", "password-only-pf-knows", made["secret"]):
        assert words not in listed.text and words.encode() not in stored
    audit = world.get(f"/admin/v1/audit?tenant={world.a}&limit=3", headers=signed).text
    assert "pf-college" in audit and "password-only-pf-knows" not in audit and made["secret"] not in audit


async def raw_secrets(records) -> bytes:
    async with records.engine.connect() as db:
        return b"".join(row.sealed + row.nonce for row in await db.execute(text("SELECT sealed, nonce FROM secrets")))


def signed_by(made: dict, widget: str) -> str:
    now = int(time.time())
    claims = {"iss": "college-portal", "aud": widget, "sub": "resident-7", "iat": now, "exp": now + 300}
    claims["jti"] = secrets.token_hex(8)
    return jwt.encode(claims, made["secret"], algorithm="HS256", headers={"kid": made["key_id"]})


def test_a_new_shared_secret_works_at_once_and_the_one_before_stays_valid_until_the_next(world, database_url):
    signed = bearer(world, "admin_a")
    made = [world.post(f"/admin/v1/tenants/{world.a}/host-secrets/portal", headers=signed).json() for _ in range(3)]
    identity = {"provider": "portal", "issuer": "college-portal", "secret": "portal"}
    widget = f"w_signed{world.tag}"
    signed_in = document(tenant_id=world.a, sign_in="signed_in", identity=identity)
    run(database_url, lambda records: Store(records.engine).publish_widget(widget, world.a, signed_in, "setup"))

    with TestClient(gateway(Settings(database_url=database_url, session_keys=KEYS, secrets_key=KEY))) as chat:

        def start(secret: dict) -> int:
            body = {"widget_id": widget, "host_token": signed_by(secret, widget)}
            return chat.post("/v1/sessions", json=body).status_code

        assert [start(made[2]), start(made[1]), start(made[0])] == [200, 200, 403]


def test_a_widget_points_only_at_its_own_tenants_secrets(world):
    a_admin, platform = bearer(world, "admin_a"), bearer(world, "platform")
    create = f"/admin/v1/tenants/{world.a}/widgets"
    b_only = {**FAKE, "api_key": "k", "password": "p"}
    world.put(f"/admin/v1/tenants/{world.b}/agent-profiles/b-only", json=b_only, headers=platform)

    def make(profile: str, who: dict):
        return world.post(create, json={"document": document(tenant_id=world.a, agent_profile=profile)}, headers=who)

    others = make("b-only", a_admin)
    assert others.status_code == 400 and "no connection profile named b-only" in others.json()["faults"][0]
    assert make("platform-only", a_admin).status_code == 400  # a platform profile is the platform's to choose
    made = make("platform-only", platform)
    assert made.status_code == 201
    renamed = titled(world, "Renamed") | {"agent_profile": "platform-only"}
    draft = f"/admin/v1/widgets/{made.json()['widget_id']}/draft"
    assert world.put(draft, json={"revision": 1, "document": renamed}, headers=a_admin).json() == {"revision": 2}


def test_test_connection_says_whether_pf_signs_in_and_reveals_nothing(world, fake_pf):
    signed = bearer(world, "admin_a")
    good = pf_profile(fake_pf).model_dump(mode="json") | {"api_key": "fake-api-key", "password": "fake-password"}
    profiles = {"good": good, "wrong": good | {"password": "wrong"}, "down": good | {"base_url": "http://127.0.0.1:9"}}
    replies = {}
    for name, body in profiles.items():
        world.put(f"/admin/v1/tenants/{world.a}/agent-profiles/{name}", json=body, headers=signed)
        replies[name] = world.post(f"/admin/v1/tenants/{world.a}/agent-profiles/{name}/test", headers=signed)

    assert replies["good"].json() == {"connected": True}
    assert replies["wrong"].json() == {"connected": False, "advice": "check the profile's credentials"}
    assert replies["down"].json()["connected"] is False
    assert not any("127.0.0.1" in reply.text or "fake-" in reply.text for reply in replies.values())
    assert world.post(f"/admin/v1/tenants/{world.a}/agent-profiles/nothing/test", headers=signed).status_code == 404


def test_a_profiles_fields_change_alone_and_the_rest_are_kept_sealed(world, database_url, fake_pf):
    signed = bearer(world, "admin_a")
    good = pf_profile(fake_pf).model_dump(mode="json") | {"api_key": "fake-api-key", "password": "fake-password"}
    path = f"/admin/v1/tenants/{world.a}/agent-profiles/pf-fixed"
    world.put(path, json=good | {"agent_version_id": "the-agent-not-its-version"}, headers=signed)

    fixed = world.patch(path, json={"agent_version_id": good["agent_version_id"]}, headers=signed)

    assert fixed.json() == {"name": "pf-fixed"}
    assert run(database_url, lambda records: opened(records, world.a, "pf-fixed")) == good
    assert world.post(f"{path}/test", headers=signed).json() == {"connected": True}
    shown = world.get(path, headers=signed)
    assert shown.json() == {field: value for field, value in good.items() if field not in ("api_key", "password")}
    assert "fake-api-key" not in shown.text and "fake-password" not in shown.text
    never = f"/admin/v1/tenants/{world.a}/agent-profiles/never-saved"
    assert world.patch(never, json={"tenant": "x"}, headers=signed).status_code == 404
    assert world.patch(path, json={"apikey": "typo"}, headers=signed).status_code == 400


async def opened(records, tenant_id: str, name: str) -> dict:
    async with records.engine.connect() as db:
        query = "SELECT key_id, nonce, sealed FROM secrets WHERE tenant_id = :t AND kind = 'profile' AND name = :n"
        row = (await db.execute(text(query), {"t": tenant_id, "n": name})).one()
    return json.loads(Vault(KEY).open(row.key_id, row.nonce, row.sealed, f"{tenant_id}/profile/{name}"))


def test_a_tenants_own_profile_answers_its_widgets_through_the_gateway(world, database_url, fake_pf):
    good = pf_profile(fake_pf).model_dump(mode="json") | {"api_key": "fake-api-key", "password": "fake-password"}
    world.put(f"/admin/v1/tenants/{world.a}/agent-profiles/pf-staging", json=good, headers=bearer(world, "admin_a"))

    with TestClient(gateway(Settings(database_url=database_url, session_keys=KEYS, secrets_key=KEY))) as chat:
        session = chat.post("/v1/sessions", json={"widget_id": f"w_{world.a}", "host_token": None}).json()
        auth = {"authorization": f"Bearer {session['token']}"}
        conversation = chat.post("/v1/conversations", headers=auth).json()["id"]
        question = {"text": "Hello", "client_message_id": "c1"}
        reply = chat.post(f"/v1/conversations/{conversation}/messages", json=question, headers=auth)
        assert "message.completed" in reply.text


def test_sealed_secrets_open_only_where_they_were_sealed_and_with_a_key_held():
    old, new = new_key(), new_key()
    sealed = Vault(old).seal("s3cret", "t_a/host/portal")

    assert Vault(f"{new},{old}").open(*sealed, "t_a/host/portal") == "s3cret"  # a rotated key still opens
    with pytest.raises(ValueError, match="does not open here"):
        Vault(old).open(*sealed, "t_b/host/portal")  # moved to another tenant
    with pytest.raises(ValueError, match="no key"):
        Vault(new).open(*sealed, "t_a/host/portal")
    tampered = (sealed[0], sealed[1], bytes([sealed[2][0] ^ 1]) + sealed[2][1:])
    with pytest.raises(ValueError):
        Vault(old).open(*tampered, "t_a/host/portal")
    for bad in ("", "k1", "k1:short", "k1:" + "!" * 43):
        with pytest.raises(ValueError):
            Vault(bad)


PNG = b"\x89PNG\r\n\x1a\n"  # the opening bytes are all the check reads


def upload(world, who: str, tenant_id: str, data: bytes, kind: str):
    headers = {**bearer(world, who), "content-type": kind}
    return world.post(f"/admin/v1/tenants/{tenant_id}/images", content=data, headers=headers)


def test_images_are_uploaded_to_ones_own_tenant_checked_kept_once_and_served_to_any_page(world, database_url):
    a, b = f"t_a{world.tag}", f"t_b{world.tag}"
    data = PNG + secrets.token_bytes(32)

    assert [upload(world, who, a, data, "image/png").status_code for who in ROLES] == [201, 201, 403]
    assert upload(world, "admin_a", b, data, "image/png").status_code == 404
    refused = [
        (b"<svg onload='alert(1)'/>", "image/svg+xml"),  # can carry script
        (b"<svg onload='alert(1)'/>", "image/png"),  # says it is a picture, is not
        (PNG + bytes(8), "image/jpeg"),  # a picture, not the kind it says
        (b"RIFF\x00\x00\x00\x00AVI LIST", "image/webp"),
        (PNG + bytes(64 * 1024), "image/png"),  # over the limit
    ]
    assert [upload(world, "admin_a", a, body, kind).status_code for body, kind in refused] == [400] * 5
    digest = upload(world, "admin_a", a, data, "image/png").json()["digest"]
    assert digest == hashlib.sha256(data).hexdigest()
    entries = world.get(f"/admin/v1/audit?tenant={a}", headers=bearer(world, "platform")).json()
    assert [e["detail"]["digest"] for e in entries if e["action"] == "image.add"] == [digest]  # kept once

    with TestClient(gateway(Settings(database_url=database_url))) as chat:
        served = chat.get(f"/v1/images/{digest}")
        assert (served.content, served.headers["content-type"]) == (data, "image/png")
        assert served.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert served.headers["cross-origin-resource-policy"] == "cross-origin"  # the launcher shows it on any site
        assert chat.get(f"/v1/images/{'0' * 64}").status_code == 404
        assert chat.get("/v1/images/not-a-digest").status_code == 400
    assert world.get(f"/v1/images/{digest}").content == data  # the console's preview, on the console's address


def test_the_admin_api_description_file_matches_the_routes():
    from ucp.admin.openapi import OPENAPI_FILE, openapi_text

    stale = "Run: cd backend && uv run python -m ucp.admin.openapi"
    assert OPENAPI_FILE.read_text(encoding="utf-8") == openapi_text(), stale


# The console (M9): where it signs in, and its page


def test_the_console_learns_where_to_sign_in_without_signing_in(world):
    found = world.get("/admin/v1/sign-in").json()

    assert found == {
        "client_id": AUDIENCE,
        "authorization_endpoint": f"{world.provider.base_url}/authorize",
        "token_endpoint": f"{world.provider.base_url}/token",
    }


def test_the_console_page_is_served_for_any_route_and_may_be_framed_by_no_site(database_url, provider, tmp_path):  # noqa: F811
    dist = tmp_path / "console" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>Console</title>")
    (dist / "assets" / "index-abc.js").write_text("/* console */")
    settings = Settings(
        database_url=database_url, web_dir=tmp_path, admin_issuer=provider.base_url, admin_audience=AUDIENCE
    )

    with TestClient(admin.create_app(settings)) as client:
        for route in ("/", "/widgets/w_1/look"):
            page = client.get(route)
            assert page.text == "<!doctype html><title>Console</title>"
            policy = page.headers["content-security-policy"]
            assert "frame-ancestors 'none'" in policy and f"connect-src 'self' {provider.base_url};" in policy
        assert client.get("/assets/index-abc.js").headers["cache-control"] == "public, max-age=31536000, immutable"
        assert client.get("/assets/nothing.js").status_code == 404
        assert client.get("/admin/v1/me").json()["code"] == "sign_in_required"  # the API stays the API


def test_the_chat_itself_is_the_consoles_preview_framed_by_the_console_only(database_url, provider, tmp_path):  # noqa: F811
    for app, page in (("console", "<title>Console</title>"), ("widget", "<title>Chat</title>")):
        (tmp_path / app / "dist" / "assets").mkdir(parents=True)
        (tmp_path / app / "dist" / "index.html").write_text(page)
    (tmp_path / "widget" / "dist" / "assets" / "index-chat.js").write_text("/* chat */")
    settings = Settings(
        database_url=database_url, web_dir=tmp_path, admin_issuer=provider.base_url, admin_audience=AUDIENCE
    )

    with TestClient(admin.create_app(settings)) as client:
        preview = client.get("/preview")
        assert preview.text == "<title>Chat</title>"
        assert "frame-ancestors 'self'" in preview.headers["content-security-policy"]
        assert "connect-src 'none'" in preview.headers["content-security-policy"]
        assert client.get("/assets/index-chat.js").text == "/* chat */"
        assert "frame-src 'self'" in client.get("/").headers["content-security-policy"]


def test_refused_sign_ins_slow_an_address_down_while_signed_in_administrators_are_not(world, monkeypatch):
    monkeypatch.setattr(admin, "ATTEMPTS_PER_MINUTE", 3)

    assert [world.get("/admin/v1/me").status_code for _ in range(4)] == [401, 401, 401, 429]
    assert [world.get("/admin/v1/me", headers=bearer(world, "viewer_a")).status_code for _ in range(5)] == [200] * 5

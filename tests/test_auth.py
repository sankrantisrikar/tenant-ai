"""Tokens are verified on every request and roles limit what a caller can do."""
import jwt
import pytest

from app.auth import mint_token
from app.config import Settings

from .conftest import TENANT_A

PROTECTED = [("get", "/v1/documents"), ("get", "/v1/documents/abc"), ("post", "/v1/documents"),
             ("delete", "/v1/documents/abc"), ("post", "/v1/summarize"), ("post", "/v1/ask"),
             ("get", "/v1/usage/costs")]


@pytest.mark.parametrize("method,path", PROTECTED)
def test_missing_token_rejected_on_every_route(ctx, method, path):
    assert ctx.client.request(method, path).status_code == 401


def test_expired_token_rejected(ctx):
    assert ctx.client.get("/v1/documents", headers=ctx.auth(ttl_seconds=-10)).status_code == 401


def test_tampered_payload_rejected(ctx):
    """Swap the payload for one that claims another tenant, keep the old signature."""
    good = mint_token(ctx.settings, TENANT_A, "user-1", "viewer")
    forged = mint_token(ctx.settings, "tenant_birch", "user-1", "admin")
    header, _, signature = good.split(".")
    tampered = ".".join([header, forged.split(".")[1], signature])
    r = ctx.client.get("/v1/documents", headers={"Authorization": f"Bearer {tampered}"})
    assert r.status_code == 401


def test_token_signed_with_wrong_key_rejected(ctx):
    other = Settings(signing_keys={"k1": "a-different-secret-key-0123456789-abcdef"})
    token = mint_token(other, TENANT_A, "user-1", "admin")
    assert ctx.client.get("/v1/documents",
                          headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_unsigned_alg_none_token_rejected(ctx):
    claims = {"sub": "u", "tenant_id": TENANT_A, "role": "admin", "iat": 1, "exp": 9999999999,
              "iss": ctx.settings.jwt_issuer, "aud": ctx.settings.jwt_audience}
    token = jwt.encode(claims, None, algorithm="none", headers={"kid": "k1"})
    assert ctx.client.get("/v1/documents",
                          headers={"Authorization": f"Bearer {token}"}).status_code == 401


@pytest.mark.parametrize("claim,value", [("role", "superuser"), ("tenant_id", ""),
                                         ("aud", "another-api"), ("tenant_id", None)])
def test_bad_claims_rejected(ctx, claim, value):
    claims = {"sub": "u", "tenant_id": TENANT_A, "role": "admin", "iat": 1, "exp": 9999999999,
              "iss": ctx.settings.jwt_issuer, "aud": ctx.settings.jwt_audience, claim: value}
    if value is None:
        del claims[claim]
    token = jwt.encode(claims, ctx.settings.signing_keys["k1"], algorithm="HS256",
                       headers={"kid": "k1"})
    assert ctx.client.get("/v1/documents",
                          headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_garbage_token_rejected(ctx):
    assert ctx.client.get("/v1/documents",
                          headers={"Authorization": "Bearer not.a.jwt"}).status_code == 401


def test_key_rotation_old_key_valid_until_removed(make_ctx):
    """Runbook step: add a new key first, keep the old one for verification, then drop it."""
    old, new = "old-signing-key-0123456789-abcdefghijkl", "new-signing-key-0123456789-abcdefghijkl"
    before = Settings(signing_keys={"k1": old})
    old_token = {"Authorization": f"Bearer {mint_token(before, TENANT_A, 'u', 'admin')}"}
    during = make_ctx(signing_keys={"k2": new, "k1": old})
    assert during.settings.active_kid == "k2"
    assert during.client.get("/v1/documents", headers=old_token).status_code == 200
    assert during.client.get("/v1/documents", headers=during.auth()).status_code == 200
    after = make_ctx(signing_keys={"k2": new})
    assert after.client.get("/v1/documents", headers=old_token).status_code == 401


def test_viewer_cannot_write_or_delete(two_tenants):
    ctx, doc_a, _ = two_tenants
    viewer = ctx.auth(role="viewer")
    r = ctx.client.post("/v1/documents", json={"title": "t", "content": "c"}, headers=viewer)
    assert r.status_code == 403
    assert ctx.client.delete(f"/v1/documents/{doc_a['id']}", headers=viewer).status_code == 403
    assert ctx.client.get(f"/v1/documents/{doc_a['id']}", headers=viewer).status_code == 200
    assert len(ctx.client.get("/v1/documents", headers=viewer).json()["documents"]) == 1


def test_member_can_write_but_not_delete_or_see_costs(two_tenants):
    ctx, doc_a, _ = two_tenants
    member = ctx.auth(role="member")
    r = ctx.client.post("/v1/documents", json={"title": "t", "content": "c"}, headers=member)
    assert r.status_code == 201
    assert ctx.client.delete(f"/v1/documents/{doc_a['id']}", headers=member).status_code == 403
    assert ctx.client.get("/v1/usage/costs", headers=member).status_code == 403
    assert ctx.client.get("/v1/usage/costs", headers=ctx.auth(role="viewer")).status_code == 403

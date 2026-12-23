"""Supabase sign-in: token verification, guest isolation, claiming a guest workspace."""
import time

import jwt
import mongomock
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

import auth
import main
import mongo_client
import security

URL = "https://testproj.supabase.co"
KEY = ec.generate_private_key(ec.SECP256R1())
OTHER_KEY = ec.generate_private_key(ec.SECP256R1())
SUB = "6a1f0c2e-0000-4000-8000-000000000001"


def token(key=KEY, alg="ES256", **over):
    claims = {"sub": SUB, "aud": "authenticated", "iss": f"{URL}/auth/v1", "exp": int(time.time()) + 600,
              "email": "user@example.com", **over}
    return jwt.encode(claims, key, algorithm=alg)


class FakeJWKS:
    def get_signing_key_from_jwt(self, _token):
        return type("K", (), {"key": KEY.public_key()})()


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", URL)
    monkeypatch.delenv("ALLOW_GUESTS", raising=False)
    monkeypatch.setattr(auth, "_jwks_client", lambda url: FakeJWKS())
    security._hits.clear()


def me(headers):
    return TestClient(main.app).get("/me", headers=headers)


def bearer(t):
    return {"Authorization": f"Bearer {t}"}


def test_valid_token_signs_in():
    r = me(bearer(token()))
    assert r.status_code == 200 and r.json() == {"user_id": f"auth:{SUB}", "signed_in": True}


@pytest.mark.parametrize("bad", [
    lambda: token(exp=int(time.time()) - 10),          # expired
    lambda: token(aud="anon"),                          # wrong audience
    lambda: token(iss="https://evil.supabase.co/auth/v1"),  # another project
    lambda: token(key=OTHER_KEY),                       # forged signature
    lambda: jwt.encode({"sub": SUB, "aud": "authenticated", "iss": f"{URL}/auth/v1",
                        "exp": int(time.time()) + 600}, "secret", algorithm="HS256"),  # alg switch
    lambda: "not-a-jwt",
])
def test_bad_tokens_are_rejected(bad):
    assert me(bearer(bad())).status_code == 401


def test_guest_header_cannot_claim_an_account_id():
    assert me({"X-User-Id": f"auth:{SUB}"}).status_code == 400


def test_guests_can_be_turned_off(monkeypatch):
    monkeypatch.setenv("ALLOW_GUESTS", "false")
    assert me({"X-User-Id": "guest-0000-0001"}).status_code == 401
    assert me(bearer(token())).status_code == 200


def test_sign_in_disabled_without_supabase_url(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "")
    assert me(bearer(token())).status_code == 401
    assert me({"X-User-Id": "guest-0000-0001"}).json()["signed_in"] is False


@pytest.fixture
def db(monkeypatch):
    client = mongomock.MongoClient()
    monkeypatch.setenv("MONGODB_URI", "mongodb://mock")
    monkeypatch.setattr(mongo_client, "get_db", lambda: client["metadata_catalog"])
    monkeypatch.setattr(main, "index_catalog", lambda *a: 0)
    return client["metadata_catalog"]


def test_claim_moves_guest_workspace_into_account(db):
    c = TestClient(main.app)
    guest = {"X-User-Id": "guest-0000-0001"}
    cid = c.post("/samples/clinic/load", headers=guest).json()["catalog_id"]
    db["chat_sessions"].insert_one({"session_id": "s1", "user_id": "guest-0000-0001", "messages": []})
    # Before claiming, the account cannot see the guest's catalog.
    assert c.get(f"/catalogs/{cid}", headers=bearer(token())).status_code == 404
    r = c.post("/auth/claim", headers=bearer(token()), json={"guest_id": "guest-0000-0001"})
    assert r.status_code == 200 and r.json()["moved"]["catalog_entries"] == 1
    assert r.json()["moved"]["chat_sessions"] == 1
    assert c.get(f"/catalogs/{cid}", headers=bearer(token())).status_code == 200
    assert c.get(f"/catalogs/{cid}", headers=guest).status_code == 404


def test_claim_needs_sign_in_and_a_valid_guest_id(db):
    c = TestClient(main.app)
    assert c.post("/auth/claim", headers={"X-User-Id": "guest-0000-0002"},
                  json={"guest_id": "guest-0000-0001"}).status_code == 401
    assert c.post("/auth/claim", headers=bearer(token()),
                  json={"guest_id": "auth:someone-else"}).status_code == 400

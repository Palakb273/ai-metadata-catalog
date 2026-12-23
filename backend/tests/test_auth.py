"""Google sign-in: token verification, guest isolation, claiming a guest workspace."""
import time

import jwt
import mongomock
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi.testclient import TestClient

import auth
import main
import mongo_client
import security

CLIENT = "1234-test.apps.googleusercontent.com"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
SUB = "109876543210987654321"


def token(key=KEY, alg="RS256", **over):
    now = int(time.time())
    claims = {"sub": SUB, "aud": CLIENT, "iss": "https://accounts.google.com", "iat": now, "exp": now + 600,
              "email": "user@example.com", "email_verified": True, **over}
    return jwt.encode(claims, key, algorithm=alg)


class FakeJWKS:
    def get_signing_key_from_jwt(self, _token):
        return type("K", (), {"key": KEY.public_key()})()


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", CLIENT)
    monkeypatch.delenv("ALLOW_GUESTS", raising=False)
    monkeypatch.setattr(auth, "_jwks_client", lambda: FakeJWKS())
    security._hits.clear()


def me(headers):
    return TestClient(main.app).get("/me", headers=headers)


def bearer(t):
    return {"Authorization": f"Bearer {t}"}


def test_valid_token_signs_in():
    r = me(bearer(token()))
    assert r.status_code == 200 and r.json() == {"user_id": f"google:{SUB}", "signed_in": True}


def test_both_google_issuer_spellings_are_accepted():
    assert me(bearer(token(iss="accounts.google.com"))).status_code == 200


@pytest.mark.parametrize("bad", [
    lambda: token(exp=int(time.time()) - 10),          # expired
    lambda: token(aud="another-app.apps.googleusercontent.com"),  # issued for another app
    lambda: token(iss="https://evil.example.com"),       # not Google
    lambda: token(key=OTHER_KEY),                       # forged signature
    lambda: jwt.encode({"sub": SUB, "aud": CLIENT, "iss": "https://accounts.google.com",
                        "iat": int(time.time()), "exp": int(time.time()) + 600}, "secret", algorithm="HS256"),  # alg switch
    lambda: token(key=ec.generate_private_key(ec.SECP256R1()), alg="ES256"),  # alg Google doesn't use
    lambda: "not-a-jwt",
])
def test_bad_tokens_are_rejected(bad):
    assert me(bearer(bad())).status_code == 401


def test_guest_header_cannot_claim_an_account_id():
    assert me({"X-User-Id": f"google:{SUB}"}).status_code == 400


def test_guests_can_be_turned_off(monkeypatch):
    monkeypatch.setenv("ALLOW_GUESTS", "false")
    assert me({"X-User-Id": "guest-0000-0001"}).status_code == 401
    assert me(bearer(token())).status_code == 200


def test_sign_in_disabled_without_client_id(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "")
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
                  json={"guest_id": "google:someone-else"}).status_code == 400

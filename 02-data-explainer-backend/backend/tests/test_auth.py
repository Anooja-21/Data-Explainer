def test_signup_and_login(client):
    resp = client.post(
        "/api/v1/auth/signup",
        json={"name": "Ada Lovelace", "email": "ada@example.com", "password": "supersecret1"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["user"]["email"] == "ada@example.com"
    assert "access_token" in body

    resp2 = client.post(
        "/api/v1/auth/signup",
        json={"name": "Ada", "email": "ada@example.com", "password": "supersecret1"},
    )
    assert resp2.status_code == 409

    resp3 = client.post(
        "/api/v1/auth/login",
        json={"email": "ada@example.com", "password": "supersecret1"},
    )
    assert resp3.status_code == 200
    assert resp3.json()["user"]["email"] == "ada@example.com"

    resp4 = client.post(
        "/api/v1/auth/login",
        json={"email": "ada@example.com", "password": "wrong"},
    )
    assert resp4.status_code == 401


def test_protected_route_requires_token(client):
    resp = client.get("/api/v1/datasets")
    assert resp.status_code == 401

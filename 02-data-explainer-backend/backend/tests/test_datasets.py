import io


def _auth_headers(client):
    resp = client.post(
        "/api/v1/auth/signup",
        json={"name": "Test User", "email": "test@example.com", "password": "supersecret1"},
    )
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _sample_csv() -> bytes:
    rows = ["month,region,revenue"]
    data = [
        ("2026-01", "West", 1000),
        ("2026-02", "West", 1100),
        ("2026-03", "West", 1050),
        ("2026-04", "West", 1900),
        ("2026-05", "West", 2000),
        ("2026-06", "West", 2100),
        ("2026-01", "East", 800),
        ("2026-02", "East", 850),
        ("2026-03", "East", 900),
        ("2026-04", "East", 950),
        ("2026-05", "East", 999),
        ("2026-06", "East", 1010),
    ]
    for month, region, revenue in data:
        rows.append(f"{month},{region},{revenue}")
    return ("\n".join(rows)).encode("utf-8")


def test_upload_and_full_analysis_flow(client):
    headers = _auth_headers(client)
    files = {"file": ("q2_sales.csv", io.BytesIO(_sample_csv()), "text/csv")}
    resp = client.post("/api/v1/datasets/upload", headers=headers, files=files)
    assert resp.status_code == 201
    body = resp.json()
    dataset_id = body["dataset_id"]
    assert body["upload_status"] == "completed"

    resp = client.get(f"/api/v1/datasets/{dataset_id}", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["row_count"] == 12

    resp = client.get(f"/api/v1/datasets/{dataset_id}/profile", headers=headers)
    assert resp.status_code == 200
    columns = {c["column_name"] for c in resp.json()["columns"]}
    assert {"month", "region", "revenue"} <= columns

    resp = client.get(f"/api/v1/datasets/{dataset_id}/insights", headers=headers)
    assert resp.status_code == 200
    insights = resp.json()["insights"]
    assert len(insights) >= 1
    types = {i["type"] for i in insights}
    assert "summary" in types

    resp = client.get(f"/api/v1/datasets/{dataset_id}/charts", headers=headers)
    assert resp.status_code == 200
    assert len(resp.json()["charts"]) >= 1

    resp = client.get(f"/api/v1/datasets/{dataset_id}/export/json", headers=headers)
    assert resp.status_code == 200

    resp = client.get(f"/api/v1/datasets/{dataset_id}/export/pdf", headers=headers)
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"

    if insights:
        insight_id = insights[0]["insight_id"]
        resp = client.post(
            f"/api/v1/insights/{insight_id}/feedback",
            headers=headers,
            json={"helpful": True},
        )
        assert resp.status_code == 204

    resp = client.delete(f"/api/v1/datasets/{dataset_id}", headers=headers)
    assert resp.status_code == 204
    resp = client.get(f"/api/v1/datasets/{dataset_id}", headers=headers)
    assert resp.status_code == 404


def test_empty_csv_rejected(client):
    headers = _auth_headers(client)
    files = {"file": ("empty.csv", io.BytesIO(b""), "text/csv")}
    resp = client.post("/api/v1/datasets/upload", headers=headers, files=files)
    assert resp.status_code == 400


def test_non_csv_rejected(client):
    headers = _auth_headers(client)
    files = {"file": ("virus.exe", io.BytesIO(b"binary junk"), "application/octet-stream")}
    resp = client.post("/api/v1/datasets/upload", headers=headers, files=files)
    assert resp.status_code == 400


def test_isolated_between_users(client):
    headers_a = _auth_headers(client)
    files = {"file": ("q2_sales.csv", io.BytesIO(_sample_csv()), "text/csv")}
    resp = client.post("/api/v1/datasets/upload", headers=headers_a, files=files)
    dataset_id = resp.json()["dataset_id"]

    resp = client.post(
        "/api/v1/auth/signup",
        json={"name": "Other User", "email": "other@example.com", "password": "supersecret1"},
    )
    token_b = resp.json()["access_token"]
    headers_b = {"Authorization": f"Bearer {token_b}"}

    resp = client.get(f"/api/v1/datasets/{dataset_id}", headers=headers_b)
    assert resp.status_code == 404

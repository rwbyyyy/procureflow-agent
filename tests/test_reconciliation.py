import json
from datetime import date

from domain import Database
from reconciliation import Reconciliation


def test_reconciliation_approval_and_retry(tmp_path):
    service = Reconciliation(Database(tmp_path / "demo.sqlite"))
    task = service.start("atlas", "lin", "PO-1042")
    assert task["status"] == "awaiting_approval"
    assert task["result"]["deviation"] == "0.04"
    assert task["result"]["total_delta"] == "200.00"
    args = ("atlas", task["id"], "chen", "approve", "confirmed")
    assert service.decide(*args)["status"] == "approved"
    with service.store.connect() as db:
        saved = service.read(db, "atlas", task["id"])
    assert service.decide(*args) == saved


def test_changed_order_requires_recheck_after_restart(tmp_path):
    path = tmp_path / "demo.sqlite"
    service = Reconciliation(Database(path))
    task = service.start("atlas", "lin", "PO-1042")
    with service.store.connect() as db:
        source = service.source(db, "atlas", "PO-1042")
        source["order"]["version"] = "v2"
        db.execute("UPDATE reconciliation_sources SET evidence=? WHERE tenant=? AND order_number=?",
                   (json.dumps(source), "atlas", "PO-1042"))
    recovered = Reconciliation(Database(path))
    result = recovered.decide("atlas", task["id"], "chen", "approve", "confirmed")
    assert result["status"] == "needs_recheck"
    assert result["evidence"]["order"]["version"] == "v1"
    assert result["result"]["recheck"]["current"]["order"]["version"] == "v2"


def test_missing_expired_and_at_threshold(tmp_path):
    service = Reconciliation(Database(tmp_path / "demo.sqlite"))
    with service.store.connect() as db:
        source = service.source(db, "atlas", "PO-1042")
    today = date(2026, 12, 24)
    source["order"]["price"] = "51"
    assert service.evaluate(source, today)[0] == "verified"
    source["quote"]["expires"] = "2026-12-23"
    assert service.evaluate(source, today)[0] == "needs_information"
    source.pop("quote")
    assert service.evaluate(source, today)[0] == "needs_information"


def test_reconciliation_api_roles_and_tenant(tmp_path):
    from fastapi.testclient import TestClient

    from app import create_app

    with TestClient(create_app(tmp_path)) as client:
        def login(account):
            assert client.post("/api/login", json={"account": account, "password": "demo-2026"}).status_code == 200

        login("lin")
        created = client.post("/api/reconciliations", json={"order_number": "PO-1042"})
        assert created.status_code == 201
        url = "/api/reconciliations/" + created.json()["id"]
        decision = {"action": "approve", "comment": "确认报价偏差"}
        assert client.post(url + "/decision", json=decision).status_code == 403
        login("nova")
        assert client.get(url).status_code == 404
        login("chen")
        assert client.get(url).json()["status"] == "awaiting_approval"
        assert client.post(url + "/decision", json=decision).json()["status"] == "approved"


def test_practice_stale_snapshot_and_retry(tmp_path):
    from fastapi.testclient import TestClient

    from app import create_app

    with TestClient(create_app(tmp_path)) as client:
        assert "/practice" in client.get("/").text
        assert "/static/order_lab.js" in client.get("/practice").text
        for key in ("rules", "create", "review", "routes"):
            assert client.get("/practice/code/" + key).json()[0]["source"]
        client.post("/api/login", json={"account": "lin", "password": "demo-2026"})
        task = client.post("/api/reconciliations", json={"order_number": "PO-1042"}).json()
        change = "/practice/change/" + task["id"]
        assert client.post(change).json()["version"] == "v2"
        assert client.post(change).status_code == 409
        client.post("/api/login", json={"account": "chen", "password": "demo-2026"})
        assert client.post(change).status_code == 403
        url = "/api/reconciliations/" + task["id"] + "/decision"
        decision = {"action": "approve", "comment": "确认当前快照价差"}
        result = client.post(url, json=decision).json()
        assert result["status"] == "needs_recheck"
        assert client.post(url, json=decision).json() == result

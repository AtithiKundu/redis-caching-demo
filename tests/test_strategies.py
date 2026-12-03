"""Automatic tests. Run from the project folder:  python -m pytest -v

Strategy tests run on the simulated cache, and also on real Redis when the
'redis' package is installed and a server is running (otherwise skipped).
"""
import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app                      # noqa: E402
from benchmark import make_operations, run_benchmark   # noqa: E402
from cache import MemoryStore, create_store     # noqa: E402
from database import Database                   # noqa: E402
from strategies import CachingService, NotFound  # noqa: E402
from worker import WriteBehindWorker            # noqa: E402

DATA = {"name": "Changed", "category": "Test", "price": 999.0, "stock": 5}
TEST_PREFIX = "rcd-test:"


@pytest.fixture(params=["simulation", "redis"])
def service(request, tmp_path):
    if request.param == "simulation":
        store = MemoryStore()
    else:
        store, simulated, message = create_store("redis://localhost:6379/15")
        if simulated:
            pytest.skip(message)
    svc = CachingService(Database(str(tmp_path / "t.db")), store, TEST_PREFIX, ttl=60)
    svc.wipe()
    yield svc
    svc.wipe()


def db_price(svc, product_id=1):
    return svc.db.get_product(product_id)["price"]


def test_first_read_misses_then_hits(service):
    assert service.read(1, "cache_aside")["outcome"] == "miss"
    assert service.read(1, "cache_aside")["outcome"] == "hit"
    stats = service.stats()["cache_aside"]
    assert (stats["hits"], stats["misses"], stats["db_reads"]) == (1, 1, 1)
    assert stats["hit_ratio"] == 50.0


def test_ttl_expiry_causes_a_new_miss(service):
    service.ttl = 1
    service.read(1, "cache_aside")
    time.sleep(1.2)
    assert service.read(1, "cache_aside")["outcome"] == "miss"


def test_cache_aside_update_deletes_cached_copy(service):
    service.read(1, "cache_aside")
    service.update(1, DATA, "cache_aside")
    assert db_price(service) == 999
    assert service.store.get(service.product_key(1)) is None
    assert service.read(1, "cache_aside")["product"]["price"] == 999


def test_write_through_updates_both(service):
    service.update(1, DATA, "write_through")
    assert db_price(service) == 999
    result = service.read(1, "write_through")
    assert result["outcome"] == "hit" and result["product"]["price"] == 999


def test_write_behind_saves_later(service):
    service.update(1, DATA, "write_behind")
    assert db_price(service) == 850                      # SQLite still old
    assert service.read(1, "write_behind")["product"]["price"] == 999
    assert service.store.ttl(service.product_key(1)) == -1   # must not expire yet
    assert service.pending_count() == 1
    assert service.flush() == {"saved": 1, "failed": 0}
    assert db_price(service) == 999
    assert service.pending_count() == 0
    assert 0 < service.store.ttl(service.product_key(1)) <= 60


def test_write_behind_combines_repeated_writes(service):
    for price in (1, 2, 3):
        service.update(1, {**DATA, "price": price}, "write_behind")
    service.flush()
    assert db_price(service) == 3
    assert service.stats()["write_behind"]["db_writes"] == 1


@pytest.mark.parametrize("mode", ["cache_aside", "write_through"])
def test_old_waiting_change_cannot_overwrite_newer_one(service, mode):
    service.update(1, {**DATA, "price": 111}, "write_behind")
    service.update(1, {**DATA, "price": 222}, mode)
    service.flush()
    assert db_price(service) == 222


def test_failed_save_stays_on_waiting_list(service, monkeypatch):
    service.update(1, DATA, "write_behind")

    def broken(product):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(service.db, "update_product", broken)
    assert service.flush() == {"saved": 0, "failed": 1}
    assert service.pending_count() == 1
    with pytest.raises(sqlite3.Error):
        service.clear_cache()                 # must refuse to throw data away
    assert service.pending_count() == 1


def test_clear_cache_saves_first(service):
    service.update(1, DATA, "write_behind")
    service.clear_cache()
    assert db_price(service) == 999
    assert service.cache_entries() == []


def test_delete_removes_everywhere(service):
    service.update(1, DATA, "write_behind")
    service.delete(1, "write_behind")
    assert service.pending_count() == 0
    with pytest.raises(NotFound):
        service.read(1, "write_behind")


@pytest.mark.parametrize("mode", ["cache_aside", "write_through", "write_behind"])
def test_missing_product(service, mode):
    with pytest.raises(NotFound):
        service.update(999, DATA, mode)
    assert service.pending_count() == 0


def test_worker_saves_automatically(service):
    worker = WriteBehindWorker(service, interval=0.1)
    worker.start()
    try:
        service.update(1, DATA, "write_behind")
        deadline = time.time() + 3
        while service.pending_count() and time.time() < deadline:
            time.sleep(0.05)
        assert db_price(service) == 999
    finally:
        worker.stop()


def test_benchmark(service):
    report = run_benchmark(service.store, TEST_PREFIX, 60, 0, count=40, read_percent=75)
    rows = {r["mode"]: r for r in report["results"]}
    assert set(rows) == {"none", "cache_aside", "write_through", "write_behind"}
    assert rows["none"]["db_reads"] == 30 and rows["none"]["db_writes"] == 10
    assert rows["cache_aside"]["db_reads"] < 30
    assert rows["write_behind"]["db_writes"] <= 8        # one per product at most
    assert list(service.store.scan_iter(match=f"{TEST_PREFIX}bench:*")) == []


def test_benchmark_operations_are_repeatable():
    assert make_operations(50, 80) == make_operations(50, 80)


def test_unreachable_redis_falls_back_to_simulation():
    store, simulated, _ = create_store("redis://localhost:1/0")
    assert simulated and isinstance(store, MemoryStore)


# ---------- web API ----------
@pytest.fixture
def client(tmp_path):
    app = create_app({"DATABASE_PATH": str(tmp_path / "api.db"),
                      "CACHE_MODE": "simulation", "DB_DELAY_MS": 0},
                     start_worker=False)
    return app.test_client()


def test_dashboard_and_files_load(client):
    for url in ("/", "/static/style.css", "/static/script.js", "/api/stats"):
        assert client.get(url).status_code == 200


def test_api_create_read_update_delete(client):
    created = client.post("/api/products?strategy=write_through", json=DATA)
    assert created.status_code == 201
    url = f"/api/products/{created.get_json()['product']['id']}"
    assert client.get(url).get_json()["outcome"] == "hit"
    assert client.put(url, json={**DATA, "price": 5}).status_code == 200
    assert client.delete(url).status_code == 200
    assert client.get(url).status_code == 404


@pytest.mark.parametrize("bad", [
    {"name": ""}, {"price": -1}, {"price": "abc"}, {"price": "nan"},
    {"price": True}, {"stock": 1.5}, {"stock": -2}, {"name": "x" * 101},
])
def test_api_rejects_bad_input(client, bad):
    response = client.post("/api/products", json={**DATA, **bad})
    assert response.status_code == 400 and "error" in response.get_json()


def test_api_other_errors(client):
    assert client.post("/api/products", data="not json").status_code == 400
    assert client.get("/api/products/1?strategy=magic").status_code == 400
    assert client.put("/api/settings", json={"ttl": 1, "db_delay_ms": 0}).status_code == 400
    assert client.get("/nothing").status_code == 404


def test_api_controls(client):
    assert client.put("/api/settings", json={"ttl": 10, "db_delay_ms": 0}).status_code == 200
    client.put("/api/products/1?strategy=write_behind", json=DATA)
    assert client.post("/api/flush", json={}).get_json()["saved"] == 1
    assert client.post("/api/cache/clear", json={}).get_json()["removed"] == 1
    assert client.post("/api/benchmark", json={"operations": 10}).status_code == 200
    assert client.post("/api/reset", json={}).status_code == 200
    assert client.get("/api/products").get_json()[0]["price"] == 850

"""Flask web server: connects the dashboard to the caching strategies."""
import atexit
import logging
import math
import sqlite3

from flask import Flask, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

import config
from benchmark import run_benchmark
from cache import RedisError, create_store
from database import Database
from strategies import STRATEGIES, CachingService, NotFound
from worker import WriteBehindWorker


class BadInput(Exception):
    pass


def json_body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise BadInput("Send the data as a JSON object.")
    return data


def number(value, label, low, high, whole=False):
    try:
        if isinstance(value, bool):
            raise ValueError
        result = float(value)
        if not math.isfinite(result) or (whole and not result.is_integer()):
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        kind = "a whole number" if whole else "a number"
        raise BadInput(f"{label} must be {kind}.") from None
    if not low <= result <= high:
        raise BadInput(f"{label} must be between {low} and {high}.")
    return int(result) if whole else result


def product_data(data):
    name = str(data.get("name") or "").strip()
    category = str(data.get("category") or "").strip()
    if not name or len(name) > 100:
        raise BadInput("Name is required (at most 100 characters).")
    if len(category) > 50:
        raise BadInput("Category can have at most 50 characters.")
    return {"name": name, "category": category,
            "price": number(data.get("price"), "Price", 0, 10_000_000),
            "stock": number(data.get("stock"), "Stock", 0, 1_000_000, whole=True)}


def chosen_strategy():
    strategy = request.args.get("strategy", "cache_aside")
    if strategy not in STRATEGIES:
        raise BadInput("Unknown caching strategy.")
    return strategy


def create_app(overrides=None, start_worker=True):
    options = {
        "DATABASE_PATH": config.DATABASE_PATH,
        "REDIS_URL": config.REDIS_URL,
        "CACHE_MODE": config.CACHE_MODE,
        "KEY_PREFIX": config.KEY_PREFIX,
        "TTL": config.DEFAULT_TTL,
        "DB_DELAY_MS": config.DEFAULT_DB_DELAY_MS,
        **(overrides or {}),
    }
    app = Flask(__name__)
    store, simulated, message = create_store(options["REDIS_URL"], options["CACHE_MODE"])
    db = Database(options["DATABASE_PATH"], options["DB_DELAY_MS"])
    service = CachingService(db, store, options["KEY_PREFIX"], options["TTL"])
    app.service = service
    app.cache_message = message

    if start_worker:
        worker = WriteBehindWorker(service, config.FLUSH_INTERVAL)
        worker.start()
        atexit.register(worker.stop)

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/products")
    def list_products():
        return jsonify(service.products())

    @app.get("/api/products/<int:product_id>")
    def read_product(product_id):
        return jsonify(service.read(product_id, chosen_strategy()))

    @app.post("/api/products")
    def add_product():
        strategy = chosen_strategy()
        return jsonify(service.create(product_data(json_body()), strategy)), 201

    @app.put("/api/products/<int:product_id>")
    def change_product(product_id):
        strategy = chosen_strategy()
        return jsonify(service.update(product_id, product_data(json_body()), strategy))

    @app.delete("/api/products/<int:product_id>")
    def remove_product(product_id):
        return jsonify(service.delete(product_id, chosen_strategy()))

    @app.get("/api/stats")
    def stats():
        redis_ok = True
        if not simulated:
            store.ping()                      # raises RedisError if Redis stopped
        return jsonify({
            "redis_ok": redis_ok,
            "simulated": simulated,
            "cache_message": message,
            "strategies": service.stats(),
            "pending": service.pending_count(),
            "entries": service.cache_entries(),
            "events": list(service.events),
            "settings": {"ttl": service.ttl, "db_delay_ms": db.delay_ms,
                         "flush_interval": config.FLUSH_INTERVAL},
        })

    @app.put("/api/settings")
    def settings():
        data = json_body()
        ttl = number(data.get("ttl"), "TTL", config.MIN_TTL, config.MAX_TTL, whole=True)
        delay = number(data.get("db_delay_ms"), "Database delay", 0,
                       config.MAX_DB_DELAY_MS, whole=True)
        with service.lock:
            service.ttl, db.delay_ms = ttl, delay
        return jsonify({"ttl": ttl, "db_delay_ms": delay})

    @app.post("/api/flush")
    def flush():
        return jsonify(service.flush())

    @app.post("/api/cache/clear")
    def clear_cache():
        return jsonify({"removed": service.clear_cache()})

    @app.post("/api/benchmark")
    def benchmark():
        data = json_body()
        count = number(data.get("operations", 50), "Operations", 10, 200, whole=True)
        reads = number(data.get("read_percent", 80), "Read percentage", 0, 100, whole=True)
        with service.lock:                    # one benchmark at a time
            return jsonify(run_benchmark(store, options["KEY_PREFIX"], service.ttl,
                                         db.delay_ms, count, reads))

    @app.post("/api/reset")
    def reset():
        with service.lock:
            service.wipe()
            db.reset()
        return jsonify({"ok": True})

    # ---------- friendly error messages ----------
    def error(text, status):
        return jsonify({"error": text}), status

    app.register_error_handler(BadInput, lambda e: error(str(e), 400))
    app.register_error_handler(NotFound, lambda e: error("Product not found.", 404))
    app.register_error_handler(RedisError, lambda e: error(
        "Redis stopped responding. Start Redis again, or restart this app "
        "to use simulation mode.", 503))
    app.register_error_handler(sqlite3.Error, lambda e: error(f"Database error: {e}", 500))

    @app.errorhandler(Exception)
    def unexpected(e):
        if isinstance(e, HTTPException):
            return error(e.description, e.code)
        app.logger.exception("Unexpected error")
        return error("Something went wrong. Check the terminal window.", 500)

    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    application = create_app()
    print("Cache:", application.cache_message)
    print(f"Open http://{config.HOST}:{config.PORT} in your browser")
    application.run(host=config.HOST, port=config.PORT, debug=False, threaded=True)

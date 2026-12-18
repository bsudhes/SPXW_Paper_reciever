
import os
import json
import sqlite3
import urllib.request
import urllib.error
from datetime import datetime, timezone
from functools import wraps
from flask import Flask, request, jsonify

app = Flask(__name__)

DB_PATH = os.getenv("DB_PATH", "spxw_paper_trades.db")
WEBHOOK_TOKEN = os.getenv("WEBHOOK_TOKEN", "")
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "")
MAX_BUDGET_USD = float(os.getenv("MAX_BUDGET_USD", "150"))


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def get_db():
    folder = os.path.dirname(DB_PATH)
    if folder:
        os.makedirs(folder, exist_ok=True)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                signal_id TEXT UNIQUE NOT NULL,
                received_at TEXT NOT NULL,
                bar_time_ms INTEGER,
                engine TEXT NOT NULL,
                signal TEXT NOT NULL,
                setup TEXT,
                right_type TEXT NOT NULL,
                chart_symbol TEXT,
                chart_price REAL,
                estimated_spx REAL,
                expiration TEXT,
                strike REAL,
                estimated_premium REAL,
                estimated_cost_usd REAL,
                status TEXT,
                actual_entry_premium REAL,
                exit_premium REAL,
                pnl_usd REAL,
                notes TEXT,
                payload_json TEXT
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_signals_received
            ON signals(received_at)
        """)


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        supplied = request.headers.get("X-Admin-Token", "")
        if not ADMIN_TOKEN or supplied != ADMIN_TOKEN:
            return jsonify({"ok": False, "error": "Unauthorized"}), 401
        return fn(*args, **kwargs)
    return wrapper


def send_discord_alert(data, status, cost):
    if not DISCORD_WEBHOOK_URL:
        return False, "Discord webhook not configured"

    engine = str(data.get("engine", "UNKNOWN")).upper()
    right = str(data.get("right", data.get("right_type", "UNKNOWN"))).upper()

    fields = [
        {"name": "Engine", "value": engine, "inline": True},
        {"name": "Signal", "value": right, "inline": True},
        {"name": "Setup", "value": str(data.get("setup", "Not specified"))[:200], "inline": False},
        {"name": "SPY Price", "value": str(data.get("chart_price", "N/A")), "inline": True},
        {"name": "Estimated SPXW Strike", "value": str(data.get("strike", "N/A")), "inline": True},
        {"name": "Expiration", "value": str(data.get("expiration", "N/A")), "inline": True},
        {"name": "Estimated Premium", "value": f"${data.get('estimated_premium', 'N/A')}", "inline": True},
        {"name": "Estimated Contract Cost", "value": f"${cost:.2f}" if cost is not None else "N/A", "inline": True},
        {"name": "Paper Status", "value": status, "inline": True},
    ]

    payload = {
        "username": "SPXW Paper Trading Bot",
        "embeds": [{
            "title": f"{engine} — {right} SIGNAL",
            "description": "Paper-trading alert. Contract details and premium are estimates, not live option quotes.",
            "color": 3066993 if right == "CALL" else 15158332,
            "fields": fields,
            "timestamp": datetime.now(timezone.utc).isoformat()
        }]
    }

    try:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            DISCORD_WEBHOOK_URL,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=10) as response:
            if 200 <= response.status < 300:
                return True, "Sent"
        return False, "Discord returned an unexpected response"
    except Exception as exc:
        app.logger.exception("Discord delivery failed: %s", exc)
        return False, "Discord delivery failed"


@app.get("/")
def home():
    return jsonify({
        "ok": True,
        "service": "SPXW Paper Trading Receiver",
        "message": "Receiver is running"
    })


@app.get("/health")
def health():
    try:
        with get_db() as conn:
            conn.execute("SELECT 1").fetchone()
        return jsonify({"ok": True, "database": "connected"})
    except Exception:
        app.logger.exception("Health check failed")
        return jsonify({"ok": False, "database": "error"}), 500


@app.post("/tv/<token>")
def tradingview_webhook(token):
    if not WEBHOOK_TOKEN or token != WEBHOOK_TOKEN:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"ok": False, "error": "Expected JSON object"}), 400

    engine = str(data.get("engine", "")).upper()
    right = str(data.get("right", data.get("right_type", ""))).upper()
    signal_id = str(data.get("signal_id", "")).strip()

    if engine not in ("POWER", "ASIA"):
        return jsonify({"ok": False, "error": "engine must be POWER or ASIA"}), 400

    if right not in ("CALL", "PUT"):
        return jsonify({"ok": False, "error": "right must be CALL or PUT"}), 400

    if not signal_id:
        return jsonify({"ok": False, "error": "signal_id is required"}), 400

    def number_or_none(value):
        try:
            return float(value) if value is not None and value != "" else None
        except (TypeError, ValueError):
            return None

    premium = number_or_none(data.get("estimated_premium"))
    cost = round(premium * 100, 2) if premium is not None else None

    if premium is not None and premium < 0:
        return jsonify({"ok": False, "error": "Premium cannot be negative"}), 400

    if cost is None:
        status = "ESTIMATE MISSING"
    elif cost > MAX_BUDGET_USD:
        status = "OVER BUDGET"
    else:
        status = "PAPER SIGNAL"

    received_at = now_utc()

    try:
        with get_db() as conn:
            conn.execute("""
                INSERT INTO signals (
                    signal_id, received_at, bar_time_ms, engine, signal,
                    setup, right_type, chart_symbol, chart_price, estimated_spx,
                    expiration, strike, estimated_premium, estimated_cost_usd,
                    status, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                signal_id,
                received_at,
                data.get("bar_time_ms"),
                engine,
                right,
                data.get("setup"),
                right,
                data.get("chart_symbol"),
                number_or_none(data.get("chart_price")),
                number_or_none(data.get("estimated_spx")),
                data.get("expiration"),
                number_or_none(data.get("strike")),
                premium,
                cost,
                status,
                json.dumps(data)
            ))
    except sqlite3.IntegrityError:
        return jsonify({
            "ok": True,
            "duplicate": True,
            "signal_id": signal_id
        }), 200
    except Exception:
        app.logger.exception("Could not save incoming signal")
        return jsonify({"ok": False, "error": "Database write failed"}), 500

    discord_sent, discord_message = send_discord_alert(data, status, cost)

    return jsonify({
        "ok": True,
        "duplicate": False,
        "signal_id": signal_id,
        "status": status,
        "discord_sent": discord_sent,
        "discord_message": discord_message
    }), 200


@app.get("/api/signals")
@admin_required
def list_signals():
    try:
        limit = int(request.args.get("limit", "100"))
    except ValueError:
        limit = 100

    limit = max(1, min(limit, 500))

    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM signals ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()

    return jsonify({"ok": True, "signals": [dict(row) for row in rows]})


@app.get("/api/summary")
@admin_required
def summary():
    with get_db() as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS count FROM signals"
        ).fetchone()["count"]

        engines = conn.execute("""
            SELECT engine, COUNT(*) AS count
            FROM signals GROUP BY engine
        """).fetchall()

        results = conn.execute("""
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN status = 'PAPER SIGNAL' THEN 1 ELSE 0 END) AS within_budget,
                SUM(CASE WHEN status = 'OVER BUDGET' THEN 1 ELSE 0 END) AS over_budget
            FROM signals
        """).fetchone()

    return jsonify({
        "ok": True,
        "total_signals": total,
        "by_engine": [dict(row) for row in engines],
        "budget": dict(results)
    })


@app.post("/api/signals/<signal_id>/entry")
@admin_required
def record_entry(signal_id):
    data = request.get_json(silent=True) or {}
    try:
        premium = float(data["actual_entry_premium"])
        if premium < 0:
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        return jsonify({"ok": False, "error": "Provide a valid actual_entry_premium"}), 400

    with get_db() as conn:
        cursor = conn.execute("""
            UPDATE signals
            SET actual_entry_premium = ?, notes = ?
            WHERE signal_id = ?
        """, (premium, data.get("notes"), signal_id))

    if cursor.rowcount == 0:
        return jsonify({"ok": False, "error": "Signal not found"}), 404

    return jsonify({"ok": True, "signal_id": signal_id, "entry_premium": premium})


@app.post("/api/signals/<signal_id>/exit")
@admin_required
def record_exit(signal_id):
    data = request.get_json(silent=True) or {}
    try:
        exit_premium = float(data["exit_premium"])
        if exit_premium < 0:
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        return jsonify({"ok": False, "error": "Provide a valid exit_premium"}), 400

    with get_db() as conn:
        row = conn.execute("""
            SELECT actual_entry_premium FROM signals WHERE signal_id = ?
        """, (signal_id,)).fetchone()

        if row is None:
            return jsonify({"ok": False, "error": "Signal not found"}), 404

        entry = row["actual_entry_premium"]
        pnl = round((exit_premium - entry) * 100, 2) if entry is not None else None

        conn.execute("""
            UPDATE signals
            SET exit_premium = ?, pnl_usd = ?, notes = ?
            WHERE signal_id = ?
        """, (exit_premium, pnl, data.get("notes"), signal_id))

    return jsonify({
        "ok": True,
        "signal_id": signal_id,
        "exit_premium": exit_premium,
        "pnl_usd": pnl
    })


init_db()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "10000")))

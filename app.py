import os
import sqlite3
from datetime import datetime, timezone
from functools import wraps

from flask import Flask, jsonify, request, abort

app = Flask(__name__)

DB_PATH = os.getenv("DB_PATH", "spxw_paper_trades.db")
WEBHOOK_TOKEN = os.getenv("WEBHOOK_TOKEN", "")
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")
MAX_BUDGET_USD = float(os.getenv("MAX_BUDGET_USD", "150"))


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db() as conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            signal_id TEXT UNIQUE NOT NULL,
            received_at TEXT NOT NULL,
            bar_time_ms INTEGER,
            engine TEXT NOT NULL,
            signal TEXT,
            setup TEXT,
            right_type TEXT,
            chart_symbol TEXT,
            chart_price REAL,
            estimated_spx REAL,
            expiration TEXT,
            strike REAL,
            estimated_premium REAL,
            estimated_cost_usd REAL,
            status TEXT NOT NULL,
            actual_entry_premium REAL,
            exit_premium REAL,
            pnl_usd REAL,
            notes TEXT,
            payload_json TEXT
        )
        """)


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not ADMIN_TOKEN or request.headers.get("X-Admin-Token") != ADMIN_TOKEN:
            abort(401)
        return fn(*args, **kwargs)
    return wrapper


@app.get("/")
def index():
    return jsonify({
        "service": "SPXW paper-trading webhook receiver",
        "status": "online",
        "paper_trading_only": True
    })


@app.get("/health")
def health():
    try:
        with db() as conn:
            conn.execute("SELECT 1")
        return jsonify({"ok": True, "database": "connected"})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.post("/tv/<token>")
def tradingview_webhook(token):
    if not WEBHOOK_TOKEN or token != WEBHOOK_TOKEN:
        abort(401)

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Expected a JSON object"}), 400

    engine = str(data.get("engine", "")).upper()
    right_type = str(data.get("right", "")).upper()
    if engine not in ("POWER", "ASIA"):
        return jsonify({"error": "engine must be POWER or ASIA"}), 400
    if right_type not in ("CALL", "PUT"):
        return jsonify({"error": "right must be CALL or PUT"}), 400

    signal_id = str(data.get("signal_id") or "")
    if not signal_id:
        return jsonify({"error": "signal_id is required"}), 400

    premium = data.get("estimated_premium")
    try:
        premium = float(premium) if premium is not None else None
    except (TypeError, ValueError):
        premium = None

    cost = round(premium * 100, 2) if premium is not None else None
    if premium is None:
        status = "NO_QUALIFYING_CONTRACT"
    elif cost > MAX_BUDGET_USD:
        status = "OVER_BUDGET"
    else:
        status = "OPEN_ESTIMATE"

    received_at = datetime.now(timezone.utc).isoformat()
    import json

    try:
        with db() as conn:
            conn.execute("""
            INSERT INTO signals (
                signal_id, received_at, bar_time_ms, engine, signal, setup,
                right_type, chart_symbol, chart_price, estimated_spx, expiration,
                strike, estimated_premium, estimated_cost_usd, status, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                signal_id, received_at, data.get("bar_time_ms"), engine,
                data.get("signal"), data.get("setup"), right_type,
                data.get("chart_symbol"), data.get("chart_price"),
                data.get("estimated_spx"), data.get("expiration"),
                data.get("strike"), premium, cost, status,
                json.dumps(data)
            ))
    except sqlite3.IntegrityError:
        return jsonify({"ok": True, "duplicate": True, "signal_id": signal_id}), 200

    return jsonify({
        "ok": True,
        "recorded": True,
        "signal_id": signal_id,
        "status": status,
        "estimated_cost_usd": cost
    }), 200


@app.get("/api/signals")
@admin_required
def get_signals():
    limit = min(max(int(request.args.get("limit", "100")), 1), 500)
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM signals ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return jsonify([dict(row) for row in rows])


@app.get("/api/summary")
@admin_required
def summary():
    with db() as conn:
        rows = conn.execute("""
            SELECT engine, COUNT(*) AS signals,
                   SUM(CASE WHEN pnl_usd > 0 THEN 1 ELSE 0 END) AS wins,
                   SUM(CASE WHEN pnl_usd < 0 THEN 1 ELSE 0 END) AS losses,
                   ROUND(SUM(pnl_usd), 2) AS realized_pnl
            FROM signals GROUP BY engine
        """).fetchall()
    return jsonify([dict(row) for row in rows])


@app.post("/api/signals/<signal_id>/entry")
@admin_required
def record_entry(signal_id):
    data = request.get_json(silent=True) or {}
    try:
        entry = float(data["entry_premium"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "entry_premium must be numeric"}), 400
    with db() as conn:
        cur = conn.execute(
            "UPDATE signals SET actual_entry_premium=?, status='OPEN_ACTUAL' WHERE signal_id=?",
            (entry, signal_id)
        )
        if cur.rowcount == 0:
            return jsonify({"error": "signal not found"}), 404
    return jsonify({"ok": True, "signal_id": signal_id, "entry_premium": entry})


@app.post("/api/signals/<signal_id>/exit")
@admin_required
def record_exit(signal_id):
    data = request.get_json(silent=True) or {}
    try:
        exit_price = float(data["exit_premium"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "exit_premium must be numeric"}), 400

    with db() as conn:
        row = conn.execute(
            "SELECT actual_entry_premium, estimated_premium FROM signals WHERE signal_id=?",
            (signal_id,)
        ).fetchone()
        if row is None:
            return jsonify({"error": "signal not found"}), 404
        entry = row["actual_entry_premium"]
        entry_basis = "ACTUAL"
        if entry is None:
            entry = row["estimated_premium"]
            entry_basis = "ESTIMATED"
        if entry is None:
            return jsonify({"error": "No actual or estimated entry premium exists"}), 409
        pnl = round((exit_price - float(entry)) * 100, 2)
        conn.execute("""
            UPDATE signals SET exit_premium=?, pnl_usd=?, status='CLOSED',
                notes=? WHERE signal_id=?
        """, (exit_price, pnl, f"Entry basis: {entry_basis}", signal_id))

    return jsonify({
        "ok": True, "signal_id": signal_id, "entry_basis": entry_basis,
        "entry_premium": entry, "exit_premium": exit_price, "pnl_usd": pnl
    })


init_db()

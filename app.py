
import os
import hmac
import sqlite3
import re
from datetime import datetime, timezone

import requests
from flask import Flask, request, jsonify

app = Flask(__name__)

DB_PATH = os.getenv("DB_PATH", "/var/data/godmode_alerts.db")
WEBHOOK_TOKEN = os.getenv("WEBHOOK_TOKEN", "")
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "")


# =========================================================
# DATABASE
# =========================================================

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
            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                received_at TEXT NOT NULL,
                message TEXT NOT NULL,
                discord_sent INTEGER DEFAULT 0
            )
        """)


# =========================================================
# MESSAGE EXTRACTION
# =========================================================

def extract_message():
    raw = request.get_data(as_text=True)

    if request.is_json:
        data = request.get_json(silent=True) or {}

        if isinstance(data, dict):
            return (
                data.get("message")
                or data.get("text")
                or data.get("alert")
                or raw
            )

    return raw.strip()


# =========================================================
# DOOKIES TRADE BOT DISCORD EMBED
# =========================================================

def build_discord_embed(message, received_at):

    text = str(message).strip()

    # Remove GODMODE branding and version
    clean = re.sub(
        r"^\s*GODMODE(?:\s+v[\d.]+)?\s*",
        "",
        text,
        flags=re.IGNORECASE
    ).strip()

    upper = clean.upper()

    # -----------------------------------------------------
    # TAKE PROFIT DETECTION
    # -----------------------------------------------------

    tp_match = re.search(
        r"^\s*[·|]?\s*([A-Z0-9._:-]+)\s*"
        r"(?:\[(\d+)\])?\s*[·|]\s*"
        r"(TP[123])\s+HIT\b"
        r"(?:\s*@\s*([^\s(·]+))?",
        clean,
        re.IGNORECASE
    )

    if tp_match:

        ticker = tp_match.group(1).upper()
        timeframe = tp_match.group(2)
        target = tp_match.group(3).upper()
        hit_price = tp_match.group(4)

        # TP milestone emojis
        tp_emojis = {
            "TP1": "💰",
            "TP2": "💰🔥",
            "TP3": "💰🔥✈️"
        }

        # Milestone colors
        tp_colors = {
            "TP1": 0x22C55E,
            "TP2": 0xF59E0B,
            "TP3": 0x8B5CF6
        }

        # Detect crypto
        crypto = (
            ticker.endswith(".P")
            or "USDT" in ticker
            or "USDC" in ticker
            or ticker in (
                "BTCUSD",
                "ETHUSD",
                "BTCUSDT",
                "ETHUSDT"
            )
        )

        asset_type = "CRYPTO" if crypto else "STOCK / ETF"

        fields = [
            {
                "name": "MILESTONE",
                "value": target,
                "inline": True
            },
            {
                "name": "ASSET TYPE",
                "value": asset_type,
                "inline": True
            }
        ]

        if timeframe:
            fields.append({
                "name": "TIMEFRAME",
                "value": f"{timeframe}m",
                "inline": True
            })

        if hit_price:
            fields.append({
                "name": "HIT PRICE",
                "value": f"`{hit_price}`",
                "inline": True
            })

        # Extract stop update, such as SL → breakeven
        stop_match = re.search(
            r"\(([^)]*(?:SL|STOP)[^)]*)\)",
            clean,
            re.IGNORECASE
        )

        if stop_match:
            fields.append({
                "name": "STOP UPDATE",
                "value": stop_match.group(1).strip(),
                "inline": False
            })

        return {
            "author": {
                "name": "💩 DOOKIES TRADE BOT"
            },

            "title": (
                f"{tp_emojis[target]}  "
                f"{ticker} · {target} HIT"
            ),

            "description": "**TAKE PROFIT MILESTONE REACHED**",

            "color": tp_colors[target],

            "fields": fields,

            "footer": {
                "text": "DOOKIES TRADE BOT • Automated Trading Alerts"
            },

            "timestamp": received_at
        }

    # -----------------------------------------------------
    # STANDARD BUY / SELL SIGNAL DETECTION
    # -----------------------------------------------------

    if re.search(r"\b(SELL|PUT|SHORT|BEARISH)\b", upper):
        direction = "SELL"
        color = 0xEF4444
        emoji = "🔴"

    elif re.search(r"\b(BUY|CALL|LONG|BULLISH)\b", upper):
        direction = "BUY"
        color = 0x22C55E
        emoji = "🟢"

    else:
        direction = "MARKET UPDATE"
        color = 0x8B5CF6
        emoji = "🟣"

    # Ticker detection
    ticker_match = re.search(
        r"\b(?:BUY|SELL|CALL|PUT)\s*[·|]\s*([A-Z0-9._:-]+)",
        upper
    )

    ticker = ticker_match.group(1) if ticker_match else "MARKET"

    # Crypto detection
    crypto = (
        ticker.endswith(".P")
        or "USDT" in ticker
        or "USDC" in ticker
        or ticker in (
            "BTCUSD",
            "ETHUSD",
            "BTCUSDT",
            "ETHUSDT"
        )
    )

    # Strategy detection
    if crypto:
        strategy = "DOOKIE"
        asset_type = "CRYPTO"

    elif "SWING" in upper:
        strategy = "SWING"
        asset_type = "STOCK / ETF"

    elif "BALANCED" in upper:
        strategy = "BALANCED"
        asset_type = "STOCK / ETF"

    else:
        strategy = "STOCK SIGNAL"
        asset_type = "STOCK / ETF"

    # Extract trade information
    fields = []

    patterns = [
        ("Entry", "ENTRY"),
        ("SL", "STOP LOSS"),
        ("TP1", "TARGET 1"),
        ("TP2", "TARGET 2"),
        ("TP3", "TARGET 3"),
        ("Confidence", "CONFIDENCE SCORE")
    ]

    for key, label in patterns:

        match = re.search(
            rf"\b{key}\s+([^\s·]+)",
            clean,
            re.IGNORECASE
        )

        if match:
            fields.append({
                "name": label,
                "value": f"`{match.group(1)}`",
                "inline": True
            })

    # Strategy information
    fields.insert(0, {
        "name": "STRATEGY",
        "value": strategy,
        "inline": True
    })

    fields.insert(1, {
        "name": "ASSET TYPE",
        "value": asset_type,
        "inline": True
    })

    # Fallback for unexpected alert formats
    if len(fields) == 2:
        fields.append({
            "name": "SIGNAL DETAILS",
            "value": clean[:1000],
            "inline": False
        })

    return {
        "author": {
            "name": "💩 DOOKIES TRADE BOT"
        },

        "title": f"{emoji}  {direction} · {ticker}",

        "description": f"**{strategy} STRATEGY**",

        "color": color,

        "fields": fields,

        "footer": {
            "text": "DOOKIES TRADE BOT • Automated Trading Alerts"
        },

        "timestamp": received_at
    }


# =========================================================
# HOME
# =========================================================

@app.route("/")
def home():
    return jsonify({
        "service": "Dookies Trade Bot",
        "status": "online"
    })


# =========================================================
# HEALTH CHECK
# =========================================================

@app.route("/health")
def health():
    try:
        with get_db() as conn:
            conn.execute("SELECT 1")

        return jsonify({
            "ok": True,
            "database": "connected"
        })

    except Exception as e:
        return jsonify({
            "ok": False,
            "error": str(e)
        }), 500


# =========================================================
# TRADINGVIEW WEBHOOK
# =========================================================

@app.route("/tv/<token>", methods=["POST"])
def receive_alert(token):

    if not WEBHOOK_TOKEN or not hmac.compare_digest(
        token, WEBHOOK_TOKEN
    ):
        return jsonify({"error": "Unauthorized"}), 401

    message = extract_message()

    if not message:
        return jsonify({"error": "Empty alert"}), 400

    received_at = datetime.now(timezone.utc).isoformat()

    # Save alert
    with get_db() as conn:
        cursor = conn.execute(
            "INSERT INTO alerts (received_at, message) VALUES (?, ?)",
            (received_at, message)
        )

        alert_id = cursor.lastrowid

    discord_sent = False

    # Send Discord embed
    if DISCORD_WEBHOOK_URL:
        try:
            embed = build_discord_embed(
                message,
                received_at
            )

            response = requests.post(
                DISCORD_WEBHOOK_URL,
                json={
                    "username": "Dookies Trade Bot",
                    "embeds": [embed]
                },
                timeout=15
            )

            response.raise_for_status()
            discord_sent = True

        except requests.RequestException:
            app.logger.exception(
                "Discord delivery failed"
            )

    # Update delivery status
    with get_db() as conn:
        conn.execute(
            "UPDATE alerts SET discord_sent = ? WHERE id = ?",
            (1 if discord_sent else 0, alert_id)
        )

    return jsonify({
        "ok": True,
        "alert_id": alert_id,
        "discord_sent": discord_sent
    }), 200


# =========================================================
# ADMIN ALERT HISTORY
# =========================================================

@app.route("/api/alerts")
def list_alerts():

    admin_token = os.getenv("ADMIN_TOKEN", "")
    supplied = request.headers.get("X-Admin-Token", "")

    if not admin_token or not hmac.compare_digest(
        supplied, admin_token
    ):
        return jsonify({"error": "Unauthorized"}), 401

    with get_db() as conn:
        rows = conn.execute("""
            SELECT id, received_at, message, discord_sent
            FROM alerts
            ORDER BY id DESC
            LIMIT 100
        """).fetchall()

    return jsonify([
        dict(row) for row in rows
    ])


# =========================================================
# STARTUP
# =========================================================

init_db()

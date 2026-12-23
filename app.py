1
2
3
4
5
6
7
8
9
10
11
12
13
14
15
16
17
18
19
20
21
22
23
24
25
26
27
28
29
30
31
32
33
34
35
36
37
38
39
40
41
42
43
44
45
46
47
48
49
50
51
52
53
54
55
56
57
58
59
60
61
62
63
64
65
66
67
68
69
70
71
72
73
74
75
76
77
78
79
80
81
82
83
84
85
86
87
88
89
90
91
92
93
94
95
96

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
# COMMON HELPERS
# =========================================================

def detect_crypto(ticker):
    ticker = ticker.upper()

    return (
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


def extract_ticker(clean, upper):
    # Standard BUY / SELL format
    match = re.search(
        r"\b(?:BUY|SELL|CALL|PUT|SHORT|LONG)\s*[·|]\s*"
        r"([A-Z0-9._:-]+)",
        upper
    )

    if match:
        return match.group(1)

    # Management alert format:

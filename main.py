import os
import json
import time
import hmac
import hashlib
import sqlite3
import threading
from urllib.parse import parse_qsl

import requests
from flask import Flask, jsonify, request, send_from_directory

# ---------- ROYVEX TEST CONFIG ----------
BOT_TOKEN = os.getenv("BOT_TOKEN", "PASTE_YOUR_BOT_TOKEN_HERE")
PUBLIC_URL = os.getenv("PUBLIC_URL", "https://YOUR-HTTPS-ADDRESS")
PORT = int(os.getenv("PORT", "8080"))
DB_PATH = "royvex.db"

app = Flask(__name__, static_folder="static")


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS players (
                user_id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                points INTEGER NOT NULL DEFAULT 1000000,
                level INTEGER NOT NULL DEFAULT 1,
                missions_done INTEGER NOT NULL DEFAULT 0
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS mission_claims (
                user_id INTEGER NOT NULL,
                mission_id TEXT NOT NULL,
                PRIMARY KEY (user_id, mission_id)
            )
        """)


def telegram_api(method, payload):
    if not BOT_TOKEN or BOT_TOKEN.startswith("PASTE_"):
        return None
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/{method}",
            json=payload,
            timeout=20
        )
        return r.json()
    except requests.RequestException:
        return None


def verify_init_data(init_data):
    """Validate Telegram WebApp initData. Returns user dict or None."""
    if not init_data or BOT_TOKEN.startswith("PASTE_"):
        return None
    try:
        values = dict(parse_qsl(init_data, keep_blank_values=True))
        received_hash = values.pop("hash", None)
        if not received_hash:
            return None
        data_check_string = "\n".join(
            f"{k}={v}" for k, v in sorted(values.items())
        )
        secret_key = hmac.new(
            b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256
            ).digest()
        calculated = hmac.new(
            secret_key, data_check_string.encode(), hashlib.sha256
            ).hexdigest()
        if not hmac.compare_digest(calculated, received_hash):
            return None
        if int(time.time()) - int(values.get("auth_date", "0")) > 86400:
            return None
        return json.loads(values["user"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None


def get_player(user_id, name):
    with db() as con:
        con.execute(
            "INSERT OR IGNORE INTO players(user_id, name) VALUES (?, ?)",
            (user_id, name)
        )
        con.execute("UPDATE players SET name=? WHERE user_id=?", (name, user_id))
        row = con.execute(
            "SELECT * FROM players WHERE user_id=?", (user_id,)
        ).fetchone()
        return dict(row)


def current_user():
    init_data = request.headers.get("X-Telegram-Init-Data", "")
    tg_user = verify_init_data(init_data)
    if tg_user:
        user_id = int(tg_user["id"])
        name = tg_user.get("first_name", "Player")
        return get_player(user_id, name), True

    # Local preview mode only. Disable this before public launch.
    if os.getenv("ALLOW_DEMO", "1") == "1":
        return get_player(999001, "ROYVEX Demo"), False
    return None, False


@app.get("/")
def home():
    return send_from_directory("static", "index.html")


@app.get("/api/me")
def me():
    player, verified = current_user()
    if not player:
        return jsonify({"error": "Open ROYVEX from its Telegram bot."}), 401
    return jsonify({
        "player": player,
        "verified_telegram": verified,
        "demo_mode": not verified
    })


@app.get("/api/leaderboard")
def leaderboard():
    with db() as con:
        rows = con.execute(
            "SELECT name, points, level FROM players ORDER BY points DESC LIMIT 10"
        ).fetchall()
    return jsonify([dict(r) for r in rows])


MISSIONS = [
    {"id": "welcome", "title": "Welcome to ROYVEX", "description": "Claim your first test reward.", "reward": 25000},
    {"id": "profile", "title": "Explore your profile", "description": "Open the profile section.", "reward": 15000},
    {"id": "daily", "title": "Daily check-in", "description": "Collect today's demo reward.", "reward": 10000}
]


@app.get("/api/missions")
def missions():
    player, _ = current_user()
    if not player:
        return jsonify({"error": "Unauthorized"}), 401
    with db() as con:
        claimed = {
            r["mission_id"] for r in con.execute(
                "SELECT mission_id FROM mission_claims WHERE user_id=?",
                (player["user_id"],)
            ).fetchall()
        }
    return jsonify([
        {**m, "claimed": m["id"] in claimed} for m in MISSIONS
    ])


@app.post("/api/claim")
def claim():
    player, _ = current_user()
    if not player:
        return jsonify({"error": "Unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    mission_id = str(data.get("mission_id", ""))
    mission = next((m for m in MISSIONS if m["id"] == mission_id), None)
    if not mission:
        return jsonify({"error": "Mission not found"}), 404
    try:
        with db() as con:
            con.execute(
                "INSERT INTO mission_claims(user_id, mission_id) VALUES (?, ?)",
                (player["user_id"], mission_id)
            )
            con.execute(
                "UPDATE players SET points=points+?, missions_done=missions_done+1 WHERE user_id=?",
                (mission["reward"], player["user_id"])
            )
            row = con.execute(
                "SELECT * FROM players WHERE user_id=?", (player["user_id"],)
            ).fetchone()
        return jsonify({"ok": True, "player": dict(row)})
    except sqlite3.IntegrityError:
        return jsonify({"error": "Already claimed"}), 409


def bot_polling():
    """Simple long-polling bot. Keep only one instance running."""
    offset = None
    while True:
        if BOT_TOKEN.startswith("PASTE_"):
            time.sleep(5)
            continue
        try:
            params = {"timeout": 25}
            if offset is not None:
                params["offset"] = offset
            data = requests.get(
                f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates",
                params=params, timeout=35
            ).json()
            for update in data.get("result", []):
                offset = update["update_id"] + 1
                msg = update.get("message", {})
                if msg.get("text", "").split()[0:1] == ["/start"]:
                    chat_id = msg["chat"]["id"]
                    keyboard = {
                        "inline_keyboard": [[{
                            "text": "🚀 Open ROYVEX",
                            "web_app": {"url": PUBLIC_URL}
                        }]]
                    }
                    telegram_api("sendMessage", {
                        "chat_id": chat_id,
                        "text": "Welcome to ROYVEX! Tap below to open the test Mini App.",
                        "reply_markup": keyboard
                    })
        except Exception as exc:
            print("Bot polling issue:", exc)
            time.sleep(4)


if __name__ == "__main__":
    init_db()
    if not BOT_TOKEN.startswith("PASTE_"):
        threading.Thread(target=bot_polling, daemon=True).start()
    print("ROYVEX server starting...")
    print("Local preview: http://127.0.0.1:8080")
    app.run(host="0.0.0.0", port=PORT, debug=False)

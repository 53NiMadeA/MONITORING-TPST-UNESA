import os
from datetime import datetime, timezone
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS
import requests

app = Flask(__name__)
CORS(app)  # Mengizinkan request lintas origin (frontend ke backend)

SUPABASE_URL = os.getenv("SUPABASE_URL", "https://kmxqrwbmtejxvsdlsora.supabase.co")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "sb_publishable_LberFnQMGrd3zbj5m480HQ__viYsy0-")
SUPABASE_TABLE = "tpst_activity_logs"

# Opsional: isi URL endpoint temanmu jika ingin setiap log otomatis diteruskan ke sistemnya
FRIEND_WEBHOOK_URL = os.getenv("FRIEND_WEBHOOK_URL", "").strip()

LOCATIONS_META = {
    "Mesin Pengolah Sampah Makanan": {
        "sheet_target": "Sheet Mesin Sampah Makanan",
        "threshold": 0.0085,
        "note": "SOP Pengoperasian Mesin Pengolah Sampah (Pre-start check, bebas benda asing, K3/APD)",
    },
    "Pemilah Sampah Plastik Manual": {
        "sheet_target": "Sheet Pemilahan Plastik Manual",
        "threshold": 0.0055,
        "note": "SOP Penerimaan & Pemilahan TPS 3R (Pemilahan manual, timbang & logbook)",
    },
}

recent_logs = []
latest_status = {
    "recorded_at": None,
    "location": "Mesin Pengolah Sampah Makanan",
    "sheet_target": "Sheet Mesin Sampah Makanan",
    "status": "MENINGGALKAN AREA KERJA",
    "motion_score": 0.0,
    "person_detected": False,
    "threshold": 0.0085,
    "note": "",
}


def save_to_supabase(record: dict) -> tuple[bool, str]:
    if not SUPABASE_URL or not SUPABASE_KEY:
        return False, "SUPABASE_URL atau SUPABASE_KEY belum diatur"

    url = f"{SUPABASE_URL.rstrip('/')}/rest/v1/{SUPABASE_TABLE}"
    headers = {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=minimal",
    }

    try:
        res = requests.post(url, json=record, headers=headers, timeout=10)
        if res.status_code in (200, 201, 204):
            return True, "OK"
        return False, f"HTTP {res.status_code}: {res.text}"
    except requests.RequestException as exc:
        return False, str(exc)


def forward_to_friend(record: dict) -> tuple[bool, str]:
    if not FRIEND_WEBHOOK_URL:
        return False, "FRIEND_WEBHOOK_URL belum diatur"

    try:
        res = requests.post(FRIEND_WEBHOOK_URL, json=record, timeout=10)
        if res.status_code in (200, 201, 202, 204):
            return True, f"HTTP {res.status_code}"
        return False, f"HTTP {res.status_code}: {res.text}"
    except requests.RequestException as exc:
        return False, str(exc)


@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "service": "TPST UNESA Backend API",
        "status": "running",
        "web_ui": "/app",
        "endpoints": {
            "health": "GET /api/health",
            "latest_status": "GET /api/status",
            "recent_logs": "GET /api/logs",
            "ingest_log": "POST /api/log",
        },
    })


@app.route("/app", methods=["GET"])
def serve_web():
    return send_from_directory(".", "index.html")


@app.route("/assets/<path:filename>", methods=["GET"])
def serve_assets(filename):
    return send_from_directory("assets", filename)


@app.route("/api/health", methods=["GET"])
def health():
    return jsonify({"ok": True, "timestamp": datetime.now(timezone.utc).isoformat()})


@app.route("/api/status", methods=["GET"])
def get_status():
    return jsonify(latest_status)


@app.route("/api/logs", methods=["GET"])
def get_logs():
    location_filter = request.args.get("location", "").strip()
    if location_filter:
        filtered = [item for item in recent_logs if item.get("location") == location_filter]
        return jsonify({"count": len(filtered), "data": filtered})
    return jsonify({"count": len(recent_logs), "data": recent_logs})


@app.route("/api/log", methods=["POST"])
def create_log():
    payload = request.get_json(silent=True) or {}
    location = payload.get("location") or latest_status["location"]
    meta = LOCATIONS_META.get(location, {})

    recorded_at = payload.get("recorded_at") or datetime.now(timezone.utc).isoformat()
    person_detected = bool(payload.get("person_detected", False))
    motion_score = round(float(payload.get("motion_score", 0.0)), 4)
    threshold = float(payload.get("threshold", meta.get("threshold", 0.0085)))
    status = payload.get("status") or ("AKTIF BEKERJA" if (person_detected and motion_score >= threshold) else "TIDAK AKTIF BEKERJA")
    sheet_target = payload.get("sheet_target") or meta.get("sheet_target", "Sheet Mesin Sampah Makanan")
    note = payload.get("note") or f"{meta.get('note', 'Log TPST UNESA')} | Person={'Yes' if person_detected else 'No'} | Threshold={threshold}"

    record = {
        "recorded_at": recorded_at,
        "location": location,
        "sheet_target": sheet_target,
        "status": status,
        "motion_score": motion_score,
        "person_detected": person_detected,
        "threshold": threshold,
        "note": note,
    }

    sb_ok, sb_info = save_to_supabase(record)

    friend_forwarded = False
    friend_info = "Tidak diaktifkan"
    if FRIEND_WEBHOOK_URL:
        friend_forwarded, friend_info = forward_to_friend(record)

    latest_status.update(record)
    recent_logs.insert(0, {**record, "supabase_saved": sb_ok})
    if len(recent_logs) > 200:
        recent_logs.pop()

    http_code = 201 if sb_ok else 502
    return jsonify({
        "ok": sb_ok,
        "supabase_saved": sb_ok,
        "supabase_info": sb_info,
        "friend_forwarded": friend_forwarded,
        "friend_info": friend_info,
        "record": record,
    }), http_code


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
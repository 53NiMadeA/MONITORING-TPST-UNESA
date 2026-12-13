import os
import time
from datetime import datetime, timezone
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS
import requests

app = Flask(__name__)
CORS(app)

NESAMATE_BASE_URL = os.getenv("NESAMATE_BASE_URL", "https://nesamate.vercel.app").rstrip("/")
NESAMATE_POS_KEY = os.getenv("NESAMATE_POS_KEY", "nesa-pos-6-secret-key").strip()
FRIEND_WEBHOOK_URL = os.getenv("FRIEND_WEBHOOK_URL", "").strip()

SUPABASE_TABLE = "tpst_activity_logs"
BOOTSTRAP_CACHE_TTL_SEC = 300  # Cache koneksi bootstrap 5 menit (tetap bisa di-refresh bila gagal)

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

_bootstrap_cache = {
    "supabase_url": None,
    "supabase_anon_key": None,
    "fetched_at": 0.0,
}

recent_logs = []
last_supabase_write_by_location = {}
last_status_by_location = {}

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


def get_nesamate_supabase_config(force_refresh: bool = False) -> tuple[bool, dict, str]:
    now = time.monotonic()
    if (
        not force_refresh
        and _bootstrap_cache["supabase_url"]
        and _bootstrap_cache["supabase_anon_key"]
        and (now - _bootstrap_cache["fetched_at"]) < BOOTSTRAP_CACHE_TTL_SEC
    ):
        return (
            True,
            {
                "supabase_url": _bootstrap_cache["supabase_url"],
                "supabase_anon_key": _bootstrap_cache["supabase_anon_key"],
            },
            "CACHE",
        )

    if not NESAMATE_BASE_URL or not NESAMATE_POS_KEY:
        return False, {}, "NESAMATE_BASE_URL atau NESAMATE_POS_KEY belum diatur"

    url = f"{NESAMATE_BASE_URL}/api/pos/bootstrap"
    headers = {
        "x-pos-key": NESAMATE_POS_KEY,
        "Accept": "application/json",
    }

    try:
        res = requests.get(url, headers=headers, timeout=10)
        if res.status_code != 200:
            return False, {}, f"Bootstrap HTTP {res.status_code}: {res.text}"

        data = res.json() if res.content else {}
        sb_url = (data.get("supabase_url") or data.get("supabaseUrl") or "").strip()
        sb_key = (
            data.get("supabase_anon_key")
            or data.get("supabaseAnonKey")
            or data.get("supabase_key")
            or ""
        ).strip()

        if not sb_url or not sb_key:
            return False, {}, "Response bootstrap tidak memuat supabase_url atau supabase_anon_key"

        _bootstrap_cache["supabase_url"] = sb_url.rstrip("/")
        _bootstrap_cache["supabase_anon_key"] = sb_key
        _bootstrap_cache["fetched_at"] = now

        return (
            True,
            {
                "supabase_url": _bootstrap_cache["supabase_url"],
                "supabase_anon_key": _bootstrap_cache["supabase_anon_key"],
            },
            "LIVE",
        )
    except requests.RequestException as exc:
        return False, {}, f"Gagal memanggil bootstrap NesaMate: {exc}"
    except ValueError as exc:
        return False, {}, f"Response bootstrap bukan JSON valid: {exc}"


def sanitize_tpst_log_record(payload: dict) -> dict:
    # Hanya ambil kolom yang diizinkan untuk tabel public.tpst_activity_logs (tanpa gambar/base64/video)
    location = payload.get("location") or latest_status["location"]
    meta = LOCATIONS_META.get(location, {})

    recorded_at = payload.get("recorded_at") or datetime.now(timezone.utc).isoformat()
    person_detected = bool(payload.get("person_detected", False))
    motion_score = round(float(payload.get("motion_score", 0.0)), 4)
    threshold = float(payload.get("threshold", meta.get("threshold", 0.0085)))
    status = payload.get("status") or (
        "AKTIF BEKERJA" if (person_detected and motion_score >= threshold) else "TIDAK AKTIF BEKERJA"
    )
    sheet_target = payload.get("sheet_target") or meta.get("sheet_target", "Sheet Mesin Sampah Makanan")
    note = payload.get("note") or (
        f"{meta.get('note', 'Log TPST UNESA')} | Person={'Yes' if person_detected else 'No'} | Threshold={threshold}"
    )

    return {
        "recorded_at": str(recorded_at),
        "location": str(location),
        "sheet_target": str(sheet_target),
        "status": str(status),
        "motion_score": motion_score,
        "person_detected": person_detected,
        "threshold": threshold,
        "note": str(note)[:1000],
    }


def save_to_nesamate_supabase(record: dict) -> tuple[bool, str, str]:
    ok_cfg, cfg, cfg_info = get_nesamate_supabase_config(force_refresh=False)
    if not ok_cfg:
        return False, cfg_info, "NONE"

    endpoint = f"{cfg['supabase_url']}/rest/v1/{SUPABASE_TABLE}"
    headers = {
        "apikey": cfg["supabase_anon_key"],
        "Authorization": f"Bearer {cfg['supabase_anon_key']}",
        "Content-Type": "application/json",
        "Prefer": "return=minimal",
    }

    try:
        res = requests.post(endpoint, json=record, headers=headers, timeout=10)
        # Jika token/database diganti di NesaMate dan cache lama ditolak (401/403/404), refresh sekali
        if res.status_code in (401, 403, 404) and cfg_info == "CACHE":
            ok_cfg2, cfg2, cfg_info2 = get_nesamate_supabase_config(force_refresh=True)
            if ok_cfg2:
                endpoint2 = f"{cfg2['supabase_url']}/rest/v1/{SUPABASE_TABLE}"
                headers2 = {
                    "apikey": cfg2["supabase_anon_key"],
                    "Authorization": f"Bearer {cfg2['supabase_anon_key']}",
                    "Content-Type": "application/json",
                    "Prefer": "return=minimal",
                }
                res = requests.post(endpoint2, json=record, headers=headers2, timeout=10)
                cfg_info = cfg_info2

        if res.status_code in (200, 201, 204):
            return True, f"OK ({cfg_info})", cfg["supabase_url"]
        return False, f"HTTP {res.status_code}: {res.text}", cfg["supabase_url"]
    except requests.RequestException as exc:
        return False, str(exc), cfg["supabase_url"]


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
        "service": "TPST UNESA Backend API (NesaMate Supabase)",
        "status": "running",
        "web_ui": "/app",
        "target_table": f"public.{SUPABASE_TABLE}",
        "endpoints": {
            "health": "GET /api/health",
            "bootstrap_preview": "GET /api/bootstrap-check",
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


@app.route("/api/bootstrap-check", methods=["GET"])
def bootstrap_check():
    ok_cfg, cfg, info = get_nesamate_supabase_config(force_refresh=True)
    return jsonify({
        "ok": ok_cfg,
        "source": info,
        "supabase_url": cfg.get("supabase_url"),
        "has_anon_key": bool(cfg.get("supabase_anon_key")),
        "detail": info,
    }), (200 if ok_cfg else 502)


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
    record = sanitize_tpst_log_record(payload)
    loc_name = record["location"]

    # Aturan performa: maksimal 1x per menit (60 detik) per lokasi, KECUALI saat status berubah
    now_mono = time.monotonic()
    prev_status = last_status_by_location.get(loc_name)
    last_write_mono = last_supabase_write_by_location.get(loc_name, 0.0)
    status_changed = (prev_status is not None and prev_status != record["status"])
    elapsed_sec = now_mono - last_write_mono

    latest_status.update(record)
    last_status_by_location[loc_name] = record["status"]

    if last_write_mono > 0 and not status_changed and elapsed_sec < 60.0:
        wait_sec = round(60.0 - elapsed_sec, 1)
        return jsonify({
            "ok": True,
            "throttled": True,
            "supabase_saved": False,
            "reason": f"Rate limit aktif (maks 1x/menit kecuali status berubah). Coba lagi dalam {wait_sec}s.",
            "record": record,
        }), 200

    sb_ok, sb_info, active_sb_url = save_to_nesamate_supabase(record)
    if sb_ok:
        last_supabase_write_by_location[loc_name] = now_mono

    friend_forwarded = False
    friend_info = "Tidak diaktifkan"
    if FRIEND_WEBHOOK_URL:
        friend_forwarded, friend_info = forward_to_friend(record)

    recent_logs.insert(0, {
        **record,
        "supabase_saved": sb_ok,
        "supabase_url": active_sb_url,
    })
    if len(recent_logs) > 200:
        recent_logs.pop()

    http_code = 201 if sb_ok else 502
    return jsonify({
        "ok": sb_ok,
        "throttled": False,
        "supabase_saved": sb_ok,
        "supabase_info": sb_info,
        "supabase_url": active_sb_url,
        "friend_forwarded": friend_forwarded,
        "friend_info": friend_info,
        "record": record,
    }), http_code


if __name__ == "__main__":
    # Ambil konfigurasi Supabase dari NesaMate saat startup
    boot_ok, boot_cfg, boot_info = get_nesamate_supabase_config(force_refresh=True)
    if boot_ok:
        print(f"[NesaMate Bootstrap] OK ({boot_info}) -> {boot_cfg['supabase_url']} | Table: public.{SUPABASE_TABLE}")
    else:
        print(f"[NesaMate Bootstrap] WARNING: {boot_info}")

    app.run(host="0.0.0.0", port=5000, debug=True)
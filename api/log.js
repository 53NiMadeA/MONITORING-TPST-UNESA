const DEFAULT_BASE_URL = "https://nesamate.vercel.app";
const DEFAULT_POS_KEY = "nesa-pos-6-secret-key";
const SUPABASE_TABLE = "tpst_activity_logs";

const LOCATIONS_META = {
  "Mesin Pengolah Sampah Makanan": {
    sheet_target: "Sheet Mesin Sampah Makanan",
    threshold: 0.0085,
    note: "SOP Pengoperasian Mesin Pengolah Sampah (Pre-start check, bebas benda asing, K3/APD)",
  },
  "Pemilah Sampah Plastik Manual": {
    sheet_target: "Sheet Pemilahan Plastik Manual",
    threshold: 0.0055,
    note: "SOP Penerimaan & Pemilahan TPS 3R (Pemilahan manual, timbang & logbook)",
  },
};

async function fetchNesaMateBootstrap() {
  const baseUrl = (process.env.NESAMATE_BASE_URL || DEFAULT_BASE_URL).replace(/\/+$/, "");
  const posKey = (process.env.NESAMATE_POS_KEY || DEFAULT_POS_KEY).trim();

  if (!baseUrl || !posKey) {
    throw new Error("NESAMATE_BASE_URL atau NESAMATE_POS_KEY belum diatur");
  }

  const response = await fetch(`${baseUrl}/api/pos/bootstrap`, {
    method: "GET",
    headers: {
      "x-pos-key": posKey,
      Accept: "application/json",
    },
  });

  if (!response.ok) {
    const errText = await response.text();
    throw new Error(`Bootstrap HTTP ${response.status}: ${errText}`);
  }

  const data = await response.json();
  const supabaseUrl = (data.supabase_url || data.supabaseUrl || "").trim().replace(/\/+$/, "");
  const supabaseAnonKey = (
    data.supabase_anon_key ||
    data.supabaseAnonKey ||
    data.supabase_key ||
    ""
  ).trim();

  if (!supabaseUrl || !supabaseAnonKey) {
    throw new Error("Response bootstrap tidak memuat supabase_url atau supabase_anon_key");
  }

  return { supabaseUrl, supabaseAnonKey };
}

function sanitizeLogPayload(raw = {}) {
  const location = String(raw.location || "Mesin Pengolah Sampah Makanan");
  const meta = LOCATIONS_META[location] || {};
  const personDetected = Boolean(raw.person_detected ?? false);
  const rawMotion = Number(raw.motion_score ?? 0);
  const motionScore = Number.isFinite(rawMotion) ? Number(rawMotion.toFixed(4)) : 0;
  const rawThreshold = Number(raw.threshold ?? meta.threshold ?? 0.0085);
  const threshold = Number.isFinite(rawThreshold) ? rawThreshold : 0.0085;
  const status = String(
    raw.status || (personDetected && motionScore >= threshold ? "AKTIF BEKERJA" : "TIDAK AKTIF BEKERJA")
  );
  const sheetTarget = String(raw.sheet_target || meta.sheet_target || "Sheet Mesin Sampah Makanan");
  const recordedAt = String(raw.recorded_at || new Date().toISOString());
  const note = String(
    raw.note ||
      `${meta.note || "Log TPST UNESA"} | Person=${personDetected ? "Yes" : "No"} | Threshold=${threshold}`
  ).slice(0, 1000);

  // Hanya kolom teks/angka yang diizinkan untuk public.tpst_activity_logs (tanpa gambar/base64/video)
  return {
    recorded_at: recordedAt,
    location,
    sheet_target: sheetTarget,
    status,
    motion_score: motionScore,
    person_detected: personDetected,
    threshold,
    note,
  };
}

async function shouldThrottleViaSupabase(supabaseUrl, supabaseAnonKey, record) {
  const queryUrl =
    `${supabaseUrl}/rest/v1/${SUPABASE_TABLE}` +
    `?location=eq.${encodeURIComponent(record.location)}` +
    `&order=id.desc&limit=1&select=id,status,created_at,recorded_at`;

  const res = await fetch(queryUrl, {
    method: "GET",
    headers: {
      apikey: supabaseAnonKey,
      Authorization: `Bearer ${supabaseAnonKey}`,
      Accept: "application/json",
    },
  });

  if (!res.ok) {
    return { throttled: false, waitSec: 0 };
  }

  const rows = await res.json();
  if (!Array.isArray(rows) || rows.length === 0) {
    return { throttled: false, waitSec: 0 };
  }

  const lastRow = rows[0];
  if (lastRow.status && lastRow.status !== record.status) {
    return { throttled: false, waitSec: 0 };
  }

  const refTimeStr = lastRow.created_at || lastRow.recorded_at;
  const lastMs = refTimeStr ? Date.parse(refTimeStr) : NaN;
  if (!Number.isFinite(lastMs)) {
    return { throttled: false, waitSec: 0 };
  }

  const elapsedSec = (Date.now() - lastMs) / 1000;
  if (elapsedSec >= 0 && elapsedSec < 60) {
    return { throttled: true, waitSec: Number((60 - elapsedSec).toFixed(1)) };
  }

  return { throttled: false, waitSec: 0 };
}

export default async function handler(req, res) {
  if (req.method === "OPTIONS") {
    return res.status(200).end();
  }

  if (req.method !== "POST") {
    return res.status(405).json({ ok: false, error: "Method not allowed. Use POST." });
  }

  try {
    const body = typeof req.body === "string" ? JSON.parse(req.body || "{}") : (req.body || {});
    const record = sanitizeLogPayload(body);

    const { supabaseUrl, supabaseAnonKey } = await fetchNesaMateBootstrap();
    const rate = await shouldThrottleViaSupabase(supabaseUrl, supabaseAnonKey, record);

    if (rate.throttled) {
      return res.status(200).json({
        ok: true,
        throttled: true,
        supabase_saved: false,
        reason: `Rate limit aktif (maks 1x/menit kecuali status berubah). Coba lagi dalam ${rate.waitSec}s.`,
        record,
      });
    }

    const insertUrl = `${supabaseUrl}/rest/v1/${SUPABASE_TABLE}`;
    const insertRes = await fetch(insertUrl, {
      method: "POST",
      headers: {
        apikey: supabaseAnonKey,
        Authorization: `Bearer ${supabaseAnonKey}`,
        "Content-Type": "application/json",
        Prefer: "return=minimal",
      },
      body: JSON.stringify(record),
    });

    const responseText = await insertRes.text();
    if (!insertRes.ok) {
      return res.status(502).json({
        ok: false,
        throttled: false,
        supabase_saved: false,
        supabase_url: supabaseUrl,
        supabase_info: `HTTP ${insertRes.status}: ${responseText}`,
        record,
      });
    }

    const friendWebhook = (process.env.FRIEND_WEBHOOK_URL || "").trim();
    let friendForwarded = false;
    let friendInfo = "Tidak diaktifkan";
    if (friendWebhook) {
      try {
        const fwRes = await fetch(friendWebhook, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(record),
        });
        friendForwarded = fwRes.ok;
        friendInfo = `HTTP ${fwRes.status}`;
      } catch (fwErr) {
        friendInfo = fwErr.message || "Gagal meneruskan ke FRIEND_WEBHOOK_URL";
      }
    }

    return res.status(201).json({
      ok: true,
      throttled: false,
      supabase_saved: true,
      supabase_url: supabaseUrl,
      friend_forwarded: friendForwarded,
      friend_info: friendInfo,
      record,
    });
  } catch (err) {
    return res.status(502).json({
      ok: false,
      error: err.message || "Terjadi kesalahan pada serverless function /api/log",
    });
  }
}

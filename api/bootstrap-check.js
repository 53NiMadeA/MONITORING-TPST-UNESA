const DEFAULT_BASE_URL = "https://nesamate.vercel.app";
const DEFAULT_POS_KEY = "nesa-pos-6-secret-key";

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

export default async function handler(req, res) {
  try {
    const cfg = await fetchNesaMateBootstrap();
    return res.status(200).json({
      ok: true,
      source: "LIVE",
      supabase_url: cfg.supabaseUrl,
      has_anon_key: Boolean(cfg.supabaseAnonKey),
    });
  } catch (err) {
    return res.status(502).json({
      ok: false,
      error: err.message || "Gagal mengambil bootstrap NesaMate",
    });
  }
}

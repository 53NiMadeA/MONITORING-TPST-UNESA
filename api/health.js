export default function handler(req, res) {
  return res.status(200).json({
    ok: true,
    service: "TPST UNESA Serverless API",
    timestamp: new Date().toISOString(),
  });
}

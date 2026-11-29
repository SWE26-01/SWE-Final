import QRCode from "qrcode"

// A QR code of the phone app's public address in a corner, so visitors can open it on their own
// phones. Drawn on the server from the code's modules (one SVG path), so no QR code runs in the page.
export function PhoneQr({ url }: { url: string }) {
  if (!/^https?:\/\//.test(url)) return null // no host known for a relative address
  const { modules } = QRCode.create(url, { errorCorrectionLevel: "M" })
  const n = modules.size
  let d = ""
  for (let y = 0; y < n; y += 1) for (let x = 0; x < n; x += 1) if (modules.get(y, x)) d += `M${x} ${y}h1v1h-1z`
  return (
    <aside className="phone-qr" aria-label="폰으로 열기">
      <svg className="phone-qr__code" viewBox={`-2 -2 ${n + 4} ${n + 4}`} role="img" aria-label={`스마트홈 앱 주소 QR 코드: ${url}`} shapeRendering="crispEdges">
        <rect x={-2} y={-2} width={n + 4} height={n + 4} fill="#ffffff" />
        <path d={d} fill="#172941" />
      </svg>
      <span className="phone-qr__label">내 폰으로 열기</span>
      <span className="phone-qr__url">{url.replace(/^https?:\/\//, "")}</span>
    </aside>
  )
}

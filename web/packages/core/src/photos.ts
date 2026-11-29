"use client"

// Photos a person adds to a chat: shrunk in the browser before they leave it (a JPEG, its long side at most
// MAX_SIDE px, well under the screens' proxy limit) and a small thumbnail for this browser's own history. The
// Hub passes the photo to the agent that answers and keeps nothing (services/agenthub/chat.py).

export const MAX_PHOTOS = 3
const MAX_SIDE = 1600
const MAX_URL = 2_500_000 // characters of one data: URL (the Hub takes up to 4,000,000)

export type Photo = { url: string; thumb: string }

async function draw(file: Blob, side: number, quality: number): Promise<string> {
  const bitmap = await createImageBitmap(file) // the photo's EXIF orientation applied
  const scale = Math.min(1, side / Math.max(bitmap.width, bitmap.height))
  const canvas = document.createElement("canvas")
  canvas.width = Math.max(1, Math.round(bitmap.width * scale))
  canvas.height = Math.max(1, Math.round(bitmap.height * scale))
  const ctx = canvas.getContext("2d")
  if (!ctx) throw new Error("이 브라우저에서는 사진을 줄이지 못했어요")
  ctx.fillStyle = "#fff" // a transparent PNG becomes a JPEG on white, not black
  ctx.fillRect(0, 0, canvas.width, canvas.height)
  ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height)
  bitmap.close?.()
  return canvas.toDataURL("image/jpeg", quality)
}

/** One photo ready to send, or an error with a sentence for the person. */
export async function preparePhoto(file: File): Promise<Photo> {
  if (!file.type.startsWith("image/")) throw new Error("사진만 보낼 수 있어요")
  let url: string
  try {
    url = await draw(file, MAX_SIDE, 0.85)
    if (url.length > MAX_URL) url = await draw(file, 1200, 0.7)
  } catch {
    throw new Error("이 사진을 열지 못했어요. 다른 사진으로 해 주세요")
  }
  if (url.length > MAX_URL) throw new Error("사진이 너무 커요")
  return { url, thumb: await draw(file, 240, 0.6) }
}

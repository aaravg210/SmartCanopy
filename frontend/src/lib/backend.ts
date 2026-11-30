import { NextResponse } from 'next/server'

/**
 * SmartCanopy analysis backend (FastAPI on the Oracle VM).
 * Override with the BACKEND_URL environment variable in Vercel if the server moves.
 */
export const BACKEND_URL = process.env.BACKEND_URL || 'http://138.2.213.17:8000'

const UNAVAILABLE =
  'The SmartCanopy analysis server is unavailable right now. Please try again in a few minutes.'

/** Forward a request to the backend and relay its JSON response (never cached). */
export async function proxyToBackend(path: string, init: RequestInit = {}): Promise<NextResponse> {
  try {
    const res = await fetch(`${BACKEND_URL}${path}`, {
      ...init,
      cache: 'no-store',
      signal: AbortSignal.timeout(25_000),
    })
    const data = await res.text()
    return new NextResponse(data, {
      status: res.status,
      headers: { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' },
    })
  } catch {
    return NextResponse.json({ detail: UNAVAILABLE }, { status: 502 })
  }
}

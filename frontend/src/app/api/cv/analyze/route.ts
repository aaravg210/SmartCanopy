import { NextRequest } from 'next/server'
import { proxyToBackend } from '@/lib/backend'

export const dynamic = 'force-dynamic'

export async function POST(request: NextRequest) {
  // Pass the visitor's IP through so the backend can rate-limit per visitor
  const forwardedFor = request.headers.get('x-forwarded-for') ?? request.ip ?? ''
  return proxyToBackend('/api/cv/analyze', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Forwarded-For': forwardedFor },
    body: await request.text(),
  })
}

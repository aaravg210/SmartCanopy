import { NextRequest } from 'next/server'
import { proxyToBackend } from '@/lib/backend'

export const dynamic = 'force-dynamic'

export async function GET(_request: NextRequest, { params }: { params: { jobId: string } }) {
  return proxyToBackend(`/api/cv/jobs/${encodeURIComponent(params.jobId)}`)
}

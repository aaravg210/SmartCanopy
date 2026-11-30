/**
 * API Client for SmartCanopy backend
 */

const API_URL = process.env.NEXT_PUBLIC_API_URL || ''

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
    public details?: unknown
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

export async function apiClient<T>(
  endpoint: string,
  options: RequestInit = {}
): Promise<T> {
  const url = `${API_URL}${endpoint}`

  let response: Response
  try {
    response = await fetch(url, {
      ...options,
      headers: {
        'Content-Type': 'application/json',
        ...options.headers,
      },
    })
  } catch (error) {
    // Network error - backend is likely not running
    throw new ApiError(
      'Cannot connect to the analysis server. Please try again in a moment.',
      0
    )
  }

  if (!response.ok) {
    let errorMessage =
      response.status === 429
        ? 'Too many requests right now. Please wait a minute and try again.'
        : 'Something went wrong. Please try again in a moment.'
    try {
      const errorData = await response.json()
      // Backend errors look like {"error": {"message": "..."}}; framework errors use {"detail": "..."}
      const message = errorData?.error?.message ?? errorData?.detail ?? errorData?.message
      if (typeof message === 'string' && message.trim()) errorMessage = message
    } catch {
      // Response wasn't JSON
    }
    throw new ApiError(errorMessage, response.status)
  }

  return response.json()
}

export { API_URL }

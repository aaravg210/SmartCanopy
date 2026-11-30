// SmartCanopy analysis backend; override with BACKEND_URL in Vercel if the server moves.
// Keep in sync with src/lib/backend.ts.
const BACKEND_URL = process.env.BACKEND_URL || 'http://138.2.213.17:8000'

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  images: {
    remotePatterns: [
      {
        protocol: 'https',
        hostname: 'api.mapbox.com',
      },
    ],
  },
  async rewrites() {
    return [
      {
        source: '/api/:path*',
        destination: `${BACKEND_URL}/api/:path*`,
      },
    ]
  },
}

module.exports = nextConfig

'use client'

import { useMapStore } from '@/stores/mapStore'
import { useAnalysisStore } from '@/stores/analysisStore'
import { SITE_COLORS } from '@/lib/mapbox/config'

/**
 * Planting-site legend. Shown on tablets/desktop once results are on the map;
 * on phones the results card carries the same hint to save space.
 */
export default function Legend() {
  const { currentTier } = useMapStore()
  const { currentAnalysis } = useAnalysisStore()

  if (currentTier !== 'street' || !currentAnalysis || currentAnalysis.planting_sites.length === 0) {
    return null
  }

  return (
    <div className="hidden sm:block absolute bottom-8 left-4 bg-white rounded-lg shadow-lg p-4 z-10 max-w-xs">
      <h3 className="text-sm font-semibold text-gray-700 mb-2">Planting Sites</h3>
      <div className="flex items-center gap-2">
        <div className="w-4 h-4 rounded-full" style={{ backgroundColor: SITE_COLORS.recommended }} />
        <span className="text-xs text-gray-600">Recommended site</span>
      </div>
      <div className="mt-2 pt-2 border-t">
        <p className="text-xs text-gray-600">
          <span className="font-medium">Priority:</span> Higher number = better site
        </p>
      </div>
      <p className="text-xs text-gray-500 mt-2">Click a site to view details &amp; recommendations</p>
    </div>
  )
}

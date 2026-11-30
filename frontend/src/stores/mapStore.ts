import { create } from 'zustand'
import type { MapTier, ViewState } from '@/types'
import { MAPBOX_CONFIG, getTierFromZoom } from '@/lib/mapbox/config'

interface MapState {
  // Current map state (tier is derived from zoom; site pins show at 'street')
  currentTier: MapTier
  viewState: ViewState

  // Map instance reference (set by MapContainer)
  mapInstance: mapboxgl.Map | null

  // Actions
  setMapInstance: (map: mapboxgl.Map | null) => void
  setViewState: (viewState: ViewState) => void
  setTier: (tier: MapTier) => void

  // Navigation
  flyToCoordinates: (center: [number, number], zoom: number) => void
  resetView: () => void
}

export const useMapStore = create<MapState>((set, get) => ({
  // Initial state
  currentTier: 'city',
  viewState: {
    center: MAPBOX_CONFIG.initialView.center,
    zoom: MAPBOX_CONFIG.initialView.zoom,
  },
  mapInstance: null,

  // Actions
  setMapInstance: (map) => set({ mapInstance: map }),

  setViewState: (viewState) => {
    const tier = getTierFromZoom(viewState.zoom)
    set({ viewState, currentTier: tier })
  },

  setTier: (tier) => set({ currentTier: tier }),

  // Navigation
  flyToCoordinates: (center, zoom) => {
    const { mapInstance } = get()
    if (!mapInstance) return

    mapInstance.flyTo({
      center,
      zoom,
      duration: MAPBOX_CONFIG.flyTo.duration,
      essential: MAPBOX_CONFIG.flyTo.essential,
    })
  },

  resetView: () => {
    const { mapInstance } = get()
    if (!mapInstance) return

    mapInstance.flyTo({
      center: MAPBOX_CONFIG.initialView.center,
      zoom: MAPBOX_CONFIG.initialView.zoom,
      duration: MAPBOX_CONFIG.flyTo.duration,
      essential: MAPBOX_CONFIG.flyTo.essential,
    })
  },
}))

'use client'

import { useEffect, useRef, useState } from 'react'
import mapboxgl from 'mapbox-gl'
import { useMapStore } from '@/stores/mapStore'
import { MAPBOX_CONFIG } from '@/lib/mapbox/config'
import MapControls from './MapControls'
import StreetLayer from './StreetLayer'
import SidePanel from '../panels/SidePanel'
import Legend from './Legend'

// Set Mapbox token
mapboxgl.accessToken = process.env.NEXT_PUBLIC_MAPBOX_TOKEN || ''

export default function MapContainer() {
  const mapContainer = useRef<HTMLDivElement>(null)
  const map = useRef<mapboxgl.Map | null>(null)
  const [mapLoaded, setMapLoaded] = useState(false)
  const { setMapInstance, setViewState, mapInstance } = useMapStore()

  // Initialize map
  useEffect(() => {
    if (!mapContainer.current || map.current) return

    // Check for Mapbox token
    if (!mapboxgl.accessToken) {
      console.error('Mapbox token not found. Set NEXT_PUBLIC_MAPBOX_TOKEN in .env.local')
      return
    }

    // Create map instance
    map.current = new mapboxgl.Map({
      container: mapContainer.current,
      style: MAPBOX_CONFIG.style,
      center: MAPBOX_CONFIG.initialView.center,
      zoom: MAPBOX_CONFIG.initialView.zoom,
    })

    const mapInstance = map.current

    // Add navigation controls
    mapInstance.addControl(new mapboxgl.NavigationControl(), 'top-right')

    // Track view state changes
    mapInstance.on('moveend', () => {
      const center = mapInstance.getCenter()
      const zoom = mapInstance.getZoom()
      setViewState({
        center: [center.lng, center.lat],
        zoom,
      })
    })

    mapInstance.on('load', () => {
      // Store map instance and mark as loaded
      setMapInstance(mapInstance)
      setMapLoaded(true)
    })

    // Cleanup
    return () => {
      mapInstance.remove()
      map.current = null
      setMapInstance(null)
    }
  }, [setMapInstance, setViewState])

  return (
    <div className="relative w-full h-full">
      {/* Map container */}
      <div ref={mapContainer} className="map-container" />

      {/* Street layer - rendered when map is loaded */}
      {mapLoaded && mapInstance && (
        <StreetLayer map={mapInstance} />
      )}

      {/* Map controls overlay */}
      <MapControls />

      {/* Legend */}
      <Legend />

      {/* Side panel for site details */}
      <SidePanel />
    </div>
  )
}

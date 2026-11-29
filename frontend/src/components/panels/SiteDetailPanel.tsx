'use client'

import { useEffect, useState } from 'react'
import type { PlantingSiteResponse, SpeciesData } from '@/types'
import { getPriorityNumber, getPriorityLevel } from '@/types'
import { fetchSpecies } from '@/lib/api/cv'
import { useAnalysisStore } from '@/stores/analysisStore'

// Our City Forest — Community Nursery donation program (no free-tree grants are active)
const OCF_TREE_PROGRAM_URL = 'https://www.ourcityforest.org/free-trees' // page now describes the donation program
const OCF_NURSERY_URL = 'https://www.ourcityforest.org/nursery'
const OCF_NURSERY_SPECIES_URL = 'https://www.ourcityforest.org/nursery-species'
const OCF_NURSERY_ADDRESS = '1000 Spring Street, San Jose, CA 95110'
const OCF_NURSERY_MAP_URL =
  'https://www.google.com/maps/search/?api=1&query=' + encodeURIComponent(`Our City Forest Community Nursery, ${OCF_NURSERY_ADDRESS}`)
const OCF_STREET_TREES_EMAIL = 'streettrees@ourcityforest.org'
const OCF_NURSERY_EMAIL = 'treenursery@ourcityforest.org'

type Tab = 'species' | 'benefits' | 'get-tree'

interface SiteDetailPanelProps {
  site: PlantingSiteResponse
  analysisAddress?: string
}

export default function SiteDetailPanel({ site, analysisAddress }: SiteDetailPanelProps) {
  const [activeTab, setActiveTab] = useState<Tab>('species')
  const [species, setSpecies] = useState<SpeciesData[]>([])
  const [speciesLoading, setSpeciesLoading] = useState(true)
  const [speciesError, setSpeciesError] = useState<string | null>(null)
  const [nativeOnly, setNativeOnly] = useState(false)
  const [droughtOnly, setDroughtOnly] = useState(false)
  const [selectedSpecies, setSelectedSpecies] = useState<SpeciesData | null>(null)
  const [projectionYears, setProjectionYears] = useState(10)
  const [diyOpen, setDiyOpen] = useState(false)

  const { currentAnalysis } = useAnalysisStore()
  const allScores = (currentAnalysis?.planting_sites ?? []).map((s) => s.suitability_score)
  const priority = getPriorityNumber(site.suitability_score, allScores)
  const priorityLevel = getPriorityLevel(site.suitability_score)

  const priorityColors = {
    high: { bg: 'bg-green-100', text: 'text-green-800', ring: 'ring-green-500' },
    medium: { bg: 'bg-amber-100', text: 'text-amber-800', ring: 'ring-amber-500' },
    low: { bg: 'bg-gray-100', text: 'text-gray-800', ring: 'ring-gray-500' },
  }
  const colors = priorityColors[priorityLevel]

  // Derive max tree height from the room available for the canopy (CV v2+),
  // falling back to open area for older results: small sites need smaller trees
  const canopyFt = site.max_canopy_diameter_ft
  const maxHeightFt =
    canopyFt !== undefined
      ? canopyFt < 20 ? 25 : canopyFt < 32 ? 35 : 50
      : site.area_sq_ft < 400 ? 25 : site.area_sq_ft < 900 ? 35 : 50

  // Rank species by fit for this specific site
  const rankForSite = (sp: SpeciesData): number => {
    const heightScore = Math.max(0, 1 - sp.mature_height_ft / maxHeightFt)
    const droughtScore = sp.drought_tolerant ? 0.3 : 0
    const nativeScore = sp.native_regions?.includes('california') ? 0.2 : 0
    const roadScore = site.has_nearby_roads && sp.mature_spread_ft < 25 ? 0.2 : 0
    return heightScore * 0.3 + droughtScore + nativeScore + roadScore
  }

  useEffect(() => {
    let cancelled = false
    setSpeciesLoading(true)
    setSpeciesError(null)
    setSelectedSpecies(null)

    fetchSpecies({
      hardiness_zone: 10,
      native_only: nativeOnly,
      drought_tolerant: droughtOnly || undefined,
      max_height_ft: maxHeightFt,
      limit: 20,
    })
      .then((data) => {
        if (cancelled) return
        // Sort by site-specific fit score so the best-fit species appears first
        const ranked = [...data].sort((a, b) => rankForSite(b) - rankForSite(a))
        setSpecies(ranked)
        if (ranked.length > 0) setSelectedSpecies(ranked[0])
      })
      .catch(() => {
        if (!cancelled) setSpeciesError('Could not load species — is the API running?')
      })
      .finally(() => {
        if (!cancelled) setSpeciesLoading(false)
      })

    return () => { cancelled = true }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nativeOnly, droughtOnly, site.site_id])

  const tabs: { id: Tab; icon: string; top: string; bottom: string }[] = [
    { id: 'species', icon: '🌿', top: 'Recommended', bottom: 'Species' },
    { id: 'benefits', icon: '📊', top: 'Environmental', bottom: 'Benefits' },
    { id: 'get-tree', icon: '🌳', top: 'Get Your', bottom: 'Tree' },
  ]

  return (
    <div className="flex flex-col h-full">
      {/* Site header */}
      <div className="p-5 border-b">
        <div className="flex items-start gap-4 mb-4">
          <div className={`w-12 h-12 rounded-full ${colors.bg} ${colors.text} flex items-center justify-center font-bold text-lg ring-2 ${colors.ring} shrink-0`}>
            {priority}
          </div>
          <div className="min-w-0">
            <h2 className="text-base font-semibold text-gray-900">Planting Site</h2>
            <p className="text-sm text-gray-500">Priority: {priorityLevel.charAt(0).toUpperCase() + priorityLevel.slice(1)}</p>
            {analysisAddress && <p className="text-xs text-gray-400 mt-0.5 truncate">{analysisAddress}</p>}
          </div>
        </div>

        <div>
          <div className="flex justify-between text-xs mb-1">
            <span className="text-gray-500">Suitability</span>
            <span className="font-medium text-gray-800">{(site.suitability_score * 100).toFixed(0)}%</span>
          </div>
          <div className="h-1.5 bg-gray-200 rounded-full overflow-hidden">
            <div
              className={`h-full rounded-full ${priorityLevel === 'high' ? 'bg-green-500' : priorityLevel === 'medium' ? 'bg-amber-500' : 'bg-gray-400'}`}
              style={{ width: `${site.suitability_score * 100}%` }}
            />
          </div>
        </div>

        <div className="flex gap-3 mt-3 text-xs text-gray-500">
          <span>NDVI {site.avg_ndvi.toFixed(2)}</span>
        </div>

        {(site.has_nearby_roads || site.has_nearby_buildings) && (
          <div className="mt-3 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2 text-xs text-amber-700 flex gap-2 items-start">
            <span className="mt-0.5">⚠️</span>
            <span>
              Near {[site.has_nearby_roads && 'roads', site.has_nearby_buildings && 'buildings'].filter(Boolean).join(' & ')}
              {' '}— confirm clearances before planting.
            </span>
          </div>
        )}
      </div>

      {/* Tabs */}
      <div className="flex border border-green-300 shrink-0 rounded-none">
        {tabs.map((tab) => (
          <button
            key={tab.id}
            onClick={() => setActiveTab(tab.id)}
            className={`flex-1 py-4 px-2 transition-colors text-center flex flex-col items-center gap-1 ${
              activeTab === tab.id
                ? 'text-green-700 border-b-4 border-green-600 bg-green-50'
                : 'text-gray-900 hover:bg-gray-50 border-b-4 border-transparent'
            }`}
          >
            <span className="text-xl leading-none">{tab.icon}</span>
            <span className="text-xs font-medium leading-tight text-gray-700">{tab.top}</span>
            <span className="text-base font-bold leading-tight">{tab.bottom}</span>
          </button>
        ))}
      </div>

      {/* Tab content */}
      <div className="flex-1 overflow-y-auto">
        {activeTab === 'species' && (
          <SpeciesTab
            species={species}
            loading={speciesLoading}
            error={speciesError}
            nativeOnly={nativeOnly}
            droughtOnly={droughtOnly}
            selectedSpecies={selectedSpecies}
            onToggleNative={() => setNativeOnly((v) => !v)}
            onToggleDrought={() => setDroughtOnly((v) => !v)}
            onSelectSpecies={setSelectedSpecies}
          />
        )}
        {activeTab === 'benefits' && (
          <BenefitsTab
            species={species}
            selectedSpecies={selectedSpecies}
            projectionYears={projectionYears}
            onSelectSpecies={setSelectedSpecies}
            onChangeYears={setProjectionYears}
          />
        )}
        {activeTab === 'get-tree' && (
          <GetTreeTab
            speciesName={selectedSpecies?.common_name}
            diyOpen={diyOpen}
            onToggleDiy={() => setDiyOpen((v) => !v)}
          />
        )}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Tab 1: Recommended Species
// ---------------------------------------------------------------------------

function SpeciesTab({
  species, loading, error, nativeOnly, droughtOnly, selectedSpecies,
  onToggleNative, onToggleDrought, onSelectSpecies,
}: {
  species: SpeciesData[]
  loading: boolean
  error: string | null
  nativeOnly: boolean
  droughtOnly: boolean
  selectedSpecies: SpeciesData | null
  onToggleNative: () => void
  onToggleDrought: () => void
  onSelectSpecies: (s: SpeciesData) => void
}) {
  return (
    <div className="p-4">
      <p className="text-xs font-semibold text-gray-500 uppercase tracking-wide mb-1">Filters</p>
      <div className="flex gap-2 mb-4">
        <FilterChip active={nativeOnly} onClick={onToggleNative} label="CA Native" />
        <FilterChip active={droughtOnly} onClick={onToggleDrought} label="Drought Tolerant" />
      </div>

      {loading && (
        <div className="flex items-center justify-center py-12 text-gray-400 text-sm gap-2">
          <div className="w-4 h-4 border-2 border-green-500 border-t-transparent rounded-full animate-spin" />
          Loading species…
        </div>
      )}
      {error && <div className="py-6 text-center text-sm text-red-500">{error}</div>}
      {!loading && !error && species.length === 0 && (
        <div className="py-6 text-center text-sm text-gray-400">No species match the current filters.</div>
      )}

      <div className="space-y-3">
        {species.map((sp, idx) => (
          <SpeciesCard
            key={sp.species_id}
            species={sp}
            selected={selectedSpecies?.species_id === sp.species_id}
            bestPick={idx === 0}
            onSelect={() => onSelectSpecies(sp)}
          />
        ))}
      </div>

      {!loading && species.length > 0 && (
        <p className="text-sm text-gray-700 mt-4 text-center">
          Species availability subject to change — confirm with Our City Forest before visiting.
        </p>
      )}
    </div>
  )
}

function FilterChip({ active, onClick, label }: { active: boolean; onClick: () => void; label: string }) {
  return (
    <button
      onClick={onClick}
      className={`px-3 py-1.5 rounded-full text-xs font-medium transition-colors border ${
        active
          ? 'bg-green-600 text-white border-green-600'
          : 'bg-white text-gray-600 border-gray-300 hover:border-green-400'
      }`}
    >
      {label}
    </button>
  )
}

function SpeciesCard({ species: sp, selected, bestPick, onSelect }: { species: SpeciesData; selected: boolean; bestPick: boolean; onSelect: () => void }) {
  const isNative = sp.native_regions?.includes('california')

  return (
    <div
      onClick={onSelect}
      className={`rounded-lg border p-4 cursor-pointer transition-all ${
        selected ? 'border-green-500 bg-green-50' : 'border-gray-200 hover:border-green-300 bg-white'
      }`}
    >
      {bestPick && (
        <div className="flex items-center gap-1.5 mb-2">
          <span className="bg-green-600 text-white text-xs font-semibold px-2 py-0.5 rounded-full">Great Pick</span>
        </div>
      )}
      <div className="flex items-start justify-between gap-2 mb-2">
        <div className="min-w-0">
          <p className="font-medium text-gray-900 text-sm">{sp.common_name}</p>
          <p className="text-xs text-gray-400 italic truncate">{sp.scientific_name}</p>
        </div>
        <div className="flex gap-1 shrink-0 flex-wrap justify-end">
          {isNative && <Badge text="CA Native" color="green" />}
          {sp.drought_tolerant && <Badge text="Drought OK" color="blue" />}
        </div>
      </div>

      <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-xs text-gray-600 mb-3">
        <span>Height: {sp.mature_height_ft} ft</span>
        <span>Spread: {sp.mature_spread_ft} ft</span>
        <span>CO₂: {sp.co2_sequestration_kg_year} kg/yr</span>
        <span>Stormwater captured: {sp.stormwater_interception_gal_year.toFixed(0)} gal/yr</span>
      </div>

      <a
        href={OCF_NURSERY_SPECIES_URL}
        target="_blank"
        rel="noopener noreferrer"
        onClick={(e) => e.stopPropagation()}
        className="block w-full text-center py-2 rounded-md bg-green-600 hover:bg-green-700 text-white text-xs font-medium transition-colors"
      >
        Check availability at OCF&apos;s Community Nursery →
      </a>
    </div>
  )
}

function Badge({ text, color }: { text: string; color: 'green' | 'blue' | 'amber' }) {
  const cls = color === 'green' ? 'bg-green-100 text-green-700' : color === 'blue' ? 'bg-blue-100 text-blue-700' : 'bg-amber-100 text-amber-700'
  return <span className={`px-1.5 py-0.5 rounded text-xs font-medium ${cls}`}>{text}</span>
}

// ---------------------------------------------------------------------------
// Tab 2: Environmental Benefits
// ---------------------------------------------------------------------------

function BenefitsTab({
  species, selectedSpecies, projectionYears, onSelectSpecies, onChangeYears,
}: {
  species: SpeciesData[]
  selectedSpecies: SpeciesData | null
  projectionYears: number
  onSelectSpecies: (s: SpeciesData) => void
  onChangeYears: (y: number) => void
}) {
  if (!selectedSpecies) {
    return (
      <div className="p-6 text-center text-sm text-gray-400">
        Select a species in the Species tab to see projected benefits.
      </div>
    )
  }

  const co2Total = selectedSpecies.co2_sequestration_kg_year * projectionYears
  const stormTotal = selectedSpecies.stormwater_interception_gal_year * projectionYears
  const airTotal = selectedSpecies.air_pollution_removal_kg_year * projectionYears
  // A car emits ~12.6 kg CO₂/day; a washing machine uses ~20 gal/load
  const carDays = Math.round(co2Total / 12.6)
  const laundryLoads = Math.round(stormTotal / 20)

  return (
    <div className="p-4">
      {species.length > 1 && (
        <div className="mb-4">
          <label className="text-xs text-gray-500 mb-1 block">Species</label>
          <select
            value={selectedSpecies.species_id}
            onChange={(e) => {
              const sp = species.find((s) => s.species_id === e.target.value)
              if (sp) onSelectSpecies(sp)
            }}
            className="w-full text-sm border border-gray-300 rounded-lg px-3 py-2 text-gray-800 focus:outline-none focus:ring-2 focus:ring-green-500"
          >
            {species.map((sp) => (
              <option key={sp.species_id} value={sp.species_id}>{sp.common_name}</option>
            ))}
          </select>
        </div>
      )}

      <div className="mb-5">
        <div className="flex justify-between text-xs mb-1">
          <span className="text-gray-500">Projection period</span>
          <span className="font-medium text-gray-800">{projectionYears} years</span>
        </div>
        <input
          type="range"
          min={1}
          max={30}
          value={projectionYears}
          onChange={(e) => onChangeYears(Number(e.target.value))}
          className="w-full accent-green-600"
        />
        <div className="flex justify-between text-xs text-gray-400 mt-0.5">
          <span>1 yr</span>
          <span>30 yrs</span>
        </div>
      </div>

      <div className="space-y-3">
        <BenefitCard
          icon="🌿"
          label="CO₂ Absorbed"
          value={`${co2Total.toLocaleString(undefined, { maximumFractionDigits: 0 })} kg`}
          sub={`${selectedSpecies.co2_sequestration_kg_year} kg per year`}
          equiv={`That's like taking a car off the road for ${carDays.toLocaleString()} day${carDays !== 1 ? 's' : ''}`}
          color="green"
        />
        <BenefitCard
          icon="💧"
          label="Stormwater Intercepted"
          value={`${stormTotal.toLocaleString(undefined, { maximumFractionDigits: 0 })} gal`}
          sub={`${selectedSpecies.stormwater_interception_gal_year.toFixed(0)} gal per year`}
          equiv={`Enough to fill ${laundryLoads.toLocaleString()} washing machine loads`}
          color="blue"
        />
        <BenefitCard
          icon="💨"
          label="Air Pollution Removed"
          value={`${airTotal.toFixed(2)} kg`}
          sub={`${selectedSpecies.air_pollution_removal_kg_year} kg per year`}
          color="purple"
        />
      </div>

      <p className="text-xs text-gray-400 mt-4 text-center">
        Estimates based on i-Tree data for mature {selectedSpecies.common_name}.
      </p>
    </div>
  )
}

function BenefitCard({
  icon, label, value, sub, equiv, color,
}: {
  icon: string
  label: string
  value: string
  sub: string
  equiv?: string
  color: 'green' | 'blue' | 'purple'
}) {
  const styles = {
    green: { wrap: 'bg-green-50 border-green-200', val: 'text-green-700' },
    blue: { wrap: 'bg-blue-50 border-blue-200', val: 'text-blue-700' },
    purple: { wrap: 'bg-purple-50 border-purple-200', val: 'text-purple-700' },
  }[color]

  return (
    <div className={`rounded-lg border p-4 ${styles.wrap}`}>
      <div className="flex items-center gap-2 mb-1">
        <span className="text-lg">{icon}</span>
        <span className="text-xs font-medium text-gray-600">{label}</span>
      </div>
      <p className={`text-2xl font-bold ${styles.val}`}>{value}</p>
      <p className="text-xs text-gray-500 mt-0.5">{sub}</p>
      {equiv && <p className="text-sm text-gray-700 mt-1 font-medium">{equiv}</p>}
    </div>
  )
}

// ---------------------------------------------------------------------------
// Tab 3: Get Your Tree
// ---------------------------------------------------------------------------

function GetTreeTab({
  speciesName,
  diyOpen,
  onToggleDiy,
}: {
  speciesName?: string
  diyOpen: boolean
  onToggleDiy: () => void
}) {
  return (
    <div className="p-5 space-y-5">
      {/* Primary CTA — donation program at the Community Nursery */}
      <div className="rounded-xl bg-green-600 text-white p-5 text-center">
        <div className="text-3xl mb-2">🌳</div>
        <h3 className="font-semibold text-lg mb-1">Get a tree from Our City Forest</h3>
        <p className="text-green-50 text-sm mb-1">
          Take home a 15-gallon tree from OCF&apos;s Community Nursery for a{' '}
          <span className="font-semibold text-white">tax-deductible donation of $150–$200</span>.
        </p>
        <p className="text-green-100 text-xs mb-4">
          Your donation also helps OCF plant trees in underserved neighborhoods across Silicon Valley.
        </p>
        <a
          href={OCF_TREE_PROGRAM_URL}
          target="_blank"
          rel="noopener noreferrer"
          className="block w-full py-3 rounded-lg bg-white text-green-700 font-semibold text-sm hover:bg-green-50 transition-colors"
        >
          Learn About the Tree Donation Program →
        </a>
      </div>

      {/* Visit the nursery */}
      <div className="rounded-lg border border-gray-200 p-4">
        <p className="font-semibold text-gray-900 text-sm mb-2">📍 Visit the Community Nursery</p>
        <a
          href={OCF_NURSERY_MAP_URL}
          target="_blank"
          rel="noopener noreferrer"
          className="text-sm text-green-700 hover:underline font-medium"
        >
          {OCF_NURSERY_ADDRESS}
        </a>
        <ul className="mt-2 text-sm text-gray-700 space-y-0.5">
          <li>Thursdays &amp; Fridays: 9am–12pm</li>
          <li>Saturdays: 9am–2pm</li>
        </ul>
        <p className="mt-3 text-xs text-gray-600">
          {speciesName ? (
            <>
              Ask the nursery team about a <span className="font-semibold text-gray-800">{speciesName}</span>, or let
              them match you with a tree that fits your space.
            </>
          ) : (
            <>The nursery team can help match you with a tree that fits your space.</>
          )}
        </p>
        <a
          href={OCF_NURSERY_URL}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-block mt-2 text-xs text-green-700 underline font-medium"
        >
          Nursery details &amp; current hours →
        </a>
      </div>

      {/* Questions */}
      <div className="rounded-lg bg-gray-50 border border-gray-200 p-4">
        <p className="font-semibold text-gray-900 text-sm mb-2">Have questions?</p>
        <div className="space-y-2 text-xs text-gray-700">
          <p>
            Tree planting &amp; delivery:{' '}
            <a href={`mailto:${OCF_STREET_TREES_EMAIL}`} className="text-green-700 underline font-medium">
              {OCF_STREET_TREES_EMAIL}
            </a>
          </p>
          <p>
            Nursery inventory:{' '}
            <a href={`mailto:${OCF_NURSERY_EMAIL}`} className="text-green-700 underline font-medium">
              {OCF_NURSERY_EMAIL}
            </a>
          </p>
        </div>
      </div>

      {/* DIY collapsible */}
      <div className="border border-gray-200 rounded-lg overflow-hidden">
        <button
          onClick={onToggleDiy}
          className="w-full flex items-center justify-between px-4 py-3 text-sm font-medium text-gray-700 bg-gray-50 hover:bg-gray-100 transition-colors"
        >
          <span>I&apos;ll plant it myself</span>
          <svg
            className={`w-4 h-4 text-gray-400 transition-transform ${diyOpen ? 'rotate-180' : ''}`}
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 9l-7 7-7-7" />
          </svg>
        </button>
        {diyOpen && (
          <div className="px-4 py-4 text-sm text-gray-600 space-y-3">
            <p className="font-medium text-gray-700 text-xs">Basic planting steps:</p>
            <ol className="list-decimal list-inside space-y-2 text-xs leading-relaxed text-gray-600">
              <li>Call 811 at least 2 days before digging to mark underground utilities.</li>
              <li>Dig a hole 2–3× the width of the root ball and the same depth.</li>
              <li>Remove the tree from its container; gently loosen circling roots.</li>
              <li>Place tree so the root flare sits at or slightly above ground level.</li>
              <li>Backfill with native soil, tamping lightly to remove air pockets.</li>
              <li>Water deeply immediately; add 3–4 inches of mulch, keeping it away from the trunk.</li>
              <li>Water 2× per week for the first summer; once weekly after that.</li>
            </ol>
            <p className="text-xs text-gray-400">
              Contact Our City Forest for species-specific planting guidance.
            </p>
          </div>
        )}
      </div>

      <p className="text-sm text-gray-700 text-center">
        SmartCanopy is an independent tool supporting urban forestry in the Bay Area.
        Donation amounts, hours, and species availability are set by Our City Forest and may change — check
        their website before visiting.
      </p>
    </div>
  )
}

import { useEffect, useMemo, useRef } from 'react'
import L from 'leaflet'
import { LocateFixed, MapPinOff } from 'lucide-react'
import { feature } from 'topojson-client'
import countriesTopology from 'world-atlas/countries-110m.json'
import type { AisBlock, BlockTranslator } from './block-types'
import { geometryOf, nearestWorld } from './map-geometry'
import type { Coordinate, MapMarker } from './map-geometry'
import { formatStamp, shipmentLabel } from './block-types'
import { useI18n } from './i18n'
import 'leaflet/dist/leaflet.css'
import './blocks.css'

const topo = countriesTopology as unknown as Parameters<typeof feature>[0]
const countries = feature(topo, topo.objects.countries)

function markerIcon(kind: MapMarker['kind']) {
  const symbol = kind === 'ais'
    ? '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m3 12 9-5 9 5-3.5 6h-11zM8 9V5h8v4M12 5V2M3 22c2 0 2-2 4-2s2 2 5 2 3-2 5-2 2 2 4 2"/></svg>'
    : '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M9 8v8m6-8v8"/></svg>'
  return L.divIcon({ html: symbol, className: `op-map-marker op-map-marker--${kind}`, iconSize: [30, 30], iconAnchor: [15, 15], popupAnchor: [0, -14] })
}

function markerLabel(marker: MapMarker, t: BlockTranslator) {
  if (marker.kind === 'ais') return [marker.block.vessel?.name, t('blocks.map.aisPosition')].filter(Boolean).join(' · ')
  return `${shipmentLabel(marker.block, t)} · ${t('blocks.map.containerPosition')}`
}

function popupFor(marker: MapMarker, locale: string, t: BlockTranslator) {
  const { block, point, kind } = marker
  const element = document.createElement('div')
  element.className = 'op-map-popup'
  const title = document.createElement('strong')
  title.textContent = markerLabel(marker, t)
  element.append(title)
  const entries = [
    [t('blocks.map.associatedContainer'), shipmentLabel(block, t)],
    ...(kind === 'ais' && block.vessel?.imo ? [[t('blocks.map.imo'), block.vessel.imo]] : []),
    [t('blocks.map.coordinates'), `${point.latitude.toFixed(5)}, ${point.longitude.toFixed(5)}`],
    [t('blocks.map.updated'), formatStamp(point.updated_at, locale)],
    [t('blocks.map.source'), t(kind === 'ais' ? 'blocks.map.sourceAis' : 'blocks.map.sourceCarrier')],
  ]
  for (const [label, value] of entries) {
    const row = document.createElement('div')
    const key = document.createElement('span')
    const text = document.createElement('span')
    key.textContent = label
    text.textContent = value
    row.append(key, text)
    element.append(row)
  }
  return element
}

/** Only plots the backend's typed coordinates. Natural Earth is geography, never shipment evidence. */
export function VesselMap({ blocks, height = 330 }: { blocks: readonly AisBlock[]; height?: number }) {
  const { locale, t } = useI18n()
  const geometry = useMemo(() => geometryOf(blocks), [blocks])
  const host = useRef<HTMLDivElement>(null)
  const renderedGeometry = useRef<typeof geometry | null>(null)
  const instance = useRef<{ map: L.Map; overlay: L.LayerGroup } | null>(null)
  const resetView = useRef<() => void>(() => undefined)
  const markersByKind = useRef<{ ais: L.Marker[]; container: L.Marker[] }>({ ais: [], container: [] })
  const hasGeometry = !!(geometry.markers.length || geometry.paths.length)
  const hasAis = geometry.markers.some((marker) => marker.kind === 'ais')
  const hasContainer = geometry.markers.some((marker) => marker.kind === 'container')

  useEffect(() => {
    if (!hasGeometry || !host.current) return
    const map = L.map(host.current, {
      center: [22, 0], zoom: 2, minZoom: 1, maxZoom: 12, zoomDelta: .5, zoomSnap: .25,
      maxBounds: L.latLngBounds([-85, -720], [85, 720]),
      scrollWheelZoom: false, zoomControl: false, attributionControl: false, preferCanvas: true,
    })
    // Repeat the offline basemap on adjacent world copies so routes remain continuous across ±180°.
    for (const shift of [-720, -360, 0, 360, 720]) {
      L.geoJSON(countries, {
        coordsToLatLng: ([longitude, latitude]) => L.latLng(latitude, longitude + shift),
        interactive: false,
        style: { color: '#cdd6d4', weight: .65, fillColor: '#eeeee7', fillOpacity: 1 },
      }).addTo(map)
    }
    const overlay = L.layerGroup().addTo(map)
    const target = host.current
    const resize = new ResizeObserver(() => map.invalidateSize({ pan: false }))
    resize.observe(target)
    instance.current = { map, overlay }
    return () => {
      resize.disconnect()
      instance.current = null
      renderedGeometry.current = null
      resetView.current = () => undefined
      map.remove()
    }
  }, [hasGeometry])

  useEffect(() => {
    const map = instance.current?.map
    if (!hasGeometry || !map) return
    const controls = L.control.zoom({
      position: 'topright',
      zoomInTitle: t('blocks.map.zoomIn'),
      zoomOutTitle: t('blocks.map.zoomOut'),
    }).addTo(map)
    return () => { controls.remove() }
  }, [hasGeometry, locale, t])

  useEffect(() => {
    if (!instance.current) return
    const { map, overlay } = instance.current
    overlay.clearLayers()
    markersByKind.current = { ais: [], container: [] }
    const bounds = L.latLngBounds([])
    for (const path of geometry.paths) {
      L.polyline(path, { color: '#20808D', weight: 2.5, opacity: .83, dashArray: '6 6', interactive: false }).addTo(overlay)
      for (const point of path) bounds.extend(point)
    }
    for (const marker of geometry.markers) {
      const point: Coordinate = [marker.point.latitude, nearestWorld(marker.point.longitude, geometry.anchor)]
      const label = markerLabel(marker, t)
      const icon = L.marker(point, { icon: markerIcon(marker.kind), title: label, keyboard: true, riseOnHover: true,
        zIndexOffset: marker.kind === 'ais' ? 100 : 0 })
        .bindPopup(popupFor(marker, locale, t), { maxWidth: 290, minWidth: 190 })
        .on('popupopen', (event: L.PopupEvent) => {
          event.popup.getElement()?.querySelector('.leaflet-popup-close-button')
            ?.setAttribute('aria-label', t('blocks.map.close'))
        }).addTo(overlay)
      icon.getElement()?.setAttribute('aria-label', label)
      markersByKind.current[marker.kind].push(icon)
      bounds.extend(point)
    }
    resetView.current = () => {
      if (bounds.isValid()) map.fitBounds(bounds, { padding: [35, 35], maxZoom: 5, animate: false })
    }
    if (renderedGeometry.current !== geometry) resetView.current()
    renderedGeometry.current = geometry
  }, [geometry, locale, t])

  function revealMarker(kind: MapMarker['kind']) {
    // Both underlying observations stay inspectable even when symbols overlap at this zoom.
    const markers = markersByKind.current[kind]
    const opened = markers.findIndex((marker) => marker.isPopupOpen())
    const next = markers[(opened + 1) % markers.length]
    if (next) {
      const { map } = instance.current ?? {}
      if (map && !map.getBounds().contains(next.getLatLng())) map.panTo(next.getLatLng(), { animate: false })
      next.openPopup()
    }
  }

  if (!hasGeometry) {
    return <div className="op-map-empty"><MapPinOff size={22} aria-hidden="true" />
      <strong>{t('blocks.map.emptyTitle')}</strong>
      <span>{t('blocks.map.emptyDescription')}</span></div>
  }

  return <section className="op-vessel-map" aria-label={t('blocks.map.associatedShipment')}>
    <div className="op-map-frame">
      <div ref={host} className="op-map-host" style={{ height }} role="region" aria-label={t('blocks.map.region')} />
      <button className="op-map-reset" type="button" onClick={() => resetView.current()} title={t('blocks.map.fit')} aria-label={t('blocks.map.fit')}>
        <LocateFixed size={16} aria-hidden="true" />
      </button>
    </div>
    <div className="op-map-legend">
      {hasAis && <button type="button" onClick={() => revealMarker('ais')}><i className="op-legend-ais" /> {t('blocks.map.aisPosition')}</button>}
      {hasContainer && <button type="button" onClick={() => revealMarker('container')}><i className="op-legend-container" /> {t('blocks.map.containerPosition')}</button>}
      {!!geometry.paths.length && <span><i className="op-legend-route" /> {t('blocks.map.referenceRoute')}</span>}
      <a href="https://www.naturalearthdata.com/" target="_blank" rel="noreferrer">{t('blocks.map.attribution')}</a>
    </div>
  </section>
}

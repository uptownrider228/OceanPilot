import type { AisBlock, Position, RouteSegment } from './block-types'

export type MapMarker = { point: Position; kind: 'ais' | 'container'; block: AisBlock }
export type Coordinate = [number, number]

function isPosition(point: Position | null): point is Position {
  return !!point && Number.isFinite(point.latitude) && Number.isFinite(point.longitude)
    && Math.abs(point.latitude) <= 90 && Math.abs(point.longitude) <= 180
}

export function nearestWorld(longitude: number, anchor: number) {
  return longitude + 360 * Math.round((anchor - longitude) / 360)
}

function unwrapRoute(segment: RouteSegment, anchor: number) {
  const paths: Coordinate[][] = []
  let path: Coordinate[] = []
  let longitude = anchor
  for (const point of segment.path) {
    if (!isPosition(point) || point.source !== 'safecube_shipment_route') {
      if (path.length > 1) paths.push(path)
      path = []
      longitude = anchor
      continue
    }
    longitude = nearestWorld(point.longitude, longitude)
    path.push([point.latitude, longitude])
  }
  if (path.length > 1) paths.push(path)
  return paths
}

export function geometryOf(blocks: readonly AisBlock[]) {
  const markers: MapMarker[] = []
  for (const block of blocks) {
    if (isPosition(block.ais_position) && block.ais_position.source === 'safecube_ais') {
      markers.push({ point: block.ais_position, kind: 'ais', block })
    }
    if (isPosition(block.container_position) && block.container_position.source === 'carrier_shipment') {
      markers.push({ point: block.container_position, kind: 'container', block })
    }
  }
  const segments = blocks.flatMap((block) => block.route_segments)
  const firstRoute = segments.flatMap((segment) => segment.path).find((point) =>
    isPosition(point) && point.source === 'safecube_shipment_route')
  const anchor = (markers.find((marker) => marker.kind === 'ais')?.point ?? markers[0]?.point ?? firstRoute)?.longitude ?? 0
  return { markers, paths: segments.flatMap((route) => unwrapRoute(route, anchor)), anchor }
}

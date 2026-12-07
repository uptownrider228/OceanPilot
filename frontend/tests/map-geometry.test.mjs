import { test } from 'node:test'
import assert from 'node:assert/strict'
import { geometryOf } from '../src/map-geometry.ts'

function point(latitude, longitude, source = 'safecube_shipment_route') {
  return { latitude, longitude, source, updated_at: null }
}

function block({ ais = null, container = null, path = [] } = {}) {
  return { ais_position: ais, container_position: container, route_segments: [{ path }] }
}

test('the reference route crosses the date line continuously in either direction', () => {
  const east = geometryOf([block({ path: [point(10, 179), point(11, -179), point(12, -178)] })])
  const west = geometryOf([block({ path: [point(10, -179), point(11, 179), point(12, 178)] })])
  assert.deepEqual(east.paths, [[[10, 179], [11, 181], [12, 182]]])
  assert.deepEqual(west.paths, [[[10, -179], [11, -181], [12, -182]]])
})

test('invalid and null positions split the reference route rather than inventing a link', () => {
  const geometry = geometryOf([block({
    path: [point(1, 2), point(2, 3), null, point(100, 4),
      point(3, 4, 'safecube_ais'), point(4, 5), point(5, 6), point(6, 190), point(7, 8)],
  })])
  assert.deepEqual(geometry.paths, [[[1, 2], [2, 3]], [[4, 5], [5, 6]]])
})

test('co-located AIS and container observations retain their own sources', () => {
  const geometry = geometryOf([block({
    ais: point(0, 0, 'safecube_ais'),
    container: point(0, 0, 'carrier_shipment'),
  })])
  assert.deepEqual(geometry.markers.map(({ kind, point: { source } }) => [kind, source]),
    [['ais', 'safecube_ais'], ['container', 'carrier_shipment']])
})

test('missing or mismatched source does not promote a container or route point into AIS', () => {
  const geometry = geometryOf([block({ ais: point(30, 45, 'carrier_shipment'), path: [point(1, 2)] })])
  assert.deepEqual(geometry.markers, [])
  assert.deepEqual(geometry.paths, [])
})

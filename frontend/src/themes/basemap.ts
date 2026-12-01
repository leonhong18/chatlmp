// Basemap layers for the self-hosted Protomaps archive, themed. Ported from the North America Grid
// map's builder (basemap() and placeLabels(); BSD-3-Clause, same author); field names follow the Protomaps basemap v4
// schema.
/* eslint-disable @typescript-eslint/no-explicit-any */
import { mix, type ModeDef, type ThemeDef } from './themes'

const get = (k: string): any => ['get', k]
const z = (...pairs: any[]): any => ['interpolate', ['linear'], ['zoom'], ...pairs]
const L = (id: string, type: string, layer: string, def: Record<string, any>) =>
  Object.assign({ id, type, source: 'basemap', 'source-layer': layer }, def)

export function basemapLayers(t: ThemeDef, m: ModeDef, dark: boolean, geo: boolean): any[] {
  const b = m.base
  if (!geo) {
    // Schematic cases (IEEE): a plain ground with a faint grid drawn by CSS.
    return [{ id: 'background', type: 'background', paint: { 'background-color': b.land } }]
  }
  const park = mix(b.land, b.green, dark ? 0.12 : 0.16)
  const building = mix(b.land, b.place, dark ? 0.1 : 0.08)
  // The analysis layers carry the colour; keep roads and parks quieter than on the infrastructure map.
  const road = mix(b.land, b.road, 0.75)
  const roadMajor = mix(b.land, b.roadMajor, 0.8)
  return [
    { id: 'background', type: 'background', paint: { 'background-color': b.water } },
    L('osm_earth', 'fill', 'earth', { paint: { 'fill-color': b.land, 'fill-antialias': false } }),
    L('osm_landuse_park', 'fill', 'landuse', {
      minzoom: 7,
      filter: ['in', get('kind'), ['literal', ['park', 'national_park', 'nature_reserve', 'protected_area', 'forest', 'wood']]],
      paint: { 'fill-color': park, 'fill-opacity': z(7, 0, 9, 0.8) } }),
    L('osm_water', 'fill', 'water', { paint: { 'fill-color': b.water, 'fill-antialias': false } }),
    L('osm_buildings', 'fill', 'buildings', { minzoom: 14, paint: { 'fill-color': building, 'fill-opacity': z(14, 0, 15, 1) } }),
    L('osm_roads_major', 'line', 'roads', {
      minzoom: 6,
      filter: ['!', ['in', get('kind'), ['literal', ['path', 'other', 'minor_road']]]],
      layout: { 'line-cap': 'round', 'line-join': 'round' },
      paint: { 'line-color': ['match', get('kind'), 'highway', roadMajor, road],
        'line-width': z(6, ['match', get('kind'), 'highway', 0.5, 0.25], 10, ['match', get('kind'), 'highway', 1.4, 0.6], 14, ['match', get('kind'), 'highway', 4, 2]),
        'line-opacity': z(6, 0.4, 9, 0.9) } }),
    L('boundaries_region', 'line', 'boundaries', {
      filter: ['==', get('kind'), 'region'],
      layout: { 'line-join': 'round' },
      paint: { 'line-color': b.state, 'line-width': z(3, 0.6, 10, 1.4), 'line-dasharray': b.stateDash || [3, 2] } }),
    L('boundaries_country', 'line', 'boundaries', {
      filter: ['==', get('kind'), 'country'],
      layout: { 'line-join': 'round' },
      paint: { 'line-color': b.border, 'line-width': z(3, 0.9, 10, 2) } }),
  ]
}

export function placeLabelLayers(t: ThemeDef, m: ModeDef, geo: boolean): any[] {
  if (!geo) return []
  const b = m.base
  const upper = t.id === 'transit'
  const tx = (e: any) => (upper ? ['upcase', e] : e)
  const name = get('name')
  return [
    L('label_water_waterway', 'symbol', 'water', {
      minzoom: 10,
      filter: ['all', ['has', 'name'], ['in', get('kind'), ['literal', ['river', 'canal']]], ['==', ['geometry-type'], 'LineString']],
      layout: { 'symbol-placement': 'line', 'text-field': name, 'text-font': [t.font.reg], 'text-size': 10.5, 'text-letter-spacing': 0.05 },
      paint: { 'text-color': b.waterLabel, 'text-halo-color': b.water, 'text-halo-width': 1 } }),
    L('label_places_region', 'symbol', 'places', {
      minzoom: 3.5, maxzoom: 7.5, filter: ['==', get('kind'), 'region'],
      layout: { 'text-field': ['upcase', name], 'text-font': [t.font.reg], 'text-size': z(4, 9, 7, 12),
        'text-letter-spacing': 0.18, 'text-max-width': 7 },
      paint: { 'text-color': b.region || b.place, 'text-halo-color': b.placeHalo, 'text-halo-width': 1, 'text-opacity': 0.7 } }),
    L('label_places_locality', 'symbol', 'places', {
      minzoom: 5,
      filter: ['all', ['==', get('kind'), 'locality'], ['>=', ['to-number', get('population_rank')], 9]],
      layout: { 'text-field': tx(name), 'text-font': [t.font.reg],
        'text-size': ['interpolate', ['linear'], ['zoom'], 5, ['step', ['to-number', get('population_rank')], 9.5, 12, 11.5], 10, ['step', ['to-number', get('population_rank')], 11, 12, 15]],
        'text-letter-spacing': upper ? 0.08 : 0, 'symbol-sort-key': ['-', 20, ['to-number', get('population_rank')]],
        'text-padding': 8 },
      paint: { 'text-color': b.place, 'text-halo-color': b.placeHalo, 'text-halo-width': 1.4, 'text-opacity': 0.85 } }),
    L('label_places_locality_minor', 'symbol', 'places', {
      minzoom: 9.5,
      filter: ['all', ['in', get('kind'), ['literal', ['locality', 'neighbourhood']]], ['<', ['to-number', get('population_rank')], 9]],
      layout: { 'text-field': tx(name), 'text-font': [t.font.reg], 'text-size': 10.5,
        'text-letter-spacing': upper ? 0.06 : 0, 'text-padding': 4 },
      paint: { 'text-color': b.place, 'text-halo-color': b.placeHalo, 'text-halo-width': 1.2, 'text-opacity': 0.7 } }),
  ]
}

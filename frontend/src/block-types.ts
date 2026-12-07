import { blockMessages } from './locales/blocks'
import type { useI18n } from './i18n'

export type BlockTranslator = ReturnType<typeof useI18n>['t']

/** Whitelisted HTTP response blocks exported by backend_payloads.py. */
export interface Provenance {
  source: 'Uploaded spreadsheets' | 'Feishu Sheets' | 'XLSX upload' | 'CSV upload' | 'Sandbox demo dataset' | 'Safecube Sandbox'
  environment: 'ledger' | 'sandbox'
  simulated: boolean
  fetched_at: string | null
  data_updated_at: string | null
}

interface FactBlock {
  tool: string
  provenance: Provenance
  data_status: string
}

export interface TextBlock {
  type: 'text'
  text: string
}

export interface ProductRow {
  sku: string | null
  product_name: string | null
  quantity: number | null
  quantity_unit: string | null
  contract_number: string | null
  invoice_number: string | null
  contract_or_invoice_number: string | null
  loading_number: string | null
  store: string | null
  ledger_container_number: string | null
}

export interface ProductsBlock extends FactBlock {
  type: 'products'
  columns: Array<keyof ProductRow>
  rows: ProductRow[]
  matched_rows: number | null
  offset: number
  next_offset: number | null
  truncated: boolean
  source_references?: Array<SheetReference | null>
}

export interface SheetReference {
  file: string | null
  sheet: string | null
  row: number | null
}

type CellValue = string | number | null

export interface RecordsBlock extends FactBlock {
  type: 'records'
  grain?: 'source_row' | 'container'
  container_evidence?: Record<string, {
    conflicts: Record<string, Array<string | number>>
    ambiguous_voyages: string[]
    origins: Array<{ file: string | null; sheet: string | null; rows: string }>
  }>
  columns: string[]
  rows: Array<{ values: CellValue[]; source_reference: SheetReference | null }>
  matched_rows: number | null
  offset: number
  truncated: boolean
}

export interface ConflictsBlock extends FactBlock {
  type: 'conflicts'
  rows: Array<{
    status: 'conflict' | 'field_mismatch' | 'ambiguous' | 'filled'
    field: string
    contract_number: string | null
    loading_number: string | null
    ledger_value: CellValue
    tracker_value: CellValue
    ledger: SheetReference | null
    tracker: SheetReference | null
  }>
  total: number | null
  truncated: boolean
}

export interface Location {
  name: string | null
  unlocode: string | null
  country_code: string | null
  timezone: string | null
}

export interface Vessel {
  name: string | null
  imo: string | null
  mmsi: string | null
  voyage_number: string | null
  call_sign: string | null
  flag: string | null
}

export interface EtaValue {
  time: string
  source: string | null
  definition: string | null
}

interface ShipmentBlock extends FactBlock {
  requested_number: string | null
  sandbox_query_number: string | null
  container_number: string | null
}

export interface ContainerBlock extends ShipmentBlock {
  type: 'container'
  transport_status: string | null
  carrier: { name: string | null; scac: string | null } | null
  pol: Location | null
  pod: Location | null
  eta: EtaValue | null
  vessel: Vessel | null
  no_data_reason: string | null
}

export interface TimelineEvent {
  event_code: string | null
  description: string | null
  event_at: string | null
  time_kind: 'actual' | 'estimated' | 'unknown'
  voyage_number: string | null
  location: Location | null
  vessel: Vessel | null
}

export interface TimelineBlock extends ShipmentBlock {
  type: 'timeline'
  events: TimelineEvent[]
  event_count: number | null
  truncated: boolean
}

export interface Position {
  latitude: number
  longitude: number
  updated_at: string | null
  source: 'safecube_ais' | 'carrier_shipment' | 'safecube_shipment_route'
}

export interface RouteSegment {
  route_type: string | null
  path: Array<Position | null>
}

export interface AisBlock extends ShipmentBlock {
  type: 'ais'
  ais_status: string | null
  ais_data_status: string | null
  ais_position: Position | null
  container_position: Position | null
  vessel: Vessel | null
  vessel_role: string | null
  route_segments: RouteSegment[]
  route_kind: 'reference_shipment_route'
  route_truncated: boolean
}

export interface EtaObservation {
  query_number: string | null
  queried_at: string | null
  data_updated_at: string | null
  data_status: string | null
  pod_unlocode: string | null
  pinned_stage: number | null
  eta: EtaValue | null
  no_data_reason: string | null
}

export interface EtaComparison {
  status: 'earlier' | 'delayed' | 'unchanged' | 'not_comparable' | 'insufficient_history'
  reason: string | null
  delta_seconds: number | string | null
  delta_microseconds: number | null
}

export interface EtaHistoryBlock extends ShipmentBlock {
  type: 'eta_history'
  query_mode: 'local_history' | 'live_comparison'
  observation_count: number | null
  latest: EtaObservation | null
  previous: EtaObservation | null
  history: EtaObservation[]
  comparison: EtaComparison | null
  truncated: boolean
}

export interface LedgerSummaryBlock extends FactBlock {
  type: 'ledger_summary'
  stores: string[] | null
  store_count: number | null
  contract_count: number | null
  unique_container_count: number | null
  unique_sku_count: number | null
  ledger_row_count: number | null
  stores_truncated: boolean | null
}

export type ResponseBlock = TextBlock | ProductsBlock | ContainerBlock | TimelineBlock | AisBlock | EtaHistoryBlock | LedgerSummaryBlock | RecordsBlock | ConflictsBlock

const utc = new Map<string, Intl.DateTimeFormat>()

/** The provider sometimes sends a local time with no offset; never guess its timezone. */
export function formatStamp(value: string | null | undefined, locale = 'en-US') {
  if (!value) return '—'
  if (!/T.*(?:Z|[+-]\d\d:\d\d)$/i.test(value)) return value.replace('T', ' ')
  const timestamp = new Date(value)
  if (Number.isNaN(timestamp.valueOf())) return value
  let formatter = utc.get(locale)
  if (!formatter) {
    formatter = new Intl.DateTimeFormat(locale, {
      month: 'short', day: 'numeric', year: 'numeric', hour: '2-digit', minute: '2-digit',
      hourCycle: 'h23', timeZone: 'UTC', timeZoneName: 'short',
    })
    utc.set(locale, formatter)
  }
  return formatter.format(timestamp)
}

export function shipmentLabel(block: Pick<ShipmentBlock, 'requested_number' | 'container_number' | 'sandbox_query_number'>, t: BlockTranslator) {
  return block.requested_number || block.container_number || block.sandbox_query_number || t('blocks.associatedShipment')
}

export function labelValue(value: string | null | undefined, t?: BlockTranslator) {
  if (!value) return '—'
  const key = `blocks.value.${value.toLowerCase()}` as const
  // Only translate known status values; preserve unknown provider-defined values.
  if (t && Object.hasOwn(blockMessages, key)) return t(key as keyof typeof blockMessages)
  return value
}

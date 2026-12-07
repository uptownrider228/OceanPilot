import { lazy, Suspense, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import {
  Box, CalendarClock, ChevronDown, ChevronRight, ChevronUp, Clock3,
  Database, ListTree, MapPinned, Table2,
} from 'lucide-react'
import type {
  AisBlock, BlockTranslator, ConflictsBlock, ContainerBlock, EtaComparison, EtaHistoryBlock, EtaObservation,
  LedgerSummaryBlock, Location, ProductRow, ProductsBlock, Provenance, RecordsBlock, ResponseBlock, SheetReference, TimelineBlock,
} from './block-types'
import { formatStamp, labelValue, shipmentLabel } from './block-types'
import { isMessageKey, useI18n } from './i18n'
import './blocks.css'

const VesselMap = lazy(() => import('./VesselMap').then(({ VesselMap }) => ({ default: VesselMap })))

function InlineText({ value }: { value: string }) {
  return <>{value.split(/(\*\*[^*\n]+\*\*|`[^`\n]+`)/g).map((part, index) => {
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) return <strong key={index}>{part.slice(2, -2)}</strong>
    if (part.startsWith('`') && part.endsWith('`') && part.length > 2) return <code key={index}>{part.slice(1, -1)}</code>
    return part
  })}</>
}

/** Plain, safely formatted model text. Tool values are never interpreted as HTML. */
export function ResponseText({ text }: { text: string }) {
  if (!text.trim()) return null
  const lines = text.split(/\r?\n/)
  const children: ReactNode[] = []
  const cells = (line: string) => line.trim().replace(/^\||\|$/g, '').split('|').map(cell => cell.trim())
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    const headers = cells(line)
    const divider = cells(lines[i + 1] ?? '')
    if (headers.length > 1 && divider.length === headers.length && divider.every(cell => /^:?-{3,}:?$/.test(cell))) {
      const key = i
      const rows: string[][] = []
      i++
      while (i + 1 < lines.length && cells(lines[i + 1]).length === headers.length) rows.push(cells(lines[++i]))
      children.push(<div key={key} className="op-table-scroll"><table className="op-data-table">
        <thead><tr>{headers.map((header, col) => <th scope="col" key={col}><InlineText value={header} /></th>)}</tr></thead>
        <tbody>{rows.map((row, n) => <tr key={n}>{row.map((cell, col) => <td key={col}><InlineText value={cell} /></td>)}</tr>)}</tbody>
      </table></div>)
      continue
    }
    const bullet = /^(\s*)[-*]\s+(.*)$/.exec(line)
    const heading = /^#{1,4}\s+(.*)$/.exec(line)
    if (bullet) children.push(<div key={i} className={`op-response-bullet${bullet[1] ? ' op-response-bullet--nested' : ''}`}><InlineText value={bullet[2]} /></div>)
    else if (heading) children.push(<div className="op-response-heading" key={i}><InlineText value={heading[1]} /></div>)
    else children.push(line.trim() ? <div key={i}><InlineText value={line} /></div> : <div key={i} className="op-response-space" aria-hidden="true" />)
  }
  return <div className="op-response-text">{children}</div>
}

const sourceKeys = {
  'Uploaded spreadsheets': 'blocks.source.uploads',
  'Feishu Sheets': 'blocks.source.feishu',
  'XLSX upload': 'blocks.source.xlsx',
  'CSV upload': 'blocks.source.csv',
  'Sandbox demo dataset': 'blocks.source.demo',
  'Safecube Sandbox': 'blocks.source.safecube',
} as const

function Card({
  title, icon, provenance, children, subtitle, badge,
}: {
  title: string; icon: ReactNode; provenance: Provenance; children: ReactNode; subtitle?: string; badge?: ReactNode
}) {
  const { locale, t } = useI18n()
  const updated = provenance.data_updated_at
  return <section className="op-fact-card" aria-label={title}>
    <div className="op-fact-heading">
      <span className="op-fact-icon" aria-hidden="true">{icon}</span>
      <div><h3>{title}</h3>{subtitle && <p>{subtitle}</p>}</div>
      {badge}
    </div>
    {children}
    <div className="op-fact-footer">
      <span className={`op-source-tag${provenance.simulated ? ' op-source-tag--sandbox' : ''}`}>{t(sourceKeys[provenance.source])}</span>
      {provenance.simulated && <span>{t('blocks.simulated')}</span>}
      {updated && <span><Clock3 size={12} aria-hidden="true" /> {t('blocks.dataUpdated', { time: formatStamp(updated, locale) })}</span>}
      {!updated && provenance.fetched_at && <span><Clock3 size={12} aria-hidden="true" /> {t('blocks.retrieved', { time: formatStamp(provenance.fetched_at, locale) })}</span>}
    </div>
  </section>
}

const fields = {
  sku: 'blocks.field.sku', product_name: 'blocks.field.product', quantity: 'blocks.field.quantity', quantity_unit: 'blocks.field.unit',
  contract_number: 'blocks.field.contract', invoice_number: 'source.field.invoice_number',
  contract_or_invoice_number: 'source.field.contract_or_invoice_number', loading_number: 'source.field.loading_number', store: 'blocks.field.store', ledger_container_number: 'blocks.field.container',
} as const satisfies Record<keyof ProductRow, string>

function Products({ block, onPage }: { block: ProductsBlock; onPage?: (block: ProductsBlock) => void }) {
  const { t } = useI18n()
  const columns = (block.columns?.length ? block.columns : (Object.keys(fields) as Array<keyof ProductRow>))
    .filter((key) => Object.hasOwn(fields, key))
  const rows = block.rows
  return <Card title={t('blocks.products')} icon={<Table2 size={17} />} provenance={block.provenance}>
    {rows.length === 0 ? <p className="op-fact-notice">{t('blocks.products.empty')}</p> :
      <div className="op-table-scroll" tabIndex={0} aria-label={t('blocks.products.scrollLabel')}>
        <table className="op-data-table" aria-label={t('blocks.products')}>
          <thead><tr>{columns.map((key) => <th key={key} scope="col" className={`op-col-${key}`}>{t(fields[key])}</th>)}</tr></thead>
          <tbody>{rows.map((row, index) => <tr key={`${row.sku ?? 'row'}-${block.offset + index}`}>
            {columns.map((key) => <td key={key} className={`op-col-${key}`}>{row[key] ?? '—'}</td>)}
          </tr>)}</tbody>
        </table>
      </div>}
    {!!rows.length && <div className="op-table-page">
      <span>{block.matched_rows == null
        ? t('blocks.products.rows', { from: block.offset + 1, to: block.offset + rows.length })
        : t('blocks.products.rowsTotal', { from: block.offset + 1, to: block.offset + rows.length, total: block.matched_rows })}</span>
      {block.next_offset != null && onPage && <button type="button" className="op-fact-button" onClick={() => onPage(block)}>{t('blocks.products.next')} <ChevronRight size={14} aria-hidden="true" /></button>}
      {block.truncated && !onPage && <span>{t('blocks.products.more')}</span>}
    </div>}
    <SheetReferences references={block.source_references ?? []} offset={block.offset} />
  </Card>
}

function sourceLabel(reference: SheetReference, t: BlockTranslator) {
  return [reference.file, reference.sheet, reference.row != null && t('source.validation.row', { row: reference.row })].filter(Boolean).join(' · ')
}

function SheetReferences({ references, offset }: { references: Array<SheetReference | null>; offset: number }) {
  const { t } = useI18n()
  if (!references.some(Boolean)) return null
  return <details className="op-fact-body">
    <summary>{t('blocks.evidence.sources')}</summary>
    <ol start={offset + 1}>{references.map((reference, index) => <li key={index}>{reference ? sourceLabel(reference, t) : '—'}</li>)}</ol>
  </details>
}

function recordFieldLabel(field: string, t: BlockTranslator) {
  const aliases: Readonly<Record<string, string>> = {
    store_name: 'store', unit: 'quantity_unit', vessel_name: 'vessel', eta_original: 'ledger_original_eta',
    eta_latest: 'ledger_latest_eta', port_of_loading: 'pol_editor', port_of_discharge: 'pod_editor',
  }
  const sourceKey = `source.field.${aliases[field] ?? field}`
  const blockKey = `blocks.evidence.field.${field}`
  return isMessageKey(sourceKey) ? t(sourceKey) : isMessageKey(blockKey) ? t(blockKey) : field
}

function Records({ block }: { block: RecordsBlock }) {
  const { t } = useI18n()
  const boxes = block.grain === 'container'
  const title = t(boxes ? 'blocks.evidence.boxes' : 'blocks.evidence.records')
  const evidence = block.container_evidence ?? {}
  return <Card title={title} icon={<Table2 size={17} />} provenance={block.provenance}>
    <div className="op-table-scroll" tabIndex={0} aria-label={title}>
      <table className="op-data-table" aria-label={title}>
        <thead><tr>{block.columns.map((field) => <th key={field} scope="col">{recordFieldLabel(field, t)}</th>)}</tr></thead>
        <tbody>{block.rows.map((row, index) => {
          const box = String(row.values[0])
          const details = evidence[box]
          return <tr key={boxes ? box : index}>{row.values.map((value, column) => {
            const claims = details?.conflicts[block.columns[column]]
            return <td key={column}>{claims?.length
              ? t('source.validation.conflict') + ': ' + claims.join(' / ')
              : value ?? '—'}
              {column === 0 && !!details?.ambiguous_voyages.length &&
                <small> · {t('blocks.evidence.multiVoyage')}: {details.ambiguous_voyages.join(' / ')}</small>}
            </td>
          })}</tr>
        })}</tbody>
      </table>
    </div>
    <div className="op-table-page">
      <span>{block.matched_rows == null
        ? t('blocks.products.rows', { from: block.offset + 1, to: block.offset + block.rows.length })
        : t('blocks.products.rowsTotal', { from: block.offset + 1, to: block.offset + block.rows.length, total: block.matched_rows })}</span>
      {block.truncated && <span>{t('blocks.products.more')}</span>}
    </div>
    {boxes ? <details className="op-fact-body"><summary>{t('blocks.evidence.sources')}</summary>
      {Object.entries(evidence).map(([box, details]) => <div key={box}><strong>{box}</strong>
        <ul>{details.origins.map((origin, i) => <li key={i}>{[origin.file, origin.sheet,
          t('source.validation.row', {row: origin.rows})].filter(Boolean).join(' · ')}</li>)}</ul></div>)}
    </details> : <SheetReferences references={block.rows.map(row => row.source_reference)} offset={block.offset} />}
  </Card>
}

function Conflicts({ block }: { block: ConflictsBlock }) {
  const { t } = useI18n()
  const title = t('source.validation.details')
  return <Card title={title} icon={<ListTree size={17} />} provenance={block.provenance}>
    <div className="op-table-scroll" tabIndex={0} aria-label={title}>
      <table className="op-data-table" aria-label={title}>
        <thead><tr>
          <th scope="col">{t('source.validation.result')}</th>
          <th scope="col">{t('source.validation.identifier')}</th>
          <th scope="col">{t('blocks.evidence.ledgerValue')}</th>
          <th scope="col">{t('blocks.evidence.trackerValue')}</th>
        </tr></thead>
        <tbody>{block.rows.map((row, index) => <tr key={index}>
          <td>{t(`source.validation.${row.status}`)}</td>
          <td>{[recordFieldLabel(row.field, t), row.contract_number, row.loading_number].filter(Boolean).join(' · ')}</td>
          <td>{row.ledger_value ?? '—'}</td>
          <td>{row.tracker_value ?? '—'}</td>
        </tr>)}</tbody>
      </table>
    </div>
    {block.truncated && <div className="op-table-page"><span>{t('source.validation.truncated')}</span></div>}
    {block.rows.some(row => row.ledger || row.tracker) && <details className="op-fact-body">
      <summary>{t('blocks.evidence.sources')}</summary>
      <ol>{block.rows.map((row, index) => <li key={index}>{
        [row.ledger && sourceLabel(row.ledger, t), row.tracker && sourceLabel(row.tracker, t)]
          .filter(Boolean).join(' / ') || '—'
      }</li>)}</ol>
    </details>}
  </Card>
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return <div className="op-fact-field"><dt>{label}</dt><dd>{children == null || children === '' ? '—' : children}</dd></div>
}

function port(location: Location | null) {
  if (!location) return '—'
  if (location.name && location.unlocode) return `${location.name} · ${location.unlocode}`
  return location.name || location.unlocode || '—'
}

function Container({ block }: { block: ContainerBlock }) {
  const { locale, t } = useI18n()
  const hasTransport = block.provenance.environment === 'sandbox'
  const label = shipmentLabel(block, t)
  return <Card title={label} icon={<Box size={18} />} subtitle={t('blocks.field.container')} provenance={block.provenance}
    badge={block.transport_status ? <span className="op-fact-badge">{labelValue(block.transport_status, t)}</span> : undefined}>
    {!hasTransport && <p className="op-fact-notice">{t('blocks.container.fromLedger')}</p>}
    {hasTransport && <div className="op-fact-body">
      {block.data_status !== 'ok' && <p className="op-fact-notice">{t('blocks.container.noTracking')}</p>}
      <dl className="op-fact-grid">
        <Field label={t('blocks.container.carrier')}>{[block.carrier?.name, block.carrier?.scac].filter(Boolean).join(' · ')}</Field>
        <Field label={t('blocks.container.vesselVoyage')}>{[block.vessel?.name, block.vessel?.voyage_number].filter(Boolean).join(' · ')}</Field>
        <Field label={t('blocks.container.pol')}>{port(block.pol)}</Field>
        <Field label={t('blocks.container.pod')}>{port(block.pod)}</Field>
        <Field label={t('blocks.container.destinationEta')}>{formatStamp(block.eta?.time, locale)}</Field>
        {block.sandbox_query_number && block.sandbox_query_number !== label && <Field label={t('blocks.container.sandboxNumber')}>{block.sandbox_query_number}</Field>}
      </dl>
    </div>}
  </Card>
}

const TIMELINE_PREVIEW = 5

function Timeline({ block }: { block: TimelineBlock }) {
  const { locale, t } = useI18n()
  const [expanded, setExpanded] = useState(false)
  const events = expanded ? block.events : block.events.slice(0, TIMELINE_PREVIEW)
  const extra = block.events.length - TIMELINE_PREVIEW
  const actual = block.events.filter((event) => event.time_kind === 'actual').length
  const estimated = block.events.filter((event) => event.time_kind === 'estimated').length
  const counts = [actual > 0 && t('blocks.timeline.countActual', { count: actual }),
    estimated > 0 && t('blocks.timeline.countEstimated', { count: estimated })].filter(Boolean).join(' · ')
  return <Card title={t('blocks.timeline.title')} subtitle={[shipmentLabel(block, t), counts].filter(Boolean).join(' · ')} icon={<ListTree size={18} />} provenance={block.provenance}>
    {events.length ? <ol className="op-timeline" aria-label={t('blocks.timeline.eventList')}>
      {events.map((event, index) => <li key={index} className={`op-timeline-${event.time_kind}`}>
        <div className="op-timeline-dot" aria-hidden="true" />
        <div className="op-timeline-event">
          <div><strong>{event.description || event.event_code || t('blocks.timeline.event')}</strong><span className={`op-time-kind op-time-kind--${event.time_kind}`}>{event.time_kind === 'unknown' ? t('blocks.timeline.unknownTime') : labelValue(event.time_kind, t)}</span></div>
          <div className="op-timeline-detail"><span>{port(event.location)}</span>{event.vessel?.name && <span>{event.vessel.name}</span>}{event.voyage_number && <span>{t('blocks.timeline.voyage', { number: event.voyage_number })}</span>}</div>
        </div>
        <span className="op-timeline-date">{formatStamp(event.event_at, locale)}</span>
      </li>)}
    </ol> : <p className="op-fact-notice">{t('blocks.timeline.empty')}</p>}
    {(extra > 0 || block.truncated) && <div className="op-table-page">
      <span>{[t('blocks.timeline.displayed', { count: events.length }),
        block.event_count != null && t('blocks.timeline.reported', { count: block.event_count }),
        block.truncated && t('blocks.timeline.limited')].filter(Boolean).join(' · ')}</span>
      {extra > 0 && <button type="button" className="op-fact-button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        {expanded ? t('blocks.timeline.fewer') : t('blocks.timeline.more', { count: extra })}
        {expanded ? <ChevronUp size={14} aria-hidden="true" /> : <ChevronDown size={14} aria-hidden="true" />}
      </button>}
    </div>}
  </Card>
}

function AssociatedVessel({ block }: { block: AisBlock }) {
  const { locale, t } = useI18n()
  const mapBlocks = useMemo(() => [block], [block])
  const label = shipmentLabel(block, t)
  const vessel = block.vessel
  const subtitle = vessel?.name ? `${vessel.name} · ${label}` : label
  return <Card title={t('blocks.vessel.title')} subtitle={subtitle} icon={<MapPinned size={18} />} provenance={block.provenance}
    badge={<span className={`op-fact-badge${block.ais_position ? ' op-fact-badge--active' : ''}`}>{block.ais_position ? t('blocks.vessel.aisAvailable') : t('blocks.vessel.noAis')}</span>}>
    <Suspense fallback={<p className="op-fact-notice" role="status">{t('blocks.vessel.mapLoading')}</p>}><VesselMap blocks={mapBlocks} /></Suspense>
    <div className="op-fact-body op-vessel-facts">
      <dl className="op-fact-grid">
        <Field label={t('blocks.vessel.associated')}>{vessel?.name}</Field>
        <Field label={t('blocks.vessel.ids')}>{[vessel?.imo, vessel?.mmsi].filter(Boolean).join(' / ')}</Field>
        <Field label={t('blocks.vessel.aisUpdated')}>{formatStamp(block.ais_position?.updated_at, locale)}</Field>
        {block.container_position && <Field label={t('blocks.vessel.containerUpdated')}>{formatStamp(block.container_position.updated_at, locale)}</Field>}
      </dl>
      {block.route_segments.length > 0 && <p className="op-vessel-note">{t(block.route_truncated ? 'blocks.vessel.routeLimited' : 'blocks.vessel.notLive')}</p>}
      {!block.ais_position && <p className="op-vessel-note">{t('blocks.vessel.independent')}</p>}
    </div>
  </Card>
}

function etaShift(comparison: EtaComparison | null, t: BlockTranslator) {
  if (!comparison) return t('blocks.eta.notCompared')
  if (comparison.status === 'unchanged') return t('blocks.eta.unchanged')
  if (comparison.status === 'not_comparable') return t('blocks.eta.notComparable')
  if (comparison.status === 'insufficient_history') return t('blocks.eta.insufficient')
  const seconds = comparison.delta_seconds == null ? NaN : Math.abs(Number(comparison.delta_seconds))
  const weeks = Math.floor(seconds / (7 * 86400))
  const days = Math.floor(seconds / 86400) % 7
  const hours = Math.floor(seconds / 3600) % 24
  const minutes = Math.floor(seconds / 60) % 60
  const remaining = seconds % 60
  const pieces = [
    weeks && t('blocks.duration.weeks', { count: weeks }), days && t('blocks.duration.days', { count: days }),
    hours && t('blocks.duration.hours', { count: hours }), minutes && t('blocks.duration.minutes', { count: minutes }),
    remaining && t('blocks.duration.seconds', { count: Number(remaining.toFixed(6)) }),
  ].filter(Boolean)
  const earlier = comparison.status === 'earlier'
  if (!Number.isFinite(seconds) || !pieces.length) return t(earlier ? 'blocks.eta.earlier' : 'blocks.eta.delayed')
  return t(earlier ? 'blocks.eta.shiftEarlier' : 'blocks.eta.shiftDelayed', { duration: pieces.join(' ') })
}

function EtaObservationRow({ observation }: { observation: EtaObservation }) {
  const { locale, t } = useI18n()
  return <tr><td>{formatStamp(observation.queried_at, locale)}</td><td>{formatStamp(observation.eta?.time, locale)}</td>
    <td>{observation.pod_unlocode || '—'}</td><td>{formatStamp(observation.data_updated_at, locale)}</td><td>{labelValue(observation.data_status, t)}</td></tr>
}

function EtaHistory({ block }: { block: EtaHistoryBlock }) {
  const { locale, t } = useI18n()
  return <Card title={t('blocks.eta.title')} subtitle={shipmentLabel(block, t)} icon={<CalendarClock size={18} />} provenance={block.provenance}
    badge={block.comparison ? <span className={`op-fact-badge${block.comparison.status === 'delayed' ? ' op-fact-badge--warning' : ''}`}>{etaShift(block.comparison, t)}</span> : undefined}>
    <div className="op-fact-body">
      <dl className="op-fact-grid">
        <Field label={t('blocks.eta.previous')}>{formatStamp(block.previous?.eta?.time, locale)}</Field>
        <Field label={t('blocks.eta.latest')}>{formatStamp(block.latest?.eta?.time, locale)}</Field>
        <Field label={t('blocks.eta.lastQuery')}>{formatStamp(block.latest?.queried_at, locale)}</Field>
        <Field label={t('blocks.eta.observations')}>{block.observation_count}</Field>
      </dl>
      {block.data_status === 'current_fetch_failed' ? <p className="op-vessel-note">{t('blocks.eta.fetchFailed')}</p> :
        block.data_status !== 'ok' && <p className="op-vessel-note">{t('blocks.eta.latestStatus', { status: labelValue(block.data_status, t) })}</p>}
      {block.comparison?.reason && <p className="op-vessel-note">{t('blocks.eta.compareNote', { reason: labelValue(block.comparison.reason, t) })}</p>}
    </div>
    {block.history.length ? <div className="op-table-scroll" tabIndex={0} aria-label={t('blocks.eta.scrollLabel')}>
      <table className="op-data-table" aria-label={t('blocks.eta.table')}>
        <thead><tr><th scope="col">{t('blocks.eta.queriedAt')}</th><th scope="col">{t('blocks.eta.recorded')}</th><th scope="col">{t('blocks.eta.dischargePort')}</th><th scope="col">{t('blocks.eta.sourceUpdated')}</th><th scope="col">{t('blocks.eta.status')}</th></tr></thead>
        <tbody>{block.history.map((observation, index) => <EtaObservationRow key={`${observation.queried_at}-${index}`} observation={observation} />)}</tbody>
      </table>
    </div> : <p className="op-fact-notice">{t('blocks.eta.empty')}</p>}
    {block.truncated && <div className="op-table-page"><span>{t('blocks.eta.displayed', { count: block.history.length })}</span></div>}
  </Card>
}

function LedgerSummary({ block }: { block: LedgerSummaryBlock }) {
  const { t } = useI18n()
  return <Card title={t('blocks.summary.title')} icon={<Database size={18} />} provenance={block.provenance}>
    <div className="op-fact-body">
      <dl className="op-fact-grid">
        {block.store_count != null && <Field label={t('blocks.summary.stores')}>{block.store_count}</Field>}
        {block.contract_count != null && <Field label={t('blocks.summary.contracts')}>{block.contract_count}</Field>}
        {block.unique_container_count != null && <Field label={t('blocks.summary.containers')}>{block.unique_container_count}</Field>}
        {block.unique_sku_count != null && <Field label={t('blocks.summary.skus')}>{block.unique_sku_count}</Field>}
        {block.ledger_row_count != null && <Field label={t('blocks.summary.rows')}>{block.ledger_row_count}</Field>}
      </dl>
      {!!block.stores?.length && <p className="op-vessel-note">{block.stores.join(' · ')}{block.stores_truncated ? ' · …' : ''}</p>}
      {block.data_status !== 'ok' && <p className="op-vessel-note">{t('blocks.summary.status', { status: labelValue(block.data_status, t) })}</p>}
    </div>
  </Card>
}

/** Plots only structured tool blocks; the map is prioritized over lengthy lists. */
export function Blocks({
  blocks, onPageProducts, showText = true,
}: {
  blocks: readonly ResponseBlock[]
  onPageProducts?: (block: ProductsBlock) => void
  showText?: boolean
}) {
  const hasMap = blocks.some((block) => block.type === 'ais')
  const order: Record<ResponseBlock['type'], number> = {
    text: 0, ais: 1, container: hasMap ? 2 : 3, products: hasMap ? 3 : 2, timeline: 4, eta_history: 5, ledger_summary: 6,
    records: 6, conflicts: 6,
  }
  const ordered = blocks.map((block, index) => ({ block, index })).sort((a, b) => order[a.block.type] - order[b.block.type])
  const {t,locale}=useI18n()
  const sources = new Map<string, Provenance>()
  for (const block of blocks) {
    if (block.type === 'text') continue
    const p = block.provenance
    sources.set(JSON.stringify([p.source,p.simulated,p.data_updated_at,p.fetched_at]),p)
  }
  return <div className="op-blocks">
    {sources.size > 0 && <details className="answer-sources">
      <summary><Database size={15}/>{t('blocks.map.source')}<ChevronDown size={14}/></summary>
      <ul>{Array.from(sources, ([id,p])=><li key={id}><strong>{t(sourceKeys[p.source])}</strong>
        {p.simulated && <span>{t('blocks.simulated')}</span>}
        {p.data_updated_at ? <time>{t('blocks.dataUpdated',{time:formatStamp(p.data_updated_at,locale)})}</time>
          : p.fetched_at && <time>{t('blocks.retrieved',{time:formatStamp(p.fetched_at,locale)})}</time>}
      </li>)}</ul>
    </details>}
    {ordered.map(({ block, index }) => {
      const key = `${block.type}-${index}`
      switch (block.type) {
        case 'text': return showText ? <ResponseText key={key} text={block.text} /> : null
        case 'products': return <Products key={key} block={block} onPage={onPageProducts} />
        case 'container': return <Container key={key} block={block} />
        case 'timeline': return <Timeline key={key} block={block} />
        case 'ais': return <AssociatedVessel key={key} block={block} />
        case 'eta_history': return <EtaHistory key={key} block={block} />
        case 'ledger_summary': return <LedgerSummary key={key} block={block} />
        case 'records': return <Records key={key} block={block} />
        case 'conflicts': return <Conflicts key={key} block={block} />
        default: return null
      }
    })}
  </div>
}


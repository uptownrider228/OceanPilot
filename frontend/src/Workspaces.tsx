import { useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import {
  Anchor, ArrowRight, Box, ChevronRight, Clock3, FlaskConical,
  Layers3, ListFilter, MapPin, Plus, RefreshCw, Search, Ship, TimerReset, TriangleAlert, X,
} from 'lucide-react'
import { errorMessage, request } from './api'
import { useI18n } from './i18n'
import type { Translator } from './i18n'
import { Blocks } from './Blocks'
import { DataSources07B } from './DataSources07B';
import type { WriteProposal } from './WriteConfirmation07B';
import { labelValue } from './block-types'
import type { AisBlock, ContainerBlock, EtaHistoryBlock, ResponseBlock } from './block-types'
import './workspaces.css'

export type WorkspacePage = 'shipments' | 'vessels' | 'monitoring' | 'sources'
type Scope = 'personal' | 'sandbox'
type ConnectionState = 'connected' | 'configured' | 'not_connected' | 'not_available' | 'error'
type Check = { status: ConnectionState; checked_at?: string | null }
type Shipment = {
  container_number: string; store: string | null; stores?: string[]; carrier: string | null; vessel: string | null
  voyage_number: string | null; pol: string | null; pod: string | null; transport_status: string | null
  eta: string | null; data_updated_at: string | null; sandbox_query_number: string | null
  transport_data_environment?: 'sandbox' | 'unverified'; multiple_movements?:boolean; has_conflict?:boolean
}
type ShipmentList = Check & { shipments: Shipment[] }
type TrackingResponse = { blocks: ResponseBlock[]; status: 'ok' | 'no_data'; safecube_requests: number }
type MonitoringTarget = { container_number: string; sandbox_query_number: string | null; history: EtaHistoryBlock | null }
type MonitoringResponse = Check & { monitor_running: boolean; targets: MonitoringTarget[] }

const api = '/api/workspace'
const example = 'ZZZZ0000000'
const dash = '—'
const statusKeys = {
  connected: 'workspace.connected', configured: 'workspace.notVerified', not_connected: 'workspace.notConnected',
  not_available: 'workspace.notOpen', error: 'workspace.checkFailed',
} as const satisfies Record<ConnectionState, string>

const comparisonKeys = {
  earlier: 'workspace.monitoring.earlier', delayed: 'workspace.monitoring.delayed',
  unchanged: 'workspace.monitoring.unchanged', not_comparable: 'workspace.monitoring.notComparable',
  insufficient_history: 'workspace.monitoring.insufficientHistory',
} as const

const shipmentHeaders = ['workspace.container', 'workspace.store', 'workspace.carrier', 'workspace.vesselVoyage',
  'workspace.loadingPort', 'workspace.dischargePort', 'workspace.transportStatus', 'workspace.eta', 'workspace.updated'] as const
const monitorHeaders = ['workspace.container', 'workspace.monitoring.previousEta', 'workspace.monitoring.latestEta',
  'workspace.monitoring.change', 'workspace.monitoring.lastQuery', 'workspace.monitoring.dataStatus'] as const

function notedDate(value?: string | null) {
  if (!value) return dash
  return value.replace('T', ' ').replace(/:00(?:\.000)?(?=Z|[+-]\d\d:\d\d$)/, '').replace(/Z$/, ' UTC')
}

function useGet<T>(path: string) {
  const { t } = useI18n()
  const [nonce, setNonce] = useState(0)
  const [state, setState] = useState<{ path: string; nonce: number; data?: T; error?: unknown }>()
  useEffect(() => {
    const controller = new AbortController()
    request<T>(path, { signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) setState({ path, nonce, data }) })
      .catch(error => { if (!controller.signal.aborted) setState({ path, nonce, error }) })
    return () => controller.abort()
  }, [path, nonce])
  const same = state?.path === path
  const current = same && state.nonce === nonce
  return {
    data: same ? state.data : undefined,
    error: current && state?.error ? errorMessage(state.error, t) : undefined,
    busy: !current,
    reload: () => setNonce(value => value + 1),
  }
}

function usePost<T, Body>(path: string, method: 'POST'|'PUT' = 'POST') {
  const { t } = useI18n()
  const active = useRef<AbortController | null>(null)
  const [state, setState] = useState<{ pending: boolean; error?: unknown }>({ pending: false })
  useEffect(() => () => { active.current?.abort() }, [])
  async function submit(body: Body): Promise<T | undefined> {
    if (active.current) return
    const controller = new AbortController()
    active.current = controller
    setState({ pending: true })
    try {
      const result = await request<T>(path, { method, body: JSON.stringify(body), signal: controller.signal })
      if (controller.signal.aborted) return
      setState({ pending: false })
      return result
    } catch (error) {
      if (!controller.signal.aborted) setState({ pending: false, error })
    } finally {
      active.current = null
    }
  }
  return { pending: state.pending, error: state.error ? errorMessage(state.error, t) : undefined, submit, clearError: () => setState(state => ({ ...state, error: undefined })) }
}

function WorkspaceHeading({ title, children, actions }: {title: string; children: ReactNode; actions?: ReactNode}) {
  return <header className="op-work-heading">
    <div className="op-work-heading-copy">
      <h1>{title}</h1>
      <p>{children}</p>
    </div>
    {actions && <div className="op-work-heading-actions">{actions}</div>}
  </header>
}

function Tag({ children, tone = 'neutral' }: {children: ReactNode; tone?: 'neutral' | 'green' | 'amber' | 'red'}) {
  return <span className={`op-work-tag is-${tone}`}><span aria-hidden="true" />{children}</span>
}

function Connection({ status }: {status: ConnectionState}) {
  const { t } = useI18n()
  return <Tag tone={status === 'connected' ? 'green' : status === 'error' ? 'red' : status === 'configured' ? 'amber' : 'neutral'}>
    {t(statusKeys[status])}
  </Tag>
}

function Notice({ children, error = false }: {children: ReactNode; error?: boolean}) {
  return <div className={`op-work-notice${error ? ' is-error' : ''}`} role={error ? 'alert' : undefined}>
    {error ? <TriangleAlert size={17} /> : <FlaskConical size={17} />}
    <span>{children}</span>
  </div>
}

function Empty({ icon, title, children, action }: {icon: ReactNode; title: string; children: ReactNode; action?: ReactNode}) {
  return <div className="op-work-empty">
    <span className="op-work-empty-icon">{icon}</span>
    <h2>{title}</h2><p>{children}</p>{action}
  </div>
}

function RefreshButton({ busy, onClick, label }: {busy: boolean; onClick: () => void; label?: string}) {
  const { t } = useI18n()
  return <button type="button" className="op-work-button" onClick={onClick} disabled={busy}>
    <RefreshCw size={16} className={busy ? 'op-work-spinning' : ''} /> {busy ? t('workspace.refreshing') : label ?? t('workspace.refresh')}
  </button>
}

function PersonalTracker({ onNavigate }: {onNavigate?: (page: WorkspacePage) => void}) {
  const { t, locale } = useI18n()
  const { data, busy, error, reload } = useGet<ShipmentList>(`${api}/shipments`)
  const lookup = usePost<TrackingResponse, {scope: Scope; container_number: string}>(`${api}/tracking`)
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState('')
  const [selection, setSelection] = useState('')
  const [recent, setRecent] = useState<Record<string, TrackingResponse>>({})
  const inventory = data?.shipments ?? []
  // Give standard transport statuses a Chinese display label without modifying
  // the stored value or the filter comparison; unfamiliar values stay untouched.
  const showTransportStatus = (status: string) => locale === 'zh-CN' ? labelValue(status, t) : status
  function transport(row: Shipment) {
    const observed = recent[row.container_number]?.blocks.find((block): block is ContainerBlock => block.type === 'container')
    if (observed?.data_status === 'ok') return {
      status: observed.transport_status, eta: observed.eta?.time, vessel: observed.vessel?.name,
      voyage: observed.vessel?.voyage_number, carrier: observed.carrier?.name ?? observed.carrier?.scac,
      pol: observed.pol?.name ?? observed.pol?.unlocode, pod: observed.pod?.name ?? observed.pod?.unlocode,
      updated: observed.provenance.data_updated_at, simulated: observed.provenance.simulated,
    }
    return {
      status: row.transport_status, eta: row.eta, vessel: row.vessel, voyage: row.voyage_number,
      carrier: row.carrier, pol: row.pol, pod: row.pod, updated: row.data_updated_at,
      simulated: row.transport_data_environment === 'sandbox',
    }
  }
  const statuses = Array.from(new Set(inventory.map(row => transport(row).status).filter((value): value is string => Boolean(value)))).sort()
  const appliedFilter = statuses.includes(filter) ? filter : ''
  const query = search.trim().toLocaleLowerCase()
  const storeLabel = (row:Shipment) => row.stores?.length ? row.stores.join(', ') : row.store

  const filtered = inventory.filter(row => {
    const detail = transport(row)
    const terms = [row.container_number, storeLabel(row), detail.carrier, detail.vessel, detail.voyage, detail.pol, detail.pod]
    return (!appliedFilter || detail.status === appliedFilter) && (!query || terms.some(term => term?.toLocaleLowerCase().includes(query)))
  })
  const selected = inventory.find(row => row.container_number === selection)
  const readResult = selected && recent[selected.container_number]
  async function refreshTracking(row: Shipment) {
    const result = await lookup.submit({ scope: 'personal', container_number: row.container_number })
    if (result) setRecent(data => ({ ...data, [row.container_number]: result }))
  }
  return <section className="op-workspace">
    <WorkspaceHeading title={t('workspace.shipments')}
      actions={<RefreshButton busy={busy || lookup.pending} onClick={() => { reload(); setRecent({}); lookup.clearError() }} label={t('workspace.shipments.refresh')} />}>
      {t('workspace.shipments.intro')}
    </WorkspaceHeading>
    <div className="op-work-panel" aria-busy={busy}>
      <div className="op-work-panel-header">
        <div><h2>{t('workspace.myContainers')}</h2><p>{t('workspace.shipments.scope')}</p></div>
        {data && <Connection status={data.status} />}
      </div>
      <div className="op-work-toolbar">
        <label className="op-work-search"><Search size={17} /><input value={search} onChange={event => setSearch(event.target.value)}
          type="search" aria-label={t('workspace.shipments.search')} placeholder={t('workspace.shipments.searchPlaceholder')} /></label>
        <label className="op-work-select"><ListFilter size={16} />
          <select aria-label={t('workspace.shipments.filter')} value={appliedFilter} onChange={event => setFilter(event.target.value)}>
            <option value="">{t('workspace.shipments.allStatuses')}</option>
            {statuses.map(status => <option key={status} value={status}>{showTransportStatus(status)}</option>)}
          </select>
        </label>
      </div>
      {error && <div className="op-work-inset"><Notice error>{error}{data ? ` ${t('workspace.shipments.stale')}` : ''}</Notice></div>}
      <div className="op-work-table-scroll" tabIndex={0} role="region" aria-label={t('workspace.shipments')}>
        <table className="op-work-table">
          <thead><tr>{shipmentHeaders.map(key => <th key={key} scope="col">{t(key)}</th>)}</tr></thead>
          <tbody>{filtered.map(row => {
            const view = transport(row)
            return <tr key={row.container_number} className={selection === row.container_number ? 'is-selected' : ''}>
              <td><button className="op-work-row-button" type="button" aria-expanded={selection === row.container_number} disabled={lookup.pending}
                onClick={() => { lookup.clearError(); setSelection(current => current === row.container_number ? '' : row.container_number) }}>
                {row.container_number}<ChevronRight size={14} /></button>
                {row.has_conflict && <small>{t('workspace.shipments.conflict')}</small>}
                {row.multiple_movements && <small>{t('workspace.shipments.multipleMovements')}</small>}
              </td>
              <td>{storeLabel(row) ?? dash}</td><td>{view.carrier ?? dash}</td>
              <td>{view.vessel ?? dash}{view.voyage && <small>{view.voyage}</small>}</td>
              <td>{view.pol ?? dash}</td><td>{view.pod ?? dash}</td>
              <td>{view.status ? <Tag tone={view.simulated ? 'amber' : 'neutral'}>{showTransportStatus(view.status)}</Tag> : dash}</td>
              <td>{notedDate(view.eta)}</td><td>{notedDate(view.updated)}{view.simulated ? <small>{t('workspace.sandbox')}</small> : (view.status || view.eta) && <small>{t('workspace.shipments.unverified')}</small>}</td>
            </tr>
          })}</tbody>
        </table>
      </div>
      {!filtered.length && (busy && !data
        ? <Empty icon={<RefreshCw size={23} className="op-work-spinning" />} title={t('workspace.shipments.loading')}>{t('workspace.shipments.loadingDetail')}</Empty>
        : data?.status === 'connected'
          ? inventory.length
            ? <Empty icon={<Search size={24} />} title={t('workspace.shipments.noMatch')}>{t('workspace.shipments.noMatchDetail')}</Empty>
            : <Empty icon={<Box size={24} />} title={t('workspace.shipments.noContainers')}>{t('workspace.shipments.noContainersDetail')}</Empty>
          : <Empty icon={<Box size={24} />} title={t(data?.status === 'not_connected' ? 'workspace.shipments.trackerDisconnected' : 'workspace.shipments.trackerUnavailable')}
              action={onNavigate && <button className="op-work-button" type="button" onClick={() => onNavigate('sources')}>{t('workspace.shipments.viewSources')} <ArrowRight size={15} /></button>}>
              {t(data?.status === 'not_connected' ? 'workspace.trackerMissingDetail' : 'workspace.trackerUnavailableDetail')}
            </Empty>)}
      {inventory.length > 0 && <div className="op-work-table-footer"><span>{t('workspace.shipments.savedValues')}</span><span>{t('workspace.shipments.count', { visible: filtered.length, total: inventory.length })}</span></div>}
    </div>
    {selected && <div className="op-work-panel op-work-detail">
      <div className="op-work-panel-header">
        <div><h2>{selected.container_number}</h2><p>{t('workspace.shipments.storeDetail', { store: storeLabel(selected) ?? t('workspace.shipments.noDestinationStore') })}</p></div>
        {selected.sandbox_query_number && !selected.has_conflict && !selected.multiple_movements
          ? <RefreshButton busy={lookup.pending} onClick={() => { void refreshTracking(selected) }} label={t('workspace.shipments.fetchSandbox')} />
          : !selected.has_conflict && !selected.multiple_movements && <Tag>{t('workspace.noSandboxMapping')}</Tag>}
      </div>
      <div className="op-work-inset">
        <Notice>{t('workspace.shipments.readOnly')}</Notice>
        {selected.has_conflict&&<Notice>{t('workspace.shipments.conflictDetail')}</Notice>}
        {selected.multiple_movements&&<Notice>{t('workspace.shipments.multipleMovementsDetail')}</Notice>}
        {lookup.error && <Notice error>{lookup.error}{readResult ? ` ${t('workspace.shipments.lastSuccess')}` : ''}</Notice>}
        {readResult && <Blocks blocks={readResult.blocks} />}
        {readResult?.status === 'no_data' && <p className="op-work-muted">{t('workspace.shipments.noTrackingData')}</p>}
      </div>
    </div>}
  </section>
}

function LinkedVessels() {
  const { t } = useI18n()
  const inventory = useGet<ShipmentList>(`${api}/shipments`)
  const lookup = usePost<TrackingResponse, {scope: Scope; container_number: string}>(`${api}/tracking`)
  const [scope, setScope] = useState<Scope>('sandbox')
  const [identifier, setIdentifier] = useState('')
  const [result, setResult] = useState<{number: string; response: TrackingResponse}>()
  const ids = inventory.data?.shipments ?? []
  const number = identifier.trim().toUpperCase()
  const selected = scope === 'personal' ? ids.find(row=>row.container_number===number) : undefined
  const blocked = selected && (selected.has_conflict || selected.multiple_movements || !selected.sandbox_query_number)
  const aisBlocks = useMemo(() => result?.response.blocks.filter((block): block is AisBlock => block.type === 'ais') ?? [], [result])
  async function locate(event: FormEvent) {
    event.preventDefault()
    if (!number || blocked) return
    const response = await lookup.submit({ scope, container_number: number })
    if (response) setResult({ number, response })
  }
  return <section className="op-workspace">
    <WorkspaceHeading title={t('workspace.vessels')} actions={<Tag tone="amber">{t('workspace.vessels.sandboxOnly')}</Tag>}>
      {t('workspace.vessels.intro')}
    </WorkspaceHeading>
    <div className="op-work-panel">
      <div className="op-work-panel-header"><div><h2>{t('workspace.vessels.locator')}</h2><p>{t('workspace.vessels.source')}</p></div></div>
      <form className="op-work-toolbar op-work-locator" onSubmit={locate}>
        <label className="op-work-select"><Layers3 size={16} />
          <select aria-label={t('workspace.vessels.lookupScope')} value={scope} disabled={lookup.pending}
            onChange={event => { setScope(event.target.value as Scope); setIdentifier(''); setResult(undefined); lookup.clearError() }}>
            <option value="sandbox">{t('workspace.vessels.testContainer')}</option><option value="personal">{t('workspace.myContainers')}</option>
          </select>
        </label>
        {scope === 'personal' ? <label className="op-work-select op-work-grow"><Box size={16} />
          <select value={identifier} onChange={event => {setIdentifier(event.target.value);setResult(undefined);lookup.clearError()}} aria-label={t('workspace.vessels.personalContainer')}>
            <option value="">{t(inventory.busy ? 'workspace.vessels.loadingTracker' : ids.length ? 'workspace.vessels.chooseContainer' : 'workspace.vessels.noPersonalContainers')}</option>
            {ids.map(row => <option key={row.container_number} value={row.container_number}>{row.container_number}{row.store ? ` · ${row.store}` : ''}</option>)}
          </select>
        </label> : <label className="op-work-search op-work-grow"><Search size={17} />
          <input autoComplete="off" spellCheck={false} maxLength={16} value={identifier} onChange={event => setIdentifier(event.target.value)}
            aria-label={t('workspace.vessels.sandboxNumber')} placeholder={t('workspace.enterSandboxId')} />
        </label>}
        <button className="op-work-button is-primary" type="submit" disabled={!number || Boolean(blocked) || lookup.pending}>
          {lookup.pending ? <RefreshCw size={16} className="op-work-spinning" /> : <MapPin size={16} />}
          {t(lookup.pending ? 'workspace.vessels.searching' : 'workspace.vessels.search')}
        </button>
      </form>
      {scope === 'sandbox' && <div className="op-work-form-hint">{t('workspace.example')} <button type="button" className="op-work-link" onClick={() => setIdentifier(example)} disabled={lookup.pending}>{example}</button></div>}
      {blocked && selected&& <div className="op-work-inset"><Notice>{t(selected.has_conflict
        ? 'workspace.shipments.conflictDetail' : selected.multiple_movements
          ? 'workspace.shipments.multipleMovementsDetail' : 'workspace.monitoring.noApprovedMapping')}</Notice></div>}
      {scope === 'personal' && inventory.error && <div className="op-work-inset"><Notice error>{inventory.error}</Notice></div>}
    </div>
    <div className="op-work-panel">
      <div className="op-work-panel-header">
        <div><h2>{t('workspace.vessels.positionRoute')}</h2><p>{result ? t('workspace.vessels.simulatedObservation', { number: result.number }) : t('workspace.vessels.layers')}</p></div>
        <Tag tone="amber">{t('workspace.vessels.simulatedData')}</Tag>
      </div>
      {lookup.error && <div className="op-work-inset"><Notice error>{lookup.error}{result ? ` ${t('workspace.vessels.lastResult', { number: result.number })}` : ''}</Notice></div>}
      {aisBlocks.length ? <div className="op-work-inset"><Blocks blocks={aisBlocks} /></div>
        : <Empty icon={<Anchor size={24} />} title={t(result ? 'workspace.vessels.noPosition' : 'workspace.vessels.locateLinked')}>
          {t(result ? 'workspace.vessels.noFixOrRoute' : 'workspace.vessels.emptyDetail')}
        </Empty>}
    </div>
    <Notice>{t('workspace.vessels.demoNotice')}</Notice>
  </section>
}

function etaSummary(history: EtaHistoryBlock | null | undefined, t: Translator) {
  const delta = history?.comparison
  if (!delta) return dash
  const label = t(comparisonKeys[delta.status])
  if (delta.status !== 'earlier' && delta.status !== 'delayed') return label
  const seconds = typeof delta.delta_seconds === 'number' ? Math.abs(delta.delta_seconds) : Number.NaN
  if (!Number.isFinite(seconds)) return label
  const minutes = Math.floor(seconds / 60)
  const units = [
    [Math.floor(minutes / 1440), 'workspace.monitoring.days'],
    [Math.floor((minutes % 1440) / 60), 'workspace.monitoring.hours'],
    [minutes % 60, 'workspace.monitoring.minutes'],
    [seconds % 60, 'workspace.monitoring.seconds'],
  ] as const
  const parts = units.filter(([count]) => count > 0).map(([count, key]) => t(key, { count }))
  return parts.length ? `${label} · ${parts.join(' ')}` : label
}

function Monitor() {
  const { t } = useI18n()
  const [selection, setSelection] = useState('')
  const [sandboxDraft, setSandboxDraft] = useState('')
  const [sandboxNumber, setSandboxNumber] = useState('')
  const [candidate, setCandidate] = useState('')
  const choices = useGet<ShipmentList>(`${api}/shipments`)
  const update = usePost<unknown,{container_numbers:string[]}>(`${api}/monitoring/targets`,'PUT')
  const remote = useGet<MonitoringResponse>(`${api}/monitoring${sandboxNumber ? `?sandbox_number=${encodeURIComponent(sandboxNumber)}` : ''}`)
  const lookup = usePost<TrackingResponse, {scope: Scope; container_number: string}>(`${api}/monitoring/refresh`)
  const [refreshed, setRefreshed] = useState<{id: string; sandbox: string; history: EtaHistoryBlock}>()
  const data = remote.data
  const targets = data?.targets ?? []
  const ids = targets.map(row=>row.container_number)
  const available = (choices.data?.shipments ?? []).filter(row=>!row.has_conflict&&!row.multiple_movements&&!ids.includes(row.container_number))
  const isSaving = update.pending || remote.busy || lookup.pending
  const selected = targets.find(target => target.container_number === selection)
  const target = selected ?? targets[0]
  const history = remote.busy && refreshed?.id === target?.container_number && refreshed?.sandbox === sandboxNumber ? refreshed?.history : target?.history
  function inspect(event: FormEvent) {
    event.preventDefault()
    const number = sandboxDraft.trim().toUpperCase()
    if (!number) return
    lookup.clearError()
    setRefreshed(undefined)
    setSelection('')
    if (number === sandboxNumber) remote.reload()
    else setSandboxNumber(number)
  }
  async function saveTargets(next:string[],focus='') {
    if(sandboxNumber||isSaving)return;
    const response=await update.submit({container_numbers:next});
    if(response===undefined)return;
    setCandidate('');setRefreshed(undefined);lookup.clearError();setSelection(focus);
    remote.reload();
  }
  async function refresh() {
    if (!target) return
    const id = target.container_number
    const result = await lookup.submit({ scope: sandboxNumber ? 'sandbox' : 'personal', container_number: id })
    const observation = result?.blocks.find((block): block is EtaHistoryBlock => block.type === 'eta_history')
    if (observation) setRefreshed({ id, sandbox: sandboxNumber, history: observation })
    remote.reload()
  }
  return <section className="op-workspace">
    <WorkspaceHeading title={t('workspace.monitoring')} actions={
      <Tag tone={data?.monitor_running ? 'green' : 'neutral'}>{t(data?.monitor_running ? 'workspace.monitoring.pollingActive' : 'workspace.monitoring.manualRefresh')}</Tag>
    }>{t('workspace.monitoring.intro')}</WorkspaceHeading>
    <Notice>{t('workspace.monitoring.manualNotice')}</Notice>
    <div className="op-work-panel" aria-busy={remote.busy}>
      <div className="op-work-panel-header">
        <div><h2>{t('workspace.monitoring.scope')}</h2><p>{t(sandboxNumber ? 'workspace.monitoring.separateExample' : 'workspace.monitoring.personalScope')}</p></div>
        {sandboxNumber && <button type="button" className="op-work-button" disabled={lookup.pending} onClick={() => {
          setSandboxNumber(''); setSandboxDraft(''); setSelection(''); setRefreshed(undefined); lookup.clearError()
        }}>{t('workspace.monitoring.backToPersonal')}</button>}
      </div>
      {remote.error && <div className="op-work-inset"><Notice error>{remote.error}</Notice></div>}
      {!sandboxNumber&&<div className="op-work-inset">
        {choices.error&&<Notice error>{choices.error}</Notice>}
        {update.error&&<Notice error>{update.error}</Notice>}
        <form className="op-work-toolbar op-work-locator op-monitor-selection" onSubmit={event=>{
          event.preventDefault();if(candidate&&available.some(row=>row.container_number===candidate))void saveTargets([...ids,candidate],candidate);
        }}>
          <label className="op-work-select op-work-grow"><Box size={16}/>
            <select aria-label={t('workspace.monitoring.selectContainer')} value={available.some(row=>row.container_number===candidate)?candidate:''}
              disabled={isSaving||choices.busy||!available.length} onChange={event=>setCandidate(event.target.value)}>
              <option value="">{t(choices.busy?'workspace.vessels.loadingTracker':available.length?'workspace.monitoring.selectContainer':'workspace.monitoring.noMoreTargets')}</option>
              {available.map(row=><option key={row.container_number} value={row.container_number}>{row.container_number}{row.store?` · ${row.store}`:''}</option>)}
            </select>
          </label>
          <button type="submit" className="op-work-button" disabled={isSaving||!available.some(row=>row.container_number===candidate)}><Plus size={16}/>{t('workspace.monitoring.addContainer')}</button>
        </form>
      </div>}
      {targets.length > 0 ? <>
        <div className="op-work-table-scroll" tabIndex={0} role="region" aria-label={t('workspace.monitoring')}>
          <table className="op-work-table op-work-monitor-table">
            <thead><tr>{monitorHeaders.map(key => <th key={key} scope="col">{t(key)}</th>)}{!sandboxNumber&&<th scope="col">{t('workspace.monitoring.actions')}</th>}</tr></thead>
            <tbody>{targets.map(row => {
              const current = row.container_number === target?.container_number ? history : row.history
              return <tr key={row.container_number} className={row === target ? 'is-selected' : ''}>
                <td><button className="op-work-row-button" type="button" aria-pressed={row === target} disabled={lookup.pending}
                  onClick={() => { setSelection(row.container_number); lookup.clearError() }}>{row.container_number}<ChevronRight size={14} /></button></td>
                <td>{notedDate(current?.previous?.eta?.time)}</td><td>{notedDate(current?.latest?.eta?.time)}</td>
                <td>{etaSummary(current, t)}</td><td>{notedDate(current?.latest?.queried_at)}</td>
                <td><Tag>{current?.latest?.data_status === 'ok' ? t('workspace.monitoring.statusOk')
                  : current?.latest?.data_status === 'no_data' ? t('workspace.monitoring.statusNoData')
                  : current?.latest?.data_status === 'error' ? t('workspace.monitoring.statusError')
                  : current?.latest?.data_status ? t('workspace.monitoring.unknownStatus')
                  : t(row.sandbox_query_number ? 'workspace.monitoring.noObservations' : 'workspace.noSandboxMapping')}</Tag></td>
                {!sandboxNumber&&<td><button type="button" className="op-work-link" aria-label={t('workspace.monitoring.removeContainer',{number:row.container_number})}
                  disabled={isSaving} onClick={()=>void saveTargets(ids.filter(value=>value!==row.container_number))}><X size={14}/>{t('source.remove')}</button></td>}
              </tr>
            })}</tbody>
          </table>
        </div>
        {target && <div className="op-work-monitor-result">
          <div className="op-work-inline-title"><h3>{t('workspace.monitoring.historyTitle', { number: target.container_number })}</h3>
          <button type="button" className="op-work-button" onClick={() => { void refresh() }}
            disabled={!target.sandbox_query_number || isSaving}>
            <RefreshCw className={lookup.pending ? 'op-work-spinning' : ''} size={16} />
            {t(lookup.pending ? 'workspace.refreshing' : 'workspace.monitoring.refreshObservation')}
          </button></div>
          {lookup.error && <Notice error>{lookup.error}</Notice>}
          {history ? <Blocks blocks={[history]} /> : <p className="op-work-muted">{t(target.sandbox_query_number ? 'workspace.monitoring.emptyHistory' : 'workspace.monitoring.noApprovedMapping')}</p>}
        </div>}
      </> : <Empty icon={<TimerReset size={24} />} title={t(remote.busy ? 'workspace.monitoring.loading' : 'workspace.monitoring.noTargets')}>
        {t(data?.status === 'not_connected' ? 'workspace.trackerMissingDetail'
          : data?.status === 'error' ? 'workspace.trackerUnavailableDetail' : 'workspace.monitoring.emptyDetail')}
      </Empty>}
    </div>
    <div className="op-work-panel">
      <div className="op-work-panel-header"><div><h2>{t('workspace.monitoring.inspectExample')}</h2><p>{t('workspace.monitoring.inspectDetail')}</p></div></div>
      <form className="op-work-toolbar op-work-locator" onSubmit={inspect}>
        <label className="op-work-search op-work-grow"><Search size={17} />
          <input aria-label={t('workspace.monitoring.identifier')} value={sandboxDraft} autoComplete="off" spellCheck={false} maxLength={16}
            onChange={event => setSandboxDraft(event.target.value)} placeholder={t('workspace.enterSandboxId')} />
        </label>
        <button className="op-work-button" type="submit" disabled={!sandboxDraft.trim() || lookup.pending}><Plus size={16} />{t('workspace.monitoring.viewHistory')}</button>
      </form>
      <div className="op-work-form-hint">{t('workspace.example')} <button className="op-work-link" type="button" onClick={() => setSandboxDraft(example)}>{example}</button></div>
    </div>
  </section>
}

export function Workspaces({ page, onNavigate, onSourceChanged, onProposal }: {
  page: WorkspacePage; onNavigate?: (page: WorkspacePage) => void; onSourceChanged?:()=>void; onProposal?:(value:WriteProposal)=>void;
}) {
  if (page === 'shipments') return <PersonalTracker onNavigate={onNavigate} />
  if (page === 'vessels') return <LinkedVessels />
  if (page === 'monitoring') return <Monitor />
  return <DataSources07B onSourceChanged={onSourceChanged} onProposal={onProposal} />
}

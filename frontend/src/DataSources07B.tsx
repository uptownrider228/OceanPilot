import { CircleAlert, Database, Download, FileSpreadsheet, FlaskConical, FolderUp, Link2, Pencil, Plus, RefreshCw, ShieldCheck, Unplug, X } from 'lucide-react';
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { ApiError, errorMessage, postJson, request, supportsFeishu, type DataSourceCapabilities } from './api';
import { type Translator, useI18n } from './i18n';
import { sourceMessages } from './locales/sources';
import type { WriteProposal } from './WriteConfirmation07B';
import './source-connections.css';

const api = '/api/data-sources';
const oauthReturn = 'oceanpilot:open-feishu-source';
type Purpose = 'ledger' | 'tracker';
type Kind = 'xlsx' | 'csv' | 'feishu' | 'demo';
type Cell = string | number | boolean | null;
type Mapping = Record<string, number>;
type Stats = Record<string, unknown>;
type DiscoveredSheet = {
  id:string; name:string; suggested_purpose?:Purpose|null; header_row?:number|null;
  row_count?:number; headers?:string[]; sample_rows?:Cell[][]; business_suitable?:boolean; hidden?:boolean;
};
type Draft = {draft_id:string; name:string; kind:Kind; sheets:DiscoveredSheet[]; owner_role?:string; access?:string};
type Preview = {
  columns:{index:number;label:string}[];
  sample:Cell[][];
  fields:{key:string;label:string;required:boolean}[];
  mapping:Mapping; stats:Stats; issues:{severity:'error'|'warning';code:string;message:string;field?:string;row?:number}[];
  valid?:boolean; sheet_name?:string; header_row?:number; owner_role?:string; access?:string; suggested_purpose?:Purpose|null; mapping_reused?:boolean;
};
export type Source = {
  id:string; purpose:Purpose; kind:Kind; name:string; sheet_name?:string | null; status:string;
  owner_role?:string | null; access?:string | null; connected_at?:string | null; last_sync_at?:string | null;
  stats?:Stats; mapping?:Mapping; header_row?:number; revision?:string | number; active?:boolean; workbook_id?:string;
  fields?:{key:string;original_header:string;column:number;status:'available'|'empty'}[];
  issues?:Preview['issues'];
};
type Origin = {file?:string; sheet?:string; row?:number};
type ValidationIssue = { status:string; field?:string; ledger_value?:Cell|Cell[]; tracker_value?:Cell|Cell[];
  ledger?:Origin; tracker?:Origin; contract_number?:string; loading_number?:string };
type Validation = {counts:Record<string,number>; missing_container_records:number; known_containers:number;
  issues:ValidationIssue[]; total_issues?:number; issues_truncated?:boolean};
type DataState = DataSourceCapabilities & {sources:Source[]; feishu?:{configured:boolean;authorized:boolean;write_enabled:boolean;enabled?:boolean};
  demo_enabled:boolean; validation?:Validation};
type Setup = {purpose?:Purpose; replace?:Source; mode?:'feishu'|'upload'; draft?:Draft; usedSheets?:string[]};
type Operation = { action:'update'; source_row:number; values:Record<string, string> } | { action:'add'; values:Record<string, string> };

type SourceKey = keyof typeof sourceMessages;
type SourceNotice = {key: SourceKey; vars?: Record<string, string | number>};
const descriptions = {
  ledger:{title:'source.ledger.title',grain:'source.ledger.grain',detail:'source.ledger.detail'},
  tracker:{title:'source.tracker.title',grain:'source.tracker.grain',detail:'source.tracker.detail'},
} as const;
const kindNames: Record<Kind,SourceKey> = {xlsx:'source.xlsx',csv:'source.csv',feishu:'source.feishu',demo:'source.demo'};
const statuses: Record<string,SourceKey> = {
  connected:'source.connected', ready:'source.connected', not_connected:'source.notConnected', disconnected:'source.notConnected',
  unauthorized:'source.authorizationRequired', no_access:'source.noAccess', forbidden:'source.noAccess', error:'source.connectionError',
  configured:'source.notYetVerified', expired:'source.authorizationExpired', pending:'source.pending', stale:'source.refreshRequired',
  reconnect_required:'source.reconnectRequired',
};
const statNames: Record<string,SourceKey> = {
  rows:'source.rows', rows_count:'source.rows', row_count:'source.rows', tracker_row_count:'source.trackerRows',
  ledger_row_count:'source.itemRows', item_rows:'source.itemRows', item_count:'source.itemRows',
  container_count:'source.containers', containers:'source.containers', unique_container_count:'source.containers',
  sku_count:'source.distinctSkus', unique_sku_count:'source.distinctSkus', skus:'source.distinctSkus',
  store_count:'source.stores', stores:'source.stores', contract_count:'source.contracts', contracts:'source.contracts',
  invoice_count:'source.invoices', untyped_reference_count:'source.untypedReferences',
  source_container_label_count:'source.sourceContainerLabels', missing_container_count:'source.missingContainers',
  missing_container_rows:'source.missingContainers', missing_container_records:'source.missingContainers',
  known_containers:'source.knownContainers',
};
const local = (kind: Kind) => kind === 'csv' || kind === 'xlsx';
const sourcePath = (id: string) => `${api}/${encodeURIComponent(id)}`;
const isKnownKey = (key:string):key is SourceKey => Object.hasOwn(sourceMessages,key);
export const sourceTimestamp = (locale: string, value?:string|null) => {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? value : date.toLocaleString(locale);
};
export function visibleCell(value:Cell | undefined) { return value === null || value === undefined || value === '' ? '—' : String(value); }
export function isSourceOwner(role?:string|null) { return role?.toLowerCase() === 'owner'; }
export function ownerLabel(t:Translator,role?:string|null) {
  if (isSourceOwner(role)) return t('source.owner');
  if (role?.toLowerCase() === 'collaborator') return t('source.collaborator');
  if (role?.toLowerCase() === 'no_access') return t('source.noAccess');
  return t('source.notVerified');
}
export function accessLabel(t:Translator,access?:string|null) {
  if (access && /^(?:read[_ -]only|read)$/i.test(access)) return t('source.readOnly');
  if (access && /^(?:read[_ -]?(?:and[_ -]?)?write|read\s*&\s*write|write)$/i.test(access)) return t('source.readWrite');
  if (access && /^(?:none|no[_ -]access)$/i.test(access)) return t('source.noAccess');
  return t('source.notVerified');
}
export function sourceFieldLabel(t:Translator,field:string) {
  const key = `source.field.${field}`;
  return t(isKnownKey(key) ? key : field.startsWith('custom_') ? 'source.customField' : 'source.field');
}
class LocalSourceError extends Error {
  constructor(readonly key: SourceKey) {super(key);}
}
export function sourceErrorMessage(t:Translator,error:unknown) {
  if (error instanceof LocalSourceError) return t(error.key);
  if (error instanceof ApiError) {
    const key = `source.api.${error.code}`;
    if (isKnownKey(key)) return t(key);
    const issue = `source.issue.${error.code}`;
    if (isKnownKey(issue)) {
      return t(issue,{field:t('source.field')});
    }
    return errorMessage(error,t);
  }
  return t('source.error.failed');
}
function issueLabel(t:Translator, issue:Preview['issues'][number]) {
  const count = issue.code === 'more_warnings' ? /^(\d+) additional validation warnings/.exec(issue.message)?.[1] : undefined;
  if (count) return t('source.issue.warningCount',{count:Number(count)});
  const key = `source.issue.${issue.code}`;
  return t(isKnownKey(key) ? key : 'source.issue.unknown',
    {field:issue.field ? sourceFieldLabel(t,issue.field) : t('source.field')});
}
export async function beginFeishuAuthorization(purpose:'read'|'write', proposal_id?:string) {
  const {url} = await postJson<{url:string}>(`${api}/feishu/authorize`, {purpose, ...(proposal_id ? {proposal_id} : {})});
  let remote:URL;
  try { remote = new URL(url); } catch { throw new LocalSourceError('source.error.invalidUrl'); }
  const feishu = /(^|\.)(?:feishu\.cn|larksuite\.com)$/i.test(remote.hostname);
  if (remote.protocol !== 'https:' || !feishu || remote.username || remote.password) throw new LocalSourceError('source.error.invalidUrl');
  window.location.assign(remote.href);
}

function Badge({children,tone='neutral'}:{children:ReactNode;tone?:'green'|'amber'|'red'|'neutral'}) {
  return <span className={`op-work-tag is-${tone}`}><span aria-hidden="true"/>{children}</span>;
}
function Alert({children,variant='error'}:{children:ReactNode;variant?:'error'|'warning'|'info'}) {
  return <div className={`op-source07b-alert is-${variant}`} role={variant==='error'?'alert':undefined}><CircleAlert size={17}/><div>{children}</div></div>;
}
function columnLabel(t:Translator,col:Preview['columns'][number],forOption=false) {
  const column=col.index+1;
  if (!col.label || col.label===`Column ${column}`) return t(forOption?'source.unnamed':'source.column',{column});
  return col.label;
}
function Metrics({values}:{values?:Stats}) {
  const {locale,t}=useI18n();
  const metrics = Array.from(new Map(Object.entries(values ?? {}).filter((entry):entry is [string,number] =>
    typeof entry[1]==='number' && Number.isFinite(entry[1]) && Object.hasOwn(statNames,entry[0]))
    .map(([key,value])=>[statNames[key],value])).entries());
  if (!metrics.length) return null;
  return <dl className="op-source07b-stats" aria-label={t('source.dataSummary')}>{metrics.map(([key,value])=>
    <div key={key}><dt>{t(key)}</dt><dd>{value.toLocaleString(locale)}</dd></div>)}</dl>;
}
function ValidationReport({data,paired}:{data:Validation;paired:boolean}) {
  const {locale,t}=useI18n();
  const [showAll,setShowAll]=useState(false);
  const metrics: Record<string,number> = {};
  if (typeof data.known_containers === 'number') metrics.known_containers=data.known_containers;
  if (typeof data.missing_container_records === 'number') metrics.missing_container_records=data.missing_container_records;
  function label(status:string) {
    const key='source.validation.'+status;
    return t(isKnownKey(key)?key:'source.validation.issue');
  }
  function origin(value?:Origin) {
    return [value?.file,value?.sheet,typeof value?.row==='number'?t('source.validation.row',{row:value.row}):undefined].filter(Boolean).join(' · ');
  }
  function evidence(value:ValidationIssue['ledger_value'],where?:Origin) {
    const loc = origin(where);
    const actual = Array.isArray(value) ? value.map(visibleCell).join(', ') : visibleCell(value);
    return <><strong>{actual || '—'}</strong>{loc&&<small>{loc}</small>}</>;
  }
  const issues=data.issues??[];
  const issueCount=data.total_issues??issues.length;
  const visible=showAll?issues:issues.slice(0,8);
  return <article className="op-work-panel op-source07b-card op-source07d-validation" aria-label={t('source.validation.title')}>
    <div><h2>{t('source.validation.title')}</h2><p>{t(paired?'source.validation.description':'source.validation.oneSource')}</p></div>
    <Metrics values={metrics}/>
    {Object.keys(data.counts??{}).length>0&&<dl className="op-source07b-stats" aria-label={t('source.validation.summary')}>
      {Object.entries(data.counts).map(([status,count])=><div key={status}><dt>{label(status)}</dt><dd>{count.toLocaleString(locale)}</dd></div>)}</dl>}
    {paired&&issues.length===0&&<p className="op-source07b-note">{t('source.validation.noIssues')}</p>}
    {visible.length>0&&<>
      <div className="op-source07b-table" tabIndex={0} aria-label={t('source.validation.details')}>
        <table><thead><tr>
          <th scope="col">{t('source.validation.result')}</th><th scope="col">{t('source.validation.identifier')}</th>
          <th scope="col">{t('source.ledger.title')}</th><th scope="col">{t('source.tracker.title')}</th>
        </tr></thead><tbody>{visible.map((issue,index)=><tr key={index}>
          <td><Badge tone={issue.status.includes('conflict')||issue.status==='field_mismatch'?'red':issue.status.includes('ambiguous')?'amber':'neutral'}>{label(issue.status)}</Badge></td>
          <td>{[issue.contract_number,issue.loading_number].filter(Boolean).join(' · ') || '—'}{issue.field&&<small>{sourceFieldLabel(t,issue.field)}</small>}</td>
          <td>{evidence(issue.ledger_value,issue.ledger)}</td><td>{evidence(issue.tracker_value,issue.tracker)}</td>
        </tr>)}</tbody></table>
      </div>
      {issues.length>8&&<button className="op-work-link" type="button" onClick={()=>setShowAll(value=>!value)}>{t(showAll?'source.validation.showLess':'source.validation.showMore',{count:issues.length})}</button>}
      {issueCount>issues.length&&<p className="op-source07b-note">{t('source.validation.overflow',{count:issueCount-issues.length})}</p>}
      {data.issues_truncated&&issueCount===issues.length&&<p className="op-source07b-note">{t('source.validation.truncated')}</p>}
    </>}
  </article>;
}
function Dialog({wide=false,title,note,children,onClose,busy=false}:{wide?:boolean;title:string;note:string;children:ReactNode;onClose:()=>void;busy?:boolean}) {
  const {t}=useI18n();
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(()=>{ref.current?.showModal();return ()=>ref.current?.close()},[]);
  return <dialog className={`op-source07b-dialog${wide?' is-wide':''}`} ref={ref} aria-labelledby={titleId}
    onCancel={event=>{event.preventDefault();if(!busy)onClose()}}>
    <header className="op-source07b-dialog-title"><div><h2 id={titleId}>{title}</h2><p className="op-source07b-note">{note}</p></div>
      <button type="button" className="icon-button" aria-label={t('source.closeDialog')} onClick={onClose} disabled={busy}><X size={19}/></button></header>
    {children}
  </dialog>;
}

function MappingPreview({preview,mapping,dirty,busy,onChange,allowCustom=false}:{
  preview:Preview; mapping:Mapping; dirty:boolean; busy:boolean; onChange:(mapping:Mapping)=>void; allowCustom?:boolean;
}) {
  const {t}=useI18n();
  const setField=(key:string,value:string)=> {
    const next={...mapping};
    if(value==='')delete next[key];
    else {
      const column=Number(value);
      // An optional custom column is replaced by an explicit standard mapping.
      if(allowCustom)delete next[`custom_${column}`];
      next[key]=column;
    }
    onChange(next);
  };
  const fields=preview.fields.filter(field=>!field.key.startsWith('custom_'));
  const recommended=fields.filter(field=>!allowCustom||field.required||Object.hasOwn(preview.mapping,field.key));
  const optional=fields.filter(field=>!recommended.includes(field));
  const fieldInput=(field:Preview['fields'][number])=><label className="op-source07b-field" key={field.key}>
    <span>{sourceFieldLabel(t,field.key)}{field.required&&<b className="op-source07b-required" title={t('source.required')}> *</b>}</span>
    <select aria-label={sourceFieldLabel(t,field.key)} value={mapping[field.key] ?? ''} disabled={busy} onChange={event=>setField(field.key,event.currentTarget.value)}>
      <option value="">{t('source.notMapped')}</option>{preview.columns.map(col=><option value={col.index} key={col.index}>{t('source.columnChoice',{name:columnLabel(t,col,true),column:col.index+1})}</option>)}
    </select>
  </label>;
  return <>
    <div className="op-source07b-table" tabIndex={0} aria-label={t('source.spreadsheetPreview')}>
      <table aria-label={t('source.spreadsheetPreview')}><thead><tr>{preview.columns.map(col=><th key={col.index} scope="col">{columnLabel(t,col)}</th>)}</tr></thead>
      <tbody>{preview.sample.map((row,index)=><tr key={index}>{preview.columns.map(col=><td key={col.index}>{visibleCell(row[col.index])}</td>)}</tr>)}</tbody></table>
    </div>
    {preview.header_row&&<p className="op-source07b-note">{t('source.detectedHeader',{row:preview.header_row})}</p>}
    {preview.mapping_reused&&<p className="op-source07b-note">{t('source.reusedMapping')}</p>}
    {preview.sample.length===0&&<p className="op-source07b-note">{t('source.noSampleRows')}</p>}
    {recommended.length>0&&<div className="op-source07b-grid is-mapping">{recommended.map(fieldInput)}</div>}
    {optional.length>0&&<details className="op-source-core-extra" open={recommended.length===0||undefined}>
      <summary>{t('source.additionalFields',{count:optional.length})}</summary>
      <div className="op-source07b-grid is-mapping">{optional.map(fieldInput)}</div>
    </details>}
    {allowCustom&&preview.columns.filter(col=>!Object.entries(mapping).some(([key,idx])=>!key.startsWith('custom_')&&idx===col.index)).length>0&&
      <details className="op-source-core-extra"><summary>{t('source.customColumns')}</summary>
        <p className="op-source07b-note">{t('source.customDetail')}</p>
        <div>{preview.columns.filter(col=>!Object.entries(mapping).some(([key,idx])=>!key.startsWith('custom_')&&idx===col.index)).map(col=>{
          const key=`custom_${col.index}`;
          return <label className="op-source07d-check" key={col.index}><input type="checkbox" disabled={busy} checked={Object.hasOwn(mapping,key)}
            onChange={e=>setField(key,e.currentTarget.checked ? String(col.index) : '')}/>
            {t('source.columnChoice',{name:columnLabel(t,col,true),column:col.index+1})}</label>;
        })}</div>
      </details>}
    {dirty ? <Alert variant="info">{t('source.validateBeforeConnect')}</Alert> : <>
      <Metrics values={preview.stats}/>
      {preview.issues.length>0&&<Alert variant={preview.issues.some(issue=>issue.severity==='error')?'error':'warning'}>
        <ul className="op-source07b-issues">{preview.issues.slice(0,10).map((issue,index)=><li key={`${issue.code}-${index}`}>{issue.row&&t('source.notices.row',{row:issue.row})}{issueLabel(t,issue)}</li>)}</ul>
        {preview.issues.length>10&&<p>{t('source.notices.overflow',{count:preview.issues.length-10})}</p>}
      </Alert>}
    </>}
  </>;
}

function SetupDialog({setup,state,onClose,onConnected}:{setup:Setup;state:DataState|undefined;onClose:()=>void;
  onConnected:(source:Source,draft:Draft,sheet:string)=>void}) {
  const {t}=useI18n();
  const feishuEnabled = supportsFeishu(state);
  const reusableSheets = setup.draft?.sheets.filter(tab=>!setup.usedSheets?.includes(tab.id)) ?? [];
  const initialSheet = (setup.purpose && reusableSheets.find(tab=>tab.suggested_purpose===setup.purpose))
    || reusableSheets.find(tab=>tab.suggested_purpose)
    || reusableSheets[0];
  const [purpose,setPurpose] = useState<Purpose>(setup.purpose ?? initialSheet?.suggested_purpose ?? 'ledger');
  const [mode,setMode] = useState<Setup['mode']>(setup.mode);
  const [draft,setDraft] = useState<Draft|undefined>(setup.draft);
  const [sheet,setSheet] = useState(initialSheet?.id ?? '');
  const [url,setUrl] = useState('');
  const [preview,setPreview] = useState<Preview>();
  const [mapping,setMapping] = useState<Mapping>({});
  const [dirty,setDirty] = useState(false);
  const [over,setOver] = useState(false);
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState<unknown>(null);
  const active = useRef(false);
  const [replaceConfirmed,setReplaceConfirmed] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  const actualMode = feishuEnabled ? mode : 'upload';
  const occupied = state?.sources.find(source=>source.purpose===purpose && source.kind!=='demo' && (local(source.kind) || feishuEnabled));
  const confirmReplace = Boolean(occupied && !setup.replace);
  const selectedSheet = draft?.sheets.find(tab=>tab.id===sheet);
  function selectSheet(next:string,nextDraft=draft) {
    setSheet(next);setPreview(undefined);setMapping({});setDirty(false);setReplaceConfirmed(false);
    const suggested=nextDraft?.sheets.find(tab=>tab.id===next)?.suggested_purpose;
    if(suggested && !setup.purpose && !setup.replace)setPurpose(suggested);
  }
  function resetSelection() { setDraft(undefined); setSheet(''); setPreview(undefined);setDirty(false);setMapping({});setError(null);}
  async function run(task:()=>Promise<void>) {
    if (active.current) return;
    active.current=true;setBusy(true);setError(null);
    try { await task(); } catch(e) { setError(e); }
    finally {active.current=false;setBusy(false);}
  }
  function load(result:Draft) {
    setDraft(result);
    setReplaceConfirmed(false);
    const candidate = (setup.purpose && result.sheets.find(tab=>tab.suggested_purpose===setup.purpose))
      ?? result.sheets.find(tab=>tab.suggested_purpose)
      ?? result.sheets[0];
    selectSheet(candidate?.id ?? '',result);
  }
  async function upload(file?:File) {
    if(!file) return;
    if (!/\.(?:xlsx|csv)$/i.test(file.name)) {setError(new LocalSourceError('source.error.chooseFile'));return;}
    await run(async()=>{
      const result=await request<Draft>(`${api}/upload`,{method:'POST',body:file,headers:{'Content-Type':'application/octet-stream','X-Filename':encodeURIComponent(file.name)}});
      load(result);
    });
  }
  function openFeishu() {
    void run(async()=>{
      try {sessionStorage.setItem(oauthReturn, purpose);} catch { /* OAuth remains usable without session storage. */ }
      await beginFeishuAuthorization('read');
    });
  }
  function inspect(event:FormEvent) {
    event.preventDefault();
    void run(async()=>load(await postJson<Draft>(`${api}/feishu/inspect`,{url:url.trim()})));
  }
  const selection=()=>({draft_id:draft?.draft_id,sheet_id:sheet,purpose});
  function check(useMapping: boolean) {
    if(!draft || !sheet) return;
    void run(async()=>{
      const result=await postJson<Preview>(`${api}/preview`,{...selection(),...(useMapping?{mapping}:{})});
      setPreview(result);setMapping(result.mapping);setDirty(false);
    });
  }
  function connect() {
    if(!draft || !sheet || !preview || dirty || (confirmReplace && !replaceConfirmed) || preview.valid===false || preview.issues.some(issue=>issue.severity==='error'))return;
    void run(async()=>onConnected(await postJson<Source>(`${api}/connect`,{...selection(),mapping}),draft,sheet));
  }
  const detail = setup.replace ? t('source.replaceDetail',{name:setup.replace.name}) : t('source.setupDetail');
  return <Dialog title={t(setup.replace ? 'source.replaceTitle' : 'source.add')} note={detail} wide={Boolean(preview)} onClose={onClose} busy={busy}>
    <div className="op-source07b-dialog-main" aria-busy={busy}>
      {Boolean(error)&&<Alert>{sourceErrorMessage(t,error)}</Alert>}
      {feishuEnabled&&!draft&&<label className="op-source07b-field"><span>{t('source.businessUse')}</span>
        <select value={purpose} disabled={busy || Boolean(setup.replace)} onChange={event=>{
          setPurpose(event.target.value as Purpose);setReplaceConfirmed(false);
          setPreview(undefined);setMapping({});setDirty(false);
        }}>
          <option value="ledger">{t('source.ledgerChoice')}</option><option value="tracker">{t('source.trackerChoice')}</option>
        </select></label>}
      {!actualMode && <div className="op-source07b-options">
        <button type="button" className="op-source07b-choice" onClick={()=>setMode('feishu')}><Link2 size={23}/><strong>{t('source.connectFeishu')}</strong><small>{t('source.feishuChoice')}</small></button>
        <button type="button" className="op-source07b-choice" onClick={()=>setMode('upload')}><FileSpreadsheet size={23}/><strong>{t('source.upload')}</strong><small>{t('source.uploadChoice')}</small></button>
      </div>}
      {actualMode==='feishu' && <>
        {!state?.feishu?.configured ? <Alert variant="warning">{t('source.oauthNotConfigured')}</Alert> :
        !state.feishu?.authorized ? <div className="op-source07b-actions"><button type="button" className="op-work-button is-primary" onClick={openFeishu} disabled={busy}><Link2 size={16}/> {t('source.authorizeRead')}</button><span className="op-source07b-note">{t('source.authorizationAccount')}</span></div> :
        <form onSubmit={inspect} className="op-source07b-inline-form">
          <label className="op-source07b-field"><span>{t('source.feishuLink')}</span>
            <input type="url" required value={url} onChange={event=>setUrl(event.target.value)} placeholder="https://…/sheets/…" disabled={busy} maxLength={1800}/></label>
          <button className="op-work-button" type="submit" disabled={busy || !url.trim()}>{t('source.findWorksheets')}</button>
          {setup.replace?.status==='reconnect_required'&&<button type="button" className="op-work-button" onClick={openFeishu} disabled={busy}>{t('source.reauthorizeFeishu')}</button>}
        </form>}
      </>}
      {actualMode==='upload' && !draft && <div className={`op-source07b-drop${over?' is-over':''}`}
        onDragOver={event=>{event.preventDefault();if(!busy) setOver(true)}} onDragLeave={()=>setOver(false)}
        onDrop={event=>{event.preventDefault();setOver(false);if(!busy)void upload(event.dataTransfer.files[0])}}>
        <FolderUp size={25}/><strong>{t('source.dropFile')}</strong>
        <label className="op-source07b-field"><span className="sr-only">{t('source.chooseFile')}</span>
          <input ref={picker} type="file" accept=".xlsx,.csv" disabled={busy} onChange={event=>{void upload(event.currentTarget.files?.[0]); event.currentTarget.value='';}}/></label>
      </div>}
      {draft && <>
        <div className="op-source07b-soft-row">
          <FileSpreadsheet size={17}/><strong className="op-source07b-source-name">{draft.name}</strong>
          {draft.kind==='feishu'&& draft.owner_role && <Badge>{ownerLabel(t,draft.owner_role)}</Badge>}
          {draft.kind==='feishu'&& draft.access && <Badge>{accessLabel(t,draft.access)}</Badge>}
          {actualMode==='upload'&&<button className="op-work-link" type="button" disabled={busy} onClick={resetSelection}>{t('source.chooseAnother')}</button>}
        </div>
        <label className="op-source07b-field"><span>{t('source.worksheet')}</span>
          <select value={sheet} disabled={busy || !draft.sheets.length} onChange={event=>selectSheet(event.target.value)}>
            {!draft.sheets.length&&<option value="">{t('source.noWorksheets')}</option>}
            {draft.sheets.map(tab=><option key={tab.id} value={tab.id} disabled={setup.draft?.draft_id===draft.draft_id && setup.usedSheets?.includes(tab.id)}>{tab.name}</option>)}
          </select></label>
        <label className="op-source07b-field"><span>{t('source.businessUse')}</span>
          <select value={purpose} disabled={busy || Boolean(setup.replace)} onChange={event=>{
            setPurpose(event.target.value as Purpose);setReplaceConfirmed(false);setPreview(undefined);setMapping({});setDirty(false);
          }}>
            <option value="ledger">{t('source.ledgerChoice')}</option><option value="tracker">{t('source.trackerChoice')}</option>
          </select></label>
        {selectedSheet?.suggested_purpose&&<p className="op-source07b-note">{t('source.suggestedGrain',{value:t(descriptions[selectedSheet.suggested_purpose].grain)})}</p>}
        {confirmReplace && occupied && <label className="op-source07d-check"><input type="checkbox" checked={replaceConfirmed} disabled={busy}
          onChange={event=>setReplaceConfirmed(event.target.checked)}/>{t('source.approveReplace',{name:occupied.name})}</label>}
      </>}
      {preview && <>
        <h3>{t('source.previewMapping')}</h3>
        {draft?.kind==='feishu'&&<div className="op-source07b-soft-row">
          <Badge>{ownerLabel(t,preview.owner_role ?? draft.owner_role)}</Badge><Badge>{accessLabel(t,preview.access ?? draft.access)}</Badge>
          <span className="op-source07b-note">{t('source.selectedOnly')}</span>
        </div>}
        <MappingPreview preview={preview} mapping={mapping} dirty={dirty} busy={busy} onChange={next=>{setMapping(next);setDirty(true);}}/>
      </>}
    </div>
    <footer className="op-source07b-footer">
      <button className="op-work-button" type="button" onClick={feishuEnabled&&actualMode?()=>{setMode(undefined);resetSelection();}:onClose} disabled={busy}>{t(feishuEnabled&&actualMode?'source.back':'source.cancel')}</button>
      <div className="op-source07b-actions">
        {draft && !preview && <button className="op-work-button is-primary" type="button" onClick={()=>check(false)} disabled={busy || !sheet}>{t('source.preview')}</button>}
        {preview && <><button className="op-work-button" type="button" onClick={()=>check(true)} disabled={busy}>{t('source.validate')}</button>
          <button type="button" className="op-work-button is-primary" onClick={connect} disabled={busy || dirty || (confirmReplace && !replaceConfirmed) || preview.valid===false || preview.issues.some(issue=>issue.severity==='error')}>
            {t(setup.replace||confirmReplace?'source.confirmReplacement':actualMode==='upload'?'source.import':'source.connect')}</button></>}
        {busy&&<span className="op-source07b-note" role="status">{t('source.working')}</span>}
      </div>
    </footer>
  </Dialog>;
}

type SheetSettings={purpose:Purpose; preview?:Preview; mapping:Mapping; dirty:boolean; error?:unknown};
const freshSettings=(purpose:Purpose):SheetSettings=>({purpose,mapping:{},dirty:false});
const checkedSettings=(purpose:Purpose,preview:Preview):SheetSettings=>({purpose,preview,mapping:preview.mapping,dirty:false});
function isValidated(entry?:SheetSettings):boolean {
  return Boolean(entry?.preview&&entry.preview.valid!==false&&!entry.dirty&&!entry.error&&!entry.preview.issues.some(issue=>issue.severity==='error'));
}

function WorkbookImportDialog({setup,sources,onClose,onImported}:{
  setup:Setup; sources:Source[]; onClose:()=>void; onImported:(added:Source[])=>void;
}) {
  const {locale,t}=useI18n();
  const [draft,setDraft]=useState<Draft>();
  const [selected,setSelected]=useState<string[]>([]);
  const [focus,setFocus]=useState('');
  const [settings,setSettings]=useState<Record<string,SheetSettings>>({});
  const [stage,setStage]=useState<'discover'|'map'>('discover');
  const [busy,setBusy]=useState(false);
  const [over,setOver]=useState(false);
  const [error,setError]=useState<unknown>(null);
  const [changedShape,setChangedShape]=useState(false);
  const [replaceIds,setReplaceIds]=useState<string[]>(setup.replace?[setup.replace.id]:[]);
  const active=useRef(false);
  const siblings=setup.replace?.workbook_id?sources.filter(src=>src.workbook_id===setup.replace?.workbook_id&&local(src.kind)):[];
  const current=settings[focus];
  const sortedSelected=(draft?.sheets??[]).filter(tab=>selected.includes(tab.id));
  async function run(action:()=>Promise<void>) {
    if(active.current)return;
    active.current=true;setBusy(true);setError(null);
    try{await action();}catch(err){setError(err);}finally{active.current=false;setBusy(false);}
  }
  function reset() {
    setDraft(undefined);setSelected([]);setFocus('');setSettings({});setStage('discover');setChangedShape(false);setError(null);
  }
  function upload(file?:File) {
    if(!file)return;
    if(!/\.(?:xlsx|csv)$/i.test(file.name)){setError(new LocalSourceError('source.error.chooseFile'));return;}
    void run(async()=>{
      const result=await request<Draft>(`${api}/upload`,{method:'POST',body:file,headers:{'Content-Type':'application/octet-stream','X-Filename':encodeURIComponent(file.name)}});
      const suitable=result.sheets.filter(tab=>tab.business_suitable??Boolean(tab.suggested_purpose));
      const suggested=suitable.length===1?suitable[0]:result.sheets.length===1?result.sheets[0]:undefined;
      setDraft(result);setSelected(suggested?[suggested.id]:[]);setFocus(suggested?.id??'');
      setSettings(Object.fromEntries(result.sheets.map(tab=>[tab.id,freshSettings(tab.suggested_purpose??setup.purpose??'ledger')])));
      setStage('discover');setChangedShape(false);
    });
  }
  async function readPreview(tab:DiscoveredSheet,purpose:Purpose,mapping?:Mapping,tryReuse=false) {
    const body={draft_id:draft?.draft_id,sheet_id:tab.id,purpose,...(mapping===undefined?{}:{mapping})};
    const old=tryReuse&&replaceIds.length>0 ? sources.find(src=>replaceIds.includes(src.id)&&src.purpose===purpose&&
      (src.sheet_name===tab.name||replaceIds.length===1)) : undefined;
    if(old?.mapping&&mapping===undefined) {
      try{return await postJson<Preview>(`${api}/preview`,{...body,reuse_source_id:old.id});}
      catch(err){if(!(err instanceof ApiError)||err.code!=='mapping_structure_changed')throw err;setChangedShape(true);}
    }
    return postJson<Preview>(`${api}/preview`,body);
  }
  function beginMapping() {
    if(!draft||!sortedSelected.length)return;
    void run(async()=>{
      const checked:Record<string,SheetSettings>={};
      for(const tab of sortedSelected) {
        const entry=settings[tab.id]??freshSettings(tab.suggested_purpose??'ledger');
        if(entry.preview){checked[tab.id]=entry;continue;}
        try{checked[tab.id]=checkedSettings(entry.purpose,await readPreview(tab,entry.purpose,undefined,true));}
        catch(err){checked[tab.id]={...entry,error:err};}
      }
      setSettings(previous=>({...previous,...checked}));
      setFocus(sortedSelected.some(tab=>tab.id===focus)?focus:sortedSelected[0].id);setStage('map');
    });
  }
  function checkFocused(purpose:Purpose,useMapping=false) {
    const tab=sortedSelected.find(item=>item.id===focus);
    if(!tab||!current)return;
    void run(async()=>{
      try{
        const preview=await readPreview(tab,purpose,useMapping?current.mapping:undefined);
        setSettings(prev=>({...prev,[tab.id]:checkedSettings(purpose,preview)}));
      } catch(err) {
        setSettings(prev=>({...prev,[tab.id]:{...(useMapping?current:freshSettings(purpose)),error:err}}));
      }
    });
  }
  function commit() {
    if(!draft||!sortedSelected.length||!sortedSelected.every(tab=>isValidated(settings[tab.id])))return;
    void run(async()=>{
      const body={draft_id:draft.draft_id,sheets:sortedSelected.map(tab=>({sheet_id:tab.id,purpose:settings[tab.id].purpose,mapping:settings[tab.id].mapping})),
        ...(replaceIds.length?{replace_source_ids:replaceIds}:{})};
      const result=await postJson<{sources:Source[];generation:number}>(`${api}/connect-batch`,body);
      onImported(result.sources);
    });
  }
  return <Dialog title={t(setup.replace?'source.replaceTitle':'source.add')}
    note={t(setup.replace?'source.replaceDetail':'source.workbookSteps',{name:setup.replace?.name??''})}
    wide={Boolean(draft)} onClose={onClose} busy={busy}>
    <div className="op-source07b-dialog-main" aria-busy={busy}>
      {Boolean(error)&&<Alert>{sourceErrorMessage(t,error)}</Alert>}
      {!draft&&<div className={`op-source07b-drop${over?' is-over':''}`}
        onDragOver={event=>{event.preventDefault();if(!busy)setOver(true);}} onDragLeave={()=>setOver(false)}
        onDrop={event=>{event.preventDefault();setOver(false);if(!busy)upload(event.dataTransfer.files[0]);}}>
        <FolderUp size={25}/><strong>{t('source.dropFile')}</strong>
        <label className="op-source07b-field"><span className="sr-only">{t('source.chooseFile')}</span>
          <input type="file" accept=".xlsx,.csv" disabled={busy} onChange={event=>{upload(event.currentTarget.files?.[0]);event.currentTarget.value='';}}/>
        </label>
      </div>}
      {draft&&<div className="op-source07b-soft-row"><FileSpreadsheet size={17}/><strong className="op-source07b-source-name">{draft.name}</strong>
        <button className="op-work-link" type="button" disabled={busy} onClick={reset}>{t('source.chooseAnother')}</button></div>}
      {draft&&stage==='discover'&&<>
        <h3>{t('source.chooseWorksheets')}</h3>
        <p className="op-source07b-note">{t('source.chooseWorksheetsDetail')}</p>
        <div className="op-source-core-sheets">{draft.sheets.map(tab=>{
          const suitable=tab.business_suitable??Boolean(tab.suggested_purpose);
          const headers=tab.headers??[];
          return <section className="op-source-core-sheet" key={tab.id}>
            <div className="op-source-core-sheet-top">
              <label className="op-source07d-check"><input aria-label={tab.name} type="checkbox" disabled={busy} checked={selected.includes(tab.id)}
                onChange={event=>setSelected(previous=>event.target.checked?[...previous,tab.id]:previous.filter(id=>id!==tab.id))}/><strong>{tab.name}</strong></label>
              <Badge tone={suitable?'green':'neutral'}>{t(tab.hidden?'source.hiddenSheet':suitable?'source.businessSheet':'source.reviewSheet')}</Badge>
            </div>
            <div className="op-source07b-soft-row">
              {typeof tab.row_count==='number'&&<span className="op-source07b-note">{t('source.rowCount',{count:tab.row_count.toLocaleString(locale)})}</span>}
              {tab.suggested_purpose&&<span className="op-source07b-note">{t('source.suggestedGrain',{value:t(descriptions[tab.suggested_purpose].grain)})}</span>}
              {tab.header_row&&<span className="op-source07b-note">{t('source.detectedHeader',{row:tab.header_row})}</span>}
            </div>
            {headers.length>0&&<details className="op-source-core-extra"><summary>{t('source.headersAndSample')}</summary>
              <div className="op-source07b-table" tabIndex={0}><table aria-label={`${t('source.spreadsheetPreview')}: ${tab.name}`}>
                <thead><tr>{headers.map((header,index)=><th scope="col" key={index}>{header||t('source.column',{column:index+1})}</th>)}</tr></thead>
                <tbody>{(tab.sample_rows??[]).map((row,index)=><tr key={index}>{headers.map((_,col)=><td key={col}>{visibleCell(row[col])}</td>)}</tr>)}</tbody>
              </table></div>
              {!tab.sample_rows?.length&&<p className="op-source07b-note">{t('source.noSampleRows')}</p>}
            </details>}
          </section>;
        })}</div>
        {siblings.length>1&&<details className="op-source-core-extra"><summary>{t('source.replaceSelection')}</summary>
          {siblings.map(source=><label className="op-source07d-check" key={source.id}>
            <input type="checkbox" disabled={source.id===setup.replace?.id||busy} checked={replaceIds.includes(source.id)}
              onChange={event=>setReplaceIds(prev=>event.target.checked?[...prev,source.id]:prev.filter(id=>id!==source.id))}/>
              {source.sheet_name??source.name}
          </label>)}
        </details>}
      </>}
      {draft&&stage==='map'&&<>
        <nav className="op-source-core-nav" aria-label={t('source.selectedWorksheets')}>
          {sortedSelected.map(tab=><button className="op-work-button" type="button" key={tab.id} disabled={busy}
            aria-pressed={focus===tab.id} aria-description={isValidated(settings[tab.id])?t('source.checked'):undefined} onClick={()=>setFocus(tab.id)}>{tab.name}{isValidated(settings[tab.id])&&<ShieldCheck size={14} aria-hidden/>}</button>)}
        </nav>
        <h3>{t('source.previewMapping')}</h3>
        {changedShape&&<Alert variant="warning">{t('source.api.mapping_structure_changed')}</Alert>}
        {current&&<>
          {Boolean(current.error)&&<Alert>{sourceErrorMessage(t,current.error)}</Alert>}
          <label className="op-source07b-field"><span>{t('source.businessUse')}</span>
            <select value={current.purpose} disabled={busy} onChange={event=>checkFocused(event.currentTarget.value as Purpose)}>
              <option value="ledger">{t('source.ledgerChoice')}</option><option value="tracker">{t('source.trackerChoice')}</option>
            </select>
          </label>
          {current.preview&&<MappingPreview preview={current.preview} mapping={current.mapping} busy={busy} dirty={current.dirty}
            allowCustom onChange={mapping=>setSettings(previous=>({...previous,[focus]:{...current,mapping,dirty:true,error:undefined}}))}/>}
        </>}
      </>}
    </div>
    <footer className="op-source07b-footer">
      <button type="button" className="op-work-button" disabled={busy} onClick={stage==='map'?()=>setStage('discover'):onClose}>
        {t(stage==='map'?'source.back':'source.cancel')}</button>
      <div className="op-source07b-actions">
        {draft&&stage==='discover'&&<button type="button" className="op-work-button is-primary" disabled={busy||!selected.length} onClick={beginMapping}>
          {t(selected.length>1?'source.previewSelected':'source.preview')}</button>}
        {stage==='map'&&<>
          <button type="button" className="op-work-button" disabled={busy||!current} onClick={()=>current&&checkFocused(current.purpose,Boolean(current.preview))}>
            {t('source.validate')}</button>
          <button type="button" className="op-work-button is-primary" disabled={busy||!selected.length||!sortedSelected.every(tab=>isValidated(settings[tab.id]))} onClick={commit}>
            {t(setup.replace?'source.confirmReplacement':selected.length===1?'source.import':'source.importWorksheets',{count:selected.length})}</button>
        </>}
        {busy&&<span className="op-source07b-note" role="status">{t('source.working')}</span>}
      </div>
    </footer>
  </Dialog>;
}

const localFields:Record<Purpose,readonly [string,SourceKey][]> = {
  ledger:[['contract_number','source.field.contract_editor'],['contract_or_invoice_number','source.field.contract_or_invoice_number'],['invoice_number','source.field.invoice_number'],['loading_number','source.field.loading_number'],['sku','source.field.sku'],['product_name','source.field.product_name'],['quantity','source.field.quantity'],['quantity_unit','source.field.unit_editor'],['store','source.field.store_editor'],['ledger_container_number','source.field.container_number'],['ledger_original_eta','source.field.ledger_original_eta'],['ledger_latest_eta','source.field.ledger_latest_eta']],
  tracker:[['container_number','source.field.container_number'],['contract_number','source.field.contract_editor'],['contract_or_invoice_number','source.field.contract_or_invoice_number'],['invoice_number','source.field.invoice_number'],['loading_number','source.field.loading_number'],['store','source.field.store_editor'],['carrier','source.field.carrier'],['vessel','source.field.vessel'],['voyage_number','source.field.voyage_number'],['pol','source.field.pol_editor'],['pod','source.field.pod_editor'],['transport_status','source.field.transport_status'],['eta','source.field.eta'],['data_updated_at','source.field.updated_editor']],
};
function LocalEditor({source,onClose,onSaved}:{source:Source;onClose:()=>void;onSaved:()=>void}) {
  const {t}=useI18n();
  const [mode,setMode] = useState<'update'|'add'>('update');
  const firstRow = (source.header_row ?? 1) + 1;
  const [row,setRow] = useState(String(firstRow));
  const [values,setValues] = useState<Record<string,string>>({});
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState<unknown>(null);
  const fallback = new Map(localFields[source.purpose]);
  const keys = source.mapping ? Object.keys(source.mapping).filter(key=>!key.startsWith('custom_')) : [...fallback.keys()];
  const fields = keys.map(key=>[key,fallback.has(key)?t(fallback.get(key)!):sourceFieldLabel(t,key)] as const);
  const [opt,setOpt] = useState(fields[0]?.[0] ?? '');
  const [value,setValue] = useState('');
  async function submit(event:FormEvent) {
    event.preventDefault();
    if(busy)return;
    const rowNumber=Number(row);
    if(mode==='update'&&(!Number.isInteger(rowNumber)||rowNumber<firstRow)) return;
    const operation:Operation = mode==='update' ? {action:'update',source_row:rowNumber,values:{[opt]:value}} :
      {action:'add',values:Object.fromEntries(Object.entries(values).filter(([,text])=>text.trim()))};
    if(!Object.keys(operation.values).length)return;
    setBusy(true);setError(null);
    try {await postJson(sourcePath(source.id)+'/edit',{operations:[operation]});onSaved();}
    catch(e){setError(e);}
    finally{setBusy(false);}
  }
  return <Dialog title={t('source.editTitle')} note={t('source.editDetail')} onClose={onClose} busy={busy}>
    <form onSubmit={event=>void submit(event)}>
      <div className="op-source07b-dialog-main">
        {Boolean(error)&&<Alert>{sourceErrorMessage(t,error)}</Alert>}
        <label className="op-source07b-field"><span>{t('source.operation')}</span><select value={mode} disabled={busy} onChange={event=>setMode(event.currentTarget.value as 'update'|'add')}><option value="update">{t('source.updateField')}</option><option value="add">{t('source.addRecord')}</option></select></label>
        {mode==='update'?<>
          <label className="op-source07b-field"><span>{t('source.editRow',{row:firstRow-1})}</span><input required type="number" min={firstRow} value={row} disabled={busy} onChange={event=>setRow(event.target.value)}/></label>
          <div className="op-source07b-grid">
            <label className="op-source07b-field"><span>{t('source.field')}</span><select value={opt} disabled={busy} onChange={event=>setOpt(event.target.value)}>{fields.map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></label>
            <label className="op-source07b-field"><span>{t('source.newValue')}</span><input value={value} disabled={busy} onChange={event=>setValue(event.target.value)} maxLength={500}/></label>
          </div>
        </>:<div className="op-source07b-grid">{fields.map(([key,label])=><label className="op-source07b-field" key={key}><span>{label}</span>
          <input value={values[key] ?? ''} disabled={busy} onChange={event=>{const text=event.currentTarget.value;setValues(current=>({...current,[key]:text}));}} maxLength={500}/>
        </label>)}</div>}
      </div>
      <footer className="op-source07b-footer end"><button type="button" className="op-work-button" onClick={onClose} disabled={busy}>{t('source.cancel')}</button><button type="submit" className="op-work-button is-primary" disabled={busy || (mode==='update' && !opt) || (mode==='add' && !Object.values(values).some(v=>v.trim()))}>{t('source.saveVersion')}</button></footer>
    </form>
  </Dialog>;
}

function FilterExport({source,onClose}:{source:Source;onClose:()=>void}) {
  const {t}=useI18n();
  const [selection,setSelection]=useState(''),[format,setFormat]=useState<'csv'|'xlsx'>(source.kind==='csv'?'csv':'xlsx');
  const [busy,setBusy]=useState(false),[error,setError]=useState<unknown>(null);
  function rows() {
    const included=new Set<number>();
    for(const token of selection.split(/[,，]/)) {
      const match=token.trim().match(/^(\d{1,6})(?:\s*[-–]\s*(\d{1,6}))?$/);
      if(!match)throw new LocalSourceError('source.error.rowRange');
      const start=Number(match[1]),end=match[2]?Number(match[2]):start;
      if(start<=(source.header_row ?? 1)||end<start||end-start>=5000)throw new LocalSourceError('source.error.rowLimit');
      for(let row=start;row<=end;row++){
        included.add(row);
        if(included.size>5000)throw new LocalSourceError('source.error.maxRows');
      }
    }
    return Array.from(included);
  }
  async function submit(event:FormEvent) {
    event.preventDefault(); if(busy)return;
    setBusy(true);setError(null);
    try {
      const response=await fetch(sourcePath(source.id)+'/filtered-download',{method:'POST',
        body:JSON.stringify({source_rows:rows(),format}),headers:{'Content-Type':'application/json'},credentials:'same-origin',cache:'no-store'});
      if(!response.ok){
        const problem=await response.json().catch(()=>null);
        throw (problem?.error?.code ? new ApiError('',problem.error.code,response.status) : new LocalSourceError('source.error.exportFailed'));
      }
      const media=response.headers.get('content-type')?.split(';')[0];
      if(media!== (format==='csv'?'text/csv':'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')) throw new LocalSourceError('source.error.downloadFormat');
      const url=URL.createObjectURL(await response.blob());
      const anchor=document.createElement('a');anchor.href=url;anchor.download='oceanpilot-filtered.'+format;
      document.body.append(anchor);anchor.click();anchor.remove();window.setTimeout(()=>URL.revokeObjectURL(url),1000);
      onClose();
    } catch(e){setError(e);} finally{setBusy(false);}
  }
  return <Dialog title={t('source.exportTitle')} note={t('source.exportDetail')} onClose={onClose} busy={busy}>
    <form onSubmit={event=>void submit(event)}>
      <div className="op-source07b-dialog-main">
        {Boolean(error)&&<Alert>{sourceErrorMessage(t,error)}</Alert>}
        <label className="op-source07b-field"><span>{t('source.exportRows',{row:source.header_row ?? 1})}</span><input required value={selection} maxLength={600} onChange={e=>setSelection(e.currentTarget.value)} placeholder="2, 4–8" disabled={busy}/></label>
        <label className="op-source07b-field"><span>{t('source.exportFormat')}</span><select value={format} disabled={busy} onChange={e=>setFormat(e.currentTarget.value as 'csv'|'xlsx')}><option value="csv">CSV</option><option value="xlsx">XLSX</option></select></label>
      </div>
      <footer className="op-source07b-footer end"><button type="button" className="op-work-button" onClick={onClose} disabled={busy}>{t('source.cancel')}</button><button type="submit" className="op-work-button is-primary" disabled={busy||!selection.trim()}>{t('source.downloadSelected')}</button></footer>
    </form>
  </Dialog>;
}

function ManualFeishuProposal({source,onClose,onProposal}:{source:Source;onClose:()=>void;onProposal:(value:WriteProposal)=>void}) {
  const {t}=useI18n();
  const [selected,setSelected]=useState<'eta'|'transport_status'>('eta'), [number,setNumber]=useState(''), [value,setValue]=useState('');
  const [busy,setBusy]=useState(false), [error,setError]=useState<unknown>(null);
  async function submit(event:FormEvent) {
    event.preventDefault(); if(busy)return;
    setBusy(true);setError(null);
    try {
      const result=await postJson<WriteProposal|{proposal:WriteProposal}>(`${api}/feishu/propose`,{source_id:source.id,container_number:number.trim(),field:selected,value:value.trim()});
      onProposal('proposal' in result ? result.proposal : result);
    } catch(e){setError(e);} finally{setBusy(false);}
  }
  return <Dialog title={t('source.proposeTitle')} note={t('source.proposeDetail')} onClose={onClose} busy={busy}>
    <form onSubmit={event=>void submit(event)}>
      <div className="op-source07b-dialog-main">
        {Boolean(error)&&<Alert>{sourceErrorMessage(t,error)}</Alert>}
        <label className="op-source07b-field"><span>{t('source.field.container_number')}</span><input required value={number} maxLength={30} onChange={e=>setNumber(e.currentTarget.value)}/></label>
        <label className="op-source07b-field"><span>{t('source.field')}</span><select value={selected} onChange={e=>setSelected(e.currentTarget.value as 'eta'|'transport_status')}><option value="eta">{t('source.field.eta')}</option><option value="transport_status">{t('source.field.transport_status')}</option></select></label>
        <label className="op-source07b-field"><span>{t('source.manualValue')}</span><input required value={value} maxLength={120} onChange={e=>setValue(e.currentTarget.value)}/></label>
      </div>
      <footer className="op-source07b-footer end"><button type="button" className="op-work-button" onClick={onClose} disabled={busy}>{t('source.cancel')}</button><button type="submit" className="op-work-button is-primary" disabled={busy||!number.trim()||!value.trim()}>{t('source.reviewProposal')}</button></footer>
    </form>
  </Dialog>;
}

export function DataSources07B({onSourceChanged,onProposal}:{onSourceChanged?:()=>void;onProposal?:(proposal:WriteProposal)=>void}) {
  const {locale,t}=useI18n();
  const [data,setData] = useState<DataState>();
  const [error,setError] = useState<unknown>(null);
  const [message,setMessage] = useState<SourceNotice|null>(null);
  const [busy,setBusy] = useState(false);
  const [setup,setSetup] = useState<Setup>();
  const [remaining,setRemaining] = useState<Setup>();
  const [editor,setEditor] = useState<Source>();
  const [filterSource,setFilterSource] = useState<Source>();
  const [propose,setPropose] = useState<Source>();
  const [disconnect,setDisconnect] = useState<Source>();
  const active=useRef(false);
  async function reload(signal?:AbortSignal) {
    const result=await request<DataState>(api,{signal});
    if(!signal?.aborted)setData(result);
    return result;
  }
  useEffect(()=>{
    const controller=new AbortController();
    void reload(controller.signal).then(result=>{
      if(controller.signal.aborted)return;
      const query=new URLSearchParams(location.search);
      if(!query.has('sources'))return;
      const enabled=supportsFeishu(result);
      if(enabled&&query.get('oauth')==='denied')setError(new LocalSourceError('source.error.oauthDenied'));
      try {
        const role=sessionStorage.getItem(oauthReturn);
        sessionStorage.removeItem(oauthReturn);
        if(enabled&&(role==='ledger'||role==='tracker'))setSetup({purpose:role,mode:'feishu'});
      } catch { /* system does not depend on browser storage */ }
      query.delete('sources');query.delete('oauth');
      history.replaceState(history.state,'',location.pathname+(query.size?'?'+query.toString():'')+location.hash);
    }).catch(e=>{if(!controller.signal.aborted)setError(e);});
    return ()=>controller.abort();
  },[]);
  async function run(task:()=>Promise<unknown>,success:SourceKey,changed=true) {
    if(active.current)return;
    active.current=true;setBusy(true);setError(null);setMessage(null);
    try {await task();setMessage({key:success});if(changed)onSourceChanged?.();await reload();}
    catch(e){setError(e);}
    finally {active.current=false;setBusy(false);}
  }
  const feishuEnabled=supportsFeishu(data);
  const cards=(['ledger','tracker'] as const).flatMap<{purpose:Purpose;source?:Source}>(purpose=>{
    const matches=(data?.sources??[]).filter(source=>source.purpose===purpose&&(local(source.kind)||(feishuEnabled&&source.kind==='feishu')));
    return matches.length?matches.map(source=>({purpose,source})): [{purpose,source:undefined}];
  });
  const localSources=(data?.sources??[]).filter(source=>local(source.kind));
  const demoSources=(data?.sources ?? []).filter(source=>source.kind==='demo' && source.active!==false);
  return <section className="op-workspace">
    <header className="op-work-heading"><div className="op-work-heading-copy">
      <h1>{t('source.title')}</h1><p>{t(feishuEnabled?'source.detail':'source.localDetail')}</p></div>
      <div className="op-work-heading-actions"><button type="button" className="op-work-button is-primary" onClick={()=>setSetup(feishuEnabled?{}:{mode:'upload'})} disabled={busy||!data}><Plus size={17}/>{t(feishuEnabled?'source.add':'source.upload')}</button></div></header>
    {Boolean(error)&&<Alert>{sourceErrorMessage(t,error)}
      {!data&&<button type="button" className="op-work-button" disabled={busy} onClick={()=>void run(reload,'source.refreshed',false)}>{t('common.retry')}</button>}
    </Alert>}{message&&<p className="op-source07b-success" role="status">{t(message.key,message.vars)}</p>}
    {data?.demo_enabled&&<Alert variant="warning">{t('source.demoActive')}</Alert>}
    {remaining&&<div className="op-source07b-soft-row"><button type="button" className="op-work-button" disabled={busy}
      onClick={()=>setSetup(remaining)}><Plus size={15}/>{t('source.importAnotherSheet')}</button>
      <span className="op-source07b-note">{remaining.draft?.name}</span></div>}
    <div className="op-source07b-summary">
      {cards.map(({purpose,source})=>{
        const item=descriptions[purpose], Icon=purpose==='ledger'?Database:FileSpreadsheet;
        const state=t(source ? local(source.kind)&&source.status==='connected'?'source.imported':statuses[source.status] ?? 'source.unavailable'
          : data ? (feishuEnabled?'source.notConnected':'source.notImported') : error ? 'source.unavailable' : 'source.checking');
        return <article className="op-work-panel op-source07b-card" key={source?.id??purpose} aria-label={t(item.title)}>
          <div className="source-identity"><div className="op-work-source-top"><span className="op-work-source-icon"><Icon size={20}/></span>
            <div className="op-source07b-soft-row">{source?.active===false&&<Badge tone="amber">{t('source.pausedInDemo')}</Badge>}<Badge tone={source?.status==='connected' || source?.status==='ready' ? 'green' : source?.status==='error' ? 'red' : 'neutral'}>{state}</Badge></div></div>
          <div><h2>{t(item.title)}</h2><span className="op-work-source-sub">{t(item.grain)}</span></div>
          <p>{t(item.detail)}</p></div>
          {source ? <div className="source-file">
            <dl className="op-source07b-meta">
              <dt>{t('source.name')}</dt><dd className="op-source07b-source-name">{source.name}</dd>
              <dt>{t('source.kind')}</dt><dd>{t(kindNames[source.kind])}</dd>
              {source.sheet_name&&<><dt>{t('source.worksheet')}</dt><dd>{source.sheet_name}</dd></>}
              {source.kind==='feishu'&&<><dt>{t('source.feishuRole')}</dt><dd>{ownerLabel(t,source.owner_role)}</dd></>}
              <dt>{t('source.access')}</dt><dd>{accessLabel(t,source.access)}</dd>
              <dt>{t(local(source.kind)?'source.lastImport':'source.connected')}</dt><dd>{sourceTimestamp(locale,source.connected_at)}</dd>
              {(!local(source.kind)||source.last_sync_at!==source.connected_at)&&<><dt>{t(local(source.kind)?'source.lastUpdate':'source.lastSync')}</dt><dd>{sourceTimestamp(locale,source.last_sync_at)}</dd></>}
              {source.revision!==undefined&&<><dt>{t('source.revision')}</dt><dd>{source.revision}</dd></>}
            </dl><Metrics values={source.stats}/>
            {Boolean(source.fields?.length)&&<details className="op-source-core-extra"><summary>{t('source.mappedFields',{count:source.fields?.length??0})}</summary>
              <div className="op-source-core-fields">{source.fields?.map(field=><div className="op-source-core-field" key={field.key}>
                <span>{sourceFieldLabel(t,field.key)}</span><span>{t('source.columnChoice',{name:field.original_header||t('source.column',{column:field.column+1}),column:field.column+1})}</span>
                <Badge tone={field.status==='available'?'green':'neutral'}>{t(field.status==='available'?'source.fieldAvailable':'source.fieldEmpty')}</Badge>
              </div>)}</div>
            </details>}
            {Boolean(source.issues?.length)&&<details className="op-source-core-extra"><summary>{t('source.importIssues',{count:source.issues?.length??0})}</summary>
              <ul className="op-source07b-issues">{source.issues?.slice(0,10).map((issue,index)=><li key={index}>{issue.row&&t('source.notices.row',{row:issue.row})}{issueLabel(t,issue)}</li>)}</ul>
              {source.issues&&source.issues.length>10&&<p>{t('source.notices.overflow',{count:source.issues.length-10})}</p>}
            </details>}
            {source.kind!=='demo'&&<div className="op-source07b-actions">
              {!local(source.kind)&&<button type="button" className="op-work-button" disabled={busy} onClick={()=>void run(()=>postJson(sourcePath(source.id)+'/refresh',{}), 'source.refreshed')}><RefreshCw size={15}/>{t('source.refresh')}</button>}
              {source.kind==='feishu'&&source.status==='reconnect_required'&&<button type="button" className="op-work-button" disabled={busy} onClick={()=>setSetup({purpose,replace:source,mode:'feishu'})}>{t('source.reconnectFeishu')}</button>}
              <button type="button" className="op-work-button" disabled={busy} onClick={()=>setSetup({purpose,replace:source,mode:local(source.kind)?'upload':undefined})}>{t('source.replace')}</button>
              <button type="button" className="op-work-button" disabled={busy} onClick={()=>setDisconnect(source)}><Unplug size={15}/>{t(local(source.kind)?'source.remove':'source.disconnect')}</button>
              {source.kind==='feishu'&&source.purpose==='tracker'&&source.active!==false&&isSourceOwner(source.owner_role)&&onProposal&&<button type="button" className="op-work-button" disabled={busy||!data?.feishu?.write_enabled} onClick={()=>setPropose(source)}><Pencil size={15}/>{t('source.proposeEdit')}</button>}
              {local(source.kind)&&<>
                <button type="button" className="op-work-button" disabled={busy||source.active===false} onClick={()=>setEditor(source)}><Pencil size={15}/>{t('source.edit')}</button>
                <a className="op-work-button" href={sourcePath(source.id)+'/download?format='+source.kind} download><Download size={15}/>{t('source.download')}</a>
                <a className="op-work-link" href={sourcePath(source.id)+'/download?format=csv'} download>CSV</a>
                <a className="op-work-link" href={sourcePath(source.id)+'/download?format=xlsx'} download>XLSX</a>
                <a className="op-work-link" href={sourcePath(source.id)+'/download?original=true&format='+source.kind} download>{t('source.original')}</a>
                <button type="button" className="op-work-link" disabled={busy} onClick={()=>setFilterSource(source)}>{t('source.filteredExport')}</button>
              </>}
            </div>}
          </div>:<div className="op-source07b-actions">
            {feishuEnabled&&<button type="button" className="op-work-button" onClick={()=>setSetup({purpose,mode:'feishu'})} disabled={busy}><Link2 size={15}/>{t('source.connectFeishu')}</button>}
            <button type="button" className="op-work-button" onClick={()=>setSetup({purpose,mode:'upload'})} disabled={busy||!data}><FolderUp size={15}/>{t('source.upload')}</button>
          </div>}
        </article>;
      })}
    </div>
    {data?.validation&&!data.demo_enabled&&localSources.length>0&&<ValidationReport data={data.validation} paired={new Set(localSources.map(src=>src.purpose)).size===2}/>}
    <article className="op-work-panel op-source07b-card op-source07b-demo" aria-label={t('source.demo')}>
      <div><div className="op-source07b-soft-row"><span className="op-work-source-icon"><FlaskConical size={19}/></span><h2>{t('source.demo')}</h2>
        {data&&<Badge tone={data.demo_enabled?'amber':'neutral'}>{t(data.demo_enabled?'source.enabled':'source.off')}</Badge>}</div>
        <p>{t('source.demoDetail')}</p>
        {demoSources.length>0&&<div className="op-source07b-soft-row">{demoSources.map(source=><Badge key={source.id} tone="amber">{t('source.demoBadge',{title:t(descriptions[source.purpose].title),name:source.name === 'OceanPilot Sandbox Demo' ? t('source.demoDefaultName') : source.name})}</Badge>)}</div>}</div>
      <div className="op-source07b-actions"><button type="button" className="op-work-button" disabled={busy||!data} onClick={()=>{
        if(!data)return;
        void run(()=>postJson(`${api}/demo`,{enabled:!data.demo_enabled}),data.demo_enabled?'source.demoDisabled':'source.demoEnabled');
      }}>{t(data?.demo_enabled?'source.disableDemo':'source.enableDemo')}</button></div>
    </article>
    <div className="op-source07b-alert"><ShieldCheck size={18}/><div>{t(feishuEnabled?'source.policy':'source.localPolicy')}</div></div>
    {setup&&(!feishuEnabled||setup.mode==='upload')&&<WorkbookImportDialog setup={setup} sources={localSources} onClose={()=>setSetup(undefined)} onImported={sources=>{
      setSetup(undefined);setRemaining(undefined);setMessage({key:'source.workbookImported',vars:{count:sources.length}});
      onSourceChanged?.();void reload().catch(e=>setError(e));
    }}/>}
    {setup&&feishuEnabled&&setup.mode!=='upload'&&<SetupDialog setup={setup} state={data} onClose={()=>setSetup(undefined)} onConnected={(source,draft,sheet)=>{
      const usedSheets = [...(setup.draft?.draft_id===draft.draft_id ? setup.usedSheets??[] : []),sheet];
      setRemaining(local(source.kind) && usedSheets.length<2 && draft.sheets.some(tab=>!usedSheets.includes(tab.id))
        ? {mode:'upload',draft,usedSheets,purpose:source.purpose==='ledger'?'tracker':'ledger'} : undefined);
      setSetup(undefined);setMessage({key:local(source.kind)?'source.importedNotice':'source.connectedNotice',vars:{name:source.name}});
      onSourceChanged?.();void reload().catch(e=>setError(e));
    }}/>}
    {filterSource&&<FilterExport source={filterSource} onClose={()=>setFilterSource(undefined)}/>}
    {feishuEnabled&&propose&&onProposal&&<ManualFeishuProposal source={propose} onClose={()=>setPropose(undefined)} onProposal={value=>{setPropose(undefined);onProposal(value);}}/>}
    {editor&&<LocalEditor source={editor} onClose={()=>setEditor(undefined)} onSaved={()=>{
      setEditor(undefined);setMessage({key:'source.newVersionNotice'});onSourceChanged?.();void reload().catch(e=>setError(e));
    }}/>}
    {disconnect&&<Dialog title={t(local(disconnect.kind)?'source.removeTitle':'source.disconnectTitle')} note={t(local(disconnect.kind)?'source.removeDetail':'source.disconnectDetail',{name:disconnect.name,purpose:t(descriptions[disconnect.purpose].title)})} onClose={()=>setDisconnect(undefined)} busy={busy}>
      <footer className="op-source07b-footer end">
        <button type="button" className="op-work-button" disabled={busy} onClick={()=>setDisconnect(undefined)}>{t('source.cancel')}</button>
        <button type="button" className="danger-button" disabled={busy} onClick={()=>void run(async()=>{await request(sourcePath(disconnect.id),{method:'DELETE'});setDisconnect(undefined);setRemaining(undefined);},local(disconnect.kind)?'source.removed':'source.disconnected')}>{t(local(disconnect.kind)?'source.remove':'source.disconnect')}</button>
      </footer>
      {Boolean(error)&&<Alert>{sourceErrorMessage(t,error)}</Alert>}
    </Dialog>}
  </section>;
}

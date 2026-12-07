import { CircleAlert, LockKeyhole, ShieldCheck, X } from 'lucide-react';
import { useEffect, useId, useRef, useState } from 'react';
import { postJson, request } from './api';
import { type Translator, useI18n } from './i18n';
import { accessLabel, beginFeishuAuthorization, isSourceOwner, ownerLabel, sourceErrorMessage, sourceFieldLabel, sourceTimestamp, visibleCell } from './DataSources07B';

const proposals = '/api/data-sources/proposals';
const continuationKey = 'oceanpilot:one-time-proposal';
type Cell = string | number | boolean | null;
export type WriteProposal = {
  id:string;
  document_name:string;
  sheet_name:string;
  role:string;
  access:string;
  container_number:string;
  field:string;
  old_value:Cell;
  new_value:Cell;
  data_source:string;
  data_updated_at?:string|null;
  requires_write_authorization?:boolean;
  expires_at?:string|null;
  cell?:string|null;
};
type Decision = {status:string;detail:string;proposal?:WriteProposal};
export function takePendingProposal(): string | null {
  try {const id=sessionStorage.getItem(continuationKey);sessionStorage.removeItem(continuationKey);return id;} catch {return null;}
}
export function retrieveProposal(id:string) {return request<WriteProposal>(`${proposals}/${encodeURIComponent(id)}`);}
export function writeDecisionMessage(t:Translator,status:string,serverDetail='') {
  if(status==='closed') return t('source.write.closed');
  if(status==='cancelled' || status==='canceled') return serverDetail==='Proposal cancelled. No write was performed.'
    ? t('source.write.cancelledAlt') : t('source.write.cancelled');
  if(['written','verified','applied','success'].includes(status)) return t('source.write.written');
  return t('source.write.finished');
}

function proposalDataSource(t:Translator, value:string) {
  if(value==='User-specified value (not Sandbox)') return t('source.write.userValue');
  if(value==='Manual value supplied by user (mock)') return t('source.write.mockUserValue');
  if(value==='Manual value supplied by user') return t('source.write.manualUserValue');
  return value;
}

export function WriteConfirmation07B({proposal,onDone}:{proposal:WriteProposal;onDone:(message:string,status:string)=>void}) {
  const {locale,t}=useI18n();
  const ref=useRef<HTMLDialogElement>(null);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState<unknown>(null);
  const [refresh,setRefresh]=useState(proposal);
  const lock=useRef(false);
  const titleId=useId();
  useEffect(()=>{ref.current?.showModal();return ()=>ref.current?.close()},[]);
  const needsOAuth=Boolean(refresh.requires_write_authorization);
  const knownOwner=isSourceOwner(refresh.role);
  async function authorize() {
    try {sessionStorage.setItem(continuationKey,refresh.id);} catch { /* relaunch from Chat if restoration is unavailable */ }
    try {await beginFeishuAuthorization('write',refresh.id);}
    catch(e){takePendingProposal();throw e;}
  }
  async function decide(decision:'allow'|'cancel') {
    if(lock.current || (decision==='allow' && !knownOwner))return;
    lock.current=true;setBusy(true);setError(null);
    try {
      // Granting the OAuth scope is deliberately not the same as confirming this write.
      if(decision==='allow' && needsOAuth){await authorize();return;}
      const response = await postJson<Decision>(`${proposals}/${encodeURIComponent(refresh.id)}/decision`,{decision});
      if(response.proposal){setRefresh(response.proposal);}
      if(response.status==='authorization_required' || response.status==='write_authorization_required') {
        await authorize();
        return;
      }
      onDone(response.detail,response.status);
    } catch(e){
      if(decision==='cancel') onDone('', 'closed');
      else setError(e);
    }
    finally{lock.current=false;setBusy(false);}
  }
  return <dialog className="op-confirm-dialog" aria-labelledby={titleId} ref={ref}
    onCancel={evt=>{evt.preventDefault();if(!busy)void decide('cancel')}}>
    <header className="op-source07b-dialog-title">
      <div><div className="op-work-kicker"><ShieldCheck size={15}/> {t('source.write.kicker')}</div>
        <h2 id={titleId}>{t('source.write.title')}</h2>
        <p>{t('source.write.detail')}</p></div>
      <button type="button" className="icon-button" aria-label={t('source.write.cancelProposal')} disabled={busy} onClick={()=>void decide('cancel')}><X size={18}/></button>
    </header>
    <div className="op-source07b-dialog-main" aria-busy={busy}>
      <dl className="op-source07b-meta">
        <dt>{t('source.write.document')}</dt><dd>{refresh.document_name}</dd>
        <dt>{t('source.worksheet')}</dt><dd>{refresh.sheet_name}</dd>
        <dt>{t('source.feishuRole')}</dt><dd>{knownOwner?t('source.write.verifiedOwner'):ownerLabel(t,refresh.role)}</dd>
        <dt>{t('source.write.permission')}</dt><dd>{accessLabel(t,refresh.access)}</dd>
        <dt>{t('source.write.container')}</dt><dd>{refresh.container_number}</dd>
        <dt>{t('source.field')}</dt><dd>{sourceFieldLabel(t,refresh.field)}{refresh.cell?` · ${refresh.cell}`:''}</dd>
        <dt>{t('source.write.dataSource')}</dt><dd>{proposalDataSource(t,refresh.data_source)}</dd>
        <dt>{t('source.write.dataUpdated')}</dt><dd>{sourceTimestamp(locale,refresh.data_updated_at)}</dd>
        {refresh.expires_at&&<><dt>{t('source.write.validUntil')}</dt><dd><time dateTime={refresh.expires_at}>{sourceTimestamp(locale,refresh.expires_at)}</time></dd></>}
      </dl>
      <dl className="op-source07b-meta op-confirm-diff">
        <dt>{t('source.write.originalValue')}</dt><dd>{visibleCell(refresh.old_value)}</dd>
        <dt>{t('source.write.proposedValue')}</dt><dd className="op-change-next">{visibleCell(refresh.new_value)}</dd>
      </dl>
      {needsOAuth&&<div className="op-source07b-alert is-warning"><LockKeyhole size={17}/><span>{t('source.write.renewAccess')}</span></div>}
      {!knownOwner&&<div className="op-source07b-alert is-warning"><LockKeyhole size={17}/><span>{t('source.write.ownerBlocked')}</span></div>}
      {Boolean(error)&&<div className="op-source07b-alert is-error" role="alert"><CircleAlert size={17}/><span>{sourceErrorMessage(t,error)}</span></div>}
    </div>
    <footer className="op-source07b-footer end">
      <button type="button" className="op-work-button" disabled={busy} autoFocus onClick={()=>void decide('cancel')}>{t('source.cancel')}</button>
      <button type="button" className="op-work-button is-primary" disabled={busy||!knownOwner} onClick={()=>void decide('allow')}>{t('source.write.allowOnce')}</button>
    </footer>
  </dialog>;
}

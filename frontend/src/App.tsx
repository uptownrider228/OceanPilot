import {
  Activity, ArrowDown, Layers3, Library, ArrowUp, ChevronDown, CircleAlert, Compass, Container, Database,
  FlaskConical, LoaderCircle, Menu, MessageSquare, PanelLeftClose, PanelLeftOpen, Plus, Settings as SettingsIcon,
  Ship, Trash2, X,
} from 'lucide-react';
import { type FormEvent, type KeyboardEvent, useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, errorMessage, postJson, request, supportsFeishu } from './api';
import type { ChatResponse, DataSourceCapabilities, ModelList, SessionDetail, SessionSummary } from './api';
import { Blocks, ResponseText } from './Blocks';
import { Workspaces } from './Workspaces';
import { retrieveProposal, takePendingProposal, WriteConfirmation07B, writeDecisionMessage } from './WriteConfirmation07B';
import type { WriteProposal } from './WriteConfirmation07B';
import { useI18n, type Locale } from './i18n';
import { WelcomeBrandAnimation, type WelcomePlayback } from './WelcomeBrandAnimation';

type Page = 'chat' | 'shipments' | 'vessels' | 'monitoring' | 'sources' | 'settings';
type Pending = { sessionId: string | null; message: string; turnCount: number };
const getSession = (id: string) => `/api/sessions/${encodeURIComponent(id)}`;
const navigation = [
  {page:'shipments',icon:Container}, {page:'vessels',icon:Ship},
  {page:'monitoring',icon:Activity}, {page:'sources',icon:Database},
] as const;
const suggestions = [
  {key:'locate',icon:Compass}, {key:'cargo',icon:Container}, {key:'arrival',icon:Activity},
] as const;

function BrandMark() {
  return <img className="pilot-mark" src={`${import.meta.env.BASE_URL}oceanpilot.svg`} alt="" aria-hidden="true" draggable={false}/>;
}

export function App() {
  const {locale,setLocale,t} = useI18n();
  const [page,setPage] = useState<Page>(()=>new URLSearchParams(window.location.search).has('sources')?'sources':'chat');
  const [welcomeRun,setWelcomeRun] = useState<WelcomePlayback>({sequence:0,startedAt:null,finished:false});
  const [collapsed,setCollapsed] = useState(true);
  const [libraryOpen,setLibraryOpen] = useState(true);
  const [mobileOpen,setMobileOpen] = useState(false);
  const [models,setModels] = useState<ModelList | null>(null);
  const [backendError,setBackendError] = useState<{error:unknown} | null>(null);
  const [sessions,setSessions] = useState<SessionSummary[]>([]);
  const [active,setActive] = useState<SessionDetail | null>(null);
  const [selected,setSelected] = useState('');
  const [draft,setDraft] = useState('');
  const [failure,setFailure] = useState<{error:unknown} | null>(null);
  const [notice,setNotice] = useState<{error:unknown} | null>(null);
  const [sourceNotice,setSourceNotice] = useState<{message:string;status:string} | null>(null);
  const [proposal,setProposal] = useState<WriteProposal>();
  const [feishuEnabled,setFeishuEnabled] = useState(false);
  const [loadingSession,setLoadingSession] = useState(false);
  const [pending,setPending] = useState<Pending | null>(null);
  const [rich,setRich] = useState<Record<string, Record<string, ChatResponse>>>({});
  const [deleteTarget,setDeleteTarget] = useState<SessionSummary | null>(null);
  const [deleting,setDeleting] = useState(false);
  const [retryVersion,setRetryVersion] = useState(0);
  const [awayFromBottom,setAwayFromBottom] = useState(false);
  const textarea = useRef<HTMLTextAreaElement>(null);
  const viewport = useRef<HTMLDivElement>(null);
  const newest = useRef<HTMLDivElement>(null);
  const openVersion = useRef(0);
  const sourceVersion = useRef(0);
  const listRequest = useRef(0);
  const sending = useRef(false);
  const activeId = useRef<string | null>(null);
  const pendingId = useRef<string | null>(null);
  const deleteDialog = useRef<HTMLDialogElement>(null);

  const menuTrigger = useRef<HTMLButtonElement>(null);
  const drawerClose = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!mobileOpen) return;
    drawerClose.current?.focus();
    const compact = window.matchMedia('(max-width: 760px)');
    const onResize = () => { if (!compact.matches) setMobileOpen(false); };
    compact.addEventListener('change', onResize);
    return () => {
      compact.removeEventListener('change', onResize);
      if (compact.matches) menuTrigger.current?.focus();
    };
  }, [mobileOpen]);

  async function refreshSessions(signal?: AbortSignal) {
    const version = ++listRequest.current;
    const result = await request<{sessions: SessionSummary[]}>('/api/sessions',{signal});
    if (version === listRequest.current && !signal?.aborted) setSessions(result.sessions);
  }
  useEffect(() => {
    const controller = new AbortController();
    request<ModelList>('/api/models',{signal:controller.signal}).then(result => {
      setModels(result); setBackendError(null);
      setSelected(previous => result.models.some(model => model.id === previous) ? previous : result.default_model_id);
      void refreshSessions(controller.signal).catch(error => {
        if (!controller.signal.aborted) setNotice({error});
      });
    }).catch(error => { if (!controller.signal.aborted) { setModels(null); setBackendError({error}); } });
    return () => controller.abort();
  }, [retryVersion]);
  useEffect(()=>{
    const controller = new AbortController();
    void request<DataSourceCapabilities>('/api/data-sources', {signal:controller.signal}).then(capabilities=>{
      if(controller.signal.aborted)return;
      const enabled = supportsFeishu(capabilities);
      setFeishuEnabled(enabled);
      const pending = takePendingProposal();
      if(enabled && pending) void retrieveProposal(pending).then(value=>{
        if(!controller.signal.aborted)setProposal(value);
      }).catch(error=>{if(!controller.signal.aborted)setNotice({error});});
    }).catch(()=>{/* Source capability remains disabled until verified. */});
    return ()=>controller.abort();
  },[]);
  function onSourceChanged() {
    sourceVersion.current+=1;openVersion.current+=1;
    activeId.current=null;setActive(null);setRich({});setDraft('');setFailure(null);setLoadingSession(false);
    setSessions([]);setProposal(undefined);setSourceNotice(null);
    void refreshSessions().catch(()=>{});
  }
  function finishProposal(message:string,status:string) {
    setProposal(undefined);
    if(status==='written' || status==='verified' || status==='applied' || status==='success') onSourceChanged();
    setSourceNotice({message,status});
  }
  useEffect(() => {
    if (textarea.current) {
      textarea.current.style.height = 'auto';
      textarea.current.style.height = `${Math.min(150, textarea.current.scrollHeight)}px`;
    }
  }, [draft, page, active?.id]);
  const activePending = Boolean(pending && pending.sessionId === (active?.id ?? null) &&
    (!active || active.turns.length === pending.turnCount));
  const turnCount = active?.turns.length ?? 0;
  useEffect(() => {
    if (page === 'chat' && newest.current) newest.current.scrollIntoView({block:'start'});
  }, [active?.id, activePending, page, turnCount]);
  useEffect(() => {
    if (deleteTarget && !deleteDialog.current?.open) deleteDialog.current?.showModal();
    if (!deleteTarget && deleteDialog.current?.open) deleteDialog.current.close();
  }, [deleteTarget]);

  const startWelcome = useCallback((sequence:number, startedAt:number) => {
    setWelcomeRun(run => run.sequence === sequence && run.startedAt === null && !run.finished ? {...run,startedAt} : run);
  },[]);
  const finishWelcome = useCallback((sequence:number) => {
    setWelcomeRun(run => run.sequence === sequence && !run.finished ? {...run,finished:true} : run);
  },[]);

  function navigate(next: Page) {
    setPage(next);
    setMobileOpen(false);
  }
  function newChat(replayWelcome = false) {
    if (sending.current && pendingId.current === null) return;
    if (replayWelcome) setWelcomeRun(run => ({sequence:run.sequence + 1,startedAt:null,finished:false}));
    openVersion.current += 1;
    activeId.current = null; setActive(null); setDraft(''); setFailure(null); setLoadingSession(false);
    setSelected(models?.default_model_id ?? '');
    navigate('chat');
    window.requestAnimationFrame(() => textarea.current?.focus());
  }
  async function openSession(id: string) {
    const version = ++openVersion.current;
    activeId.current = id; setActive(null); setLoadingSession(true); setDraft(''); setFailure(null);
    navigate('chat');
    try {
      const data = await request<SessionDetail>(getSession(id));
      if (version !== openVersion.current) return;
      setActive(data); setSelected(data.model_id);
    } catch (error) {
      if (version !== openVersion.current) return;
      activeId.current = null; setFailure({error});
      if (error instanceof ApiError && error.status === 404) void refreshSessions().catch(() => {});
    } finally { if (version === openVersion.current) setLoadingSession(false); }
  }
  async function deleteSession(event: FormEvent) {
    event.preventDefault();
    if (!deleteTarget || deleting) return;
    setDeleting(true); setNotice(null);
    const id = deleteTarget.id;
    try {
      await request<void>(getSession(id), {method:'DELETE'});
      setSessions(list => list.filter(session => session.id !== id));
      setRich(entries => {const next = {...entries}; delete next[id]; return next;});
      if (activeId.current === id) newChat();
    } catch(error) { setNotice({error}); }
    finally { setDeleting(false); setDeleteTarget(null); }
  }
  async function send(raw: string) {
    const message = raw.trim();
    if (!message || message.length > 3000 || sending.current || loadingSession || !models) return;
    sending.current = true;
    finishWelcome(welcomeRun.sequence);
    const viewVersion = openVersion.current;
    const currentSource = sourceVersion.current;
    const model = selected || models.default_model_id;
    let session = active;
    pendingId.current = session?.id ?? null;
    setFailure(null); setDraft('');
    setPending({sessionId:pendingId.current,message,turnCount:session?.turn_count ?? 0});
    try {
      if (!session) {
        const title = [...message.replace(/\s+/g, ' ')].slice(0, 72).join('');
        session = await postJson<SessionDetail>('/api/sessions', {model_id:model,title});
        if (currentSource !== sourceVersion.current) return;
        pendingId.current = session.id;
        if (openVersion.current === viewVersion) { activeId.current = session.id; setActive(session); }
        setPending({sessionId:session.id,message,turnCount:0});
      }
      const id = session.id;
      const response = await postJson<ChatResponse>('/api/chat', {session_id:id,message,model_id:model});
      if (currentSource !== sourceVersion.current) return;
      if(feishuEnabled&&response.proposal){setProposal(response.proposal);setSourceNotice(null);}
      const updated = await request<SessionDetail>(getSession(id)).catch(() => null);
      if (currentSource !== sourceVersion.current) return;
      const timestamp = new Date().toISOString();
      const final = updated ?? {...session, model_id:response.model_id, updated_at:timestamp,
        turn_count:session.turn_count + 1, turns:[...session.turns, {prompt:message,response:response.text,
          status:response.status, model_id:response.model_id, created_at:timestamp}]};
      const lastTurn = final.turns.at(-1);
      if (lastTurn) {
        setRich(previous => {
          const kept = Object.fromEntries(final.turns
            .filter(turn => previous[id]?.[turn.created_at])
            .map(turn => [turn.created_at, previous[id][turn.created_at]]));
          return {...previous,[id]:{...kept,[lastTurn.created_at]:response}};
        });
      }
      if (activeId.current === id && openVersion.current === viewVersion) {
        setSelected(response.model_id);
        setActive(final);
      } else if (activeId.current === id && updated) {
        // The user navigated away and reopened this session while it was running.
        setActive(updated); setSelected(response.model_id);
      }
    } catch(error) {
      if (currentSource !== sourceVersion.current) return;
      if (openVersion.current === viewVersion || (session && activeId.current === session.id)) {
        setFailure({error}); setDraft(previous => previous || message);
        if (error instanceof ApiError && (error.code === 'session_not_found' || error.code === 'source_changed')) { activeId.current = null; setActive(null); setRich({}); }
      } else { setNotice({error}); }
    } finally {
      sending.current = false; pendingId.current = null; setPending(null);
      void refreshSessions().catch(() => {});
    }
  }
  function onInputKey(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
      event.preventDefault(); void send(draft);
    }
  }
  const history = sessions.filter(session => session.turn_count > 0);
  const disabled = !models || Boolean(pending) || loadingSession;
  const title = page === 'chat' && active?.title ? active.title : t(`nav.${page}`);
  const chatHome = !active?.turns.length && !activePending && !loadingSession;
  const composer = <div className="composer-area">
    {failure && <div className="feedback" role="alert"><CircleAlert size={16}/><span>{errorMessage(failure.error,t)}</span>
      <button className="plain icon-button compact" aria-label={t('common.dismissError')} onClick={() => setFailure(null)}><X size={16}/></button>
    </div>}
    <form className="composer" onSubmit={event => {event.preventDefault(); void send(draft);}}>
      <label className="sr-only" htmlFor="chat-message">{t('chat.ask')}</label>
      <textarea id="chat-message" ref={textarea} value={draft} maxLength={3000} onKeyDown={onInputKey}
        onChange={event => setDraft(event.target.value)} placeholder={t(chatHome ? 'chat.placeholder' : 'chat.followUp')} rows={1}/>
      <div className="composer-tools">
        <button type="button" className="composer-sources" aria-label={t('chat.manageSources')} onClick={() => navigate('sources')} title={t('nav.sources')}><Database size={16}/>{t('nav.sources')}</button>
        <div className="model-picker">
          <Layers3 size={14} aria-hidden="true"/>
          <select aria-label={t('chat.model')} value={selected} disabled={!models || Boolean(pending)}
            onChange={event => setSelected(event.target.value)}>
            {!models && <option value="">{t('chat.modelUnavailable')}</option>}
            {models?.models.map(model => <option key={model.id} value={model.id}>
              {model.id}{model.id === models.default_model_id ? ` · ${t('chat.default')}` : ''}
            </option>)}
          </select>
          <ChevronDown size={13} aria-hidden="true"/>
        </div>
        <button className="send-button" aria-label={t('chat.send')} title={t('chat.sendWithShortcut')} disabled={disabled || !draft.trim()}>
          {activePending ? <LoaderCircle className="spin" size={19}/> : <ArrowUp size={20} strokeWidth={2.3}/>}
        </button>
      </div>
    </form>
    <p className="composer-note"><FlaskConical size={13} aria-hidden="true"/> {t('chat.note')}</p>
  </div>;

  const workspaceNav = (
    <nav className="workspace-nav" aria-label={t('nav.workspaces')}>
          <button className={`nav-item${page === 'chat' ? ' is-active' : ''}`}
            aria-current={page === 'chat' ? 'page' : undefined} aria-label={t('nav.assistant')} title={t('nav.assistant')} onClick={() => navigate('chat')}>
            <MessageSquare size={18}/><span>{t('nav.assistant')}</span></button>
          {navigation.map(({page:key,icon:Icon}) => <button className={`nav-item${page === key ? ' is-active' : ''}`}
            key={key} aria-current={page === key ? 'page' : undefined} onClick={() => navigate(key)} title={t(`nav.${key}`)}><Icon size={18}/><span>{t(`nav.${key}`)}</span></button>)}
        </nav>
  );

  return <div className={`app-shell${collapsed ? ' sidebar-collapsed' : ''}${mobileOpen ? ' mobile-open' : ''}`}>
    {mobileOpen && <button className="nav-scrim" aria-label={t('nav.closeNavigation')} onClick={() => setMobileOpen(false)}/>}
    <aside id="session-sidebar" className="sidebar" onKeyDown={event => {
      if (mobileOpen && event.key === 'Escape') { event.preventDefault(); setMobileOpen(false); }
    }} aria-label={t('nav.workspaceNavigation')}>
      <div className="brand-row">
        <button className="brand" aria-label={t('nav.home')} onClick={()=>newChat()}><BrandMark/><span className="brand-name"><span className="brand-ocean">Ocean</span><span className="brand-pilot">Pilot</span></span></button>
        <button className="icon-button desktop-sidebar-toggle" aria-label={t(collapsed ? 'nav.expandSidebar' : 'nav.collapseSidebar')} aria-expanded={!collapsed} aria-controls="session-sidebar" onClick={() => setCollapsed(!collapsed)}>
          {collapsed ? <PanelLeftOpen size={18}/> : <PanelLeftClose size={18}/>}
        </button>
        <button ref={drawerClose} className="icon-button mobile-sidebar-close" aria-label={t('nav.closeSidebar')} onClick={() => setMobileOpen(false)}><X size={19}/></button>
      </div>
      <div className="sidebar-content">
        <button className="new-chat" onClick={()=>newChat(true)} aria-label={t('nav.chat')} title={t('nav.chat')}>
          <Plus size={19}/><span>{t('nav.chat')}</span></button>
        <section className="recents" aria-label={t('nav.recent')}>
          <button className="library-toggle nav-item" type="button" aria-expanded={libraryOpen && (!collapsed || mobileOpen)} aria-controls="thread-list" title={t('nav.recent')}
            onClick={() => { if (collapsed && !mobileOpen) {setCollapsed(false);setLibraryOpen(true)} else setLibraryOpen(!libraryOpen) }}>
            <Library size={18}/><span>{t('nav.recent')}</span><ChevronDown className="library-chevron" size={14}/></button>
          <div id="thread-list" hidden={!libraryOpen}>
          {!history.length && <p className="no-history">{t('nav.noHistory')}</p>}
          <ul>{history.map(session => <li key={session.id} data-session-id={session.id} className={`recent-item${active?.id === session.id && page === 'chat' ? ' is-active' : ''}`}>
            <button className="recent-open" onClick={() => void openSession(session.id)} title={session.title ?? t('chat.untitled')}>
              <MessageSquare size={15}/><span>{session.title ?? t('chat.untitled')}</span>
            </button>
            <button className="recent-delete icon-button" aria-label={t('chat.deleteNamed',{title:session.title ?? t('chat.untitled')})}
              onClick={() => setDeleteTarget(session)}><Trash2 size={14}/></button>
          </li>)}</ul></div>
        </section>
        {workspaceNav}
      </div>
      <footer className="sidebar-footer">
        <button className={`nav-item${page === 'settings' ? ' is-active' : ''}`} onClick={() => navigate('settings')} title={t('nav.settings')}
          aria-current={page === 'settings' ? 'page' : undefined}><SettingsIcon size={18}/><span>{t('nav.settings')}</span></button>
        <div className="sidebar-meta"><span className="local-dot"/>{t('nav.localWorkspace')}<span className="version">v1.0</span></div>
      </footer>
    </aside>
    <main className={`main-shell page-${page}`} inert={mobileOpen}>
      <header className="topbar">
        <div className="topbar-title">
          <button ref={menuTrigger} className="icon-button mobile-menu" aria-label={t('nav.openSidebar')} aria-expanded={mobileOpen} aria-controls="session-sidebar" onClick={() => setMobileOpen(true)}><Menu size={21}/></button>
          <span className="topbar-crumb">{t('nav.workspace')}</span><span className="crumb-slash" aria-hidden="true">/</span>
          <span className="page-title" title={title}>{title}</span>
        </div>
        <span className="sandbox-pill"><FlaskConical size={14} aria-hidden="true"/> {t('nav.sandbox')}</span>
      </header>
      {notice && <div className="global-notice feedback" role="alert"><CircleAlert size={16}/><span>{errorMessage(notice.error,t)}</span>
        <button className="icon-button compact" aria-label={t('common.dismissNotice')} onClick={() => setNotice(null)}><X size={16}/></button>
      </div>}
      {sourceNotice&&<div className="global-notice op-source07b-alert" role="status"><span>{writeDecisionMessage(t,sourceNotice.status,sourceNotice.message)}</span><button className="icon-button compact" aria-label={t('common.dismissOutcome')} onClick={()=>setSourceNotice(null)}><X size={16}/></button></div>}
      {page !== 'chat' && page !== 'settings' && <div className="workspace-scroll"><Workspaces key={page} page={page} onNavigate={navigate} onSourceChanged={onSourceChanged} onProposal={feishuEnabled ? value=>{setProposal(value);setSourceNotice(null);} : undefined}/></div>}
      {page === 'settings' && <div className="workspace-scroll settings-page">
        <h1>{t('nav.settings')}</h1><p>{t('settings.subtitle')}</p>
        <section className="settings-panel"><h2>{t('settings.language')}</h2>
          <p>{t('settings.languageDescription')}</p>
          <label className="settings-language" htmlFor="interface-language">
            <span>{t('settings.interfaceLanguage')}</span>
            <select id="interface-language" value={locale} onChange={event=>setLocale(event.target.value as Locale)}>
              <option value="zh-CN" lang="zh-CN">简体中文</option>
              <option value="en-US" lang="en-US">English (US)</option>
            </select>
          </label>
        </section>
        <section className="settings-panel"><h2>{t('settings.models')}</h2><p>{t('settings.modelPolicy')}</p>
          <dl><dt>{t('settings.defaultModel')}</dt><dd>{models?.default_model_id ?? t('settings.backendUnavailable')}</dd>
            <dt>{t('settings.availableProfiles')}</dt><dd>{models?.models.map(model => model.id).join(' · ') ?? '—'}</dd></dl>
          <button className="small-button" onClick={() => setRetryVersion(value => value + 1)}>{t('settings.checkBackend')}</button>
          {backendError && <p role="alert">{errorMessage(backendError.error,t)}</p>}
        </section>
        <section className="settings-panel"><h2>{t('settings.privacy')}</h2><p>{t('settings.privacyDescription')}</p>
          <p>{t('settings.transportDescription')}</p></section>
      </div>}
      {page === 'chat' && <div className={`chat-shell${chatHome ? ' chat-home' : ''}`}>
        {backendError && <div className="global-notice feedback" role="alert"><CircleAlert size={17}/><span>{errorMessage(backendError.error,t)}</span>
          <button className="small-button" onClick={() => setRetryVersion(value => value + 1)}>{t('common.retry')}</button></div>}
        {chatHome ? <div className="welcome-scroll"><div className="welcome">
          <div className="search-identity">
            <div className="welcome-brand"><WelcomeBrandAnimation key={welcomeRun.sequence} run={welcomeRun}
              onStart={startWelcome} onFinish={finishWelcome}/></div>
            <span className="search-wordmark" lang="en">OceanPilot</span>
          </div>
          <h1>{t('home.headingLead')}{t('home.headingTail')}</h1>
          {composer}
          <div className="suggestions" aria-label={t('home.actions')}>
            {suggestions.map(({key,icon:Icon}) => <button type="button" key={key}
              title={t(`home.${key}.subtitle`)} onClick={() => {setDraft(t(`home.${key}.prompt`)); textarea.current?.focus();}} className="suggestion">
              <span className="suggestion-icon"><Icon size={17}/></span>
              <span className="suggestion-copy"><strong>{t(`home.${key}.title`)}</strong></span>
            </button>)}
          </div>
        </div></div> : <>
          <div className="chat-viewport" ref={viewport} onScroll={event => {
            const node = event.currentTarget;
            setAwayFromBottom(node.scrollHeight - node.scrollTop - node.clientHeight > 185);
          }}>
            <div className="conversation" aria-label={t('chat.conversation')}>
              {loadingSession && <p className="loading-row" role="status"><LoaderCircle className="spin" size={19}/> {t('chat.opening')}</p>}
              {(active?.turns ?? []).map((turn,index) => {
                const response = active ? rich[active.id]?.[turn.created_at] : undefined;
                const canPage = index === turnCount - 1 && !disabled;
                return <article className="turn" key={`${active?.id}-${turn.created_at}`} ref={index === turnCount - 1 && !activePending ? newest : undefined}>
                  <div className="user-message">{turn.prompt}</div>
                  <div className="assistant-message"><div className="assistant-label"><BrandMark/><strong>OceanPilot</strong><span>{turn.model_id}</span></div>
                    {response?.blocks.length ? <Blocks blocks={response.blocks} onPageProducts={canPage ? () => void send(/[\u3400-\u9fff]/u.test(turn.prompt) ? '下一页' : 'Next page') : undefined}/>
                      : <ResponseText text={turn.response}/>}
                  </div>
                </article>;
              })}
              {activePending && pending && <article className="turn" ref={newest}>
                <div className="user-message">{pending.message}</div>
                <div className="assistant-message"><div role="status" className="loading-row"><LoaderCircle size={19} className="spin"/> {t('chat.checking')}</div></div>
              </article>}
            </div>
          </div>
          <div className="composer-dock">
            {awayFromBottom && <button className="back-to-bottom icon-button" title={t('chat.scrollLatest')} aria-label={t('chat.scrollLatest')}
              onClick={() => viewport.current?.scrollTo({top:viewport.current.scrollHeight, behavior:'smooth'})}><ArrowDown size={17}/></button>}
            {composer}
          </div>
        </>}
      </div>}
    </main>
    {feishuEnabled&&proposal&&<WriteConfirmation07B key={proposal.id} proposal={proposal} onDone={finishProposal}/>}
    <dialog ref={deleteDialog} onCancel={event => {event.preventDefault(); if (!deleting) setDeleteTarget(null);}} aria-labelledby="delete-heading">
      <form onSubmit={event => void deleteSession(event)}>
        <h2 id="delete-heading">{t('chat.deleteQuestion')}</h2><p>{deleteTarget?.title ?? t('chat.untitled')}</p>
        <div className="dialog-actions"><button type="button" className="small-button" disabled={deleting}
          onClick={() => setDeleteTarget(null)}>{t('common.cancel')}</button><button className="danger-button" disabled={deleting}>{t('chat.delete')}</button></div>
      </form>
    </dialog>
  </div>;
}

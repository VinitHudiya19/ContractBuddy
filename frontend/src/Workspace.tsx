import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, errorText, PAGE_SIZE } from './api';
import type { ApiClient } from './api';
import { Library, DocumentRow } from './Documents';
import { Chat } from './Chat';
import { ClauseAnalysis } from './Analysis';
import { SourceReader } from './SourceReader';
import type { SourceSelection } from './SourceReader';
import type { ContractDocument, Conversation, IndexState, Message, User } from './types';

function usePagedList<T extends { id: string }>(fetchPage: (offset: number) => Promise<T[]>) {
    const [items, setItems] = useState<T[]>([]);
    const [offset, setOffset] = useState(0);
    const [more, setMore] = useState(false);
    const [error, setError] = useState('');
    const [loading, setLoading] = useState(true);
    const requesting = useRef(false);

    const load = useCallback(async (from = 0) => {
        if (requesting.current) return;
        requesting.current = true;
        setLoading(true);
        setError('');
        try {
            const page = await fetchPage(from);
            setItems(current => from ? [...current, ...page.filter(item => !current.some(known => known.id === item.id))] : page);
            setOffset(from + page.length);
            setMore(page.length === PAGE_SIZE);
        } catch (error) { setError(errorText(error)); }
        finally { setLoading(false); requesting.current = false; }
    }, [fetchPage]);

    useEffect(() => { void load(); }, [load]);

    function upsert(value: T) {
        setItems(items => items.some(item => item.id === value.id)
            ? items.map(item => item.id === value.id ? value : item) : [value, ...items]);
    }

    const remove = (id: string) => {
        setItems(items => items.filter(item => item.id !== id));
        if (offset) setOffset(value => Math.max(0, value - 1));
    };

    return { items, setItems, load, more, loadMore: () => load(offset), upsert, remove, loading, error };
}

function useCompact() {
    const [query] = useState(() => matchMedia('(max-width: 820px)'));
    const [compact, setCompact] = useState(query.matches);
    useEffect(() => {
        const update = () => setCompact(query.matches);
        query.addEventListener('change', update);
        return () => query.removeEventListener('change', update);
    }, [query]);
    return compact;
}

const date = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' });

export function Workspace({ api, user }: { api: ApiClient; user: User }) {
    const docs = usePagedList(useCallback((offset: number) => api.getDocuments(offset), [api]));
    const chats = usePagedList(useCallback((offset: number) => api.getConversations(offset), [api]));
    const [active, setActive] = useState<Conversation | null>(null);
    const [source, setSource] = useState<SourceSelection | null>(null);
    const [dialog, setDialog] = useState<'library' | 'analysis' | null>(null);
    const [menu, setMenu] = useState(false);
    const [creating, setCreating] = useState(false);
    const [savingScopes, setSavingScopes] = useState<string[]>([]);
    const [signingOut, setSigningOut] = useState(false);
    const [error, setError] = useState('');
    const [pollError, setPollError] = useState('');
    const sourceTrigger = useRef<HTMLButtonElement>(null);
    const activeId = useRef<string | null>(null);
    const pendingAnswers = useRef(new Map<string, Promise<Message>>()).current;
    const compact = useCompact();
    const indexingIds = docs.items.filter(doc => doc.status === 'queued' || doc.status === 'processing')
        .map(doc => doc.id).join(',');
    const updateDocuments = docs.setItems;

    useEffect(() => {
        if (!indexingIds) { setPollError(''); return; }
        let done = false;
        let timer: ReturnType<typeof setTimeout>;
        async function poll() {
            const changes = new Map<string, IndexState | null>();
            let unavailable = false;
            for (const id of indexingIds.split(',')) {
                if (done) return;
                try { changes.set(id, await api.getDocumentStatus(id)); }
                catch (error) {
                    if (error instanceof ApiError && error.status === 404) changes.set(id, null);
                    else unavailable = true;
                }
            }
            if (done) return;
            updateDocuments(items => items.flatMap(item => {
                if (item.status !== 'queued' && item.status !== 'processing') return [item];
                const change = changes.get(item.id);
                return change === null ? [] : [change ? { ...item, ...change } : item];
            }));
            setPollError(unavailable ? 'Indexing status is temporarily unavailable. Retrying…' : '');
            timer = setTimeout(poll, unavailable ? 6000 : 2000);
        }
        timer = setTimeout(poll, 1500);
        return () => { done = true; clearTimeout(timer); };
    }, [api, indexingIds, updateDocuments]);

    function select(chat: Conversation) {
        activeId.current = chat.id;
        setMenu(false);
        setDialog(null);
        setError('');
        setActive(chat);
        const scope = chat.document_scope;
        setSource(!compact && scope?.length === 1 ? { id: scope[0] } : null);
        sourceTrigger.current = null;
    }

    function overview() {
        activeId.current = null;
        setActive(null);
        setSource(null);
        setMenu(false);
        setError('');
    }

    async function create(doc?: ContractDocument) {
        if (creating) return;
        setCreating(true);
        setError('');
        try {
            const existing = doc && chats.items.find(chat => chat.document_scope?.length === 1 && chat.document_scope[0] === doc.id);
            if (existing) { select(existing); return; }
            const chat = await api.createConversation(doc?.filename.slice(0, 200), doc ? [doc.id] : null);
            chats.upsert(chat);
            select(chat);
        } catch (error) {
            setDialog(null);
            setError(errorText(error));
        } finally { setCreating(false); }
    }

    async function remove(chat: Conversation) {
        if (!window.confirm('Delete “' + chat.title + '”?')) return;
        try {
            await api.deleteConversation(chat.id);
            chats.remove(chat.id);
            if (activeId.current === chat.id) overview();
        } catch (error) { setError(errorText(error)); }
    }

    async function ask(question: string) {
        const id = active!.id;
        const request = api.ask(id, question);
        pendingAnswers.set(id, request);
        try {
            const answer = await request;
            void api.getConversations().then(recent => {
                const updated = recent.find(item => item.id === id);
                if (!updated) return;
                chats.setItems(items => items.some(item => item.id === id)
                    ? [{ ...items.find(item => item.id === id)!, title: updated.title, updated_at: updated.updated_at },
                        ...items.filter(item => item.id !== id)] : items);
                setActive(current => current?.id === id ? { ...current, title: updated.title, updated_at: updated.updated_at } : current);
            }).catch(() => {});
            return answer;
        } finally { pendingAnswers.delete(id); }
    }

    async function setScope(scope: string[]) {
        const id = active!.id;
        setSavingScopes(items => [...items, id]);
        try {
            const updated = await api.updateConversation(id, scope);
            chats.upsert(updated);
            setActive(current => current?.id === id ? updated : current);
            if (activeId.current === id) setSource(current => current && scope.includes(current.id) ? current : null);
        } finally { setSavingScopes(items => items.filter(item => item !== id)); }
    }

    function closeSource() {
        setSource(null);
        requestAnimationFrame(() => sourceTrigger.current?.focus());
    }

    function openLibrary() {
        setDialog('library');
        setMenu(false);
        void docs.load();
    }

    return <div className="app-container">
        <a className="skip-link" href="#workspace">Skip to workspace</a>
        <aside className="sidebar" aria-label="Workspace navigation">
            <div className="sidebar-header">
                <button className="sidebar-logo" onClick={overview}><span className="brand-mark" aria-hidden="true" /> ContractBuddy</button>
                <button className="icon-button mobile-menu" aria-label="Toggle navigation" aria-expanded={menu}
                    aria-controls="sidebar-content" onClick={() => setMenu(!menu)}>☰</button>
            </div>
            <div className={'sidebar-content' + (menu ? ' menu-open' : '')} id="sidebar-content">
                <nav className="sidebar-nav" aria-label="Workspace">
                    <button className={'nav-button' + (!active ? ' active' : '')} onClick={overview}>Overview</button>
                    <button className="nav-button" onClick={openLibrary}>Document library</button>
                    <button className="nav-button" onClick={() => { setDialog('analysis'); setMenu(false); }}>Clause analysis</button>
                </nav>
                <div className="history-heading"><h2>Conversations</h2>
                    <button className="icon-button" title="New conversation" aria-label="New conversation"
                        disabled={creating} onClick={() => create()}>+</button>
                </div>
                <div className="convo-list">
                    {chats.loading && !chats.items.length && <p role="status">Loading conversations…</p>}
                    {chats.error && <button className="text-button" onClick={() => chats.load()}>Retry loading conversations</button>}
                    {!chats.loading && !chats.items.length && !chats.error && <p>No conversations yet</p>}
                    {chats.items.map(chat => <div key={chat.id} className="conversation-row">
                        <button className="conversation-link" title={chat.title} onClick={() => select(chat)}
                            aria-current={active?.id === chat.id ? 'page' : undefined}>{chat.title}</button>
                        <button className="icon-button remove-chat" aria-label={'Delete conversation ' + chat.title}
                            onClick={() => remove(chat)}>×</button>
                    </div>)}
                    {chats.more && <button className="text-button" disabled={chats.loading} onClick={chats.loadMore}>Load older conversations</button>}
                </div>
                <div className="sidebar-user">
                    <div className="user-avatar" aria-hidden="true">{user.full_name.trim().split(/\s+/).slice(0, 2).map(word => word[0]).join('')}</div>
                    <div className="user-details"><div className="user-name">{user.full_name}</div>
                        <div className="user-email" title={user.email}>{user.email}</div></div>
                    <button className="icon-button" title="Sign out" aria-label="Sign out" disabled={signingOut}
                        onClick={async () => { setSigningOut(true); await api.logout().catch(() => {}); }}>↪</button>
                </div>
            </div>
        </aside>
        <main className="main-workspace" id="workspace" tabIndex={-1} onKeyDown={event => {
            if (event.key === 'Escape' && source && !dialog) closeSource();
        }}>
            <header className="app-header">
                <div className="header-title-section">
                    <span>{active ? 'Contract review' : 'Workspace'}</span>
                    <h1 title={active?.title}>{active?.title ?? 'Overview'}</h1>
                </div>
                <button className="btn btn-primary" onClick={openLibrary}><span aria-hidden="true">+</span> Upload a document</button>
            </header>
            {error && <div className="workspace-error" role="alert">{error}
                <button className="icon-button" onClick={() => setError('')} aria-label="Dismiss error">×</button></div>}
            {pollError && <p className="workspace-error" role="status">{pollError}</p>}
            {active ? <div className={'review-layout' + (source ? ' has-reader' : '')}>
                {source && <SourceReader api={api} source={source}
                    key={source.id + ':' + (source.citation?.chunk_id ?? '') + ':' + (source.citation?.snippet ?? '')}
                    status={docs.items.find(doc => doc.id === source.id)?.status} overlay={compact} onClose={closeSource} />}
                <Chat api={api} key={active.id} conversation={active} documents={docs.items}
                    hiddenByReader={Boolean(source) && compact} sourceOpen={Boolean(source)}
                    pendingAnswers={pendingAnswers} ask={ask} onScope={setScope} savingScope={savingScopes.includes(active.id)}
                    onSource={(citation, button) => { sourceTrigger.current = button; setSource({ id: citation.document_id, citation }); }}
                    onToggleReader={button => {
                        if (source) { closeSource(); return; }
                        sourceTrigger.current = button;
                        setSource({ id: active.document_scope![0] });
                    }} />
            </div> : <div className="dashboard">
                <div className="dashboard-grid">
                    <section className="dashboard-section" aria-labelledby="recent-documents-title">
                        <div className="section-heading"><h2 id="recent-documents-title">Recent documents</h2>
                            <button className="text-button" onClick={openLibrary}>View library</button></div>
                        <div className="summary-list" aria-live="polite">
                            {docs.error && <button className="text-button empty-state" onClick={() => docs.load()}>Retry loading documents</button>}
                            {docs.loading && !docs.items.length && <p className="empty-state" role="status">Loading documents…</p>}
                            {!docs.loading && !docs.items.length && !docs.error &&
                                <p className="empty-state">Upload a PDF or DOCX to start a review.</p>}
                            {docs.items.slice(0, 5).map(doc => <DocumentRow key={doc.id} doc={doc}
                                onOpen={() => doc.status === 'ready' ? void create(doc) : openLibrary()} />)}
                        </div>
                    </section>
                    <section className="dashboard-section" aria-labelledby="recent-conversations-title">
                        <div className="section-heading"><h2 id="recent-conversations-title">Recent conversations</h2></div>
                        <div className="summary-list">
                            {chats.error && <button className="text-button empty-state" onClick={() => chats.load()}>Retry loading conversations</button>}
                            {chats.loading && !chats.items.length && <p className="empty-state" role="status">Loading conversations…</p>}
                            {!chats.loading && !chats.items.length && !chats.error &&
                                <button className="text-button empty-state" disabled={creating} onClick={() => create()}>Start a conversation</button>}
                            {chats.items.slice(0, 5).map(chat => <button className="recent-chat" key={chat.id} onClick={() => select(chat)}>
                                <strong>{chat.title}</strong><span>{date.format(new Date(chat.updated_at))}</span>
                            </button>)}
                        </div>
                    </section>
                </div>
            </div>}
        </main>
        {dialog === 'library' && <Library api={api} documents={docs.items} onDocument={docs.upsert}
            onRemove={id => { docs.remove(id); if (source?.id === id) closeSource(); }}
            onOpen={create} onClose={() => setDialog(null)} onMore={docs.loadMore} onReload={() => docs.load()}
            loadError={docs.error} loading={docs.loading} more={docs.more} />}
        {dialog === 'analysis' && <ClauseAnalysis api={api} onClose={() => {
            setDialog(null);
            void docs.load();
        }} />}
    </div>;
}

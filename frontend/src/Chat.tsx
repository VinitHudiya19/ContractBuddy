import { useEffect, useRef, useState } from 'react';
import { errorText } from './api';
import type { ApiClient } from './api';
import { ChatMessage } from './Answer';
import { statusLabels } from './Documents';
import type { Citation, ContractDocument, Conversation, Message } from './types';

const prompts = ['Summarize this contract', 'Find the termination clause', 'Explain payment obligations', 'Identify renewal conditions'];

function ScopeForm({ documents, scope, disabled, onSave }: {
    documents: ContractDocument[]; scope: string[] | null; disabled: boolean;
    onSave: (scope: string[]) => Promise<void>;
}) {
    const ref = useRef<HTMLDetailsElement>(null);
    const [selected, setSelected] = useState(scope ?? []);
    const [error, setError] = useState('');
    const [saving, setSaving] = useState(false);
    const choices = documents.filter(doc => doc.status === 'ready' || scope?.includes(doc.id) || selected.includes(doc.id));
    const unlisted = (scope ?? []).filter(id => !documents.some(doc => doc.id === id));

    function checkbox(id: string, label: string) {
        return <label key={id}><input type="checkbox" checked={selected.includes(id)}
            onChange={event => setSelected(event.target.checked ? [...selected, id] : selected.filter(value => value !== id))} />
            {label}</label>;
    }

    return <details className="scope-selector-wrapper" ref={ref} onToggle={event => {
        if (event.currentTarget.open) { setSelected(scope ?? []); setError(''); }
    }} onKeyDown={event => {
        if (event.key === 'Escape' && ref.current?.open) {
            event.stopPropagation();
            ref.current.open = false;
            ref.current.querySelector('summary')?.focus();
        }
    }}>
        <summary className="btn btn-secondary">Search scope</summary>
        <form className="scope-dropdown" onSubmit={async event => {
            event.preventDefault();
            if (disabled || saving) return;
            setSaving(true);
            setError('');
            try {
                await onSave(selected);
                if (ref.current?.open) {
                    ref.current.open = false;
                    ref.current.querySelector('summary')?.focus();
                }
            } catch (error) { setError(errorText(error)); }
            finally { setSaving(false); }
        }}>
            <fieldset disabled={saving}><legend>Search these documents</legend>
                <p className="scope-help">Clear the selection to search all ready documents.</p>
                <div className="scope-list">
                    {choices.map(doc => checkbox(doc.id, doc.filename + (doc.status === 'ready' ? '' : ' (' + statusLabels[doc.status] + ')')))}
                    {unlisted.map(id => checkbox(id, 'Selected document (outside this list)'))}
                    {!choices.length && !unlisted.length && 'No documents are ready to select.'}
                </div>
            </fieldset>
            {error && <p role="alert" className="scope-help">{error}</p>}
            <button className="btn btn-primary" disabled={disabled || saving || selected.length > 50}>Apply scope</button>
            {selected.length > 50 && <p role="status">Select up to 50 documents.</p>}
        </form>
    </details>;
}

export function Chat({ api, conversation, documents, hiddenByReader, sourceOpen, onToggleReader, onSource, onScope, savingScope, pendingAnswers, ask }: {
    api: ApiClient; conversation: Conversation; documents: ContractDocument[]; hiddenByReader: boolean;
    sourceOpen: boolean; onToggleReader: (button: HTMLButtonElement) => void;
    onSource: (citation: Citation, button: HTMLButtonElement) => void;
    onScope: (scope: string[]) => Promise<void>;
    savingScope: boolean;
    pendingAnswers: Map<string, Promise<Message>>; ask: (question: string) => Promise<Message>;
}) {
    const [messages, setMessages] = useState<Message[]>([]);
    const [history, setHistory] = useState<'loading' | 'ready' | 'failed'>('loading');
    const [historyError, setHistoryError] = useState('');
    const [load, setLoad] = useState(0);
    const [question, setQuestion] = useState('');
    const [asking, setAsking] = useState(false);
    const [failedQuestion, setFailedQuestion] = useState('');
    const [sendError, setSendError] = useState('');
    const log = useRef<HTMLDivElement>(null);
    const input = useRef<HTMLTextAreaElement>(null);
    const id = conversation.id;

    useEffect(() => {
        let current = true;
        async function read() {
            setHistory('loading');
            setHistoryError('');
            try {
                await pendingAnswers.get(id)?.catch(() => {});
                const result = await api.getMessages(id);
                if (current) { setMessages(result); setHistory('ready'); }
            } catch (error) {
                if (current) { setHistoryError(errorText(error)); setHistory('failed'); }
            }
        }
        void read();
        return () => { current = false; };
    }, [api, id, load, pendingAnswers]);

    useEffect(() => { if (log.current) log.current.scrollTop = log.current.scrollHeight; }, [messages, asking, sendError]);

    async function send(text: string) {
        const trimmed = text.trim();
        if (!trimmed || asking || savingScope || history !== 'ready' || pendingAnswers.has(id)) return;
        const draft: Message = { id: crypto.randomUUID(), role: 'user', content: trimmed };
        setQuestion('');
        setSendError('');
        setFailedQuestion('');
        setAsking(true);
        setMessages(items => [...items, draft]);
        try {
            const answer = await ask(trimmed);
            setMessages(items => [...items, answer]);
        } catch (error) {
            setMessages(items => items.filter(item => item.id !== draft.id));
            setQuestion(trimmed);
            setFailedQuestion(trimmed);
            setSendError(errorText(error));
        } finally { setAsking(false); }
    }

    const scope = conversation.document_scope ?? [];
    const scoped = documents.find(doc => scope.length === 1 && doc.id === scope[0]);
    const locked = history !== 'ready' || asking || savingScope;

    return <section className="chat-panel" aria-labelledby="chat-title" inert={hiddenByReader}>
        <header className="panel-header">
            <div><h2 id="chat-title">Document chat</h2>
                <p>{scoped?.filename ?? (scope.length ? scope.length + ' selected ' + (scope.length === 1 ? 'document' : 'documents') : 'All ready documents')}</p>
            </div>
            <div className="panel-actions chat-actions">
                {scope.length === 1 && <button className="btn btn-secondary" aria-expanded={sourceOpen}
                    onClick={event => onToggleReader(event.currentTarget)}>{sourceOpen ? 'Hide source' : 'Open document'}</button>}
                <ScopeForm documents={documents} scope={conversation.document_scope} disabled={asking || savingScope}
                    onSave={onScope} />
            </div>
        </header>
        <div ref={log} className="chat-messages" role="log" aria-label="Conversation messages">
            {history === 'loading' && <p role="status">{pendingAnswers.has(id) ? 'Waiting for the answer…' : 'Loading messages…'}</p>}
            {history === 'failed' && <div role="alert">
                <p>{historyError}</p><button className="btn btn-secondary mt-3" onClick={() => setLoad(load + 1)}>Retry loading messages</button>
            </div>}
            {history === 'ready' && !messages.length && !sendError && <div className="chat-empty">
                <h3>Ask about the contract</h3>
                <p>Open the sources in an answer to check the wording.</p>
                <div className="suggestions">{prompts.map(prompt => <button key={prompt} className="btn btn-secondary"
                    disabled={locked} onClick={() => { setQuestion(prompt); input.current?.focus(); }}>{prompt}</button>)}</div>
            </div>}
            {messages.map(message => <ChatMessage key={message.id} message={message} onSource={onSource} />)}
            {asking && <p className="message assistant answer-loading" role="status">Checking the contract…</p>}
            {sendError && <article className="message assistant" role="alert">
                <p>{sendError}</p><button className="btn btn-secondary mt-2" disabled={locked}
                    onClick={() => send(failedQuestion)}>Retry question</button>
            </article>}
        </div>
        <form className="chat-input-container" onSubmit={event => { event.preventDefault(); void send(question); }}>
            <div className="chat-input-wrapper">
                <textarea ref={input} value={question} maxLength={2000} rows={2} disabled={locked} required
                    aria-label="Question about your documents" placeholder="Ask about your documents…"
                    onChange={event => setQuestion(event.target.value)}
                    onKeyDown={event => {
                        if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                            event.preventDefault();
                            void send(question);
                        }
                    }} />
                <button className="btn btn-primary" disabled={locked || !question.trim()}>Send</button>
            </div>
        </form>
    </section>;
}

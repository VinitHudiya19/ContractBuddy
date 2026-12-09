import { useEffect, useRef, useState } from 'react';
import { errorText, PASSAGE_PAGE } from './api';
import type { ApiClient } from './api';
import { statusLabels } from './Documents';
import type { Citation, ContractDocument, Passage } from './types';

export interface SourceSelection { id: string; citation?: Citation }

export function locationLabel(page?: number | null, end?: number | null, clause?: string | null) {
    const parts = [];
    if (clause) parts.push('Clause ' + clause);
    if (page) parts.push(end && end !== page ? 'Pages ' + page + '–' + end : 'Page ' + page);
    return parts.join(' · ');
}

function markedText(text: string, quote: string) {
    const tokens = quote.trim().split(/\s+/).filter(Boolean);
    if (!tokens.length) return text;
    const pattern = tokens.map(token => token.replace(/[.*+?^\u0024{}()|[\]\\]/g, '\\$&')).join('\\s+');
    const match = new RegExp(pattern, 'u').exec(text);
    if (!match) return text;
    return <>{text.slice(0, match.index)}<mark className="cited-quote">{match[0]}</mark>
        {text.slice(match.index + match[0].length)}</>;
}

export function SourceReader({ api, source, status, onClose, overlay }: {
    api: ApiClient; source: SourceSelection; status?: string; onClose: () => void; overlay: boolean;
}) {
    const [documentInfo, setDocumentInfo] = useState<ContractDocument | null>(null);
    const [batch, setBatch] = useState<Passage[]>([]);
    const [page, setPage] = useState<number | null>(null);
    const [offset, setOffset] = useState(0);
    const [error, setError] = useState('');
    const [attempt, setAttempt] = useState(0);
    const [loading, setLoading] = useState(true);
    const [downloading, setDownloading] = useState(false);
    const [downloadError, setDownloadError] = useState('');
    const close = useRef<HTMLButtonElement>(null);
    const selected = useRef<HTMLElement>(null);
    const scroll = useRef<HTMLDivElement>(null);
    const citation = source.citation;

    useEffect(() => { if (overlay) close.current?.focus(); }, [overlay]);
    useEffect(() => {
        let current = true;
        async function load() {
            setLoading(true);
            setError('');
            setBatch([]);
            try {
                const doc = await api.getDocument(source.id);
                if (!current) return;
                setDocumentInfo(doc);
                if (doc.status !== 'ready') return;
                let next = page ?? 0;
                if (page === null && citation?.chunk_id) {
                    const [target] = await api.getPassages(source.id, 0, citation.chunk_id);
                    if (target) next = Math.floor(target.chunk_index / PASSAGE_PAGE) * PASSAGE_PAGE;
                }
                const passages = await api.getPassages(source.id, next);
                if (!current) return;
                setBatch(passages);
                setOffset(next);
            } catch (error) { if (current) setError(errorText(error)); }
            finally { if (current) setLoading(false); }
        }
        void load();
        return () => { current = false; };
    }, [api, source.id, citation, status, page, attempt]);

    useEffect(() => {
        if (scroll.current) scroll.current.scrollTop = 0;
        selected.current?.scrollIntoView({ block: 'nearest' });
    }, [batch]);

    async function download() {
        if (!documentInfo?.has_original) return;
        setDownloading(true);
        setDownloadError('');
        try { await api.downloadDocument(documentInfo.id, documentInfo.filename); }
        catch (error) { setDownloadError(errorText(error)); }
        finally { setDownloading(false); }
    }

    const found = batch.some(passage => passage.id === citation?.chunk_id);
    return <section className="reader" aria-labelledby="reader-title">
        <header className="panel-header">
            <div><h2 id="reader-title">{documentInfo?.filename ?? citation?.filename ?? 'Source reader'}</h2>
                {documentInfo && <p>{documentInfo.file_type.toUpperCase()} · {documentInfo.chunk_count} passages
                    {' · '}{statusLabels[documentInfo.status]}</p>}</div>
            <div className="panel-actions">
                <button className="icon-button" disabled={!documentInfo?.has_original || downloading}
                    aria-label="Download original" title="Download original" onClick={download}>↓</button>
                <button ref={close} className="icon-button" aria-label="Close source reader" onClick={onClose}>×</button>
            </div>
        </header>
        <div className="passages" ref={scroll} aria-live="polite">
            {downloadError && <p role="alert">{downloadError}</p>}
            {loading && <p>Loading passages…</p>}
            {error && <div role="alert"><p>{error}</p>
                <button className="text-button" onClick={() => setAttempt(attempt + 1)}>Retry opening source</button></div>}
            {!loading && !error && documentInfo?.status !== 'ready' &&
                <p>{documentInfo?.error_reason ?? 'Passages will appear when indexing finishes.'}</p>}
            {!loading && !found && citation && page === null && <article className="passage">
                <h3>Saved excerpt · {locationLabel(citation.page, citation.page_end, citation.clause_number) || 'Source'}</h3>
                <p>{citation.snippet}</p>
            </article>}
            {!loading && !error && !batch.length && documentInfo?.status === 'ready' && !citation && <p>No passages available.</p>}
            {batch.map(passage => {
                const active = passage.id === citation?.chunk_id;
                return <article className={'passage' + (active ? ' highlighted' : '')} key={passage.id} ref={active ? selected : null}>
                    <h3>{locationLabel(passage.page_number, passage.page_end, passage.clause_number)
                        || 'Passage ' + (passage.chunk_index + 1)}
                        {passage.section && ' · ' + passage.section}</h3>
                    <p>{active ? markedText(passage.content, citation.snippet) : passage.content}</p>
                </article>;
            })}
        </div>
        {!loading && documentInfo && documentInfo.chunk_count > PASSAGE_PAGE && batch.length > 0 &&
            <div className="reader-footer">
                <button className="btn btn-secondary" disabled={!offset} onClick={() => setPage(offset - PASSAGE_PAGE)}>Previous</button>
                <span>{offset + 1}–{offset + batch.length} of {documentInfo.chunk_count}</span>
                <button className="btn btn-secondary" disabled={offset + batch.length >= documentInfo.chunk_count}
                    onClick={() => setPage(offset + PASSAGE_PAGE)}>Next</button>
            </div>}
    </section>;
}

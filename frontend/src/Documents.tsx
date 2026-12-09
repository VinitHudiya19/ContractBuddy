import { useEffect, useRef, useState } from 'react';
import { ApiError, errorText } from './api';
import type { ApiClient } from './api';
import type { ContractDocument } from './types';
import type { ReactNode } from 'react';

export const statusLabels = { queued: 'Queued', processing: 'Indexing', ready: 'Ready', failed: 'Failed' };

export function Dialog({ title, wide, children, onClose }: {
    title: string; wide?: boolean; children: ReactNode; onClose: () => void;
}) {
    const ref = useRef<HTMLDialogElement>(null);
    useEffect(() => {
        const dialog = ref.current!;
        dialog.showModal();
        return () => { dialog.close(); };
    }, []);
    return <dialog ref={ref} className={'upload-modal' + (wide ? ' wide-dialog' : '')}
        aria-labelledby="dialog-title" onClose={onClose}>
        <header className="modal-header">
            <h2 id="dialog-title">{title}</h2>
            <button className="close-btn" aria-label="Close dialog" onClick={() => ref.current?.close()}>×</button>
        </header>
        {children}
    </dialog>;
}

export function DocumentRow({ doc, onOpen, actions }: {
    doc: ContractDocument; onOpen: () => void; actions?: ReactNode;
}) {
    const size = doc.file_size_bytes >= 1048576
        ? (doc.file_size_bytes / 1048576).toFixed(1) + ' MB'
        : Math.ceil(doc.file_size_bytes / 1024) + ' KB';
    return <div className="document-row">
        <button className="document-link" onClick={onOpen} disabled={doc.status !== 'ready' && Boolean(actions)}>
            <span className="file-icon" aria-hidden="true">{doc.file_type === 'docx' ? 'DOC' : 'PDF'}</span>
            <span><strong title={doc.filename}>{doc.filename}</strong>
                <small>{doc.file_type.toUpperCase()} · {size}</small></span>
        </button>
        <span className={'status ' + doc.status}>{statusLabels[doc.status]}</span>
        {actions}
        {doc.error_reason && <p className="doc-error">{doc.error_reason}</p>}
    </div>;
}

interface Upload {
    id: string;
    file: File;
    progress: number;
    error?: string;
    done?: boolean;
}

export function Library({ api, documents, onDocument, onRemove, onOpen, onClose, onMore, onReload, loadError, loading, more }: {
    api: ApiClient; documents: ContractDocument[]; onDocument: (doc: ContractDocument) => void;
    onRemove: (id: string) => void; onOpen: (doc: ContractDocument) => void; onClose: () => void;
    onMore: () => Promise<void>; onReload: () => Promise<void>; loadError: string; loading: boolean; more: boolean;
}) {
    const [uploads, setUploads] = useState<Upload[]>([]);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [dragging, setDragging] = useState(false);

    async function upload(entry: Upload) {
        const patch = (next: Partial<Upload>) => setUploads(items =>
            items.map(item => item.id === entry.id ? { ...item, ...next } : item));
        patch({ progress: 0, error: undefined, done: false });
        try {
            const result = await api.uploadDocument(entry.file, progress => patch({ progress }));
            onDocument(result);
            patch({ progress: 100, done: true });
        } catch (error) { patch({ error: errorText(error) }); }
    }

    async function addFiles(files: File[]) {
        const entries = files.map(file => ({ id: crypto.randomUUID(), file, progress: 0 }));
        setUploads(items => [...items.filter(item => !item.done), ...entries]);
        for (const entry of entries) await upload(entry);
    }

    async function manage(doc: ContractDocument, operation: 'delete' | 'retry' | 'reindex') {
        if (operation === 'delete' && !window.confirm('Delete “' + doc.filename + '” and its indexed passages?')) return;
        setBusy(true);
        setError('');
        try {
            if (operation === 'delete') {
                await api.deleteDocument(doc.id);
                onRemove(doc.id);
            } else if (operation === 'retry') {
                onDocument({ ...doc, ...await api.retryDocument(doc.id) });
            } else {
                const { status } = await api.reindexDocument(doc.id);
                onDocument({ ...doc, status, error_reason: null });
            }
        } catch (error) {
            setError(errorText(error));
            if (error instanceof ApiError && error.status === 404) onRemove(doc.id);
        } finally { setBusy(false); }
    }

    return <Dialog title="Document library" onClose={onClose}>
        <label className={'dropzone' + (dragging ? ' dragover' : '')}
            onDragOver={event => { event.preventDefault(); setDragging(true); }}
            onDragLeave={() => setDragging(false)}
            onDrop={event => { event.preventDefault(); setDragging(false); void addFiles(Array.from(event.dataTransfer.files)); }}>
            <strong>Choose files or drop them here</strong>
            <span>PDF and Word (.docx)</span>
            <input type="file" accept=".pdf,.docx" multiple aria-label="Choose PDF or DOCX documents"
                onChange={event => { void addFiles(Array.from(event.currentTarget.files ?? [])); event.currentTarget.value = ''; }} />
        </label>
        <div className="upload-progress-list" aria-live="polite">
            {uploads.map(item => <div className="progress-item" key={item.id}>
                <strong>{item.file.name}</strong>
                {item.error ? <button className="btn btn-secondary btn-sm" onClick={() => upload(item)}>Retry upload</button>
                    : item.done ? <span>Uploaded</span>
                        : <progress aria-label={'Uploading ' + item.file.name} value={item.progress} max={100} />}
                {item.error && <span className="col-span-full">{item.error}</span>}
            </div>)}
        </div>
        <section className="doc-panel" aria-label="Uploaded documents">
            {(error || loadError) && <p role="alert" className="alert alert-danger">{error || loadError}</p>}
            {loadError && <button className="text-button" onClick={onReload}>Retry loading documents</button>}
            {loading && <p role="status">Loading documents…</p>}
            {!documents.length && !loading && !loadError && <p>No documents yet. Add a contract above to start a review.</p>}
            {documents.map(doc => <DocumentRow key={doc.id} doc={doc} onOpen={() => onOpen(doc)} actions={
                <div className="document-actions">
                    {doc.status === 'failed' && <button className="btn btn-secondary btn-sm" disabled={busy}
                        onClick={() => manage(doc, 'retry')}>Retry indexing</button>}
                    {doc.status === 'ready' && doc.has_original && <button className="btn btn-secondary btn-sm"
                        disabled={busy} onClick={() => manage(doc, 'reindex')}>Reindex</button>}
                    <button className="icon-button" disabled={busy || doc.status === 'processing' || doc.status === 'queued'}
                        aria-label={'Delete ' + doc.filename} onClick={() => manage(doc, 'delete')}>×</button>
                </div>
            } />)}
            {more && <button className="text-button" disabled={loading} onClick={onMore}>Load more documents</button>}
        </section>
    </Dialog>;
}

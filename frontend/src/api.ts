import type { Analysis, Citation, ContractDocument, Conversation, DocumentStatus, IndexState, Message, Passage, User } from './types';

type Tokens = { access_token: string; refresh_token: string };
type ErrorBody = { error?: { message?: string; details?: { message?: string }[] } };
export const PAGE_SIZE = 50;
export const PASSAGE_PAGE = 12;

export class ApiError extends Error {
    status: number;
    constructor(message: string, status: number) {
        super(message);
        this.status = status;
    }
}

export function errorText(error: unknown) {
    return error instanceof Error ? error.message : 'The request failed. Try again.';
}

export class ApiClient {
    private access = sessionStorage.getItem('access_token');
    private refresh = sessionStorage.getItem('refresh_token');
    private rotation: Promise<void> | null = null;
    private expired: () => void;
    private session = 0;

    constructor(expired: () => void) {
        this.expired = expired;
        localStorage.removeItem('access_token');
        localStorage.removeItem('refresh_token');
    }

    get signedIn() { return Boolean(this.access); }

    private save({ access_token, refresh_token }: Tokens) {
        this.access = access_token;
        this.refresh = refresh_token;
        sessionStorage.setItem('access_token', access_token);
        sessionStorage.setItem('refresh_token', refresh_token);
    }

    private expire() {
        this.session++;
        this.rotation = null;
        this.access = this.refresh = null;
        sessionStorage.removeItem('access_token');
        sessionStorage.removeItem('refresh_token');
        this.expired();
    }

    private unauthorized(): never {
        this.expire();
        throw new ApiError('Your session expired. Sign in again.', 401);
    }

    private checkSession(session: number) {
        if (session !== this.session) throw new ApiError('Your sign-in changed during the request.', 409);
    }

    private async rotate(previous: string | null) {
        if (this.access && this.access !== previous) return;
        if (!this.refresh) return this.unauthorized();
        if (!this.rotation) {
            const session = this.session;
            this.rotation = this.json<Tokens>('/api/auth/refresh', 'POST', { refresh_token: this.refresh })
                .then(tokens => { if (this.access === previous) this.save(tokens); })
                .catch((error: unknown) => {
                    if (error instanceof ApiError && error.status === 401) this.unauthorized();
                    throw error;
                })
                .finally(() => { if (session === this.session) this.rotation = null; });
        }
        await this.rotation;
    }

    private async response(path: string, options: RequestInit = {}, retry = true): Promise<Response> {
        const session = this.session;
        const token = this.access;
        const headers = new Headers(options.headers);
        if (token) headers.set('Authorization', 'Bearer ' + token);
        if (typeof options.body === 'string') headers.set('Content-Type', 'application/json');
        const response = await fetch(path, { ...options, headers, cache: 'no-store' });
        this.checkSession(session);
        if (response.status === 401 && !/^\/api\/auth\/(login|register|refresh)$/.test(path)) {
            if (!retry) return this.unauthorized();
            await this.rotate(token);
            this.checkSession(session);
            return this.response(path, options, false);
        }
        if (!response.ok) {
            const body: ErrorBody | null = await response.json().catch(() => null);
            throw new ApiError(body?.error?.details?.[0]?.message ?? body?.error?.message ??
                'Request failed (' + response.status + ').', response.status);
        }
        return response;
    }

    private async json<T>(path: string, method = 'GET', body?: object): Promise<T> {
        const response = await this.response(path, {
            method, body: body instanceof FormData ? body : JSON.stringify(body),
        });
        return response.json();
    }

    async login(email: string, password: string) {
        const tokens = await this.json<Tokens>('/api/auth/login', 'POST', { email, password });
        this.session++;
        this.rotation = null;
        this.save(tokens);
    }
    register(email: string, password: string, full_name: string) {
        return this.json<User>('/api/auth/register', 'POST', { email, password, full_name });
    }
    async logout() {
        try { await this.response('/api/auth/logout', { method: 'POST' }); }
        finally { this.expire(); }
    }

    getMe() { return this.json<User>('/api/me'); }
    getDocuments(offset = 0) {
        return this.json<ContractDocument[]>('/api/documents?limit=' + PAGE_SIZE + '&offset=' + offset);
    }
    getDocument(id: string) { return this.json<ContractDocument>('/api/documents/' + id); }
    getDocumentStatus(id: string) { return this.json<IndexState>('/api/documents/' + id + '/status'); }
    deleteDocument(id: string) { return this.response('/api/documents/' + id, { method: 'DELETE' }); }
    retryDocument(id: string) { return this.json<IndexState>('/api/documents/' + id + '/retry', 'POST'); }
    reindexDocument(document_id: string) {
        return this.json<{ document_id: string; status: DocumentStatus }>('/api/reindex', 'POST', { document_id });
    }
    getPassages(id: string, offset = 0, chunkId?: string | null) {
        const query = new URLSearchParams({ offset: String(offset), limit: String(PASSAGE_PAGE) });
        if (chunkId) query.set('chunk_id', chunkId);
        return this.json<Passage[]>('/api/documents/' + id + '/passages?' + query);
    }
    async downloadDocument(id: string, filename: string) {
        const response = await this.response('/api/documents/' + id + '/file');
        const url = URL.createObjectURL(await response.blob());
        const link = document.createElement('a');
        link.href = url;
        link.download = filename;
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
    }

    async uploadDocument(file: File, onProgress: (progress: number) => void, retry = true): Promise<ContractDocument> {
        const session = this.session;
        const token = this.access;
        const result = await new Promise<{ status: number; body: unknown }>((resolve, reject) => {
            const xhr = new XMLHttpRequest();
            xhr.open('POST', '/api/documents');
            xhr.timeout = 120000;
            if (token) xhr.setRequestHeader('Authorization', 'Bearer ' + token);
            xhr.responseType = 'json';
            xhr.upload.addEventListener('progress', event => {
                if (event.lengthComputable) onProgress(Math.round(100 * event.loaded / event.total));
            });
            xhr.addEventListener('load', () => resolve({ status: xhr.status, body: xhr.response }));
            xhr.addEventListener('error', () => reject(new Error('Upload connection failed.')));
            xhr.addEventListener('timeout', () => reject(new Error('Upload timed out.')));
            const form = new FormData();
            form.append('file', file);
            xhr.send(form);
        });
        this.checkSession(session);
        if (result.status === 401) {
            if (!retry) return this.unauthorized();
            await this.rotate(token);
            this.checkSession(session);
            return this.uploadDocument(file, onProgress, false);
        }
        if (result.status >= 400 || !result.body) {
            throw new ApiError((result.body as ErrorBody | null)?.error?.message ?? 'Upload failed.', result.status);
        }
        return result.body as ContractDocument;
    }

    getConversations(offset = 0) {
        return this.json<Conversation[]>('/api/conversations?limit=' + PAGE_SIZE + '&offset=' + offset);
    }
    createConversation(title?: string, document_scope: string[] | null = null) {
        return this.json<Conversation>('/api/conversations', 'POST', { title, document_scope });
    }
    getMessages(id: string) { return this.json<Message[]>('/api/conversations/' + id + '/messages'); }
    deleteConversation(id: string) { return this.response('/api/conversations/' + id, { method: 'DELETE' }); }
    updateConversation(id: string, document_scope: string[]) {
        return this.json<Conversation>('/api/conversations/' + id, 'PATCH', { document_scope });
    }

    getContracts() { return this.json<Analysis[]>('/api/contracts'); }
    uploadContract(title: string, file: File) {
        const form = new FormData();
        form.append('title', title);
        form.append('file', file);
        return this.json<Analysis>('/api/contracts', 'POST', form);
    }
    analyzeContract(id: string) { return this.json<Analysis>('/api/contracts/' + id + '/analyze', 'POST'); }
    deleteContract(id: string) { return this.response('/api/contracts/' + id, { method: 'DELETE' }); }

    async ask(id: string, question: string): Promise<Message> {
        const response = await this.response('/api/conversations/' + id + '/messages', {
            method: 'POST', body: JSON.stringify({ question, stream: true }),
        });
        if (!response.body) throw new Error('No answer received.');
        const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
        let buffer = '';
        let content = '';
        try {
            while (true) {
                const { done, value } = await reader.read();
                if (done) throw new Error('The connection ended before the answer arrived.');
                buffer += value;
                const blocks = buffer.split(/\r?\n\r?\n/);
                buffer = blocks.pop() ?? '';
                for (const block of blocks) {
                    const lines = block.split(/\r?\n/);
                    const event = lines.find(line => line.startsWith('event:'))?.slice(6).trim();
                    const data = lines.find(line => line.startsWith('data:'))?.slice(5).trim();
                    if (!data) continue;
                    const payload: { t?: string; message?: string; message_id?: string; citations?: Citation[] } = JSON.parse(data);
                    if (event === 'token') content += payload.t ?? '';
                    if (event === 'error') throw new Error(payload.message ?? 'The answer failed.');
                    if (event === 'done') return {
                        id: payload.message_id ?? crypto.randomUUID(), role: 'assistant', content, citations: payload.citations,
                    };
                }
            }
        } finally {
            await reader.cancel().catch(() => {});
        }
    }
}

const API_BASE = (window.location.protocol === 'file:' || !window.location.port || window.location.port !== '8000')
    ? 'http://127.0.0.1:8000'
    : window.location.origin;

class ApiClient {
    constructor() {
        this.accessToken = localStorage.getItem('access_token');
        this.refreshToken = localStorage.getItem('refresh_token');
    }

    saveTokens(access, refresh) {
        this.accessToken = access;
        this.refreshToken = refresh;
        if (access) localStorage.setItem('access_token', access);
        if (refresh) localStorage.setItem('refresh_token', refresh);
    }

    clearTokens() {
        this.accessToken = null;
        this.refreshToken = null;
        localStorage.removeItem('access_token');
        localStorage.removeItem('refresh_token');
    }

    async request(path, options = {}) {
        options.headers = options.headers || {};

        if (this.accessToken) {
            options.headers['Authorization'] = `Bearer ${this.accessToken}`;
        }

        if (options.body && typeof options.body === 'string' && !options.headers['Content-Type']) {
            options.headers['Content-Type'] = 'application/json';
        }

        let res = await fetch(API_BASE + path, options);

        const isAuthPath = path.includes('/api/auth/login') ||
                           path.includes('/api/auth/register') ||
                           path.includes('/api/auth/refresh');

        if (res.status === 401 && !isAuthPath && this.refreshToken) {
            const refreshed = await this.rotateTokens();
            if (refreshed) {
                options.headers['Authorization'] = `Bearer ${this.accessToken}`;
                res = await fetch(API_BASE + path, options);
            } else {
                this.clearTokens();
                window.location.href = 'index.html';
                throw new Error('Session expired');
            }
        }

        if (!res.ok) {
            let errorMsg = `Request failed (status ${res.status})`;
            try {
                const errData = await res.json();
                if (errData.detail) {
                    errorMsg = typeof errData.detail === 'string'
                        ? errData.detail
                        : JSON.stringify(errData.detail);
                } else if (errData.error?.message) {
                    errorMsg = errData.error.message;
                } else if (errData.message) {
                    errorMsg = errData.message;
                }
            } catch (e) {
                // Non-JSON error payload
            }
            const error = new Error(errorMsg);
            error.status = res.status;
            throw error;
        }

        if (res.status === 204) return null;
        return res.json();
    }

    async rotateTokens() {
        if (!this.refreshToken) return false;
        try {
            const res = await fetch(`${API_BASE}/api/auth/refresh`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ refresh_token: this.refreshToken })
            });
            if (!res.ok) {
                this.clearTokens();
                return false;
            }
            const data = await res.json();
            this.saveTokens(data.access_token, data.refresh_token);
            return true;
        } catch (e) {
            this.clearTokens();
            return false;
        }
    }

    async login(email, password) {
        this.clearTokens();
        const data = await this.request('/api/auth/login', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ email, password })
        });
        this.saveTokens(data.access_token, data.refresh_token);
        return data;
    }

    async register(email, password, fullName) {
        return this.request('/api/auth/register', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ email, password, full_name: fullName })
        });
    }

    async logout() {
        try {
            await this.request('/api/auth/logout', { method: 'POST' });
        } catch (e) {
            // Ignore failure on logout call
        }
        this.clearTokens();
    }

    async getMe() {
        return this.request('/api/me');
    }

    async _fetchAllPages(path, pageSize = 100, maxPages = 50) {
        const items = [];
        for (let page = 0; page < maxPages; page++) {
            const batch = await this.request(
                `${path}?limit=${pageSize}&offset=${page * pageSize}`
            );
            if (!Array.isArray(batch)) return batch;
            items.push(...batch);
            if (batch.length < pageSize) break;
        }
        return items;
    }

    async getDocuments() {
        return this._fetchAllPages('/api/documents');
    }

    async getDocumentStatus(docId) {
        return this.request(`/api/documents/${docId}/status`);
    }

    async deleteDocument(docId) {
        return this.request(`/api/documents/${docId}`, { method: 'DELETE' });
    }

    async summarizeDocument(docId, extraIds) {
        return this.request(`/api/documents/${docId}/summarize`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ extra_document_ids: extraIds || [] })
        });
    }

    async getConversations() {
        return this._fetchAllPages('/api/conversations');
    }

    async createConversation(title, documentScope) {
        return this.request('/api/conversations', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ title, document_scope: documentScope || null })
        });
    }

    async getMessages(convoId) {
        return this.request(`/api/conversations/${convoId}/messages`);
    }

    async deleteConversation(convoId) {
        return this.request(`/api/conversations/${convoId}`, { method: 'DELETE' });
    }

    async updateConversation(convoId, changes) {
        return this.request(`/api/conversations/${convoId}`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(changes)
        });
    }

    async getContracts() {
        return this.request('/api/contracts');
    }

    async uploadContract(title, file) {
        const form = new FormData();
        form.append('title', title);
        form.append('file', file);
        return this.request('/api/contracts', { method: 'POST', body: form });
    }

    async analyzeContract(contractId) {
        return this.request(`/api/contracts/${contractId}/analyze`, {
            method: 'POST'
        });
    }

    async deleteContract(contractId) {
        return this.request(`/api/contracts/${contractId}`, { method: 'DELETE' });
    }

    async getHealth() {
        return this.request('/health');
    }

    async askStream(convoId, question, stream, onMeta, onToken, onDone, onError) {
        const url = `${API_BASE}/api/conversations/${convoId}/messages`;
        const headers = {
            'Content-Type': 'application/json'
        };
        if (this.accessToken) {
            headers['Authorization'] = `Bearer ${this.accessToken}`;
        }

        try {
            const response = await fetch(url, {
                method: 'POST',
                headers,
                body: JSON.stringify({ question, stream })
            });

            if (!response.ok) {
                let errMsg = 'Chat request failed';
                try {
                    const errData = await response.json();
                    if (errData.detail) errMsg = errData.detail;
                    else if (errData.error?.message) errMsg = errData.error.message;
                } catch (e) {}
                throw new Error(errMsg);
            }

            const reader = response.body.getReader();
            const decoder = new TextDecoder('utf-8');
            let buffer = '';
            let currentEvent = '';

            while (true) {
                const result = await reader.read();
                if (result.done) break;

                buffer += decoder.decode(result.value, { stream: true });
                const lines = buffer.split('\n');
                buffer = lines.pop();

                for (let i = 0; i < lines.length; i++) {
                    const line = lines[i].trim();
                    if (!line) continue;

                    if (line.startsWith('event:')) {
                        currentEvent = line.substring(6).trim();
                    } else if (line.startsWith('data:')) {
                        const rawData = line.substring(5).trim();
                        try {
                            const parsed = JSON.parse(rawData);
                            if (currentEvent === 'meta' && onMeta) {
                                onMeta(parsed);
                            } else if (currentEvent === 'token' && onToken) {
                                onToken(parsed.t);
                            } else if (currentEvent === 'done' && onDone) {
                                onDone(parsed);
                            } else if (currentEvent === 'error' && onError) {
                                onError(parsed);
                            }
                        } catch (e) {
                            // Skip non-json SSE lines
                        }
                    }
                }
            }
        } catch (err) {
            if (onError) onError({ message: err.message });
        }
    }
}

const api = new ApiClient();

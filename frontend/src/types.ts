export type DocumentStatus = 'queued' | 'processing' | 'ready' | 'failed';
export interface IndexState {
    id: string;
    status: DocumentStatus;
    error_reason: string | null;
    retry_count: number;
    max_retries: number;
}

export interface ContractDocument extends IndexState {
    filename: string;
    file_type: 'pdf' | 'docx';
    file_size_bytes: number;
    page_count: number | null;
    chunk_count: number;
    has_original: boolean;
    uploaded_at: string;
}

export interface Passage {
    id: string;
    chunk_index: number;
    page_number: number | null;
    page_end?: number | null;
    section: string | null;
    clause_number?: string | null;
    content: string;
}

export interface Citation {
    marker: string;
    document_id: string;
    filename: string;
    page: number | null;
    page_end?: number | null;
    chunk_id?: string | null;
    clause_number?: string | null;
    snippet: string;
}

export interface Message {
    id: string;
    role: 'user' | 'assistant';
    content: string;
    citations?: Citation[] | null;
}

export interface Conversation {
    id: string;
    title: string;
    document_scope: string[] | null;
    updated_at: string;
}

export interface User {
    full_name: string;
    email: string;
}

export interface Analysis {
    id: string;
    title: string;
    filename: string;
    analysis_source: string | null;
    health_score: number | null;
    risk_score: number | null;
    contract_number: string | null;
    vendor: string | null;
    client: string | null;
    value: number | null;
    currency: string | null;
    effective_date: string | null;
    expiry_date: string | null;
    priority: string | null;
    payment_terms: string | null;
    missing_clauses: string[];
    obligations: string[];
    parties: string[];
    auto_tags: string[];
    action_items: string[];
    compliance_flags: string[];
}

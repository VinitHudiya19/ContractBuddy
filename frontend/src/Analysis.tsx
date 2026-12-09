import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { errorText } from './api';
import type { ApiClient } from './api';
import { Dialog } from './Documents';
import type { Analysis } from './types';

export function ClauseAnalysis({ api, onClose }: { api: ApiClient; onClose: () => void }) {
    const [reports, setReports] = useState<Analysis[]>([]);
    const [selected, setSelected] = useState<string>();
    const [busy, setBusy] = useState(false);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [notice, setNotice] = useState('');

    async function load() {
        setLoading(true);
        setError('');
        try { setReports(await api.getContracts()); }
        catch (error) { setError(errorText(error)); }
        finally { setLoading(false); }
    }

    useEffect(() => { void load(); }, [api]);

    async function operate(action: () => Promise<void>) {
        setBusy(true);
        setError('');
        setNotice('');
        try { await action(); }
        catch (error) { setError(errorText(error)); }
        finally { setBusy(false); }
    }

    const report = reports.find(item => item.id === selected) ?? reports[0];
    const details = report && [
        ['Contract number', report.contract_number], ['Vendor', report.vendor],
        ['Client', report.client], ['Value', report.value == null ? null : [report.currency, report.value.toLocaleString()].filter(Boolean).join(' ')],
        ['Effective date', report.effective_date], ['Expiry date', report.expiry_date],
        ['Priority', report.priority], ['Payment terms', report.payment_terms],
    ];
    const lists = report && [
        { label: 'Parties', items: report.parties }, { label: 'Obligations', items: report.obligations },
        { label: 'Missing clauses', items: report.missing_clauses }, { label: 'Clauses present', items: report.compliance_flags },
        { label: 'Review points', items: report.action_items }, { label: 'Tags', items: report.auto_tags },
    ];

    function upload(event: FormEvent<HTMLFormElement>) {
        event.preventDefault();
        const form = event.currentTarget;
        const fields = new FormData(form);
        const file = fields.get('file');
        const title = String(fields.get('title')).trim();
        if (!(file instanceof File) || !file.name || !title) {
            setError('Enter a title and choose a PDF or DOCX.');
            return;
        }
        void operate(async () => {
            const result = await api.uploadContract(title, file);
            setReports(items => [result, ...items]);
            setSelected(result.id);
            form.reset();
            setNotice('Analysis ready.');
        });
    }

    return <Dialog title="Contract analysis" wide onClose={onClose}>
        <div className="contract-upload-bar">
            <form className="contract-form-inline" onSubmit={upload}>
                <input name="title" placeholder="Contract title" aria-label="Contract title" required maxLength={200} />
                <input name="file" type="file" accept=".pdf,.docx" required aria-label="File for clause analysis" />
                <button className="btn btn-primary" disabled={busy || loading}>{busy ? 'Working…' : 'Upload & analyze'}</button>
            </form>
            {error && <div role="alert" className="mt-2">{error} <button className="text-button" onClick={load}>Reload reports</button></div>}
            {notice && <p role="status" className="mt-2">{notice}</p>}
        </div>
        <div className="contract-dashboard-grid">
            <nav className="contract-list-panel" aria-label="Analysis reports">
                <h3>Reports</h3>
                {loading ? <p role="status">Loading reports…</p> : !reports.length && <p>No reports yet.</p>}
                <div className="contract-card-list">{reports.map(item => <button key={item.id} className="contract-item-card"
                    aria-current={item.id === report?.id ? 'true' : undefined} onClick={() => setSelected(item.id)}>{item.title}</button>)}</div>
            </nav>
            <section className="contract-analysis-panel" aria-label="Report details">
                {!report ? <p className="muted">Upload a contract to extract parties, obligations, and clause details.</p> : <>
                    <div className="analysis-header">
                        <div><h3>{report.title}</h3><p className="analysis-subtitle">{report.filename}</p>
                            <span className="source-badge">{report.analysis_source === 'llm' ? 'Hosted model analysis' : 'Rule-based analysis'}</span>
                        </div>
                        <div className="flex flex-wrap gap-2">
                            <button className="btn btn-secondary btn-sm" disabled={busy || loading} onClick={() => operate(async () => {
                                const result = await api.analyzeContract(report.id);
                                setReports(items => items.map(item => item.id === result.id ? result : item));
                                setNotice('Analysis refreshed.');
                            })}>Re-analyze</button>
                            <button className="btn btn-secondary btn-sm" disabled={busy || loading} onClick={() => {
                                if (window.confirm('Delete this analysis report?')) void operate(async () => {
                                    await api.deleteContract(report.id);
                                    setReports(items => items.filter(item => item.id !== report.id));
                                    setSelected(undefined);
                                    setNotice('Report deleted.');
                                });
                            }}>Delete report</button>
                        </div>
                    </div>
                    <p className="muted">Review the findings against the contract before relying on them.</p>
                    <dl className="metadata-grid mt-3">
                        <div className="meta-field"><dt>Clause coverage</dt><dd>{report.health_score ?? '—'}</dd></div>
                        <div className="meta-field"><dt>Clause gap score</dt><dd>{report.risk_score ?? '—'}</dd></div>
                        {details?.map(([label, value]) => <div className="meta-field" key={label}>
                            <dt>{label}</dt><dd>{value ?? '—'}</dd>
                        </div>)}
                    </dl>
                    {lists?.filter(({ items }) => items.length > 0).map(({ label, items }) =>
                        <section className="analysis-section" key={label}>
                            <h4>{label}</h4><ul className="list-disc pl-5">{items.map((item, index) =>
                                <li key={index}>{item}</li>)}</ul>
                        </section>)}
                </>}
            </section>
        </div>
    </Dialog>;
}

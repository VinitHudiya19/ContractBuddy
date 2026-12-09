import { useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { errorText } from './api';
import type { ApiClient } from './api';

export function Account({ api, onSignIn }: { api: ApiClient; onSignIn: () => Promise<void> }) {
    const [register, setRegister] = useState(false);
    const [email, setEmail] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [notice, setNotice] = useState('');
    const input = useRef<HTMLInputElement>(null);

    async function submit(event: FormEvent<HTMLFormElement>) {
        event.preventDefault();
        const fields = new FormData(event.currentTarget);
        const password = String(fields.get('password'));
        setError('');
        setNotice('');
        setBusy(true);
        try {
            if (register) {
                await api.register(email.trim(), password, String(fields.get('name')).trim());
                setRegister(false);
                setNotice('Account created. Sign in to open your workspace.');
                requestAnimationFrame(() => input.current?.focus());
            } else {
                await api.login(email.trim(), password);
                await onSignIn();
            }
        } catch (error) { setError(errorText(error)); }
        finally { setBusy(false); }
    }

    return <main className="auth-page">
        <div className="auth-container">
            <div className="brand">
                <span className="brand-mark" aria-hidden="true" />
                <h1>ContractBuddy</h1>
                <p>Ask a question about a contract and go straight to the wording behind the answer.</p>
            </div>
            <section className="auth-card" aria-label="Account access">
                <div className="auth-tabs">
                    {[false, true].map((mode) => <button key={String(mode)} type="button"
                        className={'tab-btn' + (register === mode ? ' active' : '')}
                        aria-pressed={register === mode} disabled={busy}
                        onClick={() => { setRegister(mode); setError(''); setNotice(''); }}>
                        {mode ? 'Create account' : 'Sign in'}
                    </button>)}
                </div>
                {notice && <p className="alert alert-success" role="status">{notice}</p>}
                {error && <p className="alert alert-danger" role="alert">{error}</p>}
                <form key={String(register)} onSubmit={submit}>
                    {register && <div className="form-group">
                        <label htmlFor="name">Full name</label>
                        <input id="name" name="name" autoComplete="name" required maxLength={120} />
                    </div>}
                    <div className="form-group">
                        <label htmlFor="email">Email address</label>
                        <input id="email" type="email" autoComplete="email" required
                            value={email} onChange={event => setEmail(event.target.value)} />
                    </div>
                    <div className="form-group">
                        <label htmlFor="password">Password</label>
                        <input ref={input} id="password" name="password" type="password" required
                            minLength={register ? 8 : undefined} maxLength={72}
                            autoComplete={register ? 'new-password' : 'current-password'} />
                    </div>
                    <button className="btn btn-primary w-full" disabled={busy}>
                        {busy ? (register ? 'Creating account…' : 'Signing in…') : register ? 'Create account' : 'Sign in'}
                    </button>
                </form>
            </section>
        </div>
    </main>;
}

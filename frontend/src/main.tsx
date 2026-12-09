import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { ApiClient, errorText } from './api';
import { Account } from './Account';
import { Workspace } from './Workspace';
import type { User } from './types';
import './styles.css';

function App() {
    const [user, setUser] = useState<User | null>(null);
    const [api] = useState(() => new ApiClient(() => setUser(null)));
    const [starting, setStarting] = useState(api.signedIn);
    const [error, setError] = useState('');

    async function loadAccount() {
        setStarting(true);
        setError('');
        try { setUser(await api.getMe()); }
        catch (error) { if (api.signedIn) setError(errorText(error)); }
        finally { setStarting(false); }
    }

    useEffect(() => { if (api.signedIn) void loadAccount(); }, []);

    if (starting || error) return <main className="auth-page">
        {error ? <div className="auth-card"><p role="alert">{error}</p>
            <button className="btn btn-primary mt-3" onClick={loadAccount}>Retry loading account</button></div>
            : <p role="status">Opening workspace…</p>}
    </main>;
    return user ? <Workspace api={api} user={user} />
        : <Account api={api} onSignIn={loadAccount} />;
}

createRoot(document.getElementById('root')!).render(<App />);

const assert = require('node:assert/strict');
const test = require('node:test');

async function client(fetch, XMLHttpRequest, onExpire = () => assert.fail('Unexpected session expiry')) {
    const { ApiClient } = await import('../src/api.ts');
    const store = (items = []) => {
        const data = new Map(items);
        return {
            getItem: key => data.get(key),
            setItem: (key, value) => data.set(key, value),
            removeItem: key => data.delete(key),
        };
    };
    Object.assign(globalThis, {
        fetch, XMLHttpRequest,
        sessionStorage: store([['access_token', 'old'], ['refresh_token', 'refresh']]),
        localStorage: store(),
    });
    return new ApiClient(onExpire);
}

function stream(parts) {
    return new Response(new ReadableStream({
        start(controller) {
            for (const part of parts) controller.enqueue(new TextEncoder().encode(part));
            controller.close();
        }
    }));
}

test('parallel requests share one refresh and replay with the new access token', async () => {
    let refreshCount = 0;
    const api = await client(async (url, options) => {
        if (url === '/api/auth/refresh') {
            refreshCount += 1;
            return Response.json({ access_token: 'new', refresh_token: 'next' });
        }
        return options.headers.get('Authorization') === 'Bearer new'
            ? Response.json({ status: 'ready' })
            : new Response(null, { status: 401 });
    });
    const results = await Promise.all([
        api.getDocumentStatus('one'), api.getDocumentStatus('two'),
    ]);
    assert.equal(refreshCount, 1);
    assert.deepEqual(results.map(item => item.status), ['ready', 'ready']);
});

test('a pending request is not replayed after signing in as a different account', async () => {
    let finish;
    const response = new Promise(resolve => { finish = resolve; });
    let requests = 0;
    const api = await client(async url => {
        if (url === '/api/auth/logout') return new Response(null, { status: 204 });
        if (url === '/api/auth/login') return Response.json({ access_token: 'other', refresh_token: 'next' });
        requests++;
        return response;
    }, undefined, () => {});
    const original = api.getDocumentStatus('original-account');
    await api.logout();
    await api.login('other@example.com', 'test-password');
    finish(new Response(null, { status: 401 }));
    await assert.rejects(original, /sign-in changed/);
    assert.equal(requests, 1);
});

test('reads a split SSE answer and loads its cited passage by ID', async () => {
    const api = await client(async url => {
        if (url.endsWith('/messages')) {
            return stream([
                'event: token\r\ndata: {"t":"Net 30 ',
                '[S1]"}\r\n\r\nevent: done\r\n',
                'data: {"citations":[{"marker":"S1","chunk_id":"payment"}]}\r\n\r\n',
            ]);
        }
        assert.equal(url, '/api/documents/doc/passages?offset=0&limit=12&chunk_id=payment');
        return Response.json([{ id: 'payment', content: 'Payment is due Net 30.' }]);
    });
    const answer = await api.ask('chat', 'What are the payment terms?');
    assert.equal(answer.content, 'Net 30 [S1]');
    const [source] = await api.getPassages('doc', 0, answer.citations[0].chunk_id);
    assert.match(source.content, /Net 30/);
});

test('a failed or truncated response never returns a finished answer', async () => {
    const interrupted = await client(async () => stream(['event: token\ndata: {"t":"partial"}\n\n']));
    await assert.rejects(interrupted.ask('chat', 'Payment?'), /ended before/);
    const rejected = await client(async () => stream(['event: error\ndata: {"message":"Please retry"}\n\n']));
    await assert.rejects(rejected.ask('chat', 'Payment?'), /Please retry/);
});

test('upload reports progress, exposes errors, and accepts a retry', async () => {
    let attempts = 0;
    class Xhr extends EventTarget {
        constructor() { super(); this.upload = new EventTarget(); }
        open(method, url) { assert.equal(method, 'POST'); assert.equal(url, '/api/documents'); }
        setRequestHeader(name, value) { assert.equal(value, 'Bearer old'); }
        send(form) {
            assert.equal(form.get('file').name, 'contract.pdf');
            const progress = new Event('progress');
            Object.assign(progress, { lengthComputable: true, loaded: 1, total: 2 });
            this.upload.dispatchEvent(progress);
            attempts += 1;
            this.status = attempts === 1 ? 503 : 201;
            this.response = attempts === 1
                ? { error: { message: 'Upload service unavailable' } }
                : { id: 'contract', status: 'queued' };
            this.dispatchEvent(new Event('load'));
        }
    }
    const api = await client(null, Xhr);
    const file = new File(['test'], 'contract.pdf', { type: 'application/pdf' });
    const progress = [];
    await assert.rejects(api.uploadDocument(file, value => progress.push(value)), /unavailable/);
    assert.equal((await api.uploadDocument(file, value => progress.push(value))).status, 'queued');
    assert.deepEqual(progress, [50, 50]);
});

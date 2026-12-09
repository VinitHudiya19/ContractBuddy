const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { randomBytes } = require('node:crypto');
const { once } = require('node:events');
const fs = require('node:fs/promises');
const { createServer } = require('node:net');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const { setTimeout: delay } = require('node:timers/promises');
const { chromium } = require('playwright-core');

const root = path.resolve(__dirname, '../..');
const agreement = path.join(root, 'samples', 'service-agreement.pdf');
const reviewer = { email: 'reviewer@example.com', password: 'test-review-password', full_name: 'Demo Reviewer' };
const normalize = text => text.replace(/\s+/g, ' ').trim();

test('reviews a real PDF with FastAPI and checks account isolation', { timeout: 240000 }, async () => {
    const temporary = await fs.mkdtemp(path.join(os.tmpdir(), 'contractbuddy-e2e-'));
    const socket = createServer().listen(0, '127.0.0.1');
    await once(socket, 'listening');
    const { port } = socket.address();
    await new Promise(resolve => socket.close(resolve));
    const origin = 'http://127.0.0.1:' + port;
    const server = spawn(process.env.TEST_PYTHON || 'python', [
        '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(port),
    ], {
        cwd: path.join(root, 'backend'),
        env: {
            ...process.env,
            APP_ENV: 'development',
            DATABASE_URL: 'sqlite+aiosqlite:///' + path.join(temporary, 'db.sqlite3').replaceAll('\\', '/'),
            UPLOAD_DIR: path.join(temporary, 'files'),
            VECTOR_STORE: 'sql',
            JWT_SECRET: randomBytes(32).toString('hex'),
            REDIS_URL: '',
            GROQ_API_KEY: '',
            PYTHONDONTWRITEBYTECODE: '1',
            OMP_NUM_THREADS: '2',
        },
    });
    let logs = '';
    let failure;
    server.on('error', error => { failure = error; });
    server.stderr.on('data', data => { logs = (logs + data).slice(-6000); });
    server.stdout.resume();
    let browser;
    try {
        const deadline = Date.now() + 30000;
        while (true) {
            if (failure || server.exitCode !== null || Date.now() > deadline) {
                throw failure ?? new Error('FastAPI did not start.\n' + logs);
            }
            const health = await fetch(origin + '/health', { signal: AbortSignal.timeout(1500) }).catch(() => null);
            if (health?.ok) break;
            await delay(300);
        }
        browser = await chromium.launch({ channel: process.env.BROWSER_CHANNEL || 'msedge' });
        const page = await browser.newPage({ viewport: { width: 1350, height: 850 } });
        const errors = [];
        page.on('pageerror', error => errors.push(error.message));
        const response = await page.goto(origin);
        assert.match(response.headers()['content-security-policy'], /form-action 'self'/);
        const account = page.getByRole('region', { name: 'Account access' });
        await account.getByRole('button', { name: 'Create account', exact: true }).click();
        const form = account.locator('form');
        await form.getByLabel('Full name').fill(reviewer.full_name);
        await form.getByLabel('Email address').fill(reviewer.email);
        await form.getByLabel('Password').fill('short');
        assert.equal(await form.getByLabel('Password').evaluate(input => input.validity.tooShort), true);
        await form.getByLabel('Password').fill(reviewer.password);
        await form.getByRole('button', { name: 'Create account' }).click();
        await page.getByText('Account created. Sign in to open your workspace.').waitFor();
        await form.getByLabel('Password').fill(reviewer.password);
        await form.getByRole('button', { name: 'Sign in' }).click();
        await page.getByRole('heading', { name: 'Overview' }).waitFor();

        await page.getByRole('button', { name: 'Upload a document' }).click();
        const library = page.getByRole('dialog', { name: 'Document library' });
        await library.getByLabel('Choose PDF or DOCX documents').setInputFiles(agreement);
        await library.getByText('Ready', { exact: true }).waitFor({ timeout: 120000 });
        await library.getByRole('button', { name: /^service-agreement\.pdf/ }).click();
        const question = page.getByRole('textbox', { name: 'Question about your documents' });
        await question.fill('What are the payment terms?');
        await page.getByRole('button', { name: 'Send', exact: true }).click();
        const source = page.locator('.citation-chip').first();
        await source.waitFor({ timeout: 60000 });
        await source.click();
        const quote = page.locator('.cited-quote');
        await quote.waitFor();
        assert.match(normalize(await quote.textContent()), /Net 30 days/);
        assert.ok(normalize(await page.locator('.message.assistant').textContent()).includes(normalize(await quote.textContent())));
        if (process.env.UI_SCREENSHOT_DIR) {
            await fs.mkdir(process.env.UI_SCREENSHOT_DIR, { recursive: true });
            await page.screenshot({ path: path.join(process.env.UI_SCREENSHOT_DIR, 'contract-review.png') });
        }
        const download = page.waitForEvent('download');
        await page.getByRole('button', { name: 'Download original' }).click();
        assert.deepEqual(await fs.readFile(await (await download).path()), await fs.readFile(agreement));

        await page.setViewportSize({ width: 390, height: 844 });
        await page.getByRole('button', { name: 'Close source reader' }).click();
        await source.click();
        await quote.waitFor();
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
        await page.getByRole('button', { name: 'Close source reader' }).click();

        const token = await page.evaluate(() => sessionStorage.getItem('access_token'));
        const documentsResponse = await fetch(origin + '/api/documents', { headers: { Authorization: 'Bearer ' + token } });
        assert.equal(documentsResponse.headers.get('cache-control'), 'no-store');
        const [document] = await documentsResponse.json();
        const other = { ...reviewer, email: 'other@example.com' };
        const post = (route, body) => fetch(origin + route, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
        });
        assert.equal((await post('/api/auth/register', other)).status, 201);
        const { access_token } = await (await post('/api/auth/login', other)).json();
        const headers = { Authorization: 'Bearer ' + access_token };
        assert.equal((await fetch(origin + '/api/documents/' + document.id + '/file', { headers })).status, 404);
        assert.deepEqual(await (await fetch(origin + '/api/documents', { headers })).json(), []);

        await page.getByRole('button', { name: 'Toggle navigation' }).click();
        await page.getByRole('button', { name: 'Overview' }).click();
        await page.getByRole('button', { name: /service-agreement\.pdf/ }).last().click();
        await source.waitFor();
        assert.deepEqual(errors, []);
    } finally {
        try { await browser?.close(); }
        finally {
            if (server.pid && server.exitCode === null && server.signalCode === null) {
                const closed = once(server, 'exit');
                server.kill();
                await closed;
            }
            await fs.rm(temporary, { recursive: true, force: true, maxRetries: 3 });
        }
    }
});

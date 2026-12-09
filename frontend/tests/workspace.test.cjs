const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const test = require('node:test');
const { chromium } = require('playwright-core');

const frontend = path.resolve(__dirname, '../dist');
const origin = 'http://localhost:57420';
const document = {
    id: 'contract', filename: 'service.pdf', status: 'queued', file_type: 'pdf',
    file_size_bytes: 1024, page_count: 1, chunk_count: 1, has_original: true,
};
const passage = {
    id: 'payment', chunk_index: 0, page_number: 1, section: 'Payment', clause_number: '4.2(b)',
    content: '4.2(b) Payment. Invoices are payable within 30 days.',
};
const citation = { marker: 'S1', document_id: document.id, filename: document.filename,
    page: 1, chunk_id: passage.id, clause_number: passage.clause_number,
    snippet: 'Invoices are payable within 30 days.' };
const conversation = { id: 'chat', title: document.filename, document_scope: [document.id],
    updated_at: '2026-11-01T12:00:00Z' };

const secondCitation = { ...citation, marker: 'S2' };
const richAnswer = [
    '### Payment obligations',
    'Invoices are due in **30 days** [S1].',
    '',
    '| Topic | Detail |',
    '| --- | --- |',
    '| Payment | 30 days [S1, S2] |',
    '',
    '1. Check the payment window.',
    '2. Read the cited passage.',
    '',
    '<example>Plain text</example>',
].join('\n');

test('reviews documents, citations, and clause analysis on desktop and mobile', async () => {
    const browser = await chromium.launch({ channel: process.env.BROWSER_CHANNEL || 'msedge' });
    try {
        const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
        const uncaught = [];
        const thirdParty = [];
        const calls = [];
        let status = null;
        let holdIndexing = false;
        let showDocumentInLibrary = true;
        let savedConversation;
        let failHistory = true;
        let releaseScope;
        const scopeRequest = new Promise(resolve => { releaseScope = resolve; });
        let asks = 0;
        let analysis = null;
        const screenshot = async name => {
            if (process.env.UI_SCREENSHOT_DIR) {
                await page.screenshot({ path: path.join(process.env.UI_SCREENSHOT_DIR, name + '.png') });
            }
        };
        page.on('pageerror', error => uncaught.push(error.message));
        await page.route('**/*', async route => {
            const request = route.request();
            const url = new URL(request.url());
            const endpoint = url.pathname;
            const method = request.method();
            const json = (value, status = 200) => route.fulfill({ json: value, status });
            if (url.origin !== origin) {
                thirdParty.push(url.origin);
                return route.fulfill({ status: 204 });
            }
            if (endpoint === '/api/auth/register') return json({ id: 'user' }, 201);
            if (endpoint === '/api/auth/login') return json({ access_token: 'access', refresh_token: 'refresh' });
            if (endpoint === '/api/me') return json({ full_name: 'Test User', email: 'test@example.com' });
            if (endpoint === '/api/documents' && method === 'POST') {
                status = 'queued';
                return json({ ...document, status }, 201);
            }
            if (endpoint === '/api/documents') return json(status && showDocumentInLibrary ? [{ ...document, status }] : []);
            if (endpoint === '/api/reindex') {
                assert.deepEqual(request.postDataJSON(), { document_id: document.id });
                status = 'queued';
                return json({ document_id: document.id, status });
            }
            if (endpoint === '/api/documents/contract/status') {
                if (!holdIndexing) status = status === 'queued' ? 'processing' : 'ready';
                return json({ id: document.id, status });
            }
            if (endpoint === '/api/documents/contract') return json({ ...document, status });
            if (endpoint === '/api/documents/contract/file') {
                return route.fulfill({ contentType: 'application/pdf', body: '%PDF-test' });
            }
            if (endpoint === '/api/documents/contract/passages') {
                calls.push(url.searchParams.get('chunk_id'));
                return json([passage]);
            }
            if (endpoint === '/api/conversations' && method === 'POST') {
                assert.deepEqual(request.postDataJSON().document_scope, [document.id]);
                savedConversation = conversation;
                return json(conversation, 201);
            }
            if (endpoint === '/api/conversations') return json(savedConversation ? [savedConversation] : []);
            if (endpoint === '/api/conversations/chat' && method === 'PATCH') {
                await scopeRequest;
                const scope = request.postDataJSON().document_scope;
                savedConversation = { ...conversation, document_scope: scope.length ? scope : null };
                return json(savedConversation);
            }
            if (endpoint === '/api/contracts' && method === 'POST') {
                analysis = {
                    id: 'analysis', title: 'Service terms', filename: 'service.pdf', analysis_source: 'rules',
                    health_score: 30, risk_score: 70, payment_terms: '30 days', missing_clauses: ['Renewal'],
                    obligations: ['Pay invoices'], parties: ['Customer'], action_items: [], auto_tags: [],
                    compliance_flags: ['Payment'],
                };
                return json(analysis, 201);
            }
            if (endpoint === '/api/contracts') return json(analysis ? [analysis] : []);
            if (endpoint === '/api/contracts/analysis/analyze') return json(analysis);
            if (endpoint === '/api/conversations/chat/messages' && method === 'GET') {
                if (failHistory) {
                    failHistory = false;
                    return json({ detail: 'Messages are temporarily unavailable.' }, 503);
                }
                return json([]);
            }
            if (endpoint === '/api/conversations/chat/messages') {
                asks += 1;
                const body = asks === 1
                    ? 'event: error\ndata: {"message":"Try again shortly."}\n\n'
                    : 'event: token\ndata: ' + JSON.stringify({ t: richAnswer }) + '\n\n' +
                      'event: done\ndata: ' + JSON.stringify({ citations: [citation, secondCitation] }) + '\n\n';
                return route.fulfill({ contentType: 'text/event-stream', body });
            }
            if (endpoint === '/favicon.ico') return route.fulfill({ status: 204 });
            const type = { '.html': 'text/html', '.css': 'text/css', '.js': 'application/javascript' };
            const extension = path.extname(endpoint);
            if (!type[extension] || !/^\/(?:index\.html|assets\/[\w-]+\.(?:js|css))$/.test(endpoint)) {
                return route.fulfill({ status: 404 });
            }
            return route.fulfill({
                contentType: type[extension], body: await fs.readFile(path.join(frontend, endpoint.slice(1))),
            });
        });
        await page.goto(origin + '/index.html');
        await page.getByRole('button', { name: 'Create account', exact: true }).click();
        const registration = page.locator('form');
        await registration.getByLabel('Full name').fill('Test User');
        await registration.getByLabel('Email address').fill('test@example.com');
        await registration.getByLabel('Password').fill('test-password');
        await registration.getByRole('button', { name: 'Create account' }).click();
        await page.getByText('Account created. Sign in to open your workspace.').waitFor();
        const signIn = page.locator('form');
        assert.equal(await signIn.getByLabel('Email Address').inputValue(), 'test@example.com');
        await signIn.getByLabel('Password', { exact: true }).fill('test-password');
        await signIn.getByRole('button', { name: 'Sign in', exact: true }).click();
        await page.getByRole('heading', { name: 'Overview' }).waitFor();
        await page.getByText('Upload a PDF or DOCX to start a review.', { exact: true }).waitFor();
        await screenshot('overview');

        await page.getByRole('button', { name: 'Upload a document' }).click();
        const library = page.getByRole('dialog', { name: 'Document library' });
        await library.locator('input[type=file]').setInputFiles({
            name: 'service.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-test'),
        });
        await library.getByText('Queued', { exact: true }).waitFor();
        await library.getByText('Indexing', { exact: true }).waitFor();
        await library.getByText('Ready', { exact: true }).waitFor();
        await library.getByRole('button', { name: 'Reindex' }).click();
        await library.getByText('Queued', { exact: true }).waitFor();
        await library.getByText('Ready', { exact: true }).waitFor();
        await library.getByRole('button', { name: /^service\.pdf / }).click();
        await page.getByText(passage.content, { exact: true }).waitFor();
        const retryHistory = page.getByRole('button', { name: 'Retry loading messages' });
        await retryHistory.waitFor();
        assert.equal(await page.getByRole('button', { name: 'Send' }).isDisabled(), true);
        await retryHistory.click();

        await page.getByRole('button', { name: 'Explain payment obligations' }).click();
        await page.getByRole('button', { name: 'Send' }).click();
        await page.getByText('Try again shortly.', { exact: true }).waitFor();
        const composer = page.getByRole('textbox', { name: 'Question about your documents' });
        assert.equal(await composer.inputValue(), 'Explain payment obligations');
        await page.getByRole('button', { name: 'Retry question' }).click();
        await page.getByRole('heading', { name: 'Payment obligations', exact: true }).waitFor();
        await page.getByRole('table').getByRole('button', { name: /View source S2/ }).waitFor();
        assert.equal(await page.locator('.message-bubble example').count(), 0);
        await page.getByText('<example>Plain text</example>', { exact: true }).waitFor();
        await page.getByRole('button', { name: 'S1 · Clause 4.2(b) · Page 1' }).click();
        await page.locator('.passage.highlighted').waitFor();
        assert.equal(await page.locator('.cited-quote').textContent(), citation.snippet);
        assert.ok(calls.includes('payment'));
        await screenshot('review');
        const downloaded = page.waitForEvent('download');
        await page.getByRole('button', { name: 'Download original' }).click();
        assert.equal((await downloaded).suggestedFilename(), 'service.pdf');
        await page.getByRole('button', { name: 'Close source reader' }).click();
        await page.getByRole('button', { name: 'Open document' }).click();
        await page.getByText(passage.content, { exact: true }).waitFor();
        holdIndexing = true;
        await page.getByRole('button', { name: 'Document library', exact: true }).click();
        await library.getByRole('button', { name: 'Reindex' }).click();
        await library.getByText('Queued', { exact: true }).waitFor();
        await library.getByRole('button', { name: 'Close dialog' }).click();
        const scopeMenu = page.getByText('Search scope', { exact: true });
        await scopeMenu.click();
        const queued = page.getByRole('checkbox', { name: 'service.pdf (Queued)' });
        await queued.waitFor();
        assert.equal(await queued.isChecked(), true);
        await page.keyboard.press('Escape');

        showDocumentInLibrary = false;
        await page.getByRole('button', { name: 'Document library', exact: true }).click();
        await library.getByText('No documents yet. Add a contract above to start a review.').waitFor();
        await library.getByRole('button', { name: 'Close dialog' }).click();
        await scopeMenu.click();
        const selected = page.getByRole('checkbox', { name: 'Selected document (outside this list)' });
        await selected.waitFor();
        assert.equal(await selected.isChecked(), true);
        await selected.uncheck();
        await composer.fill('Check scope before sending');
        const applyScope = page.getByRole('button', { name: 'Apply scope' });
        await applyScope.click();
        assert.equal(await composer.isDisabled(), true);
        assert.equal(await applyScope.isDisabled(), true);
        releaseScope();
        await page.getByText('All ready documents', { exact: true }).waitFor();
        assert.deepEqual(savedConversation.document_scope, null);
        status = 'ready';
        holdIndexing = false;
        showDocumentInLibrary = true;

        await page.getByRole('button', { name: 'Clause analysis' }).click();
        const analysisDialog = page.getByRole('dialog', { name: 'Contract analysis' });
        await analysisDialog.getByLabel('Contract title').fill('Service terms');
        await analysisDialog.locator('input[type=file]').setInputFiles({
            name: 'service.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-test'),
        });
        await analysisDialog.getByRole('button', { name: 'Upload & analyze' }).click();
        await analysisDialog.getByText('Rule-based analysis', { exact: true }).waitFor();
        await analysisDialog.getByRole('button', { name: 'Re-analyze' }).click();
        await analysisDialog.getByText('Analysis refreshed.', { exact: true }).waitFor();
        await analysisDialog.getByRole('button', { name: 'Close dialog' }).click();

        await page.setViewportSize({ width: 768, height: 900 });
        await page.getByRole('button', { name: 'Toggle navigation' }).waitFor();
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 768);
        await page.setViewportSize({ width: 390, height: 844 });
        await screenshot('mobile-chat');
        await page.getByRole('button', { name: 'S1 · Clause 4.2(b) · Page 1' }).click();
        await page.locator('.passage.highlighted').waitFor();
        await screenshot('mobile-source');
        await page.getByRole('button', { name: 'Close source reader' }).click();
        assert.equal(await page.getByRole('button', { name: 'S1 · Clause 4.2(b) · Page 1' }).evaluate(
            element => element === element.ownerDocument.activeElement
        ), true);
        await page.getByRole('button', { name: 'Toggle navigation' }).click();
        await page.getByRole('button', { name: 'Sign out' }).waitFor();
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
        await page.setViewportSize({ width: 320, height: 720 });
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);
        assert.deepEqual(thirdParty, []);
        assert.deepEqual(uncaught, []);
    } finally {
        await browser.close();
    }
});

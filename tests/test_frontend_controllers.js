'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const REPO_ROOT = path.resolve(__dirname, '..');
const SERVICES_JS_PATH = path.join(REPO_ROOT, 'app', 'static', 'services.js');
const SCRIPT_JS_PATH = path.join(REPO_ROOT, 'app', 'static', 'script.js');

const SERVICES_JS_SOURCE = fs.readFileSync(SERVICES_JS_PATH, 'utf8');
const SCRIPT_JS_SOURCE = fs.readFileSync(SCRIPT_JS_PATH, 'utf8');

/**
 * Minimal D3.2 runtime-seam DOM & Socket.IO fake for loading unmodified browser scripts via node:vm.
 */
class FakeClassList {
    constructor(element) {
        this._element = element;
        this._set = new Set();
    }

    _syncFromString(str) {
        this._set = new Set(String(str || '').split(/\s+/).filter(Boolean));
    }

    _toString() {
        return Array.from(this._set).join(' ');
    }

    add(...tokens) {
        for (const token of tokens) {
            if (token) this._set.add(token);
        }
    }

    remove(...tokens) {
        for (const token of tokens) {
            this._set.delete(token);
        }
    }

    toggle(token, force) {
        if (force === undefined) {
            if (this._set.has(token)) {
                this._set.delete(token);
                return false;
            }
            this._set.add(token);
            return true;
        }
        if (force) {
            this._set.add(token);
            return true;
        }
        this._set.delete(token);
        return false;
    }

    contains(token) {
        return this._set.has(token);
    }
}

class FakeTextNode {
    constructor(text) {
        this.nodeType = 3;
        this.textContent = String(text);
        this.parentNode = null;
    }
}

class FakeElement {
    constructor(tagName, ownerDocument) {
        this.nodeType = 1;
        this.tagName = String(tagName).toUpperCase();
        this.ownerDocument = ownerDocument;
        this.parentNode = null;
        this.children = [];
        this.attributes = new Map();
        this.listeners = new Map();
        this.classList = new FakeClassList(this);
        this.style = {};
        this.hidden = false;
        this.disabled = false;
        this.checked = false;
        this.value = '';
        this.type = '';
        this._textContent = '';
    }

    get id() {
        return this.attributes.get('id') || '';
    }

    set id(val) {
        const str = String(val);
        this.attributes.set('id', str);
        if (this.ownerDocument && str) {
            this.ownerDocument._registerId(str, this);
        }
    }

    get className() {
        return this.classList._toString();
    }

    set className(val) {
        this.classList._syncFromString(val);
    }

    get firstChild() {
        return this.children.length > 0 ? this.children[0] : null;
    }

    get textContent() {
        if (this.children.length === 0) {
            return this._textContent;
        }
        return this.children.map((child) => child.textContent).join('');
    }

    set textContent(val) {
        this.children = [];
        this._textContent = String(val == null ? '' : val);
    }

    get innerHTML() {
        return '';
    }

    set innerHTML(val) {
        this.ownerDocument.innerHTMLWrites.push({
            tagName: this.tagName,
            id: this.id,
            value: String(val),
        });
        this.children = [];
        this._textContent = String(val);
    }

    setAttribute(name, val) {
        const str = String(val);
        if (name === 'id') {
            this.id = str;
            return;
        }
        if (name === 'class') {
            this.className = str;
            return;
        }
        this.attributes.set(name, str);
    }

    getAttribute(name) {
        if (name === 'class') return this.className;
        return this.attributes.has(name) ? this.attributes.get(name) : null;
    }

    appendChild(child) {
        if (child.parentNode && typeof child.parentNode.removeChild === 'function') {
            child.parentNode.removeChild(child);
        }
        child.parentNode = this;
        this.children.push(child);
        return child;
    }

    removeChild(child) {
        const idx = this.children.indexOf(child);
        if (idx !== -1) {
            this.children.splice(idx, 1);
            child.parentNode = null;
        }
        return child;
    }

    remove() {
        if (this.parentNode) {
            this.parentNode.removeChild(this);
        }
    }

    addEventListener(eventName, handler) {
        if (!this.listeners.has(eventName)) {
            this.listeners.set(eventName, []);
        }
        this.listeners.get(eventName).push(handler);
    }

    dispatchEvent(event) {
        const evt = Object.assign(
            {
                type: '',
                target: this,
                preventDefault() {
                    this.defaultPrevented = true;
                },
                defaultPrevented: false,
            },
            event
        );
        let current = this;
        while (current) {
            const handlers = current.listeners ? current.listeners.get(evt.type) : null;
            if (handlers) {
                for (const fn of handlers.slice()) {
                    fn(evt);
                }
            }
            current = current.parentNode;
        }
        return evt;
    }

    matches(selector) {
        if (selector.startsWith('.')) {
            return this.classList.contains(selector.slice(1));
        }
        if (selector.startsWith('#')) {
            return this.id === selector.slice(1);
        }
        return this.tagName === selector.toUpperCase();
    }

    closest(selector) {
        let current = this;
        while (current) {
            if (current.nodeType === 1 && current.matches(selector)) {
                return current;
            }
            current = current.parentNode;
        }
        return null;
    }

    querySelectorAll(selector) {
        const results = [];
        const walk = (node) => {
            for (const child of node.children) {
                if (child.nodeType !== 1) continue;
                if (child.matches(selector)) {
                    results.push(child);
                }
                walk(child);
            }
        };
        walk(this);
        return results;
    }

    querySelector(selector) {
        const all = this.querySelectorAll(selector);
        return all.length > 0 ? all[0] : null;
    }
}

class FakeDocument {
    constructor() {
        this._elementsById = new Map();
        this.listeners = new Map();
        this.innerHTMLWrites = [];
        this.visibilityState = 'visible';
        this.body = new FakeElement('body', this);
        this.activeElement = this.body;
    }

    _registerId(id, el) {
        this._elementsById.set(id, el);
    }

    createElement(tagName) {
        return new FakeElement(tagName, this);
    }

    createTextNode(text) {
        return new FakeTextNode(text);
    }

    getElementById(id) {
        return this._elementsById.get(id) || null;
    }

    addEventListener(eventName, handler) {
        if (!this.listeners.has(eventName)) {
            this.listeners.set(eventName, []);
        }
        this.listeners.get(eventName).push(handler);
    }

    dispatchEvent(event) {
        const handlers = this.listeners.get(event.type) || [];
        for (const fn of handlers.slice()) {
            fn(event);
        }
    }
}

class FakeSocket {
    constructor() {
        this.handlers = new Map();
    }

    on(eventName, handler) {
        if (!this.handlers.has(eventName)) {
            this.handlers.set(eventName, []);
        }
        this.handlers.get(eventName).push(handler);
    }

    trigger(eventName, payload) {
        const list = this.handlers.get(eventName) || [];
        for (const fn of list.slice()) {
            fn(payload);
        }
    }
}

function makeJsonResponse(status, body) {
    return {
        status,
        ok: status >= 200 && status < 300,
        async json() {
            if (body instanceof Error) {
                throw body;
            }
            return body;
        },
    };
}

async function flushMicrotasks(rounds = 8) {
    for (let i = 0; i < rounds; i += 1) {
        await Promise.resolve();
    }
}

function createSampleServicesPayload(overrides = {}) {
    const services = overrides.services || [
        { id: 'facebook', name: 'Facebook', category: 'Social Media', icon: 'fab fa-facebook', enabled: true },
        { id: 'instagram', name: 'Instagram', category: 'Social Media', icon: 'fab fa-instagram', enabled: false },
        { id: 'youtube', name: 'YouTube', category: 'Video / Streaming', icon: 'fab fa-youtube', enabled: true },
        { id: 'discord', name: 'Discord', category: 'Messaging', icon: 'fab fa-discord', enabled: false },
        { id: 'playstation', name: 'PlayStation', category: 'Gaming', icon: 'fab fa-playstation', enabled: false },
    ];
    const activeCount = overrides.active_count !== undefined
        ? overrides.active_count
        : services.filter((s) => s.enabled).length;
    return {
        services,
        categories: overrides.categories || ['Social Media', 'Video / Streaming', 'Messaging', 'Gaming'],
        active_count: activeCount,
        total_count: overrides.total_count !== undefined ? overrides.total_count : services.length,
    };
}

function mountServicesDom(doc) {
    const make = (tag, id, attrs = {}) => {
        const el = doc.createElement(tag);
        if (id) el.id = id;
        for (const [k, v] of Object.entries(attrs)) {
            if (k === 'hidden') el.hidden = v;
            else if (k === 'textContent') el.textContent = v;
            else el.setAttribute(k, v);
        }
        doc.body.appendChild(el);
        return el;
    };

    make('div', 'connection-badge', { class: 'connection-badge' });
    make('span', 'connection-text', { textContent: 'Live Sync' });
    make('button', 'refresh-btn');
    make('div', 'services-summary', { textContent: 'Loading services...' });
    make('div', 'master-status-banner', { class: 'master-status-banner loading' });
    make('i', 'master-status-icon', { class: 'fas fa-spinner' });
    make('div', 'master-status-title');
    make('div', 'master-status-text');
    make('input', 'service-search');
    const filters = make('div', 'category-filters');
    for (const cat of ['All', 'Social Media', 'Video / Streaming', 'Messaging', 'Gaming']) {
        const btn = doc.createElement('button');
        btn.className = cat === 'All' ? 'category-pill active' : 'category-pill';
        btn.setAttribute('data-category', cat);
        btn.setAttribute('aria-pressed', cat === 'All' ? 'true' : 'false');
        btn.textContent = cat;
        filters.appendChild(btn);
    }
    make('div', 'services-loading', { hidden: false });
    make('div', 'services-error', { hidden: true });
    make('span', 'services-error-message');
    make('button', 'services-retry-btn');
    make('div', 'services-empty', { hidden: true });
    make('div', 'services-list');
    make('div', 'toast-container');
}

function mountDashboardDom(doc) {
    const make = (tag, id, attrs = {}) => {
        const el = doc.createElement(tag);
        if (id) el.id = id;
        for (const [k, v] of Object.entries(attrs)) {
            if (k === 'textContent') el.textContent = v;
            else el.setAttribute(k, v);
        }
        doc.body.appendChild(el);
        return el;
    };

    make('div', 'connection-badge', { class: 'connection-badge' });
    make('span', 'connection-text', { textContent: 'Live Sync' });
    make('button', 'refresh-btn');
    make('div', 'status-hero', { class: 'status-hero loading' });
    make('i', 'status-icon');
    make('div', 'status-display', { class: 'status-indicator status-blocked', textContent: 'Loading...' });
    make('div', 'status-headline', { textContent: 'Checking Status...' });
    make('div', 'status-detail');
    make('button', 'main-action-btn');
    make('span', 'btn-text');
    make('div', 'btn-loader');
    make('span', 'filter-group-value', { textContent: 'Social' });
    make('span', 'last-sync-time', { textContent: 'Connecting...' });
    make('div', 'toast-container');
}

function bootController(source, filename, mountDomFn, fetchImpl) {
    const doc = new FakeDocument();
    mountDomFn(doc);

    const socket = new FakeSocket();
    const fetchCalls = [];
    const scheduledTimers = [];
    const windowObj = {
        location: { href: filename === 'services.js' ? '/services' : '/' },
    };

    const sandbox = {
        window: windowObj,
        document: doc,
        navigator: {},
        console: { log() {}, warn() {}, error() {} },
        io: () => socket,
        fetch: async (url, options = {}) => {
            fetchCalls.push({ url, options });
            return fetchImpl(url, options);
        },
        setTimeout: (fn, delay) => {
            scheduledTimers.push({ fn, delay });
            return scheduledTimers.length;
        },
        clearTimeout: () => {},
        encodeURIComponent,
        Promise,
        Set,
        Map,
        Date,
        Number,
        String,
        Boolean,
        Array,
        JSON,
    };
    sandbox.globalThis = sandbox;

    vm.runInNewContext(source, sandbox, { filename });
    doc.dispatchEvent({ type: 'DOMContentLoaded' });

    return { doc, socket, fetchCalls, windowObj, sandbox, scheduledTimers };
}

test('Services page renders grouped catalog, zero-count summary, master banner, and search/category filters', async () => {
    const zeroPayload = createSampleServicesPayload({
        services: [
            { id: 'facebook', name: 'Facebook', category: 'Social Media', icon: 'fab fa-facebook', enabled: false },
            { id: 'youtube', name: 'YouTube', category: 'Video / Streaming', icon: 'fab fa-youtube', enabled: false },
            { id: 'discord', name: 'Discord', category: 'Messaging', icon: 'fab fa-discord', enabled: false },
            { id: 'playstation', name: 'PlayStation', category: 'Gaming', icon: 'fab fa-playstation', enabled: false },
        ],
        active_count: 0,
        total_count: 4,
    });

    const { doc } = bootController(SERVICES_JS_SOURCE, 'services.js', mountServicesDom, async (url) => {
        if (url === '/api/v1/services') return makeJsonResponse(200, zeroPayload);
        if (url === '/api/v1/social/status') return makeJsonResponse(200, { status: 'Blocked' });
        throw new Error(`Unexpected URL: ${url}`);
    });

    await flushMicrotasks();

    assert.equal(doc.getElementById('services-loading').hidden, true);
    assert.equal(doc.getElementById('services-error').hidden, true);
    assert.equal(doc.getElementById('services-empty').hidden, true);
    assert.equal(doc.getElementById('services-summary').textContent, '0 of 4 services enabled');
    assert.equal(doc.getElementById('master-status-banner').classList.contains('blocked'), true);
    assert.match(doc.getElementById('master-status-text').textContent, /immediately/i);

    const listEl = doc.getElementById('services-list');
    assert.equal(listEl.querySelectorAll('.service-category-section').length, 4);
    assert.equal(listEl.querySelectorAll('.service-card').length, 4);

    // Filter by category pill ("Gaming")
    const gamingPill = doc.getElementById('category-filters')
        .querySelectorAll('.category-pill')
        .find((btn) => btn.getAttribute('data-category') === 'Gaming');
    gamingPill.dispatchEvent({ type: 'click', target: gamingPill });

    const gamingCards = listEl.querySelectorAll('.service-card');
    assert.equal(gamingCards.length, 1);
    assert.equal(gamingCards[0].getAttribute('data-service-id'), 'playstation');
    assert.equal(gamingPill.classList.contains('active'), true);
    assert.equal(gamingPill.getAttribute('aria-pressed'), 'true');

    // Combine category pill ("Gaming") + non-matching search ("face") -> empty state
    const searchInput = doc.getElementById('service-search');
    searchInput.value = 'face';
    searchInput.dispatchEvent({ type: 'input', target: searchInput });
    assert.equal(listEl.querySelectorAll('.service-card').length, 0);
    assert.equal(doc.getElementById('services-empty').hidden, false);

    // Switch back to "All" with case-insensitive search ("FACE") -> matches Facebook
    const allPill = doc.getElementById('category-filters')
        .querySelectorAll('.category-pill')
        .find((btn) => btn.getAttribute('data-category') === 'All');
    allPill.dispatchEvent({ type: 'click', target: allPill });
    searchInput.value = 'FACE';
    searchInput.dispatchEvent({ type: 'input', target: searchInput });
    const searchCards = listEl.querySelectorAll('.service-card');
    assert.equal(searchCards.length, 1);
    assert.equal(searchCards[0].getAttribute('data-service-id'), 'facebook');
    assert.equal(doc.getElementById('services-empty').hidden, true);

    // Case-insensitive search by category name ("messaging")
    searchInput.value = 'messaging';
    searchInput.dispatchEvent({ type: 'input', target: searchInput });
    const msgCards = listEl.querySelectorAll('.service-card');
    assert.equal(msgCards.length, 1);
    assert.equal(msgCards[0].getAttribute('data-service-id'), 'discord');
});

test('Services page initial and refresh load failures clear loading and render truthful error state + toast', async () => {
    // Case A: Initial HTTP 502 error
    const initial502 = bootController(SERVICES_JS_SOURCE, 'services.js', mountServicesDom, async (url) => {
        if (url === '/api/v1/services') {
            return makeJsonResponse(502, {
                error: 'Upstream Error',
                message: 'Unable to load services from Pi-hole',
            });
        }
        return makeJsonResponse(200, { status: 'Unblocked' });
    });
    await flushMicrotasks();

    assert.equal(initial502.doc.getElementById('services-loading').hidden, true);
    assert.equal(initial502.doc.getElementById('services-error').hidden, false);
    assert.equal(initial502.doc.getElementById('services-empty').hidden, true);
    assert.equal(
        initial502.doc.getElementById('services-error-message').textContent,
        'Unable to load services from Pi-hole'
    );
    assert.equal(initial502.doc.getElementById('toast-container').children.length, 1);
    assert.match(initial502.doc.getElementById('toast-container').children[0].textContent, /Unable to load services/);

    // Case B: Initial network throw
    const initialThrow = bootController(SERVICES_JS_SOURCE, 'services.js', mountServicesDom, async (url) => {
        if (url === '/api/v1/services') {
            throw new Error('ECONNREFUSED');
        }
        return makeJsonResponse(200, { status: 'Unblocked' });
    });
    await flushMicrotasks();

    assert.equal(initialThrow.doc.getElementById('services-loading').hidden, true);
    assert.equal(initialThrow.doc.getElementById('services-error').hidden, false);
    assert.equal(initialThrow.doc.getElementById('services-empty').hidden, true);
    assert.match(initialThrow.doc.getElementById('services-error-message').textContent, /Network error/i);
    assert.equal(initialThrow.doc.getElementById('toast-container').children.length, 1);

    // Case C: Refresh fails with HTTP 502, then network throw, then Retry recovers cleanly
    let servicesCallCount = 0;
    const refreshFlow = bootController(SERVICES_JS_SOURCE, 'services.js', mountServicesDom, async (url) => {
        if (url === '/api/v1/services') {
            servicesCallCount += 1;
            if (servicesCallCount === 1) return makeJsonResponse(200, createSampleServicesPayload());
            if (servicesCallCount === 2) return makeJsonResponse(502, { message: 'Pi-hole temporarily unreachable' });
            if (servicesCallCount === 3) throw new Error('ECONNRESET');
            return makeJsonResponse(200, createSampleServicesPayload());
        }
        return makeJsonResponse(200, { status: 'Blocked' });
    });
    await flushMicrotasks();
    assert.equal(refreshFlow.doc.getElementById('services-error').hidden, true);

    // Refresh -> 502
    refreshFlow.doc.getElementById('refresh-btn').dispatchEvent({ type: 'click' });
    await flushMicrotasks();
    assert.equal(refreshFlow.doc.getElementById('services-loading').hidden, true);
    assert.equal(refreshFlow.doc.getElementById('services-error').hidden, false);
    assert.equal(
        refreshFlow.doc.getElementById('services-error-message').textContent,
        'Pi-hole temporarily unreachable'
    );
    assert.equal(refreshFlow.doc.getElementById('toast-container').children.length, 1);

    // Refresh -> network throw
    refreshFlow.doc.getElementById('refresh-btn').dispatchEvent({ type: 'click' });
    await flushMicrotasks();
    assert.equal(refreshFlow.doc.getElementById('services-loading').hidden, true);
    assert.equal(refreshFlow.doc.getElementById('services-error').hidden, false);
    assert.match(refreshFlow.doc.getElementById('services-error-message').textContent, /Network error/i);
    assert.equal(refreshFlow.doc.getElementById('toast-container').children.length, 2);

    // Retry button recovers and clears error banner
    refreshFlow.doc.getElementById('services-retry-btn').dispatchEvent({ type: 'click' });
    await flushMicrotasks();
    assert.equal(refreshFlow.doc.getElementById('services-loading').hidden, true);
    assert.equal(refreshFlow.doc.getElementById('services-error').hidden, true);
});

test('Service toggle disables switch while in flight, sends POST JSON, and updates active count on success', async () => {
    let resolveToggle;
    const togglePromise = new Promise((resolve) => {
        resolveToggle = resolve;
    });

    const { doc, fetchCalls } = bootController(SERVICES_JS_SOURCE, 'services.js', mountServicesDom, async (url, options) => {
        if (url === '/api/v1/services') {
            return makeJsonResponse(200, createSampleServicesPayload({
                services: [
                    { id: 'facebook', name: 'Facebook', category: 'Social Media', icon: 'fab fa-facebook', enabled: true },
                ],
                active_count: 1,
                total_count: 1,
            }));
        }
        if (url === '/api/v1/social/status') return makeJsonResponse(200, { status: 'Blocked' });
        if (url === '/api/v1/services/facebook/toggle') {
            return togglePromise;
        }
        throw new Error(`Unexpected URL: ${url}`);
    });
    await flushMicrotasks();

    const checkbox = doc.getElementById('services-list').querySelector('.service-toggle-input');
    assert.equal(checkbox.checked, true);
    assert.equal(checkbox.disabled, false);

    // User flips toggle OFF
    checkbox.checked = false;
    checkbox.dispatchEvent({ type: 'change', target: checkbox });

    // While in flight: checkbox is disabled and POST payload is sent
    assert.equal(checkbox.disabled, true);
    const postCall = fetchCalls.find((c) => c.url === '/api/v1/services/facebook/toggle');
    assert.ok(postCall, 'Expected POST /api/v1/services/facebook/toggle');
    assert.equal(postCall.options.method, 'POST');
    assert.equal(postCall.options.headers['Content-Type'], 'application/json');
    assert.deepEqual(JSON.parse(postCall.options.body), { enabled: false });

    // Resolve with active_count === 0
    resolveToggle(makeJsonResponse(200, {
        success: true,
        service: { id: 'facebook', name: 'Facebook', category: 'Social Media', icon: 'fab fa-facebook', enabled: false },
        active_count: 0,
        total_count: 1,
    }));
    await flushMicrotasks();

    assert.equal(checkbox.disabled, false);
    assert.equal(checkbox.checked, false);
    assert.equal(doc.getElementById('services-summary').textContent, '0 of 1 services enabled');
    const toasts = doc.getElementById('toast-container').children;
    assert.equal(toasts.length, 1);
    assert.equal(toasts[0].classList.contains('toast-success'), true);
});

test('Service toggle reverts switch and shows error toast on HTTP 502, success:false, and network error', async () => {
    const failureModes = [
        {
            name: 'HTTP 502',
            respond: async () => makeJsonResponse(502, { success: false, message: 'Failed to update service in Pi-hole' }),
            expectedMsg: /Failed to update service in Pi-hole/,
        },
        {
            name: 'success:false',
            respond: async () => makeJsonResponse(200, { success: false, message: 'Pi-hole rejected toggle' }),
            expectedMsg: /Pi-hole rejected toggle/,
        },
        {
            name: 'network throw',
            respond: async () => { throw new Error('offline'); },
            expectedMsg: /Network error updating Instagram/,
        },
    ];

    for (const mode of failureModes) {
        const { doc } = bootController(SERVICES_JS_SOURCE, 'services.js', mountServicesDom, async (url) => {
            if (url === '/api/v1/services') return makeJsonResponse(200, createSampleServicesPayload());
            if (url === '/api/v1/social/status') return makeJsonResponse(200, { status: 'Blocked' });
            if (url === '/api/v1/services/instagram/toggle') return mode.respond();
            throw new Error(`Unexpected URL: ${url}`);
        });
        await flushMicrotasks();

        const checkbox = doc.getElementById('services-list')
            .querySelectorAll('.service-toggle-input')
            .find((el) => el.getAttribute('data-service-id') === 'instagram');
        assert.equal(checkbox.checked, false, `${mode.name}: initial state should be false`);

        // Flip ON -> backend fails -> must revert back to false
        checkbox.checked = true;
        checkbox.dispatchEvent({ type: 'change', target: checkbox });
        await flushMicrotasks();

        assert.equal(checkbox.checked, false, `${mode.name}: switch must revert to false`);
        assert.equal(checkbox.disabled, false, `${mode.name}: switch must re-enable`);
        assert.equal(
            doc.getElementById('services-summary').textContent,
            '2 of 5 services enabled',
            `${mode.name}: active count must remain unchanged`
        );

        const toasts = doc.getElementById('toast-container').children;
        assert.equal(toasts.length, 1, `${mode.name}: expected error toast`);
        assert.equal(toasts[0].classList.contains('toast-error'), true);
        assert.match(toasts[0].textContent, mode.expectedMsg);
    }
});

test('Services page redirects to /login on HTTP 401 and syncs live Socket.IO service_change & status_change', async () => {
    // 401 on GET /api/v1/services
    const unauthLoad = bootController(SERVICES_JS_SOURCE, 'services.js', mountServicesDom, async (url) => {
        if (url === '/api/v1/services') return makeJsonResponse(401, { error: 'Unauthorized' });
        return makeJsonResponse(200, { status: 'Blocked' });
    });
    await flushMicrotasks();
    assert.equal(unauthLoad.windowObj.location.href, '/login');

    // Live Socket.IO updates + 401 on toggle
    const { doc, socket, windowObj } = bootController(SERVICES_JS_SOURCE, 'services.js', mountServicesDom, async (url) => {
        if (url === '/api/v1/services') return makeJsonResponse(200, createSampleServicesPayload());
        if (url === '/api/v1/social/status') return makeJsonResponse(200, { status: 'Blocked' });
        if (url === '/api/v1/services/instagram/toggle') return makeJsonResponse(401, { error: 'Unauthorized' });
        throw new Error(`Unexpected URL: ${url}`);
    });
    await flushMicrotasks();

    // Receive Socket.IO service_change disabling facebook -> active_count 0
    socket.trigger('service_change', { service_id: 'facebook', enabled: false, active_count: 0 });
    const fbCheckbox = doc.getElementById('services-list')
        .querySelectorAll('.service-toggle-input')
        .find((el) => el.getAttribute('data-service-id') === 'facebook');
    assert.equal(fbCheckbox.checked, false);
    assert.equal(doc.getElementById('services-summary').textContent, '0 of 5 services enabled');

    // Receive Socket.IO status_change -> Unblocked
    socket.trigger('status_change', { status: 'Unblocked' });
    assert.equal(doc.getElementById('master-status-banner').classList.contains('unblocked'), true);
    assert.match(doc.getElementById('master-status-text').textContent, /next time Blocked/i);

    // visibilitychange resyncs services and master status
    const beforeVisCalls = doc.getElementById('services-list').children.length;
    doc.visibilityState = 'visible';
    doc.dispatchEvent({ type: 'visibilitychange' });
    await flushMicrotasks();
    assert.ok(beforeVisCalls > 0);
    assert.equal(doc.getElementById('services-summary').textContent, '2 of 5 services enabled');

    // 401 during toggle redirects to /login
    const igCheckbox = doc.getElementById('services-list')
        .querySelectorAll('.service-toggle-input')
        .find((el) => el.getAttribute('data-service-id') === 'instagram');
    igCheckbox.checked = true;
    igCheckbox.dispatchEvent({ type: 'change', target: igCheckbox });
    await flushMicrotasks();
    assert.equal(windowObj.location.href, '/login');
});

test('Services page renders hostile API strings safely via textContent with validated icon classes and zero innerHTML', async () => {
    const hostileName = '<img src=x onerror=alert(1)>';
    const hostileCategory = '<script>alert("cat")</script>';
    const hostileIcon = 'fab fa-evil" onclick="alert(1)';
    const hostileError = '<svg onload=alert(2)>';

    const { doc } = bootController(SERVICES_JS_SOURCE, 'services.js', mountServicesDom, async (url) => {
        if (url === '/api/v1/services') {
            return makeJsonResponse(200, {
                services: [
                    { id: 'evil', name: hostileName, category: hostileCategory, icon: hostileIcon, enabled: false },
                ],
                categories: [hostileCategory],
                active_count: 0,
                total_count: 1,
            });
        }
        if (url === '/api/v1/social/status') return makeJsonResponse(200, { status: 'Blocked' });
        if (url === '/api/v1/services/evil/toggle') {
            return makeJsonResponse(502, { success: false, message: hostileError });
        }
        throw new Error(`Unexpected URL: ${url}`);
    });
    await flushMicrotasks();

    assert.equal(doc.innerHTMLWrites.length, 0, 'services.js must never write innerHTML');
    const card = doc.getElementById('services-list').querySelector('.service-card');
    assert.equal(card.querySelector('.service-name').textContent, hostileName);
    assert.equal(card.querySelector('.service-category-tag').textContent, hostileCategory);

    // Hostile icon falls back to safe Font Awesome class
    const iconEl = card.querySelector('.service-icon-box').querySelector('i');
    assert.equal(iconEl.className, 'fas fa-shield-halved');

    // Trigger error toast with hostile server message
    const checkbox = card.querySelector('.service-toggle-input');
    checkbox.checked = true;
    checkbox.dispatchEvent({ type: 'change', target: checkbox });
    await flushMicrotasks();

    assert.equal(doc.innerHTMLWrites.length, 0, 'Toast error rendering must never write innerHTML');
    const toastSpan = doc.getElementById('toast-container').children[0].querySelector('span');
    assert.equal(toastSpan.textContent, hostileError);
});

test('Dashboard updates Filter Group count (including 0), handles service_change, and isolates /api/v1/services errors', async () => {
    // Case A: Healthy load with active_count = 3, then Socket.IO service_change with active_count = 0
    const healthy = bootController(SCRIPT_JS_SOURCE, 'script.js', mountDashboardDom, async (url) => {
        if (url === '/api/v1/social/status') return makeJsonResponse(200, { status: 'Blocked' });
        if (url === '/api/v1/services') return makeJsonResponse(200, { active_count: 3, total_count: 17 });
        throw new Error(`Unexpected URL: ${url}`);
    });
    await flushMicrotasks();

    assert.equal(healthy.doc.getElementById('status-display').textContent, 'BLOCKED');
    assert.equal(healthy.doc.getElementById('filter-group-value').textContent, 'Social · 3 active');

    healthy.socket.trigger('service_change', { service_id: 'facebook', enabled: false, active_count: 0 });
    assert.equal(healthy.doc.getElementById('filter-group-value').textContent, 'Social · 0 active');

    // Case B: /api/v1/services fails with HTTP 502 & network throw -> Filter Group degrades to "Social"
    // without breaking updateStatus() or toggleStatus()
    let failMode = '502';
    const degraded = bootController(SCRIPT_JS_SOURCE, 'script.js', mountDashboardDom, async (url) => {
        if (url === '/api/v1/social/status') return makeJsonResponse(200, { status: 'Blocked' });
        if (url === '/api/v1/services') {
            if (failMode === '502') return makeJsonResponse(502, { error: 'Upstream Error' });
            throw new Error('network down');
        }
        if (url === '/api/v1/social/toggle') {
            return makeJsonResponse(200, { success: true, status: 'Unblocked' });
        }
        throw new Error(`Unexpected URL: ${url}`);
    });
    await flushMicrotasks();

    assert.equal(degraded.doc.getElementById('status-display').textContent, 'BLOCKED');
    assert.equal(degraded.doc.getElementById('filter-group-value').textContent, 'Social');

    // Master toggle still succeeds while /api/v1/services is broken
    await degraded.sandbox.toggleStatus();
    await flushMicrotasks();
    assert.equal(degraded.doc.getElementById('status-display').textContent, 'UNBLOCKED');

    // Network throw on /api/v1/services also degrades cleanly without throwing
    failMode = 'throw';
    await degraded.sandbox.updateServicesSummary();
    assert.equal(degraded.doc.getElementById('filter-group-value').textContent, 'Social');
});

test('Dashboard preserves Space keyboard shortcut and renders showToast safely via textContent', async () => {
    const { doc, fetchCalls, sandbox } = bootController(SCRIPT_JS_SOURCE, 'script.js', mountDashboardDom, async (url) => {
        if (url === '/api/v1/social/status') return makeJsonResponse(200, { status: 'Blocked' });
        if (url === '/api/v1/services') return makeJsonResponse(200, { active_count: 0, total_count: 17 });
        if (url === '/api/v1/social/toggle') return makeJsonResponse(200, { success: true, status: 'Unblocked' });
        throw new Error(`Unexpected URL: ${url}`);
    });
    await flushMicrotasks();
    assert.equal(doc.getElementById('filter-group-value').textContent, 'Social · 0 active');

    // Space when focus is inside INPUT must NOT trigger toggle
    const inputEl = doc.createElement('input');
    doc.activeElement = inputEl;
    const ignoredEvent = { code: 'Space', defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
    doc.dispatchEvent(Object.assign({ type: 'keydown' }, ignoredEvent));
    await flushMicrotasks();
    assert.equal(fetchCalls.filter((c) => c.url === '/api/v1/social/toggle').length, 0);

    // Space when focus is on BODY triggers toggleStatus()
    doc.activeElement = doc.body;
    const spaceEvent = { type: 'keydown', code: 'Space', defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
    doc.dispatchEvent(spaceEvent);
    await flushMicrotasks();

    assert.equal(spaceEvent.defaultPrevented, true);
    assert.equal(fetchCalls.filter((c) => c.url === '/api/v1/social/toggle').length, 1);
    assert.equal(doc.getElementById('status-display').textContent, 'UNBLOCKED');

    // Hostile toast string uses textContent with zero innerHTML writes
    const hostileToast = '<img src=x onerror=alert("xss")>';
    sandbox.showToast(hostileToast, 'error" onclick="x', 'fa-evil" onclick="y');
    assert.equal(doc.innerHTMLWrites.length, 0, 'script.js must never write innerHTML');
    const toasts = doc.getElementById('toast-container').children;
    const lastToast = toasts[toasts.length - 1];
    assert.equal(lastToast.className, 'toast toast-info');
    assert.equal(lastToast.querySelector('i').className, 'fas fa-circle-info toast-icon');
    assert.equal(lastToast.querySelector('span').textContent, hostileToast);
});

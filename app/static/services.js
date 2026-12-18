/**
 * PiHole Social Control - Services Page Interactive Controller
 */

const DEFAULT_CATEGORIES = [
    'Social Media',
    'Video / Streaming',
    'Messaging',
    'Gaming',
];

const state = {
    services: [],
    categories: DEFAULT_CATEGORIES.slice(),
    activeCount: null,
    totalCount: 0,
    selectedCategory: 'All',
    searchQuery: '',
    inFlightToggles: new Set(),
    hasLoadedServices: false,
};

document.addEventListener('DOMContentLoaded', () => {
    bindFilterControls();
    bindActionButtons();

    // Load services catalog and master switch status independently
    loadServices({ showLoading: true });
    loadMasterStatus();

    // Connect Socket.IO for live cross-tab synchronization
    initServicesSocketIO();

    // Resync when tab or mobile PWA returns to foreground
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible') {
            loadServices({ showLoading: !state.hasLoadedServices });
            loadMasterStatus();
        }
    });
});

/**
 * Validates Font Awesome 6 icon class strings against a strict token allowlist.
 */
function sanitizeIconClass(iconValue) {
    const fallback = 'fas fa-shield-halved';
    if (typeof iconValue !== 'string') {
        return fallback;
    }

    const tokens = iconValue.trim().split(/\s+/).filter(Boolean);
    if (tokens.length < 2 || tokens.length > 3) {
        return fallback;
    }

    const validPrefixes = new Set(['fa', 'fas', 'fab', 'far', 'fal', 'fa-solid', 'fa-brands', 'fa-regular']);
    let hasPrefix = false;
    let hasIcon = false;

    for (const token of tokens) {
        if (validPrefixes.has(token)) {
            hasPrefix = true;
        } else if (/^fa-[a-z0-9-]+$/.test(token)) {
            hasIcon = true;
        } else {
            return fallback;
        }
    }

    return (hasPrefix && hasIcon) ? tokens.join(' ') : fallback;
}

/**
 * Removes all child nodes from an element safely without using innerHTML.
 */
function clearElement(element) {
    if (!element) return;
    while (element.firstChild) {
        element.removeChild(element.firstChild);
    }
}

/**
 * Wires search input and category filter pills.
 */
function bindFilterControls() {
    const searchInput = document.getElementById('service-search');
    if (searchInput) {
        searchInput.addEventListener('input', (event) => {
            state.searchQuery = event.target.value || '';
            if (state.hasLoadedServices) {
                renderServices();
            }
        });
    }

    const categoryFilters = document.getElementById('category-filters');
    if (categoryFilters) {
        categoryFilters.addEventListener('click', (event) => {
            const pill = event.target && typeof event.target.closest === 'function'
                ? event.target.closest('.category-pill')
                : null;
            if (!pill) return;

            const category = pill.getAttribute('data-category');
            if (!category) return;

            setSelectedCategory(category);
        });
    }
}

/**
 * Updates active category filter state, pill styling, and re-renders filtered services.
 */
function setSelectedCategory(category) {
    state.selectedCategory = category;

    const categoryFilters = document.getElementById('category-filters');
    if (categoryFilters) {
        const pills = categoryFilters.querySelectorAll('.category-pill');
        for (const pill of pills) {
            const isSelected = pill.getAttribute('data-category') === category;
            pill.classList.toggle('active', isSelected);
            pill.setAttribute('aria-pressed', isSelected ? 'true' : 'false');
        }
    }

    if (state.hasLoadedServices) {
        renderServices();
    }
}

/**
 * Wires header Refresh button and error Retry button.
 */
function bindActionButtons() {
    const refreshBtn = document.getElementById('refresh-btn');
    if (refreshBtn) {
        refreshBtn.addEventListener('click', () => {
            refreshBtn.classList.add('spinning');
            Promise.allSettled([
                loadServices({ showLoading: !state.hasLoadedServices }),
                loadMasterStatus(),
            ]).finally(() => {
                setTimeout(() => refreshBtn.classList.remove('spinning'), 600);
            });
        });
    }

    const retryBtn = document.getElementById('services-retry-btn');
    if (retryBtn) {
        retryBtn.addEventListener('click', () => {
            loadServices({ showLoading: true });
            loadMasterStatus();
        });
    }
}

/**
 * Initializes Socket.IO real-time synchronization for services and master status.
 */
function initServicesSocketIO() {
    const socket = io({
        reconnection: true,
        reconnectionAttempts: Infinity,
        reconnectionDelay: 1000,
        reconnectionDelayMax: 5000,
        timeout: 20000,
    });

    const connectionBadge = document.getElementById('connection-badge');
    const connectionText = document.getElementById('connection-text');

    socket.on('connect', () => {
        if (connectionBadge && connectionText) {
            connectionBadge.classList.remove('connecting', 'offline');
            connectionText.textContent = 'Live Sync';
        }
        loadServices({ showLoading: !state.hasLoadedServices });
        loadMasterStatus();
    });

    socket.on('disconnect', () => {
        if (connectionBadge && connectionText) {
            connectionBadge.classList.remove('offline');
            connectionBadge.classList.add('connecting');
            connectionText.textContent = 'Reconnecting...';
        }
    });

    socket.on('connect_error', () => {
        if (connectionBadge && connectionText) {
            connectionBadge.classList.remove('connecting');
            connectionBadge.classList.add('offline');
            connectionText.textContent = 'Offline';
        }
    });

    socket.on('service_change', (data) => {
        applySocketServiceChange(data);
    });

    socket.on('status_change', (data) => {
        if (data && data.status) {
            applyMasterStatusBanner(data.status);
        }
    });
}

/**
 * Fetches curated services and enabled states from GET /api/v1/services.
 */
async function loadServices(options = {}) {
    const showLoading = Boolean(options.showLoading);
    const loadingEl = document.getElementById('services-loading');
    const errorEl = document.getElementById('services-error');
    const emptyEl = document.getElementById('services-empty');

    if (showLoading && loadingEl) {
        loadingEl.hidden = false;
    }
    if (errorEl) {
        errorEl.hidden = true;
    }
    if (showLoading && emptyEl) {
        emptyEl.hidden = true;
    }

    try {
        const response = await fetch('/api/v1/services');

        if (response.status === 401) {
            window.location.href = '/login';
            return;
        }

        let data = null;
        try {
            data = await response.json();
        } catch (parseError) {
            data = null;
        }

        if (!response.ok || !data || !Array.isArray(data.services)) {
            const message = (data && typeof data.message === 'string' && data.message.trim())
                ? data.message
                : 'Unable to load services from Pi-hole';
            handleServicesLoadError(message);
            return;
        }

        state.services = data.services.map((item) => ({
            id: String(item.id || ''),
            name: String(item.name || ''),
            category: String(item.category || ''),
            icon: sanitizeIconClass(item.icon),
            enabled: Boolean(item.enabled),
        }));

        if (Array.isArray(data.categories) && data.categories.length > 0) {
            state.categories = data.categories.map((cat) => String(cat));
        }

        state.totalCount = typeof data.total_count === 'number'
            ? data.total_count
            : state.services.length;
        state.activeCount = typeof data.active_count === 'number'
            ? data.active_count
            : state.services.filter((svc) => svc.enabled).length;
        state.hasLoadedServices = true;

        if (loadingEl) {
            loadingEl.hidden = true;
        }
        if (errorEl) {
            errorEl.hidden = true;
        }

        renderCategoryPills();
        updateServicesSummaryText();
        renderServices();
    } catch (error) {
        console.error('Error loading services:', error);
        handleServicesLoadError('Network error while loading services from Pi-hole');
    }
}

/**
 * Clears loading indicator and surfaces a truthful error banner + toast on load failure.
 */
function handleServicesLoadError(message) {
    const loadingEl = document.getElementById('services-loading');
    const errorEl = document.getElementById('services-error');
    const errorMessageEl = document.getElementById('services-error-message');
    const emptyEl = document.getElementById('services-empty');
    const listEl = document.getElementById('services-list');
    const summaryEl = document.getElementById('services-summary');

    if (loadingEl) {
        loadingEl.hidden = true;
    }
    if (emptyEl) {
        emptyEl.hidden = true;
    }
    if (!state.hasLoadedServices) {
        clearElement(listEl);
        if (summaryEl) {
            summaryEl.textContent = 'Services unavailable';
        }
    }
    if (errorMessageEl) {
        errorMessageEl.textContent = message;
    }
    if (errorEl) {
        errorEl.hidden = false;
    }

    showToast(message, 'error', 'fa-triangle-exclamation');
}

/**
 * Fetches master Social Control status for the informational banner.
 */
async function loadMasterStatus() {
    try {
        const response = await fetch('/api/v1/social/status');

        if (response.status === 401) {
            window.location.href = '/login';
            return;
        }

        if (!response.ok) {
            applyMasterStatusBanner('Error');
            return;
        }

        const data = await response.json();
        applyMasterStatusBanner(data && data.status);
    } catch (error) {
        console.warn('Unable to fetch master switch status:', error);
        applyMasterStatusBanner('Error');
    }
}

/**
 * Updates the master switch status banner using safe DOM textContent.
 */
function applyMasterStatusBanner(status) {
    const banner = document.getElementById('master-status-banner');
    const icon = document.getElementById('master-status-icon');
    const title = document.getElementById('master-status-title');
    const text = document.getElementById('master-status-text');

    if (!banner || !title || !text) return;

    banner.classList.remove('loading', 'blocked', 'unblocked', 'error');

    if (status === 'Blocked') {
        banner.classList.add('blocked');
        if (icon) icon.className = 'fas fa-shield-halved';
        title.textContent = 'Master Switch: Blocked';
        text.textContent = 'Social blocking is active — changes here take effect immediately.';
    } else if (status === 'Unblocked') {
        banner.classList.add('unblocked');
        if (icon) icon.className = 'fas fa-globe';
        title.textContent = 'Master Switch: Unblocked';
        text.textContent = 'Social blocking is paused — changes here will take effect next time Blocked.';
    } else {
        banner.classList.add('error');
        if (icon) icon.className = 'fas fa-triangle-exclamation';
        title.textContent = 'Master Switch: Unavailable';
        text.textContent = 'Could not read master switch state; individual service controls remain available.';
    }
}

/**
 * Updates the header summary pill ("X of Y services enabled"), handling 0 cleanly.
 */
function updateServicesSummaryText() {
    const summaryEl = document.getElementById('services-summary');
    if (!summaryEl) return;

    if (typeof state.activeCount === 'number' && typeof state.totalCount === 'number') {
        summaryEl.textContent = `${state.activeCount} of ${state.totalCount} services enabled`;
    } else {
        summaryEl.textContent = 'Loading services...';
    }
}

/**
 * Renders category filter pills from current catalog categories safely.
 */
function renderCategoryPills() {
    const container = document.getElementById('category-filters');
    if (!container) return;

    const pillCategories = ['All', ...state.categories];
    if (!pillCategories.includes(state.selectedCategory)) {
        state.selectedCategory = 'All';
    }

    clearElement(container);

    for (const category of pillCategories) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'category-pill';
        button.setAttribute('data-category', category);

        const isSelected = category === state.selectedCategory;
        if (isSelected) {
            button.classList.add('active');
        }
        button.setAttribute('aria-pressed', isSelected ? 'true' : 'false');
        button.textContent = category;

        container.appendChild(button);
    }
}

/**
 * Filters services by active category pill and case-insensitive search query.
 */
function getFilteredServices() {
    const query = state.searchQuery.trim().toLowerCase();

    return state.services.filter((service) => {
        const matchesCategory = state.selectedCategory === 'All'
            || service.category === state.selectedCategory;
        if (!matchesCategory) {
            return false;
        }
        if (!query) {
            return true;
        }
        return service.name.toLowerCase().includes(query)
            || service.category.toLowerCase().includes(query);
    });
}

/**
 * Renders filtered services grouped by category using XSS-safe DOM APIs.
 */
function renderServices() {
    const listEl = document.getElementById('services-list');
    const emptyEl = document.getElementById('services-empty');
    if (!listEl) return;

    clearElement(listEl);

    const filtered = getFilteredServices();
    if (filtered.length === 0) {
        if (emptyEl) {
            emptyEl.hidden = false;
        }
        return;
    }

    if (emptyEl) {
        emptyEl.hidden = true;
    }

    const grouped = new Map();
    for (const category of state.categories) {
        grouped.set(category, []);
    }
    for (const service of filtered) {
        if (!grouped.has(service.category)) {
            grouped.set(service.category, []);
        }
        grouped.get(service.category).push(service);
    }

    for (const [categoryName, items] of grouped.entries()) {
        if (items.length === 0) continue;

        const section = document.createElement('section');
        section.className = 'service-category-section';
        section.setAttribute('data-category', categoryName);

        const header = document.createElement('div');
        header.className = 'service-category-header';

        const title = document.createElement('h2');
        title.className = 'service-category-title';
        title.textContent = categoryName;

        const countBadge = document.createElement('span');
        countBadge.className = 'service-category-count';
        countBadge.setAttribute('data-category-count', categoryName);
        const activeInGroup = items.filter((svc) => svc.enabled).length;
        countBadge.textContent = `${activeInGroup} / ${items.length} enabled`;

        header.appendChild(title);
        header.appendChild(countBadge);
        section.appendChild(header);

        const grid = document.createElement('div');
        grid.className = 'service-cards-grid';

        for (const service of items) {
            grid.appendChild(createServiceCard(service));
        }

        section.appendChild(grid);
        listEl.appendChild(section);
    }
}

/**
 * Constructs a single service card DOM element safely without innerHTML.
 */
function createServiceCard(service) {
    const card = document.createElement('article');
    card.className = 'service-card';
    card.setAttribute('data-service-id', service.id);
    if (service.enabled) {
        card.classList.add('is-enabled');
    }
    if (state.inFlightToggles.has(service.id)) {
        card.classList.add('is-loading');
    }

    const main = document.createElement('div');
    main.className = 'service-card-main';

    const iconBox = document.createElement('div');
    iconBox.className = 'service-icon-box';

    const icon = document.createElement('i');
    icon.className = sanitizeIconClass(service.icon);
    icon.setAttribute('aria-hidden', 'true');
    iconBox.appendChild(icon);

    const meta = document.createElement('div');
    meta.className = 'service-meta';

    const nameEl = document.createElement('div');
    nameEl.className = 'service-name';
    nameEl.textContent = service.name;

    const categoryEl = document.createElement('div');
    categoryEl.className = 'service-category-tag';
    categoryEl.textContent = service.category;

    meta.appendChild(nameEl);
    meta.appendChild(categoryEl);
    main.appendChild(iconBox);
    main.appendChild(meta);

    const switchLabel = document.createElement('label');
    switchLabel.className = 'service-switch';

    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.className = 'service-toggle-input';
    checkbox.setAttribute('data-service-id', service.id);
    checkbox.setAttribute('aria-label', `Toggle ${service.name}`);
    checkbox.checked = Boolean(service.enabled);
    checkbox.disabled = state.inFlightToggles.has(service.id);

    checkbox.addEventListener('change', () => {
        handleServiceToggle(service.id, checkbox);
    });

    const slider = document.createElement('span');
    slider.className = 'service-switch-slider';
    slider.setAttribute('aria-hidden', 'true');

    switchLabel.appendChild(checkbox);
    switchLabel.appendChild(slider);

    card.appendChild(main);
    card.appendChild(switchLabel);
    return card;
}

/**
 * Finds the currently mounted card and toggle input for a service ID.
 */
function findMountedServiceElements(serviceId) {
    const listEl = document.getElementById('services-list');
    if (!listEl) {
        return { card: null, checkbox: null };
    }

    const cards = listEl.querySelectorAll('.service-card');
    for (const card of cards) {
        if (card.getAttribute('data-service-id') === serviceId) {
            const checkbox = card.querySelector('.service-toggle-input');
            return { card, checkbox };
        }
    }
    return { card: null, checkbox: null };
}

/**
 * Refreshes category active counters in place without recreating cards or losing focus.
 */
function updateCategoryCountBadges() {
    const listEl = document.getElementById('services-list');
    if (!listEl) return;

    const filtered = getFilteredServices();
    const badges = listEl.querySelectorAll('.service-category-count');
    for (const badge of badges) {
        const categoryName = badge.getAttribute('data-category-count');
        const items = filtered.filter((svc) => svc.category === categoryName);
        const activeInGroup = items.filter((svc) => svc.enabled).length;
        badge.textContent = `${activeInGroup} / ${items.length} enabled`;
    }
}

/**
 * Syncs a service's mounted card/checkbox DOM state with in-memory state.
 */
function syncServiceCardUI(serviceId, fallbackCheckbox = null) {
    const service = state.services.find((item) => item.id === serviceId);
    if (!service) return;

    const isInFlight = state.inFlightToggles.has(serviceId);
    const { card, checkbox } = findMountedServiceElements(serviceId);

    if (card) {
        card.classList.toggle('is-enabled', Boolean(service.enabled));
        card.classList.toggle('is-loading', isInFlight);
    }

    const activeCheckbox = checkbox || fallbackCheckbox;
    if (activeCheckbox) {
        activeCheckbox.checked = Boolean(service.enabled);
        activeCheckbox.disabled = isInFlight;
    }
    if (fallbackCheckbox && fallbackCheckbox !== activeCheckbox) {
        fallbackCheckbox.checked = Boolean(service.enabled);
        fallbackCheckbox.disabled = isInFlight;
    }
}

/**
 * Toggles a single service via POST /api/v1/services/<id>/toggle with in-flight disable and rollback.
 */
async function handleServiceToggle(serviceId, checkboxEl) {
    const service = state.services.find((item) => item.id === serviceId);
    if (!service) return;

    if (state.inFlightToggles.has(serviceId)) {
        checkboxEl.checked = Boolean(service.enabled);
        return;
    }

    const previousEnabled = Boolean(service.enabled);
    const targetEnabled = Boolean(checkboxEl.checked);

    state.inFlightToggles.add(serviceId);
    checkboxEl.disabled = true;
    const { card } = findMountedServiceElements(serviceId);
    if (card) {
        card.classList.add('is-loading');
    }

    try {
        const response = await fetch(`/api/v1/services/${encodeURIComponent(serviceId)}/toggle`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
            },
            body: JSON.stringify({ enabled: targetEnabled }),
        });

        if (response.status === 401) {
            window.location.href = '/login';
            return;
        }

        let data = null;
        try {
            data = await response.json();
        } catch (parseError) {
            data = null;
        }

        if (!response.ok || !data || data.success !== true) {
            service.enabled = previousEnabled;
            const errorMsg = (data && typeof data.message === 'string' && data.message.trim())
                ? data.message
                : `Failed to update ${service.name}`;
            showToast(errorMsg, 'error', 'fa-circle-xmark');
            return;
        }

        const confirmedEnabled = (data.service && typeof data.service.enabled === 'boolean')
            ? data.service.enabled
            : targetEnabled;
        service.enabled = confirmedEnabled;

        if (typeof data.active_count === 'number') {
            state.activeCount = data.active_count;
        } else {
            state.activeCount = state.services.filter((svc) => svc.enabled).length;
        }
        if (typeof data.total_count === 'number') {
            state.totalCount = data.total_count;
        }

        updateServicesSummaryText();
        updateCategoryCountBadges();
        showToast(
            `${service.name} ${confirmedEnabled ? 'enabled' : 'disabled'} in Social group`,
            'success',
            confirmedEnabled ? 'fa-shield-halved' : 'fa-check'
        );
    } catch (error) {
        console.error(`Error toggling service ${serviceId}:`, error);
        service.enabled = previousEnabled;
        showToast(`Network error updating ${service.name}`, 'error', 'fa-triangle-exclamation');
    } finally {
        state.inFlightToggles.delete(serviceId);
        syncServiceCardUI(serviceId, checkboxEl);
        updateCategoryCountBadges();
    }
}

/**
 * Applies a live Socket.IO `service_change` broadcast across open tabs.
 */
function applySocketServiceChange(data) {
    if (!data || typeof data.service_id !== 'string') return;

    const service = state.services.find((item) => item.id === data.service_id);
    if (service && typeof data.enabled === 'boolean') {
        service.enabled = data.enabled;
        syncServiceCardUI(service.id);
    }

    if (typeof data.active_count === 'number') {
        state.activeCount = data.active_count;
    } else if (service) {
        state.activeCount = state.services.filter((svc) => svc.enabled).length;
    }

    updateServicesSummaryText();
    updateCategoryCountBadges();
}

/**
 * XSS-safe Toast Notification System (textContent only, validated class names)
 */
function showToast(message, type = 'info', iconClass = 'fa-circle-info') {
    const container = document.getElementById('toast-container');
    if (!container) return;

    const safeType = ['info', 'success', 'error'].includes(type) ? type : 'info';
    const safeIcon = (typeof iconClass === 'string' && /^fa-[a-z0-9-]+$/.test(iconClass))
        ? iconClass
        : 'fa-circle-info';

    const toast = document.createElement('div');
    toast.className = `toast toast-${safeType}`;

    const iconEl = document.createElement('i');
    iconEl.className = `fas ${safeIcon} toast-icon`;
    iconEl.setAttribute('aria-hidden', 'true');

    const textEl = document.createElement('span');
    textEl.textContent = String(message == null ? '' : message);

    toast.appendChild(iconEl);
    toast.appendChild(textEl);
    container.appendChild(toast);

    setTimeout(() => {
        toast.classList.add('toast-exit');
        setTimeout(() => toast.remove(), 350);
    }, 3200);
}

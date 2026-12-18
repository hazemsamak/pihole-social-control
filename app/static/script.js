/**
 * PiHole Social Control - Dashboard Interactive Controller
 */

let lastKnownStatus = null;
let isInitialLoad = true;

document.addEventListener('DOMContentLoaded', () => {
    // Initial fetch of current status and active services summary (isolated)
    updateStatus();
    updateServicesSummary();

    // Initialize Socket.io connection for real-time synchronization
    initSocketIO();

    // Handle visibility changes (e.g., switching browser tabs or waking mobile device)
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible') {
            console.log('App active - refreshing status');
            updateStatus();
            updateServicesSummary();
        }
    });

    // Setup Refresh Button listener
    const refreshBtn = document.getElementById('refresh-btn');
    if (refreshBtn) {
        refreshBtn.addEventListener('click', () => {
            refreshBtn.classList.add('spinning');
            Promise.allSettled([updateStatus(), updateServicesSummary()]).finally(() => {
                setTimeout(() => refreshBtn.classList.remove('spinning'), 600);
            });
        });
    }

    // Setup Keyboard Shortcut (Spacebar toggles control)
    document.addEventListener('keydown', (e) => {
        const activeTag = document.activeElement && document.activeElement.tagName;
        if (e.code === 'Space' && !['INPUT', 'BUTTON', 'TEXTAREA', 'A'].includes(activeTag)) {
            e.preventDefault();
            toggleStatus();
        }
    });
});

/**
 * Initializes and manages Socket.IO connection and status broadcasts
 */
function initSocketIO() {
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
        console.log('Connected to server via WebSocket');
        if (connectionBadge && connectionText) {
            connectionBadge.classList.remove('connecting', 'offline');
            connectionText.textContent = 'Live Sync';
        }
        updateStatus(); // Sync status on every connection/reconnection
        updateServicesSummary(); // Independently sync active services count
    });

    socket.on('disconnect', () => {
        console.warn('WebSocket disconnected - attempting reconnection');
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

    socket.on('status_change', (data) => {
        console.log('Received status update broadcast:', data);
        if (data && data.status) {
            applyStatusUI(data.status);
        }
    });

    socket.on('service_change', (data) => {
        console.log('Received service change broadcast:', data);
        if (data && typeof data.active_count === 'number') {
            applyFilterGroupCount(data.active_count);
        }
    });
}

/**
 * Updates the Dashboard Filter Group telemetry tile with live active-service count.
 * Degrades cleanly to "Social" when count is unavailable.
 */
function applyFilterGroupCount(activeCount) {
    const filterGroupValue = document.getElementById('filter-group-value');
    if (!filterGroupValue) return;

    if (typeof activeCount === 'number' && Number.isFinite(activeCount) && activeCount >= 0) {
        filterGroupValue.textContent = `Social · ${activeCount} active`;
    } else {
        filterGroupValue.textContent = 'Social';
    }
}

/**
 * Fetches active service count independently so errors never affect master status/toggle.
 */
async function updateServicesSummary() {
    try {
        const response = await fetch('/api/v1/services');

        if (response.status === 401) {
            window.location.href = '/login';
            return;
        }

        if (!response.ok) {
            applyFilterGroupCount(null);
            return;
        }

        const data = await response.json();
        if (data && typeof data.active_count === 'number') {
            applyFilterGroupCount(data.active_count);
        } else {
            applyFilterGroupCount(null);
        }
    } catch (error) {
        console.warn('Unable to fetch active services summary:', error);
        applyFilterGroupCount(null);
    }
}

/**
 * Safely sets an icon + text label inside a button span without innerHTML.
 */
function setButtonLabel(container, iconName, labelText) {
    while (container.firstChild) {
        container.removeChild(container.firstChild);
    }
    const icon = document.createElement('i');
    icon.className = `fas ${iconName}`;
    const text = document.createTextNode(` ${labelText}`);
    container.appendChild(icon);
    container.appendChild(text);
}

/**
 * Formats current local time for telemetry display
 */
function getFormattedTime() {
    const now = new Date();
    return now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

/**
 * Updates all visual UI elements according to the provided status ("Blocked" or "Unblocked")
 */
function applyStatusUI(status) {
    const statusDisplay = document.getElementById('status-display');
    const mainBtn = document.getElementById('main-action-btn');
    const btnText = document.getElementById('btn-text');
    const statusHero = document.getElementById('status-hero');
    const statusIcon = document.getElementById('status-icon');
    const statusHeadline = document.getElementById('status-headline');
    const statusDetail = document.getElementById('status-detail');
    const lastSyncTime = document.getElementById('last-sync-time');

    if (!statusDisplay || !mainBtn || !btnText) return;

    // Remove legacy and transition classes
    statusDisplay.classList.remove('status-blocked', 'status-unblocked');
    document.body.classList.remove('state-blocked', 'state-unblocked');
    if (statusHero) {
        statusHero.classList.remove('blocked', 'unblocked', 'loading');
    }
    mainBtn.classList.remove('btn-action-unblock', 'btn-action-block');

    const formattedTime = getFormattedTime();
    if (lastSyncTime) {
        lastSyncTime.textContent = formattedTime;
    }

    if (status === 'Blocked') {
        // State: Blocked (Protection On, Social Blocked)
        document.body.classList.add('state-blocked');
        statusDisplay.textContent = 'BLOCKED';
        statusDisplay.classList.add('status-blocked');

        if (statusHero) statusHero.classList.add('blocked');
        if (statusIcon) statusIcon.className = 'fas fa-shield-halved';
        if (statusHeadline) statusHeadline.textContent = 'Distractions Blocked';
        if (statusDetail) statusDetail.textContent = 'Social media access is restricted on target devices.';

        // Button action to unblock
        setButtonLabel(btnText, 'fa-lock-open', 'Unblock Access');
        mainBtn.setAttribute('data-action', 'unblock');
        mainBtn.classList.add('btn-action-unblock');

        if (!isInitialLoad && lastKnownStatus !== 'Blocked') {
            showToast('Social media access has been restricted', 'error', 'fa-shield-halved');
            triggerHaptic([30, 20, 30]);
        }
    } else {
        // State: Unblocked (Social Media Allowed)
        document.body.classList.add('state-unblocked');
        statusDisplay.textContent = 'UNBLOCKED';
        statusDisplay.classList.add('status-unblocked');

        if (statusHero) statusHero.classList.add('unblocked');
        if (statusIcon) statusIcon.className = 'fas fa-globe';
        if (statusHeadline) statusHeadline.textContent = 'Social Access Allowed';
        if (statusDetail) statusDetail.textContent = 'Social media platforms are currently accessible.';

        // Button action to block
        setButtonLabel(btnText, 'fa-lock', 'Block Access');
        mainBtn.setAttribute('data-action', 'block');
        mainBtn.classList.add('btn-action-block');

        if (!isInitialLoad && lastKnownStatus !== 'Unblocked') {
            showToast('Social media access is now allowed', 'success', 'fa-globe');
            triggerHaptic([40]);
        }
    }

    lastKnownStatus = status;
    isInitialLoad = false;
}

/**
 * Triggers light haptic feedback on devices with vibration support
 */
function triggerHaptic(pattern) {
    if ('vibrate' in navigator) {
        try {
            navigator.vibrate(pattern);
        } catch (e) {
            // Ignore browsers where vibration is restricted
        }
    }
}

/**
 * Fetches the latest status from the Pi-hole Social Control API
 */
async function updateStatus() {
    try {
        const response = await fetch('/api/v1/social/status');

        if (response.status === 401) {
            window.location.href = '/login';
            return;
        }

        const data = await response.json();
        applyStatusUI(data.status);
    } catch (error) {
        console.error('Error fetching status:', error);
        const statusDisplay = document.getElementById('status-display');
        if (statusDisplay) {
            statusDisplay.textContent = 'ERROR';
        }
        const statusHeadline = document.getElementById('status-headline');
        if (statusHeadline) {
            statusHeadline.textContent = 'Connection Error';
        }
        showToast('Unable to reach server', 'error', 'fa-triangle-exclamation');
    }
}

/**
 * Sends a toggle request to change blocking status
 */
async function toggleStatus() {
    const mainBtn = document.getElementById('main-action-btn');
    const btnText = document.getElementById('btn-text');
    const loader = document.getElementById('btn-loader');

    if (!mainBtn) return;
    const action = mainBtn.getAttribute('data-action');
    if (!action) return;

    // Loading State
    btnText.style.display = 'none';
    loader.style.display = 'block';
    mainBtn.disabled = true;

    try {
        const response = await fetch('/api/v1/social/toggle', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
            },
            body: JSON.stringify({ action: action }),
        });

        if (response.status === 401) {
            window.location.href = '/login';
            return;
        }

        const data = await response.json();

        if (!data.success) {
            showToast('Failed to toggle status: Server error', 'error', 'fa-circle-xmark');
        } else {
            // Optimistically apply or wait for socket event
            if (data.status) {
                applyStatusUI(data.status);
            }
        }
    } catch (error) {
        console.error('Error toggling status:', error);
        showToast('Network error while toggling status', 'error', 'fa-triangle-exclamation');
    } finally {
        btnText.style.display = 'flex';
        loader.style.display = 'none';
        mainBtn.disabled = false;
    }
}

/**
 * Toast Notification System (XSS-safe DOM construction via textContent)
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

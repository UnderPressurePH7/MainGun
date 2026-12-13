(function () {
    'use strict';

    var root = document.getElementById('main-gun-root');
    var contentEl = document.getElementById('main-gun-content');
    var panelEl = document.getElementById('main-gun-panel');
    var labelEl = document.getElementById('main-gun-label');
    var remainingEl = document.getElementById('main-gun-remaining');
    var statusEl = document.getElementById('main-gun-status');
    var selectorEl = document.getElementById('main-gun-mode-selector');
    var iconEl = document.getElementById('main-gun-icon');
    var checkEl = document.getElementsByClassName('main-gun-status-check')[0];
    var crossEl = document.getElementsByClassName('main-gun-status-cross')[0];
    var modeButtons = selectorEl.getElementsByClassName('main-gun-mode-button');
    var payload = {};
    var lastPayload = null;
    var lastReportedSize = null;
    var pendingResize = null;
    var resizeRetryTimer = null;
    var resizeRetryLogged = false;
    var measureFrame = null;
    var settleFrame = null;
    var renderRevision = 0;
    var layoutReady = false;
    var initialized = false;
    var everRendered = false;
    var appliedRem = null;
    var pollTimer = null;
    var dataChangeWired = false;
    var FALLBACK_LAYOUT = {
        panelPaddingX: 16,
        panelBorderX: 2,
        selectorWidth: 53,
        selectorHeight: 25,
        selectorGap: 5,
        minPanelHeight: { 1: 26, 2: 42 },
        minContentWidth: 8,
        labelCharWidth: 13,
        remainingCharWidth: 11,
        labelGap: 8,
        iconWidth: 40,
        statusWidth: 26
    };
    var MAX_COLLAPSE_RETRIES = 3;
    var collapseRetries = 0;

    function debug(message) {
        try {
            if (window.model && typeof window.model.onDebug === 'function') {
                window.model.onDebug({ message: String(message) });
            }
        } catch (e) {}
    }


    function sendCmd(name, value) {
        try {
            if (window.model && typeof window.model.onCmd === 'function') {
                window.model.onCmd({
                    name: String(name),
                    value: value === undefined ? '' : String(value)
                });
                return true;
            }
        } catch (e) {
            debug('command ' + name + ' failed: ' + e);
        }
        return false;
    }

    function toNumber(value, fallback) {
        var parsed = parseFloat(value);
        return isNaN(parsed) ? fallback : parsed;
    }

    function toInt(value, fallback) {
        var parsed = parseInt(value, 10);
        return isNaN(parsed) ? fallback : parsed;
    }

    function clampDisplayMode() {
        return Math.max(1, Math.min(2, toInt(payload.displayMode, 1)));
    }

    function readModelRaw() {
        return window.model && window.model.payload ? String(window.model.payload) : '';
    }

    function formatNumber(value) {
        value = Math.max(0, toInt(value, 0));
        return String(value).replace(/\B(?=(\d{3})+(?!\d))/g, ' ');
    }


    function setClass(element, name, enabled) {
        var cache = element.mgClasses || (element.mgClasses = {});
        if (cache[name] === enabled) return false;
        cache[name] = enabled;
        if (enabled) element.classList.add(name);
        else element.classList.remove(name);
        return true;
    }

    function setText(element, value) {
        if (element.mgText === value) return false;
        element.mgText = value;
        element.textContent = value;
        return true;
    }

    function setStyle(element, prop, value) {
        var cache = element.mgStyle || (element.mgStyle = {});
        if (cache[prop] === value) return false;
        cache[prop] = value;
        element.style[prop] = value;
        return true;
    }

    function syncVisibility() {
        setClass(root, 'main-gun-hidden', payload.visible !== true || !layoutReady);
    }

    function revealAfterResize(key) {
        requestAnimationFrame(function () {
            if (key !== lastReportedSize) return;
            layoutReady = true;
            syncVisibility();
        });
    }


    function clientSize() {
        try {
            if (window.viewEnv && viewEnv.getClientSizePx) {
                var s = viewEnv.getClientSizePx();
                if (s && s.width > 0 && s.height > 0) {
                    return { width: s.width, height: s.height };
                }
            }
        } catch (e) {}
        return {
            width: document.documentElement.clientWidth || window.innerWidth || 1920,
            height: document.documentElement.clientHeight || window.innerHeight || 1080
        };
    }

    function remScale(payloadScale) {
        var uiScale = toNumber(payloadScale, 1) || 1;
        try {
            if (window.viewEnv && viewEnv.remToPx) {
                var px = viewEnv.remToPx(1);
                if (px > 0) return px;
            }
        } catch (e) {}
        if (uiScale > 0) return uiScale;
        var size = clientSize();
        var scale = Math.min(size.width / 1920, size.height / 1080);
        return scale > 0 ? scale : 1;
    }

    function reportSize(width, height, panelWidth, panelHeight) {
        var w = Math.max(1, Math.round(width));
        var h = Math.max(1, Math.round(height));
        var pw = Math.max(1, Math.round(panelWidth));
        var ph = Math.max(1, Math.round(panelHeight));
        var key = w + 'x' + h + 'x' + pw + 'x' + ph;
        if (key === lastReportedSize) {
            if (layoutReady) syncVisibility();
            else revealAfterResize(key);
            return;
        }
        var applied = false;
        try {
            if (window.viewEnv && typeof viewEnv.resizeViewPx === 'function') {
                viewEnv.resizeViewPx(w, h);
                applied = true;
            }
        } catch (e) {
            debug('resizeViewPx failed: ' + e);
        }
        if (!applied) {
            pendingResize = [w, h, pw, ph];
            if (!resizeRetryLogged) {
                resizeRetryLogged = true;
                debug('resizeViewPx unavailable, retrying ' + key);
            }
            if (resizeRetryTimer === null) {
                resizeRetryTimer = window.setTimeout(function () {
                    resizeRetryTimer = null;
                    var size = pendingResize;
                    pendingResize = null;
                    if (size) {
                        reportSize(size[0], size[1], size[2], size[3]);
                    }
                }, 250);
            }
            return;
        }
        pendingResize = null;
        lastReportedSize = key;
        resizeRetryLogged = false;
        sendCmd('onSize', key);
        revealAfterResize(key);
    }

    function childrenWidth() {
        var total = 0;
        var nodes = contentEl.children;
        for (var i = 0; i < nodes.length; i++) {
            var nodeWidth = nodes[i].getBoundingClientRect().width;
            if (!(nodeWidth > 0)) continue;
            var style = window.getComputedStyle(nodes[i]);
            total += nodeWidth + toNumber(style.marginLeft, 0) + toNumber(style.marginRight, 0);
        }
        return total;
    }

    function estimateContentWidth(rem, displayMode) {
        var width = String(remainingEl.mgText || '').length * FALLBACK_LAYOUT.remainingCharWidth;
        if (displayMode === 2) {
            width += FALLBACK_LAYOUT.iconWidth;
        } else {
            width += String(labelEl.mgText || '').length * FALLBACK_LAYOUT.labelCharWidth + FALLBACK_LAYOUT.labelGap;
        }
        if (statusEl.mgClasses && statusEl.mgClasses['main-gun-status-visible']) {
            width += FALLBACK_LAYOUT.statusWidth;
        }
        return width * rem;
    }

    function measureContentWidth(rem, displayMode) {
        var minWidth = FALLBACK_LAYOUT.minContentWidth * rem;
        var contentWidth = contentEl.getBoundingClientRect().width;
        if (contentWidth >= minWidth) {
            collapseRetries = 0;
            return contentWidth;
        }
        var summed = childrenWidth();
        if (summed >= minWidth) {
            return summed;
        }
        if (collapseRetries < MAX_COLLAPSE_RETRIES) {
            collapseRetries++;
            debug('content width collapsed (' + contentWidth + '), retry ' + collapseRetries);
            setStyle(root, 'width', '');
            setStyle(root, 'height', '');
            setStyle(panelEl, 'width', '');
            scheduleMeasure();
            return null;
        }
        return estimateContentWidth(rem, displayMode);
    }

    function measureAndReport() {
        applyRemScale();
        var rem = appliedRem;
        var displayMode = clampDisplayMode();
        var panelStyle = window.getComputedStyle(panelEl);
        var selectorStyle = window.getComputedStyle(selectorEl);
        var paddingX = toNumber(panelStyle.paddingLeft, NaN) + toNumber(panelStyle.paddingRight, NaN);
        var borderX = toNumber(panelStyle.borderLeftWidth, NaN) + toNumber(panelStyle.borderRightWidth, NaN);
        var selectorWidth = toNumber(selectorStyle.width, 0);
        var selectorHeight = toNumber(selectorStyle.height, 0);
        var selectorGap = toNumber(selectorStyle.marginTop, 0);
        var minPanelHeight = toNumber(panelStyle.minHeight, 0);
        if (!(paddingX >= 0)) paddingX = FALLBACK_LAYOUT.panelPaddingX * rem;
        if (!(borderX >= 0)) borderX = FALLBACK_LAYOUT.panelBorderX * rem;
        if (!(selectorWidth > 0)) selectorWidth = FALLBACK_LAYOUT.selectorWidth * rem;
        if (!(selectorHeight > 0)) selectorHeight = FALLBACK_LAYOUT.selectorHeight * rem;
        if (!(selectorGap > 0)) selectorGap = FALLBACK_LAYOUT.selectorGap * rem;
        minPanelHeight = Math.max(minPanelHeight, FALLBACK_LAYOUT.minPanelHeight[displayMode] * rem);

        var contentWidth = measureContentWidth(rem, displayMode);
        if (contentWidth === null) return;
        var measuredPanelHeight = panelEl.getBoundingClientRect().height;

        if (!(measuredPanelHeight > 0)) measuredPanelHeight = 0;
        var minPanelWidth = FALLBACK_LAYOUT.minContentWidth * rem + paddingX + borderX;

        var panelWidth = Math.ceil(Math.max(contentWidth + paddingX + borderX, minPanelWidth));
        var panelHeight = Math.ceil(Math.max(measuredPanelHeight, minPanelHeight));
        var width = Math.ceil(Math.max(panelWidth, selectorWidth));
        var height = Math.ceil(panelHeight + selectorGap + selectorHeight);
        if (!(width > 0 && height > 0 && panelWidth > 0 && panelHeight > 0)) {
            debug('invalid panel size ' + width + 'x' + height + ', measure skipped');
            return;
        }

        setStyle(root, 'width', width + 'px');
        setStyle(root, 'height', height + 'px');
        setStyle(panelEl, 'width', panelWidth + 'px');
        setStyle(selectorEl, 'left', Math.max(0, Math.round((width - selectorWidth) * 0.5)) + 'px');
        setStyle(selectorEl, 'top', Math.round(panelHeight + selectorGap) + 'px');

        reportSize(width, height, panelWidth, panelHeight);
    }

    function scheduleMeasure() {
        var revision = ++renderRevision;
        if (measureFrame !== null) {
            cancelAnimationFrame(measureFrame);
        }
        if (settleFrame !== null) {
            cancelAnimationFrame(settleFrame);
        }
        measureFrame = requestAnimationFrame(function () {
            measureFrame = null;
            settleFrame = requestAnimationFrame(function () {
                settleFrame = null;
                if (revision !== renderRevision) return;
                measureAndReport();
            });
        });
    }

    function readPayload() {
        var raw = readModelRaw();
        if (raw === lastPayload) {
            return false;
        }
        lastPayload = raw;
        try {
            payload = JSON.parse(raw || '{}');
            if (payload.l10n) cachedL10n = payload.l10n;
        } catch (e) {
            payload = {};
            debug('payload parse failed: ' + e);
        }
        return true;
    }

    function applyRemScale() {
        var scale = remScale(payload.scale);
        if (scale === appliedRem) return false;
        appliedRem = scale;
        setStyle(document.documentElement, 'fontSize', scale + 'px');
        return true;
    }

    function applyPayload() {
        var state = payload.state || {};
        var l10n = payload.l10n || cachedL10n;
        var obtained = !!state.mainGunObtained;
        var tentative = obtained && !!state.dataIncomplete;
        var dead = !!state.playerDead;
        var failed = (!!state.failed || dead) && !obtained;
        var displayMode = clampDisplayMode();
        var extended = !!payload.extendedInfo;
        var geometry = false;

        if (setText(labelEl, (l10n.mainGun || 'High Caliber') + ':')) geometry = true;
        if (setText(remainingEl, formatNumber(state.remaining))) geometry = true;
        if (setClass(labelEl, 'main-gun-label-hidden', displayMode === 2)) geometry = true;
        if (setClass(iconEl, 'main-gun-icon-visible', displayMode === 2)) geometry = true;
        if (setClass(remainingEl, 'main-gun-remaining-icon-mode', displayMode === 2)) geometry = true;
        if (setClass(selectorEl, 'main-gun-mode-selector-visible', extended)) geometry = true;
        if (setClass(statusEl, 'main-gun-status-visible', obtained || failed)) geometry = true;

        setClass(checkEl, 'main-gun-status-svg-visible', obtained);
        setClass(checkEl, 'main-gun-status-tentative', tentative);
        setClass(crossEl, 'main-gun-status-svg-visible', failed);

        setClass(labelEl, 'main-gun-label-done', obtained && !tentative);
        setClass(labelEl, 'main-gun-label-tentative', tentative);
        setClass(labelEl, 'main-gun-label-fail', !obtained && failed);
        setClass(remainingEl, 'main-gun-remaining-done', obtained && !tentative && displayMode === 2);
        setClass(remainingEl, 'main-gun-remaining-tentative', tentative && displayMode === 2);
        setClass(remainingEl, 'main-gun-remaining-fail', !obtained && failed && displayMode === 2);

        for (var i = 0; i < modeButtons.length; i++) {
            setClass(modeButtons[i], 'active',
                toInt(modeButtons[i].getAttribute('data-mode'), 0) === displayMode);
        }

        syncVisibility();
        return geometry;
    }

    function render(forceMeasure) {
        var dataChanged = readPayload();
        var geometry = false;
        if (dataChanged || !everRendered) {
            everRendered = true;
            geometry = applyPayload();
        }
        if (applyRemScale()) {
            geometry = true;
        }
        if (forceMeasure || geometry) {
            scheduleMeasure();
        }
    }

    function onDataChanged() {
        render(false);
    }

    function onEnvironmentChanged() {
        render(true);
    }

    function poll() {
        var raw = readModelRaw();
        if (raw !== lastPayload) {
            render(false);
        }
    }

    var cachedL10n = {};

    function startPolling(reason) {
        if (pollTimer !== null) return;
        debug('data change notifications unavailable (' + reason + '), polling model');
        pollTimer = window.setInterval(poll, 200);
    }

    function cleanup() {
        if (pollTimer !== null) {
            window.clearInterval(pollTimer);
            pollTimer = null;
        }
    }

    function initialize() {
        if (initialized) return;
        initialized = true;

        for (var i = 0; i < modeButtons.length; i++) {
            modeButtons[i].addEventListener('click', function () {
                sendCmd('onModeChanged', this.getAttribute('data-mode'));
            });
        }
        iconEl.addEventListener('error', function () {
            debug('WoT Main Gun achievement icon failed to load');
            scheduleMeasure();
        });
        iconEl.addEventListener('load', scheduleMeasure);
        render(true);
        var failReason = null;
        if (window.engine && typeof window.engine.on === 'function') {
            try {
                window.engine.on('viewEnv.onDataChanged', onDataChanged);
                window.engine.on('self.onScaleUpdated', onEnvironmentChanged);
                window.engine.on('clientResized', onEnvironmentChanged);
            } catch (e) {
                failReason = 'engine.on: ' + e;
            }
        } else {
            failReason = 'engine.on missing';
        }
        if (failReason === null) {
            if (window.viewEnv && typeof viewEnv.addDataChangedCallback === 'function') {
                try {
                    viewEnv.addDataChangedCallback('model', 0, true);
                    dataChangeWired = true;
                } catch (e) {
                    failReason = 'addDataChangedCallback: ' + e;
                }
            } else {
                failReason = 'addDataChangedCallback missing';
            }
        }
        try {
            window.addEventListener('resize', onEnvironmentChanged);
        } catch (e) {}
        try {
            if (document.fonts && document.fonts.ready && typeof document.fonts.ready.then === 'function') {
                document.fonts.ready.then(scheduleMeasure);
            }
        } catch (e) {}
        window.setTimeout(scheduleMeasure, 300);
        window.setTimeout(scheduleMeasure, 1000);
        if (!dataChangeWired) startPolling(failReason);
        window.addEventListener('unload', cleanup);
        if (window.model && typeof window.model.onReady === 'function') {
            window.model.onReady({});
        }
    }

    function afterFrames() {
        requestAnimationFrame(function () {
            requestAnimationFrame(initialize);
        });
    }

    if (window.engine && window.engine.whenReady) {
        var domReady = window.isDomBuilt ? Promise.resolve() : new Promise(function (resolve) {
            window.engine.on('self.onDomBuilt', resolve);
        });
        Promise.all([window.engine.whenReady, domReady]).then(afterFrames);
    } else {
        afterFrames();
    }
}());

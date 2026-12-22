// SmartHR Enterprise | Shared interface helpers. Load once, preferably with defer.
(() => {
    'use strict';

    const byId = id => document.getElementById(id);
    const searchIds = [
        'requestSearchInput', 'employeeRequestSearch',
        'managerRequestSearch', 'auditSearchInput'
    ];

    function visible(element) {
        if (!element || element.closest('[hidden]')) return false;
        const style = getComputedStyle(element);
        return element.getClientRects().length > 0 &&
            style.visibility !== 'hidden' && style.visibility !== 'collapse';
    }

    function notify(message, error = false) {
        if (typeof showLiveToast === 'function') {
            showLiveToast(message, error);
            return;
        }
        let output = byId('smartHrExportStatus');
        if (!output) {
            output = document.createElement('p');
            output.id = 'smartHrExportStatus';
            output.setAttribute('role', 'status');
            byId('exportAuditCsvBtn')?.insertAdjacentElement('afterend', output);
        }
        output.textContent = message;
    }

    // Keep Arabic and quoted text readable in CSV. Treat formula-like cells as text.
    function csvCell(value) {
        let text = String(value ?? '').replace(/\s+/gu, ' ').trim();
        if (/^[\u200B-\u200F\u202A-\u202E\u2066-\u2069\s]*[=+@\-＝＋＠－]/u.test(text)) {
            text = "'" + text;
        }
        return '"' + text.replace(/"/g, '""') + '"';
    }

    function exportAuditTableToCsv() {
        const table = document.querySelector('#auditSection table');
        if (!table) return notify('لم يُعثر على جدول التدقيق.', true);
        const rows = Array.from(table.rows).filter(visible);
        const columns = Array.from(table.tHead?.rows[0]?.cells ?? rows[0]?.cells ?? [])
            .map((cell, index) => visible(cell) ? index : -1)
            .filter(index => index !== -1);
        if (!columns.length || !rows.some(row => row.querySelector('td'))) {
            return notify('لا توجد سجلات ظاهرة للتصدير. جرّب تغيير البحث.', true);
        }

        let url;
        const link = document.createElement('a');
        try {
            const lines = rows.map(row => columns.map(index => {
                const cell = row.cells[index];
                return csvCell(visible(cell) ? cell.innerText ?? cell.textContent : '');
            }).join(','));
            const blob = new Blob(['\uFEFF', lines.join('\r\n')], {
                type: 'text/csv;charset=utf-8;'
            });
            url = URL.createObjectURL(blob);
            const now = new Date();
            const day = [now.getFullYear(), now.getMonth() + 1, now.getDate()]
                .map(number => String(number).padStart(2, '0')).join('-');
            link.href = url;
            link.download = 'smarthr-audit-' + day + '.csv';
            document.body.appendChild(link);
            link.click();
            notify('تم تجهيز سجل التدقيق للتنزيل.');
        } catch {
            notify('تعذّر تجهيز ملف التدقيق. حاول مرة أخرى.', true);
        } finally {
            link.remove();
            if (url) setTimeout(() => URL.revokeObjectURL(url), 30000);
        }
    }

    function injectAuditExportButton() {
        const section = byId('auditSection');
        if (!section?.querySelector('table') || byId('exportAuditCsvBtn')) return;
        const button = document.createElement('button');
        button.id = 'exportAuditCsvBtn';
        button.type = 'button';
        button.textContent = 'تصدير السجلات الظاهرة (CSV)';
        button.className = 'btn btn-primary btn-sm px-3 py-2 rounded-lg bg-blue-700 hover:bg-blue-800 text-white text-xs font-bold transition';
        button.addEventListener('click', exportAuditTableToCsv);
        const header = section.querySelector('[data-audit-actions], .flex.flex-wrap, .card-header');
        if (header) header.appendChild(button);
        else section.prepend(button);
    }

    function connectFilters() {
        const search = byId('requestSearchInput');
        const type = byId('typeFilterSelect');
        if (!search && !type) return;
        const role = typeof activeRoleForUtility === 'string' ? activeRoleForUtility : '';
        const key = 'smarthr_dashboard_filters_v2:' + location.pathname + ':' + role;
        let leavingAccount = false;

        function save() {
            if (leavingAccount) return;
            const state = {
                status: typeof currentStatusFilter === 'string' ? currentStatusFilter : 'All',
                type: type?.value ?? 'All',
                search: search?.value ?? ''
            };
            try { sessionStorage.setItem(key, JSON.stringify(state)); }
            catch { /* Filtering still works with storage disabled. */ }
        }

        function restore() {
            let state;
            try { state = JSON.parse(sessionStorage.getItem(key) || 'null'); }
            catch { return; }
            if (!state || typeof state !== 'object') return;
            if (search && typeof state.search === 'string') search.value = state.search;
            if (type && Array.from(type.options).some(option => option.value === state.type)) {
                type.value = state.type;
            }
            const allowed = ['All', 'Pending', 'Approved', 'Rejected', 'Cancelled', 'Anonymous'];
            const initial = typeof currentStatusFilter === 'string' ? currentStatusFilter : 'All';
            const status = initial !== 'All' ? initial : state.status;
            if (typeof filterRequests === 'function' && allowed.includes(status)) {
                filterRequests(status);
            } else if (typeof applyRequestFilters === 'function') {
                applyRequestFilters();
            }
        }

        restore();
        search?.addEventListener('input', () => {
            if (typeof applyRequestFilters === 'function') applyRequestFilters();
            save();
        });
        type?.addEventListener('change', save);
        document.addEventListener('click', event => {
            const target = event.target;
            if (!(target instanceof Element)) return;
            if (target.closest('a[href$="/Dashboard/Logout" i], [data-smarthr-logout]')) {
                leavingAccount = true;
                try { sessionStorage.removeItem(key); } catch { /* Storage unavailable. */ }
                return;
            }
            // The dashboard updates currentStatusFilter in its own button handler.
            if (target.closest('.filter-btn, .dash-kpis button, .dash-header button, [onclick*="handleStatCardFilter"]')) {
                save();
            }
        });
        window.addEventListener('pagehide', save);
        window.addEventListener('pageshow', () => { leavingAccount = false; });
    }

    function handleShortcut(event) {
        if (event.defaultPrevented || event.isComposing || event.repeat ||
            event.altKey || event.ctrlKey || event.metaKey) return;
        if (event.key === 'Escape') {
            if (typeof closeEditModal === 'function') closeEditModal();
            if (typeof closeInspectModal === 'function') closeInspectModal();
            if (typeof closeUtilityDrawer === 'function') closeUtilityDrawer();
            byId('notifDropdown')?.classList.add('hidden');
            return;
        }
        if (event.key !== '/') return;
        const active = document.activeElement;
        if (active?.isContentEditable || active?.closest('input,textarea,select,[role="textbox"]')) return;
        if (['editModal', 'inspectModal', 'utilityDrawer'].some(id => visible(byId(id)))) return;
        const input = searchIds.map(byId).find(el => el instanceof HTMLInputElement &&
            !el.disabled && !el.readOnly && visible(el));
        if (input) {
            event.preventDefault();
            input.focus();
        }
    }

    function init() {
        if (document.documentElement.dataset.smartHrReady === 'true') return;
        document.documentElement.dataset.smartHrReady = 'true';
        injectAuditExportButton();
        connectFilters();
        byId('auditSearchInput')?.addEventListener('input', () => {
            if (typeof filterAuditLogs === 'function') filterAuditLogs();
        });
        document.addEventListener('keydown', handleShortcut);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init, { once: true });
    } else {
        init();
    }
})();
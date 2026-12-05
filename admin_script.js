
    const API_BASE = window.location.origin;
    let ws = null;
    let globalConfigCache = null;
    const creds = btoa("admin:datayal.1");
    const headers = { 'Authorization': 'Basic ' + creds };

    function adminFetch(url, options = {}) {
        options.headers = {...(options.headers || {}), ...headers};
        return fetch(url, options);
    }

        function switchTab(tabId) {
        try {
            document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
            document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
            document.getElementById('nav-' + tabId).classList.add('active');
            document.getElementById('tab-' + tabId).classList.add('active');
            if (tabId === 'pools') loadConfig();
            if (tabId === 'analytics') loadAnalytics();
        } catch(e) {
            console.error(e);
            alert("Error switching tab: " + e.message);
        }
    }

    // --- WebSocket Logic ---
    function connectWS() {
        const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        ws = new WebSocket(`${proto}//${window.location.host}/ws/dashboard`);
        ws.onmessage = (e) => {
            const data = JSON.parse(e.data);
            if (data.type === 'overview') updateOverview(data.data);
            if (data.type === 'log') appendLog(data.data);
            if (['status_update', 'task_created', 'task_completed', 'client_connected', 'client_disconnected'].includes(data.type)) {
                refreshStatus();
            }
        }
        ws.onclose = () => setTimeout(connectWS, 2000);
    }

    // --- Overview Logic ---
    async function refreshStatus() {
        try {
            const [statRes, keyRes] = await Promise.all([adminFetch('/api/status'), adminFetch('/api/keys')]);
            const s = await statRes.json();
            const keys = await keyRes.json();
            
            document.getElementById('ovClientStatus').textContent = s.client_connected ? '● Online' : '○ Offline';
            document.getElementById('ovClientStatus').className = s.client_connected ? 'value c-success' : 'value c-danger';
            document.getElementById('ovClientName').textContent = s.client_info?.name || '';
            document.getElementById('clientInfoBody').innerHTML = s.client_connected 
                ? `<b>${s.client_info?.name}</b><br/>IP: ${s.client_info?.ip}`
                : '<div class="empty-state">No client connected</div>';

            document.getElementById('ovTotalTasks').textContent = s.total_tasks;
            document.getElementById('ovPendingTasks').textContent = s.pending_tasks + ' pending';
            document.getElementById('ovActiveKeys').textContent = keys.filter(k=>k.active).length;
            
            // Re-fetch tasks list
            const tRes = await adminFetch('/api/tasks');
            renderTasks(await tRes.json());
        } catch(e) {}
    }

    function updateOverview(data) {
        const completed = data.tasks.filter(t => t.status === 'completed').length;
        const failed = data.tasks.filter(t => t.status === 'failed').length;
        const total = completed + failed;
        document.getElementById('ovSuccessRate').textContent = total > 0 ? Math.round((completed/total)*100)+'%' : '—';
        document.getElementById('ovCompleted').textContent = completed + ' completed';
    }

    function renderTasks(list) {
        const tb = document.getElementById('tasksTable');
        if (!list.length) { tb.innerHTML = '<tr><td colspan="6" class="empty-state">No tasks</td></tr>'; return; }
        tb.innerHTML = list.map(t => `
            <tr>
                <td>${t.id.slice(-4)}</td>
                <td>${t.course_code}</td>
                <td>${(t.modules||[]).join(', ')}</td>
                <td>${t.mode===1?'Seq':'Sel'}</td>
                <td><span class="badge badge-${t.status}">${t.status}</span></td>
                <td>${['pending','sent','running','paused'].includes(t.status) ? `<button class="btn btn-danger btn-sm" onclick="cancelTask('${t.id}')">Cancel</button>` : ''}</td>
            </tr>
        `).join('');
    }

    async function cancelTask(id) {
        if (confirm('Cancel task?')) { await adminFetch('/api/task/'+id, {method:'DELETE'}); refreshStatus(); }
    }

    function appendLog(d) {
        const el = document.getElementById('logContainer');
        if (el.querySelector('.empty-state')) el.innerHTML = '';
        el.insertAdjacentHTML('beforeend', `<div class="log-entry"><span class="log-time">${new Date().toLocaleTimeString()}</span> ${d.message||''}</div>`);
        el.scrollTop = el.scrollHeight;
    }

    // --- Pools Tab Logic ---
    async function loadConfig() {
        const r = await adminFetch('/api/admin/config');
        globalConfigCache = await r.json();
        
        let html = '<div class="two-col">';
        for (const [poolName, conf] of Object.entries(globalConfigCache.pools)) {
            html += `
            <div style="background: rgba(255,255,255,0.02); padding: 15px; border-radius: 8px; border: 1px solid var(--border);">
                <h4 style="margin-bottom: 10px; color: var(--info); text-transform: capitalize;">${poolName} Pool</h4>
                <div class="form-group">
                    <label>Time Limit (minutes)</label>
                    <input type="number" class="form-control" id="pool_${poolName}_time" value="${conf.time_limit_minutes}">
                </div>
                <div class="form-group">
                    <label>Capacity</label>
                    <input type="number" class="form-control" id="pool_${poolName}_cap" value="${conf.max_concurrent}">
                </div>
                <div class="form-group">
                    <label>Base Price (₹)</label>
                    <input type="number" class="form-control" id="pool_${poolName}_price" value="${conf.price_inr}">
                </div>
            </div>`;
        }
        html += '</div>';
        document.getElementById('poolsContainer').innerHTML = html;
        
        // Also load Pricing engine fields
        document.getElementById('pricingEngineBody').innerHTML = `
            <div class="form-group">
                <label>Surge Start Hour (0-23)</label>
                <input type="number" class="form-control" id="cfg_surge_start" value="${globalConfigCache.surge_start_hour}">
            </div>
            <div class="form-group">
                <label>Surge End Hour (0-23)</label>
                <input type="number" class="form-control" id="cfg_surge_end" value="${globalConfigCache.surge_end_hour}">
            </div>
            <div class="form-group">
                <label>Surge Multiplier (e.g. 1.5)</label>
                <input type="number" step="0.1" class="form-control" id="cfg_surge_mult" value="${globalConfigCache.surge_multiplier}">
            </div>
            <button class="btn btn-primary" style="width: 100%; margin-top: 10px;" onclick="saveConfig()">Apply Pricing Config</button>
        `;
    }

    async function saveConfig() {
        if (!globalConfigCache) return;
        
        for (const poolName of Object.keys(globalConfigCache.pools)) {
            globalConfigCache.pools[poolName].time_limit_minutes = parseInt(document.getElementById(`pool_${poolName}_time`).value);
            globalConfigCache.pools[poolName].max_concurrent = parseInt(document.getElementById(`pool_${poolName}_cap`).value);
            globalConfigCache.pools[poolName].price_inr = parseInt(document.getElementById(`pool_${poolName}_price`).value);
        }
        
        if (document.getElementById('cfg_surge_start')) {
            globalConfigCache.surge_start_hour = parseInt(document.getElementById('cfg_surge_start').value);
            globalConfigCache.surge_end_hour = parseInt(document.getElementById('cfg_surge_end').value);
            globalConfigCache.surge_multiplier = parseFloat(document.getElementById('cfg_surge_mult').value);
        }

        await adminFetch('/api/admin/config', {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(globalConfigCache)
        });
        alert('Global Settings Saved!');
    }

    // --- Keys Tab Logic ---
    async function loadKeys() {
        try {
            const r = await adminFetch('/api/keys');
            const keys = await r.json();
            const el = document.getElementById('keysContainer');
            if (!keys.length) { el.innerHTML = '<div class="empty-state">No keys</div>'; return; }
            el.innerHTML = keys.map(k => `
                <div class="key-row">
                    <div>
                        <div class="key-name">${k.name} <span class="key-status ${k.active?'key-active':'key-revoked'}">${k.active?'Active':'Revoked'}</span></div>
                        <div class="key-value" onclick="navigator.clipboard.writeText('${k.full_key}');alert('Copied!')">${k.full_key}</div>
                        <div class="key-meta">Tier: ${k.tier || 'N/A'} | Owner: ${k.owner_email || 'None'}</div>
                    </div>
                    <button class="btn btn-danger btn-sm" onclick="deleteKey('${k.full_key}')">Revoke</button>
                </div>
            `).join('');
        } catch(e) {}
    }

    async function createKey() {
        const name = prompt('Key name:', 'custom-key');
        if (!name) return;
        const r = await adminFetch('/api/keys/create', {
            method: 'POST', headers: {'Content-Type':'application/json'},
            body: JSON.stringify({name: name, time_limit_minutes: 60})
        });
        alert('Created:\\n' + (await r.json()).key);
        loadKeys();
    }

    async function deleteKey(k) {
        if(confirm('Revoke this key?')) { await adminFetch('/api/keys/'+k, {method:'DELETE'}); loadKeys(); }
    }

    // --- Analytics Tab Logic ---
    async function loadAnalytics() {
        try {
            const r = await adminFetch('/api/admin/analytics');
            const data = await r.json();
            
            document.getElementById('stat-revenue').textContent = '₹' + data.est_revenue_inr;
            let queueSum = 0;
            for (const [tier, count] of Object.entries(data.queue_health)) queueSum += count;
            document.getElementById('stat-queue').textContent = queueSum;

            const tb = document.getElementById('trendingCoursesBody');
            if (data.trending_courses.length === 0) {
                tb.innerHTML = '<tr><td class="empty-state" colspan="2">No data yet</td></tr>';
            } else {
                tb.innerHTML = data.trending_courses.map(c => `
                    <tr>
                        <td style="font-weight: 600; padding: 12px; border-bottom: 1px solid var(--border);">${c.course}</td>
                        <td style="text-align: right; color: var(--info); padding: 12px; border-bottom: 1px solid var(--border);">${c.count} queries</td>
                    </tr>
                `).join('');
            }
        } catch(e) {}
    }

    connectWS();
    refreshStatus();
    loadKeys();
    loadAnalytics();

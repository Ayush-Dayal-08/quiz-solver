import io
import re

path = "C:/Users/91980/Desktop/quiz-solver-frontend/index.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

# 1. Add Navigation Tabs in Dashboard Modal
nav_tabs = """
            <div class="flex border-b border-gray-700 mb-6 mt-4">
                <button onclick="switchDashTab('keys')" id="tab-keys" class="px-4 py-2 border-b-2 border-brand-500 text-brand-300 font-semibold transition">My Keys</button>
                <button onclick="switchDashTab('payments')" id="tab-payments" class="px-4 py-2 border-b-2 border-transparent text-gray-400 hover:text-gray-200 transition">Payments</button>
                <button onclick="switchDashTab('support')" id="tab-support" class="px-4 py-2 border-b-2 border-transparent text-gray-400 hover:text-gray-200 transition">Support</button>
            </div>
"""
html = re.sub(r'<!-- Dashboard Modal -->.*?<h2 class="text-2xl font-bold mb-4">Dashboard</h2>', '<!-- Dashboard Modal -->\n        <div id="dashboard-modal" class="hidden fixed inset-0 bg-black/80 backdrop-blur-sm z-50 flex items-center justify-center p-4">\n            <div class="bg-gray-900 border border-gray-700 rounded-2xl max-w-2xl w-full p-6 sm:p-8 max-h-[90vh] overflow-y-auto">\n                <div class="flex justify-between items-start">\n                    <h2 class="text-2xl font-bold">Dashboard</h2>\n                    <button onclick="closeDashboard()" class="text-gray-400 hover:text-white p-2 text-xl">&times;</button>\n                </div>' + nav_tabs, html, flags=re.DOTALL)

# 2. Add Tab Contents
tab_contents = """
                <!-- KEYS TAB -->
                <div id="dash-keys-tab" class="dash-tab block">
                    <div class="bg-gray-800 p-4 rounded-xl border border-gray-700 mb-6 flex justify-between items-center">
                        <div>
                            <div class="text-sm text-gray-400">Referral Link</div>
                            <input type="text" id="ref-link-input" readonly class="bg-transparent border-none text-brand-300 text-sm w-full outline-none font-mono" value="Loading...">
                        </div>
                        <button onclick="copyRefLink()" class="bg-gray-700 hover:bg-gray-600 p-2 rounded text-xs transition whitespace-nowrap ml-4">Copy</button>
                    </div>

                    <h3 class="text-lg font-semibold mb-3">My Keys</h3>
                    <div id="my-keys-list" class="space-y-3">
                        <div class="text-center text-gray-500 text-sm py-4">Loading...</div>
                    </div>
                </div>

                <!-- PAYMENTS TAB -->
                <div id="dash-payments-tab" class="dash-tab hidden">
                    <h3 class="text-lg font-semibold mb-3">Payment History</h3>
                    <div id="my-payments-list" class="space-y-3">
                        <div class="text-center text-gray-500 text-sm py-4">Loading...</div>
                    </div>
                </div>

                <!-- SUPPORT TAB -->
                <div id="dash-support-tab" class="dash-tab hidden">
                    <h3 class="text-lg font-semibold mb-3">Report a Problem</h3>
                    <div class="bg-gray-800 p-4 rounded-xl border border-gray-700 mb-6">
                        <textarea id="ticket-msg" class="w-full bg-gray-900 border border-gray-700 rounded p-3 text-sm text-white mb-3" rows="3" placeholder="Describe your issue here..."></textarea>
                        <button onclick="submitTicket()" class="bg-brand-600 hover:bg-brand-500 text-white px-4 py-2 rounded font-semibold text-sm transition">Submit Ticket</button>
                    </div>

                    <h3 class="text-lg font-semibold mb-3">My Tickets</h3>
                    <div id="my-tickets-list" class="space-y-3">
                        <div class="text-center text-gray-500 text-sm py-4">Loading...</div>
                    </div>
                </div>
"""
# Replace everything from referral link down to my-keys-list with the new tabbed layout
html = re.sub(r'<div class="bg-gray-800 p-4 rounded-xl border border-gray-700 mb-6 flex justify-between items-center">.*?<div id="my-keys-list" class="space-y-3">.*?</div>', tab_contents.strip(), html, flags=re.DOTALL)

# 3. Add Tab Switch Logic and API Fetchers
js_logic = """
        // --- DASHBOARD TABS ---
        function switchDashTab(tab) {
            document.querySelectorAll('.dash-tab').forEach(el => el.classList.add('hidden'));
            document.querySelectorAll('.dash-tab').forEach(el => el.classList.remove('block'));
            document.getElementById(`dash-${tab}-tab`).classList.remove('hidden');
            document.getElementById(`dash-${tab}-tab`).classList.add('block');
            
            ['keys', 'payments', 'support'].forEach(t => {
                const btn = document.getElementById(`tab-${t}`);
                if (t === tab) {
                    btn.classList.add('border-brand-500', 'text-brand-300');
                    btn.classList.remove('border-transparent', 'text-gray-400');
                } else {
                    btn.classList.remove('border-brand-500', 'text-brand-300');
                    btn.classList.add('border-transparent', 'text-gray-400');
                }
            });

            if (tab === 'keys') refreshDashboard();
            if (tab === 'payments') loadPayments();
            if (tab === 'support') loadTickets();
        }

        async function loadPayments() {
            if (!sessionToken) return;
            try {
                const res = await fetch(`${API_BASE}/api/user/payments`, { headers: { 'Authorization': `Bearer ${sessionToken}` } });
                if (res.ok) {
                    const data = await res.json();
                    const listEl = document.getElementById('my-payments-list');
                    if (data.payments.length === 0) {
                        listEl.innerHTML = `<div class="bg-gray-900 p-4 rounded-lg border border-gray-700 text-gray-500 text-sm text-center">No payments found.</div>`;
                    } else {
                        listEl.innerHTML = data.payments.map(p => `
                            <div class="bg-gray-900 p-4 rounded-lg border border-gray-700 flex justify-between items-center">
                                <div>
                                    <div class="font-mono text-sm text-brand-300">₹${p.amount} • ${p.tier.toUpperCase()}</div>
                                    <div class="text-xs text-gray-500 mt-1">TXN: ${p.payment_id}</div>
                                </div>
                                <div class="text-xs text-gray-400">${new Date(p.timestamp).toLocaleDateString()}</div>
                            </div>
                        `).join('');
                    }
                }
            } catch(e) {}
        }

        async function loadTickets() {
            if (!sessionToken) return;
            try {
                const res = await fetch(`${API_BASE}/api/user/tickets`, { headers: { 'Authorization': `Bearer ${sessionToken}` } });
                if (res.ok) {
                    const data = await res.json();
                    const listEl = document.getElementById('my-tickets-list');
                    if (data.tickets.length === 0) {
                        listEl.innerHTML = `<div class="bg-gray-900 p-4 rounded-lg border border-gray-700 text-gray-500 text-sm text-center">No tickets found.</div>`;
                    } else {
                        listEl.innerHTML = data.tickets.map(t => `
                            <div class="bg-gray-900 p-4 rounded-lg border ${t.status === 'SOLVED' ? 'border-green-500/30' : 'border-brand-500/30'}">
                                <div class="flex justify-between items-start mb-2">
                                    <span class="text-xs font-mono text-gray-400">${t.ticket_id}</span>
                                    <span class="text-xs px-2 py-0.5 rounded ${t.status === 'SOLVED' ? 'bg-green-500/20 text-green-400' : 'bg-brand-500/20 text-brand-400'}">${t.status}</span>
                                </div>
                                <div class="text-sm text-gray-300 mb-2">${t.message}</div>
                                ${t.admin_reply ? `<div class="mt-3 p-3 bg-gray-800 rounded border border-gray-700 text-sm"><span class="text-xs text-brand-400 font-bold block mb-1">Admin Reply:</span>${t.admin_reply}</div>` : ''}
                            </div>
                        `).join('');
                    }
                }
            } catch(e) {}
        }

        async function submitTicket() {
            const msg = document.getElementById('ticket-msg').value.trim();
            if (!msg) { alert('Please enter a message'); return; }
            if (!sessionToken) return;

            try {
                const res = await fetch(`${API_BASE}/api/user/tickets`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${sessionToken}` },
                    body: JSON.stringify({ message: msg })
                });
                if (res.ok) {
                    document.getElementById('ticket-msg').value = '';
                    alert('Ticket submitted successfully!');
                    loadTickets();
                } else {
                    alert('Error submitting ticket.');
                }
            } catch(e) {
                alert('Network error.');
            }
        }
"""
html = html.replace('function copyRefLink()', js_logic.strip() + '\n\n        function copyRefLink()')

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("index.html patched!")

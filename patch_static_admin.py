import io
import re

path = "C:/Users/91980/Desktop/project works/quiz-solver/server/static/admin.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

# 1. Add Navigation Tabs in Admin Panel
nav_tabs = """
        <div class="flex border-b border-gray-700 mb-6">
            <button onclick="switchAdminTab('pools')" id="tab-pools" class="px-4 py-3 border-b-2 border-brand-500 text-brand-300 font-semibold transition">Pool Config</button>
            <button onclick="switchAdminTab('transactions')" id="tab-transactions" class="px-4 py-3 border-b-2 border-transparent text-gray-400 hover:text-gray-200 transition">Transactions</button>
            <button onclick="switchAdminTab('support')" id="tab-support" class="px-4 py-3 border-b-2 border-transparent text-gray-400 hover:text-gray-200 transition">Support Tickets</button>
        </div>
"""
# Inject right after Admin Panel heading
html = re.sub(r'(<h1 class="text-3xl font-bold mb-8">Admin Dashboard</h1>)', r'\1\n' + nav_tabs, html)

# Wrap existing config panel
html = html.replace('<div class="bg-gray-900 border border-gray-700 rounded-2xl p-6 shadow-xl">', '<div id="admin-pools-tab" class="admin-tab block">\n            <div class="bg-gray-900 border border-gray-700 rounded-2xl p-6 shadow-xl">')

new_tabs = """
            </div>
        </div>

        <div id="admin-transactions-tab" class="admin-tab hidden">
            <div class="bg-gray-900 border border-gray-700 rounded-2xl p-6 shadow-xl">
                <h2 class="text-xl font-bold mb-4 border-b border-gray-800 pb-2">Global Transactions</h2>
                <div class="overflow-x-auto">
                    <table class="w-full text-left text-sm text-gray-400">
                        <thead class="text-xs uppercase bg-gray-800 text-gray-300">
                            <tr>
                                <th class="px-4 py-3">Date</th>
                                <th class="px-4 py-3">User</th>
                                <th class="px-4 py-3">TXN ID</th>
                                <th class="px-4 py-3">Tier</th>
                                <th class="px-4 py-3">Amount</th>
                            </tr>
                        </thead>
                        <tbody id="txn-table-body">
                            <tr><td colspan="5" class="text-center py-4">Loading...</td></tr>
                        </tbody>
                    </table>
                </div>
            </div>
        </div>

        <div id="admin-support-tab" class="admin-tab hidden">
            <div class="bg-gray-900 border border-gray-700 rounded-2xl p-6 shadow-xl">
                <h2 class="text-xl font-bold mb-4 border-b border-gray-800 pb-2">Support Tickets</h2>
                <div id="admin-tickets-list" class="space-y-4">
                    <div class="text-center py-4 text-gray-500">Loading...</div>
                </div>
            </div>
        </div>
"""
html = re.sub(r'</div>\s*</div>\s*<script>', new_tabs.strip() + '\n    </div>\n    <script>', html)

js_logic = """
        function switchAdminTab(tab) {
            document.querySelectorAll('.admin-tab').forEach(el => el.classList.add('hidden'));
            document.querySelectorAll('.admin-tab').forEach(el => el.classList.remove('block'));
            document.getElementById(`admin-${tab}-tab`).classList.remove('hidden');
            document.getElementById(`admin-${tab}-tab`).classList.add('block');
            
            ['pools', 'transactions', 'support'].forEach(t => {
                const btn = document.getElementById(`tab-${t}`);
                if (t === tab) {
                    btn.classList.add('border-brand-500', 'text-brand-300');
                    btn.classList.remove('border-transparent', 'text-gray-400');
                } else {
                    btn.classList.remove('border-brand-500', 'text-brand-300');
                    btn.classList.add('border-transparent', 'text-gray-400');
                }
            });

            if (tab === 'transactions') loadTransactions();
            if (tab === 'support') loadAdminTickets();
        }

        async function loadTransactions() {
            try {
                const res = await fetch(`${API_BASE}/api/admin/payments`, {
                    headers: { 'Authorization': `Basic ${btoa('admin:' + adminPass)}` }
                });
                if (res.ok) {
                    const data = await res.json();
                    const tbody = document.getElementById('txn-table-body');
                    if (data.payments.length === 0) {
                        tbody.innerHTML = '<tr><td colspan="5" class="text-center py-4">No transactions found.</td></tr>';
                    } else {
                        tbody.innerHTML = data.payments.sort((a,b) => new Date(b.timestamp) - new Date(a.timestamp)).map(p => `
                            <tr class="border-b border-gray-800 hover:bg-gray-800/50">
                                <td class="px-4 py-3">${new Date(p.timestamp).toLocaleString()}</td>
                                <td class="px-4 py-3 text-white">${p.email}</td>
                                <td class="px-4 py-3 font-mono text-xs">${p.payment_id}</td>
                                <td class="px-4 py-3 uppercase">${p.tier}</td>
                                <td class="px-4 py-3 text-green-400 font-bold">₹${p.amount}</td>
                            </tr>
                        `).join('');
                    }
                }
            } catch(e) {}
        }

        async function loadAdminTickets() {
            try {
                const res = await fetch(`${API_BASE}/api/admin/tickets`, {
                    headers: { 'Authorization': `Basic ${btoa('admin:' + adminPass)}` }
                });
                if (res.ok) {
                    const data = await res.json();
                    const listEl = document.getElementById('admin-tickets-list');
                    if (data.tickets.length === 0) {
                        listEl.innerHTML = '<div class="text-center py-4 text-gray-500">No tickets found.</div>';
                    } else {
                        listEl.innerHTML = data.tickets.sort((a,b) => new Date(b.created_at) - new Date(a.created_at)).map(t => `
                            <div class="bg-gray-800 p-4 rounded-xl border ${t.status === 'SOLVED' ? 'border-green-500/30' : 'border-brand-500/30'}">
                                <div class="flex justify-between items-start mb-2">
                                    <div>
                                        <span class="text-xs font-mono text-gray-400 mr-2">${t.ticket_id}</span>
                                        <span class="text-sm font-bold text-white">${t.email}</span>
                                    </div>
                                    <span class="text-xs px-2 py-0.5 rounded ${t.status === 'SOLVED' ? 'bg-green-500/20 text-green-400' : 'bg-brand-500/20 text-brand-400'}">${t.status}</span>
                                </div>
                                <div class="text-sm text-gray-300 mb-4 p-3 bg-gray-900 rounded border border-gray-700">${t.message}</div>
                                
                                ${t.status === 'OPEN' ? `
                                    <div class="flex gap-2">
                                        <input type="text" id="reply-${t.ticket_id}" placeholder="Type reply here..." class="flex-grow bg-gray-900 border border-gray-700 rounded px-3 py-2 text-sm text-white focus:outline-none focus:border-brand-500">
                                        <button onclick="solveTicket('${t.ticket_id}')" class="bg-brand-600 hover:bg-brand-500 text-white px-4 py-2 rounded text-sm font-bold transition">Mark Solved</button>
                                    </div>
                                ` : `
                                    <div class="text-sm text-gray-400"><span class="text-green-400 font-bold">Reply:</span> ${t.admin_reply}</div>
                                `}
                            </div>
                        `).join('');
                    }
                }
            } catch(e) {}
        }

        async function solveTicket(id) {
            const reply = document.getElementById(`reply-${id}`).value.trim();
            if (!reply) { alert("Please enter a reply"); return; }
            try {
                const res = await fetch(`${API_BASE}/api/admin/tickets/${id}/solve`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'Authorization': `Basic ${btoa('admin:' + adminPass)}` },
                    body: JSON.stringify({ reply: reply })
                });
                if (res.ok) {
                    loadAdminTickets();
                } else {
                    alert("Failed to solve ticket");
                }
            } catch(e) {
                alert("Network error");
            }
        }
"""
html = html.replace('function renderConfig(cfg)', js_logic.strip() + '\n\n        function renderConfig(cfg)')

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("static admin.html patched!")

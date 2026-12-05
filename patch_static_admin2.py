import io
import re

path = "C:/Users/91980/Desktop/project works/quiz-solver/server/static/admin.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

# 1. Add Navigation Tabs
# The tabs look like: <div id="nav-analytics" class="tab" data-tab="analytics">Analytics & Pricing</div>
nav_tabs = """
        <div id="nav-transactions" class="tab" data-tab="transactions">Transactions</div>
        <div id="nav-support" class="tab" data-tab="support">Support Tickets</div>
"""
html = html.replace('<div id="nav-analytics" class="tab" data-tab="analytics">Analytics & Pricing</div>', '<div id="nav-analytics" class="tab" data-tab="analytics">Analytics & Pricing</div>\n' + nav_tabs)


# 2. Add Tab Contents
# Find the end of the last tab content `<!-- END ANALYTICS TAB -->` or similar.
# Wait, I don't know the exact comment.
# Let's just find `    </div> <!-- End container -->` which closes the container.
# If I can't find that, I'll find `<script>` and inject right before it (but inside `.container` hopefully).
tab_contents = """
        <!-- TRANSACTIONS TAB -->
        <div id="tab-transactions" class="tab-content">
            <div class="card">
                <h2>Global Transactions</h2>
                <div style="overflow-x: auto;">
                    <table style="width:100%; border-collapse: collapse; margin-top: 10px; font-size: 14px;">
                        <thead>
                            <tr style="border-bottom: 1px solid var(--border); color: var(--text-secondary); text-align: left;">
                                <th style="padding: 10px;">Date</th>
                                <th style="padding: 10px;">User</th>
                                <th style="padding: 10px;">TXN ID</th>
                                <th style="padding: 10px;">Tier</th>
                                <th style="padding: 10px;">Amount</th>
                            </tr>
                        </thead>
                        <tbody id="txn-table-body">
                            <tr><td colspan="5" style="text-center; padding: 20px; color: var(--text-muted);">Loading...</td></tr>
                        </tbody>
                    </table>
                </div>
            </div>
        </div>

        <!-- SUPPORT TAB -->
        <div id="tab-support" class="tab-content">
            <div class="card">
                <h2>Support Tickets</h2>
                <div id="admin-tickets-list" style="margin-top: 15px; display: flex; flex-direction: column; gap: 10px;">
                    <div style="text-center; color: var(--text-muted);">Loading...</div>
                </div>
            </div>
        </div>
"""
html = html.replace('    </div>\n\n    <script>', tab_contents + '\n    </div>\n\n    <script>')

# Add JS logic for switching tabs
# The existing JS probably has a `document.querySelectorAll('.tab').forEach` logic.
# Let's add loadTransactions() and loadAdminTickets() to the `document.addEventListener('DOMContentLoaded', ...)` or just standalone.

js_logic = """
        // Extra loading logic
        async function loadTransactions() {
            try {
                const res = await fetch('/api/admin/payments', {
                    headers: { 'Authorization': 'Basic ' + btoa('admin:' + adminPass) }
                });
                if (res.ok) {
                    const data = await res.json();
                    const tbody = document.getElementById('txn-table-body');
                    if (data.payments.length === 0) {
                        tbody.innerHTML = '<tr><td colspan="5" style="text-align:center; padding:20px;">No transactions found.</td></tr>';
                    } else {
                        tbody.innerHTML = data.payments.sort((a,b) => new Date(b.timestamp) - new Date(a.timestamp)).map(p => `
                            <tr style="border-bottom: 1px solid var(--border);">
                                <td style="padding: 10px;">${new Date(p.timestamp).toLocaleString()}</td>
                                <td style="padding: 10px; color: white;">${p.email}</td>
                                <td style="padding: 10px; font-family: monospace; font-size: 12px;">${p.payment_id}</td>
                                <td style="padding: 10px; text-transform: uppercase;">${p.tier}</td>
                                <td style="padding: 10px; color: var(--success); font-weight: bold;">₹${p.amount}</td>
                            </tr>
                        `).join('');
                    }
                }
            } catch(e) {}
        }

        async function loadAdminTickets() {
            try {
                const res = await fetch('/api/admin/tickets', {
                    headers: { 'Authorization': 'Basic ' + btoa('admin:' + adminPass) }
                });
                if (res.ok) {
                    const data = await res.json();
                    const listEl = document.getElementById('admin-tickets-list');
                    if (data.tickets.length === 0) {
                        listEl.innerHTML = '<div style="text-align:center; padding:20px;">No tickets found.</div>';
                    } else {
                        listEl.innerHTML = data.tickets.sort((a,b) => new Date(b.created_at) - new Date(a.created_at)).map(t => `
                            <div style="background: var(--bg-secondary); padding: 15px; border-radius: 8px; border: 1px solid ${t.status === 'SOLVED' ? 'var(--success)' : 'var(--accent)'}; margin-bottom: 10px;">
                                <div style="display: flex; justify-content: space-between; margin-bottom: 10px;">
                                    <div><span style="font-family:monospace; color:var(--text-muted); margin-right:10px;">${t.ticket_id}</span> <strong>${t.email}</strong></div>
                                    <span style="background: ${t.status === 'SOLVED' ? 'rgba(16,185,129,0.2)' : 'rgba(99,102,241,0.2)'}; color: ${t.status === 'SOLVED' ? 'var(--success)' : 'var(--accent)'}; padding: 2px 8px; border-radius: 4px; font-size: 12px;">${t.status}</span>
                                </div>
                                <div style="background: var(--bg-primary); padding: 10px; border-radius: 4px; margin-bottom: 10px; font-size: 14px;">${t.message}</div>
                                ${t.status === 'OPEN' ? `
                                    <div style="display:flex; gap: 10px;">
                                        <input type="text" id="reply-${t.ticket_id}" placeholder="Type reply here..." style="flex-grow: 1; padding: 8px; background: var(--bg-primary); border: 1px solid var(--border); color: white; border-radius: 4px;">
                                        <button onclick="solveTicket('${t.ticket_id}')" style="background: var(--accent); color: white; border: none; padding: 8px 15px; border-radius: 4px; cursor: pointer; font-weight: bold;">Mark Solved</button>
                                    </div>
                                ` : `
                                    <div style="font-size: 14px;"><span style="color:var(--success); font-weight:bold;">Reply:</span> ${t.admin_reply}</div>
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
                const res = await fetch(`/api/admin/tickets/${id}/solve`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'Authorization': 'Basic ' + btoa('admin:' + adminPass) },
                    body: JSON.stringify({ reply: reply })
                });
                if (res.ok) {
                    loadAdminTickets();
                } else {
                    alert("Failed to solve ticket");
                }
            } catch(e) {}
        }
"""
html = html.replace('function renderAnalytics(data)', js_logic.strip() + '\n\n        function renderAnalytics(data)')

# Let's hook into the tab switcher logic
tab_switcher_hook = """
                if (tabId === 'transactions') loadTransactions();
                if (tabId === 'support') loadAdminTickets();
"""
html = html.replace("if (tabId === 'analytics') fetchAnalytics();", "if (tabId === 'analytics') fetchAnalytics();\n" + tab_switcher_hook)


with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("admin.html patched properly!")

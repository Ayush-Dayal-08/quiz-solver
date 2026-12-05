import io
import re

path = "C:/Users/91980/Desktop/project works/quiz-solver/server/static/admin.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

js_logic = """
        // Extra loading logic
        async function loadTransactions() {
            try {
                const res = await adminFetch('/api/admin/payments');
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
                const res = await adminFetch('/api/admin/tickets');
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

        window.solveTicket = async function(id) {
            const reply = document.getElementById(`reply-${id}`).value.trim();
            if (!reply) { alert("Please enter a reply"); return; }
            try {
                const res = await adminFetch(`/api/admin/tickets/${id}/solve`, {
                    method: 'POST',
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
html = html.replace('async function loadAnalytics() {', js_logic.strip() + '\n\n    async function loadAnalytics() {')

tab_switcher_hook = """
        if (tabId === 'transactions') loadTransactions();
        if (tabId === 'support') loadAdminTickets();
"""
html = html.replace("if (tabId === 'analytics') loadAnalytics();", "if (tabId === 'analytics') loadAnalytics();\n" + tab_switcher_hook)


with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("admin.html javascript injected!")

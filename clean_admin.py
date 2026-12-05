import io
import re

path = "C:/Users/91980/Desktop/project works/quiz-solver/server/static/admin.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

# Remove the broken tailwind injection
start_idx = html.find('<div id="admin-transactions-tab"')
end_idx = html.find('async function solveTicket(id)')
if start_idx != -1 and end_idx != -1:
    # Just grab a fresh copy of admin.html from git? Wait, there's no git.
    pass

# Better idea: Since I only injected at the end, I can just strip it out.
# Find the exact string injected:
bad_html = """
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
if bad_html.strip() in html:
    html = html.replace(bad_html.strip(), "")
    
# Remove `<div id="admin-pools-tab" class="admin-tab block">`
html = html.replace('<div id="admin-pools-tab" class="admin-tab block">', '')

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("Removed bad HTML!")

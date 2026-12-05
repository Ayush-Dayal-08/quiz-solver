import io
import re

path = "C:/Users/91980/Desktop/project works/quiz-solver/server/static/admin.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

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
                            <tr><td colspan="5" style="text-align:center; padding: 20px; color: var(--text-muted);">Loading...</td></tr>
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
                    <div style="text-align:center; color: var(--text-muted);">Loading...</div>
                </div>
            </div>
        </div>
"""
# Replace using regex to match </style> or </div> before <script>
# The structure is:
#     </div> <!-- End of container -->
#     <script>

html = re.sub(r'(</div>\s*)(<script>)', tab_contents.strip() + r'\n\1\2', html)

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("Injected tab contents!")

import io

path = "C:/Users/91980/Desktop/project works/quiz-solver/server/static/admin.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

old_actions = """<button onclick="logout()" class="px-4 py-2 bg-gray-700 hover:bg-gray-600 rounded">Logout</button>
            </div>"""
new_actions = """<button onclick="revokeTrials()" class="px-4 py-2 bg-red-600 hover:bg-red-500 rounded font-bold">🚨 Kill All Trials</button>
                <button onclick="logout()" class="px-4 py-2 bg-gray-700 hover:bg-gray-600 rounded">Logout</button>
            </div>"""
html = html.replace(old_actions, new_actions)

new_script = """
        async function revokeTrials() {
            if(!confirm("Are you sure you want to kill and revoke all active Trial/Free keys instantly?")) return;
            const res = await adminFetch('/api/admin/revoke-trials', { method: 'POST' });
            if (res) {
                alert(`Success! ${res.revoked_count} trial keys were instantly revoked and disconnected.`);
                loadSystemStatus();
            }
        }
"""
html = html.replace("async function loadSystemStatus() {", new_script + "\n        async function loadSystemStatus() {")

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("Updated admin.html!")

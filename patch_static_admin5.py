import io

path = "C:/Users/91980/Desktop/project works/quiz-solver/server/static/admin.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

# Fix switchTab
replacement = """
            if (tabId === 'analytics') {
                loadAnalytics();
                loadConfig();
            }
            if (tabId === 'transactions') {
                loadTransactions();
            }
            if (tabId === 'support') {
                loadAdminTickets();
            }
"""
html = html.replace("            if (tabId === 'analytics') {\n                loadAnalytics();\n                loadConfig();\n            }", replacement.strip('\n'))

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("admin.html logic hook fixed!")

import io

path = "C:/Users/91980/Desktop/project works/quiz-solver/server/static/admin.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

# Fix the POST request options for solveTicket
old_code = """
                const res = await adminFetch(`/api/admin/tickets/${id}/solve`, {
                    method: 'POST',
                    body: JSON.stringify({ reply: reply })
                });
"""

new_code = """
                const res = await adminFetch(`/api/admin/tickets/${id}/solve`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ reply: reply })
                });
"""

html = html.replace(old_code.strip('\n'), new_code.strip('\n'))

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("Content-Type added properly!")

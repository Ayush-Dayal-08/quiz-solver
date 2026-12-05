import io

path = "C:/Users/91980/Desktop/project works/quiz-solver/server/static/admin.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

# Fix solveTicket Content-Type
old = "headers: { 'Content-Type': 'application/json', 'Authorization': 'Basic ' + btoa('admin:' + adminPass) },"
new = "headers: { 'Content-Type': 'application/json' },"

# Wait, `adminFetch` already attaches the Authorization header:
# `options.headers = {...(options.headers || {}), ...headers};`
# So we just need to pass `headers: { 'Content-Type': 'application/json' }`

if "headers: { 'Content-Type': 'application/json', 'Authorization': 'Basic ' + btoa('admin:' + adminPass) }" in html:
    html = html.replace(old, new)
else:
    # Actually, in my original injection, I wrote:
    # headers: { 'Content-Type': 'application/json', 'Authorization': 'Basic ' + btoa('admin:' + adminPass) }
    
    # Wait, let's look at what I actually wrote in `patch_static_admin4.py`:
    # headers: { 'Content-Type': 'application/json', 'Authorization': 'Basic ' + btoa('admin:' + adminPass) }
    # Wait, `adminPass` is not defined anywhere! `creds` is defined, but `adminPass` is NOT!
    pass

html = html.replace("headers: { 'Content-Type': 'application/json', 'Authorization': 'Basic ' + btoa('admin:' + adminPass) },", "headers: { 'Content-Type': 'application/json' },")

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("Content type fixed!")

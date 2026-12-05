import io

path = "C:/Users/91980/Desktop/quiz-solver-frontend/index.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

# Add a global variable for rzp_key
old_setup = """let sessionToken = localStorage.getItem('qs_session_token');
        let userEmail = localStorage.getItem('qs_user_email');"""
new_setup = """let sessionToken = localStorage.getItem('qs_session_token');
        let userEmail = localStorage.getItem('qs_user_email');
        let rzpKeyId = "rzp_test_TSnZtlrdRVyNhZ"; // Fallback"""
html = html.replace(old_setup, new_setup)

# Fetch it during init
old_init = """fetch(`${API_BASE}/api/pools/config`)"""
new_init = """fetch(`${API_BASE}/api/config`).then(r => r.json()).then(d => { if(d.rzp_key_id) rzpKeyId = d.rzp_key_id; }).catch(()=>{});
            fetch(`${API_BASE}/api/pools/config`)"""
html = html.replace(old_init, new_init)

# Use it in checkout
old_checkout = """"key": "rzp_test_TSnZtlrdRVyNhZ","""
new_checkout = """"key": rzpKeyId,"""
html = html.replace(old_checkout, new_checkout)

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("Patched index.html for dynamic RZP key!")

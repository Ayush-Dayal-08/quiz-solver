import io

path = "C:/Users/91980/Desktop/quiz-solver-frontend/index.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

import re
# Find the fetch for create-order and inject the insurance check before it, then use it in the body.
new_code = """
            // Paid Tier (Razorpay)
            const wantsInsurance = document.getElementById('chk-insurance') ? document.getElementById('chk-insurance').checked : false;
            try {
                // 1. Create Order on Backend
                const orderRes = await fetch(`${API_BASE}/api/payment/create-order`, {
                    method: 'POST',
                    headers: { 
                        'Content-Type': 'application/json',
                        'Authorization': `Bearer ${sessionToken}`
                    },
                    body: JSON.stringify({ tier: tier, insurance: wantsInsurance })
                });
"""
html = re.sub(r'// Paid Tier \(Razorpay\)\s*try \{\s*// 1\. Create Order on Backend\s*const orderRes = await fetch\(\`\$\{API_BASE\}/api/payment/create-order\`, \{\s*method: \'POST\',\s*headers: \{ \s*\'Content-Type\': \'application/json\',\s*\'Authorization\': \`Bearer \$\{sessionToken\}\`\s*\},\s*body: JSON\.stringify\(\{ tier: tier, insurance: false \}\)\s*\}\);', new_code.strip(), html)

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("Updated.")

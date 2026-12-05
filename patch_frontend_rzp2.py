import io
import re

path = "C:/Users/91980/Desktop/quiz-solver-frontend/index.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

# Make sure razorpay JS is included in the head
if "checkout.razorpay.com/v1/checkout.js" not in html:
    html = html.replace('</head>', '    <script src="https://checkout.razorpay.com/v1/checkout.js"></script>\n</head>')

new_checkout = """
        // Handle Checkout via Razorpay
        async function checkout(tier) {
            if (!currentUser) {
                alert("Please Sign in with Google first!");
                initGoogleAuth();
                return;
            }
            if (tier === 'free') {
                try {
                    const res = await fetch(`${API_BASE}/api/keys/generate-free`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ email: currentUser.email })
                    });
                    if (res.ok) {
                        alert("Free key generated successfully! Check your dashboard.");
                        refreshDashboard();
                    } else {
                        const err = await res.json();
                        alert("Error: " + err.detail);
                    }
                } catch(e) {
                    alert("Network error.");
                }
                return;
            }
            
            // Paid Tier (Razorpay)
            try {
                // 1. Create Order on Backend
                const orderRes = await fetch(`${API_BASE}/api/payment/create-order`, {
                    method: 'POST',
                    headers: { 
                        'Content-Type': 'application/json',
                        'Authorization': `Bearer ${sessionToken}`
                    },
                    body: JSON.stringify({ tier: tier, insurance: false })
                });
                
                if (!orderRes.ok) {
                    const err = await orderRes.json();
                    alert("Error creating order: " + err.detail);
                    return;
                }
                
                const orderData = await orderRes.json();
                
                // 2. Open Razorpay Checkout
                const options = {
                    "key": "rzp_test_TSnZtlrdRVyNhZ", // Test Key ID
                    "amount": orderData.amount * 100, // Paise
                    "currency": "INR",
                    "name": "Quiz Solver",
                    "description": tier.toUpperCase() + " Access Key",
                    "order_id": orderData.order_id,
                    "handler": async function (response) {
                        // 3. Verify Payment Signature on Backend
                        try {
                            const verifyRes = await fetch(`${API_BASE}/api/payment/verify`, {
                                method: 'POST',
                                headers: { 
                                    'Content-Type': 'application/json',
                                    'Authorization': `Bearer ${sessionToken}`
                                },
                                body: JSON.stringify({
                                    razorpay_payment_id: response.razorpay_payment_id,
                                    razorpay_order_id: response.razorpay_order_id,
                                    razorpay_signature: response.razorpay_signature,
                                    tier: tier,
                                    count: tier === 'squad' ? 5 : 1
                                })
                            });
                            
                            if (verifyRes.ok) {
                                alert("Payment successful! Your key(s) have been generated and added to your dashboard.");
                                refreshDashboard();
                            } else {
                                alert("Payment verification failed on server.");
                            }
                        } catch(e) {
                            alert("Error verifying payment.");
                        }
                    },
                    "prefill": {
                        "name": currentUser.name,
                        "email": currentUser.email
                    },
                    "theme": {
                        "color": "#6366f1"
                    }
                };
                
                const rzp1 = new Razorpay(options);
                rzp1.on('payment.failed', function (response){
                    alert("Payment Failed: " + response.error.description);
                });
                rzp1.open();
                
            } catch(e) {
                alert("Error connecting to payment gateway.");
            }
        }
"""
html = re.sub(r'async function checkout\(tier\).*?catch \(e\) \{\s*alert\(\"Could not connect to payment server\.\"\);\s*\}\s*\}', new_checkout, html, flags=re.DOTALL)

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("Frontend updated with razorpay.")

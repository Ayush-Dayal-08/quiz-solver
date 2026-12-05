import io
import re

path = "C:/Users/91980/Desktop/quiz-solver-frontend/index.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

# 1. Add Launch Banner (replace whatever banner is there)
html = re.sub(
    r'<div class="inline-block[^>]+>.*?</div>', 
    """<div class="inline-block bg-green-500/20 text-green-400 px-4 py-2 rounded-full text-sm font-bold mb-6 border border-green-500/30 animate-pulse">
                    🎉 LAUNCH EVENT: 24-Hour Free Trial Active! No limits.
                </div>""", 
    html, count=1, flags=re.DOTALL
)

# 2. VIP Button
html = re.sub(
    r'<button onclick="checkout\(\'vip\'\)" class="w-full bg-brand-600 hover:bg-brand-500 text-white py-3 rounded-lg font-semibold transition">\s*Pay via Razorpay\s*</button>',
    """<button disabled class="w-full bg-brand-600/50 cursor-not-allowed text-white py-3 rounded-lg font-semibold transition">Coming Soon</button>""",
    html
)

# 3. Private Button
html = re.sub(
    r'<button onclick="checkout\(\'private\'\)" class="w-full glass-panel hover:bg-white/5 py-3 rounded-lg font-semibold transition border border-gray-600">\s*Pay via Razorpay\s*</button>',
    """<button disabled class="w-full glass-panel/50 cursor-not-allowed py-3 rounded-lg font-semibold transition border border-gray-600/50 text-gray-500">Coming Soon</button>""",
    html
)

# 4. Squad Button
html = re.sub(
    r'<button onclick="checkout\(\'squad\'\)" class="w-full glass-panel hover:bg-white/5 py-3 rounded-lg font-semibold transition border border-gray-600">\s*Buy 5-Pack\s*</button>',
    """<button disabled class="w-full glass-panel/50 cursor-not-allowed py-3 rounded-lg font-semibold transition border border-gray-600/50 text-gray-500">Coming Soon</button>""",
    html
)

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("Regex patch applied!")

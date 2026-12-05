import io
import re

path = "C:/Users/91980/Desktop/quiz-solver-frontend/index.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

# Replace the header Ghost button
old_header_btn = """<a href="#pricing" class="bg-gradient-to-r from-purple-600 to-brand-600 hover:from-purple-500 hover:to-brand-500 text-white px-8 py-3 rounded-lg font-semibold transition shadow-xl shadow-purple-500/20 flex items-center justify-center gap-2 border border-purple-400/30">
                    ☁️ Run in Cloud (Ghost Mode)
                </a>"""
new_header_btn = """<a href="#pricing" class="bg-gradient-to-r from-purple-600 to-brand-600 hover:from-purple-500 hover:to-brand-500 text-white px-8 py-3 rounded-lg font-semibold transition shadow-xl shadow-purple-500/20 flex items-center justify-center gap-2 border border-purple-400/30">
                    ☁️ Run in Cloud (Coming Soon)
                </a>"""
html = html.replace(old_header_btn, new_header_btn)

# Replace the pricing panel Ghost button
old_price_btn = """<button onclick="checkout('ghost')" class="w-full bg-purple-600 hover:bg-purple-500 text-white py-3 rounded-lg font-semibold transition">
                        Run in Cloud
                    </button>"""
new_price_btn = """<button disabled class="w-full bg-purple-600/50 cursor-not-allowed text-white py-3 rounded-lg font-semibold transition">
                        Coming Soon
                    </button>"""
html = html.replace(old_price_btn, new_price_btn)

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("Updated index.html Ghost buttons!")

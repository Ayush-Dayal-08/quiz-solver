import io

path = "C:/Users/91980/Desktop/quiz-solver-frontend/index.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

# 1. Add Launch Banner
old_banner = """<div class="inline-block bg-purple-500/20 text-purple-400 px-4 py-1.5 rounded-full text-sm font-semibold mb-6 border border-purple-500/30">
                    ✨ Now Introducing: Ghost Mode (Cloud Runner)
                </div>"""
new_banner = """<div class="inline-block bg-green-500/20 text-green-400 px-4 py-2 rounded-full text-sm font-bold mb-6 border border-green-500/30 animate-pulse">
                    🎉 LAUNCH EVENT: 24-Hour Free Trial Active! No limits.
                </div>"""
html = html.replace(old_banner, new_banner)

# 2. Change VIP button to Coming Soon
old_vip_btn = """<button onclick="checkout('vip')" class="w-full bg-blue-600 hover:bg-blue-500 text-white py-3 rounded-lg font-semibold transition">
                            Buy VIP
                        </button>"""
new_vip_btn = """<button disabled class="w-full bg-blue-600/50 cursor-not-allowed text-white py-3 rounded-lg font-semibold transition">
                            Coming Soon
                        </button>"""
html = html.replace(old_vip_btn, new_vip_btn)

# 3. Change Private button to Coming Soon
old_private_btn = """<button onclick="checkout('private')" class="w-full bg-brand-600 hover:bg-brand-500 text-white py-3 rounded-lg font-semibold transition">
                        Buy Private
                    </button>"""
new_private_btn = """<button disabled class="w-full bg-brand-600/50 cursor-not-allowed text-white py-3 rounded-lg font-semibold transition">
                        Coming Soon
                    </button>"""
html = html.replace(old_private_btn, new_private_btn)

# 4. Change Free Tier text to Trial
html = html.replace("Free Tier", "Launch Trial")
html = html.replace("Generate Free Key", "Generate Trial Key")

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("Frontend updated for Launch Event!")

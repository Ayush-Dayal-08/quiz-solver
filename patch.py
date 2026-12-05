import io

path = "C:/Users/91980/Desktop/quiz-solver-frontend/index.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

html = html.replace('Standard Pool</h3>\n                    <div class="text-4xl', 'Standard Pool</h3>\n                    <div id="price-free" class="text-4xl')
html = html.replace('VIP Pool</h3>\n                    <div class="text-4xl', 'VIP Pool</h3>\n                    <div id="price-vip" class="text-4xl')
html = html.replace('Private Pool</h3>\n                    <div class="text-4xl', 'Private Pool</h3>\n                    <div id="price-private" class="text-4xl')
html = html.replace('Squad Pack</h3>\n                    <div class="text-4xl', 'Squad Pack</h3>\n                    <div id="price-squad" class="text-4xl')
html = html.replace('Ghost Mode</h3>\n                    <div class="text-4xl', 'Ghost Mode</h3>\n                    <div id="price-ghost" class="text-4xl')

js = '''
        // Fetch dynamic pricing
        async function loadPricing() {
            try {
                const res = await fetch(`${API_BASE}/api/pricing`);
                if (res.ok) {
                    const cfg = await res.json();
                    document.getElementById('price-free').innerText = '₹' + cfg.pools.free.price_inr;
                    document.getElementById('price-vip').innerText = '₹' + cfg.pools.vip.price_inr;
                    document.getElementById('price-private').innerText = '₹' + cfg.pools.private.price_inr;
                    document.getElementById('price-ghost').innerText = '₹' + cfg.pools.ghost.price_inr;
                    const squadBase = cfg.pools.vip.price_inr * cfg.squad_pack_size;
                    const squadDisc = squadBase * (1 - (cfg.squad_pack_discount_percent / 100));
                    document.getElementById('price-squad').innerHTML = `₹${Math.round(squadDisc)} <span class="text-lg text-gray-500 line-through">₹${squadBase}</span>`;
                }
            } catch(e) {}
        }
        loadPricing();

        window.onload'''

html = html.replace('window.onload', js)

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("Updated successfully")

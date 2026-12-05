import requests
import time

API = "https://api.ayush-dayal.tech"
AUTH = ("admin", "datayal.1")

print("1. Current Public Pricing:")
r = requests.get(f"{API}/api/pricing")
data = r.json()
print(f"VIP Price: ₹{data['pools']['vip']['price_inr']}")
print(f"Squad Pack Discount: {data['squad_pack_discount_percent']}%")

print("\n2. Admin action: Updating VIP Price to ₹99...")
config_payload = {
    "pools": {
        "free": {"tier": "free", "time_limit_minutes": 45, "cooldown_hours": 5.0, "max_concurrent": 1, "price_inr": 0, "insurance_price_inr": 20, "enabled": True},
        "vip": {"tier": "vip", "time_limit_minutes": 60, "cooldown_hours": 0.0, "max_concurrent": 2, "price_inr": 99, "insurance_price_inr": 20, "enabled": True},
        "private": {"tier": "private", "time_limit_minutes": 120, "cooldown_hours": 0.0, "max_concurrent": -1, "price_inr": 100, "insurance_price_inr": 20, "enabled": True},
        "ghost": {"tier": "ghost", "time_limit_minutes": 120, "cooldown_hours": 0.0, "max_concurrent": -1, "price_inr": 299, "insurance_price_inr": 20, "enabled": True}
    },
    "squad_pack_size": 5,
    "squad_pack_discount_percent": 25,
    "surge_enabled": False,
    "surge_multiplier": 2.0,
    "surge_start_hour": 0,
    "surge_end_hour": 24,
    "allowed_domain": "amityonline.com"
}
r2 = requests.post(f"{API}/api/admin/config", auth=AUTH, json=config_payload)
print(f"Admin Update Status: {r2.status_code}")

print("\n3. Simulating Frontend JavaScript (Fetching updated public pricing):")
r3 = requests.get(f"{API}/api/pricing")
data3 = r3.json()
vip_new = data3['pools']['vip']['price_inr']
squad_base = vip_new * data3['squad_pack_size']
squad_final = squad_base * (1 - (data3['squad_pack_discount_percent'] / 100))

print(f"✅ NEW VIP Price Fetched: ₹{vip_new}")
print(f"✅ NEW Squad Pack Recalculated: ₹{int(squad_final)} (crossed out: ₹{squad_base})")

print("\n4. Reverting back to normal (₹40)...")
config_payload['pools']['vip']['price_inr'] = 40
requests.post(f"{API}/api/admin/config", auth=AUTH, json=config_payload)
print("Done.")

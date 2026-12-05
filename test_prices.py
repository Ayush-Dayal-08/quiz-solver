import requests
import time
import base64

ADMIN_AUTH = 'Basic ' + base64.b64encode(b'admin:datayal.1').decode()
USER_JWT = None

def run_test():
    print("--- 1. Testing Default Price ---")
    cfg = requests.get('http://localhost:8000/api/admin/config', headers={'Authorization': ADMIN_AUTH}).json()
    print("Base VIP Price (Admin Config):", cfg['pools']['vip']['price_inr'])
    print("Base Private Price (Admin Config):", cfg['pools']['private']['price_inr'])
    print("Surge Enabled:", cfg['surge_enabled'])

    print("\n--- 2. Updating Prices & Enabling Surge ---")
    cfg['pools']['vip']['price_inr'] = 50
    cfg['pools']['private']['price_inr'] = 200
    cfg['surge_enabled'] = True
    cfg['surge_start_hour'] = 0
    cfg['surge_end_hour'] = 24  # Always active
    cfg['surge_multiplier'] = 2.0
    
    res = requests.post('http://localhost:8000/api/admin/config', headers={'Authorization': ADMIN_AUTH}, json=cfg)
    print("Update Config Response:", res.status_code)

    # Let's see if the price changes in the config
    cfg_updated = requests.get('http://localhost:8000/api/admin/config', headers={'Authorization': ADMIN_AUTH}).json()
    print("Updated VIP Price (Admin Config):", cfg_updated['pools']['vip']['price_inr'])
    print("Updated Private Price (Admin Config):", cfg_updated['pools']['private']['price_inr'])
    print("Updated Surge Enabled:", cfg_updated['surge_enabled'])
    
    print("\n--- 3. Stress Test: Reverting Config to Normal ---")
    cfg_updated['pools']['vip']['price_inr'] = 40
    cfg_updated['pools']['private']['price_inr'] = 100
    cfg_updated['surge_enabled'] = False
    requests.post('http://localhost:8000/api/admin/config', headers={'Authorization': ADMIN_AUTH}, json=cfg_updated)
    print("Config reverted to normal.")

run_test()

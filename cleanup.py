import json
import sqlite3
import os

print('Cleaning api_keys.json...')
with open('server/api_keys.json', 'r') as f:
    keys = json.load(f)
keys_to_keep = {k: v for k, v in keys.items() if not v['name'].startswith('test_') and not v['name'].startswith('reward-') and not v['name'].startswith('Referral-')}
with open('server/api_keys.json', 'w') as f:
    json.dump(keys_to_keep, f, indent=2)

print('Cleaning users.db...')
conn = sqlite3.connect('server/users.db')
conn.execute("DELETE FROM users WHERE email LIKE '%friend%' OR email = 'referrer@amityonline.com' OR email = 'test@amityonline.com'")
conn.commit()
conn.close()
print('Done!')

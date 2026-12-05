import io

path = "C:/Users/91980/Desktop/project works/quiz-solver/server/app.py"
with io.open(path, 'r', encoding='utf-8') as f:
    content = f.read()

func = """
    # If successful, issue keys
    tier = PoolTier(tier_str)
    pool_cfg = config.get_config().pools.get(tier.value)
    time_limit = pool_cfg.time_limit_minutes if pool_cfg else 60
    
    generated_keys = []
    for _ in range(count):
        key = auth.create_key(
            name=f"{tier.value}-{email}",
            tier=tier,
            owner_email=email,
            shareable=True,
            time_limit_minutes=time_limit
        )
        generated_keys.append(key.key)
        
    return {"status": "success", "keys": generated_keys}
"""

import re
content = re.sub(r'# If successful, issue keys.*?return \{"status\": \"success\", \"keys\": generated_keys\}', func.strip(), content, flags=re.DOTALL)

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(content)
print("Fixed.")

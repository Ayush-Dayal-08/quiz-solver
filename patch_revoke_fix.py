import io
import re

path = "C:/Users/91980/Desktop/project works/quiz-solver/server/app.py"
with io.open(path, 'r', encoding='utf-8') as f:
    code = f.read()

old_revoke = """@app.post("/api/admin/revoke-trials")
async def admin_revoke_trials(admin: bool = Depends(verify_admin)):
    revoked_count = 0
    # Create a copy of keys to iterate safely
    keys_to_revoke = [k for k, key in auth_manager.keys.items() if key.tier == PoolTier.FREE]
    
    for k in keys_to_revoke:
        # Revoke the key in AuthManager
        auth_manager.revoke_key(k)
        # Also remove from DB completely
        user_db.delete_key(k)
        revoked_count += 1
        
    return {"status": "success", "revoked_count": revoked_count}"""

new_revoke = """@app.post("/api/admin/revoke-trials")
async def admin_revoke_trials(admin: bool = Depends(verify_admin)):
    revoked_count = 0
    # Create a copy of keys to iterate safely
    keys_to_revoke = [k for k, key in auth.api_keys.items() if key.tier == PoolTier.FREE]
    
    for k in keys_to_revoke:
        auth.revoke_key(k)
        revoked_count += 1
        
    return {"status": "success", "revoked_count": revoked_count}"""

code = code.replace(old_revoke, new_revoke)

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(code)
print("Fixed revoke endpoint!")

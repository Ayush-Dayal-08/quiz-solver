import io
import re

path = "C:/Users/91980/Desktop/project works/quiz-solver/server/app.py"
with io.open(path, 'r', encoding='utf-8') as f:
    content = f.read()

# Strip any bad additions
lines = content.split('\n')
new_lines = []
skip = False
for line in lines:
    if "@app.get(\"/api/pricing\")" in line or "@app.get(\" /api/pricing)" in line:
        skip = True
    if skip and line.strip() == "return pool_manager.get_config().model_dump()":
        skip = False
        continue
    if skip and line.strip() == "return config.get_config().model_dump()":
        skip = False
        continue
    if skip and line.startswith('async def get_public_pricing'):
        continue
    if skip and '"""' in line:
        continue
    
    if not skip:
        new_lines.append(line)

content = '\n'.join(new_lines)

# Inject correctly at the bottom
injection = """
@app.get("/api/pricing")
async def get_public_pricing():
    return pool_manager.get_config().model_dump()
"""

# replace update_pool_config to have it right after
content = content.replace('async def update_pool_config(config: dict, admin: str = Depends(verify_admin)):', injection + '\n@app.post("/api/admin/config")\nasync def update_pool_config(config: dict, admin: str = Depends(verify_admin)):')

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(content)
print("Cleaned and injected.")

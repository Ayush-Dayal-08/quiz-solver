import io
import re

path = "C:/Users/91980/Desktop/project works/quiz-solver/server/app.py"
with io.open(path, 'r', encoding='utf-8') as f:
    code = f.read()

old_code = """
    can_generate, remaining_hours = user_db.can_generate_free_key(email, pool_cfg.cooldown_hours)
    can_generate = True  # Bypass cooldown for testing
    if not can_generate:
        raise HTTPException(status_code=429, detail=f"Cooldown active. Try again later.")
"""

new_code = """
    can_generate, remaining_hours = user_db.can_generate_free_key(email, pool_cfg.cooldown_hours)
    if not can_generate:
        hrs = int(remaining_hours)
        mins = int((remaining_hours - hrs) * 60)
        time_str = f"{hrs}h {mins}m" if hrs > 0 else f"{mins}m"
        raise HTTPException(status_code=429, detail=f"Cooldown active. Please wait {time_str} before generating another free key.")
"""

code = code.replace(old_code.strip('\n'), new_code.strip('\n'))

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(code)
print("Restored cooldown and added time_str!")

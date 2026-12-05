import io
import re

path = "C:/Users/91980/Desktop/project works/quiz-solver/server/app.py"
with io.open(path, 'r', encoding='utf-8') as f:
    code = f.read()

# Fix the 'squad' tier parsing in verify_razorpay_payment
# We find:
#     # If successful, issue keys
#     tier = PoolTier(tier_str)

old_code = """
    # If successful, issue keys
    tier = PoolTier(tier_str)
"""

new_code = """
    # If successful, issue keys
    actual_tier_str = "vip" if tier_str == "squad" else tier_str
    tier = PoolTier(actual_tier_str)
"""

if old_code.strip() in code:
    code = code.replace(old_code.strip(), new_code.strip())
else:
    # Just in case whitespace doesn't match perfectly
    code = re.sub(
        r'# If successful, issue keys\s*tier = PoolTier\(tier_str\)',
        '# If successful, issue keys\n    actual_tier_str = "vip" if tier_str == "squad" else tier_str\n    tier = PoolTier(actual_tier_str)',
        code
    )

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(code)
print("app.py patched!")

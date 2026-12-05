import json

path = '/home/ubuntu/quiz-solver/server/pool_config.json'
with open(path, 'r') as f:
    data = json.load(f)

data['allowed_domain'] = ""

with open(path, 'w') as f:
    json.dump(data, f, indent=4)

print("Removed domain restriction!")

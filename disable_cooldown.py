import json

path = '/home/ubuntu/quiz-solver/server/pool_config.json'
with open(path, 'r') as f:
    data = json.load(f)

data['pools']['free']['cooldown_hours'] = 0.0

with open(path, 'w') as f:
    json.dump(data, f, indent=4)

print("Cooldown disabled!")

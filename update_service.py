import sys
path = '/etc/systemd/system/quiz-solver.service'
with open(path, 'r') as f:
    lines = f.readlines()
new_lines = []
for line in lines:
    if 'RZP_KEY_ID' not in line and 'RZP_KEY_SECRET' not in line:
        new_lines.append(line)
        if line.strip() == '[Service]':
            new_lines.append('Environment="RZP_KEY_ID=rzp_live_TSsCFLV2mybw6s"\n')
            new_lines.append('Environment="RZP_KEY_SECRET=Fi74uXhsR25mUyb799kZYWLo"\n')
with open(path, 'w') as f:
    f.writelines(new_lines)
print("Service updated")

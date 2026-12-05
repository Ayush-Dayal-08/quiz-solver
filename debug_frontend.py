import io

path = "C:/Users/91980/Desktop/quiz-solver-frontend/index.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

import re
html = re.sub(r'alert\(\"Error verifying payment\.\"\);', 'alert("Error verifying payment: " + (e.message || e)); console.error(e);', html)

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("Updated alert.")

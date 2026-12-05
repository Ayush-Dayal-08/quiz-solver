import io

path = "C:/Users/91980/Desktop/quiz-solver-frontend/index.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

old_code = """
                if (res.ok) {
                    const data = await res.json();
                    updateWorkerBanner(data);
                }
"""

new_code = """
                if (res.ok) {
                    const data = await res.json();
                    updateWorkerBanner(data);
                } else {
                    updateWorkerBanner({ connected: false });
                }
"""

html = html.replace(old_code, new_code)

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)
print("Fixed pollWorkerStatus in index.html!")

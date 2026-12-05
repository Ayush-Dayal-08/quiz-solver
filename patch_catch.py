import io

path = "C:/Users/91980/Desktop/quiz-solver-frontend/index.html"
with io.open(path, 'r', encoding='utf-8') as f:
    html = f.read()

old_catch = """} catch(e) {
                alert("Error connecting to payment gateway.");
            }"""
new_catch = """} catch(e) {
                alert("Error connecting to payment gateway. Please hard refresh (Ctrl+F5). Details: " + e.message);
                console.error(e);
            }"""
html = html.replace(old_catch, new_catch)

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(html)

import io

path = "C:/Users/91980/Desktop/project works/quiz-solver/server/app.py"
with io.open(path, 'r', encoding='utf-8') as f:
    content = f.read()

content = content.replace("from pydantic import BaseModel`nfrom server.models import", "from pydantic import BaseModel\nfrom server.models import")

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(content)
print("Fixed!")

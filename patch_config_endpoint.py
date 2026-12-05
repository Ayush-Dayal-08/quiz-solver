import io

path = "C:/Users/91980/Desktop/project works/quiz-solver/server/app.py"
with io.open(path, 'r', encoding='utf-8') as f:
    code = f.read()

new_endpoint = """
@app.get("/api/config")
async def get_public_config():
    return {
        "rzp_key_id": RZP_KEY_ID
    }

@app.post("/api/payment/create-order")
"""

code = code.replace('@app.post("/api/payment/create-order")', new_endpoint)

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(code)

print("Added /api/config endpoint!")

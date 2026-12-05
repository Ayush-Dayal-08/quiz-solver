import io

path = "C:/Users/91980/Desktop/project works/quiz-solver/server/app.py"
with io.open(path, 'r', encoding='utf-8') as f:
    content = f.read()

func = """
async def update_admin_config(request: Request, admin: str = Depends(verify_admin)):
    body = await request.json()
    try:
        new_config = GlobalConfig(**body)
        with config._lock:
            config.config = new_config
            config.save()
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"status": "ok"}

@app.get("/api/pricing")
async def get_public_pricing():
    return config.get_config().model_dump()
"""

# There is a dangling @app.post("/api/admin/config")
# Replace it completely.
content = content.replace('@app.post("/api/admin/config")', '@app.post("/api/admin/config")' + func)

with io.open(path, 'w', encoding='utf-8') as f:
    f.write(content)

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.routers import api
from app.seed import seed_if_empty

seed_if_empty()

app = FastAPI(title="遥测脊")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(api.router, prefix="/api")


@app.get("/api/健康")
def health_check():
    return {"ok": True, "product": "遥测脊"}

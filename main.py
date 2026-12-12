import os
from fastapi import FastAPI

app = FastAPI(
    title="RAJ Domains API",
    version="1.0.0"
)

@app.get("/")
def home():
    return {
        "platform": "RAJ Domains",
        "status": "running"
    }

@app.get("/health")
def health():
    return {"status": "healthy"}

@app.get("/v1/domain-api/status")
def domain_api_status():
    mode = os.getenv("DOMAIN_API_MODE", "test")
    key = (
        os.getenv("DOMAIN_API_TEST_KEY")
        if mode == "test"
        else os.getenv("DOMAIN_API_KEY")
    )
    return {
        "mode": mode,
        "credentials_configured": bool(
            os.getenv("DOMAIN_API_BAYI_ID") and key
        )
    }

import os
import re
import uuid
from decimal import Decimal, ROUND_CEILING
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
import httpx

app = FastAPI(title="RAJ Domains API", version="1.1.0")

MARKUP_FACTOR = Decimal("1.54")

ZERO_DECIMAL = {"JPY", "KRW"}
THREE_DECIMAL = {"KWD", "BHD", "OMR", "JOD"}

def calculate_customer_price(provider_cost, currency):
    cost = Decimal(str(provider_cost))
    if cost < 0:
        raise ValueError("Provider cost cannot be negative.")

    internal_price = cost * Decimal("1.54")

    # Round UP to the smallest whole-number price ending in 99.
    steps = ((internal_price - Decimal("99")) / Decimal("100"))
    steps = steps.to_integral_value(rounding=ROUND_CEILING)

    return Decimal("99") + (steps * Decimal("100"))

class DomainSearch(BaseModel):
    domainName: str = Field(min_length=3, max_length=253)

@app.get("/health")
def health():
    return {"status": "healthy", "platform": "RAJ Domains"}

@app.get("/v1/domain-api/status")
def domain_api_status():
    mode = os.getenv("DOMAIN_API_MODE", "test").lower()
    key = os.getenv("DOMAIN_API_TEST_KEY") if mode == "test" else os.getenv("DOMAIN_API_KEY")
    return {
        "mode": mode,
        "credentials_configured": bool(
            os.getenv("DOMAIN_API_BAYI_ID") and key
        )
    }

@app.post("/v1/domains/search")
async def search_domain(request: DomainSearch):
    domain = request.domainName.strip().lower().rstrip(".")
    if not re.fullmatch(
        r"(?=.{3,253}$)(?!-)[a-z0-9-]+(?:\.[a-z0-9-]+)+",
        domain
    ):
        raise HTTPException(status_code=400, detail="Please enter a valid domain name.")

    mode = os.getenv("DOMAIN_API_MODE", "test").lower()
    bayi_id = os.getenv("DOMAIN_API_BAYI_ID")
    api_key = (
        os.getenv("DOMAIN_API_TEST_KEY")
        if mode == "test"
        else os.getenv("DOMAIN_API_KEY")
    )

    if mode not in ("test", "production"):
        raise HTTPException(status_code=500, detail="Domain provider mode is misconfigured.")

    if not bayi_id or not api_key:
        raise HTTPException(status_code=503, detail="Domain search is temporarily unavailable.")

    base = (
        "https://ote.domainresellerapi.com"
        if mode == "test"
        else "https://api.domainresellerapi.com"
    )
    url = base + "/api/v1/domains/search"

    headers = {
        "X-API-KEY": api_key,
        "__reseller": bayi_id,
        "Content-Type": "application/json",
        "X-Correlation-ID": str(uuid.uuid4())
    }

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.post(
                url,
                headers=headers,
                json={"domainName": domain}
            )
        response.raise_for_status()
        data = response.json()
        info = data.get("info", {})
        status = str(info.get("status", "UNKNOWN")).upper()

        result = {
            "domainName": domain,
            "status": status,
            "available": status == "AVAILABLE"
        }

        if status == "AVAILABLE":
            provider_cost = info.get("price")
            currency = info.get("currency", "USD")
            if provider_cost is None:
                raise HTTPException(status_code=502, detail="Provider price unavailable.")

            result["sellingPrice"] = str(
                calculate_customer_price(provider_cost, currency)
            )
            result["currency"] = currency

        return result

    except HTTPException:
        raise
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="Domain provider timed out. Please try again.")
    except httpx.HTTPStatusError:
        raise HTTPException(status_code=502, detail="Domain provider could not process the search.")
    except Exception:
        raise HTTPException(status_code=502, detail="Unable to complete domain search.")

@app.get("/")
def homepage():
    return FileResponse("static/index.html")

app.mount("/static", StaticFiles(directory="static"), name="static")

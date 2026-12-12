import os
import re
import uuid
import time
from decimal import Decimal, ROUND_CEILING
from babel.numbers import get_territory_currencies
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
import httpx

app = FastAPI(title="RAJ Domains API", version="1.2.0")

MARKUP_FACTOR = Decimal("1.54")

# Currency codes published in Razorpay's international-payment documentation.
SUPPORTED_CURRENCIES = set("""
AED ALL AMD AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB
BRL BSD BTN BWP BZD CAD CHF CLP CNY COP CRC CUP CVE CZK DJF
DKK DOP DZD EGP ETB EUR FJD GBP GHS GIP GMD GNF GTQ GYD HKD
HNL HRK HTG HUF IDR ILS INR IQD ISK JMD JOD JPY KES KGS KHR
KMF KRW KWD KYD KZT LAK LKR LRD LSL MAD MDL MGA MKD MMK MNT
MOP MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PEN
PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SCR SEK SGD SLL
SOS SVC SZL THB TND TRY TTD TWD TZS UAH UGX USD UYU UZS
VND VUV XAF XCD XOF XPF YER ZAR ZMW
""".split())

ZERO_DECIMAL = {
    "BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF",
    "KRW", "PYG", "RWF", "UGX", "VND", "VUV",
    "XAF", "XOF", "XPF"
}
THREE_DECIMAL = {"BHD", "IQD", "JOD", "KWD", "OMR", "TND"}

_fx_cache = {}
_fx_cache_at = 0
FX_CACHE_SECONDS = 3600


def get_customer_currency(country_code):
    country_code = str(country_code or "IN").upper()

    if not re.fullmatch(r"[A-Z]{2}", country_code):
        country_code = "IN"

    try:
        currencies = get_territory_currencies(
            country_code, tender=True
        )
        for currency in currencies:
            if currency in SUPPORTED_CURRENCIES:
                return currency
    except Exception:
        pass

    # Safe checkout fallback if the country's currency is unsupported.
    return "USD"


def currency_exponent(currency):
    if currency in ZERO_DECIMAL:
        return 0
    if currency in THREE_DECIMAL:
        return 3
    return 2


def convert_currency_amount(amount, from_currency, to_currency, rates):
    amount = Decimal(str(amount))
    source = str(from_currency).upper()
    target = str(to_currency).upper()

    if source == target:
        return amount

    if source not in rates or target not in rates:
        raise ValueError("Required exchange rate is unavailable.")

    source_rate = Decimal(str(rates[source]))
    target_rate = Decimal(str(rates[target]))

    if source_rate <= 0 or target_rate <= 0:
        raise ValueError("Invalid exchange rate.")

    return amount * target_rate / source_rate


def calculate_customer_price(provider_cost, currency):
    cost = Decimal(str(provider_cost))
    if cost < 0:
        raise ValueError("Provider cost cannot be negative.")

    internal_price = cost * MARKUP_FACTOR

    # Round UP to the smallest whole-number amount ending in 99.
    steps = ((internal_price - Decimal("99")) / Decimal("100"))
    steps = steps.to_integral_value(rounding=ROUND_CEILING)

    return Decimal("99") + (steps * Decimal("100"))


async def get_usd_rates():
    global _fx_cache, _fx_cache_at

    now = time.monotonic()
    if _fx_cache and now - _fx_cache_at < FX_CACHE_SECONDS:
        return _fx_cache

    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            response = await client.get(
                "https://open.er-api.com/v6/latest/USD"
            )
            response.raise_for_status()
            data = response.json()

        if data.get("result") != "success":
            raise ValueError("Exchange-rate service returned an invalid result.")

        rates = data.get("rates", {})
        rates["USD"] = 1

        if "INR" not in rates:
            raise ValueError("INR rate missing.")

        _fx_cache = rates
        _fx_cache_at = now
        return rates

    except Exception:
        if _fx_cache:
            # Use the last known successful rates only.
            return _fx_cache
        raise HTTPException(
            status_code=503,
            detail="Currency conversion is temporarily unavailable. Please try again."
        )


class DomainSearch(BaseModel):
    domainName: str = Field(min_length=3, max_length=253)
    countryCode: str = Field(default="IN", min_length=2, max_length=2)


@app.get("/health")
def health():
    return {"status": "healthy", "platform": "RAJ Domains"}


@app.get("/v1/domain-api/status")
def domain_api_status():
    mode = os.getenv("DOMAIN_API_MODE", "test").lower()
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


@app.get("/v1/currency/resolve/{country_code}")
def resolve_currency(country_code: str):
    currency = get_customer_currency(country_code)
    return {
        "countryCode": country_code.upper(),
        "currency": currency,
        "exponent": currency_exponent(currency)
    }



_tld_catalogue_cache = []
_tld_catalogue_cache_at = 0


async def get_tld_periods(base, headers, tld):
    global _tld_catalogue_cache, _tld_catalogue_cache_at

    if not _tld_catalogue_cache or time.monotonic() - _tld_catalogue_cache_at > 86400:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(
                base + "/api/v1/products/tlds",
                headers=headers,
                params={"maxResultCount": 500, "skipCount": 0, "currency": "USD"}
            )
            response.raise_for_status()
            payload = response.json()
            _tld_catalogue_cache = payload.get("items", [])
            _tld_catalogue_cache_at = time.monotonic()

    item = next(
        (x for x in _tld_catalogue_cache
         if str(x.get("name", "")).lower().lstrip(".") == tld),
        None
    )
    if not item:
        raise ValueError("TLD not found in provider catalogue.")

    return sorted({
        int(x) for x in item.get("registrationPeriods", [])
        if str(x).isdigit() and 1 <= int(x) <= 10
    })


@app.post("/v1/domains/search")
async def search_domain(request: DomainSearch):
    domain = request.domainName.strip().lower().rstrip(".")

    if not re.fullmatch(
        r"(?=.{3,253}$)(?!-)[a-z0-9-]+(?:\.[a-z0-9-]+)+",
        domain
    ):
        raise HTTPException(400, "Please enter a valid domain name.")

    country_code = request.countryCode.upper()
    customer_currency = get_customer_currency(country_code)

    mode = os.getenv("DOMAIN_API_MODE", "test").lower()
    bayi_id = os.getenv("DOMAIN_API_BAYI_ID")
    api_key = (
        os.getenv("DOMAIN_API_TEST_KEY")
        if mode == "test" else os.getenv("DOMAIN_API_KEY")
    )

    if mode not in ("test", "production"):
        raise HTTPException(500, "Domain provider mode is misconfigured.")
    if not bayi_id or not api_key:
        raise HTTPException(503, "Domain search is temporarily unavailable.")

    base = (
        "https://ote.domainresellerapi.com"
        if mode == "test"
        else "https://api.domainresellerapi.com"
    )

    headers = {
        "X-API-KEY": api_key,
        "__reseller": bayi_id,
        "Content-Type": "application/json",
        "X-Correlation-ID": str(uuid.uuid4())
    }

    try:
        async with httpx.AsyncClient(timeout=45) as client:
            response = await client.post(
                base + "/api/v1/domains/search",
                headers=headers,
                json={"domainName": domain}
            )
            response.raise_for_status()
            payload = response.json()
            info = payload.get("info", {})
            status = str(info.get("status", "UNKNOWN")).upper()

            result = {
                "domainName": domain,
                "status": status,
                "available": status == "AVAILABLE",
                "countryCode": country_code,
                "currency": customer_currency,
                "currencyExponent": currency_exponent(customer_currency)
            }

            if status != "AVAILABLE":
                return result

            rates = await get_usd_rates()
            tld = domain.rsplit(".", 1)[1]
            premium = bool(info.get("isPremium", False))

            if premium:
                periods = [1]
            else:
                periods = await get_tld_periods(base, headers, tld)

            if not periods:
                raise HTTPException(
                    502, "No valid registration terms are available."
                )

            options = []

            for period in periods:
                if premium:
                    raw_price = info.get("price")
                    raw_currency = str(info.get("currency", "")).upper()
                    if raw_price is None or not raw_currency:
                        raise HTTPException(502, "Premium price unavailable.")
                    converted = convert_currency_amount(
                        raw_price, raw_currency, customer_currency, rates
                    )
                else:
                    quote = await client.get(
                        base + "/api/v1/products/info",
                        headers=headers,
                        params={
                            "productName": tld,
                            "orderType": 1,
                            "period": period
                        }
                    )
                    quote.raise_for_status()
                    price_data = quote.json()

                    raw_price = price_data.get("sellingPrice")
                    raw_currency = str(
                        price_data.get("sellingCurrency", "")
                    ).upper()

                    if raw_price is None or not raw_currency:
                        raise HTTPException(502, "Term price unavailable.")

                    converted = convert_currency_amount(
                        raw_price, raw_currency, customer_currency, rates
                    )

                    for addon in price_data.get("subproducts", []) or []:
                        addon_price = addon.get("sellingPrice")
                        addon_currency = str(
                            addon.get("sellingCurrency", raw_currency)
                        ).upper()
                        if addon_price is not None:
                            converted += convert_currency_amount(
                                addon_price, addon_currency,
                                customer_currency, rates
                            )

                final_price = calculate_customer_price(
                    converted, customer_currency
                )
                options.append({
                    "period": period,
                    "sellingPrice": str(final_price),
                    "currency": customer_currency
                })

            result["isPremium"] = premium
            result["registrationOptions"] = options
            result["sellingPrice"] = options[0]["sellingPrice"]
            return result

    except HTTPException:
        raise
    except httpx.TimeoutException:
        raise HTTPException(504, "Domain provider timed out. Please try again.")
    except httpx.HTTPStatusError:
        raise HTTPException(
            502, "Provider could not return verified term prices."
        )
    except Exception:
        raise HTTPException(
            502, "Unable to retrieve verified registration prices."
        )


@app.get("/")
def homepage():
    return FileResponse("static/index.html")


app.mount("/static", StaticFiles(directory="static"), name="static")

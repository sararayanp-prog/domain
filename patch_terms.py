from pathlib import Path

p = Path("main.py")
s = p.read_text()

start = s.index('@app.post("/v1/domains/search")')
end = s.index('@app.get("/")', start)

new = r'''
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


'''

s = s[:start] + new + s[end:]
p.write_text(s)

p = Path("static/index.html")
html = p.read_text()

start = html.index('  if(data.available){')
end = html.index('  }else{', start)

new_ui = r'''  if(data.available){
   const options = data.registrationOptions || [];
   if(!options.length) throw new Error("Registration prices unavailable.");

   const label = document.createElement("label");
   label.textContent = "Registration period";
   label.style.display = "block";
   label.style.marginTop = "18px";
   label.style.fontWeight = "700";

   const selector = document.createElement("select");
   selector.style.display = "block";
   selector.style.width = "100%";
   selector.style.marginTop = "8px";

   const price = document.createElement("div");
   price.className = "price";

   const note = document.createElement("div");
   note.className = "note";

   const formatPrice = value => new Intl.NumberFormat(undefined,{
    style:"currency", currency:data.currency,
    minimumFractionDigits:0, maximumFractionDigits:0
   }).format(Number(value));

   options.forEach(item => {
    const option = document.createElement("option");
    option.value = String(item.period);
    option.textContent = item.period + (
     item.period === 1 ? " year — " : " years — "
    ) + formatPrice(item.sellingPrice);
    selector.append(option);
   });

   const updatePrice = () => {
    const selected = options.find(
     item => String(item.period) === selector.value
    );
    if(!selected) return;
    price.textContent = formatPrice(selected.sellingPrice);
    note.textContent = "Final price for " + selected.period +
     (selected.period === 1 ? " year." : " years.") +
     " Applicable taxes, if any, will be shown before checkout.";
   };

   selector.addEventListener("change", updatePrice);
   label.append(selector);
   card.append(label, price, note);
   updatePrice();

   if(data.isPremium){
    const premiumNote = document.createElement("div");
    premiumNote.className = "note";
    premiumNote.textContent = "Premium domain: one-year registration only.";
    card.append(premiumNote);
   }
'''

html = html[:start] + new_ui + html[end:]
p.write_text(html)

print("Multi-year pricing patch applied.")

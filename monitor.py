import os
import json
import requests
from pathlib import Path
from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse, parse_qs

STORE = "https://yardleyart-store.myshopify.com"
WEBHOOK = os.environ["DISCORD_WEBHOOK_URL"]
STATE = Path("inventory.json")

session = requests.Session()
session.headers.update({"User-Agent": "YardleyartMonitor/1.0"})


def fetch_json():
    items = {}
    page = 1

    while True:
        response = session.get(
            f"{STORE}/products.json",
            params={"limit": 250, "page": page},
            timeout=30
        )
        response.raise_for_status()
        products = response.json()["products"]

        for product in products:
            variants = product["variants"]
            if not variants:
                raise ValueError("Missing variants")

            if any(type(v.get("available")) is not bool
                   for v in variants):
                raise ValueError("Missing availability")

            available = [v for v in variants if v["available"]]
            variant = (available or variants)[0]
            images = product.get("images", [])

            items[product["handle"]] = {
                "title": product["title"],
                "price": f"${variant['price']} USD",
                "available": bool(available),
                "url": f"{STORE}/products/{product['handle']}",
                "image": images[0]["src"] if images else "",
                "present": True
            }

        if len(products) < 250:
            break
        page += 1

    if not items:
        raise ValueError("Empty catalog")

    return items


def fetch_catalog():
    items = {}
    page = 1

    while True:
        response = session.get(
            f"{STORE}/collections/all",
            params={"page": page},
            timeout=30
        )
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        grid = soup.select_one("#product-grid")

        if not grid:
            raise ValueError("Product grid not found")

        cards = grid.select(".card-wrapper")

        if not cards:
            raise ValueError("Empty product page")

        for card in cards:
            link = card.select_one(
                ".card__heading a[href*='/products/']"
            )
            price = card.select_one(".price")

            if not link or not price:
                raise ValueError("Unexpected card layout")

            url = urljoin(STORE, link["href"])
            handle = urlparse(url).path.split("/products/")[-1]

            badges = card.select(".badge")
            sold_out = (
                any("sold out" in b.get_text(strip=True).lower()
                    for b in badges)
                or "price--sold-out" in price.get("class", [])
            )

            selector = (
                ".price-item--sale"
                if "price--on-sale" in price.get("class", [])
                else ".price-item--regular"
            )

            amount = price.select_one(selector)
            image = card.select_one(".card__media img")

            items[handle] = {
                "title": link.get_text(strip=True),
                "price": amount.get_text(strip=True) if amount else "See store",
                "available": not sold_out,
                "url": f"{STORE}/products/{handle}",
                "image": urljoin(STORE, image.get("src", "")) if image else "",
                "present": True
            }

        next_page = any(
            str(page + 1) in parse_qs(
                urlparse(a["href"]).query
            ).get("page", [])
            for a in soup.select(".pagination a[href]")
        )

        if not next_page:
            break
        page += 1

    return items


def notify(payload):
    payload["allowed_mentions"] = {"parse": []}

    try:
        response = requests.post(
            WEBHOOK, json=payload, timeout=30
        )
    except requests.RequestException:
        raise RuntimeError("Discord connection failed") from None

    if not response.ok:
        raise RuntimeError(f"Discord returned {response.status_code}")


def alert(product, restock=False):
    heading = (
        "🟢 RESTOCK DETECTED"
        if restock else "🔔 NEW LISTING"
    )

    embed = {
        "title": product["title"],
        "url": product["url"],
        "description": (
            f"**Price:** {product['price']}\n"
            f"**Status:** "
            + ("Available" if product["available"] else "Sold out")
            + f"\n\n[View product]({product['url']})"
        ),
        "color": 5763719 if restock else 5793266
    }

    if product["image"].startswith("https://"):
        embed["image"] = {"url": product["image"]}

    notify({"content": heading, "embeds": [embed]})


def main():
    try:
        current = fetch_json()
        print("Using Shopify JSON feed")
    except Exception:
        print("JSON feed unavailable; checking catalog")
        current = fetch_catalog()

    print(f"Found {len(current)} products")

    if not STATE.exists():
        available = sum(p["available"] for p in current.values())

        notify({
            "content": (
                "✅ **Yardleyart Monitor is online!**\n"
                f"Tracking {len(current)} products.\n"
                f"Available: {available}\n"
                f"Sold out: {len(current) - available}\n\n"
                "New listings and restocks will be posted here."
            )
        })

        history = current
    else:
        previous = json.loads(STATE.read_text())

        for handle, product in current.items():
            old = previous.get(handle)

            if old is None:
                alert(product)
            elif product["available"] and (
                not old["available"] or not old.get("present", True)
            ):
                alert(product, restock=True)

        history = {
            handle: dict(product, present=False)
            for handle, product in previous.items()
        }
        history.update(current)

    STATE.write_text(
        json.dumps(history, indent=2, sort_keys=True) + "\n"
    )

    print("Inventory check complete")


if __name__ == "__main__":
    main()

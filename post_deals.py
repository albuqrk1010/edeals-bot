#!/usr/bin/env python3
"""eDEALS bot: finds eBay deals (Browse API) and posts them to a Telegram channel.

Secrets (GitHub Actions -> Settings -> Secrets and variables -> Actions):
  EBAY_CLIENT_ID, EBAY_CLIENT_SECRET, TELEGRAM_BOT_TOKEN
"""
import html
import json
import os
import random
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

# ---------------------------------------------------------------- settings
EBAY_CLIENT_ID = os.environ.get("EBAY_CLIENT_ID", "")
EBAY_CLIENT_SECRET = os.environ.get("EBAY_CLIENT_SECRET", "")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "-1005804998906")
CAMPAIGN_ID = os.environ.get("EPN_CAMPAIGN_ID", "5339287910")
MARKETPLACE = os.environ.get("EBAY_MARKETPLACE", "EBAY_US")

COUNT = int(os.environ.get("COUNT", "5"))                  # posts per run
DELAY_MIN = int(os.environ.get("DELAY_MIN_SEC", "600"))    # pause between posts
DELAY_MAX = int(os.environ.get("DELAY_MAX_SEC", "1200"))
MIN_PRICE = os.environ.get("MIN_PRICE", "10")
MAX_PRICE = os.environ.get("MAX_PRICE", "600")

HERE = Path(__file__).parent
POSTED_FILE = HERE / "posted.json"
KEYWORDS_FILE = HERE / "keywords.txt"

CTA_DEAL = ["Price drop spotted!", "Hot deal alert!", "Don't miss this deal!"]
CTA_PLAIN = ["Top pick for you!", "Check this one out!", "Worth a look!"]


# ---------------------------------------------------------------- helpers
def load_keywords():
    if not KEYWORDS_FILE.exists():
        return ["sneakers"]
    lines = KEYWORDS_FILE.read_text(encoding="utf-8").splitlines()
    words = [l.strip() for l in lines if l.strip() and not l.startswith("#")]
    return words or ["sneakers"]


def load_posted():
    try:
        data = json.loads(POSTED_FILE.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    cutoff = datetime.now(timezone.utc) - timedelta(days=45)
    keep = {}
    for item_id, ts in data.items():
        try:
            if datetime.fromisoformat(ts) > cutoff:
                keep[item_id] = ts
        except Exception:
            pass
    return keep


def save_posted(posted):
    POSTED_FILE.write_text(json.dumps(posted, indent=1), encoding="utf-8")


def get_ebay_token():
    r = requests.post(
        "https://api.ebay.com/identity/v1/oauth2/token",
        auth=(EBAY_CLIENT_ID, EBAY_CLIENT_SECRET),
        data={
            "grant_type": "client_credentials",
            "scope": "https://api.ebay.com/oauth/api_scope",
        },
        timeout=30,
    )
    if r.status_code != 200:
        print(f"eBay token error {r.status_code}: {r.text[:300]}")
        sys.exit(1)
    return r.json()["access_token"]


def search_ebay(token, query):
    headers = {
        "Authorization": f"Bearer {token}",
        "X-EBAY-C-MARKETPLACE-ID": MARKETPLACE,
        # makes eBay return itemAffiliateWebUrl with your campaign
        "X-EBAY-C-ENDUSERCTX": f"affiliateCampaignId={CAMPAIGN_ID},affiliateReferenceId=edeals",
    }
    params = {
        "q": query,
        "limit": "100",
        "filter": (
            f"price:[{MIN_PRICE}..{MAX_PRICE}],priceCurrency:USD,"
            "buyingOptions:{FIXED_PRICE},conditions:{NEW}"
        ),
    }
    r = requests.get(
        "https://api.ebay.com/buy/browse/v1/item_summary/search",
        headers=headers,
        params=params,
        timeout=30,
    )
    if r.status_code != 200:
        print(f"eBay search error {r.status_code}: {r.text[:300]}")
        sys.exit(1)
    return r.json().get("itemSummaries", [])


def affiliate_link(item):
    url = item.get("itemAffiliateWebUrl")
    if url:
        return url
    base = item.get("itemWebUrl", "")
    sep = "&" if "?" in base else "?"
    return (
        f"{base}{sep}mkcid=1&mkrid=711-53200-19255-0&siteid=0"
        f"&campid={CAMPAIGN_ID}&customid=edeals&toolid=10001&mkevt=1"
    )


def discount_pct(item):
    try:
        return float(item["marketingPrice"]["discountPercentage"])
    except Exception:
        return 0.0


def good_item(item, posted):
    if item.get("itemId") in posted:
        return False
    if not item.get("itemWebUrl") or not item.get("title"):
        return False
    if not (item.get("image") or {}).get("imageUrl"):
        return False
    if not item.get("price", {}).get("value"):
        return False
    fb = (item.get("seller") or {}).get("feedbackPercentage")
    try:
        if fb is not None and float(fb) < 97:
            return False
    except ValueError:
        pass
    return True


def pick_deals(items, posted, n):
    pool = [i for i in items if good_item(i, posted)]
    pool.sort(key=discount_pct, reverse=True)
    top = pool[: max(n * 4, 20)]
    random.shuffle(top)
    return top[:n]


def money(amount, currency="USD"):
    value = f"{float(amount):,.2f}"
    return f"${value}" if currency == "USD" else f"{currency} {value}"


def build_caption(item):
    title = html.escape(item["title"][:120])
    cur = item["price"].get("currency", "USD")
    price = money(item["price"]["value"], cur)
    pct = discount_pct(item)

    price_line = f"💲 <b>{price}</b>"
    if pct >= 5:
        try:
            was = money(item["marketingPrice"]["originalPrice"]["value"], cur)
            price_line += f"  <s>{was}</s>  (-{pct:.0f}%)"
        except Exception:
            pass

    try:
        ship = float(item["shippingOptions"][0]["shippingCost"]["value"])
        price_line += "  ·  Free shipping" if ship == 0 else f"  ·  +{money(ship, cur)} shipping"
    except Exception:
        pass

    cta = random.choice(CTA_DEAL if pct >= 5 else CTA_PLAIN)
    link = html.escape(affiliate_link(item), quote=True)
    return "\n".join(
        [
            f"🔥 <b>{cta}</b>",
            "",
            f"<b>{title}</b>",
            price_line,
            f'🔗 <a href="{link}">View on eBay</a>',
            "",
            "<i>Prices subject to change on the site.</i>",
        ]
    )


def telegram(method, **data):
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{method}"
    r = None
    for _ in range(3):
        try:
            r = requests.post(url, data=data, timeout=30)
        except requests.RequestException as exc:
            # never print the exception text: it contains the bot token in the URL
            print(f"Telegram network error ({type(exc).__name__})")
            return None
        if r.status_code == 429:
            wait = r.json().get("parameters", {}).get("retry_after", 5)
            time.sleep(wait + 1)
            continue
        break
    return r


def post_item(item):
    caption = build_caption(item)
    image = re.sub(r"s-l\d+", "s-l500", item["image"]["imageUrl"])
    r = telegram(
        "sendPhoto",
        chat_id=TELEGRAM_CHAT_ID,
        photo=image,
        caption=caption,
        parse_mode="HTML",
    )
    if r is not None and r.status_code == 200:
        return True
    if r is not None:
        print(f"sendPhoto failed {r.status_code}: {r.json().get('description')}")
    # fallback: text only
    r = telegram(
        "sendMessage",
        chat_id=TELEGRAM_CHAT_ID,
        text=caption,
        parse_mode="HTML",
    )
    if r is not None and r.status_code == 200:
        return True
    if r is not None:
        print(f"sendMessage failed {r.status_code}: {r.json().get('description')}")
    return False


# ---------------------------------------------------------------- main
def main():
    missing = [
        name
        for name, val in [
            ("EBAY_CLIENT_ID", EBAY_CLIENT_ID),
            ("EBAY_CLIENT_SECRET", EBAY_CLIENT_SECRET),
            ("TELEGRAM_BOT_TOKEN", TELEGRAM_BOT_TOKEN),
        ]
        if not val
    ]
    if missing:
        print("Missing secrets: " + ", ".join(missing))
        sys.exit(1)

    posted = load_posted()
    token = get_ebay_token()

    forced = os.environ.get("KEYWORD", "").strip()
    if forced:
        keywords = [forced]
    else:
        # Rodízio sequencial: cada hora avança uma posição na lista,
        # então as categorias alternam sem repetir em sequência.
        all_keywords = load_keywords()
        start = int(time.time() // 3600) % len(all_keywords)
        keywords = all_keywords[start:] + all_keywords[:start]

    deals = []
    used_keyword = ""
    for kw in keywords[:3]:
        items = search_ebay(token, kw)
        deals = pick_deals(items, posted, COUNT)
        used_keyword = kw
        print(f"Keyword '{kw}': {len(items)} results, {len(deals)} selected")
        if deals:
            break

    if not deals:
        print("No new deals found this run.")
        return

    for idx, item in enumerate(deals):
        ok = post_item(item)
        print(f"[{idx + 1}/{len(deals)}] {'posted' if ok else 'FAILED'}: {item['title'][:60]}")
        if ok:
            posted[item["itemId"]] = datetime.now(timezone.utc).isoformat()
            save_posted(posted)
        if idx < len(deals) - 1:
            wait = random.randint(DELAY_MIN, DELAY_MAX)
            print(f"Waiting {wait}s before next post...")
            time.sleep(wait)

    print(f"Done. Keyword used: {used_keyword}")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Convert one eBay product link sent by Paulo into an affiliate post.

Triggered by the edeals-trigger Cloudflare Worker (Telegram webhook):
Paulo sends an eBay link in the bot's private chat, the Worker dispatches
this workflow with ITEM_URL and REPLY_CHAT_ID, and this script fetches the
item via Browse API (affiliate campaign header), posts photo + caption to
the channel in the same template as post_deals.py, and confirms in private.

Secrets (GitHub Actions): EBAY_CLIENT_ID, EBAY_CLIENT_SECRET,
TELEGRAM_BOT_TOKEN. Optional env: TELEGRAM_CHAT_ID, EPN_CAMPAIGN_ID.
"""
import html
import os
import random
import re
import sys

import requests

EBAY_CLIENT_ID = os.environ.get("EBAY_CLIENT_ID", "")
EBAY_CLIENT_SECRET = os.environ.get("EBAY_CLIENT_SECRET", "")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "-1005804998906")
CAMPAIGN_ID = os.environ.get("EPN_CAMPAIGN_ID", "5339287910")
MARKETPLACE = os.environ.get("EBAY_MARKETPLACE", "EBAY_US")

ITEM_URL = os.environ.get("ITEM_URL", "").strip()
REPLY_CHAT_ID = os.environ.get("REPLY_CHAT_ID", "").strip()

CTA_DEAL = ["Price drop spotted!", "Hot deal alert!", "Don't miss this deal!"]
CTA_PLAIN = ["Top pick for you!", "Check this one out!", "Worth a look!"]


def extract_item_id(url):
    """Pull the numeric item id out of an eBay product URL.

    Links shared from the eBay app are often short links (ebay.io/m/...)
    or carry the id in a query param, so follow redirects first and then
    look for the id in the final URL.
    """
    candidates = [url]
    try:
        r = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=20,
            allow_redirects=True,
        )
        if r.url and r.url != url:
            candidates.append(r.url)
    except requests.RequestException:
        pass
    for cand in candidates:
        m = re.search(r"/itm/(?:[^/?#]+/)?(\d{9,})", cand)
        if m:
            return m.group(1)
        m = re.search(r"[?&](?:item|itemId|item_id)=(\d{9,})", cand)
        if m:
            return m.group(1)
    return None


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


def get_item(token, item_id):
    headers = {
        "Authorization": f"Bearer {token}",
        "X-EBAY-C-MARKETPLACE-ID": MARKETPLACE,
        "X-EBAY-C-ENDUSERCTX": (
            f"affiliateCampaignId={CAMPAIGN_ID},affiliateReferenceId=edeals"
        ),
    }
    r = requests.get(
        f"https://api.ebay.com/buy/browse/v1/item/v1%7C{item_id}%7C0",
        headers=headers,
        timeout=30,
    )
    if r.status_code != 200:
        print(f"eBay getItem error {r.status_code}: {r.text[:300]}")
        return None
    return r.json()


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


def money(amount, currency="USD"):
    value = f"{float(amount):,.2f}"
    return f"${value}" if currency == "USD" else f"{currency} {value}"


def build_caption(item):
    title = html.escape(item["title"][:120])
    cur = item["price"].get("currency", "USD")
    price = money(item["price"]["value"], cur)
    pct = 0.0
    was = None
    try:
        mp = item["marketingPrice"]
        pct = float(mp["discountPercentage"])
        was = money(mp["originalPrice"]["value"], cur)
    except Exception:
        pass
    price_line = f"💲 <b>{price}</b>"
    if pct >= 5 and was:
        price_line += f"  <s>{was}</s>  (-{pct:.0f}%)"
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
    try:
        return requests.post(url, data=data, timeout=30)
    except requests.RequestException as exc:
        print(f"Telegram network error ({type(exc).__name__})")
        return None


def reply(text):
    if REPLY_CHAT_ID:
        telegram("sendMessage", chat_id=REPLY_CHAT_ID, text=text)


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
    item_id = extract_item_id(ITEM_URL)
    if not item_id:
        print(f"Could not extract item id from URL: {ITEM_URL[:120]}")
        reply("⚠️ Não reconheci esse link como produto do eBay. Manda o link da página do produto (…/itm/…).")
        return
    token = get_ebay_token()
    item = get_item(token, item_id)
    if not item or not item.get("title") or not item.get("price", {}).get("value"):
        print("Item not found or incomplete")
        reply("⚠️ Não consegui buscar esse produto no eBay (pode ter encerrado). Confere o link e tenta de novo.")
        return
    caption = build_caption(item)
    image = (item.get("image") or {}).get("imageUrl", "")
    ok = False
    if image:
        image = re.sub(r"s-l\d+", "s-l500", image)
        r = telegram("sendPhoto", chat_id=TELEGRAM_CHAT_ID, photo=image, caption=caption, parse_mode="HTML")
        ok = r is not None and r.status_code == 200
        if not ok and r is not None:
            print(f"sendPhoto failed {r.status_code}: {r.json().get('description')}")
    if not ok:
        r = telegram("sendMessage", chat_id=TELEGRAM_CHAT_ID, text=caption, parse_mode="HTML")
        ok = r is not None and r.status_code == 200
        if not ok and r is not None:
            print(f"sendMessage failed {r.status_code}: {r.json().get('description')}")
    print(f"{'posted' if ok else 'FAILED'}: {item['title'][:60]}")
    reply("✅ Postado no canal com seu link de afiliado!" if ok else "⚠️ Falhou ao postar no canal. Tenta de novo em instantes.")


if __name__ == "__main__":
    main()

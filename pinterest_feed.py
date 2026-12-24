#!/usr/bin/env python3
"""Gera Pins (template aprovado) das melhores ofertas e alimenta site/feed.xml.

Roda no GitHub Actions (workflow pinterest-feed.yml). Escolhe as ofertas com
maior desconto entre as keywords, monta a imagem 1000x1500 (fundo branco,
produto grande, nome, preco, selo % OFF, avatar transparente e CTA
"BUY NOW ON EBAY STORE"), cria a pagina da oferta em site/ e adiciona o item
ao feed RSS que o Pinterest publica automaticamente.
"""
import base64
import html
import io
import json
import os
import re
import textwrap
import time
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).parent
SITE = ROOT / "site"
PINS = SITE / "pins"
SITE_URL = "https://edeals-promos.pages.dev"
MAX_PINS = int(os.environ.get("PIN_COUNT", "8"))
KEYWORDS_PER_RUN = 8

EBAY_CLIENT_ID = os.environ["EBAY_CLIENT_ID"]
EBAY_CLIENT_SECRET = os.environ["EBAY_CLIENT_SECRET"]


def campaign_id() -> str:
    env = os.environ.get("EPN_CAMPAIGN_ID", "").strip()
    if env:
        return env
    src = (ROOT / "post_deals.py").read_text(encoding="utf-8", errors="ignore")
    m = re.search(r"CAMPAIGN_ID\s*=\s*os\.environ\.get\([^,]+,\s*\"([0-9]+)\"", src)
    if not m:
        m = re.search(r"campaignid=([0-9]+)", src)
    return m.group(1) if m else ""


def ebay_token() -> str:
    auth = base64.b64encode(f"{EBAY_CLIENT_ID}:{EBAY_CLIENT_SECRET}".encode()).decode()
    r = requests.post(
        "https://api.ebay.com/identity/v1/oauth2/token",
        headers={"Authorization": f"Basic {auth}",
                 "Content-Type": "application/x-www-form-urlencoded"},
        data={"grant_type": "client_credentials",
              "scope": "https://api.ebay.com/oauth/api_scope"},
        timeout=30,
    )
    r.raise_for_status()
    return r.json()["access_token"]


def search(token: str, keyword: str, camp: str) -> list:
    headers = {
        "Authorization": f"Bearer {token}",
        "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
    }
    if camp:
        headers["X-EBAY-C-ENDUSERCTX"] = f"affiliateCampaignId={camp},affiliateReferenceId=pinterest"
    r = requests.get(
        "https://api.ebay.com/buy/browse/v1/item_summary/search",
        headers=headers,
        params={
            "q": keyword,
            "limit": "50",
            "filter": "buyingOptions:{FIXED_PRICE},conditions:{NEW},price:[10..600],priceCurrency:USD",
            "sort": "price",
        },
        timeout=30,
    )
    if r.status_code != 200:
        print(f"search {keyword}: HTTP {r.status_code}")
        return []
    return r.json().get("itemSummaries", [])


def discount(item: dict) -> float:
    price = float(item.get("price", {}).get("value", 0) or 0)
    orig = float((item.get("marketingPrice") or {}).get("originalPrice", {}).get("value", 0) or 0)
    if price and orig > price:
        return (orig - price) / orig * 100
    return 0.0


def font(size: int, bold: bool = True):
    names = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for n in names:
        if Path(n).exists():
            return ImageFont.truetype(n, size)
    return ImageFont.load_default()


def make_pin(item: dict, out: Path) -> bool:
    img_url = (item.get("image") or {}).get("imageUrl", "")
    if not img_url:
        return False
    # pede a maior versao da imagem do eBay
    img_url = re.sub(r"s-l\d+", "s-l1600", img_url)
    try:
        resp = requests.get(img_url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        prod = Image.open(io.BytesIO(resp.content)).convert("RGB")
    except Exception as e:
        print("image fail", e)
        return False
    # apara bordas brancas
    import numpy as np
    a = np.array(prod)
    mask = (a[:, :, 0] < 240) | (a[:, :, 1] < 240) | (a[:, :, 2] < 240)
    if mask.any():
        ys, xs = np.where(mask)
        prod = prod.crop((xs.min(), ys.min(), xs.max(), ys.max()))

    W, H = 1000, 1500
    c = Image.new("RGB", (W, H), (255, 255, 255))
    p = prod.copy()
    p.thumbnail((1000, 760), Image.LANCZOS)
    if p.width < 1000:
        p = p.resize((1000, int(1000 * p.height / p.width)), Image.LANCZOS)
        if p.height > 820:
            p = p.resize((int(820 * p.width / p.height), 820), Image.LANCZOS)
    c.paste(p, ((W - p.width) // 2, 40))
    d = ImageDraw.Draw(c)

    disc = discount(item)
    if disc >= 5:
        d.ellipse([30, 30, 240, 240], fill=(230, 0, 35))
        d.text((135, 102), f"-{disc:.0f}%", font=font(60), fill=(255, 255, 255), anchor="mm")
        d.text((135, 162), "OFF", font=font(42), fill=(255, 255,255), anchor="mm")

    y = 40 + p.height + 46
    title = item.get("title", "").strip()
    for line in textwrap.wrap(title, 27)[:2]:
        d.text((48, y), line, font=font(52), fill=(20, 20, 20))
        y += 66

    price = float(item.get("price", {}).get("value", 0) or 0)
    d.rounded_rectangle([48, y + 18, 528, y + 148], radius=65, fill=(255, 210, 0))
    d.text((288, y + 83), f"${price:,.2f}", font=font(80), fill=(10, 25, 80), anchor="mm")
    d.text((48, y + 182), "BUY NOW ON EBAY STORE", font=font(38), fill=(230, 0, 35))

    av = Image.open(ROOT / "avatar-transparente.png").convert("RGBA")
    av.thumbnail((500, 600))
    c.paste(av, (W - av.width + 10, H - av.height + 10), av)
    out.parent.mkdir(parents=True, exist_ok=True)
    c.save(out, "PNG")
    return True


def deal_page(item: dict, pin_name: str) -> str:
    title = html.escape(item.get("title", ""))
    price = float(item.get("price", {}).get("value", 0) or 0)
    disc = discount(item)
    link = item.get("itemAffiliateWebUrl") or item.get("itemWebUrl", "")
    badge = f" · {disc:.0f}% OFF" if disc >= 5 else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} — ${price:,.2f} | E-DEALS PROMOS</title>
<meta name="description" content="{title} for ${price:,.2f}{badge} on eBay. Join E-DEALS PROMOS on Telegram for hourly deals.">
<style>
  * {{ box-sizing: border-box; margin: 0; font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }}
  body {{ background: #0a1950; color: #fff; min-height: 100vh; display: flex; flex-direction: column; align-items: center; padding: 24px 16px 48px; }}
  img.pin {{ width: 100%; max-width: 420px; border-radius: 16px; }}
  h1 {{ font-size: 1.4rem; margin: 20px 0 8px; text-align: center; max-width: 560px; }}
  .price {{ font-size: 2rem; font-weight: 800; color: #ffd200; }}
  a.cta {{ margin-top: 20px; background: #229ed9; color: #fff; text-decoration: none; font-weight: 700; padding: 14px 28px; border-radius: 999px; }}
  a.ebay {{ margin-top: 12px; color: #c8d7ff; }}
  footer {{ margin-top: 32px; color: #8fa5dd; font-size: .85rem; text-align: center; }}
</style>
</head>
<body>
  <img class="pin" src="pins/{pin_name}" alt="{title}">
  <h1>{title}</h1>
  <div class="price">${price:,.2f}{badge}</div>
  <a class="cta" href="https://t.me/eDEALSpromos">Get hourly deals on Telegram</a>
  <a class="ebay" href="{html.escape(link)}">BUY NOW ON EBAY STORE</a>
  <footer>Prices subject to change on the site. As an eBay Partner, we may be compensated if you make a purchase.</footer>
</body>
</html>
"""


def main():
    camp = campaign_id()
    token = ebay_token()
    keywords = [k.strip() for k in (ROOT / "keywords.txt").read_text().splitlines() if k.strip()]
    start = int(time.time() // 86400) % len(keywords)
    todays = [keywords[(start + i) % len(keywords)] for i in range(KEYWORDS_PER_RUN)]

    posted_path = ROOT / "pinterest_posted.json"
    posted = json.loads(posted_path.read_text()) if posted_path.exists() else {}

    candidates = {}
    for kw in todays:
        for item in search(token, kw, camp):
            iid = re.sub(r"\D", "", item.get("itemId", "").split("|")[1] if "|" in item.get("itemId", "") else item.get("itemId", ""))
            if not iid or iid in posted or iid in candidates:
                continue
            if not item.get("title") or not (item.get("image") or {}).get("imageUrl"):
                continue
            seller = item.get("seller") or {}
            try:
                if float(seller.get("feedbackPercentage", 100)) < 97:
                    continue
            except (TypeError, ValueError):
                pass
            item["_iid"] = iid
            candidates[iid] = item
    ranked = sorted(candidates.values(), key=discount, reverse=True)
    chosen = [i for i in ranked if discount(i) >= 10][:MAX_PINS]
    if len(chosen) < MAX_PINS:
        chosen += [i for i in ranked if i not in chosen][: MAX_PINS - len(chosen)]
    print(f"keywords={todays} candidates={len(ranked)} chosen={len(chosen)}")

    feed_path = SITE / "feed.xml"
    feed = feed_path.read_text(encoding="utf-8")
    new_items = ""
    made = 0
    for item in chosen:
        iid = item["_iid"]
        pin_name = f"pin-{iid}.png"
        if not make_pin(item, PINS / pin_name):
            continue
        (SITE / f"deal-{iid}.html").write_text(deal_page(item, pin_name), encoding="utf-8")
        title = html.escape(item.get("title", ""))
        price = float(item.get("price", {}).get("value", 0) or 0)
        disc = discount(item)
        badge = f" {disc:.0f}% OFF" if disc >= 5 else ""
        new_items += f"""    <item>
      <title>{title} — ${price:,.2f}{badge}</title>
      <link>{SITE_URL}/deal-{iid}.html</link>
      <description>{title} for ${price:,.2f}{badge} on eBay. Join E-DEALS PROMOS on Telegram for hourly price drops and discount finds.</description>
      <guid isPermaLink="false">edeals-{iid}</guid>
      <media:content url="{SITE_URL}/pins/{pin_name}" medium="image"/>
      <enclosure url="{SITE_URL}/pins/{pin_name}" type="image/png"/>
    </item>
"""
        posted[iid] = int(time.time())
        made += 1

    if made:
        feed = feed.replace("    <!-- FEED_ITEMS -->", new_items + "    <!-- FEED_ITEMS -->", 1)
        # mantem no maximo 60 itens no feed
        items = re.findall(r"    <item>.*?</item>\n", feed, flags=re.S)
        if len(items) > 60:
            for old in items[60:]:
                feed = feed.replace(old, "", 1)
        feed_path.write_text(feed, encoding="utf-8")
        posted_path.write_text(json.dumps(posted), encoding="utf-8")
    print(f"pins made: {made}")


if __name__ == "__main__":
    main()

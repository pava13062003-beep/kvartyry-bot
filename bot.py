"""Шукає нові 1-кімнатні квартири в оренду на rieltor.ua по вибраних ЖК
і надсилає їх у Telegram. Запускається GitHub Actions за розкладом."""
import json
import os
import re
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup

# ---- НАЛАШТУВАННЯ ----------------------------------------------------------
MAX_USD = 650          # верхня межа ціни, $
MIN_USD = 450          # нижня межа (щоб відсіяти «ціни-приманки» і кімнати)
UAH_PER_USD = 45.6
USD_PER_EUR = 1.08

# ЖК на rieltor.ua: назва -> id (з адреси сторінки ...-n<ID>/)
COMPLEXES = {
    "Парус City": 17563,
    "Парус Park": 15577,
    "Safe Town": 19382,
    "HELGA": 19937,
    "Ренуар": 14703,
    "Місто Трав": 16590,
    "Фамілія": 14798,
    "Галицький Лев": 15881,
    "Greenville House": 16854,
    "Quoroom": 19305,
}

# Вулиці, по яких шукати ВСІ 1-кімнатні новобудови (не тільки ЖК вище).
# Пишемо корінь слова, маленькими літерами.
STREETS = [
    "кульпарківськ",    # Парус, Safe Town, Місто Трав, Фамілія
    "щирецьк",          # Well Home, Quoroom
    "княгині ольги",    # HELGA, Ренуар, Greenville House
    "перфецьк",         # біля Ашану
    "пулюя",            # Галицький Лев
    "трускавецьк",      # Continent
    "виговськ",         # Залізничний р-н
]
MIN_BUILD_YEAR = 2012   # «новобудова» = рік побудови від цього (або слово «новобудова»)
CITY_PAGES = 20         # скільки сторінок загального списку 1-кімнатних Львова гортати

# Не показувати, якщо в тексті є щось із цього
EXCLUDE_WORDS = ["сокільники", "подобов", "погодин", "кімната в квартирі",
                 "городницьк", "парус life", "парус west",   # Парус на Городницькій — не той
                 "липинськ", "замарстинівськ",                # Парус і Greenville Park в Шевченківському
                 "винник", "рудненськ",
                 "парус park", "парус парк"]                  # не підходить, хоч і на Кульпарківській                      # не ті райони, хоч в описі є «Парус»/«біля Виговського»
# -----------------------------------------------------------------------------

SEEN_FILE = Path(__file__).with_name("seen.json")
BASE = "https://rieltor.ua"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept-Language": "uk-UA,uk;q=0.9",
}
TG_TOKEN = os.environ.get("TG_TOKEN", "")
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "")


def complex_url(name: str, cid: int) -> str:
    return f"{BASE}/lvov/flats-rent/{requests.utils.quote(name).replace('%20', '+')}-n{cid}/"


def fetch(url: str) -> str | None:
    for attempt in range(3):
        r = requests.get(url, headers=HEADERS, timeout=30)
        if r.status_code == 200:
            return r.text
        if r.status_code == 429:          # сайт просить пригальмувати
            time.sleep(30 * (attempt + 1))
            continue
        print(f"  {url} -> HTTP {r.status_code}")
        return None
    return None


def price_usd(text: str) -> int | None:
    m = re.search(r"(\d{1,3}(?: \d{3})*)\s*(\$|грн|€)\s*/\s*міс", text)
    if not m:
        return None
    value = int(re.sub(r"\D", "", m.group(1)))
    cur = m.group(2)
    if cur == "грн":
        return round(value / UAH_PER_USD)
    if cur == "€":
        return round(value * USD_PER_EUR)
    return value


def parse(html: str, complex_name: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    items = []
    for card in soup.select(".catalog-card"):
        a = card.select_one('a[href*="/flats-rent/view/"]')
        if not a:
            continue
        href = a["href"]
        url = href if href.startswith("http") else BASE + href
        m_id = re.search(r"/view/(\d+)", url)
        if not m_id:
            continue
        text = re.sub(r"\s+", " ", card.get_text(" ")).strip()
        # ціна: спершу окремий елемент ціни (у тексті картки перед ціною стоїть лічильник фото)
        price_el = card.select_one('[class*="price"]')
        price_src = re.sub(r"\s+", " ", price_el.get_text(" ")) if price_el else text
        price_raw = re.search(r"\d{1,3}(?: \d{3})*\s*(?:\$|грн|€)\s*/\s*міс", price_src)
        area = re.search(r"(\d+(?:[.,]\d+)?)\s*/[^м]*м²", text)
        floor = re.search(r"поверх\s*(\d+)\s*з\s*(\d+)", text)
        street = card.select_one('a[href*="/flats-rent/"][href*="vul"], .catalog-card-address')
        items.append({
            "id": m_id.group(1),
            "url": url,
            "complex": complex_name,
            "text": text,
            "rooms1": "1 кімната" in text,
            "usd": price_usd(price_raw.group(0)) if price_raw else None,
            "price_raw": price_raw.group(0).strip() if price_raw else "?",
            "area": area.group(1) if area else "?",
            "floor": f"{floor.group(1)} з {floor.group(2)}" if floor else "?",
            "street": street.get_text(" ", strip=True) if street else "",
            "no_fee": "без комісії" in text.lower(),
        })
    return items


def is_new_building(text: str) -> bool:
    low = text.lower()
    if "новобудов" in low or " жк " in f" {low} ":
        return True
    m = re.search(r"(\d{4}) рік побудови", text)
    return bool(m and int(m.group(1)) >= MIN_BUILD_YEAR)


# Continent на Трускавецькій формально в Сокільниках — його не відсіюємо
SOKILNYKY_OK = ["continent", "континент", "трускавецьк"]


def excluded(low: str) -> bool:
    for w in EXCLUDE_WORDS:
        if w in low and not (w == "сокільники" and any(k in low for k in SOKILNYKY_OK)):
            return True
    return False


def on_my_street(text: str) -> bool:
    low = text.lower()
    return any(s in low for s in STREETS)


def good(it: dict) -> bool:
    if not it["rooms1"] or it["usd"] is None:
        return False
    if it["complex"] == "Львів" and not (on_my_street(it["text"]) and is_new_building(it["text"])):
        return False
    if not (MIN_USD <= it["usd"] <= MAX_USD):
        return False
    low = it["text"].lower()
    return not any(w in low for w in EXCLUDE_WORDS)


def send(msg: str) -> None:
    if not TG_TOKEN or not TG_CHAT_ID:
        print("[TG не налаштовано]\n" + msg)
        return
    requests.post(
        f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
        data={"chat_id": TG_CHAT_ID, "text": msg, "disable_web_page_preview": "false"},
        timeout=30,
    )
    time.sleep(1)


def fmt(it: dict) -> str:
    fee = "✅ без комісії" if it["no_fee"] else "комісія: уточнити"
    if it.get("owner"):
        fee += " · 👤 власник"
    snippet = it["text"]
    # короткий шматок опису після дати
    m = re.search(r"(сьогодні|вчора|\d+ (?:дн|тиж|міс)\S*\s*тому)\s*(.*)", snippet)
    desc = (m.group(2) if m else "")[:220]
    if not desc and it["complex"] == "ЛУН":
        desc = it["text"].split(it["street"], 1)[-1].strip()[:220] if it["street"] else it["text"][:220]
    title = it["complex"]
    if title == "TG":
        desc = it["text"].replace("\n", " ")[:300]
        return (f"📢 {it['site']} — {it['street']}\n≈${it['usd']}\n"
                + ("✅ без комісії" if it["no_fee"] else ("👤 власник" if it.get("owner") else "від агенції/невідомо"))
                + f"\n{desc}…\n{it['url']}")
    if title == "DIM.RIA":
        desc = it["text"].split(it["street"], 1)[-1].strip()[:220] if it["street"] else it["text"][:220]
        title = f"{it['street']} (DIM.RIA)"
    if title == "ЛУН":
        src = f"через ЛУН, {it['site']}" if it["site"] else "через ЛУН"
        title = f"{it['street']} ({src})" if it["street"] else src
    elif title == "Львів":
        addr = re.search(r"([А-ЯІЇЄҐ][а-яіїєґ'’\- ]+ (?:вул|просп|пл)\.,?\s*[\w\-/]*)", it["text"])
        title = (addr.group(1) if addr else "Львів") + (f" ({it['zk_name']})" if it.get("zk_name") else "")
    return (
        f"🏠 {title} — {it['price_raw']} (≈${it['usd']})\n"
        f"{it['area']} м², поверх {it['floor']}\n"
        f"{fee}\n"
        f"{desc}…\n"
        f"{it['url']}"
    )


# ---- ЛУН (lun.ua) ------------------------------------------------------------
LUN_PAGES = 30          # сторінок загального списку 1-кімнатних Львова на ЛУН (24 на сторінці)


def lun_cards(html: str) -> list[dict]:
    """Дістає картки оголошень з даних сторінки ЛУН (Next.js)."""
    parts = [json.loads('"' + m.group(1) + '"')
             for m in re.finditer(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', html)]
    s = "".join(parts)
    out, dec = {}, json.JSONDecoder()
    # картка оголошення: {"id":123,"urlRaw":...} (раніше після id йшов "groupId")
    for m in re.finditer(r'\{"id":\d+,"(?:groupId|urlRaw)"', s):
        try:
            o, _ = dec.raw_decode(s, m.start())
        except ValueError:
            continue
        if "urlRaw" in o and "roomCount" in o:
            out[o["id"]] = o
    return list(out.values())


def lun_item(o: dict) -> dict:
    cur = (o.get("currency") or "usd").lower()
    price = o.get("price") or 0
    usd = round(price / UAH_PER_USD) if cur == "uah" else round(price * USD_PER_EUR) if cur == "eur" else price
    sym = {"usd": "$", "uah": "грн", "eur": "€"}.get(cur, cur)
    url = o.get("urlRaw") or ""
    rid = re.search(r"rieltor\.ua/.*/view/(\d+)", url)
    ria = re.search(r"dom\.ria\.com/.*-(\d{7,9})\.html", url)
    text = " ".join(str(x) for x in (o.get("geo"), o.get("header"), o.get("text")) if x)
    return {
        "id": rid.group(1) if rid else f"ria{ria.group(1)}" if ria else f"lun{o.get('groupId') or o['id']}",
        "group": f"lun{o.get('groupId') or o['id']}",
        "url": url,
        "complex": "ЛУН",
        "text": text,
        "rooms1": o.get("roomCount") == 1,
        "usd": usd if price else None,
        "price_raw": f"{price:,} {sym}/міс".replace(",", " "),
        "area": o.get("areaTotal") or "?",
        "floor": f"{o.get('floor')} з {o.get('floorCount')}",
        "street": o.get("header") or o.get("geo") or "",
        "no_fee": "без комісії" in text.lower() or "без посередник" in text.lower(),
        "owner": bool(o.get("isOwner")),
        "year": o.get("builtYear"),
        "site": (o.get("site") or {}).get("displayName", ""),
    }


def lun_good(it: dict) -> bool:
    if not it["rooms1"] or it["usd"] is None or not (MIN_USD <= it["usd"] <= MAX_USD):
        return False
    low = it["text"].lower()
    if excluded(low) or not (on_my_street(it["text"]) or any(z in low for z in TG_ZK)):
        return False
    if it["year"]:
        return it["year"] >= MIN_BUILD_YEAR
    return "новобуд" in low or "жк" in low


def scan_lun(seen: set, found: list) -> int:
    ids = set()
    for page in range(1, LUN_PAGES + 1):
        url = "https://lun.ua/rent/lviv/flats-odnokimnatni" + (f"?page={page}" if page > 1 else "")
        html = fetch(url)
        time.sleep(5)
        if not html:
            break
        new = [lun_item(o) for o in lun_cards(html)]
        new = [it for it in new if it["group"] not in ids]
        if not new:
            break
        for it in new:
            ids.add(it["group"])
            if it["id"] in seen or it["group"] in seen:
                continue
            if lun_good(it):
                seen.update({it["id"], it["group"]})
                found.append(it)
    print(f"ЛУН: {len(ids)} оголошень")
    return len(ids)


# ---- DIM.RIA (dom.ria.com) --------------------------------------------------------
RIA_SEARCH = ("https://dom.ria.com/node/searchEngine/v2/?addMoreRealty=false&excludeSold=1&category=1"
              "&realty_type=2&operation=3&state_id=5&city_id=5&in_radius=0&with_newbuilds=0&price_cur=1"
              "&wo_dupl=1&sort=created_at&firstIteraction=false&limit=20&type=list&client=searchV2"
              "&characteristic%5B209%5D%5Bfrom%5D=1&characteristic%5B209%5D%5Bto%5D=1&page=")
RIA_PAGES = 10          # 20 оголошень на сторінці, нові спочатку


def ria_json(url: str):
    try:
        r = requests.get(url, headers={**HEADERS, "Accept": "application/json"}, timeout=30)
        return r.json() if r.status_code == 200 else None
    except Exception as e:
        print("DIM.RIA помилка:", e)
        return None


def ria_item(j: dict) -> dict:
    usd = int(str((j.get("priceArr") or {}).get("1", "0")).replace(" ", "") or 0)
    street = (j.get("street_name_uk") or "") + (f", {j['building_number_str']}" if j.get("building_number_str") else "")
    text = " ".join(str(x) for x in (street, j.get("district_name_uk"), j.get("description_uk")) if x)
    low = text.lower()
    cur = j.get("currency_type_uk") or j.get("currency_type") or ""
    return {
        "id": f"ria{j['realty_id']}",
        "url": "https://dom.ria.com/uk/" + (j.get("beautiful_url") or ""),
        "complex": "DIM.RIA",
        "text": text,
        "rooms1": j.get("rooms_count") == 1,
        "usd": usd or None,
        "price_raw": f"{j.get('price', 0):,} {cur}/міс".replace(",", " "),
        "area": j.get("total_square_meters") or "?",
        "floor": f"{j.get('floor')} з {j.get('floors_count')}",
        "street": street,
        "no_fee": "без комісії" in low or "без посередник" in low,
        "owner": not j.get("agency_id") and ("власник" in low),
        "year": None,
        "site": "",
    }


def ria_good(it: dict) -> bool:
    if re.search(r"\b[2-4][\s-]*(?:х\s*)?(?:кімн|к\b|к\.)", it["text"].lower()):
        return False                       # в описі 2-/3-кімнатна, хоч і позначена як 1-кімнатна
    if not it["rooms1"] or it["usd"] is None or not (MIN_USD <= it["usd"] <= MAX_USD):
        return False
    low = it["text"].lower()
    if excluded(low) or not (on_my_street(it["text"]) or any(z in low for z in TG_ZK)):
        return False
    return any(w in low for w in ("новобуд", "жк", "перша здача", "першої здачі", "першій здачі"))


def scan_ria(seen: set, found: list) -> int:
    total = 0
    for page in range(RIA_PAGES):
        d = ria_json(RIA_SEARCH + str(page))
        time.sleep(2)
        if not d or not d.get("items"):
            break
        total += len(d["items"])
        for rid in d["items"]:
            key = f"ria{rid}"
            if key in seen:
                continue
            j = ria_json(f"https://dom.ria.com/realty/data/{rid}?lang_id=4&key=")
            time.sleep(1)
            if not j:
                continue
            seen.add(key)
            it = ria_item(j)
            if ria_good(it):
                found.append(it)
        if len(d["items"]) < 20:
            break
    print(f"DIM.RIA: {total} оголошень")
    return total


# ---- ТЕЛЕГРАМ-КАНАЛИ ----------------------------------------------------------
TG_CHANNELS = ["orendakvartyr_ua", "direct_rent", "lviv_no_maklers", "orendakvarturlviv1"]
TG_MAX_PAGES = 5        # скільки сторінок назад гортати (≈20 постів на сторінку)
# Назви ЖК, які шукати в тексті постів (крім вулиць)
TG_ZK = ["парус smart", "парус сіті", "парус city", "safe town", "safetown", "сейф таун", "сейфтаун", "helga", "хельга", "гельга",
         "ренуар", "місто трав", "фамілія", "familia", "галицький лев",
         "quoroom", "квороом", "кворум", "well home", "wellhome", "вел хоум", "велл хоум", "вел хом",
         "vel bud", "velbud", "вел буд", "велбуд", "continent", "континент"]
TG_SKIP = ["шукаю", "шукає", "шукаємо", "зніму", "винайму", "подобово", "продаж", "продам"]


def tg_price_usd(text: str) -> int | None:
    t = text.lower().replace("\xa0", " ")
    m = re.search(r"(\d[\d ]{2,6})\s*(?:\$|дол|usd|у\.?\s?о\.?)", t)
    if m:
        v = int(re.sub(r"\D", "", m.group(1)))
        if 200 <= v <= 3000:
            return v
    m = re.search(r"(\d[\d ]{3,7})\s*(?:грн|гривен|uah|₴)", t)
    if m:
        v = int(re.sub(r"\D", "", m.group(1)))
        if 5000 <= v <= 100000:
            return round(v / UAH_PER_USD)
    m = re.search(r"(\d[\d ]{2,6})\s*(?:€|євро|eur)", t)
    if m:
        v = int(re.sub(r"\D", "", m.group(1)))
        if 200 <= v <= 3000:
            return round(v * USD_PER_EUR)
    return None


def tg_one_room(text: str) -> bool:
    t = text.lower()
    return bool(re.search(r"\b1[\s-]*(?:но)?[\s-]*кім|однокімнат|1к\b|1-к\b|смарт|studio|студі", t))


def scan_tg(seen: set, found: list) -> dict:
    res = {}
    for ch in TG_CHANNELS:
        before, total, on_page = None, 0, 0
        for _ in range(TG_MAX_PAGES):
            url = f"https://t.me/s/{ch}" + (f"?before={before}" if before else "")
            html = fetch(url)
            time.sleep(3)
            if not html:
                break
            soup = BeautifulSoup(html, "html.parser")
            posts = soup.select(".tgme_widget_message[data-post]")
            if not posts:
                break
            on_page += len(posts)
            ids = []
            all_seen = True
            for p in posts:
                post = p["data-post"]
                num = int(post.split("/")[-1])
                ids.append(num)
                key = "tg:" + post
                if key in seen:
                    continue
                all_seen = False
                seen.add(key)
                total += 1
                t_el = p.select_one(".tgme_widget_message_text")
                text = t_el.get_text("\n") if t_el else ""
                low = text.lower()
                if any(w in low for w in TG_SKIP) or excluded(low):
                    continue
                if not tg_one_room(text):
                    continue
                if not (on_my_street(text) or any(z in low for z in TG_ZK)):
                    continue
                usd = tg_price_usd(text)
                if usd is None or not (MIN_USD <= usd <= MAX_USD):
                    continue
                first = next((ln.strip() for ln in text.split("\n") if ln.strip()), "")[:120]
                found.append({
                    "id": key, "url": f"https://t.me/{post}", "complex": "TG", "text": text,
                    "usd": usd, "price_raw": f"≈${usd}", "area": "?", "floor": "?",
                    "street": first, "no_fee": "без комісії" in low,
                    "owner": "від власника" in low or "власник" in low and "від ан" not in low,
                    "site": f"@{ch}",
                })
            if all_seen or not ids:
                break
            before = min(ids)
        print(f"Телеграм @{ch}: {total} нових постів")
        res[f"Телеграм @{ch}"] = on_page
    return res


# ---- ПЕРЕВІРКА, ЧИ ДЖЕРЕЛА ПРАЦЮЮТЬ -------------------------------------------
STATUS_FILE = Path(__file__).with_name("status.json")
FAILS_BEFORE_ALERT = 2   # скільки запусків поспіль має бути 0, щоб написати (захист від разового збою)


def health(counts: dict) -> None:
    st = json.loads(STATUS_FILE.read_text() or "{}") if STATUS_FILE.exists() else {}
    for src, n in counts.items():
        rec = st.get(src, {"fails": 0, "alerted": False})
        if n > 0:
            if rec["alerted"]:
                send(f"✅ {src} знову працює ({n} оголошень).")
            rec = {"fails": 0, "alerted": False}
        else:
            rec["fails"] += 1
            if rec["fails"] >= FAILS_BEFORE_ALERT and not rec["alerted"]:
                why = "помилка" if n < 0 else "0 оголошень"
                send(f"⚠️ {src} не відповідає ({why}, {rec['fails']} перевірки поспіль). "
                     f"Квартири звідти зараз не приходять — скажи Claude, щоб подивився.")
                rec["alerted"] = True
        st[src] = rec
    STATUS_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=1))


def safe(fn, *args, default=-1):
    try:
        return fn(*args)
    except Exception as e:  # одне джерело зламалось — інші працюють далі
        print(f"ПОМИЛКА в {getattr(fn, '__name__', fn)}: {e!r}")
        return default


def main() -> None:
    seen = set(json.loads(SEEN_FILE.read_text())) if SEEN_FILE.exists() else set()
    first_run = not seen
    found = []
    counts = {}
    rieltor_total = 0
    for name, cid in COMPLEXES.items():
        items, ids = [], set()
        for page in range(1, 4):           # сайт сортує не за датою, тому до 3 сторінок
            url = complex_url(name, cid) + (f"?page={page}" if page > 1 else "")
            html = fetch(url)
            time.sleep(6)                  # пауза, щоб не отримати 429
            if not html:
                break
            new = [it for it in parse(html, name) if it["id"] not in ids]
            if not new:
                break
            ids.update(it["id"] for it in new)
            items += new
            if len(new) < 20:
                break
        print(f"{name}: {len(items)} оголошень")
        rieltor_total += len(items)
        for it in items:
            if it["id"] in seen:
                continue
            seen.add(it["id"])
            if good(it):
                found.append(it)

    # Загальний список усіх 1-кімнатних у Львові -> фільтр по вулицях
    city_ids = set()
    for page in range(1, CITY_PAGES + 1):
        url = f"{BASE}/lvov/flats-rent/1-room/" + (f"?page={page}" if page > 1 else "")
        html = fetch(url)
        time.sleep(6)
        if not html:
            break
        new = [it for it in parse(html, "Львів") if it["id"] not in city_ids]
        if not new:
            break
        city_ids.update(it["id"] for it in new)
        for it in new:
            if it["id"] in seen:
                continue
            if not it["rooms1"]:
                continue
            # запам'ятовуємо тільки ті, що на моїх вулицях (інші не важливі)
            if on_my_street(it["text"]):
                seen.add(it["id"])
                m = re.search(r"ЖК ([^\d,]{2,30}?) \d кімнат", it["text"])
                if m:
                    it["complex"] = "Львів"  # залишаємо мітку для фільтра
                    it["zk_name"] = "ЖК " + m.group(1).strip()
                if good(it):
                    found.append(it)
    print(f"Загальний список: {len(city_ids)} оголошень")
    counts["rieltor (ЖК)"] = rieltor_total
    counts["rieltor (вулиці)"] = len(city_ids)

    counts["ЛУН"] = safe(scan_lun, seen, found)
    counts["DIM.RIA"] = safe(scan_ria, seen, found)
    tg = safe(scan_tg, seen, found, default=None)
    if tg is None:
        counts.update({f"Телеграм @{ch}": -1 for ch in TG_CHANNELS})
    else:
        counts.update(tg)

    found.sort(key=lambda x: (not x["no_fee"], x["usd"]))
    if first_run and found:
        send(f"Бот запущено. Зараз підходить {len(found)} квартир(и):")
    for it in found:
        send(fmt(it))
    print(f"Нових підходящих: {len(found)}")
    SEEN_FILE.write_text(json.dumps(sorted(seen)))
    health(counts)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        st = json.loads(STATUS_FILE.read_text() or "{}") if STATUS_FILE.exists() else {}
        rec = st.get("бот", {"fails": 0, "alerted": False})
        rec["fails"] += 1
        if rec["fails"] >= FAILS_BEFORE_ALERT and not rec["alerted"]:
            send(f"⚠️ Бот квартир падає з помилкою: {e!r}. Скажи Claude, щоб подивився.")
            rec["alerted"] = True
        st["бот"] = rec
        STATUS_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=1))
        raise

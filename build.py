#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Генератор статических SEO-страниц Horizontriel.

SEO-стратегия:
  • главный брендовый сайт: https://horizontriel.com/
  • catalog.horizontriel.com/ — индексируемый хаб каталога со своим canonical
  • в sitemap входят хаб, страницы объектов и непустые тематические страницы
  • SEO-география: Ставропольский край / КМВ

Запуск локально на тестовых данных:
    python build.py --sample

Боевой запуск:
    python build.py
"""

import os
import sys
import json
import re
import shutil
import urllib.request
from urllib.error import HTTPError
from datetime import date
from urllib.parse import urlparse, quote

import config as C
from geography import DIRECTORY, build_directory, catalog_jump, in_home_region, listing_types, location
from listing_contract import COUNTRY_CODES, available_count, basement_floor, country_for, currency_for, file_urls, iso_date, newest_first, normalize_price
from config import (
    slugify,
    type_meta,
    city_prep,
    canonical_city,
    region_prep,
    plural_ru,
    fmt_price_plain,
)
from geography import LEGACY_AREA_PATHS
from listing_contract import country_label
from templates import (
    esc,
    esc_attr,
    page,
    card,
    breadcrumbs_html,
    footer,
    listing_date_html,
    listing_quantity_html,
    country_links,
)

SAMPLE = "--sample" in sys.argv or os.environ.get("SAMPLE") == "1"
LISTING_DUPLICATE_TARGETS = {
    "td1mjlan7e488mj": "lb7ew70ulkkeumn",  # Марины Расковой, 2 — карточка Ари
    "0cxd9z4axyj4vz6": "djte697t54e2jz1",  # Горького, 13
    "1mqa9pfzp13znpc": "gbr18l3phlr02lx",  # Жуковского, 35
}


# ─────────────────────────── загрузка данных ───────────────────────────

def _get_json(url):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "horizontriel-seo/2.0"}
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_listings():
    fields = (
        "id,title,type,additional_types,tag,country,region,city,address,description,residential_complex,"
        "completion_date,promotion,price,area,living_area,kitchen_area,year,floor,"
        "floors,rooms,land,land_purpose,plot_frontage,wall_material,communications,"
        "condition,deal,published,featured,sort_order,features,images,floorplans,videos,"
        "currency,published_at,created,updated,available_count,available_count_known,catalog_archived"
    )
    url = (
        f"{C.PB_URL}/api/collections/{C.PB_COLLECTION}/records"
        f"?filter=(published=true)&sort=-created,id"
        f"&perPage=500&fields={quote(fields)}"
    )
    return fetch_record_pages(url)


def fetch_record_pages(url):
    rows = {}
    page_number = 1
    while True:
        data = _get_json(f"{url}&page={page_number}")
        for record in data.get("items", data.get("records", [])):
            rows[record["id"]] = record
        if page_number >= int(data.get("totalPages", 1)):
            return list(rows.values())
        page_number += 1


def fetch_listing_redirects():
    url = f"{C.PB_URL}/api/collections/listing_redirects/records?fields=id,target&sort=id&perPage=200"
    try:
        records = fetch_record_pages(url)
    except HTTPError as error:
        # Older deployments have no redirect collection until the inventory release.
        if error.code == 404:
            return {}
        raise
    redirects = {}
    for record in records:
        old, target = record.get("id"), record.get("target")
        if old != target and all(isinstance(value, str) and re.fullmatch(r"[a-z0-9]{15}", value)
                                 for value in (old, target)):
            redirects[old] = target
    return redirects


def fetch_settings():
    try:
        d = _get_json(
            f"{C.PB_URL}/api/collections/{C.PB_SETTINGS}/records"
            "?perPage=1&sort=created"
        )
        items = d.get("items") or []
        rec = items[0] if items else {}
    except Exception:
        rec = {}

    return {
        # Основной номер агентства задаём централизованно в config.py.
        # Так старое значение в PocketBase site_settings не вернёт старый телефон на SEO-страницы.
        "tel": C.FALLBACK_SETTINGS["tel"],
        "wa": C.FALLBACK_SETTINGS["wa"],
        "tg": rec.get("tg") or C.FALLBACK_SETTINGS["tg"],
        "max": (
            rec.get("max_url")
            or rec.get("max")
            or C.FALLBACK_SETTINGS["max"]
        ),
        "email": rec.get("email") or C.FALLBACK_SETTINGS["email"],
    }


# ─────────────────────────── нормализация ───────────────────────────

def _files_to_urls(rec_id, raw):
    return file_urls(rec_id, raw)


def _norm_feature(s):
    if not s:
        return ""

    if s == "Вид на воду":
        return "Вид на море"

    if s == "Ипотека одобрена":
        return "Ипотека"

    return s


def normalize(r):
    country, region, city = location(r)
    feats_raw = r.get("features")
    feats = (
        feats_raw
        if isinstance(feats_raw, list)
        else ([feats_raw] if feats_raw else [])
    )

    return {
        "id": r.get("id"),
        "title": r.get("title"),
        "type": r.get("type"),
        "tag": r.get("tag"),
        "region": region,
        "country": country,
        "additional_types": r.get("additional_types") or [],
        "city": canonical_city(city),
        "address": r.get("address"),
        "desc": r.get("description"),
        "residential_complex": r.get("residential_complex"),
        "completion_date": r.get("completion_date"),
        "promotion": r.get("promotion"),
        "price": normalize_price(r.get("price")),
        "available_count": available_count(r),
        "currency": currency_for(r),
        "_currency_explicit": bool(str(r.get("currency") or "").strip()) or bool(r.get("_currency_explicit")),
        "area": r.get("area"),
        "living_area": r.get("living_area"),
        "kitchen_area": r.get("kitchen_area"),
        "year": r.get("year"),
        "floor": r.get("floor"),
        "floors": r.get("floors"),
        "rooms": r.get("rooms"),
        "land": r.get("land"),
        "land_purpose": r.get("land_purpose"),
        "plot_frontage": r.get("plot_frontage"),
        "wall_material": r.get("wall_material"),
        "communications": r.get("communications"),
        "condition": r.get("condition"),
        "deal": r.get("deal"),
        "featured": r.get("featured"),
        "order": r.get("sort_order"),
        "features": [_norm_feature(f) for f in feats if f],
        "images": _files_to_urls(r.get("id"), r.get("images")),
        "floorplans": _files_to_urls(
            r.get("id"),
            r.get("floorplans") or r.get("floorplan") or r.get("plans")
        ),
        "videos": file_urls(r.get("id"), r.get("videos"), videos=True),
        "published_at": iso_date(r.get("published_at")),
        "createdAt": r.get("created"),
        "updatedAt": r.get("updated"),
    }


# HT_STABLE_SEO_URLS_V1
# Persistence is OUTSIDE dist because the normal build deletes dist on every run.
# Only public, already-generated object paths become permanent URLs.
def htseo_url_history_file():
    return os.path.join(
        os.path.dirname(os.path.abspath(C.OUT_DIR)),
        ".horizontriel-seo-stable-urls.json"
    )


def htseo_valid_listing_path(path, record_id):
    # Prevent traversal and do not confuse canonical paths of different IDs.
    import re
    rid = str(record_id or "")
    if not rid or len(rid) < 6 or not isinstance(path, str):
        return False
    return bool(re.fullmatch(
        r"/obekt/[a-z0-9][a-z0-9-]*-" + re.escape(rid[-6:].lower()) + r"/",
        path,
    ))


def htseo_load_stable_urls(objs):
    import json
    history_file = htseo_url_history_file()
    found = {}
    if os.path.isfile(history_file):
        with open(history_file, encoding="utf-8") as f:
            saved = json.load(f)
        if not isinstance(saved, dict) or saved.get("version") != 1 or not isinstance(saved.get("paths"), dict):
            raise RuntimeError("Invalid SEO URL history; refusing to rebuild with changed URLs: " + history_file)
        for rid, url in saved["paths"].items():
            if not htseo_valid_listing_path(url, rid):
                raise RuntimeError("Invalid SEO URL history entry for ID: " + str(rid))
            found[rid] = url

    # On first run, prefer already published URLs from the public Sitemap.
    # This also works when a deploy process builds in a fresh directory.
    if not os.path.isfile(history_file) and not SAMPLE:
        try:
            import urllib.request
            import xml.etree.ElementTree as ET
            import urllib.parse
            req = urllib.request.Request(
                C.SITE_BASE + "/sitemap.xml",
                headers={"User-Agent": "HorizonTriel-stable-URL-bootstrap/1.0"},
            )
            with urllib.request.urlopen(req, timeout=12) as response:
                if response.status != 200:
                    raise RuntimeError("Public SEO sitemap did not return 200")
                raw_xml = response.read(2000001)
            if len(raw_xml) > 2000000:
                raise RuntimeError("Public SEO sitemap is unexpectedly large")
            root = ET.fromstring(raw_xml)
            live = {}
            for item in root.iter():
                if not item.tag.endswith("}loc") or not item.text:
                    continue
                parsed = urllib.parse.urlsplit(item.text.strip())
                if parsed.netloc != urllib.parse.urlsplit(C.SITE_BASE).netloc:
                    continue
                path = parsed.path
                if not path.startswith("/obekt/"):
                    continue
                suffix = path.rstrip("/").rsplit("-", 1)[-1]
                for o in objs:
                    rid = str(o.get("id") or "")
                    if rid[-6:].lower() == suffix and htseo_valid_listing_path(path, rid):
                        if rid in live and live[rid] != path:
                            raise RuntimeError("Conflicting public URLs for ID " + rid)
                        live[rid] = path
            found.update(live)
            print("• HT SEO URL bootstrap: public Sitemap matched", len(live), "listing IDs")
        except Exception as exc:
            print("• HT SEO URL bootstrap: public Sitemap unavailable:", type(exc).__name__, str(exc)[:150])

    # Bootstrap remaining IDs from locally generated output, if present.
    # This MUST run before build removes dist.
    old_dir = os.path.join(C.OUT_DIR, "obekt")
    if os.path.isdir(old_dir):
        id_suffixes = {}
        for o in objs:
            rid = str(o.get("id") or "")
            if len(rid) >= 6:
                id_suffixes.setdefault(rid[-6:].lower(), []).append(rid)
        candidates = {}
        for entry in os.scandir(old_dir):
            if not entry.is_dir(follow_symlinks=False):
                continue
            if not os.path.isfile(os.path.join(entry.path, "index.html")):
                continue
            name = entry.name
            suffix = name.rsplit("-", 1)[-1]
            for rid in id_suffixes.get(suffix, []):
                path = "/obekt/" + name + "/"
                if htseo_valid_listing_path(path, rid):
                    candidates.setdefault(rid, []).append(path)
        for o in objs:
            rid = str(o.get("id") or "")
            if rid in found:
                continue
            paths = candidates.get(rid, [])
            if len(paths) == 1:
                found[rid] = paths[0]
            elif len(paths) > 1:
                # Multiple archived paths: only choose unambiguously.
                current = obj_url(o)
                if current in paths:
                    found[rid] = current
                else:
                    raise RuntimeError("Multiple old SEO URLs for ID " + rid + "; manual audit required")
    # Existing published sites must not silently replace EVERY URL because
    # neither the public Sitemap nor the previous output was available.
    if objs and not SAMPLE and not found and not os.path.isfile(history_file):
        raise RuntimeError(
            "No existing SEO object URLs could be bootstrapped. "
            "Aborting rather than changing all canonical URLs."
        )
    return found


def htseo_assign_stable_urls(objs, history):
    used = {}
    for o in objs:
        rid = str(o.get("id") or "")
        if not rid:
            raise RuntimeError("Listing without ID; SEO URL assignment aborted")
        path = history.get(rid) or obj_url(o)
        if not htseo_valid_listing_path(path, rid):
            raise RuntimeError("Invalid SEO object path for ID " + rid + ": " + str(path))
        if path in used and used[path] != rid:
            raise RuntimeError("SEO URL collision " + path + " between " + used[path] + " and " + rid)
        used[path] = rid
        history[rid] = path
        o["url"] = path
    return history


def htseo_save_stable_urls(history):
    import json
    import tempfile
    target = htseo_url_history_file()
    parent = os.path.dirname(target)
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".htseo-url-history-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "paths": history}, f, ensure_ascii=False, sort_keys=True, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def obj_url(o):
    base = slugify(
        o.get("title") or o.get("type") or "obekt"
    ) or "obekt"
    sid = (o.get("id") or "")[-6:]
    return f"/obekt/{base}-{sid}/"


# ─────────────────────────── помощники ───────────────────────────

def price_stats(objs):
    priced = [o for o in objs if o.get("price")]
    currencies = {o.get("currency") for o in priced}
    currency = next(iter(currencies)) if len(currencies) == 1 else None
    # A minimum across RUB/EUR/etc. would be a fictitious comparison. Unknown
    # currencies also suppress aggregate price claims, even among local objects.
    prices = [o["price"] for o in priced] if currency else []

    areas = []
    for o in objs:
        value = o.get("area")
        if value in (None, ""):
            continue
        try:
            areas.append(float(value))
        except Exception:
            pass

    return {
        "n": len(objs),
        "min": min(prices) if prices else 0,
        "max": max(prices) if prices else 0,
        "currency": currency,
        "avg_area": round(sum(areas) / len(areas)) if areas else 0,
    }


def facts_row(st, _genpl=""):
    cells = []

    word = plural_ru(
        st["n"],
        "объект",
        "объекта",
        "объектов"
    )

    cells.append(
        '<div class="fact">'
        f'<div class="n">{st["n"]}</div>'
        f'<div class="l">{word} в подборке</div>'
        '</div>'
    )

    if st["min"]:
        cells.append(
            '<div class="fact">'
            f'<div class="n">{esc(fmt_price_plain(st["min"], st["currency"]))}</div>'
            '<div class="l">Цена от</div>'
            '</div>'
        )

    if st["avg_area"]:
        cells.append(
            '<div class="fact">'
            f'<div class="n">{st["avg_area"]} м²</div>'
            '<div class="l">Средняя площадь</div>'
            '</div>'
        )

    return '<div class="facts">' + "".join(cells) + "</div>"


def faq_html(qas):
    if not qas:
        return ""

    items = "".join(
        f'<details><summary>{esc(q)}</summary>'
        f'<div class="a">{esc(a)}</div></details>'
        for q, a in qas
    )

    return (
        '<div class="wrap section">'
        '<div class="eyebrow">Частые вопросы</div>'
        f'<div class="faq">{items}</div>'
        '</div>'
    )


def related_pills(links):
    if not links:
        return ""

    pills = "".join(
        f'<a class="pill" href="{esc_attr(u)}">{esc(l)}</a>'
        for l, u in links
    )

    return (
        '<div class="wrap">'
        f'<div class="pills">{pills}</div>'
        '</div>'
    )


def strip_tags(s):
    import re
    return re.sub(r"<[^>]+>", "", str(s)).strip()


# ─────────────────────────── страница объекта ───────────────────────────

def object_metadata(o):
    title_bits = [
        o.get("title") or "Объект недвижимости"
    ]

    place = [country_label(o.get("country")), country_label(o.get("region")), o.get("city")]
    loc = ", ".join(dict.fromkeys(x for x in reversed(place) if x))

    if loc:
        title_bits.append(loc)

    if o.get("area"):
        title_bits.append(f'{o["area"]} м²')

    if o.get("price"):
        title_bits.append(
            fmt_price_plain(o["price"], o.get("currency"))
        )

    seo_title = (
        " — ".join(title_bits)
        + f" | {C.BRAND}"
    )

    d_bits = [
        f'{o.get("deal") or "Продажа"}: '
        f'{o.get("title") or "объект недвижимости"}'
    ]

    dl = ", ".join(dict.fromkeys(x for x in [*place, o.get("address")] if x))

    if dl:
        d_bits.append(dl)

    if o.get("area"):
        d_bits.append(f'{o["area"]} м²')

    if o.get("rooms"):
        d_bits.append(f'{o["rooms"]} комн.')

    if o.get("price"):
        d_bits.append(
            fmt_price_plain(o["price"], o.get("currency"))
        )

    seo_desc = ". ".join(d_bits)[:240]

    return seo_title, seo_desc


def distinct_object_metadata(objects):
    metadata = {obj["id"]: list(object_metadata(obj)) for obj in objects}
    for column in (0, 1):
        groups = {}
        for obj in objects:
            value = metadata[obj["id"]][column]
            groups.setdefault(value, []).append(obj)
        for value, group in groups.items():
            if len(group) < 2:
                continue
            for obj in group:
                address = (obj.get("address") or "").strip()
                unique_address = address and sum(
                    (item.get("address") or "").strip() == address for item in group
                ) == 1
                if column == 0 and unique_address and address not in value:
                    label = address
                else:
                    label = f'объект {obj["id"]}'
                if column == 0:
                    metadata[obj["id"]][0] = value.removesuffix(f" | {C.BRAND}") + f" — {label} | {C.BRAND}"
                else:
                    metadata[obj["id"]][1] = value[:238 - len(label)].rstrip(". ") + f". {label}."
    return metadata


def render_object(o, settings, similar, metadata=None):
    url_abs = C.SITE_BASE + o["url"]
    tmeta = type_meta(o.get("type"))

    place = " · ".join(
        dict.fromkeys([
            x
            for x in (
                country_label(o.get("country")),
                country_label(o.get("region")),
                o.get("city")
            )
            if x
        ])
    )

    seo_title, seo_desc = metadata or object_metadata(o)

    # Галерея
    imgs = o.get("images") or []
    plans = o.get("floorplans") or []
    videos = o.get("videos") or []

    gal = '<div class="gallery">'

    if imgs:
        gal += (
            f'<div class="gal-main">'
            f'<img src="{esc_attr(imgs[0])}" '
            f'alt="{esc_attr(o.get("title"))}">'
            '</div>'
        )

        if len(imgs) > 1:
            gal += (
                '<div class="gal-thumbs">'
                + "".join(
                    f'<img src="{esc_attr(u)}" '
                    f'alt="{esc_attr(o.get("title"))} — фото {i + 2}" '
                    'loading="lazy">'
                    for i, u in enumerate(imgs[1:9])
                )
                + "</div>"
            )

    if plans:
        gal += '<div class="plans-lbl">Планировка</div>'
        gal += (
            '<div class="gal-thumbs">'
            + "".join(
                f'<img src="{esc_attr(u)}" '
                f'alt="{esc_attr(o.get("title"))} — планировка {i + 1}" '
                'loading="lazy">'
                for i, u in enumerate(plans[:6])
            )
            + "</div>"
        )

    if videos:
        gal += '<section class="object-videos" aria-label="Видео объекта"><h2>Видео объекта</h2>'
        for i, url in enumerate(videos):
            mime = "video/webm" if urlparse(url).path.lower().endswith(".webm") else "video/mp4"
            poster = f' poster="{esc_attr(imgs[0])}"' if imgs else ""
            gal += (f'<video controls playsinline preload="metadata"{poster} aria-label="Видео объекта {i + 1}">'
                    f'<source src="{esc_attr(url)}" type="{mime}">'
                    f'<a href="{esc_attr(url)}">Открыть видео {i + 1}</a></video>')
        gal += '</section>'

    if not imgs and not plans and not videos:
        gal += (
            '<div class="gal-main card-noimg">'
            '<span>Фото готовится</span>'
            '</div>'
        )

    gal += "</div>"

    # Параметры
    params_list = []

    def add(label, value):
        if value not in (None, "", 0):
            params_list.append((label, value))

    add("Страна", country_label(o.get("country")))
    if country_label(o.get("region")) != country_label(o.get("country")):
        add("Регион", country_label(o.get("region")))
    add("Город", o.get("city"))
    add("ЖК", o.get("residential_complex"))
    completion = str(o.get("completion_date") or "").strip()
    add("Срок сдачи", completion if completion.casefold() != "т" else None)
    add(
        "Общая площадь",
        f'{o["area"]} м²'
        if o.get("area")
        else None
    )
    add(
        "Жилая площадь",
        f'{o["living_area"]} м²'
        if o.get("living_area")
        else None
    )
    kitchen, overall = normalize_price(o.get("kitchen_area")), normalize_price(o.get("area"))
    add(
        "Площадь кухни",
        f'{kitchen} м²'
        if kitchen and (not overall or kitchen <= overall)
        else None
    )
    add("Комнат", o.get("rooms"))

    if basement_floor(o):
        add("Этаж", "Цокольный")
    elif o.get("floor") and o.get("floors"):
        add(
            "Этаж",
            f'{o["floor"]} из {o["floors"]}'
        )
    elif o.get("floor"):
        add("Этаж", o.get("floor"))
    elif o.get("floors"):
        add("Этажность", o.get("floors"))

    add("Год", o.get("year"))
    add(
        "Участок",
        f'{o["land"]} сот.'
        if o.get("land")
        else None
    )
    add(
        "Назначение земли",
        o.get("land_purpose")
    )
    add(
        "Фасад участка",
        f'{o["plot_frontage"]} м'
        if o.get("plot_frontage")
        else None
    )
    add(
        "Материал стен",
        o.get("wall_material")
    )
    add(
        "Коммуникации",
        o.get("communications")
    )
    add(
        "Состояние",
        o.get("condition")
    )
    add("Тип", o.get("type"))
    add("Адрес", o.get("address"))

    params = (
        '<div class="params">'
        + "".join(
            '<div class="p">'
            f'<div class="plbl">{esc(label)}</div>'
            f'<div class="pval">{esc(value)}</div>'
            '</div>'
            for label, value in params_list
        )
        + "</div>"
    )

    promo = ""
    if o.get("promotion"):
        promo = (
            '<div class="promo">'
            '<b>Акция / спецпредложение</b>'
            f'{esc(o["promotion"])}'
            '</div>'
        )

    desc = (
        f'<div class="desc">{esc(o["desc"])}</div>'
        if o.get("desc")
        else ""
    )

    feats = ""
    if o.get("features"):
        chips = "".join(
            f'<span class="feat">{esc(f)}</span>'
            for f in o["features"]
        )

        feats = (
            '<div class="feats-lbl">Особенности</div>'
            f'<div class="feats">{chips}</div>'
        )

    # CTA
    wa_msg = quote(
        f'Здравствуйте! Интересует: '
        f'{o.get("title") or ""}'
        + (
            f' ({place})'
            if place
            else ""
        )
        + f' — {fmt_price_plain(o.get("price"), o.get("currency"))}\n'
        + url_abs
    )

    tel_href = "".join(
        c
        for c in settings["tel"]
        if c.isdigit() or c == "+"
    )

    cta = (
        '<div class="cta">'
        f'<a class="btn btn-wa" '
        f'href="https://wa.me/{esc_attr(settings["wa"])}?text={wa_msg}" '
        'target="_blank" rel="noopener">WhatsApp</a>'
        f'<a class="btn btn-tg" '
        f'href="{esc_attr(settings["tg"])}" '
        'target="_blank" rel="noopener">Telegram</a>'
        + (
            f'<a class="btn btn-max" '
            f'href="{esc_attr(settings["max"])}" '
            'target="_blank" rel="noopener">MAX</a>'
            if settings.get("max")
            else ""
        )
        + f'<a class="btn btn-call" '
        f'href="tel:{esc_attr(tel_href)}">Позвонить</a>'
        '</div>'
    )

    price_row = (
        '<div class="price-row">'
        f'<div class="price-big">'
        f'{esc(fmt_price_plain(o.get("price"), o.get("currency")))}'
        '</div>'
        + (
            f'<span class="deal">'
            f'{esc(o.get("deal"))}'
            '</span>'
            if o.get("deal")
            else ""
        )
        + "</div>"
    )

    crumbs = [
        (
            "Каталог",
            C.SITE_BASE + "/"
        )
    ]

    if not in_home_region(o):
        crumbs.append(("География каталога", C.SITE_BASE + DIRECTORY))
    elif o.get("city"):
        crumbs.append(
            (
                o["city"],
                C.SITE_BASE
                + f'/gorod/{slugify(o["city"])}/'
            )
        )

    if in_home_region(o) and o.get("type"):
        crumbs.append(
            (
                tmeta["plural"],
                C.SITE_BASE
                + f'/{tmeta["slug"]}/'
            )
        )

    crumbs.append(
        (
            o.get("title") or "Объект",
            None
        )
    )

    country, region, city = location(o)
    similar_html = ""
    if similar:
        similar_html = (
            '<div class="wrap section">'
            '<h2>Похожие объекты</h2>'
            '<div class="grid">'
            + "".join(
                card(s)
                for s in newest_first(similar)[:4]
            )
            + "</div></div>"
        )

    body = (
        breadcrumbs_html(crumbs)
        + '<div class="wrap section">'
        '<div class="obj">'
        + gal
        + '<div class="obj-side">'
        + (
            f'<div class="place">{esc(place)}</div>'
            if place
            else ""
        )
        + f'<h1>{esc(o.get("title") or "Объект недвижимости")}</h1>'
        + listing_date_html(o)
        + price_row
        + listing_quantity_html(o)
        + catalog_jump(tmeta["slug"] if o.get("type") else "",
                       country=country, region=region, city=city or None)
        + params
        + promo
        + desc
        + feats
        + cta
        + '</div></div></div>'
        + similar_html
        + footer(
            settings,
            _hub_seo_links_cache
        )
    )

    ld_listing = {
        "@context": "https://schema.org",
        "@type": "RealEstateListing",
        "name": (
            o.get("title")
            or "Объект недвижимости"
        ),
        "description": (
            o.get("desc")
            or object_metadata(o)[1]
        ),
        "url": url_abs,
        "image": (
            o.get("images")
            or []
        )[:12],
        "address": {
            "@type": "PostalAddress",
            **({"addressCountry": COUNTRY_CODES.get(o["country"], o["country"])} if o.get("country") else
               {"addressCountry": "RU"} if in_home_region(o) else {}),
            "addressRegion": (
                country_label(o.get("region"))
                or ""
            ),
            "addressLocality": (
                o.get("city")
                or ""
            ),
            "streetAddress": (
                o.get("address")
                or ""
            ),
        },
    }
    if o.get("published_at"):
        ld_listing["datePosted"] = o["published_at"]
    elif iso_date(o.get("createdAt")):
        ld_listing["dateCreated"] = iso_date(o["createdAt"])
    if o.get("price") and o.get("currency"):
        ld_listing["offers"] = {
            "@type": "Offer", "priceCurrency": o["currency"], "price": o["price"],
            "url": url_abs,
        }
        count = o.get("available_count")
        if count is not None:
            ld_listing["offers"]["availability"] = (
                "https://schema.org/InStock" if count else "https://schema.org/OutOfStock"
            )

    ld_bc = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": i + 1,
                "name": name,
                "item": (
                    url
                    or url_abs
                ),
            }
            for i, (name, url)
            in enumerate(crumbs)
        ],
    }

    og_img = (
        o.get("images")
        or [None]
    )[0]

    return page(
        title=seo_title,
        description=seo_desc,
        canonical=url_abs,
        body=body,
        jsonld=[
            ld_listing,
            ld_bc
        ],
        og_image=og_img,
        robots="noindex, follow" if o.get("available_count") == 0 else "index, follow, max-image-preview:large",
    )


# ─────────────────────────── кластерные страницы ───────────────────────────

_hub_seo_links_cache = []



def main_catalog_jump(kind, key, objs):
    if kind == "type":
        return catalog_jump(type_meta(key)["slug"])
    country, region, _ = location(objs[0]) if objs else ("Россия", C.SEO_REGION, "")
    if kind == "region":
        return catalog_jump(country=country, region=key)
    if kind in {"city", "city_type"}:
        city, ttype = (key, "") if kind == "city" else key
        city = location({"country": country, "region": region, "city": city})[2]
        return catalog_jump(type_meta(ttype)["slug"] if ttype else "",
                            country=country, region=region, city=city)
    return catalog_jump()


def contact_cta(settings):
    tel_href = "".join(
        c
        for c in settings["tel"]
        if c.isdigit() or c == "+"
    )

    return (
        '<div class="cta">'
        f'<a class="btn btn-wa" '
        f'href="https://wa.me/{esc_attr(settings["wa"])}" '
        'target="_blank" rel="noopener">WhatsApp</a>'
        f'<a class="btn btn-tg" '
        f'href="{esc_attr(settings["tg"])}" '
        'target="_blank" rel="noopener">Telegram</a>'
        + (
            f'<a class="btn btn-max" '
            f'href="{esc_attr(settings["max"])}" '
            'target="_blank" rel="noopener">MAX</a>'
            if settings.get("max")
            else ""
        )
        + f'<a class="btn btn-call" '
        f'href="tel:{esc_attr(tel_href)}">Позвонить</a>'
        '</div>'
    )


def render_cluster(
    *,
    kind,
    key,
    objs,
    settings,
    h1,
    seo_title,
    seo_desc,
    intro_paras,
    crumbs,
    related,
    faq,
    path,
    robots="index, follow, max-image-preview:large",
):
    url_abs = C.SITE_BASE + path
    objs = newest_first(objs)

    if not objs:
        body = (
            breadcrumbs_html(crumbs)
            + '<div class="wrap section">'
            f'<div class="eyebrow">'
            f'Каталог · {esc(kind_label(kind))}'
            '</div>'
            f'<h1>{h1}</h1>'
            + main_catalog_jump(kind, key, objs)
            + '<div class="prose">'
            '<p>В этой категории пока нет опубликованных объектов. '
            'Оставьте заявку — подберём подходящий вариант '
            'в Ставропольском крае под ваш бюджет и цель.</p>'
            '</div>'
            + contact_cta(settings)
            + related_pills(related)
            + footer(
                settings,
                _hub_seo_links_cache
            )
        )

        ld = [
            {
                "@context": "https://schema.org",
                "@type": "CollectionPage",
                "name": strip_tags(h1),
                "url": url_abs,
                "inLanguage": "ru-RU",
            },
            {
                "@context": "https://schema.org",
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {
                        "@type": "ListItem",
                        "position": i + 1,
                        "name": n,
                        "item": (
                            u
                            or url_abs
                        ),
                    }
                    for i, (n, u)
                    in enumerate(crumbs)
                ],
            },
        ]

        return page(
            title=seo_title,
            description=seo_desc,
            canonical=url_abs,
            body=body,
            jsonld=ld,
            robots=robots,
        )

    st = price_stats(objs)

    grid = (
        '<div class="grid">'
        + "".join(
            card(o)
            for o in objs
        )
        + "</div>"
    )

    prose = ""
    if intro_paras:
        prose = (
            '<div class="prose">'
            + "".join(
                f"<p>{esc(p)}</p>"
                for p in intro_paras
            )
            + "</div>"
        )

    body = (
        breadcrumbs_html(crumbs)
        + '<div class="wrap section">'
        f'<div class="eyebrow">'
        f'Каталог · {esc(kind_label(kind))}'
        '</div>'
        f'<h1>{h1}</h1>'
        + main_catalog_jump(kind, key, objs)
        + facts_row(st)
        + prose
        + grid
        + "</div>"
        + related_pills(related)
        + faq_html(faq)
        + footer(
            settings,
            _hub_seo_links_cache
        )
    )

    ld_items = {
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": strip_tags(h1),
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": i + 1,
                "url": (
                    C.SITE_BASE
                    + o["url"]
                ),
                "name": (
                    o.get("title")
                    or "Объект недвижимости"
                ),
            }
            for i, o
            in enumerate(objs[:50])
        ],
    }

    ld_page = {
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "name": strip_tags(h1),
        "url": url_abs,
        "inLanguage": "ru-RU",
    }

    ld_bc = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": i + 1,
                "name": n,
                "item": (
                    u
                    or url_abs
                ),
            }
            for i, (n, u)
            in enumerate(crumbs)
        ],
    }

    ld = [
        ld_page,
        ld_items,
        ld_bc
    ]

    if faq:
        ld.append(
            {
                "@context": "https://schema.org",
                "@type": "FAQPage",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": strip_tags(q),
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": strip_tags(a),
                        },
                    }
                    for q, a in faq
                ],
            }
        )

    og_img = next(
        (
            o["images"][0]
            for o in objs
            if o.get("images")
        ),
        None,
    )

    return page(
        title=seo_title,
        description=seo_desc,
        canonical=url_abs,
        body=body,
        jsonld=ld,
        og_image=og_img,
        robots=robots,
    )


def kind_label(kind):
    return {
        "type": "По типу",
        "city": "По городу",
        "region": "По региону",
        "city_type": "Город и тип",
    }.get(
        kind,
        "Каталог"
    )


# ─────────────────────────── корень каталога ───────────────────────────

def render_hub(
    objs,
    by_type,
    by_city,
    by_region,
    settings
):
    """Корень SEO-каталога индексируется с canonical на собственный URL."""
    seo_title = (
        "Недвижимость в России и за рубежом"
        f" | {C.BRAND}"
    )

    seo_desc = (
        f"{C.BRAND} — каталог недвижимости "
        "в России, на Северном Кипре, в Турции, ОАЭ и Испании. "
        "Квартиры, дома, участки и коммерческие объекты. "
        "Выберите страну, город и подходящее предложение."
    )

    st = price_stats(objs)

    def link_list(pairs):
        return (
            '<div class="pills">'
            + "".join(
                f'<a class="pill" href="{esc_attr(u)}">'
                f'{esc(label)} · {n}'
                '</a>'
                for label, u, n
                in pairs
            )
            + "</div>"
        )

    type_links = [
        (
            type_meta(t)["plural"],
            C.SITE_BASE
            + f'/{type_meta(t)["slug"]}/',
            len(v),
        )
        for t, v
        in sorted(
            by_type.items(),
            key=lambda kv: -len(kv[1])
        )
        if v
    ]

    city_links = [
        (
            city,
            C.SITE_BASE
            + f'/gorod/{slugify(city)}/',
            len(v),
        )
        for city, v
        in sorted(
            by_city.items(),
            key=lambda kv: -len(kv[1])
        )
        if v
    ]

    region_links = [
        (
            region,
            C.SITE_BASE
            + f'/region/{slugify(region)}/',
            len(v),
        )
        for region, v
        in sorted(
            by_region.items(),
            key=lambda kv: -len(kv[1])
        )
        if v
    ]

    recent = newest_first(objs)[:12]

    feat_grid = (
        '<div class="grid">'
        + "".join(
            card(o)
            for o in recent
        )
        + "</div>"
    )

    intro = (
        '<div class="prose">'
        f'<p>{C.BRAND} помогает купить и продать недвижимость '
        'в России и за рубежом: '
        'квартиры, апартаменты, дома, коттеджи, таунхаусы, '
        'дуплексы, земельные участки, гаражи и коммерческие объекты. '
        'Начните со страны или города; новые предложения показаны первыми.</p>'
        f'<p>Сейчас в каталоге {st["n"]} '
        f'{plural_ru(st["n"], "объект", "объекта", "объектов")}'
        + (
            f', цены от {fmt_price_plain(st["min"], st["currency"])}'
            if st["min"]
            else ""
        )
        + '. Для каждого объекта доступна информация о характеристиках, '
        'стоимости и местоположении. Цены указаны в валюте объявления '
        'без автоматического пересчёта.</p>'
        '</div>'
    )

    body = (
        '<div class="wrap section">'
        '<div class="eyebrow">'
        'Каталог · Россия и зарубежные направления'
        '</div>'
        '<h1>Недвижимость '
        '<em>в России и за рубежом</em></h1>'
        + country_links()
        + facts_row(st)
        + intro
        + '</div>'
        + '<div class="wrap section">'
        '<h2>Региональные каталоги по типу недвижимости</h2>'
        + link_list(type_links)
        + '</div>'
        + (
            '<div class="wrap section">'
            '<h2>По городам</h2>'
            + link_list(city_links)
            + '</div>'
            if city_links
            else ""
        )
        + (
            '<div class="wrap section">'
            '<h2>По региону</h2>'
            + link_list(region_links)
            + '</div>'
            if region_links
            else ""
        )
        + '<div class="wrap section">'
        '<h2>Новые объекты</h2>'
        + feat_grid
        + '</div>'
        + footer(
            settings,
            _hub_seo_links_cache
        )
    )

    ld = [
        {
            "@context": "https://schema.org",
            "@type": "WebSite",
            "name": C.BRAND,
            # Каталог — самостоятельный индексируемый WebSite.
            "url": C.SITE_BASE + "/",
            "inLanguage": "ru-RU",
        },
        {
            "@context": "https://schema.org",
            "@type": "RealEstateAgent",
            "name": C.BRAND,
            "url": C.MAIN_SITE + "/",
            "email": settings["email"],
            "telephone": settings["tel"],
            "areaServed": [
                {"@type": "Place" if name == "Кипр" else "Country", "name": country_label(name)}
                for name in COUNTRY_CODES
            ],
            "sameAs": [
                x
                for x in (
                    settings.get("tg"),
                    settings.get("max")
                )
                if x
            ],
        },
    ]

    og_img = next(
        (
            o["images"][0]
            for o in objs
            if o.get("images")
        ),
        None,
    )

    # Корень каталога — полноценный индексируемый SEO-хаб.
    return page(
        title=seo_title,
        description=seo_desc,
        canonical=C.SITE_BASE + "/",
        body=body,
        jsonld=ld,
        og_image=og_img,
        robots="index, follow, max-image-preview:large",
    )


# ─────────────────────────── запись файлов / sitemap ───────────────────────────

def write_page(
    path,
    html_str,
    urls,
    lastmod=None,
    index=True
):
    """
    path: '/gorod/kislovodsk/'.
    index=False -> файл создаётся, но URL не попадает в sitemap.
    """
    rel = path.strip("/")
    out = (
        os.path.join(
            C.OUT_DIR,
            rel
        )
        if rel
        else C.OUT_DIR
    )

    os.makedirs(
        out,
        exist_ok=True
    )

    with open(
        os.path.join(
            out,
            "index.html"
        ),
        "w",
        encoding="utf-8",
    ) as f:
        f.write(html_str)

    if index:
        urls.append(
            (
                C.SITE_BASE
                + path,
                lastmod
                or date.today().isoformat(),
            )
        )


def render_listing_redirect(path, *, area=False):
    title = "Подборка недвижимости" if area else "Карточка квартиры"
    link = "Открыть подборку" if area else "Открыть карточку квартиры"
    destination = esc_attr(C.SITE_BASE + path)
    return f'''<!doctype html>
<html lang="ru">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,follow">
<meta http-equiv="refresh" content="0; url={destination}">
<link rel="canonical" href="{destination}">
<title>{title}</title>
<p><a href="{destination}">{link}</a></p>
</html>
'''


def write_sitemap(urls):
    body = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]

    for loc, lm in urls:
        body.append(
            '<url>'
            f'<loc>{esc(loc)}</loc>'
            f'<lastmod>{lm}</lastmod>'
            '</url>'
        )

    body.append("</urlset>")

    with open(
        os.path.join(
            C.OUT_DIR,
            "sitemap.xml"
        ),
        "w",
        encoding="utf-8",
    ) as f:
        f.write(
            "\n".join(body)
        )


def write_robots():
    # Разрешаем обход каталога, включая страницы с meta robots=noindex.
    txt = (
        "User-agent: *\n"
        "Allow: /\n\n"
        f"Sitemap: {C.SITE_BASE}/sitemap.xml\n"
    )

    with open(
        os.path.join(
            C.OUT_DIR,
            "robots.txt"
        ),
        "w",
        encoding="utf-8",
    ) as f:
        f.write(txt)


def write_cname():
    host = urlparse(
        C.SITE_BASE
    ).netloc

    if host:
        with open(
            os.path.join(
                C.OUT_DIR,
                "CNAME"
            ),
            "w",
            encoding="utf-8",
        ) as f:
            f.write(
                host + "\n"
            )


# ─────────────────────────── SEO-тексты ───────────────────────────

def cluster_texts_city_type(
    city,
    ttype,
    objs
):
    tm = type_meta(ttype)
    cp = city_prep(city)
    st = price_stats(objs)

    if ttype == "Коммерция":
        h1 = f'Коммерческая недвижимость {cp} — <em>купить и продать</em>'
        seo_title = f'Коммерческая недвижимость {cp} — купить и продать | {C.BRAND}'
        seo_desc = (
            f'Коммерческая недвижимость {cp}, Ставропольский край: купить или продать помещение, офис, гостиницу, базу отдыха или другой коммерческий объект. '
            f'{st["n"]} {plural_ru(st["n"], "объект", "объекта", "объектов")} в каталоге'
            + (f', цены от {fmt_price_plain(st["min"], st["currency"])}' if st["min"] else '')
            + '. Оценка, поиск покупателя, проверка и сопровождение сделки.'
        )
        paras = [
            (
                f'Коммерческая недвижимость {cp}: актуальные предложения для покупки и услуги по продаже коммерческих объектов. '
                f'В каталоге {st["n"]} {plural_ru(st["n"], "объект", "объекта", "объектов")}'
                + (f', цены от {fmt_price_plain(st["min"], st["currency"])} до {fmt_price_plain(st["max"], st["currency"])}' if st["min"] else '')
                + '. Работаем с помещениями, офисами, гостиницами, базами отдыха и другими объектами.'
            ),
            (
                f'Если нужно продать коммерческую недвижимость {cp}, поможем оценить объект, подготовить предложение, найти покупателя и сопроводить сделку до оформления.'
            ),
        ]
        faq = [
            (
                f'Как продать коммерческую недвижимость {cp}?',
                'Оцениваем объект и рынок, формируем позиционирование, готовим материалы, ищем покупателя и сопровождаем переговоры и оформление сделки.'
            ),
            (
                'Какие коммерческие объекты вы продаёте?',
                'Работаем с коммерческими помещениями, офисами, гостиницами, базами отдыха и другими объектами коммерческой недвижимости.'
            ),
            (
                'Помогаете купить коммерческую недвижимость?',
                'Да. Подбираем коммерческие объекты под бюджет и задачу, проверяем документы, условия сделки и риски.'
            ),
        ]
        return h1, seo_title, seo_desc, paras, faq

    h1 = (
        f'Купить {tm["gen"]} '
        f'{cp} — <em>{C.BRAND}</em>'
    )

    seo_title = (
        f'Купить {tm["gen"]} {cp} — '
        f'{st["n"]} '
        f'{plural_ru(st["n"], "объект", "объекта", "объектов")}'
        f' | {C.BRAND}'
    )

    seo_desc = (
        f'{tm["plural"]} {cp}: '
        f'{st["n"]} '
        f'{plural_ru(st["n"], "объект", "объекта", "объектов")} '
        'в каталоге'
        + (
            f', цены от {fmt_price_plain(st["min"], st["currency"])}'
            if st["min"]
            else ""
        )
        + '. Недвижимость Ставропольского края: '
        'подбор, проверка объекта, ипотека и сопровождение сделки.'
    )

    paras = [
        (
            f'Актуальные предложения по запросу '
            f'«{tm["plural"].lower()} {cp}». '
            f'В подборке {st["n"]} '
            f'{plural_ru(st["n"], "объект", "объекта", "объектов")}'
            + (
                f', цены начинаются от '
                f'{fmt_price_plain(st["min"], st["currency"])}'
                if st["min"]
                else ""
            )
            + (
                f', средняя площадь около '
                f'{st["avg_area"]} м²'
                if st["avg_area"]
                else ""
            )
            + '.'
        ),
        (
            'Проверяем документы, обременения, реальные расходы '
            f'и ликвидность объекта. Помогаем с ипотекой '
            f'и сопровождаем сделку {cp} до регистрации права.'
        ),
    ]

    faq = [
        (
            f'Какие цены на '
            f'{tm["plural"].lower()} {cp}?',
            (
                f'В каталоге {st["n"]} '
                f'{plural_ru(st["n"], "объект", "объекта", "объектов")}'
                + (
                    f', цены от {fmt_price_plain(st["min"], st["currency"])} '
                    f'до {fmt_price_plain(st["max"], st["currency"])}'
                    if st["min"]
                    else ""
                )
                + '. Точную стоимость подходящего объекта '
                'уточним при подборе.'
            ),
        ),
        (
            'Проверяете ли вы объект перед покупкой?',
            'Да. Проверяем документы, историю перехода прав, '
            'обременения и основные риски сделки.'
        ),
        (
            'Можно ли оформить ипотеку?',
            'Да. Помогаем подобрать ипотечную программу '
            'под конкретный объект и сопровождаем оформление.'
        ),
    ]

    return (
        h1,
        seo_title,
        seo_desc,
        paras,
        faq,
    )


def cluster_texts_city(
    city,
    objs
):
    cp = city_prep(city)
    st = price_stats(objs)

    h1 = (
        f'Недвижимость {cp} — '
        '<em>каталог</em>'
    )

    seo_title = (
        f'Недвижимость {cp} — '
        'квартиры, дома и участки'
        f' | {C.BRAND}'
    )

    seo_desc = (
        f'Каталог недвижимости {cp}, Ставропольский край: '
        'квартиры, дома, участки, гаражи и коммерческие объекты. '
        f'{st["n"]} '
        f'{plural_ru(st["n"], "объект", "объекта", "объектов")}'
        + (
            f', цены от {fmt_price_plain(st["min"], st["currency"])}'
            if st["min"]
            else ""
        )
        + '. Подбор, проверка, ипотека и сопровождение сделки.'
    )

    paras = [
        (
            f'Подбор и продажа недвижимости {cp}: '
            'квартиры, апартаменты, дома, таунхаусы, '
            'земельные участки, гаражи и коммерческие помещения. '
            f'В каталоге {st["n"]} '
            f'{plural_ru(st["n"], "объект", "объекта", "объектов")}'
            + (
                f', цены от {fmt_price_plain(st["min"], st["currency"])}'
                if st["min"]
                else ""
            )
            + '.'
        ),
        (
            f'Помогаем купить и продать объект {cp}: '
            'проверяем документы, оцениваем ликвидность, '
            'помогаем с ипотекой и сопровождаем сделку.'
        ),
    ]

    faq = [
        (
            f'Какую недвижимость можно купить {cp}?',
            'В каталоге есть квартиры, дома, таунхаусы, '
            'земельные участки, гаражи и коммерческие объекты.'
        ),
        (
            'Помогаете ли с продажей?',
            'Да. Оцениваем объект, готовим его к продаже, '
            'ищем покупателя и сопровождаем оформление.'
        ),
    ]

    return (
        h1,
        seo_title,
        seo_desc,
        paras,
        faq,
    )


def cluster_texts_region(
    region,
    objs
):
    rp = region_prep(region)
    st = price_stats(objs)

    h1 = (
        f'Недвижимость {rp}'
    )

    seo_title = (
        f'Недвижимость {rp} — '
        'квартиры, дома и участки'
        f' | {C.BRAND}'
    )

    seo_desc = (
        f'Недвижимость {rp}: '
        f'{st["n"]} '
        f'{plural_ru(st["n"], "объект", "объекта", "объектов")}'
        + (
            f', цены от {fmt_price_plain(st["min"], st["currency"])}'
            if st["min"]
            else ""
        )
        + '. Квартиры, дома, участки и коммерческие объекты. '
        'Подбор, проверка и сопровождение сделки.'
    )

    paras = [
        (
            f'Каталог недвижимости {rp}. '
            'Квартиры, дома, участки, гаражи и коммерческие объекты '
            'в Кисловодске, Пятигорске, Ессентуках, '
            'Железноводске, Минеральных Водах, Лермонтове, '
            'Георгиевске, Ставрополе и других населённых пунктах края. '
            f'В подборке {st["n"]} '
            f'{plural_ru(st["n"], "объект", "объекта", "объектов")}'
            + (
                f', цены от {fmt_price_plain(st["min"], st["currency"])}'
                if st["min"]
                else ""
            )
            + '.'
        ),
    ]

    return (
        h1,
        seo_title,
        seo_desc,
        paras,
        None,
    )


def cluster_texts_type(
    ttype,
    objs
):
    tm = type_meta(ttype)
    st = price_stats(objs)

    if ttype == "Коммерция":
        h1 = 'Коммерческая недвижимость — <em>Ставропольский край</em>'
        seo_title = f'Коммерческая недвижимость в Ставропольском крае — купить и продать | {C.BRAND}'
        seo_desc = (
            f'Коммерческая недвижимость в Ставропольском крае: купить или продать коммерческий объект. '
            f'{st["n"]} {plural_ru(st["n"], "объект", "объекта", "объектов")} в каталоге'
            + (f', цены от {fmt_price_plain(st["min"], st["currency"])}' if st["min"] else '')
            + '. Кисловодск, Пятигорск, Ессентуки, Железноводск, Минеральные Воды, Лермонтов, Георгиевск и Ставрополь. Оценка, подбор, поиск покупателя и сопровождение сделки.'
        )
        paras = [
            (
                'Покупка и продажа коммерческой недвижимости в Ставропольском крае и на КМВ. '
                f'В каталоге {st["n"]} {plural_ru(st["n"], "объект", "объекта", "объектов")}'
                + (f', цены от {fmt_price_plain(st["min"], st["currency"])} до {fmt_price_plain(st["max"], st["currency"])}' if st["min"] else '')
                + '. Работаем с коммерческими помещениями, офисами, гостиницами, базами отдыха и другими объектами.'
            ),
            (
                'Для собственников: оценка коммерческого объекта, подготовка предложения, поиск покупателя, переговоры и сопровождение продажи. Для покупателей: подбор, проверка документов и рисков сделки.'
            ),
        ]
        faq = [
            (
                'Как продать коммерческую недвижимость в Ставропольском крае?',
                'Оцениваем объект и спрос, готовим предложение, ищем покупателя, ведём переговоры и сопровождаем сделку до оформления.'
            ),
            (
                'Какие коммерческие объекты вы продаёте?',
                'Коммерческие помещения, офисы, гостиницы, базы отдыха и другие объекты коммерческой недвижимости в Ставропольском крае и на КМВ.'
            ),
            (
                'Можно ли подобрать коммерческий объект для покупки?',
                'Да. Подбираем объекты под бюджет, город и бизнес-задачу, проверяем документы и риски.'
            ),
        ]
        return h1, seo_title, seo_desc, paras, faq

    h1 = (
        f'{tm["plural"]} — '
        '<em>Ставропольский край</em>'
    )

    seo_title = (
        f'Купить {tm["gen"]} '
        'в Ставропольском крае — '
        f'{st["n"]} '
        f'{plural_ru(st["n"], "объект", "объекта", "объектов")}'
        f' | {C.BRAND}'
    )

    seo_desc = (
        f'{tm["plural"]} в Ставропольском крае: '
        f'{st["n"]} '
        f'{plural_ru(st["n"], "объект", "объекта", "объектов")}'
        + (
            f', цены от {fmt_price_plain(st["min"], st["currency"])}'
            if st["min"]
            else ""
        )
        + '. Кисловодск, Пятигорск, Ессентуки, КМВ и Ставрополь. '
        'Подбор, проверка, ипотека и сопровождение сделки.'
    )

    paras = [
        (
            f'Предложения по запросу «купить {tm["gen"]} '
            'в Ставропольском крае». '
            f'В каталоге {st["n"]} '
            f'{plural_ru(st["n"], "объект", "объекта", "объектов")}'
            + (
                f', цены от {fmt_price_plain(st["min"], st["currency"])} '
                f'до {fmt_price_plain(st["max"], st["currency"])}'
                if st["min"]
                else ""
            )
            + '. Подбираем объект под бюджет, город и цель покупки.'
        ),
    ]

    return (
        h1,
        seo_title,
        seo_desc,
        paras,
        None,
    )


def empty_texts_type(t):
    tm = type_meta(t)

    if t == "Коммерция":
        return (
            'Коммерческая недвижимость — <em>Ставропольский край</em>',
            f'Коммерческая недвижимость в Ставропольском крае — купить и продать | {C.BRAND}',
            'Покупка и продажа коммерческой недвижимости в Ставропольском крае и на КМВ. Оставьте заявку — поможем подобрать объект или найти покупателя.',
            [],
            None,
        )

    return (
        f'{tm["plural"]} — '
        '<em>Ставропольский край</em>',
        f'{tm["plural"]} '
        f'в Ставропольском крае | {C.BRAND}',
        f'{tm["plural"]} в Ставропольском крае. '
        'Оставьте заявку — подберём объект под ваш запрос.',
        [],
        None,
    )


def empty_texts_city(c):
    cp = city_prep(c)

    return (
        f'Недвижимость {cp}',
        f'Недвижимость {cp} | {C.BRAND}',
        f'Недвижимость {cp}, Ставропольский край: '
        'подбор квартир, домов и участков. '
        'Оставьте заявку — подберём объект.',
        [],
        None,
    )


def empty_texts_region(r):
    rp = region_prep(r)

    return (
        f'Недвижимость {rp}',
        f'Недвижимость {rp} | {C.BRAND}',
        f'Недвижимость {rp}. '
        'Оставьте заявку — подберём объект.',
        [],
        None,
    )


# ─────────────────────────── основной проход ───────────────────────────

def build():
    global _hub_seo_links_cache

    migration_redirects = {}
    if SAMPLE:
        raw = json.load(
            open(
                "sample_listings.json",
                encoding="utf-8"
            )
        )
        settings = json.load(
            open(
                "sample_settings.json",
                encoding="utf-8"
            )
        )
        print(
            "• режим SAMPLE: "
            "данные из sample_listings.json"
        )
    else:
        print(
            f"• тяну объекты "
            f"из {C.PB_URL} …"
        )
        raw = fetch_listings()
        settings = fetch_settings()
        migration_redirects = fetch_listing_redirects()

    all_objs = newest_first([
        normalize(r)
        for r in raw
        if r.get("published") is not False and r.get("catalog_archived") is not True
    ])

    # Read existing paths before clearing the static output; never change canonical
    # paths when a title is edited or extra placement categories are selected.
    htseo_url_history = htseo_load_stable_urls(all_objs)
    htseo_assign_stable_urls(all_objs, htseo_url_history)

    # Collapse confirmed pairs only while their preferred listing is published.
    # Keep the older URLs in the history so existing links continue to work.
    published_urls = {o["id"]: o["url"] for o in all_objs}
    duplicate_redirects = {
        htseo_url_history[duplicate_id]: published_urls[target_id]
        for duplicate_id, target_id in {**migration_redirects, **LISTING_DUPLICATE_TARGETS}.items()
        if duplicate_id in htseo_url_history and target_id in published_urls
        and target_id not in migration_redirects and target_id not in LISTING_DUPLICATE_TARGETS
    }
    all_objs = [o for o in all_objs if o["url"] not in duplicate_redirects]
    unavailable_objs = [o for o in all_objs if o["available_count"] == 0]
    all_objs = [o for o in all_objs if o["available_count"] != 0]

    # Keep the established regional landing pages and their URLs. The geography
    # directory and individual listing pages cover the complete published inventory.
    objs = [o for o in all_objs if in_home_region(o)]

    print(
        f"• объектов опубликовано всего: "
        f"{len(all_objs)}"
    )
    print(
        f"• объектов для SEO "
        f"«{C.SEO_REGION}»: "
        f"{len(objs)}"
    )

    by_type = {}
    by_city = {}
    by_region = {}
    by_city_type = {}

    for o in objs:
        if o.get("type"):
            by_type.setdefault(
                o["type"],
                []
            ).append(o)

        if o.get("city"):
            by_city.setdefault(
                o["city"],
                []
            ).append(o)

        if o.get("region"):
            by_region.setdefault(
                o["region"],
                []
            ).append(o)

        if o.get("city"):
            kinds = listing_types(o)
            if o.get("type"):
                kinds.add(o["type"])
            for kind in sorted(kinds):
                by_city_type.setdefault((o["city"], kind), []).append(o)

    # Приоритетные направления существуют всегда.
    for t in C.PRIORITY_TYPES:
        by_type.setdefault(
            t,
            []
        )

    for c in C.PRIORITY_CITIES:
        c = canonical_city(c)
        by_city.setdefault(
            c,
            []
        )

    for region in C.PRIORITY_REGIONS:
        by_region.setdefault(
            region,
            []
        )

    # Полная SEO-матрица:
    # каждый город, в котором есть хотя бы один объект,
    # получает страницы всех известных типов недвижимости.
    # Пустые сочетания будут noindex и вне sitemap.
    seo_types = list(by_type.keys())

    for t in C.PRIORITY_TYPES:
        if t not in seo_types:
            seo_types.append(t)

    for c, city_objs in by_city.items():
        if not city_objs:
            continue

        for t in seo_types:
            by_city_type.setdefault(
                (
                    c,
                    t
                ),
                []
            )

    available_links = (
        [
            (
                type_meta(t)["plural"],
                C.SITE_BASE
                + f'/{type_meta(t)["slug"]}/'
            )
            for t, v
            in by_type.items()
            if v
        ][:6]
        + [
            (
                c,
                C.SITE_BASE
                + f'/gorod/{slugify(c)}/'
            )
            for c, v
            in by_city.items()
            if v
        ][:8]
    )

    _hub_seo_links_cache = (
        [
            (
                type_meta(t)["plural"],
                C.SITE_BASE
                + f'/{type_meta(t)["slug"]}/'
            )
            for t, v
            in sorted(
                by_type.items(),
                key=lambda kv: -len(kv[1])
            )
            if v
        ][:6]
        + [
            (
                c,
                C.SITE_BASE
                + f'/gorod/{slugify(c)}/'
            )
            for c, v
            in sorted(
                by_city.items(),
                key=lambda kv: -len(kv[1])
            )
            if v
        ][:8]
    )

    if os.path.isdir(
        C.OUT_DIR
    ):
        shutil.rmtree(
            C.OUT_DIR
        )

    os.makedirs(
        C.OUT_DIR,
        exist_ok=True
    )

    urls = []

    # ── Корень каталога ──
    # Главный SEO-хаб каталога индексируется и входит в sitemap.
    write_page(
        "/",
        render_hub(
            all_objs,
            by_type,
            by_city,
            by_region,
            settings
        ),
        urls,
        index=True,
    )

    # ── Объекты ──
    for duplicate_path, target_path in duplicate_redirects.items():
        write_page(duplicate_path, render_listing_redirect(target_path), urls, index=False)

    object_meta = distinct_object_metadata(all_objs + unavailable_objs)
    by_area = {}
    for obj in all_objs:
        by_area.setdefault(location(obj)[:2], []).append(obj)

    for o in all_objs + unavailable_objs:
        similar = [
            s
            for s in by_area.get(location(o)[:2], [])
            if s["id"] != o["id"]
            and (
                s.get("city")
                == o.get("city")
                or s.get("type")
                == o.get("type")
            )
        ]

        write_page(
            o["url"],
            render_object(
                o,
                settings,
                similar,
                object_meta[o["id"]],
            ),
            urls,
            index=o["available_count"] != 0,
            lastmod=(
                str(o.get("updatedAt"))[:10]
                if o.get("updatedAt")
                else None
            ),
        )

    # ── Тип недвижимости ──
    for t, v in by_type.items():
        tm = type_meta(t)
        empty = not v

        (
            h1,
            st_t,
            sd,
            paras,
            faq
        ) = (
            empty_texts_type(t)
            if empty
            else cluster_texts_type(
                t,
                v
            )
        )

        crumbs = [
            (
                "Каталог",
                C.SITE_BASE + "/"
            ),
            (
                tm["plural"],
                None
            )
        ]

        related = (
            available_links
            if empty
            else [
                (
                    c,
                    C.SITE_BASE
                    + f'/gorod/{slugify(c)}/{tm["slug"]}/'
                )
                for (cc, tt), vv
                in by_city_type.items()
                if tt == t
                for c in [cc]
            ][:12]
        )

        write_page(
            f'/{tm["slug"]}/',
            render_cluster(
                kind="type",
                key=t,
                objs=v,
                settings=settings,
                h1=h1,
                seo_title=st_t,
                seo_desc=sd,
                intro_paras=paras,
                crumbs=crumbs,
                related=related,
                faq=faq,
                path=f'/{tm["slug"]}/',
                robots=(
                    "noindex, follow"
                    if empty
                    else (
                        "index, follow, "
                        "max-image-preview:large"
                    )
                ),
            ),
            urls,
            index=not empty,
        )

    # ── Город ──
    # Пустые города вообще НЕ публикуем.
    # Если в городе нет опубликованных объектов, страницы в dist не будет,
    # поэтому после деплоя URL отдаст 404 и никто не увидит пустышку.
    # Как только появится объект — страница создастся автоматически.
    for c, v in by_city.items():
        if not v:
            continue

        (
            h1,
            st_t,
            sd,
            paras,
            faq
        ) = cluster_texts_city(
            c,
            v
        )

        crumbs = [
            (
                "Каталог",
                C.SITE_BASE + "/"
            ),
            (
                c,
                None
            )
        ]

        related = [
            (
                type_meta(tt)["plural"],
                C.SITE_BASE
                + f'/gorod/{slugify(c)}/{type_meta(tt)["slug"]}/'
            )
            for (cc, tt)
            in by_city_type
            if cc == c
        ]

        write_page(
            f'/gorod/{slugify(c)}/',
            render_cluster(
                kind="city",
                key=c,
                objs=v,
                settings=settings,
                h1=h1,
                seo_title=st_t,
                seo_desc=sd,
                intro_paras=paras,
                crumbs=crumbs,
                related=related,
                faq=faq,
                path=f'/gorod/{slugify(c)}/',
                robots="index, follow, max-image-preview:large",
            ),
            urls,
            index=True,
        )

    # ── Регион ──
    for region, v in by_region.items():
        empty = not v

        (
            h1,
            st_t,
            sd,
            paras,
            faq
        ) = (
            empty_texts_region(region)
            if empty
            else cluster_texts_region(
                region,
                v
            )
        )

        crumbs = [
            (
                "Каталог",
                C.SITE_BASE + "/"
            ),
            (
                region,
                None
            )
        ]

        cities_in = sorted(
            {
                o["city"]
                for o in v
                if o.get("city")
            }
        )

        related = (
            available_links
            if empty
            else [
                (
                    city,
                    C.SITE_BASE
                    + f'/gorod/{slugify(city)}/'
                )
                for city in cities_in
            ][:12]
        )

        write_page(
            f'/region/{slugify(region)}/',
            render_cluster(
                kind="region",
                key=region,
                objs=v,
                settings=settings,
                h1=h1,
                seo_title=st_t,
                seo_desc=sd,
                intro_paras=paras,
                crumbs=crumbs,
                related=related,
                faq=faq,
                path=(
                    f'/region/'
                    f'{slugify(region)}/'
                ),
                robots=(
                    "noindex, follow"
                    if empty
                    else (
                        "index, follow, "
                        "max-image-preview:large"
                    )
                ),
            ),
            urls,
            index=not empty,
        )

    # ── Город × тип ──
    local_paths = {}
    for (c, t), v in by_city_type.items():
        tm = type_meta(t)
        empty = not v

        if empty:
            cp = city_prep(c)

            if t == "Коммерция":
                h1 = (
                    f'Коммерческая недвижимость {cp} — '
                    '<em>подбор объектов</em>'
                )
                st_t = (
                    f'Коммерческая недвижимость {cp} '
                    f'| {C.BRAND}'
                )
                sd = (
                    f'Коммерческая недвижимость {cp}. '
                    'Подбор помещений, офисов, гостиниц и других '
                    'коммерческих объектов. Оставьте заявку — '
                    'подберём подходящее предложение.'
                )
            else:
                h1 = (
                    f'Купить {tm["gen"]} '
                    f'{cp} — <em>{C.BRAND}</em>'
                )
                st_t = (
                    f'Купить {tm["gen"]} '
                    f'{cp} | {C.BRAND}'
                )
                sd = (
                    f'{tm["plural"]} {cp}. '
                    'Подбор недвижимости под ваш бюджет и задачу. '
                    'Проверка объекта и сопровождение сделки.'
                )

            paras = [
                (
                    f'Ищете {tm["plural"].lower()} {cp}? '
                    'Оставьте заявку — подберём актуальные '
                    'предложения под бюджет, район и цель покупки.'
                )
            ]

            faq = None

        else:
            (
                h1,
                st_t,
                sd,
                paras,
                faq
            ) = cluster_texts_city_type(
                c,
                t,
                v
            )

        crumbs = [
            (
                "Каталог",
                C.SITE_BASE + "/"
            ),
            (
                c,
                C.SITE_BASE
                + f'/gorod/{slugify(c)}/'
            ),
            (
                tm["plural"],
                None
            ),
        ]

        related = (
            [
                (
                    type_meta(tt)["plural"],
                    C.SITE_BASE
                    + f'/gorod/{slugify(c)}/{type_meta(tt)["slug"]}/'
                )
                for (cc, tt)
                in by_city_type
                if cc == c
                and tt != t
            ]
            + [
                (
                    city,
                    C.SITE_BASE
                    + f'/gorod/{slugify(city)}/{tm["slug"]}/'
                )
                for (city, tt)
                in by_city_type
                if tt == t
                and city != c
            ]
        )[:12]

        write_page(
            f'/gorod/{slugify(c)}/{tm["slug"]}/',
            render_cluster(
                kind="city_type",
                key=(c, t),
                objs=v,
                settings=settings,
                h1=h1,
                seo_title=st_t,
                seo_desc=sd,
                intro_paras=paras,
                crumbs=crumbs,
                related=related,
                faq=faq,
                path=(
                    f'/gorod/{slugify(c)}/'
                    f'{tm["slug"]}/'
                ),
                robots=(
                    "noindex, follow"
                    if empty
                    else (
                        "index, follow, "
                        "max-image-preview:large"
                    )
                ),
            ),
            urls,
            index=not empty,
        )

        if v:
            path = f'/gorod/{slugify(c)}/{tm["slug"]}/'
            local_paths[path] = {obj["id"] for obj in v}

    build_directory(all_objs, local_paths, write_page, urls)
    indexed = {url for url, _ in urls}
    for old_path, target_path in LEGACY_AREA_PATHS.items():
        if C.SITE_BASE + target_path in indexed and C.SITE_BASE + old_path not in indexed:
            write_page(old_path, render_listing_redirect(target_path, area=True), urls, index=False)

    # HT_BRAND_LANDINGS_V1
    from ht_landings import build_landings
    landing_urls = build_landings(C, objs, settings, write_page)
    urls.extend(landing_urls)
    write_sitemap(urls)
    write_robots()
    write_cname()

    # Pinned, self-hosted map dependencies are part of the Pages artifact. This
    # copy is local and deterministic; the build never fetches vendor assets.
    assets_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
    if os.path.isdir(assets_dir):
        shutil.copytree(assets_dir, os.path.join(C.OUT_DIR, "assets"), dirs_exist_ok=True)

    # Persist URLs only after a complete successful static build.
    htseo_save_stable_urls(htseo_url_history)

    # Яндекс.Вебмастер — подтверждение прав на catalog.horizontriel.com
    yandex_verify_path = os.path.join(
        C.OUT_DIR,
        "yandex_5ff2d38937c8c74f.html"
    )

    with open(
        yandex_verify_path,
        "w",
        encoding="utf-8"
    ) as f:
        f.write(
            '<html>\n'
            '    <head>\n'
            '        <meta http-equiv="Content-Type" '
            'content="text/html; charset=UTF-8">\n'
            '    </head>\n'
            '    <body>Verification: 5ff2d38937c8c74f</body>\n'
            '</html>\n'
        )

    print(
        f"• индексируемых URL "
        f"в sitemap: {len(urls)}"
    )
    print(
        f"  — объектов: {len(all_objs)}"
    )

    empty_priority_cities = [
        c for c in C.PRIORITY_CITIES
        if not by_city.get(c)
    ]
    indexed_priority_cities = [
        c for c in C.PRIORITY_CITIES
        if by_city.get(c)
    ]

    if indexed_priority_cities:
        print(
            "• города с объектами -> INDEX + sitemap: "
            + ", ".join(indexed_priority_cities)
        )

    if empty_priority_cities:
        print(
            "• пустые города -> НЕ ПУБЛИКУЮТСЯ (404), вне sitemap: "
            + ", ".join(empty_priority_cities)
        )
    print(
        f"  — типы: {len(by_type)}"
        f" | города: {len(by_city)}"
        f" | регионы: {len(by_region)}"
        f" | город×тип: {len(by_city_type)}"
    )
    print(
        f"• корень {C.SITE_BASE}/: "
        f"index, follow; canonical -> {C.SITE_BASE}/"
    )
    print(
        f"• готово -> {C.OUT_DIR}/ "
        "(sitemap.xml, robots.txt, CNAME)"
    )


if __name__ == "__main__":
    build()

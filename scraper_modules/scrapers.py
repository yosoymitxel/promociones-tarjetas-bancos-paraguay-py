"""
Individual bank scrapers for Paraguayan bank promotions.

Structure
---------
Each scraper implements ``scrape_api()`` and ``scrape_html()``.
SPA scrapers that cannot function without a real browser override
``scrape_playwright()`` and declare ``requires_playwright = True``.

All Playwright boilerplate (browser launch, stealth, JSON interception)
now lives in ``ScraperBase.open_playwright_page()``; each SPA scraper
is ~20 lines instead of ~80.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from scraper_modules.base import ScraperBase, HAS_PLAYWRIGHT


# ══════════════════════════════════════════════════════════════════
#  BASA  ·  https://www.bancobasa.com.py/promociones-personas
#
#  Two-phase scrape:
#    Phase 1 — httpx (fast, no Playwright needed):
#              scrapes the page HTML for the full list of promos.
#    Phase 2 — Playwright (optional enrichment):
#              downloads each alianza PDF, parses it for structured
#              fields (validity, discount, days, installments) and
#              writes the result to desc.  Unchanged PDFs are served
#              from a content-hash cache — no re-download, no re-parse.
#
#  requires_playwright stays False because Phase 1 alone is useful.
#  Phase 2 activates automatically when Playwright is available.
# ══════════════════════════════════════════════════════════════════
class BASAScraper(ScraperBase):
    bank_id    = "basa"
    bank_name  = "Banco BASA"
    bank_url   = "https://www.bancobasa.com.py/promociones-personas"
    bank_color = "#F59E0B"
    bank_short = "BASA"

    # Playwright is NOT required — Phase 1 works without it.
    # Phase 2 (PDF enrichment) will simply be skipped if it is absent.
    requires_playwright = False

    def scrape_api(self) -> list[dict]:
        raise NotImplementedError("BASA has no public API")

    def scrape_html(self) -> list[dict]:
        html = self.fetch_html()
        self._save_html_sample(html, "html")
        return self._parse_basa(BeautifulSoup(html, "html.parser"))

    # ── Override scrape() to add Phase 2 after the base HTML scrape ─
    def scrape(self) -> list[dict]:
        """Phase 1 (HTML) + optional Phase 2 (PDF enrichment)."""
        promos = super().scrape()           # runs scrape_api → scrape_html

        if promos and HAS_PLAYWRIGHT:
            try:
                promos = self._enrich_with_pdfs(promos)
            except Exception as exc:
                # PDF enrichment is optional: never discard valid HTML results.
                print(
                    f"    [BASA] PDF enrichment failed; retaining "
                    f"{len(promos)} HTML promotions "
                    f"({type(exc).__name__}: {exc})"
                )

        return promos

    # ── Phase 2 — PDF enrichment ─────────────────────────────────────
    def _enrich_with_pdfs(self, promos: list[dict]) -> list[dict]:
        """
        Download and parse alianza PDFs using Playwright's authenticated
        session, then update each promo's ``desc`` field.

        Uses a content-hash cache so unchanged PDFs are never re-processed.
        Promos without a PDF href (e.g. highlighted cards) are left as-is.
        """
        # Lazy import — pdfplumber is optional; missing it disables enrichment
        try:
            from scraper_modules.basa_pdf import BASAPDFParser, PDFCache
        except ImportError:
            print("    [BASA] pdfplumber not installed — skipping PDF enrichment")
            return promos

        pdf_promos = [p for p in promos if "/pdf/" in p.get("href", "")]
        if not pdf_promos:
            return promos

        parser = BASAPDFParser()
        cache  = PDFCache()

        print(f"    [BASA] {len(pdf_promos)} PDF(s) to check "
              f"(cache has {cache.stats()['total_entries']} entries)…")

        counts = {"cached": 0, "parsed": 0, "error": 0}

        # Build a lookup from href → promo so we can update in-place
        pdf_map: dict[str, dict] = {p["href"]: p for p in pdf_promos}

        with self.open_playwright_page() as (page, _):
            # Visit main page first to establish the browser session / cookies
            # that unlock the PDF storage URLs (direct httpx calls get 403).
            # Only wait for the response commit; BASA can keep the document
            # open while third-party resources load. Cookies are already set.
            page.goto(self.bank_url, wait_until="commit", timeout=30_000)
            page.wait_for_timeout(2_000)

            for href, promo in pdf_map.items():
                title   = promo["title"]
                pdf_url = href if href.startswith("http") else urljoin(self.bank_url, href)

                try:
                    # page.request inherits the browser's cookies + headers
                    resp      = page.request.get(pdf_url, timeout=20_000)
                    pdf_bytes = resp.body()

                    if not pdf_bytes or len(pdf_bytes) < 512:
                        raise ValueError(f"empty response ({len(pdf_bytes)} bytes)")

                    if cache.needs_parse(pdf_url, pdf_bytes):
                        parsed = parser.parse(pdf_bytes, commerce_name=title)
                        cache.store(pdf_url, pdf_bytes, parsed)
                        counts["parsed"] += 1
                        status = "PARSED"
                    else:
                        parsed = cache.get(pdf_url)
                        counts["cached"] += 1
                        status = "CACHED"

                    # Enrich promo in-place
                    if parsed:
                        if parsed.get("desc"):
                            promo["desc"] = parsed["desc"]
                        if parsed.get("validity") and not promo.get("validity"):
                            promo["validity"] = parsed["validity"]
                        if parsed.get("discount_percent") and not promo.get("discount_percent"):
                            promo["discount_percent"] = parsed["discount_percent"]
                        if parsed.get("days") and not promo.get("days"):
                            promo["days"] = parsed["days"]
                        if parsed.get("installments") is not None and promo.get("installments") is None:
                            promo["installments"] = parsed["installments"]

                        # Campos específicos que el modal necesita para mostrar la letra chica.
                        for field in ("affiliated_stores", "card_limits", "conditions", "reimbursement_time"):
                            value = parsed.get(field)
                            if value:
                                promo[field] = value

                    print(f"      [{status}] {title[:50]}")

                except Exception as exc:
                    counts["error"] += 1
                    print(f"      [ERROR]  {title[:50]}: {exc}")

        cache.save()   # no-op if nothing changed

        print(f"    [BASA] PDF enrichment done — "
              f"{counts['parsed']} parsed, {counts['cached']} cached, "
              f"{counts['error']} errors")

        return promos

    # ── HTML parser (shared by both phases) ──────────────────────────
    def _parse_basa(self, soup: BeautifulSoup) -> list[dict]:
        promos: list[dict] = []
        seen: set[str] = set()

        def _add(title: str, img_url: str, href: str) -> None:
            key = title.lower().strip()
            if key in seen or not (2 < len(title) < 200):
                return
            if "conoce más acá" in key:
                return
            seen.add(key)
            promos.append(self.make_promo(title=title, img=img_url, href=href))

        # Pass 1: cards with dedicated images (sección "Destacadas")
        for item in soup.select(".row .col-md-4, .row .col-md-3, .row .col-6"):
            h5 = item.select_one("h5")
            if not h5:
                continue
            title = h5.get_text(strip=True)
            img_tag = item.select_one("img")
            img_url = ""
            if img_tag:
                src = img_tag.get("src", "") or img_tag.get("data-src", "")
                if src:
                    img_url = src if src.startswith("http") else urljoin(self.bank_url, src)
            link = item.select_one("a[href]")
            href = link.get("href", "") if link else ""
            if img_url or href:
                _add(title, img_url, href)

        # Pass 2: PDF links (sección "Alianzas")
        # No image here — see the comment in the previous version for why.
        for a_tag in soup.select('a[href*="/storage/app/media/pdf/bases-condiciones/"]'):
            title = a_tag.get_text(strip=True)
            # BASA publica el título con una errata en el HTML; conservar el nombre oficial.
            title = re.sub(r"\bSHOPPPING\b", "SHOPPING", title, flags=re.IGNORECASE)
            href  = a_tag.get("href", "")
            _add(title, img_url="", href=href)

        return promos


# ══════════════════════════════════════════════════════════════════
#  eCLUB  ·  https://eclub.com.py/promociones/
#  WordPress / Elementor — promos visible in static HTML
# ══════════════════════════════════════════════════════════════════
class EClubScraper(ScraperBase):
    bank_id    = "eclub"
    bank_name  = "eClub"
    bank_url   = "https://eclub.com.py/promociones/"
    bank_color = "#EC4899"
    bank_short = "eClub"

    _SKIP_TITLES = frozenset({
        "descargá eclub",
        "encontranos en las redes",
        "escribinos con confianza",
        "¿qué sorteamos?",
    })

    def scrape_api(self) -> list[dict]:
        raise NotImplementedError("eClub has no public API")

    def scrape_html(self) -> list[dict]:
        html = self.fetch_html()
        self._save_html_sample(html, "html")
        return self._parse_eclub(BeautifulSoup(html, "html.parser"))

    def _parse_eclub(self, soup: BeautifulSoup) -> list[dict]:
        # Each promo lives in an Elementor section: <h2> + <p> + optional <a>.
        # Deduplication is handled centrally by main.py — no need to do it here.
        promos: list[dict] = []
        for section in soup.select(".elementor-section, .elementor-widget-wrap, .e-con"):
            h2 = section.select_one("h2")
            if not h2:
                continue
            title = h2.get_text(strip=True)
            if not title or not (5 <= len(title) <= 200):
                continue
            if title.lower() in self._SKIP_TITLES:
                continue
            if "sorteo" in title.lower() or "descubrí" in title.lower():
                continue

            desc_el = section.select_one("p")
            desc = desc_el.get_text(strip=True) if desc_el else None

            img_tag = section.select_one("img[data-src], img[src]")
            img_url = ""
            if img_tag:
                src = img_tag.get("data-src", "") or img_tag.get("src", "")
                if src and not src.startswith("data:"):
                    img_url = src if src.startswith("http") else urljoin(self.bank_url, src)

            link = section.select_one('a[href*=".pdf"]')
            href = link.get("href", "") if link else ""

            if desc or img_url or href:
                promos.append(self.make_promo(
                    title=title,
                    desc=desc,
                    img=img_url,
                    href=href,
                ))
        return promos


# ══════════════════════════════════════════════════════════════════
#  GNB  ·  https://www.beneficiosbancognb.com.py/v2/beneficios/categorias
#  Angular SPA — requires Playwright (or direct API interception)
# ══════════════════════════════════════════════════════════════════
class GNBScraper(ScraperBase):
    bank_id            = "gnb"
    bank_name          = "Banco GNB"
    bank_url           = "https://www.beneficiosbancognb.com.py/v2/beneficios/categorias"
    bank_color         = "#10B981"
    bank_short         = "GNB"
    requires_playwright = True

    _api_candidates = [
        "https://www.beneficiosbancognb.com.py/v2/apis/rewards/rewards/v1/benefits/benefits?pageSize=100",
        "https://www.beneficiosbancognb.com.py/v2/apis/rewards/rewards/v1/benefits/categories?active=true",
    ]

    @staticmethod
    def _clean_title(title: str) -> str:
        """Strip redundant "GNB" / "Día GNB" prefixes from titles."""
        return " ".join(title.replace("Día GNB", "").replace("GNB", "").split())

    @staticmethod
    def _image_url(raw) -> str:
        """La API manda la imagen como blob PHP serializado: el path REAL va adentro."""
        for entry in raw if isinstance(raw, list) else [raw]:
            blob = entry.get("imageLink", "") if isinstance(entry, dict) else str(entry or "")
            found = re.search(r's:\d+:"path";s:\d+:"([^"]+)"', blob)
            if found:
                return "https://www.beneficiosbancognb.com.py/" + found.group(1)
            if blob.startswith("http"):
                return blob
        return ""

    def _from_items(self, items: list) -> list[dict]:
        # La API trae id: el enlace a la ficha del beneficio sirve de "bases"
        for it in items:
            if not isinstance(it, dict):
                continue
            # La ficha de GNB sirve de "bases" aunque el ítem traiga el sitio del comercio
            if it.get("id"):
                it["url"] = f"https://www.beneficiosbancognb.com.py/v2/beneficios/categorias/{it['id']}"
            img = self._image_url(it.get("image") or it.get("bannerMobile") or it.get("banner"))
            if img:
                it["image"] = img
        return self._parse_api_items(items, title_cleaner=self._clean_title)

    def scrape_api(self) -> list[dict]:
        # GNB bloquea los servidores de GitHub: gnb_raw.json lo genera gnb_local.py desde una PC
        local = Path("gnb_raw.json")
        if local.exists() and time.time() - local.stat().st_mtime < 30 * 86400:
            promos = self._from_items(self._unwrap_api_response(json.loads(local.read_text(encoding="utf-8"))))
            if promos:
                return promos
        for url in self._api_candidates:
            try:
                data  = self.fetch_json(url, timeout=10)
                promos = self._from_items(self._unwrap_api_response(data))
                if promos:
                    return promos
            except Exception:
                continue
        raise NotImplementedError("No GNB API endpoints responded")

    def scrape_html(self) -> list[dict]:
        raise NotImplementedError("GNB is an Angular SPA — static HTML has no data")

    def scrape_playwright(self) -> list[dict]:
        url_kws = ["beneficio", "categori", "comerci", "promo"]
        with self.open_playwright_page(intercept_json=True, url_keywords=url_kws) as (page, responses):
            page.goto(self.bank_url, wait_until="domcontentloaded", timeout=45_000)
            page.wait_for_timeout(6_000)

            # Click category links to trigger extra API calls
            try:
                for link in page.query_selector_all(
                    'a[href*="beneficio"], [class*="categoria"], [class*="category"]'
                )[:3]:
                    try:
                        link.click()
                        page.wait_for_timeout(2_000)
                    except Exception:
                        pass
            except Exception:
                pass

            promos = self._promos_from_intercepted(responses, title_cleaner=self._clean_title)

            if not promos:
                html = page.content()
                self._save_html_sample(html, "playwright")
                promos = self._parse_common(BeautifulSoup(html, "html.parser"))

        return promos


# ══════════════════════════════════════════════════════════════════
#  ITAÚ  ·  https://www.itau.com.py/beneficios
#  SPA — requires Playwright; crawls category pages for DOM data
# ══════════════════════════════════════════════════════════════════
class ItaúScraper(ScraperBase):
    bank_id            = "itau"
    bank_name          = "Itaú Paraguay"
    bank_url           = "https://www.itau.com.py/beneficios"
    bank_color         = "#FF6B00"
    bank_short         = "Itaú"
    requires_playwright = True

    _api_candidates = [
        "https://www.itau.com.py/api/beneficios",
        "https://www.itau.com.py/api/v1/beneficios",
        "https://www.itau.com.py/beneficios/api",
    ]

    # Fallback categories if the main page carousel returns nothing
    _fallback_categories: dict[str, str] = {
        "https://www.itau.com.py/beneficios2/categoria/7":  "Gastronomía",
        "https://www.itau.com.py/beneficios2/categoria/13": "Supermercados",
        "https://www.itau.com.py/beneficios2/categoria/3":  "Belleza y Salud",
        "https://www.itau.com.py/beneficios2/categoria/39": "Niños",
        "https://www.itau.com.py/beneficios2/categoria/10": "Educación",
        "https://www.itau.com.py/beneficios2/categoria/11": "Itaú Personal Bank",
        "https://www.itau.com.py/beneficios2/categoria/15": "Recreación",
        "https://www.itau.com.py/beneficios2/categoria/20": "Restaurantes",
    }

    def scrape_api(self) -> list[dict]:
        for url in self._api_candidates:
            try:
                data  = self.fetch_json(url, timeout=10)
                items = self._unwrap_api_response(data)
                promos = self._parse_api_items(items)
                if promos:
                    return promos
            except Exception:
                continue
        raise NotImplementedError("No Itaú API found")

    @staticmethod
    def parse_detail(html: str) -> dict:
        """Fragmento del modal: párrafo principal + beneficio / vigencia / bases y condiciones."""
        soup = BeautifulSoup(html, "html.parser")
        clean = lambda t: re.sub(r"\s+", " ", t).strip()
        lines = []
        for li in soup.select("ul.item-caracteristicas li"):
            label = li.find("strong")
            key = clean(label.get_text()).rstrip(":").lower() if label else ""
            if label:
                label.extract()
            val = clean(li.get_text(" "))
            if not val or key == "medios de pago":
                continue
            if key == "vigencia":  # "2026-06-05 hasta 2027-01-31" → formato que entiende el visor
                d = re.findall(r"(\d{4})-(\d{2})-(\d{2})", val)
                if len(d) == 2:
                    val = f"Del {d[0][2]}/{d[0][1]}/{d[0][0]} al {d[1][2]}/{d[1][1]}/{d[1][0]}"
                lines.insert(0, f"Vigencia: {val}")
            else:
                lines.append(f"{key.capitalize()}: {val}" if key else val)
        p = soup.select_one(".col-md-8 p")
        if p and clean(p.get_text()):
            lines.insert(0, clean(p.get_text()))  # su vigencia es la de la promo; la de la ficha suele ser más vieja
        rubro = soup.select_one(".col-md-3 span")
        return {"desc": "\n\n".join(lines) or None, "category": clean(rubro.get_text()) if rubro else None}

    def scrape_html(self) -> list[dict]:
        raise NotImplementedError("Itaú is a SPA")

    def scrape_playwright(self) -> list[dict]:
        # Itaú renders data entirely in the DOM (no useful XHR to intercept),
        # so we navigate to each category page and scrape a.item-oferta cards.
        promos: list[dict] = []

        with self.open_playwright_page() as (page, _):
            # 1. Discover category URLs from the main page carousel
            print("    [Itaú] Loading main page to gather categories…")
            page.goto(self.bank_url, wait_until="domcontentloaded", timeout=45_000)
            page.wait_for_timeout(5_000)

            category_map: dict[str, str | None] = {}
            for el in page.query_selector_all('a[href*="/beneficios2/categoria/"]'):
                href = el.get_attribute("href")
                if not href:
                    continue
                url = urljoin(self.bank_url, href)
                if url not in category_map:
                    name_el = el.query_selector("span.una-linea")
                    category_map[url] = name_el.inner_text().strip() if name_el else None

            if not category_map:
                print("    [Itaú] No categories on main page — using fallback list.")
                category_map = dict(self._fallback_categories)

            print(f"    [Itaú] Crawling {len(category_map)} categories…")

            # 2. Crawl each category page (cap at 12 to stay within time budget)
            seen: set[str] = set()
            for cat_url, category_name in category_map.items():
                try:
                    page.goto(cat_url, wait_until="domcontentloaded", timeout=30_000)
                    page.wait_for_timeout(4_050)

                    cards = page.query_selector_all("a.item-oferta")
                    if not cards:
                        continue

                    print(f"    [Itaú] {len(cards)} items — {category_name or cat_url}")

                    for card in cards:
                        try:
                            title_el = card.query_selector("h6")
                            title = title_el.inner_text().strip() if title_el else ""
                            if not title:
                                continue

                            discount_el = card.query_selector("small:nth-of-type(1)")
                            discount    = discount_el.inner_text().strip() if discount_el else ""

                            payment_el = card.query_selector("small:nth-of-type(2)")
                            payment    = payment_el.inner_text().strip() if payment_el else ""

                            desc = (
                                f"{discount} con {payment}"
                                if discount and payment
                                else (discount or payment)
                            )

                            img_el  = card.query_selector("span img")
                            img_url = ""
                            if img_el:
                                src = img_el.get_attribute("src")
                                if src:
                                    img_url = urljoin(cat_url, src)

                            # El detalle (bases, vigencia, rubro) se abre en un modal que carga
                            # /beneficios2/Detalle?b=…&c=…  (onclick="buscar('b','c','nombre')")
                            ids = re.findall(r"'(\d+)'", card.get_attribute("onclick") or "")
                            promo_url, category = cat_url, category_name
                            if len(ids) >= 2:
                                promo_url = f"https://www.itau.com.py/beneficios2/Detalle?b={ids[0]}&c={ids[1]}"
                                if promo_url in seen:
                                    continue
                                seen.add(promo_url)
                                try:
                                    det = self.parse_detail(page.request.get(promo_url, timeout=15_000).text())
                                    desc = "\n\n".join(x for x in (desc, det.get("desc")) if x)  # resumen de la tarjeta + detalle
                                    category = det.get("category") or category
                                except Exception as exc:
                                    print(f"    [Itaú] detalle {promo_url}: {exc}")

                            promos.append(self.make_promo(
                                title=title,
                                desc=desc or None,
                                img=img_url,
                                href=promo_url,
                                category=category,
                            ))
                        except Exception:
                            continue

                except Exception as exc:
                    print(f"    [Itaú] {cat_url} error: {exc}")
                    continue

        return promos


# ══════════════════════════════════════════════════════════════════
#  CONTINENTAL  ·  https://www.bancontinental.com.py/#/club-continental/comercios
#  Angular SPA — requires Playwright
# ══════════════════════════════════════════════════════════════════
class ContinentalScraper(ScraperBase):
    bank_id            = "continental"
    bank_name          = "Banco Continental"
    bank_url           = "https://www.bancontinental.com.py/#/club-continental/comercios"
    bank_color         = "#3B82F6"
    bank_short         = "Continental"
    requires_playwright = True

    _api_candidates = [
        "https://www.bancontinental.com.py/api/club-continental/comercios",
        "https://www.bancontinental.com.py/api/v1/comercios",
        "https://www.bancontinental.com.py/api/beneficios",
    ]

    def scrape_api(self) -> list[dict]:
        for url in self._api_candidates:
            try:
                data  = self.fetch_json(url, timeout=10)
                promos = self._parse_continental_items(self._unwrap_api_response(data))
                if promos:
                    return promos
            except Exception:
                continue
        raise NotImplementedError("No Continental API found")

    def scrape_html(self) -> list[dict]:
        raise NotImplementedError("Continental is an Angular SPA")

    def scrape_playwright(self) -> list[dict]:
        with self.open_playwright_page(intercept_json=True) as (page, responses):
            page.goto(self.bank_url, wait_until="domcontentloaded", timeout=45_000)
            page.wait_for_timeout(8_000)

            promos = self._parse_continental_responses(responses)

            if not promos:
                html = page.content()
                self._save_html_sample(html, "playwright")
                promos = self._parse_common(BeautifulSoup(html, "html.parser"))

        return promos

    def _parse_continental_responses(self, api_responses: list[dict]) -> list[dict]:
        """Route each captured XHR response through the nested-aware parser."""
        promos: list[dict] = []
        for resp in api_responses:
            items = self._unwrap_api_response(resp["data"])
            promos.extend(self._parse_continental_items(items))
        return promos

    def _parse_continental_items(self, items: list) -> list[dict]:
        """
        Handle Continental's two possible API shapes:

        Nested  →  [{nombre: "Salud", comercios: [{nombre: "Farmacenter", ...}]}]
        Flat    →  [{nombre: "Farmacenter", descuento: "20%", ...}]

        Category-header objects in flat lists are filtered out: they have a title
        that matches a known category label AND no discount / validity info.
        """
        promos: list[dict] = []

        for item in items:
            if not isinstance(item, dict):
                continue

            # ── Nested: item is a category container ─────────────────────
            sub = (
                item.get("comercios") or
                item.get("establecimientos") or
                item.get("negocios") or
                item.get("items") or
                []
            )
            if sub:
                cat_name_raw = item.get("nombre") or item.get("name") or None
                # cat_name may be a dict itself — unwrap
                if isinstance(cat_name_raw, dict):
                    cat_name = cat_name_raw.get("nombre") or cat_name_raw.get("name")
                else:
                    cat_name = cat_name_raw
                for commerce in sub:
                    if not isinstance(commerce, dict):
                        continue
                    title, desc, img, href, _ = self._extract_item_fields(commerce)
                    if not title or len(title) <= 2:
                        continue
                    promos.append(self.make_promo(
                        title=title, desc=desc, img=img, href=href, category=cat_name
                    ))
                continue  # handled as category — don't fall through

            # ── Flat: item is a direct commerce entry ─────────────────────
            title, desc, img, href, category = self._extract_item_fields(item)
            if not title or len(title) <= 2:
                continue

            # Discard items that look like category headers:
            # they have a short generic name and no payload beyond an image.
            has_payload = bool(desc or href)
            is_header   = not has_payload and len(title) <= 30 and not any(
                item.get(k) for k in ("descuento", "discount", "cuotas",
                                      "beneficio", "vigencia", "validez")
            )
            if is_header:
                continue

            promos.append(self.make_promo(
                title=title, desc=desc, img=img, href=href, category=category
            ))

        return promos


# ══════════════════════════════════════════════════════════════════
#  PERSONAL PAY  ·  https://www.personalpay.com.py/beneficios
#  SPA + Cloudflare protection — requires Playwright
# ══════════════════════════════════════════════════════════════════
class PersonalPayScraper(ScraperBase):
    bank_id            = "personalpay"
    bank_name          = "Personal Pay"
    bank_url           = "https://www.personalpay.com.py/beneficios"
    bank_color         = "#8B5CF6"
    bank_short         = "PersonalPay"
    requires_playwright = True

    _api_candidates = [
        "https://www.personalpay.com.py/api/beneficios",
        "https://www.personalpay.com.py/api/v1/beneficios",
    ]

    # PersonalPay's API (and sometimes DOM) appends day-of-week labels directly
    # to the title string with no separator, e.g.:
    #   "50% más de contenido en Packs de NavegaciónTODOS LOS DÍAS"
    # This pattern strips those suffixes so titles are clean.
    import re as _re
    _RE_PP_DAYS = _re.compile(
        r'(TODOS\s+LOS\s+D[IÍ]AS?|LUNES\s+A\s+JUEVES?|LUNES\s+A\s+VIERNES?|' +
        r'S[AÁ]BADOS?\s+Y\s+DOMINGOS?|FINES?\s+DE\s+SEMANA|LUNES|MARTES|' +
        r'MI[EÉ]RCOLES|JUEVES|VIERNES)\s*$',
        _re.IGNORECASE,
    )

    @classmethod
    def _clean_pp_title(cls, title: str) -> str:
        return cls._RE_PP_DAYS.sub('', title).strip()

    DETAIL_JSON = "https://www.personal.com.py/data/pay-beneficios/beneficios.json"

    def scrape(self) -> list[dict]:
        # El listado solo trae "20% de descuento"; comercio y condiciones están en beneficios.json,
        # bajo la clave data-benefit de cada /pay/<slug>.html
        promos = [p for p in super().scrape() if '/pay/' in (p.get('href') or '')]  # fuera redes sociales
        try:
            data = self.fetch_json(self.DETAIL_JSON, timeout=20).get('beneficios', {})
        except Exception as exc:
            print(f"[PersonalPay] {self.DETAIL_JSON}: {exc}")
            data = {}
        for p in promos:
            try:
                html = self.fetch_html(p['href'], timeout=15)
                key = (re.search(r'data-benefit="([^"]+)"', html) or [None, None])[1]
                crumb = re.findall(r'<li>([^<]{2,60})</li>', html)
                p.update(self.parse_detail(data.get(key) or {}, self._RE_PP_DAYS.sub(lambda m: ' · ' + m.group(0).capitalize(), p['title']), crumb[-1].strip() if crumb else ''))
            except Exception as exc:
                print(f"[PersonalPay] {p['href']}: {exc}")
        return promos

    @staticmethod
    def parse_detail(b: dict, offer: str, fallback_name: str = '') -> dict:
        txt = lambda h: re.sub(r'\s+', ' ', BeautifulSoup(str(h), 'html.parser').get_text(' ')).strip(' -\t')
        txt = lambda h, _t=txt: re.sub(r'\s+([,.:;])', r'\1', _t(h))
        lines = []
        for sec in b.get('secciones') or []:
            lines.append(f"\n{txt(sec.get('titulo', ''))}:")
            if sec.get('parrafo'):
                lines.append(f"- {txt(sec['parrafo'])}")
            for it in sec.get('lista') or []:
                for x in (it.get('sublista', []) if isinstance(it, dict) else [it]):
                    lines.append(f"- {txt(x)}")
        out = {}
        if lines:
            out['desc'] = f"{offer.rstrip('.')}.\n" + '\n'.join(lines).strip()
        name = re.sub(r'^\s*Promoci[oó]n(es)?\s+', '', b.get('nombre') or '', flags=re.I).strip() or fallback_name
        if name:
            out['title'] = name
        return out

    def scrape_api(self) -> list[dict]:
        for url in self._api_candidates:
            try:
                data  = self.fetch_json(url, timeout=10)
                items = self._unwrap_api_response(data)
                promos = self._parse_api_items(items, title_cleaner=self._clean_pp_title)
                if promos:
                    return promos
            except Exception:
                continue
        raise NotImplementedError("No PersonalPay API found")

    def scrape_html(self) -> list[dict]:
        html = self.fetch_html()
        self._save_html_sample(html, "html")
        if "cloudflare" in html.lower() or "challenge" in html.lower():
            raise RuntimeError("Cloudflare protection detected")
        return self._parse_common(BeautifulSoup(html, "html.parser"))

    def scrape_playwright(self) -> list[dict]:
        url_kws = ["beneficio", "promo", "descuento"]
        with self.open_playwright_page(intercept_json=True, url_keywords=url_kws) as (page, responses):
            page.goto(self.bank_url, wait_until="domcontentloaded", timeout=45_000)
            page.wait_for_timeout(10_000)   # Extra time for Cloudflare JS challenge

            promos = self._promos_from_intercepted(
                responses, title_cleaner=self._clean_pp_title
            )

            if not promos:
                html = page.content()
                self._save_html_sample(html, "playwright")
                if "challenge" in html.lower() and len(html) < 5_000:
                    raise RuntimeError("Cloudflare challenge not bypassed")
                promos = self._parse_common(BeautifulSoup(html, "html.parser"))

        return promos

"""
BASA alianzas PDF parser + content-hash cache.

Two responsibilities
--------------------
1. **Parse** a BASA Bases y Condiciones PDF into structured fields
   (validity, discount, days, installments, desc).

2. **Cache** parsed results keyed by URL + MD5 of the PDF bytes, so
   unchanged PDFs are never re-downloaded or re-parsed on subsequent runs.
   Only PDFs whose content actually changed on the server are processed.

Cache file
----------
reports/basa/pdf_cache.json
Schema:
  {
    "<pdf_url>": {
      "hash":       "<md5 hex>",
      "fetched_at": "<ISO datetime>",
      "parsed": {
        "desc":             "<str | null>",
        "validity":         "<str | null>",
        "discount_percent": <int | null>,
        "days":             ["Lunes", "Viernes", ...] | ["Todos"] | [],
        "installments":     <int | null>,   // 0 = sin interés
      }
    }
  }

How to use
----------
::

    from scraper_modules.basa_pdf import BASAPDFParser, PDFCache

    cache  = PDFCache()
    parser = BASAPDFParser()

    pdf_bytes = ...                          # raw bytes fetched via Playwright
    url       = "https://bancobasa.com.py/..."

    if cache.needs_parse(url, pdf_bytes):
        parsed = parser.parse(pdf_bytes, commerce_name="Avenida Autocentro")
        cache.store(url, pdf_bytes, parsed)
    else:
        parsed = cache.get(url)             # use cached result — no re-parse

    cache.save()                            # flush to disk (no-op if nothing changed)
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import unicodedata
from datetime import datetime
from pathlib import Path

try:
    import pdfplumber
    HAS_PDFPLUMBER = True
except ImportError:
    HAS_PDFPLUMBER = False

# ── Pre-compiled patterns ──────────────────────────────────────────
# The BASA PDF structure is consistent across alianzas T&C documents:
#   • A header with the commerce name and "BASA" branding
#   • A "VIGENCIA" / "VÁLIDO" section with date range
#   • A benefit line: "X% de descuento" or "X cuotas sin interés"
#   • Days: "Lunes a Viernes", "Todos los días", etc.
#   • Card types: "Visa y Mastercard de crédito BASA"
#
# Adjust the patterns below if you encounter PDFs that don't match.

_RE_VIGENCIA = re.compile(
    r'(?:vigencia|v[aá]lid[ao](?:\s+(?:del?|desde|hasta))?|per[ií]odo)'
    r'[:\s]+(.{5,80}?)(?:\n|$)',
    re.IGNORECASE,
)
_RE_DATE_RANGE = re.compile(
    r'del?\s+\d{1,2}(?:\s+de\s+\w+)?\s+al\s+\d{1,2}\s+de\s+\w+(?:\s+de\s+\d{4})?',
    re.IGNORECASE,
)
_RE_DESCUENTO = re.compile(
    r'(\d+(?:[.,]\d+)?)\s*%\s*(?:de\s+)?(?:descuento|dto\.?|off)',
    re.IGNORECASE,
)
_RE_PERCENT_BARE = re.compile(r'(\d+(?:[.,]\d+)?)\s*%')   # fallback
_RE_CUOTAS = re.compile(
    r'(\d+)\s*cuotas?\s*(?:sin\s*inter[eé]s|0\s*%|a\s*tasa\s*0)?',
    re.IGNORECASE,
)

_DAY_ORDER = ["Todos", "Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
_DAY_NAMES_ES = {
    "lunes": "Lunes", "martes": "Martes",
    "mi[eé]rcoles": "Miércoles", "jueves": "Jueves",
    "viernes": "Viernes", "s[aá]bado": "Sábado", "domingo": "Domingo",
}

# Words that appear in every BASA PDF — not useful in the desc
_BOILERPLATE_FRAGMENTS = frozenset({
    "banco basa", "basa s.a.", "basa s. a.",
    "bases y condiciones", "bases  y  condiciones",
    "términos y condiciones", "terminos y condiciones",
    "ruc", "inscripto en el registro",
})


# ══════════════════════════════════════════════════════════════════
#  PDF Parser
# ══════════════════════════════════════════════════════════════════

class BASAPDFParser:
    """
    Parse a single BASA alianzas PDF into structured fields.

    Usage::

        parser = BASAPDFParser()
        result = parser.parse(pdf_bytes, "Avenida Autocentro")
        # → {"desc": "...", "validity": "...", "discount_percent": 20, ...}
    """

    def parse(self, pdf_bytes: bytes, commerce_name: str) -> dict:
        """
        Extract structured fields from a BASA T&C PDF.

        Parameters
        ----------
        pdf_bytes:      Raw bytes of the PDF file.
        commerce_name:  Commerce name used to filter boilerplate lines.

        Returns
        -------
        dict with keys: desc, validity, discount_percent, days,
                        installments, raw_text.
        """
        try:
            full_text = self._extract_text(pdf_bytes)
        except Exception as exc:
            return {
                "desc": None, "validity": None,
                "discount_percent": None, "days": [],
                "installments": None, "raw_text": f"PARSE ERROR: {exc}",
                "affiliated_stores": [], "card_limits": [], "conditions": [],
                "reimbursement_time": None,
            }

        discount, benefit_str = self._extract_discount_and_benefit(full_text)
        installments = self._extract_installments(full_text)
        validity    = self._extract_validity(full_text)
        days        = self._extract_days(full_text, validity)
        cards       = self._extract_cards(full_text)
        affiliated_stores = self._extract_affiliated_stores(full_text)
        card_limits = self._extract_card_limits(full_text)
        conditions = self._extract_conditions(full_text)
        reimbursement_time = self._extract_reimbursement_time(full_text)

        sections = self._benefit_sections(full_text)
        if len(sections) > 1:
            days = sorted({d for *_, ds in sections for d in ds}, key=_DAY_ORDER.index)
            if "Todos" in days:
                days = ["Todos"]
        desc = self._build_desc(
            discount_str=benefit_str,
            installments=installments,
            validity=validity,
            days=days,
            cards=cards,
            fallback_text=full_text,
            commerce_name=commerce_name,
        )

        if len(sections) > 1:
            # Cada tarjeta con su % y sus días (ej. Oro todos los días, el resto solo viernes)
            desc = "\n".join(f"{card}: {pct} · {vig}" for card, pct, vig, _ in sections)
        return {
            "desc":             desc,
            "validity":         validity,
            "discount_percent": discount,
            "days":             days,
            "installments":      installments,
            "affiliated_stores": affiliated_stores,
            "card_limits":       card_limits,
            "conditions":        conditions,
            "reimbursement_time": reimbursement_time,
            "raw_text":          full_text[:4000],  # first 4 k chars for debugging
        }

    # ── Text extraction ──────────────────────────────────────────
    def _extract_text(self, pdf_bytes: bytes) -> str:
        if not HAS_PDFPLUMBER:
            raise RuntimeError(
                "pdfplumber not installed — run: pip install pdfplumber"
            )
        pages: list[str] = []
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            for page in pdf.pages:
                text = page.extract_text(x_tolerance=2, y_tolerance=4)
                if text:
                    pages.append(text.strip())
        return "\n".join(pages)

    # ── Field extractors ─────────────────────────────────────────
    def _extract_validity(self, text: str) -> str | None:
        # Try labelled line first
        m = _RE_VIGENCIA.search(text)
        if m:
            return self._normalise_validity(m.group(1).strip())
        # Fallback: bare "del … al …" range anywhere in text
        m2 = _RE_DATE_RANGE.search(text)
        return self._normalise_validity(m2.group(0).strip()) if m2 else None

    @staticmethod
    def _normalise_validity(value: str) -> str:
        """Expandir rangos como 'del 11 al 13 de diciembre del 2026'."""
        value = re.sub(r"\s+", " ", value).strip().rstrip(".")
        months = (
            "enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
            "septiembre|setiembre|octubre|noviembre|diciembre"
        )
        match = re.search(
            rf"del?\s+(\d{{1,2}})\s+al\s+(\d{{1,2}})\s+de\s+({months})"
            rf"\s+(?:de|del)\s+(\d{{4}})",
            value,
            re.IGNORECASE,
        )
        if not match:
            return value[0].upper() + value[1:] if value else value
        start, end, month, year = match.groups()
        return f"Del {start} de {month.lower()} de {year} al {end} de {month.lower()} de {year}"

    def _extract_discount_and_benefit(self, text: str) -> tuple[int | None, str | None]:
        matches = _RE_DESCUENTO.findall(text)
        if not matches:
            matches = _RE_PERCENT_BARE.findall(text)
        if not matches:
            return None, None
        try:
            values = []
            for v in matches:
                val = int(float(v.replace(",", ".")))
                if 0 < val < 100:
                    values.append(val)
            if not values:
                return None, None
            benefit_type = "reintegro" if "reintegro" in text.lower() else "descuento"
            unique_values = sorted(list(set(values)))
            if len(unique_values) > 1:
                benefit_str = " / ".join(f"{v}%" for v in unique_values) + f" de {benefit_type}"
                discount = unique_values[-1]
            else:
                discount = unique_values[0]
                benefit_str = f"{discount}% de {benefit_type}"
            return discount, benefit_str
        except Exception:
            return None, None

    def _extract_installments(self, text: str) -> int | None:
        m2 = re.search(r'cuotas\s+sin\s+inter[eé]s(?:es)?\W{0,20}hasta\s+(\d{1,2})', text, re.I)
        if m2:
            return int(m2.group(1))
        m = _RE_CUOTAS.search(text)
        if not m:
            return None
        n = int(m.group(1))
        full = m.group(0).lower()
        # Encode "sin interés" as 0 (convention used in the rest of the scraper)
        return 0 if ("sin inter" in full or "0%" in full or "tasa 0" in full) else n

    def _extract_days(self, text: str, validity: str | None) -> list[str]:
        if validity:
            val_lower = validity.lower()
            if "todos los día" in val_lower or "todos los dia" in val_lower:
                return ["Todos"]
            found_in_val = []
            for pattern, canonical in _DAY_NAMES_ES.items():
                if re.search(pattern, val_lower):
                    found_in_val.append(canonical)
            if found_in_val:
                order = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
                return sorted(found_in_val, key=lambda d: order.index(d) if d in order else 99)
            if "del" in val_lower and "al" in val_lower:
                return ["Todos"]
            if "desde" in val_lower and "hasta" in val_lower:
                return ["Todos"]
            if _RE_DATE_RANGE.search(val_lower):
                return ["Todos"]

        clean_text = re.sub(r'[\w\-%%]+.pdf', '', text, flags=re.IGNORECASE)
        lower = clean_text.lower()
        if re.search(r'todos\s+los\s+d[ií]as?', lower):
            return ["Todos"]
        found: list[str] = []
        for pattern, canonical in _DAY_NAMES_ES.items():
            if re.search(pattern, lower) and canonical not in found:
                found.append(canonical)
        if found:
            order = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
            return sorted(found, key=lambda d: order.index(d) if d in order else 99)
        return ["Todos"]

    @staticmethod
    def _canonical_store_name(value: str) -> str:
        """Normalizar variantes y duplicados evidentes del listado de shoppings."""
        value = re.sub(r"\s+", " ", value).strip(" \t\r\n .;:")
        value = re.sub(r"\s*/\s*", " ", value)
        key = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
        key = re.sub(r"[^a-z0-9]+", " ", key.lower()).strip()
        aliases = {
            "shopping multiplaza multiplza": "Shopping Multiplaza",
            "shopping multiplaza": "Shopping Multiplaza",
            "fuente shopping": "Shopping Fuente",
            "shopping fuente": "Shopping Fuente",
            "shopping villa morra": "Villa Morra Shopping",
            "villa morra shopping": "Villa Morra Shopping",
            "shopping del sol": "Shopping del Sol",
            "shopping mariano": "Shopping Mariano",
            "shopping mariscal lopez": "Shopping Mariscal López",
            "shopping paseo la galeria": "Shopping Paseo La Galería",
            "shopping pinedo": "Pinedo Shopping",
            "shopping san lorenzo": "Shopping San Lorenzo",
            "shopping america": "Shopping América",
            "shopping costanera": "Shopping Costanera",
            "shopping dubai": "Shopping Dubai",
            "shopping la rural": "Shopping La Rural",
            "shopping lago": "Shopping Lago",
            "shopping miller": "Shopping Miller",
            "shopping paris": "Shopping París",
            "shopping transchaco": "Shopping Transchaco",
            "d shopping": "D Shopping",
            "distrito perseverancia": "Distrito Perseverancia",
            "mall excelsior": "Mall Excelsior",
            "paseo 1811": "Paseo 1811",
            "century plaza": "Century Plaza",
            "paseo via allegra": "Paseo Vía Allegra",
            "paseo alameda": "Paseo Alameda",
            "plaza madero": "Plaza Madero",
            "plaza norte": "Plaza Norte",
            "estacion los jardines": "Estación Los Jardines",
        }
        return aliases.get(key, value.title())

    def _extract_affiliated_stores(self, text: str) -> list[str]:
        """Extraer listas con viñetas bajo 'Shoppings/Locales/Comercios adheridos'."""
        lines = text.splitlines()
        start = None
        for index, line in enumerate(lines):
            if re.search(
                r"\b(?:shoppings?|centros\s+comerciales?|locales|comercios)\s+adheridos\b",
                line,
                re.IGNORECASE,
            ):
                start = index + 1
                break
        if start is None:
            return []

        stores: list[str] = []
        seen: set[str] = set()
        for line in lines[start:]:
            current = line.strip()
            if not current:
                continue

            # El extractor PDF puede pegar el último shopping con el siguiente título.
            split_at = re.search(
                r"\s*\d+\s*[-.)]\s*(?:beneficios?|tarjetas\s+adheridas|tope\s+de\s+compra|condiciones)\b",
                current,
                re.IGNORECASE,
            )
            if split_at:
                current = current[:split_at.start()].strip()

            if re.match(
                r"^\s*\d+\s*[-.)]\s*(?:beneficios?|tarjetas\s+adheridas|tope|condiciones)\b",
                line,
                re.IGNORECASE,
            ):
                break

            # Solo aceptar entradas con viñeta: evita capturar texto contractual como locales.
            parts = re.split(r"[•▪■●]\s*", current)
            candidates = [part.strip(" \t\r\n-–.;") for part in parts[1:] if part.strip()]
            for candidate in candidates:
                candidate = re.sub(r"\s+", " ", candidate).strip()
                if len(candidate) < 3:
                    continue
                canonical = self._canonical_store_name(candidate)
                key = unicodedata.normalize("NFKD", canonical).encode("ascii", "ignore").decode().lower()
                key = re.sub(r"[^a-z0-9]", "", key)
                if key and key not in seen:
                    seen.add(key)
                    stores.append(canonical)

            if split_at:
                break
        return stores

    def _extract_card_limits(self, text: str) -> list[dict]:
        """Topes monetarios asociados a cada tarjeta."""
        limits = []
        pattern = re.compile(
            r"(Master\s*Card\s*(?:Black|Oro))\s*:\s*(?:GS\.?|₲)\s*([\d.,]+)",
            re.IGNORECASE,
        )
        for match in pattern.finditer(text):
            amount = int(re.sub(r"\D", "", match.group(2)) or "0")
            if amount:
                card = re.sub(r"\s+", " ", match.group(1)).title()
                limits.append({"card": card, "limit": amount, "currency": "PYG"})
        return limits

    def _extract_conditions(self, text: str) -> list[str]:
        """Extraer condiciones operativas; omitir las cláusulas legales generales."""
        lines = text.splitlines()
        start = next(
            (i for i, line in enumerate(lines) if re.search(r"^\s*condiciones\s*:", line, re.IGNORECASE)),
            None,
        )
        if start is None:
            return []

        conditions: list[str] = []
        for line in lines[start + 1:]:
            current = line.strip()
            if not current:
                continue
            numbered = re.match(r"^(\d+)\s*[-.)]\s*(.+)$", current)
            if numbered:
                number, content = int(numbered.group(1)), numbered.group(2).strip()
                if number >= 3:
                    break
                if content:
                    conditions.append(content)
                continue
            bullet = re.match(r"^[-–•▪]\s*(.+)$", current)
            if bullet:
                conditions.append(bullet.group(1).strip())
            elif conditions:
                conditions[-1] += " " + current
        return [re.sub(r"\s+", " ", item).strip() for item in conditions if item.strip()]

    def _extract_reimbursement_time(self, text: str) -> str | None:
        clean = re.sub(r"\s+", " ", text)
        match = re.search(
            r"reintegros?.{0,120}?acreditad[oa]s?.{0,40}?en un plazo de\s+([^,.;]+)",
            clean,
            re.IGNORECASE,
        )
        return match.group(1).strip() if match else None

    def _benefit_sections(self, text: str) -> list[tuple[str, str, str, list[str]]]:
        """Un bloque por "Vigencia:": (tarjeta, %, vigencia, días). Vacío si hay uno solo."""
        out, start = [], 0
        for m in re.finditer(r'vigencia\s*:\s*([^\n]{5,120})', text, re.I):
            chunk = text[start:m.start()]
            start = m.end()
            head = re.findall(r'beneficios?\s+(?:con\s+(?:la\s+)?|para\s+(?:las?\s+)?)?([^:\n]{3,60}):', chunk, re.I)
            pcts = sorted({int(x) for x in re.findall(r'(\d{1,2})\s*%', chunk)})
            vig = m.group(1).strip().rstrip('.')
            card = head[-1].strip() if head else 'Tarjetas'
            card = re.sub(r'^(todas\s+las\s+)?dem[aá]s\s+tarjetas.*', 'Demás tarjetas', card, flags=re.I)
            pct = ' / '.join(f'{x}%' for x in pcts) or 'cuotas'
            out.append((card, pct, vig, self._extract_days(vig, vig)))
        return out if len(out) > 1 else []

    def _extract_cards(self, text: str) -> str | None:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        brand_terms = ["clásica", "clasica", "oro", "black", "signature", "afinidad", "tarjeta b!", "b!", "prepaga", "empresarial", "pymes"]
        line_scores = []
        for idx, line in enumerate(lines):
            lower = line.lower()
            score = sum(1 for term in brand_terms if term in lower)
            if "visa" in lower: score += 1
            if "mastercard" in lower or "mc " in lower: score += 1
            line_scores.append((idx, score))
            
        blocks = []
        current_block = []
        for idx, score in line_scores:
            if score > 0 or (current_block and any(term in lines[idx].lower() for term in ["tarjeta", "pagos", "adheridas", "exclusivamente", "seleccionadas", "a continuación"])):
                current_block.append((idx, score))
            else:
                if current_block:
                    blocks.append(current_block)
                    current_block = []
        if current_block:
            blocks.append(current_block)
            
        if not blocks:
            return None
            
        block_scores = []
        for block in blocks:
            total_score = sum(score for idx, score in block)
            block_text = " ".join(lines[idx] for idx, _ in block).lower()
            if "adheridas" in block_text or "seleccionadas" in block_text or "aplica" in block_text:
                total_score += 5
            block_scores.append((block, total_score))
            
        best_block = max(block_scores, key=lambda x: x[1])[0]
        indices = [idx for idx, _ in best_block]
        full_text = " ".join(lines[idx] for idx in indices)
        
        clean_text = full_text
        prefix_patterns = [
            r'^.*tarjetas\s+adheridas\s*:\s*',
            r'^.*tarjetas\s+seleccionadas\s*:\s*',
            r'^.*pagos\s+realizados\s+con\s+tarjetas\s+de\s+cr[eé]dito\s+seleccionadas\s+citadas\s+a\s+continuaci[oó]n\s*:\s*',
            r'^.*tarjetas\s+de\s+cr[eé]dito\s+seleccionadas\s*:\s*',
            r'^.*tarjetas\s+adheridas\s*',
            r'^.*tarjetas\s+seleccionadas\s*'
        ]
        for pattern in prefix_patterns:
            m = re.search(pattern, clean_text, re.IGNORECASE)
            if m:
                clean_text = clean_text[m.end():]
                break
                
        clean_text = re.sub(r'[\s.,▪\-;]+$', '', clean_text).strip()
        return clean_text

    # ── Description builder ──────────────────────────────────────
    def _build_desc(
        self,
        discount_str: str | None,
        installments: int | None,
        validity: str | None,
        days: list[str],
        cards: str | None,
        fallback_text: str,
        commerce_name: str,
    ) -> str | None:
        """
        Build a concise, display-ready description.

        Priority: structured fields → cleaned full text.
        """
        parts: list[str] = []

        # Benefit line
        if discount_str:
            parts.append(discount_str)
        if installments is not None:
            cuota_str = "sin interés" if installments == 0 else f"{installments} cuotas"
            parts.append("Cuotas sin interés" if installments == 0 else f"Hasta {installments} cuotas sin intereses")

        # Conditions
        if cards:
            parts.append(f"Tarjetas: {cards}")
        if days:
            days_str = "Todos los días" if days == ["Todos"] else " / ".join(days)
            parts.append(f"Días: {days_str}")
        if validity:
            parts.append(f"Vigencia: {validity}")

        if parts:
            return "\n".join(parts)

        # Fallback: return the most informative lines from the raw text
        return self._clean_text(fallback_text, commerce_name) or None

    def _clean_text(self, text: str, commerce_name: str) -> str:
        """Strip boilerplate lines and return a compact version of the text."""
        skip_fragments = _BOILERPLATE_FRAGMENTS | {commerce_name.lower()}
        kept: list[str] = []
        for line in text.splitlines():
            s = line.strip()
            if not s or len(s) < 6:
                continue
            if any(frag in s.lower() for frag in skip_fragments):
                continue
            kept.append(s)
            if len(kept) >= 25:
                break
        return "\n".join(kept)


# ══════════════════════════════════════════════════════════════════
#  Content-hash cache
# ══════════════════════════════════════════════════════════════════

class PDFCache:
    """
    Persist parsed PDF results keyed by (URL, content MD5).

    On each scraper run the decision tree is:

    URL not in cache
        → download + parse → store → continue

    URL in cache AND MD5 of downloaded bytes matches stored hash
        → use cached result (no pdfplumber call, no regex, no disk write)

    URL in cache BUT MD5 differs (PDF changed on server)
        → re-parse → update cache entry → continue

    ``save()`` is a no-op if nothing changed, so it is safe to call
    unconditionally at the end of every scraper run.
    """

    PARSER_VERSION = 2

    def __init__(self, cache_path: Path = Path("reports/basa/pdf_cache.json")):
        self.path   = cache_path
        self._data: dict[str, dict] = self._load()
        self._dirty = False

    # ── Public API ──────────────────────────────────────────────────

    def needs_parse(self, url: str, pdf_bytes: bytes) -> bool:
        """Return True if this URL is new or its PDF content changed."""
        entry = self._data.get(url)
        if entry is None:
            return True
        return (
            entry.get("parser_version") != self.PARSER_VERSION
            or entry.get("hash") != self._md5(pdf_bytes)
        )

    def get(self, url: str) -> dict | None:
        """Return the cached parsed dict, or None if not cached."""
        entry = self._data.get(url)
        return entry.get("parsed") if entry else None

    def store(self, url: str, pdf_bytes: bytes, parsed: dict) -> None:
        """Store a newly parsed result and mark the cache dirty."""
        self._data[url] = {
            "parser_version": self.PARSER_VERSION,
            "hash":       self._md5(pdf_bytes),
            "fetched_at": datetime.now().isoformat(),
            "parsed":     parsed,
        }
        self._dirty = True

    def save(self) -> None:
        """Flush to disk only if something changed since last load/save."""
        if not self._dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self._data, ensure_ascii=False, indent=2))
        self._dirty = False

    def stats(self) -> dict:
        return {
            "total_entries": len(self._data),
            "cache_path":    str(self.path),
        }

    # ── Internal ────────────────────────────────────────────────────

    def _load(self) -> dict:
        if self.path.exists():
            try:
                return json.loads(self.path.read_text())
            except Exception:
                return {}
        return {}

    @staticmethod
    def _md5(data: bytes) -> str:
        return hashlib.md5(data).hexdigest()

# Hoy con Tarjeta

Junta en un solo buscador las promociones, reintegros y cuotas sin intereses de GNB, Itaú, BASA, Continental, Personal Pay y eClub.

**[Abrir la web](https://yosoymitxel.github.io/promociones-tarjetas-bancos-paraguay-py/)** · [APK para Android](https://github.com/yosoymitxel/promociones-tarjetas-bancos-paraguay-py/releases/latest/download/promos.apk)

![Buscador de promociones con filtros](https://raw.githubusercontent.com/yosoymitxel/yosoymitxel/main/capturas/promos.webp)

## Qué tiene

- Filtros por entidad, rubro, descuento, día, cuotas y vigencia.
- Calendario con los días en que aplica cada promo.
- Mapa de comercios sobre OpenStreetMap.
- Todas las promos en [promos.json](https://yosoymitxel.github.io/promociones-tarjetas-bancos-paraguay-py/promos.json), para usarlas en otra app.

Se actualiza todos los días. Antes de pagar, mirá las condiciones en la página del banco.

## Correrlo en tu máquina

Necesita Python 3.10 o superior.

```bash
git clone https://github.com/yosoymitxel/promociones-tarjetas-bancos-paraguay-py
cd promociones-tarjetas-bancos-paraguay-py
pip install httpx beautifulsoup4 playwright pdfplumber
playwright install chromium
python main.py
```

Genera `promos.json` e `index.html`. Con `python main.py --skip-playwright` saltea los bancos que necesitan un navegador y termina antes.

## Con qué está hecho

Python para leer los sitios: pide el JSON cuando el banco lo tiene, analiza el HTML cuando no, y abre Playwright solo si la página lo exige. La web es un único HTML con React, Tailwind y Leaflet.

Cada banco es una clase en `scraper_modules/scrapers.py`. Descuentos, cuotas y fechas se deducen del texto en `analysis.py`. Más detalle en [docs/desarrollo.md](docs/desarrollo.md).

# Detalle técnico

## Calendario y mapa

El calendario usa las fechas interpretables de vigencia y respeta los días de aplicación. Las promociones sin fecha identificable no se asignan a días arbitrarios.

El mapa usa Leaflet y mosaicos estándar de OpenStreetMap. No se geocodifica automáticamente el catálogo completo: el usuario busca un nombre que exista exactamente como comercio en las promociones y sólo se muestran resultados identificados con ese mismo nombre dentro de Paraguay. La caché del navegador dura 30 días. Los mosaicos y las búsquedas están sujetos a las [condiciones de uso de OpenStreetMap](https://operations.osmfoundation.org/policies/tiles/) y [Nominatim](https://operations.osmfoundation.org/policies/nominatim/); la atribución se muestra dentro del mapa.

## Estructura

```text
├── main.py                   # Orquestador principal (ejecuta todo el pipeline)
├── analysis.py               # Lógica de enriquecimiento de datos (Regex de descuentos, cuotas, fechas)
├── viewer_template.html      # Plantilla base (React + Tailwind) para el dashboard
├── pyproject.toml            # Dependencias de Python
└── scraper_modules/
    ├── base.py               # Clase ScraperBase con lógica de deduplicación (MD5) y fallbacks
    └── scrapers.py           # Implementaciones individuales por entidad bancaria
```

## Ecosistema

Cuatro apps enlazadas entre sí (botón de apps arriba a la derecha en cada una, definido en `Web-scrapping/apps.js`):

| App | Para qué | Enlaces que recibe |
|---|---|---|
| [Mbovypa](https://yosoymitxel.github.io/Web-scrapping/) | Precios en tiendas, seguimiento, juegos, cartelera | `?q=producto#compras`, `?area=promos&local=X#compras` |
| [Compra](https://yosoymitxel.github.io/calculadora-para-descuentos/) | Lista y calculadora con descuentos | `?producto=&precio=&cant=&lugar=#calculadora` |
| [Promos](https://yosoymitxel.github.io/promociones-tarjetas-bancos-paraguay-py/) | Descuentos con tarjeta por banco | `?q=local`, `#p=id` |
| [Cines](https://yosoymitxel.github.io/cines.com.py/) | Cartelera, salas y horarios | `/pelicula/slug/`, `/cine/slug/` |

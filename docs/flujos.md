# Promos PI: flujos (24/12/2026)

**Objetivo:** saber qué descuento tengo con mis tarjetas, en qué local y qué día.

| Tarea | Qué ve | Qué toca | Esperado | Error posible |
|---|---|---|---|---|
| Elegir mis bancos | Un botón por banco | Uno o varios | Solo esas promos, y quedan guardados | Ninguno: se ven todas |
| Buscar un local | Buscador y resultados | Escribe | Más relacionadas primero | "Sin resultados" con Limpiar filtros |
| Ver el detalle | Días, tope, cuotas, bases | Tarjeta | Se abre encima; atrás la cierra | "Esa promoción ya no está" |
| Ver qué hay un día | Calendario | Un día | Promos de ese día | "No hay promociones para esta fecha" |
| Ver qué hay cerca | Mapa | Usar mi ubicación | Ordenadas por distancia | Sin permiso: marcar en el mapa |

No tiene registro ni ingreso: el seguimiento de locales vive en el Panel.

## Auditoría (navegador, 500×900 y 1440×900)

| Hallazgo | Severidad | Estado |
|---|---|---|
| Atrás con un detalle abierto sacaba del sitio | Crítica | Arreglado |
| Recargar o compartir perdía banco, día y demás filtros | Alta | Arreglado |
| Un solo banco a la vez, sin recordar los propios | Alta | Arreglado |
| Si fallaba el CDN o la red, pantalla vacía | Alta | Arreglado: aviso y Reintentar |
| Enlace a una promo vencida: no decía nada | Media | Arreglado |
| Tarjetas sin acceso por teclado; detalle sin foco | Media | Arreglado |
| "Y actualizada para" salía como vigencia (4 promos) | Media | Arreglado en `analysis.py` |
| "31/12 de 2027" no se entendía como fecha (7 promos) | Media | Arreglado |
| En el celular la primera promo aparece a 771 px de 900 | Media | Fase B |
| Textos técnicos: "PromoScraper", "Dashboard", "Estado del Scraper" | Media | Fase B |
| 722 de 1.779 promos en "Otros" | Media | Fase B |
| eClub con 1 promo publicada: revisar el lector | Media | Fase B |
| Los totales por banco del pie no coinciden con lo publicado (717 y 682) | Baja | Fase B |
| Sin botón Compartir (el APK no muestra la dirección) | Baja | Fase C |

## Lo que queda
- **B:** encabezado de una línea y filtros plegados en el celular; nombre "Promos"; clasificar "Otros"; revisar eClub; pie con lo publicado.
- **C:** botón Compartir en el detalle.

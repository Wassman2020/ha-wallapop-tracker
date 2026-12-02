## 0.6.3
- La versión se muestra correctamente junto al título (salía "dev").
- El token de Home Assistant para notificaciones se lee también del entorno de s6 si no llega como variable.

## 0.6.2
- El panel ya no se guarda en caché (la app de HA mostraba una versión antigua tras actualizar). Versión visible junto al título.
- Los anuncios que dejan de salir en la búsqueda pero siguen activos se vuelven a consultar como mucho cada 12 h, en vez de en cada ciclo.

## 0.6.1
- Tus anuncios activos se comprueban uno a uno en cada ciclo (el perfil puede seguir mostrando como activo algo ya vendido).
- Detección de vendido/reservado más amplia (flags, sold.flag, is_sold, status "SOLD"...).
- Botón "✓ Lo he vendido" en cada anuncio tuyo activo; se respeta aunque Wallapop lo siga mostrando, y se puede deshacer (↺) en Vendidos.

## 0.6.0
- Mis anuncios vendidos o desaparecidos salen de la lista principal y pasan a la sección "Vendidos" (precio, días en venta, total vendido).
- Tus ventas confirmadas cuentan como dato en la búsqueda asignada (mediana de desaparecidos, precio alineado y precio objetivo).
- Botón "Lo vendí" para confirmar como venta un anuncio tuyo que desapareció sin marcarse como vendido.

## 0.5.2
- Botón "Buscar similares de todos" (y "Solo los que faltan") en Similares: recorre tus anuncios en segundo plano con barra de progreso.

## 0.5.1
- Mis anuncios y Precio objetivo comparan por defecto con anuncios con el mismo envío que el tuyo, lo indican explícitamente y tienen selector "Mismo envío que el mío / Todos".

## 0.5.0
- Nueva pestaña "Similares": para productos sin coincidencia exacta (ropa, tallas, lotes) lanza búsquedas más amplias a partir del título, puntúa los resultados por parecido (más peso a tallas, edades y modelos) y estima un precio. Por anuncio propio (mismo envío que el tuyo) o por texto libre.

## 0.4.0
- Búsquedas sugeridas: cada anuncio tuyo sin búsqueda propone una (palabras clave, modelo y envío como el tuyo) para añadirla con un toque.
- Nueva pestaña "Precio objetivo": precio recomendado, rango razonable y precio para vender rápido, comparando solo con anuncios con el mismo envío que el tuyo.

## 0.3.2
- Ordena la búsqueda por relevancia (como la web) en vez de por más recientes, que mezclaba anuncios sin relación.

## 0.3.1
- Busca en toda España por defecto (como la web en "Sin ubicación"); la ubicación solo se usa si la búsqueda tiene distancia máxima.
- Sigue la paginación también por la cabecera X-NextPage.

## 0.3.0
- "Debe contener" busca en título y descripción, ignorando espacios y guiones (G5-B1 = G5B1).
- Lista de anuncios descartados por filtros, con el motivo, en cada búsqueda.
- 5 páginas por búsqueda por defecto (~200 anuncios).

## 0.2.0
- Filtro de envío por búsqueda (cualquiera / solo con envío / solo sin envío); también aplica a estadísticas.
- Ordenar listas por precio, distancia o más recientes.
- Distancia en km al centro configurado y etiqueta 📦 en anuncios con envío.

## 0.1.0
- Primera versión.

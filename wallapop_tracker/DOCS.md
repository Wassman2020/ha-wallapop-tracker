# Wallapop Tracker – add-on de Home Assistant

Sigue búsquedas de Wallapop, tus propios anuncios y anuncios concretos de otros vendedores.
Registra precios, bajadas, reservas y qué anuncios desaparecen (vendidos o retirados), para que sepas si tu precio está alineado con el mercado.

## Instalación (add-on local)
1. Copia la carpeta `wallapop_tracker` a `/addons/` de tu Home Assistant (Samba o el add-on File editor / SSH).
2. Ajustes → Complementos → Tienda → ⋮ → **Buscar actualizaciones**. Aparece en "Complementos locales".
3. Instala, revisa la pestaña Configuración (notify_service p. ej. `mobile_app_mi_movil`) e inicia.
4. Activa "Mostrar en la barra lateral" → panel **Wallapop**.

O súbelo a GitHub (`Wassman2020/ha-wallapop-tracker`) y añade el repositorio en la Tienda.

## Uso
- **Búsquedas**: palabras clave + filtros (precio, distancia, palabras, envío: cualquiera / solo con envío / solo sin envío). Cada ciclo guarda los anuncios activos; cuando uno deja de aparecer se consulta individualmente para saber si está reservado, vendido o ha desaparecido.
- **Precio alineado**: rango entre el percentil 25 y la mediana de los anuncios desaparecidos en los últimos 30 días (o de los activos si aún hay pocos datos).
- **Ordenar** las listas por precio (↑/↓), distancia al centro configurado o más recientes. Los anuncios con envío llevan la etiqueta 📦.
- **✕** en un anuncio lo excluye de las estadísticas (accesorios, chollos raros, etc.).
- **Mis anuncios**: pega la URL de uno de tus anuncios; se detecta tu usuario y se cargan todos.
- **Búsquedas sugeridas**: en Mis anuncios, cada producto tuyo sin búsqueda propone una lista para añadir.
- **Precio objetivo**: precio recomendado por anuncio tuyo, frente a anuncios comparables con el mismo envío (con envío / solo en persona).
- **Similares**: para productos que no se encuentran con búsqueda exacta, busca anuncios parecidos por contexto y estima un precio.
- **Seguidos (★)**: te notifica en HA si se reservan, bajan de precio o desaparecen.

## Aviso
Usa la API interna no oficial de Wallapop: puede cambiar sin aviso y su uso automatizado no está permitido por sus condiciones. Úsalo con intervalos largos (≥ 2-3 h) y para uso personal. Si algo deja de funcionar, la pestaña Ajustes → Diagnóstico muestra las respuestas crudas.

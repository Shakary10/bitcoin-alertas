#!/usr/bin/env python3
"""
Monitor de precio de Bitcoin con alertas por Telegram.

Reglas:
  1. Precio por debajo del nivel bajo
  2. Precio por encima del nivel alto
     Con NIVELES_AUTO=1 (por defecto) los niveles se calculan solos cada día:
     NIVELES_PCT % (7) abajo y arriba del promedio de cierre de los últimos
     NIVELES_DIAS días (3). Con NIVELES_AUTO=0 se usan NIVEL_BAJO y NIVEL_ALTO
     fijos (también son el respaldo si no hay datos de velas).
  3. Cambio de +/- UMBRAL_PCT % dentro de la ventana de VENTANA_MIN minutos
     (por defecto 4 % en 60 minutos)
  4. RSI (Índice de Fuerza Relativa, 14 periodos) en velas de 1 hora y de 1 día.
     Avisa al entrar en sobrecompra (>= 70) o sobreventa (<= 30).
  5. MACD (12, 26, 9) en velas diarias: avisa cuando la línea MACD cruza su
     línea de señal (cambio de impulso alcista/bajista). Opcional también en 1 hora.
  6. Medias móviles diarias (50 y 200 días): avisa del "cruce dorado" / "cruce
     de la muerte" y cuando el precio cruza la media de 200 días.
  7. Resumen diario a la hora RESUMEN_HORA (sirve también para saber que el
     monitor sigue vivo).

Además contesta a pedido. Escríbele al bot en Telegram:
  /precio   precio actual y cambio en 1 hora y 24 horas
  /estado   resumen completo con indicadores y qué considerar
  /ayuda    lista de comandos
Responde al chat de TELEGRAM_CHAT_ID y a los de CHATS_AUTORIZADOS (ids separados
por comas, para amigos). Si alguien más le escribe, le dice su chat id y te
avisa a ti para que decidas si lo agregas.

Cada alerta explica qué significa y qué considerar. Son pistas, no
recomendaciones de inversión.

Solo usa la librería estándar de Python 3.9+. No hay que instalar nada.

Uso:
  export TELEGRAM_TOKEN="123456:ABC..."     # el token que te da @BotFather
  python3 bitcoin_alertas.py --chat-id      # muestra tu chat id (primero escríbele "hola" al bot)
  export TELEGRAM_CHAT_ID="123456789"
  python3 bitcoin_alertas.py --prueba       # manda un mensaje de prueba
  python3 bitcoin_alertas.py --resumen      # muestra todos los indicadores ahora mismo
  python3 bitcoin_alertas.py --resumen --enviar   # ...y los manda por Telegram
  python3 bitcoin_alertas.py --una-vez      # una sola revisión (para cron / GitHub Actions)
  python3 bitcoin_alertas.py                # monitor continuo (PC, Raspberry Pi o servidor)
"""

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:  # Python 3.8
    ZoneInfo = None


# ---------------------------------------------------------------- configuración
def _env(nombre, defecto, tipo=float):
    """Lee una variable de entorno; si viene vacía (p. ej. una variable de
    GitHub sin definir) usa el valor por defecto."""
    valor = os.environ.get(nombre, "").strip()
    if not valor:
        return defecto
    try:
        return tipo(valor)
    except ValueError:
        print(f"Valor inválido para {nombre}: {valor!r}; uso {defecto}", file=sys.stderr)
        return defecto


TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
# Otras personas que pueden pedir /precio y /estado (no reciben las alertas).
CHATS_AUTORIZADOS = {c.strip() for c in os.environ.get("CHATS_AUTORIZADOS", "").replace(";", ",").split(",")
                     if c.strip()} | ({TELEGRAM_CHAT_ID} if TELEGRAM_CHAT_ID else set())

NIVEL_BAJO = _env("NIVEL_BAJO", 50000.0)
NIVEL_ALTO = _env("NIVEL_ALTO", 55000.0)
NIVELES_AUTO = _env("NIVELES_AUTO", 1, int)  # 1 = niveles que se ajustan solos al precio reciente
NIVELES_PCT = _env("NIVELES_PCT", 7.0)       # distancia de cada nivel al promedio, en %
NIVELES_DIAS = _env("NIVELES_DIAS", 3, int)  # días del promedio (pocos días = sigue mejor las caídas rápidas)
NIVELES_FIJOS = (NIVEL_BAJO, NIVEL_ALTO)
UMBRAL_PCT = _env("UMBRAL_PCT", 4.0)
VENTANA_MIN = _env("VENTANA_MIN", 60, int)
INTERVALO_SEG = _env("INTERVALO_SEG", 60, int)
ENFRIAMIENTO_MIN = _env("ENFRIAMIENTO_MIN", 60, int)  # entre alertas de % seguidas
HISTERESIS = 0.01  # el precio debe alejarse 1 % del nivel para que se "rearme" la alerta

RSI_PERIODO = _env("RSI_PERIODO", 14, int)
RSI_ALTO = _env("RSI_ALTO", 70.0)
RSI_BAJO = _env("RSI_BAJO", 30.0)
INDICADORES_REVISION_MIN = _env("INDICADORES_REVISION_MIN", _env("RSI_REVISION_MIN", 5, int), int)
RSI_MARGEN = 5  # para salir de una zona, el RSI debe alejarse 5 puntos del límite

MACD_RAPIDA = _env("MACD_RAPIDA", 12, int)
MACD_LENTA = _env("MACD_LENTA", 26, int)
MACD_SENAL = _env("MACD_SENAL", 9, int)
MACD_1H_ALERTAS = _env("MACD_1H_ALERTAS", 0, int)  # 1 = también alertar cruces de MACD en 1 hora

MA_CORTA = _env("MA_CORTA", 50, int)
MA_LARGA = _env("MA_LARGA", 200, int)

RESUMEN_HORA = _env("RESUMEN_HORA", 8, int)  # -1 desactiva el resumen diario
ZONA_HORARIA = os.environ.get("ZONA_HORARIA", "").strip() or "UTC"

# En modo --una-vez (GitHub Actions), cuántos segundos se queda escuchando
# comandos de Telegram después de revisar. 0 = solo contesta lo que ya llegó.
ESCUCHAR_SEG = _env("ESCUCHAR_SEG", 0, int)
COMANDO_MAX_EDAD_MIN = 60  # no contestar pedidos más viejos que esto

ESTADO_ARCHIVO = os.environ.get("ESTADO_ARCHIVO", "").strip() or "estado.json"

AVISO = "Es una pista, no una garantía, y no una recomendación de inversión."

# Binance tiene un dominio solo de datos de mercado (data-api.binance.vision) que
# no está bloqueado para servidores en EE. UU. como api.binance.com.
FUENTES = [
    ("CoinGecko",
     "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin&vs_currencies=usd",
     lambda d: float(d["bitcoin"]["usd"])),
    ("Binance",
     "https://data-api.binance.vision/api/v3/ticker/price?symbol=BTCUSDT",
     lambda d: float(d["price"])),
    ("Coinbase",
     "https://api.coinbase.com/v2/prices/BTC-USD/spot",
     lambda d: float(d["data"]["amount"])),
]
BINANCE_KLINES = "https://data-api.binance.vision/api/v3/klines"
COINBASE_VELAS = "https://api.exchange.coinbase.com/products/BTC-USD/candles"
SEGUNDOS = {"1m": 60, "1h": 3600, "1d": 86400}


# ---------------------------------------------------------------- utilidades
def zona_local():
    if ZoneInfo is None:
        return timezone.utc
    try:
        return ZoneInfo(ZONA_HORARIA)
    except Exception:  # noqa: BLE001
        return timezone.utc


def log(msg):
    print(f"[{datetime.now(zona_local()):%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def http_json(url, data=None, timeout=15):
    headers = {"User-Agent": "bitcoin-alertas/2.0"}
    body = None
    if data is not None:
        body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def precio_actual():
    """Prueba cada fuente en orden y devuelve (precio, nombre_fuente)."""
    for nombre, url, extraer in FUENTES:
        try:
            return extraer(http_json(url)), nombre
        except Exception as e:  # noqa: BLE001
            log(f"Fuente {nombre} falló: {e}")
    return None, None


def enviar_telegram(texto, chat_id=None):
    chat_id = chat_id or TELEGRAM_CHAT_ID
    if not TELEGRAM_TOKEN or not chat_id:
        log("Faltan TELEGRAM_TOKEN o TELEGRAM_CHAT_ID; no se envió el mensaje:\n" + texto)
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    for intento in range(3):
        try:
            http_json(url, {"chat_id": chat_id, "text": texto[:4000]})
            return True
        except urllib.error.HTTPError as e:
            # Telegram explica el motivo en el cuerpo (p. ej. "chat not found").
            try:
                detalle = json.loads(e.read().decode()).get("description", "")
            except Exception:  # noqa: BLE001
                detalle = ""
            log(f"Telegram rechazó el mensaje: HTTP {e.code} {detalle}")
            if e.code != 429 and e.code < 500:
                return False  # error de configuración: reintentar no sirve
        except Exception as e:  # noqa: BLE001
            log(f"No se pudo enviar a Telegram: {type(e).__name__}")
        time.sleep(3 * (intento + 1))
    return False


def telegram_api(metodo, datos=None, timeout=15):
    """Llama a la API de Telegram y devuelve `result`, o None si falla."""
    if not TELEGRAM_TOKEN:
        return None
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{metodo}"
    try:
        return http_json(url, datos, timeout=timeout).get("result")
    except urllib.error.HTTPError as e:
        try:
            detalle = json.loads(e.read().decode()).get("description", "")
        except Exception:  # noqa: BLE001
            detalle = ""
        log(f"Telegram {metodo}: HTTP {e.code} {detalle}")
    except Exception as e:  # noqa: BLE001
        log(f"Telegram {metodo} falló: {type(e).__name__}")
    return None


def mostrar_chat_id():
    if not TELEGRAM_TOKEN:
        sys.exit("Define primero TELEGRAM_TOKEN.")
    datos = http_json(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getUpdates")
    chats = {}
    for u in datos.get("result", []):
        msg = u.get("message") or u.get("channel_post") or {}
        chat = msg.get("chat")
        if chat:
            chats[chat["id"]] = chat.get("first_name") or chat.get("title") or ""
    if not chats:
        sys.exit("No hay mensajes. Escríbele algo al bot en Telegram y vuelve a correr esto.")
    for cid, nombre in chats.items():
        print(f"chat id: {cid}  ({nombre})")


def fmt(p):
    return f"${p:,.0f}"


# ---------------------------------------------------------------- velas
def velas(intervalo, cantidad=300):
    """Velas de BTC/USD como lista de (inicio_ts, apertura, cierre), de la más
    vieja a la más nueva. La última es la vela en curso (aún no cerrada).
    intervalo: '1m', '1h' o '1d'. Prueba Binance y luego Coinbase."""
    try:
        datos = http_json(f"{BINANCE_KLINES}?symbol=BTCUSDT&interval={intervalo}&limit={cantidad}")
        return [(int(v[0]) // 1000, float(v[1]), float(v[4])) for v in datos]
    except Exception as e:  # noqa: BLE001
        log(f"Velas {intervalo} de Binance fallaron: {e}")
    try:
        datos = http_json(f"{COINBASE_VELAS}?granularity={SEGUNDOS[intervalo]}")
        # Coinbase: [inicio, mínimo, máximo, apertura, cierre, volumen], de la más nueva a la más vieja
        datos.sort(key=lambda v: v[0])
        return [(int(v[0]), float(v[3]), float(v[4])) for v in datos][-cantidad:]
    except Exception as e:  # noqa: BLE001
        log(f"Velas {intervalo} de Coinbase fallaron: {e}")
    return None


def cierres(lista_velas):
    return [v[2] for v in lista_velas] if lista_velas else None


# ---------------------------------------------------------------- indicadores
def calcular_rsi(precios, n=14):
    """RSI de Wilder. Devuelve un número de 0 a 100, o None si faltan datos."""
    if not precios or len(precios) < n + 1:
        return None
    cambios = [b - a for a, b in zip(precios, precios[1:])]
    ganancia = sum(max(c, 0) for c in cambios[:n]) / n
    perdida = sum(max(-c, 0) for c in cambios[:n]) / n
    for c in cambios[n:]:
        ganancia = (ganancia * (n - 1) + max(c, 0)) / n
        perdida = (perdida * (n - 1) + max(-c, 0)) / n
    if perdida == 0:
        return 100.0 if ganancia > 0 else 50.0
    return 100 - 100 / (1 + ganancia / perdida)


def ema(valores, n):
    """Media móvil exponencial; arranca con la media simple de los primeros n."""
    if len(valores) < n:
        return []
    k = 2 / (n + 1)
    actual = sum(valores[:n]) / n
    salida = [actual]
    for v in valores[n:]:
        actual = v * k + actual * (1 - k)
        salida.append(actual)
    return salida


def calcular_macd(precios):
    """Devuelve lista de (macd, señal, histograma) alineada con el final de
    `precios`, o [] si faltan datos."""
    if not precios or len(precios) < MACD_LENTA + MACD_SENAL:
        return []
    rapida = ema(precios, MACD_RAPIDA)
    lenta = ema(precios, MACD_LENTA)
    rapida = rapida[len(rapida) - len(lenta):]
    linea = [a - b for a, b in zip(rapida, lenta)]
    senal = ema(linea, MACD_SENAL)
    linea = linea[len(linea) - len(senal):]
    return [(m, s, m - s) for m, s in zip(linea, senal)]


def sma(precios, n):
    if not precios or len(precios) < n:
        return None
    return sum(precios[-n:]) / n


def zona_rsi(r, zona_previa="neutral"):
    """'sobrecompra', 'sobreventa' o 'neutral', con margen para no oscilar."""
    if r >= RSI_ALTO:
        return "sobrecompra"
    if r <= RSI_BAJO:
        return "sobreventa"
    if zona_previa == "sobrecompra" and r > RSI_ALTO - RSI_MARGEN:
        return "sobrecompra"
    if zona_previa == "sobreventa" and r < RSI_BAJO + RSI_MARGEN:
        return "sobreventa"
    return "neutral"


def leer_indicadores():
    """Descarga velas 1h y 1d y calcula todo. Cada valor puede ser None."""
    v1h, v1d = velas("1h"), velas("1d")
    c1h, c1d = cierres(v1h), cierres(v1d)
    # Para cruces (MACD y medias) se usan solo velas cerradas: la vela en curso
    # cambia a cada minuto y daría señales que luego se deshacen.
    c1h_cerr = c1h[:-1] if c1h else None
    c1d_cerr = c1d[:-1] if c1d else None
    m1h = calcular_macd(c1h_cerr)
    m1d = calcular_macd(c1d_cerr)
    return {
        "rsi_1h": calcular_rsi(c1h, RSI_PERIODO),
        "rsi_1d": calcular_rsi(c1d, RSI_PERIODO),
        "macd_1h": m1h[-1] if m1h else None,
        "macd_1d": m1d[-1] if m1d else None,
        "ma_corta": sma(c1d_cerr, MA_CORTA),
        "ma_larga": sma(c1d_cerr, MA_LARGA),
        "cierre_1d": c1d_cerr[-1] if c1d_cerr else None,
    }


def sentido_macd(m):
    if m is None:
        return None
    return "alcista" if m[2] > 0 else "bajista"


def sentido_medias(ind):
    if ind["ma_corta"] is None or ind["ma_larga"] is None:
        return None
    return "dorado" if ind["ma_corta"] > ind["ma_larga"] else "muerte"


def lado_ma_larga(ind, previo=None):
    """'arriba' o 'abajo' del promedio de 200 días según el último cierre
    diario, con 1 % de margen para no oscilar."""
    ma, cierre = ind["ma_larga"], ind["cierre_1d"]
    if ma is None or cierre is None:
        return previo
    if previo == "arriba" and cierre > ma * (1 - HISTERESIS):
        return "arriba"
    if previo == "abajo" and cierre < ma * (1 + HISTERESIS):
        return "abajo"
    return "arriba" if cierre > ma else "abajo"


# ---------------------------------------------------------------- explicaciones
def explicar_rsi(r1h, r1d, precio=None):
    """Texto en español: qué dice el RSI, qué significa y qué considerar."""
    if r1h is None and r1d is None:
        return "No pude calcular el RSI: no hay datos de velas ahora mismo."

    def etiqueta(r):
        z = zona_rsi(r)
        return {"sobrecompra": "sobrecomprado", "sobreventa": "sobrevendido"}.get(z, "neutral")

    lineas = []
    if precio:
        lineas.append(f"Precio: {fmt(precio)}")
    if r1h is not None:
        lineas.append(f"RSI 1 hora: {r1h:.0f} ({etiqueta(r1h)})")
    if r1d is not None:
        lineas.append(f"RSI diario: {r1d:.0f} ({etiqueta(r1d)})")
    lineas.append("")

    z1 = zona_rsi(r1h) if r1h is not None else "neutral"
    zd = zona_rsi(r1d) if r1d is not None else "neutral"

    lineas.append(f"Qué es: el RSI mide de 0 a 100 qué tan rápido subió o bajó el precio "
                  f"en los últimos {RSI_PERIODO} periodos. Arriba de {RSI_ALTO:g} = subió muy rápido; "
                  f"abajo de {RSI_BAJO:g} = cayó muy rápido.")
    lineas.append("")

    if z1 == "sobrecompra" and zd == "sobrecompra":
        lineas += [
            "Lectura: subida fuerte tanto en el corto como en el largo plazo. "
            "Es la señal de sobrecompra más seria: el precio se ha estirado y es más probable "
            "una pausa o corrección.",
            "Qué considerar:",
            "- Evitar comprar solo porque está subiendo; perseguir el precio en este punto es riesgoso.",
            "- Si ya tienes Bitcoin, pensar si quieres proteger ganancias (por ejemplo, vender una parte).",
            "- Esperar un retroceso para entrar con mejor precio.",
        ]
    elif z1 == "sobrecompra":
        lineas += [
            "Lectura: subida rápida en la última hora, pero el panorama diario no está "
            "estirado. Suele ser una subida de corto plazo que puede enfriarse pronto.",
            "Qué considerar:",
            "- Mejor no comprar justo en el pico; esperar a que se calme.",
            f"- Revisar si el RSI de 1 hora baja de {RSI_ALTO - RSI_MARGEN:g} antes de actuar.",
        ]
    elif z1 == "sobreventa" and zd == "sobreventa":
        lineas += [
            "Lectura: caída fuerte tanto en el corto como en el largo plazo. "
            "Puede haber un rebote, pero ojo: en tendencias bajistas el RSI se queda "
            "bajo mucho tiempo y el precio puede seguir cayendo.",
            "Qué considerar:",
            "- Si piensas comprar, hacerlo por partes (escalonado) y no todo de una vez.",
            "- No asumir que ya tocó fondo; esperar señales de que se estabiliza.",
            f"- Tener presente tu nivel de {fmt(NIVEL_BAJO)} y no arriesgar más de lo que puedes perder.",
        ]
    elif z1 == "sobreventa":
        lineas += [
            "Lectura: caída rápida en la última hora, pero el panorama diario no está "
            "tan debilitado. Es común ver un rebote técnico después.",
            "Qué considerar:",
            f"- Esperar a que el RSI de 1 hora vuelva a subir de {RSI_BAJO + RSI_MARGEN:g} como confirmación.",
            "- Evitar vender por pánico en el punto más bajo de una caída rápida.",
        ]
    elif zd == "sobrecompra":
        lineas += [
            "Lectura: el panorama diario está estirado al alza aunque en 1 hora ya se enfrió. "
            "El movimiento grande ya ocurrió; hay más riesgo de corrección que de seguir subiendo igual.",
            "Qué considerar:",
            "- Ser cauteloso con nuevas compras; mejor esperar un retroceso.",
        ]
    elif zd == "sobreventa":
        lineas += [
            "Lectura: el panorama diario está muy debilitado aunque en 1 hora ya se estabilizó. "
            "Puede ser una zona de acumulación, pero sin confirmación todavía.",
            "Qué considerar:",
            "- Si te interesa comprar, hacerlo escalonado y con un monto pequeño.",
        ]
    else:
        lineas += [
            "Lectura: el RSI está en zona neutral; no hay exceso ni de subida ni de bajada.",
            "Qué considerar:",
            "- No hay señal clara del RSI; guiarse por tus niveles de precio y la alerta de cambio %.",
        ]

    lineas += ["", AVISO]
    return "\n".join(lineas)


def explicar_macd(sentido, plazo, ind, precio=None):
    """Mensaje para un cruce de MACD. plazo: 'diario' o '1 hora'."""
    m = ind["macd_1d"] if plazo == "diario" else ind["macd_1h"]
    lineas = [f"Alerta MACD {plazo}: cruce {'ALCISTA' if sentido == 'alcista' else 'BAJISTA'}"]
    if precio:
        lineas.append(f"Precio: {fmt(precio)}")
    if m:
        lineas.append(f"MACD {m[0]:,.0f} | señal {m[1]:,.0f} | diferencia {m[2]:+,.0f}")
    lineas += [
        "",
        f"Qué es: el MACD compara una media rápida ({MACD_RAPIDA}) con una lenta ({MACD_LENTA}) "
        "para medir el impulso del precio. Cuando cruza por encima de su línea de señal, el "
        "impulso pasa a ser de subida; cuando cruza por debajo, de bajada.",
        "",
    ]
    corto = "Al ser de 1 hora es una señal de corto plazo y se da varias veces por semana; tiene mucho ruido."
    if sentido == "alcista":
        lineas += [
            "Lectura: el impulso cambió a favor de la subida. Suele aparecer al inicio de un "
            "rebote o de una tendencia al alza.",
            "Qué considerar:",
            "- Es una señal más fiable si el RSI no está ya en sobrecompra.",
            "- Si pensabas comprar, puede ser un momento para empezar por partes, no todo de una vez.",
        ]
    else:
        lineas += [
            "Lectura: el impulso cambió a favor de la bajada. Suele aparecer cuando una subida "
            "pierde fuerza o al inicio de una corrección.",
            "Qué considerar:",
            "- Si tienes ganancias, pensar si quieres proteger una parte.",
            "- Evitar compras grandes hasta que el impulso vuelva a mejorar.",
        ]
    if plazo == "1 hora":
        lineas.insert(len(lineas) - 3, corto)
    if ind["rsi_1d"] is not None:
        lineas.append(f"- Contexto: RSI diario {ind['rsi_1d']:.0f}.")
    lineas += ["", AVISO]
    return "\n".join(lineas)


def explicar_cruce_medias(sentido, ind):
    corta, larga = ind["ma_corta"], ind["ma_larga"]
    if sentido == "dorado":
        lineas = [
            "Alerta medias móviles: CRUCE DORADO",
            f"Media {MA_CORTA} días {fmt(corta)} cruzó por encima de la de {MA_LARGA} días {fmt(larga)}.",
            "",
            "Qué es: el promedio de los últimos 50 días quedó por encima del de 200 días. "
            "Indica que la tendencia de mediano plazo pasó a ser de subida.",
            "",
            "Lectura: es una señal lenta (pasa pocas veces al año) y llega tarde, cuando la "
            "subida ya empezó, pero históricamente acompaña a tendencias alcistas largas.",
            "Qué considerar:",
            "- Buen contexto para quien invierte a largo plazo y compra por partes.",
            "- No compres todo de golpe: después del cruce a veces hay retrocesos.",
        ]
    else:
        lineas = [
            "Alerta medias móviles: CRUCE DE LA MUERTE",
            f"Media {MA_CORTA} días {fmt(corta)} cruzó por debajo de la de {MA_LARGA} días {fmt(larga)}.",
            "",
            "Qué es: el promedio de los últimos 50 días quedó por debajo del de 200 días. "
            "Indica que la tendencia de mediano plazo pasó a ser de bajada.",
            "",
            "Lectura: es una señal lenta y tardía; a veces marca el inicio de un mercado bajista "
            "largo y otras veces llega justo cuando la caída ya terminó.",
            "Qué considerar:",
            "- Revisar cuánto riesgo tienes y si puedes aguantar más caída.",
            "- Si compras, hacerlo en montos pequeños y escalonados.",
        ]
    lineas += ["", AVISO]
    return "\n".join(lineas)


def explicar_ma_larga(lado, ind, precio=None):
    ma = ind["ma_larga"]
    lineas = [f"Alerta: el precio cerró el día {'POR ENCIMA' if lado == 'arriba' else 'POR DEBAJO'} "
              f"de la media de {MA_LARGA} días ({fmt(ma)})."]
    if precio:
        lineas.append(f"Precio: {fmt(precio)}")
    lineas += [
        "",
        f"Qué es: la media de {MA_LARGA} días es el precio promedio de los últimos ~{MA_LARGA // 30} "
        "meses. Mucha gente la usa como frontera entre mercado alcista y bajista.",
        "",
    ]
    if lado == "arriba":
        lineas += [
            "Lectura: el precio recuperó la media larga. Es una señal de mejora de tendencia, "
            "sobre todo si se mantiene varios días por encima.",
            "Qué considerar:",
            "- Esperar 2 o 3 cierres diarios arriba para confirmar que no es un rebote pasajero.",
        ]
    else:
        lineas += [
            "Lectura: el precio perdió la media larga. Suele indicar debilidad de mediano plazo.",
            "Qué considerar:",
            "- Cuidado con comprar esperando un rebote rápido.",
            "- Si tienes Bitcoin, revisa tu plan: hasta dónde estás dispuesto a aguantar.",
        ]
    lineas += ["", AVISO]
    return "\n".join(lineas)


def _niveles_desde(base, origen):
    # Redondeado a 100 USD para que se lea fácil.
    return {"fecha": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "pct": NIVELES_PCT,
            "dias": NIVELES_DIAS, "base": base, "origen": origen,
            "bajo": round(base * (1 - NIVELES_PCT / 100), -2),
            "alto": round(base * (1 + NIVELES_PCT / 100), -2)}


def actualizar_niveles(est, precio=None):
    """Pone NIVEL_BAJO y NIVEL_ALTO. En modo automático los recalcula una vez
    al día (se guardan en el estado) a partir del promedio de cierres diarios.
    Si el precio ya está fuera de esos niveles (caída o subida muy rápida, que el
    promedio todavía no refleja), los centra en el precio actual."""
    global NIVEL_BAJO, NIVEL_ALTO
    NIVEL_BAJO, NIVEL_ALTO = NIVELES_FIJOS
    if not NIVELES_AUTO:
        return
    hoy = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    guardados = est.get("niveles") or {}
    if guardados.get("fecha") != hoy or guardados.get("pct") != NIVELES_PCT \
            or guardados.get("dias") != NIVELES_DIAS:
        c1d = cierres(velas("1d", NIVELES_DIAS + 1))
        cerradas = c1d[:-1][-NIVELES_DIAS:] if c1d else []
        if len(cerradas) >= NIVELES_DIAS:
            guardados = _niveles_desde(sum(cerradas) / len(cerradas), "promedio")
            if precio is None:
                precio, _ = precio_actual()
            if precio and not guardados["bajo"] < precio < guardados["alto"]:
                guardados = _niveles_desde(precio, "precio")
            est["niveles"] = guardados
            log(f"Niveles automáticos: bajo {fmt(guardados['bajo'])}, alto {fmt(guardados['alto'])} "
                f"(base {fmt(guardados['base'])}, {guardados['origen']})")
        else:
            log("Sin velas diarias para los niveles automáticos.")
    if guardados.get("bajo") and guardados.get("alto"):
        NIVEL_BAJO, NIVEL_ALTO = guardados["bajo"], guardados["alto"]
    else:
        log("Uso los niveles fijos NIVEL_BAJO / NIVEL_ALTO.")


def recentrar_niveles(est, precio):
    """Tras cruzar un nivel automático, lo vuelve a poner a NIVELES_PCT % del
    precio actual: así el siguiente aviso llega si se mueve otro tanto."""
    global NIVEL_BAJO, NIVEL_ALTO
    if not NIVELES_AUTO or not (est.get("niveles") or {}).get("bajo"):
        return
    est["niveles"] = _niveles_desde(precio, "precio")
    NIVEL_BAJO, NIVEL_ALTO = est["niveles"]["bajo"], est["niveles"]["alto"]
    est["alerta_bajo"] = est["alerta_alto"] = False
    log(f"Niveles recentrados: bajo {fmt(NIVEL_BAJO)}, alto {fmt(NIVEL_ALTO)}")


def explicar_niveles():
    if NIVELES_AUTO and (NIVEL_BAJO, NIVEL_ALTO) != NIVELES_FIJOS:
        return (f"Se ajustan solos: {NIVELES_PCT:g}% abajo y arriba del promedio de los últimos "
                f"{NIVELES_DIAS} días, o del precio del momento si se movió más que eso.")
    return "Niveles fijos (variables NIVEL_BAJO y NIVEL_ALTO)."


def resumen(precio, ind, titulo="Resumen de Bitcoin"):
    lineas = [titulo]
    if precio:
        lineas.append(f"Precio: {fmt(precio)}")
    if ind["rsi_1h"] is not None or ind["rsi_1d"] is not None:
        partes = []
        if ind["rsi_1h"] is not None:
            partes.append(f"1h {ind['rsi_1h']:.0f}")
        if ind["rsi_1d"] is not None:
            partes.append(f"diario {ind['rsi_1d']:.0f}")
        lineas.append("RSI: " + ", ".join(partes) + f" (sobrecompra ≥{RSI_ALTO:g}, sobreventa ≤{RSI_BAJO:g})")
    for plazo, clave in (("1h", "macd_1h"), ("diario", "macd_1d")):
        m = ind[clave]
        if m:
            lineas.append(f"MACD {plazo}: impulso {sentido_macd(m)} (diferencia {m[2]:+,.0f})")
    if ind["ma_corta"] and ind["ma_larga"]:
        tendencia = ("alcista (50 > 200)" if ind["ma_corta"] > ind["ma_larga"]
                     else "bajista (50 < 200)")
        lineas.append(f"Media {MA_CORTA}d: {fmt(ind['ma_corta'])} | media {MA_LARGA}d: "
                      f"{fmt(ind['ma_larga'])} → tendencia {tendencia}")
        if precio:
            lado = "por encima" if precio > ind["ma_larga"] else "por debajo"
            lineas.append(f"El precio está {lado} de la media de {MA_LARGA} días.")
    lineas += ["", f"Tus niveles: bajo {fmt(NIVEL_BAJO)}, alto {fmt(NIVEL_ALTO)}. "
               + explicar_niveles(),
               f"Cambio brusco: {UMBRAL_PCT:g}% en {VENTANA_MIN} min."]
    lineas += ["", explicar_rsi(ind["rsi_1h"], ind["rsi_1d"])]
    return "\n".join(lineas)


# ---------------------------------------------------------------- revisión
def estado_inicial():
    return {
        "iniciado": False,
        "alerta_bajo": False,
        "alerta_alto": False,
        "ultima_alerta_pct": 0.0,
        "fallos_seguidos": 0,
        "aviso_fallos": False,
        "ultima_revision_ind": 0.0,
        "zona_rsi_1h": None,
        "macd_1h": None,
        "macd_1d": None,
        "medias": None,
        "lado_ma_larga": None,
        "ultimo_resumen": "",
    }


def cambio_en_ventana(precio, historial):
    """(cambio_pct, precio_ref, minutos) comparando con hace VENTANA_MIN minutos.
    Usa velas de 1 minuto (funciona aunque el monitor solo corra cada 5-30 min) y,
    si no hay, el historial propio."""
    v = velas("1m", min(VENTANA_MIN + 1, 1000))
    if v and len(v) >= 2:
        inicio, referencia, _ = v[0]
        minutos = int((time.time() - inicio) / 60)
    elif len(historial) >= 2:
        inicio, referencia = historial[0]
        minutos = int((time.time() - inicio) / 60)
    else:
        return None
    return (precio - referencia) / referencia * 100, referencia, minutos


def revisar(est, historial=None, forzar_indicadores=False):
    """Una revisión completa. Modifica `est` y manda las alertas que toquen."""
    historial = historial if historial is not None else []
    ahora = time.time()
    precio, fuente = precio_actual()

    if precio is None:
        est["fallos_seguidos"] += 1
        if est["fallos_seguidos"] >= 5 and not est["aviso_fallos"]:
            enviar_telegram("Aviso: el monitor de Bitcoin no logra obtener el precio de ninguna fuente.")
            est["aviso_fallos"] = True
        return
    if est["aviso_fallos"]:
        enviar_telegram("El monitor de Bitcoin volvió a obtener precios.")
    est["fallos_seguidos"] = 0
    est["aviso_fallos"] = False
    log(f"BTC {fmt(precio)} ({fuente})")
    actualizar_niveles(est, precio)

    historial.append((ahora, precio))
    while historial and ahora - historial[0][0] > VENTANA_MIN * 60:
        historial.pop(0)

    # Primera vez: se guarda el estado actual sin disparar alertas por cosas que
    # ya estaban pasando (si no, al arrancar con BTC por encima del nivel alto
    # llegaría una alerta de "superó" que en realidad no es un cruce).
    if not est["iniciado"]:
        est["alerta_bajo"] = precio < NIVEL_BAJO
        est["alerta_alto"] = precio > NIVEL_ALTO
        ind = leer_indicadores()
        if ind["rsi_1h"] is not None:
            est["zona_rsi_1h"] = zona_rsi(ind["rsi_1h"])
        est["macd_1h"] = sentido_macd(ind["macd_1h"])
        est["macd_1d"] = sentido_macd(ind["macd_1d"])
        est["medias"] = sentido_medias(ind)
        est["lado_ma_larga"] = lado_ma_larga(ind)
        est["ultima_revision_ind"] = ahora
        est["iniciado"] = True
        # El mensaje de inicio ya es un resumen: no mandar otro hoy.
        if datetime.now(zona_local()).hour >= RESUMEN_HORA:
            est["ultimo_resumen"] = datetime.now(zona_local()).strftime("%Y-%m-%d")
        enviar_telegram(resumen(precio, ind, f"Monitor de Bitcoin iniciado ({fuente})."))
        return

    # Regla 1: nivel bajo
    if precio < NIVEL_BAJO and not est["alerta_bajo"]:
        est["alerta_bajo"] = True
        enviar_telegram(f"BTC bajó de {fmt(NIVEL_BAJO)}. Precio actual: {fmt(precio)}\n"
                        + explicar_niveles() + "\nEscribe /estado para ver los indicadores.")
    elif precio > NIVEL_BAJO * (1 + HISTERESIS):
        est["alerta_bajo"] = False

    # Regla 2: nivel alto
    if precio > NIVEL_ALTO and not est["alerta_alto"]:
        est["alerta_alto"] = True
        enviar_telegram(f"BTC superó {fmt(NIVEL_ALTO)}. Precio actual: {fmt(precio)}\n"
                        + explicar_niveles() + "\nEscribe /estado para ver los indicadores.")
    elif precio < NIVEL_ALTO * (1 - HISTERESIS):
        est["alerta_alto"] = False

    # Niveles automáticos: si el precio ya los cruzó, se mueven con él.
    if not NIVEL_BAJO < precio < NIVEL_ALTO:
        recentrar_niveles(est, precio)

    # Regla 3: cambio porcentual en la ventana
    if ahora - est["ultima_alerta_pct"] >= ENFRIAMIENTO_MIN * 60:
        c = cambio_en_ventana(precio, historial)
        if c and abs(c[0]) >= UMBRAL_PCT:
            cambio, referencia, minutos = c
            est["ultima_alerta_pct"] = ahora
            direccion = "subió" if cambio > 0 else "bajó"
            enviar_telegram(f"BTC {direccion} {abs(cambio):.1f}% en ~{minutos} min.\n"
                            f"De {fmt(referencia)} a {fmt(precio)}")

    # Reglas 4-6: indicadores (cada INDICADORES_REVISION_MIN minutos)
    if forzar_indicadores or ahora - est["ultima_revision_ind"] >= INDICADORES_REVISION_MIN * 60:
        est["ultima_revision_ind"] = ahora
        ind = leer_indicadores()
        revisar_indicadores(est, ind, precio)
    else:
        ind = None

    # Regla 7: resumen diario
    if RESUMEN_HORA >= 0:
        local = datetime.now(zona_local())
        hoy = local.strftime("%Y-%m-%d")
        if local.hour >= RESUMEN_HORA and est["ultimo_resumen"] != hoy:
            est["ultimo_resumen"] = hoy
            enviar_telegram(resumen(precio, ind or leer_indicadores(), "Resumen diario de Bitcoin"))


def revisar_indicadores(est, ind, precio):
    r1h, r1d = ind["rsi_1h"], ind["rsi_1d"]
    if r1h is not None:
        log(f"RSI 1h {r1h:.0f}" + (f" | 1d {r1d:.0f}" if r1d is not None else ""))
        previa = est["zona_rsi_1h"] or "neutral"
        nueva = zona_rsi(r1h, previa)
        if nueva != previa:
            if nueva == "neutral":
                enviar_telegram(f"El RSI de 1 hora volvió a zona neutral ({r1h:.0f}). "
                                f"Precio: {fmt(precio)}")
            else:
                titulo = "SOBRECOMPRA" if nueva == "sobrecompra" else "SOBREVENTA"
                enviar_telegram(f"Alerta RSI: {titulo}\n\n" + explicar_rsi(r1h, r1d, precio))
        est["zona_rsi_1h"] = nueva

    s1d = sentido_macd(ind["macd_1d"])
    if s1d:
        if est["macd_1d"] and s1d != est["macd_1d"]:
            enviar_telegram(explicar_macd(s1d, "diario", ind, precio))
        est["macd_1d"] = s1d

    s1h = sentido_macd(ind["macd_1h"])
    if s1h:
        if MACD_1H_ALERTAS and est["macd_1h"] and s1h != est["macd_1h"]:
            enviar_telegram(explicar_macd(s1h, "1 hora", ind, precio))
        est["macd_1h"] = s1h

    sm = sentido_medias(ind)
    if sm:
        if est["medias"] and sm != est["medias"]:
            enviar_telegram(explicar_cruce_medias(sm, ind))
        est["medias"] = sm

    lado = lado_ma_larga(ind, est["lado_ma_larga"])
    if lado:
        if est["lado_ma_larga"] and lado != est["lado_ma_larga"]:
            enviar_telegram(explicar_ma_larga(lado, ind, precio))
        est["lado_ma_larga"] = lado


# ---------------------------------------------------------------- comandos de Telegram
COMANDOS = [
    ("precio", "Precio actual y cambio en 1 h y 24 h"),
    ("estado", "Resumen completo con indicadores y qué considerar"),
    ("ayuda", "Lista de comandos"),
]
SINONIMOS = {
    "precio": "precio", "p": "precio", "btc": "precio", "bitcoin": "precio",
    "estado": "estado", "resumen": "estado", "e": "estado", "señal": "estado",
    "senal": "estado", "sugerencia": "estado", "indicadores": "estado",
    "ayuda": "ayuda", "help": "ayuda", "start": "ayuda", "comandos": "ayuda",
}


def interpretar_comando(texto):
    """'/precio@MiBot' -> 'precio'. Acepta también la palabra sin diagonal."""
    if not texto:
        return None
    palabra = texto.strip().split()[0].lower() if texto.strip() else ""
    palabra = palabra.lstrip("/").split("@")[0]
    return SINONIMOS.get(palabra)


def texto_precio():
    precio, fuente = precio_actual()
    if precio is None:
        return "No pude obtener el precio ahora mismo. Intenta de nuevo en unos minutos."
    lineas = [f"Bitcoin: {fmt(precio)} ({fuente})"]
    v = velas("1h", 25)
    if v and len(v) >= 2:
        hace_1h = v[-1][1]   # apertura de la vela en curso
        hace_24h = v[0][1]   # apertura de hace ~24 velas
        for etiqueta, ref in (("1 h", hace_1h), ("24 h", hace_24h)):
            cambio = (precio - ref) / ref * 100
            lineas.append(f"Cambio {etiqueta}: {cambio:+.1f}% (desde {fmt(ref)})")
    lineas.append(f"Niveles de alerta: bajo {fmt(NIVEL_BAJO)}, alto {fmt(NIVEL_ALTO)}")
    lineas.append(datetime.now(zona_local()).strftime("Hora: %d/%m %H:%M"))
    lineas += ["", "Para el análisis completo escribe /estado"]
    return "\n".join(lineas)


def texto_estado():
    precio, _ = precio_actual()
    return resumen(precio, leer_indicadores(), "Estado de Bitcoin (a pedido)")


def texto_ayuda():
    lineas = ["Comandos del monitor de Bitcoin:"]
    lineas += [f"/{c} - {d}" for c, d in COMANDOS]
    lineas += ["", "Además te aviso solo cuando pase algo importante, y te mando "
               "un resumen cada día."]
    if ESCUCHAR_SEG <= 0:
        lineas.append("Puedo tardar unos minutos en contestar.")
    return "\n".join(lineas)


RESPUESTAS = {"precio": texto_precio, "estado": texto_estado, "ayuda": texto_ayuda}


def registrar_comandos(est):
    """Pone el menú de comandos en Telegram (una sola vez)."""
    if est.get("comandos_registrados"):
        return
    lista = [{"command": c, "description": d} for c, d in COMANDOS]
    if telegram_api("setMyCommands", {"commands": json.dumps(lista)}) is not None:
        est["comandos_registrados"] = True


def atender_comandos(est, espera=0):
    """Lee los mensajes nuevos del bot (esperando hasta `espera` segundos si no
    hay ninguno) y contesta los comandos del chat autorizado. Devuelve cuántos
    contestó."""
    datos = {"timeout": max(0, int(espera)), "allowed_updates": json.dumps(["message"])}
    if est.get("telegram_offset"):
        datos["offset"] = est["telegram_offset"]
    updates = telegram_api("getUpdates", datos, timeout=max(0, int(espera)) + 15)
    if not updates:
        return 0
    # Telegram da por leídos los mensajes cuando se pide el siguiente offset.
    est["telegram_offset"] = max(u["update_id"] for u in updates) + 1
    pedidos = []  # (chat_id, comando)
    for u in updates:
        msg = u.get("message") or {}
        chat = msg.get("chat") or {}
        chat_id = str(chat.get("id"))
        if time.time() - msg.get("date", 0) > COMANDO_MAX_EDAD_MIN * 60:
            continue  # pedido viejo (p. ej. si el monitor estuvo parado)
        if chat_id not in CHATS_AUTORIZADOS:
            atender_desconocido(est, chat_id, chat)
            continue
        cmd = interpretar_comando(msg.get("text"))
        if cmd is None and msg.get("text"):
            cmd = "ayuda"  # cualquier otro texto: mostrar los comandos
        if cmd and (chat_id, cmd) not in pedidos:
            pedidos.append((chat_id, cmd))  # lo mismo varias veces: una respuesta basta
    cache = {}  # si dos personas piden lo mismo, se calcula una vez
    for chat_id, cmd in pedidos:
        log(f"Comando de Telegram: /{cmd}" + ("" if chat_id == TELEGRAM_CHAT_ID else " (amigo)"))
        try:
            if cmd not in cache:
                cache[cmd] = RESPUESTAS[cmd]()
            enviar_telegram(cache[cmd], chat_id)
        except Exception as e:  # noqa: BLE001
            log(f"Error al contestar /{cmd}: {e!r}")
    # Confirmar lo leído aunque la corrida termine aquí.
    telegram_api("getUpdates", {"offset": est["telegram_offset"], "timeout": 0})
    return len(pedidos)


def atender_desconocido(est, chat_id, chat):
    """Alguien no autorizado le escribió al bot: se le dice su chat id y se
    avisa al dueño (una sola vez por persona)."""
    avisados = est.setdefault("desconocidos_avisados", [])
    if not chat_id or chat_id == "None" or chat_id in avisados:
        return
    avisados.append(chat_id)
    del avisados[:-50]
    log("Mensaje de un chat no autorizado (ignorado).")
    nombre = " ".join(filter(None, [chat.get("first_name"), chat.get("last_name")])) or chat.get("title") or ""
    usuario = f" (@{chat['username']})" if chat.get("username") else ""
    enviar_telegram("Este bot es privado y por ahora no puede contestarte.\n"
                    f"Tu chat id es: {chat_id}\n"
                    "Si conoces al dueño, mándaselo para que te agregue.", chat_id)
    enviar_telegram(f"{nombre or 'Alguien'}{usuario} le escribió al bot y no está autorizado.\n"
                    f"Su chat id es: {chat_id}\n\n"
                    "Si quieres que pueda pedir /precio y /estado, agrega ese número al "
                    "secreto CHATS_AUTORIZADOS en GitHub (Settings > Secrets and variables > "
                    "Actions), separado por comas si hay varios.")


def escuchar(est, segundos):
    """Contesta comandos durante `segundos` (long polling: responde al instante)."""
    fin = time.time() + segundos
    atender_comandos(est, 0)
    while (restante := fin - time.time()) > 1:
        atender_comandos(est, min(50, restante))
        guardar_estado(est)


# ---------------------------------------------------------------- estado en archivo
def cargar_estado():
    est = estado_inicial()
    try:
        with open(ESTADO_ARCHIVO, encoding="utf-8") as f:
            est.update(json.load(f))
    except FileNotFoundError:
        pass
    except Exception as e:  # noqa: BLE001
        log(f"No pude leer {ESTADO_ARCHIVO} ({e}); empiezo de cero.")
    return est


def guardar_estado(est):
    tmp = ESTADO_ARCHIVO + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(est, f, indent=1)
    os.replace(tmp, ESTADO_ARCHIVO)


# ---------------------------------------------------------------- modos
def monitor():
    """Monitor continuo: revisa cada INTERVALO_SEG segundos para siempre."""
    est = cargar_estado()
    historial = []
    while True:
        try:
            revisar(est, historial)
            guardar_estado(est)
            registrar_comandos(est)
            # En vez de dormir, escucha comandos: así contesta al instante.
            escuchar(est, INTERVALO_SEG)
        except Exception as e:  # noqa: BLE001  # un error raro no debe tumbar el monitor
            log(f"Error inesperado: {e!r}")
            time.sleep(INTERVALO_SEG)


def una_vez():
    """Una sola revisión, guardando el estado en ESTADO_ARCHIVO entre corridas."""
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        # Sin Telegram no tiene sentido revisar: así, cuando se configure, el
        # primer mensaje será el de arranque.
        log("Faltan TELEGRAM_TOKEN o TELEGRAM_CHAT_ID (Settings > Secrets). No reviso.")
        return
    est = cargar_estado()
    actualizar_niveles(est)
    # Primero los pedidos que llegaron desde la corrida anterior.
    try:
        registrar_comandos(est)
        atender_comandos(est)
    except Exception as e:  # noqa: BLE001
        log(f"Error con los comandos: {e!r}")
    revisar(est, forzar_indicadores=True)
    guardar_estado(est)
    if ESCUCHAR_SEG > 0:
        log(f"Escuchando comandos {ESCUCHAR_SEG} s...")
        try:
            escuchar(est, ESCUCHAR_SEG)
        except Exception as e:  # noqa: BLE001
            log(f"Error con los comandos: {e!r}")
        guardar_estado(est)


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--resumen" in args or "--rsi" in args:
        actualizar_niveles(cargar_estado())
        p, _ = precio_actual()
        texto = resumen(p, leer_indicadores())
        print(texto)
        if "--enviar" in args:
            enviar_telegram(texto)
    elif "--chat-id" in args:
        mostrar_chat_id()
    elif "--prueba" in args:
        p, _ = precio_actual()
        ok = enviar_telegram(f"Prueba del monitor de Bitcoin. Precio: {fmt(p) if p else 'sin datos'}")
        print("Enviado." if ok else "No se pudo enviar.")
        sys.exit(0 if ok else 1)
    elif "--una-vez" in args:
        una_vez()
    else:
        try:
            monitor()
        except KeyboardInterrupt:
            log("Monitor detenido.")

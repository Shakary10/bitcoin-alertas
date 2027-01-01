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
  7. Señal de trading por tendencia (swing: días a semanas), con velas diarias
     cerradas: lee la tendencia (promedios de 20 y 50 días, su pendiente, si los
     máximos y mínimos van subiendo o bajando, y su fuerza con el ADX) y la
     combina con el MACD y el RSI en COMPRAR / VENDER / ESPERAR, con confianza,
     stop loss y objetivos (según el ATR). Avisa cuando cambia (máximo una vez al
     día) y cuando el precio toca el stop o un objetivo. SENAL_ALERTAS=0 la calla.
  8. Plan de entrada de cada usuario (/entrada 51600 47600): avisa cuando un día
     CIERRA arriba del primer precio (y si la señal también dice COMPRAR), y
     cuando el precio baja del segundo, para seguir esperando. Si el mercado se
     aleja de esos precios, propone dos nuevos (se aceptan con /entrada_nueva).
  9. Rebotes cortos (/rebote), con velas de 1 hora: tras una caída de 8 % o más en
     3 días, avisa cuando el precio CONFIRMA que va subiendo, con compra, venta,
     stop y monto ya con comisiones, y luego avisa cuándo salir.
 10. Resumen diario a la hora RESUMEN_HORA (sirve también para saber que el
     monitor sigue vivo).

Además contesta a pedido. Escríbele al bot en Telegram:
  /precio   precio actual y cambio en 1 hora y 24 horas
  /senal    señal de trading con su plan (stop loss y objetivos)
  /estado   resumen completo con indicadores y qué considerar
  /presupuesto  cuánto tiene cada quien para invertir (p. ej. /presupuesto 2000)
  /riesgo   % del presupuesto que arriesga por operación (RIESGO_PCT, 1 por defecto)
  /entrada  sus dos precios para decidir cuándo entrar (p. ej. /entrada 51600 47600)
  /rebote   avisos de rebotes cortos: monto, comisión, encender o apagar
  /ayuda    lista de comandos
Con el presupuesto, cada señal le dice a esa persona (solo a ella) cuánto comprar,
cuánto ganaría en los objetivos y cuánto perdería en el stop. Se guarda cifrado.
Responde al chat de TELEGRAM_CHAT_ID y a los de CHATS_AUTORIZADOS (ids separados
por comas, para amigos), que también reciben las alertas automáticas. Si alguien más le escribe, le dice su chat id y te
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
  python3 bitcoin_alertas.py --senal        # muestra la señal de trading (comprar / vender / esperar)
  python3 bitcoin_alertas.py --resumen --enviar   # ...y los manda por Telegram
  python3 bitcoin_alertas.py --una-vez      # una sola revisión (para cron / GitHub Actions)
  python3 bitcoin_alertas.py                # monitor continuo (PC, Raspberry Pi o servidor)
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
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
# Otras personas que reciben las alertas y pueden pedir /precio y /estado.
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

# Señal de compra/venta por tendencia (swing trading, velas diarias).
SENAL_ALERTAS = _env("SENAL_ALERTAS", 1, int)   # 0 = no avisar cambios de señal (sigue en /senal y /estado)
SENAL_ADX_MIN = _env("SENAL_ADX_MIN", 20.0)     # fuerza mínima de tendencia para sugerir comprar o vender
SENAL_STOP_ATR = _env("SENAL_STOP_ATR", 2.5)    # distancia del stop loss, en "días normales" de movimiento (ATR)

# Presupuesto de cada usuario (/presupuesto): % de su dinero que arriesga por operación.
RIESGO_PCT = _env("RIESGO_PCT", 1.0)
POSICION_MAX_PCT = _env("POSICION_MAX_PCT", 50.0)  # nunca más de este % del presupuesto en una operación
# Rebotes cortos (/rebote): operaciones chicas de horas a días.
REBOTE_CAIDA_PCT = 8.0       # caída mínima desde el máximo de 3 días
REBOTE_CONFIRMA_H = 8        # el cierre debe superar el máximo de estas horas
REBOTE_RR = 1.5              # objetivo = 1.5 veces la distancia al stop
REBOTE_STOP_PCT = (1.0, 6.0)  # distancia mínima y máxima del stop
REBOTE_DIAS = 7              # si en 7 días no toca nada, salir
REBOTE_PARTE_PCT = _env("REBOTE_PARTE_PCT", 15.0)        # % del presupuesto por rebote, como máximo
REBOTE_COMISION_PCT = _env("REBOTE_COMISION_PCT", 0.5)   # comisión al comprar y otra vez al vender
PRESUPUESTO_MIN = 10  # dólares; menos que esto seguramente es un error al escribir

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


def enviar_alerta(texto, est=None, contexto=None):
    """Alertas automáticas y resumen diario: al dueño y a todos los amigos de
    CHATS_AUTORIZADOS. Con `contexto` (señal, stop u objetivo) a cada quien se
    le agrega su parte personal según SU presupuesto: nadie ve el de otro.
    Devuelve True si al dueño le llegó."""
    perfiles = leer_perfiles(est) if contexto and est is not None else {}

    def con_extra(chat_id):
        extra = bloque_personal(perfiles.get(chat_id), contexto) if contexto else []
        return texto + ("\n\n" + "\n".join(extra) if extra else "")

    ok = enviar_telegram(con_extra(TELEGRAM_CHAT_ID), TELEGRAM_CHAT_ID or None)
    for chat_id in sorted(CHATS_AUTORIZADOS - {TELEGRAM_CHAT_ID}):
        enviar_telegram(con_extra(chat_id), chat_id)
    return ok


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
    """Velas de BTC/USD como lista de (inicio_ts, apertura, cierre, máximo, mínimo),
    de la más vieja a la más nueva. La última es la vela en curso (aún no cerrada).
    intervalo: '1m', '1h' o '1d'. Prueba Binance y luego Coinbase."""
    try:
        datos = http_json(f"{BINANCE_KLINES}?symbol=BTCUSDT&interval={intervalo}&limit={cantidad}")
        return [(int(v[0]) // 1000, float(v[1]), float(v[4]), float(v[2]), float(v[3])) for v in datos]
    except Exception as e:  # noqa: BLE001
        log(f"Velas {intervalo} de Binance fallaron: {e}")
    try:
        datos = http_json(f"{COINBASE_VELAS}?granularity={SEGUNDOS[intervalo]}")
        # Coinbase: [inicio, mínimo, máximo, apertura, cierre, volumen], de la más nueva a la más vieja
        datos.sort(key=lambda v: v[0])
        return [(int(v[0]), float(v[3]), float(v[4]), float(v[2]), float(v[1])) for v in datos][-cantidad:]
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


def leer_indicadores(est=None):
    """Descarga velas 1h y 1d y calcula todo. Cada valor puede ser None.
    `est` (el estado guardado) dice cuál es la señal vigente."""
    previa = ((est if est is not None else cargar_estado()).get("senal") or {}).get("tipo")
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
        "senal": calcular_senal(v1d[:-1], previa) if v1d else None,
        "velas_1h": v1h,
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


# ---------------------------------------------------------------- tendencia y señal
# Señal para swing trading (operaciones de días a semanas) con velas diarias
# cerradas: solo cambia una vez al día como máximo, así no hay avisos de más.
def calcular_atr_adx(v, n=14):
    """ATR (cuánto se mueve el precio en un día normal) y ADX (fuerza de la
    tendencia, de Wilder), con +DI / -DI. Devuelve (atr, adx, +di, -di) o None."""
    if not v or len(v) < 2 * n + 1:
        return None
    tr, mas, menos = [], [], []
    for previa, vela in zip(v, v[1:]):
        alto, bajo, cierre_previo = vela[3], vela[4], previa[2]
        tr.append(max(alto - bajo, abs(alto - cierre_previo), abs(bajo - cierre_previo)))
        sube, baja = alto - previa[3], previa[4] - bajo
        mas.append(sube if sube > baja and sube > 0 else 0.0)
        menos.append(baja if baja > sube and baja > 0 else 0.0)
    s_tr, s_mas, s_menos = sum(tr[:n]), sum(mas[:n]), sum(menos[:n])

    def direccionales():
        di_mas = 100 * s_mas / s_tr if s_tr else 0.0
        di_menos = 100 * s_menos / s_tr if s_tr else 0.0
        dx = 100 * abs(di_mas - di_menos) / (di_mas + di_menos) if di_mas + di_menos else 0.0
        return di_mas, di_menos, dx

    di_mas, di_menos, dx = direccionales()
    dxs = [dx]
    for i in range(n, len(tr)):
        s_tr += tr[i] - s_tr / n
        s_mas += mas[i] - s_mas / n
        s_menos += menos[i] - s_menos / n
        di_mas, di_menos, dx = direccionales()
        dxs.append(dx)
    adx = sum(dxs[:n]) / n
    for dx in dxs[n:]:
        adx = (adx * (n - 1) + dx) / n
    return s_tr / n, adx, di_mas, di_menos


def puntos_de_giro(v, k=3, dias=120):
    """Máximos y mínimos de giro (swing): una vela cuyo máximo (o mínimo) es el
    más alto (o bajo) de las k velas a cada lado. Devuelve (máximos, mínimos)."""
    v = v[-dias:]
    altos, bajos = [], []
    for i in range(k, len(v) - k):
        ventana = v[i - k:i + k + 1]
        if v[i][3] == max(x[3] for x in ventana):
            altos.append(v[i][3])
        if v[i][4] == min(x[4] for x in ventana):
            bajos.append(v[i][4])
    return altos, bajos


def estructura_precio(v):
    """+1 si los máximos y mínimos van subiendo (o el cierre rompió el último
    máximo), -1 si van bajando (o rompió el último mínimo), 0 si es mixto."""
    altos, bajos = puntos_de_giro(v)
    if not altos or not bajos:
        return 0, "sin suficientes giros para leer la estructura"
    cierre = v[-1][2]
    if cierre < bajos[-1]:
        return -1, f"el precio rompió el último piso ({fmt(bajos[-1])})"
    if cierre > altos[-1]:
        return 1, f"el precio rompió el último techo ({fmt(altos[-1])})"
    if len(altos) < 2 or len(bajos) < 2:
        return 0, "sin suficientes giros para leer la estructura"
    techos = "más altos" if altos[-1] > altos[-2] else "más bajos"
    pisos = "más altos" if bajos[-1] > bajos[-2] else "más bajos"
    if techos == pisos == "más altos":
        return 1, "cada subida llega más arriba y cada bajada se queda más arriba"
    if techos == pisos == "más bajos":
        return -1, "cada subida se queda más abajo y cada bajada llega más abajo"
    return 0, f"techos {techos} pero pisos {pisos}: estructura mixta"


def _redondo(x):
    return round(x, -2)


def calcular_senal(v, previa=None):
    """Lee la tendencia con velas diarias CERRADAS y la combina con el impulso
    (MACD) y el RSI en una señal: 'comprar', 'vender' o 'esperar'.
    `previa` es la señal vigente: para ENTRAR se pide que todo coincida, pero
    para SEGUIR basta con que la mayoría de la tendencia siga a favor. Así la
    señal no va y viene con cada pequeño cambio del MACD o del RSI.
    Devuelve un diccionario, o None si faltan datos."""
    if not v or len(v) < 60:
        return None
    c = [x[2] for x in v]
    cierre = c[-1]
    e20, e50 = ema(c, 20), ema(c, 50)
    aa = calcular_atr_adx(v)
    macd = calcular_macd(c)
    rsi = calcular_rsi(c, RSI_PERIODO)
    if not e20 or not e50 or aa is None or len(macd) < 2 or rsi is None:
        return None
    atr, adx, di_mas, di_menos = aa
    pendiente = (e20[-1] - e20[-6]) / e20[-6] * 100  # cambio de la media de 20 en 5 días
    est_p, est_txt = estructura_precio(v)
    ma200 = sma(c, MA_LARGA)

    # Cinco lecturas de la tendencia: +1 subida, -1 bajada, 0 neutra.
    votos = [
        (1 if cierre > e50[-1] else -1,
         f"precio {'arriba' if cierre > e50[-1] else 'abajo'} de su promedio de 50 días ({fmt(e50[-1])})"),
        (1 if e20[-1] > e50[-1] else -1,
         f"promedio de 20 días {'arriba' if e20[-1] > e50[-1] else 'abajo'} del de 50"),
        (1 if pendiente > 1 else -1 if pendiente < -1 else 0,
         f"promedio de 20 días {'subiendo' if pendiente > 1 else 'bajando' if pendiente < -1 else 'plano'} "
         f"({pendiente:+.1f}% en 5 días)"),
        (est_p, est_txt),
        (1 if di_mas > di_menos else -1,
         f"{'los compradores' if di_mas > di_menos else 'los vendedores'} dominan los movimientos diarios"),
    ]
    puntos = sum(p for p, _ in votos)
    tendencia = "alcista" if puntos >= 3 else "bajista" if puntos <= -3 else "lateral"
    fuerza = "fuerte" if adx >= 30 else "clara" if adx >= SENAL_ADX_MIN else "débil"
    hist, hist_previo = macd[-1][2], macd[-2][2]
    impulso = "alcista" if hist > 0 else "bajista"

    senal, motivo = "esperar", ""
    if previa == "comprar" and puntos >= 1:
        senal = "comprar"
    elif previa == "vender" and puntos <= -1:
        senal = "vender"
    elif tendencia == "alcista" and adx >= SENAL_ADX_MIN:
        if rsi >= RSI_ALTO:
            motivo = (f"la tendencia es de subida, pero el RSI diario ({rsi:.0f}) dice que subió "
                      "demasiado rápido. Mejor esperar un retroceso para comprar más barato.")
        elif hist <= 0:
            motivo = ("la tendencia es de subida, pero el impulso (MACD) todavía es de bajada. "
                      "Falta que el impulso vuelva a ser de subida para confirmar.")
        else:
            senal = "comprar"
    elif tendencia == "bajista" and adx >= SENAL_ADX_MIN:
        if rsi <= RSI_BAJO:
            motivo = (f"la tendencia es de bajada, pero el RSI diario ({rsi:.0f}) dice que cayó "
                      "demasiado rápido. Vender ahora sería vender en pánico, en lo más bajo; y "
                      "tampoco es momento de comprar. Suele venir un rebote: mejor esperarlo.")
        elif hist >= 0:
            motivo = ("la tendencia es de bajada, pero el impulso (MACD) ya es de subida. "
                      "Puede ser un rebote o el inicio de un cambio: falta confirmación.")
        else:
            senal = "vender"
    elif tendencia == "lateral":
        motivo = ("no hay una tendencia clara: el precio va de lado o las lecturas se "
                  "contradicen. En estos momentos las señales fallan más.")
    else:
        motivo = (f"la tendencia apunta a {'subida' if tendencia == 'alcista' else 'bajada'}, "
                  f"pero todavía es débil (fuerza {adx:.0f}, hace falta {SENAL_ADX_MIN:g}).")

    confianza = None
    if senal != "esperar":
        s = 1 if senal == "comprar" else -1
        a_favor = sum([
            abs(puntos) == 5,                                  # todas las lecturas de acuerdo
            adx >= 25,                                         # tendencia con fuerza
            (hist - hist_previo) * s > 0,                      # impulso creciendo a favor
            ma200 is not None and (cierre - ma200) * s > 0,    # del lado correcto de la media de 200
            (40 <= rsi <= 65) if s > 0 else (35 <= rsi <= 60),  # RSI con espacio para moverse
        ])
        confianza = "alta" if a_favor >= 4 else "media" if a_favor >= 2 else "baja"

    distancia = SENAL_STOP_ATR * atr
    s = -1 if senal == "vender" else 1
    return {
        "senal": senal, "confianza": confianza, "motivo": motivo,
        "tendencia": tendencia, "puntos": puntos, "fuerza": fuerza, "adx": adx,
        "impulso": impulso, "rsi": rsi, "atr": atr, "cierre": cierre, "ma200": ma200,
        "votos": votos, "fecha": datetime.fromtimestamp(v[-1][0], timezone.utc).strftime("%Y-%m-%d"),
        "recientes": v[-10:],  # para proponer precios de entrada
        # Comprar: stop abajo, objetivos arriba. Vender: al revés.
        "stop": _redondo(cierre - s * distancia),
        "obj1": _redondo(cierre + s * distancia),
        "obj2": _redondo(cierre + s * 2 * distancia),
    }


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


NOMBRE_SENAL = {"comprar": "COMPRAR", "vender": "VENDER", "esperar": "ESPERAR"}


def _pct(nivel, base):
    return f"{(nivel - base) / base * 100:+.1f}%"


def _flecha(p):
    return "↑" if p > 0 else "↓" if p < 0 else "→"


def plan_vigente(est, sig=None):
    """El plan guardado (niveles fijados el día que empezó la señal), si sigue
    siendo la misma señal."""
    plan = (est or {}).get("senal")
    if plan and (sig is None or plan.get("tipo") == sig["senal"]):
        return plan
    return None


def explicar_senal(sig, plan=None, precio=None, titulo=None):
    """Mensaje completo de la señal: qué sugiere, por qué y qué considerar."""
    nombre = NOMBRE_SENAL[sig["senal"]]
    if titulo is None:
        titulo = f"Señal de trading: {nombre}"
        if sig["confianza"]:
            titulo += f" (confianza {sig['confianza']})"
    plan = plan or {"precio": sig["cierre"], "stop": sig["stop"], "obj1": sig["obj1"],
                    "obj2": sig["obj2"], "desde": sig["fecha"]}
    base = plan["precio"]
    lineas = [titulo, "Pensada para operaciones de días a semanas, con velas diarias."]
    if precio:
        lineas.append(f"Precio: {fmt(precio)}")
    if sig["senal"] != "esperar" and plan.get("desde") and plan["desde"] != sig["fecha"]:
        lineas.append(f"Vigente desde el {plan['desde'][8:10]}/{plan['desde'][5:7]} a {fmt(base)}.")
    lineas += [
        "",
        f"Tendencia: {sig['tendencia']}, fuerza {sig['adx']:.0f} ({sig['fuerza']}). "
        f"La fuerza va de 0 a 100: menos de {SENAL_ADX_MIN:g} es un mercado sin dirección.",
        "Lo que veo:",
    ]
    lineas += [f"{_flecha(p)} {texto}" for p, texto in sig["votos"]]
    lineas.append(f"{_flecha(1 if sig['impulso'] == 'alcista' else -1)} impulso (MACD) de "
                  f"{'subida' if sig['impulso'] == 'alcista' else 'bajada'}")
    lineas.append(f"RSI diario: {sig['rsi']:.0f}")
    lineas.append("")

    if sig["senal"] == "comprar":
        lineas += [
            "Qué considerar si quieres comprar:",
            "- Comprar por partes (2 o 3 compras), no todo de una vez.",
            f"- Stop loss: {fmt(plan['stop'])} ({_pct(plan['stop'], base)}). Si baja hasta ahí, "
            "la idea falló: vender para cortar la pérdida pequeña antes de que crezca.",
            f"- Objetivo 1: {fmt(plan['obj1'])} ({_pct(plan['obj1'], base)}). Tomar parte de la "
            "ganancia y subir el stop a tu precio de compra.",
            f"- Objetivo 2: {fmt(plan['obj2'])} ({_pct(plan['obj2'], base)}).",
            "- Regla de oro: que una operación que sale mal no te cueste más del 1 o 2% de "
            "todo tu dinero.",
        ]
    elif sig["senal"] == "vender":
        lineas += [
            "Qué considerar:",
            "- Si tienes Bitcoin: pensar en vender una parte (o todo) para proteger tu dinero.",
            "- Si no tienes: no es momento de comprar.",
            f"- La señal se cancela si sube a {fmt(plan['stop'])} ({_pct(plan['stop'], base)}): "
            "la bajada habría perdido fuerza.",
            f"- Zonas a vigilar si cae: {fmt(plan['obj1'])} ({_pct(plan['obj1'], base)}) y "
            f"{fmt(plan['obj2'])} ({_pct(plan['obj2'], base)}). Para volver a comprar, mejor "
            "esperar a que la señal cambie.",
        ]
    else:
        lineas += [
            "Por qué esperar: " + sig["motivo"],
            "Qué considerar:",
            "- No hacer nada también es una decisión: ahora no hay ventaja clara.",
            "- Si ya tienes una operación abierta, respeta tu stop loss.",
            "- Te aviso cuando la señal cambie a comprar o vender.",
        ]
    lineas += ["", "La señal usa el cierre de cada día (6 pm hora de México), así que cambia "
               "como mucho una vez al día.", AVISO]
    return "\n".join(lineas)


def linea_senal(sig, est=None):
    """Bloque corto de la señal para /estado y el resumen diario."""
    if sig is None:
        return ["Señal de trading: sin datos suficientes ahora mismo."]
    plan = plan_vigente(est, sig)
    titulo = f"Señal de trading (días a semanas): {NOMBRE_SENAL[sig['senal']]}"
    if sig["confianza"]:
        titulo += f", confianza {sig['confianza']}"
    lineas = [titulo, f"Tendencia {sig['tendencia']}, fuerza {sig['adx']:.0f} ({sig['fuerza']})."]
    terminado = (est or {}).get("senal") or {}
    if terminado.get("tipo") in ("stop", "cumplido"):
        lineas.append("El plan anterior ya terminó ("
                      + ("tocó el stop" if terminado["tipo"] == "stop" else "llegó al objetivo 2")
                      + "). Con el próximo cierre diario armo uno nuevo.")
    elif sig["senal"] != "esperar":
        p = plan or {"precio": sig["cierre"], "stop": sig["stop"], "obj1": sig["obj1"],
                     "obj2": sig["obj2"]}
        etiqueta = "Stop loss" if sig["senal"] == "comprar" else "Se cancela arriba de"
        lineas.append(f"{etiqueta} {fmt(p['stop'])} | objetivos {fmt(p['obj1'])} y {fmt(p['obj2'])}")
    else:
        lineas.append("Por qué: " + sig["motivo"])
    lineas.append("Detalle y plan: /senal")
    return lineas


def revisar_senal(est, sig, precio):
    """Avisa cuando cambia la señal. Solo puede cambiar con una vela diaria
    nueva, así que manda como mucho un aviso de señal al día."""
    if sig is None:
        return
    plan = est.get("senal")
    if plan and plan.get("tipo") == sig["senal"]:
        return
    if plan and plan.get("fecha") == sig["fecha"]:
        return  # ya se decidió con esta vela (evita ir y venir entre fuentes de datos)
    primera = plan is None
    est["senal"] = {"tipo": sig["senal"], "fecha": sig["fecha"], "desde": sig["fecha"],
                    "precio": sig["cierre"], "stop": sig["stop"], "obj1": sig["obj1"],
                    "obj2": sig["obj2"], "avisos": []}
    log(f"Señal: {sig['senal']} (tendencia {sig['tendencia']}, fuerza {sig['adx']:.0f})")
    if not SENAL_ALERTAS:
        return
    if primera:
        titulo = (f"Nuevo: señal de trading por tendencia. Hoy dice: {NOMBRE_SENAL[sig['senal']]}"
                  + (f" (confianza {sig['confianza']})" if sig["confianza"] else ""))
    else:
        titulo = (f"Cambio de señal: {NOMBRE_SENAL.get(plan.get('tipo'), 'FIN DEL PLAN')} → "
                  f"{NOMBRE_SENAL[sig['senal']]}"
                  + (f" (confianza {sig['confianza']})" if sig["confianza"] else ""))
    enviar_alerta(explicar_senal(sig, precio=precio, titulo=titulo), est,
                  {"tipo": "senal", "sig": sig, "plan": None, "precio": precio})


def revisar_plan(est, precio):
    """Con el precio de cada revisión: avisa (una vez) si se toca el stop loss
    o un objetivo de la señal vigente."""
    plan = est.get("senal") or {}
    tipo = plan.get("tipo")
    if tipo not in ("comprar", "vender") or not precio:
        return
    avisos = plan.setdefault("avisos", [])
    compra = tipo == "comprar"

    def toca(nivel):
        return precio <= nivel if compra else precio >= nivel

    def pasa(nivel):  # en la dirección de los objetivos
        return precio >= nivel if compra else precio <= nivel

    entrada = fmt(plan["precio"])
    if toca(plan["stop"]):
        if compra:
            texto = (f"Bitcoin bajó a {fmt(precio)} y tocó el stop loss de la señal de COMPRAR "
                     f"({fmt(plan['stop'])}).\nLa idea de subida falló. El plan era vender ahí para "
                     "que la pérdida no crezca.")
        else:
            texto = (f"Bitcoin subió a {fmt(precio)}, por encima de {fmt(plan['stop'])}: la señal de "
                     "VENDER se cancela. La bajada perdió fuerza.")
        texto += "\nCon el próximo cierre diario (6 pm) te digo la nueva señal.\n" + AVISO
        plan["tipo"] = "stop"  # el plan terminó: la próxima vela diaria decide de nuevo
        enviar_alerta(texto, est, {"tipo": "stop", "plan": dict(plan, tipo=tipo), "precio": precio})
        return
    if pasa(plan["obj1"]) and "obj1" not in avisos:
        avisos.append("obj1")
        if compra:
            enviar_alerta(f"Bitcoin llegó a {fmt(precio)}: objetivo 1 ({fmt(plan['obj1'])}) de la "
                            f"señal de COMPRAR (desde {entrada}).\nQué considerar: tomar parte de la "
                            f"ganancia y subir tu stop loss a {entrada}, así ya no puedes perder en "
                            "esta operación.\n" + AVISO, est,
                          {"tipo": "obj1", "plan": plan, "precio": precio})
        else:
            enviar_alerta(f"Bitcoin bajó a {fmt(precio)}: primera zona ({fmt(plan['obj1'])}) de la "
                            f"señal de VENDER (desde {entrada}).\nSi vendiste, ya protegiste dinero. "
                            "Para volver a comprar, mejor esperar a que la señal cambie.\n" + AVISO)
    if pasa(plan["obj2"]) and "obj2" not in avisos:
        avisos.append("obj2")
        plan["tipo"] = "cumplido"  # la próxima vela diaria arma un plan nuevo
        enviar_alerta(f"Bitcoin llegó a {fmt(precio)}: objetivo 2 ({fmt(plan['obj2'])}) de la señal "
                        f"de {NOMBRE_SENAL[tipo]}. El plan se cumplió.\n"
                        + ("Qué considerar: tomar otra parte de la ganancia." if compra else
                           "La caída ya fue grande: suele venir un rebote.")
                        + "\nCon el cierre del día te digo la nueva señal.\n" + AVISO, est,
                        {"tipo": "obj2", "plan": dict(plan, tipo=tipo), "precio": precio})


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


def resumen(precio, ind, titulo="Resumen de Bitcoin", est=None):
    lineas = [titulo]
    if precio:
        lineas.append(f"Precio: {fmt(precio)}")
    lineas += [""] + linea_senal(ind["senal"], est if est is not None else cargar_estado()) + ["", "Indicadores:"]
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
        "senal": None,
    }


def cambio_en_ventana(precio, historial):
    """(cambio_pct, precio_ref, minutos) comparando con hace VENTANA_MIN minutos.
    Usa velas de 1 minuto (funciona aunque el monitor solo corra cada 5-30 min) y,
    si no hay, el historial propio."""
    v = velas("1m", min(VENTANA_MIN + 1, 1000))
    if v and len(v) >= 2:
        inicio, referencia = v[0][0], v[0][1]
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
        ind = leer_indicadores(est)
        if ind["rsi_1h"] is not None:
            est["zona_rsi_1h"] = zona_rsi(ind["rsi_1h"])
        est["macd_1h"] = sentido_macd(ind["macd_1h"])
        est["macd_1d"] = sentido_macd(ind["macd_1d"])
        est["medias"] = sentido_medias(ind)
        est["lado_ma_larga"] = lado_ma_larga(ind)
        if ind["senal"]:
            sig = ind["senal"]
            est["senal"] = {"tipo": sig["senal"], "fecha": sig["fecha"], "desde": sig["fecha"],
                            "precio": sig["cierre"], "stop": sig["stop"], "obj1": sig["obj1"],
                            "obj2": sig["obj2"], "avisos": []}
        est["ultima_revision_ind"] = ahora
        est["iniciado"] = True
        # El mensaje de inicio ya es un resumen: no mandar otro hoy.
        if datetime.now(zona_local()).hour >= RESUMEN_HORA:
            est["ultimo_resumen"] = datetime.now(zona_local()).strftime("%Y-%m-%d")
        enviar_alerta(resumen(precio, ind, f"Monitor de Bitcoin iniciado ({fuente}).", est), est,
                      contexto_resumen(est, ind, precio))
        return

    # Regla 1: nivel bajo
    if precio < NIVEL_BAJO and not est["alerta_bajo"]:
        est["alerta_bajo"] = True
        enviar_alerta(f"BTC bajó de {fmt(NIVEL_BAJO)}. Precio actual: {fmt(precio)}\n"
                        + explicar_niveles() + "\nEscribe /estado para ver los indicadores.")
    elif precio > NIVEL_BAJO * (1 + HISTERESIS):
        est["alerta_bajo"] = False

    # Regla 2: nivel alto
    if precio > NIVEL_ALTO and not est["alerta_alto"]:
        est["alerta_alto"] = True
        enviar_alerta(f"BTC superó {fmt(NIVEL_ALTO)}. Precio actual: {fmt(precio)}\n"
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
            enviar_alerta(f"BTC {direccion} {abs(cambio):.1f}% en ~{minutos} min.\n"
                            f"De {fmt(referencia)} a {fmt(precio)}")

    # Reglas 4-6: indicadores (cada INDICADORES_REVISION_MIN minutos)
    if forzar_indicadores or ahora - est["ultima_revision_ind"] >= INDICADORES_REVISION_MIN * 60:
        est["ultima_revision_ind"] = ahora
        ind = leer_indicadores(est)
        revisar_indicadores(est, ind, precio)
        revisar_rebote(est, ind["velas_1h"], precio)
    else:
        ind = None

    # Stop loss y objetivos de la señal vigente, con el precio de ahora.
    revisar_plan(est, precio)

    # Regla 7: resumen diario
    if RESUMEN_HORA >= 0:
        local = datetime.now(zona_local())
        hoy = local.strftime("%Y-%m-%d")
        if local.hour >= RESUMEN_HORA and est["ultimo_resumen"] != hoy:
            est["ultimo_resumen"] = hoy
            ind = ind or leer_indicadores(est)
            enviar_alerta(resumen(precio, ind, "Resumen diario de Bitcoin", est), est,
                          contexto_resumen(est, ind, precio))


def revisar_indicadores(est, ind, precio):
    r1h, r1d = ind["rsi_1h"], ind["rsi_1d"]
    if r1h is not None:
        log(f"RSI 1h {r1h:.0f}" + (f" | 1d {r1d:.0f}" if r1d is not None else ""))
        previa = est["zona_rsi_1h"] or "neutral"
        nueva = zona_rsi(r1h, previa)
        if nueva != previa:
            if nueva == "neutral":
                enviar_alerta(f"El RSI de 1 hora volvió a zona neutral ({r1h:.0f}). "
                                f"Precio: {fmt(precio)}")
            else:
                titulo = "SOBRECOMPRA" if nueva == "sobrecompra" else "SOBREVENTA"
                enviar_alerta(f"Alerta RSI: {titulo}\n\n" + explicar_rsi(r1h, r1d, precio))
        est["zona_rsi_1h"] = nueva

    s1d = sentido_macd(ind["macd_1d"])
    if s1d:
        if est["macd_1d"] and s1d != est["macd_1d"]:
            enviar_alerta(explicar_macd(s1d, "diario", ind, precio))
        est["macd_1d"] = s1d

    s1h = sentido_macd(ind["macd_1h"])
    if s1h:
        if MACD_1H_ALERTAS and est["macd_1h"] and s1h != est["macd_1h"]:
            enviar_alerta(explicar_macd(s1h, "1 hora", ind, precio))
        est["macd_1h"] = s1h

    sm = sentido_medias(ind)
    if sm:
        if est["medias"] and sm != est["medias"]:
            enviar_alerta(explicar_cruce_medias(sm, ind))
        est["medias"] = sm

    lado = lado_ma_larga(ind, est["lado_ma_larga"])
    if lado:
        if est["lado_ma_larga"] and lado != est["lado_ma_larga"]:
            enviar_alerta(explicar_ma_larga(lado, ind, precio))
        est["lado_ma_larga"] = lado

    revisar_senal(est, ind["senal"], precio)
    revisar_entradas(est, ind["senal"], precio)


# ---------------------------------------------------------------- presupuesto de cada usuario
# Cada persona le dice al bot cuánto tiene para invertir (/presupuesto). Con eso
# las señales le dicen cuánto comprar, cuánto ganaría en los objetivos y cuánto
# perdería si toca el stop. El presupuesto es personal: solo se le muestra a esa
# persona, nunca sale en los registros de GitHub (que son públicos) y se guarda
# cifrado con una clave derivada de TELEGRAM_TOKEN, que es secreto.
def _clave(uso):
    return hmac.new(TELEGRAM_TOKEN.encode(), b"bitcoin-alertas:" + uso, hashlib.sha256).digest()


def _flujo(clave, nonce, n):
    bloques = []
    for i in range((n + 31) // 32):
        bloques.append(hmac.new(clave, nonce + i.to_bytes(4, "big"), hashlib.sha256).digest())
    return b"".join(bloques)[:n]


def cifrar(obj):
    datos = json.dumps(obj, separators=(",", ":")).encode()
    nonce = secrets.token_bytes(16)
    oculto = bytes(a ^ b for a, b in zip(datos, _flujo(_clave(b"cifrar"), nonce, len(datos))))
    firma = hmac.new(_clave(b"firmar"), nonce + oculto, hashlib.sha256).digest()[:16]
    return base64.b64encode(nonce + firma + oculto).decode()


def descifrar(texto):
    try:
        crudo = base64.b64decode(texto)
        nonce, firma, oculto = crudo[:16], crudo[16:32], crudo[32:]
        esperada = hmac.new(_clave(b"firmar"), nonce + oculto, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(firma, esperada):
            return None  # otra clave (p. ej. cambió el token del bot)
        return json.loads(bytes(a ^ b for a, b in zip(oculto, _flujo(_clave(b"cifrar"), nonce, len(oculto)))))
    except Exception:  # noqa: BLE001
        return None


def leer_perfiles(est):
    """{chat_id: {"monto": dólares, "riesgo": %, "preguntado": bool, "entrada": plan de entrada}}"""
    texto = (est or {}).get("perfiles_cifrado")
    return (descifrar(texto) or {}) if texto else {}


def guardar_perfiles(est, perfiles):
    est["perfiles_cifrado"] = cifrar(perfiles)


def leer_monto(texto):
    """'2000', '$2,000', '2.000', '2k', '2 mil', '1500.50 usd' -> float, o None.
    Devuelve 'pesos' si la persona habla de pesos (los precios están en dólares)."""
    t = (texto or "").strip().lower()
    if re.search(r"\b(mxn|pesos?)\b", t):
        return "pesos"
    t = re.sub(r"\b(usd|us|dlls?|d[oó]lares?|dolares?|de)\b|[$\s]", "", t)
    m = re.fullmatch(r"(\d[\d,.]*)(k|mil)?", t)
    if not m:
        return None
    num, mult = m.group(1), 1000 if m.group(2) else 1
    num = num.replace(",", "")
    if re.fullmatch(r"\d{1,3}(\.\d{3})+", num):  # 2.000 = dos mil
        num = num.replace(".", "")
    try:
        return float(num) * mult
    except ValueError:
        return None


def riesgo_de(perfil):
    return (perfil or {}).get("riesgo") or RIESGO_PCT


def tamano_posicion(perfil, entrada, stop):
    """Cuánto comprar para que, si toca el stop, la pérdida sea el riesgo % del
    presupuesto (y nunca más de POSICION_MAX_PCT % del presupuesto)."""
    monto = perfil["monto"]
    arriesgar = monto * riesgo_de(perfil) / 100
    distancia = (entrada - stop) / entrada
    if distancia <= 0:
        return None
    tope = monto * POSICION_MAX_PCT / 100
    pos = min(tope, arriesgar / distancia)
    return {"monto": monto, "arriesgar": arriesgar, "distancia": distancia, "pos": pos,
            "btc": pos / entrada, "perdida": pos * distancia, "tope": pos >= tope}


def _ganancia(t, entrada, objetivo):
    return t["pos"] * (objetivo - entrada) / entrada


def _btc(x):
    return f"{x:.5f}".rstrip("0").rstrip(".")


def texto_sin_presupuesto():
    return ("Para darte cantidades según tu dinero, dime cuánto tienes para invertir: "
            "escribe /presupuesto y el monto en dólares, por ejemplo /presupuesto 2000")


def bloque_personal(perfil, ctx):
    """Líneas solo para una persona: las de su presupuesto más su plan de entrada.
    Si la señal dice COMPRAR pero a su plan le falta el cierre, manda el plan:
    así no recibe un "compra" y un "espera" a la vez."""
    e, sig = (perfil or {}).get("entrada"), (ctx or {}).get("sig")
    if not e or not sig or ctx["tipo"] not in ("senal", "resumen"):
        return bloque_presupuesto(perfil, ctx)
    if sig["cierre"] > e["arriba"]:
        return bloque_presupuesto(perfil, ctx)
    falta = (f"falta que un día cierre arriba de {fmt(e['arriba'])} "
             f"(el último cerró en {fmt(sig['cierre'])}).")
    if sig["senal"] == "comprar":
        return ["Para ti, según tu plan de entrada:",
                f"- Todavía no compres: la señal ya dice COMPRAR, pero {falta}",
                "- Cuando se cumplan las dos cosas te aviso y te digo cuánto comprar. "
                "Para ver o cambiar tu plan: /entrada"]
    return bloque_presupuesto(perfil, ctx) + [f"Tu plan de entrada: {falta}"]


def bloque_presupuesto(perfil, ctx):
    """Líneas solo para una persona, según su presupuesto. `ctx["tipo"]`:
    'senal' (mensaje completo), 'resumen' (una o dos líneas), o 'stop', 'obj1',
    'obj2' (avisos del plan de COMPRAR)."""
    if not ctx:
        return []
    tipo = ctx["tipo"]
    monto = (perfil or {}).get("monto")
    if not monto:
        return [texto_sin_presupuesto()] if tipo in ("senal", "resumen") else []
    r = riesgo_de(perfil)

    if tipo in ("stop", "obj1", "obj2"):
        plan = ctx["plan"]
        if plan.get("tipo") != "comprar":
            return []
        base = plan["precio"]
        t = tamano_posicion(perfil, base, plan["stop"])
        if not t:
            return []
        si = f"Para ti: si compraste lo sugerido (unos {fmt(t['pos'])} a {fmt(base)})"
        if tipo == "stop":
            return [f"{si}, vender aquí es perder unos {fmt(t['perdida'])} "
                    f"({t['perdida'] / monto * 100:.1f}% de tus {fmt(monto)}). Es la pérdida pequeña "
                    "que estaba planeada: el resto de tu dinero sigue a salvo."]
        g = _ganancia(t, base, plan[tipo])
        if tipo == "obj1":
            return [f"{si}, vas ganando unos {fmt(g)}. Vender la mitad asegura unos {fmt(g / 2)}."]
        return [f"{si}, vas ganando unos {fmt(g)} ({g / monto * 100:+.1f}% de tu presupuesto)."]

    sig, precio = ctx.get("sig"), ctx.get("precio")
    if sig is None:
        return []
    corto = tipo == "resumen"
    cabeza = f"Para ti (presupuesto {fmt(monto)}, arriesgando {r:g}% = {fmt(monto * r / 100)} por operación):"
    if sig["senal"] == "comprar":
        plan = ctx.get("plan") or {"precio": sig["cierre"], "stop": sig["stop"],
                                   "obj1": sig["obj1"], "obj2": sig["obj2"]}
        entrada = precio or plan["precio"]
        if entrada >= plan["obj1"]:
            return [f"Para ti: el precio ya llegó al objetivo 1 ({fmt(plan['obj1'])}). Comprar ahora "
                    f"sería entrar tarde; mejor esperar un retroceso o la próxima señal. Tus "
                    f"{fmt(monto)} esperan."]
        t = tamano_posicion(perfil, entrada, plan["stop"])
        if not t:
            return []
        g1, g2 = _ganancia(t, entrada, plan["obj1"]), _ganancia(t, entrada, plan["obj2"])
        if corto:
            return [f"Para ti: comprar unos {fmt(t['pos'])} ({_btc(t['btc'])} BTC). Si toca el stop "
                    f"pierdes ~{fmt(t['perdida'])}; en el objetivo 1 ganas ~{fmt(g1)}. Detalle: /senal"]
        lineas = [cabeza,
                  f"- Comprar en total unos {fmt(t['pos'])} ({_btc(t['btc'])} BTC a {fmt(entrada)}), "
                  f"mejor en 2 o 3 compras de {fmt(t['pos'] / 3)} a {fmt(t['pos'] / 2)}."]
        if t["tope"]:
            lineas.append(f"- Es lo máximo que sugiero en una sola operación ({POSICION_MAX_PCT:g}% de tu "
                          "presupuesto): no conviene poner todos los huevos en la misma canasta.")
        lineas += [
            f"- Si toca el stop ({fmt(plan['stop'])}): pierdes unos {fmt(t['perdida'])} "
            f"({t['perdida'] / monto * 100:.1f}% de tu dinero).",
            f"- Si llega al objetivo 1 ({fmt(plan['obj1'])}): ganas unos {fmt(g1)}. "
            f"Al objetivo 2 ({fmt(plan['obj2'])}): unos {fmt(g2)}.",
            f"- El resto ({fmt(monto - t['pos'])}) se queda en efectivo para otras oportunidades.",
        ]
        if not t["tope"]:
            lineas.append(f"¿Por qué no más? El stop está {t['distancia'] * 100:.{0 if t['distancia'] >= 0.1 else 1}f}% abajo; comprando "
                          f"esto, si la idea falla pierdes solo {fmt(t['arriesgar'])}. Así puedes "
                          "equivocarte varias veces seguidas sin quedarte sin dinero. Para arriesgar "
                          "más por operación: /riesgo 2")
        return lineas
    if sig["senal"] == "vender":
        if corto:
            return [f"Para ti: no comprar por ahora; tus {fmt(monto)} esperan en efectivo."]
        return [cabeza,
                f"- No compres ahora: tus {fmt(monto)} se quedan en efectivo.",
                "- Si ya compraste Bitcoin antes, vender una parte protege lo que tienes.",
                "- Cuando la señal cambie a COMPRAR te digo cuánto comprar exactamente."]
    if corto:
        return [f"Para ti: hoy no hay nada que hacer; tus {fmt(monto)} esperan. "
                "Cuando haya señal de COMPRAR te digo cuánto comprar."]
    return [cabeza,
            "- Por ahora no compres. Cuando la señal diga COMPRAR te digo cuánto comprar, "
            "cuánto podrías ganar y cuánto perderías.",
            f"- Si prefieres ir acumulando a largo plazo sin seguir señales, otra opción es comprar "
            f"una cantidad fija cada mes, por ejemplo {fmt(monto * 0.05)} a {fmt(monto * 0.10)} "
            "(5 a 10% de tu presupuesto), sin importar el precio."]


def contexto_resumen(est, ind, precio):
    sig = (ind or {}).get("senal")
    if sig is None:
        return None
    return {"tipo": "resumen", "sig": sig, "plan": plan_vigente(est, sig), "precio": precio}


PREGUNTA_PRESUPUESTO = (
    "Pregunta rápida para ajustar mis sugerencias a ti:\n"
    "¿Cuánto dinero tienes disponible para invertir en Bitcoin, en dólares (USD)?\n\n"
    "Contéstame solo con el número, por ejemplo: 2000\n\n"
    "Con eso, cuando haya señal de compra te digo cuánto comprar, cuánto podrías ganar en los "
    "objetivos y cuánto perderías si toca el stop. Solo tú lo ves (a los demás usuarios del bot "
    "no se les muestra) y lo puedes cambiar cuando quieras con /presupuesto.")


def preguntar_presupuestos(est):
    """Le pregunta (una sola vez) a cada usuario que aún no dijo su presupuesto."""
    perfiles = leer_perfiles(est)
    cambio = False
    for chat_id in sorted(CHATS_AUTORIZADOS):
        p = perfiles.setdefault(chat_id, {})
        if p.get("monto") or p.get("preguntado"):
            continue
        if enviar_telegram(PREGUNTA_PRESUPUESTO, chat_id):
            p["preguntado"] = True
            cambio = True
    if cambio:
        guardar_perfiles(est, perfiles)
        log("Pregunté el presupuesto a usuarios nuevos.")


def poner_presupuesto(est, chat_id, monto):
    """Guarda el monto y contesta con lo que significa, incluida la señal de hoy."""
    if monto == "pesos":
        return ("Los precios que uso están en dólares. Escríbeme el monto en dólares (USD), por "
                "ejemplo /presupuesto 2000")
    if monto is None or monto < PRESUPUESTO_MIN:
        return (f"No entendí el monto. Escríbelo en dólares, por ejemplo /presupuesto 2000 "
                f"(mínimo {fmt(PRESUPUESTO_MIN)}).")
    perfiles = leer_perfiles(est)
    perfil = perfiles.setdefault(chat_id, {})
    perfil.update(monto=round(monto, 2), preguntado=True)
    guardar_perfiles(est, perfiles)
    r = riesgo_de(perfil)
    lineas = [f"Listo: tu presupuesto para invertir es {fmt(monto)}.",
              "",
              f"Regla que voy a usar: en cada operación arriesgas como máximo el {r:g}% "
              f"({fmt(monto * r / 100)}). Es decir, compro una cantidad tal que, si el precio toca el "
              f"stop loss, pierdes solo eso. Con {fmt(monto)} podrías equivocarte 10 veces seguidas y "
              f"te quedaría más del {100 - 10 * r:.0f}%.",
              "Lo puedes cambiar con /riesgo (por ejemplo /riesgo 2). Más del 2% no lo recomiendo."]
    lineas += _bloque_de_hoy(est, perfil)
    lineas += ["", "Para cambiar el monto: /presupuesto 3000 | para borrarlo: /presupuesto borrar"]
    return "\n".join(lineas)


def _bloque_de_hoy(est, perfil):
    try:
        precio, _ = precio_actual()
        sig = leer_indicadores(est)["senal"]
    except Exception:  # noqa: BLE001
        return []
    if sig is None:
        return []
    extra = bloque_personal(perfil, {"tipo": "senal", "sig": sig, "plan": plan_vigente(est, sig),
                                     "precio": precio})
    return ["", f"Hoy la señal dice: {NOMBRE_SENAL[sig['senal']]}."] + extra[1:]


def atender_presupuesto(est, chat_id, texto):
    """/presupuesto, /presupuesto 2000, /presupuesto borrar."""
    partes = (texto or "").strip().split(maxsplit=1)
    arg = partes[1].strip() if len(partes) > 1 else ""
    perfiles = leer_perfiles(est)
    perfil = perfiles.get(chat_id) or {}
    if arg.lower() in ("borrar", "quitar", "eliminar", "0"):
        perfiles[chat_id] = {"preguntado": True}
        for clave in ("entrada", "rebote", "rebote_op"):
            if perfil.get(clave):
                perfiles[chat_id][clave] = perfil[clave]
        guardar_perfiles(est, perfiles)
        return "Listo, borré tu presupuesto. Las señales vuelven a ser generales."
    if arg:
        return poner_presupuesto(est, chat_id, leer_monto(arg))
    if perfil.get("monto"):
        r = riesgo_de(perfil)
        return (f"Tu presupuesto: {fmt(perfil['monto'])}. Riesgo por operación: {r:g}% "
                f"({fmt(perfil['monto'] * r / 100)}).\n\n"
                "Para cambiarlo escribe /presupuesto y el nuevo monto, por ejemplo /presupuesto 3000\n"
                "Para el riesgo: /riesgo 1 (prudente) o /riesgo 2 (máximo recomendado)\n"
                "Para borrarlo: /presupuesto borrar")
    perfiles.setdefault(chat_id, {})["preguntado"] = True
    guardar_perfiles(est, perfiles)
    return PREGUNTA_PRESUPUESTO


def atender_riesgo(est, chat_id, texto):
    """/riesgo 2 -> arriesgar 2% del presupuesto por operación."""
    partes = (texto or "").strip().split(maxsplit=1)
    perfiles = leer_perfiles(est)
    perfil = perfiles.setdefault(chat_id, {})
    if len(partes) < 2:
        return (f"Ahora arriesgas el {riesgo_de(perfil):g}% de tu presupuesto por operación.\n"
                "Cámbialo con /riesgo y un número, por ejemplo /riesgo 2\n"
                "1% es prudente, 2% es el máximo que se suele recomendar.")
    try:
        r = float(partes[1].replace("%", "").replace(",", ".").strip())
    except ValueError:
        r = 0
    if not 0.25 <= r <= 10:
        return "Escribe un porcentaje entre 0.25 y 10, por ejemplo /riesgo 1"
    perfil["riesgo"] = r
    perfil["preguntado"] = True
    guardar_perfiles(est, perfiles)
    texto = f"Listo: en cada operación arriesgas como máximo el {r:g}% de tu presupuesto"
    if perfil.get("monto"):
        texto += f" ({fmt(perfil['monto'] * r / 100)} de {fmt(perfil['monto'])})"
    texto += "."
    if r > 2:
        texto += ("\nOjo: más del 2% es agresivo. Unas cuantas operaciones malas seguidas te "
                  "pueden hacer perder una buena parte de tu dinero.")
    if not perfil.get("monto"):
        texto += "\n\n" + texto_sin_presupuesto()
    return texto


# ---------------------------------------------------------------- plan de entrada de cada usuario
# Dos precios que cada persona elige con /entrada. Se guardan en su perfil
# cifrado, igual que el presupuesto, y tampoco se escriben en los registros.
#   arriba: si un día CIERRA por encima, el precio confirmó la subida.
#   abajo:  si el precio baja de ahí, conviene seguir esperando.
#   fase:   lo último que se le avisó sobre los cierres: "espera", "sin_senal"
#           (cerró arriba, falta la señal) o "entrada" (se cumplió todo).
#   fecha:  última vela diaria ya revisada. bajo_avisado: ya se avisó la baja.
#   desde:  vela del día en que se guardó el plan.
#   propuesta: {"arriba", "abajo", "fecha"}, los últimos precios nuevos propuestos.
VIEJO_ATR = 4            # el plan queda viejo si el cierre está a más de 4 "días normales" (ATR)
VIEJO_DIAS = 30          # ...o si tiene 30 días y los precios que tocarían hoy ya son otros
VIEJO_REPETIR_DIAS = 14  # si no lo cambia, recordárselo cada tanto
PROPUESTA_DIAS = 3       # una propuesta más vieja que esto se vuelve a calcular


def _dias_entre(a, b):
    return (datetime.strptime(b, "%Y-%m-%d") - datetime.strptime(a, "%Y-%m-%d")).days


def proponer_entrada(sig):
    """Dos precios nuevos: el máximo y el mínimo de los últimos 10 días, sin
    quedar ni muy cerca (1 ATR) ni muy lejos (2.5 ATR) del último cierre."""
    c, atr = sig["cierre"], sig["atr"]
    maximo, minimo = max(v[3] for v in sig["recientes"]), min(v[4] for v in sig["recientes"])
    return {"arriba": _redondo(min(max(maximo, c + atr), c + 2.5 * atr)),
            "abajo": _redondo(max(min(minimo, c - atr), c - 2.5 * atr)), "fecha": sig["fecha"]}


def plan_viejo(e, sig):
    """Por qué el plan ya quedó viejo, o None. Pide 3 cierres seguidos fuera de
    los dos precios para no mover el plan por la caída o subida de un solo día."""
    if e["fase"] == "entrada" or not e.get("desde") or sig["fecha"] <= e["desde"]:
        return None
    c, ultimos = sig["cierre"], [v[2] for v in sig["recientes"][-3:]]
    if all(x < e["abajo"] for x in ultimos) and e["arriba"] - c > VIEJO_ATR * sig["atr"]:
        return (f"Bitcoin lleva 3 días cerrando abajo de {fmt(e['abajo'])}. Esperar hasta "
                f"{fmt(e['arriba'])} sería perderte buena parte de un rebote.")
    if all(x > e["arriba"] for x in ultimos) and c - e["arriba"] > VIEJO_ATR * sig["atr"]:
        return f"Bitcoin ya subió mucho más que tu nivel de {fmt(e['arriba'])} sin que se diera la entrada."
    dias = _dias_entre(e["desde"], sig["fecha"])
    n = proponer_entrada(sig)
    if dias >= VIEJO_DIAS and max(abs(n["arriba"] - e["arriba"]), abs(n["abajo"] - e["abajo"])) > sig["atr"]:
        return f"Los guardaste hace {dias} días y el mercado ya se movió."
    return None


def texto_propuesta(e, motivo):
    n = e["propuesta"]
    return "\n".join([
        "Tu plan de entrada: tus precios ya quedaron viejos", "", motivo, "",
        f"Ahora tienes: {fmt(e['arriba'])} y {fmt(e['abajo'])}",
        f"Te propongo: {fmt(n['arriba'])} y {fmt(n['abajo'])}",
        "Salen del máximo y el mínimo de los últimos 10 días y de cuánto se mueve Bitcoin en un "
        "día normal.", "",
        "Para usar los nuevos, toca aquí: /entrada_nueva",
        f"Para poner otros, escribe por ejemplo: /entrada {n['arriba']:.0f} {n['abajo']:.0f}",
        "Si no haces nada, se quedan los de ahora.", "",
        "Cambiar los precios no es una señal de compra: solo mueve los avisos."])


def atender_entrada_nueva(est, chat_id, texto):
    """/entrada_nueva: acepta la última propuesta de precios."""
    perfiles = leer_perfiles(est)
    e = (perfiles.get(chat_id) or {}).get("entrada")
    n = (e or {}).get("propuesta")
    if not n:
        return "No tengo precios nuevos pendientes para ti. Para ver tu plan: /entrada"
    sig = leer_indicadores(est)["senal"]
    if sig is None:
        return "No pude revisar el mercado ahora mismo, así que no cambié nada. Intenta en unos minutos."
    if _dias_entre(n["fecha"], sig["fecha"]) > PROPUESTA_DIAS:
        e["propuesta"] = proponer_entrada(sig)
        guardar_perfiles(est, perfiles)
        return texto_propuesta(e, "La propuesta anterior ya tenía varios días, así que la volví a calcular. "
                                  "Todavía no cambié nada.")
    return atender_entrada(est, chat_id, f"/entrada {n['arriba']:.0f} {n['abajo']:.0f}")


def leer_dos_precios(texto):
    """'51600 47600', '$51,600 y 47.600', '51.6k 47.6k' -> (51600, 47600), o None."""
    partes = re.findall(r"\d[\d.,]*(?:\s?(?:k|mil)\b)?", (texto or "").lower())
    montos = [leer_monto(p.rstrip(".,")) for p in partes]
    if len(montos) != 2 or None in montos or montos[0] == montos[1]:
        return None
    return max(montos), min(montos)


def fase_entrada(e, est, sig, precio):
    """(fase, motivo) con la última vela cerrada. `motivo` dice qué falta."""
    if sig["cierre"] <= e["arriba"]:
        return "espera", ""
    plan = est.get("senal") or {}
    if sig["senal"] != "comprar":
        return "sin_senal", f"la señal del bot dice {NOMBRE_SENAL[sig['senal']]}, no COMPRAR."
    if plan.get("tipo") != "comprar" or precio <= plan["stop"]:
        return "sin_senal", "el plan de la última señal de COMPRAR ya terminó; falta una señal nueva."
    if precio >= plan["obj1"]:
        return "sin_senal", (f"la señal dice COMPRAR, pero el precio ya llegó a su objetivo 1 "
                             f"({fmt(plan['obj1'])}): sería entrar tarde.")
    return "entrada", ""


def texto_fase(perfil, est, sig, precio, fase, motivo):
    """Qué hacer cuando un día cerró arriba del nivel de entrada."""
    e = perfil["entrada"]
    cierre = f"El último día cerró en {fmt(sig['cierre'])}, arriba de tu nivel de {fmt(e['arriba'])}."
    if fase == "sin_senal":
        return "\n".join(["Tu plan de entrada: va bien, pero todavía NO", "", cierre,
                          f"Precio ahora: {fmt(precio)}", "",
                          f"Sigue esperando: {motivo}",
                          "Te aviso en cuanto se cumplan las dos cosas."])
    extra = bloque_presupuesto(perfil, {"tipo": "senal", "sig": sig, "plan": plan_vigente(est, sig),
                                        "precio": precio})
    return "\n".join(["Tu plan de entrada: POSIBLE ENTRADA", "", cierre,
                      "La señal del bot también dice COMPRAR. Se cumplieron las dos cosas.",
                      f"Precio ahora: {fmt(precio)}", ""] + extra +
                     ["", "Si decides comprar, hazlo por partes y con stop loss (detalle en /senal). "
                      "Después escribe /entrada borrar para que ya no te avise.", AVISO])


def revisar_entradas(est, sig, precio):
    """Avisa a cada quien según su plan. Los cierres se revisan una vez por vela
    diaria; la baja, con el precio del momento. Si Telegram falla, no se marca
    como avisado y se reintenta en la siguiente revisión."""
    perfiles = leer_perfiles(est)
    cambio = False
    for chat_id in sorted(CHATS_AUTORIZADOS):
        perfil = perfiles.get(chat_id) or {}
        e = perfil.get("entrada")
        if not e:
            continue
        if sig and sig["fecha"] > e["fecha"]:
            fase, motivo = fase_entrada(e, est, sig, precio)
            texto = None
            if fase == "espera" and e["fase"] != "espera":
                texto = (f"Tu plan de entrada: vuelve a esperar\n\nEl último día cerró en "
                         f"{fmt(sig['cierre'])}, otra vez abajo de {fmt(e['arriba'])}: la subida no se "
                         "sostuvo.\nSi no has comprado, no compres todavía. Si ya compraste, respeta tu "
                         "stop loss.")
            elif fase != "espera" and fase != e["fase"] and not (
                    fase == "sin_senal" and e["fase"] == "entrada"):
                texto = texto_fase(perfil, est, sig, precio, fase, motivo)
            if texto is None or enviar_telegram(texto, chat_id):
                e["fecha"] = sig["fecha"]
                # Tras avisar la entrada no se repite mientras siga cerrando arriba.
                if not (fase == "sin_senal" and e["fase"] == "entrada"):
                    e["fase"] = fase
                cambio = True
                if texto:
                    log("Plan de entrada: aviso por cierre diario.")
        if precio < e["abajo"] and not e["bajo_avisado"]:
            if enviar_telegram(
                    f"Tu plan de entrada: sigue esperando\n\nBitcoin está en {fmt(precio)}, abajo de tu "
                    f"nivel de {fmt(e['abajo'])}.\nNo te apures a comprar solo porque está más barato: "
                    "puede seguir bajando. Si ya compraste, respeta tu stop loss.\n"
                    f"Te aviso si un día cierra arriba de {fmt(e['arriba'])}. Para cambiar tus "
                    "niveles: /entrada", chat_id):
                e["bajo_avisado"] = cambio = True
                log("Plan de entrada: aviso de baja.")
        elif e["bajo_avisado"] and precio > e["abajo"] * (1 + HISTERESIS):
            e["bajo_avisado"] = False
            cambio = True
        if sig and not e.get("desde"):
            e["desde"] = sig["fecha"]
            cambio = True
        motivo = plan_viejo(e, sig) if sig else None
        if motivo and (not e.get("viejo_aviso")
                       or _dias_entre(e["viejo_aviso"], sig["fecha"]) >= VIEJO_REPETIR_DIAS):
            e["propuesta"] = proponer_entrada(sig)
            if enviar_telegram(texto_propuesta(e, motivo), chat_id):
                e["viejo_aviso"] = sig["fecha"]
                cambio = True
                log("Plan de entrada: propuse precios nuevos.")
    if cambio:
        guardar_perfiles(est, perfiles)


def atender_entrada(est, chat_id, texto):
    """/entrada, /entrada 51600 47600, /entrada borrar."""
    partes = (texto or "").strip().split(maxsplit=1)
    arg = partes[1].strip() if len(partes) > 1 else ""
    perfiles = leer_perfiles(est)
    perfil = perfiles.setdefault(chat_id, {})
    e = perfil.get("entrada")
    uso = ("Escribe /entrada y dos precios en dólares, por ejemplo:\n/entrada 51600 47600\n\n"
           "- El más alto: te aviso si un día cierra arriba de ahí, y si la señal también dice COMPRAR.\n"
           "- El más bajo: te aviso si el precio cae de ahí, para que sigas esperando.")
    if arg.lower() in ("borrar", "quitar", "eliminar"):
        if perfil.pop("entrada", None):
            guardar_perfiles(est, perfiles)
        return "Listo, borré tu plan de entrada. Ya no te aviso de esos dos precios."
    if not arg and not e:
        return "No tienes un plan de entrada.\n\n" + uso
    precio, _ = precio_actual()
    if arg:
        niveles = leer_dos_precios(arg)
        if not niveles:
            return "No entendí los precios. " + uso
        if precio is None:
            return "No pude obtener el precio ahora mismo, así que no guardé nada. Intenta en unos minutos."
        if niveles[1] < precio / 3 or niveles[0] > precio * 3:
            return (f"Revisa los números: entendí {fmt(niveles[0])} y {fmt(niveles[1])}, y Bitcoin está "
                    f"en {fmt(precio)}. No guardé nada.\n\n" + uso)
        e = perfil["entrada"] = {"arriba": niveles[0], "abajo": niveles[1], "fecha": "",
                                 "fase": "espera", "bajo_avisado": precio < niveles[1]}
    sig = leer_indicadores(est)["senal"]
    lineas = ["Listo, guardé tu plan de entrada:" if arg else "Tu plan de entrada:",
              f"- Si un día cierra arriba de {fmt(e['arriba'])}: te aviso, y te digo si la señal "
              "también dice COMPRAR. Si no, sigues esperando.",
              f"- Si el precio baja de {fmt(e['abajo'])}: te aviso para que sigas esperando.", ""]
    if precio is None or sig is None:
        lineas.append("Ahora mismo no pude revisar cómo va; lo hago en la siguiente revisión.")
    else:
        fase, motivo = fase_entrada(e, est, sig, precio)
        if arg:  # lo de hoy ya se contesta aquí: no repetirlo como aviso
            e["fecha"], e["fase"], e["desde"] = sig["fecha"], fase, sig["fecha"]
        if fase == "espera":
            lineas += [f"Cómo va hoy: ESPERAR. Precio {fmt(precio)}; el último día cerró en "
                       f"{fmt(sig['cierre'])} y la señal dice {NOMBRE_SENAL[sig['senal']]}."]
            if precio < e["abajo"]:
                lineas.append("El precio ya está abajo de tu nivel bajo.")
        else:
            lineas.append(texto_fase(perfil, est, sig, precio, fase, motivo))
        motivo = plan_viejo(e, sig)
        if motivo:
            e["propuesta"] = proponer_entrada(sig)
            lineas += ["", texto_propuesta(e, motivo)]
    if arg or (e.get("propuesta") and sig):
        guardar_perfiles(est, perfiles)
    lineas += ["", "El día cierra a las 6 pm hora de México. Solo aviso: no compro ni vendo por ti.",
               "Para cambiarlo, manda /entrada con otros dos precios. Para quitarlo: /entrada borrar"]
    return "\n".join(lineas)


# ---------------------------------------------------------------- rebotes cortos
# Operaciones chicas de horas a días, aparte de la señal de tendencia. No compra
# en la caída: espera a que el precio supere el máximo de las últimas horas.
# est["rebote"] es la operación en curso (igual para todos). Lo personal va en el
# perfil cifrado: "rebote" (ajustes) y "rebote_op" (monto que se le sugirió).
def detectar_rebote(v):
    """Con velas de 1 h CERRADAS: {"entrada", "stop"} si la última confirma un
    rebote, o None."""
    if not v or len(v) < 100:
        return None
    cierre, apertura = v[-1][2], v[-1][1]
    ultimas = v[-24:]
    minimo = min(x[4] for x in ultimas)
    maximo = max(x[3] for x in v[-72:])
    if (maximo - minimo) / maximo * 100 < REBOTE_CAIDA_PCT or minimo > min(x[4] for x in v[-72:]):
        return None  # no cayó bastante, o el piso no es de las últimas 24 h
    if min(x[4] for x in v[-2:]) <= minimo:
        return None  # el piso es de hace un momento: todavía puede seguir cayendo
    if cierre <= apertura or cierre <= max(x[3] for x in v[-1 - REBOTE_CONFIRMA_H:-1]):
        return None  # aún no confirma que va subiendo
    c = cierres(v)
    if min(calcular_rsi(c[:len(c) - k], RSI_PERIODO) for k in range(24)) > 30:
        return None
    atr = calcular_atr_adx(v)[0]
    return {"entrada": cierre, "stop": minimo - 0.25 * atr}


def plan_rebote(stop, precio):
    """Precios del plan comprando a `precio`, o None si el stop queda muy cerca o lejos."""
    d = (precio - stop) / precio
    if not REBOTE_STOP_PCT[0] <= d * 100 <= REBOTE_STOP_PCT[1]:
        return None
    return {"entrada": precio, "stop": stop, "objetivo": precio * (1 + REBOTE_RR * d)}


def rebote_activo(perfil, chat_id):
    """El dueño lo tiene encendido de inicio; los amigos lo encienden con /rebote si."""
    return ((perfil or {}).get("rebote") or {}).get("activo", chat_id == TELEGRAM_CHAT_ID)


def comision_rebote(perfil):
    return ((perfil or {}).get("rebote") or {}).get("comision", REBOTE_COMISION_PCT)


def neto_rebote(plan, salida, comision):
    """Ganancia (o pérdida) por dólar comprado, ya con las dos comisiones."""
    f, q = comision / 100, salida / plan["entrada"]
    return q - 1 - f - q * f


def conviene_rebote(plan, comision):
    """Solo vale la pena si, con comisiones, se gana al menos lo que se arriesga."""
    return neto_rebote(plan, plan["objetivo"], comision) >= -neto_rebote(plan, plan["stop"], comision)


def monto_rebote(perfil, plan=None):
    """Dólares sugeridos: lo que la persona eligió (o REBOTE_PARTE_PCT % de su
    presupuesto), sin que el stop le cueste más que su riesgo por operación."""
    monto = (perfil or {}).get("monto")
    tope = ((perfil or {}).get("rebote") or {}).get("monto")
    if not tope:
        if not monto:
            return None
        tope = monto * REBOTE_PARTE_PCT / 100
    if monto:
        tope = min(tope, monto)
        if plan:
            perdida = -neto_rebote(plan, plan["stop"], comision_rebote(perfil))
            tope = min(tope, monto * riesgo_de(perfil) / 100 / perdida)
    return tope


def _usd(x):
    return f"${abs(x):,.0f}" if abs(x) >= 10 else f"${abs(x):,.2f}"


def _fecha_hora(ts):
    return datetime.fromtimestamp(ts, zona_local()).strftime("%d/%m a las %H:%M")


# Prueba con velas de 1 h de Binance, 2022-2026, con estas mismas funciones.
REBOTE_HISTORIA = ("Ojo: probé esta regla con los precios reales de 2022 a 2026. De 68 rebotes, 29 dieron "
                   "ganancia y 39 pérdida. Con comisión de 0.1% el total quedó casi en tablas; con "
                   "comisiones más altas, seguirlos todos pierde. Es para probar con poco dinero.")


def texto_rebote(perfil, op):
    com = comision_rebote(perfil)
    pos = monto_rebote(perfil, op)
    lineas = ["Posible REBOTE corto (operación chica, de horas a días)", "",
              f"Bitcoin cayó fuerte y ya confirma que va subiendo. Precio: {fmt(op['entrada'])}", ""]
    if pos:
        gana, pierde = pos * neto_rebote(op, op["objetivo"], com), pos * neto_rebote(op, op["stop"], com)
        lineas += [f"Cuánto meter: {_usd(pos)} ({_btc(pos / op['entrada'])} BTC)",
                   f"1. Compra cerca de {fmt(op['entrada'])}",
                   f"2. Vende todo si sube a {fmt(op['objetivo'])}: ganas unos {_usd(gana)}",
                   f"3. Vende todo si baja a {fmt(op['stop'])} (stop): pierdes unos {_usd(pierde)}",
                   f"4. Si no toca ninguno, vende el {_fecha_hora(op['vence'])}",
                   "",
                   f"Ya descontadas las comisiones, contando {com:g}% al comprar y {com:g}% al vender. "
                   "Si la tuya es otra: /rebote comision 0.1"]
    else:
        lineas += [f"Compra cerca de {fmt(op['entrada'])}, venta en {fmt(op['objetivo'])}, stop en "
                   f"{fmt(op['stop'])}.", "", "Para decirte cuánto meter, escribe por ejemplo /rebote 300"]
    lineas += [f"Si el precio ya pasó de {fmt(op['entrada'] * 1.005)}, mejor déjalo pasar.",
               "Al comprar, deja puesto el stop en tu plataforma: yo reviso cada 5 minutos y un "
               "movimiento rápido me puede ganar.",
               "", "Esto va aparte de la señal de tendencia y de tu plan de /entrada: no metas ahí el "
               "resto de tu dinero.", REBOTE_HISTORIA, AVISO]
    return "\n".join(lineas)


def texto_fin_rebote(perfil, op):
    fin = op["fin"]
    titulo = {"objetivo": f"REBOTE: llegó a la venta ({fmt(op['objetivo'])}). Vende todo.",
              "stop": f"REBOTE: tocó el stop ({fmt(op['stop'])}). Vende todo.",
              "tiempo": f"REBOTE: pasaron {REBOTE_DIAS} días sin llegar a la venta ni al stop. Vende y cierra."
              }[fin["tipo"]]
    lineas = [titulo, f"Precio ahora: {fmt(fin['ahora'])}"]
    pos = perfil["rebote_op"].get("pos")
    if pos:
        neto = pos * neto_rebote(op, fin["precio"], comision_rebote(perfil))
        lineas.append(f"Si compraste lo sugerido ({_usd(pos)} a {fmt(op['entrada'])}), "
                      f"{'ganas' if neto >= 0 else 'pierdes'} unos {_usd(neto)} ya con comisiones.")
    if fin["tipo"] == "stop":
        lineas.append("Era la pérdida chica que estaba planeada. No compres más para recuperarla.")
    lineas.append("Si no compraste, no hay nada que hacer.")
    return "\n".join(lineas)


def _fin_rebote(op, v, precio, ahora):
    """Cómo terminó la operación, o None. Mira las velas para no perderse un toque
    entre dos revisiones; si una vela tocó los dos precios, cuenta el stop."""
    for x in v or []:
        if x[0] < op["ts"]:
            continue  # la hora del aviso ya traía precios de antes de comprar
        if x[4] <= op["stop"]:
            return "stop", min(op["stop"], x[1])
        if x[3] >= op["objetivo"]:
            return "objetivo", op["objetivo"]
    if precio <= op["stop"]:
        return "stop", precio
    if precio >= op["objetivo"]:
        return "objetivo", op["objetivo"]
    return ("tiempo", precio) if ahora >= op["vence"] else None


def revisar_rebote(est, v, precio):
    """Sigue el rebote en curso o busca uno nuevo. Si un aviso de salida falla, se
    reintenta en la siguiente revisión (hasta un día)."""
    if not v or not precio:
        return
    ahora = time.time()
    op = est.get("rebote")
    if op:
        if not op.get("fin"):
            fin = _fin_rebote(op, v, precio, ahora)
            if not fin:
                return
            op["fin"] = {"tipo": fin[0], "precio": fin[1], "ahora": precio, "ts": ahora}
            marcador = est.setdefault("rebotes_cerrados", [])
            marcador.append({"ts": int(ahora), "tipo": fin[0],
                             "entrada": op["entrada"], "salida": fin[1]})
            del marcador[:-100]
            log(f"Rebote terminado: {fin[0]}")
        perfiles = leer_perfiles(est)
        pendientes = False
        for chat_id in sorted(CHATS_AUTORIZADOS):
            perfil = perfiles.get(chat_id) or {}
            if (perfil.get("rebote_op") or {}).get("ts") != op["ts"]:
                continue
            if enviar_telegram(texto_fin_rebote(perfil, op), chat_id):
                del perfil["rebote_op"]
            else:
                pendientes = True
        guardar_perfiles(est, perfiles)
        if not pendientes or ahora - op["fin"]["ts"] > 86400:
            est["rebote"] = None
        return

    cerradas = v[:-1]
    if cerradas[-1][0] <= est.get("rebote_vela", 0):
        return  # esta hora ya se revisó
    est["rebote_vela"] = cerradas[-1][0]
    if ahora - cerradas[-1][0] > 3 * 3600:
        return  # velas atrasadas
    hallado = detectar_rebote(cerradas)
    plan = plan_rebote(hallado["stop"], precio) if hallado else None
    if not plan or precio > hallado["entrada"] * 1.01:
        return  # no hay rebote, o ya se fue el precio
    op = dict(plan, ts=int(ahora), vence=int(ahora) + REBOTE_DIAS * 86400)
    est["rebote"] = op
    log(f"Rebote: entrada {fmt(op['entrada'])}, venta {fmt(op['objetivo'])}, stop {fmt(op['stop'])}")
    perfiles = leer_perfiles(est)
    for chat_id in sorted(CHATS_AUTORIZADOS):
        perfil = perfiles.setdefault(chat_id, {})
        if not rebote_activo(perfil, chat_id) or not conviene_rebote(op, comision_rebote(perfil)):
            continue
        if enviar_telegram(texto_rebote(perfil, op), chat_id):
            perfil["rebote_op"] = {"ts": op["ts"], "pos": monto_rebote(perfil, op)}
    guardar_perfiles(est, perfiles)


def atender_rebote(est, chat_id, texto):
    """/rebote, /rebote 300, /rebote comision 0.1, /rebote si, /rebote no."""
    partes = (texto or "").strip().split(maxsplit=1)
    arg = partes[1].strip().lower() if len(partes) > 1 else ""
    perfiles = leer_perfiles(est)
    perfil = perfiles.setdefault(chat_id, {})
    ajustes = dict(perfil.get("rebote") or {})
    listo = ""
    if arg in ("no", "apagar", "borrar", "quitar"):
        ajustes["activo"] = False
        perfil["rebote"] = ajustes
        guardar_perfiles(est, perfiles)
        return ("Listo, ya no te aviso de rebotes nuevos."
                + (" Del que está en curso sí te aviso cuándo salir." if perfil.get("rebote_op") else "")
                + " Para volver a encenderlos: /rebote si")
    if arg in ("si", "sí", "encender", "activar"):
        ajustes["activo"] = True
        listo = "Listo, rebotes encendidos."
    elif re.match(r"comisi[oó]n\b", arg):
        m = re.fullmatch(r"comisi[oó]n\s*(?:de\s*)?(\d+(?:[.,]\d+)?)\s*%?", arg)
        com = float(m.group(1).replace(",", ".")) if m else -1
        if not 0 <= com <= 5:
            return "Escribe la comisión que te cobran por comprar, en %, por ejemplo /rebote comision 0.1"
        ajustes["comision"] = com
        listo = f"Listo, cuento {com:g}% de comisión al comprar y {com:g}% al vender."
    elif arg:
        monto = leer_monto(arg)
        if monto == "pesos":
            return "Escríbeme el monto en dólares (USD), por ejemplo /rebote 300"
        if monto is None or monto < PRESUPUESTO_MIN:
            return f"No entendí. Escribe el monto en dólares, por ejemplo /rebote 300 (mínimo {fmt(PRESUPUESTO_MIN)})."
        if perfil.get("monto") and monto > perfil["monto"]:
            return (f"{fmt(monto)} es más que tu presupuesto ({fmt(perfil['monto'])}). No cambié nada. "
                    f"Para rebotes conviene algo chico, como {fmt(perfil['monto'] * REBOTE_PARTE_PCT / 100)}.")
        ajustes.update(monto=round(monto, 2), activo=True)
        listo = f"Listo, máximo {fmt(monto)} por rebote."
    if arg:
        perfil["rebote"] = ajustes
        guardar_perfiles(est, perfiles)

    com, monto = comision_rebote(perfil), monto_rebote(perfil)
    lineas = [listo, ""] if listo else []
    if not rebote_activo(perfil, chat_id):
        lineas += ["Avisos de rebotes cortos: APAGADOS. Para encenderlos: /rebote si", ""]
    else:
        lineas += ["Avisos de rebotes cortos: ENCENDIDOS", ""]
    lineas += [f"Cuándo aviso: si Bitcoin cae {REBOTE_CAIDA_PCT:g}% o más en 3 días y después confirma que va "
               "subiendo. Te digo cuánto meter, dónde comprar, dónde vender y el stop.",
               (f"Por rebote: hasta {fmt(monto)}, o menos si el stop queda lejos." if monto else
                "Falta saber cuánto meter: escribe por ejemplo /rebote 300"),
               f"Comisión que cuento: {com:g}% al comprar y {com:g}% al vender."]
    tope = (REBOTE_STOP_PCT[1]) / 100
    if not conviene_rebote({"entrada": 1, "stop": 1 - tope, "objetivo": 1 + REBOTE_RR * tope}, com):
        lineas.append("Ojo: con esa comisión ningún rebote sale a cuenta, así que no te voy a avisar de ninguno.")
    op, mia = est.get("rebote"), perfil.get("rebote_op")
    if op and mia and mia.get("ts") == op["ts"]:
        lineas += ["", f"En curso: compra {fmt(op['entrada'])}, venta {fmt(op['objetivo'])}, stop "
                   f"{fmt(op['stop'])}, hasta el {_fecha_hora(op['vence'])}."]
    cerrados = est.get("rebotes_cerrados") or []
    if cerrados:
        netos = [neto_rebote(x, x["salida"], com) for x in cerrados]
        total = sum(netos) * 100
        lineas += ["", f"Rebotes detectados hasta hoy: {sum(n > 0 for n in netos)} de {len(netos)} con ganancia. "
                   f"Metiendo $100 en cada uno, {'ganarías' if total >= 0 else 'perderías'} {_usd(total)} "
                   "ya con comisiones."]
    lineas += ["", REBOTE_HISTORIA, "",
               "Cambiar monto: /rebote 300", "Cambiar comisión: /rebote comision 0.1",
               "Encender o apagar: /rebote si | /rebote no"]
    return "\n".join(lineas)


# ---------------------------------------------------------------- comandos de Telegram
COMANDOS = [
    ("precio", "Precio actual y cambio en 1 h y 24 h"),
    ("senal", "Señal de compra/venta por tendencia, con stop loss y objetivos"),
    ("estado", "Resumen completo con indicadores y qué considerar"),
    ("presupuesto", "Cuánto tienes para invertir: ajusta las señales a tu dinero"),
    ("riesgo", "Cuánto de tu presupuesto arriesgar por operación (1% normal)"),
    ("entrada", "Tus dos precios para decidir cuándo entrar"),
    ("rebote", "Rebotes cortos: cuánto meter, comisión, encender o apagar"),
    ("ayuda", "Lista de comandos"),
]
SINONIMOS = {
    "precio": "precio", "p": "precio", "btc": "precio", "bitcoin": "precio",
    "estado": "estado", "resumen": "estado", "e": "estado", "indicadores": "estado",
    "senal": "senal", "señal": "senal", "s": "senal", "sugerencia": "senal", "tendencia": "senal",
    "trading": "senal", "comprar": "senal", "vender": "senal",
    "presupuesto": "presupuesto", "dinero": "presupuesto", "capital": "presupuesto",
    "invertir": "presupuesto", "monto": "presupuesto",
    "riesgo": "riesgo",
    "entrada": "entrada", "entrar": "entrada", "plan": "entrada",
    "entrada_nueva": "entrada_nueva",
    "rebote": "rebote", "rebotes": "rebote",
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


def texto_estado(est=None):
    """Devuelve (texto, contexto); el contexto sirve para agregar la parte personal."""
    est = est if est is not None else cargar_estado()
    precio, _ = precio_actual()
    ind = leer_indicadores(est)
    return (resumen(precio, ind, "Estado de Bitcoin (a pedido)", est),
            contexto_resumen(est, ind, precio))


def texto_senal(est=None):
    """Devuelve (texto, contexto); el contexto sirve para agregar la parte personal."""
    est = est if est is not None else cargar_estado()
    precio, _ = precio_actual()
    ind = leer_indicadores(est)
    if ind["senal"] is None:
        return ("No pude calcular la señal ahora mismo (faltan velas diarias). Intenta en unos minutos.",
                None)
    plan = plan_vigente(est, ind["senal"])
    contexto = {"tipo": "senal", "sig": ind["senal"], "plan": plan, "precio": precio}
    lineas = [explicar_senal(ind["senal"], plan, precio)]
    terminado = (est.get("senal") or {}).get("tipo")
    if terminado in ("stop", "cumplido"):
        lineas.insert(0, "Ojo: el plan de esta señal ya terminó hoy ("
                      + ("tocó el stop" if terminado == "stop" else "llegó al objetivo 2")
                      + "). Con el próximo cierre diario armo uno nuevo.\n")
        contexto = None  # sin plan vigente no hay cantidades que sugerir
    return "\n".join(lineas), contexto


def texto_ayuda():
    lineas = ["Comandos del monitor de Bitcoin:"]
    lineas += [f"/{c} - {d}" for c, d in COMANDOS]
    lineas += ["", "Además te aviso solo cuando pase algo importante, y te mando "
               "un resumen cada día.",
               "", "Si me dices cuánto tienes para invertir (por ejemplo /presupuesto 2000), en "
               "cada señal te digo cuánto comprar, cuánto podrías ganar y cuánto perderías. Solo tú "
               "lo ves."]
    if ESCUCHAR_SEG <= 0:
        lineas.append("Puedo tardar unos minutos en contestar.")
    return "\n".join(lineas)


RESPUESTAS = {"precio": lambda est: texto_precio(), "senal": texto_senal, "estado": texto_estado,
              "ayuda": lambda est: texto_ayuda()}
PERSONALES = {"presupuesto": atender_presupuesto, "riesgo": atender_riesgo, "entrada": atender_entrada,
              "entrada_nueva": atender_entrada_nueva, "rebote": atender_rebote}


def registrar_comandos(est):
    """Pone el menú de comandos en Telegram (una sola vez)."""
    version = ",".join(c for c, _ in COMANDOS)  # se vuelve a registrar si cambia la lista
    if est.get("comandos_registrados") == version:
        return
    lista = [{"command": c, "description": d} for c, d in COMANDOS]
    if telegram_api("setMyCommands", {"commands": json.dumps(lista)}) is not None:
        est["comandos_registrados"] = version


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
    pedidos = []  # (chat_id, comando, texto)
    for u in updates:
        msg = u.get("message") or {}
        chat = msg.get("chat") or {}
        chat_id = str(chat.get("id"))
        if time.time() - msg.get("date", 0) > COMANDO_MAX_EDAD_MIN * 60:
            continue  # pedido viejo (p. ej. si el monitor estuvo parado)
        if chat_id not in CHATS_AUTORIZADOS:
            atender_desconocido(est, chat_id, chat)
            continue
        texto = msg.get("text") or ""
        cmd = interpretar_comando(texto)
        dos = leer_dos_precios(texto) if cmd is None else None
        if dos and dos[1] >= 1000:
            cmd, texto = "entrada", "/entrada " + texto  # mandó solo los dos precios
        if cmd is None and texto and leer_monto(texto) is not None:
            cmd, texto = "presupuesto", "/presupuesto " + texto  # contestó la pregunta con un número
        if cmd is None and texto:
            cmd = "ayuda"  # cualquier otro texto: mostrar los comandos
        if cmd in PERSONALES:
            pedidos.append((chat_id, cmd, texto))
        elif cmd and not any(p[:2] == (chat_id, cmd) for p in pedidos):
            pedidos.append((chat_id, cmd, texto))  # lo mismo varias veces: una respuesta basta
    cache = {}  # si dos personas piden lo mismo, se calcula una vez
    for chat_id, cmd, texto in pedidos:
        # Nunca se escribe el monto en el registro: los registros de GitHub son públicos.
        log(f"Comando de Telegram: /{cmd}" + ("" if chat_id == TELEGRAM_CHAT_ID else " (amigo)"))
        try:
            if cmd in PERSONALES:
                enviar_telegram(PERSONALES[cmd](est, chat_id, texto), chat_id)
                continue
            if cmd not in cache:
                r = RESPUESTAS[cmd](est)
                cache[cmd] = r if isinstance(r, tuple) else (r, None)
            base, contexto = cache[cmd]
            extra = bloque_personal(leer_perfiles(est).get(chat_id), contexto)
            enviar_telegram(base + ("\n\n" + "\n".join(extra) if extra else ""), chat_id)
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
                    "Si quieres que reciba las alertas y pueda pedir /precio y /estado, agrega ese número al "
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
            preguntar_presupuestos(est)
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
        preguntar_presupuestos(est)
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
    elif "--senal" in args:
        print(texto_senal()[0])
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

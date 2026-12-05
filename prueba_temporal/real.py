# Prueba temporal con datos reales (se borra antes de unir el PR).
import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["ESTADO_ARCHIVO"] = "/tmp/estado_prueba.json"
import bitcoin_alertas as b
from bt import backtest
for fuente in ("binance", "coinbase"):
    if fuente == "binance":
        v = b.velas("1d", 1000)
    else:
        d = b.http_json(f"{b.COINBASE_VELAS}?granularity=86400"); d.sort(key=lambda x: x[0])
        v = [(int(x[0]), float(x[3]), float(x[4]), float(x[2]), float(x[1])) for x in d]
    print(f"===== {fuente}: {len(v)} velas diarias")
    c, ops = backtest(v[:-1], verbose=True)
    print("cambios", c, "en", len(v) - 61, "días")
    for o in ops: print("  op", o[0], f"{o[1]:+.1f}%", o[2])
print("\n===== Simulación de corridas (Telegram impreso)")
b.enviar_telegram = lambda t, chat_id=None: print("----TELEGRAM----\n" + t + "\n----------------") or True
b.TELEGRAM_TOKEN = ""
est = b.cargar_estado(); est["iniciado"] = True; est["ultimo_resumen"] = "2099-01-01"
b.revisar(est, forzar_indicadores=True); b.guardar_estado(est)
print("estado senal:", est.get("senal"))
b.revisar(est, forzar_indicadores=True); b.guardar_estado(est)  # no debe repetir el aviso
print("\n===== /senal"); print(b.texto_senal())
print("\n===== /estado"); print(b.texto_estado())
print("\n===== /ayuda"); print(b.texto_ayuda())
import json
print("VELAS_JSON " + json.dumps(b.velas("1d", 1000)))

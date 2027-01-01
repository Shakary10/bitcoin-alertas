# Monitor de Bitcoin con alertas por Telegram

Vigila el precio de Bitcoin y te manda por Telegram:

- **Niveles de precio**: cuando baja del nivel bajo o sube del nivel alto. Por defecto
  se ajustan solos cada día: `NIVELES_PCT` % (7) abajo y arriba del promedio de los
  últimos `NIVELES_DIAS` días (3). Si el precio ya los cruzó, se vuelven a centrar
  en el precio del momento (el siguiente aviso llega si se mueve otro 7 %). Con `NIVELES_AUTO` = `0` se usan `NIVEL_BAJO` y `NIVEL_ALTO` fijos.
- **Movimientos bruscos**: cambio de ±`UMBRAL_PCT` % en `VENTANA_MIN` minutos.
- **RSI** (1 hora y diario): entrada en sobrecompra / sobreventa.
- **MACD diario** (12, 26, 9): cruces alcistas y bajistas del impulso
  (el de 1 hora es opcional con `MACD_1H_ALERTAS=1`; da muchas señales).
- **Medias móviles diarias**: cruce dorado / cruce de la muerte (50 vs 200 días)
  y cuando el precio cierra por encima o por debajo de la media de 200 días.
- **Señal de trading por tendencia** (`/senal`): COMPRAR, VENDER o ESPERAR, con
  confianza, stop loss y objetivos. Ver la sección "Señal de trading" más abajo.
- **Resumen diario** a la hora `RESUMEN_HORA` (también te confirma que sigue vivo).
- **Respuestas a pedido**: escríbele al bot `/precio` o `/estado` cuando quieras.

Cada alerta explica qué significa y qué considerar. Son avisos de referencia,
**no recomendaciones de inversión**.

Solo usa Python 3.9+ y su librería estándar. No hay que instalar nada.

## 1. Crear el bot de Telegram (2 minutos)
1. En Telegram busca **@BotFather** y escríbele `/newbot`.
2. Ponle un nombre y un usuario que termine en `bot`.
3. Te da un **token** (algo como `123456:ABC-DEF...`). Guárdalo.
4. Busca tu nuevo bot y escríbele "hola".
5. Para saber tu **chat id**, abre en el navegador
   `https://api.telegram.org/bot<TU_TOKEN>/getUpdates` y busca `"chat":{"id":...}`,
   o corre `python3 bitcoin_alertas.py --chat-id` con `TELEGRAM_TOKEN` definido.

## 2. Ponerlo a correr 24/7 en GitHub (gratis, sin servidor)
El repositorio ya trae `.github/workflows/monitor.yml`, que revisa Bitcoin
cada 5 minutos en los servidores de GitHub.

1. En el repositorio: **Settings → Secrets and variables → Actions → New repository secret**
   - `TELEGRAM_TOKEN` = el token del bot
   - `TELEGRAM_CHAT_ID` = tu chat id
2. Pestaña **Actions → Monitor de Bitcoin → Run workflow**, elige `prueba`:
   te debe llegar un mensaje a Telegram.
3. Listo. A partir de ahí corre solo. La primera revisión te manda un resumen
   de arranque.

Cosas a saber:
- GitHub no es exacto con los horarios: una corrida de "cada 5 minutos" a veces
  se retrasa o se salta en horas pico. No sirve para reaccionar al segundo.
- El repositorio es **público**, así que los minutos de Actions son ilimitados.
  El token no queda expuesto: vive en los Secrets, que nadie más puede ver.
  Si lo haces **privado**, cambia el `cron` a `*/30 * * * *` para no pasarte
  de los 2,000 minutos gratis al mes.
- Si GitHub desactiva el workflow por inactividad (pasa en repos públicos sin
  commits en 60 días), te avisa por correo; se reactiva con un clic en Actions.
- Lo notarás porque dejará de llegar el resumen diario.

### Pedirle una actualización al bot
Escríbele al bot en Telegram (también aparecen en el botón de menú **/**):

| Comando | Qué contesta |
|---|---|
| `/precio` | Precio actual, cambio en 1 hora y en 24 horas, y tus niveles |
| `/senal` | Señal de trading: comprar / vender / esperar, por qué, stop loss y objetivos |
| `/estado` | Resumen completo: RSI, MACD, medias móviles y qué considerar |
| `/presupuesto` | Cuánto tienes para invertir, en dólares (`/presupuesto 2000`). Ver abajo |
| `/riesgo` | Qué % de tu presupuesto arriesgar por operación (`/riesgo 2`) |
| `/entrada` | Tus dos precios para decidir cuándo entrar (`/entrada 51600 47600`). Ver abajo |
| `/rebote` | Avisos de rebotes cortos: monto (`/rebote 300`), comisión (`/rebote comision 0.1`), `si` / `no`. Ver abajo |
| `/ayuda` | La lista de comandos |

También entiende las palabras sin diagonal (`precio`, `estado`, `resumen`).

Cada corrida se queda escuchando unos 3.5 minutos después de revisar, así que
normalmente contesta en segundos. Si escribes justo entre una corrida y la
siguiente, puede tardar uno o dos minutos. Si las corridas se detienen (por
ejemplo, si vence el token de cron-job.org), el bot tampoco contestará.

### Compartir el bot con amigos
Por defecto el bot solo te escribe a ti. Para que un amigo también reciba las
alertas y pueda pedir `/precio` y `/estado`:

1. Pásale el usuario de tu bot y pídele que le escriba cualquier cosa.
2. El bot le contesta que es privado, y a ti te llega un mensaje con el
   **chat id** de tu amigo (un número).
3. En GitHub: **Settings → Secrets and variables → Actions → New repository secret**,
   nombre `CHATS_AUTORIZADOS`, valor el número. Si son varios, sepáralos con
   comas: `123456789,987654321`. Para agregar a otro después, edita el secreto
   (botón del lápiz) y vuelve a escribir la lista completa.
4. Desde la siguiente revisión (máximo 5 minutos) tu amigo ya recibe alertas y respuestas.

Tus amigos reciben lo mismo que tú: alertas automáticas, señales y el resumen
diario. Los avisos técnicos (por ejemplo, si el monitor no logra obtener el
precio) y el aviso de que alguien desconocido le escribió te llegan solo a ti.
Para quitar a alguien, bórralo de la lista.

### Sugerencias según el presupuesto de cada quien
El bot le pregunta una vez a cada usuario cuánto tiene para invertir (se
contesta con el número, en dólares). Se puede cambiar cuando sea con
`/presupuesto 3000` o borrar con `/presupuesto borrar`.

Con eso, en cada señal (alertas, `/senal`, `/estado` y resumen diario) cada
persona recibe además una parte **solo para ella**:

- **COMPRAR**: cuánto comprar en dólares y en BTC, cuánto ganaría en los
  objetivos 1 y 2 y cuánto perdería si toca el stop.
- **VENDER / ESPERAR**: que no compre y su dinero espere; y la opción de
  comprar una cantidad fija cada mes si prefiere acumular a largo plazo.
- **Stop u objetivo alcanzado**: cuánto habría perdido o ganado con lo sugerido.

Cómo se calcula cuánto comprar: se arriesga como máximo el `RIESGO_PCT` % del
presupuesto (1 % por defecto; cada quien lo cambia con `/riesgo`). Si el stop
está a 10 % del precio y tu presupuesto es $2,000, arriesgar 1 % ($20) quiere
decir comprar $200: si toca el stop pierdes $20. Nunca sugiere poner más del
`POSICION_MAX_PCT` % (50) del presupuesto en una sola operación.

Privacidad: el monto de cada quien solo se le manda a esa persona, nunca se
escribe en los registros de GitHub (que son públicos) y se guarda cifrado con
una clave sacada del token del bot. Si cambias el token, el bot vuelve a
preguntar.

### Plan de entrada: cuándo meter el dinero
Para quien tiene su dinero afuera y espera el momento de entrar. Se manda
`/entrada` con dos precios, por ejemplo `/entrada 51600 47600`:

- **El más alto**: cuando un día **cierra** arriba de ahí (6 pm hora de México),
  avisa. Si la señal del bot también dice COMPRAR, es una **posible entrada** y
  dice cuánto comprar según tu presupuesto. Si no, dice que sigas esperando y
  vuelve a avisar cuando se cumplan las dos cosas.
- **El más bajo**: cuando el precio baja de ahí, avisa que sigas esperando.
- Si después de un cierre arriba el precio vuelve a cerrar abajo, también avisa.
- **Si tus precios quedan viejos**, avisa y propone dos nuevos. Pasa cuando Bitcoin
  lleva 3 días cerrando fuera de ellos y ya se alejó mucho (más de 4 veces lo que se
  mueve en un día normal), o cuando tienen 30 días y el mercado ya es otro. Los nuevos
  salen del máximo y el mínimo de los últimos 10 días. Nada cambia solo: para
  aceptarlos hay que tocar `/entrada_nueva`. Si no, lo recuerda cada 14 días.

Mientras falte el cierre, las señales de COMPRAR te recuerdan que tu plan todavía
no se cumple. `/entrada` solo muestra cómo va; `/entrada borrar` lo quita. Cada
quien tiene su propio plan, guardado igual que el presupuesto. El bot solo avisa:
no compra ni vende.

### Rebotes cortos: compras chicas después de una caída
Aparte de la señal de tendencia, el bot avisa de rebotes cortos (horas a días):

- **Cuándo**: Bitcoin cayó 8 % o más en 3 días, el RSI de 1 hora llegó a 30 o menos y
  después una vela de 1 hora cierra arriba del máximo de las 8 horas anteriores. No
  compra mientras cae.
- **Qué dice**: cuánto meter, precio de compra, de venta (1.5 veces la distancia al
  stop), stop (debajo del mínimo) y cuánto ganas o pierdes ya con comisiones. Luego
  avisa cuándo salir: venta, stop, o 7 días sin tocar ninguno.
- **Cuánto**: hasta `REBOTE_PARTE_PCT` % (15) del presupuesto, o lo que pongas con
  `/rebote 300`, sin pasar nunca de tu `/riesgo` si toca el stop.
- **Comisión**: cuenta `REBOTE_COMISION_PCT` % (0.5) al comprar y otra vez al vender.
  Pon la tuya con `/rebote comision 0.1`. Si con tu comisión la ganancia posible es
  menor que la pérdida posible, no avisa.
- Al dueño le llega de inicio; un amigo lo enciende con `/rebote si`.

Prueba con velas de 1 hora de Binance, 2022 a 2026: 68 rebotes, 29 con ganancia. En
promedio, +0.06 % por operación con comisión de 0.1 %, y -0.74 % con 0.5 % siguiéndolos
todos. **No hay ventaja demostrada**: es para probar con poco dinero.

### Cambiar los ajustes sin tocar el código
En **Settings → Secrets and variables → Actions → Variables** crea las que
quieras cambiar (por ejemplo `NIVELES_PCT` = `5`). La siguiente corrida
ya las usa. `ZONA_HORARIA` por defecto es `America/Mexico_City`; cámbiala si
estás en otro lugar (por ejemplo `America/Bogota`, `Europe/Madrid`).

| Variable | Defecto | Qué hace |
|---|---|---|
| NIVELES_AUTO | 1 | 1 = niveles automáticos; 0 = usar los fijos de abajo |
| NIVELES_PCT | 7 | Distancia de los niveles automáticos al promedio, en % |
| NIVELES_DIAS | 3 | Días del promedio para los niveles automáticos |
| NIVEL_BAJO | 50000 | Nivel bajo fijo (y respaldo si faltan datos) |
| NIVEL_ALTO | 55000 | Nivel alto fijo (y respaldo si faltan datos) |
| UMBRAL_PCT | 4 | % de cambio que dispara alerta |
| VENTANA_MIN | 60 | Ventana en minutos para ese cambio |
| ENFRIAMIENTO_MIN | 60 | Espera mínima entre alertas de % |
| RSI_ALTO | 70 | Por encima = sobrecompra |
| RSI_BAJO | 30 | Por debajo = sobreventa |
| MACD_1H_ALERTAS | 0 | 1 = también alertar cruces de MACD en 1 hora |
| RIESGO_PCT | 1 | % del presupuesto que se arriesga por operación (si la persona no eligió otro con /riesgo) |
| POSICION_MAX_PCT | 50 | Máximo % del presupuesto en una sola compra |
| REBOTE_PARTE_PCT | 15 | Máximo % del presupuesto en cada rebote corto |
| REBOTE_COMISION_PCT | 0.5 | Comisión en %, al comprar y otra vez al vender |
| RESUMEN_HORA | 8 | Hora local del resumen diario (-1 lo apaga) |
| ZONA_HORARIA | UTC (America/Mexico_City en GitHub) | Zona para el resumen diario |
| ESCUCHAR_SEG | 210 (en GitHub) | Segundos que cada corrida se queda contestando comandos (0 = solo al arrancar) |
| INTERVALO_SEG | 60 | Solo modo continuo: cada cuántos segundos revisa |
| INDICADORES_REVISION_MIN | 5 | Solo modo continuo: cada cuántos minutos recalcula RSI/MACD/medias |

## 3. Alternativa: correrlo en tu propia máquina o un servidor
Si quieres revisiones cada minuto, déjalo corriendo en una PC siempre
encendida, una Raspberry Pi o un servidor pequeño (unos 4-5 USD al mes):
```bash
export TELEGRAM_TOKEN="tu_token"
export TELEGRAM_CHAT_ID="tu_chat_id"
python3 bitcoin_alertas.py --prueba      # debe llegarte un mensaje
nohup python3 bitcoin_alertas.py > monitor.log 2>&1 &
```
(Si usas el modo continuo, desactiva el workflow de GitHub para no recibir
alertas dobles: Actions → Monitor de Bitcoin → ⋯ → Disable workflow.)

## Comandos útiles
```bash
python3 bitcoin_alertas.py --resumen           # todos los indicadores ahora mismo
python3 bitcoin_alertas.py --resumen --enviar  # ...y mándalos a Telegram
python3 bitcoin_alertas.py --una-vez           # una revisión y termina (cron)
```

## Notas
- Precio: CoinGecko, y si falla Binance (dominio de datos `data-api.binance.vision`,
  que funciona también desde servidores en EE. UU.) y luego Coinbase.
- Las alertas de nivel solo suenan una vez por cruce; se rearman cuando el
  precio se aleja 1 % del nivel. Al arrancar no avisa de lo que ya estaba
  pasando (por ejemplo, si ya está por encima del nivel alto); eso va en el
  resumen de arranque.
- MACD y medias se calculan con velas ya cerradas para no dar señales que se
  deshacen a los pocos minutos.

## Señal de trading (comprar / vender / esperar)
Pensada para **swing trading**: operaciones que duran de días a semanas. Usa solo
velas diarias ya cerradas (el día cierra a las 6 pm hora de México), así que la
señal cambia como mucho una vez al día.

Cómo decide:
1. **Tendencia**: junta cinco lecturas: precio contra su promedio de 50 días,
   promedio de 20 contra el de 50, si el de 20 va subiendo o bajando, si los
   máximos y mínimos del precio van subiendo o bajando, y si dominan los días
   de compra o de venta. Si 3 o más apuntan al mismo lado, hay tendencia.
2. **Fuerza** (ADX, de 0 a 100): con menos de `SENAL_ADX_MIN` (20) el mercado
   va de lado y no sugiere nada.
3. **Confirmación**: para COMPRAR el impulso (MACD diario) debe ser de subida y
   el RSI diario no estar en sobrecompra; para VENDER, al revés. Si el RSI dice
   que cayó demasiado rápido, sugiere ESPERAR en vez de vender en pánico.
4. Una vez dentro, la señal se mantiene mientras la mayoría de la tendencia
   siga a favor, para no ir y venir.

Plan de cada señal: stop loss a `SENAL_STOP_ATR` (2.5) veces el movimiento de un
día normal (ATR), objetivo 1 a la misma distancia y objetivo 2 al doble. Te
avisa una vez si el precio toca el stop o un objetivo.

Probada con ~2 años de datos de Binance: acierta pocas veces (alrededor de 1 de
cada 3 compras gana), pero las que ganan son más grandes que las pérdidas, y las
señales de vender evitaron buena parte de las caídas. Es una ayuda para decidir,
no una garantía. Con `SENAL_ALERTAS` = `0` deja de avisar los cambios (sigue
disponible con `/senal` y en `/estado`).

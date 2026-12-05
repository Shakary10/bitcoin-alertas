import sys, random, time, os
sys.path.insert(0, "/home/user/bitcoin-alertas")
os.environ["ESTADO_ARCHIVO"] = "/tmp/t/estado.json"
import bitcoin_alertas as b
def serie_sint(seed):
    random.seed(seed); p=60000; serie=[]; t0=int(time.time())//86400*86400 - 400*86400
    drift=[0.004]*150+[-0.006]*120+[0.0]*80+[0.005]*51
    for i,d in enumerate(drift):
        o=p; c=o*(1+d+random.gauss(0,0.025)); h=max(o,c)*(1+abs(random.gauss(0,0.01))); l=min(o,c)*(1-abs(random.gauss(0,0.01)))
        serie.append((t0+i*86400,o,c,h,l)); p=c
    return serie
def backtest(serie, verbose=True):
    plan=None; cambios=0; ops=[]
    for i in range(60, len(serie)):
        prev = plan["tipo"] if plan else None
        s=b.calcular_senal(serie[:i], prev)
        if s and s["senal"]!=prev:
            if plan and plan["tipo"] in ("comprar","vender"):
                d = 1 if plan["tipo"]=="comprar" else -1
                ops.append((plan["tipo"], d*(s["cierre"]-plan["precio"])/plan["precio"]*100, "cambio"))
            cambios+=1
            plan={"tipo":s["senal"],"precio":s["cierre"],"stop":s["stop"],"obj1":s["obj1"],"obj2":s["obj2"]}
            if verbose: print(i, s["senal"], s["confianza"], round(s["cierre"]), "adx",round(s["adx"]), s["tendencia"])
        # stop check with next day's low/high
        if plan and plan["tipo"] in ("comprar","vender") and i < len(serie):
            v=serie[i]
            if (plan["tipo"]=="comprar" and v[4]<=plan["stop"]) or (plan["tipo"]=="vender" and v[3]>=plan["stop"]):
                d = 1 if plan["tipo"]=="comprar" else -1
                ops.append((plan["tipo"], d*(plan["stop"]-plan["precio"])/plan["precio"]*100, "stop"))
                if verbose: print(i, "  STOP", plan["stop"])
                plan["tipo"]="stop"
    return cambios, ops
if __name__=="__main__":
    for seed in (1,2,3):
        c,ops=backtest(serie_sint(seed), seed==1)
        print("seed",seed,"cambios",c,"ops",[(o[0][0],round(o[1],1),o[2]) for o in ops])

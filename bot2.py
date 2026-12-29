import os, time, csv, requests
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT = os.getenv("TELEGRAM_CHAT_ID")
BASE = "https://fapi.binance.com"
TZ = ZoneInfo("Europe/London")
RAPOR_SAATI = 21        # Londra saati, günde 1 kere
DOSYA = "sinyaller_test.csv"
ALANLAR = ["zaman", "acilis", "sembol", "yon", "fiyat"]

TARAMA_ARALIK = 60      # saniye
PARALEL = 8
MUM_YUZDE = 5           # açık mum: AL open->high, SAT open->low %
# Kırılım
BO_LEN = 20
BO_TAMPON = 0.5
HACIM_CARPAN = 2.0
RSI_AL = 60
RSI_SAT = 40
# Pump / Dump
PUMP_LEN = 12
PUMP_HACIM = 1.2
PUMP_GOVDE = 1.2
BEKLEME = 10 * 900 * 1000   # aynı coin, aynı yön için 10 mum (ms)

oturum = requests.Session()
gonderilen = {}             # (sembol, yön) -> son sinyal mumunun açılış zamanı


def get(path, **p):
    r = oturum.get(BASE + path, params=p, timeout=15)
    if r.status_code in (418, 429):
        bekle = int(r.headers.get("Retry-After", 120))
        print(f"Rate limit, {bekle} sn bekleniyor")
        time.sleep(bekle)
    r.raise_for_status()
    # limit dakikada 2400, diğer bota pay bırak
    if int(r.headers.get("X-MBX-USED-WEIGHT-1M", 0)) > 1800:
        time.sleep(60 - time.time() % 60 + 1)
    return r.json()


def telegram(msg):
    try:
        r = oturum.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                        data={"chat_id": CHAT, "text": msg}, timeout=15)
        r.raise_for_status()
        return True
    except Exception as e:
        print("telegram hata:", type(e).__name__)
        return False


def kaydet(s, yon, acilis, fiyat):
    yeni = not os.path.exists(DOSYA)
    with open(DOSYA, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if yeni:
            w.writerow(ALANLAR)
        w.writerow([time.time(), acilis, s, yon, fiyat])


def oku():
    if not os.path.exists(DOSYA):
        return []
    with open(DOSYA, newline="", encoding="utf-8") as f:
        return [{"zaman": float(r["zaman"]), "acilis": int(r["acilis"]), "sembol": r["sembol"],
                 "yon": int(r["yon"]), "fiyat": float(r["fiyat"])} for r in csv.DictReader(f)]


def rapor():
    simdi = datetime.now(TZ)
    bas = (simdi - timedelta(days=1)).replace(
        hour=RAPOR_SAATI, minute=0, second=0, microsecond=0).timestamp()
    liste = [r for r in oku() if r["zaman"] >= bas]
    fiyatlar = {x["symbol"]: float(x["price"]) for x in get("/fapi/v1/ticker/price")}
    satirlar, uclar, sonlar = [], [], []
    for r in liste:
        s, yon, giris = r["sembol"], r["yon"], r["fiyat"]
        try:
            k = get("/fapi/v1/klines", symbol=s, interval="1m",
                    startTime=int(r["zaman"] * 1000), limit=1500)
            if yon == 1:
                uc = max([float(x[2]) for x in k] + [giris])
            else:
                uc = min([float(x[3]) for x in k] + [giris])
            son = fiyatlar[s]
        except Exception as e:
            print("rapor hata", s, e)
            continue
        uc_y = (uc - giris) / giris * 100 * yon
        son_y = (son - giris) / giris * 100 * yon
        uclar.append(uc_y)
        sonlar.append(son_y)
        satirlar.append(f"{'AL' if yon == 1 else 'SAT'} {s}\n  giriş {giris} | "
                        f"{'en yüksek' if yon == 1 else 'en düşük'} {uc} (%{uc_y:+.2f}) | "
                        f"şimdi %{son_y:+.2f}")
    metin = (f"📅 PUMP/DUMP + KIRILIM raporu ({simdi.strftime('%Y-%m-%d')})\n"
             f"Sinyal: {len(liste)}\n")
    if uclar:
        metin += (f"Ort. lehine en uç hareket: %{sum(uclar) / len(uclar):+.2f}\n"
                  f"Şu an ort. lehine hareket: %{sum(sonlar) / len(sonlar):+.2f}\n")
    parca = metin
    for satir in satirlar:
        if len(parca) + len(satir) > 3500:
            telegram(parca)
            parca = ""
        parca += "\n" + satir
    telegram(parca)


def ema(vals, n):
    k = 2 / (n + 1)
    out = [vals[0]]
    for x in vals[1:]:
        out.append(x * k + out[-1] * (1 - k))
    return out


def rsi(vals, n=14):
    d = [vals[i] - vals[i - 1] for i in range(1, len(vals))]
    ort_k = sum(max(x, 0) for x in d[:n]) / n
    ort_y = sum(max(-x, 0) for x in d[:n]) / n
    for x in d[n:]:
        ort_k = (ort_k * (n - 1) + max(x, 0)) / n
        ort_y = (ort_y * (n - 1) + max(-x, 0)) / n
    return 100.0 if ort_y == 0 else 100 - 100 / (1 + ort_k / ort_y)


def kosullar(k, i, yon):
    """i numaralı mumda (kirilim, pump/dump) var mı? yon: 1 AL, -1 SAT"""
    o = float(k[i][1])
    c = [float(x[4]) for x in k[:i + 1]]
    v = [float(x[5]) for x in k[i - 19:i + 1]]
    ort = sum(v) / 20
    if ort <= 0 or o <= 0:
        return False, False
    hacim_x = v[-1] / ort
    sutun = 2 if yon == 1 else 3            # high / low
    uc = max if yon == 1 else min

    seviye = uc(float(x[sutun]) for x in k[i - BO_LEN:i])
    kirilim = ((c[-1] - seviye * (1 + yon * BO_TAMPON / 100)) * yon > 0
               and (c[-2] - seviye) * yon <= 0
               and hacim_x > HACIM_CARPAN)
    if kirilim:
        macd = [a - b for a, b in zip(ema(c, 12), ema(c, 26))]
        rsi_v = rsi(c)
        fark = macd[-1] - ema(macd, 9)[-1]
        kirilim = (rsi_v > RSI_AL if yon == 1 else rsi_v < RSI_SAT) and fark * yon > 0

    onceki = uc(float(x[sutun]) for x in k[i - PUMP_LEN:i])
    govde = (c[-1] - o) / o * 100 * yon
    pump = (govde >= PUMP_GOVDE and (c[-1] - onceki) * yon > 0
            and hacim_x >= PUMP_HACIM)
    return kirilim, pump


def mum_boyu(mum, yon):
    o = float(mum[1])
    return (float(mum[2 if yon == 1 else 3]) - o) / o * 100 * yon


def sinyal_var(k, j, yon):
    """j mumu %5+ ise; kırılım ve pump/dump aynı mumda ya da yan yana iki mumda mı?"""
    if j < 60 or mum_boyu(k[j], yon) < MUM_YUZDE:
        return None
    kir, pump = kosullar(k, j, yon)
    if not (kir or pump):
        return None
    if kir and pump:
        return "aynı mumda"
    onceki_kir, onceki_pump = kosullar(k, j - 1, yon)
    ad = "PUMP" if yon == 1 else "DUMP"
    if kir and onceki_pump:
        return f"önce {ad}, sonra kırılım"
    if pump and onceki_kir:
        return f"önce kırılım, sonra {ad}"
    return None


def hesapla(s):
    """Açık mum ve az önce kapanan mum kontrol edilir."""
    try:
        kisa = get("/fapi/v1/klines", symbol=s, interval="15m", limit=2)
        if not any(mum_boyu(x, y) >= MUM_YUZDE for x in kisa for y in (1, -1)):
            return []
        k = get("/fapi/v1/klines", symbol=s, interval="15m", limit=300)
        bulunan = []
        for j in (len(k) - 2, len(k) - 1):
            for yon in (1, -1):
                durum = sinyal_var(k, j, yon)
                if durum:
                    bulunan.append((s, yon, k[j][0], mum_boyu(k[j], yon),
                                    durum, float(k[-1][4])))
        return bulunan
    except Exception as e:
        print(s, e)
        return []


def tara():
    basla = time.time()
    semboller = [x["symbol"] for x in get("/fapi/v1/exchangeInfo")["symbols"]
                 if x["quoteAsset"] == "USDT" and x["contractType"] == "PERPETUAL"
                 and x["status"] == "TRADING"]
    with ThreadPoolExecutor(max_workers=PARALEL) as havuz:
        for bulunan in havuz.map(hesapla, semboller):
            for s, yon, acilis, mum, durum, fiyat in bulunan:
                if (s, yon) in gonderilen and acilis - gonderilen[(s, yon)] < BEKLEME:
                    continue
                baslik = "🚀 KIRILIM + PUMP AL" if yon == 1 else "🔻 KIRILIM + DUMP SAT"
                isaret = "+" if yon == 1 else "-"
                if telegram(f"{baslik} {s}\n15m mum: {isaret}%{mum:.1f}\n"
                            f"{durum}\nFiyat: {fiyat}"):
                    gonderilen[(s, yon)] = acilis
                    kaydet(s, yon, acilis, fiyat)
    print(f"{len(semboller)} coin, {time.time() - basla:.0f} sn")


for r in oku():
    gonderilen[(r["sembol"], r["yon"])] = r["acilis"]
# 21:00'den sonra başlatılırsa bugün rapor atmaz, yarın 21:00'i bekler
acilis_ani = datetime.now(TZ)
son_rapor_gun = acilis_ani.date() if acilis_ani.hour >= RAPOR_SAATI else None

while True:
    basla = time.time()
    try:
        tara()
        simdi = datetime.now(TZ)
        if simdi.hour >= RAPOR_SAATI and son_rapor_gun != simdi.date():
            rapor()
            son_rapor_gun = simdi.date()
    except Exception as e:
        print("hata:", e)
    time.sleep(max(5, TARAMA_ARALIK - (time.time() - basla)))

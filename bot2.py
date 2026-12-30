import os, time, csv, requests
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT = os.getenv("TELEGRAM_CHAT_ID")
BASE = "https://fapi.binance.com"
TZ = ZoneInfo("Europe/London")
RAPOR_SAATI = 21        # Londra saati, günde 1 kere
RAPOR_GUN = 3           # raporda kaç günlük sinyal takip edilir
DOSYA = "sinyaller_test.csv"
ALANLAR = ["zaman", "acilis", "sembol", "yon", "fiyat",
           "hacim_x", "hacim24", "rsi", "durum"]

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
ONAY_MUM = 45           # 1dk PUMP/DUMP bu kadar mum içinde gelmeli

oturum = requests.Session()
gonderilen = {}             # (sembol, yön) -> son sinyal mumunun açılış zamanı
bekleyen = {}               # (sembol, yön) -> 1dk onayı bekleyen sinyal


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


def oku():
    if not os.path.exists(DOSYA):
        return []
    with open(DOSYA, newline="", encoding="utf-8") as f:
        liste = []
        for r in csv.DictReader(f):
            satir = {a: r.get(a) or "" for a in ALANLAR}
            satir.update(zaman=float(r["zaman"]), acilis=int(r["acilis"]),
                         yon=int(r["yon"]), fiyat=float(r["fiyat"]))
            liste.append(satir)
        return liste


def kaydet(s, yon, acilis, fiyat, hacim_x, hacim24, rsi_v, durum):
    liste = oku()
    liste.append(dict(zip(ALANLAR, [time.time(), acilis, s, yon, fiyat,
                                    hacim_x, hacim24, rsi_v, durum])))
    # dosya baştan yazılır, eski kayıtlar da yeni sütunlara uyar
    with open(DOSYA, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=ALANLAR)
        w.writeheader()
        w.writerows(liste)


def saat(t):
    return datetime.fromtimestamp(t, TZ).strftime("%d.%m %H:%M")


def rapor():
    simdi = datetime.now(TZ)
    bas = (simdi - timedelta(days=RAPOR_GUN)).replace(
        hour=RAPOR_SAATI, minute=0, second=0, microsecond=0).timestamp()
    liste = [r for r in oku() if r["zaman"] >= bas]
    fiyatlar = {x["symbol"]: float(x["price"]) for x in get("/fapi/v1/ticker/price")}
    satirlar, uclar, sonlar = [], [], []
    for r in liste:
        s, yon, giris = r["sembol"], r["yon"], r["fiyat"]
        try:
            k = get("/fapi/v1/klines", symbol=s, interval="5m",
                    startTime=int(r["zaman"] * 1000), limit=1500)
            sutun = 2 if yon == 1 else 3
            noktalar = [(giris, r["zaman"])] + [(float(x[sutun]), x[0] / 1000) for x in k]
            uc, uc_zaman = (max if yon == 1 else min)(noktalar, key=lambda n: n[0])
            son = fiyatlar[s]
        except Exception as e:
            print("rapor hata", s, e)
            continue
        uc_y = (uc - giris) / giris * 100 * yon
        son_y = (son - giris) / giris * 100 * yon
        uclar.append(uc_y)
        sonlar.append(son_y)
        satir = (f"{'AL' if yon == 1 else 'SAT'} {s} ({saat(r['zaman'])})\n  giriş {giris} | "
                 f"{'en yüksek' if yon == 1 else 'en düşük'} {uc} (%{uc_y:+.2f}, "
                 f"{saat(uc_zaman)}) | şimdi %{son_y:+.2f}")
        if r["durum"]:
            satir += (f"\n  hacim {r['hacim_x']}x | 24s {r['hacim24']}M$ | "
                      f"RSI {r['rsi']} | {r['durum']}")
        satirlar.append(satir)
    metin = (f"📅 PUMP/DUMP + KIRILIM raporu ({simdi.strftime('%Y-%m-%d')}), son {RAPOR_GUN} gün\n"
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
                    hacim_x = float(k[j][5]) / (sum(float(x[5]) for x in k[j - 19:j + 1]) / 20)
                    rsi_v = rsi([float(x[4]) for x in k[:j + 1]])
                    bulunan.append((s, yon, k[j][0], mum_boyu(k[j], yon),
                                    durum, float(k[-1][4]),
                                    round(hacim_x, 1), round(rsi_v)))
        return bulunan
    except Exception as e:
        print(s, e)
        return []


def hacim_24s(s):
    """24 saatlik hacim, milyon USDT."""
    try:
        return round(float(get("/fapi/v1/ticker/24hr", symbol=s)["quoteVolume"]) / 1e6, 1)
    except Exception as e:
        print(s, e)
        return "?"


def onay_kontrol():
    """Bekleyen sinyalde 1dk PUMP/DUMP geldiyse mesajı atar, süre dolduysa siler."""
    for (s, yon), b in list(bekleyen.items()):
        son = b["bas"] + ONAY_MUM * 60000
        try:
            k = get("/fapi/v1/klines", symbol=s, interval="1m", limit=99,
                    endTime=int(min(time.time() * 1000, son - 1)))
            sira = next((i for i in range(20, len(k))
                         if b["bas"] <= k[i][0] < son and kosullar(k, i, yon)[1]), None)
            if sira is None:
                if time.time() * 1000 >= son:
                    del bekleyen[(s, yon)]
                continue
            fiyat = float(k[-1][4])
            baslik = "🚀 KIRILIM + PUMP AL" if yon == 1 else "🔻 KIRILIM + DUMP SAT"
            isaret = "+" if yon == 1 else "-"
            ad = "PUMP" if yon == 1 else "DUMP"
            kacinci = (k[sira][0] - b["bas"]) // 60000 + 1
            if telegram(f"{baslik} {s}\n15m mum: {isaret}%{b['mum']:.1f}\n{b['durum']}\n"
                        f"1dk {ad} onayı: {kacinci}. mum\nFiyat: {fiyat}"):
                del bekleyen[(s, yon)]
                kaydet(s, yon, b["acilis"], fiyat, b["hacim_x"], hacim_24s(s),
                       b["rsi"], b["durum"])
        except Exception as e:
            print("onay hata", s, e)


def tara():
    basla = time.time()
    semboller = [x["symbol"] for x in get("/fapi/v1/exchangeInfo")["symbols"]
                 if x["quoteAsset"] == "USDT" and x["contractType"] == "PERPETUAL"
                 and x["status"] == "TRADING"]
    with ThreadPoolExecutor(max_workers=PARALEL) as havuz:
        for bulunan in havuz.map(hesapla, semboller):
            for s, yon, acilis, mum, durum, fiyat, hacim_x, rsi_v in bulunan:
                if (s, yon) in gonderilen and acilis - gonderilen[(s, yon)] < BEKLEME:
                    continue
                # sinyalden sonra açılan ilk 1dk mumdan itibaren beklenir
                bekleyen[(s, yon)] = {"bas": (int(time.time() // 60) + 1) * 60000,
                                      "acilis": acilis, "mum": mum, "durum": durum,
                                      "hacim_x": hacim_x, "rsi": rsi_v}
                gonderilen[(s, yon)] = acilis
    onay_kontrol()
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

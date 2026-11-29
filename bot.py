import os, time, csv, statistics, requests
from datetime import datetime, timezone
try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None

TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT = os.getenv("TELEGRAM_CHAT_ID")
BASE = "https://fapi.binance.com"

# ---------------- AYARLAR ----------------
TARAMA_ARALIK = 120     # tarama sikligi (sn). Acik mumu taradigi icin sik tarar.
MIN_HACIM = 1_000_000   # 24s USDT hacim ALT SINIRI (coin sayisi sinirli degil)
COOLDOWN = 3600         # ayni coine tekrar sinyal bekleme (sn)

# Mum (ACIK / henuz kapanmamis 15m mum)
MUM_BOY = 7.0           # acik mumun boyu: acilistan en yukseğe (open->high) en az % kac olsun

# SMA100
SMA_ZAMAN = "15m"       # "15m" (grafikteki turuncu cizgi), "1h" ya da "4h"
SMA_LEN = 100
SMA_ESIK = 3.0          # mum dibi SMA100'e en fazla %3 uzakta olsun (ustunde ya da altinda)
SMA_TEMAS = True        # ayrica acik mum SMA100'e TEMAS etsin (dusuk <= SMA <= yuksek)

# KIRILIM: SMC + FIBO TRADE Pine kodundaki "Kirilim" modulu (ayni varsayilanlar)
BO_LEN = 20             # onceki 20 mumun en yuksegi
BO_TAMPON = 0.5         # kirilim onay tamponu %
HACIM_CARPAN = 2.0      # hacim, 20 mumluk ortalamanin kac kati
RSI_AL = 60             # AL icin RSI alt siniri (MACD de pozitif olmali)
RSI_SAT = 40            # sadece Pine'in "sinyaller arasi 5 mum" zinciri icin
SINYAL_ARASI = 5        # Pine: iki kirilim sinyali arasi en az 5 mum

# Gunluk rapor
RAPOR_SAATI = 20        # her aksam bu saatte (asagidaki saat diliminde) detayli analiz CSV'si gelsin
RAPOR_TZ = "Europe/London"
HEDEFLER = [1.0, 3.0, 5.0]   # raporda "stopa once hedefe degdi mi" kontrolu (%)

DOSYA = "sinyaller_kirilim_sma.csv"
RAPOR_DURUM = "son_rapor.txt"   # raporun bugun gonderilip gonderilmedigini hatirlar
ALANLAR = ["zaman", "tarih", "sembol", "fiyat", "mum_acilis", "mum_boy", "seviye", "sma",
           "sma_mesafe", "hacim_x", "rsi", "alici_payi", "stop", "teyit",
           "en_yuksek_24s", "en_dusuk_24s", "sonuc_24s", "stop_vurdu", "durum"]

oturum = requests.Session()
kayitlar = []
son = {}             # sembol -> son sinyal zamani
gonderildi = set()   # "SEMBOL|mum_acilis" -> ayni mum icin tekrar sinyal yok
son_tarama = 0


# ---------- yardimcilar ----------
def get(path, **p):
    for _ in range(2):
        r = oturum.get(BASE + path, params=p, timeout=15)
        if r.status_code in (418, 429):
            bekle = int(r.headers.get("Retry-After", 120))
            print(f"Rate limit, {bekle} sn bekleniyor")
            time.sleep(bekle)
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("Rate limit devam ediyor")


def telegram(msg):
    try:
        oturum.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                    data={"chat_id": CHAT, "text": msg}, timeout=15)
    except Exception as e:
        print("telegram hata:", e)


def csv_yaz():
    with open(DOSYA, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=ALANLAR)
        w.writeheader()
        w.writerows(kayitlar)


def csv_yukle():
    if not os.path.exists(DOSYA):
        return
    with open(DOSYA, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            r["zaman"] = float(r["zaman"])
            r["fiyat"] = float(r["fiyat"])
            r["stop"] = float(r["stop"])
            r["seviye"] = float(r["seviye"])
            r["mum_acilis"] = int(r["mum_acilis"])
            kayitlar.append(r)
            son[r["sembol"]] = max(son.get(r["sembol"], 0), r["zaman"])
            gonderildi.add(f"{r['sembol']}|{r['mum_acilis']}")


def ema(vals, n):
    k = 2 / (n + 1)
    out = [vals[0]]
    for x in vals[1:]:
        out.append(x * k + out[-1] * (1 - k))
    return out


def rsi_seri(c, n=14):
    out = [50.0] * len(c)
    d = [c[i] - c[i - 1] for i in range(1, len(c))]
    ak = sum(max(x, 0) for x in d[:n]) / n
    ay = sum(max(-x, 0) for x in d[:n]) / n
    for i in range(n, len(c)):
        if i > n:
            x = d[i - 1]
            ak = (ak * (n - 1) + max(x, 0)) / n
            ay = (ay * (n - 1) + max(-x, 0)) / n
        out[i] = 100.0 if ay == 0 else 100 - 100 / (1 + ak / ay)
    return out


# ---------- Pine kirilimi (acik mumda) ----------
def pine_kirilim_acik_mum(o, h, l, c, v):
    """Listelerin SON elemani acik mum (guncel fiyat, su ana kadarki hacim).
    Pine'daki 'Kirilim AL' kosulu + 'iki sinyal arasi en az 5 mum' kurali."""
    n = len(c)
    i = n - 1
    macd = [a - b for a, b in zip(ema(c, 12), ema(c, 26))]
    hist = [m - sg for m, sg in zip(macd, ema(macd, 9))]
    rsi = rsi_seri(c)

    def kosul(b):
        vol_ort = sum(v[b - 19:b + 1]) / 20
        hacim_ok = vol_ort > 0 and v[b] > HACIM_CARPAN * vol_ort
        direnc = max(h[b - BO_LEN:b])
        destek = min(l[b - BO_LEN:b])
        esik = direnc * (1 + BO_TAMPON / 100)
        al = c[b] > esik and c[b - 1] <= direnc and hacim_ok and rsi[b] > RSI_AL and hist[b] > 0
        sat = (c[b] < destek * (1 - BO_TAMPON / 100) and c[b - 1] >= destek and hacim_ok
               and rsi[b] < RSI_SAT and hist[b] < 0)
        return al, sat, esik, (v[b] / vol_ort if vol_ort else 0)

    # kapanmis mumlarda Pine'in "son sinyal" zinciri
    son_sinyal = -999
    for b in range(BO_LEN + 1, i):
        al, sat, _, _ = kosul(b)
        if (al or sat) and b - son_sinyal >= SINYAL_ARASI:
            son_sinyal = b

    al, _, esik, hx = kosul(i)
    if al and i - son_sinyal >= SINYAL_ARASI:
        return {"esik": esik, "hacim_x": hx, "rsi": rsi[i]}
    return None


# ---------- sinyal mantigi ----------
def analiz(s):
    """Acik 15m mumda: open->high >= %7, SMA100'e temas + mum dibi max %3 yakin, Pine kirilimi."""
    k = get("/fapi/v1/klines", symbol=s, interval="15m", limit=300)
    if len(k) < 150:
        return None
    acik = k[-1]
    mo, mh, ml, fiyat = float(acik[1]), float(acik[2]), float(acik[3]), float(acik[4])
    boy = (mh - mo) / mo * 100
    if boy < MUM_BOY:                       # en ucuz kontrol once
        return None

    o = [float(x[1]) for x in k]
    h = [float(x[2]) for x in k]
    l = [float(x[3]) for x in k]
    c = [float(x[4]) for x in k]
    v = [float(x[5]) for x in k]

    # SMA100 (acik mumun anlik kapanisi dahil, TradingView gibi)
    if SMA_ZAMAN == "15m":
        sma = sum(c[-SMA_LEN:]) / SMA_LEN
    else:
        kt = get("/fapi/v1/klines", symbol=s, interval=SMA_ZAMAN, limit=SMA_LEN)
        if len(kt) < SMA_LEN:
            return None
        sma = sum(float(x[4]) for x in kt) / SMA_LEN
    mesafe = (ml - sma) / sma * 100         # mum dibinin SMA'ya uzakligi (- ise SMA'nin altina inmis)
    if abs(mesafe) > SMA_ESIK:
        return None
    if SMA_TEMAS and not (ml <= sma <= mh):
        return None

    pk = pine_kirilim_acik_mum(o, h, l, c, v)
    if pk is None:
        return None

    qv = float(acik[7])
    alici = float(acik[10]) / qv * 100 if qv > 0 else 50.0
    return {"mum_acilis": int(acik[0]), "mum_boy": boy, "seviye": pk["esik"], "sma": sma,
            "mesafe": mesafe, "hacim_x": pk["hacim_x"], "rsi": pk["rsi"], "alici": alici,
            "stop": ml, "fiyat": fiyat}


# ---------- sinyal kaydi ----------
def sinyal_ekle(s, t, d):
    simdi = time.time()
    son[s] = simdi
    gonderildi.add(f"{s}|{d['mum_acilis']}")
    kayitlar.append({
        "zaman": simdi,
        "tarih": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "sembol": s, "fiyat": d["fiyat"], "mum_acilis": d["mum_acilis"],
        "mum_boy": f"{d['mum_boy']:.1f}", "seviye": d["seviye"], "sma": f"{d['sma']:.6g}",
        "sma_mesafe": f"{d['mesafe']:.2f}", "hacim_x": f"{d['hacim_x']:.1f}",
        "rsi": f"{d['rsi']:.0f}", "alici_payi": f"{d['alici']:.0f}",
        "stop": d["stop"], "teyit": "",
        "en_yuksek_24s": "", "en_dusuk_24s": "", "sonuc_24s": "", "stop_vurdu": "", "durum": ""})
    csv_yaz()
    acilis = datetime.fromtimestamp(d["mum_acilis"] / 1000, timezone.utc).strftime("%H:%M")
    telegram(f"⚡ AÇIK MUM KIRILIM {s}\n"
             f"Fiyat: {d['fiyat']}\n"
             f"Mum: {acilis} UTC (henüz kapanmadı) | boy (open→high): %{d['mum_boy']:.1f}\n"
             f"Kırılım eşiği (20 mum tepe +%{BO_TAMPON}): {d['seviye']:.6g}\n"
             f"Hacim: {d['hacim_x']:.1f}x ortalama | RSI: {d['rsi']:.0f}\n"
             f"SMA100 ({SMA_ZAMAN}): {d['sma']:.6g} | mum dibi SMA'ya: %{d['mesafe']:+.1f}\n"
             f"Mumdaki alıcı payı: %{d['alici']:.0f}\n"
             f"24s hacim: {float(t['quoteVolume'])/1e6:.1f}M\n"
             f"Mum kapanınca kırılım eşiğinin üstünde kalıp kalmadığını ayrıca yazacağım.")


# ---------- mum kapanisi teyidi (acik mumda gelen sinyal geri donebilir) ----------
def teyit_kontrol():
    degisti = False
    for r in kayitlar:
        if r["teyit"] != "" or time.time() < r["mum_acilis"] / 1000 + 900 + 20:
            continue
        try:
            ks = get("/fapi/v1/klines", symbol=r["sembol"], interval="15m",
                     startTime=r["mum_acilis"], limit=1)
            if not ks:
                continue
            kapanis = float(ks[0][4])
            r["teyit"] = "EVET" if kapanis > r["seviye"] else "HAYIR"
            degisti = True
            if r["teyit"] == "EVET":
                telegram(f"✅ {r['sembol']}: mum kapanışı {kapanis}, kırılım eşiğinin ({r['seviye']:.6g}) ÜSTÜNDE.")
            else:
                telegram(f"❌ {r['sembol']}: mum kapanışı {kapanis}, eşiğin ({r['seviye']:.6g}) ALTINA döndü. "
                         f"Kırılım tutmadı.")
        except Exception as e:
            print("teyit hata", r["sembol"], e)
        time.sleep(0.1)
    if degisti:
        csv_yaz()


# ---------- 24 saat sonuc takibi ----------
def sonuc_kontrol():
    degisti = False
    for r in kayitlar:
        if r["durum"] != "" or time.time() - r["zaman"] < 86400:
            continue
        try:
            ks = get("/fapi/v1/klines", symbol=r["sembol"], interval="15m",
                     startTime=int(r["zaman"] * 1000), limit=96)
            if not ks:
                continue
            f0 = r["fiyat"]
            yuksek = (max(float(x[2]) for x in ks) - f0) / f0 * 100
            dusuk = (min(float(x[3]) for x in ks) - f0) / f0 * 100
            sonuc = (float(ks[-1][4]) - f0) / f0 * 100
            stop_vurdu = min(float(x[3]) for x in ks) < r["stop"]
            r["en_yuksek_24s"] = f"{yuksek:.2f}"
            r["en_dusuk_24s"] = f"{dusuk:.2f}"
            r["sonuc_24s"] = f"{sonuc:.2f}"
            r["stop_vurdu"] = "EVET" if stop_vurdu else "HAYIR"
            r["durum"] = "BASARILI" if sonuc > 0 else "BASARISIZ"
            degisti = True
            telegram(f"📊 24s sonuç {r['sembol']}\n24s sonu: %{sonuc:.2f}\n"
                     f"En yüksek: %{yuksek:.2f} | En düşük: %{dusuk:.2f}\n"
                     f"Mum dibi stopu vuruldu mu: {r['stop_vurdu']} | {r['durum']}")
        except Exception as e:
            print("sonuc hata", r["sembol"], e)
        time.sleep(0.1)
    if degisti:
        csv_yaz()


# ---------- gunluk detayli analiz raporu ----------
def simdi_yerel():
    try:
        return datetime.now(ZoneInfo(RAPOR_TZ))
    except Exception:
        return datetime.now(timezone.utc)


def telegram_dosya(yol):
    try:
        with open(yol, "rb") as f:
            oturum.post(f"https://api.telegram.org/bot{TOKEN}/sendDocument",
                        data={"chat_id": CHAT}, files={"document": f}, timeout=30)
    except Exception as e:
        print("dosya hata:", e)


def sinyal_analiz(r):
    """Sinyalden simdiye kadar: nereye gitti, nereden dondu."""
    ks = get("/fapi/v1/klines", symbol=r["sembol"], interval="15m",
             startTime=r["mum_acilis"], limit=96)
    if not ks:
        return None
    f0 = r["fiyat"]
    sinyal_ms = r["zaman"] * 1000
    # Sinyal mumunun ici bilinmiyor (zirve sinyalden once olmus olabilir): ilk mum sadece KAPANISIYLA sayilir.
    noktalar = [(max(0, (int(ks[0][0]) - sinyal_ms) / 60000), float(ks[0][4]), float(ks[0][4]))]
    for x in ks[1:]:
        noktalar.append(((int(x[0]) - sinyal_ms) / 60000, float(x[2]), float(x[3])))   # (dk, high, low)
    zirve = max(noktalar, key=lambda n: n[1])
    dip = min(noktalar, key=lambda n: n[2])
    simdi_f = float(ks[-1][4])
    yuzde = lambda x: (x / f0 - 1) * 100

    # zirveden sonra en fazla ne kadar geri verdi
    zirve_i = noktalar.index(zirve)
    sonrasi = [n[2] for n in noktalar[zirve_i:]]
    geri_max = (min(sonrasi) / zirve[1] - 1) * 100 if sonrasi else 0.0

    # mum dibi stopu ve hedefler (ayni mumda ikisi birden olursa stop sayilir)
    stop_dk = next((n[0] for n in noktalar[1:] if n[2] <= r["stop"]), None)
    sonuc = {
        "zirve_fiyat": zirve[1], "zirve_%": yuzde(zirve[1]), "zirve_dk": int(zirve[0]),
        "dip_fiyat": dip[2], "dip_%": yuzde(dip[2]), "dip_dk": int(dip[0]),
        "simdi_fiyat": simdi_f, "simdi_%": yuzde(simdi_f),
        "zirveden_geri_%": (simdi_f / zirve[1] - 1) * 100, "zirve_sonrasi_max_dusus_%": geri_max,
        "stop_vurdu": "EVET" if stop_dk is not None else "HAYIR",
        "stop_dk": int(stop_dk) if stop_dk is not None else "",
    }
    for hd in HEDEFLER:
        hedef = f0 * (1 + hd / 100)
        ilk = None
        for n in noktalar:
            if n[0] > 0 and n[2] <= r["stop"]:
                ilk = ("STOP", n[0]); break
            if n[1] >= hedef:
                ilk = ("HEDEF", n[0]); break
        sonuc[f"+{hd:g}%"] = ilk[0] if ilk else "YOK"
        sonuc[f"+{hd:g}%_dk"] = int(ilk[1]) if ilk else ""
    return sonuc


def gunluk_rapor():
    simdi = time.time()
    son24 = [r for r in kayitlar if simdi - r["zaman"] < 86400]
    tarih = simdi_yerel().strftime("%Y-%m-%d")
    if not son24:
        telegram(f"📅 Günlük rapor ({tarih} {RAPOR_SAATI}:00): son 24 saatte sinyal yok.")
        return
    satirlar = []
    for r in son24:
        try:
            a = sinyal_analiz(r)
        except Exception as e:
            print("analiz hata", r["sembol"], e)
            continue
        if a is None:
            continue
        satir = {"sembol": r["sembol"], "sinyal_saati_UTC": r["tarih"], "giris": r["fiyat"],
                 "mum_boy_%": r["mum_boy"], "sma_mesafe_%": r["sma_mesafe"], "hacim_x": r["hacim_x"],
                 "rsi": r["rsi"], "alici_payi_%": r["alici_payi"], "kapanis_teyit": r["teyit"] or "bekliyor",
                 "stop(mum dibi)": r["stop"]}
        for k, v in a.items():
            satir[k] = round(v, 2) if isinstance(v, float) and k.endswith("%") else v
        satirlar.append(satir)
        time.sleep(0.1)
    if not satirlar:
        telegram("📅 Günlük rapor: veri alınamadı.")
        return

    yol = f"rapor_{tarih}.csv"
    with open(yol, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(satirlar[0].keys()))
        w.writeheader()
        w.writerows(satirlar)

    n = len(satirlar)
    zirveler = [x["zirve_%"] for x in satirlar]
    dipler = [x["dip_%"] for x in satirlar]
    simdiler = [x["simdi_%"] for x in satirlar]
    teyit_ok = sum(1 for x in satirlar if x["kapanis_teyit"] == "EVET")
    teyit_no = sum(1 for x in satirlar if x["kapanis_teyit"] == "HAYIR")
    stop_n = sum(1 for x in satirlar if x["stop_vurdu"] == "EVET")
    en_iyi = max(satirlar, key=lambda x: x["simdi_%"])
    en_kotu = min(satirlar, key=lambda x: x["simdi_%"])
    hedef_satir = " | ".join(
        f"+{hd:g}%: {sum(1 for x in satirlar if x[f'+{hd:g}%'] == 'HEDEF')} hedef / "
        f"{sum(1 for x in satirlar if x[f'+{hd:g}%'] == 'STOP')} stop" for hd in HEDEFLER)
    mesaj = (f"📅 Günlük rapor ({tarih} {RAPOR_SAATI}:00) — son 24 saat, {n} sinyal\n\n"
             f"Kapanış teyidi: {teyit_ok} tuttu / {teyit_no} döndü\n"
             f"Zirve (ort/medyan): %{statistics.mean(zirveler):.1f} / %{statistics.median(zirveler):.1f}\n"
             f"Dip (ort/medyan): %{statistics.mean(dipler):.1f} / %{statistics.median(dipler):.1f}\n"
             f"Şu an (ort/medyan): %{statistics.mean(simdiler):.1f} / %{statistics.median(simdiler):.1f}\n"
             f"Mum dibi stopu vuran: {stop_n}/{n}\n"
             f"Stopa önce hedefe değen → {hedef_satir}\n"
             f"En iyi: {en_iyi['sembol']} %{en_iyi['simdi_%']:+.1f} | "
             f"En kötü: {en_kotu['sembol']} %{en_kotu['simdi_%']:+.1f}\n"
             f"Detaylı dosya aşağıda.")
    telegram(mesaj)
    telegram_dosya(yol)


def rapor_kontrol():
    yerel = simdi_yerel()
    bugun = yerel.strftime("%Y-%m-%d")
    if yerel.hour < RAPOR_SAATI:
        return
    if os.path.exists(RAPOR_DURUM) and open(RAPOR_DURUM).read().strip() == bugun:
        return
    with open(RAPOR_DURUM, "w") as f:      # once yaz: hata olsa bile ayni gun tekrar tekrar denemesin
        f.write(bugun)
    gunluk_rapor()


# ---------- tarama ----------
def tara():
    tickerlar = [t for t in get("/fapi/v1/ticker/24hr")
                 if t["symbol"].endswith("USDT") and "_" not in t["symbol"]
                 and float(t["quoteVolume"]) >= MIN_HACIM]
    print(f"{len(tickerlar)} coin taranıyor")
    for t in tickerlar:
        s = t["symbol"]
        if time.time() - son.get(s, 0) < COOLDOWN:
            continue
        try:
            d = analiz(s)
            if d and f"{s}|{d['mum_acilis']}" not in gonderildi:
                sinyal_ekle(s, t, d)
        except Exception as e:
            print(s, e)
        time.sleep(0.1)


# ---------- ana dongu ----------
if __name__ == "__main__":
    csv_yukle()
    while True:
        try:
            if time.time() - son_tarama >= TARAMA_ARALIK:
                son_tarama = time.time()
                tara()
            teyit_kontrol()
            sonuc_kontrol()
            rapor_kontrol()
        except Exception as e:
            print("hata:", e)
        time.sleep(5)

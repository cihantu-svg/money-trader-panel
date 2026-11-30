import sys, time, requests

BASE = "https://fapi.binance.com"
BO_LEN = 20
MUM_YUZDE = 10      # 4H botundaki ayarla ayni
MIN_HACIM = 1_000_000

if len(sys.argv) < 2:
    sys.exit("Kullanim: python test_4h.py COINUSDT   (ornek: python test_4h.py WIFUSDT)")
s = sys.argv[1].upper()

t = [x for x in requests.get(BASE + "/fapi/v1/ticker/24hr", timeout=15).json() if x["symbol"] == s]
if not t:
    sys.exit(f"{s} Binance Futures'ta YOK. Bot sadece Binance USDT perp coinlerini tarar.")
hacim = float(t[0]["quoteVolume"])
print(f"{s} 24s hacim: {hacim/1e6:.2f}M -> hacim filtresi ({MIN_HACIM/1e6:g}M): {'GECER' if hacim >= MIN_HACIM else 'GECMEZ (bot bu coini taramaz)'}")

k = requests.get(BASE + "/fapi/v1/klines", params={"symbol": s, "interval": "4h", "limit": BO_LEN + 1}, timeout=15).json()
acik, onceki = k[-1], k[-BO_LEN - 1:-1]
o, h, l, fiyat = float(acik[1]), float(acik[2]), float(acik[3]), float(acik[4])
direnc = max(float(x[2]) for x in onceki)
al = (h - o) / o * 100
kalan = (acik[6] / 1000 - time.time()) / 60
print(f"\nACIK 4H MUM: acilis {o} | en yuksek {h} | su an {fiyat} | kapanisa {kalan:.0f} dk")
print(f"Mum boyu (open->high): %{al:.1f}   sart: >= %{MUM_YUZDE}   -> {'TAMAM' if al >= MUM_YUZDE else 'YETMIYOR'}")
print(f"Onceki 20 kapanmis mumun tepesi: {direnc}   en yuksek {h} > tepe -> {'TAMAM' if h > direnc else 'YETMIYOR'}")
print("\nSONUC:", "bot BU MUMDA sinyal vermeli" if (al >= MUM_YUZDE and h > direnc) else "bot bu mumda sinyal VERMEZ")

print("\nSon 4 kapanmis 4H mum (open->high %, en yuksek > onceki 20 tepe mi):")
t2 = requests.get(BASE + "/fapi/v1/klines", params={"symbol": s, "interval": "4h", "limit": BO_LEN + 5}, timeout=15).json()
for i in range(len(t2) - 5, len(t2) - 1):
    on = t2[i - BO_LEN:i]
    d = max(float(x[2]) for x in on)
    oo, hh = float(t2[i][1]), float(t2[i][2])
    yuz = (hh - oo) / oo * 100
    zaman = time.strftime("%d %b %H:%M", time.gmtime(t2[i][0] / 1000))
    print(f"  {zaman} UTC | boy %{yuz:5.1f} | tepe asildi: {'EVET' if hh > d else 'hayir'} | sinyal: {'EVET' if yuz >= MUM_YUZDE and hh > d else 'hayir'}")

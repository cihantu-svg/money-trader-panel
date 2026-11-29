import os, time
import kirilim_sma_tarama_botu as b

print("=== 1) TELEGRAM ===")
print("TELEGRAM_TOKEN var mi:", bool(b.TOKEN), "| TELEGRAM_CHAT_ID var mi:", bool(b.CHAT))
try:
    r = b.oturum.post(f"https://api.telegram.org/bot{b.TOKEN}/sendMessage",
                      data={"chat_id": b.CHAT, "text": "✅ Test mesajı: bot Telegram'a yazabiliyor."}, timeout=15)
    print("Telegram cevabi:", r.status_code, r.text[:150])
except Exception as e:
    print("Telegram hata:", e)

print("\n=== 2) BINANCE VERISI ===")
tk = [t for t in b.get("/fapi/v1/ticker/24hr")
      if t["symbol"].endswith("USDT") and "_" not in t["symbol"] and float(t["quoteVolume"]) >= b.MIN_HACIM]
print(f"{len(tk)} coin hacim filtresini geciyor")

print("\n=== 3) ELEME HUNISI (acik mum, su an) ===")
boy3, boy_ok, sma_ok, sinyal = [], 0, 0, []
hata = 0
for t in tk:
    s = t["symbol"]
    try:
        k = b.get("/fapi/v1/klines", symbol=s, interval="15m", limit=300)
        if len(k) < 150:
            continue
        a = k[-1]
        mo, mh, ml, fiyat = float(a[1]), float(a[2]), float(a[3]), float(a[4])
        boy = (mh - mo) / mo * 100
        c = [float(x[4]) for x in k]
        sma = sum(c[-b.SMA_LEN:]) / b.SMA_LEN
        mesafe = (ml - sma) / sma * 100
        temas = ml <= sma <= mh
        if boy >= 3:
            boy3.append((s, boy, mesafe, temas))
        if boy >= b.MUM_BOY:
            boy_ok += 1
            if abs(mesafe) <= b.SMA_ESIK and (temas or not b.SMA_TEMAS):
                sma_ok += 1
        d = b.analiz(s)
        if d:
            sinyal.append(s)
    except Exception as e:
        hata += 1
        if hata <= 3:
            print("hata:", s, e)
    time.sleep(0.1)

print(f"Mum boyu >= %{b.MUM_BOY:g}: {boy_ok} coin")
print(f"  ...bunlardan SMA100 sartini gecen: {sma_ok}")
print(f"Tum sartlari gecen (sinyal): {len(sinyal)} {sinyal}")
print(f"Hata veren coin: {hata}")
print(f"\nBilgi: mum boyu >= %3 olan {len(boy3)} coin var. En buyukleri:")
for s, boy, mesafe, temas in sorted(boy3, key=lambda x: -x[1])[:10]:
    print(f"  {s:14} boy %{boy:5.1f} | mum dibi SMA'ya %{mesafe:+6.1f} | temas: {'EVET' if temas else 'hayir'}")

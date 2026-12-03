# ActiveShop CSV -> PlentyONE + Shopify stok senkronizasyonu

## Stok kurali (A ve G sutunlari)

- PlentyONE hedefi **Active Shop (Lager-ID 2)** olarak sabitlenmistir. Baska Plenty depolarina stok yazilmaz.
- Tek kaynak repo kokundeki **`b2b-de.csv`** dosyasidir. A = `sku`, G = `qty`.
- SKU, PlentyONE `variation.number` (Variantennummer) ve Shopify varyant SKU ile tam eslestirilir.
- G'deki adet **nihai stok** olarak yazilir. Mevcut stoga eklenmez, minimum stok veya 250 siniri uygulanmaz. `0` gecerli stoktur ve mutlaka islenir. Ornek: 148023, 250 -> 0.
- Bos, negatif, sayisal olmayan, kesirli stok veya ayni SKU icin celiskili deger bulunursa yazma baslamadan hata verilir. CSV'de bulunmayan urunler degistirilmez.
- Tum CSV satirlari ve API sayfalari okunur. Artik Shopify stok seviyelerinin de devam sayfalari okunur.
- Teslim edilen `b2b-de.csv`: 3409 SKU, 380 sifir stok, SKU 148023 = 0. Eski `b2b-de (9).csv` kullanilmaz (SKU 148023 = 76); arsiv olarak birakilmistir.
- Varsayilan `FEED_SOURCE_MODE=local_only`: dosya eksikse senkron durur, online/eski dosya sessizce kullanilmaz.

## GitHub Actions kurulumu

ZIP'i acip repo kokune dosyalari ayni klasor yapisiyla yukleyin. `.github/workflows/stock-sync.yml`, `stock_sync.py`, `plenty_sync.py`, `tests/`, `requirements.txt` ve `b2b-de.csv` dahil olmalidir. Mevcut Shopify tokeni ve diger repo secret'lari silinmez.

GitHub reposu > **Settings > Secrets and variables > Actions**:

### Variables

| Name | Value |
|---|---|
| `PLENTY_SYNC_ENABLED` | `true` (Plenty senkronunu acar; ayarlanana kadar kapali) |
| `PLENTY_BASE_URL` | Kendi PlentyONE HTTPS sistem adresiniz, or. `https://pXXXXX.plentymarkets-cloud-de.com` |
| `PLENTY_WAREHOUSE_ID` | GitHub degiskeni gerekli degil; workflow ve kodda `2` (Active Shop) sabit. Yerel calistirmada farkli ID hata verir. |
| `PLENTY_STORAGE_LOCATION_ID` | Istege bagli, hedef raf ID'si; bos ise mevcut tek dolu raf veya standard raf kullanilir |
| `PLENTY_DRY_RUN` | `true` tum Plenty calismalarini yazmasiz yapar; gercek yazma icin `false` veya bos |
| `PLENTY_BATCH_SIZE` | Istege bagli, varsayilan 50 (1-100) |
| `SHOPIFY_SYNC_ENABLED` | Varsayilan acik; `false` ile sadece Plenty calistirabilirsiniz |
| `AUTO_REFRESH_CSV` | Varsayilan kapali; manuel CSV'yi esas almak icin `false` veya bos birakin |

### Secrets

| Name | Value |
|---|---|
| `PLENTY_USERNAME` | Yetkili PlentyONE API kullanici adi |
| `PLENTY_PASSWORD` | PlentyONE API kullanici sifresi |
| `SHOPIFY_ACCESS_TOKEN` | Var olan Shopify secret, degistirmenize gerek yok |

PlentyONE kullanicisina varyant okuma, depo/stok/raf okuma ve stok duzeltme izinleri gerekli. Depo ID 2, kullanicinin PlentyONE Active Shop ayarlari ekranindan dogrulandi. API giris bilgileri kullanici tarafindan girilir. Gercek PlentyONE baglantisi bu teslimde denenmedi.

### Ilk calistirma

1. Yanlislikla zamanlanmis gercek yazma yapmamak icin once `PLENTY_DRY_RUN=true` yapin. Sonra Plenty ayarlarini girin, en son `PLENTY_SYNC_ENABLED=true` yapin.
2. **Actions > ActiveShop CSV + Shopify Stock Sync > Run workflow**: `dry_run` isaretli, `sku` alanina `148023` yazin. Deneme hem Plenty hem Shopify icin yazmasizdir. `stock-sync-report` artifact'ini indirip CSV adedinin 0 ve Plenty eski stok degerinin dogru oldugunu kontrol edin.
3. Dogru depo ve miktar gorunuyorsa `PLENTY_DRY_RUN=false` yapin. Tek SKU icin `dry_run` isaretini kaldirip 148023 ile gercek calistirin; `plenty_stock_sync_report.csv` icinde `GUNCELLENDI_DOGRULANDI` ve `verified_qty=0` gorulmelidir (zaten 0 ise `STOK_AYNI`).
4. Tum urunler icin `sku` alanini bos birakin, deneme modu kapali calistirin. Mevcut 15 dakikalik otomatik program korunur. Otomatik Plenty yazmasi icin yukaridaki degiskenler gerekir.

## PlentyONE stok davranisi

`PUT /rest/stockmanagement/warehouses/{warehouseId}/stock/correction` kullanilir. Paketlerde `corrections[].quantity` G sutunundaki nihai fiziksel miktardir. Sifir hedefler oncelikli yazilir. Miktar ayniysa istek gonderilmez. Sonrasinda depo stogu yeniden okunup dogrulanir; fark veya API hatasi raporda ve workflow durumunda gorunur. Birden fazla eslesen Variantennummer veya dolu raf/parti/SKT, raf uyusmazligi gibi durumlar otomatik olarak guvensiz bir sekilde sifirlanmaz; hata raporlanir. Sadece Active Shop (Lager-ID 2) stogu degistirilir. API farkli depo ID veya farkli bir depo adi bildirirse stok yazilmaz.

Plenty `stockPhysical` CSV ile eslenir. Rezerve stok nedeniyle `stockNet` (satilabilir stok) farkli olabilir. Diger depolarin, satis kanali stok ayarlarinin veya ayri bir senkronun degerleri degistirmesi bu uygulamanin kapsaminda degildir.

API referansi: https://github.com/plentymarkets/api-doc/blob/master/plentymarkets/openApiV2/openApiV2WithExamples.json

## Shopify eski ayarlari

Magaza `bzjwyw-jv.myshopify.com`, API `2026-04`, lokasyon `119279812950` (Lager in Wroclaw) korunur. `ZERO_OTHER_LOCATIONS=true` ile diger Shopify lokasyonlari eskisi gibi sifirlanir; PlentyONE icin bu kural uygulanmaz. Stok takibi kapali Shopify varyantlari atlanir ve raporlanir. Shopify ve PlentyONE raporlari ayni artifact icinde ayri dosyalardir.

## Istege bagli otomatik CSV yenileme

`AUTO_REFRESH_CSV=true` acikca ayarlanirsa gunde iki kez veya tam gercek manuel calismada CSV internetten indirilebilir ve dogrulama sonrasinda `b2b-de.csv` olarak kaydedilir. Manuel dosyanin kesinlikle degismemesi icin bu ayari kapali tutun. Deneme veya tek SKU calismasinda yenileme yapilmaz.

## Offline test

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
```

17 test: sabit depo ID 2, yanlis depo ID ve adinin reddedilmesi, gercek CSV semasi, sifir stok, 250 -> 0 Plenty mock yazma ve geri okuma, 500+ SKU/sayfalama, bos ve hatali miktarlar, celiskili SKU, dry-run, yanlis depo/raf riski ve Shopify mutlak miktar gonderimi. Canli API testi yerine sahte istemci kullanilir.

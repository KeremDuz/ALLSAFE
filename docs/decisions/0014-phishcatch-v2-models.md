# 0014: PhishCatch v2 öznitelikleri, temiz veri ve model seçimi

Tarih: 26 Kasım 2026

Durum: Önerildi. Aday modeller yayına alınmadı.

## Sorun

Aktif URL modeli (StandardScaler + 300 ağaçlı RandomForest, 656 MB) ve HTML modeli (HistGradientBoosting, 78 öznitelik) aynı iki kamu veri kümesiyle eğitilmişti: `balanced_urls.csv` ve Mendeley (Aralık 2020 – Kasım 2021). İncelemede şu sorunlar bulundu:

- `balanced_urls.csv` içindeki temiz satırların neredeyse tamamı `https://www.` ile başlıyor. `NoHttps` ve uzunluk gibi öznitelikler adresin kendisini değil, veri kümesinin yazım biçimini öğreniyordu.
- "Zararlı" etiketi phishing dışında site bozma (Joomla `option=com_` ve benzeri) ile kötü amaçlı yazılım adreslerini de içeriyordu.
- Eğitim ve test rastgele bölünmüştü. Aynı alan adı her iki tarafta da bulunabildiği için ölçülen başarı ezberi de içeriyordu.
- HTML modelinin 78 özniteliğinin 48'i URL'den türetiliyordu. Bu yüzden iki model aynı kanıtı iki kez sayıyordu.
- Türk bankaları, e-Devlet, kargo ve e-ticaret markaları marka listelerinde yoktu. Sayfa içi marka eşleşmesi düz alt dize ile yapılıyordu: `attention` → `att`, `Post Office` → `office`.

## Karar

**Veri.** `scripts/prepare_public_datasets.py` iki kaynağı tek temiz kümede birleştirir:

- Geçersiz URL'ler, zararlı etiketli site bozma ve kötü amaçlı yazılım adresleri, şema ve `www.` farkı atıldıktan sonra aynı kalan tekrarlar ve çelişkili etiketler çıkarılır.
- Sonuç 712.508 satırdan 627.284 satır olur: 365.468 temiz, 261.816 phishing.
- Bölme, kayıtlı alan adının SHA-256 özetiyle %70/%15/%15 yapılır. Bir alan adı yalnız bir tarafta bulunur.
- Test kümesi bir kez, en sonda okunur.
- Veri dosyaları Git dışında, `.local/phishcatch-data/` altında tutulur.

**URL öznitelikleri `url_lexical_v2` (44 adet).**

- Şema ve baştaki `www.` yok sayılır. `NoHttps` kaldırılır.
- Kayıtlı alan adı, alt alan adı ve yol ayrı ölçülür.
- Marka, `brand_catalog` kataloğundan kelime parçası olarak aranır; katalog Türk markalarını da içerir.
- Resmî marka alan adı, barındırma platformu (`web.app`, `pages.dev`, `sites.google.com` ve benzeri), şüpheli üst düzey alan adı ve gömülü URL ayrıca işaretlenir.

**HTML öznitelikleri `html_content_v2` (50 adet).** Yalnız sayfa içeriğinden üretilir, URL'den türetilmiş sütun içermez. Bu 50 sütun v1 HTML sütunlarının alt kümesidir ve aynı değerleri verir. Böylece eski gözlemlerin HTML öznitelikleri yeniden kullanılabilir.

**Model seçimi.**

- Aynı bölmede HistGradientBoosting, RandomForest ve artımlı SGD (`partial_fit`) karşılaştırıldı.
- Seçim ölçütü doğrulama kümesindeki PR-AUC'dur. Eşitlikte küçük model seçilir.
- Seçilen model doğrulama kümesinde izotonik regresyonla kalibre edilir. `CalibratedFeatureModel` içinde öznitelik şemasıyla birlikte saklanır.
- Karakter n-gram modeli yalnız karşılaştırma içindir. ALLSAFE gizlilik gereği URL değil yalnız sayısal öznitelik dışa aktardığı için doğrulanmış etiketlerle yeniden eğitilemez.

**Marka katmanı.**

- `BrandImpersonationScanner`, alan adında üç durumu arar:
  - katalogdaki bir markanın ilgisiz bir alan adında geçmesi,
  - markanın bir veya iki harf değiştirilerek yazılması,
  - punycode ile benzer görünen karakter kullanılması.
- Bulgu tek başına zararlı karar vermez, inceleme ister. URL modelini ise bağımsız kanıt olarak destekleyebilir (karar politikası v3).
- Sayfa başlığı ve logo eşleşmesi kelime sınırı ile yapılır. Türkçe harfler eşleşmeden önce ASCII karşılıklarına dönüştürülür.
- "Garanti", "Ziraat" ve "Yurtiçi" sıradan kelime olarak da kullanıldığı için sayfada yalnız tam marka adıyla sayılır ("Garanti BBVA" gibi).

**Sözleşme.**

- PhishCatch, ALLSAFE'e dağıtılmış URL modelinin şemasına göre `feature_version` gönderir: v2 modelde `phishcatch-v2`, aksi halde `phishcatch-v1`.
- ALLSAFE her sürümü kendi izin listesiyle süzer.
- Eğitim dışa aktarımı tek bir sürüm döndürür (`?feature_version=`). v1 ve v2 örnekleri aynı eğitim kümesine karışmaz.
- `retrain_models.py` ve `export_training_datasets.py` dosyalarına `--feature-schema v1|v2` seçeneği eklenir. Yeniden eğitilen adaylar şema etiketini taşır.

## Ölçüm

Alan adına göre ayrılmış test kümesi 80.832 satırdır. Seçilen URL adayı HistGradientBoosting'dir (4,1 MB):

| Ölçüt | Değer |
| --- | --- |
| PR-AUC | 0,917 |
| ROC-AUC | 0,913 |
| Precision (eşik 0,5) | 0,879 |
| Recall | 0,760 |
| Yanlış alarm oranı | %9,7 |
| Yanlış alarm ≤%1 iken recall | 0,51 |

Doğrulama kümesinde RandomForest 0,871 PR-AUC ile 928 MB, artımlı SGD 0,802 PR-AUC aldı.

HTML adayı için Mendeley sayfalarından 60.267 benzersiz sayfa kullanıldı. Aynı sayfanın farklı URL'lerdeki 15.219 kopyası çıkarıldı, 2.122 sayfa dosyası bulunamadı. Doğrulama kümesinde HistGradientBoosting 0,870, RandomForest 0,856 (88 MB), artımlı SGD 0,550 PR-AUC aldı. Seçilen HistGradientBoosting (1,7 MB) testte (8.832 sayfa):

| Ölçüt | Değer |
| --- | --- |
| PR-AUC | 0,929 |
| ROC-AUC | 0,975 |
| Precision (eşik 0,5) | 0,961 |
| Recall | 0,690 |
| Yanlış alarm oranı | %0,84 |

Yapay deneme sayfalarında haber makalesi 0,09, ürün listesi 0,32 aldı. Dış adrese gönderen banka kiti 0,99, kart isteyen kargo kiti 0,82 aldı. Sade ve meşru bir giriş sayfası ise 0,97 aldı. Mendeley'de phishing sayfaları çoğunlukla giriş formu, temiz sayfalar ise çoğunlukla ana sayfa olduğu için model giriş formunu phishing ile ilişkilendiriyor. Bu nedenle karar politikası v4, DOM kural kanıtı olmayan HTML model skorunu da tek başına zararlı karar için yeterli saymaz.

Aktif v1 modeli aynı test satırlarında 0,999 PR-AUC verir. Bu satırların tamamı v1'in eğitim verisinde bulunduğu için bu sayı bir ölçüm değil, ezberdir; iki model bu kümede karşılaştırılamaz.

Elle hazırlanan 36 adreslik deneme, HTML katmanı olmadan çalıştırıldı. Bu küçük deneme genelleme kanıtı değildir:

- Yeni aday ve marka katmanı 16 phishing benzeri adresin 13'ünü zararlı, 3'ünü belirsiz buldu. 20 meşru adresin hiçbirini zararlı saymadı; 8'ini temiz, 12'sini belirsiz buldu.
- Aynı politikadaki v1 modeli hiçbir phishing adresini zararlı saymadı ve `garantibbva-tr.com` adresini temiz buldu.

## Sonuç

- Aday URL ve HTML modelleri, `DETECTION.md` dosyasındaki yayına alma tabanını sağlamıyor (precision ≥0,98, recall ≥0,90, yanlış alarm ≤%1). HTML adayı yanlış alarm ve precision ölçütlerine yakın, ancak recall değeri 0,69. Bu taban, yerel ve doğrulanmış veri için yazılmıştır. Kamu verisindeki etiket gürültüsü ve 2020–2021 tarihli içerik, bu düzeyin tek bir modelden beklenmesini gerçekçi kılmıyor.
- Yayına alma ayrı ve onaylı bir işlemdir: `deploy/server/models.lock` güncellenir ve model dosyası özel GitHub sürümüne yüklenir.
- Türkçe meşru adreslerin önemli bir kısmı kalibrasyon platosunda (yaklaşık 0,395) kalıyor ve HTML katmanı olmadan belirsiz sonuç veriyor. Daha fazla güncel temiz veri gerekir: Tranco listesi ve USOM gibi kaynaklar, yöneticinin indirme onayından sonra eklenebilir.
- Gerçek başarı, bağımsız ve yakın tarihli bir kohortla, karar akışının tamamı üzerinden ölçülmelidir.

## Canlı deneme ve sonraki politika değişiklikleri (26–28 Kasım 2026)

Deneme, eğitim verisinde bulunmayan ve o anda yayında olan sitelerle yapıldı. İtibar listeleri kapalıydı; yalnız modeller, marka katmanı, RDAP ve karar politikası ölçüldü. Sayılar küçük ve tek seferlik ölçümlerdir; genel başarı oranı değildir.

| Küme | Zararlı | Belirsiz | Temiz |
| --- | --- | --- | --- |
| OpenPhish, sayfası açılan 47 phishing (politika düzeltmelerinden sonra) | 28 | 17 | 2 |
| CERT Polska, son 48 saatte eklenen 180 alan adı | 60 | 111 | 9 |
| Daha önce görülmemiş 64 temiz site | 0 | 26 | 38 |

CERT Polska'daki belirsiz sonuçların çoğu gizlenmiş kitlerdir: tarayıcıya boş sayfa, sahte mağaza, "insan mısınız" ekranı veya google.com'a yönlendirme gösterilir. Bu nedenle sonraki değişiklikler yapıldı:

- **Politika v5:** Güçlü URL modeli uyarısı (≥0,90), sayfa başlığının barındırıcısı olmayan bir markayı iddia etmesiyle desteklenebilir. Yalnız giriş formu destek sayılmaz.
- **İnsan doğrulama ekranları:** Bu sayfalar kapsam boşluğudur ve temiz sonuç vermez. CERT Polska'da temiz çıkan 9 siteden biri bu kuralla belirsize döndü. Kalan 8 site gerçek içerikli sahte mağaza ve yatırım sayfalarıdır. PhishCatch doğrulama ekranlarını çözmez ve bot korumasını atlatmaz.
- **SGB (eski USOM) uyarı listesi:** Siber Güvenlik Başkanlığı'nın anahtarsız API'sinden son 365 günün oltalama, zararlı yazılım ve komuta kontrol alan adları ile IP'leri yerel özet listesi olarak indirilir (57.036 alan adı, 3.254 IP). Kullanıcı URL'leri API'ye gönderilmez. 440 temiz deneme sitesinin hiçbiri bu listede eşleşmedi.
- **Politika v6 ve Cloudflare URL Scanner (isteğe bağlı):** Karar belirsiz kaldığında sayfa Cloudflare'in tarayıcısında açılır. Cloudflare'in zararlı kararı itibar kanıtıdır; oluşan DOM aynı HTML kurallarıyla incelenir. Cloudflare'in "zararlı değil" demesi temiz kanıtı değildir. Varsayılan görünürlük `Unlisted`'dır ve ücretli plan gerektirir. Herkese açık tarama ve sorgu dizeli URL'ler yalnız açık onayla gönderilir.

Modeller hâlâ yayına alma tabanını sağlamıyor ve `deploy/server/models.lock` değiştirilmedi.

## Politika v7 (4 Aralık 2026)

Bir kullanıcının verdiği 300 güncel phishing adresinde (CERT Polska, SGB, Cloudflare güvenlik DNS'i ve Google Safe Browsing açıkken) politika v6 adreslerin 48'ine zararlı, 251'ine belirsiz, 1'ine temiz dedi. İnceleme üç eksik gösterdi; politika v7 bunları kapatır:

- Barındırma sağlayıcısının sitenin yerine gösterdiği kendi phishing uyarı sayfası (Cloudflare "Suspected Phishing") sağlayıcının kararı sayılır. Askıya alma sayfaları yalnız güçlü bir URL modeli uyarısını destekler.
- Aldatıcı bir alan adı ve sayfa başlığı aynı markayı iddia ediyorsa bu güçlü taklit kanıtıdır (`roblox.ly` üzerinde "oyuncu - Roblox" gibi).
- Cloudflare güvenlik DNS filtresi analizi durdurmaz. Sayfa yine indirilmez, ancak yalnız adrese bakan katmanlar çalışır ve filtre onları destekler.

Aynı 300 adreste v7 iki ayrı çalıştırmada 273 zararlı, 26 belirsiz ve 1 temiz sonuç verdi. Daha önceki 300 temiz/Tranco sitesinde 2 site zararlı çıktı; ikisi de şüphelidir (biri Google Safe Browsing listesinde, diğeri Cloudflare'in filtrelediği sayısal bir .xyz alan adı). Bu sayılar tek seferlik ölçümlerdir, genel başarı oranı değildir.

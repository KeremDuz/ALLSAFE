# E-posta güvenlik geçidi laboratuvarı

**Durum: Laboratuvar uygulaması yazıldı ve 6 Aralık 2026'da Docker ortamında uçtan uca denendi (sonuçlar aşağıda).** Kod ayrıca birim ve tümleşik testlerle doğrulandı. Bu geçit gerçek bir alan adı, MX kaydı veya posta kutusuna bağlı değildir; kurumsal koruma ya da üretim hazırlığı iddiası taşımaz. Tasarım ve güven sınırları: [e-posta güvenlik geçidi planı](email-gateway-plan.md), karar kaydı: [ADR 0015](decisions/0015-email-gateway.md).

## Akış

```mermaid
flowchart LR
    Sender["Test göndereni<br/>127.0.0.1:2525"] --> Postfix["Postfix<br/>kalıcı kuyruk"]
    Postfix -->|"content_filter + XFORWARD"| Worker["ALLSAFE email-worker<br/>:10025"]
    Worker -->|"fsync + kayıt sonra 250"| Store[("Mesaj deposu<br/>+ SQLite")]
    Worker --> Rspamd & ClamAV & PhishCatch
    Worker -->|"temiz veya onaylı"| Reinject["Postfix :10026<br/>(filtre yok)"]
    Reinject --> Mailpit["Mailpit<br/>127.0.0.1:8025"]
    Panel["ALLSAFE paneli<br/>E-posta güvenliği"] -->|"alıcı bazında onay"| Store
```

1. Postfix postayı alır, kendi kalıcı kuyruğuna yazar ve tarama servisine (`email-worker`) iletir. Orijinal istemcinin adresi XFORWARD ile aktarılır; Rspamd SPF kontrolünü bu adresle yapar.
2. Tarama servisi mesajı içerik özetiyle (SHA-256) diske atomik yazar ve veritabanına kaydeder. **Bu iki işlem bitmeden 250 yanıtı vermez.** Disk veya veritabanı hatasında 451 döner; posta Postfix kuyruğunda kalır ve yeniden denenir.
3. Arka plan döngüsü postayı tek seferde bir iş olarak tarar: MIME ayrıştırma, linkler, ek kuralları, Rspamd, ClamAV, PhishCatch.
4. Karar `email-policy-v1`: **zararlı > eksik inceleme > şüpheli > temiz**. Yalnız "temiz" posta otomatik teslim edilir. Diğerleri her alıcı için ayrı karantinaya alınır.
5. Teslim, Postfix'in 10026 portundan yapılır. Bu portta içerik filtresi yoktur (döngü olmaz) ve yalnız tarama servisinin IP'si kabul edilir. Postfix yalnız `lab.allsafe.test` alan adını ve yalnız Mailpit'e aktarır; açık relay yoktur.

## Karar kuralları

| Kaynak | Zararlı | Şüpheli | Eksik inceleme |
| --- | --- | --- | --- |
| ClamAV | İmza bulundu | — | Bağlantı yok, boyut sınırı, hata |
| Rspamd | `reject` | `add header`, `rewrite subject`, `soft reject` | Bağlantı yok, hata |
| PhishCatch | Link zararlı | Link belirsiz (`ALLSAFE_EMAIL_QUARANTINE_UNKNOWN_URLS=true`, varsayılan) | Link denetlenemedi |
| Ekler | — | Çalıştırılabilir/engelli tür, HTML/SVG eki, makro, uzantı–içerik uyuşmazlığı, PDF'te JavaScript/Launch, arşivde engelli dosya veya güvensiz yol | Parolalı ZIP, RAR/7z, desteklenmeyen ikili dosya, okunamayan arşiv |
| İleti | — | — | 10'dan fazla link (yalnız ilk 10'u denetlenir), 200'den fazla MIME bölümü |

Antivirüsün bir şey bulmaması temiz kanıtı değildir. Motorlardan biri çalışmazsa posta temiz sayılmaz. MP4 ve görseller yalnız tür, özet ve antivirüs düzeyinde incelenir; video açığı analizi yapılmaz. Ekler hiçbir zaman açılmaz, çalıştırılmaz veya diske ayrı dosya olarak çıkarılmaz.

## Teslim durumları

`pending` (taranıyor) → `quarantined` → `release_authorized` (yönetici onayı) → `sending` → `delivered`

`pending` → `delivery_queued` (temiz) → `sending` → `delivered`

- **Geçici red** (SMTP 4xx, bağlantı kurulamadı): Posta kuyruğa döner, en fazla 5 deneme yapılır.
- **Kalıcı red** (5xx): `delivery_failed`.
- **Belirsiz teslim:** Gönderim sırasında bağlantı koparsa veya servis yeniden başlarsa durum `delivery_uncertain` olur. Son SMTP yanıtı kaybolmuş olabileceği için **posta kendiliğinden yeniden gönderilmez**; çift teslim riski bilerek bırakılmaz.

## Panel

Panelde **E-posta güvenliği** sayfası `email:read` yetkisiyle (yönetici, analist) görünür. Sayfada şunlar listelenir:

- karantinadaki, teslimi başarısız veya belirsiz postalar,
- bulgular ve SPF/DKIM/DMARC sonuçları,
- linklerin PhishCatch kararları ve eklerin türleri.

Posta gövdesi ve ekler panelde açılmaz.

**Teslim et** işlemi yalnız `email:release` yetkisi olan yöneticiye açıktır. Onay yalnız o alıcıyı serbest bırakır, diğer alıcılar karantinada kalır. Onay için şunlar gerekir:

- insan oturumu (bootstrap token ile onay verilemez) ve CSRF koruması,
- en az 10 karakterlik gerekçe,
- incelenen içerikle aynı SHA-256 özeti.

Onay işlem geçmişine (`email.release_authorized`) yazılır. Aynı alıcıyı ikinci kez onaylama girişimi 409 hatası döner.

## Çalıştırma

Gerekenler: Docker Desktop veya Docker Engine + Compose, yaklaşık 3 GB boş RAM. ClamAV tek başına ~1,5 GB kullanır. İlk açılışta ClamAV imza veritabanını (yüzlerce MB) indirir; bu birkaç dakika sürebilir. Bu sürede tarama "antivirüs taraması yapılamadı" bulgusu üretir ve postalar karantinada kalır.

```powershell
docker compose -f compose.yaml -f compose.email-lab.yaml up --build
```

PhishCatch link kontrolü için `.env` içinde `ALLSAFE_PHISHCATCH_URL` ve `ALLSAFE_PHISHCATCH_INTEGRATION_KEY` gerekir. Bunlar yoksa link içeren postalar "PhishCatch bağlantısı yapılandırılmadı" bulgusuyla karantinaya alınır.

Test postalarını gönderin:

```powershell
python scripts/email_lab_send.py
```

Tek tek göndermek için durum adlarını yazın:

```powershell
python scripts/email_lab_send.py clean eicar gtube link zip exe
```

- Panel: http://127.0.0.1:5173 → E-posta güvenliği
- Mailpit test gelen kutusu: http://127.0.0.1:8025

| Durum | Beklenen sonuç |
| --- | --- |
| `clean` | Temiz; Mailpit'te görünür |
| `eicar` | ClamAV "Zararlı"; karantinada, Mailpit'te yok |
| `gtube` | Rspamd `reject` → "Zararlı"; karantinada |
| `link` | PhishCatch kararına bağlı; belirsizse karantinada |
| `zip` | Parolalı arşiv → "İnceleme eksik"; karantinada |
| `exe` | Engelli ek türü → "Şüpheli"; karantinada |

EICAR ve GTUBE, antivirüs ve spam motorlarının zararsız standart test metinleridir; gerçek zararlı yazılım kullanılmaz. Durdurmak için `docker compose -f compose.yaml -f compose.email-lab.yaml down`, verileri silmek için aynı komuta `-v` ekleyin.

## Kabul sonuçları (6 Aralık 2026)

Docker Desktop üzerinde `compose.yaml` + `compose.email-lab.yaml` ile çalıştırıldı. PhishCatch için tarama servisiyle aynı ağ alanında yerel bir PhishCatch konteyneri kullanıldı (v2 aday modelleri; uyarı listeleri ve Cloudflare DNS kapalı).

| Deneme | Sonuç |
| --- | --- |
| `clean` | Temiz; Mailpit'e bir kez teslim edildi |
| `eicar` | ClamAV `Eicar-Test-Signature` → Zararlı; karantinada, Mailpit'te yok |
| `gtube` | Rspamd `reject` → Zararlı; karantinada |
| `zip` (parolalı) | İnceleme eksik; karantinada |
| `exe` | Engelli ek türü → Şüpheli; karantinada |
| Link: `example.com` | PhishCatch "belirsiz" → Şüpheli; karantinada (varsayılan katı politika) |
| Link: `roblox.com.ss` taklidi | Rspamd `reject` (puan 16) → Zararlı; karantinada |
| EICAR için yönetici onayı | CSRF'siz istek 403, farklı içerik özeti 409, doğru istek kabul, ikinci onay 409; posta Mailpit'e bir kez ulaştı |
| İki alıcı, yalnız biri onaylandı | Alice teslim edildi, Bob karantinada kaldı; Mailpit'te tek kopya |
| Tarama servisi kapalı | Posta Postfix kuyruğunda bekledi; servis açılınca tarandı ve bir kez teslim edildi |
| ClamAV kapalı / Rspamd kapalı | "Antivirüs/spam denetimi yapılamadı" → İnceleme eksik; karantinada |
| Sahte `Authentication-Results` ve `X-ALLSAFE-Verdict` başlıkları | Karara etkisi yok; ekteki .exe yüzünden karantinada |
| Lab dışı alıcı (açık relay denemesi) | `554 5.7.1 Relay access denied` |
| Ana bilgisayardan 10025, 10026, 11333, 3310, 1025 portları | Kapalı; yalnız 2525 (SMTP) ve 8025 (Mailpit) açık |

Kabul sırasında iki hata bulundu ve düzeltildi:

- **Postfix `inline:` haritası:** `=` işaretinin etrafındaki boşluklar yüzünden hiçbir posta yönlendirilemiyordu (geçici 451).
- **Kapalı servis yüzünden kaybolan posta:** Tarama servisi kapalıyken servis adı DNS'te çözülmüyordu. Postfix bunu kalıcı hata sayıp postayı geri döndürüyordu, yani posta kayboluyordu. Postfix artık tarama servisine ve Mailpit'e sabit laboratuvar adresleriyle bağlanıyor. Ayrıca `soft_bounce = yes` güvenlik ağı eklendi.

Uçtan uca denenmeyenler:

- **Teslim sırasında servisin yeniden başlaması (`delivery_uncertain`):** Yalnız otomatik testte doğrulandı.
- **Disk dolması:** Otomatik testte 451 yanıtı doğrulandı.

## Kabul listesi

Plan belgesindeki test akışı, Docker ortamında şu sırayla doğrulanmalıdır:

1. **Temiz posta:** `clean` bir kez Mailpit'e ulaşır. Panelde kabul, tarama ve teslim ayrı görünür.
2. **Karantina ve onay:** `eicar` Mailpit'e ulaşmaz. Yönetici aynı içerik ve özgün alıcı için onay verince teslim edilir.
3. **İki alıcı:** İki alıcılı bir postada yalnız birini serbest bırakın; diğeri karantinada kalmalı. Tekrar onay, yanlış özet ve yetkisiz hesap denemeleri ikinci bir teslim üretmemeli. Bu kurallar otomatik testlerde doğrulandı; kabulde Mailpit üzerinden de gözlenmeli.
4. **Kesintiler:**
   - `clamav`, `rspamd` ve PhishCatch ayrı ayrı durdurulduğunda posta temiz görünmemeli.
   - `email-worker` durdurulduğunda posta Postfix kuyruğunda beklemeli (`docker compose exec postfix postqueue -p`). Servis yeniden başlayınca kaybolmadan işlenmeli.
   - Depolama hatası 451 vermeli; bu otomatik testte doğrulandı.
5. **Atlatma denemeleri:**
   - `10026` portu dışarıdan erişilebilir olmamalı.
   - Lab alan adı dışındaki alıcı reddedilmeli (açık relay olmamalı).
   - Gelen postadaki sahte `Authentication-Results` başlığı karar üretmemeli.
6. **Belirsiz teslim:** Gönderim sırasında servis yeniden başlatılırsa alıcı `delivery_uncertain` olmalı ve otomatik yeniden gönderilmemeli.

## Bilinen sınırlar

- **Teslim hızı:** Tarama arka planda tek iş olarak çalışır ve 2 saniyede bir yoklanır; yoğun trafik için ölçülmedi.
- **Rspamd ayarları:** Laboratuvarda Redis yoktur. Bayes öğrenmesi ve gri liste kapalıdır; puanlama varsayılan kurallarla yapılır.
- **Yönetici onayından sonra:** Gönderim aynı Postfix üzerinden yapılır. Postfix teslim edemezse geri dönüş (bounce) Postfix'in kendi akışıyla oluşur ve panelde görünmez.
- **Saklama süresi:** Ham postalar ve ekler mesaj deposunda süresiz kalır; otomatik silme henüz yok.
- **Sunucuya kurulum:** Proje sunucusundaki otomatik dağıtıma eklenmedi; bu geçit yalnız yerel laboratuvar içindir.
- **PhishCatch adresi:** Docker içinde `.env` dosyasındaki `127.0.0.1` adresi konteynerin kendisini gösterir. Ayarlar PhishCatch'e HTTP ile yalnız loopback üzerinden izin verdiği için link denetimi Docker laboratuvarında, PhishCatch tarama servisiyle aynı ağ alanında çalışıyorsa veya HTTPS adresiyle yapılandırılmışsa çalışır. Aksi hâlde link içeren postalar "bağlantı denetlenemedi" bulgusuyla karantinaya gider.
- **Kapsayıcı yeniden oluşturma:** API kapsayıcısı yeniden oluşturulursa, onun ağ alanını paylaşan panel kapsayıcısı da yeniden başlatılmalıdır (`docker compose ... up -d --force-recreate --no-deps web`).

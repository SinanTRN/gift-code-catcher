# Gift Code Catcher

Whiteout Survival için yeni gift kodlarını otomatik olarak takip eden, oyuncular adına kullanan, tüm sonuç ve hata detaylarını **Supabase** üzerinde güvenle saklayan ve **GitHub Pages** üzerinden e-posta/şifre korumalı panelle yönetilen Python botu.

## Mimari

- **GitHub Repository (`Public`)**: Sınırsız ücretsiz GitHub Actions çalışması için açık kod — **hiçbir oyuncu ID'si, eyaleti veya kullanım geçmişi repoda tutulmaz.**
- **Supabase (`wos-gift-codes`)**: Oyuncular (`players`), kodlar (`codes`), detaylı kullanım geçmişi (`redemptions`) ve çalışma günlüğü (`runs`) Row-Level Security (RLS) korumalı Postgres tablolarında tutulur.
- **Supabase Edge Function (`trigger-workflow`)**: Panelden tek tıkla manuel kod deneme, tekrar deneme veya yeni oyuncu aktif kod taraması için GitHub Actions'ı sunucu tarafında güvenli şekilde tetikler (tarayıcıda GitHub token tutulmaz).
- **GitHub Pages (`docs/`)**: Sadece giriş yapmış admin kullanıcının erişebildiği web yönetim arayüzü.

## Kurulum & Secrets

### 1. GitHub Repository Secrets
Repo → **Settings → Secrets and variables → Actions** altına ekleyin:
- `SUPABASE_URL`: `https://tyhdtcndhuhrfmnrkmiz.supabase.co`
- `SUPABASE_SERVICE_ROLE_KEY`: Supabase Dashboard → **Settings → API Keys** bölümündeki Secret / `service_role` anahtarı
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, (opsiyonel) `TELEGRAM_ADMIN_ID`

### 2. Supabase Admin Hesabı & Sign-up Kapatma
1. Supabase Dashboard → **Authentication → Providers → Email** ayarında **Allow new users to sign up** seçeneğini kapatın.
2. **Authentication → Users → Add user** ile kendi e-posta ve şifrenizi oluşturun.
3. **SQL Editor**'de kendi hesabınıza admin yetkisi verin:
   ```sql
   insert into public.app_admins (user_id)
   select id from auth.users
   on conflict do nothing;
   ```

### 3. Supabase Edge Function Secret (`GITHUB_PAT`)
Panelden tek tıkla manuel kod / tekrar deneme tetikleyebilmek için Supabase Dashboard → **Edge Functions → Secrets** bölümüne `GITHUB_PAT` (yalnızca bu repo için `Actions: Read and write` yetkili Fine-Grained PAT) ekleyin.

### 4. GitHub Pages
Repo → **Settings → Pages** → Source: **Deploy from a branch**, Branch: **`main`**, Klasör: **`/docs`** → **Save**.

## Dosya Açıklamaları

- [main.py](main.py): Ana bot mantığı, API/DOM yakalamalı redeem motoru, akıllı retry ve Supabase REST entegrasyonu
- [docs/](docs/): Supabase Auth korumalı GitHub Pages yönetim paneli
- [supabase/schema.sql](supabase/schema.sql): Postgres tablo ve RLS referans şeması
- [requirements.txt](requirements.txt): Gerekli Python paketleri

# GHL WhatsApp Server & `wa-engine`

منصة متكاملة لربط **GoHighLevel (GHL)** مع **WhatsApp** عبر محرك مخصص (`wa-engine` المبني على `@whiskeysockets/baileys`)، بدون رسوم Meta Templates لكل رسالة، ومع دعم تعدد الأرقام، التوجيه الذكي، الصور والملفات، والـ Voice Notes.

---

## 1. البنية المعمارية (Architecture)

يتكون النظام من 3 خدمات رئيسية على Railway:

1. **`GHL-Whatsapp-Server` (FastAPI + Python)** — الجذر `/`
   - واجهة الموقع والتسعير (`/`)، حسابات العملاء (`/signup`, `/login`, `/verify-email`, `/app`)، صفحة إدارة الـ Sub-account داخل GHL (`/connect`)، دليل الاستخدام (`/guide`)، ولوحة الأدمن (`/admin`).
   - استقبال Webhooks من GHL (`/webhooks/ghl/outbound`, `/webhooks/ghl/app`) ومن `wa-engine` (`/webhooks/evolution/{instance_name}`).
   - رفع الميديا الواردة والصادرة مباشرة إلى **GHL Media Storage** (`/medias/upload-file`).

2. **`wa-engine` (Node.js + `@whiskeysockets/baileys` + `ffmpeg`)** — الجذر `/wa-engine`
   - محرك واتساب خفيف وسريع متوافق مع نفس مسارات Evolution API.
   - يحفظ جلسات الواتساب ومفاتيح Signal و`lid-mapping` في **PostgreSQL** (`wa_engine_instances`, `wa_engine_auth`) حتى لا تفصل الأرقام مع الـ Redeploy.
   - يعالج أرقام `@lid` تلقائياً عبر `sock.signalRepository.lidMapping.getPNForLID(lid)` في الرامات قبل إرسال الـ Webhook.
   - يحول الفويس نوت الصادرة إلى `audio/ogg; codecs=opus` عبر `ffmpeg` لتعمل على Android وiPhone.

3. **PostgreSQL**
   - قاعدة بيانات مشتركة للخدمتين (`DATABASE_URL`).

---

## 2. المميزات المتاحة للعملاء والوكالات

- **ربط فوري بالـ QR:** إضافة رقم واحد أو عدة أرقام واتساب لكل Sub-account حسب الباقة (`max_numbers`).
- **التوجيه الذكي للردود (`ContactRoute`):** عند تعدد الأرقام، الرد من GHL يخرج تلقائياً من نفس رقم الواتساب الذي راسل منه العميل (أو عبر `from_number` في الـ Workflow).
- **تاجات تلقائية (`Auto-Tags`):** إضافة تاجات مخصصة تلقائياً للعملاء الجدد حسب كل رقم واتساب.
- **مزامنة الجروبات (`allow_groups`):** خيار تفعيل/إيقاف تحويل رسائل جروبات الواتساب إلى GHL باسم المرسل.
- **الميديا الثنائية (Images / Videos / Documents / Audio):**
  - **إرسال:** من محادثات GHL أو Workflows عبر المرفقات.
  - **استقبال:** تُحمّل تلقائياً وتُرفع إلى GHL Media Storage برابط دائم.
- **إرسال Voice Notes (PTT):**
  - أي ملف صوتي يُرسل من GHL يتحول تلقائياً إلى Voice Note حقيقية على واتساب.
  - بالإضافة إلى **زرار المايكروفون (`🎤 Voice`)** داخل شريط أدوات محادثات GHL عبر `ghl-voice.js`.
- **باقات الأفراد والوكالات (Agencies):**
  - تجربة مجانية (`trial_days = 7`) مع إيقاف تلقائي عند الانتهاء.
  - باقات فردية (`Starter`, `Growth`, `Agency`) عبر **Paymob** أو **Kashier**.
  - باقات وكالات مرنة من `/admin` (`agency_max_locations`, `agency_numbers_per_location`, `agency_expires_at`) تتيح للوكالة ربط عدة Sub-accounts تحت حساب واحد.
- **التحقق والامان:** OTP عبر SMTP Email أو واتساب الأدمن (`ghl_admin_otp`)، وتشفير مفاتيح الدفع بـ Fernet، وRate Limiting.

---

## 3. تفعيل زرار المايكروفون (Voice Note) داخل GHL

لإظهار أيقونة المايكروفون داخل شريط أدوات المحادثات في GHL (بجانب الإيموجي والمرفقات):

1. ادخل في GHL على: **Agency View → Settings → Company → Custom JS**
2. أضف السطر التالي واضغط **Save changes**:

```html
<script src="https://wh-bridge-production.up.railway.app/static/ghl-voice.js" defer></script>
```

*(تأكد من استبدال الدومين بدومين سيرفرك إذا تغير، وبأن صلاحية `medias.write` مفعلة في تطبيق GHL.)*

---

## 4. إعدادات GHL Marketplace App

- **OAuth Redirect URL:** `https://<DOMAIN>/auth/callback`
- **Conversation Provider Delivery URL:** `https://<DOMAIN>/webhooks/ghl/outbound`
- **Custom Menu Link URL:** `https://<DOMAIN>/connect?locationId={{location.id}}`
- **App Uninstall Webhook URL:** `https://<DOMAIN>/webhooks/ghl/app`
- **Required Scopes:**
  - `conversations.readonly`
  - `conversations.write`
  - `conversations/message.readonly`
  - `conversations/message.write`
  - `contacts.readonly`
  - `contacts.write`
  - `locations.readonly`
  - `medias.write`

---

## 5. متغيرات البيئة (Environment Variables)

### خدمة `wa-engine` (Root: `/wa-engine`)
| Variable | الوصف |
|---|---|
| `PORT` | `8080` |
| `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` |
| `WA_ENGINE_API_KEY` | نفس قيمة `EVOLUTION_API_KEY` |
| `LOG_LEVEL` | `info` |

### خدمة `GHL-Whatsapp-Server` (Root: `/`)
| Variable | الوصف |
|---|---|
| `APP_NAME` | اسم المنصة |
| `APP_BASE_URL` | رابط السيرفر العام بدون `/` في النهاية |
| `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` |
| `EVOLUTION_API_URL` | `http://${{wa-engine.RAILWAY_PRIVATE_DOMAIN}}:8080` |
| `EVOLUTION_API_KEY` | نفس قيمة `WA_ENGINE_API_KEY` |
| `ADMIN_USERNAME` | اسم مستخدم لوحة `/admin` |
| `ADMIN_API_KEY` | كلمة مرور لوحة `/admin` |
| `WEBHOOK_SECRET` | مفتاح حماية الـ Webhook |
| `GHL_CLIENT_ID` | Client ID لتطبيق GHL |
| `GHL_CLIENT_SECRET` | Client Secret لتطبيق GHL |
| `GHL_CONVERSATION_PROVIDER_ID` | ID الخاص بـ Conversation Provider |
| `GHL_CONVERSATION_PROVIDER_TYPE` | `SMS` أو `Custom` |

---

## 6. أهم المسارات (Routes)

- `/` — الصفحة الرئيسية والتسعير
- `/guide` — دليل الاستخدام وإعداد زرار المايكروفون
- `/signup`, `/login`, `/verify-email`, `/app` — بوابة حسابات العملاء والوكالات
- `/auth/install`, `/auth/callback` — ربط GHL عبر OAuth
- `/connect?locationId=...` — بوابة إدارة الأرقام والـ QR داخل GHL
- `/admin` — لوحة تحكم الأدمن (العملاء، باقات الوكالات، Paymob/Kashier/SMTP، سجل الأخطاء)
- `/health` — فحص صحة السيرفر وقاعدة البيانات و`wa-engine`

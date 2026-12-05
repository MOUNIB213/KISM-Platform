# 3AM3 — نظام تسيير القسم الذكي

نظام متكامل لتسيير القسم يتكون من:
1. **`kism.bot` و `requirements.txt`**: بوت تلغرام مبني بأحدث إصدار **Aiogram 3.25+** (دعم الأزرار الملونة `primary` / `success` / `danger`)، وقاعدة بيانات مركزية **Neon PostgreSQL**، وحفظ الملفات في **قناة تخزين خاصة**، مع خادم API محلي مدمج.
2. **`kism_app/`**: تطبيق **3AM3** — تطبيق **Flutter** عصري وديناميكي باللغة العربية (RTL) مع أنيميشن والوضع الليلي/النهاري، جاهز للعمل مباشرة بدون أي بيانات تجريبية، ويُجهّز للاتصال بخدمات KISM المركزية بعد ضبط عناوينها. أعيد تصميمه كلياً في v2.0 بنظام Claymorphism (انظر `kism_app/DESIGN.md`)، بهوية جديدة (`com.threeamthree.app`) وتوقيع Release خاص.

## تشغيل البوت والخادم المحلي
```bash
pip install -r requirements.txt
```
أنشئ ملف `.env` بجانب `kism.bot` (استخدم Neon PostgreSQL، ولا تضع بيانات الاتصال في GitHub):
```env
DATABASE_URL=postgresql://USER:PASSWORD@HOST/DBNAME?sslmode=require
BOT_TOKEN=YOUR_TELEGRAM_BOT_TOKEN
ADMIN_IDS=123456789
WEBHOOK_MODE=false
WEB_PORT=8080
```
أنشئ أيضاً `backend/.env` من `backend/.env.example` وضع فيه نفس `DATABASE_URL` وإعدادات Firebase Admin اللازمة. طبّق المخطط ثم شغّل FastAPI في نافذة طرفية مستقلة:
```bash
cd backend
pip install -r requirements.txt
alembic upgrade head
uvicorn app.main:app --host 0.0.0.0 --port 8000
```
وفي نافذة طرفية ثانية من جذر المستودع شغّل البوت بوضع Polling المحلي:
```bash
pip install -r requirements.txt
python3 kism.bot
```

## تشغيل تطبيق Flutter
```bash
cd kism_app
flutter pub get
flutter run --dart-define=KISM_BOT_API_URL=https://YOUR_BOT_SERVICE_URL --dart-define=KISM_CENTRAL_API_URL=https://YOUR_CENTRAL_API_URL
```
يجب أن تكون عناوين الخدمات صحيحة وتستخدم HTTPS على Android؛ لا تفعّل cleartext traffic في نسخة الإنتاج. على Cloud Run يعمل البوت بوضع Webhook، أما Polling فهو للتطوير المحلي فقط.

## المعمارية المركزية

أضيف مجلد `backend/` كأساس لخادم مركزي يستخدم PostgreSQL ويتحقق من Firebase ID Tokens، مع Alembic migrations وTransactional Outbox لنشر إسقاطات Firestore بشكل موثوق.

**المعمارية المعتمدة:** Neon PostgreSQL هو مصدر الحقيقة الوحيد. Flutter يتصل بخادم FastAPI للملفات الشخصية والمحتوى والمستخدمين والمحادثات والإشعارات، والبوت يتصل بقاعدة Neon نفسها عبر `pg_compat.py`. Firebase Authentication لإثبات الهوية، بينما Firestore إسقاط اختياري ينشره عامل Outbox ولا يكتب إليه التطبيق مباشرة. راجع:

- `SYSTEM_ARCHITECTURE.md`
- `SECURITY_AUDIT.md`
- `DEPLOYMENT_GUIDE.md`
- `backend/README.md`
- `INTEGRATION_STATUS.md`

## حالة التكامل الحالية (2026-12-05)

- البوت: يستخدم جداول PostgreSQL (`bot_users`, `channels`, `files`, `grades`, `announcements`, `auth_sessions`) عبر `pg_compat.py`، مع Webhook محمي لطلبات Telegram.
- Backend: Firebase token verification، صلاحيات server-side، domain records، outbox، ونقطة إنشاء رمز ربط Telegram. أضيف عامل Outbox بنمط دفعات مجدولة.
- Flutter: تسجيل الدخول بالبريد وGoogle، الملف الشخصي، المحتوى، الملفات، المحادثات، الإشعارات، إدارة المستخدمين والشعب والقنوات تمر عبر الـAPI المركزي. خدمات Firestore القديمة متروكة كمسارات اختبار توافق فقط؛ قواعد Firestore تمنع وصول العميل المباشر.
- لا يوجد نشر حي أو Firebase project تم إنشاؤه تلقائياً. لم يتم إجراء اتصال فعلي بقاعدة Neon أو اختبار Firebase/Telegram من هذه البيئة، كما لم يُبن APK محلياً لغياب Flutter SDK.

راجع `SYSTEM_ARCHITECTURE.md` و`SECURITY_AUDIT.md` و`DEPLOYMENT_GUIDE.md`.

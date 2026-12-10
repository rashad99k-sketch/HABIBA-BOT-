# تعليمات تشغيل HABIBA-BOT

## المتطلبات

- Python 3.10 أو أحدث.
- حساب BingX Futures ومفاتيح API عند التشغيل الحي.
- تثبيت الاعتماديات من `requirements.txt`.

## التثبيت

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

عدّل `.env` وأضف مفاتيح BingX فقط عند الحاجة. لا تضع الأسرار داخل ملفات المشروع أو مستودع Git.

## التشغيل الآمن

الوضع الافتراضي هو Paper mode. شغّل الاختبار المحلي قبل أي تشغيل حي:

```bash
python3 preflight.py
python3 ggpbot.py
```

شغّل الاختبارات من جذر المشروع:

```bash
pytest -q
```

## التشغيل الحي

فعّل التشغيل الحي فقط بعد مراجعة `.env` والتحقق من الحساب:

```bash
PAPER_MODE=false ENABLE_LIVE_TRADING=true python3 ggpbot.py
```

تظل الرافعة 20x وسياسات sizing وSL/TP خاضعة لبوابات الكود. راقب لوحة الحالة والسجلات بعد بدء التشغيل.

## ملفات السجل والبيانات

يكتب التشغيل سجلاته وبيانات journal محلياً أثناء العمل. هذه الملفات runtime artifacts وليست جزءاً من إعدادات الاعتماديات. لا تشاركها إذا احتوت على بيانات حساب أو تفاصيل تداول.

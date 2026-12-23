# نتائج الاختبارات — NAISO-LIVE Position Sizing Fix

**تاريخ التحقق:** 2026-11-30

## الحالة المحلية الحالية

```text
python -m compileall -q .                                      PASS
Focused regression: 105 passed, 4 deselected                 PASS (selected scope)
Full selected command including four integration imports: 105 passed, 4 failed
Failure cause: ModuleNotFoundError: ccxt during ggpbot.py import
```

الاختبارات الأربعة المستبعدة تستدعي `ggpbot.py` وتتطلب `ccxt==4.5.92`; عند تضمينها في الأمر الكامل تفشل عند الاستيراد فقط بسبب غياب هذه الاعتمادية. حاولت بيئة التحقق تنزيل الاعتمادية، لكن DNS إلى PyPI غير متاح؛ لذلك لم تُسجل هذه الحالات كنجاح أو كفشل وظيفي. أضيف GitHub Actions workflow لتثبيت `requirements.txt` وتشغيل preflight والاختبار الكامل بمهلة صريحة 120 ثانية. لم يتوفر PR مكتمل لإطلاق CI على GitHub في هذا التسليم.

## ما غطته الاختبارات المركزة الناجحة

- معادلة تخصيص الهامش 20% / 30% عند 20x.
- تطبيق ميزانية مخاطرة 1.5% من رصيد التحديد مرة واحدة، دون ضربها بنسبة التخصيص مرة أخرى.
- خفض الحجم عند الوقف الواسع مع تسجيل `RISK_GATE`.
- مراجعة الأمر بعد تقريب الكمية وفق السعر، حجم العقد، الهامش، الوقف والرافعة.
- رفض الرافعة غير 20x قبل إرسال أمر MARKET.
- اختبارات السجل وإدارة الموارد وبدء البيئة.

## حدود القبول

لم يتم الاتصال بحساب BingX، ولم يتم إرسال أي أمر Demo أو LIVE، ولم يتم التحقق من fill أو Native SL أو تشغيل Windows/24x7. هذه الحزمة **ليست معتمدة LIVE READY** حتى نجاح CI الكامل واختبار BingX Demo/VST.

---

## سجل تاريخي سابق

# نتائج الاختبارات — JGB/GGP Recovery Patch

**تاريخ التشغيل:** 2026-11-09

## النتيجة المحلية

```text
python -m pytest -q
126 passed
```

تم تشغيل المجموعة الكاملة باستخدام `python -m pytest` من مجلد المشروع. تشغيل `pytest` التنفيذي مباشرة في بيئة البناء أظهر اختلاف مسار استيراد؛ لذلك النتيجة المعتمدة هي تشغيل وحدة Python نفسها.

## ملفات Python

تم إجراء فحص compilation لكل ملفات Python في المشروع، دون الاعتماد على اتصال BingX أو مفاتيح API.

## نطاق الاختبارات

تتضمن اختبارات التنفيذ، قراءة وضع الحساب، التحقق من الوقف، السجل، الاستراتيجية، Scanner، Dashboard، Telegram، وحالات الاستعادة الجديدة. تفاصيل Recovery في `RECOVERY_TEST_REPORT_AR.md`.

## حدود القبول

هذه نتيجة اختبار محلي فقط. لم يجر اختبار Demo/VST أو تداول Live، ولا اختبار 24 ساعة. لا تعتبر الحزمة LIVE READY. يجب تشغيلها أولًا على PAPER، ثم Demo مع التحقق من Position Mode، والرافعة، والـfills، وNative SL، وRecovery بعد Restart.

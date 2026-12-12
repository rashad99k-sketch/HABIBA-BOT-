# تقرير ترقية محرك الدخول — EMA9/VWAP + MACD + TSI

## الحالة

تم تنفيذ التعديل على الفرع:

`fix/ema9-vwap-retest-entry-gate`

لم يتم الدمج في `main`، ولم يتم تشغيل نشر Live أو تغيير إعدادات إدارة الصفقات.

## سبب الخلل الأصلي

كان مسار `EARLY_CROSS_CONTINUATION` داخل `early_cross_authority.py` يكتشف تقاطع `EMA10/EMA50`، رغم أن محرك الاستراتيجية المعتمد في المشروع هو `EMA9/session VWAP`. كما كان التقاطع القريب، مع توافق المؤشرات والمنطقة، قادرًا على ترقية الإشارة دون إثبات Retest مغلق فعلي للمنطقة/خط EMA9 أو VWAP.

هذا خلق احتمال دخول متأخر أو دخول عند مجرد عبور/لمس، وسبب عدم اتساق بين هوية الحدث التي ينتجها Scanner وبين دليل التقاطع الذي يصل إلى Watchlist والتفويض النهائي.

## التغييرات

- `early_cross_authority.py`
  - استبدال كشف تقاطع `EMA10/EMA50` بكشف تقاطع `EMA9/session VWAP` على الشموع المغلقة فقط.
  - السماح بنافذة حديثة من شمعتين مغلقتين، مع رفض الإشارة الأقدم.
  - إضافة تحقق Retest فعلي بعد التقاطع: لمس المنطقة وخط EMA9/VWAP، شمعة رفض، جسم اتجاهي، وإغلاق تأكيدي.
  - الإبقاء على فلاتر ADX ≥ 18، MACD 12/26/9، TSI 25/13/13، الحجم، المنطقة الاتجاهية، وعدم الامتداد السعري.
  - إنشاء `cross_event_id` يتضمن الاتجاه، EMA9/VWAP، شمعة التقاطع، وشمعة الـ Retest.

- `early_cross_guard.py`
  - جعل تصريح التقاطع يفشل مغلقًا ما لم توجد هوية Retest صحيحة (`retest_confirmed` و`retest_timestamp`) ضمن العمر المسموح.

- `ggp_institutional_bridge.py`
  - تمرير `cross_event_id` ووقت الـ Retest داخل الأدلة التي تنتقل من التحليل إلى `InstitutionalDecision` ثم إلى Watchlist والتفويض.
  - استخدام هوية الحدث الموحدة عند إنشاء `event_id` لمنع إعادة استخدام إشارة مستهلكة أو خلطها بحدث آخر.
  - إضافة تصنيف مختصر للـ Watchlist: `🟢 STRONG BULLISH`، `🔴 STRONG BEARISH`، `🔵 HEALTHY PULLBACK`، `🟡 WEAK / EXHAUSTED`، أو `⚪ RANGE / NO TRADE`.

- `ggpbot.py`
  - تحديث هوية أحداث Scanner من `EMA10_EMA50` إلى `EMA9_SESSION_VWAP` فقط؛ لم يتغير مسار التنفيذ أو إدارة الصفقة.

- `tests/test_early_cross_authority.py`
  - تحديث fixtures لتطابق EMA9/VWAP.
  - إضافة اختبار قبول BUY بعد Retest مغلق.
  - إضافة اختبار رفض/انتظار عند غياب Retest.
  - إضافة تحقق من `cross_event_id` ومن شروط guard الجديدة.

## منطق BUY وSELL بعد التعديل

لا يتم قبول BUY إلا إذا كان تقاطع EMA9 فوق session VWAP حديثًا على شمعة مغلقة، وكانت EMA9 والبنية متوافقتين، وMACD/TSI وADX والحجم داعمة، والمنطقة الاتجاهية صالحة وقريبة، ثم حدث Retest مغلق مع رفض صاعد وإغلاق فوق خط EMA9/VWAP.

لا يتم قبول SELL إلا بالمنطق المناظر: تقاطع EMA9 تحت session VWAP، توافق هابط، دعم MACD/TSI وADX والحجم، منطقة مقاومة اتجاهية قريبة، ثم Retest مغلق مع رفض هابط وإغلاق تحت خط EMA9/VWAP.

مجرد التقاطع أو اللمس أو وجود MACD وTSI فوق/تحت الصفر لا يكفي. استمرار الترند يمر عبر محرك `TREND_CONTINUATION_RETEST` القائم عندما تكون بنية BOS/CHOCH والريتست والـ trigger مكتملة، من دون فرض تقاطع جديد لكل صفقة استمرار.

## أمثلة الأدلة والسجلات

قبول صحيح بعد Retest:

```text
fresh_closed_ema9_session_vwap_cross
cross_event_id:BUY:EMA9_SESSION_VWAP:<cross_ts>:RETEST:<retest_ts>
retest_confirmed:<retest_ts>
ema9_aligned_with_cross
session_vwap_directional_acceptance
macd_tsi_supporting_at_cross
strong_zone:ORDER_BLOCK:<quality>
```

رفض/انتظار دخول متأخر أو غير مكتمل:

```text
CROSS_RETEST_PENDING
```

وعند تجاوز الامتداد المسموح:

```text
EARLY_CROSS_ALREADY_EXTENDED
```

هذه الأمثلة هي أسباب القرار والأدلة التي ينتجها المسار الفعلي؛ لا يوجد تنفيذ أمر في حالة الانتظار أو الرفض.

## الاختبارات الفعلية

- الاختبارات المركزة للتقاطع والريتست والزخم والتكامل: **40 passed, 0 failed**.
- كامل مجموعة الاختبارات بعد تثبيت الاعتماديات من `requirements.txt`: **597 passed, 0 failed** قبل اختبارات الإصلاح المحدود.
- ظهر تحذير Pandas واحد متعلق بـ `Timestamp.utcnow` في fixture اختبار موجود مسبقًا، وليس فشلًا ولا مرتبطًا بالتعديل.
- تم تشغيل `git diff --check` بنجاح.

## النطاق المحمي

لم تتغير Position Sizing أو Allocation أو Leverage أو SL/TP أو TP1/TP2 أو Trailing/Breakeven أو Partial/Full Close أو BingX Execution/Synchronization أو Threading/API structure أو Dashboard/Telegram/Flask routes أو Health/Metrics architecture.

## المراجعة والنشر

التغيير موجود على branch مراجعة منفصل فقط. لم يتم الدمج في `main` ولم يتم النشر على Live تلقائيًا. يلزم إنشاء/مراجعة Pull Request والموافقة الصريحة قبل أي دمج أو نشر.


## ملحق الإصلاح المحدود — بوابة التفويض النهائي

أضيف على نفس الفرع وPR #144، من دون دمج أو نشر Live، تحقق أخير داخل `execute_entry` بعد صلاحية `Unified Watchlist` مباشرة وقبل أي sizing أو أثر تنفيذي. هذا التحقق لا يُفعّل سياقات الاختبارات القديمة أو الاستدعاءات اليدوية التي لا تحمل سياق Watchlist الموثق.

في مسار `EARLY_CROSS_CONTINUATION` أصبحت هوية `cross_event_id`، حالة `ACCEPT`، وقت التقاطع، وقت الـ Retest، إثبات الإغلاق، وعمر الحدث شروطًا إلزامية في آخر البوابة. يُرفض الـ Retest إذا أصبح أقدم من شمعتين مغلقتين أو لم يعد تسلسله الزمني صحيحًا. أما `TREND_CONTINUATION_RETEST` فلا يُفرض له تقاطع جديد؛ المطلوب هو هوية الحدث وإثبات Retest حديث من الشمعة المغلقة المعتمدة، وبذلك يستمر الترند الصحي من دون اختراع Cross جديد.

وُسّع فحص MACD/TSI اختياريًا ليأخذ زمن التقاطع ويفحص كامل المسار حتى آخر شمعة مغلقة. وجود تراجع كبير في الدعم الاتجاهي عبر عدة شموع يمنع الدخول المتأخر، بينما لا يتغير منطق الاستمرار الذي يملك دعمًا مستمرًا ولا يملك تقاطعًا جديدًا. لم تتغير Position Sizing أو Leverage أو SL/TP أو Trailing أو إدارة الصفقات أو مسار BingX.

أضيفت اختبارات مستقلة لقبول BUY وSELL بعد Retest حديث، ورفض Retest قديم، ورفض غياب دليل التقاطع/الريتست، وقبول استمرار صحي بلا Cross جديد. الاختبارات المركزة الجديدة والزخم والتقاطع نجحت: **60 passed, 0 failed**. وبعد تصفير حالة `daily_loss_cooldown` المحلية التي كانت محفوظة من تشغيل سابق، سجّل الاختبار الكامل النهائي **600 passed, 0 failed** مع تحذير Pandas واحد فقط.

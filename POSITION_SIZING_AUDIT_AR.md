# تدقيق حجم المركز والمخاطرة — HABIBA-BOT

## السياسة المعتمدة
- الرافعة ثابتة عند **20x**، مع read-back من BingX قبل الدخول.
- سقف الهامش موحد عند **40% من إجمالي Futures Wallet Equity** لجميع الاستراتيجيات.
- Default مخاطرة الصفقة **5% من سقف الهامش المخصص**؛ والمستويات الأعلى 6% و7% تتطلب أدلة جودة متدرجة وموثوقة. الحد الأعلى المطلق 7%.
- Free Margin بوابة منفصلة لكفاية الهامش، وليس أساس حساب المخاطرة.
- Structural SL يظل في موضعه الهيكلي. الوقف الأوسع يخفض الكمية.

## المعادلات
1. allocated_margin_cap = total_wallet_equity × 0.40
2. notional_cap = allocated_margin_cap × 20
3. risk_budget = allocated_margin_cap × selected_risk_pct / 100
4. risk_limited_qty = risk_budget / ((abs(entry - structural_sl) + execution_buffer) × contract_size)
5. final_qty = min(risk_limited_qty, notional_cap / (entry × contract_size), free_margin_capacity)
6. تُقرب الكمية لأسفل وفق خطوة/دقة BingX، ثم يعاد حساب الهامش والخسارة باستخدام الكمية النهائية.

## بوابات التنفيذ
- Minimum Quantity وMinimum Notional وQuantity Step وPrecision وContract Size يجب أن تأتي من بيانات BingX/CCXT الموثوقة.
- أي كمية تصبح صفرًا بعد ROUND_DOWN أو تقل عن الحد الأدنى تُرفض دون رفعها.
- يعاد التحقق من نفس selected_risk_pct قبل إرسال الأمر وعند سعر التنفيذ وبعد التعبئة الفعلية.
- فحص ما بعد التعبئة يفرض سقف المخاطرة المختار وسقف الهامش 40% معًا.
- إذا حدث تجاوز، يستخدم مسار Safe Close الحالي مع تحقق حقيقي؛ وعند تعذر إثبات الإغلاق يُفعّل Recovery Hold.

## حدود الضمان
الخسارة عند سعر الوقف تقديرية وليست ضمانًا ضد الفجوات أو الانزلاق أو الرسوم أو التمويل أو فشل التنفيذ. يلزم PAPER ثم Demo/VST؛ لا يتم تفعيل LIVE ضمن هذه التعديلات.

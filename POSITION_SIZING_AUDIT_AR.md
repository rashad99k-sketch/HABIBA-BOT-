# تدقيق حجم المركز والمخاطرة — HABIBA-BOT

## السياسة المعتمدة

- الرافعة ثابتة عند **20x**، ويجب ضبطها وقراءة قيمتها من BingX قبل الدخول؛ أي اختلاف يمنع إرسال الأمر.
- سقف الهامش موحد عند **40% من إجمالي Futures Wallet Equity** لكل الاستراتيجيات.
- الـ40% سقف وليس هدف استخدام إلزامياً. Free Margin يستخدم فقط لفحص القدرة على تغطية الهامش الفعلي.
- مستوى المخاطرة المختار لكل صفقة هو 3/4/5/6% من سقف الهامش المخصص، ويُختار من أدلة البنية والمنطقة والحجم والسيولة وRetest، مع اشتراط MACD/TSI للتصنيف الأعلى 6%.
- المستوى الافتراضي عند نقص الأدلة هو 3%. لا يمكن لاسم SNIPER أو Score منفرد منح مخاطرة أعلى.
- Structural SL يبقى في موضعه الهيكلي. مسافة الوقف تحدد الكمية عبر معادلة المخاطرة؛ الوقف الأوسع يخفض الكمية.

## المعادلات

1. allocated_margin_cap = total_wallet_equity × 0.40
2. notional_cap = allocated_margin_cap × 20
3. risk_budget = allocated_margin_cap × selected_risk_pct / 100
4. risk_limited_qty = risk_budget / ((abs(entry - structural_sl) + execution_buffer) × contract_size)
5. final_qty = min(risk_limited_qty, notional_cap / (entry × contract_size), free_margin_capacity)
6. تُقرب الكمية لأسفل وفق خطوة/دقة BingX، ثم يعاد حساب notional والهامش والخسارة على الكمية النهائية.

## بوابات التنفيذ

- يتحقق محرك الكمية من minimum quantity وminimum notional وstep/precision المستخرجة من BingX.
- إذا كانت الكمية بعد ROUND_DOWN دون الحد الأدنى، أو تجاوز الحد الأدنى ميزانية المخاطرة/الهامش، تُرفض الصفقة دون رفع الكمية.
- فحص ما قبل الإرسال يعيد حساب الخسارة عند سعر BingX الحي، ويستخدم نفس selected risk tier ونفس allocated-margin risk basis؛ لا يكتفي بفحص سقف الهامش.
- read-back للرافعة 20x وNative SL verification يظلان بوابتين مستقلتين.
- تبقى TP1/TP2 وTrailing وMACD/TSI وإدارة الصفقة والاسترداد وبقية الاستراتيجيات دون تغيير.

## حدود الضمان

هذه الخسارة تقديرية عند سعر الوقف، ولا تضمن سقفاً فعلياً عند فجوات الأسعار أو الانزلاق أو الرسوم أو التمويل أو فشل التنفيذ. يلزم PAPER ثم Demo/VST قبل السماح بـLIVE.

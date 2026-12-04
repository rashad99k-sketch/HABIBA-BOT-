# ملاحظة تاريخية — سياسة 10% من الهامش المستهدف (مستبدلة)

هذا التقرير يوثق تعديلًا تاريخيًا كان يحسب `risk_budget = target_margin × risk_pct / 100` ويضع `MAX_TRADE_RISK_PCT=10.0`. هذه السياسة **لم تعد السياسة المعتمدة** في الإصدار الحالي؛ لأنها تتعارض مع `CAPITAL_ALLOCATION_POLICY_AR.md` وتقارير Position Sizing التي تعتمد 1.5% من رصيد التحديد.

السياسة الحالية: `MAX_TRADE_RISK_PCT=1.5` من رصيد التحديد مرة واحدة (AVAILABLE/FREE للصفقات العادية، WALLET TOTAL لمسار Sniper V2). يجب عدم نسخ `MAX_TRADE_RISK_PCT=10.0` من هذا التقرير إلى `.env`.

السبب في إبقاء الملف: سجل تاريخي لمصدر التعارض، وليس تعليمات إعداد تشغيلية. راجع `POSITION_SIZING_AUDIT_AR.md` و`POSITION_SIZING_FIX_REPORT_AR.md` للسياسة السارية.

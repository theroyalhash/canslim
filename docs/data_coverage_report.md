# Покрытие canon.yaml данными FMP + Alpaca

Состояние на дату: **2026-05-17** (после Phase 3.4-3.5).
Источник правды: `config/canon.yaml` (107 параметров — версия `1.0.0`).
Кэш: `data/bars/`, `data/fundamentals/{income_quarter,income_annual,key_metrics_annual,ratios_annual}/`, `data/fundamentals/earnings_calendar.parquet`, `data/universe/`.

Размеры кэша на 2026-05-17:
- `data/universe/universe.parquet` — **5774** rows
- `data/bars/` — **5679** parquet файлов
- `data/fundamentals/income_quarter/` — full coverage за 40 кварталов для 4942 символов

Легенда:
- ✅ Полностью покрыто
- ⚠️ Покрыто с известными оговорками
- ❌ Не покрыто (нужна внешняя добавка либо принято как honest gap)
- 🔧 Параметр движка (decision rule), не требует источника

---

## C — Current Quarterly EPS

| param | значение | покрытие | как считается |
|---|---|---|---|
| c1_min_eps_yoy_growth | 0.25 | ✅ | FMP `/stable/income-statement?period=quarter&limit=40` → `eps_diluted` или `eps`, PIT по `acceptedDate`. См. `quarterly_eps_yoy()`. |
| c2_require_acceleration | true | ✅ | Та же серия quarterly, `quarterly_yoy_acceleration()` сравнивает текущий YoY с предыдущим. |

**Вердикт:** ✅ полное покрытие.

---

## A — Annual Earnings + Quality

| param | значение | покрытие | как считается |
|---|---|---|---|
| a1_min_eps_cagr_3y | 0.25 | ⚠️ | FMP annual income, **`limit=10`**. Для пост-ковидного IS (2021+) покрытие 76-90%. Глубже истории нет в кэше. |
| a1_require_all_positive | true | ✅ | Чистый decision rule поверх eps. **Кандидат на override-эксперимент в Phase 4 (H1).** |
| a2_min_ttm_eps_yoy | 0.25 | ✅ | Те же 8 quarterly строк, `ttm_eps_yoy()`. |
| a3_min_roe | 0.17 | ✅ | FMP `/stable/key-metrics?period=annual&limit=10` → `roe`. PIT по `acceptedDate` (после PR27). |
| a3_roe_fallback_to_ratios | true | ✅ | FMP `/stable/ratios?period=annual&limit=10`. PIT по `acceptedDate` (после PR27). |

**Вердикт:** ✅ механика покрыта; глубина annual-кэша ограничена 10 годами но достаточна для пост-ковидного окна.

---

## N — New High + Pattern

| param | покрытие |
|---|---|
| n1 lookback 52w, max_distance 0.15 | ✅ Alpaca `1Day` bars |
| n2_pivot_buffer_pct | 🔧 |
| patterns.cup_with_handle / flat_base / double_bottom / vcp / three_weeks_tight | ✅ weekly bars derived |

**Вердикт:** ✅ полное покрытие.

---

## S — Supply / Demand

| param | покрытие |
|---|---|
| s1_breakout_volume_multiplier | ✅ Alpaca daily volume + 50d avg |
| s2 float / small_float | ❌ honest gap (FMP `/profile.floatShares` есть, не используется) |
| s3 buybacks / mgmt ownership | ❌ honest gap |

**Вердикт:** ✅ s1 покрыт; s2/s3 — известные SPEC gaps.

---

## L — Leader vs Laggard

| param | покрытие |
|---|---|
| l1_rs_universe_threshold 80, entry 85 | ✅ Alpaca bars → IBD-style RS |
| l2_rs_line_new_high_lookback_days 60 | ✅ |
| l3_gics_top_sectors 2 | ⚠️ FMP свой словарь (~12 секторов), близко к GICS-11 но не совпадает 1:1. **Snapshot-only (см. Risk #4).** |
| l3_sector_lookback_days_6m 126 | ✅ |

**Вердикт:** ⚠️ механика работает; sector classification — accepted limitation.

---

## I — Institutional Sponsorship

| param | покрытие |
|---|---|
| i1 AD ratio window 50d, min 1.25, ratings A/B/C/D | ✅ Alpaca daily bars |
| i2 13F holdings | ❌ honest gap — Premium-only на FMP |

**Вердикт:** ⚠️ AD ratio покрыт; прямой 13F — известный SPEC gap.

---

## M — Market Direction

✅ полное покрытие через SPY bars (есть в `data/bars/SPY.parquet`).

---

## UNIVERSE (11 params)

| param | покрытие |
|---|---|
| exchanges NASDAQ/NYSE/ARCA | ✅ Alpaca `/v2/assets` |
| min_market_cap_usd 300M | ✅ FMP `/profile.marketCap` |
| min_price_usd 10.0, ADV/AVS thresholds | ✅ Alpaca bars |
| exclude_etf | ✅ FMP `/profile.isEtf` |
| exclude_reit / exclude_spac | ⚠️ Heuristics на текстовых полях `sector`/`industry`/`securityType` |
| include_inactive | ⚠️ **Частично починено (Phase 3.4).** +26 delisted из ручного seed-листа. FMP `/stable/delisted-companies` past page 0 paywalled. |
| min_months_since_ipo 12 | ✅ FMP `/profile.ipoDate` (4964/5748 заполнено в universe.parquet) |

---

## EXITS / PYRAMIDING / SIZING / RISK / AUDIT

Все 50+ параметров — engine-side rules поверх daily bars + earnings calendar (FMP `/stable/earnings-calendar`). ✅ покрыты.

---

# Data Integrity Audit — 5 рисков (Phase 3.3)

Аудит проведён 2026-05-17. Финальная картина:

| # | Risk | Severity | Resolution |
|---|---|---|---|
| 1 | **Look-ahead в acceptedDate** | 🔴 high | ✅ **FIXED.** PR26 добавил guard `_pit_anchor` с проверкой `acceptedDate <= bar_date AND acceptedDate >= period_end + 30d`. PR27 (merge: `52095530`) + migration script починили 43616 leaky rows в `income_quarter`. Финальный `pit_anchor_audit`: все 4 endpoints показывают 0 real leaks. |
| 2 | **Survivorship bias** | 🟠 high | ⚠️ **PARTIALLY FIXED.** +26 валидированных delisted в universe (SIVB, FRC, ATVI, VMW, TWTR, HZNP, KSU, CTXS, ZEN, RDFN, LHCG, IAA, FORG, PING, NLOK, COUP, RIDE, FTCH, GOEV, PNTM, IPOF, AJAX, SAVE, HSKA, EVBG, IIVI). Universe: 5680 → 5774. Bars: 5653 → 5679. Fundamentals: 1441 rows added. FMP `/stable/delisted-companies` past page 0 paywalled; полная история delisted требует Premium или ручной поддержки seed-листа. |
| 3 | **Restatements** | 🟡 medium | ❌ **ACCEPTED.** FMP не предоставляет amendment metadata — кэш содержит только последнюю редакцию financials. Risk: backtest «знает» restated numbers до даты ремитки. Mitigation: PIT-guard по acceptedDate реагирует только на оригинальную дату ремитки (хорошо), но **сами numbers — последняя версия** (плохо). Принимаем как known limitation. |
| 4 | **Sector classification snapshot** | 🟢 low | ❌ **ACCEPTED.** FMP `/profile.sector` — снэпшот на момент запроса, не historical. Если компания меняла сектор за период бэктеста, l3 gate будет использовать current label. Mitigation: на горизонте 2021-2024 sector reclassification < 2% от универсума. Принимаем. |
| 5 | **Price adjustment** | 🟢 low | ❌ **ACCEPTED.** Alpaca SIP bars pre-adjusted (splits + dividends). FMP `/historical-price-eod` тоже adjusted. Нет surface для проверки adjustment versioning. Принимаем как industry standard. |

---

# Финальный статус готовности к Phase 4

| Блок | Состояние |
|---|---|
| **canon.yaml ↔ data** | ✅ 100/107 покрыто; 3 honest gaps (s2/s3/i2) явно зафиксированы в SPEC |
| **PIT integrity** | ✅ Look-ahead починен, 0 real leaks across all 4 endpoints |
| **Survivorship** | ⚠️ +26 крупных delisted; не полная картина, но критические post-COVID failures (SIVB, FRC, ATVI, VMW, TWTR) покрыты |
| **Universe size** | 5774 — достаточно для статистической мощности |
| **Bar history** | 2020-01-01 → 2026-05-14 (T-2 SIP free); IS 2021-01 → 2024-06 покрывает все 5774 |
| **Fundamentals depth** | annual limit=10 → 2015-2025; для IS 2021+ покрытие 76-90% |

**Готовность:** ✅ можно начинать **Phase 4.1 — Baseline IS backtest** на окне 2021-01-01 → 2024-06-30 с canon.yaml as-is, затем H1 override (`a_gate.a1_require_all_positive=false`).

Decision rule для H1: принимаем если **OOS Calmar (2024-07 → 2025-12) > IS Calmar × 0.7**.

Holdout window 2026-01-01 → 2026-05-11 зарезервирован — не трогать до финального решения.

---

# Технические артефакты Phase 3

- **PR26** (`fix/fmp-acceptedDate-guard`): добавил `_pit_anchor` guard в `quarterly_eps_yoy`, `ttm_eps_yoy`, `annual_eps_cagr_3y`, `latest_roe`
- **PR27** (`52095530`): merged migration tooling + acceptedDate validation
- **migrate_income_accepted_date.py**: fixed 43616 leaky rows in-place
- **build_delisted_universe.py**: validated 26/52 seed symbols via FMP `/stable/profile`
- **pit_anchor_audit.py**: final verification — 0 real leaks across income_quarter, income_annual, key_metrics_annual, ratios_annual

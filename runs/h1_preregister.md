# H1 pre-registration

- Дата: 2026-05-15
- Override file: config/canon_overrides_h1.yaml (sha256: bc46d0755426d1b90fc75865ec505f6b80b1c24f504e7fd5ab9510051d3c0c1c)
- Hypothesis: разрешить один или несколько negative EPS years в 3y CAGR расчёте (literal CAGR path: last_vs_first без блокировки по any-negative)
- Rationale: diag5 (PR15 state, до revert) показал доминанту a1.insufficient_5y_history; но на чистом PR13 baseline ключевой блокер — require_all_positive=True убивает любую компанию с одним negative годом в 4-летнем окне. O'Neil canon допускает negative years при наличии recovery (book p. 154-156). Snapping этого требования через literal CAGR — минимальное смягчение которое тестирует "is require_all_positive the killer?" без изменения других gates.
- Stage 1 kill criterion: passed_all sum across 3 dates < 10
- Stage 2 kill criterion: n_trades < 5 in any of {2018, 2021}
- Stage 3 kill criterion: Calmar_OOS < 0.7 or n_OOS < 30
- Stage 4 success criterion: Calmar_OOS >= 1.0, |ΔCalmar|/IS < 0.30, n_total >= 200, n_OOS >= 50, n_holdout >= 15, Calmar_holdout > 0
- Holdout window (2026-01-01 → 2026-05-11) NOT opened during stages 1-3: confirmed

---

## Results

(filled in after each stage)

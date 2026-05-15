# Experiment Pipeline — CAN SLIM Phase 3

## Закон проекта

Код в `src/` реализует литеральный CAN SLIM (PR13 baseline) и НЕ меняется
ради экспериментов. Все параметрические эксперименты живут в
`config/canon_overrides*.yaml` и применяются через generic merge в
`load_canon()`. Только канонические ключи (те что уже существуют в
`canon.yaml`).

После того как эксперимент валидирован — он становится либо постоянным
override в `canon_overrides.yaml` (с rationale в `docs/canon-changes.md` +
primary source citation), либо изменением самого `canon.yaml` через
canon-change PR.

## Структура canon.yaml

`canon.yaml` использует nested-секции: `c_gate`, `a_gate`, `n_gate`,
`s_gate`, `l_gate`, `i_gate`, `m_gate`, `universe`, `sizing`,
`pyramiding`, `exits`, `costs`. Override-файл должен **зеркалить**
структуру canon.yaml. Flat-ключи отвергаются `_validate_overrides()`.

Пример правильного override:

```yaml
# config/canon_overrides_h1.yaml
a_gate:
  a1_require_all_positive: false
```

Пример НЕправильного (отвергнет `unknown canon override keys`):

```yaml
a1_require_all_positive: false   # ← BAD: missing a_gate: parent
```

## Baseline (PR13)

| Параметр | Значение |
|---|---|
| Commit | `b7f5320` (PR13 head) ≡ `6b81272` после PR17 revert ≡ post-PR20 |
| `a_gate.a1_require_all_positive` | True |
| `a_gate.a1_min_eps_cagr_3y` | 0.25 |
| `a_gate.a2_min_ttm_eps_yoy` | 0.25 |
| `a_gate.a3_min_roe` | 0.17 |
| `c_gate.c1_min_eps_yoy_growth` | 0.25 |
| `c_gate.c2_require_acceleration` | True |
| Report | `runs/pr13_phase3.md` |
| n_trades IS | 0 |
| n_trades OOS | 0 |
| Calmar | N/A (no trades) |
| Killer (diag5) | A-gate: `a1_require_all_positive=True` + `a1_min_eps_cagr_3y=0.25` режут весь universe |

Все гипотезы сравниваются с этим n_trades=0.

## Holdout window (заморожено ДО запуска H1)

Защита от multiple-comparison overfit. **2026-01-01 → 2026-05-11**
(~4.5 месяца). Не открывается ни в одной гипотезе до Stage 4 финалиста.

Эксперименты идут на:
- IS (training): 2016-01-04 → 2022-12-31
- OOS (validation): 2024-02-01 → 2025-12-31
- Holdout (final test): 2026-01-01 → 2026-05-11

Финалист валидируется на holdout **один раз**. Если провален — не правим
параметры, признаём что Phase 3 GATE не достигнут на этом подходе.

## Воронка стадий

Каждая гипотеза проходит 4 стадии. Каждая стадия дороже предыдущей.
Гипотеза **умирает** на самой ранней стадии где не выживает. До full-run
доходят только финалисты.

Stage 1 проверяет **signal generation** (gates на 3 датах). Stage 2-4
проверяют **portfolio outcome** (sizing, exits, max_open_positions).
Гипотеза может пройти Stage 1 с 1000 кандидатов и сдохнуть на Stage 2 из-за
`sizing.max_open_positions=10` — это НЕ Stage 1 fail.

### Stage 1 — diag per hypothesis (~15 мин)

Цель: понять разморозило ли изменение параметра signal-generation.

1. Создать `config/canon_overrides_<hN>.yaml` с nested-структурой.
2. Создать `runs/<hN>_preregister.md` (см. раздел "Pre-registration").
3. Прогнать `diag6` (3 даты: 2017-06-15, 2018-09-14, 2021-07-15):

```bash
CANSLIM_OVERRIDES=config/canon_overrides_<hN>.yaml \
  python diag6.py 2>&1 | tee runs/<hN>_stage1_diag.txt
```

4. Сравнить `A_pass`, `pat_pass`, `passed_all` с PR13 baseline.

**Kill criterion:** суммарный `passed_all` по всем датам < 10 → мёртвая.

### Stage 2 — multi-regime sample backtest (~80 мин)

Цель: убедиться что сигналы конвертируются в trades в портфельном engine
В РАЗНЫХ режимах (volatile mid-cycle + trend).

```bash
# Volatile mid-cycle 2018
CANSLIM_OVERRIDES=config/canon_overrides_<hN>.yaml \
  nohup python -m scripts.run_backtest \
    --cache-dir data \
    --universe data/universe/symbols_phase3.txt \
    --is-start 2018-01-02 --is-end 2018-12-31 \
    --embargo-start 2019-01-01 --embargo-end 2019-01-31 \
    --oos-start 2019-02-01 --oos-end 2019-12-31 \
    --starting-equity 100000 \
    --report-out runs/<hN>_sample2018.md \
    > runs/<hN>_sample2018.log 2>&1 &

# Trend 2021
CANSLIM_OVERRIDES=config/canon_overrides_<hN>.yaml \
  nohup python -m scripts.run_backtest \
    ... (same shape, --is-start 2021-01-01 --is-end 2021-12-31) \
    > runs/<hN>_sample2021.log 2>&1 &
```

**Kill criterion:** в любом из двух семплов `n_trades < 5` → мёртвая.

### Stage 3 — OOS-only (~1h)

Цель: проверить Calmar на полном OOS-окне (без holdout).

```bash
CANSLIM_OVERRIDES=config/canon_overrides_<hN>.yaml \
  nohup python -m scripts.run_backtest \
    --cache-dir data \
    --universe data/universe/symbols_phase3.txt \
    --is-start 2016-01-04 --is-end 2022-12-31 \
    --embargo-start 2023-01-01 --embargo-end 2023-01-31 \
    --oos-start 2024-02-01 --oos-end 2025-12-31 \
    --skip-is \
    --starting-equity 100000 \
    --report-out runs/<hN>_oos.md \
    > runs/<hN>_oos.log 2>&1 &
```

(`--skip-is` — добавлен в PR21, IS-окно нужно для схемы CLI но не симулируется.)

**Kill criterion:** `Calmar_OOS < 0.7` или `n_OOS < 30` → мёртвая.

### Stage 4 — Full IS+OOS+Holdout (~3h)

Только для финалистов. Phase 3 GATE check.

```bash
CANSLIM_OVERRIDES=config/canon_overrides_<hN>.yaml \
  nohup python -m scripts.run_backtest \
    --cache-dir data \
    --universe data/universe/symbols_phase3.txt \
    --is-start 2016-01-04 --is-end 2022-12-31 \
    --embargo-start 2023-01-01 --embargo-end 2023-01-31 \
    --oos-start 2024-02-01 --oos-end 2025-12-31 \
    --holdout-start 2026-01-01 --holdout-end 2026-05-11 \
    --starting-equity 100000 \
    --report-out runs/<hN>_phase3.md \
    > runs/<hN>_phase3.log 2>&1 &
```

**Phase 3 GATE:**
- Calmar_OOS ≥ 1.0
- |Calmar_IS − Calmar_OOS| / Calmar_IS < 0.30
- n_trades_total ≥ 200
- n_trades_OOS ≥ 50
- n_trades_holdout ≥ 15
- Calmar_holdout > 0 (не negative — holdout короткий, жёсткий threshold не применяется)

## Очерёдность гипотез

Тестируем по одной. Combined-гипотезы только если single не дотянули.
Все override-файлы используют nested-структуру.

| # | Гипотеза | Override (`config/canon_overrides_<hN>.yaml`) |
|---|---|---|
| H1 | Разрешить negative years | `a_gate:`<br>`  a1_require_all_positive: false` |
| H2 | Снизить CAGR threshold 25→20% | `a_gate:`<br>`  a1_min_eps_cagr_3y: 0.20` |
| H3 | Снять C-acceleration | `c_gate:`<br>`  c2_require_acceleration: false` |
| H4 | Combined H1+H2 | оба ключа в `a_gate:` |
| H5 | Combined H1+H2+H3 | три ключа nested |

**Обоснование H1-H3** — diag5 + O'Neil canon analysis (см.
`runs/pr13_phase3.md` killer + диаграмма fail-reasons). Каждая
последующая гипотеза H6+ требует pre-registration с data-driven
обоснованием (см. ниже).

## Pre-registration (новое в PR21)

ДО запуска любого Stage гипотезы создаётся файл `runs/<hN>_preregister.md`
и коммитится в репо:

```markdown
# H<N> pre-registration

- Дата: YYYY-MM-DD
- Override file: config/canon_overrides_h<N>.yaml (sha256: <hash>)
- Hypothesis (one line): <e.g. "allow one negative EPS year in 3y CAGR">
- Rationale: <ссылка на runs/<hN-1>_postmortem.md или конкретный diag вывод>
- Stage 1 kill: passed_all sum across 3 dates < 10
- Stage 2 kill: n_trades < 5 in any of {2018, 2021}
- Stage 3 kill: Calmar_OOS < 0.7 or n_OOS < 30
- Stage 4 success: Calmar_OOS >= 1.0, |ΔCalmar|/IS < 0.30, n>=200, n_OOS>=50, n_holdout>=15, Calmar_holdout>0
- Holdout window NOT opened during stages 1-3: confirmed
```

После завершения каждого Stage в этот же файл append результат. **Пороги
не меняются задним числом.** Если хочется новые пороги — это новая
гипотеза с новым preregister.

## Hypothesis register (новое)

Append-only `runs/HYPOTHESES.md` (коммитится). Одна строка на гипотезу:

| ID | Override | Status | Verdict | preregister | postmortem |
|---|---|---|---|---|---|
| H1 | `a_gate.a1_require_all_positive=false` | running | TBD | [link](runs/h1_preregister.md) | — |

Снимает потребность плодить docs PR на каждую гипотезу.

## Reproducibility — auto-provenance (PR21)

`scripts/run_backtest.py` автоматически пишет в начало каждого
`--report-out` блок:

```markdown
## Run provenance
- Timestamp UTC: ...
- Git commit: <full SHA> (clean=true|false)
- Python: 3.11.x
- Canon file sha256: ...
- Override file (path + sha256 or "default")
- Effective canon snapshot: <indented YAML dump>
- Universe file (path + count + sha256)
- CLI args: <full echo>
```

Без этого блока run считается невалидным.

## Рождение новых гипотез (когда H1-H5 исчерпаны)

Новая гипотеза НЕ изобретается из интернет-фольклора. Протокол:

### Шаг 1. Post-mortem по провалам H1-H5

Для каждой погибшей гипотезы записываем в `runs/<hN>_postmortem.md`:

- на какой стадии умерла
- конкретные цифры (n_trades, Calmar, A_pass distribution)
- доминирующие fail-причины по gate (из diag6 / backtest audit)

### Шаг 2. Классификация provenance провалов

| Класс | Признак | Следующий ход |
|---|---|---|
| **A** Data gap | Доминирует `insufficient_history` / `fundamentals_error` | Гипотеза про universe / re-sync FMP. Не трогаем параметры. |
| **B** Parameter rigid | Доминирующий gate fail-reason ≥ 2× следующего по частоте | Новая гипотеза: смягчить конкретный threshold. |
| **C** Logic mismatch | Trades есть, Calmar падает на OOS | Новая гипотеза: ужесточить entry/exit (stop, target, position size, M-gate). |
| **D** Universe shape | Провал равномерный по всем gate, мало живых символов | Пересмотреть filter universe. |

### Шаг 3. Приоритизация по expected-value

- Ожидаемый прирост trades (из post-mortem)
- Риск оверфита (отклонение от литерального канона)

Сначала — **высокий прирост + низкий риск**.

### Шаг 4. Обязательное pre-registration

См. раздел выше. Без preregister гипотеза не запускается.

### Когда остановиться

Если после ~5 новых гипотез (H6-H10) все провалы в классе **A** —
возвращаемся к universe / fundamentals provider, допускаем что Phase 3
GATE недостижим на текущем датасете (валидный исход).

Если провалы в классе **C** сохраняются во всех конфигах — CAN SLIM подход
не живёт на этом рынке в этой форме, нужна смена методологии (отдельный
проект).

## Operational дисциплина

1. **Override-файлы НЕ коммитим** (`config/canon_overrides_h*.yaml`). Живут на VPS.
2. **`runs/<hN>_preregister.md` И `runs/<hN>_postmortem.md` КОММИТЯТСЯ.**
   Это аудиторный след.
3. **`runs/HYPOTHESES.md` коммитится** (append-only register).
4. **Все runs** → `runs/<hN>_<stage>.md` + `runs/<hN>_<stage>.log`.
   Никогда не перезаписываем.
5. **Запуск через nohup** + `&`.
6. **Победитель** → новый PR в `config/canon_overrides.yaml` с rationale +
   ссылкой на `runs/<hN>_phase3.md` (включая holdout) + primary source
   citation в `docs/canon-changes.md`.
7. **Никаких изменений в `src/`** ради эксперимента. Никогда.
8. **Holdout не открываем** до выбора финалиста. Никогда.

## Активация override-файла

`load_canon()` принимает `overrides_path` keyword:

```python
from pathlib import Path
from canslim.config import load_canon

c = load_canon(overrides_path=Path("config/canon_overrides_h1.yaml"))
print(c["a_gate"]["a1_require_all_positive"])   # → False для H1
```

`scripts/run_backtest.py` и `diag6.py` читают env var:

```bash
CANSLIM_OVERRIDES=config/canon_overrides_h1.yaml \
  nohup python -m scripts.run_backtest ... &
```

При unset / empty — pure canon (PR13 default).

## Бюджет на гипотезу (worst case)

15 (Stage 1) + 80 (Stage 2 dual-regime) + 60 (Stage 3) + 180 (Stage 4
с holdout) = **335 мин ≈ 5.5h**.

Ожидаемо: 70-80% гипотез умрут на Stage 1-2 (~95 мин), до Stage 4
дойдут 1-2 финалиста.

## Sanity check после PR17/PR20/PR21

```bash
git log -1 --oneline                                    # post-PR21 SHA
python -c "from canslim.config import load_canon; c=load_canon(); print('a1_require_all_positive:', c['a_gate']['a1_require_all_positive'], '(expect True)')"
python -c "from canslim.config import load_canon; c=load_canon(); print('a1_min_eps_cagr_3y:', c['a_gate']['a1_min_eps_cagr_3y'], '(expect 0.25)')"
```

Только после трёх правильных значений активируем H1.


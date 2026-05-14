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

## Baseline (PR13)

| Параметр | Значение |
|---|---|
| Commit | `b7f5320` (PR13 head) ≡ `6b81272` после PR17 revert |
| `a.require_all_positive` | True |
| `a.min_eps_cagr_3y` | 0.25 |
| `a.min_ttm_eps_yoy` | 0.25 |
| `a.min_roe` | 0.17 |
| `c.min_eps_yoy_growth` | 0.25 |
| `c.require_acceleration` | True |
| Report | `runs/pr13_phase3.md` |
| n_trades IS | 0 |
| n_trades OOS | 0 |
| Calmar | N/A (no trades) |
| Killer (diag5) | A-gate: `require_all_positive=True` + `min_eps_cagr_3y=0.25` режут весь universe |

Все гипотезы сравниваются с этим n_trades=0.

## Воронка стадий

Каждая гипотеза проходит 4 стадии. Каждая стадия дороже предыдущей. Гипотеза
**умирает** на самой ранней стадии где не выживает. До full-run доходят
только финалисты.

### Stage 1 — diag per hypothesis (~15 мин)

Цель: понять разморозило ли изменение параметра воронку.

1. Создать `config/canon_overrides_<hN>.yaml` с канонической ключ-вэлью пары.
2. Прогнать `diag6` (3 представительные даты: 2017-06-15, 2018-09-14, 2021-07-15).
3. Сравнить `A_pass`, `pat_pass`, `passed_all` с PR13 baseline.

**Kill criterion:** суммарный `passed_all` по всем датам < 10 → гипотеза мёртвая.

### Stage 2 — sample backtest 1 год (~40 мин)

Цель: убедиться что сигналы конвертируются в trades в портфельном engine.

```bash
nohup python -m scripts.run_backtest \
    --cache-dir data \
    --universe data/universe/symbols_phase3.txt \
    --is-start 2021-01-01 --is-end 2021-12-31 \
    --embargo-start 2022-01-01 --embargo-end 2022-01-31 \
    --oos-start 2022-02-01 --oos-end 2022-12-31 \
    --starting-equity 100000 \
    --report-out runs/<hN>_sample2021.md \
    > runs/<hN>_sample2021.log 2>&1 &
```

**Kill criterion:** `n_trades < 5` за год → гипотеза мёртвая.

### Stage 3 — OOS-only (~1h)

Цель: проверить что Calmar выживает на out-of-sample окне.

```bash
nohup python -m scripts.run_backtest \
    --cache-dir data \
    --universe data/universe/symbols_phase3.txt \
    --is-start 2023-01-01 --is-end 2023-01-31 \
    --embargo-start 2023-02-01 --embargo-end 2023-02-02 \
    --oos-start 2023-02-01 --oos-end 2026-05-11 \
    --starting-equity 100000 \
    --report-out runs/<hN>_oos.md \
    > runs/<hN>_oos.log 2>&1 &
```

(IS-окно искусственно мало чтобы пропустить дорогую IS-симуляцию; нас интересует только OOS-метрики.)

**Kill criterion:** `Calmar_OOS < 0.7` или `n_OOS < 30` → не дотянет до GATE.

### Stage 4 — Full IS+OOS (~2.5h)

Только для финалистов. Полный Phase 3 прогон.

```bash
nohup python -m scripts.run_backtest \
    --cache-dir data \
    --universe data/universe/symbols_phase3.txt \
    --is-start 2016-01-04 --is-end 2022-12-31 \
    --embargo-start 2023-01-01 --embargo-end 2023-01-31 \
    --oos-start 2023-02-01 --oos-end 2026-05-11 \
    --starting-equity 100000 \
    --report-out runs/<hN>_phase3.md \
    > runs/<hN>_phase3.log 2>&1 &
```

**Phase 3 GATE:**
- Calmar_OOS ≥ 1.0
- |Calmar_IS − Calmar_OOS| / Calmar_IS < 0.30
- n_trades_total ≥ 200
- n_trades_OOS ≥ 50

## Очерёдность гипотез

Тестируем по одной. Combined-гипотезы только если single не дотянули.

| # | Гипотеза | Override (`config/canon_overrides_<hN>.yaml`) | Обоснование |
|---|---|---|---|
| H1 | Разрешить negative years | `a1_require_all_positive: false` | Literal CAGR разрешает negative year. Это и есть O'Neill exception по сути, но через канонический ключ |
| H2 | Снизить CAGR threshold | `a1_min_eps_cagr_3y: 0.20` | Смягчает quality bar с 25% до 20% |
| H3 | Снять C-acceleration | `c2_require_acceleration: false` | diag5 показал C-gate как вторичный killer |
| H4 | Combined H1+H2 | оба ключа | если каждый по отдельности недотянул |
| H5 | Combined H1+H2+H3 | три ключа | last resort |

## Рождение новых гипотез (когда H1-H5 исчерпаны)

Новая гипотеза НЕ изобретается из интернет-фольклора. Она рождается из
данных по следующему протоколу.

### Шаг 1. Post-mortem по провалам H1-H5

Для каждой погибшей гипотезы записываем в `runs/<hN>_postmortem.md`:

- на какой стадии умерла (Stage 1 / 2 / 3 / 4)
- конкретные цифры которые её убили (n_trades, Calmar, A_pass distribution)
- доминирующие fail-причины по gate (из вывода diag6 / backtest audit)

### Шаг 2. Классификация provenance провалов

Каждый провал относим к одному из четырёх классов:

| Класс | Признак | Следующий ход |
|---|---|---|
| **A** Data gap | Доминирует `insufficient_history` / `fundamentals_error` | Гипотеза про расширение universe / re-sync fundamentals с FMP. Не трогаем параметры. |
| **B** Parameter rigid | Один гейт съедает >70% кандидатов по fail-reason вида `X<Y` | Новая гипотеза: смягчить конкретный threshold в `canon_overrides_<hN>.yaml`. |
| **C** Logic mismatch | Trades есть, но Calmar падает на OOS (переобученная комбинация) | Новая гипотеза: ужесточить entry/exit параметры (stop, target, position size, M-gate). |
| **D** Universe shape | Провал равномерный по всем gate, живых символов мало на ключевых датах | Пересмотреть filter universe (sector mix, market cap floor, exchange).  |

### Шаг 3. Приоритизация по expected-value

Сортируем кандидатов-гипотез H6+ по двум осям:

- **Ожидаемый прирост trades**: из post-mortem-данных прикидываем на сколько вырастет `passed_all` если убрать killer.
- **Риск оверфита**: отклонение от литерального канона. Чем сильнее смягчаем — тем выше риск что Calmar_OOS провалится.

Сначала тестируем гипотезы с **высоким приростом + низким риском** (минимальное смягчение которое убирает доминантный killer).

### Шаг 4. Обязательное обоснование из наших данных

До того как писать `canon_overrides_h6.yaml` — обязательная запись
в этой доке в разделе "Очерёдность гипотез": причина
появления + ссылка на конкретный `runs/<hN>_postmortem.md`. Без этого
гипотеза не запускается. Это защита от "просто попробуем ещё одну".

### Когда остановиться

Если после ~5 новых гипотез (H6-H10) все провалы в классе **A** (data
gap) — возвращаемся к вопросу universe / fundamentals provider и допускаем
что Phase 3 GATE недостижим на текущем датасете — это валидный
исход эксперимента, не поражение.

Если провалы в классе **C** (logic mismatch) сохраняются во всех
смягчённых конфигах — это сигнал что CAN SLIM подход не живёт на
этом рынке в этой форме, нужна кардинальная смена методологии
(сепаратный проект, не эксперимент).

## Operational дисциплина

1. **Override-файлы НЕ коммитим.** Это эксперименты, живут на VPS в
   `config/canon_overrides_<hN>.yaml`. Только `canon_overrides.yaml`
   (без суффикса) коммитится — и только когда эксперимент валидирован.
2. **Все runs** → `runs/<hN>_<stage>.md` + `runs/<hN>_<stage>.log`.
   Никогда не перезаписываем.
3. **Запуск через nohup** + `&` — SSH-разрыв не убьёт процесс.
4. **Победитель** → новый PR в `config/canon_overrides.yaml` с rationale
   и ссылкой на `runs/<hN>_phase3.md` + primary source citation в
   `docs/canon-changes.md`.
5. **Никаких изменений в `src/`** ради эксперимента. Никогда.

## Активация override-файла с другим именем

`load_canon()` принимает явный `overrides_path` keyword-аргумент. Это путь
для экспериментов — без симлинков, без перезаписи дефолтного файла:

```python
from pathlib import Path
from canslim.config import load_canon

c = load_canon(overrides_path=Path("config/canon_overrides_h1.yaml"))
print(c["a"]["require_all_positive"])   # → False для H1
```

В `scripts/run_backtest.py` (и в diag-скриптах) пробрасываем тот же
аргумент. Минимальная модификация — env var или CLI флаг, тип:

```bash
CANSLIM_OVERRIDES=config/canon_overrides_h1.yaml \
  nohup python -m scripts.run_backtest ... &
```

(требует один patch в `scripts/run_backtest.py`: читать env var и
pass в `load_canon`. Это infra-PR, разовый, не нарушает закон — не
меняет поведение системы при пустой env var.)

Альтернатива без модификации скриптов: inline runner с monkey-patch
`_default_overrides_path` в RAM:

```bash
python <<'PYEOF'
import sys, runpy
from pathlib import Path
from canslim import config as canon_config

canon_config._default_overrides_path = lambda: Path("config/canon_overrides_h1.yaml")

sys.argv = ["run_backtest", "--cache-dir", "data", ...]
runpy.run_module("scripts.run_backtest", run_name="__main__")
PYEOF
```

Это НЕ system change — patching происходит в RAM в момент запуска
эксперимента, код в `src/` не трогается.

## Бюджет на гипотезу (worst case)

15 (Stage 1) + 40 (Stage 2) + 60 (Stage 3) + 150 (Stage 4) = **265 мин ≈ 4.5h**.

Ожидаемо: 70-80% гипотез умрут на Stage 1-2 (~55 мин), до Stage 4 дойдут
1-2 финалиста.

## Sanity check после PR17

После merge PR17 (revert) система = PR13 byte-identical. Перед запуском
H1 убедиться:

```bash
git log -1 --oneline                                    # должно показать 6b81272 или новее
python -c "from canslim.config import load_canon; c=load_canon(); print('require_all_positive:', c['a']['require_all_positive'], 'expect True')"
python -c "from canslim.config import load_canon; c=load_canon(); print('min_eps_cagr_3y:', c['a']['min_eps_cagr_3y'], 'expect 0.25')"
```

Только потом активируем H1.


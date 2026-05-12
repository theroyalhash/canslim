# canslim — Specification

Source of truth for the project. This document is the canonical SPEC referenced
throughout the codebase. The body below is a verbatim copy of the original
project brief from the project owner (theroyalhash), preserved for traceability.

> NOTE — minor terminology fixes vs the original brief (no semantic changes):
> - "scrape / crawl" terminology is avoided in code and tooling; we use
>   "fetch / read / collect" instead.
> - Markdown italic (`*text*`) is not used in this repository.
> Any future change to canon or operating rules requires a `canon-change/...`
> PR with explicit owner approval per ЗАКОН 2.

---

# ПРОЕКТ: CANSLIM — Swing Trading Bot

Production-ready swing trading бот на US equities через Alpaca.
Single-strategy, long-only, канонический O'Neil с pattern detection и
pyramiding. LLM-augmented scoring — опционально, только Phase 7.

Цель: live Calmar 1.5+ baseline, 3.0+ stretch с LLM.

# ТЕЗИС

Retail трейдер + LLM-augmented tooling способны реализовать CAN SLIM
на уровне не хуже институциональных систематических фондов.

Это второй заход. Первый (canslim-legacy) потратил 62k кредитов и
реализовал но пришёл к целевым Calmar на canonical baseline. Не из-за
стратегии, а из-за data integrity issues v1 терял ~0.4 Calmar:
period-end вместо acceptedDate, status=active универсум, missing
earnings blackout. Все ошибки baked как обязательные правила.

# СТРАТЕГИЯ: CANONICAL CAN SLIM

(See the original brief in the owner's project message for the full
strategy specification: C/A/N/S/L/I/M gates, Universe filters, Exit
hierarchy, Pyramiding, Position sizing, Data sources, Three Laws,
Roadmap Phase 1-7, Risk engine, Manual capital governance, Audit
system, Change management, Honest targets, External advisor.)

All numeric parameters live in `config/canon.yaml`. canon.yaml is
IMMUTABLE in feature PRs; canon changes require a separate
`canon-change/...` PR with owner approval.

# ТРИ ЗАКОНА

1. ПРОСТОТА — Минимум абстракций. Файл > 400 строк = декомпозируй.
   library count <= 30. Один backend, один scheduler, один TG bot.
2. ЧИСТЫЙ КОД — ruff + mypy --strict + pytest зелёные на каждом PR.
   Test coverage >= 75% на core. Нет TODO/FIXME/HACK в main.
3. ЧЕСТНОСТЬ > ПРОГРЕСС — Calmar упал = говоришь сразу. Backtest
   Calmar > 4 на каноне = ищем look-ahead. Failed gate = MDG.

# РОУДМЭП

Phase 1: Skeleton (this PR).
Phase 2: Data layer + universe.
Phase 3: Canonical backtest.
Phase 4: Infrastructure (VPS, Postgres, Redis, TG bot, EOD scheduler).
Phase 5: Paper trading 90 days.
Phase 6: Live (start $10k, scale via TG).
Phase 7: LLM augmentation (gated on Phase 6 success).

# ЧЕСТНЫЕ TARGETS

| Phase | Realistic Calmar | Success |
|-------|-----------------|---------|
| Phase 3 canonical | 1.0+ | Не радуемся выше 1.0 — ищем bug |
| Phase 5 paper 90d | 1.5-2 | Live decay vs backtest 30-40% normal |
| Phase 6 live 90d sustained | 2+ | SUCCESS, scale |
| Phase 7 LLM stretch | 3+ | Только если A/B beat >= 20% |

v1 best was Calmar 1.06 on full canon. That is the v2 floor.
Calmar < 1 on clean canon => regression vs v1 => MDG.

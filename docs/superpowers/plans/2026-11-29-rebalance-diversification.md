# Diversificação e limite de ativos — plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fazer a busca preferir carteiras diversificadas (setor e correlação) e limitar o número de ativos que recebem compra num aporte.

**Architecture:** Dois termos novos no objetivo (`SectorConcentration`, `CorrelationPenalty`), uma regra nova (`CorrelationCluster`) e um corte de cardinalidade no greedy. As correlações são calculadas no adaptador a partir do histórico local e entram no `Snapshot`. A busca continua vendo só "soma dos termos" e "regras violadas".

**Tech Stack:** Python 3.11+ stdlib, unittest; JS puro no painel.

**Spec:** `docs/superpowers/specs/2026-11-28-rebalance-search-design.md` (seção "Adendo (29/11/2026)")

## Global Constraints
- Tudo do plano anterior (`docs/superpowers/plans/2026-11-28-rebalance-search.md`, Global Constraints) continua valendo: centavos `int`, sem dependências novas, sem rede, mensagens em português, tickers fictícios nos testes, `check_git_safety` limpo.
- Novos padrões de `Config`: `lambda_sector=0.1`, `lambda_corr=0.15` (D3), `corr_default=0.3`, `corr_cluster_threshold=0.8`, `corr_cluster_limit_pct=25.0`, `corr_min_obs=60`, `corr_window_days=365`, `max_new_assets=3` (0 = ilimitado). `rule_modes` ganha `'CorrelationCluster': 'hard'`.
- Pesos sobre o valor investido (R11); RF (`model.is_fixed_income`) fica fora dos dois termos e da regra de grupos; ETF amplo (produto ETF cujo setor não contém "setorial"/"temático") fica fora do termo de setor e dos grupos de correlação (D8).
- O teste de desempenho existente (30 ativos, aporte R$ 100 mil e realocação < 5 s) tem de continuar passando; desde D10 a carteira grande tem correlações densas e grupos (um acima do teto).
- Testes: `python -m unittest discover -s tests -p "test_rebalance_*.py" -v`.

## Review Focus
1. **Ativo sem histórico** (seguido novo, ou menos de 60 observações em comum): usa `corr_default` com todos os outros não-RF e entra em `warnings` (D10: quando há 3+ pares conhecidos entre as classes dos dois ativos, usa a média deles; o ranking marca "ρ padrão"). Nunca 0, senão a busca passa a preferir o desconhecido. Teste no Task 2.
2. **Grupo correlacionado já acima do teto antes da simulação**: a regra só reprova passos que aumentam o excesso (semântica "só piorar" das regras existentes). Teste no Task 3.
3. **`max_new_assets` com reforço de posição já existente**: qualquer ativo que recebe compra na simulação conta, inclusive os que você já tem; o caixa estacionado por `fill_cash` não conta. Teste no Task 4.
4. **Snapshot antigo sem `correlations`** (JSON exportado antes desta mudança): carrega com `{}` e todos os pares usam `corr_default`. Teste no Task 1.
5. **Carteira só com RF e um ativo**: nenhum par, os termos valem 0 e nada quebra. Teste no Task 2.

---

### Task 1: Correlações no snapshot e no adaptador

**Files:**
- Create: `aporte_brasil/portfolio/rebalance/correlation.py`
- Modify: `aporte_brasil/portfolio/rebalance/model.py` (campo novo no `Snapshot` + JSON), `aporte_brasil/portfolio/rebalance/config.py` (campos acima + validação), `aporte_brasil/portfolio/rebalance/adapter.py`, `tests/rebalance_fixtures.py`, `tests/fixtures/rebalance_snapshot.json`, `tools/check_git_safety.py` (caminho exato do módulo novo em MODULES)
- Test: `tests/test_rebalance_correlation.py`

**Interfaces:**
- Produces:
  - `Snapshot.correlations: dict[str, float]` com padrão `{}`, chave `pair_key(a_id, b_id)` = `"<menor>:<maior>"`; `snapshot_from_json` aceita JSON sem a chave.
  - `correlation.pair_key(a: int, b: int) -> str`
  - `correlation.pearson(series: dict[int, dict[str, float]], min_obs: int) -> dict[str, float]`. Entrada: id → {data ISO: preço em reais}; usa retornos log diários nas datas em comum; só devolve pares com ≥ `min_obs` retornos em comum e variância > 0; valores arredondados a 4 casas.
  - `correlation.rho(snapshot, a: Asset, b: Asset, cfg) -> float`: 1.0 se mesmo id; 0.0 se algum for RF; o valor do snapshot se existir; senão `cfg.corr_default`.
  - `correlation.missing(snapshot, assets, cfg) -> list[str]` (tickers não-RF sem nenhum par conhecido)
  - `adapter`: monta as séries com `portfolio_coupling.completed_prices(asset_dict, today)` dos últimos `cfg.corr_window_days`, só para ativos não-RF, e preenche `correlations`. Nenhuma chamada de rede.
  - A fixture ganha correlações fictícias: `T0013:T0023 = 0.85`, `ETFUS11:EXT01 = 0.82`, `ETFBR11:T0013 = 0.6`, demais pares não-RF ausentes.

- [ ] **Step 1: Write the failing tests**

```python
def test_pearson_perfect_and_min_obs(self):
    up = {f'2026-01-{d:02d}': 10 * 1.01 ** d for d in range(1, 31)}
    s = {1: up, 2: {k: 2 * v for k, v in up.items()}, 3: dict(list(up.items())[:10])}
    r = correlation.pearson(s, min_obs=20)
    self.assertNotIn(correlation.pair_key(1, 3), r)          # poucas observações em comum
    # série crescente constante tem variância 0 → par omitido
    self.assertEqual(r, {})
def test_pearson_alternating(self):  # ±1% alternado vs o espelho → −1
    a = {f'2026-02-{d:02d}': 100 * (1.01 if d % 2 else 1.0) for d in range(1, 28)}
    b = {k: 100 * (1.0 if v > 100 else 1.01) for k, v in a.items()}
    self.assertAlmostEqual(correlation.pearson({1: a, 2: b}, min_obs=20)['1:2'], -1.0, places=3)
def test_rho_rules(self):
    s = rebalance_fixtures.snapshot(); c = config.load()
    self.assertEqual(correlation.rho(s, asset('T0013'), asset('T0023'), c), 0.85)
    self.assertEqual(correlation.rho(s, asset('T0013'), asset('CDB01'), c), 0.0)
    self.assertEqual(correlation.rho(s, asset('T0013'), asset('FII01'), c), 0.3)   # ausente → padrão
def test_old_snapshot_without_correlations_loads(self):      # Review Focus 4
    d = model.snapshot_to_json(rebalance_fixtures.snapshot()); d.pop('correlations')
    self.assertEqual(model.snapshot_from_json(d).correlations, {})
def test_adapter_fills_correlations_without_network(self): ...  # LocalApp com histórico sintético de 2 ações (70 pregões), sem rede
```

- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement** `correlation.py`, the model/config fields, the adapter wiring and the fixture data (regenerate the fixture JSON so the sync test stays green).
- [ ] **Step 4: Run → PASS** (all `test_rebalance_*`).
- [ ] **Step 5: Commit** — `feat(rebalance): correlações do histórico local no snapshot`

---

### Task 2: Termos de concentração setorial e de correlação

**Files:**
- Modify: `aporte_brasil/portfolio/rebalance/objective.py`
- Test: `tests/test_rebalance_diversification.py`

**Interfaces:**
- Consumes: `correlation.rho`, `correlation.missing` (Task 1).
- Produces:
  - `SectorConcentration` (name `'SectorConcentration'`): valor = −round(λ_sector × investido × Σ_setor (w_s/100)²), sobre ativos não-RF e não-ETF-amplo. O setor de ETF setorial é o texto do setor sem o sufixo " · setorial"/" · temático".
  - `CorrelationPenalty` (name `'CorrelationPenalty'`): valor = −round(λ_corr × investido × Σ_i Σ_j (w_i/100)(w_j/100)·ρ_ij) com ρ_ii = 1 (forma de variância, D9; antes só i≠j) sobre ativos não-RF (pesos por ativo, somando rotas).
  - Ambos com `after_buy(state, cfg, asset, key, gross, cost)` (atalho usado por `score_after_buy`).
  - `TERMS` passa a ser `(ExpectedReturn(), ClassDeviation(), RegionDeviation(), SectorConcentration(), CorrelationPenalty(), Costs(), Taxes(), SoftRules())`.
  - `objective.warnings(state)` inclui "Sem correlação para <tickers>: usado <corr_default>".
  - `objective.mean_correlation(state, cfg) -> float|None` (média de ρ ponderada por w_i·w_j sobre pares não-RF) e `objective.sector_hhi(state) -> float` (Σ (w_s/100)², 0–1), usados pelo relatório.

- [ ] **Step 1: Write the failing tests**

```python
def test_sector_term_prefers_new_sector(self):
    # dois candidatos com o mesmo retorno: um no setor já pesado (T0023, mesmo setor de T0013), outro em setor novo
    st = portfolio.initial(snap_two_sectors, 100_000)
    a = objective.score_after_buy(st, cfg, asset('T0023'), 'b3', None, 50_000, 15)
    b = objective.score_after_buy(st, cfg, asset('NEW01'), 'b3', None, 50_000, 15)
    self.assertGreater(b, a)
def test_correlation_term_prefers_low_correlation(self):  # ETFUS11 (0.82 com EXT01) vs FII01 com mesmo retorno … menor penalidade no menos correlacionado
    ...
def test_after_buy_matches_full_score(self):  # atalho == score(buy(...)) para os dois termos, em 3 ativos diferentes
    ...
def test_missing_history_uses_default_and_warns(self):     # Review Focus 1
    ...  # NEW01 sem nenhum par: ρ = 0.3 com todos; warnings menciona NEW01
def test_only_fixed_income_and_one_asset(self):            # Review Focus 5
    ...  # termos valem 0, mean_correlation None, sem exceção
def test_mean_correlation_and_hhi_values(self): ...         # números calculados à mão numa carteira de 3 ativos
def test_perf_still_under_5s(self): ...                     # reaproveita o gerador do teste de desempenho existente
```

- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement** the two terms with `after_buy`, the warnings and the two helpers; cache per-asset sector keys and the ρ lookup per snapshot (como `risk.tiers`) para manter o desempenho.
- [ ] **Step 4: Run → PASS** (todos os `test_rebalance_*`, inclusive o de desempenho).
- [ ] **Step 5: Commit** — `feat(rebalance): penalidades de concentração setorial e de correlação`

---

### Task 3: Regra de grupos correlacionados

**Files:**
- Modify: `aporte_brasil/portfolio/rebalance/rules.py`, `aporte_brasil/portfolio/rebalance/correlation.py`
- Test: `tests/test_rebalance_diversification.py`

**Interfaces:**
- Produces:
  - `correlation.clusters(snapshot, cfg) -> list[frozenset[int]]`: componentes conexos do grafo de ativos não-RF com aresta quando ρ conhecido ≥ `corr_cluster_threshold` (o padrão `corr_default` e a média da classe não criam aresta; ETF amplo fica fora, D8); só grupos com ≥ 2 ativos; resultado cacheado por snapshot.
  - `rules.CorrelationCluster` (name `'CorrelationCluster'`): violação = Σ_grupo max(0, w_grupo − corr_cluster_limit_pct), com o mesmo `denominator` opcional (R22) e o mesmo `check_buy`/per-key (R17) das regras de emissor e setor.
  - `RULES` ganha `CorrelationCluster()`; motivo no ranking: "Regra: CorrelationCluster".

- [ ] **Step 1: Write the failing tests**

```python
def test_clusters_from_fixture(self):
    self.assertEqual(sorted(map(sorted, correlation.clusters(rebalance_fixtures.snapshot(), cfg))),
                     sorted([sorted([T0013, T0023]), sorted([ETFUS11, EXT01])]))
def test_cluster_rule_blocks_buy_that_worsens(self): ...       # grupo em 24%: compra que leva a 27% → bloqueada
def test_preexisting_cluster_excess_does_not_block_others(self):  # Review Focus 2: grupo em 30%, compra de outro ativo passa
    ...
def test_default_correlation_creates_no_edge(self): ...
```

- [ ] **Step 2: Run → FAIL.**  **Step 3: Implement.**  **Step 4: Run → PASS.**
- [ ] **Step 5: Commit** — `feat(rebalance): teto para grupos de ativos muito correlacionados`

---

### Task 4: Máximo de ativos por aporte

**Files:**
- Modify: `aporte_brasil/portfolio/rebalance/search.py`, `aporte_brasil/portfolio/rebalance/modes.py`, `aporte_brasil/portfolio/rebalance/adapter.py` (chave `max_assets`), `tools/rebalance_sim.py` (`--max-assets`, 0 = ilimitado), `static/rebalance.js` (campo "Máx. de ativos": 1–10 e "Ilimitado", padrão 3, guardado no localStorage como as metas de região)
- Test: `tests/test_rebalance_greedy.py`, `tests/test_rebalance_modes.py`, `tests/test_rebalance_adapter.py`, `tests/test_rebalance_ui.py`

**Interfaces:**
- Produces:
  - `search.bought_assets(state) -> frozenset[int]`: ids com operação de compra na simulação, exceto as de `reason.kind == 'caixa_sem_oportunidade'`.
  - No greedy, quando `cfg.max_new_assets > 0` e `len(bought_assets(state)) >= cfg.max_new_assets`, pares de ativos fora desse conjunto ficam bloqueados com `f'Limite de {n} ativos neste aporte'` (depois da checagem de cotação; o ranking mostra o motivo).
  - Nas trocas, o mesmo limite vale para o total da simulação (compras do aporte + das trocas).
  - Adapter aceita `max_assets` (int ≥ 0; 0 = ilimitado) e repassa como override de `max_new_assets`; o relatório registra o valor em `inputs`.

- [ ] **Step 1: Write the failing tests**

```python
def test_default_limits_to_three_assets(self):
    st, _ = search.greedy_buy(portfolio.initial(snap_many, 3_000_000), cfg)
    self.assertLessEqual(len(search.bought_assets(st)), 3)
def test_zero_means_unlimited(self):
    st, _ = search.greedy_buy(portfolio.initial(snap_many, 3_000_000), config.load(overrides={'max_new_assets': 0}))
    self.assertGreater(len(search.bought_assets(st)), 3)
def test_limit_reason_in_ranking(self): ...                      # 2ª iteração em diante: motivo 'Limite de 1 ativos neste aporte' com max 1
def test_topup_counts_and_cash_parking_does_not(self): ...       # Review Focus 3
def test_swaps_respect_total_limit(self): ...
def test_cli_and_adapter_accept_max_assets(self): ...            # --max-assets 0 e 2; adapter rejeita -1 com ValueError em português
```

- [ ] **Step 2: Run → FAIL.**  **Step 3: Implement.**  **Step 4: Run → PASS.**
- [ ] **Step 5: Commit** — `feat(rebalance): limite de ativos por aporte`

---

### Task 5: Diversificação no ranking e no relatório

**Files:**
- Modify: `aporte_brasil/portfolio/rebalance/search.py` (`_ranking`), `aporte_brasil/portfolio/rebalance/report.py`, `static/rebalance.js`, `static/style.css` (só `.rb-`)
- Test: `tests/test_rebalance_report.py`, `tests/test_rebalance_ui.py`

**Interfaces:**
- Produces:
  - Cada linha do ranking ganha `diversification: {'sector': int, 'correlation': int}` = variação em centavos dos dois termos no passo avaliado (0 quando bloqueado antes da avaliação).
  - Relatório: chave `diversification` = `{'mean_correlation': {'before', 'after'}, 'sector_hhi': {'before', 'after'}, 'top_pairs': [{'a', 'b', 'rho'}] (5 maiores ρ entre posições após a simulação), 'clusters': [{'tickers', 'weight', 'limit'}], 'missing': [tickers], 'max_assets': int, 'assets_bought': int}`; `premises` inclui os novos parâmetros; `summary_text` ganha uma seção "Diversificação".
  - Painel: na tabela do ranking, duas colunas "Setor" e "Correlação" (R$ com sinal) e uma seção de texto "Diversificação" (correlação média antes → depois, pares mais correlacionados, grupos com peso/teto, ativos sem dados, "N de M ativos usados"). Sem gráfico novo. Todo valor via `esc`.

- [ ] **Step 1: Write the failing tests**

```python
def test_report_has_diversification(self):
    rep = build_from_fixture(mode='aporte', amount=1_000_000)
    d = rep['diversification']
    self.assertEqual(set(d), {'mean_correlation', 'sector_hhi', 'top_pairs', 'clusters', 'missing', 'max_assets', 'assets_bought'})
    self.assertEqual(d['top_pairs'][0]['rho'], 0.85)
    self.assertLessEqual(d['assets_bought'], d['max_assets'])
def test_ranking_rows_have_diversification_deltas(self): ...
def test_panel_shows_diversification_escaped(self): ...         # node: seção 'Diversificação', ticker malicioso escapado, colunas Setor/Correlação
```

- [ ] **Step 2: Run → FAIL.**  **Step 3: Implement** (and re-check the panel in headless Chrome, claro e noturno).  **Step 4: Run → PASS.**
- [ ] **Step 5: Commit** — `feat(rebalance): diversificação no ranking, no relatório e no painel`

# Busca de aportes e realocação — plano de implementação

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Simular aportes, realocações, vendas dirigidas e resgates na carteira do Aporte Brasil com um greedy + troca local que pesa retorno esperado, metas, risco, custos de rota e IR.

**Architecture:** Pacote puro `aporte_brasil/portfolio/rebalance/` que recebe um `Snapshot` (sem dependência do app) e devolve um relatório JSON. O objetivo é uma lista de termos e as restrições são uma lista de regras; a busca só enxerga "soma dos termos" e "regras violadas". Um adaptador monta o `Snapshot` a partir de `app.state()` e de `long_term.candidate()`; um endpoint e um painel na aba Aportes mostram o resultado.

**Tech Stack:** Python 3.12+ só com a biblioteca padrão (`decimal`, `dataclasses`, `json`), `unittest`; JavaScript puro + SVG inline, como o resto de `static/`.

**Spec:** `docs/superpowers/specs/2026-11-28-rebalance-search-design.md`

## Global Constraints
- Nenhuma dependência nova em `requirements.txt`.
- Dinheiro sempre em centavos `int`; quantidades em `Decimal`; taxas e retornos em `float` % a.a.
- Mensagens ao usuário e chaves de motivo em português; identificadores em inglês (padrão do repositório).
- Nenhum dado real em testes, fixtures ou commits: tickers fictícios (`T0013`, `EXT01`...) e conferência com `python tools/check_git_safety.py` antes de cada commit.
- Configuração pessoal e relatórios gerados ficam em `private_storage.data_dir()/simulations/`, nunca no repositório.
- Padrões: H = 5 anos; IOF remessa de investimento 1,1%; spread 1,0% por sentido (Inter e XP) até a pesquisa do Task 2; isenção de ações BR R$ 20.000/mês; IR 15% (ação B3 acima da isenção, BDR, ETF RV, ação estrangeira), 20% FII; venda aceita com ganho bruto ≥ 1,5 × custo e ganho líquido ≥ R$ 200; sem venda de compra com menos de 6 meses; pessimista não pode piorar mais de 2% do patrimônio; banda de classe ±5 p.p.; banda de região ±10 p.p.; faixas de risco baixo ≥ 20%, alto+muito alto 20–45%, muito alto ≤ 7%; passo B3 1 unidade com mínimo de R$ 500 por ativo; passo exterior R$ 100; bloco de venda ≈ R$ 1.000.
- Testes: `python -m unittest discover -s tests -p "test_rebalance_*.py" -v` a partir da raiz.

## Review Focus
1. **Carteira já fora da banda ou do limite antes da simulação** (ex.: emissor em 30% com limite de 20%): a busca não pode travar nem forçar venda. Uma regra dura rejeita um passo só se ele **aumenta** a violação. Teste no Task 5.
2. **Vendas do mês já acima de R$ 20 mil, ou uma venda proposta que cruza o limite**: ao cruzar, os ganhos das vendas anteriores do mês também passam a ser tributados. Teste no Task 3.
3. **Cotação ausente, cotação com mais de 7 dias ou câmbio ausente**: o ativo vai para o ranking como bloqueado com o motivo, sem quebrar a busca, e a rota exterior inteira fica bloqueada sem câmbio. Teste no Task 6.
4. **Aporte menor que o mínimo de qualquer ativo**: o dinheiro todo vai para o caixa com o motivo "falta de oportunidade", e o ranking explica cada bloqueio. Teste no Task 6.
5. **ETF com exposição "a conferir"** (como MUND11/IVWO11 sem metadado): conta na classe, fica fora da meta regional e gera um aviso, sem receber nem perder pontos de região. Teste no Task 5.

---

### Task 1: Modelo e configuração

**Files:**
- Create: `aporte_brasil/portfolio/rebalance/__init__.py` (vazio)
- Create: `aporte_brasil/portfolio/rebalance/model.py`
- Create: `aporte_brasil/portfolio/rebalance/config.py`
- Create: `tests/rebalance_fixtures.py` (construtor da carteira fictícia)
- Test: `tests/test_rebalance_config.py`

**Interfaces:**
- Produces (`model.py`, dataclasses):
  - `Route(key: str, platform: str|None, price_cents: int, fractional: bool, quote_age_days: int)`. `key` ∈ `'b3'|'bdr'|'direct'|'treasury'|'offer'`; `platform` ∈ `'inter'|'xp'|None`.
  - `Position(route_key: str, platform: str|None, quantity: Decimal, avg_cost_cents: int, bought_at: date|None)`
  - `Asset(id: int, ticker: str, issuer: str, asset_class: str, region: str, sector: str, product: str, routes: tuple[Route,...], positions: tuple[Position,...], quality: float|None, discount: float|None, critical_fail: bool, bayes_pp: float|None, scenario_pp: dict[str,float], volatility: float|None, fixed_rate_real: float|None, is_cash: bool)`. `asset_class` usa as chaves de `portfolio_strategy.CLASSES`. `product` usa os nomes de `tax_rules.PRODUCTS`. `discount` é a distância até o valor de referência em %: positivo = abaixo, negativo = acima.
  - `Snapshot(today: date, assets: tuple[Asset,...], usd_brl: Decimal|None, rf_reference_real: float, class_targets: dict[str,float], region_targets: dict[str,float], scenario_probs: dict[str,float], asset_limit_pct: float, sector_limit_pct: float, month_sales_br_cents: int, month_gains_br_cents: int, carry_losses_cents: dict[str,int], foreign_year_net_cents: int)`. `region_targets` são % **dentro de Internacional**, com chaves `'US'|'GLOBAL'|'EM'`.
  - `Operation(side: str, asset_id: int, route_key: str, platform: str|None, quantity: Decimal, gross_cents: int, cost_cents: int, tax_cents: int, reason: dict)`
  - `snapshot_from_json(d: dict) -> Snapshot` e `snapshot_to_json(s: Snapshot) -> dict`, com ida e volta sem perda.
- Produces (`config.py`): `Config` (dataclass congelada com todos os valores das Global Constraints e as premissas da spec, ex.: `horizon_years=5`, `premium_pp={'national':4.0,'fii':2.0}`, `international_real_usd=5.0`, `fx_drift_pp=0.0`, `iof_pct=1.1`, `spread_pct={'inter':1.0,'xp':1.0}`, `remittance_fixed_cents={'inter':0,'xp':0}`, `b3_fee_pct=0.03`, `lambda_class=2.0`, `lambda_region=1.0`, ...), `PROFILES = {'padrao': {}, 'conservador': {...}}` e `load(profile: str = 'padrao', overrides: dict|None = None) -> Config`.

- [ ] **Step 1: Write the failing tests**

```python
def test_default_profile_values(self):
    c = config.load()
    self.assertEqual(c.horizon_years, 5); self.assertEqual(c.iof_pct, 1.1)
    self.assertEqual(c.br_exemption_cents, 2_000_000); self.assertEqual(c.min_ticket_cents, 50_000)
    self.assertEqual((c.risk_low_min, c.risk_high_min, c.risk_high_max, c.risk_very_high_max), (20, 20, 45, 7))
def test_override_and_validation(self):
    self.assertEqual(config.load(overrides={'horizon_years': 8}).horizon_years, 8)
    with self.assertRaisesRegex(ValueError, 'Parâmetro desconhecido'): config.load(overrides={'x': 1})
    with self.assertRaisesRegex(ValueError, 'Horizonte'): config.load(overrides={'horizon_years': 0})
    with self.assertRaisesRegex(ValueError, 'Perfil'): config.load('nao-existe')
def test_snapshot_json_roundtrip(self):
    s = rebalance_fixtures.snapshot()
    self.assertEqual(model.snapshot_from_json(json.loads(json.dumps(model.snapshot_to_json(s)))), s)
```

`rebalance_fixtures.snapshot(stale=(), changes=None, **fields)` monta uma carteira fictícia com: duas ações BR (`T0013`, `T0023`, mesmo setor), um ETF BR amplo `ETFBR11`, um ETF EUA `ETFUS11`, um ETF "a conferir" `ETFXX11`, uma ação estrangeira `EXT01` com rotas `direct` (inter) e `bdr`, um FII `FII01`, `TESOURO-SELIC` (`is_cash=True`) e uma oferta `CDB01`. Usa `usd_brl=Decimal('5.00')` e `rf_reference_real=6.0`. `fields` substitui campos do `Snapshot`; `changes={ticker: {campo: valor}}` altera ativos; `stale` coloca `quote_age_days=10` nas rotas desses tickers. Exporte também as constantes de id (`T0013`, `T0023`, `EXT01`, ...) para os testes.

- [ ] **Step 2: Run to verify it fails** — `python -m unittest discover -s tests -p "test_rebalance_config.py" -v` → FAIL (`ModuleNotFoundError`).
- [ ] **Step 3: Implement `model.py`, `config.py` and `tests/rebalance_fixtures.py`** — `load` aplica `PROFILES[profile]` e depois `overrides` sobre os padrões, validando chaves e faixas (horizonte 1–30 anos, percentuais 0–100).
- [ ] **Step 4: Run to verify it passes** → OK.
- [ ] **Step 5: Commit** — `git commit -m "feat(rebalance): modelo de snapshot e configuração com perfis"`

---

### Task 2: Custos de rota e remessa

**Files:**
- Create: `aporte_brasil/portfolio/rebalance/costs.py`
- Test: `tests/test_rebalance_costs.py`

**Interfaces:**
- Consumes: `Route`, `Config`.
- Produces:
  - `trade_cost(route: Route, gross_cents: int, cfg: Config) -> int` (corretagem + emolumentos para `b3`/`bdr`; 0 para `direct`, `treasury`, `offer`)
  - `remittance_cost(amount_cents: int, platform: str, outbound: bool, first: bool, cfg: Config) -> int` (ida: IOF + spread + tarifa fixa se `first`; volta: só spread, sem IOF)
  - `COST_SOURCES: dict[str, dict]` com `title`, `url` e `checked` (data) de cada padrão

- [ ] **Step 1: Write the failing tests**

```python
def test_b3_fee(self): self.assertEqual(costs.trade_cost(route('b3'), 1_000_000, cfg), 300)          # 0,03%
def test_outbound_remittance(self):
    self.assertEqual(costs.remittance_cost(1_000_000, 'inter', True, True, cfg), 21_000)               # 1,1% + 1,0%
def test_inbound_no_iof(self): self.assertEqual(costs.remittance_cost(1_000_000, 'xp', False, False, cfg), 10_000)
def test_fixed_fee_only_first(self):
    c = config.load(overrides={'remittance_fixed_cents': {'inter': 500, 'xp': 0}})
    self.assertEqual(costs.remittance_cost(10_000, 'inter', True, True, c) - costs.remittance_cost(10_000, 'inter', True, False, c), 500)
def test_every_default_has_source(self):
    for k in ('iof', 'spread_inter', 'spread_xp', 'b3_fee'): self.assertTrue(costs.COST_SOURCES[k]['url'].startswith('https://'))
```

- [ ] **Step 2: Run to verify it fails.**
- [ ] **Step 3: Pesquisar e registrar as fontes** — tarifas e spread da Inter (Conta Global/investimentos nos EUA) e da XP (conta internacional), nas páginas oficiais de tarifas, e as tarifas de negociação/liquidação da B3. Se uma página oficial der um valor diferente de 1,0%/0,03%, atualize o padrão em `config.py` e o número esperado no teste. Para o IOF, use como fonte o Decreto 12.499/2025 (1,1% para remessa de investimento).
- [ ] **Step 4: Implement `costs.py`** — arredondamento `ROUND_HALF_UP` em centavos.
- [ ] **Step 5: Run to verify it passes** → OK.
- [ ] **Step 6: Commit** — `feat(rebalance): custos de rota e remessa com fontes`

---

### Task 3: IR na venda e livro fiscal

**Files:**
- Create: `aporte_brasil/portfolio/rebalance/taxes.py`
- Test: `tests/test_rebalance_taxes.py`

**Interfaces:**
- Consumes: `Asset`, `Position`, `Config`, `Snapshot` (campos fiscais).
- Produces:
  - `TaxLedger(month_sales_br_cents: int, month_gains_br_cents: int, carry_losses_cents: dict[str,int], foreign_year_net_cents: int)` (congelada) e `ledger_from(snapshot) -> TaxLedger`
  - `sale_tax(asset: Asset, position: Position, quantity: Decimal, price_cents: int, ledger: TaxLedger, cfg: Config) -> tuple[int, TaxLedger, dict]` (imposto em centavos, novo livro e explicação)
  - `CATEGORIES = {'Ação B3': 'br_common', 'BDR': 'br_common', 'ETF · renda variável': 'br_common', 'FII': 'fii', 'Ação estrangeira': 'foreign'}`; produtos de RF → 0 aqui (IR de RF fica em `returns.py` como taxa líquida)

Regras: ganho = quantidade × (preço − custo médio). `Ação B3`: se vendas do mês + esta venda ≤ R$ 20.000 → 0. Se esta venda **cruza** o limite → 15% × max(0, ganhos anteriores do mês + ganho atual − prejuízo acumulado). Se já estava acima → 15% sobre o ganho atual líquido de prejuízo. BDR/ETF: 15% sem isenção e não contam para os R$ 20 mil. FII: 20%, categoria própria. Estrangeira: imposto = 15% × max(0, líquido do ano depois) − 15% × max(0, líquido do ano antes). Prejuízo aumenta o `carry_losses_cents` da categoria (positivo = prejuízo a compensar).

- [ ] **Step 1: Write the failing tests**

```python
def test_br_stock_exempt_under_20k(self): self.assertEqual(sell('Ação B3', qty=100, price=15_000, avg=10_000, month_sales=0)[0], 0)
def test_crossing_20k_taxes_previous_gains(self):
    tax, _, why = sell('Ação B3', qty=100, price=15_000, avg=10_000, month_sales=1_900_000, month_gains=200_000)
    self.assertEqual(tax, 105_000)                     # 15% × (2.000 + 5.000) em R$
    self.assertTrue(why['crossed_exemption'])
def test_bdr_no_exemption(self): self.assertEqual(sell('BDR', qty=10, price=20_000, avg=10_000)[0], 15_000)
def test_loss_carry_reduces_tax(self): self.assertEqual(sell('BDR', qty=10, price=20_000, avg=10_000, carry={'br_common': 40_000})[0], 9_000)
def test_loss_sale_adds_carry(self): self.assertEqual(sell('BDR', qty=10, price=5_000, avg=10_000)[1].carry_losses_cents['br_common'], 50_000)
def test_foreign_annual_netting(self): self.assertEqual(sell('Ação estrangeira', qty=1, price=60_000, avg=50_000, foreign_year=-4_000)[0], 900)
def test_fii_20pct(self): self.assertEqual(sell('FII', qty=10, price=11_000, avg=10_000)[0], 2_000)
```

(`sell(...)` é um helper do teste que monta `Asset`/`Position`/`TaxLedger` via `rebalance_fixtures`.)

- [ ] **Step 2: Run to verify it fails.**
- [ ] **Step 3: Implement `taxes.py`.**
- [ ] **Step 4: Run to verify it passes.**
- [ ] **Step 5: Commit** — `feat(rebalance): IR na venda com isenção de 20 mil e compensação`

---

### Task 4: Retorno esperado com ajustadores encadeados

**Files:**
- Create: `aporte_brasil/portfolio/rebalance/returns.py`
- Test: `tests/test_rebalance_returns.py`

**Interfaces:**
- Consumes: `Asset`, `Snapshot`, `Config`.
- Produces:
  - `Adjuster` = `Callable[[Asset, Snapshot, Config], tuple[float, str]]` (p.p. já limitado ao teto e o rótulo)
  - `ADJUSTERS: tuple[Adjuster, ...] = (quality, discount, critical, bayes)`
  - `expected(asset, snapshot, cfg, scenario: str|None = None) -> dict` → `{'base': float|None, 'steps': [{'label': str, 'pp': float}], 'total': float|None}`. `scenario=None` = média ponderada por `snapshot.scenario_probs`; `'pessimistic'` = só o delta desse cenário.

Valores: premissa base = `fixed_rate_real` para RF/caixa; `rf_reference_real + premium_pp[...]` para national e fii; `international_real_usd + fx_drift_pp` para international; cripto → `None` (sem retorno, só meta). Qualidade: `(q−50)/50 × 2`, limitado a ±2; `None` → 0. Desconto: positivo → `min(d,30)/30 × 2`; negativo → `max(d,−50)/50 × 3` (negativo); `None` → 0. Crítico → −2. Bayesiano: `clip(bayes_pp, −1, 1)`. Cenário: `Σ p_s × scenario_pp[s]` (ausente = 0).

- [ ] **Step 1: Write the failing tests**

```python
def test_national_premium_and_caps(self):
    r = returns.expected(asset(asset_class='national', quality=100, discount=60, bayes_pp=5), snap, cfg)
    self.assertAlmostEqual(r['total'], 6.0 + 4 + 2 + 2 + 1)
def test_overvaluation_is_asymmetric(self):
    self.assertAlmostEqual(returns.expected(asset(asset_class='national', quality=50, discount=-50), snap, cfg)['total'], 7.0)
def test_critical_fail(self): ...  # −2 extra
def test_broad_etf_neutral(self): ...  # quality=None, discount=None → só a premissa
def test_crypto_has_no_return(self): self.assertIsNone(returns.expected(asset(asset_class='crypto'), snap, cfg)['total'])
def test_scenarios_mean_and_pessimistic(self):
    s = rebalance_fixtures.snapshot(scenario_probs={'base': .5, 'pessimistic': .25, 'optimistic': .25})
    a = asset(asset_class='national', scenario_pp={'pessimistic': -8, 'optimistic': 4})
    self.assertAlmostEqual(returns.expected(a, s, cfg)['total'], 10.0 - 1.0)
    self.assertAlmostEqual(returns.expected(a, s, cfg, 'pessimistic')['total'], 2.0)
def test_steps_explain_total(self): ...  # base + Σ steps == total
```

- [ ] **Step 2–4:** fail → implement → pass.
- [ ] **Step 5: Commit** — `feat(rebalance): retorno esperado com ajustadores limitados`

---

### Task 5: Estado da carteira, risco, termos e regras

**Files:**
- Create: `aporte_brasil/portfolio/rebalance/portfolio.py` (estado imutável e métricas)
- Create: `aporte_brasil/portfolio/rebalance/risk.py`
- Create: `aporte_brasil/portfolio/rebalance/objective.py`
- Create: `aporte_brasil/portfolio/rebalance/rules.py`
- Test: `tests/test_rebalance_objective.py`

**Interfaces:**
- Consumes: Tasks 1–4.
- Produces:
  - `portfolio.SimState(snapshot, holdings: dict[tuple[int,str,str|None], tuple[Decimal,int,date|None]], cash_cents: int, ledger: TaxLedger, remitted: dict[str,int], ops: tuple[Operation,...])`, `initial(snapshot, cash_cents) -> SimState`, `apply(state, op) -> SimState`, `value_by(state, key: str) -> dict[str,int]` com `key` ∈ `'asset'|'issuer'|'sector'|'class'|'region'|'risk'`, `total(state) -> int`
  - `risk.tier(asset, snapshot, cfg) -> str` ∈ `'low'|'medium'|'high'|'very_high'`. Base: Tesouro Selic/CDB/LCI/LCA pós → low; IPCA+/Pré, ETF amplo, FII de papel → medium; ação/BDR/direta, FII de tijolo → high; cripto, ETF setorial/temático → very_high. Sobe um nível se `quality < 50` ou se a volatilidade estiver acima do 3º quartil da classe no snapshot; nunca desce.
  - `objective.Term` (Protocol: `name: str`, `value(state, cfg) -> int`) e `TERMS = (ExpectedReturn(), ClassDeviation(), RegionDeviation(), Costs(), Taxes())`; `score(state, cfg, terms=TERMS) -> dict` → `{'total': int, 'terms': {name: int}}`
    - ExpectedReturn = Σ valor × r/100 × H (cripto conta 0)
    - ClassDeviation = −λ_class × total × Σ (desvio_pp/100)²
    - RegionDeviation = mesma fórmula, dentro de Internacional, só com região conhecida
    - Costs e Taxes = −Σ das operações
  - `objective.class_weights(state)`, `objective.region_weights(state)`, `objective.issuer_weights(state)` → `dict[str, float]` em % (região: só Internacional com região conhecida); `objective.warnings(state) -> list[str]` (ex.: "ETFXX11: exposição a conferir, fora da meta regional")
  - `rules.Rule` (Protocol: `name`, `hard: bool`, `violation(state, cfg) -> float`, em p.p. ou R$ acima do limite) e `RULES = (IssuerLimit(), SectorLimit(), ClassBand(), RiskBands(), MinHolding())`; `check(before, after, cfg, rules=RULES) -> list[dict]`: uma regra dura reprova se `violation(after) > violation(before) + 1e-9`; uma regra suave vira penalidade `cfg.soft_penalty_cents_per_pp × aumento` somada em `score`
  - Mudar `hard` por regra via `cfg.rule_modes: dict[str, 'hard'|'soft']`

- [ ] **Step 1: Write the failing tests**

```python
def test_risk_tier_upgrade_never_downgrade(self):
    self.assertEqual(risk.tier(asset(product='Ação B3', quality=40), snap, cfg), 'very_high')
    self.assertEqual(risk.tier(asset(product='Ação B3', quality=95, volatility=.05), snap, cfg), 'high')
def test_score_terms_sum(self):
    s = objective.score(portfolio.initial(snap, 0), cfg); self.assertEqual(s['total'], sum(s['terms'].values()))
def test_preexisting_violation_does_not_block_improvement(self):   # Review Focus 1
    before = state_with_issuer_weight(30)            # limite 20%
    self.assertEqual(rules.check(before, buy_other_issuer(before), cfg), [])
    self.assertEqual(rules.check(before, buy_same_issuer(before), cfg)[0]['rule'], 'IssuerLimit')
def test_issuer_shared_across_routes(self): ...      # EXT01 direct + bdr somam no mesmo emissor
def test_unknown_region_outside_regional_goal(self):   # Review Focus 5
    st = portfolio.initial(rebalance_fixtures.snapshot(), 0)
    self.assertNotIn('UNKNOWN', objective.region_weights(st))
    self.assertIn('a conferir', ' '.join(objective.warnings(st)))
def test_rule_mode_soft_becomes_penalty(self): ...
def test_min_holding_blocks_recent_sale(self): ...    # compra há 3 meses
```

- [ ] **Step 2–4:** fail → implement → pass.
- [ ] **Step 5: Commit** — `feat(rebalance): estado, faixas de risco, termos e regras componíveis`

---

### Task 6: Greedy de aporte e ranking

**Files:**
- Create: `aporte_brasil/portfolio/rebalance/search.py`
- Test: `tests/test_rebalance_greedy.py`

**Interfaces:**
- Consumes: Tasks 1–5.
- Produces:
  - `candidate_moves(state, cfg) -> list[tuple[Operation|None, str|None]]` (cada par asset/rota: a compra de um passo, ou `None` com o motivo do bloqueio). Bloqueios: cotação ausente ou com mais de 7 dias; câmbio ausente para `direct`; passo abaixo do mínimo por ativo; regra dura; ganho ≤ 0.
  - `greedy_buy(state, cfg, exclude_issuers: frozenset = frozenset()) -> tuple[SimState, list[dict]]` (estado final e ranking da primeira iteração: `ticker`, rota, ganho por real, bloqueio)
  - `fill_cash(state, cfg) -> SimState` (sobra → ativo `is_cash`, com `reason={'kind': 'caixa_sem_oportunidade'}`)

Algoritmo (não determinado pelos testes):

```
loop:
  scored = []
  for op in compras de um passo (B3: 1 unidade, ou unidades até o mínimo de R$ 500 na primeira compra do ativo; direct: R$ 100):
      custo = trade_cost + (remittance_cost se direct; first = plataforma ainda sem remessa)
      if custo + bruto > cash: skip
      after = apply(state, op); if check(state, after): skip
      g = score(after) − score(state)
      if g > 0: scored.append((g / (bruto + custo), op))
  if not scored: break
  state = apply(state, melhor)
```

Entre rotas do mesmo emissor, a de maior ganho por real vence naturalmente.

- [ ] **Step 1: Write the failing tests**

```python
def test_aporte_spends_and_respects_limits(self):
    st, ranking = search.greedy_buy(portfolio.initial(snap, 1_000_000), cfg)
    self.assertLessEqual(max(objective.issuer_weights(st).values()), snap.asset_limit_pct + 1e-9)
    self.assertLess(st.cash_cents, 50_000)
def test_cheaper_route_wins(self):   # EXT01: bdr vs direct com spread 3%
    st, _ = search.greedy_buy(portfolio.initial(snap_ext_only, 500_000), config.load(overrides={'spread_pct': {'inter': 3.0, 'xp': 3.0}}))
    self.assertEqual({o.route_key for o in st.ops if o.asset_id == EXT01}, {'bdr'})
def test_small_amount_goes_to_cash(self):            # Review Focus 4
    st = search.fill_cash(search.greedy_buy(portfolio.initial(snap_b3_only, 30_000), cfg)[0], cfg)
    self.assertEqual(st.ops[-1].reason['kind'], 'caixa_sem_oportunidade')
def test_stale_quote_and_missing_fx_blocked(self):    # Review Focus 3
    _, ranking = search.greedy_buy(portfolio.initial(rebalance_fixtures.snapshot(usd_brl=None, stale=['T0023']), 1_000_000), cfg)
    reasons = {r['ticker']: r['blocked'] for r in ranking}
    self.assertIn('Cotação', reasons['T0023']); self.assertIn('Câmbio', reasons['EXT01'])
def test_rf_wins_on_merit_when_rate_high(self): ...   # oferta CDB com taxa real 12% supera ações
def test_single_remittance_fixed_fee(self): ...       # tarifa fixa cobrada uma vez só
```

- [ ] **Step 2–4:** fail → implement → pass.
- [ ] **Step 5: Commit** — `feat(rebalance): greedy de aporte com ranking e caixa`

---

### Task 7: Troca local e os quatro modos

**Files:**
- Modify: `aporte_brasil/portfolio/rebalance/search.py`
- Test: `tests/test_rebalance_modes.py`

**Interfaces:**
- Consumes: Task 6.
- Produces:
  - `local_swap(state, cfg, max_iter: int = 50) -> SimState`
  - `run(snapshot, cfg, mode: str, amount_cents: int = 0, asset_id: int|None = None, quantity: Decimal|None = None, keep_cash: bool = False, allow_reallocation: bool = False) -> dict` com `mode` ∈ `'aporte'|'realocacao'|'venda_dirigida'|'resgate'`, devolvendo `{'state': SimState, 'ranking': list, 'swaps': list[dict], 'rejected_swaps': list[dict]}`

Troca local (não determinada pelos testes):

```
para cada iteração (até max_iter):
  para cada posição vendável A (quantidade > 0, comprada há ≥ 6 meses):
     vende um bloco ≈ R$ 1.000 (mín. 1 unidade; inteiro na B3) → IR via taxes.sale_tax; spread de volta se direct
     trial = greedy_buy(com o dinheiro da venda, exclude_issuers={A.issuer})
     se trial não comprou nada: rejeita ("sem destino", Q25)
     custo = Σ IR + custos das operações do trial; líquido = score(trial) − score(state); bruto = líquido + custo
     aceita se bruto ≥ 1,5 × custo e líquido ≥ R$ 200 e pessimista(trial) ≥ pessimista(state) − 2% do total
     equilíbrio_H = custo / (Δ retorno anual)
  aplica o melhor líquido/custo; desempate: venda isenta ou com prejuízo
  sem aceito: para
```

`pessimista(state)` = Σ valor × r_pessimista/100. Modos: `aporte` = greedy (+ `local_swap` se `allow_reallocation`) + `fill_cash`. `realocacao` = `local_swap` só. `venda_dirigida` = vende a quantidade pedida de `asset_id` (ignora `MinHolding` e a margem 1,5×, porque é ordem sua) e depois `greedy_buy` com o dinheiro, a menos que `keep_cash`. `resgate` = vende blocos escolhendo a menor perda de `score` por real líquido levantado até cobrir `amount_cents` líquido de IR; sem compras.

- [ ] **Step 1: Write the failing tests**

```python
def test_overvalued_low_quality_is_swapped_despite_tax(self):
    snap = rebalance_fixtures.snapshot(changes={'T0023': dict(discount=-50, critical_fail=True)})
    r = search.run(snap, config.load(overrides={'horizon_years': 10}), 'realocacao')
    self.assertTrue(any(o.side == 'sell' and o.asset_id == T0023 for o in r['state'].ops))
    self.assertTrue(all(s['gross'] >= 1.5 * s['cost'] and s['net'] >= 20_000 for s in r['swaps']))
def test_every_sale_has_destination(self):
    r = search.run(snap_all_capped, cfg, 'realocacao')
    self.assertFalse(any(o.side == 'sell' for o in r['state'].ops))
    self.assertEqual(r['rejected_swaps'][0]['reason'], 'sem destino')
def test_recent_purchase_not_sold(self): ...
def test_pessimistic_guard_blocks_bet(self): ...      # B só ganha no otimista
def test_prefers_exempt_sale(self): ...               # duas vendas equivalentes, uma dentro dos 20 mil
def test_directed_sale_reallocates_or_keeps_cash(self):
    r1 = search.run(snap, cfg, 'venda_dirigida', asset_id=EXT01, quantity=Decimal('2'))
    self.assertTrue(any(o.side == 'buy' for o in r1['state'].ops))
    r2 = search.run(snap, cfg, 'venda_dirigida', asset_id=EXT01, quantity=Decimal('2'), keep_cash=True)
    self.assertFalse(any(o.side == 'buy' for o in r2['state'].ops)); self.assertGreater(r2['state'].cash_cents, 0)
def test_withdraw_minimizes_tax(self): ...            # prefere vender a posição com prejuízo
def test_breakeven_horizon_reported(self): ...
```

- [ ] **Step 2–4:** fail → implement → pass.
- [ ] **Step 5: Commit** — `feat(rebalance): troca local e modos aporte, realocação, venda dirigida e resgate`

---

### Task 8: Relatório JSON e CLI local

**Files:**
- Create: `aporte_brasil/portfolio/rebalance/report.py`
- Create: `tools/rebalance_sim.py`
- Create: `tests/fixtures/rebalance_snapshot.json` (gerado de `rebalance_fixtures.snapshot()`, fictício)
- Test: `tests/test_rebalance_report.py`

**Interfaces:**
- Consumes: `search.run`, `objective`, `risk`, `returns`.
- Produces:
  - `report.build(snapshot, cfg, result, mode: str, profile: str) -> dict`. Schema `version: 1`, com as chaves `mode`, `profile`, `generated_at`, `premises`, `operations`, `considered`, `before`, `after`, `taxes`, `thesis_sales`, `cash`, `warnings`.
    - `operations`: em ordem, com `side`, `ticker`, `route`, `platform`, `quantity`, `gross`, `cost`, `tax`, `gain_net`, `breakeven_h`, `return_steps`, `terms_delta`.
    - `before`/`after`: `classes`, `regions`, `risk`, `expected_return_pct`, `total`, cada classe/região com `weight`, `target` e `band`.
    - `taxes`: `total`, `month_sales_br_after`, `exemption_limit`.
    - `thesis_sales`: ativos com desconto ≤ −20, crítico reprovado ou delta pessimista ≤ −5 p.p., com o motivo de não ter vendido.
    - `cash`: `amount`, `reason`.
  - `report.summary_text(rep: dict) -> str` (resumo do terminal)
  - CLI: `python tools/rebalance_sim.py --snapshot ARQ --mode aporte --amount 5000 [--profile padrao] [--asset-id N --quantity Q --keep-cash] [--allow-reallocation] [--out ARQ]`. Sem `--out`, grava em `private_storage.data_dir()/simulations/rebalance-AAAAMMDD-HHMMSS.json`.

- [ ] **Step 1: Write the failing tests**

```python
def test_report_schema_and_consistency(self):
    rep = build_from_fixture(mode='aporte', amount=1_000_000)
    self.assertEqual(rep['version'], 1)
    self.assertEqual(rep['after']['total'] - rep['before']['total'], 1_000_000 - rep['taxes']['total'] - sum(o['cost'] for o in rep['operations']))
    self.assertAlmostEqual(sum(c['weight'] for c in rep['after']['classes']), 100, places=6)
    json.dumps(rep)
def test_cli_writes_outside_repo(self):   # APORTE_DATA_DIR = tempdir; roda o CLI via subprocess com a fixture
    ...  # arquivo criado em tempdir/simulations/, código de saída 0, resumo contém 'Operações'
def test_fixture_is_fictitious(self):
    self.assertTrue(all(re.fullmatch(r'(T\d{4}|EXT\d{2}|ETF[A-Z]{2}\d{2}|FII\d{2}|TESOURO-SELIC|CDB\d{2})', a['ticker']) for a in json.load(open(FIXTURE))['assets']))
```

- [ ] **Step 2–4:** fail → implement → pass.
- [ ] **Step 5: Run** `python tools/check_git_safety.py` → sem achados. **Commit** — `feat(rebalance): relatório JSON e simulação pelo terminal`

---

### Task 9: Adaptador do app e endpoint

**Files:**
- Create: `aporte_brasil/portfolio/rebalance/adapter.py`
- Modify: `app.py` — rota POST ao lado de `/api/allocation/recommend` (~linha 2058)
- Test: `tests/test_rebalance_adapter.py`

**Interfaces:**
- Consumes: `app.state()`, `long_term.options`/`long_term.candidate` (padrão de `long_term.recommend`), `investment_exposure.metadata`, `investment_risk.history`, `portfolio_strategy.allocation`.
- Produces:
  - `adapter.snapshot_from_app(app, data: dict) -> Snapshot`. Mapeamentos:
    - `quality` = `row['quality']`; `discount` = `row['price']['reading']` em % (sinal da spec); `critical_fail` = falha em dívida/governança no `study`.
    - `bayes_pp` = `(row['ai']['score'] − 50)/50` se `row['ai']['applied']`, senão `None`.
    - `region` = `metadata['scope']` (`'UNKNOWN'` se ausente); `volatility` = desvio-padrão anualizado (√252) dos log-retornos de `investment_risk.history`; `product` pelo `asset_type`.
    - Rotas: B3 para ações/ETF/FII; `bdr` para BDR; `direct` com plataforma pela instituição da posição (Inter/XP).
  - `adapter.options(app, data) -> tuple[Config, dict]`, validando `mode`, `amount`, `asset_id`, `quantity`, `keep_cash`, `allow_reallocation`, `profile`. As metas regionais e o perfil vêm de `settings['rebalance']` (salvo localmente pelo app, fora do Git).
  - Endpoint `POST /api/allocation/rebalance-search` → `report.build(...)`

- [ ] **Step 1: Write the failing tests** — use o `LocalApp` de `tests/test_long_term.py` como base (mesmo padrão de carteira sintética).

```python
def test_snapshot_from_synthetic_app(self):
    s = adapter.snapshot_from_app(LocalApp(...), {'mode': 'aporte', 'amount': 1000})
    self.assertEqual({a.ticker for a in s.assets} >= {'T0013'}, True)
    self.assertTrue(all(a.asset_class in portfolio_strategy.CLASSES for a in s.assets))
def test_followed_asset_has_no_position(self): ...
def test_invalid_options(self): ...                    # modo desconhecido, venda dirigida sem asset_id → ValueError em português
def test_endpoint_returns_report(self): ...            # padrão de test_app.py para rotas POST
```

- [ ] **Step 2–4:** fail → implement → pass. Rode também a suíte inteira: `python -m unittest discover -s tests -p "test_*.py"` → OK.
- [ ] **Step 5: Commit** — `feat(rebalance): adaptador do estado do app e endpoint local`

---

### Task 10: Painel visual na aba Aportes

**Files:**
- Create: `static/rebalance.js`
- Modify: `app.py` — mapa de estáticos (~linha 1897): `'/rebalance.js': ('rebalance.js', 'application/javascript')`
- Modify: `static/index.html` — `<script src="/rebalance.js" defer></script>` após `long-term.js`; seção "Busca de aportes (simulação)" dentro de `data-view="long-term"` com formulário (modo, valor, perfil, ativo/quantidade, manter caixa, permitir realocação) e um botão "Importar JSON" que lê um relatório do CLI
- Modify: `static/style.css` — só as classes novas, prefixo `.rb-`
- Test: `tests/test_rebalance_ui.py` (seguir o padrão de `tests/test_buy_hold_ui.py`)

**Interfaces:**
- Consumes: o schema `version: 1` do Task 8 (endpoint ou arquivo importado).
- Produces: `renderRebalance(report)` com cinco SVGs inline usando as variáveis de cor de `themes.css`:
  1. barras antes × depois por classe, região e risco, com a meta e a banda;
  2. fluxo do dinheiro (vendas/aporte → compras), uma cor por rota;
  3. cascata do retorno esperado por operação (`return_steps`, depois −custos);
  4. ranking horizontal de `considered`, bloqueados em cinza com o motivo no `title`;
  5. custos/IR e uma barra de vendas do mês × R$ 20 mil.
  Abaixo: a tabela de operações, os candidatos a venda por tese, o caixa e o texto fixo "Simulação local com premissas suas; não é recomendação nem ordem."

- [ ] **Step 1: Write the failing tests**

```python
def test_assets_registered(self):
    self.assertIn('/rebalance.js', open('static/index.html', encoding='utf-8').read())
    # e a rota estática responde 200 (padrão test_buy_hold_ui)
def test_renders_all_sections_from_fixture_report(self): ...  # padrão de test_buy_hold_ui: os 5 ids de gráfico e o aviso presentes
def test_handles_empty_operations(self): ...                   # só caixa: gráficos vazios com mensagem, sem erro
```

- [ ] **Step 2–4:** fail → implement → pass. Confira no navegador, nos temas claro e escuro, abrindo o app com a fixture.
- [ ] **Step 5: Commit** — `feat(rebalance): painel visual da simulação na aba Aportes`

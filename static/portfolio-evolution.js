'use strict';

const previousPortfolio = portfolio;
const previousPortfolioTable = stockTable;
const previousPortfolioFixed = fixedTable;
const previousPortfolioRender = render;
const previousPortfolioBind = bindForms;
const portfolioFilters = {class: 'all', period: '1y', benchmark: '', chart: 'wealth'};
let portfolioObserver;
const portfolioPeriods = [['3m', '3 meses'], ['6m', '6 meses'], ['1y', '1 ano'], ['3y', '3 anos'], ['5y', '5 anos']];
const portfolioCharts = [['wealth', 'Patrimônio'], ['months', 'Aportes'], ['returns', 'Rentabilidade']];
const signedMoney = value => value > 0 ? '+' + money(value) : money(value);
const signedPct = value => value > 0 ? '+' + pct(value) : pct(value);
const gainClass = value => value == null || value === 0 ? '' : value > 0 ? 'positive' : 'negative';

function portfolioPosition(title, subtitle, balance, balanceNote, gain, basis, details) {
  return `<article class="portfolio-position">
    <div class="portfolio-position-name">${title}<small>${subtitle}</small></div>
    <div><small>Saldo</small><strong>${money(balance)}</strong><small>${balanceNote}</small></div>
    <div><small>Resultado em aberto</small><strong class="${gainClass(gain)}">${signedMoney(gain)}</strong>
      <small>${gain == null ? 'Dados insuficientes' : basis > 0 ? signedPct(gain / basis * 100) : 'Desde o registro'}</small></div>
    ${details}
  </article>`;
}

stockTable = function(assets, mode = 'watchlist') {
  if (mode !== 'portfolio') return previousPortfolioTable(assets, mode);
  return `<div class="portfolio-positions">${assets.map(a => portfolioPosition(
    button('detail', esc(a.ticker), 'ticker-btn', `data-id="${a.id}"`), esc(a.name), a.value,
    a.value_at_cost ? 'Avaliado pelo custo' : (age(a.snapshots.quote?.asof) > 7 ? 'Cotação de ' : '') + dt(a.snapshots.quote?.asof),
    a.gain, a.position.cost,
    `<details><summary>Detalhes da posição</summary><div class="portfolio-position-details">
      <div><small>Quantidade</small><b>${fmt(a.position.quantity, a.asset_type === 'crypto' ? 8 : 4)}</b></div>
      <div><small>Preço médio</small><b>${money(a.position.average)}</b></div>
      <div><small>Cotação</small><b>${money(a.metrics.price)}</b></div>
      <div><small>Setor</small><b>${esc(a.sector)}</b></div>
      <div><small>Peso nos ativos negociados</small><b>${pct(a.weight)}</b></div>
      <div><small>Evidência de qualidade</small>${qualityEvidenceMarkup(a, true)}${decisionSectorScore(a)}</div>
      <div><small>Preço de referência</small>${researchReference(a)}</div>
      <div><small>Fatores associados</small>${researchFactors(a)}</div>
      <div class="actions">${button('trade', 'Registrar operação', 'secondary', `data-id="${a.id}"`)}</div>
    </div></details>`)).join('')}</div>`;
};

fixedTable = function() {
  if (view !== 'portfolio') return previousPortfolioFixed();
  return `<div class="portfolio-positions">${S.fixed.map(f => {
    const ledger = f.metadata.bank_fixed || f.metadata.treasury;
    const atCost = ledger?.valuation === 'cost';
    return portfolioPosition(`<b>${esc(f.name)}</b>`, `${esc(f.type)} · ${esc(f.institution)}`, f.balance,
      `${dt(f.balance_date)} · ${atCost ? 'custo importado' : 'extrato'}`,
      f.invested_known && !atCost ? f.balance - f.invested : null, f.invested,
      `<details><summary>Detalhes da posição</summary><div class="portfolio-position-details">
        <div><small>${ledger ? 'Custo remanescente' : 'Capital líquido informado'}</small><b>${f.invested_known ? money(f.invested) : 'Não informado'}</b></div>
        ${f.issuer ? `<div><small>Emissor</small><b>${esc(f.issuer)}</b></div>` : ''}
        <div><small>Condições</small><b>${fixedCondition(f)}</b></div>
        ${f.maturity ? `<div><small>Vencimento</small><b>${dt(f.maturity)}</b></div>` : ''}
        ${f.liquidity ? `<div><small>Liquidez</small><b>${esc(f.liquidity)}</b></div>` : ''}
        <div class="actions">${button(f.type === 'Tesouro' ? 'tesouro-open' : 'fund-detail', 'Detalhes', 'secondary', `data-id="${f.id}"`)}
          ${button('fixed', 'Editar', 'secondary', `data-id="${f.id}"`)}</div></div></details>`);
  }).join('')}</div>`;
};

function portfolioEvolutionPanel() {
  const cfg = S.portfolio_evolution;
  const options = Object.entries(cfg.benchmarks).map(([key, ref]) => [key, ref.label]);
  return `<section class="panel portfolio-evolution" aria-labelledby="portfolio-evolution-title">
    <div class="panel-head"><h2 id="portfolio-evolution-title">Evolução da carteira</h2>
      <button type="button" class="button secondary" data-portfolio-refresh>Buscar históricos</button></div>
    <div class="portfolio-filters">
      ${select('class', 'Classe de ativo', [['all', 'Carteira toda'], ['listed', 'Ativos negociados'], ...Object.entries(S.allocation_classes)], portfolioFilters.class)}
      ${select('period', 'Período', portfolioPeriods, portfolioFilters.period)}
      ${select('benchmark', 'Comparar com', [...options, ['none', 'Sem índice']], portfolioFilters.benchmark || cfg.defaults[portfolioFilters.class])}
    </div>
    <div data-portfolio-metrics class="portfolio-metrics" aria-live="polite"></div>
    <div class="portfolio-chart-tabs" role="group" aria-label="Gráfico da carteira">
      ${portfolioCharts.map(([key, label]) => `<button type="button" class="button secondary" data-portfolio-chart="${key}" aria-pressed="${key === portfolioFilters.chart}">${label}</button>`).join('')}
    </div>
    <div class="portfolio-chart" data-portfolio-plot></div>
    <p data-portfolio-status class="form-hint" role="status"></p>
    <div data-portfolio-notes></div>
  </section>`;
}

portfolio = function() {
  const html = previousPortfolio();
  if (!S.portfolio_evolution) return html;
  return html.replace('<section class="panel">', portfolioEvolutionPanel() + '<section class="panel">')
    .replace('Resultados não incluem dividendos, impostos ou eventos societários.', 'O resultado em aberto compara o saldo com o custo informado, antes de tributos. Proventos registrados entram no gráfico de rentabilidade.');
};

function portfolioChartData(data) {
  const cfg = S.portfolio_evolution;
  if (portfolioFilters.chart === 'returns') {
    const ref = cfg.benchmarks[data.benchmark.key];
    const series = [['return', 'Carteira', 'main', signedPct]];
    if (data.benchmark.comparable) series.push(['benchmark', ref.label, 'reference', signedPct]);
    return {rows: data.returns, series, axis: 'percent', empty: 'Ainda faltam avaliações em datas diferentes para comparar o retorno.'};
  }
  if (portfolioFilters.chart === 'months') {
    return {rows: data.months.map(row => ({...row, date: row.month + '-01', sales: -row.sales})), bars: true, axis: 'money',
      series: [['buys', 'Compras e aplicações', 'main', money], ['sales', 'Vendas e resgates', 'reference', v => money(-v)],
        ['opening', 'Posição inicial', 'opening', money]], empty: 'Nenhuma compra, venda ou posição inicial registrada no período.'};
  }
  return {rows: data.wealth, series: [['value', 'Patrimônio acompanhado', 'main', money],
    ['capital', 'Capital líquido registrado', 'reference', money]], axis: 'money', empty: 'Registre uma operação ou um saldo para começar.'};
}

const portfolioAxisMoney = new Intl.NumberFormat('pt-BR', {notation: 'compact', maximumFractionDigits: 1});
const portfolioAxisDate = new Intl.DateTimeFormat('pt-BR', {month: 'short', year: '2-digit', timeZone: 'UTC'});
const graphicDate = date => portfolioAxisDate.format(new Date(date + 'T12:00:00Z'));

function portfolioChartGeometry({rows, series, bars}, width) {
  const values = rows.flatMap(row => series.map(([key]) => row[key])).filter(Number.isFinite);
  if (!values.length || (bars && values.every(v => v === 0))) return null;
  const h = 213, left = 63, right = width - 16, top = 12, bottom = h - 30;
  const times = rows.map(row => Date.parse(row.date));
  const low = Math.min(0, ...values), high = Math.max(0, ...values);
  const range = high - low || 1;
  const xAt = index => bars ? left + (index + .5) / rows.length * (right - left)
    : times.at(-1) === times[0] ? (left + right) / 2 : left + (times[index] - times[0]) / (times.at(-1) - times[0]) * (right - left);
  const yAt = value => bottom - (value - low) / range * (bottom - top);
  return {width, h, left, right, top, bottom, low, high, range, xAt, yAt};
}

function portfolioChartMarkup(chart, geometry) {
  const {rows, series, bars, axis} = chart;
  const {width, h, left, right, top, bottom, low, high, range, xAt, yAt} = geometry;
  const n = Math.min(rows.length, width < 450 ? 3 : 5);
  const ticks = Array.from({length: n}, (_, i) => n > 1 ? Math.round(i / (n - 1) * (rows.length - 1)) : 0);
  const yTicks = (range === 1 && high === low ? [0] : [low, (high + low) / 2, high]).map(v =>
    `<line x1="${left}" x2="${right}" y1="${yAt(v)}" y2="${yAt(v)}" class="portfolio-gridline"/><text x="${left - 7}" y="${yAt(v) + 4}" text-anchor="end">${esc(axis === 'percent' ? fmt(v, range < 2 ? 1 : 0) + '%' : 'R$ ' + portfolioAxisMoney.format(v))}</text>`);
  const xTicks = ticks.map((r, i) => {
    const label = rows.length === 1 || !bars && rows.length < 15 ? dt(rows[r].date).slice(0, 5) : graphicDate(rows[r].date);
    return `<text x="${xAt(r)}" y="${h - 9}" text-anchor="${i === 0 ? 'start' : i === n - 1 ? 'end' : 'middle'}">${esc(label)}</text>`;
  });
  const shapes = series.map(([key, , tone], lineIndex) => {
    if (bars) {
      const barWidth = Math.min(18, (right - left) * .26 / rows.length);
      return rows.map((row, i) => `<rect class="portfolio-fill-${tone}" x="${xAt(i) + (lineIndex - 1.5) * barWidth}" y="${Math.min(yAt(0), yAt(row[key]))}" width="${barWidth}" height="${Math.abs(yAt(0) - yAt(row[key]))}" rx="1"/>`).join('');
    }
    let visible = false;
    const path = rows.map((row, i) => {
      const command = visible ? 'L' : 'M';
      visible = Number.isFinite(row[key]);
      return visible ? `${command}${xAt(i)},${yAt(row[key])}` : '';
    }).join(' ');
    return `<path class="portfolio-stroke-${tone}" d="${path}"/>`;
  });
  return `<svg viewBox="0 0 ${width} ${h}" role="img" aria-label="${esc(portfolioCharts.find(([key]) => key === portfolioFilters.chart)[1])}">
    ${yTicks.join('')}${xTicks.join('')}${shapes.join('')}
    <line class="portfolio-chart-guide" data-guide x1="0" x2="0" y1="${top}" y2="${bottom}"/>
    ${bars ? '' : series.map(([, , tone]) => `<circle class="portfolio-fill-${tone}" data-marker="${tone}" r="4"/>`).join('')}
  </svg><label class="portfolio-chart-picker">${bars ? 'Mês no gráfico' : 'Data no gráfico'}<input type="range" min="0" max="${rows.length - 1}" value="${rows.length - 1}" ${rows.length === 1 ? 'disabled' : ''}></label>
  <div class="portfolio-chart-readout" data-chart-readout></div>`;
}

function drawPortfolioChart(panel, data) {
  const target = $('[data-portfolio-plot]', panel), chart = portfolioChartData(data);
  const width = Math.max(220, Math.round(target.clientWidth));
  const geometry = portfolioChartGeometry(chart, width);
  if (!geometry) {
    target.innerHTML = `<p class="chart-empty">${chart.empty}</p>`;
    return;
  }
  const field = $('input[type=range]', target), previous = field?.value;
  const max = field?.max;
  target.innerHTML = portfolioChartMarkup(chart, geometry);
  const slider = $('input[type=range]', target);
  if (!slider) return;
  const {rows, bars, series} = chart;
  if (previous != null && max === slider.max) slider.value = previous;
  const guide = $('[data-guide]', target);
  const draw = () => {
    const i = Number(slider.value), row = rows[i];
    const x = geometry.xAt(i);
    guide.setAttribute('x1', x); guide.setAttribute('x2', x);
    const label = bars ? graphicDate(row.date) : dt(row.date);
    slider.setAttribute('aria-valuetext', label);
    for (const [key, , tone] of series) {
      const marker = $(`[data-marker=${tone}]`, target);
      if (!marker) continue;
      marker.style.display = Number.isFinite(row[key]) ? '' : 'none';
      marker.setAttribute('cx', x); marker.setAttribute('cy', geometry.yAt(row[key]));
    }
    $('[data-chart-readout]', target).innerHTML = `<b>${esc(label)}</b>` + series.map(([key, name, tone, format]) =>
      `<span><i class="portfolio-swatch-${tone}"></i>${esc(name)} <strong>${format(row[key])}</strong></span>`).join('') +
      (bars && row.income ? `<span>Proventos registrados <strong>${money(row.income)}</strong></span>` : '');
  };
  slider.addEventListener('input', draw);
  draw();
}

function showPortfolioEvolution(panel, data) {
  const cfg = S.portfolio_evolution, summary = data.summary, ref = cfg.benchmarks[data.benchmark.key];
  const flows = data.months.reduce((sum, month) => sum + month.buys - month.sales, 0);
  const observed = data.wealth.slice().reverse().find(row => row.value != null);
  const metric = (label, value, detail, tone = '') => `<div><small>${label}</small><b class="${tone}">${value}</b><small>${detail}</small></div>`;
  const excess = summary?.benchmark == null ? null : summary.return - summary.benchmark;
  $('[data-portfolio-metrics]', panel).innerHTML =
    metric('Compras menos vendas', signedMoney(flows), 'Período selecionado') +
    metric('Patrimônio no histórico', money(observed?.value), observed ? dt(observed.date) : 'Sem avaliação completa') +
    metric('Ganho no período comparável', signedMoney(summary?.gain), summary ? `${dt(summary.start)} a ${dt(summary.date)}` : 'Histórico insuficiente', gainClass(summary?.gain)) +
    metric('Rentabilidade da carteira', signedPct(summary?.return), excess == null ? 'Ajustada pelos fluxos registrados'
      : `${excess > 0 ? '+' : ''}${fmt(excess)} p.p. vs. ${esc(ref.label)}`, gainClass(summary?.return));
  $('[data-portfolio-notes]', panel).innerHTML =
    (ref && !data.benchmark.available ? `<p class="form-hint">${esc(ref.label)} sem histórico carregado. Use “Buscar históricos” para comparar.</p>` : '') +
    (data.benchmark.available && !data.benchmark.comparable && summary ? `<p class="form-hint">${esc(ref.label)} sem datas em comum com o histórico da carteira neste período.</p>` : '') +
    (data.missing.length ? `<details class="portfolio-method"><summary>Histórico incompleto em ${data.missing.length} ${data.missing.length === 1 ? 'posição' : 'posições'}</summary>
      <p>${data.missing.map(esc).join(', ')}.</p><p>Busque cotações e atualize saldos pelo extrato para ampliar a cobertura. Lacunas ficam em branco.</p></details>` : '') +
    (data.capital_missing.length ? `<p class="form-hint">Capital incompleto no extrato de ${data.capital_missing.map(esc).join(', ')}.</p>` : '') +
    (data.split_missing.length ? `<p class="form-hint">Confira os desdobramentos ou grupamentos registrados de ${data.split_missing.map(esc).join(', ')}.</p>` : '') +
    `<details class="portfolio-method"><summary>Como os gráficos são calculados</summary>
      <p>Compras, aplicações, vendas e resgates usam os registros da classe selecionada. O capital líquido inclui posições iniciais pelo custo informado. Compras menos vendas exclui o saldo inicial. Movimentações entre classes aparecem em cada classe envolvida.</p>
      <p>O ganho em reais desconta os fluxos e soma os proventos registrados. A rentabilidade encadeia retornos diários a partir do primeiro fechamento comparável e usa a mesma janela do índice selecionado, quando disponível. O saldo líquido dos movimentos do dia entra no início do dia quando é positivo e sai no fim quando é negativo. Proventos usam a data de pagamento e os valores cadastrados.</p>
      <p>Os gráficos usam reais, a classificação atual dos ativos, cotações de fechamento e os saldos de extrato disponíveis. Valores entre extratos usam o último saldo informado, ajustado por compras e vendas conhecidas. ${data.statement_estimate ? 'Para saldos manuais, variações no capital informado estimam movimentos na data do extrato. ' : ''}Históricos de mercado via Yahoo Finance.</p>
      ${data.benchmark.available ? `<p>Referência com dados até ${dt(data.benchmark.asof)}. <a href="${esc(ref.url)}" target="_blank" rel="noreferrer">${esc(ref.label)} ↗</a></p>` : ''}
    </details>`;
  drawPortfolioChart(panel, data);
}

function bindPortfolioEvolution(panel) {
  let data, revision = 0, refreshing = false, lastWidth;
  const status = $('[data-portfolio-status]', panel), refresh = $('[data-portfolio-refresh]', panel);
  const tabs = $$('[data-portfolio-chart]', panel);
  const setChart = chart => {
    portfolioFilters.chart = chart;
    for (const tab of tabs) tab.setAttribute('aria-pressed', tab.dataset.portfolioChart === chart);
  };
  const read = async (message = '') => {
    const current = ++revision;
    status.textContent = 'Carregando evolução…';
    panel.setAttribute('aria-busy', 'true');
    const clear = ['[data-portfolio-metrics]', '[data-portfolio-plot]', '[data-portfolio-notes]'];
    data = null;
    for (const selector of clear) $(selector, panel).innerHTML = '';
    const params = new URLSearchParams({class: portfolioFilters.class, period: portfolioFilters.period,
      benchmark: portfolioFilters.benchmark || S.portfolio_evolution.defaults[portfolioFilters.class]});
    try {
      const result = await api('/api/portfolio/evolution?' + params);
      if (!panel.isConnected || revision !== current) return;
      data = result;
      showPortfolioEvolution(panel, data);
      status.textContent = message;
    } catch (error) {
      if (revision === current) status.textContent = error.message;
    } finally {
      if (revision === current) panel.setAttribute('aria-busy', 'false');
    }
  };
  panel.addEventListener('change', event => {
    const {name, value} = event.target;
    if (!['class', 'period', 'benchmark'].includes(name)) return;
    portfolioFilters[name] = value;
    if (name === 'class') {
      portfolioFilters.benchmark = '';
      $('[name=benchmark]', panel).value = S.portfolio_evolution.defaults[value];
    }
    if (name === 'benchmark') setChart('returns');
    read();
  });
  for (const tab of tabs) tab.addEventListener('click', () => {
    setChart(tab.dataset.portfolioChart);
    if (data) {
      $('[data-portfolio-plot]', panel).innerHTML = '';
      drawPortfolioChart(panel, data);
    }
  });
  refresh.addEventListener('click', async () => {
    if (refreshing) return;
    refreshing = refresh.disabled = true;
    refresh.textContent = 'Buscando históricos…';
    try {
      const result = await api('/api/portfolio/evolution/refresh', {class: portfolioFilters.class});
      if (panel.isConnected) await read(result.errors.length ? result.errors.join(' · ') : 'Históricos atualizados.');
    } catch (error) {
      status.textContent = error.message;
    } finally {
      refreshing = refresh.disabled = false;
      refresh.textContent = 'Atualizar históricos';
    }
  });
  if (typeof ResizeObserver === 'function') {
    portfolioObserver = new ResizeObserver(entries => {
      const width = Math.round(entries[0].contentRect.width);
      if (data && width > 0 && width !== lastWidth) drawPortfolioChart(panel, data);
      lastWidth = width;
    });
    portfolioObserver.observe($('[data-portfolio-plot]', panel));
  }
  read();
}

render = function() {
  portfolioObserver?.disconnect();
  previousPortfolioRender();
};

bindForms = function() {
  previousPortfolioBind();
  const panel = $('.portfolio-evolution');
  if (panel && !panel.dataset.bound) {
    panel.dataset.bound = 'true';
    bindPortfolioEvolution(panel);
  }
};

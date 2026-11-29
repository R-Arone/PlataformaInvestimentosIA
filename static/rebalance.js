'use strict';
// Painel "Busca de aportes (simulação)". rebalanceHTML(report) e puro (sem DOM) para rodar no node (R4).
(function () {
  const DISCLAIMER = 'Simulação local com premissas suas; não é recomendação nem ordem.';
  const SIDE = { buy: 'Compra', sell: 'Venda' };
  const MODE_LABEL = { aporte: 'Aporte', realocacao: 'Realocação', venda_dirigida: 'Venda dirigida', resgate: 'Resgate' };
  const RISK_LABEL = { low: 'Baixo', medium: 'Médio', high: 'Alto', very_high: 'Muito alto', high_plus_very_high: 'Alto + muito alto' };
  const REGION_LABEL = { US: 'EUA', GLOBAL: 'Global', EM: 'Emergentes' };
  const ROUTE_LABEL = { b3: 'B3', bdr: 'BDR', direct: 'Exterior direto', treasury: 'Tesouro', offer: 'Oferta RF' };
  const ROUTES = ['b3', 'bdr', 'direct', 'treasury', 'offer'];

  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const num = v => (typeof v === 'number' && isFinite(v) ? v : 0);
  const group = s => s.replace(/\B(?=(\d{3})+(?!\d))/g, '.');
  function brl(cents) {
    const c = Math.round(num(cents)), a = Math.abs(c);
    return (c < 0 ? '-' : '') + 'R$ ' + group(String(Math.floor(a / 100))) + ',' + String(a % 100).padStart(2, '0');
  }
  const pct = (v, d = 1) => num(v).toFixed(d).replace('.', ',') + '%';
  const pp = v => (num(v) > 0 ? '+' : '') + num(v).toFixed(2).replace('.', ',') + ' p.p.';
  const years = v => (v === null || v === undefined ? 'não se aplica' : num(v) < 0.1 ? 'menos de 0,1 ano' : num(v).toFixed(1).replace('.', ',') + ' anos');
  const qty = q => { const n = Number(q); return isFinite(n) ? String(+n.toFixed(6)).replace('.', ',') : String(q ?? ''); };
  const routeLabel = (r, p) => (ROUTE_LABEL[r] || r || '') + (p ? ' · ' + String(p).toUpperCase() : '');
  const routeIndex = r => { const i = ROUTES.indexOf(r); return i < 0 ? ROUTES.length : i; };
  const arr = v => (Array.isArray(v) ? v : []);
  const objs = v => arr(v).filter(x => x !== null && typeof x === 'object');
  const clip = (s, n) => (String(s).length > n ? String(s).slice(0, n - 1) + '…' : String(s));

  const svg = (id, w, h, label, body) =>
    `<svg id="${id}" class="rb-chart" viewBox="0 0 ${w} ${h}" role="img" aria-label="${esc(label)}" preserveAspectRatio="xMidYMid meet">${body}</svg>`;
  const empty = (id, label, msg) => svg(id, 720, 90, label, `<text x="360" y="48" text-anchor="middle" class="rb-t-muted">${esc(msg)}</text>`);

  // 1. Antes x depois por classe, regiao e risco, com meta e banda.
  function chartWeights(r) {
    const id = 'rb-chart-weights', label = 'Pesos antes e depois por classe, região e risco';
    const b = r.before || {}, a = r.after || {};
    // meta e banda so quando existem (R37: sem metas regionais a regiao nao pesa no objetivo)
    const goal = x => (x.target == null || x.band == null ? null : [num(x.target) - num(x.band), num(x.target) + num(x.band), num(x.target)]);
    const regions = objs(b.regions);
    const sections = [
      ['Classes', objs(b.classes), objs(a.classes), x => x.label || x.key, goal],
      [regions.length && regions.every(x => x.target == null) ? 'Regiões · sem metas regionais (não pesam no objetivo)' : 'Regiões', regions, objs(a.regions), x => REGION_LABEL[x.key] || x.key, goal],
      ['Risco', objs(b.risk), objs(a.risk), x => RISK_LABEL[x.key] || x.key, x => (x.min == null && x.max == null ? null : [x.min ?? 0, x.max ?? 100, null])],
    ];
    const X0 = 170, W = 520, ROW = 30, HEAD = 26;
    let y = 24, body = '';
    for (const [title, before, after, name, band] of sections) {
      if (!before.length) continue;
      body += `<text x="0" y="${y}" class="rb-t-head">${esc(title)}</text>`;
      y += HEAD - 8;
      before.forEach((row, i) => {
        const aft = after.find(x => x.key === row.key) || row, bd = band(row), wb = Math.max(0, Math.min(100, num(row.weight))), wa = Math.max(0, Math.min(100, num(aft.weight)));
        if (bd) {
          const lo = Math.max(0, bd[0]), hi = Math.min(100, bd[1]);
          body += `<rect x="${X0 + lo * W / 100}" y="${y - 2}" width="${Math.max(1, (hi - lo) * W / 100)}" height="${ROW - 4}" class="rb-band"><title>Banda ${pct(lo, 0)} a ${pct(hi, 0)}</title></rect>`;
          if (bd[2] !== null) body += `<line x1="${X0 + bd[2] * W / 100}" x2="${X0 + bd[2] * W / 100}" y1="${y - 4}" y2="${y + ROW - 2}" class="rb-target"><title>Meta ${pct(bd[2])}</title></line>`;
        }
        body += `<text x="${X0 - 8}" y="${y + 14}" text-anchor="end" class="rb-t">${esc(clip(name(row), 24))}</text>`;
        body += `<rect x="${X0}" y="${y}" width="${wb * W / 100}" height="9" class="rb-bar-before"><title>Antes: ${pct(wb)}</title></rect>`;
        body += `<rect x="${X0}" y="${y + 11}" width="${wa * W / 100}" height="9" class="rb-bar-after"><title>Depois: ${pct(wa)}</title></rect>`;
        body += `<text x="${X0 + W + 6}" y="${y + 9}" class="rb-t-small">${pct(wb)}</text><text x="${X0 + W + 6}" y="${y + 20}" class="rb-t-small rb-t-strong">${pct(wa)}</text>`;
        y += ROW;
      });
      y += 8;
    }
    if (!body) return empty(id, label, 'Sem dados da carteira.');
    body += `<g transform="translate(${X0},${y + 4})"><rect width="10" height="10" class="rb-bar-before"/><text x="14" y="9" class="rb-t-small">Antes</text><rect x="70" width="10" height="10" class="rb-bar-after"/><text x="84" y="9" class="rb-t-small">Depois</text><rect x="150" width="10" height="10" class="rb-band"/><text x="164" y="9" class="rb-t-small">Banda</text><line x1="226" x2="226" y1="-1" y2="11" class="rb-target"/><text x="232" y="9" class="rb-t-small">Meta</text></g>`;
    return svg(id, 740, y + 30, label, body);
  }

  // 2. Fluxo do dinheiro: vendas/aporte -> compras, uma cor por rota de compra.
  function chartFlow(r) {
    const id = 'rb-chart-flow', label = 'Fluxo do dinheiro: vendas e aporte para compras';
    const ops = objs(r.operations), buys = ops.filter(o => o.side === 'buy'), sells = ops.filter(o => o.side === 'sell');
    if (!buys.length && !sells.length) return empty(id, label, 'Sem fluxo: nenhuma operação.');
    const fresh = r.mode === 'aporte' ? num(r.inputs && r.inputs.amount_cents) : 0;
    const src = [...(fresh > 0 ? [{ name: 'Aporte novo', v: fresh }] : []), ...sells.map(o => ({ name: o.ticker, v: num(o.gross) }))];
    const dst = buys.map(o => ({ name: o.ticker, v: num(o.gross), route: o.route }));
    const S = src.reduce((t, x) => t + x.v, 0), B = dst.reduce((t, x) => t + x.v, 0), M = Math.max(S, B);
    if (!M) return empty(id, label, 'Sem fluxo: valores zerados.');
    // cada no tem altura minima (MINH) para que os rotulos nunca se sobreponham (espaco >= MINH + GAP)
    const GAP = 6, MINH = 28, L = 170, R = 560, NW = 12, k = 220 / M;
    let y = 10, body = '';
    src.forEach(n => { n.y = y; n.h = Math.max(MINH, n.v * k); n.off = 0; y += n.h + GAP; });
    const ySrc = y;
    y = 10;
    dst.forEach(n => { n.y = y; n.h = Math.max(MINH, n.v * k); n.off = 0; y += n.h + GAP; });
    const H = Math.max(ySrc, y);
    const colors = {};
    src.forEach(s => dst.forEach(d => {
      const f = s.v * d.v / M * k;
      if (f <= 0) return;
      const y1 = s.y + s.off, y2 = d.y + d.off, mid = (L + NW + R) / 2;
      s.off += f; d.off += f;
      body += `<path d="M${L + NW},${y1} C${mid},${y1} ${mid},${y2} ${R},${y2} L${R},${y2 + f} C${mid},${y2 + f} ${mid},${y1 + f} ${L + NW},${y1 + f} Z" class="rb-flow rb-f${routeIndex(d.route)}"><title>${esc(s.name)} → ${esc(d.name)}</title></path>`;
      colors[d.route] = 1;
    }));
    src.forEach(n => { body += `<rect x="${L}" y="${n.y}" width="${NW}" height="${n.h}" class="rb-node"/><text x="${L - 6}" y="${n.y + MINH / 2 - 2}" text-anchor="end" class="rb-t">${esc(clip(n.name, 22))}</text><text x="${L - 6}" y="${n.y + MINH / 2 + 11}" text-anchor="end" class="rb-t-small">${esc(brl(n.v))}</text>`; });
    dst.forEach(n => { body += `<rect x="${R}" y="${n.y}" width="${NW}" height="${n.h}" class="rb-node rb-f${routeIndex(n.route)}"/><text x="${R + NW + 6}" y="${n.y + MINH / 2 - 2}" class="rb-t rb-dst">${esc(clip(n.name, 22))}</text><text x="${R + NW + 6}" y="${n.y + MINH / 2 + 11}" class="rb-t-small">${esc(brl(n.v))}</text>`; });
    const lg = Object.keys(colors).sort((a, b) => routeIndex(a) - routeIndex(b));
    body += lg.map((rt, i) => `<g transform="translate(${L + i * 130},${H + 14})"><rect width="10" height="10" class="rb-f${routeIndex(rt)}"/><text x="14" y="9" class="rb-t-small">${esc(ROUTE_LABEL[rt] || rt)}</text></g>`).join('');
    return svg(id, 780, H + 44, label, body);
  }

  // 3. Cascata do retorno esperado (a.a.) por operacao: base + ajustes, menos custos.
  function chartWaterfall(r) {
    const id = 'rb-chart-waterfall', label = 'Cascata do retorno esperado por operação';
    const H = num(r.premises && r.premises.horizon_years) || 5;
    const all = objs(r.operations).filter(o => o.return_steps && Array.isArray(o.return_steps.steps));
    if (!all.length) return empty(id, label, 'Sem operações para decompor o retorno esperado.');
    const ops = [...all].sort((a, b) => num(b.gross) - num(a.gross)).slice(0, 8);
    const lanes = ops.map(o => {
      const rs = o.return_steps, g = num(o.gross) || 1, sign = o.side === 'sell' ? -1 : 1;
      const costPp = (num(o.cost) + num(o.tax)) / g * 100 / H;
      // venda: o retorno do ativo vendido sai da carteira (negativo), e os custos tambem pesam
      const segs = [{ n: 'Base', d: sign * num(rs.base), base: true }, ...objs(rs.steps).map(s => ({ n: s.label, d: sign * num(s.pp) })), { n: 'Custos e IR (÷ horizonte)', d: -costPp }];
      let cur = 0;
      segs.forEach(s => { s.from = s.base ? 0 : cur; s.to = s.from + s.d; cur = s.to; });
      return { o, segs, net: cur };
    });
    let lo = 0, hi = 1;
    lanes.forEach(l => l.segs.forEach(s => { lo = Math.min(lo, s.from, s.to); hi = Math.max(hi, s.from, s.to); }));
    const X0 = 190, W = 500, sx = v => X0 + (v - lo) / (hi - lo) * W, LINE = 13, MAXCH = 80;
    lanes.forEach(l => {
      const lines = [''];
      l.segs.map(s => s.n + ' ' + (s.base ? pct(s.d, 1) : pp(s.d))).forEach(t => {
        const cur = lines[lines.length - 1];
        if (cur && (cur + ' · ' + t).length > MAXCH) lines.push(t); else lines[lines.length - 1] = cur ? cur + ' · ' + t : t;
      });
      l.lines = lines;
    });
    let yy = 12;
    lanes.forEach(l => { l.y = yy; yy += 32 + LINE * l.lines.length; });
    const total = yy;
    let body = `<line x1="${sx(0)}" x2="${sx(0)}" y1="4" y2="${total - 6}" class="rb-axis"/>`;
    lanes.forEach(l => {
      const y = l.y;
      body += `<text x="${X0 - 8}" y="${y + 14}" text-anchor="end" class="rb-t">${esc(SIDE[l.o.side] || l.o.side)} ${esc(clip(l.o.ticker, 14))}</text>`;
      l.segs.forEach(s => {
        const x1 = sx(Math.min(s.from, s.to)), x2 = sx(Math.max(s.from, s.to));
        const cls = s.base ? 'rb-wf-base' : s.d >= 0 ? 'rb-wf-up' : 'rb-wf-down';
        body += `<rect x="${x1}" y="${y}" width="${Math.max(1.5, x2 - x1)}" height="18" class="${cls}"><title>${esc(s.n)}: ${s.base ? pct(s.d, 2) : pp(s.d)}</title></rect>`;
      });
      body += `<text x="${sx(Math.max(0, l.net)) + 6}" y="${y + 13}" class="rb-t-small rb-t-strong">${esc(pct(l.net, 2))} a.a.${l.o.side === 'sell' ? ' que deixa de render' : ''}</text>`;
      body += l.lines.map((t, j) => `<text x="${X0}" y="${y + 33 + j * LINE}" class="rb-t-small">${esc(t)}</text>`).join('');
    });
    const note = all.length > ops.length ? `Mostrando as ${ops.length} maiores de ${all.length} operações.` : '';
    body += `<text x="${X0}" y="${total + 10}" class="rb-t-small">${esc(note)}</text>`;
    return svg(id, 780, total + 24, label, body);
  }

  // 4. Ranking de candidatos; bloqueados em cinza com o motivo no title.
  function chartRanking(r) {
    const id = 'rb-chart-ranking', label = 'Ranking dos ativos considerados';
    const rows = objs(r.considered);
    const na = { realocacao: 'Não se aplica à realocação: as compras saem das trocas (veja Trocas aceitas).', resgate: 'Não se aplica ao resgate: não há compras.' };
    if (!rows.length && na[r.mode]) return empty(id, label, na[r.mode]);
    if (!rows.length && r.mode === 'venda_dirigida' && r.inputs && r.inputs.keep_cash) return empty(id, label, 'Não se aplica: o caixa da venda foi mantido.');
    if (!rows.length) return empty(id, label, 'Nenhum ativo foi considerado.');
    const ok = rows.filter(x => !x.blocked).sort((a, b) => num(b.gain_per_real) - num(a.gain_per_real));
    const shown = [...ok, ...rows.filter(x => x.blocked)].slice(0, 20);
    // colunas "Setor" (setor do candidato e seu peso atual) e "Correlação" (rho médio com o que você tem),
    // ambas independentes do tamanho do passo (D7); a variação dos termos em R$ fica no tooltip
    const max = Math.max(1e-9, ...ok.map(x => Math.abs(num(x.gain_per_real)))), X0 = 200, W = 240, ROW = 24, HEAD = 22;
    const C1 = 700, C2 = 830, BLK = 370;
    const sgn = c => (num(c) > 0 ? '+' : '') + brl(c);
    const dv = x => (x.diversification && typeof x.diversification === 'object' ? x.diversification : {});
    const sectorCell = x => (x.sector == null || x.sector === '' ? '—' : clip(x.sector, 16) + ' · ' + pct(x.sector_weight, 0));
    const fin = v => typeof v === 'number' && isFinite(v);
    // sem par com dado: 'ρ padrão' e o valor que o termo usa (média da classe ou o padrão, D10)
    const rhoCell = x => (fin(x.avg_rho) ? x.avg_rho.toFixed(2).replace('.', ',') : fin(x.rho_fallback) ? 'ρ padrão ' + x.rho_fallback.toFixed(2).replace('.', ',') : '—');
    let body = `<text x="${C1}" y="14" text-anchor="end" class="rb-t-head">Setor</text><text x="${C2}" y="14" text-anchor="end" class="rb-t-head">Correlação</text>`;
    shown.forEach((x, i) => {
      const y = HEAD + 8 + i * ROW, name = esc(clip(x.ticker, 14) + ' · ' + routeLabel(x.route, x.platform));
      const sc = sectorCell(x), rc = rhoCell(x), blank = sc === '—' && rc === '—';
      body += `<text x="${X0 - 8}" y="${y + 13}" text-anchor="end" class="rb-t">${name}</text>`;
      if (x.blocked) {
        // sem dado nas colunas: o motivo ocupa a largura toda
        const w = blank ? C2 - X0 : BLK, lim = blank ? 110 : 64;
        body += `<rect x="${X0}" y="${y}" width="${w}" height="16" class="rb-blocked"><title>${esc(x.ticker)} bloqueado: ${esc(x.blocked)}</title></rect><text x="${X0 + 6}" y="${y + 12}" class="rb-t-small">${esc(clip(x.blocked, lim))}</text>`;
      } else {
        const g = num(x.gain_per_real), w = Math.max(1.5, Math.abs(g) / max * W);
        body += `<rect x="${X0}" y="${y}" width="${w}" height="16" class="${g >= 0 ? 'rb-bar-after' : 'rb-wf-down'}"><title>${esc(x.ticker)}: ganho por real ${g.toFixed(3).replace('.', ',')}</title></rect><text x="${X0 + w + 6}" y="${y + 12}" class="rb-t-small">${g.toFixed(3).replace('.', ',')}</text>`;
      }
      if (!(x.blocked && blank)) {
        const d = dv(x), tip = `Neste passo: termo de setor ${sgn(d.sector)}, termo de correlação ${sgn(d.correlation)}`;
        body += `<text x="${C1}" y="${y + 12}" text-anchor="end" class="rb-t-small"><title>${esc(tip)}</title>${esc(sc)}</text><text x="${C2}" y="${y + 12}" text-anchor="end" class="rb-t-small"><title>${esc(tip)}</title>${esc(rc)}</text>`;
      }
    });
    const extra = rows.length > shown.length ? `Mostrando ${shown.length} de ${rows.length}.` : 'Ganho esperado por real investido; bloqueados em cinza.';
    body += `<text x="${X0}" y="${HEAD + shown.length * ROW + 26}" class="rb-t-small">${esc(extra)}</text><text x="${X0}" y="${HEAD + shown.length * ROW + 40}" class="rb-t-small">Setor: setor do ativo e quanto ele pesa hoje na carteira (— renda fixa e ETF amplo).</text><text x="${X0}" y="${HEAD + shown.length * ROW + 54}" class="rb-t-small">Correlação: média com seus ativos atuais, só pares com dado (— sem dado; 0 = independente, 1 = andam juntos).</text><text x="${X0}" y="${HEAD + shown.length * ROW + 68}" class="rb-t-small">ρ padrão: sem nenhum par com dado; vale a média dos pares conhecidos da classe (ou o valor padrão).</text>`;
    return svg(id, 840, HEAD + shown.length * ROW + 82, label, body);
  }

  // 5. Custos, IR e vendas do mes x isencao.
  function chartTaxes(r) {
    const id = 'rb-chart-taxes', label = 'Custos, IR e vendas do mês contra a isenção';
    const t = r.taxes || {}, costs = objs(r.operations).reduce((s, o) => s + num(o.cost), 0), tax = num(t.total);
    const sales = num(t.month_sales_br_after), lim = num(t.exemption_limit) || 2000000;
    const X0 = 190, W = 440, top = Math.max(1, costs, tax), sc = v => Math.max(0, v) / top * W;  // folga para o rótulo em R$
    let body = `<text x="${X0 - 8}" y="26" text-anchor="end" class="rb-t">IR total</text><rect x="${X0}" y="12" width="${Math.max(tax ? 1.5 : 0, sc(tax))}" height="18" class="rb-wf-down"><title>IR: ${esc(brl(tax))}</title></rect><text x="${X0 + sc(tax) + 6}" y="26" class="rb-t-small">${esc(brl(tax))}</text>`;
    body += `<text x="${X0 - 8}" y="58" text-anchor="end" class="rb-t"><title>Corretagem, IOF e spread</title>Custos</text><rect x="${X0}" y="44" width="${Math.max(costs ? 1.5 : 0, sc(costs))}" height="18" class="rb-wf-base"><title>Custos: ${esc(brl(costs))}</title></rect><text x="${X0 + sc(costs) + 6}" y="58" class="rb-t-small">${esc(brl(costs))}</text>`;
    const scale = Math.max(lim, sales) * 1.1, over = sales > lim;
    body += `<text x="${X0 - 8}" y="100" text-anchor="end" class="rb-t">Vendas B3 do mês × isenção</text><rect x="${X0}" y="86" width="${W}" height="18" class="rb-band"/><rect x="${X0}" y="86" width="${sales / scale * W}" height="18" class="${over ? 'rb-wf-down' : 'rb-bar-after'}"><title>Vendas no mês após a simulação: ${esc(brl(sales))}</title></rect>`;
    body += `<line x1="${X0 + lim / scale * W}" x2="${X0 + lim / scale * W}" y1="80" y2="110" class="rb-target"><title>Isenção ${esc(brl(lim))}</title></line><text x="${X0}" y="126" class="rb-t-small">${esc(brl(sales))} de ${esc(brl(lim))}${over ? ' · isenção ultrapassada' : ''}</text>`;
    return svg(id, 720, 140, label, body);
  }

  function opsTable(r) {
    const ops = objs(r.operations);
    if (!ops.length) return '<p class="rb-empty">Nenhuma operação nesta simulação.</p>';
    const rows = ops.map(o => {
      const im = o.reason && o.reason.imposto;
      const why = im ? `<small>${im.exempt ? 'Isento (vendas do mês abaixo do limite)' : 'Ganho ' + esc(brl(im.gain_cents)) + ', tributável ' + esc(brl(im.taxable_cents))}${im.crossed_exemption ? ' · cruza a isenção' : ''}</small>` : '';
      const td = o.terms_delta && typeof o.terms_delta === 'object' ? o.terms_delta : {};
      const ret = o.return_delta ?? td.ExpectedReturn, adj = o.targets_delta ?? (num(td.ClassDeviation) + num(td.RegionDeviation) + num(td.SectorConcentration) + num(td.CorrelationPenalty) + num(td.SoftRules));
      const pair = arr(o.swap).length ? '<small>troca: inclui a venda</small>' : '';
      return `<tr><td><span class="tag ${o.side === 'buy' ? 'good' : 'warn'}">${esc(SIDE[o.side] || o.side)}</span></td><td><b>${esc(o.ticker)}</b>${why}</td><td>${esc(routeLabel(o.route, o.platform))}<small>${esc(qty(o.quantity))} un.</small></td><td>${esc(brl(o.gross))}</td><td>${esc(brl(num(o.cost) + num(o.tax)))}<small>IR ${esc(brl(o.tax))}</small></td><td>${esc(brl(ret))}</td><td>${esc(brl(adj))}</td><td>${esc(brl(o.gain_net))}</td><td>${esc(years(o.breakeven_h))}${pair}</td></tr>`;
    }).join('');
    return `<div class="table-wrap"><table class="rb-table"><thead><tr><th>Lado</th><th>Ativo</th><th>Rota e quantidade</th><th>Valor</th><th>Custo + IR</th><th>Retorno esperado (R$ em H)</th><th>Ajuste de metas</th><th>Melhora no objetivo</th><th>Retorno do custo</th></tr></thead><tbody>${rows}</tbody></table></div><p class="form-hint">Melhora no objetivo = retorno esperado no horizonte + ajuste de metas (aproximação das metas de classe e região e diversificação por setor e correlação, em reais equivalentes) − custos − IR. Não é dinheiro a receber.</p>`;
  }

  function swapsBlock(r) {
    const sw = objs(r.swaps);
    if (!sw.length) return '';
    return `<h3 class="rb-sub">Trocas aceitas</h3><ul class="rb-list">${sw.map(s => {
      const to = [...new Set(objs(s.buys).map(b => b.ticker))].map(esc).join(', ') || 'caixa';
      return `<li>Vender ${esc(s.sell && s.sell.ticker)} (${esc(brl(s.sell && s.sell.gross))}, IR ${esc(brl(s.sell && s.sell.tax))}) para comprar ${to} · custo total ${esc(brl(s.cost))} · retorno esperado ${esc(brl(s.return_delta))} em H · ajuste de metas ${esc(brl(s.targets_delta))} · retorno do custo em ${esc(years(s.breakeven_h))}</li>`;
    }).join('')}</ul>`;
  }

  function thesisBlock(r) {
    const t = objs(r.thesis_sales);
    return `<h3 class="rb-sub">Candidatos a venda por tese</h3>` + (t.length
      ? `<ul class="rb-list">${t.map(x => `<li><b>${esc(x.ticker)}</b>: ${arr(x.triggers).map(esc).join(', ')} <small>(${esc(x.reason)})</small></li>`).join('')}</ul>`
      : '<p class="rb-empty">Nenhum ativo da carteira acionou gatilho de tese.</p>');
  }

  // Diversificação: correlação média, pares, grupos (com peso e teto), ativos sem dados e uso do limite de ativos.
  function diversificationBlock(r) {
    const d = r.diversification && typeof r.diversification === 'object' ? r.diversification : null;
    if (!d) return '';
    const c = d.mean_correlation && typeof d.mean_correlation === 'object' ? d.mean_correlation : {}, h = d.sector_hhi && typeof d.sector_hhi === 'object' ? d.sector_hhi : {};
    const rho = v => (typeof v === 'number' && isFinite(v) ? v.toFixed(2).replace('.', ',') : 'sem dados');
    const hhi = v => (typeof v === 'number' && isFinite(v) ? v.toFixed(3).replace('.', ',') : 'sem dados');
    const pairs = objs(d.top_pairs), groups = objs(d.clusters), miss = arr(d.missing);
    const kp = c.known_pct && typeof c.known_pct === 'object' ? c.known_pct.after : null;
    const known = typeof kp === 'number' && isFinite(kp) ? ` · ${esc(Math.round(kp))}% dos pares com dado` : '';
    const inp = r.inputs && typeof r.inputs === 'object' ? r.inputs : {};
    const lim = n => (num(n) > 0 ? esc(num(n)) : 'ilimitado');
    const capLine = r.mode === 'aporte' || (r.mode === 'venda_dirigida' && !inp.keep_cash)
      ? `<li>Ativos usados: <b>${esc(num(d.assets_bought))} de ${lim(d.max_assets)}</b> <small>(ativos diferentes comprados com o aporte)</small></li>` : '';
    const swapLine = r.mode === 'realocacao' || (r.mode === 'aporte' && inp.allow_reallocation)
      ? `<li>Ativos comprados nas trocas: <b>${esc(num(d.swap_assets_bought))} de ${lim(d.swap_max_assets)}</b> <small>(ativos diferentes comprados nas trocas, inclusive os que você já tinha)</small></li>` : '';
    const items = [
      `<li>Correlação média entre os ativos: <b>${esc(rho(c.before))} → ${esc(rho(c.after))}</b> <small>(0 = independentes, 1 = andam juntos; quanto menor, mais diversificado${known}; pares sem dado usam a média da classe ou o valor padrão)</small></li>`,
      `<li>Concentração por setor (HHI): <b>${esc(hhi(h.before))} → ${esc(hhi(h.after))}</b> <small>(1 = tudo num setor só)</small></li>`,
      capLine, swapLine,
      pairs.length ? `<li>Pares mais correlacionados: ${pairs.map(p => `<b>${esc(p.a)}</b> e <b>${esc(p.b)}</b> (${esc(rho(p.rho))})`).join('; ')}</li>` : '<li>Pares mais correlacionados: nenhum par com correlação conhecida na carteira.</li>',
      groups.length ? `<li>Grupos muito correlacionados: ${groups.map(g => `<b>${arr(g.tickers).map(esc).join(', ')}</b> ${esc(pct(g.weight))} da carteira (teto ${esc(pct(g.limit, 0))})`).join('; ')}<small>Os grupos se encadeiam: se A~B e B~C, A, B e C ficam no mesmo grupo.</small></li>` : '',
      miss.length ? `<li>Sem dados de correlação (usada a média da classe ou o valor padrão): ${miss.map(esc).join(', ')}</li>` : '',
    ].filter(Boolean);
    return `<h3 class="rb-sub">Diversificação</h3><ul class="rb-list rb-div">${items.join('')}</ul>`;
  }

  function cashBlock(r) {
    const c = r.cash || {};
    const extra = c.requested !== null && c.requested !== undefined ? ` · pedido ${esc(brl(c.requested))}` : '';
    return `<h3 class="rb-sub">Caixa</h3><p class="rb-cash"><b>${esc(brl(c.amount))}</b>${c.reason ? ' · ' + esc(c.reason) : ''}${extra}</p>`;
  }

  function sourcesBlock(r) {
    const p = r.premises && typeof r.premises === 'object' ? r.premises : {};
    const src = r.cost_sources && typeof r.cost_sources === 'object' ? Object.values(r.cost_sources).filter(x => x && typeof x === 'object') : [];
    const sp = p.spread_pct && typeof p.spread_pct === 'object' ? p.spread_pct : {};
    const line = `IOF na ida ${pct(p.iof_pct, 2)} · na volta ${pct(p.iof_inbound_pct, 2)} · spread Inter ${pct(sp.inter, 2)} · XP ${pct(sp.xp, 2)} · B3 ${pct(p.b3_fee_pct, 2)} por lado`;
    if (!src.length) return '';
    return `<details class="rb-sources"><summary>Fontes dos custos e premissas</summary><p class="form-hint">${esc(line)}</p><ul class="rb-list">${src.map(x => `<li><b>${esc(x.title)}</b><small>conferido em ${esc(x.checked)} · ${esc(x.url)}</small><small>${esc(x.note)}</small></li>`).join('')}</ul></details>`;
  }

  function summary(r) {
    const b = r.before || {}, a = r.after || {};
    return `<div class="rb-cards"><div class="rb-card"><span>Modo</span><b>${esc(MODE_LABEL[r.mode] || r.mode)}</b><small>perfil ${esc(r.profile)}</small></div><div class="rb-card"><span>Retorno esperado</span><b>${esc(pct(b.expected_return_pct, 2))} → ${esc(pct(a.expected_return_pct, 2))}</b><small>ao ano, antes → depois</small></div><div class="rb-card"><span>Patrimônio</span><b>${esc(brl(b.total))} → ${esc(brl(a.total))}</b><small>${r.mode === 'resgate' ? 'inclui o caixa levantado' : 'inclui o caixa'}</small></div><div class="rb-card"><span>IR e custos</span><b>${esc(brl(num(r.taxes && r.taxes.total) + objs(r.operations).reduce((s, o) => s + num(o.cost), 0)))}</b><small>estimativa</small></div></div>`;
  }

  // Campo "Máx. de ativos" (Task 4): "Do perfil" (nada enviado: vale o max_new_assets do perfil, 3 no
  // padrao), 1 a 10 e Ilimitado (0). D10: o painel so manda max_assets quando voce escolhe um numero.
  // valor lembrado so se for um inteiro de 0 a 10 escrito por extenso; qualquer outra coisa = do perfil (null)
  const parseMax = raw => (typeof raw === 'string' || typeof raw === 'number') && /^(10|[0-9])$/.test(String(raw)) ? Number(raw) : null;
  function maxAssetsField(raw) {
    const cur = parseMax(raw), sel = cur === null ? '' : String(cur);
    const list = [['', 'Do perfil']].concat([...Array(10)].map((_, i) => [String(i + 1), String(i + 1)]), [['0', 'Ilimitado']]);
    const opts = list.map(([v, t]) => `<option value="${esc(v)}"${v === sel ? ' selected' : ''}>${esc(t)}</option>`).join('');
    return `<div class="field"><label for="rb-max-assets">Máx. de ativos</label><select id="rb-max-assets" name="max_assets">${opts}</select><small class="form-hint">Quantos ativos diferentes a simulação pode comprar (reforçar um ativo já comprado nesta simulação não conta). "Do perfil" usa o valor do perfil (3 no padrão).</small></div>`;
  }

  // Corpo do pedido a partir dos campos do formulario (puro, testado no node). max_assets so vai quando
  // um numero foi escolhido (D10); "Do perfil" deixa valer o perfil, inclusive um perfil seu.
  function requestBody(d, keepCash, allowReallocation) {
    const body = { mode: d.mode, profile: String(d.profile || 'padrao').trim() || 'padrao', keep_cash: !!keepCash, allow_reallocation: !!allowReallocation };
    if (d.amount !== undefined && d.amount !== '') body.amount = Number(d.amount);
    if (d.asset_id) body.asset_id = Number(d.asset_id);
    if (d.quantity !== undefined && d.quantity !== '') body.quantity = Number(d.quantity);
    const targets = regionTargets({ US: d.region_US, GLOBAL: d.region_GLOBAL, EM: d.region_EM });
    if (targets) body.region_targets = targets;
    const max = parseMax(d.max_assets);
    if (max !== null) body.max_assets = max;
    return body;
  }

  // Metas regionais do formulario (R37): as tres preenchidas, ou todas vazias (sem metas -> null).
  function regionTargets(values) {
    const v = values || {}, keys = Object.keys(REGION_LABEL), raw = keys.map(k => String(v[k] ?? '').trim());
    if (raw.every(x => x === '')) return null;
    if (raw.some(x => x === '')) throw new Error('Preencha as três metas regionais (EUA, Global e Emergentes) ou deixe todas vazias.');
    const out = {};
    keys.forEach((k, i) => {
      const n = Number(raw[i].replace(',', '.'));
      if (!isFinite(n) || n < 0 || n > 100) throw new Error('Meta regional precisa ser um número de 0 a 100.');
      out[k] = n;
    });
    if (Math.abs(Object.values(out).reduce((t, x) => t + x, 0) - 100) > 1e-6) throw new Error('A soma das metas regionais deve ser 100%.');
    return out;
  }

  const INVALID = '<p class="rb-warn" role="alert">Relatório inválido ou de versão não suportada.</p>';
  function rebalanceHTML(report) {
    if (!report || typeof report !== 'object' || report.version !== 1) return INVALID;
    try { return renderReport(report); } catch (e) { return INVALID; }
  }

  function renderReport(r) {
    const warn = arr(r.warnings);
    return `<div class="rb-report">${summary(r)}`
      + (warn.length ? `<div class="rb-warn" role="note"><b>Avisos</b><ul>${warn.map(w => `<li>${esc(w)}</li>`).join('')}</ul></div>` : '')
      + `<h3 class="rb-sub">Pesos antes e depois</h3>${chartWeights(r)}`
      + `<h3 class="rb-sub">Fluxo do dinheiro</h3>${chartFlow(r)}`
      + `<h3 class="rb-sub">Retorno esperado por operação</h3>${chartWaterfall(r)}`
      + `<h3 class="rb-sub">Ranking dos candidatos</h3>${chartRanking(r)}`
      + `<h3 class="rb-sub">Custos, IR e isenção do mês</h3>${chartTaxes(r)}`
      + `<h3 class="rb-sub">Operações</h3>${opsTable(r)}${swapsBlock(r)}${thesisBlock(r)}${diversificationBlock(r)}${cashBlock(r)}${sourcesBlock(r)}`
      + `<p class="rb-disclaimer">${esc(DISCLAIMER)}</p></div>`;
  }

  // ---- ligacao com a pagina (so no navegador) ------------------------------------------------
  function wire() {
    let report = null, open = false, error = '';
    const w = window, q = s => document.querySelector(s);
    const options = (list, cur) => list.map(([v, t]) => `<option value="${esc(v)}"${v === cur ? ' selected' : ''}>${esc(t)}</option>`).join('');
    const STORE = 'rb-region-targets';
    const saved = () => { try { const v = JSON.parse(w.localStorage.getItem(STORE) || 'null'); return v && typeof v === 'object' ? v : {}; } catch (e) { return {}; } };
    const remember = t => { try { if (t) w.localStorage.setItem(STORE, JSON.stringify(t)); else w.localStorage.removeItem(STORE); } catch (e) { /* sem armazenamento local */ } };

    const MAX_STORE = 'rb-max-assets';
    const savedMax = () => { try { return parseMax(w.localStorage.getItem(MAX_STORE)); } catch (e) { return null; } };
    const rememberMax = n => { try { if (n === null) w.localStorage.removeItem(MAX_STORE); else w.localStorage.setItem(MAX_STORE, String(n)); } catch (e) { /* sem armazenamento local */ } };

    function panel() {
      const assets = (typeof S !== 'undefined' && S && S.assets ? S.assets : []).map(a => [String(a.id), a.ticker]);
      const rt = saved(), region = k => `<div class="field"><label for="rb-region-${k}">Meta ${esc(REGION_LABEL[k])} (% do internacional)</label><input id="rb-region-${k}" name="region_${k}" type="number" step="0.1" min="0" max="100" inputmode="decimal" value="${esc(typeof rt[k] === 'number' ? rt[k] : '')}"></div>`;
      return `<details class="panel rb-panel" id="rb-panel"${open ? ' open' : ''}><summary><b>Busca de aportes (simulação)</b></summary>
<p class="form-hint">Procura onde colocar o dinheiro novo (ou trocar posições) pesando retorno esperado, custos, IR e suas metas. Também lê um relatório gerado pelo comando <code>tools/rebalance_sim.py</code>.</p>
<form id="rb-form"><div class="form-grid">
<div class="field"><label for="rb-mode">Modo</label><select id="rb-mode" name="mode">${options(Object.entries(MODE_LABEL), 'aporte')}</select></div>
<div class="field"><label for="rb-amount">Valor (R$)</label><input id="rb-amount" name="amount" type="number" step="0.01" min="0" max="1000000000000" inputmode="decimal"></div>
<div class="field"><label for="rb-profile">Perfil</label><input id="rb-profile" name="profile" list="rb-profiles" value="padrao" maxlength="40" autocomplete="off"><datalist id="rb-profiles">${options([['padrao', 'Padrão'], ['conservador', 'Conservador']], '')}</datalist><small class="form-hint">padrao, conservador ou um perfil seu de profiles.json</small></div>
<div class="field"><label for="rb-asset">Ativo (venda dirigida)</label><select id="rb-asset" name="asset_id"><option value="">—</option>${options(assets, '')}</select></div>
<div class="field"><label for="rb-qty">Quantidade (venda dirigida)</label><input id="rb-qty" name="quantity" type="number" step="any" min="0" inputmode="decimal"></div>
<div class="field"><label class="check"><input type="checkbox" name="keep_cash">Manter o caixa da venda</label><label class="check"><input type="checkbox" name="allow_reallocation">Permitir realocação (vender para comprar)</label></div>
${Object.keys(REGION_LABEL).map(region).join('')}
${maxAssetsField(savedMax())}
</div><p class="form-hint">Metas regionais: as três somando 100%, lembradas neste navegador. Vazias, a região não pesa no objetivo.</p><div class="form-error" role="alert" id="rb-error"${error ? ' style="display:block"' : ''}>${esc(error)}</div>
<div class="actions"><button class="button" type="submit">Simular</button><button class="button secondary" type="button" id="rb-import">Importar JSON</button><button class="button secondary" type="button" id="rb-export" title="Baixa a carteira em JSON para usar com tools/rebalance_sim.py">Exportar snapshot</button><input type="file" id="rb-file" accept="application/json,.json" hidden></div></form>
<div id="rb-result" aria-live="polite">${report ? rebalanceHTML(report) : ''}</div></details>`;
    }

    function show(rep) { const html = rebalanceHTML(rep); if (html === INVALID) throw new Error('Relatório inválido ou de versão não suportada.'); report = rep; error = ''; const out = q('#rb-result'); if (out) out.innerHTML = html; const e = q('#rb-error'); if (e) e.style.display = 'none'; }
    function fail(msg) { error = msg; const e = q('#rb-error'); if (e) { e.textContent = msg; e.style.display = 'block'; } }

    function request(f) {
      const d = Object.fromEntries(new FormData(f));
      const body = requestBody(d, f.elements.keep_cash.checked, f.elements.allow_reallocation.checked);
      remember(body.region_targets || null);
      rememberMax(body.max_assets === undefined ? null : body.max_assets);
      return body;
    }

    // M11: snapshot da carteira em JSON para a CLI (fica no seu computador, sem criptografia)
    async function exportSnapshot(btn) {
      const f = q('#rb-form');
      let body;
      try { body = request(f); } catch (ex) { fail(ex.message); return; }
      btn.disabled = true;
      try {
        const out = await api('/api/allocation/rebalance-snapshot', body);
        const url = URL.createObjectURL(new Blob([JSON.stringify(out.snapshot, null, 2)], { type: 'application/json' }));
        const a = document.createElement('a');
        a.href = url; a.download = 'rebalance-snapshot.json'; document.body.appendChild(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      } catch (ex) { fail(ex.message); } finally { btn.disabled = false; }
    }

    async function submit(f) {
      let body;
      try { body = request(f); } catch (ex) { fail(ex.message); return; }
      const btn = f.querySelector('button[type=submit]');
      btn.disabled = true;
      try { show(await api('/api/allocation/rebalance-search', body)); } catch (ex) { fail(ex.message); } finally { btn.disabled = false; }
    }

    const prevView = w.longTermView;
    if (typeof prevView === 'function') w.longTermView = function () { return prevView.apply(this, arguments) + panel(); };
    document.addEventListener('toggle', e => { if (e.target.id === 'rb-panel') open = e.target.open; }, true);
    document.addEventListener('submit', e => { if (e.target.id === 'rb-form') { e.preventDefault(); submit(e.target); } });
    document.addEventListener('click', e => { if (e.target.id === 'rb-import') q('#rb-file').click(); if (e.target.id === 'rb-export') exportSnapshot(e.target); });
    document.addEventListener('change', async e => {
      if (e.target.id !== 'rb-file' || !e.target.files[0]) return;
      try {
        const rep = JSON.parse(await e.target.files[0].text());
        if (!rep || rep.version !== 1) throw new Error('Arquivo não é um relatório de simulação (versão 1).');
        show(rep);
      } catch (ex) { fail(ex instanceof SyntaxError ? 'O arquivo não é um JSON válido.' : ex.message); }
      e.target.value = '';
    });
  }

  if (typeof module !== 'undefined' && module.exports) module.exports = { rebalanceHTML, regionTargets, maxAssetsField, parseMax, requestBody };
  if (typeof window !== 'undefined' && typeof document !== 'undefined') wire();
})();

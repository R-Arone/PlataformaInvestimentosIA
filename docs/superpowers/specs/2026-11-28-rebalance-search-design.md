# Busca de aportes e realocação — desenho aprovado (28/11/2026)

Simulação local. Não envia ordens. Premissas de retorno são do usuário, não previsões; pesos e cortes não têm validação fora da amostra.

## Escopo
- Módulo novo `aporte_brasil/portfolio/rebalance/` que reaproveita as notas do `long_term.candidate()`, as metas de `portfolio_strategy`, `tax_rules` e `fixed_income`. O recomendador atual não muda.
- Universo: posições atuais + ativos seguidos (quantidade 0). RF: Tesouro (taxas públicas) + ofertas cadastradas. Nada entra automaticamente.

## Rotas e custos (padrões editáveis, com fonte e data)
- B3: corretagem 0 + emolumentos.
- BDR: custos da B3; IR 15% sem isenção.
- Exterior direto (Inter, XP): IOF 1,1% na remessa de investimento; spread de câmbio na ida e na volta; IR 15% anual (Lei 14.754). Uma remessa por plataforma e por simulação (custo fixo + %).
- Ações BR à vista: isenção quando as vendas do mês somam até R$ 20.000 (vendas já registradas + propostas). IR pelo custo médio. Prejuízo a compensar: campo manual na v1.
- O mesmo emissor disponível em várias rotas (ex.: NVDA direta e BDR) é escolhido pela rota mais barata e conta como um único emissor nos limites.

## Retorno esperado (% a.a. real)
- Premissa por classe: RF = taxa líquida real do título; ações BR = RF ref. + 4 p.p.; exterior = 5% real em USD + deriva cambial (0); FII = RF ref. + 2 p.p.; cripto = sem retorno (só meta).
- Ajustes encadeados, cada um com teto: qualidade ±2 p.p.; desconto até +2 p.p. (30% abaixo da referência) e até −3 p.p. (50% acima); −2 p.p. com critério crítico reprovado; bayesiano ±1 p.p.; cenários da IA = média ponderada, com o cenário pessimista como trava (não piorar a carteira além de 2% do patrimônio).

## Objetivo e regras (componíveis)
- Termos (valor em R$ + explicação): retorno em H, desvio das metas por classe, desvio por região dentro de Internacional, custos, IR.
- Regras, cada uma dura ou suave: metas por classe com banda ±5 p.p.; região dentro de Internacional (EUA/Global/Emergentes) pela exposição; limites por emissor e por setor; faixas de risco; sem venda de compras com menos de 6 meses.
- Emenda (R37, revisão final): a região dentro de Internacional é só termo suave (desvio no objetivo), sem regra de banda; `region_band_pp` é apenas a banda exibida. Sem metas regionais o termo vale 0 e o painel não mostra meta nem banda. As metas regionais vêm do painel (lembradas no navegador) ou do pedido.
- Risco: nível base pela classe (baixo/médio/alto/muito alto); sobe um nível se qualidade < 50% ou se a volatilidade estiver no quartil superior da classe; nunca desce. Faixas: baixo ≥ 20%; alto+muito alto entre 20% e 45%; muito alto ≤ 7%.
- Parâmetros em JSON com perfis nomeados, guardados fora do Git.

## Algoritmo
1. Greedy: a cada passo, a operação com maior ganho marginal líquido por real. Passo de 1 unidade na B3 (mínimo de R$ 500 por ativo) e de R$ 100 no exterior.
2. Troca local: pares vende A / compra B. Aceita se ganho bruto em H (5 anos) ≥ 1,5 × custo e ganho líquido ≥ R$ 200, e o cenário pessimista passa. Prefere vendas na isenção ou com prejuízo. Toda venda tem destino; a RF entra só por mérito.
- H de equilíbrio por troca na saída.
- Emenda (R38): a aceitação da troca usa a melhora do objetivo inteiro (retorno em H + ajuste de metas − custos − IR). O relatório separa "Retorno esperado (R$ em H)" e "Ajuste de metas"; a soma com custos e IR é a "Melhora no objetivo". O H de equilíbrio das operações de uma troca é o do par (inclui a venda).
- Emenda (R33): passo adaptativo max(R$ 100, caixa/50) no aporte (caixa/2 nas tentativas de troca) e teto de avaliações por simulação, com aviso quando atingido.

## Modos
1. Aporte de R$ X (realocação opcional junto). 2. Realocação. 3. Venda dirigida (ativo escolhido; dinheiro realocado, ou livre se pedido). 4. Resgate de R$ Y minimizando IR.
- Emenda (R35/R36): comprar renda fixa (inclusive o caixa em Tesouro Selic) ignora a idade do extrato; vender RF exige extrato de até 60 dias e liquidez diária (campo "liquidez" do app; Tesouro e título vencido contam como líquidos). O resgate de RF paga o IR do produto sobre o rendimento acumulado quando o capital aportado é conhecido; caso contrário, o relatório avisa que esse IR não foi incluído.

## Saída
- JSON: operações na ordem escolhida (rota, custo, ganho, H de equilíbrio, motivo por termo); ranking completo com bloqueios; antes × depois (classe, região, risco, retorno esperado); IR e vendas do mês × R$ 20 mil; candidatos a venda por tese não executados; caixa (Tesouro Selic, "falta de oportunidade").
- Resumo no terminal. Painel na aba Aportes do app, com SVG no estilo atual: antes × depois com metas/bandas; fluxo do dinheiro por rota; cascata do retorno esperado; ranking; custos/IR/limite de 20 mil.
- Testes com carteira fictícia. Somente local por enquanto.

## Adendo (29/11/2026): diversificação e limite de ativos
- Setor: além do limite duro por setor, penalidade suave de concentração (Σ peso² por setor), para preferir espalhar mesmo abaixo do teto. ETFs setoriais contam no setor deles; ETF amplo e RF ficam fora.
- Correlação: penalidade no objetivo (correlação ponderada entre pares da carteira) e regra de grupos (ativos com correlação ≥ 0,8 formam um grupo; grupo com teto de 25%). Janela de 1 ano de retornos diários em reais do histórico local, mínimo de 60 observações em comum; RF com correlação 0; ativo sem dados usa uma correlação padrão e gera aviso.
- Máximo de ativos por aporte: padrão 3, com opção ilimitada; conta ativos que recebem compra na simulação, não o caixa estacionado no Tesouro Selic. Editável no painel e no terminal.
- Exibição: no ranking (quanto cada candidato perde por setor e por correlação, e o bloqueio pelo limite de ativos) e no relatório (correlação média antes/depois, pares mais correlacionados, grupos, concentração setorial, ativos sem dados).

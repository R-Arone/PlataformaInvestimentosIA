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
- Risco: nível base pela classe (baixo/médio/alto/muito alto); sobe um nível se qualidade < 50% ou se a volatilidade estiver no quartil superior da classe; nunca desce. Faixas: baixo ≥ 20%; alto+muito alto entre 20% e 45%; muito alto ≤ 7%.
- Parâmetros em JSON com perfis nomeados, guardados fora do Git.

## Algoritmo
1. Greedy: a cada passo, a operação com maior ganho marginal líquido por real. Passo de 1 unidade na B3 (mínimo de R$ 500 por ativo) e de R$ 100 no exterior.
2. Troca local: pares vende A / compra B. Aceita se ganho bruto em H (5 anos) ≥ 1,5 × custo e ganho líquido ≥ R$ 200, e o cenário pessimista passa. Prefere vendas na isenção ou com prejuízo. Toda venda tem destino; a RF entra só por mérito.
- H de equilíbrio por troca na saída.

## Modos
1. Aporte de R$ X (realocação opcional junto). 2. Realocação. 3. Venda dirigida (ativo escolhido; dinheiro realocado, ou livre se pedido). 4. Resgate de R$ Y minimizando IR.

## Saída
- JSON: operações na ordem escolhida (rota, custo, ganho, H de equilíbrio, motivo por termo); ranking completo com bloqueios; antes × depois (classe, região, risco, retorno esperado); IR e vendas do mês × R$ 20 mil; candidatos a venda por tese não executados; caixa (Tesouro Selic, "falta de oportunidade").
- Resumo no terminal. Painel na aba Aportes do app, com SVG no estilo atual: antes × depois com metas/bandas; fluxo do dinheiro por rota; cascata do retorno esperado; ranking; custos/IR/limite de 20 mil.
- Testes com carteira fictícia. Somente local por enquanto.

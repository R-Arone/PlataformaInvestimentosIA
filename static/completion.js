'use strict';
const completionRenderBefore=render,completionChecklistBefore=buyHoldChecklist;
let completionTimer;
companyQualityFields.splice(companyQualityFields.findIndex(r=>r[0]==='founded')+1,0,['founded_year','Ano de fundação, quando dia/mês não estão documentados','year']);
buyHoldChecklist=function(a){
 const html=completionChecklistBefore(a);
 if(a.asset_type==='fii')return html;
 const t=document.createElement('template');t.innerHTML=html;
 const latest=S.ai.completion_batch?.rows?.find(row=>row.asset_id===a.id);
 $('.buy-hold-heading',t.content)?.insertAdjacentHTML('afterend',`<div class="completion-coverage">${qualityEvidenceMarkup(a)}</div><div class="actions">${button('completion-open','Completar dados faltantes','secondary',`data-id="${a.id}"`)}${a.company_research.completion?button('completion-review','Revisar pesquisa e fontes','secondary',`data-id="${a.id}"`):''}</div>${latest?`<div class="notice"><strong>Última consulta</strong>${completionWebSummary(latest)}<p>${latest.proposals} nova(s) proposta(s) para conferir.</p></div>`:''}`);
 const checks=a.company_research.study.groups.flatMap(g=>g.checks);
 $$('.buy-hold-item',t.content).forEach((el,i)=>{const c=checks[i];if(!c||c.status==='na')return;
  $('.buy-hold-item-title>div',el)?.insertAdjacentHTML('beforeend',`${(c.provenance||[]).map(p=>`<a class="completion-origin" href="${esc(p.source_url)}" target="_blank" rel="noreferrer">${esc(p.label)} ↗</a>`).join('')}${button('completion-manual',c.status==='unknown'?'Preencher com fonte':'Conferir / editar','text-button',`data-id="${a.id}" data-check-key="${esc(c.key)}"`)}`);
 });return t.innerHTML;
};
function completionTargets(a){
 const study=a.company_research.study, fields=a.company_research.missing_fields||[];
 const price=study.price_counts?.unknown||0;
 return `<p>${study.counts.unknown} critérios da empresa pendentes${price?` · ${price} de preço`:''}.</p>${fields.length?`<details><summary>${fields.length} campo(s) elegíveis para pesquisa na internet</summary><ul>${fields.map(f=>`<li>${esc(f.label)}</li>`).join('')}</ul></details>`:'<p class="form-hint">As pendências atuais dependem de fontes estruturadas ou conferência manual.</p>'}`;
}
function completionStart(a){
 const companies=S.assets.filter(x=>(['stock','foreign','global_stock'].includes(x.asset_type)||(x.asset_type==='bdr'&&x.bdr?.listing.symbol))),visible=typeof simpleAssets==='function'?simpleAssets().filter(x=>companies.includes(x)):companies;
 modal(a?'Completar dados · '+a.ticker:'Completar os dados das empresas',`<form id="completion-start-form"><p>O método consulta demonstrações públicas, histórico de dividendos e identificação. Registros manuais são preservados. A pesquisa com IA propõe informações interpretativas e indicadores com trecho, fonte e período; essas propostas só entram nos critérios após sua revisão.</p>${a?'':select('scope','Empresas',[['all','Toda a lista ('+companies.length+')'],['held','Somente as que tenho'],['visible','Empresas do filtro atual ('+visible.length+')']],'all')}<label class="check"><input type="checkbox" name="refresh_public" checked>Completar históricos com fontes públicas</label><label class="check"><input type="checkbox" name="use_ai" checked>Pesquisar os campos restantes com IA local, priorizando documentos oficiais</label><p class="form-hint">${S.ai.settings.search_ready?'A busca recebe somente nome, ticker e perguntas da empresa; quantidades e saldos não são enviados.':'A IA local pode ler documentos oficiais. Configure o buscador em Integrações para complementar as fontes.'} Balanços extensos podem levar alguns minutos. Falta de evidência continua como pendência, sem criar zeros ou respostas negativas.</p>${a?completionTargets(a)+button('completion-document','Analisar link ou PDF','secondary',`data-id="${a.id}"`):''}${footer('Buscar os dados faltantes')}</form>`);
 wireForm('#completion-start-form',async(d,f)=>{const selected=a?[a]:d.scope==='visible'?visible:companies.filter(x=>d.scope!=='held'||x.position.quantity>0);if(!selected.length)throw Error('Nenhuma empresa na seleção.');await completionRun(selected,{use_ai:f.elements.use_ai.checked,refresh_public:f.elements.refresh_public.checked});});
}
function completionInput(c,i){
 const key='value_'+i;
 if(c.kind==='metric')return numField(key,'Valor ('+(S.research.metrics[c.key]?.[1]||'unidade do indicador')+')',c.value,'required step="any"');
 if(typeof c.value==='boolean')return select(key,'Resposta proposta',[['true','Sim'],['false','Não']],String(c.value));
 if(c.key==='leadership')return numField('rank_'+i,'Colocação',c.value.rank,'required min="1" step="1"')+select('scope_'+i,'Âmbito',[['national','Nacional'],['global','Mundial']],c.value.scope)+field('metric_'+i,'Medida e mercado do ranking',c.value.metric,'text','required maxlength="300"');
 return c.key==='founded'?field(key,'Data da fundação',c.value,'date','required'):numField(key,'Ano documentado',c.value,'required min="1" step="1"');
}

function completionDocument(a){
 modal('Analisar documento · '+a.ticker,`<form id="completion-document-form"><p>Envie um link público ou um PDF relacionado a ${esc(a.ticker)}. A IA local procura trechos para os critérios pendentes. O app guarda as evidências da pesquisa para revisão.</p><div class="form-grid">${field('url','Link de uma página ou PDF','','url','maxlength="1500"')}<div class="field"><label for="completion-pdf">PDF com texto selecionável, até 5 MB</label><input id="completion-pdf" type="file" accept="application/pdf,.pdf"></div></div><div class="form-error" role="alert"></div>${footer('Analisar documento')}</form>`);
 wireForm('#completion-document-form',async(d,f)=>{
  const file=$('#completion-pdf',f).files[0],url=d.url.trim();
  if(Boolean(file)===Boolean(url))throw Error('Informe um link ou selecione um PDF.');
  let document={url};
  if(file){
   if(file.size>5_000_000||!file.name.toLowerCase().endsWith('.pdf'))throw Error('Selecione um PDF de até 5 MB.');
   const bytes=new Uint8Array(await file.arrayBuffer());let binary='';
   for(let i=0;i<bytes.length;i+=32768)binary+=String.fromCharCode(...bytes.subarray(i,i+32768));
   document={filename:file.name,pdf:btoa(binary)};
  }
  await completionRun([a],{use_ai:false,refresh_public:false,document});
 });
}
function completionReview(a){
 const r=a.company_research.completion;if(!r){toast('Ainda não há pesquisa salva desta empresa.');return;}
 const pending=r.candidates.filter(c=>c.status==='pending');
 modal('Revisar pesquisa · '+a.ticker,`<form id="completion-review-form"><p class="date-source">Modelo: ${esc(r.model)}</p><p>✦ marca uma sugestão extraída pela IA. Confira empresa, definição, período e unidade. Você pode editar valor e fundamento; a origem continuará identificada. As propostas não entram na nota enquanto não forem selecionadas e salvas.</p><label class="check"><input type="checkbox" id="completion-select-all">Conferi as sugestões abaixo e quero selecionar todas</label><div class="completion-grid">${pending.map((c,i)=>{const source=r.sources.find(s=>s.id===c.source_id);return `<article><span class="completion-origin pending">✦ Pesquisa IA · pendente de revisão</span><h3>${esc(c.kind==='fact'?companyQualityFields.find(f=>f[0]===c.key)?.[1]||c.key:S.research.metrics[c.key]?.[0]||c.key)}</h3><p>Referência: ${dt(c.asof)} · <a href="${esc(source.url)}" target="_blank" rel="noreferrer">${esc(source.title)} ↗</a></p><blockquote>${esc(c.quote)}</blockquote><div class="form-grid">${completionInput(c,i)}${textarea('note_'+i,'Fundamento e escopo',c.note,'required maxlength="1500" rows="3"')}</div><label class="check"><input type="checkbox" name="apply_${i}">Conferi esta informação e quero usá-la nos critérios</label></article>`;}).join('')||'<p>Sem propostas aguardando revisão. Dados não encontrados continuam pendentes; use Preencher com fonte para registrar informação conferida.</p>'}</div>${r.warnings.length?`<details><summary>Limitações e consultas pendentes (${r.warnings.length})</summary>${r.warnings.map(s=>`<p>${esc(s)}</p>`).join('')}</details>`:''}<details><summary>Fontes recebidas e histórico revisado</summary>${r.sources.map(s=>`<p><a href="${esc(s.url)}" target="_blank" rel="noreferrer">${esc(s.title)}</a> · ${s.kind==='page_read'?'página lida':s.kind==='search_excerpt'?'somente trecho de busca':'dado público estruturado'}</p>`).join('')}${r.candidates.filter(c=>c.status==='accepted').map(c=>`<p>✦ ${esc(c.key)} · ${c.origin==='ai_edited'?'editado por você':'pesquisa revisada'} · ${dt(c.asof)}</p>`).join('')}</details>${pending.length?footer('Salvar os itens selecionados'):''}</form>`);
 if(pending.length)wireForm('#completion-review-form',async(d,f)=>{const items=pending.flatMap((c,i)=>{if(!f.elements['apply_'+i].checked)return [];const raw=d['value_'+i],value=c.key==='leadership'?{rank:Number(d['rank_'+i]),scope:d['scope_'+i],metric:d['metric_'+i]}:typeof c.value==='boolean'?raw==='true':typeof c.value==='number'?Number(raw):raw;return [{id:c.id,value,note:d['note_'+i]}];});if(!items.length)throw Error('Selecione ao menos uma informação que você conferiu.');await api('/api/issuer/completion-review',{asset_id:a.id,items});$('#modal').close();await load();companyTabs.set(a.id,'company');detail(a.id);toast('Informações revisadas salvas; origem de pesquisa preservada.');});
}
function completionManual(a,key){
 const c=a.company_research.study.groups.flatMap(g=>g.checks).find(c=>c.key===key),fields=c?.completion_fields||[];
 if(fields.length){modal('Preencher com fonte · '+a.ticker,`<p>${esc(c.label)}</p><p>${esc(c.detail)}</p><div class="actions">${fields.map(f=>button(f.kind==='fact'?'completion-fact':'completion-metric',esc(f.label),'secondary',`data-id="${a.id}" data-field="${esc(f.key)}"`)).join('')}</div><p class="form-hint">Informe somente o que estiver documentado, com data e fonte. Campos sem comprovação permanecem pendentes.</p>`);return;}
 if(/roe5|debt5/.test(key)){companyQualityHistoryForm(a);return;}
 if(/tag_along/.test(key)){companyGovernanceForm(a);return;}
 if(/dividend/i.test(key)){companyDividendsForm(a);return;}
 if(/trimestre/i.test(c?.label||'')){companyQuartersForm(a);return;}
 companyStatementsForm(a);
}
function completionWebSummary(row){
 const web=row.web;
 if(!web)return '';
 if(web.status==='not_requested')return `<p>Consulta feita apenas com fontes públicas diretas.${S.ai.settings?.search_ready===false?' Configure o provedor em Integrações para habilitar a busca web.':''}</p>`;
 if(web.status==='no_fields')return '<p>Busca web dispensada. Nenhum campo restante podia ser preenchido por esse tipo de busca.</p>';
 const reason={search_failed:'A busca não retornou fontes utilizáveis.',links_only:'Foram encontrados links, mas nenhuma página pôde ser lida.',model_failed:'As páginas foram lidas, mas o modelo local não concluiu a extração.',no_evidence:'O modelo local leu as fontes, sem encontrar evidência que atendesse aos critérios.',proposals:'Há sugestões novas para revisar.'};
 if(web.provider==='Documento informado'||web.provider==='Documentos oficiais'){
  const detail=web.status==='search_failed'?'O documento não pôde ser lido.':reason[web.status]||'';
  return `<p>${esc(web.provider)} · ${web.pages_read} trecho(s) lido(s).</p>${detail?`<p class="form-hint">${esc(detail)}</p>`:''}`;
 }
 const attempts=web.attempted==null?'':` · ${web.attempted} consulta(s) tentada(s)`;
 const official=web.official_pages?`<p>${web.official_pages} trecho(s) lido(s) de documentos oficiais.</p>`:'';
 return `${official}<p>${esc(web.provider||'Busca web')}${attempts} · ${web.sources} fonte(s) encontrada(s) · ${web.pages_read} página(s) lida(s).</p>${reason[web.status]?`<p class="form-hint">${reason[web.status]}</p>`:''}`;
}

async function completionRun(rows, options){
 if(S.ai.job.running)throw Error('Uma pesquisa está em andamento; aguarde a conclusão.');
 const scope=S.csrf;
 const started=await api('/api/issuer/complete',{asset_ids:rows.map(x=>x.id),...options});
 S.ai.job=started;
 const title=rows.length===1?rows[0].ticker:`${rows.length} empresas`;
 modal('Buscando dados · '+title,`<p id="completion-progress" role="status">${options.document?'Analisando o documento com a IA local.':options.use_ai?'Consultando fontes públicas e pesquisa complementar.':'Consulta iniciada com fontes públicas.'}</p><p>Você pode fechar esta janela. O resultado fica em Preenchimento de dados.</p>`);
 const node=$('#completion-progress');
 render();
 async function poll(){
  if(!S||S.csrf!==scope)return;
  try{
   const job=await api('/api/ai/job');
   S.ai.job=job;
   if(job.id!==started.id)return;
   if(node.isConnected)node.textContent=job.error||job.progress;
   if(job.running){completionTimer=setTimeout(poll,1800);return;}
   await load(false);
   longTermPlan=null;
   render();
   if(node.isConnected&&$('#modal').open){
    const batch=S.ai.completion_batch;
    modal('Resultado do preenchimento',`${job.error?`<p class="notice warn">${esc(job.error)}</p>`:''}${(batch?.rows||[]).map(r=>`<article><h3>${esc(r.ticker)}</h3><p>Perguntas pendentes ${r.before??'—'} → ${r.after??'—'} · ${r.proposals} nova(s) proposta(s) para revisar</p>${completionWebSummary(r)}${button('completion-review','Ver sugestões e fontes','secondary',`data-id="${r.asset_id}"`)}${button('detail','Ver critérios','secondary',`data-id="${r.asset_id}"`)}${r.warnings.length?`<details ${r.web?.status==='search_failed'||r.web?.status==='model_failed'?'open':''}><summary>Detalhes e fontes com pendências</summary>${r.warnings.map(x=>`<p>${esc(x)}</p>`).join('')}</details>`:''}</article>`).join('')}`);
   }
   toast(job.error||'Consulta encerrada. Veja fontes e propostas em Preenchimento de dados.');
  }catch(ex){if(node.isConnected)node.textContent=ex.message;}
 }
 clearTimeout(completionTimer);
 completionTimer=setTimeout(poll,600);
}
function completionBatch(){const b=S.ai.completion_batch;if(!b)return '';return `<details class="panel"><summary>Preenchimento de dados · ${b.rows.length} empresa(s) consultada(s)</summary><p>${b.running?'Consulta em andamento':'Consulta encerrada; confira a cobertura'}</p>${b.rows.map(r=>`<article><b>${esc(r.ticker)}</b><p>Pendências: ${r.before??'—'} → ${r.after??'—'} · ${r.proposals} proposta(s) para revisão</p>${completionWebSummary(r)}${button('completion-review','Ver pesquisa e fontes','secondary',`data-id="${r.asset_id}"`)}${r.warnings.length?`<details><summary>Consultas com pendências (${r.warnings.length})</summary>${r.warnings.map(s=>`<p>${esc(s)}</p>`).join('')}</details>`:''}</article>`).join('')}</details>`;}
render=function(){completionRenderBefore();if(!S||document.body.classList.contains('vault-locked'))return;
 if(['watchlist','portfolio'].includes(view)){
  $('.page-heading .actions')?.insertAdjacentHTML('beforeend',button('completion-open','Completar dados das empresas','secondary',`data-phone-analysis ${S.ai.job.running?'disabled':''}`));
  placeAnalysisActions();
 }
 if(['watchlist','portfolio','long-term'].includes(view))$('#task-navigation')?.insertAdjacentHTML('afterend',completionBatch());
};
document.addEventListener('click',e=>{const b=e.target.closest('[data-action]');if(!b||!b.dataset.action.startsWith('completion-'))return;const a=assetById(b.dataset.id);try{
 switch(b.dataset.action){case 'completion-open':completionStart(a);break;case 'completion-review':if(a)completionReview(a);break;case 'completion-document':if(a)completionDocument(a);break;case 'completion-manual':if(a)completionManual(a,b.dataset.checkKey);break;
 case 'completion-fact':companyQualityFactsForm(a);$('#company-quality-facts-form [name=fact_key]').value=b.dataset.field;$('#company-quality-facts-form [name=fact_key]').dispatchEvent(new Event('change'));break;case 'completion-metric':metricEntry(a.id,b.dataset.field);break;}
}catch(ex){toast(ex.message);}});

document.addEventListener('change',e=>{if(e.target.id==='completion-select-all')for(const c of $$('#completion-review-form input[name^=apply_]'))c.checked=e.target.checked;});

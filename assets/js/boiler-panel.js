/* Praca kotła: tylko odczyt. Dane z /api/thermoflow/v1/boiler/* (za Cloudflare Access), nic nie zapisuje. */
(function(){
  'use strict';
  const root=document.getElementById('boilerPanel');
  if(!root)return;
  const $=id=>document.getElementById(id);
  const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const num=(value,digits=1)=>value==null||!Number.isFinite(Number(value))?'—':Number(value).toLocaleString('pl-PL',{minimumFractionDigits:digits,maximumFractionDigits:digits});
  const when=sec=>new Date(sec*1000).toLocaleString('pl-PL',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'});
  const dayLabel=iso=>new Date(iso+'T12:00:00').toLocaleDateString('pl-PL',{weekday:'short',day:'2-digit',month:'2-digit'});
  const VERDICT={'poprawa':'good','pogorszenie':'bad','bez wyraźnej zmiany':'neutral','zmiana (kierunek bez oceny)':'neutral','za mało danych do oceny':'muted'};
  let regime=null, changes=[], loading=false, loadedOnce=false, openCompare=null;

  function setStatus(text,tone){const el=$('boilerStatus');el.textContent=text;el.className='badge '+tone;}
  async function getJson(path){
    const response=await window.ThermoFlowApi.get(path);
    const type=response.headers.get('Content-Type')||'';
    if(!response.ok||!type.includes('json'))throw new Error(response.ok?'access':'http '+response.status);
    return response.json();
  }
  function failure(error){
    const needsLogin=error&&(error.message==='access'||error instanceof TypeError);
    setStatus(needsLogin?'WYMAGA LOGOWANIA':'BŁĄD ODCZYTU','warn');
    $('boilerSummary').innerHTML='<p class="overview-muted">'+(needsLogin?'Ten panel działa po zalogowaniu przez Cloudflare Access (jednorazowy kod na e-mail). Odśwież stronę po zalogowaniu.':'Nie udało się pobrać danych. Spróbuj ponownie za chwilę.')+'</p>';
    $('boilerDays').innerHTML='';$('boilerChanges').innerHTML='';
  }
  function renderSummary(){
    const w=regime.last_7_days||{};
    $('boilerSummary').innerHTML=[
      ['Rozpalenia na dobę',num(w.ignitions_per_day)],
      ['Stopień do 9 kW w pracy',w.stage_le9_pct==null?'—':num(w.stage_le9_pct,0)+'%'],
      ['CO poniżej 66 °C',w.co_below_66_pct==null?'—':num(w.co_below_66_pct,0)+'%'],
      ['Powrót poniżej 55 °C',w.return_below_55_min_per_day==null?'—':num(w.return_below_55_min_per_day,0)+' min/dobę'],
      ['Spaliny p95 / maks.',w.flue_p95_c==null?'—':num(w.flue_p95_c,0)+' / '+num(w.flue_max_c,0)+' °C']
    ].map(([k,v])=>'<div class="overview-metric"><span>'+esc(k)+'</span><strong>'+esc(v)+'</strong></div>').join('');
  }
  function changesByDay(){
    const map=new Map();
    changes.forEach(change=>{const key=change.changed_at_iso.slice(0,10);(map.get(key)||map.set(key,[]).get(key)).push(change);});
    return map;
  }
  function renderDays(){
    const days=[...(regime.days||[])].reverse(), marks=changesByDay();
    if(!days.length){$('boilerDays').innerHTML='<p class="overview-muted">Brak zapisanych pełnych dób telemetrii.</p>';return;}
    const rows=days.map(d=>{
      const flags=marks.get(d.day)||[];
      const flag=flags.length?'<span class="boiler-flag" title="'+esc(flags.map(c=>c.parameter+': '+(c.old||'?')+' → '+(c.new||'?')).join('\n'))+'">⚑ '+flags.length+'</span>':'';
      return '<tr'+(d.partial?' class="partial"':'')+'><th scope="row">'+esc(dayLabel(d.day))+(d.partial?' <small>(niepełna)</small>':'')+' '+flag+'</th>'+
        '<td>'+num(d.outdoor_mean_c)+'</td><td>'+num(d.ignitions_per_day,0)+'</td><td>'+num(d.co_below_66_pct,0)+'%</td>'+
        '<td>'+num(d.return_below_55_min_per_day,0)+'</td><td>'+num(d.stage_le9_pct,0)+'%</td><td>'+num(d.flue_p95_c,0)+'</td></tr>';
    }).join('');
    $('boilerDays').innerHTML='<table class="boiler-table"><thead><tr><th>Doba</th><th>Zewn. °C</th><th>Rozpalenia</th><th>CO&lt;66</th><th>Powrót&lt;55 min</th><th>≤9 kW</th><th>Spaliny p95</th></tr></thead><tbody>'+rows+'</tbody></table>';
  }
  function renderChanges(){
    if(!changes.length){$('boilerChanges').innerHTML='<p class="overview-muted">Brak zapisanych zmian ustawień w ostatnich 60 dniach. Zmiany zgłoś asystentowi albo dopisz przez CLI (instrukcja w README).</p>';return;}
    $('boilerChanges').innerHTML=changes.map(c=>{
      const label=c.source==='manual'?'ręczny wpis':'wykryte w telemetrii';
      return '<div class="boiler-change"><div><strong>'+esc(c.parameter)+'</strong><span>'+esc(c.old||'?')+' → '+esc(c.new||'?')+'</span>'+
        '<small>'+esc(when(c.changed_at))+' · '+esc(label)+(c.note?' · '+esc(c.note):'')+'</small></div>'+
        '<button type="button" class="button" data-compare="'+c.changed_at+'" aria-pressed="'+(openCompare===c.changed_at)+'">Porównaj przed i po</button></div>';
    }).join('');
    $('boilerChanges').querySelectorAll('[data-compare]').forEach(button=>button.addEventListener('click',()=>compare(Number(button.dataset.compare))));
  }
  async function compare(at){
    openCompare=at;renderChanges();
    const box=$('boilerCompare');box.hidden=false;box.innerHTML='<p class="overview-muted">Liczenie porównania…</p>';
    try{
      const r=await getJson('/api/thermoflow/v1/boiler/compare?at='+at+'&window=7');
      const rows=Object.values(r.metrics).map(m=>'<tr><th scope="row">'+esc(m.label)+'</th><td>'+num(m.before)+'</td><td>'+num(m.after)+'</td><td>'+num(m.raw_delta)+'</td><td>'+num(m.weather_adjusted_delta)+'</td><td><span class="boiler-verdict '+(VERDICT[m.verdict]||'muted')+'">'+esc(m.verdict)+'</span></td></tr>').join('');
      box.innerHTML='<h4>Zmiana: '+esc(r.change.parameter)+' ('+esc(r.change_day)+')</h4><p class="overview-muted">Doby przed: '+r.before_days+', po: '+r.after_days+', sparowane pogodą: '+r.matched_days+' · średnia zewn. '+num(r.outdoor_before_c)+' → '+num(r.outdoor_after_c)+' °C</p>'+
        '<table class="boiler-table"><thead><tr><th>Metryka</th><th>Przed</th><th>Po</th><th>Różnica surowa</th><th>Po poprawce na pogodę</th><th>Ocena</th></tr></thead><tbody>'+rows+'</tbody></table>'+
        '<ul class="boiler-caveats">'+r.caveats.map(t=>'<li>'+esc(t)+'</li>').join('')+'</ul>';
    }catch(error){box.innerHTML='<p class="overview-muted">Nie udało się policzyć porównania.</p>';}
  }
  const shortDate=iso=>new Date(iso+'T12:00:00').toLocaleDateString('pl-PL',{day:'2-digit',month:'2-digit'});
  async function loadEfficiency(){
    try{
      const r=await getJson('/api/thermoflow/v1/boiler/efficiency?weeks=8');
      const blocks=r.blocks||[];
      if(!blocks.length){$('boilerEfficiencyMeta').textContent='Brak danych o zużyciu.';$('boilerEfficiency').innerHTML='';return;}
      const withCost=blocks.some(b=>b.cost_pln!=null);
      $('boilerEfficiencyMeta').textContent='Bloki po 7 dób, od najnowszego. Kg na stopniodzień liczone łącznie, ze stałą częścią (CWU i straty). Niższe przy podobnej pogodzie = mniejsze zużycie; to nie jest sprawność kotła (brak pomiaru ciepła). kWh przy '+num(r.kwh_per_kg,1)+' kWh/kg'+(r.kwh_per_kg===4.8?' (założenie)':'')+'.';
      const rows=blocks.map(b=>b.status==='ok'||b.status==='za mało stopniodni'?
        '<tr><th scope="row">'+esc(shortDate(b.from))+' – '+esc(shortDate(b.to))+'</th><td>'+num(b.kg,0)+'</td><td>'+num(b.kg_per_day)+'</td><td>'+num(b.hdd,0)+'</td><td>'+(b.kg_per_hdd==null?'—':num(b.kg_per_hdd,2))+'</td><td>'+(b.vs_model_pct==null?'—':(b.vs_model_pct>0?'+':'')+num(b.vs_model_pct)+'%')+'</td><td>'+num(b.kwh,0)+'</td>'+(withCost?'<td>'+(b.cost_pln==null?'—':num(b.cost_pln,0)+' zł')+'</td>':'')+'</tr>':
        '<tr class="partial"><th scope="row">'+esc(shortDate(b.from))+' – '+esc(shortDate(b.to))+'</th><td colspan="'+(withCost?7:6)+'">'+esc(b.status)+' ('+b.days_with_data+'/7)</td></tr>').join('');
      $('boilerEfficiency').innerHTML='<table class="boiler-table"><thead><tr><th>Tydzień</th><th>kg</th><th>kg/dobę</th><th>Stopniodni</th><th>kg/stopniodzień (łącznie)</th><th>vs model</th><th>kWh</th>'+(withCost?'<th>Koszt</th>':'')+'</tr></thead><tbody>'+rows+'</tbody></table>';
    }catch(error){$('boilerEfficiencyMeta').textContent='Nie udało się pobrać zużycia paliwa.';}
  }
  async function loadFlue(){
    try{
      const r=await getJson('/api/thermoflow/v1/boiler/flue?weeks=8');
      const blocks=r.blocks||[];
      $('boilerFlueMeta').textContent='Mediana temperatury spalin przy płomieniu, bloki po 7 dób od najnowszego. Norma producenta (Defro GAMMA 40 kW): '+num(r.spec.min_c,0)+' °C przy mocy minimalnej, '+num(r.spec.nominal_c,0)+' °C przy nominalnej. To wartość odniesienia, nie próg alarmowy. Moc z eModula jest zaniżona ok. 1,6 raza: „minimalna” to poniżej 10 kW, „nominalna” to 25 kW i więcej.';
      const cell=band=>band&&band.median_c!=null?num(band.median_c,0)+(band.delta_c==null?'':' <small>('+(band.delta_c>=0?'+':'−')+num(Math.abs(band.delta_c),0)+')</small>'):'—';
      const rows=blocks.map(b=>'<tr><th scope="row">'+esc(when(b.from))+' – '+esc(when(b.to))+'</th><td>'+cell(b.bands.min)+'</td><td>'+cell(b.bands.mid)+'</td><td>'+cell(b.bands.nominal)+'</td></tr>').join('');
      $('boilerFlue').innerHTML='<table class="boiler-table"><thead><tr><th>Tydzień</th><th>Moc minimalna °C</th><th>Moc średnia °C</th><th>Moc nominalna °C</th></tr></thead><tbody>'+rows+'</tbody></table>';
    }catch(error){$('boilerFlueMeta').textContent='Nie udało się pobrać spalin.';}
  }
  const CURVE_VERDICT={'podnieść':'bad','obniżyć':'bad','bez zmiany':'good','za mało danych':'muted'};
  async function loadCurve(){
    try{
      const r=await getJson('/api/thermoflow/v1/boiler/curve?days=30');
      $('boilerCurveMeta').textContent='Korekta regulatora pokojowego względem krzywej, z '+num(r.hours,0)+' h pracy pompy zaworu (30 dni). Dodatnia = krzywa za niska, ujemna = za wysoka.';
      if(!r.bins.length){$('boilerCurve').innerHTML='<p class="overview-muted">Brak danych.</p>';$('boilerCurvePoints').innerHTML='';return;}
      const rows=r.bins.map(b=>'<tr><th scope="row">'+b.from_c+' … '+b.to_c+' °C</th><td>'+num(b.hours,0)+'</td><td>'+num(b.base_set_c,0)+'</td><td>'+(b.correction_median_c>0?'+':'')+num(b.correction_median_c)+'</td><td>'+num(b.sign_agreement*100,0)+'%</td><td>'+(b.suggested_shift_c==null?'—':(b.suggested_shift_c>0?'+':'')+num(b.suggested_shift_c,0)+' °C')+'</td><td><span class="boiler-verdict '+(CURVE_VERDICT[b.verdict]||'muted')+'">'+esc(b.verdict)+'</span></td></tr>').join('');
      $('boilerCurve').innerHTML='<table class="boiler-table"><thead><tr><th>Temp. zewnętrzna</th><th>Godz.</th><th>Zadana z krzywej</th><th>Korekta (mediana)</th><th>Zgodność znaku</th><th>Proponowana zmiana</th><th>Ocena</th></tr></thead><tbody>'+rows+'</tbody></table>';
      const known=r.curve_points.filter(p=>p.target_set_c!=null);
      $('boilerCurvePoints').innerHTML=(known.length?'<p class="overview-muted" style="margin-top:10px">Orientacyjna docelowa zadana w punktach krzywej (tylko w zakresie danych): '+known.map(p=>esc(p.outdoor_c)+' °C → '+num(p.target_set_c,0)+' °C').join(' · ')+'</p>':'')+'<ul class="boiler-caveats">'+r.caveats.map(t=>'<li>'+esc(t)+'</li>').join('')+'</ul>';
    }catch(error){$('boilerCurveMeta').textContent='Nie udało się pobrać doradcy krzywej.';}
  }
  async function load(){
    if(loading)return;loading=true;setStatus('ŁADOWANIE','warn');$('boilerRefresh').disabled=true;
    try{
      [regime,changes]=await Promise.all([getJson('/api/thermoflow/v1/boiler/regime?days=14'),getJson('/api/thermoflow/v1/boiler/changes?days=60').then(r=>r.changes||[])]);
      renderSummary();renderDays();renderChanges();loadedOnce=true;loadCurve();loadEfficiency();loadFlue();
      setStatus('AKTUALNE','good');
      $('boilerUpdated').textContent='Odczyt: '+new Date().toLocaleTimeString('pl-PL',{hour:'2-digit',minute:'2-digit'})+' · '+(regime.days||[]).length+' dób w tabeli';
    }catch(error){failure(error);}
    finally{loading=false;$('boilerRefresh').disabled=false;}
  }
  $('boilerRefresh').addEventListener('click',load);
  window.addEventListener('thermoflow:view',event=>{if(event.detail.view==='boiler'&&!loadedOnce)load();});
  // navigation.js może aktywować widok, zanim ten skrypt się załaduje (defer): wtedy panel jest już widoczny.
  if(!root.hidden)load();
})();

// The pages built around one question beside what Congress traded: how long it
// took them to say so. Loaded before portal.js; uses its helpers (money, paint,
// annotate, ...) only from inside functions, which run after both have loaded.

// --- small formats ------------------------------------------------------------
const MONTHS=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
const day=iso=>{ if(!iso) return ''; const [y,m,d]=iso.slice(0,10).split('-');
  return `${+d} ${MONTHS[+m-1]} ${y}`; };
const monthYear=iso=>iso?`${['January','February','March','April','May','June','July',
  'August','September','October','November','December'][+iso.slice(5,7)-1]} ${iso.slice(0,4)}`:'';
const days=n=>n==null?'':`${Math.round(n).toLocaleString()} ${Math.round(n)===1?'day':'days'}`;
// A median a year or longer reads better in years.
const span=n=>n==null?'':n>=365?`${(n/365).toFixed(1)} years`:days(n);
const LATE=45;
const partyWord=p=>({D:'Democrat',R:'Republican',I:'Independent'})[(p||'')[0]]||'';
const memberHref=m=>'#/member/'+encodeURIComponent(m);
// Party is the name's colour, with its letter beside it for anyone who can't
// tell the blue from the red.
const who=(m,name,party)=>`<a class="${pc(party)}" href="${memberHref(m)}">${esc(name||m)}</a>${
  party?` <span class="party ${pc(party)}">${esc(party[0])}</span>`:''}`;
const verb=t=>{ const k=(t||'').toLowerCase();
  return k.startsWith('b')?'<span class="v-buy">Bought</span>':k.startsWith('s')
    ?'<span class="v-sell">Sold</span>':`<span class="v-other">${esc(t||'')}</span>`; };

// --- a wait, and the asterisk on one that looks wrong ------------------------------
// The note comes from waits.py and says what is off. Hovering or focusing the
// asterisk shows it and lights up the dates in that row it is about.
const CONCERN={bad_date:'The dates are out of order',not_serving:'Not in office at the time',
  year_typo:'Looks like a mistyped year',odd_one_out:'The odd one out on its filing',
  scanned:'Read from a scanned paper filing'};
const CONCERN_DATES={bad_date:'tx disc',scanned:'tx disc'};
function ast(r){
  if(!r.concern) return '';
  const t=CONCERN[r.concern]||'This wait may be wrong';
  return `<button type="button" class="ast" data-hl="${CONCERN_DATES[r.concern]||'tx'}"
    data-tiptitle="${esc(t)}" data-tip="${esc(r.note)}" aria-label="${esc(t+'. '+r.note)}">*</button>`;
}
function waitCell(r){
  const n=r.lag_days!=null?r.lag_days:r.lag;
  if(n==null) return '<span class="note">-</span>';
  const txt=days(n);
  return (r.late?`<span class="w-late">${txt}</span>`:`<span class="w">${txt}</span>`)+ast(r);
}
function lightDates(btn,on){
  const row=btn.closest('tr,li'); if(!row) return;
  (btn.dataset.hl||'').split(' ').forEach(k=>row.querySelectorAll(`[data-d="${k}"]`)
    .forEach(c=>c.classList.toggle('suspect',on)));
  btn.closest('td,span')?.classList.toggle('suspect-self',on);
}
['mouseover','focusin'].forEach(ev=>document.addEventListener(ev,e=>{
  const b=e.target.closest&&e.target.closest('.ast'); if(b) lightDates(b,true); }));
['mouseout','focusout'].forEach(ev=>document.addEventListener(ev,e=>{
  const b=e.target.closest&&e.target.closest('.ast'); if(b) lightDates(b,false); }));

// --- the seating chart ---------------------------------------------------------------
// One seat per person, Democrats on the left and Republicans on the right, sized by
// how many trades they disclosed. Two readings of the same seats: which way they
// traded, or how often they were late saying so. The choice is remembered.
let SEATS='flow'; try{ SEATS=localStorage.getItem('congress-trades-seats')||'flow'; }catch(e){}
const seatKind=(p,mode)=>mode==='wait'
  ?(p.late===0?'ontime':p.late/p.n<0.5?'some':'mostly')
  :(p.net>0?'buy':p.net<0?'sell':'even');
const LEGEND={flow:[['buy','Bought more than sold'],['sell','Sold more'],['even','Even']],
  wait:[['ontime','Always on time'],['some','Sometimes late'],['mostly','Late more often than not']]};

function seatSVG(people,mode,center){
  const order={D:0,I:1,R:2}, share=p=>p.n?p.late/p.n:0;
  const ps=people.filter(p=>order[p.party]!=null).sort((a,b)=>order[a.party]-order[b.party]
    ||(mode==='wait'?share(a)-share(b)||a.late-b.late:b.net-a.net));
  const n=ps.length; if(!n) return '';
  const rows=n<=40?4:n<=90?6:n<=180?8:10, r0=n<=40?150:120, r1=300;
  const radii=Array.from({length:rows},(_,i)=>rows===1?r1:r0+(r1-r0)*i/(rows-1));
  const tot=radii.reduce((s,r)=>s+r,0);
  let pos=[], left=n, gap=Infinity;
  radii.forEach((r,i)=>{
    const k=i===rows-1?left:Math.min(left,Math.round(n*r/tot)); left-=k;
    if(k>1) gap=Math.min(gap,Math.PI*r/(k-1));
    for(let j=0;j<k;j++){ const a=Math.PI-(k===1?Math.PI/2:Math.PI*j/(k-1));
      pos.push({a,x:r*Math.cos(a),y:-r*Math.sin(a)}); }
  });
  pos.sort((p,q)=>q.a-p.a);
  const maxR=Math.min(gap*.46,(r1-r0)/Math.max(1,rows-1)*.46,16), minR=maxR*.42;
  const most=Math.max(...ps.map(p=>p.n));
  const seats=ps.map((p,i)=>{
    const r=minR+(maxR-minR)*Math.sqrt(p.n/most);
    const tip=`${p.n} trade${p.n===1?'':'s'}`+(mode==='wait'
      ?`, ${p.late} reported late${p.med!=null?`; median wait ${span(p.med)}`:''}`
      :`, ${p.net>0?'net bought':p.net<0?'net sold':'even'} ${p.net?money(Math.abs(p.net)):''}`);
    return `<a href="${memberHref(p.member)}" aria-label="${esc(p.name+', '+tip)}"><circle
      class="seat ${seatKind(p,mode)}" cx="${pos[i].x.toFixed(1)}" cy="${pos[i].y.toFixed(1)}"
      r="${r.toFixed(1)}" data-tiptitle="${esc(p.name+(p.party?' ('+p.party+')':''))}"
      data-tip="${esc(tip)}"/></a>`;
  }).join('');
  return `<svg class="hemi" viewBox="-322 -318 644 336" role="img" aria-label="${esc(center.label)}">
    ${seats}<text class="hemi-big" x="0" y="-44" text-anchor="middle">${esc(center.big)}</text>
    <text class="hemi-small" x="0" y="-14" text-anchor="middle">${esc(center.small)}</text></svg>`;
}

// The whole figure: the switch, the chart and its key. `centre(mode)` gives the
// words in the middle; `redraw` re-renders the figure in place.
function seatFigure(id,people,centre){
  const el=document.getElementById(id); if(!el) return;
  const known=people.filter(p=>p.party==='D'||p.party==='R'||p.party==='I');
  const c=centre(SEATS);
  const btn=(m,l)=>`<button type="button" data-mode="${m}" aria-pressed="${SEATS===m}">${l}</button>`;
  el.innerHTML=`<div class="seg" role="group" aria-label="Colour the seats by">
      ${btn('flow','Bought or sold')}${btn('wait','How long they took to report')}</div>
    ${seatSVG(known,SEATS,c)}
    <figcaption class="hemi-key"><span class="pD">Democrats, ${known.filter(p=>p.party==='D').length}</span>
      <span class="keys">${LEGEND[SEATS].map(([k,l])=>
        `<span><i class="dot ${k}"></i>${l}</span>`).join('')}</span>
      <span class="pR">Republicans, ${known.filter(p=>p.party==='R').length}</span></figcaption>
    ${known.length<people.length?`<p class="note">${people.length-known.length} with no party on
      record are not seated.</p>`:''}`;
  el.querySelectorAll('.seg button').forEach(b=>b.onclick=()=>{
    SEATS=b.dataset.mode; try{ localStorage.setItem('congress-trades-seats',SEATS); }catch(e){}
    seatFigure(id,people,centre);
    el.querySelector(`.seg button[data-mode="${SEATS}"]`).focus();
  });
}

// --- overview ------------------------------------------------------------------------
async function overview(){
  app.innerHTML='<div class="spin">loading...</div>';
  const [s,ch]=await Promise.all([fetch('/api/stats').then(r=>r.json()),
    fetch('/api/chamber?days=365').then(r=>r.json())]);
  if(location.hash.replace(/^#\/?/,'')!=='') return;
  if(!s||!s.trades){ app.innerHTML='<div class="err"><b>No data yet.</b><p>Press '+
    '<b>Refresh data</b> above. The first pass takes 15-25 minutes, almost all of it '+
    'rate-limited price fetches.</p></div>'; return; }
  const t=ch.totals||{}, share=t.counted?Math.round(100*t.late/t.counted):0;
  const cards=Object.entries(REPORTS).map(([k,v])=>
    `<a class="card" href="#/r/${k}" data-guide="r/${k}"><b>${esc(v.title)}</b><span>${esc(v.blurb)}</span></a>`).join('');
  app.innerHTML=`<section class="hero">
      <div class="hero-text">
        <h1 class="display">What Congress trades, and how long it takes to tell you</h1>
        <p class="lede">${(s.trades||0).toLocaleString()} trades disclosed by
          ${(s.members||0).toLocaleString()} members of Congress${s.first?` since ${monthYear(s.first)}`:''}.
          ${s.latest?`The newest filing arrived on ${day(s.latest)}.`:''}</p>
        <div class="bigstats">
          <div><b>${t.med==null?'-':days(t.med)}</b><span>median wait before a trade went public, past year</span></div>
          <div><b>${share}%</b><span>of the past year's trades went public after the 45 days
            the law allows (${(t.late||0).toLocaleString()} of ${(t.counted||0).toLocaleString()})</span></div>
        </div>
        <p class="hero-links"><a class="btn" href="#/explore">Explore every trade</a>
          <a class="btn ghost" href="#/trends">See trends</a></p>
      </div>
      <figure class="hemi-fig" id="ov-seats"></figure>
    </section>
    <section class="split">
      <div><h2>Just disclosed</h2>
        <div class="tbl-scroll"><table class="t"><thead><tr><th scope="col">Member</th>
          <th scope="col">Trade</th><th scope="col" class="num">Wait</th></tr></thead><tbody>${
          (ch.recent||[]).map(r=>`<tr><td>${who(r.member,r.name,r.party)}</td>
            <td>${verb(r.tx_type)} ${r.ticker?tkLink(r.ticker):'<span class="note">other asset</span>'}
              <span class="note" data-d="tx">traded ${day(r.tx_date)}</span></td>
            <td class="num">${waitCell(r)}</td></tr>`).join('')}</tbody></table></div></div>
      <div><h2>Slowest to report</h2>
        <p class="note">Most trades disclosed after 45 days, past year</p>
        <ol class="slow">${(ch.slowest||[]).map(p=>`<li><span>${who(p.member,p.name,p.party)}</span>
          <span class="f"><b>${p.late.toLocaleString()}</b> of ${p.n.toLocaleString()} late</span></li>`).join('')}</ol></div>
    </section>
    ${persistenceCallout(s.persistence)}
    <div class="chartbox"><h2>Recent activity</h2>
      <p class="cap">Disclosures per month over the last two years: buys above the line, sells below.
        <a href="#/trends">Open Trends</a> for top names and a longer window.</p>
      <div class="canvas-wrap" id="w-act"><canvas id="c-act"></canvas></div></div>
    <h2>Reports</h2><div class="cards">${cards}</div>
    <h2>Reading any of this</h2><p class="prose">Returns are measured from the <b>disclosure</b> date,
    not the trade date, and <b>vs sector</b> is the honest column: roughly half the apparent
    edge across scored members is sector exposure, not stock selection. A wait marked
    <b>*</b> looks wrong: hover it to see why. Those marked waits are not counted as late
    when the date is clearly mistyped or the member was not yet in office.</p>`;
  seatFigure('ov-seats',ch.seats||[],m=>m==='wait'
    ?{big:String((ch.seats||[]).filter(p=>p.late/p.n>=.5).length),small:'members were late more often than not',
      label:'Seating chart of members who disclosed a trade in the past year, Democrats left and Republicans right, coloured by how often they disclosed after 45 days.'}
    :{big:String(t.people||0),small:'members traded in the past year',
      label:'Seating chart of members who disclosed a trade in the past year, Democrats left and Republicans right, sized by trades, green for net buyers and orange for net sellers.'});
  annotate(app.querySelector('.prose'));
  drawActivity();
}

// --- stock page ----------------------------------------------------------------------
async function stockPage(sym){
  app.innerHTML='<div class="spin">loading...</div>';
  const here=location.hash;
  const [d]=await Promise.all([fetch('/api/ticker?symbol='+encodeURIComponent(sym)).then(r=>r.json()),namesP]);
  if(location.hash!==here) return;
  if(d.error||!d.agg||!d.agg.n){
    app.innerHTML=`<section class="hero"><div class="hero-text"><h1 class="display tick">${esc(sym)}</h1>
      <p class="lede">${esc(d.error==='bad symbol'?'That is not a ticker symbol.'
        :d.error||'No disclosures name this ticker.')}</p></div></section>`;
    return; }
  const a=d.agg, name=d.company||NAMES[d.ticker]||d.asset_name||'';
  const late=d.trades.filter(r=>r.late).length;
  const counted=d.trades.filter(r=>r.lag_days!=null&&!['bad_date','not_serving','year_typo'].includes(r.concern));
  const med=(xs=>{ if(!xs.length) return null; xs.sort((p,q)=>p-q); const k=xs.length;
    return k%2?xs[k>>1]:(xs[k/2-1]+xs[k/2])/2; })(counted.map(r=>r.lag_days));
  const flagged=d.trades.filter(r=>r.concern).length;
  const desc=d.profile&&d.profile.extract
    ?`<p class="lede">${esc(d.profile.extract)} <a href="${esc(d.profile.url)}" target="_blank" rel="noopener">Wikipedia</a></p>`
    :`<p class="lede note">No Wikipedia description found for this ticker.${
        d.company?` The SEC registers it as <b>${esc(d.company)}</b>.`:''}</p>`;
  const buyers=d.members.filter(m=>m.net>0).sort((p,q)=>q.net-p.net).slice(0,5);
  const sellers=d.members.filter(m=>m.net<0).sort((p,q)=>p.net-q.net).slice(0,5);
  const flowList=(ms,cls)=>{ const top=Math.abs((ms[0]||{}).net||1);
    return ms.length?ms.map(m=>`<li><span>${who(m.member,m.name,m.party)}</span>
      <b class="f">${m.net>0?'+':'-'}${money(Math.abs(m.net)).replace('-','')}</b>
      <i class="fbar ${cls}" style="width:${Math.max(2,Math.round(Math.abs(m.net)/top*100))}%"></i></li>`).join('')
      :'<li class="note">Nobody, on balance.</li>'; };
  const lateMs=d.members.filter(m=>m.late).sort((p,q)=>q.late-p.late||(q.med||0)-(p.med||0)).slice(0,6);
  const scale=n=>Math.min(100,n/365*100);
  app.innerHTML=`<section class="hero">
      <div class="hero-text">
        <h1 class="display tick">${esc(d.ticker)}</h1>
        ${name?`<div class="co">${esc(name)}</div>`:''}
        <div class="note">${esc([d.sector,d.sic_desc].filter(Boolean).filter((v,i,xs)=>xs.indexOf(v)===i).join(', '))}</div>
        ${desc}
        <p class="hero-links"><button id="watchtk" class="btn" data-kind="ticker" data-value="${esc(d.ticker)}"></button>
          <a class="btn ghost" href="#/explore" id="onlytk">Show in Explore</a></p>
      </div>
      <figure class="hemi-fig" id="tk-seats"></figure>
    </section>
    <p class="summary f">Across <b>${a.n.toLocaleString()} disclosures</b>${a.first_seen?` since ${monthYear(a.first_seen)}`:''},
      Congress bought ${esc(d.ticker)} ${a.buys.toLocaleString()} times and sold it ${a.sells.toLocaleString()} times,
      ${a.net>=0?'a net purchase':'a net sale'} of <b>at least ${money(Math.abs(a.net))}</b>.
      ${med!=null?`The median trade went public ${days(med)} later${late?`, but <b>${late} of them
      (${Math.round(100*late/Math.max(1,counted.length))}%) took longer than the 45 days the STOCK Act allows</b>`:', and none took longer than the 45 days the STOCK Act allows'}.`:''}
      ${flagged?`${flagged} wait${flagged===1?' looks':'s look'} wrong and ${flagged===1?'is':'are'} marked <span class="astk">*</span> below.`:''}</p>
    ${lateMs.length?`<section class="card-w">
      <div class="card-h"><h2>Reported late</h2>
        <span class="note">Members with the most ${esc(d.ticker)} trades disclosed after 45 days</span></div>
      <div class="lrow lhead f"><span></span><div class="ltrack"><span style="left:0">0</span>
        <span class="m45" style="left:${scale(LATE)}%">45 days</span><span style="right:0">1 year</span></div>
        <span class="num">Late filings</span></div>
      ${lateMs.map(m=>`<div class="lrow f">${'<span>'+who(m.member,m.name,m.party)+'</span>'}
        <div class="ltrack"><i class="lline"></i><i class="l45" style="left:${scale(LATE)}%"></i>
          <i class="lbar" style="width:${Math.min(86,scale(m.med||0)).toFixed(1)}%"></i>
          <span class="lmed" style="left:${Math.min(86,scale(m.med||0)).toFixed(1)}%">median ${span(m.med)}</span></div>
        <span class="num"><b>${m.late}</b> of ${m.n}</span></div>`).join('')}
      <p class="note">Wait is the disclosure date minus the trade date. Bars show each member's
        median wait on this stock. Waits marked <span class="astk">*</span> in the table look
        wrong; the clearly mistyped ones are not counted as late.</p></section>`:''}
    <section class="split">
      <div><h2>Bought the most</h2><ol class="flow">${flowList(buyers,'buy')}</ol></div>
      <div><h2>Sold the most</h2><ol class="flow">${flowList(sellers,'sell')}</ol></div>
    </section>
    <div class="stock-charts">
    ${(d.price&&(d.price.labels||[]).length>2)?`<div class="chartbox"><h2>Price trend</h2>
      <p class="cap" id="px-cap"></p>
      <div class="canvas-wrap" id="w-px" style="height:220px"><canvas id="c-px"></canvas></div></div>`
      :`<div class="chartbox"><p class="note">No cached closes for this name, so there is no
        price line. <code>prices</code> fetches them on a refresh.</p></div>`}
    ${d.months.length>1?`<div class="chartbox"><h2>Disclosures per month</h2>
      <div class="canvas-wrap" id="w-tk" style="height:220px"><canvas id="c-tk"></canvas></div></div>`:''}
    </div>
    <h2>Every trade <span class="note f">${d.trades.length.toLocaleString()}, newest first</span></h2>
    <p class="note">Click a heading to sort. ${d.alpha_med!=null?`Median alpha vs index across ${d.alpha_n} priced trades:
      ${pct(d.alpha_med)}.`:''}</p>
    <div id="stock-trades"></div>
    <details class="tv"><summary>All ${d.members.length} members who traded it</summary>
      <div class="tbl-scroll"><table class="t"><thead><tr><th scope="col">Member</th><th scope="col" class="num">Trades</th>
      <th scope="col" class="num">Bought</th><th scope="col" class="num">Sold</th><th scope="col" class="num">Net</th>
      <th scope="col" class="num">Late</th><th scope="col" class="num">Median wait</th></tr></thead><tbody>${
      d.members.map(m=>`<tr><td>${who(m.member,m.name,m.party)}</td><td class="num">${m.n}</td>
        <td class="num">${m.buys}</td><td class="num">${m.sells}</td><td class="num">${money(m.net)}</td>
        <td class="num">${m.late}</td><td class="num">${m.med==null?'':days(m.med)}</td></tr>`).join('')}
      </tbody></table></div></details>`;
  seatFigure('tk-seats',d.members,m=>m==='wait'
    ?{big:String(late),small:`of ${a.n.toLocaleString()} trades reported late`,
      label:`Seating chart of members who traded ${d.ticker}, Democrats left and Republicans right, coloured by how often they disclosed after 45 days.`}
    :{big:String(d.members.length),small:d.members.length===1?'member has traded it':'members have traded it',
      label:`Seating chart of members who traded ${d.ticker}, Democrats left and Republicans right, sized by trades, green for net buyers and orange for net sellers.`});
  const SC=[['disclosed','Disclosed'],['member','Member'],['tx_type','Type'],['tx_date','Traded'],
    ['lag_days','Wait'],['amount_min','Amount'],['owner','Owner'],['alpha','Alpha'],['','Filing']];
  let sk='disclosed', sd=-1;
  const val=(r,k)=>k==='disclosed'?(r.disclosed||r.tx_date||''):k==='member'?(r.full_name||r.member||''):r[k];
  const draw=()=>{
    const rows=d.trades.slice().sort((x,y)=>{ const p=val(x,sk), q=val(y,sk);
      if(p==null&&q==null) return 0; if(p==null) return 1; if(q==null) return -1;
      return (p<q?-1:p>q?1:0)*sd; });
    $('#stock-trades').innerHTML=`<div class="tbl-scroll card-t"><table class="t f stock-tbl"><thead><tr>${
      SC.map(([k,l])=>`<th scope="col"${k?` class="s${['amount_min','lag_days','alpha'].includes(k)?' num':''}" data-k="${k}"`:''}${
        sk===k?` data-on="${sd>0?'^':'v'}" aria-sort="${sd>0?'ascending':'descending'}"`:''}>${l}</th>`).join('')}</tr></thead><tbody>${
      rows.map(r=>`<tr>
        <td data-d="disc">${day(r.disclosed)}</td>
        <td>${who(r.member,r.full_name,r.party)}</td>
        <td>${verb(r.tx_type)}</td>
        <td data-d="tx">${day(r.tx_date)}</td>
        <td class="num">${waitCell(r)}</td>
        <td class="num">${esc((r.amount_range||'').replace(' - ',' – '))}</td>
        <td>${esc(r.owner||'')}</td>
        <td class="${cls(r.alpha)}">${pct(r.alpha)}</td>
        <td>${r.doc_url?`<a href="${esc(r.doc_url)}" target="_blank" rel="noopener">PDF</a>`:''}</td>
      </tr>`).join('')}</tbody></table></div>`;
    app.querySelectorAll('#stock-trades th.s').forEach(h=>h.onclick=()=>{
      const k=h.dataset.k; sd=(sk===k)?-sd:(['member','owner','tx_type'].includes(k)?1:-1); sk=k; draw(); });
  };
  draw();
  drawPrice(d);
  if(d.months.length>1){
    paint('c-tk',{type:'bar',data:{labels:d.months.map(m=>m.ym),
        datasets:[{label:'Bought',data:d.months.map(m=>m.buys),backgroundColor:C.buy,
            borderWidth:0,borderRadius:2,borderSkipped:'start',categoryPercentage:.8},
          {label:'Sold',data:d.months.map(m=>m.sells),backgroundColor:C.sell,
            borderWidth:0,borderRadius:2,borderSkipped:'start',categoryPercentage:.8}]},
      options:{maintainAspectRatio:false,responsive:true,
        interaction:{mode:'index',intersect:false},
        plugins:{legend:{display:true,position:'top',align:'end',
            labels:{boxWidth:8,boxHeight:8,usePointStyle:true,pointStyle:'rect',padding:10}},
          tooltip:tip},
        scales:{x:axis({grid:{display:false},ticks:{color:C.faint,maxTicksLimit:6}}),
          y:axis({beginAtZero:true,ticks:{color:C.faint,precision:0}})}}});
  }
  $('#onlytk').onclick=e=>{ e.preventDefault(); st.ticker=d.ticker; st.member=''; st.q=''; st.offset=0;
    location.hash='#/explore'; };
  watchButton($('#watchtk'));
}

// --- member page ---------------------------------------------------------------------
// Was a side panel; a person's record of going public needs the room of a page.
const member=name=>{ location.hash=memberHref(name); };
async function memberPage(name){
  app.innerHTML='<div class="spin">loading...</div>';
  const here=location.hash;
  const d=await (await fetch('/api/member?name='+encodeURIComponent(name))).json();
  if(location.hash!==here) return;
  if(d.error||!d.waits||!d.waits.n){
    app.innerHTML=`<section class="hero"><div class="hero-text"><h1 class="display">${esc(name)}</h1>
      <p class="lede">${esc(d.error||'No trades are on file under this name.')}</p></div></section>`; return; }
  const w=d.waits, p=(d.party||'')[0], full=d.full_name||name;
  const where=[d.chamber==='Senate'?`senator for ${d.state||''}`:d.state?
    `representing ${d.state}${d.district?` district ${d.district}`:''}`:''].filter(Boolean).join('');
  // Every quarter from the first to the last, empty ones included: a gap in
  // filing is part of the record, and skipping it would squeeze the timeline.
  const qs=(()=>{ const got=Object.fromEntries((w.quarters||[]).map(q=>[q.ym,q])), ks=Object.keys(got).sort();
    if(!ks.length) return []; const out=[]; let y=+ks[0].slice(0,4), k=+ks[0].slice(5);
    const end=ks[ks.length-1];
    for(;;){ const id=`${y}Q${k}`; out.push(got[id]||{ym:id,on_time:0,late:0,flagged:0});
      if(id===end||out.length>200) break; k++; if(k>4){k=1;y++;} }
    return out; })();
  const peak=qs.reduce((b,q)=>q.late>(b?b.late:0)?q:b,null);
  const s=d.score||{};
  app.innerHTML=`<section class="mhead">
      ${d.wiki_thumb?`<img src="${esc(d.wiki_thumb)}" alt="">`:''}
      <div>
        <h1 class="display small">${esc(full)}</h1>
        <p class="lede">${partyWord(p)?`<b class="${pc(p)}">${partyWord(p)}</b>${where?', ':''}`:''}${esc(where)}${d.current===0?' (former member)':''}</p>
        ${(d.committees||[]).length?`<p>${d.committees.slice(0,6).map(c=>`<span class="pill">${esc(c.name||'')}</span>`).join('')}</p>`:''}
        <p class="hero-links"><button id="watchme" class="btn" data-kind="member" data-value="${esc(name)}"></button>
          <a class="btn ghost" href="#/explore" id="onlyme">Show their trades in Explore</a></p>
        ${(d.aliases||[]).length>1?`<p class="note">Files as ${d.aliases.map(esc).join(' and as ')}: counted here as one person.</p>`:''}
      </div>
    </section>
    <div class="bigstats row">
      <div><b>${w.n.toLocaleString()}</b><span>trades disclosed</span></div>
      <div><b>${w.late.toLocaleString()}</b><span>went public after 45 days (${Math.round(100*w.late/Math.max(1,w.n))}%)</span></div>
      <div><b>${w.med==null?'-':span(w.med)}</b><span>median wait${w.med!=null&&w.med>=365?` (${days(w.med)})`:''}</span></div>
      ${s.n!=null?`<div><b>${pct(s.med)}</b><span>median alpha vs index, ${s.n} scored trades</span></div>`:''}
    </div>
    <div class="chartbox"><h2>When their trades went public</h2>
      <p class="cap">Each column is one quarter's disclosures: grey went public within 45 days,
        red took longer.${peak&&peak.late?` The biggest batch of late ones was ${peak.late.toLocaleString()} in
        ${peak.ym.replace('Q',' Q')}.`:' None were late.'}</p>
      <div class="canvas-wrap" style="height:230px"><canvas id="c-q"></canvas></div></div>
    ${(d.top||[]).length?`<h2>Most traded</h2><p class="chips">${d.top.slice(0,10).map(t=>
      `<a class="chip ${t.net>0?'buy':t.net<0?'sell':''}" href="${stockHref(t.ticker)}">${esc(t.ticker)} <span class="f">${t.n}</span></a>`).join('')}</p>
      <p class="note">Green chips were bought more than sold, orange sold more.</p>`:''}
    <h2>Latest trades</h2>
    <div class="tbl-scroll card-t"><table class="t f"><thead><tr><th scope="col">Disclosed</th>
      <th scope="col">Asset</th><th scope="col">Type</th><th scope="col">Traded</th>
      <th scope="col" class="num">Wait</th><th scope="col" class="num">Amount</th><th scope="col">Owner</th>
      <th scope="col">Filing</th></tr></thead><tbody>${(w.trades||[]).map(r=>`<tr>
        <td data-d="disc">${day(r.disclosed)}</td>
        <td>${r.ticker?tkLink(r.ticker)+' ':''}<span class="note">${esc((r.asset_name||'').slice(0,48))}</span></td>
        <td>${verb(r.tx_type)}</td><td data-d="tx">${day(r.tx_date)}</td>
        <td class="num">${waitCell(r)}</td>
        <td class="num">${esc((r.amount_range||'').replace(' - ',' – '))}</td><td>${esc(r.owner||'')}</td>
        <td>${r.doc_url?`<a href="${esc(r.doc_url)}" target="_blank" rel="noopener">PDF</a>`:''}</td></tr>`).join('')}
    </tbody></table></div>
    <p class="note">The newest ${(w.trades||[]).length}. <a href="#/explore" class="onlyme2">All ${w.n.toLocaleString()} in Explore</a>.</p>
    <div class="split">
      <div>${d.wiki_extract||d.wiki_desc?`<h2>About</h2><p class="prose">${esc(d.wiki_extract||d.wiki_desc)}</p>
        ${d.wiki_url?`<p><a href="${esc(d.wiki_url)}" target="_blank" rel="noopener">Wikipedia</a></p>`:''}`:''}
        <div class="kv">
          ${s.n!=null?`<b>vs sector</b><span>${pct(s.smed)}</span>
            <b>beat index</b><span>${Math.round(100*s.beat)}% of trades</span>`
            :`<b>alpha</b><span>not scored: fewer than ${s.min||10} measurable trades above the default floor</span>`}
          ${d.party_unity!=null?`<b>party unity</b><span>${(d.party_unity).toFixed(0)}%</span>`:''}
          ${d.nominate!=null?`<b>DW-NOMINATE</b><span>${d.nominate.toFixed(2)}</span>`:''}
        </div>
        ${otherDisclosures(Object.assign({},d,{compliance:null}))}</div>
      <div>${peerBlock(d.peers)}</div>
    </div>`;
  paint('c-q',{type:'bar',data:{labels:qs.map(q=>q.ym.replace('Q',' Q')),
      datasets:[{label:'Within 45 days',data:qs.map(q=>q.on_time),backgroundColor:cssVar('--ontime'),
          borderWidth:0,borderRadius:2,categoryPercentage:.86,barPercentage:.92},
        {label:'After 45 days',data:qs.map(q=>q.late),backgroundColor:cssVar('--late'),
          borderWidth:0,borderRadius:2,categoryPercentage:.86,barPercentage:.92}]},
    options:{maintainAspectRatio:false,responsive:true,interaction:{mode:'index',intersect:false},
      plugins:{legend:{display:true,position:'top',align:'end',
          labels:{boxWidth:9,boxHeight:9,usePointStyle:true,pointStyle:'rect',padding:12}},
        tooltip:Object.assign({},tip,{callbacks:{footer:i=>{const q=qs[i[0].dataIndex];
          return q.flagged?`${q.flagged} with a wait that looks wrong`:'';}}})},
      scales:{x:axis({stacked:true,grid:{display:false},ticks:{color:C.faint,maxRotation:0,autoSkipPadding:12}}),
        y:axis({stacked:true,beginAtZero:true,ticks:{color:C.faint,precision:0}})}}});
  const only=e=>{ e.preventDefault(); Object.assign(st,{member:name,ticker:'',q:'',group:'',offset:0});
    location.hash='#/explore'; };
  $('#onlyme').onclick=only; app.querySelector('.onlyme2').onclick=only;
  const grp=$('#mygroup');
  if(grp) grp.onclick=()=>{ Object.assign(st,{member:'',group:grp.dataset.g,offset:0});
    location.hash='#/explore'; };
  app.querySelectorAll('.peers .mlink').forEach(e=>e.onclick=()=>member(e.dataset.m));
  watchButton($('#watchme'));
  annotate(app.querySelector('.kv'));
}

// --- trends: late filings come in bursts --------------------------------------------
async function drawLate(){
  const d=await (await fetch('/api/late_months?'+qwin({days:tstate.days||'0'}))).json();
  const w=$('#w-late'), box=$('#late-notes');
  if(!w) return;
  if(!d.rows||!d.rows.length){ w.innerHTML='<div class="nochart">No disclosures in this window.</div>';
    if(box) box.innerHTML=''; return; }
  const r=d.rows;
  w.style.height='260px';
  paint('c-late',{type:'bar',data:{labels:r.map(x=>x.ym),
      datasets:[{label:'Within 45 days',data:r.map(x=>x.total-x.late),backgroundColor:cssVar('--ontime'),
          borderWidth:0,borderRadius:2,categoryPercentage:.86,barPercentage:.92},
        {label:'After 45 days',data:r.map(x=>x.late),backgroundColor:cssVar('--late'),
          borderWidth:0,borderRadius:2,categoryPercentage:.86,barPercentage:.92}]},
    options:{maintainAspectRatio:false,responsive:true,interaction:{mode:'index',intersect:false},
      plugins:{legend:{display:true,position:'top',align:'end',
          labels:{boxWidth:9,boxHeight:9,usePointStyle:true,pointStyle:'rect',padding:12}},
        tooltip:Object.assign({},tip,{callbacks:{title:i=>MON(i[0].label),
          footer:i=>{const x=r[i[0].dataIndex];
            return x.top_n?`Most late: ${x.top}, ${x.top_n}`:'';}}})},
      scales:{x:axis({stacked:true,grid:{display:false},ticks:{color:C.faint,maxRotation:0,
          autoSkipPadding:14,callback:function(v){return MON(this.getLabelForValue(v));}}}),
        y:axis({stacked:true,beginAtZero:true,ticks:{color:C.faint,precision:0}})}}});
  const bursts=r.filter(x=>x.top_n>=20).sort((p,q)=>q.top_n-p.top_n).slice(0,4)
    .sort((p,q)=>p.ym<q.ym?-1:1);
  box.innerHTML=bursts.length?`<ul class="bursts">${bursts.map(x=>`<li><b>${MON(x.ym)}</b>
    ${who(x.top_member,x.top,'')} disclosed <b class="f">${x.top_n.toLocaleString()}</b> late trade${x.top_n===1?'':'s'},
    ${Math.round(100*x.top_n/Math.max(1,x.late))}% of that month's late filings.</li>`).join('')}</ul>`:'';
}

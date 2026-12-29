// 하루 반등노트 | 개인용 Google Apps Script • 주문 및 계좌 연동 없음
const CFG = {time:"16:40",to:"",max:7,morning:true,exclude:[],guard:true,minimum:55,fee:0.25};
const esc=x=>String(x).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
function quotes_(){
 try{return get_('https://m.stock.naver.com/api/stocks/marketValue/KOSPI?page=1&pageSize=100').stocks}
 catch(e){throw Error('코스피 시가총액 자료 연결 실패')}
}
function financials_(codes){return many_(codes,c=>'https://m.stock.naver.com/api/stock/'+c+'/integration')}
const {market_,scan_,morning_,kst_,bars_,back_,fmt,won,pc,pct,tail,num}=rules(CFG,{quotes_,charts_,financials_,disclosures_});
function get_(url){
 const r=UrlFetchApp.fetch(url,{muteHttpExceptions:true,followRedirects:false});
 if(r.getResponseCode()!==200)throw Error('외부 자료 응답 오류');
 return JSON.parse(r.getContentText('UTF-8'));
}
function many_(codes,url){
 const out={};
 for(let i=0;i<codes.length;i+=6){
  const part=codes.slice(i,i+6);
  try{
   const responses=UrlFetchApp.fetchAll(part.map(code=>({url:url(code),muteHttpExceptions:true,followRedirects:false})));
   responses.forEach((r,j)=>{try{if(r.getResponseCode()===200)out[part[j]]=JSON.parse(r.getContentText('UTF-8'))}catch(e){}});
  }catch(e){console.log('자료 일부 누락 '+part.join(' '))}
  if(i+6<codes.length)Utilities.sleep(420);
 }
 return out;
}
function charts_(codes,k){
 const raw=many_(codes,c=>'https://api.stock.naver.com/chart/domestic/item/'+c+'/day?startDateTime='+back_(k.day,140)+'&endDateTime='+k.day);
 const out={};for(const c of codes)out[c]=bars_(raw[c]);
 return out;
}
function disclosures_(day){
 const key=PropertiesService.getScriptProperties().getProperty('DART_KEY');
 const flags={};
 if(!key)return {flags,note:'공시 자동 확인 꺼짐 · DART에서 원문 확인 필요'};
 try{
  let pages=1;
  for(let p=1;p<=pages;p++){
   const j=get_('https://opendart.fss.or.kr/api/list.json?crtfc_key='+encodeURIComponent(key.trim())+'&bgn_de='+back_(day,3)+'&end_de='+day+'&corp_cls=Y&page_count=100&page_no='+p);
   if(j.status==='013'&&p===1)break;
   if(j.status!=='000'||!Array.isArray(j.list)||!(+j.total_page>=1)||+j.total_page>60)throw Error();
   pages=+j.total_page;
   for(const r of j.list){
    if(/유상증자|감자결정|전환사채권발행|신주인수권부사채권발행|영업정지|생산중단|회생절차|파산|부도|횡령|배임|불성실공시|거래정지|상장폐지|계약해지|관리종목|투자경고|투자위험|투자주의|감사의견|실적.*잠정|잠정.*실적|손익구조|소송등의제기|주식분할|주식병합/.test(String(r.report_nm).replace(/\s/g,'')))flags[r.stock_code]=true;
   }
  }
 }catch(e){throw Error('공시 점검이 완료되지 않아 보류했습니다. DART_KEY와 API 응답을 확인하세요.')}
 return {flags,note:'DART 최근 4일(오늘 포함) 주요 공시 제목 필터 적용 · 본문 및 뉴스 별도 확인'};
}
function review_(k,m,store){
 const am=JSON.parse(store.getProperty('recheck_v2')||'{}');
 const history=JSON.parse(store.getProperty('reviews_v2')||'[]').filter(x=>x.day!==k.day);
 if(am.day===k.day){
  const yields=[[],[]];
  for(const [code,price,pass] of am.items){
   const x=m.ready.find(y=>y.itemCode===code);
   if(!x||!price||Math.abs(pct(num(x.closePrice),price))>45)continue;
   yields[pass?0:1].push(pct(num(x.closePrice),price));
  }
  history.push({day:k.day,groups:yields.map(a=>[a.length,+a.reduce((s,v)=>s+v,0).toFixed(6)])});
 }
 const recent=history.slice(-20);
 store.setProperty('reviews_v2',JSON.stringify(recent));
 if(!recent.length)return '';
 return ['통과','보류'].map((name,i)=>{
  const n=recent.reduce((a,x)=>a+x.groups[i][0],0);
  const total=recent.reduce((a,x)=>a+x.groups[i][1],0);
  return name+' '+n+'건 '+(n?pc(total/n-CFG.fee):'집계 전');
 }).join('  /  ')+' · 유효 시세만 집계, '+recent.length+'회 누적'+(am.day===k.day?'':' (오늘 점검 없음)');
}
function sample_(){
 return {info:'발송 확인용 가상 데이터 · 시세 조회 없음',note:'실제 추천이나 투자 기록이 아닙니다.',picks:[{name:'가상전자',code:'예시',group:'전자부품',score:76,c:52600,l:51500,d1:-3.3,d3:-5.1,d5:-6.3,prev:-1.2,up:2.14,loc:.51,dist:-4.2,rsi:36.5,cash:1234,vm:1.27,points:[19,15,12,10,10,5,5],relative:-2.2,margin:-2.09,repeat:false}]};
}
function render_(k,m,r,test){
 const am=!!r.checks,kind=test?'테스트 · 가상 예시':am?'아침 재점검':m.early?'장중 잠정':'장 마감 후';
 const heading=m.blocked?'시장 약세로 보류':r.picks.length?'관찰 후보 '+r.picks.length+'개':'통과 종목 없음';
 const subject='[하루 반등노트] '+fmt(k.day)+' '+kind+' | '+heading;
 const card='border:1px solid #d8e2e8;border-radius:13px;padding:17px;margin:12px 0;background:white;';
 let html='<div style="max-width:590px;margin:auto;font-family:Arial,Malgun Gothic,sans-serif;color:#183045;font-size:15px;line-height:1.7"><div style="background:#12364a;color:white;border-radius:15px;padding:21px"><b style="color:#86dfc3">하루 반등노트　 /　'+kind+'</b><div style="font-size:23px;font-weight:bold;margin:6px 0">'+heading+'</div>'+fmt(k.day)+'　'+k.hm+' KST</div>';
 if(!test)html+='<p>분석 대상 '+m.ready.length+'개 중 '+m.down+'개 하락 · 평균 '+pc(m.mean)+'<br>'+esc(r.info)+'</p>';
 else html+='<p>'+r.info+'</p>';
 if(m.blocked)html+='<p>대상 평균 등락률이 −2.5% 이하이거나 85% 이상이 하락해 오늘은 선별을 쉽니다.</p>';
 if(!am&&m.early&&!test)html+='<b>장중 가격과 누적 거래량을 사용해 마감 후 순위가 달라질 수 있습니다.</b>';
 if(!am&&!test&&!r.picks.length&&!m.blocked)html+='<p>선별 조건을 완화하지 않았습니다. 오늘은 관찰 후보가 없습니다.</p>';
 const list=am?r.checks:r.picks;
 for(const x of list){
  const link='https://m.stock.naver.com/domestic/stock/'+x.code;
  const badge=am?(x.reason?'보류 · '+x.reason:'재확인 통과'):'조건 '+x.score+'점';
  html+='<div style="'+card+'"><b style="font-size:18px">'+esc(x.name)+'</b>　<span style="color:#526775">'+esc(x.code)+' · '+esc(x.group)+'</span><br><b style="color:'+(x.reason?'#8d4c26':'#00765d')+'">'+esc(badge)+'</b><br>';
  if(am)html+=esc(x.detail);
  else html+=(m.early?'현재가 ':'기준가 ')+won(x.c)+'　·　당일 저가 '+won(x.l)+'<br>1일 '+pc(x.d1)+'　3일 '+pc(x.d3)+'　5일 '+pc(x.d5)+'<br>직전일 '+pc(x.prev)+'　·　저점 대비 '+pc(x.up)+'<br>고저 범위 내 위치 '+Math.round(x.loc*100)+'%　·　RSI '+x.rsi.toFixed(1)+'<br>20일선 대비 '+pc(x.dist)+'　·　거래량 '+x.vm.toFixed(2)+'배<br>직전 20일 평균 거래대금 약 '+Math.round(x.cash).toLocaleString('en-US')+'억 원';
  if(!am&&x.points){
   html+='<br><b>'+(x.repeat?'직전 기록에도 포함':'직전 기록에 없음')+'</b> · 대상 평균 대비 '+pc(x.relative).replace('%','%p')+' · 당일 저가까지 '+pc(x.margin)+'<br>배점　'+['종가 위치','회복','RSI','이격','거래량','추세','가격'].map((v,i)=>v+' '+x.points[i]).join(' / ');
  }
  if(!test)html+='<br><a style="color:#006c68" href="'+link+'">시세와 뉴스 보기 ↗</a>';
  html+='</div>';
 }
 html+='<p style="background:#fff6e5;padding:14px;border-radius:10px">'+esc(r.note)+'<br>실적 충격, 배당락, 시장 경보, 테마성 급등락, 야간 악재를 확인하세요. <a href="https://dart.fss.or.kr/">공시</a> · <a href="https://kind.krx.co.kr/">거래소</a></p>';
 if(r.review)html+='<div style="'+card+'"><b>아침 판단 검증 · 최근 20회</b><br>'+esc(r.review)+'<br>각 점검 시점의 관찰가부터 같은 날 종가까지입니다. 입력한 왕복 비용 '+CFG.fee+'%p를 일괄 차감한 모의 비교입니다. 체결을 가정하며 표본 구성에 따라 결과가 달라집니다.</div>';
 if(r.follow&&r.follow.length)html+='<div style="'+card+'"><b>이전 후보 점검</b><br>선정 다음 거래일 시가부터 오늘 종가까지의 단순 등락률입니다. 비용과 아침 재점검을 반영하지 않았습니다.<br>'+r.follow.map(esc).join('<br>')+'</div>';
 html+='<p style="font-size:13px;color:#516777">점수는 조건 일치도이며 상승 확률이 아닙니다. 단기 손실 가능성이 있습니다. 주문 기능 없음 · 네이버 증권 비공식 자료로 지연·누락 가능 · 아침 재점검은 갭과 저가 이탈 등을 확인하며 매수 지시가 아닙니다.</p></div>';
 return {subject,html};
}
function recipient_(){
 const to=String(CFG.to||'').trim();
 if(!/^[a-zA-Z0-9._-]{2,40}@naver\.com$/i.test(to))throw Error('본인의 네이버 메일 주소 한 개를 지정하세요.');
 return to;
}
function mail_(subject,html){
 const to=recipient_();
 if(!to||!to.includes('@'))throw Error('본인 메일 주소를 가져오지 못했습니다.');
 MailApp.sendEmail({to,subject,body:html.replace(/<br\s*\/?>|<\/p>|<\/div>/gi,'\n').replace(/<[^>]+>/g,''),htmlBody:html,name:'하루 반등노트'});
}
function sendReport_(k,m,r,test=false){
 const msg=render_(k,m,r,test);mail_(msg.subject,msg.html);
}
function testMail(){
 sendReport_(kst_(new Date()),{early:false,blocked:false},sample_(),true);
 console.log('테스트 메일을 본인에게 보냈습니다. 받은편지함과 스팸함을 확인하세요.');
}
function checkNow(){
 const k=kst_(new Date()),m=market_(k);
 if(!m){console.log('오늘 날짜의 장 데이터가 없습니다. 개장 후 거래일에 확인하세요.');return}
 const r=scan_(k,m,[]);
 sendReport_(k,m,r);console.log('현재 자료로 본인 메일 발송 완료. 정기 기록은 변경하지 않았습니다.');
}
function setup(){
 if(!Number.isInteger(CFG.minimum)||CFG.minimum<55||CFG.minimum>100||!Number.isFinite(CFG.fee)||CFG.fee<0||CFG.fee>3)throw Error('점수 또는 비용 설정 확인');
 if(!/^([01]\d|2[0-3]):[0-5]\d$/.test(CFG.time)||mins_()<550||mins_()>1425||!Number.isInteger(CFG.max)||CFG.max<5||CFG.max>10)throw Error('시간 또는 종목 수 설정 오류');
 if(!recipient_()||MailApp.getRemainingDailyQuota()<1)throw Error('본인 이메일 또는 메일 발송 한도 확인 필요');
 const k=kst_(new Date());
 if(k.min>=660)market_(k); // 연결 실패 시 기존 예약을 유지
 const old=ScriptApp.getProjectTriggers().filter(x=>x.getHandlerFunction()==='tick');
 ScriptApp.newTrigger('tick').timeBased().everyMinutes(5).create();
 old.forEach(t=>ScriptApp.deleteTrigger(t));
 console.log('설정 완료 · 한국 시간 '+CFG.time+(CFG.morning&&mins_()>=660?' / 다음 거래일 09:10 재점검':'')+' · 5분 간격 확인');
}
function stop(){
 ScriptApp.getProjectTriggers().filter(t=>t.getHandlerFunction()==='tick').forEach(t=>ScriptApp.deleteTrigger(t));
 console.log('하루 반등노트 자동 발송 중지');
}
function mins_(){return Number(CFG.time.slice(0,2))*60+Number(CFG.time.slice(3))}
function tick(){
 const k=kst_(new Date());
 if(k.week===0||k.week===6)return;
 const jobs=[];
 if(CFG.morning&&mins_()>=660&&k.min>=550&&k.min<=630)jobs.push('am');
 if(k.min>=mins_()&&k.min<mins_()+60)jobs.push('main');
 if(!jobs.length)return;
 const lock=LockService.getScriptLock();if(!lock.tryLock(1000))return;
 try{for(const job of jobs)job_(k,job)}finally{lock.releaseLock()}
}
function job_(k,job){
 const store=PropertiesService.getScriptProperties(),key='done_'+job;
 if(store.getProperty(key)===k.day)return;
 const retry=JSON.parse(store.getProperty('retry_'+job)||'{}');
 if(retry.day===k.day&&k.min-retry.min<10)return;
 const recent=JSON.parse(store.getProperty('recent')||'[]');
 
 const log=recent.filter(r=>r.day>=back_(k.day,14)&&r.day<k.day);
 if(job==='am'&&(!log.length||!tail(log).picks.length||tail(log).day<back_(k.day,10))){store.setProperty(key,k.day);return}
 let m,r;
 try{
  m=market_(k);
  if(!m){
   store.setProperty('retry_'+job,JSON.stringify({day:k.day,min:k.min,count:0}));
   console.log('당일 자료 없음 · 휴장 또는 지연');return
  }
  if(job==='main'&&mins_()>=945&&m.early)throw Error('아직 장중입니다. 마감 자료를 기다립니다.');
  r=job==='am'?morning_(k,m,tail(log)):scan_(k,m,log);
  if(job==='main'&&!m.early)r.review=review_(k,m,store);
 }catch(e){
  const count=retry.day===k.day?retry.count+1:1;
  store.setProperty('retry_'+job,JSON.stringify({day:k.day,min:k.min,count}));
  if(count>=3||k.min>=1430){
   mail_('[하루 반등노트] 자료 확인 필요 · '+fmt(k.day),'<p>'+esc(e.message)+'</p><p>이번 회차는 후보를 보내지 않았습니다. Apps Script 실행 기록을 확인하세요.</p>');
   store.setProperty(key,k.day);
  }
  return;
 }
 // 같은 회차의 중복 전송을 피하려고 발송 직전에 날짜 기록
 store.setProperty(key,k.day);
 if(!r)return;
 try{sendReport_(k,m,r)}catch(e){store.deleteProperty(key);throw e}
 if(job==='am')store.setProperty('recheck_v2',JSON.stringify({day:k.day,items:r.checks.filter(x=>x.observed).map(x=>[x.code,x.observed,!x.reason])}));
 if(job==='main'){
  log.push({day:k.day,early:m.early,picks:r.picks.map(x=>({code:x.code,name:x.name,group:x.group,c:x.c,score:x.score}))});
  store.setProperty('recent',JSON.stringify(log.slice(-3)));
 }
}

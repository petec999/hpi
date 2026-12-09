"""Validated source transformation for the experimental integrated preview."""
import ast
from pathlib import Path
import runpy

ROOT=Path(__file__).resolve().parents[1]
MARK="# HOME-IOT ADAPTIVE MODULATION PREVIEW v1"
WEB=runpy.run_path(str(ROOT/"tools/install-web-ui-v2.py"))

UI_HTML="""<article class="card ctlcard"><h3>AntiON-OFF v2</h3>
<div class="ctlrow"><select id="am-control" aria-label="Sterowanie modulacją" disabled>
<option value="legacy">Legacy – oryginalna automatyka</option><option value="manual">Ręczne</option><option value="shadow">Obserwacja</option><option value="auto">Auto – eksperymentalne</option></select>
<button id="am-save" class="primary" disabled>Zastosuj</button></div>
<div class="metric"><span>Tryb / zworka (odczyt)</span><strong id="am-actual">—</strong></div>
<div class="ctlrow"><button id="am-relay-on" disabled>FLimit ON</button><button id="am-relay-off" disabled>FLimit OFF</button></div>
<div class="metric"><span>Propozycja regulatora</span><strong id="am-proposed">—</strong></div>
<div class="metric"><span>Stan / ryzyko</span><strong id="am-risk">—</strong></div>
<div class="metric"><span>Odczytana nastawa CO</span><strong id="am-target">—</strong></div>
<div class="metric"><span>Prognozowana nadwyżka</span><strong id="am-forecast">—</strong></div>
<p id="am-reason" role="status">Oczekiwanie na dane.</p>
<small>Auto jest eksperymentalne. Legacy pozostaje domyślne po restarcie. CWU, odszranianie i wymuszone strefy mają priorytet. Sterowanie ręczne profilem w Auto przełącza na Ręczne.</small></article>"""
UI_JS="""
let amState=null,amBusy=false,amDirty=false;
function amPaint(a){
 amState=a||null;const v=amState||{};
 if(!amDirty)$("am-control").value=v.control||"legacy";
 $("am-control").disabled=!amState||amBusy;
 $("am-save").disabled=!amState||amBusy||!amDirty;
 for(const [id,val] of [["am-relay-on","1"],["am-relay-off","0"]])$(id).disabled=!amState||amBusy||!v.ready||v.pending||v.relay===val||!["manual","auto"].includes(v.control);
 $("am-actual").textContent=v.mode?v.mode+" / FLimit "+(v.relay==="1"?"ON":"OFF"):"—";
 $("am-proposed").textContent=v.proposed||"—";
 $("am-risk").textContent=v.risk||"—";
 $("am-target").textContent=fmt(v.target)+" °C";
 $("am-forecast").textContent=fmt(v.forecast)+" K";
 $("am-reason").textContent=v.fault||v.reason||"Brak odczytu.";
}
$("am-control").addEventListener("change",()=>{amDirty=!!amState&&$("am-control").value!==amState.control;amPaint(amState)});
async function amSend(key,value){
 if(!amState||amBusy)return;
 const expected=key==="adaptive_control"?amState.control:amState.relay;
 if(expected===value||expected===null)return;
 amBusy=true;amPaint(amState);
 const ctrl=new AbortController(),timer=setTimeout(()=>ctrl.abort(),20000);
 try{
  const res=await fetch("./api/control",{method:"POST",credentials:"same-origin",cache:"no-store",headers:{"Content-Type":"application/json","X-HaierPi-CSRF":document.querySelector('meta[name="wv-csrf"]').content},body:JSON.stringify({key,value,expected}),signal:ctrl.signal});
  if(!res.ok||res.redirected||!(await res.json()).accepted)throw Error("rejected");
  amDirty=false;amPaint(null);$("am-reason").textContent="Polecenie przyjęte; czekam na odczyt.";
 }catch(e){amPaint(null);$("am-reason").textContent="Polecenie niepotwierdzone. Sprawdź aktualny stan; brak automatycznej ponawiania."}
 finally{clearTimeout(timer);amBusy=false;}
}
$("am-save").addEventListener("click",()=>amSend("adaptive_control",$("am-control").value));
$("am-relay-on").addEventListener("click",()=>amSend("flimiton","1"));
$("am-relay-off").addEventListener("click",()=>amSend("flimiton","0"));
"""

def once(s,old,new):
    if s.count(old)!=1:
        raise ValueError("Unexpected anchor: "+old[:120])
    return s.replace(old,new,1)

def patch_web(s):
    # Start from exactly the earlier, hardware-tested Stage 2 block.
    s=WEB["patch"](s)
    base=WEB["BLOCK"]
    line=next(x for x in base.splitlines() if x.startswith("_WV_HTML = "))
    html=ast.literal_eval(line.split("=",1)[1].strip())
    html=once(html,'<article class="card ctlcard"><h3>Zaawansowane</h3>',UI_HTML+'<article class="card ctlcard"><h3>Zaawansowane</h3>')
    html=once(html,"function plot(){",UI_JS+"\nfunction plot(){")
    html=once(html,"plot();ctlUpdate(d);","plot();ctlUpdate(d);amPaint(d.adaptive);")
    html=once(html,"available=false;live={};if(pending", "available=false;live={};amPaint(null);if(pending")
    b=once(base,line,"_WV_HTML = "+repr(html))
    b=once(b,'"controls":_wv_controls(g), "control_ready":','"controls":_wv_controls(g), "adaptive":_am.view(), "control_ready":')
    b=once(b,"    return out\n\ndef _wv_ready",'''    am=_am.view()
    out["adaptive_control"]=am["control"]
    out["flimiton"]=am["relay"]
    return out

def _wv_ready''')
    b=once(b,'    if key in ("settemp","dhw"):', '''    if key in ("adaptive_control","flimiton"):
        choices=("legacy","manual","shadow","auto") if key=="adaptive_control" else ("0","1")
        if value not in choices or expected not in choices:
            raise ValueError("invalid adaptive control")
    elif key in ("settemp","dhw"):''')
    b=once(b,'    if key in ("pch","pdhw"):\n        g["statechange"]', '''    if key=="adaptive_control":
        raise RuntimeError("selection requires expected state")
    elif key=="flimiton":
        _,ok=_am.manual("relay",value)
        if ok!="success":
            raise RuntimeError("relay rejected")
    elif key in ("pch","pdhw"):
        g["statechange"]''')
    b=once(b,'_,ok=g["new_presetchange"](value)','_,ok=_am.manual("preset",value)')
    b=once(b,'if not state["control_ready"] or current is None or current!=expected:', 'if (key!="adaptive_control" and not state["control_ready"]) or current is None or current!=expected:')
    b=once(b,'            _wv_execute(g,key,value)', '''            if key=="adaptive_control":
                _am.choose(value,expected)
            elif key=="flimiton":
                with _am.lock:
                    a=_am.view()
                    if a["control"] not in ("manual","auto") or a["relay"]!=expected or not a["ready"] or a["pending"]:
                        raise ValueError("relay control unavailable")
                    _wv_execute(g,key,value)
            else:
                _wv_execute(g,key,value)''')
    return once(s,base,b)

def activation_api(source):
    old='                _am.choose(value,expected)'
    new='''                try:
                    _am.choose(value,expected)
                except _am_sys.modules["_hpi_adaptive_runtime"].SelectionBlocked as exc:
                    return reply({"accepted":False,"reason":str(exc)},409)'''
    if new in source:
        return source
    return once(source,old,new)

def activation_ui(html):
    if 'id="am-owner"' in html:
        return html
    html=once(html,'<div class="metric"><span>Tryb / zworka (odczyt)</span>',
        '<div class="metric"><span>Aktywne sterowanie</span><strong id="am-owner">—</strong></div><p id="am-activation" role="status"></p><div class="metric"><span>Tryb / zworka (odczyt)</span>')
    html=once(html,'let amState=null,amBusy=false,amDirty=false;',
        'let amState=null,amBusy=false,amDirty=false,amError="";')
    html=once(html,' if(!amDirty)$("am-control").value=v.control||"legacy";',
        ''' if(v.control&&(!amDirty||$("am-control").value===v.control)){amDirty=false;$("am-control").value=v.control;}
 $("am-owner").textContent=({legacy:"Legacy",manual:"Ręczne",shadow:"Obserwacja",auto:"Adaptive Auto"})[v.control]||"Brak odczytu";
 $("am-activation").textContent=amError||(v.activation_blocker?"Auto: "+v.activation_blocker:"");''')
    html=once(html,'$("am-control").addEventListener("change",()=>{amDirty=',
        '$("am-control").addEventListener("change",()=>{amError="";amDirty=')
    html=once(html,' amBusy=true;amPaint(amState);',' amError="";amBusy=true;amPaint(amState);')
    html=once(html,'  if(!res.ok||res.redirected||!(await res.json()).accepted)throw Error("rejected");\n  amDirty=false;amPaint(null);$("am-reason").textContent="Polecenie przyjęte; czekam na odczyt.";\n }catch(e){amPaint(null);$("am-reason").textContent="Polecenie niepotwierdzone. Sprawdź aktualny stan; brak automatycznej ponawiania."}\n finally{clearTimeout(timer);amBusy=false;}',
        '''  const body=res.redirected?{}:await res.json();
  if(!res.ok||!body.accepted)throw Error(body.reason||"Polecenie odrzucone (HTTP "+res.status+")");
  amDirty=false;amError="";amPaint(null);
 }catch(e){amDirty=false;amError=e.message||"Brak potwierdzenia polecenia.";amPaint(null);}
 finally{clearTimeout(timer);amBusy=false;amPaint(amState);}''')
    return html

def curve_ui(html):
    if 'id="am-curve-recalc"' in html:
        return html
    old='<a href="/">Panel oryginalny</a>'
    html=once(html,old,'<a href="/settings#heatingcurve_section">Edytuj krzywą</a>')
    html=once(html,'<p id="am-reason"', '<div class="ctlrow"><button id="am-curve-recalc" disabled>Przelicz krzywą</button></div><p id="am-curve-result" role="status"></p><p id="am-reason"')
    html=once(html,' $("am-owner").textContent=',' $("am-curve-recalc").disabled=!amState||amBusy||!v.ready||!Number.isFinite(v.curve);\n $("am-owner").textContent=')
    html=once(html,'$("am-save").addEventListener("click",', '''$("am-curve-recalc").addEventListener("click",async()=>{
 if(!amState||amBusy||!amState.ready||!Number.isFinite(amState.curve))return;
 const expected=amState.curve;
 amBusy=true;amPaint(amState);
 const ctrl=new AbortController(),timer=setTimeout(()=>ctrl.abort(),20000);
 try{
  const res=await fetch("./api/control",{method:"POST",credentials:"same-origin",cache:"no-store",headers:{"Content-Type":"application/json","X-HaierPi-CSRF":document.querySelector('meta[name="wv-csrf"]').content},body:JSON.stringify({key:"curve_recalculate",value:"recalculate",expected}),signal:ctrl.signal});
  const body=res.redirected?{}:await res.json();
  if(!res.ok||!body.accepted)throw Error(body.reason||"Odrzucono (HTTP "+res.status+")");
  $("am-curve-result").textContent="Krzywa przeliczona; aktualna nastawa pojawi się po odczycie.";
 }catch(e){$("am-curve-result").textContent=e.message||"Niepotwierdzone przeliczenie.";}
 finally{clearTimeout(timer);amBusy=false;amPaint(amState);}
});
$("am-save").addEventListener("click",''')
    return html

def curve_api(source):
    if '    out["curve_recalculate"]' in source:
        return source
    source=once(source,'    out["adaptive_control"]=am["control"]','    out["curve_recalculate"]=out.get("hcurve")\n    out["adaptive_control"]=am["control"]')
    source=once(source,'    if key in ("adaptive_control","flimiton"):', '''    if key=="curve_recalculate":
        if value!="recalculate" or type(expected) not in (int,float) or not _wv_math.isfinite(expected):
            raise ValueError("invalid curve recalculation")
    elif key in ("adaptive_control","flimiton"):''')
    source=once(source,'            if key=="adaptive_control":\n                try:', '''            if key=="curve_recalculate":
                with _am.lock:
                    a=_am.view()
                    if not a["ready"] or a["pending"] or a["curve"]!=expected:
                        return reply({"accepted":False,"reason":"Krzywa: stan zmienił się lub pompa nie jest gotowa"},409)
                    g["curvecalc"]()
            elif key=="adaptive_control":
                try:''')
    return source

def curve_editor_ui(html):
    old='<a href="/settings#heatingcurve_section">Edytuj krzywą</a>'
    link='<a href="#am-curve-editor">Krzywa grzewcza</a>'
    if old in html:
        html=once(html,old,link)
    if 'id="am-curve-editor"' in html:
        return html
    fields=''.join('<label style="display:grid;gap:4px">'+str(t)+' °C<input id="am-cp-'+str(i)+'" type="number" min="0" max="65" step="0.5" disabled></label>' for i,t in enumerate((-20,-15,-10,-8,-6,-4,-2,0,2,4,6,8,10,15)))
    editor="""<article class="card ctlcard" id="am-curve-editor"><h3>Krzywa grzewcza</h3>
<div class="metric"><span>Aktualna obliczona nastawa</span><strong id="am-c-current">—</strong></div>
<label>Rodzaj krzywej <select id="am-c-mode" disabled><option value="manual">Ręczna</option><option value="static">Statyczna</option><option value="auto">Automatyczna</option><option value="directly" disabled>Bezpośrednio</option></select></label>
<div id="am-c-coeff" style="display:grid;gap:8px;grid-template-columns:repeat(auto-fit,minmax(130px,1fr))">
<label>Nachylenie<input id="am-c-slope" type="number" min="0" max="5" step="0.01" disabled></label>
<label>Przesunięcie<input id="am-c-shift" type="number" min="-30" max="30" step="0.1" disabled></label>
<label>Wzmocnienie<input id="am-c-gain" type="number" min="0" max="20" step="0.1" disabled></label></div>
<div id="am-c-points" style="display:grid;gap:8px;grid-template-columns:repeat(auto-fit,minmax(85px,1fr))">"""+fields+"""</div>
<canvas id="am-c-chart" width="500" height="180" style="width:100%;height:auto" aria-label="Wykres ręcznej krzywej"></canvas>
<div class="ctlrow"><button id="am-c-save" class="primary" disabled>Zapisz krzywą</button><button id="am-c-cancel" disabled>Anuluj zmiany</button></div>
<p id="am-c-msg" role="status">Oczekiwanie na konfigurację.</p><small>Zapis zmienia istniejącą konfigurację HaierPi. Nowa nastawa zostanie zastosowana w zwykłym cyklu obliczeń z zachowaniem zabezpieczeń.</small></article>"""
    html=once(html,'<article class="card ctlcard"><h3>Zaawansowane</h3>',editor+'<article class="card ctlcard"><h3>Zaawansowane</h3>')
    js="""
let curveBase=null,curveDirty=false,curveBusy=false,curveMsg="";
const curveIds=["am-c-mode","am-c-slope","am-c-shift","am-c-gain",...Array.from({length:14},(_,i)=>"am-cp-"+i)];
function curveRead(){
 const num=id=>$(id).value.trim()===""?NaN:Number($(id).value);
 return {mode:$("am-c-mode").value,slope:num("am-c-slope"),shift:num("am-c-shift"),gain:num("am-c-gain"),points:Array.from({length:14},(_,i)=>num("am-cp-"+i))};
}
function curveDraw(){
 const c=$("am-c-chart"),ctx=c.getContext("2d");if(!ctx)return;
 const xs=[-20,-15,-10,-8,-6,-4,-2,0,2,4,6,8,10,15],v=curveRead().points;
 ctx.clearRect(0,0,c.width,c.height);ctx.font="12px sans-serif";ctx.fillStyle="#888";ctx.strokeStyle="#888";
 for(const k of [0,20,40,60]){const y=152-k*2;ctx.fillText(k+"°",4,y);ctx.beginPath();ctx.moveTo(38,y);ctx.lineTo(480,y);ctx.stroke();}
 ctx.fillText("-20°C",38,172);ctx.fillText("15°C",445,172);
 if(v.some(n=>!Number.isFinite(n)))return;
 ctx.strokeStyle="#2794c7";ctx.lineWidth=2;ctx.beginPath();
 v.forEach((n,i)=>{const x=38+(xs[i]+20)*442/35,y=152-n*2;i?ctx.lineTo(x,y):ctx.moveTo(x,y);});ctx.stroke();ctx.lineWidth=1;
}
function curvePaint(v){
 const cfg=v&&v.curve_settings;
 $("am-c-current").textContent=fmt(v&&v.curve)+" °C";
 if(cfg&&!curveDirty&&!curveBusy){
  curveBase=cfg;
  $("am-c-mode").value=cfg.mode;$("am-c-slope").value=cfg.slope;$("am-c-shift").value=cfg.shift;$("am-c-gain").value=cfg.gain;
  cfg.points.forEach((n,i)=>$("am-cp-"+i).value=n);
 }
 const locked=!cfg||curveBusy||cfg.mode==="directly",mode=$("am-c-mode").value;
 $("am-c-mode").disabled=locked;
 $("am-c-slope").disabled=locked||mode==="manual";
 $("am-c-shift").disabled=locked||mode!=="auto";$("am-c-gain").disabled=locked||mode!=="auto";
 $("am-c-points").hidden=mode!=="manual";$("am-c-chart").hidden=mode!=="manual";
 for(let i=0;i<14;i++)$("am-cp-"+i).disabled=locked||mode!=="manual";
 $("am-c-save").disabled=locked||!curveDirty||v.pending;
 $("am-c-cancel").disabled=curveBusy||!curveDirty;
 const conflict=curveDirty&&cfg&&curveBase&&JSON.stringify(cfg)!==JSON.stringify(curveBase);
 $("am-c-msg").textContent=curveMsg||(conflict?"Konfiguracja zmieniona poza edytorem; anuluj i odczytaj ponownie.":!cfg?"Brak poprawnego odczytu konfiguracji.":cfg.mode==="directly"?"Tryb bezpośredni: edycja krzywej nieaktywna.":curveDirty?"Niezapisane zmiany.":"Konfiguracja odczytana.");
 if(conflict)$("am-c-save").disabled=true;
 curveDraw();
}
for(const id of curveIds)$(id).addEventListener("input",()=>{curveDirty=true;curveMsg="";curvePaint(amState);});
$("am-c-cancel").addEventListener("click",()=>{curveDirty=false;curveMsg="";curvePaint(amState);});
$("am-c-save").addEventListener("click",async()=>{
 if(!curveBase||!amState||!curveDirty||curveBusy||$("am-c-save").disabled)return;
 const value=curveRead(),expected=curveBase;
 if(!curveIds.every(id=>$(id).disabled||$(id).checkValidity())||[value.slope,value.shift,value.gain,...value.points].some(n=>!Number.isFinite(n))){curveMsg="Nieprawidłowe wartości krzywej.";curvePaint(amState);return;}
 curveBusy=true;curveMsg="Zapisywanie…";curvePaint(amState);
 const ctrl=new AbortController(),timer=setTimeout(()=>ctrl.abort(),20000);
 try{
  const res=await fetch("./api/control",{method:"POST",credentials:"same-origin",cache:"no-store",headers:{"Content-Type":"application/json","X-HaierPi-CSRF":document.querySelector('meta[name="wv-csrf"]').content},body:JSON.stringify({key:"curve_settings",value,expected}),signal:ctrl.signal});
  const body=res.redirected?{}:await res.json();
  if(!res.ok||!body.accepted)throw Error(body.reason||"Zapis odrzucony (HTTP "+res.status+")");
  curveDirty=false;curveMsg="Zapisano. Oczekiwanie na kolejny odczyt.";
 }catch(e){curveMsg=e.message||"Niepotwierdzony zapis. Sprawdź odczyt przed ponowieniem.";}
 finally{clearTimeout(timer);curveBusy=false;curvePaint(amState);}
});
"""
    html=once(html,'function amPaint(a){',js+'\nfunction amPaint(a){')
    html=once(html,' amState=a||null;const v=amState||{};',' amState=a||null;const v=amState||{};curvePaint(v);')
    return html

def curve_editor_api(source):
    if '    out["curve_settings"]' in source:
        return source
    source=once(source,'    out["curve_recalculate"]=','    out["curve_settings"]=_am.curve_settings()\n    out["curve_recalculate"]=')
    source=once(source,'    if key=="curve_recalculate":\n        if value', '''    if key=="curve_settings":
        value=_am.validate_curve(value)
        expected=_am.validate_curve(expected)
    elif key=="curve_recalculate":
        if value''')
    source=once(source,'if (key!="adaptive_control" and not state["control_ready"])', 'if (key not in ("adaptive_control","curve_settings") and not state["control_ready"])')
    source=once(source,'            if key=="curve_recalculate":\n                with _am.lock:', '''            if key=="curve_settings":
                try:
                    _am.save_curve(value,expected)
                except _am_sys.modules["_hpi_adaptive_runtime"].SelectionBlocked as exc:
                    return reply({"accepted":False,"reason":str(exc)},409)
            elif key=="curve_recalculate":
                with _am.lock:''')
    return source


def guard_ui(html):
    if 'id="am-guard-settings"' in html:
        return html
    fields=(("water_gap","Niedobór Two [K]",1,5,.1),
            ("water_minutes","Potwierdzenie niedoboru wody [min]",15,90,1),
            ("room_drop","Spadek temperatury domu [K]",.3,1.5,.1),
            ("room_minutes","Potwierdzenie chłodzenia domu [min]",5,30,1),
            ("minimum_room","Minimalna temperatura domu [°C]",10,25,.1),
            ("retry_warmer","Ponów po ociepleniu o [K]",1,5,.1),
            ("recovery_minutes","Stabilizacja przed wznowieniem [min]",10,60,1))
    inputs="".join('<label>'+label+'<input id="am-g-'+key+'" type="number" min="'+str(lo)+'" max="'+str(hi)+'" step="'+str(step)+'" disabled></label>' for key,label,lo,hi,step in fields)
    html=once(html,'<p id="am-experiment"></p>','<p id="am-experiment"></p><details id="am-guard-settings"><summary>Ochrona komfortu podczas testu</summary><p id="am-g-status"></p><p id="am-g-deferred"></p><div style="display:grid;gap:8px;grid-template-columns:repeat(auto-fit,minmax(170px,1fr))">'+inputs+'</div><button id="am-g-save" disabled>Zapisz progi</button><button id="am-g-cancel" disabled>Anuluj</button><p id="am-g-msg" role="status"></p><small>Progi można zmieniać poza aktywnym testem. Gdy zabraknie mocy, ochrona może odłączyć FLimit i wybrać Turbo podczas pracy. Zwykłe zmiany testowe nadal tylko przy postoju. Odłożone próby wrócą przy cieplejszej pogodzie po odzyskaniu komfortu. Bez wymuszania START/STOP.</small></details>')
    html=html.replace('Eksperyment zmienia tryb i FLimit tylko przy potwierdzonym postoju; 3 cykle na konfigurację, bez limitu czasu;', 'Zwykły eksperyment zmienia tryb przy potwierdzonym postoju; ochrona komfortu może zwiększyć moc podczas pracy; 3 cykle na konfigurację;')
    html=html.replace('Test aktywny – automatyczna zmiana konfiguracji przy postoju','Test aktywny – automatyczna zmiana konfiguracji przy postoju; ochrona komfortu włączona')
    js="""
let guardBase=null,guardDirty=false,guardBusy=false,guardMsg="";
const guardKeys=["water_gap","water_minutes","room_drop","room_minutes","minimum_room","retry_warmer","recovery_minutes"];
function guardPaint(v){
 const ex=v&&v.experiment,g=ex&&ex.guard,c=g&&g.settings;
 if(c&&!guardDirty&&!guardBusy){guardBase=c;for(const k of guardKeys)$("am-g-"+k).value=c[k];}
 const locked=!c||guardBusy||v.control==="experiment"||v.pending;
 for(const k of guardKeys)$("am-g-"+k).disabled=locked;
 const conflict=guardDirty&&c&&guardBase&&JSON.stringify(c)!==JSON.stringify(guardBase);
 $("am-g-save").disabled=locked||!guardDirty||!!conflict;
 $("am-g-cancel").disabled=guardBusy||!guardDirty;
 $("am-g-msg").textContent=guardMsg||(g&&g.settings_error)|| (conflict?"Ustawienia zmienione; anuluj i odśwież.":v&&v.control==="experiment"?"Zatrzymaj test, aby zmienić progi.":"");
 $("am-g-status").textContent=g?(g.recovering?"ODZYSKIWANIE KOMFORTU / oczekiwanie":"Ochrona gotowa")+" · punkt odniesienia "+fmt(g.reference)+" °C · niedobór wody "+Math.round(g.water_seconds/60)+" min · chłodzenie domu "+Math.round(g.room_seconds/60)+" min · stabilizacja "+Math.round(g.recovery_seconds/60)+" min":"Brak odczytu";
 $("am-g-deferred").textContent=g&&ex&&Array.isArray(g.deferred)?g.deferred.map((r,i)=>r?ex.levels[i]+": "+(r.reason==="room_shortfall"?"spadek komfortu":"nie osiąga nastawy")+" przy "+fmt(r.outdoor)+" °C"+(r.outdoor==null?" (brak świeżej temperatury; wymaga nowej próby ręcznej)":"; ponów od "+fmt(r.outdoor+c.retry_warmer)+" °C"):"").filter(Boolean).join(" · "):"";
}
for(const k of guardKeys)$("am-g-"+k).addEventListener("input",()=>{guardDirty=true;guardMsg="";guardPaint(amState||{});});
$("am-g-cancel").addEventListener("click",()=>{guardDirty=false;guardMsg="";guardPaint(amState||{});});
$("am-g-save").addEventListener("click",async()=>{
 if(!guardBase||!amState||$("am-g-save").disabled)return;
 const value={};
 for(const k of guardKeys){const el=$("am-g-"+k);if(!el.checkValidity()||el.value.trim()===""){guardMsg="Nieprawidłowy próg";guardPaint(amState);return;}value[k]=Number(el.value);}
 guardBusy=true;guardMsg="Zapisywanie…";guardPaint(amState);
 const ctrl=new AbortController(),timer=setTimeout(()=>ctrl.abort(),15000);
 try{
  const res=await fetch("./api/control",{method:"POST",credentials:"same-origin",cache:"no-store",headers:{"Content-Type":"application/json","X-HaierPi-CSRF":document.querySelector('meta[name="wv-csrf"]').content},body:JSON.stringify({key:"experiment_guard",value,expected:guardBase}),signal:ctrl.signal});
  const body=res.redirected?{}:await res.json();
  if(!res.ok||!body.accepted)throw Error(body.reason||"Zapis odrzucony (HTTP "+res.status+")");
  guardDirty=false;guardMsg="Zapisano. Oczekiwanie na kolejny odczyt.";
 }catch(e){guardMsg=e.message||"Niepotwierdzony zapis";}
 finally{clearTimeout(timer);guardBusy=false;guardPaint(amState||{});}
});
"""
    html=once(html,'function amPaint(a){',js+'\nfunction amPaint(a){')
    html=once(html,' const ex=v.experiment;',' const ex=v.experiment;guardPaint(v);')
    return html

def winter_status_ui(html):
    old='Konfiguracja ukończona: trzy zaakceptowane cykle albo osobna próba ciągła 3 h po stabilizacji.'
    new='Konfiguracja ukończona: trzy czyste cykle albo sześć zapisanych okien po 30 min (również postoje i defrost).'
    if old in html:
        html=once(html,old,new)
    for old,new in (
        ("Bez wymuszania STOP; zwykła zmiana dopiero na naturalnym postoju.",
         "Zmiana na potwierdzonym postoju lub podczas stabilnego CO. Pompa sama decyduje o START i STOP."),
        ("Zwykłe zmiany testowe nadal tylko przy postoju. ", ""),
        ("Zwykły eksperyment zmienia tryb przy potwierdzonym postoju; ochrona komfortu może zwiększyć moc podczas pracy; 3 cykle na konfigurację;",
         "Test zmienia jeden parametr naraz i sprawdza odczyt zwrotny. Pomiar okien po 15 min stabilizacji;"),
        ("Test aktywny – automatyczna zmiana konfiguracji przy postoju; ochrona komfortu włączona",
         "Test aktywny – zmiany przy stabilnym CO lub na postoju"),
    ):
        html=html.replace(old,new)
    if 'amWinterProgress' not in html:
        line=next(l for l in html.splitlines() if '$("am-continuous-status").textContent=' in l)
        html=once(html,line,''' const amWinterProgress=ex&&Array.isArray(ex.windows)?ex.windows:[];
 const amWinterReasons={comfort_or_telemetry:"komfort lub dane",new_context_or_gap:"nowy kontekst / przerwa",weather_target_or_room_range:"zmiana warunków",priority_or_no_demand:"priorytet lub brak zapotrzebowania",insufficient_heating:"brak dostatecznej pracy CO"};
 $("am-continuous-status").textContent=ex&&ex.since?"Bieżące okno: "+Math.round((ex.continuous_seconds||0)/60)+" / 30 min"+(ex.continuous_reason?" · "+(amWinterReasons[ex.continuous_reason]||ex.continuous_reason):"")+" · zapisane: "+ex.levels.map((label,i)=>label+" "+(continuous[i]?6:((amWinterProgress[i]||[]).length))+"/6").join(" | "):"";''')
    # Upgrade the already installed winter UI as well as fresh installs.
    old=' const reasons={comfort_or_telemetry:'
    if old in html:
        html=once(html,old,' const amWinterReasons={comfort_or_telemetry:')
        html=once(html,'(reasons[ex.continuous_reason]||ex.continuous_reason)','(amWinterReasons[ex.continuous_reason]||ex.continuous_reason)')
    html=html.replace('const amWinterReasons={comfort_or_telemetry:"komfort lub dane",new_context_or_gap:',
                      'const amWinterReasons={comfort_or_telemetry:"komfort lub dane",settling:"15 min stabilizacji",new_context_or_gap:')
    return html

def continuous_ui(html):
    if 'id="am-continuous-status"' in html:
        return winter_status_ui(html)
    html=once(html,'<p id="am-test-count"></p>','<p id="am-test-count"></p><p id="am-continuous-status"></p><small>Konfiguracja ukończona: trzy zaakceptowane cykle albo osobna próba ciągła 3 h po stabilizacji. Bez wymuszania STOP; zwykła zmiana dopiero na naturalnym postoju.</small>')
    html=once(html,' $("am-test-count").textContent=total?done+" / "+total+" ukończonych cykli":"Brak danych";',''' const continuous=ex&&Array.isArray(ex.continuous)?ex.continuous:[];
 const completed=ex?ex.counts.filter((n,i)=>n>=ex.per_level||continuous[i]).length:0;
 const units=ex?ex.counts.reduce((a,n,i)=>a+(continuous[i]?ex.per_level:n),0):0;
 $("am-test-progress").max=ex?ex.levels.length:6;
 $("am-test-progress").value=completed;
 $("am-test-count").textContent=ex?completed+" / "+ex.levels.length+" konfiguracji ukończonych · "+done+" pełnych cykli":"Brak danych";
 $("am-continuous-status").textContent=ex&&ex.since?"Próba ciągła: "+Math.round((ex.continuous_seconds||0)/60)+" / 180 min"+(continuous.some(Boolean)?" · zaliczone: "+continuous.map((x,i)=>x?ex.levels[i]:"").filter(Boolean).join(", "):""):"";''')
    return winter_status_ui(html)

def guard_api(source):
    if '    out["experiment_guard"]' in source:
        return source
    source=once(source,'    out["curve_settings"]=_am.curve_settings()','    out["curve_settings"]=_am.curve_settings()\n    out["experiment_guard"]=_am.guard_settings()')
    source=once(source,'    if key=="curve_settings":\n        value=_am.validate_curve(value)', '''    if key=="experiment_guard":
        validator=_am_sys.modules["_hpi_adaptive_policy"].ExperimentGuard.validate
        value=validator(value)
        expected=validator(expected)
    elif key=="curve_settings":
        value=_am.validate_curve(value)''')
    source=once(source,'key not in ("adaptive_control","curve_settings")','key not in ("adaptive_control","curve_settings","experiment_guard")')
    source=once(source,'            if key=="curve_settings":\n                try:', '''            if key=="experiment_guard":
                try:
                    _am.save_experiment_guard(value,expected)
                except _am_sys.modules["_hpi_adaptive_runtime"].SelectionBlocked as exc:
                    return reply({"accepted":False,"reason":str(exc)},409)
            elif key=="curve_settings":
                try:''')
    return source

def status_ui(html):
    old=' $("am-reason").textContent=v.fault||v.reason||"Brak odczytu.";'
    new=' $("am-reason").textContent=v.fault||v.reason_pl||v.reason||"Brak odczytu.";'
    if old in html:
        html=once(html,old,new)
    old=' $("am-risk").textContent=v.risk||"—";'
    new=' $("am-risk").textContent=({paused:"Oczekiwanie",balanced:"Stabilizacja / obserwacja",surplus:"Nadwyżka mocy",shortfall:"Niedobór mocy",cycling_risk:"Ryzyko taktowania",cycling_risk_at_minimum:"Ryzyko taktowania przy minimum",surplus_at_minimum:"Nadwyżka przy minimum",efficiency_probe:"Próba redukcji mocy"})[v.risk]||v.risk||"—";'
    if old in html:
        html=once(html,old,new)
    if 'id="am-return-temp"' not in html:
        html=once(html,'<div class="metric"><span>Prognozowana nadwyżka</span>', '<div class="metric"><span>Twi – powrót</span><strong id="am-return-temp">—</strong></div><div class="metric"><span>Próg STOP (założenie)</span><strong id="am-stop-target">—</strong></div><div class="metric"><span>Do progu STOP</span><strong id="am-stop-margin">—</strong></div><div class="metric"><span>Trend Twi</span><strong id="am-return-trend">—</strong></div><div class="metric"><span>Prognoza Twi względem nastawy</span>')
        html=once(html,' $("am-forecast").textContent=fmt(v.forecast)+" K";', ''' $("am-forecast").textContent=fmt(v.forecast)+" K";
 $("am-return-temp").textContent=fmt(v.return_temp)+" °C";
 $("am-stop-target").textContent=fmt(v.stop_target)+" °C";
 $("am-stop-margin").textContent=fmt(v.stop_margin)+" K";
 $("am-return-trend").textContent=fmt(v.return_trend)+" K/min";''')
    if 'id="am-supply-forecast"' not in html:
        html=once(html,'<span>Próg STOP (założenie)</span>','<span>Próg STOP Two (model +5 K)</span>')
        html=once(html,'<span>Do progu STOP</span>','<span>Do progu STOP Two</span>')
        html=once(html,'<div class="metric"><span>Trend Twi</span>', '<div class="metric"><span>Two – zasilanie</span><strong id="am-supply-temp">—</strong></div><div class="metric"><span>Prognoza Two względem nastawy</span><strong id="am-supply-forecast">—</strong></div><div class="metric"><span>Auto po restarcie</span><strong id="am-resume">—</strong></div><button id="am-cancel-resume" disabled>Anuluj wznowienie Auto</button><div class="metric"><span>Trend Twi</span>')
        html=once(html,' $("am-return-temp").textContent=fmt(v.return_temp)+" °C";', ''' $("am-return-temp").textContent=fmt(v.return_temp)+" °C";
 $("am-supply-temp").textContent=fmt(v.supply_temp)+" °C";
 $("am-supply-forecast").textContent=fmt(v.supply_forecast)+" K";
 $("am-resume").textContent=v.owner_storage_error|| (v.auto_resume_pending?"Oczekuje na dane":v.control==="auto"?"Zapamiętane":"Wyłączone");
 $("am-cancel-resume").disabled=!amState||amBusy||!v.auto_resume_pending;''')
        html=once(html,' if(expected===value||expected===null)return;', ' if(expected===null||(expected===value&&!(key==="adaptive_control"&&value==="manual"&&amState.auto_resume_pending)))return;')
        html=once(html,'$("am-save").addEventListener("click",()=>amSend("adaptive_control",', '$("am-cancel-resume").addEventListener("click",()=>amSend("adaptive_control","manual"));\n$("am-save").addEventListener("click",()=>amSend("adaptive_control",')
    if 'id="am-hysteresis"' not in html:
        html=once(html,'<p id="am-reason"', '<div class="metric"><span>Obserwator histerezy CO (tylko odczyt)</span><strong id="am-hysteresis">—</strong></div><p id="am-hysteresis-time"></p><p id="am-hysteresis-twi"></p><p id="am-hysteresis-two"></p><small>Progi orientacyjne, względem nastawy, z przejść Fset. Oddzielne grupy nastawy, trybu, FLimit i sterowania; bez automatycznej zmiany progów.</small><p id="am-reason"')
        html=once(html,' $("am-reason").textContent=v.fault||v.reason_pl||v.reason||"Brak odczytu.";', ''' const h=v.hysteresis;
 $("am-hysteresis").textContent=h?h.cycles+" / 20 w bieżącym kontekście · "+h.total+" zapisanych łącznie"+(h.storage_error?" · błąd zapisu":""):"—";
 $("am-hysteresis-time").textContent=h?"Od: "+(h.since?new Date(h.since*1000).toLocaleString():"—")+" · zmiana kontekstu: "+(h.changed?new Date(h.changed*1000).toLocaleString():"—"):"—";
 const hs=(x)=>x&&x.start&&x.stop?"START "+fmt(x.start.offset)+" K / STOP "+fmt(x.stop.offset)+" K / pasmo "+fmt(x.width)+" K; MAD STOP "+fmt(x.stop.mad)+" K":"brak pełnych cykli";
 $("am-hysteresis-twi").textContent="Twi: "+hs(h&&h.twi);
 $("am-hysteresis-two").textContent="Two: "+hs(h&&h.two);
 $("am-reason").textContent=v.fault||v.reason_pl||v.reason||"Brak odczytu.";''')
    if 'id="am-hysteresis-mean"' not in html:
        html=once(html,'<p id="am-hysteresis-two"></p>', '<p id="am-hysteresis-two"></p><p id="am-hysteresis-mean"></p><p id="am-hysteresis-extra"></p><p id="am-hysteresis-dwell"></p><small>Czas ponad nastawą / +1 K / +2 K: mediany próbkowanych przedziałów pracy. Średnia Twi/Two jest hipotezą.</small>')
        html=once(html,' $("am-hysteresis-two").textContent="Two: "+hs(h&&h.two);', ''' $("am-hysteresis-two").textContent="Two: "+hs(h&&h.two);
 $("am-hysteresis-mean").textContent="Średnia Twi/Two: "+hs(h&&h.mean);
 const he=h&&h.extended;
 const hv=(x,u)=>x==null?"—":fmt(x)+" "+u;
 $("am-hysteresis-extra").textContent=he?"Rozszerzone cykle: "+he.cycles+" · przed STOP: ΔT "+hv(he.stop_water_delta,"K")+", Fact "+hv(he.stop_fact,"Hz")+", Fset "+hv(he.stop_fset,"Hz")+", na zewnątrz "+hv(he.stop_outdoor,"°C")+" · praca "+hv(he.run_seconds==null?null:he.run_seconds/60,"min"):"—";
 const hd=(k)=>he&&he.above_seconds?[0,1,2].map(b=>hv(he.above_seconds[k][b]==null?null:he.above_seconds[k][b]/60,"min")).join(" / "):"—";
 $("am-hysteresis-dwell").textContent="Ponad progi: Twi "+hd("twi")+" · Two "+hd("two")+" · średnia "+hd("mean");''')
    if 'value="experiment"' not in html:
        html=once(html,'<option value="auto">Auto – eksperymentalne</option>', '<option value="auto">Auto – eksperymentalne</option><option value="experiment">Eksperyment – test konfiguracji</option>')
        html=once(html,'auto:"Adaptive Auto"', 'auto:"Adaptive Auto",experiment:"Eksperyment"')
        html=once(html,'<p id="am-hysteresis-mean"></p>','<p id="am-hysteresis-mean"></p><p id="am-experiment"></p><small>Eksperyment zmienia tryb i FLimit tylko przy potwierdzonym postoju; 3 cykle na konfigurację, bez limitu czasu; zwykła Obserwacja nie zmienia ustawień.</small>')
        html=once(html,' $("am-hysteresis-mean").textContent="Średnia Twi/Two: "+hs(h&&h.mean);',' $("am-hysteresis-mean").textContent="Średnia Twi/Two: "+hs(h&&h.mean);\n const ex=v.experiment;\n $("am-experiment").textContent=ex&&ex.since?"Eksperyment: "+ex.levels.map((x,i)=>x+" "+ex.counts[i]+"/"+ex.per_level).join(" · "):"";'.replace("\n","\n"))
    if 'id="am-start-target"' not in html:
        html=once(html,'<span>Próg STOP Two (model +5 K)</span>','<span>Próg STOP Two (model)</span>')
        html=once(html,'<div class="metric"><span>Do progu STOP Two</span>', '<div class="metric"><span>Próg START (średnia Twi/Two)</span><strong id="am-start-target">—</strong></div><div class="metric"><span>Do START / prognoza</span><strong id="am-start-eta">—</strong></div><p id="am-threshold-model"></p><div class="metric"><span>Do progu STOP Two</span>')
        html=once(html,' $("am-stop-target").textContent=fmt(v.stop_target)+" °C";', ''' const tm=v.threshold_model;
 $("am-start-target").textContent=tm?fmt(tm.start_target)+" °C":"—";
 $("am-start-eta").textContent=tm&&tm.start_margin!=null?fmt(tm.start_margin)+" K"+(tm.start_eta_min==null?"":" / "+fmt(tm.start_eta_min)+" min"):"—";
 $("am-stop-target").textContent=tm?fmt(tm.stop_target)+" °C":"—";
 $("am-threshold-model").textContent=tm?"START "+(tm.start.source==="learned"?"wyuczony":"domyślny")+" ("+tm.start.n+"/8) · STOP "+(tm.stop.source==="learned"?"wyuczony":"domyślny")+" ("+tm.stop.n+"/8)"+(tm.storage_error?" · "+tm.storage_error:""):"";''')
        html=once(html,' $("am-stop-margin").textContent=fmt(v.stop_margin)+" K";',' $("am-stop-margin").textContent=tm&&v.supply_temp!=null?fmt(tm.stop_target-v.supply_temp)+" K":"—";')
    if 'href="/v2/adaptive-report"' not in html:
        html=once(html,'<h3>AntiON-OFF v2</h3>','<h3>AntiON-OFF v2</h3><p><a href="/v2/adaptive-report">Raport Adaptive →</a></p>')
    if 'value="experiment_new"' not in html:
        html=once(html,'<option value="experiment">Eksperyment – test konfiguracji</option>','<option value="experiment">Eksperyment – rozpocznij / wznów</option><option value="experiment_new">Eksperyment – od nowa</option>')
        html=once(html,'<p id="am-experiment"></p>','<p id="am-experiment"></p><p id="am-experiment-checkpoint"></p><small>Po restarcie wybierz Eksperyment, aby wznowić zapisane cykle; nie wznawia się sam. Opcja od nowa zeruje postęp nowej sesji, ale zachowuje archiwum pomiarów. Po zakończeniu przywracana jest konfiguracja z początku sesji.</small>')
        html=once(html,' const ex=v.experiment;', ''' const ex=v.experiment;
 $("am-experiment-checkpoint").textContent=ex?(ex.storage_error|| (ex.resume_available?"Zapisana sesja gotowa do ręcznego wznowienia":v.control==="experiment"?"Sesja w toku":""))+(ex.initial?" · początkowo: "+ex.initial[0]+(ex.initial[1]?" + FLimit":" / OFF"):""):"";''')
    if 'id="am-stop-eta"' not in html:
        html=once(html,'<div class="metric"><span>Do progu STOP Two</span>','<div class="metric"><span>Prognoza STOP Two</span><strong id="am-stop-eta">—</strong></div><div class="metric"><span>Do progu STOP Two</span>')
        html=once(html,' $("am-start-eta").textContent=', ''' $("am-stop-eta").textContent=tm&&tm.stop_eta_min!=null?fmt(tm.stop_eta_min)+" min (model)":"—";
 $("am-start-eta").textContent=''')
    if 'id="am-observer-diagnostics"' not in html:
        html=once(html,'<p id="am-hysteresis-time"></p>','<p id="am-hysteresis-time"></p><p id="am-observer-diagnostics"></p><p id="am-observer-rejections"></p><small>Odrzucone próby od uruchomienia usługi, nie wszystkie cykle pompy. Odczyt diagnostyczny, bez zmiany warunków akceptacji.</small>')
        html=once(html,' const hs=(x)=>', ''' const diag=h&&h.diagnostics;
 const reasons={target_changed:"zmiana nastawy",context_changed:"zmiana konfiguracji / sterowania",short_idle:"za krótki postój",short_run:"za krótka praca",no_actual_run:"brak pracy Fact",restart_before_stop_confirmed:"ponowny START przed potwierdzeniem STOP",defrost:"odszranianie",dhw:"CWU",fault:"błąd pompy",protection:"ochrona / serwis",priority_zone:"strefa priorytetowa",target_mismatch:"różnica nastawy i krzywej",co_disabled:"CO wyłączone",no_demand:"brak zapotrzebowania",pending_write:"oczekiwanie na odczyt zwrotny",sample_gap:"luka pomiarowa",frame_gap:"niespójne ramki",telemetry_unavailable:"brak świeżej telemetrii",ineligible:"warunki niekwalifikujące",invalid_sample:"nieprawidłowa próbka"};
 const phases={blocked:"wstrzymany",waiting:"oczekiwanie",confirming_stop:"potwierdzanie postoju",running_candidate:"obserwacja pełnego cyklu",running_untracked:"praca bez zarejestrowanego START",idle:"postój"};
 const reasonLabel=x=>reasons[x]||x||"—";
 $("am-observer-diagnostics").textContent=diag?"Obserwator: "+(phases[diag.phase]||diag.phase)+(diag.blocker?" · "+reasonLabel(diag.blocker):"")+" · odrzucone próby: "+diag.rejected:"";
 $("am-observer-rejections").textContent=diag?Object.entries(diag.reasons||{}).sort((a,b)=>b[1]-a[1]).map(([k,n])=>reasonLabel(k)+": "+n).join(" · ")+(diag.last_rejection?" | ostatnia: "+reasonLabel(diag.last_rejection.reason)+(diag.last_rejection.detail?" ("+diag.last_rejection.detail+")":""):""):"";
 const hs=(x)=>''')
    if 'id="am-storage-diagnostics"' not in html:
        html=once(html,'<p id="am-experiment"></p>','<p id="am-experiment"></p><details><summary>Diagnostyka systemowa RAM / SD</summary><p id="am-storage-diagnostics"></p><p id="am-storage-files"></p><small>Zapisy procesu od uruchomienia, nie fizyczne zużycie karty SD. Bez zapisywania historii diagnostyki.</small></details>')
        html=once(html,' const ex=v.experiment;', ''' const sd=v.storage_diagnostics||{};
 const mib=x=>Number.isFinite(x)?(x/1048576).toFixed(2)+" MiB":"—";
 $("am-storage-diagnostics").textContent="RAM: "+mib(sd.VmRSS_bytes)+" · maksimum: "+mib(sd.VmHWM_bytes)+" · wolne: "+mib(sd.disk_free_bytes)+" / "+mib(sd.disk_total_bytes)+" · zapisy procesu: "+mib(sd.write_bytes_bytes)+" · średnio: "+mib(sd.write_bytes_per_day)+"/dobę · wątki: "+(sd.threads??"—")+" · FD: "+(sd.open_fds??"—");
 $("am-storage-files").textContent=Object.entries(sd.state_files||{}).map(([k,n])=>k+": "+mib(n)).join(" · ");
 if(sd.serial && Object.keys(sd.serial).length){const x=sd.serial;$("am-storage-files").textContent+=" · RS485: "+x.valid+" poprawnych / "+x.crc_errors+" CRC / "+x.short_frames+" niepełnych / "+x.reconnects+" ponownych otwarć / "+x.write_timeouts+" timeoutów zapisu";}
 const ex=v.experiment;''')
    # Upgrade installed dashboards too, not only new installations.
    if "sd.write_bytes_per_day" not in html:
        html=once(html,'+" · zapisy procesu: "+mib(sd.write_bytes_bytes);','+" · zapisy procesu: "+mib(sd.write_bytes_bytes)+" · średnio: "+mib(sd.write_bytes_per_day)+"/dobę · wątki: "+(sd.threads??"—")+" · FD: "+(sd.open_fds??"—");')
    if "sd.serial &&" not in html:
        html=once(html,' $("am-storage-files").textContent=Object.entries(sd.state_files||{}).map(([k,n])=>k+": "+mib(n)).join(" · ");', ''' $("am-storage-files").textContent=Object.entries(sd.state_files||{}).map(([k,n])=>k+": "+mib(n)).join(" · ");
 if(sd.serial && Object.keys(sd.serial).length){const x=sd.serial;$("am-storage-files").textContent+=" · RS485: "+x.valid+" poprawnych / "+x.crc_errors+" CRC / "+x.short_frames+" niepełnych / "+x.reconnects+" ponownych otwarć / "+x.write_timeouts+" timeoutów zapisu";}''')
    # Presentation only: keep control values and runtime policy unchanged.
    if 'id="am-test-progress"' not in html:
        html=html.replace('Auto – eksperymentalne</option>', 'Auto – regulacja adaptacyjna</option>')
        html=html.replace('Eksperyment – rozpocznij / wznów</option>', 'Test aktywny – rozpocznij / wznów</option>')
        html=html.replace('Eksperyment – od nowa</option>', 'Test aktywny – od nowa</option>')
        html=html.replace('Auto jest eksperymentalne.', 'Auto reguluje moc; Test aktywny porównuje konfiguracje. Obserwacja nie zmienia konfiguracji przez Adaptive.')
        html=once(html,'<p id="am-experiment"></p>','<p id="am-experiment"></p><p id="am-test-status" role="status"></p><label>Postęp testu <progress id="am-test-progress" max="18" value="0" style="width:100%"></progress></label><p id="am-test-count"></p><small>Aby przerwać test, wybierz inny tryb sterowania. Zapisany postęp można wznowić.</small>')
        html=once(html,' const ex=v.experiment;', ''' const ex=v.experiment;
 const total=ex&&Array.isArray(ex.levels)?ex.levels.length*ex.per_level:0;
 const done=ex&&Array.isArray(ex.counts)?ex.counts.reduce((a,b)=>a+b,0):0;
 $("am-test-progress").max=total||18;
 $("am-test-progress").value=done;
 $("am-test-count").textContent=total?done+" / "+total+" ukończonych cykli":"Brak danych";
 $("am-test-status").textContent=!amState?"Brak odczytu":v.control==="experiment"?(v.activation_blocker?"Test wybrany – "+v.activation_blocker:"Test aktywny – automatyczna zmiana konfiguracji przy postoju"):v.control==="auto"?"Auto – regulacja adaptacyjna, nie test":ex&&ex.resume_available?"Test nieaktywny – można wznowić":"Test nieaktywny";''')
        html=html.replace('auto:"Adaptive Auto",experiment:"Eksperyment"', 'auto:"Regulacja adaptacyjna",experiment:"Test aktywny"')
    if 'id="am-recent-decisions"' not in html:
        html=once(html,'<p id="am-experiment"></p>','<p id="am-experiment"></p><details id="am-recent-decisions"><summary>Ostatnie decyzje i potwierdzenia</summary><button id="am-decisions-refresh">Odśwież decyzje</button><p id="am-decisions-status" role="status"></p><ol id="am-decisions-list"></ol><small>Ostatnie 10 zdarzeń z istniejącego raportu. Odczyt na żądanie, bez dodatkowych zapisów.</small></details>')
        html=once(html,'function amPaint(a){', '''async function amRefreshDecisions(){
 const b=$("am-decisions-refresh"),status=$("am-decisions-status"),list=$("am-decisions-list");
 if(b.disabled)return;
 b.disabled=true;list.replaceChildren();status.textContent="Odczyt…";
 const ctrl=new AbortController(),timer=setTimeout(()=>ctrl.abort(),10000);
 try{
  const r=await fetch("/v2/api/adaptive-report",{cache:"no-store",credentials:"same-origin",signal:ctrl.signal});
  if(!r.ok||r.redirected)throw Error("Brak dostępu do raportu");
  const d=await r.json(),events=Array.isArray(d.events)?d.events.slice(-10).reverse():[];
  for(const e of events){
   const li=document.createElement("li");
   li.textContent=new Date(e.at*1000).toLocaleString()+" · "+e.kind+" · "+e.owner+" · "+e.detail;
   list.append(li);
  }
  status.textContent=events.length?"Odczyt: "+new Date().toLocaleTimeString():"Brak zdarzeń";
 }catch(e){status.textContent="Nie udało się odczytać decyzji: "+e.message;}
 finally{clearTimeout(timer);b.disabled=false;}
}
$("am-decisions-refresh").addEventListener("click",amRefreshDecisions);
$("am-recent-decisions").addEventListener("toggle",()=>{if($("am-recent-decisions").open)amRefreshDecisions();});
function amPaint(a){''')
    html=html.replace("Legacy pozostaje domyślne po restarcie.","Zapisany Auto wraca po restarcie po weryfikacji danych.")
    html=continuous_ui(guard_ui(html))
    # Boot continuation is also applied when migrating an installed page.
    html=html.replace('Auto po restarcie</span>', 'Sterowanie po restarcie</span>')
    html=html.replace('Anuluj wznowienie Auto', 'Anuluj wznowienie')
    html=html.replace('Po restarcie wybierz Eksperyment, aby wznowić zapisane cykle; nie wznawia się sam.', 'Aktywny test wznawia się po restarcie po sprawdzeniu świeżych danych. Zatrzymany ręcznie nie wznawia się sam. Niedokończone okno zachowuje zmierzony czas, jeśli warunki pozostają zgodne; przerwa nie jest liczona.')
    html=html.replace('v.auto_resume_pending?"Oczekuje na dane":v.control==="auto"?"Zapamiętane":"Wyłączone"', 'v.experiment_resume_pending?"Test – oczekuje na dane":v.auto_resume_pending?"Auto – oczekuje na dane":["auto","experiment"].includes(v.control)?"Zapamiętane":"Wyłączone"')
    html=html.replace('||!v.auto_resume_pending;', '||!(v.auto_resume_pending||v.experiment_resume_pending);')
    html=html.replace('&&amState.auto_resume_pending)))', '&&(amState.auto_resume_pending||amState.experiment_resume_pending))))')
    if 'v.experiment_resume_pending?"Automatyczne wznowienie oczekuje na dane"' not in html:
        html=html.replace('ex.resume_available?"Zapisana sesja gotowa do ręcznego wznowienia"', 'v.experiment_resume_pending?"Automatyczne wznowienie oczekuje na dane":ex.resume_available?"Zapisana sesja gotowa do ręcznego wznowienia"')
    if 'id="am-window-checkpoint"' not in html:
        html=once(html,'<p id="am-experiment-checkpoint"></p>','<p id="am-experiment-checkpoint"></p><p id="am-window-checkpoint"></p>')
        html=once(html,' $("am-experiment-checkpoint").textContent=', ' $("am-window-checkpoint").textContent=ex&&ex.checkpoint_seconds>0?"Zapis okna: "+fmt(ex.checkpoint_seconds/60)+" / 30 min"+(ex.restoring_window?" · oczekiwanie na stabilizację po restarcie":""):"";\n $("am-experiment-checkpoint").textContent=')

    # Upgrade legacy descriptions on existing installations too.
    html=html.replace("Eksperyment zmienia tryb i FLimit tylko przy potwierdzonym postoju; 3 cykle na konfigurację, maks. 7 dni;", "Test zmienia tryb i FLimit na potwierdzonym postoju lub podczas stabilnego CO; 3 cykle albo 6 okien na konfigurację, maks. 7 dni;")
    html=html.replace("Eksperyment zmienia tryb i FLimit tylko przy potwierdzonym postoju; 3 cykle na konfigurację, bez limitu czasu;", "Test zmienia tryb i FLimit na potwierdzonym postoju lub podczas stabilnego CO; 3 cykle albo 6 okien na konfigurację;")
    html=html.replace("STOP.Aby", "STOP. Aby")
    html=html.replace("sesji.Eksperyment", "sesji. Eksperyment")
    if 'id="am-capacity-state"' not in html:
        html=once(html,'<p id="am-reason"', '<div class="metric"><span>Sprężarka Fact / Fset</span><strong id="am-capacity-freq">—</strong></div><div class="metric"><span>Limit odniesienia / wykorzystanie Fact</span><strong id="am-capacity-limit">—</strong></div><div class="metric"><span>Nastawa minus Two</span><strong id="am-capacity-deficit">—</strong></div><div class="metric"><span>Ocena pracy CO</span><strong id="am-capacity-state">—</strong></div><div class="metric"><span>Czas bieżącego stanu (test)</span><strong id="am-capacity-time">—</strong></div><small>Limit odniesienia z historii tej instalacji, nie fabryczna gwarancja. Niedobór oznacza różnicę temperatur; nie jest pomiarem mocy cieplnej. Czas stanu liczony od ostatniej zmiany lub przerwy w danych.</small><p id="am-reason"')
        html=once(html,' $("am-reason").textContent=v.fault||v.reason_pl||v.reason||"Brak odczytu.";',''' const cap=v.capacity_live;
 const capLabels={unavailable:"Poza oceną CO / brak danych",idle:"Postój",transition:"Rozruch / zmiana obrotów",unknown_limit:"Nieznany limit",modulating_sufficient:"Modulacja – bez niedoboru Two",modulating_shortfall:"Modulacja – niedobór Two",limited_sufficient:"Na limicie – bez niedoboru Two",limited_shortfall:"Na limicie – niedobór Two"};
 const capNum=(x,d=0)=>Number.isFinite(x)?x.toFixed(d).replace(".",","):"—";
 $("am-capacity-freq").textContent=cap?capNum(cap.fact)+" / "+capNum(cap.fset)+" Hz":"—";
 $("am-capacity-limit").textContent=cap?capNum(cap.limit_hz)+" Hz / "+capNum(cap.utilization_pct)+"%":"—";
 $("am-capacity-deficit").textContent=cap&&Number.isFinite(cap.deficit_k)?capNum(cap.deficit_k,1)+" K":"—";
 $("am-capacity-state").textContent=cap?(capLabels[cap.state]||"—"):"—";
 $("am-capacity-time").textContent=cap&&Number.isFinite(cap.state_seconds)?capNum(cap.state_seconds/60,1)+" min":"—";
 $("am-reason").textContent=v.fault||v.reason_pl||v.reason||"Brak odczytu.";''')
    return html

def report_api(source):
    if 'def _wv_adaptive_report_page():' in source:
        return source
    return once(source,"# HOME-IOT WEB UI V2 END","_WV_ADAPTIVE_REPORT_HTML = \"<!doctype html><html lang=\\\"pl\\\"><head><meta charset=\\\"utf-8\\\"><meta name=\\\"viewport\\\" content=\\\"width=device-width,initial-scale=1\\\"><title>Raport Adaptive</title><style>\\n:root{color-scheme:light dark;--line:#8795a24d;--accent:#168b87}body{font:15px system-ui;margin:0}main{max-width:1180px;margin:auto;padding:16px}a{color:inherit}header,.row{display:flex;flex-wrap:wrap;gap:12px;align-items:center}h1{font-size:25px}h2{font-size:18px}article{border:1px solid var(--line);border-radius:12px;padding:14px;margin:12px 0}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px}.kpi{padding:10px;border:1px solid var(--line);border-radius:8px}.kpi b{display:block;font-size:26px}small{opacity:.8}.scroll{overflow:auto;max-height:430px}table{border-collapse:collapse;width:100%;font-size:13px}th,td{text-align:left;padding:8px;border-bottom:1px solid var(--line);white-space:nowrap}th{position:sticky;top:0;background:Canvas}button{font:inherit;padding:8px}progress{width:100%;accent-color:var(--accent)}.bar{display:grid;grid-template-columns:115px 1fr 70px;gap:8px;align-items:center;margin:5px 0}</style></head>\\n<body><main><header><a href=\\\"/v2/\\\">← Pulpit</a><h1>Raport Adaptive</h1></header><div class=\\\"row\\\"><button id=\\\"refresh\\\">Odśwież</button><a href=\\\"/v2/api/adaptive-report\\\">JSON</a><a href=\\\"/v2/api/adaptive-report.csv?kind=groups\\\">CSV pomiary</a><a href=\\\"/v2/api/adaptive-report.csv?kind=learning\\\">CSV uczenie</a><a href=\\\"/v2/api/adaptive-report.csv?kind=events\\\">CSV decyzje</a></div><p id=\\\"status\\\" role=\\\"status\\\">Oczekiwanie na dane</p>\\n<article><h2>Uczenie</h2><div class=\\\"grid\\\" id=\\\"kpis\\\"></div><p id=\\\"saved\\\"></p><div id=\\\"scores\\\"></div><small>Oceny nowych obserwacji od włączenia raportu, nie od początku pracy pompy. Dodatnia ocena oznacza nadal obecną nadwyżkę lub ryzyko STOP, nie oszczędność energii.</small></article>\\n<article><h2>Praca CO — Legacy i Auto</h2><div class=\\\"scroll\\\"><table id=\\\"owners\\\"></table></div><small>Obserwowane godziny wyłącznie w normalnym CO z zapotrzebowaniem i świeżymi danymi. Starty według Fset, czas cyklu od Fset START do STOP z potwierdzoną pracą Fact. Zmiany trybu/FLimit nie przerywają cyklu; luki, zmiany właściciela, pasma nastawy i priorytety przerywają. Nie są to pełne dobowe liczniki.</small></article>\\n<article><h2>Porównanie w podobnych warunkach</h2><div class=\\\"scroll\\\"><table id=\\\"compare\\\"></table></div><small>Grupy: temperatura zewnętrzna co 5 K i nastawa co 3 K. Tylko grupy z oboma właścicielami. Porównanie obserwacyjne, nie dowód przyczynowy. Brak danych historycznych sprzed instalacji raportu.</small></article>\\n<article><h2>Starty i pokrycie danych według dni (UTC)</h2><div class=\\\"scroll\\\"><table id=\\\"days\\\"></table></div></article>\\n<article><h2>Wykorzystanie konfiguracji Auto podczas pracy Fact</h2><div id=\\\"levels\\\"></div></article>\\n<article><h2>Wyuczone konteksty</h2><div class=\\\"scroll\\\"><table id=\\\"learning\\\"></table></div><small>Minimum 3 obserwacje przed dostrojeniem; wartości są ograniczone do zakresu regulatora. Ocena jest średnią ważoną wykładniczo.</small></article>\\n<article><h2>Ostatnie decyzje i potwierdzenia</h2><div class=\\\"scroll\\\"><table id=\\\"events\\\"></table></div><small>Rejestrowane polecenia Auto, odczyt zwrotny, błędy, wybór sterowania i oceny uczenia. Polecenie nie oznacza potwierdzenia. Maksymalnie 512 zdarzeń.</small></article>\\n</main><script>\\nconst el=id=>document.getElementById(id), num=(x,d=1)=>Number.isFinite(x)?x.toFixed(d):\\\"—\\\", dt=x=>x==null?\\\"—\\\":new Date(x*1000).toLocaleString(), day=x=>new Date(x*86400000).toISOString().slice(0,10);\\nfunction node(tag,text){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;return n}\\nfunction table(id,head,rows){const t=el(id);t.replaceChildren();const h=node(\\\"thead\\\"),tr=node(\\\"tr\\\");head.forEach(x=>tr.append(node(\\\"th\\\",x)));h.append(tr);t.append(h);const b=node(\\\"tbody\\\");if(!rows.length){const r=node(\\\"tr\\\"),c=node(\\\"td\\\",\\\"Brak danych\\\");c.colSpan=head.length;r.append(c);b.append(r)}else rows.forEach(v=>{const r=node(\\\"tr\\\");v.forEach(x=>r.append(node(\\\"td\\\",x)));b.append(r)});t.append(b)}\\nconst empty=()=>({coverage_s:0,running_s:0,starts:0,completed:0,run_s:0,levels_s:[0,0,0,0,0,0]});\\nfunction add(a,b){for(const k of [\\\"coverage_s\\\",\\\"running_s\\\",\\\"starts\\\",\\\"completed\\\",\\\"run_s\\\"])a[k]+=b[k];b.levels_s.forEach((v,i)=>a.levels_s[i]+=v);return a}\\nfunction stats(b){return [num(b.coverage_s/3600),b.starts,b.completed,b.completed?num(b.run_s/b.completed/60):\\\"—\\\",b.coverage_s?num(b.starts*3600/b.coverage_s,2):\\\"—\\\"]}\\nfunction bar(parent,label,v,total){const r=node(\\\"div\\\");r.className=\\\"bar\\\";const p=node(\\\"progress\\\");p.max=total||1;p.value=v;r.append(node(\\\"span\\\",label),p,node(\\\"span\\\",total?num(v/total*100)+\\\"%\\\":\\\"—\\\"));parent.append(r)}\\nfunction paint(d){\\nel(\\\"status\\\").textContent=\\\"Dane od \\\"+dt(d.since)+\\\" · ostatni zapis raportu \\\"+dt(d.saved_at)+(d.unsaved?\\\" · nowe dane w RAM\\\":\\\"\\\")+(d.storage_error?\\\" · \\\"+d.storage_error:\\\"\\\")+\\\" · do \\\"+d.retention_days+\\\" dni, maks. 2048 grup\\\";\\nconst l=d.learning,k=el(\\\"kpis\\\");k.replaceChildren();for(const [a,b] of [[\\\"Konteksty\\\",l.contexts+\\\" / \\\"+l.capacity],[\\\"Obserwacje w pamięci\\\",l.observations],[\\\"Dostrojone\\\",l.rows.filter(x=>x.tuned).length]]){const box=node(\\\"div\\\");box.className=\\\"kpi\\\";box.append(node(\\\"small\\\",a),node(\\\"b\\\",b));k.append(box)}\\nel(\\\"saved\\\").textContent=\\\"Ostatni zapis uczenia: \\\"+dt(l.saved_at)+(l.unsaved?\\\" · nowe dane w RAM\\\":\\\"\\\")+(l.storage_error?\\\" · \\\"+l.storage_error:\\\"\\\");\\nconst sc=el(\\\"scores\\\");sc.replaceChildren();const total=Object.values(d.scores).reduce((a,b)=>a+b,0);for(const [key,name] of [[\\\"1\\\",\\\"Nadwyżka\\\"],[\\\"0\\\",\\\"Neutralne\\\"],[\\\"-1\\\",\\\"Niedobór\\\"]])bar(sc,name,d.scores[key],total);\\nconst owners={},groups={},days={};for(const b of d.groups){add(owners[b.owner]??=empty(),b);const g=groups[b.outdoor_band+\\\":\\\"+b.target_band]??={out:b.outdoor_band,target:b.target_band};add(g[b.owner]??=empty(),b);add(days[b.day+\\\":\\\"+b.owner]??=empty(),b)}\\nconst head=[\\\"Godz. obserw.\\\",\\\"Starty\\\",\\\"Pełne cykle\\\",\\\"Śr. cykl min\\\",\\\"Starty / godz.\\\"];\\ntable(\\\"owners\\\",[\\\"Właściciel\\\",...head],Object.entries(owners).map(([k,b])=>[k,...stats(b)]));\\ntable(\\\"compare\\\",[\\\"Zewn. od °C\\\",\\\"Nastawa od °C\\\",\\\"Legacy godz.\\\",\\\"Auto godz.\\\",\\\"Legacy cykle\\\",\\\"Auto cykle\\\",\\\"Legacy min\\\",\\\"Auto min\\\",\\\"Legacy starty/h\\\",\\\"Auto starty/h\\\"],Object.values(groups).filter(g=>g.legacy&&g.auto&&g.legacy.coverage_s>0&&g.auto.coverage_s>0).map(g=>[g.out,g.target,stats(g.legacy)[0],stats(g.auto)[0],g.legacy.completed,g.auto.completed,stats(g.legacy)[3],stats(g.auto)[3],stats(g.legacy)[4],stats(g.auto)[4]]));\\ntable(\\\"days\\\",[\\\"Dzień\\\",\\\"Właściciel\\\",...head],Object.entries(days).sort((a,b)=>b[0].localeCompare(a[0])).map(([k,b])=>{const [n,o]=k.split(\\\":\\\");return [day(+n),o,...stats(b)]}));\\nconst lv=el(\\\"levels\\\");lv.replaceChildren();const auto=owners.auto||empty(),sum=auto.levels_s.reduce((a,b)=>a+b,0);d.levels.forEach((x,i)=>bar(lv,x,auto.levels_s[i],sum));\\ntable(\\\"learning\\\",[\\\"Zewn. od\\\",\\\"Nastawa od\\\",\\\"Zmiana\\\",\\\"n\\\",\\\"Ocena\\\",\\\"Δ Hz\\\",\\\"Potw. s\\\",\\\"Nadwyżka K\\\",\\\"Wczesna K\\\",\\\"Prognoza min\\\",\\\"Aktualizacja\\\"],l.rows.map(x=>[x.outdoor_band,x.target_band,x.transition,x.n,num(x.score,2),num(x.delta_hz),num(x.down_confirm),num(x.surplus_band,2),num(x.early_surplus,2),num(x.forecast_min,2),dt(x.last)]));\\ntable(\\\"events\\\",[\\\"Czas\\\",\\\"Typ\\\",\\\"Właściciel\\\",\\\"Szczegóły\\\"],d.events.slice().reverse().map(x=>[dt(x.at),x.kind,x.owner,x.detail]));\\n}\\nasync function refresh(){const b=el(\\\"refresh\\\");b.disabled=true;try{const r=await fetch(\\\"/v2/api/adaptive-report\\\",{cache:\\\"no-store\\\",credentials:\\\"same-origin\\\"});if(!r.ok||r.redirected)throw Error(\\\"Brak dostępu lub sesja wygasła\\\");paint(await r.json())}catch(e){el(\\\"status\\\").textContent=\\\"Nie udało się odczytać raportu: \\\"+e.message}finally{b.disabled=false}}\\nel(\\\"refresh\\\").addEventListener(\\\"click\\\",refresh);refresh();\\n</script></body></html>\"\n\n@app.route(\"/v2/adaptive-report\", methods=[\"GET\"])\n@login_required\ndef _wv_adaptive_report_page():\n    return _wv_headers(_wv_Response(_WV_ADAPTIVE_REPORT_HTML,mimetype=\"text/html\"))\n\n@app.route(\"/v2/api/adaptive-report\", methods=[\"GET\"])\n@login_required\ndef _wv_adaptive_report_json():\n    return _wv_headers(_wv_jsonify(_am.report_view()))\n\n@app.route(\"/v2/api/adaptive-report.csv\", methods=[\"GET\"])\n@login_required\ndef _wv_adaptive_report_csv():\n    import csv,io\n    kind=_wv_request.args.get(\"kind\",\"groups\")\n    data=_am.report_view()\n    if kind==\"groups\":\n        rows=[dict({k:v for k,v in b.items() if k!=\"levels_s\"},**{\"level_\"+str(i)+\"_s\":v for i,v in enumerate(b[\"levels_s\"])}) for b in data[\"groups\"]]\n        fields=[\"day\",\"owner\",\"outdoor_band\",\"target_band\",\"coverage_s\",\"running_s\",\"starts\",\"completed\",\"run_s\"]+[\"level_\"+str(i)+\"_s\" for i in range(6)]\n    elif kind==\"learning\":\n        rows=data[\"learning\"][\"rows\"]\n        fields=[\"context\",\"outdoor_band\",\"target_band\",\"transition\",\"n\",\"score\",\"delta_hz\",\"delta_error\",\"return_trend\",\"last\",\"tuned\",\"down_confirm\",\"surplus_band\",\"early_surplus\",\"forecast_min\"]\n    elif kind==\"events\":\n        rows=data[\"events\"]\n        fields=[\"at\",\"kind\",\"owner\",\"detail\"]\n    else:\n        return _wv_headers(_wv_Response(\"Unknown report kind\",status=400))\n    out=io.StringIO()\n    writer=csv.DictWriter(out,fieldnames=fields,extrasaction=\"ignore\")\n    writer.writeheader()\n    writer.writerows(rows)\n    response=_wv_Response(out.getvalue(),mimetype=\"text/csv\")\n    response.headers[\"Content-Disposition\"]='attachment; filename=\"adaptive-'+kind+'.csv\"'\n    return _wv_headers(response)\n\n# HOME-IOT WEB UI V2 END")

def threshold_report_api(source):
    source=report_api(source)
    line=next(l for l in source.splitlines() if l.startswith("_WV_ADAPTIVE_REPORT_HTML = "))
    html=ast.literal_eval(line.split("=",1)[1].strip())
    if 'id="thresholds"' in html:
        return source
    html=once(html,'<article><h2>Wyuczone konteksty</h2>','<article><h2>Model START / STOP</h2><p id="threshold-status"></p><div class="scroll"><table id="thresholds"></table></div><small>Minimum 8 zgodnych przejść na konfigurację i pasmo nastawy. START: średnia tylko przy zgodnych Twi/Two; STOP: Two. Brak zgodności oznacza powrót do modelu domyślnego. Nie jest to fabryczna histereza.</small></article><article><h2>Wyuczone konteksty</h2>')
    html=once(html,'const l=d.learning,k=el("kpis");','const th=d.thresholds;el("threshold-status").textContent=th?"Ostatni zapis "+dt(th.saved_at)+(th.unsaved?" · RAM":"")+(th.storage_error?" · "+th.storage_error:""):"—";table("thresholds",["Przejście","Tryb","FLimit","Nastawa od","n","Twi K","Two K","MAD K","Model K","Źródło"],(th?th.groups:[]).map(x=>[x.edge,x.preset,x.flimit?"ON":"OFF",x.target_band,x.n,num(x.twi_median,2),num(x.two_median,2),num(x.mad,2),num(x.offset,2),x.source==="learned"?"Wyuczony":"Domyślny"]));const l=d.learning,k=el("kpis");')
    return once(source,line,"_WV_ADAPTIVE_REPORT_HTML = "+repr(html))

def performance_report_api(source):
    source=threshold_report_api(source)
    line=next(l for l in source.splitlines() if l.startswith("_WV_ADAPTIVE_REPORT_HTML = "))
    html=ast.literal_eval(line.split("=",1)[1].strip())
    if 'id="run-kpis"' not in html:
        html=once(html,'<article><h2>Praca CO — Legacy i Auto</h2>','<article><h2>Cel: ciągła praca bez STOP</h2><div class="grid" id="run-kpis"></div><small>Ciągłość potwierdzana przez dodatnie Fset i Fact w kolejnych próbkach. Zmiany trybu i nastawy nie zerują pomiaru; przerwy w danych, priorytet i zmiana właściciela zerują. Rekord to dolna granica czasu, nie pełny cykl. Godziny ponad pierwszą godzinę oznaczają czas od 61. minuty każdego obserwowanego odcinka. Brak danych sprzed włączenia tego pomiaru.</small></article><article><h2>Praca CO — Legacy i Auto</h2>')
        html=once(html,'<h2>Wykorzystanie konfiguracji Auto podczas pracy Fact</h2><div id="levels"></div>','<h2>Wykorzystanie konfiguracji Auto podczas pracy Fact</h2><div id="levels"></div><div class="scroll"><table id="level-details"></table></div><small>Procent liczony względem sumy zarejestrowanego czasu pracy Fact w sześciu konfiguracjach, nie względem całej doby.</small>')
        html=once(html,'<div class="scroll"><table id="thresholds"></table></div>','<div class="scroll"><table id="thresholds"></table></div><details><summary>Zapisane pomiary użyte do obliczeń</summary><p><a href="/v2/api/adaptive-report.csv?kind=thresholds">CSV progi</a> · <a href="/v2/api/adaptive-report.csv?kind=threshold_samples">CSV pomiary progów</a></p><div class="scroll"><table id="threshold-samples"></table></div></details>')
        html=once(html,'const empty=()=>({coverage_s:0,running_s:0,starts:0,completed:0,run_s:0,levels_s:[0,0,0,0,0,0]});','const empty=()=>({coverage_s:0,running_s:0,starts:0,completed:0,run_s:0,levels_s:[0,0,0,0,0,0],max_continuous_s:0,beyond_hour_s:0});')
        html=once(html,'b.levels_s.forEach((v,i)=>a.levels_s[i]+=v);return a','b.levels_s.forEach((v,i)=>a.levels_s[i]+=v);a.max_continuous_s=Math.max(a.max_continuous_s,b.max_continuous_s||0);a.beyond_hour_s+=b.beyond_hour_s||0;return a')
        html=once(html,'d.levels.forEach((x,i)=>bar(lv,x,auto.levels_s[i],sum));','''d.levels.forEach((x,i)=>bar(lv,x,auto.levels_s[i],sum));
table("level-details",["Tryb / FLimit","Godziny","Udział"],d.levels.map((x,i)=>[x,num(auto.levels_s[i]/3600,2),sum?num(auto.levels_s[i]*100/sum,2)+"%":"—"]));
const run=el("run-kpis");run.replaceChildren();const st=d.current_streak;
for(const [a,b] of [["Bieżąca ciągła praca Auto",st&&st.owner==="auto"?num(st.seconds/3600,2)+" h":"—"],["Rekord Auto",auto.max_continuous_s?num(auto.max_continuous_s/3600,2)+" h":"—"],["Rekord Legacy",owners.legacy&&owners.legacy.max_continuous_s?num(owners.legacy.max_continuous_s/3600,2)+" h":"—"],["Auto – godziny ponad 1 h ciągłości",num(auto.beyond_hour_s/3600,2)+" h"],["Auto – czas pracy Fact",num(auto.running_s/3600,2)+" h"]]){const k=node("div");k.className="kpi";k.append(node("small",a),node("b",b));run.append(k)}
const ts=(d.thresholds?d.thresholds.groups:[]).flatMap(g=>(g.samples||[]).map(x=>[x.at,g.edge,g.preset,g.flimit?"ON":"OFF",g.target_band,x.twi_offset,x.two_offset]));ts.sort((a,b)=>b[0]-a[0]);table("threshold-samples",["Czas","Przejście","Tryb","FLimit","Nastawa od °C","Twi K","Two K"],ts.map(x=>[dt(x[0]),...x.slice(1,5),num(x[5],3),num(x[6],3)]));''')
        source=once(source,line,"_WV_ADAPTIVE_REPORT_HTML = "+repr(html))
    if 'id="experiment-comparison"' not in html:
        html=once(html,'<article><h2>Uczenie</h2>','<article><h2>Porównanie konfiguracji testu aktywnego</h2><p id="experiment-comparison-status"></p><div class="scroll"><table id="experiment-comparison"></table></div><small>Mediany z zapisanych zaakceptowanych cykli sesji. Fact przy STOP, nie średnia częstotliwość pracy. Brak danych nie oznacza zera. Nie jest to ranking COP ani zużycia energii.</small></article><article><h2>Uczenie</h2>')
        html=once(html,'const run=el("run-kpis");', '''const ec=d.experiment_comparison;
el("experiment-comparison-status").textContent=ec&&ec.since?"Sesja od "+dt(ec.since):"Brak sesji";
const ecNum=(x,k=1)=>x==null?"—":num(x*k,2);
table("experiment-comparison",["Tryb","FLimit","Postęp","Zachowane cykle","Praca min","Fact STOP Hz","Delta T STOP K"],ec?ec.rows.map(x=>[x.mode,x.flimit?"ON":"OFF",x.completed+"/"+ec.per_level,x.retained,ecNum(x.run_seconds,1/60),ecNum(x.stop_fact),ecNum(x.stop_delta)]):[]);
const run=el("run-kpis");''')
        line=next(l for l in source.splitlines() if l.startswith("_WV_ADAPTIVE_REPORT_HTML = "))
        source=once(source,line,"_WV_ADAPTIVE_REPORT_HTML = "+repr(html))
    if "ec.assessment" not in html:
        html=once(html,'ec&&ec.since?"Sesja od "+dt(ec.since):"Brak sesji"','ec&&ec.since?"Sesja od "+dt(ec.since)+(ec.assessment?" · "+ec.assessment:"")+(ec.outdoor_spread!=null?" · rozpiętość temperatur "+num(ec.outdoor_spread,1)+" K":""):"Brak sesji"')
        html=once(html,'["Tryb","FLimit","Postęp","Zachowane cykle","Praca min","Fact STOP Hz","Delta T STOP K"],ec?ec.rows.map(x=>[x.mode,x.flimit?"ON":"OFF",x.completed+"/"+ec.per_level,x.retained,ecNum(x.run_seconds,1/60),ecNum(x.stop_fact),ecNum(x.stop_delta)]):[]','["Tryb","FLimit","Postęp","Zachowane cykle","Praca min","Fact STOP Hz","Delta T STOP K","Na zewnątrz °C","Cykle <10 min"],ec?ec.rows.map(x=>[x.mode,x.flimit?"ON":"OFF",x.completed+"/"+ec.per_level,x.retained,ecNum(x.run_seconds,1/60),ecNum(x.stop_fact),ecNum(x.stop_delta),ecNum(x.outdoor),x.duration_samples?x.short_cycles+"/"+x.duration_samples:"—"]):[]')
        line=next(l for l in source.splitlines() if l.startswith("_WV_ADAPTIVE_REPORT_HTML = "))
        source=once(source,line,"_WV_ADAPTIVE_REPORT_HTML = "+repr(html))
    if 'id="experiment-guard-report"' not in html:
        html=once(html,'<p id="experiment-comparison-status">','<p id="experiment-guard-report"></p><p id="experiment-comparison-status">')
        html=once(html,'const run=el("run-kpis");','''const eg=ec&&ec.guard;
el("experiment-guard-report").textContent=eg?(eg.recovering?"Ochrona komfortu aktywna. ":"")+ec.rows.map(x=>x.deferred?x.mode+(x.flimit?" + FLimit":" / OFF")+": "+(x.deferred.reason==="room_shortfall"?"spadek komfortu":"niedobór Two")+" przy "+ecNum(x.deferred.outdoor)+" °C":"").filter(Boolean).join(" · "):"";
const run=el("run-kpis");''')
        line=next(l for l in source.splitlines() if l.startswith("_WV_ADAPTIVE_REPORT_HTML = "))
        source=once(source,line,"_WV_ADAPTIVE_REPORT_HTML = "+repr(html))
    if 'id="experiment-continuous-report"' not in html:
        html=once(html,'<p id="experiment-comparison-status">','<h3>Próby ciągłe (oddzielnie od cykli)</h3><div class="scroll"><table id="experiment-continuous-report"></table></div><small>3 h normalnej eksploatacji po 15 min stabilizacji, z postojami i odszranianiem. COP netto dotyczy tylko zmierzonych przedziałów.</small><p id="experiment-comparison-status">')
        html=once(html,'const run=el("run-kpis");','''table("experiment-continuous-report",["Tryb","Czas min","Pogoda °C","Nastawa °C","Dom °C","Prąd kWh","Ciepło netto kWh","Pokrycie czasu %","COP próbek"],ec?ec.rows.filter(x=>x.continuous).map(x=>{const c=x.continuous,e=c.energy;return [x.mode+(x.flimit?" + FLimit":" / OFF"),ecNum(c.seconds,1/60),ecNum(c.outdoor_min)+" – "+ecNum(c.outdoor_max),ecNum(c.target_min)+" – "+ecNum(c.target_max),ecNum(c.room_min)+" – "+ecNum(c.room_max),ecNum(e&&e.kwh),ecNum(e&&e.net_heat_kwh),ecNum(e&&e.time_fraction,100),ecNum(e&&e.cop_net)]}):[]);
const run=el("run-kpis");''')
        line=next(l for l in source.splitlines() if l.startswith("_WV_ADAPTIVE_REPORT_HTML = "))
        source=once(source,line,"_WV_ADAPTIVE_REPORT_HTML = "+repr(html))
    if 'winterWindowRows' not in html:
        old='Stabilne 3 h pracy bez STOP i defrostu, po 15 min stabilizacji; COP dotyczy tylko zmierzonych przedziałów. Nie zastępuje bilansu z defrostem.'
        new='3 h normalnej eksploatacji po 15 min stabilizacji, z postojami i odszranianiem. COP netto dotyczy tylko zmierzonych przedziałów.'
        note='Sześć okien po 30 min; zapis po każdym oknie, przerwy nie są wliczane. COP netto tylko przy dostatecznym pokryciu i podobnych warunkach; starty i defrosty są obserwowanymi przejściami.'
        html=once(html,old if old in html else new,note)
        line_js=next(l for l in html.splitlines() if 'table("experiment-continuous-report",' in l)
        html=once(html,line_js,'''const winterWindowRows=ec?ec.rows.flatMap(x=>x.continuous?[{x,c:x.continuous,label:"Suma"}]:(x.windows||[]).map((c,i)=>({x,c,label:"Okno "+(i+1)}))):[];
table("experiment-continuous-report",["Tryb","Próba","Min","Pogoda °C","Nastawa °C","Dom °C","Starty","Krótkie","Defrosty","Defrost min","Prąd kWh","Defrost kWh","Ciepło netto kWh","Pokrycie %","COP netto"],winterWindowRows.map(({x,c,label})=>{const e=c.energy;return [x.mode+(x.flimit?" + FLimit":" / OFF"),label,ecNum(c.seconds,1/60),ecNum(c.outdoor_min)+" – "+ecNum(c.outdoor_max),ecNum(c.target_min)+" – "+ecNum(c.target_max),ecNum(c.room_min)+" – "+ecNum(c.room_max),ecNum(c.starts),ecNum(c.short_cycles),ecNum(c.defrosts),ecNum(c.defrost_seconds,1/60),ecNum(e&&e.kwh),ecNum(e&&e.defrost_kwh),ecNum(e&&e.net_heat_kwh),ecNum(e&&e.time_fraction,100),ecNum(e&&e.cop_net)]}));''')
        line=next(l for l in source.splitlines() if l.startswith("_WV_ADAPTIVE_REPORT_HTML = "))
        source=once(source,line,"_WV_ADAPTIVE_REPORT_HTML = "+repr(html))
    if "function copSourceLabel(" not in html:
        old=next(line for line in html.splitlines() if line.startswith("const winterWindowRows="))
        html=once(html,old,'''function copSourceLabel(e){
 if(!e)return "—";
 const s=e.measurement_source;
 if(!s)return "Źródło niepotwierdzone";
 const flow=s.flow_source==="manual"?s.manual_flow+" m³/h (ręcznie)":(s.flow||"brak");
 return s.source.toUpperCase()+" "+(s.energy||s.power)+" · "+(s.flow_source==="ha"||s.flow_source==="mqtt"?s.flow_source.toUpperCase()+" ":"")+flow;
}
const winterWindowRows=ec?ec.rows.flatMap(x=>{
 const rows=(x.windows||[]).map((c,i)=>({x,c,label:"Okno "+(i+1)}));
 if(x.continuous)rows.push({x,c:x.continuous,label:"Suma"});
 return rows;
}):[];''')
        html=once(html,'"COP netto"],winterWindowRows','"COP netto","Licznik / przepływ"],winterWindowRows')
        html=once(html,'ecNum(e&&e.cop_net)]}));','ecNum(e&&e.cop_net),copSourceLabel(e)]}));')
        line=next(l for l in source.splitlines() if l.startswith("_WV_ADAPTIVE_REPORT_HTML = "))
        source=once(source,line,"_WV_ADAPTIVE_REPORT_HTML = "+repr(html))
    if 'id="passive-diagnostics"' not in html:
        html=once(html,'<article><h2>Uczenie</h2>','<article><h2>Diagnostyka i obserwacja budynku</h2><p id="passive-diagnostics"></p><p id="building-trend"></p><small>Trend temperatury pomieszczenia z maksymalnie 120 świeżych przedziałów w RAM. Nie jest modelem strat ciepła ani podstawą automatycznego sterowania.</small></article><article><h2>Uczenie</h2>')
        html=once(html,'const run=el("run-kpis");', '''const pd=d.diagnostics,bt=pd&&pd.building;
el("passive-diagnostics").textContent=pd?(pd.warnings.join(" · ")||"Brak wykrytych ostrzeżeń"):"Brak danych";
el("building-trend").textContent=bt?"Próbki: "+bt.samples+" · pokrycie "+num(bt.coverage_seconds/60,1)+" min · trend "+(bt.room_trend_k_h==null?"za mało danych":num(bt.room_trend_k_h,2)+" K/h")+" · różnica wewnątrz/zewnątrz "+(bt.indoor_outdoor_delta==null?"—":num(bt.indoor_outdoor_delta,1)+" K"):"Brak danych";
const run=el("run-kpis");''')
        line=next(l for l in source.splitlines() if l.startswith("_WV_ADAPTIVE_REPORT_HTML = "))
        source=once(source,line,"_WV_ADAPTIVE_REPORT_HTML = "+repr(html))
    if 'id="passive-insights"' not in html:
        html=once(html,'<article><h2>Uczenie</h2>','<article id="passive-insights"><h2>Wnioski i stabilność</h2><p id="experiment-insights"></p><h3>Ogrzewanie i stygnięcie (do 7 dni)</h3><div id="thermal-insights"></div><h3>Odszranianie (24 h)</h3><p id="defrost-insights"></p><h3>Zasoby procesu</h3><div class="scroll"><table id="stability-insights"></table></div><small>Historia tylko w RAM, od restartu. Okna 30 min po 10 min ustalenia stanu. Wychładzanie uwzględnia bezwładność instalacji i zyski ciepła. Brak danych nie jest zerem. Nie jest to pomiar COP, mocy ani zużycia fizycznego SD.</small></article><article><h2>Uczenie</h2>')
        html=once(html,'const run=el("run-kpis");', '''const pi=d.diagnostics&&d.diagnostics.insights;
el("experiment-insights").textContent=ec&&ec.observations?ec.observations.join(" · "):"Brak wniosków";
const thermal=pi&&pi.thermal,fmtInsight=(x,k=1)=>x==null?"—":num(x*k,2);
el("thermal-insights").textContent=thermal?["Praca: "+thermal.run.windows+" okien, "+fmtInsight(thermal.run.median_k_h)+" K/h","Postój: "+thermal.idle.windows+" okien, "+fmtInsight(thermal.idle.median_k_h)+" K/h","Orientacyjna skala stygnięcia: "+fmtInsight(thermal.cooling_proxy_h)+" h ("+thermal.cooling_windows+" okien)"].join(" · "):"Brak danych";
const df=pi&&pi.defrost_24h;
el("defrost-insights").textContent=df?df.completed+" pełnych obserwowanych odszronień · mediana "+fmtInsight(df.median_seconds,1/60)+" min · do ponownej pracy CO "+fmtInsight(df.recovery_median_seconds,1/60)+" min ("+df.recovery_samples+" pomiarów)":"Brak danych";
const deltaInsight=(o,k=1)=>o?fmtInsight(o.delta,k)+" / max "+fmtInsight(o.peak,k):"—";
table("stability-insights",["Okno","Próbki","Pokrycie h","Status","RAM Δ / max MiB","Wątki Δ / max","FD Δ / max","Zapisy MiB/d"],pi?[["24 h",pi.stability_24h],["7 dni",pi.stability_7d]].map(([label,x])=>[label,x.samples,fmtInsight(x.span_seconds,1/3600),x.complete?"pełne":"niepełne",deltaInsight(x.VmRSS_bytes,1/1048576),deltaInsight(x.threads),deltaInsight(x.open_fds),fmtInsight(x.write_bytes_per_day,1/1048576)]):[]);
const run=el("run-kpis");''')
        line=next(l for l in source.splitlines() if l.startswith("_WV_ADAPTIVE_REPORT_HTML = "))
        source=once(source,line,"_WV_ADAPTIVE_REPORT_HTML = "+repr(html))
    if 'id="operation-24h"' not in html:
        html=once(html,'<article><h2>Uczenie</h2>','<article><h2>Ostatnie 24 godziny — wszystkie tryby</h2><p id="operation-window"></p><div class="grid" id="operation-24h"></div><small>96 zakończonych kwadransów UTC, do 15 min opóźnienia. Szacunki z kolejnych świeżych próbek; nieznany czas nie oznacza postoju. Starty według Fact. Odszranianie i CWU wg wskazań sterownika, nie pomiar energii.</small></article><article><h2>Uczenie</h2>')
        html=once(html,'const run=el("run-kpis");', '''const op=d.operation_24h,opGrid=el("operation-24h");opGrid.replaceChildren();
el("operation-window").textContent=op?dt(op.window_start)+" → "+dt(op.window_end)+(op.storage_error?" · "+op.storage_error:"")+(op.unsaved?" · RAM":""):"Brak danych";
if(op){const hours=x=>num(x/3600,2)+" h", st=op.states||{};for(const [a,b] of [["Pokrycie danych",hours(op.coverage_s)],["Brak danych",hours(op.missing_s)],["Praca sprężarki Fact",hours(op.compressor_s)],["Starty sprężarki",op.starts],["Starty CO",op.co_starts],["CO – praca",hours(st.co_run)],["CO – postój",hours(st.co_idle)],["Odszranianie",hours(st.defrost)],["Starty odszraniania",op.defrost_starts],["CWU",hours(st.dhw)],["Ochrona / serwis",hours(st.protection)],["Błąd / inne",hours((st.fault||0)+(st.other||0))]]){const k=node("div");k.className="kpi";k.append(node("small",a),node("b",String(b)));opGrid.append(k)}}
const run=el("run-kpis");''')
        # Re-read the current line after the preceding performance upgrade.
        line=next(l for l in source.splitlines() if l.startswith("_WV_ADAPTIVE_REPORT_HTML = "))
        source=once(source,line,"_WV_ADAPTIVE_REPORT_HTML = "+repr(html))
    if 'id="defrost-heater-groups"' not in html:
        html=once(html,'<p id="defrost-insights"></p>','<p id="defrost-insights"></p><div class="scroll"><table id="defrost-heater-groups"></table></div><small>Pełne cykle CO z obserwowanym A4A; brak zaobserwowanego ON nie dowodzi braku zasilania. Czas ON to suma odstępów pomiędzy próbkami ON. Cykle z luką są odrzucane. Historia w RAM, nie pomiar energii.</small>')
        html=once(html,'const deltaInsight=(o,k=1)=>', '''const dhg=df&&df.by_heater;
table("defrost-heater-groups",["Sygnał grzałki A4A","Pełne cykle","Mediana min","Obserwowane ON min","Powrót CO min"],dhg?[["heater_seen","Zaobserwowano ON"],["heater_not_seen","Nie zaobserwowano ON"],["unknown","Niepełne dane A4A"]].map(([key,label])=>{const x=dhg[key];return [label,x.completed,fmtInsight(x.median_seconds,1/60),key==="unknown"?"—":fmtInsight(x.heater_on_observed_seconds,1/60),fmtInsight(x.recovery_median_seconds,1/60)]}):[]);
const deltaInsight=(o,k=1)=>''')
        line=next(l for l in source.splitlines() if l.startswith("_WV_ADAPTIVE_REPORT_HTML = "))
        source=once(source,line,"_WV_ADAPTIVE_REPORT_HTML = "+repr(html))
    if 'id="defrost-trace-status"' not in html:
        html=once(html,'<table id="defrost-heater-groups"></table></div>','<table id="defrost-heater-groups"></table></div><p id="defrost-trace-status"></p><small>Rejestrator pasywny: próbki co najmniej 5 s od siebie, tylko gdy wszystkie potrzebne banki są nowe; do 60 s przed i po cyklu. 16 ostatnich zapisów, również niepełnych. Szczegóły w pliku .adaptive-defrost-trace-v1.json. Bez dodatkowych zapytań do pompy.</small>')
        html=once(html,'const deltaInsight=(o,k=1)=>', '''const tr=d.defrost_trace;
el("defrost-trace-status").textContent=tr?"Ślady defrostu: "+tr.saved_traces+(tr.active?" · rejestracja trwa":"")+(tr.unsaved?" · oczekuje na zapis":"")+(tr.storage_error?" · "+tr.storage_error:""):"Brak rejestratora";
const deltaInsight=(o,k=1)=>''')
        line=next(l for l in source.splitlines() if l.startswith("_WV_ADAPTIVE_REPORT_HTML = "))
        source=once(source,line,"_WV_ADAPTIVE_REPORT_HTML = "+repr(html))
    if 'elif kind=="threshold_samples":' not in source:
        source=once(source,'    elif kind=="events":','''    elif kind=="thresholds":
        rows=data["thresholds"]["groups"]
        fields=["edge","preset","flimit","target_band","n","sensor","twi_median","two_median","median","mad","offset","source"]
    elif kind=="threshold_samples":
        rows=[dict(sample,edge=g["edge"],preset=g["preset"],flimit=g["flimit"],target_band=g["target_band"]) for g in data["thresholds"]["groups"] for sample in g["samples"]]
        fields=["at","edge","preset","flimit","target_band","twi_offset","two_offset"]
    elif kind=="events":''')
        source=once(source,'"completed","run_s"]+["level_"','"completed","run_s","max_continuous_s","beyond_hour_s"]+["level_"')
    return source

def registers_page_api(source):
    if 'def _wv_registers_page():' not in source:
        source=once(source,"# HOME-IOT WEB UI V2 END","_WV_REGISTERS_HTML = \"<!doctype html><html lang=\\\"pl\\\"><head><meta charset=\\\"utf-8\\\"><meta name=\\\"viewport\\\" content=\\\"width=device-width,initial-scale=1\\\"><title>Rejestry RS485</title><style>:root{color-scheme:light dark}body{font:15px system-ui;max-width:1180px;margin:auto;padding:16px}table{border-collapse:collapse;width:100%}td,th{padding:7px;text-align:left;border-bottom:1px solid #8885}th{position:sticky;top:0;background:Canvas}section{overflow:auto}button{padding:8px}small{opacity:.8}code{white-space:nowrap}h1{font-size:24px}h2{font-size:18px}</style></head><body><p><a href=\\\"/v2\\\">Panel HaierPi</a> · <a href=\\\"/v2/adaptive-report\\\">Raport Adaptive</a></p><h1>Rejestry RS485 – diagnostyka</h1><p>Tylko odczyt z istniejących ramek. Nie wysyła zapytań ani poleceń do pompy. Działa również w trybie Legacy i Manual.</p><button id=\\\"refresh\\\">Odśwież</button> <a href=\\\"/v2/api/registers\\\">JSON</a> · <a href=\\\"/v2/api/adaptive-report.csv?kind=register_changes\\\">CSV zmian</a><p id=\\\"status\\\">Oczekiwanie</p><h2>Interpretacja sygnałów</h2><p>Znane = dekodowane przez PyHaier; kandydat = opis z innych projektów, do sprawdzenia na tej pompie; nieznane = bez interpretacji. H/L: starszy/młodszy bajt.</p><section><table id=\\\"signals\\\"></table></section><h2>Wszystkie 45 rejestrów (adresy dziesiętne)</h2><section><table id=\\\"registers\\\"></table></section><h2>Historia zmian (próbki zdarzeniowe, maks. 256)</h2><p>Nie jest to pełny zapis transmisji: zmiany pomiędzy próbkami mogą być pominięte. Zapis co 30 minut.</p><section><table id=\\\"history\\\"></table></section><script>\\n\\\"use strict\\\";\\nconst el=id=>document.getElementById(id);\\nfunction table(id,head,rows){const t=el(id);t.replaceChildren();const h=document.createElement(\\\"thead\\\"),b=document.createElement(\\\"tbody\\\");function row(parent,tag,values){const tr=document.createElement(\\\"tr\\\");for(const v of values){const td=document.createElement(tag);td.textContent=v==null?\\\"—\\\":String(v);tr.append(td)}parent.append(tr)}row(h,\\\"th\\\",head);for(const r of rows)row(b,\\\"td\\\",r);t.append(h,b)}\\nconst hex=(n,width=4)=>\\\"0x\\\"+n.toString(16).toUpperCase().padStart(width,\\\"0\\\");\\nconst show=v=>typeof v===\\\"boolean\\\"?(v?\\\"ON\\\":\\\"OFF\\\"):Array.isArray(v)?v.join(\\\", \\\"):v;\\nconst quality={known:\\\"Znane\\\",candidate:\\\"Kandydat\\\",unknown:\\\"Nieznane\\\"};\\nlet busy=false;\\nasync function refresh(){if(busy)return;busy=true;try{const r=await fetch(\\\"/v2/api/registers\\\",{cache:\\\"no-store\\\",credentials:\\\"same-origin\\\"});if(!r.ok||r.redirected)throw Error(\\\"Brak dostępu\\\");const d=await r.json();el(\\\"status\\\").textContent=(d.fresh?\\\"Świeże dane\\\":\\\"Brak świeżych danych\\\")+\\\" · \\\"+d.rows.length+\\\"/45 · historia \\\"+d.events.length+\\\"/\\\"+d.limit+(d.unsaved?\\\" · RAM\\\":\\\"\\\")+(d.storage_error?\\\" · \\\"+d.storage_error:\\\"\\\");table(\\\"signals\\\",[\\\"Sygnał\\\",\\\"Pole\\\",\\\"Wartość\\\",\\\"Pewność\\\",\\\"Opis\\\"],d.signals.map(s=>[s.label,s.address,show(s.value),quality[s.quality],s.description]));table(\\\"registers\\\",[\\\"Rejestr\\\",\\\"DEC\\\",\\\"HEX\\\",\\\"H\\\",\\\"L\\\",\\\"Bity 15…0\\\",\\\"Bity ON\\\",\\\"Opis\\\"],d.rows.map(s=>[\\\"R\\\"+s.register,s.value,hex(s.value),hex(s.high,2),hex(s.low,2),s.value.toString(2).padStart(16,\\\"0\\\"),s.bits.join(\\\", \\\"),s.description]));table(\\\"history\\\",[\\\"Czas\\\",\\\"Typ\\\",\\\"Rejestr\\\",\\\"Przed\\\",\\\"Po\\\",\\\"Bity ON\\\",\\\"Bity OFF\\\"],d.events.slice().reverse().flatMap(e=>e.changes.map(c=>[new Date(e.at*1000).toLocaleString(),e.kind,\\\"R\\\"+c.register,hex(c.before),hex(c.after),c.set_bits.join(\\\",\\\"),c.cleared_bits.join(\\\",\\\")])))}catch(e){el(\\\"status\\\").textContent=\\\"Błąd odczytu: \\\"+e.message;table(\\\"signals\\\",[\\\"Sygnał\\\"],[]);table(\\\"registers\\\",[\\\"Rejestr\\\"],[])}finally{busy=false}}\\nel(\\\"refresh\\\").addEventListener(\\\"click\\\",refresh);refresh();setInterval(refresh,10000);\\n</script></body></html>\"\n\n@app.route(\"/v2/registers\", methods=[\"GET\"])\n@login_required\ndef _wv_registers_page():\n    return _wv_headers(_wv_Response(_WV_REGISTERS_HTML,mimetype=\"text/html\"))\n\n@app.route(\"/v2/api/registers\", methods=[\"GET\"])\n@login_required\ndef _wv_registers_json():\n    return _wv_headers(_wv_jsonify(_am.register_view()))\n\n"+"# HOME-IOT WEB UI V2 END")
    line=next(l for l in source.splitlines() if l.startswith("_WV_HTML = "))
    html=ast.literal_eval(line.split("=",1)[1].strip())
    if 'href="/v2/registers"' not in html:
        anchor='<a href="/v2/adaptive-report">Raport Adaptive →</a>'
        html=once(html,anchor,anchor+' · <a href="/v2/registers">Rejestry RS485 →</a>')
        source=once(source,line,"_WV_HTML = "+repr(html))
    return source

def capacity_report_api(source):
    line=next(l for l in source.splitlines() if l.startswith("_WV_ADAPTIVE_REPORT_HTML = "))
    html=ast.literal_eval(line.split("=",1)[1].strip())
    if 'id="capacity-profile"' not in html:
        html=once(html,'<article><h2>Wyuczone konteksty</h2>','<article><h2>Charakterystyka wydajności CO — uczenie pasywne</h2><p id="capacity-learning-status"></p><div class="scroll"><table id="capacity-profile"></table></div><small>Zakresy temperatur co 2 K, po 15 min stabilizacji, bez CWU, defrostu i luk danych. Auto pomija opcjonalną redukcję, gdy w danym kontekście zgromadzono co najmniej 3 h obserwacji, w tym 30 min i 20% czasu na limicie z niedoborem Two >= 2 K, z ostatnim pomiarem w ciągu 30 dni. Nie blokuje ochrony przed STOP ani zwiększania mocy. Dane nie są pomiarem COP.</small></article><article><h2>Wyuczone konteksty</h2>')
        html=once(html,'function paint(d){','''function paint(d){
const capacity=d.capacity_learning;
el("capacity-learning-status").textContent=capacity?capacity.contexts+" kontekstów · "+num(capacity.hours)+" h ważonych obserwacji"+(capacity.unsaved?" · RAM":"")+(capacity.storage_error?" · błąd zapisu: "+capacity.storage_error:""):"Brak danych";
table("capacity-profile",["Zewn. od °C","Nastawa od °C","Tryb","Godziny","Fact / Fset Hz","Na limicie %","Niedobór %","Limit + niedobór min","Śr. niedobór K","Ostatni pomiar"],(capacity?capacity.rows:[]).map(r=>[r.outdoor_band,r.target_band,r.mode+(r.flimit?" + FLimit":" / OFF"),num(r.seconds/3600),num(r.mean_fact)+"/"+num(r.mean_fset),num(r.limited_pct),num(r.shortfall_pct),num(r.limited_shortfall_seconds/60),num(r.mean_deficit,2),dt(r.last)]));''')
        source=once(source,line,"_WV_ADAPTIVE_REPORT_HTML = "+repr(html))
    html=html.replace("3 h obserwacji, w tym 30 min", "3 h ważonych obserwacji, w tym 30 min")
    if "Waga obserwacji maleje o połowę co 30 dni." not in html:
        html=html.replace("Dane nie są pomiarem COP.", "Dane nie są pomiarem COP. Waga obserwacji maleje o połowę co 30 dni.")
    if 'id="energy-climate-history"' not in html:
        html=once(html,'<article><h2>Wyuczone konteksty</h2>','<article><h2>Historia energetyczna CO</h2><p id="energy-climate-status"></p><div class="scroll"><table id="energy-climate-history"></table></div><small>COP szacunkowy, szczególnie przy ręcznie zadanym przepływie. Bilans obejmuje dostępne próbki CO, postojów i defrostu, nie pełne zużycie sezonowe. Nie służy do automatycznego wyboru trybu. Zmiana konfiguracji pomiarów rozpoczyna nową historię.</small></article><article><h2>Wyuczone konteksty</h2>')
        html=once(html,'function paint(d){','''function paint(d){
const eh=d.energy&&d.energy.climate_history;
el("energy-climate-status").textContent=eh?eh.contexts+" kontekstów · "+(eh.flow_estimated?"przepływ ręczny — COP szacunkowy":"przepływ z czujnika lub brak pomiaru")+(eh.electricity_estimated?" · energia z całkowania mocy":" · licznik energii")+(eh.unsaved?" · RAM":"")+(eh.storage_error?" · błąd zapisu: "+eh.storage_error:""):"Brak danych";
table("energy-climate-history",["Zewn. od °C","Nastawa od °C","Tryb","Godziny próbek","Prąd kWh","Ciepło netto kWh (szac.)","COP netto (szac.)","Pokrycie par %","Defrost min","Ostatni pomiar"],(eh?eh.rows:[]).map(r=>[r.outdoor_band,r.target_band,r.mode,num(r.seconds/3600),num(r.kwh,2),num(r.net_heat_kwh,2),num(r.cop_net,2),num(100*r.paired_fraction),num(r.defrost_seconds/60),dt(r.last)]));''')
    current=next(l for l in source.splitlines() if l.startswith("_WV_ADAPTIVE_REPORT_HTML = "))
    return once(source,current,"_WV_ADAPTIVE_REPORT_HTML = "+repr(html))

def register_watch_api(source):
    source=capacity_report_api(performance_report_api(source))
    line=next(l for l in source.splitlines() if l.startswith("_WV_ADAPTIVE_REPORT_HTML = "))
    html=ast.literal_eval(line.split("=",1)[1].strip())
    if 'id="register-events"' not in html:
        html=once(html,'<article><h2>Ostatnie decyzje i potwierdzenia</h2>','<article><h2>Diagnostyka grzałek / CWU (pasywna)</h2><p id="register-status"></p><div class="scroll"><table id="register-flags"></table></div><details><summary>Przejścia i zmienione bity</summary><p><a href="/v2/api/adaptive-report.csv?kind=register_changes">CSV zmiany bitów</a> · pełne próbki w JSON raportu.</p><div class="scroll"><table id="register-events"></table></div></details><small>Znane sygnały Heater/CWU, zmiany kandydatów R144/R150/R151/R155/R156 oraz próbki co 2 min przy wybranym trybie TANK. Bit TANK oznacza tryb, nie stan grzałki. Zmienione bity są kandydatami, nie identyfikacją wyjścia zasobnika. Bez dodatkowych zapytań RS485 i bez sterowania. Zmiany między próbkami mogą zostać pominięte.</small></article><article><h2>Ostatnie decyzje i potwierdzenia</h2>')
        html=once(html,'table("events",["Czas","Typ","Właściciel","Szczegóły"]', '''const rw=d.register_watch;
el("register-status").textContent=rw?(rw.fresh?"Świeże dane":"Brak świeżych danych")+" · "+rw.events.length+"/"+rw.limit+" zdarzeń · zapis "+dt(rw.saved_at)+(rw.unsaved?" · RAM":"")+(rw.storage_error?" · "+rw.storage_error:""):"Brak danych";
const names={heater_command:"Polecenie Heater A04",heater_readback:"Odczyt Heater A4A",valve_dhw:"Zawór CWU",valve_ch:"Zawór CO",pdhw:"PDHW",dhw_enabled:"Wybrany tryb TANK (CWU)",dhw_heating:"Grzanie CWU",dhw_heater_assist_active:"Wspomaganie CWU",anti_legionella_active:"Antylegionella"};
table("register-flags",["Sygnał","Stan"],Object.entries(names).map(([k,v])=>[v,rw&&rw.flags&&rw.flags[k]!=null?(rw.flags[k]?"ON":"OFF"):"—"]));
table("register-events",["Czas","Zdarzenie","Rejestr","Przed","Po","XOR","Bity ON","Bity OFF"],(rw?rw.events:[]).slice().reverse().flatMap(e=>e.changes.length?e.changes.map(c=>[dt(e.at),e.kind+" "+e.flags.join(", "),"R"+c.register,c.before,c.after,"0x"+c.xor.toString(16),c.set_bits.join(","),c.cleared_bits.join(",")]):[[dt(e.at),e.kind,"—","—","—","—","—","—"]]));
table("events",["Czas","Typ","Właściciel","Szczegóły"]''')
        source=once(source,line,"_WV_ADAPTIVE_REPORT_HTML = "+repr(html))
    if 'elif kind=="register_changes":' not in source:
        source=once(source,'    elif kind=="events":','''    elif kind=="register_changes":
        rows=[dict(c,at=e["at"],kind=e["kind"],flags=";".join(e["flags"]),set_bits=";".join(map(str,c["set_bits"])),cleared_bits=";".join(map(str,c["cleared_bits"]))) for e in data["register_watch"]["events"] for c in e["changes"]]
        fields=["at","kind","flags","register","before","after","xor","set_bits","cleared_bits"]
    elif kind=="events":''')
    return registers_page_api(source)

def heater_counter_api(source):
    source=register_watch_api(source)
    line=next(l for l in source.splitlines() if l.startswith("_WV_ADAPTIVE_REPORT_HTML = "))
    html=ast.literal_eval(line.split("=",1)[1].strip())
    if 'id="heater-kpis"' not in html:
        html=once(html,'<article><h2>Diagnostyka grzałek / CWU (pasywna)</h2>','<article><h2>Heater — odczyt A4A</h2><p id="heater-kpis"></p><div class="scroll"><table id="heater-events"></table></div><small>Załączenia OFF→ON z kolejnych świeżych próbek. Czas ON to dolna granica (bez przerw i nieznanych odcinków przejściowych). Odczyt sterownika, nie pomiar poboru prądu. Dane od instalacji licznika.</small></article><article><h2>Diagnostyka grzałek / CWU (pasywna)</h2>')
        html=once(html,'const rw=d.register_watch;', '''const hc=d.heater_counter;
el("heater-kpis").textContent=hc?("Stan: "+(hc.state===null?"—":hc.state?"ON":"OFF")+" · Załączenia: "+hc.starts+" · Czas: "+num(hc.seconds/3600,3)+" h"+(hc.storage_error?" · "+hc.storage_error:hc.unsaved?" · RAM":"")):"Brak danych";
table("heater-events",["Czas","Stan A4A"],(hc?hc.events:[]).slice().reverse().map(e=>[dt(e[0]),e[1]?"ON":"OFF"]));
const rw=d.register_watch;''')
        source=once(source,line,"_WV_ADAPTIVE_REPORT_HTML = "+repr(html))
    # Reuse the native discovery function and device identity. Non-retained
    # periodic samples expire when the frame or service is unavailable.
    if '"HaierPi_HeaterStartsObserved"' not in source:
        anchor='    configure_binary_sensor("Heater", st(\'heater\'), "HaierPi_Heater")'
        source=once(source,anchor,anchor+'''
    for _suffix,_uid,_name,_unit in (
        ("starts","HaierPi_HeaterStartsObserved","Heater observed starts",None),
        ("seconds","HaierPi_HeaterSecondsObserved","Heater observed run time","s"),
    ):
        _hc_cfg={"name":_name,"stat_t":mqtt_topic+"/diagnostics/heater/"+_suffix,
                 "uniq_id":_uid,"exp_aft":90,"stat_cla":"total_increasing"}
        if _unit:
            _hc_cfg["unit_of_meas"]=_unit
            _hc_cfg["dev_cla"]="duration"
        _pub("sensor",_uid,_hc_cfg)
''')
    return source

def heater_status_api(source):
    source=heater_counter_api(source)
    # Retire the experimental writer on already-patched installations too.
    if 'out["heater_mode"]' in source:
        source=once(source,'    out["heater_mode"]=am["heater"]["mode"]\n','')
        source=once(source,'''    if key=="heater_mode":
        if value not in ("off","on","auto") or expected not in ("off","on","auto"):
            raise ValueError("invalid heater mode")
    elif key=="curve_settings":''','    if key=="curve_settings":')
        source=once(source,'if (key not in ("adaptive_control","curve_settings","heater_mode") and not state["control_ready"])','if (key not in ("adaptive_control","curve_settings") and not state["control_ready"])')
        source=once(source,'''            if key=="heater_mode":
                _am.heater_request(value,expected)
            elif key=="curve_settings":''','            if key=="curve_settings":')
        source=once(source,'''    if msg.topic == topic + "/ch/heater/mode/set":
        if not msg.retain:
            try:
                _am.heater_request(payload_raw.strip().lower())
            except ValueError:
                logging.warning("Rejected Heater CO request")
        return
''','')
        source=once(source,'''    configure_select("Heater CO request (preview)", mqtt_topic + "/ch/heater/mode/set",
                     mqtt_topic + "/ch/heater/mode/state", "HaierPi_HeaterCORequest", ["off","on","auto"])
    configure_sensor("Heater CO reason", mqtt_topic + "/ch/heater/reason/state", "HaierPi_HeaterCOReason")
''','')
    # Empty retained discovery messages delete only the retired entities.
    if '_retired_heater_uid' not in source:
        anchor='    configure_binary_sensor("Heater", st(\'heater\'), "HaierPi_Heater")'
        source=once(source,anchor,anchor+'''
    for _retired_heater_domain,_retired_heater_uid in (
        ("select","HaierPi_HeaterCORequest"),("sensor","HaierPi_HeaterCOReason")
    ):
        client.publish(f"{ha_mqtt_discovery_prefix}/{_retired_heater_domain}/HaierPi/{_retired_heater_uid}/config","",qos=1,retain=True)
''')
    line=next(l for l in source.splitlines() if l.startswith("_WV_HTML = "))
    html=ast.literal_eval(line.split("=",1)[1].strip())
    original=html
    if 'id="heater-request"' in html:
        start=html.index('<div class="metric"><span>Heater CO — żądanie (preview)</span>')
        end=html.index('<p id="am-reason"',start)
        html=html[:start]+html[end:]
        html=once(html,' const expected=key==="heater_mode"?amState.heater.mode:key==="adaptive_control"?amState.control:amState.relay;', ' const expected=key==="adaptive_control"?amState.control:amState.relay;')
        start=html.index(' const ht=v.heater;')
        end=html.index(' $("am-owner").textContent=',start)
        html=html[:start]+html[end:]
        start=html.index('for(const k of ["on","off","auto"])$("heater-"+k).addEventListener')
        end=html.index('\n',start)+1
        html=html[:start]+html[end:]
    if 'id="heater-status-only"' not in html:
        html=once(html,'<p id="am-reason"', '<div class="metric"><span>Heater CO — odczyt A4A</span><strong id="heater-status-only">—</strong></div><p id="heater-status-note"></p><p id="am-reason"')
        html=once(html,' $("am-owner").textContent=', ''' const ht=v.heater;
 $("heater-status-only").textContent=ht&&ht.state!==null?(ht.state?"ON":"OFF"):"—";
 $("heater-status-note").textContent=ht&&ht.previous_request_marker?"Pozostał znacznik dawnego żądania A04 — sprawdź stan na sterowniku. Brak zapisu A04 przez Adaptive.":"Tylko odczyt; liczniki w raporcie.";
 $("am-owner").textContent=''')
    if html!=original:
        source=once(source,line,"_WV_HTML = "+repr(html))
    return source

def curve_comparison_ui(html, report):
    if not report or 'id="curve-comparison"' in html:
        return html
    card = """<section id="curve-comparison"><h3>Krzywa przed i po</h3>
<p id="cc-status" role="status"></p><p><label for="cc-change">Zmiana krzywej</label>
<select id="cc-change"></select></p><p id="cc-result"></p>
<div class="scroll"><table id="cc-pairs"></table></div>
<details><summary>Pomiary dobowe i zasady porównania</summary><p id="cc-history"></p>
<div class="scroll"><table id="cc-days"></table></div>
<small>Doba od północy do północy. Porównanie obejmuje cały licznik pompy, również postój i odszranianie.
Dzień zmiany pomijamy. Para wymaga różnicy średniej temperatury zewnętrznej do 1°C, minimum i maksimum do 2°C,
co najmniej 2 godzin w zmienionych przedziałach i różnicy czasu w nich do 3 godzin.
Pomiary bieżące wymagają co najmniej 98% pokrycia. Stan licznika o północy i moment przekroczenia 20°C są interpolowane między bliskimi odczytami. Brakujących minut nie zaliczamy do komfortu.
Zakres z HA opiera się na zarejestrowanych minimach i maksimach godzinowych; luki wewnątrz godzin mogą być niewidoczne.
Dobór z archiwum potwierdza zaobserwowaną nastawę w danym przedziale. Cała dawna tabela i tryb sterowania mogą być nieznane.
Archiwum przy dokładnie tej nastawie ma łącznie wagę połowy nowej nocy. Doradca nadal wymaga dwóch nowych nocy.</small></details></section>"""
    anchor = '</small></article><article><h2>Historia energetyczna CO</h2>'
    html = once(html, anchor, '</small>' + card + '</article><article><h2>Historia energetyczna CO</h2>')
    marker = 'function paint(d){'
    script = """function comparisonView(report, advice) {
 if(!report) return;
 const selector=el("cc-change"), prev=selector.value, changes=report.changes||[];
 const label=b=>b.low==null?"poniżej "+b.high:b.high==null?"od "+b.low:b.low+" do <"+b.high;
 const f=(v,n=1)=>v==null?"—":Number(v).toFixed(n).replace(".",",");
 const signed=(v,n=1)=>(v>0?"+":"")+f(v,n);
 const cold=r=>r.cold_low!=null?(r.cold_low===r.cold_high?f(r.cold_low,0):f(r.cold_low,0)+"–"+f(r.cold_high,0)):f(r.cold_min);
 const txt=b=>b.map(e=>label(e)+"°C: "+f(e.old,1)+" → "+f(e.new,1)+"°C").join(", ");
 selector.replaceChildren();
 changes.forEach(c=>selector.add(new Option(c.date+" · "+txt(c.edits),String(c.at))));
 if(changes.some(c=>String(c.at)===prev)) selector.value=prev;
 selector.parentElement.hidden=!changes.length;
 const pairTable=el("cc-pairs");
 function display(){
  const c=changes.find(x=>String(x.at)===selector.value);
  el("cc-result").textContent=""; pairTable.replaceChildren(); pairTable.hidden=true;
  if(!c) return;
  const matched=c.pairs||[], ref=c.references||[], av=c.averages, list=[];
  if(matched.length){
   el("cc-result").textContent="Średnio na dobę ("+matched.length+" par): "+f(av.before.kwh,2)+" → "+f(av.after.kwh,2)+" kWh ("+signed(av.after.kwh-av.before.kwh,2)+"). Sypialnia poniżej 20°C: "+f(av.before.cold_min)+" → "+f(av.after.cold_min)+" min ("+signed(av.after.cold_min-av.before.cold_min)+").";
  }else if(ref.length){
   const avg=(side,key)=>ref.reduce((sum,p)=>sum+p[side][key],0)/ref.length;
   const a=avg("before","kwh"),b=avg("after","kwh");
   el("cc-result").textContent="Odniesienie historyczne ("+ref.length+" par): "+f(a,2)+" → "+f(b,2)+" kWh/d ("+signed(b-a,2)+"). Sypialnia poniżej 20°C: wcześniej "+f(avg("before","cold_low"))+"–"+f(avg("before","cold_high"))+" min/d, po zmianie "+f(avg("after","cold_min"))+" min/d.";
  }else{el("cc-result").textContent="Czekam na pełne doby przy podobnej pogodzie."; }
  const vals=(r)=>[r.date,f(r.outside),f(r.kwh,2),cold(r),r.missing_min==null?"—":f(r.missing_min)];
  matched.forEach(p=>list.push(["Przed",...vals(p.before)],["Po",...vals(p.after)]));
  const usedAfter=new Set(matched.map(p=>p.after.date));
  ref.filter(p=>!usedAfter.has(p.after.date)).forEach(p=>list.push(["Odniesienie HA",...vals(p.before)],["Po",...vals(p.after)]));
  if(list.length){pairTable.hidden=false;table("cc-pairs",["Pomiar","Data","Zew. °C","Zamel kWh/d","Sypialnia <20°C, min","Luka, min"],list);}
 }
 selector.onchange=display;display();
 el("cc-status").textContent=(!report.enabled?"Włącz pomiar z licznika kWh.":!report.manual?"Oczekiwanie na ręczną krzywą.":!changes.length?"Zbieram dane przed pierwszą zaobserwowaną zmianą krzywej.":"Licznik: "+report.meter)+
  (report.error?" Problem z zapisem pomiarów: "+report.error:"");
 el("cc-history").textContent=report.history_status||"";
 table("cc-days",["Data","Źródło","Zew. °C","Zamel kWh/d","Sypialnia <20°C, min","Luka, min"],(report.days||[]).map(r=>[r.date,r.source||"HaierPi",f(r.outside),f(r.kwh,2),cold(r),r.missing_min==null?"—":f(r.missing_min)]));
 const hist=report.history_points||[];
 if(hist.length && advice){
  const rows=(advice.rows||[]).map(r=>Object.assign({},r));
  hist.forEach(h=>{if(!rows.some(r=>r.band===h.band)) rows.push({band:h.band,low:h.low,high:h.high,nights:0,reason:"Trwa zbieranie nowych nocy."});});
  rows.sort((a,b)=>a.band-b.band);
  table("curve-advice-bands",["Na zewnątrz °C","Nastawa °C","Nowe noce","Pomiar h","Pokój °C","Ciepło netto kW","Licznik kWh","Archiwum: nastawa → sypialnia","Ocena"],rows.map(r=>[label(r),f(r.target),r.nights,f(r.hours),f(r.room),f(r.heat_kw),f(r.kwh,2),hist.filter(h=>h.band===r.band).map(h=>f(h.target,1)+" → "+f(h.room,2)+"°C ("+h.hours+" h)").join(", ")||"—",r.reason]));
 }
}
"""
    # The existing advice paint populates its table first. Add the archive cells afterwards.
    hook='table("curve-advice-bands",'
    pos=html.index(hook,html.index(marker))
    end=html.index('));',pos)+3
    return once(html[:end]+'\ncomparisonView(d.curve_comparison,advice);'+html[end:],marker,script+marker)


def curve_advice_ui(html, report):
    if not report:
        if 'href="/v2/adaptive-report#curve-advice"' not in html:
            html=once(html, '<h3>Krzywa grzewcza</h3>', '<h3>Krzywa grzewcza</h3><a href="/v2/adaptive-report#curve-advice">Propozycje korekty krzywej</a>')
        return html
    if 'id="curve-advice"' in html:
        return html
    card="""<article id="curve-advice"><h2>Propozycje korekty krzywej</h2>
<p id="curve-advice-result" role="status"></p><p id="curve-advice-status"></p>
<div class="scroll"><table id="curve-advice-bands"></table></div>
<small>Jedna propozycja na raz. Potrzebne są co najmniej dwie zakończone noce z dwiema godzinami pomiarów każda.
Bilans pochodzi z okresów obserwacji w danym przedziale, w tym z odszraniania. Moc netto jest średnią po stronie wody.</small></article>"""
    html=once(html, '<article><h2>Historia energetyczna CO</h2>',card+'<article><h2>Historia energetyczna CO</h2>')
    return once(html,'function paint(d){','''function paint(d){
const advice=d.curve_advice, suggestion=advice&&advice.proposal;
const bandLabel=r=>r.low==null?"poniżej "+r.high:r.high==null?"od "+r.low:r.low+" do <"+r.high;
el("curve-advice-result").textContent=suggestion?bandLabel(suggestion)+" °C na zewnątrz: "+suggestion.target+" → "+suggestion.proposed+" °C. "+suggestion.reason:"Brak propozycji zmiany.";
el("curve-advice-status").textContent=advice?[advice.status,advice.meter?"Licznik: "+advice.meter:"",advice.flow_estimated?"Moc oszacowana ze stałego przepływu.":"",advice.storage_error?"Problem z zapisem lub odczytem historii: "+advice.storage_error:""].filter(Boolean).join(" "):"Brak odczytu.";
table("curve-advice-bands",["Na zewnątrz °C","Nastawa °C","Pełne próby nocne","Pomiar h","Pokój °C","Ciepło netto kW","Licznik kWh","Ocena"],(advice?advice.rows:[]).map(r=>[bandLabel(r),num(r.target,1),r.nights,num(r.hours,1),num(r.room,2),num(r.heat_kw,2),num(r.kwh,2),r.reason]));''')


def adaptive_labels(html, report):
    html=curve_comparison_ui(curve_advice_ui(html, report), report)
    if report:
        headings = {
            "Próby ciągłe (oddzielnie od cykli)": "Próby podczas ciągłej pracy sprężarki",
            "Wyuczone konteksty": "Czego regulator nauczył się w różnych warunkach",
            "Wykorzystanie konfiguracji Auto podczas pracy Fact": "Czas pracy sprężarki na poszczególnych ustawieniach Auto",
            "Charakterystyka wydajności CO — uczenie pasywne": "Które ustawienia wystarczały do ogrzania wody",
            "Model START / STOP": "Przy jakiej temperaturze sprężarka rusza i zatrzymuje się",
        }
        for old, new in headings.items():
            html = html.replace("<h2>"+old+"</h2>", "<h2>"+new+"</h2>")
        html = html.replace('"Fact / Fset (Hz)"','"Sprężarka: rzeczywista / zadana (Hz)"')
        html = html.replace('"Two − cel (K)"','"Zasilanie minus zadana (K)"')
        html = html.replace('"Zakłócenia od zmiany"','"Co wpłynęło na pomiar"')
        if "const adaptiveEventNames=" not in html:
            html = once(html,'function paint(d){','''function paint(d){
const adaptiveOwners={auto:"Auto",legacy:"Standardowa automatyka HaierPi",manual:"Ręczne",shadow:"Obserwacja",experiment:"Test aktywny"};
const adaptiveEventNames={issued:"Wysłano polecenie",confirmed:"Pompa potwierdziła ustawienie",owner:"Zmiana sterowania",learning:"Wynik uczenia",fault:"Problem ze sterowaniem",capacity_response:"Pomiar po zwiększeniu mocy",heater_co_shortfall:"Żądanie grzałki przy niedogrzaniu",heater_reduction:"Propozycja obniżenia mocy",heater_stop_reduction:"Redukcja proponowana przed zatrzymaniem"};''')
            html = once(html,'[dt(x.at),x.kind,x.owner,x.detail]',
                        '[dt(x.at),adaptiveEventNames[x.kind]||x.kind,adaptiveOwners[x.owner]||x.owner,x.detail_pl||x.detail]')
            html = once(html,'[k,...stats(b)]','[adaptiveOwners[k]||k,...stats(b)]')
            html = html.replace('"Właściciel"','"Sposób sterowania"')
        return html
    labels = {
        "Tryb / zworka (odczyt)": "Odczytany tryb i limit częstotliwości sprężarki (FLimit)",
        "Propozycja regulatora": "Ustawienie proponowane przez Adaptive",
        "Stan / ryzyko": "Jak regulator ocenia pracę pompy",
        "Twi – powrót": "Temperatura wody na powrocie (Twi)",
        "Two – zasilanie": "Temperatura wody na zasilaniu (Two)",
        "Trend Twi": "Tempo zmian temperatury powrotu",
        "Prognoza Twi względem nastawy": "Prognozowana różnica między powrotem a temperaturą zadaną",
        "Prognoza Two względem nastawy": "Prognozowana różnica między zasilaniem a temperaturą zadaną",
        "Próg STOP Two (model)": "Szacowana temperatura zasilania przy zatrzymaniu",
        "Próg START (średnia Twi/Two)": "Szacowana temperatura ponownego startu (średnia powrotu i zasilania)",
        "Do START / prognoza": "Ile brakuje do ponownego startu",
        "Prognoza STOP Two": "Przewidywany czas do zatrzymania sprężarki",
        "Do progu STOP Two": "Ile stopni brakuje do zatrzymania sprężarki",
        "Sprężarka Fact / Fset": "Częstotliwość sprężarki: rzeczywista (Fact) / zadana (Fset)",
        "Limit odniesienia / wykorzystanie Fact": "Częstotliwość odniesienia i jej wykorzystanie",
        "Nastawa minus Two": "Zasilanie względem temperatury zadanej",
        "Ocena pracy CO": "Co pokazuje bieżący pomiar CO",
        "Obserwator histerezy CO (tylko odczyt)": "Zaobserwowane temperatury startu i zatrzymania",
    }
    for old, new in labels.items():
        html = html.replace("<span>"+old+"</span>", "<span>"+new+"</span>")
    html = html.replace('legacy:"Legacy",manual:', 'legacy:"Standardowa automatyka HaierPi",manual:')
    if "function amLevelLabel(" not in html:
        html = once(html,'$("am-risk").textContent=({paused:', '$("am-risk").textContent=v.risk_pl||({paused:')
        html = once(html,'cap?(capLabels[cap.state]||', 'cap?(cap.state_pl||capLabels[cap.state]||')
        html = once(html,'v.fault||v.reason_pl||v.reason||','v.fault_pl||v.reason_pl||v.reason||')
        html = once(html,'const amWinterReasons={','const amWinterReasons={restart_settling:"stabilizacja po ponownym uruchomieniu",invalid_restart_checkpoint:"zapis poprzedniej próby nie pozwala jej wznowić",')
        html = once(html,'function amPaint(a){','''function amLevelLabel(value){
 const text=String(value||"").trim(), m=/^(quiet|eco|turbo)(.*)$/i.exec(text);
 if(!m)return text||"—";
 const mode={quiet:"Cichy (Quiet)",eco:"Eco",turbo:"Turbo"}[m[1].toLowerCase()];
 const suffix=m[2].trim();
 if(!suffix||/off/i.test(suffix))return mode+" · limit wyłączony";
 if(/flimit/i.test(suffix))return mode+" · limit włączony";
 return text;
}
function amPaint(a){''')
        html = once(html,'v.mode?v.mode+" / FLimit "+(v.relay==="1"?"ON":"OFF"):"—"',
                    'v.mode&&["0","1"].includes(v.relay)?amLevelLabel(v.mode+(v.relay==="1"?"+FLimit":"")):"—"')
        html = once(html,'$("am-proposed").textContent=v.proposed||"—";',
                    '$("am-proposed").textContent=amLevelLabel(v.proposed);')
        html = once(html,'capNum(cap.deficit_k,1)+" K"',
                    '''(cap.deficit_k>0?capNum(cap.deficit_k,1)+"°C poniżej zadanej":cap.deficit_k<0?capNum(-cap.deficit_k,1)+"°C powyżej zadanej":"Temperatura zadana osiągnięta")+(Number.isFinite(v.supply_trend)?(Math.abs(v.supply_trend)<0.005?" · stabilna":" · "+(v.supply_trend>0?"rośnie":"spada")+" o "+capNum(Math.abs(v.supply_trend),2)+"°C/min"):"")''')
    return html

def curve_shadow_report_ui(html, report):
    if report:
        if 'id="curve-shadow-report"' in html:
            return html
        card = "<article id=\"curve-shadow-report\"><h2>Adaptive Curve — raport obserwacyjny</h2>\n<p id=\"ac04-report-status\" role=\"status\">Oczekiwanie na dane.</p>\n<div class=\"grid\" id=\"ac04-kpis\"></div>\n<h3>Przebieg zadanych (ostatnie 24 h, punkty 5-minutowe)</h3>\n<p><small>Ostatni kwalifikowany odczyt z dobrze pokrytego, zamkniętego okna. Przerwy oznaczają brak wystarczających danych lub wykluczony okres. Krzywa bazowa i R101 mogą się pokrywać.</small></p>\n<svg id=\"ac04-chart\" viewBox=\"0 0 640 240\" role=\"img\" aria-label=\"Temperatura zadana w czasie\" style=\"width:100%;height:auto\"></svg>\n<div class=\"scroll\"><table id=\"ac04-compare\"></table></div>\n<small>Liczby zmian liczone wyłącznie na tych samych kolejnych kwalifikowanych próbkach, bez ponownego zasiewania po przerwie. To różnice przebiegów, nie dowód unikniętych poleceń lub oszczędności.</small>\n<h3>Blokady obserwacji</h3><div class=\"scroll\"><table id=\"ac04-blocks\"></table></div>\n<h3>Ostatnie decyzje i zmiany powodu</h3><div class=\"scroll\"><table id=\"ac04-events\"></table></div>\n<p><small>Historia tylko w RAM, maksymalnie 24 h / 2880 próbek; resetuje się przy restarcie. Czasy są szacowane na podstawie ciągłych par próbek. Bilans energii i komfort są w istniejących sekcjach raportu; w trybie Shadow nie ma pomiaru efektu proponowanej zmiany.</small></p>\n<p><a href=\"#curve-advice\">Doradca krzywej i komfort</a> · <a href=\"/v2/\">Panel bieżący</a></p></article>"
        js = "const ac04Reasons={seed:\"Początek obserwacji / nowy kontekst\",reseed_after_gap:\"Nowa obserwacja po przerwie\",hold_band:\"Utrzymanie przedziału\",waiting_for_persistence:\"Oczekiwanie na trwałą zmianę\",shadow_band_changed:\"Wirtualna zmiana po potwierdzeniu\",raw_persistence_cap:\"Wirtualna zmiana po 5 min trwałego odchylenia\",no_new_complete_frame_set:\"Brak nowego kompletu ramek\",wrong_owner_or_zone:\"Tryb inny niż Auto lub strefa priorytetowa\",not_manual_curve:\"Krzywa nie jest ręczna\",curve_config_mismatch:\"Niezgodność tabeli krzywej\",outdoor_stale:\"Nieaktualny czujnik zewnętrzny\",protected_or_pending:\"Ochrona, CWU, defrost, brak CO lub oczekujące polecenie\",invalid_readback:\"Nieprawidłowy odczyt\",not_running:\"Sprężarka na postoju\",native_target_not_confirmed:\"Krzywa i R101 nie są zgodne\",source_changed_or_unknown:\"Niepewne źródło temperatury\",observer_unavailable:\"Obserwacja niedostępna (np. wyłączone CO lub brak ramek)\",no_recent_observation:\"Brak świeżej obserwacji\",outside_research_envelope:\"Poza badanym zakresem 30–35°C\",invalid_curve:\"Nieprawidłowa tabela\",invalid_source:\"Nieprawidłowy czas czujnika\",source_clock_reversed:\"Zmieniony czas czujnika\",invalid_or_duplicate_clock:\"Powtórzony lub nieprawidłowy czas\",blocked:\"Obserwacja zablokowana\",report_unavailable:\"Raport niedostępny\"};\nconst ac04Reason=x=>Object.prototype.hasOwnProperty.call(ac04Reasons,x)?ac04Reasons[x]:\"Stan nieznany\";\nconst ac04N=x=>typeof x===\"number\"&&Number.isFinite(x)?x.toLocaleString(\"pl-PL\",{maximumFractionDigits:1}):\"—\";\nconst ac04Temp=x=>Number.isFinite(x)?ac04N(x)+\" °C\":\"—\";\nconst ac04Eligible=x=>[\"seed\",\"reseed_after_gap\",\"hold_band\",\"waiting_for_persistence\",\"shadow_band_changed\",\"raw_persistence_cap\"].includes(x);\nfunction ac04Draw(rows){\n const svg=el(\"ac04-chart\");svg.replaceChildren();\n const ns=\"http://www.w3.org/2000/svg\";\n const add=(name,attrs,content)=>{const n=document.createElementNS(ns,name);Object.entries(attrs).forEach(([k,v])=>n.setAttribute(k,String(v)));if(content!=null)n.textContent=content;svg.append(n);return n};\n const series=[[\"raw_base\",\"#94a3b8\",\"Baza\",\"4 3\"],[\"confirmed_r101\",\"#168b87\",\"R101\",\"\"],[\"shadow\",\"#e08032\",\"Shadow\",\"\"],[\"time_only\",\"#5684d8\",\"Filtr czasowy\",\"3 2\"],[\"hysteresis_unbounded\",\"#9562b5\",\"Histereza\",\"7 3\"]];\n const vals=rows.flatMap(r=>series.map(x=>r[x[0]])).filter(Number.isFinite);\n if(!vals.length){add(\"text\",{x:320,y:100,\"text-anchor\":\"middle\",fill:\"currentColor\"},\"Brak kwalifikowanych zamkniętych okien.\");return;}\n const lo=Math.floor(Math.min(...vals)-.5),hi=Math.ceil(Math.max(...vals)+.5);\n const maxAge=Math.max(5,...rows.map(r=>r.age_min).filter(Number.isFinite));\n const x=r=>48+560*(1-r.age_min/maxAge),y=v=>172-144*(v-lo)/(hi-lo);\n for(let i=0;i<=4;i++){const v=lo+(hi-lo)*i/4;add(\"line\",{x1:48,x2:608,y1:y(v),y2:y(v),stroke:\"currentColor\",opacity:.15});add(\"text\",{x:4,y:y(v)+4,fill:\"currentColor\",\"font-size\":11},ac04N(v));}\n add(\"text\",{x:48,y:190,fill:\"currentColor\",\"font-size\":11},\"−\"+ac04N(maxAge)+\" min\");\n add(\"text\",{x:608,y:190,fill:\"currentColor\",\"font-size\":11,\"text-anchor\":\"end\"},\"teraz\");\n series.forEach(([key,color,label,dash],i)=>{\n  let d=\"\",prev=null;\n  for(const r of rows){const val=r[key];if(!Number.isFinite(val)||!Number.isFinite(r.age_min)){prev=null;continue;}d+=(prev!==null&&r.slot===prev.slot+1?\"L\":\"M\")+x(r).toFixed(1)+\" \"+y(val).toFixed(1)+\" \";if(prev===null||r.slot!==prev.slot+1)add(\"circle\",{cx:x(r),cy:y(val),r:2,fill:color});prev=r;}\n  add(\"path\",{d,fill:\"none\",stroke:color,\"stroke-width\":2,\"stroke-dasharray\":dash});\n  const lx=12+i*126;add(\"line\",{x1:lx,x2:lx+14,y1:210,y2:210,stroke:color,\"stroke-width\":2,\"stroke-dasharray\":dash});add(\"text\",{x:lx+18,y:214,fill:\"currentColor\",\"font-size\":11},label);\n });\n}\nfunction ac04Report(s){\n s=s||{};\n const min=v=>Number.isFinite(v)?ac04N(v/60)+\" min\":\"—\";\n el(\"ac04-report-status\").textContent=s.available?\"RAM · \"+dt(s.since)+\" – \"+dt(s.last_at)+\" · pokrycie \"+min(s.covered_seconds)+\" · luki \"+min(s.gap_seconds)+(s.current_age_s>65?\" · ostatni pomiar nieaktualny\":\"\"):\"Brak zebranej historii. Raport nie jest pomiarem oszczędności.\";\n const k=el(\"ac04-kpis\");k.replaceChildren();\n const c=s.changes||{}, hasPairs=s.paired_seconds>0;\n for(const [label,val] of [[\"Próbki kwalifikowane\",Number.isFinite(s.eligible_samples)?s.eligible_samples+\" / \"+s.samples:\"—\"],[\"Wspólny czas porównania\",min(s.paired_seconds)],[\"Zmiany natywnej krzywej\",hasPairs?c.native_curve:null],[\"Zmiany wariantu Shadow\",hasPairs?c.shadow:null]]){\n  const b=node(\"div\");b.className=\"kpi\";b.append(node(\"small\",label),node(\"b\",val==null?\"—\":String(val)));k.append(b);\n }\n table(\"ac04-compare\",[\"Algorytm\",\"Zmiany w porównywalnych próbkach\",\"Różnica wobec natywnej krzywej\"],[[\"Natywna krzywa\",\"native_curve\"],[\"Filtr czasowy 2/3 min\",\"time_only\"],[\"Histereza 0,1 K\",\"hysteresis_unbounded\"],[\"Shadow: histereza + limit 5 min\",\"shadow\"]].map(([label,key])=>[label,hasPairs&&Number.isFinite(c[key])?c[key]:\"—\",hasPairs&&Number.isFinite(c[key])&&Number.isFinite(c.native_curve)?(c[key]-c.native_curve):\"—\"]));\n table(\"ac04-blocks\",[\"Powód\",\"Czas (ciągłe próbki)\"],Object.entries(s.blocked_seconds||{}).sort((a,b)=>b[1]-a[1]).map(([k,v])=>[ac04Reason(k),min(v)]));\n table(\"ac04-events\",[\"Czas\",\"Zew. °C\",\"Baza / R101\",\"Shadow\",\"Propozycje: Shadow / czas / histereza\",\"Powód\"],(s.events||[]).slice().reverse().map(r=>[dt(r.at),ac04N(r.outside),ac04N(r.raw_base)+\" / \"+ac04N(r.confirmed_r101),ac04N(r.shadow),[r.shadow_candidate,r.time_only_candidate,r.hysteresis_unbounded_candidate].map(ac04N).join(\" / \"),ac04Reason(r.reason)]));\n ac04Draw(s.chart||[]);\n}\n"
        html = once(html, '<article id="curve-advice">', card+'<article id="curve-advice">')
        return once(html, 'function paint(d){', js+'\nfunction paint(d){\nac04Report(d.curve_shadow_report);')
    if 'id="ac04-live"' in html:
        return html
    card = "<section id=\"ac04-live\" class=\"card\" style=\"margin-top:12px\">\n<h3>Adaptive Curve — obserwacja (Shadow)</h3>\n<p><small>Wyłącznie symulacja. Auto nadal steruje mocą, a HaierPi ustala rzeczywistą krzywą.</small></p>\n<div class=\"metric\"><span>Temperatura czujnika krzywej</span><strong id=\"ac04-out\">—</strong></div>\n<div class=\"metric\"><span>Krzywa bazowa (wyliczona)</span><strong id=\"ac04-base\">—</strong></div>\n<div class=\"metric\"><span>Krzywa HaierPi / potwierdzona R101</span><strong id=\"ac04-native\">—</strong></div>\n<div class=\"metric\"><span>Wirtualna nastawa</span><strong id=\"ac04-shadow\">—</strong></div>\n<div class=\"metric\"><span>Wirtualna różnica względem bazy</span><strong id=\"ac04-diff\">—</strong></div>\n<div class=\"metric\"><span>Aktualna propozycja zmiany (nie wysłana)</span><strong id=\"ac04-candidate\">—</strong></div>\n<div class=\"metric\"><span>Histereza / potwierdzenie góra–dół</span><strong>0,1 K / 120–180 s</strong></div>\n<div class=\"metric\"><span>Limit trwałego odchylenia</span><strong>300 s</strong></div>\n<p id=\"ac04-live-reason\" role=\"status\">Oczekiwanie na obserwacje.</p>\n<a href=\"/v2/adaptive-report#curve-shadow-report\">Historia i porównanie algorytmów</a>\n</section>"
    js = "const ac04Reasons={seed:\"Początek obserwacji / nowy kontekst\",reseed_after_gap:\"Nowa obserwacja po przerwie\",hold_band:\"Utrzymanie przedziału\",waiting_for_persistence:\"Oczekiwanie na trwałą zmianę\",shadow_band_changed:\"Wirtualna zmiana po potwierdzeniu\",raw_persistence_cap:\"Wirtualna zmiana po 5 min trwałego odchylenia\",no_new_complete_frame_set:\"Brak nowego kompletu ramek\",wrong_owner_or_zone:\"Tryb inny niż Auto lub strefa priorytetowa\",not_manual_curve:\"Krzywa nie jest ręczna\",curve_config_mismatch:\"Niezgodność tabeli krzywej\",outdoor_stale:\"Nieaktualny czujnik zewnętrzny\",protected_or_pending:\"Ochrona, CWU, defrost, brak CO lub oczekujące polecenie\",invalid_readback:\"Nieprawidłowy odczyt\",not_running:\"Sprężarka na postoju\",native_target_not_confirmed:\"Krzywa i R101 nie są zgodne\",source_changed_or_unknown:\"Niepewne źródło temperatury\",observer_unavailable:\"Obserwacja niedostępna (np. wyłączone CO lub brak ramek)\",no_recent_observation:\"Brak świeżej obserwacji\",outside_research_envelope:\"Poza badanym zakresem 30–35°C\",invalid_curve:\"Nieprawidłowa tabela\",invalid_source:\"Nieprawidłowy czas czujnika\",source_clock_reversed:\"Zmieniony czas czujnika\",invalid_or_duplicate_clock:\"Powtórzony lub nieprawidłowy czas\",blocked:\"Obserwacja zablokowana\",report_unavailable:\"Raport niedostępny\"};\nconst ac04Reason=x=>Object.prototype.hasOwnProperty.call(ac04Reasons,x)?ac04Reasons[x]:\"Stan nieznany\";\nconst ac04N=x=>typeof x===\"number\"&&Number.isFinite(x)?x.toLocaleString(\"pl-PL\",{maximumFractionDigits:1}):\"—\";\nconst ac04Temp=x=>Number.isFinite(x)?ac04N(x)+\" °C\":\"—\";\nconst ac04Eligible=x=>[\"seed\",\"reseed_after_gap\",\"hold_band\",\"waiting_for_persistence\",\"shadow_band_changed\",\"raw_persistence_cap\"].includes(x);\nfunction ac04Live(a){\n const s=a&&a.curve_shadow||{}, valid=s.write_authorized===false&&ac04Eligible(s.reason);\n $(\"ac04-out\").textContent=ac04Temp(s.outside);\n $(\"ac04-base\").textContent=ac04Temp(s.raw_base);\n $(\"ac04-native\").textContent=ac04Temp(s.native_curve)+\" / \"+ac04Temp(s.confirmed_r101);\n $(\"ac04-shadow\").textContent=valid?ac04Temp(s.shadow_target):\"—\";\n $(\"ac04-diff\").textContent=valid&&Number.isFinite(s.shadow_target)&&Number.isFinite(s.raw_base)?(s.shadow_target>s.raw_base?\"+\":\"\")+ac04N(s.shadow_target-s.raw_base)+\" K\":\"—\";\n $(\"ac04-candidate\").textContent=valid?ac04Temp(s.candidate):\"—\";\n $(\"ac04-live-reason\").textContent=ac04Reason(s.reason||\"no_recent_observation\")+(Number.isFinite(s.age_s)?\" · wiek obserwacji \"+ac04N(s.age_s)+\" s\":\"\")+\". Bez zapisu do pompy.\";\n}\n"
    html = once(html, '<p id="am-reason"', card+'<p id="am-reason"')
    return once(html,'function amPaint(a){',js+'\nfunction amPaint(a){\n ac04Live(a);')

def diagnostic_advisors_ui(html):
    if 'id="diagnostic-advisors"' in html:
        return html
    card = '''<article id="diagnostic-advisors"><h2>Data Quality · Defrost Advisor · Frost Advisor</h2>
<p id="da-status" role="status">Oczekiwanie na dane.</p>
<p><small>Obserwacja 24 h w RAM. Żadnych poleceń do pompy, bez dodatkowego RS485. Szacunkowe ciepło z istniejącego bilansu. Reset historii po restarcie.</small></p>
<h3>Data Quality — jakość danych</h3><div class="scroll"><table id="da-quality"></table></div>
<h3>Defrost Advisor — odbudowa i replay</h3><div class="scroll"><table id="da-defrost"></table></div>
<p><small>Próg 0,2/0,4 K to rozstęp TWI przez pełne 5 min; powrót musi także zbliżyć się do bazy sprzed defrostu. Czas jest oszacowaniem próbkowanym, nie dokładną krawędzią. Przewaga nie dowodzi bezpiecznej redukcji ani oszczędności.</small></p>
<h3>Frost Advisor — możliwa degradacja parownika</h3><div class="scroll"><table id="da-frost"></table></div>
<p><small>Wymaga dopasowanych ciągłych okien, licznika energii, szacowanego ciepła i temperatury parowania. Sygnał nie dowodzi oblodzenia i nie prognozuje terminu odszraniania.</small></p>
<h3>Przebieg TWO, TWI, zadana — ostatnie 2 h</h3><svg id="da-chart" viewBox="0 0 640 220" role="img" aria-label="Temperatury wody" style="width:100%;height:auto"></svg>
<p><small>Granatowy: TWO, pomarańczowy: TWI, zielony: zadana. Luki pozostają puste.</small></p>
<button type="button" id="da-csv">CSV — próbki i diagnozy</button></article>'''
    js = '''let daData=null;
const daNames={missing_or_stale_frames:"Brak lub stare ramki",duplicate_frames:"Powtórzone ramki",frame_skew:"Niespójne czasy ramek",refrigerant_unavailable:"Brak odczytu parowania",pending_or_target_mismatch:"Oczekujące polecenie lub niezgodność celu",invalid_measurement:"Niepoprawny pomiar",snapshot_unavailable:"Brak kompletnego odczytu",indoor_unconfirmed:"Niepotwierdzony komfort",meter_unconfirmed:"Brak świeżego licznika",counter_decreased:"Cofnięcie licznika",evaporator_degradation_candidate:"Możliwa degradacja parownika",two_low_cop_windows:"Dwa okna COP poniżej 2,2",observed_reduction:"Zaobserwowana redukcja",no_observed_reduction:"Brak zaobserwowanej redukcji",missing_baseline:"Brak bazy TWI",no_candidate:"Brak kandydata",censored:"Cykl otwarty lub przerwany"};
const daNum=(v,k=1)=>Number.isFinite(v)?v.toFixed(k):"—";
const daMin=v=>Number.isFinite(v)?(v/60).toFixed(1):"—";
function daDraw(rows){
 const svg=el("da-chart");svg.replaceChildren();
 const a=rows.filter(x=>x.valid&&Number.isFinite(x.two)&&Number.isFinite(x.twi)&&Number.isFinite(x.target));
 if(a.length<2)return;
 const vals=a.flatMap(x=>[x.two,x.twi,x.target]), lo=Math.min(...vals)-1,hi=Math.max(...vals)+1;
 const start=rows[0].at,end=rows[rows.length-1].at;if(!(end>start))return;
 for(const [key,color] of [["two","#3b82f6"],["twi","#ea8c25"],["target","#16a34a"]]){
  let path="",prev=null;
  for(const x of rows){
   if(!x.valid||!Number.isFinite(x[key])){prev=null;continue;}
   const cx=35+590*(x.at-start)/(end-start),cy=190-165*(x[key]-lo)/(hi-lo);
   path+=(prev!==null&&x.at-prev>0&&x.at-prev<=70?" L ":" M ")+cx.toFixed(2)+" "+cy.toFixed(2);prev=x.at;
  }
  const p=document.createElementNS("http://www.w3.org/2000/svg","path");p.setAttribute("d",path);p.setAttribute("stroke",color);p.setAttribute("fill","none");p.setAttribute("stroke-width","2");svg.append(p);
 }
}
function daPaint(d){
 daData=d&&d.available?d:null;
 el("da-csv").disabled=!daData;
 if(!daData){el("da-status").textContent="Brak danych diagnostycznych.";daDraw([]);table("da-quality",["Kontrola","Liczba"],[]);table("da-defrost",["Defrost","Stan"],[]);table("da-frost",["Czas","Sygnał"],[]);return;}
 const q=d.quality||{},latest=d.latest||{};
 el("da-status").textContent="Próbki: "+d.samples+" · poprawne ramki: "+q.valid_samples+" · luki: "+q.gaps+" · wiek: "+daNum(d.current_age_s)+" s · "+(d.latest?"ostatnia faza: "+latest.phase:"brak świeżej próbki");
 table("da-quality",["Kontrola","Liczba próbek"],Object.entries(q.counts||{}).map(([k,v])=>[daNames[k]||k,v]));
 table("da-defrost",["Koniec defrostu","Cykl","Czas TWO / TWI (min)","Nadwyżka K·min","Replay (K / tolerancja)","Wyprzedzenie (min)"],(d.defrost||[]).slice().reverse().flatMap(c=>(c.candidates||[]).map(r=>[dt(c.defrost_end),c.closed?"zamknięty":"otwarty/przerwany",daMin(c.two_recovered_seconds)+" / "+daMin(c.twi_recovered_seconds),daNum(c.overshoot_k_minutes),r.span_k+" / "+r.baseline_tolerance_k+": "+(daNames[r.status]||r.status),daMin(r.lead_seconds)])));
 const f=d.frost||{};
 table("da-frost",["Czas","Sygnał / okno","COP","COP odniesienia","Wzrost podejścia (K)"],(f.events||[]).slice().reverse().map(x=>[dt(x.at),daNames[x.kind]||x.kind,daNum(x.cop,2),daNum(x.cop_reference,2),daNum(x.approach_rise_k)]).concat((f.windows||[]).slice(-12).reverse().map(x=>[dt(x.at),"Okno "+daMin(x.seconds)+" min · "+daNum(x.fact,0)+" Hz",daNum(x.cop,2),"—",daNum(x.approach)])));
 daDraw(d.chart||[]);
}
function daDownload(){
 if(!daData)return;
 const rows=[["kind","time_utc","data_json"]];
 for(const r of daData.chart||[])rows.push(["sample",new Date(r.at*1000).toISOString(),JSON.stringify(r)]);
 for(const r of daData.defrost||[])rows.push(["defrost",new Date(r.defrost_end*1000).toISOString(),JSON.stringify(r)]);
 for(const r of (daData.frost||{}).windows||[])rows.push(["frost_window",new Date(r.at*1000).toISOString(),JSON.stringify(r)]);
 for(const r of (daData.frost||{}).events||[])rows.push(["frost_event",new Date(r.at*1000).toISOString(),JSON.stringify(r)]);
 rows.push(["quality","",JSON.stringify(daData.quality)]);
 const csv=rows.map(r=>r.map(v=>'"'+String(v).replace(/"/g,'""')+'"').join(";")).join("\\n");
 const url=URL.createObjectURL(new Blob([csv],{type:"text/csv;charset=utf-8"}));
 const a=document.createElement("a");a.href=url;a.download="haierpi-diagnostic-advisors.csv";a.click();URL.revokeObjectURL(url);
}
el("da-csv").addEventListener("click",daDownload);
'''
    html=once(html,'<article id="curve-advice">',card+'<article id="curve-advice">')
    return once(html,'function paint(d){',js+'\nfunction paint(d){\ndaPaint(d.diagnostic_advisors);')


def decision_diagnostics_api(source):
    old='    configure_binary_sensor("Heater", st(\'heater\'), "HaierPi_Heater")'
    if '"HaierPi_AdaptiveDecisionReason"' not in source:
        source=once(source,old,old.replace('"Heater"','"Żądanie grzałki (A4A)"')+'''
    _pub("sensor","HaierPi_AdaptiveDecisionReason",{
        "name":"Adaptive – powód decyzji","uniq_id":"HaierPi_AdaptiveDecisionReason",
        "stat_t":mqtt_topic+"/diagnostics/adaptive/reason","exp_aft":120})
''')
    source=source.replace('"Heater observed starts"','"Żądanie grzałki (A4A) – liczba załączeń"')
    source=source.replace('"Heater observed run time"','"Żądanie grzałki (A4A) – czas aktywności"')
    for name in ("_WV_HTML","_WV_ADAPTIVE_REPORT_HTML"):
        line=next(l for l in source.splitlines() if l.startswith(name+" = "))
        html=ast.literal_eval(line.split("=",1)[1].strip())
        if name=="_WV_HTML":
            html=html.replace("Heater CO — odczyt A4A","Żądanie grzałki (A4A)")
            html=html.replace('"Tylko odczyt; liczniki w raporcie."',
                'ht&&ht.connection==="disconnected"?"Grzałka fizycznie odłączona (deklaracja). Pobór grzałki: 0 kW.":"Fizyczne podłączenie: "+(ht&&ht.connection==="connected"?"podłączona":"nieokreślone")+". Pobór grzałki niezmierzony."')
        elif 'id="capacity-responses"' not in html:
            html=html.replace("Heater — odczyt A4A","Żądanie grzałki (A4A)").replace("Sygnał grzałki A4A","Żądanie grzałki (A4A)")
            html=once(html,'<p id="heater-kpis"></p>','<p id="heater-kpis"></p><p id="heater-connection"></p>')
            html=once(html,'<article><h2>Żądanie grzałki (A4A)</h2>', '''<article><h2>Reakcja po zwiększeniu mocy w Auto</h2>
<p>Pomiary sprzed polecenia oraz 5 i 15 min od potwierdzenia zmiany. Moc elektryczna pochodzi ze skonfigurowanego miernika. Kreska oznacza brak odczytu.</p>
<div class="scroll"><table id="capacity-responses"></table></div></article><article><h2>Żądanie grzałki (A4A)</h2>''')
            html=once(html,'const hc=d.heater_counter;', '''const flagNames={defrost:"odszranianie",another_command:"kolejne polecenie",setting_changed:"zmiana poziomu",owner_changed:"zmiana sterowania",target_changed:"zmiana nastawy",compressor_stop:"postój / wygaszanie",outside_normal_heating:"przerwa w zwykłej pracy CO",telemetry_gap:"luka w danych",missing_checkpoint:"brak pomiaru w oknie"};
const responseValue=(v,k)=>typeof v==="number"?v.toFixed(k):"—";
table("capacity-responses",["Czas pomiaru","Zmiana","Próbka","Fact / Fset (Hz)","Moc (kW)","Two − cel (K)","Zakłócenia od zmiany"],(d.capacity_responses||[]).slice(-60).reverse().map(x=>[dt(x.at),x.before+" → "+x.after,x.stage==="before"?"przed":x.stage,responseValue(x.fact_hz,0)+" / "+responseValue(x.fset_hz,0),responseValue(x.power_kw,3),responseValue(x.two_minus_target_k,1),(x.flags||[]).map(f=>flagNames[f]||f).join(", ")||"—"]));
const hc=d.heater_counter;
el("heater-connection").textContent=hc&&hc.connection==="disconnected"?"Grzałka fizycznie odłączona (deklaracja). Pobór grzałki: 0 kW.":"Fizyczne podłączenie: "+(hc&&hc.connection==="connected"?"podłączona":"nieokreślone")+". Pobór grzałki niezmierzony.";''')
        if name=="_WV_ADAPTIVE_REPORT_HTML" and 'id="heater-auto-watch"' not in html:
            html=once(html,'<p id="heater-connection"></p>','''<p id="heater-connection"></p>
<h3>Żądanie grzałki a obniżanie mocy w Auto</h3>
<p>Dziennik obejmuje pracę CO z aktywnym A4A, gdy niedobór zasilania utrzymuje się przez czas ustawiony dla niedoboru wody, a zasilanie rośnie powoli lub stygnie. Odszranianie przerywa pomiar.</p>
<p id="heater-auto-summary"></p><div class="scroll"><table id="heater-auto-watch"></table></div>''')
            html=once(html,'const hc=d.heater_counter;', '''const heaterKinds={heater_co_shortfall:"Utrzymujący się niedobór",heater_reduction:"Propozycja redukcji",heater_stop_reduction:"Propozycja ochrony przed STOP"};
const heaterEvents=(d.events||[]).filter(e=>Object.prototype.hasOwnProperty.call(heaterKinds,e.kind));
const heaterCount=kind=>heaterEvents.filter(e=>e.kind===kind).length;
el("heater-auto-summary").textContent=heaterEvents.length?"W zachowanej historii: okresy niedoboru "+heaterCount("heater_co_shortfall")+", propozycje redukcji "+heaterCount("heater_reduction")+", propozycje ochrony przed STOP "+heaterCount("heater_stop_reduction")+".":"Brak zarejestrowanych obserwacji.";
table("heater-auto-watch",["Czas","Zdarzenie","Odczyt i propozycja"],heaterEvents.slice().reverse().map(e=>[dt(e.at),heaterKinds[e.kind],e.detail]));
const hc=d.heater_counter;''')
        html=curve_shadow_report_ui(adaptive_labels(html, name=="_WV_ADAPTIVE_REPORT_HTML"), name=="_WV_ADAPTIVE_REPORT_HTML")
        if name=="_WV_ADAPTIVE_REPORT_HTML":
            html=diagnostic_advisors_ui(html)
        source=once(source,line,name+" = "+repr(html))
    return source

def experiment_api(source):
    old='choices=("legacy","manual","shadow","auto") if key=="adaptive_control"'
    new='choices=("legacy","manual","shadow","auto","experiment") if key=="adaptive_control"'
    latest='choices=("legacy","manual","shadow","auto","experiment","experiment_new") if key=="adaptive_control"'
    if latest not in source:
        source=once(source,new if new in source else old,latest)
    old='if current==value:'
    new='if current==value and not (key=="adaptive_control" and value=="manual" and _am.view()["auto_resume_pending"]):'
    latest_resume='if current==value and not (key=="adaptive_control" and value=="manual" and (_am.view()["auto_resume_pending"] or _am.view()["experiment_resume_pending"])):'
    if latest_resume not in source:
        source=once(source,new if new in source else old,latest_resume)
    return decision_diagnostics_api(guard_api(heater_status_api(source)))

def learning_block():
    policy=(ROOT/"adaptive/regulator.py").read_text(encoding="utf-8")
    advisor=(ROOT/"adaptive/curve_advisor.py").read_text(encoding="utf-8")
    energy=(ROOT/"adaptive/energy.py").read_text(encoding="utf-8").replace("from adaptive.curve_advisor import", "from _hpi_curve_advisor import")
    comparison=(ROOT/"adaptive/curve_comparison.py").read_text(encoding="utf-8").replace("from adaptive.curve_advisor import", "from _hpi_curve_advisor import")
    archive=(ROOT/"adaptive/curve_archive.py").read_text(encoding="utf-8").replace("from adaptive.curve_advisor import", "from _hpi_curve_advisor import")
    energy=energy.replace("from adaptive.curve_comparison import", "from _hpi_curve_comparison import").replace("from adaptive.curve_archive import", "from _hpi_curve_archive import")
    runtime=(ROOT/"adaptive/live_runtime.py").read_text(encoding="utf-8").replace("from adaptive.regulator import","from _hpi_adaptive_policy import").replace("from adaptive.energy import","from _hpi_adaptive_energy import")
    diagnostics=(ROOT/"adaptive/diagnostic_advisors.py").read_text(encoding="utf-8")
    runtime=runtime.replace("from adaptive.diagnostic_advisors import","from _hpi_diagnostic_advisors import")
    block=MARK+"\nimport sys as _am_sys, types as _am_types\n"
    for name,code in (("_hpi_adaptive_policy",policy),("_hpi_curve_advisor",advisor),("_hpi_curve_comparison",comparison),("_hpi_curve_archive",archive),("_hpi_adaptive_energy",energy),("_hpi_diagnostic_advisors",diagnostics),("_hpi_adaptive_runtime",runtime)):
        block+=f'_am_module = _am_types.ModuleType({name!r})\n_am_sys.modules[{name!r}] = _am_module\nexec(compile({code!r}, {name!r}, "exec"), _am_module.__dict__)\n'
    block+='_am = _am_module.Runtime(globals(), learning_path="/opt/haier/.adaptive-learning-two-v3.json")\n# HOME-IOT ADAPTIVE MODULATION END'
    return block

def learning_ui(source):
    line=next(l for l in source.splitlines() if l.startswith("_WV_HTML = "))
    html=ast.literal_eval(line.split("=",1)[1].strip())
    # /curvecalc returns JSON, not an HTML configuration page.
    # The legacy root and other links below are actual template routes.
    old='<a href="/curvecalc">Krzywa grzewcza</a>'
    if old in html:
        html=once(html,old,'<a href="#am-curve-editor">Krzywa grzewcza</a>' if 'id="am-curve-editor"' in html else '<a href="/settings#heatingcurve_section">Edytuj krzywą</a>' if 'id="am-curve-recalc"' in html else '<a href="/">Panel oryginalny</a>')
    html=curve_editor_ui(curve_ui(activation_ui(html)))
    if 'id="am-learning"' in html:
        html=status_ui(html)
        return experiment_api(curve_editor_api(curve_api(activation_api(source if html==ast.literal_eval(line.split("=",1)[1].strip()) else once(source,line,"_WV_HTML = "+repr(html))))))
    html=once(html,'<p id="am-reason"', '<div class="metric"><span>Uczenie (obserwacje / konteksty)</span><strong id="am-learning">—</strong></div><div class="metric"><span>Pamięć / dostrojenie</span><strong id="am-learning-detail">—</strong></div><p id="am-reason"')
    html=once(html,' $("am-reason").textContent=v.fault||v.reason||"Brak odczytu.";',
    ''' const l=v.learning;
 $("am-learning").textContent=l?l.observations+" / "+l.contexts:"—";
 $("am-learning-detail").textContent=l?(l.storage_error?"RAM (błąd zapisu)":l.unsaved?"RAM (oczekuje na zapis)":"Zapis / brak nowych danych")+" · "+fmt(v.down_confirm)+" s / "+fmt(v.surplus_band)+" K":"—";
 $("am-reason").textContent=v.fault||v.reason||"Brak odczytu.";''')
    html=status_ui(html)
    return experiment_api(curve_editor_api(curve_api(activation_api(once(source,line,"_WV_HTML = "+repr(html))))))

def patch(source):
    if MARK in source:
        if source.count(MARK)!=1 or "_am.tick()" not in source or 'id="am-control"' not in ast.literal_eval(next(l for l in source.splitlines() if l.startswith("_WV_HTML = ")).split("=",1)[1].strip()):
            raise ValueError("Incomplete adaptive patch")
        end="# HOME-IOT ADAPTIVE MODULATION END"
        if source.count(end)!=1:
            raise ValueError("Incomplete adaptive module")
        start=source.index(MARK)
        stop=source.index(end,start)+len(end)
        updated=learning_ui(source[:start]+learning_block()+source[stop:])
        compile(updated,"main.py","exec")
        return updated
    # Match known call sites by AST and reject new writers. Do not edit arbitrary strings.
    tree=ast.parse(source)
    functions={n.name:n for n in tree.body if isinstance(n,ast.FunctionDef)}
    expected={
        "on_message":(1,1),
        "GetParameters":(2,2),
        "_tempzone_flimit_restore_guard":(0,2),
        "curvecalc":(10,4),
        "flimitreset":(0,1),
        "deltacheck":(3,2),
        "change_mode_route":(1,0),
        "change_flimitrelay_route":(0,1),
    }
    lines=source.splitlines(keepends=True)
    changes=[]
    for name,n in functions.items():
        calls=[x for x in ast.walk(n) if isinstance(x,ast.Call) and isinstance(x.func,ast.Name) and x.func.id in ("new_presetchange","flimitchange")]
        if not calls:
            continue
        counts=tuple(sum(x.func.id==k for x in calls) for k in ("new_presetchange","flimitchange"))
        if counts!=expected.pop(name,None):
            raise ValueError("Unrecognized output writer: "+name+" "+str(counts))
        for x in calls:
            kind="preset" if x.func.id=="new_presetchange" else "relay"
            if len(x.args)!=1 or x.keywords or x.lineno!=x.end_lineno:
                raise ValueError("Unexpected call format")
            arg=ast.get_source_segment(source,x.args[0])
            if name=="curvecalc":
                repl='_am.legacy('+repr(kind)+','+arg+',zone)'
            elif name in ("GetParameters","_tempzone_flimit_restore_guard"):
                repl='_am.priority_write('+repr(kind)+','+arg+')'
            elif name in ("on_message","change_mode_route","change_flimitrelay_route"):
                repl='_am.manual('+repr(kind)+','+arg+')'
            else:
                # Existing legacy checks run only when allowed by legacy_tick.
                continue
            # AST columns are UTF-8 offsets; replacements operate on encoded lines.
            changes.append((x.lineno-1,x.col_offset,x.end_col_offset,repl))
    if expected:
        raise ValueError("Missing expected output writers: "+repr(expected))
    for i,a,b,repl in sorted(changes,reverse=True):
        raw=lines[i].encode("utf-8")
        lines[i]=(raw[:a]+repl.encode("utf-8")+raw[b:]).decode("utf-8")
    s="".join(lines)
    s=once(s,"    deltacheck(twitwo)\n    flimitreset()", '    _am.legacy_tick("deltacheck",twitwo)\n    _am.legacy_tick("flimitreset")')
    s=once(s,"    log_status_snapshot(30)","    _am.tick()\n    log_status_snapshot(30)")
    for key in ("101","141","201","241"):
        old="                    R"+key+"=T"+key+"\n"
        s=once(s,old,old+'                    _am.note("R'+key+'",T'+key+')\n')
    # Serialize the existing single-slot write mailbox across all callers.
    n=next(n for n in ast.parse(s).body if isinstance(n,ast.FunctionDef) and n.name=="set_newframe")
    ls=s.splitlines(keepends=True)
    start=n.body[0].lineno-1
    ls[start:n.end_lineno]=["    with _am.serial_lock:\n"]+["    "+l if l.strip() else l for l in ls[start:n.end_lineno]]
    s="".join(ls)
    block="\n"+learning_block()+"\n\n"
    # Defined before MQTT callback, reader and any core output call.
    n=next(n for n in ast.parse(s).body if isinstance(n,ast.FunctionDef) and n.name=="on_message")
    ls=s.splitlines(keepends=True)
    ls.insert(min([n.lineno]+[d.lineno for d in n.decorator_list])-1,block)
    s="".join(ls)
    s=learning_ui(patch_web(s))
    compile(s,"main.py","exec")
    return s

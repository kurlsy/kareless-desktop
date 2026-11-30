'use strict';
const $=id=>document.getElementById(id);
const token=document.querySelector('meta[name="kareless-token"]').content;
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt=(n,places=1)=>Number(n).toLocaleString(undefined,{maximumFractionDigits:places});
let tab='move',place={lat:39.6837,lng:-75.7497,name:'Selected location'};
let stops=[],plan=null,store={favorites:[],history:[],routes:[],schedules:[],settings:{}},state={};
let map,marker,liveMarker,routeLine,stopLayer,streetLayer,satelliteLayer,vectorLayer,labelLayer,tile='street',network=false;
let mapFailures=0,mapFallbackDone=false,mapTimeout=null,mapHadSuccess=false,mapActivatedAt=0,vectorListenerAttached=false;
const MAP_STYLES=['street','vector','satellite','hybrid'];
const MAP_LABELS={street:'Street',vector:'Vector',satellite:'Satellite HD',hybrid:'Hybrid HD'};
let lastStatus='',updateTimer=null,toastTimer=null,lastDataRefresh=0,pollBusy=false,lastHiddenPoll=0,settingsDirty=false,doctorReport=null;
let manualLoadedDevice='',manualLoading=false;
let copilotPreview=null,copilotBusy=false;
// A slow developer handshake should never leave a browser request hanging.
// GETs can be retried safely by the UI; POSTs are never silently replayed.
let engineOffline=false,engineErrors=0;
async function apiRequest(path,{method='GET',body=null,timeoutMs=null}={}){
 const ms=timeoutMs??(method==='GET'?8500:14000);
 const ctrl=new AbortController(),timer=setTimeout(()=>ctrl.abort(),ms);
 try{
  const response=await fetch(path,{method,cache:'no-store',signal:ctrl.signal,
   headers:{'X-Kareless-Token':token,...(method==='POST'?{'Content-Type':'application/json'}:{})},
   ...(method==='POST'?{body:JSON.stringify(body||{})}:{})});
  let payload;
  try{payload=await response.json()}catch(e){throw Error('Kareless engine sent an incomplete response (HTTP '+response.status+'). Reopen Kareless if this continues.')}
  if(!response.ok)throw Error(payload?.error||'Operation returned HTTP '+response.status);
  engineOffline=false;engineErrors=0;return payload;
 }catch(e){
  if(e.name==='AbortError')throw Error('Operation took over '+Math.ceil(ms/1000)+' seconds. Its result may still be processing; check Operation Status before retrying.');
  if(e instanceof TypeError || /failed to fetch|networkerror|load failed/i.test(e.message)){
   engineOffline=true;engineErrors++;
   throw Error('Cannot reach the local Kareless engine. Your device may still be holding a simulated GPS fix. Reopen Kareless.exe and check the Activity log before retrying.');
  }
  throw e;
 }finally{clearTimeout(timer)}
}
async function get(path,ms){return apiRequest(path,{timeoutMs:ms})}
async function post(path,obj={},ms){return apiRequest(path,{method:'POST',body:obj,timeoutMs:ms})}
function sleep(ms){return new Promise(resolve=>setTimeout(resolve,ms))}
async function awaitDeviceOperation(ack,label){
 if(!ack?.operationId)return ack;
 const status=$('operation-banner'),out=$('operation-banner-text');
 status.hidden=false;
 const started=Date.now();
 for(let n=0;n<135;n++){
  // Polling a job does not block the local engine or the live GPS loop.
  await sleep(500);
  const state=await get('/api/operation?id='+encodeURIComponent(ack.operationId),7000);
  if(state.status==='succeeded'){out.textContent='Completed · '+label;return state.result}
  if(state.status==='failed'){out.textContent='Failed · '+label;throw Error(state.error||label+' failed')}
  out.textContent=label+' · '+Math.floor((Date.now()-started)/1000)+'s · working in background';
 }
 throw Error(label+' is still running; check Operation Status before retrying.')
}

async function loadMembership(force=false){
 try{const v=await get('/api/license/status'+(force?'?refresh=1':''));const node=$('membership-status');
 if(node)node.textContent=v.allowed?(v.required?'Membership active · '+v.source:'Developer build · membership gate not enabled'):(v.message||'Sign in or renew your membership');}
 catch(e){if($('membership-status'))$('membership-status').textContent='Membership check unavailable: '+e.message}
}
function toast(msg,error=false){const b=$('toast');b.textContent=msg;b.className='toast'+(error?' error':'');b.style.display='block';clearTimeout(toastTimer);toastTimer=setTimeout(()=>b.style.display='none',4700)}
async function run(fn,ok=''){try{const v=await fn();if(ok)toast(ok);return v}catch(e){toast(e.message,true);return null}}
function coords(){const lat=Number($('lat').value),lng=Number($('lng').value);if(!Number.isFinite(lat)||lat< -90||lat>90||!Number.isFinite(lng)||lng< -180||lng>180)throw Error('Enter valid coordinates');return{lat,lng}}
function setPlace(p,fly=true){const lat=Number(p.lat),lng=Number(p.lng);if(!Number.isFinite(lat)||!Number.isFinite(lng)||Math.abs(lat)>90||Math.abs(lng)>180)throw Error('Coordinates outside valid range');place={lat,lng,name:String(p.name||'Selected location')};$('lat').value=place.lat.toFixed(7);$('lng').value=place.lng.toFixed(7);$('point-name').value=place.name;if(map){if(marker)marker.setLatLng([place.lat,place.lng]);else marker=L.circleMarker([place.lat,place.lng],{radius:9,weight:3,color:'#fff',fillColor:'#58b8ab',fillOpacity:1}).addTo(map);if(fly)map.flyTo([place.lat,place.lng],Math.max(12,map.getZoom()),{duration:.6})}}

// Map providers intentionally do NOT use the OSM Foundation public raster service.
// Aerial imagery copyright belongs to Esri and its data partners;
// vector street data belongs to OpenFreeMap/OpenStreetMap contributors.
function supportsWebGL(){try{const c=document.createElement('canvas');return !!(c.getContext('webgl2')||c.getContext('webgl')||c.getContext('experimental-webgl'))}catch(e){return false}}
function showMapWarning(message){$('map-offline').textContent=message;$('map-offline').hidden=false}
function hideMapWarning(){$('map-offline').hidden=true}
function mapHealth(message,warning=false){const el=$('map-health');if(!el)return;el.textContent=message;el.classList.toggle('warning',warning)}
function activeLayerList(){return [streetLayer,satelliteLayer,labelLayer,vectorLayer].filter(Boolean)}
function activeMapLayer(layer){try{return map&&layer&&map.hasLayer(layer)}catch(e){return false}}
function releaseMapLayers(){if(!map)return;for(const layer of activeLayerList()){if(activeMapLayer(layer))try{map.removeLayer(layer)}catch(e){console.warn('Map layer removal:',e)}}}
function layerEvents(layer,style){
 let err=0,success=0;
 layer.on('tileload',()=>{if(tile!==style&&!(tile==='hybrid'&&style==='satellite'))return;success++;mapHadSuccess=true;err=0;clearTimeout(mapTimeout);hideMapWarning();mapHealth('Map online · '+MAP_LABELS[tile]);});
 layer.on('tileerror',()=>{if(tile!==style&&!(tile==='hybrid'&&style==='satellite'))return;err++;mapFailures++;if(err>=2&&!mapFallbackDone)fallbackMap('The '+MAP_LABELS[style]+' map provider is unavailable.');});
}
function normalizeMapStyle(style){return MAP_STYLES.includes(style)?style:'street'}
function setMapStyle(requested,{automatic=false}={}){
 if(!map)return false;
 let next=normalizeMapStyle(requested);
 if(next==='vector'&&!vectorLayer){next='street';if(!automatic)toast('Vector style requires WebGL; using Street map.',true)}
 clearTimeout(mapTimeout);releaseMapLayers();
 mapHadSuccess=false;mapFailures=0;mapActivatedAt=Date.now();
 try{
   if(next==='vector'){vectorLayer.addTo(map);attachVectorHealth()}
   else if(next==='street')streetLayer.addTo(map);
   else {satelliteLayer.addTo(map);if(next==='hybrid')labelLayer.addTo(map)}
   tile=next;$('tile-mode').value=tile;
   if(!automatic)mapFallbackDone=false;
   mapHealth((mapHadSuccess?'Map online · ':'Loading ')+MAP_LABELS[tile]+(mapHadSuccess?'':'…'));hideMapWarning();
   if(!mapHadSuccess)mapTimeout=setTimeout(()=>{if(!mapHadSuccess&&!mapFallbackDone)fallbackMap(MAP_LABELS[tile]+' failed to load in 14 seconds.')},14000);
   if(!automatic)try{localStorage.setItem('kareless.map.style.v1',tile)}catch(e){}
   return true;
 }catch(e){mapHealth('Map error',true);showMapWarning('Unable to initialize '+MAP_LABELS[next]+': '+e.message);return false}
}
function fallbackMap(message){if(!map||mapFallbackDone)return;mapFallbackDone=true;clearTimeout(mapTimeout);
 const fallback=tile==='street'?(vectorLayer?'vector':'satellite'):tile==='vector'?'street':tile==='hybrid'?'satellite':'street';
 const old=MAP_LABELS[tile];
 if(setMapStyle(fallback,{automatic:true})){
   mapFallbackDone=true;mapHealth('Fallback · '+MAP_LABELS[tile],true);
   showMapWarning(message+' Switched from '+old+' to '+MAP_LABELS[tile]+'.');
 }else showMapWarning(message+' Choose another map mode. Coordinates remain available.');
}
function attachVectorHealth(){
 if(!vectorLayer||vectorListenerAttached)return;
 const gl=typeof vectorLayer.getMaplibreMap==='function'?vectorLayer.getMaplibreMap():null;
 if(!gl)return;
 vectorListenerAttached=true;
 gl.on('load',()=>{if(tile==='vector'){mapHadSuccess=true;clearTimeout(mapTimeout);hideMapWarning();mapHealth('Map online · Vector')}});
 gl.on('error',()=>{if(tile==='vector'&&!mapFallbackDone&&++mapFailures>=2)fallbackMap('OpenFreeMap vector tiles failed.')});
 if(typeof gl.loaded==='function'&&gl.loaded()){mapHadSuccess=true;clearTimeout(mapTimeout);mapHealth('Map online · Vector')}
}
function initMap(){
 if(!window.L){showMapWarning('Map library could not load. GPS coordinates and saved routes still work.');mapHealth('Map library unavailable',true);return}
 map=L.map('map',{zoomControl:false,preferCanvas:true}).setView([place.lat,place.lng],12);
 const esri='https://server.arcgisonline.com/ArcGIS/rest/services/';
 streetLayer=L.tileLayer(esri+'World_Street_Map/MapServer/tile/{z}/{y}/{x}',{
   maxZoom:19,maxNativeZoom:19,attribution:'Map tiles &copy; Esri · map data &copy; OpenStreetMap contributors'});
 satelliteLayer=L.tileLayer(esri+'World_Imagery/MapServer/tile/{z}/{y}/{x}',{
   maxZoom:22,maxNativeZoom:21,attribution:'Imagery &copy; Esri, Vantor, Earthstar Geographics and the GIS User Community'});
 labelLayer=L.tileLayer(esri+'Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}',{
   maxZoom:22,maxNativeZoom:19,opacity:.92,attribution:'Labels &copy; Esri'});
 for(const [layer,style] of [[streetLayer,'street'],[satelliteLayer,'satellite']])layerEvents(layer,style);
 // If the label overlay is blocked, keep the imagery instead of showing 403 label tiles.
 let labelErrors=0;labelLayer.on('tileerror',()=>{if(tile==='hybrid'&&++labelErrors>=2){if(activeMapLayer(labelLayer))map.removeLayer(labelLayer);mapHealth('Satellite only · labels unavailable',true);showMapWarning('Labels are unavailable; satellite imagery is still active.')}});
 if(typeof L.maplibreGL==='function'&&window.maplibregl&&supportsWebGL()){
   try{
     vectorLayer=L.maplibreGL({style:'https://tiles.openfreemap.org/styles/liberty',attribution:'Map &copy; OpenFreeMap · OpenMapTiles · OpenStreetMap contributors'});
   }catch(e){vectorLayer=null;console.warn('Vector provider unavailable:',e)}
 }
 $('tile-mode').innerHTML=MAP_STYLES.map(s=>`<option value="${s}">${MAP_LABELS[s]}</option>`).join('');
 let preferred='street';try{preferred=localStorage.getItem('kareless.map.style.v1')||'street'}catch(e){}
 if(!setMapStyle(preferred))setMapStyle('street');
 L.control.zoom({position:'bottomleft'}).addTo(map);
 stopLayer=L.layerGroup().addTo(map);setPlace(place,false);
 map.on('click',e=>{const p={lat:e.latlng.lat,lng:e.latlng.lng,name:'Selected pin'};setPlace(p,false);if(tab==='route')addStop(p)});
}
function initTabs(){document.querySelectorAll('.navbtn').forEach(btn=>btn.addEventListener('click',()=>showTab(btn.dataset.tab)))}
function showTab(next){
  tab = next;
  document.querySelectorAll('.navbtn').forEach(button => {
    const selected = button.dataset.tab === next;
    button.classList.toggle('selected', selected);
    button.setAttribute('aria-pressed', String(selected));
    if (selected) $('tab-title').textContent = button.lastElementChild.textContent;
  });
  document.querySelectorAll('.pane').forEach(pane => pane.classList.toggle('on', pane.id === 'pane-' + next));
  $('map-hint').textContent = tab === 'route' ? 'Click map to add route stops' : 'Click map to select a location';
  if (map) setTimeout(() => map.invalidateSize(), 100);
}
function renderStops(){const host=$('stops');$('stop-count').textContent=stops.length+' STOPS';host.innerHTML=stops.length?stops.map((p,i)=>`<div class="stop-item"><span class="num">${i+1}</span><span class="coord">${esc(p.name||`${p.lat.toFixed(5)}, ${p.lng.toFixed(5)}`)}</span><button data-stop-up="${i}" title="Move up">↑</button><button data-stop-down="${i}" title="Move down">↓</button><button data-stop-remove="${i}" title="Remove">×</button></div>`).join(''):'<div class="empty">No stops yet. Click the map or add a pin.</div>';
 host.querySelectorAll('[data-stop-remove]').forEach(b=>b.onclick=()=>{stops.splice(+b.dataset.stopRemove,1);plan=null;drawRoute()});
 host.querySelectorAll('[data-stop-up]').forEach(b=>b.onclick=()=>{const n=+b.dataset.stopUp;if(n>0)[stops[n-1],stops[n]]=[stops[n],stops[n-1]];plan=null;drawRoute()});
 host.querySelectorAll('[data-stop-down]').forEach(b=>b.onclick=()=>{const n=+b.dataset.stopDown;if(n<stops.length-1)[stops[n+1],stops[n]]=[stops[n],stops[n+1]];plan=null;drawRoute()});
}
function addStop(p){if(stops.length>=24){toast('Up to 24 stops per route',true);return}stops.push({...p});plan=null;drawRoute()}
function drawRoute(){renderStops();if(!map)return;if(routeLine)map.removeLayer(routeLine);stopLayer.clearLayers();
 let coords=plan?.geometry||stops;
 if(coords.length>=2)routeLine=L.polyline(coords.map(p=>[p.lat,p.lng]),{color:'#58b8ab',weight:4,opacity:.94,dashArray:plan?null:'7 9'}).addTo(map);
 stops.forEach((p,i)=>L.circleMarker([p.lat,p.lng],{radius:10,color:'#142330',weight:2,fillColor:'#fbd277',fillOpacity:1}).addTo(stopLayer).bindTooltip(String(i+1),{permanent:true,direction:'center',className:'stop-num'}));
 if(plan){$('route-metrics').innerHTML=`<b>${esc(plan.name)}</b><br>${fmt(plan.meters/1000,2)} km · approx. ${fmt(plan.meters/(+($('speed').value)||40)/1000*60,1)} minutes at selected speed · ${fmt(plan.geometry.length,0)} geometry points`}
 else $('route-metrics').textContent='Not planned. Stops are only straight preview lines until you click Plan on map.';
 if(coords.length>=2&&map)map.fitBounds(L.latLngBounds(coords.map(p=>[p.lat,p.lng])),{padding:[65,65],maxZoom:14});
}
function trafficData(){return{mode:$('traffic-mode').value,durationMode:$('duration-mode').value,
 count:+$('traffic-count').value,minCount:+$('traffic-min-count').value,maxCount:+$('traffic-max-count').value,
 seconds:+$('duration-seconds').value,minSeconds:+$('duration-min').value,maxSeconds:+$('duration-max').value}}
function routeSettings(){return{speed:+$('speed').value,speedMode:$('speed-mode').value,speedMin:+$('speed-min').value,speedMax:+$('speed-max').value,traffic:trafficData(),loop:$('loop').value,restore:$('restore-end').checked}}
function trafficFields(){$('speed-random').hidden=$('speed-mode').value!=='random';$('traffic-fixed').hidden=$('traffic-mode').value!=='fixed';$('traffic-random').hidden=$('traffic-mode').value!=='random';$('duration-fixed').hidden=$('duration-mode').value!=='fixed';$('duration-random').hidden=$('duration-mode').value!=='random'}
function liveSettings(){clearTimeout(updateTimer);updateTimer=setTimeout(async()=>{if(!state.playback)return;await run(()=>post('/api/route/update',routeSettings()),'Live route controls updated')},200)}
function syncSpeed(source){let v=+$(source).value;if(!Number.isFinite(v))v=40;if(source==='speed-range')$('speed').value=v;else $('speed-range').value=Math.min(160,v);$('speed-label').textContent=fmt(v)+' km/h';if(plan)drawMetricsOnly();liveSettings()}
function drawMetricsOnly(){if(!plan)return;$('route-metrics').textContent=`${fmt(plan.meters/1000,2)} km · approx. ${fmt(plan.meters/(+($('speed').value)||40)/1000*60,1)} minutes at selected speed`}
const PATHFINDER_STAGES=[['pairing','Pairing authorization'],['discovery','Verified discovery'],['network','Developer TCP port'],['authentication','Secure RemotePairing'],['tunnel','Developer tunnel'],['developer-services','Location services']];
function renderPathfinder(report){
 const status=$('pathfinder-summary'),grade=$('pathfinder-grade'),stages=$('pathfinder-stages'),guidance=$('pathfinder-guidance'),metrics=$('pathfinder-metrics');
 if(!report){grade.textContent='NOT TESTED';grade.className='tag';status.textContent='Choose a paired iPhone, stop location simulation, then analyze the wireless link.';stages.replaceChildren();guidance.replaceChildren();metrics.textContent='No measurements yet';return;}
 const grades={ready:'READY',degraded:'NEEDS ATTENTION',blocked:'UNAVAILABLE'};
 grade.textContent=grades[report.verdict]||'UNKNOWN';grade.className='tag'+(report.verdict==='ready'?' green':'');
 status.textContent=(report.label||'Analysis finished')+' · '+Math.max(0,Math.round((report.elapsedMs||0)/1000))+'s · '+(report.source||'none')+' endpoint';
 const samples=report.recentAttempts||{},sig=report.radio?.signal;
 metrics.textContent='Wi-Fi signal: '+(Number.isInteger(sig)?sig+'%':'unknown')+
   ' · Authentication: '+(samples.sampleSize?Math.round(100*(samples.successRate||0))+'% over '+samples.sampleSize+' attempts':'not sampled')+
   ' · Median setup: '+(samples.medianAuthMs==null?'—':samples.medianAuthMs+'ms');
 stages.replaceChildren();
 for(const [key,label] of PATHFINDER_STAGES){
  const entry=report.stages?.[key]||{status:'pending',detail:'Not checked'};
  const div=document.createElement('div');div.className='pathfinder-stage';
  const mark=document.createElement('span');mark.className='pathfinder-dot '+(entry.status||'pending');mark.textContent=entry.status==='ok'?'✓':entry.status==='failed'?'!':'·';
  const info=document.createElement('span');const title=document.createElement('strong');title.textContent=label;const description=document.createElement('small');description.textContent=entry.detail||'';
  info.append(title,description);div.append(mark,info);stages.appendChild(div);
 }
 guidance.replaceChildren();
 for(const item of (report.recommendations||[]).slice(0,3)){
  const row=document.createElement('p');const heading=document.createElement('b');heading.textContent=item.title+': ';
  const details=document.createElement('span');details.textContent=item.detail||'';row.append(heading,details);guidance.appendChild(row);
 }
}
function renderDevices(){const sel=$('device-select');const val=state.selected||'';const options='<option value="">Choose a paired iPhone or iPad…</option>'+((state.devices||[]).map(d=>`<option value="${esc(d.udid)}">${esc(d.name)} · ${esc(d.connection)} · iOS / iPadOS ${esc(d.version)}</option>`).join(''));if(sel.innerHTML!==options)sel.innerHTML=options; if(sel.value!==val)sel.value=val;
 const selected=(state.devices||[]).find(d=>d.udid===val);$('device-name').textContent=selected?selected.name:'No location device selected';$('device-pill').textContent=selected?(selected.connection||'CONNECTED').toUpperCase():'DISCONNECTED';$('device-pill').className='tag'+(selected?' green':'');
 if(state.deviceError)$('device-hint').textContent=state.deviceError.slice(0,210);
 else $('device-hint').textContent=selected?'Developer Mode must be on. Confirm location results on your actual device.':'USB: plug in and trust. Wi-Fi: use Paired Macs or an existing pairing. If eduroam fails, try Personal Hotspot.';
 const missing=String(state.lastError||state.connection?.lastError||'').includes('com.apple.instruments.dtservicehub');
 $('device-fix').hidden=!missing;
 $('device-fix').textContent=missing?(state.lastError||state.connection?.lastError):'';
 $('transport-pill').textContent=String(state.transport||'auto').toUpperCase();
 const cl=state.cloud||{};if($('cloud-health'))$('cloud-health').textContent=cl.enabled?('Cloud active · '+cl.url+' · Commands: '+cl.completed+(cl.lastError?' · Error: '+cl.lastError:'')):'Cloud control is disabled.';
 const wd=$('wifi-doctor-results');if(wd){wd.hidden=!state.wifiDoctor;if(state.wifiDoctor){wd.textContent=state.wifiDoctor.checks.map(c=>(c.status==='ok'?'✓ ':c.status==='warning'?'! ':'· ')+c.detail+(c.action?'\n   Next: '+c.action:'')).join('\n\n');}}
 renderPathfinder(state.pathfinderReport);
 $('wifi-result').textContent=state.wifiReport?.pairingCode?('ENTER CODE ON IPHONE: '+state.wifiReport.pairingCode+' · '+state.wifiReport.message):((state.wifiBenchmark?.success!=null?`Benchmark: ${state.wifiBenchmark.success}/${state.wifiBenchmark.attempts} secure probes · median ${state.wifiBenchmark.medianMs??'—'}ms. `:'')+(state.wifiReport?.message||'Wi-Fi discovery has not been run.'));
 $('device-diagnostics').hidden=!state.diagnostics;
 $('device-diagnostics').textContent=state.diagnostics||'';
 renderAndroidReadiness();
}

function renderAndroidReadiness(){
 const status=$('android-status'),select=$('android-device'),report=$('android-report');if(!status||!select||!report)return;
 const discovery=state.androidDiscovery;
 const previous=select.value;
 const options='<option value="">Choose an authorized Android device</option>'+((discovery?.devices||[]).map(d=>`<option value="${esc(d.udid)}"${d.authorized?'':' disabled'}>${esc(d.name)} · ${esc(d.connection)} · ${esc(d.state)}</option>`).join(''));
 if(select.innerHTML!==options){select.innerHTML=options;if([...select.options].some(o=>o.value===previous))select.value=previous;}
 const checked=state.androidReadiness?.deviceId===select.value?state.androidReadiness:null;
 status.textContent=discovery?.message||'Android location control is not enabled in this build. Detection is not a compatibility pass.';
 $('android-check').disabled=state.busy||!select.value;
 report.hidden=!checked;
 report.textContent=checked?[
  `${checked.deviceName} · Android ${checked.osVersion||'?'} · API ${checked.apiLevel||'?'}`,
  `Device type: ${checked.formFactor} · Connection: ${checked.connection}`,
  `Location shell API: ${checked.locationShellCommandsAvailable?'detected':'not confirmed'}`,
  `Mock-location permission: ${checked.shellMockLocationPermission}`,
  `Google Services package: ${checked.googleServicesPackageInstalled===true?'installed (access not verified)':checked.googleServicesPackageInstalled===false?'not found':'unknown'}`,
  `Life360 requirements: ${checked.life360.status}`,
  checked.life360.reason,
  'Life360 simulation and real GPS restoration: not verified.',
  checked.message
 ].join('\n'):'';
}

async function loadDirectEndpoint(){
 const id=state.selected||'';
 if(!id){manualLoadedDevice='';$('wifi-manual-state').textContent='Select a paired iPhone to configure.';return}
 if(manualLoadedDevice===id||manualLoading)return;
 manualLoading=true;
 try{
   const v=await get('/api/device/wifi/manual');
   // If the user changed phones while the HTTP request was in flight, discard it.
   if(state.selected!==id)return;
   $('wifi-direct-ip').value=v.host||'';
   $('wifi-direct-port').value=v.port||49152;
   $('wifi-manual-state').textContent=v.enabled?'Direct endpoint enabled for this phone (local only).':(v.saved?'Direct endpoint saved but disabled.':'No direct endpoint configured.');
   manualLoadedDevice=id;
 }catch(e){$('wifi-manual-state').textContent='Unable to load direct endpoint: '+e.message}
 finally{manualLoading=false}
}

function renderQualityTrend(history){
 const c=$('quality-trend');if(!c||!c.getContext)return;
 const ctx=c.getContext('2d');if(!ctx)return;const w=c.width,h=c.height;
 ctx.clearRect(0,0,w,h);ctx.fillStyle='#142534';ctx.fillRect(0,0,w,h);
 if(!Array.isArray(history)||!history.length){ctx.fillStyle='#91a6b7';ctx.font='11px sans-serif';ctx.fillText('Connection timeline appears after 30 seconds',10,31);return}
 const bars=history.slice(-60),bw=w/bars.length;
 bars.forEach((sample,i)=>{
   const ok=sample.state==='ok',lat=Math.min(1000,Math.max(0,+sample.latencyMs||0));
   const bh=ok?Math.max(8,h-8-Math.min(h-12,lat/1000*(h-12))):8;
   ctx.fillStyle=ok?'#6bc9ba':'#ed939b';ctx.fillRect(i*bw+1,h-bh-3,Math.max(1,bw-2),bh);
 });
}
function renderState(){if(!state)return;
 const operation=state.asyncOperation||state.operation;
 if(operation&&operation.status==='running'){
  $('operation-banner').hidden=false;
  $('operation-banner-text').textContent=operation.label+' · '+(operation.elapsedSeconds??Math.max(0,Math.floor(Date.now()/1000-(operation.startedAt||Date.now()/1000))))+'s running. UI remains responsive.';
 }else if($('operation-banner')&&!engineOffline){$('operation-banner').hidden=true}
 if($('engine-state'))$('engine-state').textContent='Engine live · '+(state.version||'?')+' · '+Math.round(state.uptimeSeconds||0)+'s uptime';
 const prior=state.recovery;
 $('recovery-banner').hidden=!prior;
 if(prior){$('recovery-message').textContent=prior.device?'A previous session ended with a location hold or unfinished restore. Connect the same phone and send Restore; the app will not automatically resume a fake GPS fix.':'The GPS recovery journal was unreadable. Check GPS manually before starting.';$('recover-device').disabled=!prior.device||!!state.busy;}
 renderDevices();renderQualityTrend(state.connection?.healthTrend);$('demo-badge').hidden=!state.demo;$('awake-badge').textContent=state.wake?'● COMPUTER AWAKE':'○ AWAKE OFF';$('awake-badge').className='tag'+(state.wake?' green':'');
 const p=state.playback,h=state.connection||{},pinned=!!h.target,restoring=!!h.restorePending,online=!!h.connected;
 const observer=$('observer-quality'),details=$('session-metrics'),led=$('observer-dot');
 const age=h.lastSuccessAgeSeconds==null?'—':fmt(h.lastSuccessAgeSeconds,1)+'s';
 const holdSec=Number(h.sessionSeconds||0),duration=holdSec>3600?fmt(holdSec/3600,1)+'h':fmt(holdSec/60,1)+'m';
 observer.textContent=restoring?'Restore pending':online?'Healthy · '+String(h.healthScore??100)+'/100':pinned?'Reconnecting':'Idle';
 led.className='pulse-dot'+(online?' active':pinned?' delayed':'');
 details.textContent=pinned||restoring?`Last update ${age} ago · ${fmt(h.refreshes||0,0)} updates · ${fmt(h.reconnectEvents||0,0)} reconnects · ${duration} active · ${fmt(h.effectiveRateHz||0,2)} Hz observed / ${fmt(h.pacing?.pacingRateHz||h.updateRateHz||1,2)} Hz paced (${esc(h.pacing?.rateMode||'fixed')}) · p95 ${h.latencyP95Ms==null?'—':fmt(h.latencyP95Ms,0)+'ms'}${h.slowLink?' · SLOW LINK':''}`:
    `Update interval ${fmt(h.heartbeatSeconds||1,2)}s  ·  Ready for a device`;

 $('uptime').textContent='Engine uptime: '+fmt((state.uptimeSeconds||0)/3600,2)+' hours · '+(h.refreshes||0)+' location commands acknowledged';
 const link=$('link-badge');link.textContent=restoring?'◌ RESTORE PENDING':pinned?(online?'● GPS COMMANDS LIVE':(h.connection==='reconnecting'?'◌ RECONNECTING':'● CONNECTION ERROR')):'○ GPS IDLE';link.className='tag'+(online?' green':pinned?' amber':'');
 let title=restoring?'Restoring real GPS…':p?(p.paused?'Route paused':!online?'Route waiting for iPhone':p.holding?'Stopped at red light':'Route in motion'):state.busy?'Working…':pinned?(online?'Simulated GPS updates active':'Reconnecting to iPhone'):'Idle · simulation inactive';
 $('status-title').textContent=title;
 $('status-text').textContent=restoring?(h.lastError||'Attempting to clear simulated GPS; do not disconnect the iPhone…'):pinned&&!online?(h.lastError||'Attempting to reconnect to the selected iPhone…'):(state.message||'Ready');
 $('health-text').textContent=restoring?`Restore pending · retry in ${h.nextRetrySeconds||0}s · do not assume real GPS yet`:pinned?(online?`Developer service acknowledged ${h.refreshes||0} updates · latest ${h.lastSuccessAgeSeconds!=null?fmt(h.lastSuccessAgeSeconds,1)+'s ago':'recently'} · verify using Maps`:`Connection not confirmed · ${h.nextRetrySeconds||0}s to retry · last target preserved`):'No active GPS simulation (verify your actual phone location)';
 $('status-led').className='status-led'+(pinned?(online?' green':' amber'):state.busy?' amber':'');
 if(p){$('live-stats').innerHTML=`<b>${esc(p.name)} — ${fmt(p.percent)}%</b><br>${fmt(p.progress/1000,2)} / ${fmt(p.length/1000,2)} km &nbsp; · &nbsp; ${fmt(p.effectiveSpeed)} km/h (${esc(p.speedMode)})<br>GPS updates: ${p.sent} &nbsp; · &nbsp; traffic lights passed: ${p.lightCount} &nbsp; · &nbsp; remaining: ${p.lightsRemaining}${p.holding?`<br><b>⏱ ${esc(p.holdReason)} · ${fmt(p.holdRemaining)}s remaining</b>`:''}`;
 if(map&&p.point){if(!liveMarker)liveMarker=L.circleMarker([p.point.lat,p.point.lng],{radius:8,color:'#061f31',weight:3,fillColor:'#66d9c7',fillOpacity:1}).addTo(map);else liveMarker.setLatLng([p.point.lat,p.point.lng])}
 $('pause-route').textContent=p.paused?'▶ Resume':'Ⅱ Pause';}
 else{$('live-stats').textContent='Not playing.';if(liveMarker&&map){map.removeLayer(liveMarker);liveMarker=null}}
 $('log-lines').innerHTML=(state.log||[]).map(x=>`<p><time>${esc(x.at)}</time>${esc(x.message)}</p>`).reverse().join('');
}
function renderLibrary(){let filter=$('library-filter').value.toLowerCase();
 let fav=store.favorites.filter(x=>(x.name+' '+(x.folder||'')).toLowerCase().includes(filter));
 $('fav-list').innerHTML=fav.length?fav.map(x=>`<div class="list-item"><span>☆</span><span class="description"><b>${esc(x.name)}</b><small>${esc(x.folder||'Places')} · ${x.lat.toFixed(4)}, ${x.lng.toFixed(4)}</small></span><button data-fav-go="${esc(x.id)}">Go</button><button data-fav-del="${esc(x.id)}">×</button></div>`).join(''):'<div class="empty">No saved places</div>';
 $('fav-list').querySelectorAll('[data-fav-go]').forEach(b=>b.onclick=()=>{const f=store.favorites.find(x=>x.id===b.dataset.favGo);if(f){setPlace(f);showTab('move')}});
 $('fav-list').querySelectorAll('[data-fav-del]').forEach(b=>b.onclick=async()=>{await run(()=>post('/api/favorite',{action:'delete',id:b.dataset.favDel}));await loadData()});
 $('route-list').innerHTML=store.routes.length?store.routes.map(x=>`<div class="list-item"><span>⌁</span><span class="description"><b>${esc(x.name)}</b><small>${fmt(x.meters/1000,2)} km · ${esc(x.mode)}</small></span><button data-route-use="${esc(x.id)}">Load</button><button data-route-del="${esc(x.id)}">×</button></div>`).join(''):'<div class="empty">No saved routes</div>';
 $('route-list').querySelectorAll('[data-route-use]').forEach(b=>b.onclick=()=>{const r=store.routes.find(x=>x.id===b.dataset.routeUse);if(!r)return;plan=r;stops=r.stops.map(p=>({...p}));drawRoute();showTab('route');toast('Saved route loaded')});
 $('route-list').querySelectorAll('[data-route-del]').forEach(b=>b.onclick=async()=>{await run(()=>post('/api/route/delete',{id:b.dataset.routeDel}));await loadData()});
 $('history-list').innerHTML=store.history.length?store.history.slice(0,30).map(x=>`<div class="list-item"><span>◷</span><span class="description"><b>${esc(x.name)}</b><small>${esc(x.at)} · ${x.lat.toFixed(4)}, ${x.lng.toFixed(4)}</small></span><button data-history="${esc(x.id)}">Go</button></div>`).join(''):'<div class="empty">No recent locations</div>';
 $('history-list').querySelectorAll('[data-history]').forEach(b=>b.onclick=()=>{const p=store.history.find(x=>x.id===b.dataset.history);if(p){setPlace(p);showTab('move')}});
 const jobsel=$('job-route');jobsel.innerHTML=store.routes.map(r=>`<option value="${esc(r.id)}">${esc(r.name)}</option>`).join('')||'<option value="">Save a route first</option>';
}
function jobFields(){$('job-route-wrap').hidden=$('job-action').value!=='route';$('job-once-wrap').hidden=$('job-repeat').value!=='once';$('job-clock-wrap').hidden=$('job-repeat').value==='once';$('job-weekday-wrap').hidden=$('job-repeat').value!=='weekly'}
function scheduleTimeLabel(job){
 if(job.repeat==='once')return String(job.when||'').replace('T',' ');
 const repeat=job.repeat==='weekly'?$('job-weekday').options[job.weekday]?.textContent:job.repeat;
 return job.clock+' '+(repeat||job.repeat);
}
function renderJobs(){$('job-list').innerHTML=store.schedules.length?store.schedules.map(j=>`<div class="list-item"><span>${j.enabled?'◷':'○'}</span><span class="description"><b>${esc(j.name)}</b><small>${esc(j.action)} · ${esc(scheduleTimeLabel(j))}</small></span><button data-job-toggle="${esc(j.id)}">${j.enabled?'Disable':'Enable'}</button><button data-job-del="${esc(j.id)}">×</button></div>`).join(''):'<div class="empty">No schedules configured</div>';
 $('job-list').querySelectorAll('[data-job-toggle]').forEach(b=>b.onclick=async()=>{const j=store.schedules.find(x=>x.id===b.dataset.jobToggle);await run(()=>post('/api/schedule/toggle',{id:j.id,enabled:!j.enabled}));await loadData()});
 $('job-list').querySelectorAll('[data-job-del]').forEach(b=>b.onclick=async()=>{await run(()=>post('/api/schedule/delete',{id:b.dataset.jobDel}));await loadData()});
}
async function loadData(){store=await get('/api/data');if(!settingsDirty){$('keep-awake').checked=!!store.settings.keepAwake;$('update-hz').value=String(store.settings.rateHz||1);$('transport').value=store.settings.transport||'auto';$('rate-policy').value=store.settings.ratePolicy||'adaptive';$('retry-mode').value=store.settings.retryMode||'balanced';$('rate-profile').value=(store.settings.ratePolicy==='adaptive'&&store.settings.rateHz===.5)?'economy':(store.settings.ratePolicy==='adaptive'&&store.settings.rateHz===1)?'balanced':(store.settings.ratePolicy==='adaptive'&&store.settings.rateHz===4)?'responsive':'custom';$('auto-restore').value=String(store.settings.autoRestoreMinutes||0)}renderLibrary();renderJobs();lastDataRefresh=Date.now()}
async function poll(){if(pollBusy)return;if(document.hidden&&Date.now()-lastHiddenPoll<8000)return;lastHiddenPoll=Date.now();pollBusy=true;try{
 state=await get('/api/state');renderState();
 $('engine-alert').hidden=true;
 if(state.selected!==manualLoadedDevice)await loadDirectEndpoint();
 if(Date.now()-lastDataRefresh>(document.hidden?60000:25000))await loadData();
 }catch(e){
 $('status-text').textContent='Local engine not responding: '+e.message;
 $('link-badge').textContent='ENGINE OFFLINE';
 $('engine-alert').hidden=false;
 $('engine-alert-text').textContent=e.message;
 }finally{pollBusy=false}}
function fileDownload(blob,filename){const url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download=filename;document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),2500)}
async function waitCopilotJob(ack){
 if(!ack?.jobId)throw Error('Kare did not return a planning operation.');
 for(let i=0;i<108;i++){
  await sleep(500);
  const v=await get('/api/copilot/job?id='+encodeURIComponent(ack.jobId),7000);
  if(v.status==='succeeded')return v.result;
  if(v.status==='failed')throw Error(v.error||'Could not prepare the request.');
  if(i%2===0)$('copilot-live').textContent='Preparing a safe preview · '+Math.ceil((i+1)/2)+'s';
 }
 throw Error('Copilot is still processing. Retry after the current request completes.');
}
function showCopilotPreview(v){
 copilotPreview=v;
 $('copilot-preview').hidden=false;
 $('copilot-summary').textContent=v.summary||'Prepared action';
 const routeEnd=v.restoreWhenDone===true?' Request real GPS restoration when the route ends.':
                v.restoreWhenDone===false?' Hold the last simulated location when the route ends.':'';
 $('copilot-details').textContent=(v.details||'')+routeEnd;
 const modeLabels={ai:'AI MODEL','hosted-ai':'HOSTED AI',imported:'IMPORTED'};
 $('copilot-mode').textContent=modeLabels[v.mode]||'OFFLINE';
 $('copilot-live').textContent='Preview ready. No GPS changes were made.';
 const choices=Array.isArray(v.candidates)?v.candidates:[];
 const mustChoose=Boolean(v.requiresChoice)&&choices.length>1;
 $('copilot-choice-wrap').hidden=choices.length<2;
 $('copilot-choice').replaceChildren();
 if(mustChoose){
  const placeholder=document.createElement('option');
  placeholder.value='';placeholder.textContent='Choose a specific destination…';
  $('copilot-choice').append(placeholder);
 }
 choices.forEach((item,i)=>{const option=document.createElement('option');option.value=String(i);option.textContent=item.name+' · '+Number(item.lat).toFixed(4)+', '+Number(item.lng).toFixed(4);$('copilot-choice').append(option)});
 const needsApproval=Boolean(v.approvalRequired);
 $('copilot-apply').hidden=!needsApproval;
 $('copilot-apply').disabled=mustChoose;
 $('copilot-safety').textContent=mustChoose
   ?'Several distant places match. Choose the intended destination before approving.'
   :v.needsDevice?'Approval sends a device command. It is not proof that GPS was applied; check the iPhone.':
   'Review this preview before applying. Saved places and prepared routes are local.';
 if(v.action==='teleport'||v.action==='favorite_go'){
  $('copilot-apply').textContent='Approve: set simulated GPS';
 }else if(v.action==='route'){
  $('copilot-apply').textContent=v.autoplay?'Approve: start simulation':'Use this route';
 }else if(v.action==='schedule'){
  $('copilot-safety').textContent='Saved disabled. You can enable it in Schedules after reviewing the time and action.';
  $('copilot-apply').textContent='Save disabled schedule';
 }else if(v.action==='favorite'){
  $('copilot-apply').textContent='Save to Favorites';
 }else if(v.action==='restore'){
  $('copilot-apply').textContent='Request GPS restoration';
 }else $('copilot-apply').textContent='Approve and apply';
}
function externalCopilotPrompt(request, now=new Date()){
 const pad=value=>String(value).padStart(2,'0');
 const date=[now.getFullYear(),pad(now.getMonth()+1),pad(now.getDate())].join('-');
 const clock=pad(now.getHours())+':'+pad(now.getMinutes());
 return [
  'Turn the request below into one Kareless plan. Reply with one JSON object using only the fields below.',
  'For a location, use {"version":1,"action":"location","place":"named place or street address"}.',
  'For a trip, use {"version":1,"action":"trip","origin":"start","destination":"end","via":[],"mode":"drive","speedKmh":40,"restoreWhenDone":true}.',
  'Trip mode may be drive, walk, bike, or direct. Use up to three named intermediate stops. Omit speedKmh to use the mode default. Convert any specified mph to km/h.',
  'Use only the places and addresses in the request. Include their city and region when supplied.',
  'For a routine, add a schedule object to the location or trip. For scheduled real GPS restoration, use action "restore" with a schedule.',
  'For one occurrence, schedule is {"name":"short name","repeat":"once","when":"YYYY-MM-DDTHH:MM"}.',
  'For recurrence, schedule is {"name":"short name","repeat":"daily","clock":"HH:MM"}. For Monday through Friday use "weekdays". For one day per week use "weekly" and a numeric weekday from 0 for Monday to 6 for Sunday.',
  'Use the computer’s local calendar and 24-hour clock. Local date and time when copied: '+date+'T'+clock+'.',
  'If information is missing or a requested action or repeat pattern is unsupported, reply with {"version":1,"clarification":"one short question or explanation"}.',
  'User request: '+JSON.stringify(request)
 ].join('\n');
}
async function copyExternalCopilotPrompt(){
 const request=$('copilot-input').value.trim();
 if(request.length<3){toast('Enter the trip, location, or routine first.',true);$('copilot-input').focus();return;}
 const prompt=externalCopilotPrompt(request);
 try{
  await navigator.clipboard.writeText(prompt);
  $('copilot-prompt-copy-wrap').hidden=true;
  $('copilot-prompt-copy').value='';
  $('copilot-live').textContent='Prompt copied. Paste it into ChatGPT or Claude and bring back the JSON reply.';
 }catch{
  $('copilot-prompt-copy-wrap').hidden=false;
  $('copilot-prompt-copy').value=prompt;
  $('copilot-prompt-copy').focus();
  $('copilot-prompt-copy').select();
  $('copilot-live').textContent='Copy the selected prompt, then paste it into ChatGPT or Claude.';
 }
}
function planCopilot(){
 const prompt=$('copilot-input').value.trim();
 if(prompt.length<3){toast('Tell Kare what you would like to do.',true);return;}
 return prepareCopilot('/api/copilot/plan',{prompt,current:{...coords(),name:$('point-name').value}});
}
function importCopilot(){
 const text=$('copilot-import-text').value.trim();
 if(!text){toast('Paste the JSON reply first.',true);return;}
 return prepareCopilot('/api/copilot/import',{text});
}
async function prepareCopilot(path, body){
 if(copilotBusy)return;
 copilotBusy=true;copilotPreview=null;
 const planningButtons=['copilot-plan','copilot-import','copilot-clear'];
 $('copilot-preview').hidden=true;
 planningButtons.forEach(id=>$(id).disabled=true);
 $('copilot-live').textContent='Understanding your request…';
 try{
  const preview=await waitCopilotJob(await post(path,body));
  showCopilotPreview(preview);
  if(preview.mode==='imported')$('copilot-preview').scrollIntoView({block:'nearest'});
 }catch(e){$('copilot-live').textContent='Could not prepare preview: '+e.message;toast(e.message,true)}
 finally{copilotBusy=false;planningButtons.forEach(id=>$(id).disabled=false);}
}
async function applyCopilot(){
 if(!copilotPreview||copilotBusy)return;
 copilotBusy=true;
 $('copilot-apply').disabled=true;
 const preview=copilotPreview;
 try{
  const selection=$('copilot-choice').value;
  if(preview.requiresChoice && selection===''){
   throw Error('Choose a destination from the list before approving.');
  }
  const choiceIndex=selection===''?null:Number(selection);
  const result=await post('/api/copilot/apply',{planId:preview.planId,choiceIndex});
  copilotPreview=null;$('copilot-preview').hidden=true;
  if(result.place && result.action!=='favorite')setPlace(result.place);
  if(result.action==='favorite'){await loadData();}
  if(result.action==='schedule'){
   showTab('schedule');
   await loadData().catch(()=>toast('Schedule saved. Reopen Kareless if the list does not refresh.',true));
  }
  if(result.route){plan=result.route;stops=result.route.stops.map(p=>({...p}));
   if(result.speedKmh){$('speed').value=result.speedKmh;syncSpeed('speed')}
   if(preview.mode==='imported'){
    $('loop').value='once';$('speed-mode').value='fixed';
    $('restore-end').checked=Boolean(result.restoreWhenDone);trafficFields();
   }
   drawRoute();showTab('route')}
  $('copilot-live').textContent=result.message||'Action sent to Kareless.';
  toast(result.message||'Action requested.');await poll();
 }catch(e){
  copilotPreview=null;$('copilot-preview').hidden=true;
  $('copilot-live').textContent='Action not confirmed: '+e.message+' Preview again before retrying.';
  toast(e.message,true);
 }finally{copilotBusy=false;$('copilot-apply').disabled=false}
}

function on(id,fn){$(id).addEventListener('click',fn)}
function bind(){initTabs();initMap();renderStops();trafficFields();jobFields();
 on('copilot-plan',planCopilot);
 on('copilot-copy-prompt',copyExternalCopilotPrompt);
 on('copilot-import',importCopilot);
 on('copilot-apply',applyCopilot);
 $('copilot-choice').addEventListener('change',()=>{
  if(copilotPreview?.requiresChoice){
   $('copilot-apply').disabled=$('copilot-choice').value==='';
  }
 });
 on('copilot-mic',()=>{
  const Recognizer=window.SpeechRecognition||window.webkitSpeechRecognition;
  if(!Recognizer){toast('Speech dictation is not supported by this browser or desktop WebView.',true);return}
  try{const recognition=new Recognizer();recognition.lang='en-US';recognition.maxAlternatives=1;recognition.interimResults=false;
   $('copilot-live').textContent='Microphone active. Dictation will fill the text box only.';
   recognition.onresult=e=>{const transcript=e.results[0][0].transcript;$('copilot-input').value=transcript;$('copilot-live').textContent='Dictation received. Review and click Create preview.'};
   recognition.onerror=e=>{$('copilot-live').textContent='Dictation unavailable: '+e.error};
   recognition.start();}catch(e){toast('Could not start dictation: '+e.message,true)}
 });
 on('copilot-clear',()=>{$('copilot-input').value='';$('copilot-preview').hidden=true;copilotPreview=null;$('copilot-live').textContent='Ready. Describe what you want.'});
 on('copilot-cancel',()=>{$('copilot-preview').hidden=true;copilotPreview=null;$('copilot-live').textContent='Preview discarded. No device command was sent.'});
 $('copilot-input').addEventListener('keydown',e=>{if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();planCopilot()}});
 document.querySelectorAll('[data-copilot-example]').forEach(button=>button.onclick=()=>{$('copilot-input').value=button.dataset.copilotExample;planCopilot()});
 on('recover-device',async()=>{if(!confirm('Send a clear simulated-location command to the iPhone from your previous session?'))return;await run(()=>post('/api/device/recover'),'Restore request started. Verify location after it completes.');await poll()});
 on('scan',async()=>{const s=await run(()=>post('/api/device/scan',{},18000),'Device scan complete');if(s)await poll()});
 on('engine-retry',async()=>{await poll();if(!engineOffline)toast('Kareless engine is responding')});
 on('engine-ping',async()=>{try{const t=performance.now();const v=await get('/api/health',5500);toast('Engine '+v.version+' responds in '+Math.round(performance.now()-t)+' ms')}catch(e){toast(e.message,true)}});
 on('renew-link',async()=>{
  if(!confirm('Reconnect the current GPS device tunnel? The selected location will be retained and updates may pause briefly.'))return;
  const result=await run(()=>post('/api/device/link/renew'),'Fresh GPS link requested. Watch the connection monitor.');
  if(result)$('recovery-tool-feedback').textContent='Link refresh requested. The previous GPS target is retained.';
 });
 on('forget-wifi-hint',async()=>{
  if(!confirm('Clear the previously authenticated Wi-Fi address hint? Your RemotePairing credentials and manual-IP profile will remain intact.'))return;
  const result=await run(()=>post('/api/device/wifi/forget-cache'));
  if(result){$('recovery-tool-feedback').textContent=result.message;toast(result.message)}
 });
 on('engine-snapshot',async()=>{
  const result=await run(()=>get('/api/engine/diagnostic-snapshot'));
  if(result){fileDownload(new Blob([JSON.stringify(result,null,2)],{type:'application/json'}),'kareless-debug-snapshot.json');toast('Sanitized engine snapshot exported')}
 });
 on('copy-support',async()=>{
  const result=await run(()=>get('/api/engine/diagnostic-snapshot'));
  if(!result)return;
  const h=result.connection||{},e=result.engine||{};
  const lines=['Kareless '+result.version,'Engine: '+(e.gpsWorkerAlive?'running':'not running'),
   'Device link: '+(h.connection||'unknown'),'Recent update age (s): '+(h.lastSuccessAgeSeconds??'n/a'),
   'Reconnect attempts: '+(h.reconnectEvents??0),'Failures: '+(h.totalFailures??0),
   'Requested frequency: '+(h.updateRateHz??0)+' Hz','Measured frequency: '+(h.effectiveRateHz??0)+' Hz',
   'Operation: '+(e.operationLabel||'none')+' / '+(e.operationStatus||'idle'),
   'Wi-Fi attempts: '+(result.wirelessAttempts?.length??0),'Last error: '+(result.lastError||'none')];
  try{
   if(navigator.clipboard&&window.isSecureContext)await navigator.clipboard.writeText(lines.join('\n'));
   else{const input=document.createElement('textarea');input.value=lines.join('\n');document.body.append(input);input.select();document.execCommand('copy');input.remove()}
   toast('Redacted support summary copied');
  }catch(err){toast('Clipboard unavailable. Export an engine snapshot instead.',true)}
 });

 $('device-select').onchange=async()=>{if(!($('device-select').value))return;manualLoadedDevice='';await run(()=>post('/api/device/select',{udid:$('device-select').value}));await poll()};
 on('prepare',()=>run(()=>post('/api/device/prepare'),'Device preparation queued'));
 on('android-scan',()=>run(()=>post('/api/device/android/scan'),'Read-only Android scan queued'));
 on('android-check',()=>run(()=>post('/api/device/android/readiness',{deviceId:$('android-device').value,formFactor:$('android-form-factor').value}),'Read-only Android checks queued'));
 $('android-device').onchange=()=>renderAndroidReadiness();
 on('pair-wifi',async()=>{if(!confirm('Connect the iPhone over USB and trust this computer before enabling wireless connections. Continue?'))return;await run(()=>post('/api/device/wifi/pair'),'Wi-Fi setup requested');await poll()});
 on('discover-wifi',async()=>{await run(()=>post('/api/device/wifi/discover'),'Searching for paired devices on your network…');await poll()});
 on('host-pair-wifi',async()=>{if(!confirm('On iOS 27+: Open Settings > Developer > Paired Macs, and keep your iPhone on the same Wi-Fi. Kareless will display the pairing code here. Start pairing?'))return;await run(()=>post('/api/device/wifi/host-pair'),'Waiting for iPhone pairing…');await poll()});
 on('diagnose',()=>run(()=>post('/api/device/diagnose'),'Read-only diagnostics queued'));
 on('probe-wifi',async()=>{const r=await run(async()=>awaitDeviceOperation(await post('/api/device/wifi/probe'),'Wi-Fi link test'),'Checking paired Wi-Fi connection');if(r)toast(r.reachable?'Wi-Fi link verified':'Wi-Fi unavailable: '+r.reason,!r.reachable)});
 on('wifi-manual-save',async()=>{
   const host=$('wifi-direct-ip').value.trim(),port=Number($('wifi-direct-port').value);
   if(!/^\d{1,3}(\.\d{1,3}){3}$/.test(host)||!Number.isInteger(port)||port<1||port>65535){toast('Enter a valid numeric iPhone IPv4 and port.',true);return}
   const v=await run(()=>post('/api/device/wifi/manual',{host,port,enabled:true}));
   if(v){manualLoadedDevice='';await loadDirectEndpoint();toast('Direct endpoint saved. Select Wi-Fi only in Settings, then Test full developer tunnel.')} 
 });
 on('wifi-manual-disable',async()=>{const v=await run(()=>post('/api/device/wifi/manual',{enabled:false}));if(v){manualLoadedDevice='';await loadDirectEndpoint();toast('Manual endpoint disabled; saved pairing and regular discovery unchanged.')}});
 on('wifi-direct-test',async()=>{
   $('wifi-manual-state').textContent='Testing direct network and phone authentication…';
   const v=await run(async()=>awaitDeviceOperation(await post('/api/device/wifi/direct-test'),'Direct IP authentication'));
   if(v){$('wifi-manual-state').textContent=(v.authenticated?'✓ ':'! ')+v.message;
   toast(v.message,!v.authenticated)}
 });
 on('wifi-tunnel-test',async()=>{
   $('wifi-manual-state').textContent='Testing authenticated RemotePairing and developer services…';
   const v=await run(async()=>awaitDeviceOperation(await post('/api/device/wifi/tunnel-test'),'Developer tunnel test'));
   if(v){$('wifi-manual-state').textContent=v.tunnel?('Developer tunnel OPEN · '+v.serviceCount+' services · DVT: '+(v.dvtAvailable?'yes':'no')+' · Core Location: '+(v.coreLocationAvailable?'yes':'no')+' · '+v.latencyMs+'ms'):'Developer tunnel FAILED · '+v.message;
   toast(v.developerReady?'Developer tunnel is ready. Verify any location changes on the iPhone.':'Developer tunnel not ready: '+v.message,!v.developerReady)}
 });
 on('pathfinder-run',async()=>{
  $('pathfinder-summary').textContent='Pathfinder is checking authorized Wi-Fi endpoints. GPS will not be modified…';
  const report=await run(async()=>awaitDeviceOperation(await post('/api/pathfinder/run'),'Pathfinder Wi-Fi analysis'));
  if(report){state.pathfinderReport=report;renderPathfinder(report);toast('Pathfinder: '+report.label)}
  else await poll();
 });
 on('pathfinder-history',async()=>{
  const info=await run(()=>get('/api/pathfinder/history'));
  if(info){const node=$('pathfinder-history-result');node.hidden=false;
   node.textContent=info.runs?.length?info.runs.slice(-10).reverse().map(x=>new Date(x.generatedAt*1000).toLocaleTimeString()+' · '+x.verdict+' · '+x.source+' · '+x.elapsedMs+'ms').join('\n'):'No Pathfinder checks in this session.';
  }
 });
 on('pathfinder-export',async()=>{
  const report=await run(()=>get('/api/pathfinder/report'));
  if(report){fileDownload(new Blob([JSON.stringify(report,null,2)],{type:'application/json'}),'kareless-pathfinder-report.json');toast('Privacy-redacted Pathfinder report exported')}
 });
 on('wifi-doctor',async()=>{await run(()=>post('/api/device/wifi/doctor'),'Windows Wi-Fi Doctor started');await poll()});
 on('wifi-benchmark',async()=>{await run(()=>post('/api/device/wifi/benchmark'),'Benchmark started; results will appear here');await poll()});
 on('wifi-trace',async()=>{
  const report=await run(()=>get('/api/wifi/trace'));
  if(!report)return;
  const el=$('wifi-trace-result');el.hidden=false;
  el.textContent=report.attempts.length?report.attempts.map(x=>
    new Date(x.time*1000).toLocaleTimeString()+' · '+x.addressFamily+':'+x.port+' · '+x.status+' · '+x.latencyMs+' ms'+(x.error?' · '+x.error:'')).join('\n'):
    'No authenticated Wi-Fi connection attempts in this Kareless session yet.';
 });
 on('wifi-doctor-export',async()=>{const r=await run(()=>get('/api/wifi/doctor/report'));if(r){fileDownload(new Blob([JSON.stringify(r,null,2)],{type:'application/json'}),'kareless-wifi-report.json');toast('Sanitized Wi-Fi report saved')}});
 on('teleport',async()=>{await run(()=>post('/api/teleport',{...coords(),name:$('point-name').value}),'Sending location to device…');await poll()});
 on('restore',async()=>{await run(()=>post('/api/restore'),'Restore command queued');await poll()});
 const retryNow=()=>run(()=>post('/api/device/retry'),'GPS retry requested');
 on('retry-main',retryNow);on('retry-link',retryNow);
 on('quit-app',async()=>{
   const warning='Quit Kareless and request real GPS restoration?\n\nIf the phone is disconnected, the restore may NOT succeed. Reconnect and Restore before quitting whenever possible.';
   if(!confirm(warning))return;
   try{await post('/api/exit');$('status-title').textContent='Shutting down…';$('status-text').textContent='A GPS restore was requested. Verify your phone after the engine exits.';toast('Closing Kareless. Check your real GPS afterward.');setTimeout(()=>{window.close()},1200)}
   catch(e){toast('Quit failed: '+e.message,true)}
 });
 on('fav-current',async()=>{const name=$('point-name').value||'My place';await run(()=>post('/api/favorite',{action:'add',...coords(),name}),'Bookmarked: '+name);await loadData()});
 document.querySelectorAll('.nudge').forEach(b=>b.onclick=()=>run(()=>post('/api/nudge',{bearing:+b.dataset.bearing,meters:+$('nudge-meters').value}),'Nudge requested'));
 ['lat','lng'].forEach(id=>$(id).onchange=()=>{try{setPlace({...coords(),name:$('point-name').value},false)}catch(e){toast(e.message,true)}});
 on('add-current',()=>{try{addStop({...coords(),name:$('point-name').value})}catch(e){toast(e.message,true)}});
 on('map-add',()=>{try{addStop({...coords(),name:$('point-name').value});showTab('route')}catch(e){toast(e.message,true)}});
 on('reverse',()=>{stops.reverse();plan=null;drawRoute()});on('clear-stops',()=>{stops=[];plan=null;drawRoute()});
 $('route-mode').addEventListener('change',()=>{if(plan){plan=null;drawRoute();toast('Route type changed. Plan the route again to use this mode.')}});
 on('plan-route',async()=>{const v=await run(()=>post('/api/route/plan',{stops,mode:$('route-mode').value}),'Route planned');if(v){plan=v;drawRoute()}});
 on('save-route',async()=>{if(!plan){toast('Plan or import a route first',true);return}const name=prompt('Name this route:',plan.name||'My route');if(name===null)return;const v=await run(()=>post('/api/route/save',{id:plan.id,name}),'Route saved');if(v){plan=v;await loadData()}});
 on('start-route',async()=>{if(!plan){toast('Plan or load a route first',true);return}const v=await run(()=>post('/api/route/start',{id:plan.id,...routeSettings()}),'Route starting');if(v)await poll()});
 on('pause-route',()=>run(()=>post('/api/route/pause',{paused:!state.playback?.paused})));
 on('stop-route',()=>run(()=>post('/api/route/stop'),'Stopping route'));
 on('manual-stop',()=>run(()=>post('/api/route/manualstop',{seconds:+$('manual-seconds').value}),'Manual red light requested'));
 $('speed').addEventListener('input',()=>syncSpeed('speed'));$('speed-range').addEventListener('input',()=>syncSpeed('speed-range'));
 document.querySelectorAll('#presets button').forEach(b=>b.onclick=()=>{$('speed').value=b.dataset.speed;syncSpeed('speed')});
 ['traffic-mode','duration-mode','speed-mode'].forEach(id=>$(id).onchange=()=>{trafficFields();liveSettings()});
 ['traffic-count','traffic-min-count','traffic-max-count','duration-seconds','duration-min','duration-max','speed-min','speed-max','loop','restore-end'].forEach(id=>$(id).addEventListener('change',liveSettings));
 on('search-button',search);$('search-input').addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();search()}});
 document.addEventListener('click',e=>{if(!e.target.closest('.search'))$('search-results').hidden=true});
 on('zoom-home',()=>{if(map)map.setView([place.lat,place.lng],14)});
 on('copy-location',async()=>{const value=`${place.lat.toFixed(7)}, ${place.lng.toFixed(7)}`;try{await navigator.clipboard.writeText(value);toast('Coordinates copied')}catch(e){toast('Copy failed; coordinates: '+value,true)}});
 document.addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&e.shiftKey&&e.key.toLowerCase()==='k'){e.preventDefault();showTab('assistant');$('copilot-input').focus()}else if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'){e.preventDefault();$('search-input').focus();$('search-input').select()}if(e.key==='Escape'){$('search-results').hidden=true;$('log-drawer').hidden=true}if(e.altKey&&e.shiftKey&&e.key.toLowerCase()==='r'){e.preventDefault();if(confirm('Request real GPS restoration now?'))run(()=>post('/api/restore'),'Restore requested')}if(e.altKey&&e.key.toLowerCase()==='m'){e.preventDefault();setMapStyle(MAP_STYLES[(MAP_STYLES.indexOf(tile)+1)%MAP_STYLES.length])}if(e.altKey&&['1','2','3','4','5','6'].includes(e.key)){e.preventDefault();showTab(['move','route','schedule','library','settings','assistant'][+e.key-1])}});
 $('tile-mode').addEventListener('change',e=>{setMapStyle(e.target.value)});
 on('map-reload',()=>{mapFallbackDone=false;setMapStyle(tile);if(map)map.invalidateSize();toast('Map provider reloaded')});
 on('export-gpx',async()=>{if(!plan){toast('Load a saved route first',true);return}if(!store.routes.some(r=>r.id===plan.id)){toast('Save the route before exporting GPX',true);return}try{let response=await fetch('/api/gpx?id='+encodeURIComponent(plan.id),{headers:{'X-Kareless-Token':token}});if(!response.ok)throw Error((await response.json()).error);fileDownload(await response.blob(),'kareless-route.gpx')}catch(e){toast(e.message,true)}});
 $('gpx-file').onchange=async e=>{const file=e.target.files[0];if(!file)return;if(file.size>5_000_000){toast('GPX files limited to 5 MB',true);return}const data=await file.text();const r=await run(()=>post('/api/gpx/import',{gpx:data,name:file.name.replace(/\.gpx$/i,'')}),'GPX imported');if(r){plan=r;stops=r.stops;drawRoute()}e.target.value=''};
 on('save-job',async()=>{let job={name:$('job-name').value,action:$('job-action').value,repeat:$('job-repeat').value,
 when:$('job-when').value,clock:$('job-clock').value,weekday:+$('job-weekday').value,
 ...coords(),routeId:$('job-route').value,...routeSettings()};
 const v=await run(()=>post('/api/schedule/save',job),'Schedule saved');if(v)await loadData()});
 ['job-action','job-repeat'].forEach(id=>$(id).onchange=jobFields);
 $('library-filter').oninput=renderLibrary;
 on('clear-history',async()=>{if(!confirm('Clear local recent-location history?'))return;await run(()=>post('/api/history/clear'));await loadData()});
 ['keep-awake','update-hz','rate-policy','retry-mode','transport','auto-restore'].forEach(id=>$(id).addEventListener('change',()=>{settingsDirty=true}));
 on('save-settings',async()=>{const v=await run(()=>post('/api/settings',{keepAwake:$('keep-awake').checked,rateHz:+$('update-hz').value,ratePolicy:$('rate-policy').value,retryMode:$('retry-mode').value,transport:$('transport').value,autoRestoreMinutes:+$('auto-restore').value}),'Settings applied to active GPS session');if(v){settingsDirty=false;await loadData()}await poll()});
 $('rate-profile').onchange=()=>{const presets={economy:{rateHz:.5,ratePolicy:'adaptive'},balanced:{rateHz:1,ratePolicy:'adaptive'},responsive:{rateHz:4,ratePolicy:'adaptive'}};const v=presets[$('rate-profile').value];if(v){$('update-hz').value=String(v.rateHz);$('rate-policy').value=v.ratePolicy;settingsDirty=true;toast('Profile selected. Click Save settings to apply.')}};
 on('run-doctor',async()=>{const r=await run(()=>get('/api/doctor'));if(!r)return;doctorReport=r;const lines=r.checks.map(x=>(x.status==='ok'?'✓ ':'! ')+x.detail+(x.action?' · '+x.action:''));$('doctor-results').textContent=lines.join('\n');toast('Connection self-check complete')});
 on('export-doctor',async()=>{if(!doctorReport){toast('Run the self-check first',true);return}fileDownload(new Blob([JSON.stringify(doctorReport,null,2)],{type:'application/json'}),'kareless-doctor-report.json')});
 on('membership-start',async()=>{const v=await run(()=>post('/api/license/start'));if(v){if(v.method==='license-key'){$('membership-instructions').textContent='Open '+v.url+', verify your email and copy a license key from Account & Billing. Paste it above and select Activate license.';$('membership-poll').hidden=true}else{$('membership-instructions').textContent='Open '+v.url+' and enter code '+v.code+' under Desktop authorization. Then click Finish legacy development sign-in.';$('membership-poll').hidden=false}}});
 on('membership-activate',async()=>{const input=$('membership-key');const key=input.value;input.value='';const v=await run(()=>post('/api/license/activate',{key}));if(v){$('membership-instructions').textContent='This installation is connected to your '+v.tier+' plan. Subscription and device limits are checked by Kareless.';toast('Desktop license activated');await loadMembership(true)}});
 on('membership-refresh',async()=>{await loadMembership(true)});
 on('membership-poll',async()=>{const v=await run(()=>post('/api/license/poll'));if(v){if(v.status==='approved'){toast('Desktop membership connected');$('membership-instructions').textContent='Desktop approved.'}else toast('Waiting for approval in your browser');await loadMembership()}});
 on('membership-logout',async()=>{if(!confirm('Remove this computer’s stored license key? GPS restoration remains available. The account’s device slot stays reserved until you reset devices on the website.'))return;const v=await run(()=>post('/api/license/logout'));if(v){$('membership-key').value='';$('membership-instructions').textContent=v.serverDeviceRetained?'Local key removed. Manage device resets from your Kareless account.':'Desktop disconnected.'}await loadMembership()});
 on('cloud-connect',async()=>{if(!confirm('Allow commands from this Cloud organization to control the selected iPhone on this computer? You can disconnect anytime.'))return;await run(()=>post('/api/cloud/enroll',{url:$('cloud-url').value,code:$('cloud-code').value,name:$('cloud-name').value}),'Cloud agent enrolled');$('cloud-code').value='';await poll()});
 let dismissedUpdate='',announcedUpdate='';
 function showUpdateAnnouncement(r){
  const available=r.status==='checked'&&r.updateAvailable===true&&r.supportedPlatform===true;
  const ready=r.status==='ready'&&r.canInstall===true;
  const version=typeof r.version==='string'&&/^\d{1,6}\.\d{1,6}\.\d{1,6}$/.test(r.version)?r.version:'';
  const visible=!!version&&(available||ready)&&dismissedUpdate!==version;
  $('update-announcement').hidden=!visible;
  if(visible){
   announcedUpdate=version;
   const message=ready?'Kareless '+version+' is verified and ready. Choose when to install and restart.':'Kareless '+version+' is available. Review the signed release before downloading.';
   if($('update-announcement-text').textContent!==message)$('update-announcement-text').textContent=message;
  }
 }
 on('review-update',()=>{showTab('settings');$('check-updates').scrollIntoView({block:'center'});$('check-updates').focus()});
 on('dismiss-update',()=>{dismissedUpdate=announcedUpdate;$('update-announcement').hidden=true});
 async function refreshUpdater(){
  try{
   const r=await get('/api/updates/status',3500);
   $('update-result').textContent=(r.message||r.status||'No update check')+(r.version?' · v'+r.version:'')+(r.notes?' · '+r.notes.slice(0,400):'');
   $('check-updates').disabled=r.reason==='store_managed';
   $('download-update').disabled=!(r.status==='checked'&&r.updateAvailable&&r.supportedPlatform);
   $('install-update').disabled=!(r.status==='ready'&&r.canInstall);
   showUpdateAnnouncement(r);
  }catch(e){$('update-result').textContent='Updater status unavailable. Try again later.';showUpdateAnnouncement({})}
 }
 on('check-updates',async()=>{const r=await run(()=>post('/api/updates/check'));if(r)await refreshUpdater()});
 on('download-update',async()=>{if(!confirm('Download this signed Kareless update? The existing app will stay running until you explicitly install.'))return;
  const r=await run(()=>post('/api/updates/download'));if(r)await refreshUpdater()});
 on('install-update',async()=>{
  if(!confirm('Install this verified update and restart Kareless?\n\nFirst restore real GPS and confirm on your phone. This will close Kareless and back up the previous app.'))return;
  try{const r=await post('/api/updates/install');$('update-result').textContent=r.message;toast('Closing Kareless for update; verify your real GPS first.')}catch(e){toast(e.message,true)}
 });
 setInterval(refreshUpdater,3500);refreshUpdater();
 on('cloud-disable',async()=>{if(!confirm('Disconnect this desktop from Kareless Cloud?'))return;await run(()=>post('/api/cloud/disable'),'Cloud agent disabled');await poll()});
 on('session-report',async()=>{try{const report=await get('/api/session/report');const blob=new Blob([JSON.stringify(report,null,2)],{type:'application/json'});fileDownload(blob,'kareless-session-report.json');toast('Session diagnostics exported; review them before sharing.')}catch(e){toast(e.message,true)}});
 on('copy-map-link',async()=>{try{const p=coords(),link=`https://www.google.com/maps/search/?api=1&query=${p.lat.toFixed(7)}%2C${p.lng.toFixed(7)}`;if(navigator.clipboard&&window.isSecureContext)await navigator.clipboard.writeText(link);else{const e=document.createElement('textarea');e.value=link;document.body.append(e);e.select();document.execCommand('copy');e.remove()}$('coordinate-tool-output').hidden=false;$('coordinate-tool-output').textContent=link;toast('Maps link copied')}catch(e){toast(e.message,true)}});
 on('convert-dms',()=>{try{const p=coords();const dms=(x,lat)=>{const a=Math.abs(x),d=Math.floor(a),m=Math.floor((a-d)*60),sec=((a-d)*60-m)*60;return `${d}° ${m}' ${sec.toFixed(3)}\" ${lat?(x>=0?'N':'S'):(x>=0?'E':'W')}`};$('coordinate-tool-output').hidden=false;$('coordinate-tool-output').textContent=dms(p.lat,true)+' · '+dms(p.lng,false);toast('Converted to degrees, minutes, seconds')}catch(e){toast(e.message,true)}});
 on('copy-coordinates',async()=>{try{const p=coords();const value=p.lat.toFixed(7)+', '+p.lng.toFixed(7);if(navigator.clipboard&&window.isSecureContext){await navigator.clipboard.writeText(value)}else{const el=document.createElement('textarea');el.value=value;document.body.appendChild(el);el.select();document.execCommand('copy');el.remove()}toast('Coordinates copied')}catch(e){toast(e.message,true)}});
 on('backup',async()=>{const blob=new Blob([JSON.stringify(await get('/api/backup'),null,2)],{type:'application/json'});fileDownload(blob,'kareless-data-backup.json')});
 $('backup-file').onchange=async e=>{const f=e.target.files[0];if(!f)return;if(f.size>6_000_000){toast('Backup too large',true);return}try{const backup=JSON.parse(await f.text());if(confirm('Replace your local favorites, routes and schedules with this backup?')){await run(()=>post('/api/backup/import',{backup}),'Backup imported');await loadData()}}catch(err){toast('Invalid backup: '+err.message,true)}e.target.value=''};
 const toggleLog=()=>{$('log-drawer').hidden=!$('log-drawer').hidden};on('log-toggle',toggleLog);on('show-log',toggleLog);on('close-log',()=>{$('log-drawer').hidden=true});
 on('wake-refresh',()=>run(()=>post('/api/device/scan'),'Devices refreshed'));
 const n=new Date(Date.now()+3600*1000),pad=v=>String(v).padStart(2,'0');$('job-when').value=`${n.getFullYear()}-${pad(n.getMonth()+1)}-${pad(n.getDate())}T${pad(n.getHours())}:${pad(n.getMinutes())}`;
}
async function search(){let q=$('search-input').value.trim();if(!q)return;const coordsMatch=q.match(/^\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*$/);if(coordsMatch){setPlace({lat:+coordsMatch[1],lng:+coordsMatch[2],name:'Coordinate search'});$('search-results').hidden=true;return}
 const list=await run(()=>get('/api/search?q='+encodeURIComponent(q)));if(!list)return;
 const box=$('search-results');box.hidden=false;box.innerHTML=list.length?list.map((x,i)=>`<button data-result="${i}">${esc(x.name)}<small> · ${x.lat.toFixed(4)}, ${x.lng.toFixed(4)}</small></button>`).join(''):'<button>No results found</button>';
 box.querySelectorAll('[data-result]').forEach(b=>b.onclick=()=>{setPlace(list[+b.dataset.result]);box.hidden=true});}
(async()=>{bind();loadMembership();await run(loadData);await poll();setInterval(poll,1500);window.addEventListener('unhandledrejection',e=>toast('Unexpected error: '+e.reason?.message,true))})();

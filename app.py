#!/usr/bin/env python3
"""Kareless v2.22.0 — an iPhone location control studio with optional cloud membership.
Independent GPL-3.0-or-later project. No GhostMe code, binaries or DRM.
"""
from __future__ import annotations
import asyncio
import atexit
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from http.client import HTTPException
from startup_health import DeadlineHTTPConnection as HTTPConnection
from logging.handlers import RotatingFileHandler
import logging
import shutil
import tempfile
import json
import math
import os
from pathlib import Path
import random
import secrets
import subprocess
import sys
import threading
import time
from urllib.parse import urlparse,parse_qs,urlencode
from urllib.request import Request,urlopen
from urllib.error import HTTPError, URLError
import webbrowser

from core import point,move,distance,Path as RoutePath,Traffic,traffic_settings,parse_gpx,create_gpx,schedule_validate,schedule_occurrence
import device
import android_device
from device_compatibility import platform_catalog
from keeper import LocationKeeper
from recovery import RecoveryJournal
from cloud_agent import CloudAgent
from membership_client import MembershipClient, MembershipError
from update_check import check_updates, UpdateService, UpdateError, CURRENT as APP_VERSION
from diagnostics import doctor
from privacy import support_report
from copilot import (CopilotError, PlanVault, EXAMPLES, local_intent, ai_intent, personal_ai_enabled,
                     parse_external_plan, resolve as resolve_copilot, public_preview as copilot_preview)

APP_PORT=39061
NATIVE_WINDOW=None

def launcher_payload_identity():
    """Nonsecret build metadata only; this is not membership authorization."""
    value=os.getenv('KARELESS_PAYLOAD_SHA256','')
    return value if len(value)==64 and all(c in '0123456789abcdef' for c in value) else ''

PAYLOAD_SHA256=launcher_payload_identity()
RESTORE_OLD_SESSION='A different or unidentified location-control session is already running. Open it, choose Quit & restore GPS, and close the old session before starting this Kareless build.'

def desktop_health():
    return {'app':'kareless','version':APP_VERSION,'alive':True,'payloadSha256':PAYLOAD_SHA256}

def matching_engine_identity(info):
    return (isinstance(info,dict) and bool(PAYLOAD_SHA256) and
            info.get('app')=='kareless' and info.get('version')==APP_VERSION and
            info.get('payloadSha256')==PAYLOAD_SHA256)

def local_engine_health(port,timeout=.5):
    """Bounded loopback-only read: no proxies, redirects, sessions or devices."""
    connection=HTTPConnection('127.0.0.1',port,timeout=timeout)
    response=None
    try:
        connection.request('GET','/api/health')
        response=connection.getresponse()
        if response.status!=200:return None
        raw=response.read(2049)
        if len(raw)>2048:return None
        info=json.loads(raw)
        return info if isinstance(info,dict) else None
    finally:
        try:
            if response is not None:response.close()
        finally:
            connection.close()

def local_engine_healths(ports,timeout=.5):
    """Finish all bounded loopback probes before deciding whether startup is safe."""
    ports=tuple(ports)
    if not ports:return []
    def probe(port):
        try:return local_engine_health(port,timeout=timeout)
        except (OSError,ValueError,HTTPException):return None
    with ThreadPoolExecutor(max_workers=min(12,len(ports)),
                            thread_name_prefix='Kareless startup probe') as executor:
        results=list(executor.map(probe,ports))
    return list(zip(ports,results))

def guard_raw_script_startup(port):
    candidates=list(range(38923,38929))+list(range(APP_PORT,APP_PORT+6))
    if port not in candidates:candidates.append(port)
    for candidate,info in local_engine_healths(candidates,timeout=.16):
        if info and info.get('app') in ('kareless','pinshift-studio') and not matching_engine_identity(info):
            raise RuntimeError(RESTORE_OLD_SESSION)

# Raw-script startup must reject conflicts before creating storage, recovery,
# scheduler or device objects. Ordinary imports perform no localhost probing.
_RAW_STARTUP_ARGS=None
if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--port',type=int,default=APP_PORT)
    parser.add_argument('--no-browser',action='store_true');_RAW_STARTUP_ARGS=parser.parse_args()
    guard_raw_script_startup(_RAW_STARTUP_ARGS.port)

ROOT=Path(__file__).resolve().parent
DATA=Path(os.getenv('KARELESS_DATA_DIR',str(Path.home()/'.kareless')))
# One-time, non-destructive import from the older PinShift Studio application.
# Never migrate if a custom data folder was explicitly chosen.
if not os.getenv('KARELESS_DATA_DIR') and not (DATA/'data.json').exists():
    legacy=Path.home()/'.pinshift-studio'
    if legacy.is_dir():
        DATA.mkdir(parents=True,exist_ok=True)
        for name in ('data.json','data.bak','pending-gps-restore.json'):
            src=legacy/name
            if src.is_file() and not (DATA/name).exists():
                try:shutil.copy2(src,DATA/name)
                except OSError:pass

DATA.mkdir(exist_ok=True,parents=True)
DATA_FILE=DATA/'data.json'
TOKEN=secrets.token_urlsafe(36)


def valid_local_session_token(value):
    """Validate header shape before comparing the fixed-length ASCII token."""
    return (type(value) is str and len(value)==len(TOKEN) and value.isascii()
            and secrets.compare_digest(value,TOKEN))


UA='Kareless/2.22.0 (local desktop tool; contact: see README.md)'
RECOVERY=RecoveryJournal(DATA/'pending-gps-restore.json')
LOG_DIR=DATA/'logs'
LOG_DIR.mkdir(exist_ok=True)
LOGGER=logging.getLogger('kareless')
LOGGER.setLevel(logging.INFO)
if not LOGGER.handlers:
    handler=RotatingFileHandler(LOG_DIR/'kareless.log',maxBytes=1_000_000,backupCount=4,encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    LOGGER.addHandler(handler)



def jcopy(data): return json.loads(json.dumps(data))
def text_arg(v,maxlen=100): return str(v or '').strip()[:maxlen]
def num(v,lo,hi,name):
    if type(v) not in (int,float) or not math.isfinite(v) or not lo<=v<=hi:
        raise ValueError(f'{name} must be {lo}–{hi}')
    return float(v)


class Store:
    def __init__(self,path=DATA_FILE):
        self.path=path; self.lock=threading.RLock(); self._primary_valid=True
        self.data={'favorites':[],'history':[],'routes':[],'schedules':[],
                   'settings':{'keepAwake':True,'restoreAtEnd':False,'rateHz':1.0,'ratePolicy':'adaptive','retryMode':'balanced','transport':'auto','autoRestoreMinutes':0}}
        # Never silently discard a corrupted library. Recover last good copy.
        for candidate in (path, path.with_suffix('.bak')):
            if not candidate.exists():continue
            try:
                saved=json.loads(candidate.read_text(encoding='utf8'))
                if not isinstance(saved,dict):raise ValueError('Expected data object')
                for k in self.data:
                    if isinstance(saved.get(k),type(self.data[k])):
                        self.data[k]=saved[k]
                break
            except (OSError,ValueError) as exc:
                if candidate==path:self._primary_valid=False
                LOGGER.error('Could not read saved library %s: %s',candidate,exc)
                if candidate==path:
                    try:shutil.copy2(path,path.with_name('data.corrupt-'+datetime.now().strftime('%Y%m%d-%H%M%S')+'.json'))
                    except OSError:pass
        # Validate imported and user-defined refresh rates before using them.
        try:
            saved_rate=float(self.data['settings'].get('rateHz',1.0))
            if not math.isfinite(saved_rate):raise ValueError('Nonfinite refresh rate')
        except (TypeError,ValueError):saved_rate=1.0
        self.data['settings']['rateHz']=max(.25,min(10.0,saved_rate))
        if self.data['settings'].get('ratePolicy') not in ('adaptive','fixed'):
            self.data['settings']['ratePolicy']='adaptive'
        if self.data['settings'].get('retryMode') not in ('gentle','balanced','responsive'):
            self.data['settings']['retryMode']='balanced'
        if self.data['settings'].get('transport') not in device.TRANSPORT_MODES:
            self.data['settings']['transport']='auto'
        try:duration=int(self.data['settings'].get('autoRestoreMinutes',0))
        except (ValueError,TypeError):duration=0
        self.data['settings']['autoRestoreMinutes']=duration if duration in (0,30,60,120,240,720,1440) else 0
    def save(self):
        with self.lock:
            self.path.parent.mkdir(parents=True,exist_ok=True)
            payload=json.dumps(self.data,indent=2,ensure_ascii=False)
            fd,tmp=tempfile.mkstemp(prefix='kareless-',suffix='.tmp',dir=str(self.path.parent))
            try:
                with os.fdopen(fd,'w',encoding='utf8') as out:
                    out.write(payload);out.flush();os.fsync(out.fileno())
                if self.path.exists() and self._primary_valid:
                    shutil.copy2(self.path,self.path.with_suffix('.bak'))
                os.replace(tmp,self.path)
                self._primary_valid=True
            finally:
                if os.path.exists(tmp):os.unlink(tmp)
    def get(self):
        with self.lock:return jcopy(self.data)
    def upsert(self,key,entry,limit=100):
        with self.lock:
            self.data[key]=[entry]+[x for x in self.data[key] if x.get('id')!=entry['id']]
            self.data[key]=self.data[key][:limit]
            self.save()
    def remove(self,key,id):
        with self.lock:
            before=len(self.data[key]); new=[x for x in self.data[key] if x.get('id')!=id]
            if before==len(new):raise ValueError('Entry not found')
            self.data[key]=new;self.save()
    def route(self,id):
        with self.lock:
            for r in self.data['routes']:
                if r['id']==id:return jcopy(r)
        raise ValueError('Saved route not found')
    def save_prepared_schedule(self, schedule, route=None):
        schedule_validate(schedule)
        with self.lock:
            schedules = self.data['schedules']
            routes = self.data['routes']
            if len(schedules) >= 100 or (route is not None and len(routes) >= 80):
                raise ValueError('Your schedules or routes are full. Remove an unused entry first.')
            self.data['schedules'] = [schedule, *schedules]
            if route is not None:
                self.data['routes'] = [route, *routes]
            try:
                self.save()
            except Exception:
                self.data['schedules'] = schedules
                self.data['routes'] = routes
                raise

STORE=Store()


class Wake:
    """Prevent desktop sleep only when opted in and route/schedules need it."""
    def __init__(self):self.lock=threading.Lock(); self.active=False; self.proc=None; self.stop=threading.Event()
    def run(self,stop_event):
        if sys.platform=='darwin':
            try:self.proc=subprocess.Popen(['caffeinate','-dimsu'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            except OSError:pass
            stop_event.wait()
            if self.proc and self.proc.poll() is None:self.proc.terminate()
        elif os.name=='nt':
            import ctypes
            # Thread-specific call must be unset by same dedicated thread.
            flags=0x80000000|0x1
            ctypes.windll.kernel32.SetThreadExecutionState(flags)
            stop_event.wait()
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
        else:stop_event.wait()
    def set(self,enabled):
        with self.lock:
            if enabled and not self.active:
                self.stop=threading.Event(); self.active=True; threading.Thread(target=self.run,args=(self.stop,),daemon=True).start()
            elif not enabled and self.active:
                self.stop.set(); self.active=False

WAKE=Wake()


class Playback:
    def __init__(self,route,speed,traffic,loop='once',restore=False,rate_hz=1.2):
        self.route=route; self.path=RoutePath(route['geometry']); self.speed=num(speed,.5,1000,'Speed')
        if loop not in ('once','loop','pingpong'):raise ValueError('Invalid loop mode')
        self.loop=loop;self.restore=restore;self.rate_hz=rate_hz
        self.speed_mode='fixed';self.speed_min=10.;self.speed_max=55.;self.effective_speed=self.speed
        self.next_speed_change=0.;self.target_speed=self.speed
        self.traffic=Traffic(self.path.length,traffic)
        self.progress=0.; self.paused=False; self.stop=threading.Event(); self.lock=threading.RLock()
        self.hold_until=0.;self.hold_start=0.;self.hold_reason='';self.light_total=0
        self.completed=False;self.thread=None;self.reversals=0;self.error='';self.sent=0;self.updated=time.monotonic()
        self.started=time.time(); self.point=self.path.at(0)
    def snapshot(self):
        with self.lock:
            return {'progress':round(self.progress,1),'length':round(self.path.length,1),
                    'percent':round(self.progress/self.path.length*100,2),'speed':self.speed,
                    'speedMode':self.speed_mode,'effectiveSpeed':round(self.effective_speed,1),
                    'paused':self.paused,'holding':bool(self.hold_until>time.monotonic()),
                    'holdRemaining':max(0,round(self.hold_until-time.monotonic(),1)),
                    'holdReason':self.hold_reason,'lightCount':self.light_total,
                    'lightsRemaining':len(self.traffic.anchors),'traffic':self.traffic.config,
                    'loop':self.loop,'sent':self.sent,'point':self.point,'name':self.route.get('name','Route'),
                    'remainingSeconds':round((self.path.length-self.progress)/max(.1,self.speed/3.6)),
                    'error':self.error}
    def settings(self,data):
        # Validate everything first; a rejected change must never partially mutate
        # the route, speed, or remaining traffic-light anchors.
        with self.lock:
            speed=num(data.get('speed',self.speed),.5,1000,'Speed')
            speed_mode=data.get('speedMode',self.speed_mode)
            if speed_mode not in ('fixed','random'):raise ValueError('Speed mode must be fixed or random')
            speed_min=num(data.get('speedMin',self.speed_min),.5,1000,'Minimum speed')
            speed_max=num(data.get('speedMax',self.speed_max),.5,1000,'Maximum speed')
            if speed_min>speed_max:raise ValueError('Minimum speed cannot exceed maximum speed')
            config=traffic_settings(data['traffic']) if 'traffic' in data else None
            loop=data.get('loop',self.loop)
            if loop not in ('once','loop','pingpong'):raise ValueError('Invalid loop mode')
            self.speed=speed
            if speed_mode!=self.speed_mode:self.next_speed_change=0
            self.speed_mode=speed_mode
            self.speed_min=speed_min
            self.speed_max=speed_max
            self.effective_speed=self.speed if speed_mode=='fixed' else max(speed_min,min(speed_max,self.effective_speed))
            if config is not None and config!=self.traffic.config:
                self.traffic.reconfigure(self.progress,config)
                if self.hold_until>time.monotonic() and self.hold_reason=='Traffic light':
                    if config['mode']=='off':
                        self.hold_until=0;self.hold_reason=''
                    else:self.hold_until=self.hold_start+self.traffic.duration()
            self.loop=loop
            if 'restore' in data:self.restore=bool(data['restore'])
    def pause(self,value):
        now=time.monotonic()
        with self.lock:
            enabled=bool(value)
            if enabled and not self.paused:
                self._pause_began=now
            elif not enabled and self.paused and self.hold_until>0:
                delta=now-getattr(self,'_pause_began',now)
                self.hold_until+=delta;self.hold_start+=delta
            self.paused=enabled
    def manual_stop(self,seconds):
        seconds=num(seconds,1,600,'Stop duration')
        with self.lock:
            self.hold_start=time.monotonic();self.hold_until=self.hold_start+seconds
            self.hold_reason='Manual stop'
    def advance(self,dt,now):
        """Clock-based travel: transfer updates are throttled, but speed can change live."""
        with self.lock:
            if self.paused or self.hold_until>now:return False
            if self.hold_until:self.hold_until=0;self.hold_reason=''
            old=self.progress
            if self.speed_mode=='random':
                if now>=self.next_speed_change:
                    self.target_speed=random.uniform(self.speed_min,self.speed_max)
                    self.next_speed_change=now+random.uniform(7,14)
                # Smoothly accelerate/decelerate to the random target instead of teleporting between speeds.
                delta=self.target_speed-self.effective_speed
                self.effective_speed+=max(-9*dt,min(9*dt,delta))
            else:
                self.effective_speed=self.speed
            target=min(self.path.length,self.progress+max(0,dt)*self.effective_speed/3.6)
            next_light=self.traffic.next_at()
            if next_light is not None and old<next_light<=target:
                self.progress=next_light
                seconds=self.traffic.consume()
                self.hold_start=now;self.hold_until=now+seconds
                self.hold_reason='Traffic light';self.light_total+=1
            else:self.progress=target
            self.point=self.path.at(self.progress)
            return self.progress>=self.path.length
    def restart_cycle(self):
        with self.lock:
            if self.loop=='pingpong':
                self.path=RoutePath(list(reversed(self.path.coords)));self.reversals+=1
            self.progress=0.; self.point=self.path.at(0)
            self.traffic.reconfigure(0,self.traffic.config)


class Studio:
    def __init__(self):
        self.lock=threading.RLock();self.devices=[];self.selected=None;self.busy=False
        self.started_clock=time.monotonic()
        self.prior_recovery=RECOVERY.snapshot()
        self.keeper=LocationKeeper(interval=1.0/max(.25,min(10.0,float(STORE.get()['settings'].get('rateHz',1.0)))),
                                   open_session=lambda udid:device.session(udid,transport=('auto' if self.keeper.restore_pending else STORE.get()['settings'].get('transport','auto'))),journal=RECOVERY)
        self.keeper.set_rate_policy(STORE.get()['settings'].get('ratePolicy','adaptive'))
        self.keeper.set_retry_mode(STORE.get()['settings'].get('retryMode','balanced'))
        self.playback=None;self.active=False;self.current=None;self.last_error=''
        self.operation={'label':'Idle','status':'idle','startedAt':None,'finishedAt':None};self.messages=[];self.diagnostics="";self.wifi_report=None;self.wifi_doctor=None;self.wifi_benchmark=None;self.pathfinder_report=None;self.last_device_scan='';self.last_op='Idle';self._closing=False
        self.plan=None;self.plan_id=None;self.last_search=0;self.last_route=0
        self.android_discovery=None;self.android_readiness=None
        self._scheduled_pending=set();self._schedule_retry={} 
        self.log('Studio ready. Connect your authorized phone or use Demo mode.')
        threading.Thread(target=self.scheduler,daemon=True).start()
    def log(self,msg):
        with self.lock:
            self.messages.append({'at':datetime.now().strftime('%H:%M:%S'),'message':str(msg)[:500]})
            self.messages=self.messages[-70:]
        LOGGER.info('%s',msg)
        if getattr(sys,'stdout',None) is not None:
            print('[Kareless]',msg,flush=True)
    def state(self):
        with self.lock:
            health=self.keeper.snapshot()
            if health['target'] is None and not health['restorePending']:
                # A background Restore retry may have succeeded without a UI action.
                self.active=False
                self.current=None
            return {'devices':self.devices,'selected':self.selected,'busy':self.busy,'active':self.active,
                    'platformSupport':platform_catalog(),
                    'androidDiscovery':self.android_discovery,'androidReadiness':self.android_readiness,
                    'current':self.current,'message':self.messages[-1]['message'],
                    'log':self.messages[-25:],'lastError':self.last_error,
                    'deviceError':self.last_device_scan,'diagnostics':self.diagnostics,'lastOperation':self.last_op,
                    'playback':self.playback.snapshot() if self.playback else None,
                    'demo':device.DEMO, 'wake':WAKE.active, 'connection':health,
                    'logPath':str(LOG_DIR/'kareless.log'), 'version':'2.22.0',
                    'wifiReport':self.wifi_report,'pathfinderReport':self.pathfinder_report,'wifiDoctor':self.wifi_doctor,'wifiBenchmark':self.wifi_benchmark,'transport':STORE.get()['settings'].get('transport','auto'),
                    'copilot':{'mode':'AI-enabled' if personal_ai_enabled() else 'offline','examples':EXAMPLES[:4]},
                    'cloud':CLOUD_AGENT.status() if 'CLOUD_AGENT' in globals() else {'enabled':False},
                    'uptimeSeconds':round(time.monotonic()-self.started_clock,1),'operation':self.operation.copy(),'asyncOperation':OPERATIONS.active() if 'OPERATIONS' in globals() else None,
                    'recovery':self.prior_recovery,'sessionJournal':RECOVERY.snapshot()}
    def pick(self,id):
        with self.lock:
            health=self.keeper.snapshot()
            if self.busy or self.playback or health['target'] is not None or health['restorePending'] or ('OPERATIONS' in globals() and OPERATIONS.active()):
                raise RuntimeError('Restore real GPS before switching devices')
            if id not in [d['udid'] for d in self.devices]:raise ValueError('Scan connected phones and choose one')
            self.selected=id;self.pathfinder_report=None;self.log('Selected device: '+id[:8]+'…')
    def require_device(self, allow_previous=False):
        with self.lock:
            if not self.selected:raise RuntimeError('Select an iPhone or iPad under Device first. Android readiness checks are separate.')
            if self.keeper.snapshot()['restorePending'] and not allow_previous:
                raise RuntimeError('GPS restoration is pending. Wait for it to finish or use Retry Restore.')
            if 'OPERATIONS' in globals() and OPERATIONS.active() and not allow_previous:
                raise RuntimeError('Wi-Fi device diagnostic is in progress; wait for it to finish before starting GPS.')
            if self.prior_recovery and not allow_previous:
                raise RuntimeError('An earlier session may still have simulated GPS. Use Restore previous session first.')
            return self.selected
    def scan(self):
        try:
            found=device.list_devices()
            with self.lock:
                self.devices=found; self.last_device_scan=''
                if self.selected not in [x['udid'] for x in found]:
                    if self.keeper.snapshot()['target'] is None:
                        self.selected=found[0]['udid'] if len(found)==1 else None
                    # Never switch to a different phone while a target is being maintained.
            self.log(f'{len(found)} authorized device entry/entries found (USB, Apple network, or saved Wi-Fi pairing)')
            return found
        except Exception as e:
            with self.lock:self.last_device_scan=str(e)
            raise
    def setup_wifi(self):
        udid=self.require_device()
        with self.lock:
            if self.keeper.snapshot()['target'] is not None or self.playback:
                raise RuntimeError('Restore GPS before changing pairing')
        def run():
            result=device.pair_wifi(udid)
            with self.lock:self.wifi_report=result
            self.log(result['message'])
        self.worker('Enable Wi-Fi pairing',run)

    def scan_android(self):
        def run():
            result=({'available':False,'devices':[],'locationControlEnabled':False,
                     'message':'Demo mode: no real Android discovery ran.'} if device.DEMO
                    else android_device.scan())
            with self.lock:
                self.android_discovery=result;self.android_readiness=None
            self.log('Android discovery finished; location control remains unavailable.')
        self.worker('Scan Android devices (read-only)',run)

    def check_android(self,device_id,form_factor='unknown'):
        # Validate before queueing; IDs from this panel never enter the Apple
        # selector, location keeper, pairing, route or recovery pipelines.
        android_device._serial(device_id)
        if form_factor not in ('unknown','phone','tablet'):
            raise ValueError('Choose Phone, Tablet or Unknown for Android device type.')
        if device.DEMO:
            raise RuntimeError('Real Android readiness is unavailable in Demo mode.')
        def run():
            result=android_device.readiness(device_id,form_factor=form_factor)
            with self.lock:self.android_readiness=result
            self.log('Android read-only checks completed; verify app behavior on the actual device.')
        self.worker('Check Android readiness (read-only)',run)

    def wifi_pair_host(self):
        with self.lock:
            if self.keeper.snapshot()['target'] is not None or self.playback:
                raise RuntimeError('Restore GPS and stop routes before Wi-Fi pairing')
        def on_progress(v):
            with self.lock:self.wifi_report=v
        def run():
            with self.lock:self.wifi_report={'message':'Waiting for pairing from your iPhone…'}
            try:
                result=device.pair_wifi_host(on_progress)
                with self.lock:self.wifi_report=result
                self.log(result['message'])
            except Exception:
                with self.lock:self.wifi_report={'message':'Host pairing ended without confirmation. Check the activity log and retry.'}
                raise
        self.worker('Pair from iPhone',run)

    def wifi_discover(self):
        with self.lock:
            if self.busy:raise RuntimeError('Finish the current operation first')
        def run():
            result=device.browse_wifi()
            with self.lock:self.wifi_report=result
            self.log(result['message'])
        self.worker('Discover Wi-Fi connections',run)

    def wifi_doctor_run(self):
        with self.lock:
            if self.busy: raise RuntimeError('Another operation is running')
        def run():
            from windows_wifi import inspect_host
            from wifi_transport import paired_records
            try: devices=device.list_devices()
            except Exception: devices=[]
            try: records=paired_records()
            except Exception: records=[]
            discovered=device.browse_wifi()
            report=inspect_host(selected=self.selected,devices=devices,records=records,discovered=discovered)
            from wifi_transport import manual_status
            configured=manual_status(self.selected)['enabled'] if self.selected else False
            report['checks'].append({'id':'manual-direct-endpoint','status':'info',
                'detail':'Shared-network direct endpoint '+('configured (not yet verified)' if configured else 'not configured'),
                'action':'Run Test IP + pairing and Test developer tunnel while GPS is idle.' if configured else
                         'For mDNS-isolated shared Wi-Fi, set an authorized phone IPv4 and RemotePairing port in Kareless.'})
            report['manualDirectConfigured']=bool(configured)
            with self.lock:
                self.wifi_doctor=report
                self.wifi_report={'message':('Windows Wi-Fi Doctor: '+str(len(report['checks']))+
                                             ' checks. See detailed results below.')}
            self.log('Windows Wi-Fi diagnostics completed (read-only)')
        self.worker('Windows Wi-Fi Doctor',run)

    def wifi_benchmark_run(self):
        with self.lock:
            if self.busy: raise RuntimeError('Another operation is running')
        if self.keeper.snapshot()['target'] is not None or self.keeper.snapshot()['restorePending'] or self.playback:
            raise RuntimeError('Restore GPS completely and stop the route before benchmarking the connection')
        udid=self.require_device()
        def run():
            from wifi_transport import benchmark
            result=asyncio.run(benchmark(udid))
            with self.lock:
                self.wifi_benchmark=result
                self.wifi_report={'message':result['message']}
            self.log('Wi-Fi benchmark finished: '+str(result['success'])+'/'+str(result['attempts']))
        self.worker('Wi-Fi connection benchmark',run)

    def worker(self,label,func,preempt=False,on_success=None,on_failure=None):
        with self.lock:
            if self.busy:raise RuntimeError('Another operation is running')
            if self.playback and not preempt:raise RuntimeError('Stop your route before this action')
            p=self.playback
            self.busy=True;self.last_op=label;self.last_error=''
            self.operation={'label':label,'status':'running','startedAt':time.time(),'finishedAt':None}
            if p and preempt:p.stop.set()
        def task():
            try:
                if p and preempt:
                    if p.thread and p.thread is not threading.current_thread():p.thread.join(timeout=18)
                    if p.thread and p.thread.is_alive():raise RuntimeError('Previous route has not released the phone; retry after it exits')
                func()
                if on_success:on_success()
                with self.lock:self.operation={'label':label,'status':'succeeded','startedAt':self.operation.get('startedAt'),'finishedAt':time.time()}
            except Exception as e:
                if on_failure:
                    try:on_failure()
                    except Exception:LOGGER.exception('Scheduled failure callback failed')
                with self.lock:
                    self.last_error=str(e)[:650]
                    self.operation={'label':label,'status':'failed','startedAt':self.operation.get('startedAt'),'finishedAt':time.time(),'error':str(e)[:240]}
                self.log(label+' failed: '+str(e)[:370])
            finally:
                with self.lock:self.busy=False
                self.refresh_wake()
        threading.Thread(target=task,daemon=True).start()
    def refresh_wake(self):
        with STORE.lock:
            enabled=STORE.data['settings'].get('keepAwake',True)
            scheduled=any(s.get('enabled',True) for s in STORE.data['schedules'])
        WAKE.set(bool(enabled and (self.busy or self.playback or scheduled or self.keeper.snapshot()['target'] is not None)))
    def teleport(self,p,label='Manual location',on_success=None,on_failure=None):
        if 'MEMBERSHIP' in globals():MEMBERSHIP.require_access()
        udid=self.require_device()
        def fn():
            self.keeper.set(udid,p)
            with self.lock:self.active=True;self.current=p
            STORE.upsert('history',{'id':secrets.token_hex(8),'name':label,'lat':p['lat'],
                'lng':p['lng'],'at':datetime.now().isoformat(timespec='seconds')},150)
            self.log(f'Location command acknowledged: {p["lat"]:.5f}, {p["lng"]:.5f}. Verify on device.')
        self.worker('Set location',fn,preempt=True,on_success=on_success,on_failure=on_failure)
    def restore(self,on_success=None,on_failure=None):
        udid=self.require_device(allow_previous=True)
        def fn():
            if self.keeper.clear(udid) is not True:
                raise RuntimeError('Phone did not acknowledge the GPS clear request; recovery remains pending.')
            with self.lock:
                self.active=False;self.current=None
                if self.prior_recovery and self.prior_recovery.get('device')==udid:
                    if not RECOVERY.acknowledge_restored(udid):
                        # The iPhone accepted a clear, but the crash marker
                        # could not be removed. Keep blocking new GPS sessions
                        # so a later crash cannot silently lose the warning.
                        raise RuntimeError('GPS clear was sent, but the recovery record could not be safely cleared. Verify the phone and retry recovery.')
                    self.prior_recovery=None
            self.log('Restore command sent. Verify the phone’s real GPS in Apple Maps.')
        with self.lock:
            active_work=self.busy
            active_label=self.last_op
        if active_work and active_label == 'Set location':
            # The keeper cancels its in-flight set before clear; this request is never
            # queued behind a failed 60-second connection attempt.
            def urgent():
                try:
                    fn()
                    if on_success:on_success()
                except Exception as e:
                    with self.lock:self.last_error='Priority restore: '+str(e)[:400]
                    self.log('Priority restore failed; the durable recovery journal remains pending: '+str(e)[:160])
            threading.Thread(target=urgent,name='Kareless priority restore',daemon=True).start()
            self.log('Priority restore started; interrupted the pending GPS set')
            return
        self.worker('Restore actual GPS',fn,preempt=True,on_success=on_success,on_failure=on_failure)
    def recover_previous(self):
        pending = self.prior_recovery
        if pending and pending.get('status') == 'corrupt':
            raise RuntimeError('Recovery record is unreadable. Verify the real phone GPS manually and review the preserved recovery file before starting another simulation.')
        if not pending or not pending.get('device'):
            raise ValueError('No earlier interrupted session was found')
        udid = pending['device']
        with self.lock:
            if self.busy or self.playback or self.keeper.snapshot()['target'] is not None:
                raise RuntimeError('Finish the current activity before restoring an earlier session')
        def fn():
            if self.keeper.clear(udid) is not True:
                raise RuntimeError('Previous phone did not acknowledge the GPS clear request; recovery remains pending.')
            if not RECOVERY.acknowledge_restored(udid):
                raise RuntimeError('Previous GPS clear was sent, but the recovery record could not be removed. Check the phone and retry restoration.')
            with self.lock:self.prior_recovery=None
            self.log('Previous session: clear-location command sent. Verify real GPS on the phone.')
        self.worker('Restore previous session', fn)

    def prepare(self):
        udid=self.require_device()
        if self.keeper.snapshot()['target'] is not None:
            raise RuntimeError('Restore GPS before preparing developer services')
        def fn():
            result=device.prepare(udid,reset_attempts=True)
            self.log('Developer image preparation completed: '+result[:150])
            self.log('Retry Set iPhone Location; run Diagnose if developer services remain unavailable.')
        self.worker('Prepare device',fn)
    def diagnose(self):
        udid=self.require_device()
        if self.keeper.snapshot()['target'] is not None:
            raise RuntimeError('Restore GPS before running developer diagnostics to avoid interrupting the live tunnel')
        def fn():
            result=device.diagnose(udid)
            with self.lock:self.diagnostics=result
            self.log('Device diagnostics completed; see the Device panel. Redact identifiers before sharing.')
        self.worker('Diagnose device',fn)
    def start_route(self,route,speed,traffic,loop='once',restore=False,speed_config=None,on_connected=None,on_failure=None):
        if 'MEMBERSHIP' in globals():MEMBERSHIP.require_access()
        udid=self.require_device()
        with self.lock:
            if self.busy or self.playback:raise RuntimeError('Finish the previous operation before playing a route')
            p=Playback(route,speed,traffic,loop,restore,STORE.get()['settings'].get('rateHz',1.2))
            if speed_config:p.settings(speed_config)
            self.playback=p;self.last_error='';self.last_op='Playing route'
            p.on_connected=on_connected;p.on_failure=on_failure;p._first_connected=False
            p.thread=threading.Thread(target=lambda:asyncio.run(self._play(udid,p)),daemon=True)
            p.thread.start()
        self.log('Starting route: '+p.route.get('name','Untitled'))
        self.refresh_wake()
    async def _play(self,udid,p):
        """Use the SAME persistent connection as manual pin changes and the keepalive.

        Freeze progression while the link is down; the keeper resends the last
        confirmed target and re-establishes the tunnel with exponential backoff.
        """
        failures=0
        last_sent=0
        last_tick=time.monotonic()
        try:
            if not p.stop.is_set():
                try:
                    await self.keeper.aset(udid,p.point)
                    with self.lock:self.active=True;self.current=p.point.copy()
                    self._route_connected(p)
                    self.log('Route connected. Live controls are enabled.')
                except Exception as exc:
                    self.log('Route connection pending recovery: '+str(exc)[:170])
            while not p.stop.is_set() and not self._closing:
                try:
                    if 'MEMBERSHIP' in globals() and MEMBERSHIP.required and not MEMBERSHIP.status().get('allowed'):
                        # Never silently hold a simulated fix after entitlement loss.
                        p.restore=True;p.stop.set()
                        self.log('Membership validation unavailable; stopping route and requesting GPS restore')
                        break
                    health=self.keeper.snapshot()
                    if health['connected'] and not getattr(p,'_first_connected',False):
                        self._route_connected(p)
                    if health['restorePending']:
                        raise RuntimeError('GPS restore is pending; stop this route and let restore finish')
                    if health['target'] is None or health['device'] != udid or not health['connected']:
                        if health['target'] is None:
                            await self.keeper.aset(udid,p.point)
                            self._route_connected(p)
                            self.log('Route connected. Live controls are enabled.')
                            failures=0
                        else:
                            # Retain the waypoint during a temporary USB/Wi-Fi interruption.
                            await asyncio.sleep(.35)
                        last_tick=time.monotonic()
                        continue
                    now=time.monotonic()
                    dt=min(max(0,now-last_tick),2.)
                    last_tick=now
                    finished=p.advance(dt,now)
                    if now-last_sent>=1/max(.2,p.rate_hz) or finished:
                        current=p.point.copy()
                        await self.keeper.aset(udid,current)
                        last_sent=time.monotonic()
                        with p.lock:p.sent+=1
                        with self.lock:self.active=True;self.current=current
                    if finished:
                        if p.loop=='once':
                            with p.lock:p.completed=True
                            break
                        p.restart_cycle()
                    failures=0
                    await asyncio.sleep(.12)
                except Exception as exc:
                    failures+=1
                    if isinstance(exc,device.DeveloperServiceUnavailable) or failures>=5 or p.stop.is_set():
                        with p.lock:p.error=str(exc)[:500]
                        self.log('Route paused due to device error: '+p.error)
                        break
                    self.log(f'Route link interrupted; automatic recovery ({failures}/4): '+str(exc)[:130])
                    last_tick=time.monotonic()
                    await asyncio.sleep(min(2**failures,8))
        finally:
            if not getattr(p,'_first_connected',False) and getattr(p,'on_failure',None):
                try:p.on_failure()
                except Exception:LOGGER.exception('Route failure callback failed')
            if p.restore and (p.completed or p.stop.is_set()):
                try:
                    await self.keeper.aclear(udid)
                    with self.lock:self.active=False;self.current=None
                except Exception as exc:
                    self.log('Auto-restore could not be confirmed: '+str(exc)[:230])
            with self.lock:
                if self.playback is p:self.playback=None
            self.refresh_wake()
            self.log('Route finished; location is held until Restore GPS.' if p.completed and not p.restore else
                     'Route finished.' if p.completed else 'Route stopped. Verify the iPhone location.')
    def _route_connected(self,p):
        with p.lock:
            if p._first_connected:return
            p._first_connected=True
        if p.on_connected:
            try:p.on_connected()
            except Exception:LOGGER.exception('Route acknowledgement callback failed')

    def route_update(self,v):
        with self.lock:
            if not self.playback:raise ValueError('No route currently playing')
            self.playback.settings(v)
    def pause(self,pause):
        with self.lock:
            if not self.playback:raise ValueError('No active route')
            self.playback.pause(pause)
    def manual_stop(self,seconds):
        with self.lock:
            if not self.playback:raise ValueError('No active route')
            self.playback.manual_stop(seconds)
    def retry(self):
        if not self.keeper.retry_now():raise ValueError('No current location or pending restore to retry')
        self.log('Immediate GPS retry requested')

    def stop_route(self):
        with self.lock:
            if not self.playback:raise ValueError('No active route')
            self.playback.stop.set()
        self.log('Stop requested. Phone will remain at last coordinate unless auto-restore was enabled.')
    def _schedule_done(self,job_id,occurrence):
        with STORE.lock:
            match=next((x for x in STORE.data['schedules'] if x['id']==job_id),None)
            if match:
                match['lastFire']=occurrence
                if match['repeat']=='once':match['enabled']=False
                STORE.save()
        with self.lock:
            self._scheduled_pending.discard((job_id,occurrence))
            self._schedule_retry.pop((job_id,occurrence),None)
        self.log('Scheduled action submitted successfully: '+job_id[:8])
        self.refresh_wake()

    def _schedule_failed(self,key):
        with self.lock:
            self._scheduled_pending.discard(key)
            # Limit retries of repeatedly failing jobs without discarding them.
            self._schedule_retry[key]=time.monotonic()+30

    def scheduler(self):
        announced=set()
        last_license_guard=0.0
        while not self._closing:
            try:
                health=self.keeper.snapshot()
                if ('MEMBERSHIP' in globals() and MEMBERSHIP.required and
                        time.monotonic()-last_license_guard>=60):
                    last_license_guard=time.monotonic()
                    if health.get('target') and not health.get('restorePending'):
                        if not MEMBERSHIP.status(force=True).get('allowed'):
                            self.log('Membership validation unavailable; requesting GPS restoration')
                            try:self.restore()
                            except Exception as exc:self.log('Membership safety restore pending: '+str(exc)[:160])
                indicator=(health['connection'],health['restorePending'])
                if indicator!=getattr(self,'_previous_health',None):
                    previous=getattr(self,'_previous_health',None)
                    self._previous_health=indicator
                    if previous is not None:
                        self.log('GPS connection state: '+indicator[0])
                now=datetime.now()
                with STORE.lock:
                    jobs=jcopy(STORE.data['schedules'])
                    auto_restore=STORE.data['settings'].get('autoRestoreMinutes',0)
                if (auto_restore and health.get('target') and not health.get('restorePending')
                        and health.get('sessionSeconds',0)>=auto_restore*60 and not self.busy):
                    self.log(f'Safety timer reached {auto_restore} minutes; requesting GPS restoration')
                    self.restore()

                for job in jobs:
                    occurrence=schedule_occurrence(job,now)
                    if not occurrence or job.get('lastFire')==occurrence:continue
                    key=(job['id'],occurrence)
                    with self.lock:
                        conflict=self.busy or self.playback is not None
                        pending=key in self._scheduled_pending
                        delayed=time.monotonic()<self._schedule_retry.get(key,0)
                    if pending or delayed:continue
                    if conflict:
                        if key not in announced:
                            self.log('Schedule waiting for current action: '+job['name'])
                            announced.add(key)
                        continue
                    def done(jid=job['id'],occ=occurrence):self._schedule_done(jid,occ)
                    def failed(k=key):self._schedule_failed(k)
                    with self.lock:self._scheduled_pending.add(key)
                    try:
                        if job['action']=='set':
                            self.teleport(point(job['lat'],job['lng']),label='Scheduled: '+job['name'],on_success=done,on_failure=failed)
                        elif job['action']=='route':
                            route=STORE.route(job['routeId'])
                            self.start_route(route,job.get('speed',40),job.get('traffic',{}),
                                job.get('loop','once'),job.get('restore',False),
                                {'speedMode':job.get('speedMode','fixed'), 'speedMin':job.get('speedMin',10),
                                 'speedMax':job.get('speedMax',55)},on_connected=done,on_failure=failed)
                        else:
                            self.restore(on_success=done,on_failure=failed)
                        announced.discard(key)
                        self.log('Scheduled action started: '+job['name'])
                    except Exception as exc:
                        failed()
                        if key not in announced:
                            self.log('Schedule could not start: '+str(exc)[:180]);announced.add(key)
                # Keep scheduling state bounded during multi-day sessions.
                with self.lock:
                    self._schedule_retry={k:v for k,v in self._schedule_retry.items() if v>time.monotonic()-75}
                    if len(announced)>500:announced.clear()
                self.refresh_wake()
            except Exception as exc:LOGGER.exception('Scheduler crashed: %s',exc)
            time.sleep(1.)
    def shutdown(self):
        if 'CLOUD_AGENT' in globals():CLOUD_AGENT.stop_event.set()
        with self.lock:
            if getattr(self,'_shut_done',False):
                return getattr(self,'_shutdown_safe_for_update',False)
            self._shut_done=True;self._closing=True
            self._shutdown_safe_for_update=False
            p=self.playback
            if p:p.stop.set()
        if p and p.thread:p.thread.join(timeout=5)
        try:
            confirmed=self.keeper.close(restore=True)
            with self.lock:
                self.active=False;self.current=None
                # A previous crash record can remain even when this process
                # had no active pin. Do not approve binary replacement until
                # both current and previous GPS restore intents are cleared.
                self._shutdown_safe_for_update=bool(
                    confirmed and not self.prior_recovery and
                    RECOVERY.snapshot() is None
                )
            if confirmed:self.log('Shutdown: GPS restore command sent when needed; verify on device')
            else:self.log('WARNING: GPS restore could not be verified before shutdown; reconnect and restore manually')
        except Exception as exc:
            self.log('Shutdown GPS restoration could not be confirmed: '+str(exc)[:200])
        WAKE.set(False)
        return self._shutdown_safe_for_update

STUDIO=Studio()
UPDATER=UpdateService(DATA)
CLOUD_AGENT=CloudAgent(DATA/'cloud-agent.json',STUDIO)
MEMBERSHIP=MembershipClient(DATA)
atexit.register(STUDIO.shutdown)


class BackgroundOperations:
    """Single active, bounded network diagnostic. HTTP returns immediately.

    A Wi-Fi tunnel check must not hold open the browser POST request for 45+ seconds.
    No arbitrary queue: conflicting tests are rejected with a human-readable status.
    """
    def __init__(self):
        self.lock=threading.RLock()
        self.jobs={}
        self.current=None
    def active(self):
        with self.lock:
            job=self.jobs.get(self.current)
            if job is None or job['status']!='running':return None
            return {'id':job['id'],'label':job['label'],'status':'running',
                    'elapsedSeconds':round(time.monotonic()-job['_clock'],1)}
    def get(self,job_id):
        with self.lock:
            job=self.jobs.get(job_id)
            if job is None:raise ValueError('Operation expired or unknown')
            out={k:v for k,v in job.items() if not k.startswith('_')}
            if job['status']=='running':out['elapsedSeconds']=round(time.monotonic()-job['_clock'],1)
            return out
    def start(self,label,action):
        with self.lock:
            current=self.active()
            if current:raise RuntimeError('Still running '+current['label']+' ('+str(current['elapsedSeconds'])+'s). No requests were queued.')
            if STUDIO.busy or STUDIO.playback or STUDIO.keeper.snapshot()['target'] is not None or STUDIO.keeper.snapshot()['restorePending']:
                raise RuntimeError('Stop and restore GPS before opening a separate diagnostic tunnel.')
            jobid=secrets.token_hex(12)
            job={'id':jobid,'label':label,'status':'running','startedAt':time.time(),
                 '_clock':time.monotonic()}
            self.jobs[jobid]=job
            self.current=jobid
            # Prevent indefinitely growing operation history.
            if len(self.jobs)>40:
                expired=sorted(self.jobs.values(),key=lambda j:j['startedAt'])[:-30]
                for old in expired:
                    if old['status']!='running':self.jobs.pop(old['id'],None)
        def task():
            try:
                result=action()
                status='succeeded';error=None
            except Exception as exc:
                LOGGER.exception('Background operation %s failed',label)
                result=None;status='failed';error=type(exc).__name__+': '+str(exc)[:300]
            with self.lock:
                job['status']=status;job['finishedAt']=time.time()
                if error:job['error']=error
                else:job['result']=result
                if self.current==jobid:self.current=None
        threading.Thread(target=task,name='Kareless Wi-Fi '+label,daemon=True).start()
        return {'accepted':True,'operationId':jobid,'label':label}

OPERATIONS=BackgroundOperations()


COPILOT_PLANS=PlanVault(ttl_seconds=600,limit=30)

class CopilotJobs:
    """Non-queued planning executor. Model or map delays cannot hold a UI POST open."""
    def __init__(self):
        self.lock=threading.RLock()
        self.jobs={}
        self.active_id=None
    def start(self,prompt,current,*,external=None):
        from copilot import clean_input
        if external is None:
            prompt=clean_input(prompt)
        with self.lock:
            active=self.jobs.get(self.active_id)
            if active and active['status']=='running':
                raise RuntimeError('A Copilot plan is already being prepared. No request was queued.')
            job_id=secrets.token_urlsafe(18)
            job={'id':job_id,'status':'running','startedAt':time.time()}
            self.jobs[job_id]=job
            self.active_id=job_id
            for old_id in list(self.jobs)[:-15]:
                if old_id!=job_id and self.jobs[old_id]['status']!='running':self.jobs.pop(old_id,None)
        def work():
            try:
                # Strict allowlist validation applies equally to model and offline parser.
                # Personal BYO API keys stay on the user's computer; none ship in the release.
                # Parse known commands and read-only guides on device first.
                # This saves model latency/cost without weakening enforcement:
                # /api/copilot/apply still checks the hosted membership server.
                schedule = None
                if external is not None:
                    intent, schedule = external
                    source = 'imported'
                else:
                    source='offline'
                    try:
                        intent=local_intent(prompt)
                    except CopilotError:
                        if MEMBERSHIP.required:
                            intent=MEMBERSHIP.interpret(prompt)
                            source='hosted-ai'
                        elif personal_ai_enabled():
                            intent=ai_intent(prompt)
                            source='ai'
                        else:
                            raise
                plan=resolve_copilot(intent,search=search_places,route_builder=build_route,
                                     current=current,favorites=STORE.get()['favorites'],schedule=schedule)
                plan['deviceId']=STUDIO.selected
                plan['parser']=source
                if plan['action']=='status':
                    state=STUDIO.state()
                    conn=state.get('connection') or {}
                    plan['details']='GPS '+('active' if conn.get('target') else 'idle')+' · device '+('selected' if STUDIO.selected else 'not selected')+' · connection '+('online' if conn.get('connected') else 'offline')
                plan_id=COPILOT_PLANS.create(plan)
                result=copilot_preview(plan,plan_id)
                result['mode']=source
                result['expiresInSeconds']=600
                job['result']=result
                job['status']='succeeded'
            except Exception as exc:
                LOGGER.info('Copilot planning failed (%s)',type(exc).__name__)
                job['status']='failed'
                # Geocoder and model exceptions should not expose credentials or network internals.
                job['error']=str(exc)[:300] if isinstance(exc,(CopilotError,ValueError,RuntimeError)) else 'Could not prepare that plan. Try a more specific request.'
            finally:
                with self.lock:
                    job['finishedAt']=time.time()
                    if self.active_id==job_id:self.active_id=None
        threading.Thread(target=work,name='Kareless Copilot planning',daemon=True).start()
        return {'accepted':True,'jobId':job_id}

    def get(self,job_id):
        with self.lock:
            job=self.jobs.get(job_id)
            if job is None:raise ValueError('Copilot job expired or not found')
            return dict(job)

COPILOT_JOBS=CopilotJobs()

def approved_copilot_place(plan, choice_index):
    choices=plan.get('candidates') or [plan['place']]
    if plan.get('requiresChoice') and choice_index is None:
        raise ValueError('Choose the matching destination before approving the plan.')
    if choice_index is None:
        choice_index=0
    if type(choice_index) is not int or not 0<=choice_index<len(choices):
        raise ValueError('Select an authorized location from the preview.')
    return choices[choice_index]


def execute_copilot(plan, choice_index=None):
    action=plan['action']
    if action in ('teleport','favorite_go','route','resume','pathfinder') and plan.get('needsDevice'):
        STUDIO.require_device()
        if plan.get('deviceId')!=STUDIO.selected:
            raise RuntimeError('Selected phone changed. Prepare the command again for the current phone.')
    if action in ('teleport','favorite_go'):
        p=approved_copilot_place(plan, choice_index)
        STUDIO.teleport(p,'Copilot: '+p.get('name','Location'))
        return {'action':action,'status':'queued','message':'Location command queued. Check iPhone Maps to verify the position.','place':p}
    if action == 'schedule':
        item = dict(plan['schedule'], id=secrets.token_hex(10), enabled=False, lastFire=None)
        route = None
        if item['action'] == 'route':
            route = dict(plan['route'], name=item['name'][:75])
            item.update(routeId=route['id'], speed=plan['speedKmh'], restore=plan['restoreWhenDone'],
                        loop='once', speedMode='fixed', traffic=traffic_settings({}))
        elif item['action'] == 'set':
            place = approved_copilot_place(plan, choice_index)
            item.update(lat=place['lat'], lng=place['lng'])
        STORE.save_prepared_schedule(item, route)
        return {'action': action, 'status': 'saved', 'scheduleId': item['id'],
                'message': 'Schedule saved disabled. Review it in Schedules and select Enable when ready.'}
    if action=='route':
        route=plan['route']
        with STUDIO.lock:
            if STUDIO.busy or STUDIO.playback:
                raise RuntimeError('Finish the current operation before changing the route.')
            STUDIO.plan=route
            STUDIO.plan_id=route['id']
        if plan['autoplay']:
            STUDIO.start_route(route,plan['speedKmh'],{},restore=plan['restoreWhenDone'])
        return {'action':action,'status':'queued' if plan['autoplay'] else 'ready',
                'message':'Route playback requested; verify iPhone GPS.' if plan['autoplay'] else 'Route ready in Routes tab. Review or start when ready.',
                'route':route,'speedKmh':plan['speedKmh'],'autoplay':plan['autoplay'],
                'restoreWhenDone':plan.get('restoreWhenDone',False)}
    if action=='favorite':
        place=plan['place']
        fav=dict(place,id=secrets.token_hex(10),name=place['name'][:80],folder='Copilot')
        STORE.upsert('favorites',fav,250)
        return {'action':action,'status':'saved','message':'Place saved to local Favorites.','place':place}
    if action=='pathfinder':
        udid=STUDIO.require_device()
        from pathfinder import analyze
        def check():
            result=asyncio.run(asyncio.wait_for(analyze(udid),timeout=62))
            with STUDIO.lock:STUDIO.pathfinder_report=result
            return result
        response=OPERATIONS.start('Pathfinder Wi-Fi analysis',check)
        return {'action':action,'status':'queued','message':'Pathfinder started; view results in the Wireless connection panel.', **response}
    if action=='restore':
        if plan.get('deviceId')!=STUDIO.selected:
            raise RuntimeError('Selected phone changed. Prepare GPS restoration again for the current phone.')
        STUDIO.restore()
        return {'action':action,'status':'queued','message':'GPS restoration requested. Verify the real position on your iPhone.'}
    if action in ('pause','resume'):
        if not STUDIO.playback:raise RuntimeError('No route is currently playing.')
        # Pause must remain possible even while a device link is unavailable.
        # Resume still requires a paid entitlement and a valid selected phone.
        STUDIO.pause(action=='pause')
        return {'action':action,'status':'ok','message':'Route '+('paused.' if action=='pause' else 'resumed.')}
    if action=='stop':
        if not STUDIO.playback:raise RuntimeError('No route is currently playing.')
        STUDIO.stop_route()
        return {'action':action,'status':'ok','message':'Route stopped. Use Restore GPS to return to real location.'}
    return {'action':action,'status':'ok','message':plan['details']}


NETLOCK=threading.Lock()
NETWORK_TIME={'search':0.,'route':0.}
def fetch_json(url,category,maxsize=3000000):
    with NETLOCK:
        t=time.monotonic()
        if t-NETWORK_TIME[category]<1.1:raise ValueError('Please wait one second before requesting again')
        NETWORK_TIME[category]=t
    req=Request(url,headers={'User-Agent':UA,'Accept':'application/json'})
    try:
        with urlopen(req,timeout=8) as resp:
            raw=resp.read(maxsize+1)
            if len(raw)>maxsize:raise ValueError('Map response too large')
        return json.loads(raw)
    except HTTPError as exc:
        raise RuntimeError(f'Map provider rejected this request (HTTP {exc.code}). Retry or choose Direct route mode.') from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise RuntimeError('Map provider timed out or is unreachable. Check Internet access and retry; device GPS remains available.') from exc



def search_places(q):
    q=text_arg(q,130)
    if len(q)<2:raise ValueError('Enter at least two characters')
    found=fetch_json('https://photon.komoot.io/api/?'+urlencode({'q':q,'limit':8}),'search')
    results=[]
    for item in found.get('features',[]):
        try:
            lon,lat=item['geometry']['coordinates'];p=point(lat,lon);f=item['properties']
            name=', '.join(str(f[k]) for k in ('name','street','city','state','country') if f.get(k))
            results.append(dict(p,name=name[:180] or 'Map result'))
        except (TypeError,ValueError,KeyError):pass
    return results


def build_route(stops,mode):
    if not isinstance(stops,list) or not 2<=len(stops)<=24:raise ValueError('Select 2–24 route stops')
    parsed=[point(x['lat'],x['lng']) for x in stops]
    if mode not in ('drive','walk','bike','direct'):raise ValueError('Route mode not supported')
    if mode=='direct':geometry=parsed
    else:
        bases={'drive':'https://router.project-osrm.org/route/v1/driving/',
               'walk':'https://routing.openstreetmap.de/routed-foot/route/v1/driving/',
               'bike':'https://routing.openstreetmap.de/routed-bike/route/v1/driving/'}
        coords=';'.join(f'{p["lng"]},{p["lat"]}' for p in parsed)
        url=bases[mode]+coords+'?'+urlencode({'overview':'full','geometries':'geojson','steps':'false'})
        data=fetch_json(url,'route',maxsize=4_000_000)
        if data.get('code')!='Ok' or not data.get('routes'):
            raise ValueError('No route found. Choose a different mode or Direct; we do not silently use straight lines.')
        geometry=[point(y,x) for x,y in data['routes'][0]['geometry']['coordinates']]
    path=RoutePath(geometry)
    if path.length>4_000_000:raise ValueError('Route exceeds the 4,000 km limit')
    return {'id':secrets.token_hex(10),'name':'New '+mode.title()+' route',
            'stops':parsed,'geometry':geometry,'mode':mode,'meters':round(path.length,1),
            'created':datetime.now().isoformat(timespec='seconds')}


class Handler(BaseHTTPRequestHandler):
    server_version='Kareless/2.22.0'
    def log_message(self,*a):pass
    def setup(self):
        super().setup()
        self.connection.settimeout(28)
    def reply(self,thing,status=200,kind='application/json; charset=utf-8',filename=None):
        raw=json.dumps(thing).encode() if isinstance(thing,(dict,list)) else (thing.encode() if isinstance(thing,str) else thing)
        self.send_response(status)
        self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(raw)))
        self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Referrer-Policy','strict-origin-when-cross-origin')
        if filename:self.send_header('Content-Disposition',f'attachment; filename="{filename}"')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self' https://unpkg.com blob:; style-src 'self' 'unsafe-inline' https://unpkg.com; img-src 'self' data: blob: https://tiles.openfreemap.org https://*.openfreemap.org https://server.arcgisonline.com; connect-src 'self' https://tiles.openfreemap.org https://*.openfreemap.org; font-src 'self' data: https://tiles.openfreemap.org; worker-src 'self' blob:; child-src blob:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        try:self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            LOGGER.debug('Browser closed the request before receiving a response')
    def allowed(self):
        # Bind to 127.0.0.1 and block hostile Host headers (DNS rebinding).
        host=self.headers.get('Host','').split(':')[0].lower()
        if host not in ('127.0.0.1','localhost'):
            self.reply({'error':'Localhost only'},403);return False
        return True
    def do_GET(self):
        if not self.allowed():return
        path=urlparse(self.path);q=parse_qs(path.query)
        if path.path.startswith('/api/') and path.path!='/api/health' and not valid_local_session_token(self.headers.get('X-Kareless-Token')):
            self.reply({'error':'Session token required'},403);return
        try:
            if path.path in ('/','/style.css','/app.js','/kareless.png'):
                name={'/':'index.html','/style.css':'style.css','/app.js':'app.js','/kareless.png':'kareless.png'}[path.path]
                raw=(ROOT/'assets'/name).read_bytes()
                if name=='index.html':raw=raw.replace(b'__KARELESS_TOKEN__',TOKEN.encode())
                kind={'index.html':'text/html; charset=utf-8','style.css':'text/css','app.js':'text/javascript','kareless.png':'image/png'}[name]
                self.reply(raw,kind=kind)
            elif path.path=='/api/health':self.reply(desktop_health())
            elif path.path=='/api/session/report':
                self.reply(support_report(STUDIO.keeper.snapshot(),STUDIO.state()['log'][-25:],
                         version='2.22.0',uptime=STUDIO.state()['uptimeSeconds'],
                         latest_error=STUDIO.last_error),filename='kareless-session-report.json')
            elif path.path=='/api/operation':self.reply(OPERATIONS.get(q.get('id',[''])[0]))
            elif path.path=='/api/copilot/job':self.reply(COPILOT_JOBS.get(q.get('id',[''])[0]))
            elif path.path=='/api/engine/diagnostic-snapshot':
                # Never include coordinates, pairing secrets, phone IDs, or tokens.
                state=STUDIO.state()
                active=state.get('asyncOperation') or state.get('operation') or {}
                report=support_report(STUDIO.keeper.snapshot(),state.get('log',[])[-15:],
                                      version='2.22.0',uptime=state['uptimeSeconds'],
                                      latest_error=STUDIO.last_error)
                from wifi_transport import connection_trace
                report['wirelessAttempts']=connection_trace()['attempts'][-15:]
                report['engine']={'threads':threading.active_count(),
                                  'operationStatus':active.get('status','idle'),
                                  'operationLabel':active.get('label','Idle'),
                                  'operationAgeSeconds':active.get('elapsedSeconds',0),
                                  'gpsWorkerAlive':STUDIO.keeper._runner.is_alive(),
                                  'version':'2.22.0'}
                self.reply(report,filename='kareless-diagnostic-snapshot.json')
            elif path.path=='/api/pathfinder/report':
                if STUDIO.pathfinder_report is None:
                    raise ValueError('Run Pathfinder before exporting a report')
                self.reply(STUDIO.pathfinder_report,filename='kareless-pathfinder-report.json')
            elif path.path=='/api/pathfinder/history':
                from pathfinder import history
                self.reply(history())
            elif path.path=='/api/wifi/trace':
                from wifi_transport import connection_trace
                self.reply(connection_trace())
            elif path.path=='/api/doctor':
                from wifi_transport import paired_records
                count=0
                try:count=sum(1 for record in paired_records() if record.get('usable'))
                except Exception:pass
                self.reply(doctor(DATA,transport=STORE.get()['settings'].get('transport','auto'),
                                  demo=device.DEMO,paired_count=count))
            elif path.path=='/api/device/wifi/manual':
                from wifi_transport import manual_status
                udid=STUDIO.require_device()
                self.reply(manual_status(udid))
            elif path.path=='/api/wifi/doctor/report':
                if STUDIO.wifi_doctor is None:
                    raise ValueError('Run Windows Wi-Fi Doctor first')
                self.reply(STUDIO.wifi_doctor,filename='kareless-wifi-doctor.json')
            elif path.path=='/api/cloud/status':self.reply(CLOUD_AGENT.status())
            elif path.path=='/api/license/status':self.reply(MEMBERSHIP.status(force=q.get('refresh',['0'])==['1']))
            elif path.path=='/api/updates/check':self.reply(UPDATER.start_check())
            elif path.path=='/api/updates/status':self.reply(UPDATER.snapshot())
            elif path.path=='/api/state':self.reply(STUDIO.state())
            elif path.path=='/api/data':self.reply(STORE.get())
            elif path.path=='/api/search':self.reply(search_places(q.get('q',[''])[0]))
            elif path.path=='/api/backup':
                if not valid_local_session_token(self.headers.get('X-Kareless-Token')):self.reply({'error':'Session token required'},403);return
                self.reply(STORE.get(),kind='application/json',filename='kareless-backup.json')
            elif path.path=='/api/gpx':
                if not valid_local_session_token(self.headers.get('X-Kareless-Token')):self.reply({'error':'Session token required'},403);return
                rid=q.get('id',[''])[0];r=STORE.route(rid)
                self.reply(create_gpx(r['geometry']),kind='application/gpx+xml',filename='kareless-route.gpx')
            else:self.reply({'error':'Not found'},404)
        except Exception as e:self.reply({'error':str(e)[:400]},400)
    def do_POST(self):
        if not self.allowed():return
        if not valid_local_session_token(self.headers.get('X-Kareless-Token')):
            self.reply({'error':'Invalid local-session token'},403);return
        origin=self.headers.get('Origin','')
        parsed_origin=urlparse(origin)
        if origin and not (parsed_origin.scheme=='http' and parsed_origin.hostname in ('127.0.0.1','localhost') and parsed_origin.port==self.server.server_address[1]):
            self.reply({'error':'Invalid origin'},403);return
        if self.headers.get('Content-Type','').split(';')[0].strip()!='application/json':
            self.reply({'error':'Expected JSON'},415);return
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 0<=size<=6_000_000:raise ValueError('Request is too large')
            body=json.loads(self.rfile.read(size))
            if not isinstance(body,dict):raise ValueError('Expected an object')
            path=urlparse(self.path).path
            if path=='/api/license/activate':
                self.reply(MEMBERSHIP.activate_license(body.get('key')));return
            if path=='/api/license/start':
                self.reply(MEMBERSHIP.start_pair());return
            if path=='/api/license/poll':
                self.reply(MEMBERSHIP.poll_pair());return
            if path=='/api/license/logout':
                self.reply(MEMBERSHIP.logout());return
            # Emergency GPS restoration, stopping playback, and PAUSING an
            # active route must remain available if membership expires or the
            # license service is unreachable. Starting/resuming a simulation,
            # moving a pin or modifying saved paid features remains licensed.
            protected={'/api/teleport','/api/route/start','/api/route/update',
                       '/api/route/resume','/api/route/manualstop',
                       '/api/schedule/save','/api/schedule/toggle',
                       '/api/cloud/enroll','/api/nudge','/api/device/retry','/api/device/link/renew',
                       '/api/route/save','/api/gpx/import'}
            if path in protected:
                MEMBERSHIP.require_access()
            if path=='/api/route/pause':
                paused=body.get('paused')
                if type(paused) is not bool:
                    raise ValueError('Route pause setting must be true or false.')
                # Pausing is safety-preserving; unpausing is a paid action.
                if not paused:
                    MEMBERSHIP.require_access()
            if path=='/api/exit':
                self.reply({'ok':True, 'message':'Closing and requesting GPS restore.'})
                def shutdown_and_close():
                    # Restore MUST begin immediately, not only after the native
                    # GUI loop exits (which may never happen automatically).
                    STUDIO.shutdown()
                    try:
                        if NATIVE_WINDOW is not None:NATIVE_WINDOW.destroy()
                    except Exception:
                        LOGGER.exception('Could not close native window on Quit')
                    self.server.shutdown()
                threading.Thread(target=shutdown_and_close,name='Kareless graceful exit',daemon=True).start()
                return
            if path=='/api/updates/check':
                self.reply(UPDATER.start_check());return
            if path=='/api/updates/download':
                self.reply(UPDATER.start_download());return
            if path=='/api/updates/install':
                # Updates must never race a GPS session or a pending restore.
                h=STUDIO.keeper.snapshot()
                if (STUDIO.busy or STUDIO.playback or h.get('target') is not None
                    or h.get('restorePending') or STUDIO.current is not None
                    or STUDIO.prior_recovery or RECOVERY.snapshot()):
                    raise UpdateError('Restore real GPS and resolve all previous-session recovery warnings before installing.')
                cmd=UPDATER.prepare_install()
                self.reply({'ok':True,'message':'Update handoff requested. Installation will proceed only if GPS restore completes and no crash-recovery warning remains; otherwise the old version stays installed.'})
                def install_after_shutdown():
                    try:
                        if not STUDIO.shutdown():
                            # Keep the old installation intact, even when the
                            # user requested an update. The keeper is stopped
                            # and the durable journal warns on the next launch.
                            LOGGER.error('Native update cancelled: GPS restoration or crash-journal cleanup was not confirmed')
                            if NATIVE_WINDOW is not None:
                                try:NATIVE_WINDOW.destroy()
                                except Exception:LOGGER.exception('Could not close UI after aborting native update')
                            self.server.shutdown()
                            return
                        # This process is external to the app directory and independently
                        # checks publisher signature + artifact digest before replacement.
                        flags=getattr(subprocess,'CREATE_NO_WINDOW',0) if sys.platform=='win32' else 0
                        subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL,creationflags=flags,close_fds=True)
                        if NATIVE_WINDOW is not None:
                            try:NATIVE_WINDOW.destroy()
                            except Exception:LOGGER.exception('Could not close UI before update')
                        self.server.shutdown()
                    except Exception as exc:
                        LOGGER.exception('Could not launch native updater: %s',exc)
                threading.Thread(target=install_after_shutdown,name='Kareless install handoff',daemon=True).start()
                return
            if path=='/api/copilot/plan':
                response=COPILOT_JOBS.start(body.get('prompt'),body.get('current'))
            elif path=='/api/copilot/import':
                external = parse_external_plan(body.get('text'))
                response = COPILOT_JOBS.start(None, None, external=external)
            elif path=='/api/copilot/apply':
                # A valid, server-held one-time plan controls the exception,
                # never an action string submitted by the browser. Restoring,
                # stopping or pausing is possible without paid access. All
                # other Kare actions still require a fresh membership decision.
                plan=COPILOT_PLANS.consume(body.get('planId',''))
                if plan.get('action') not in ('restore','stop','pause'):
                    MEMBERSHIP.require_access()
                response=execute_copilot(plan,body.get('choiceIndex'))
            elif path=='/api/device/scan':response=STUDIO.scan()
            elif path=='/api/device/android/scan':STUDIO.scan_android();response={'ok':True}
            elif path=='/api/device/android/readiness':
                STUDIO.check_android(body.get('deviceId'),body.get('formFactor','unknown'));response={'ok':True}
            elif path=='/api/device/select':STUDIO.pick(str(body.get('udid','')));response={'ok':True}
            elif path=='/api/device/prepare':STUDIO.prepare();response={'ok':True}
            elif path=='/api/device/wifi/pair':STUDIO.setup_wifi();response={'ok':True}
            elif path=='/api/device/wifi/discover':STUDIO.wifi_discover();response={'ok':True}
            elif path=='/api/device/wifi/host-pair':STUDIO.wifi_pair_host();response={'ok':True}
            elif path=='/api/device/wifi/doctor':STUDIO.wifi_doctor_run();response={'ok':True}
            elif path=='/api/device/wifi/benchmark':STUDIO.wifi_benchmark_run();response={'ok':True}
            elif path=='/api/cloud/enroll':
                response=CLOUD_AGENT.enroll(str(body.get('url','')),str(body.get('code','')),text_arg(body.get('name','My desktop'),90))
            elif path=='/api/cloud/disable':
                CLOUD_AGENT.disable();response={'ok':True}
            elif path=='/api/device/wifi/manual':
                if STUDIO.busy or STUDIO.playback or STUDIO.keeper.snapshot()['target'] is not None or STUDIO.keeper.snapshot()['restorePending']:
                    raise RuntimeError('Stop and restore GPS before changing wireless connection endpoints')
                from wifi_transport import configure_manual
                udid=STUDIO.require_device()
                enabled=body.get('enabled',True)
                if type(enabled) is not bool:raise ValueError('enabled must be true or false')
                response=configure_manual(udid,body.get('host',''),body.get('port',49152),enabled)
                STUDIO.log('Manual Wi-Fi endpoint '+('enabled' if enabled else 'disabled')+' for selected device (IP redacted)')
            elif path=='/api/pathfinder/run':
                # No diagnostic tunnel competes with live GPS or pending restoration.
                udid=STUDIO.require_device()
                def check_pathfinder():
                    from pathfinder import analyze
                    result=asyncio.run(asyncio.wait_for(analyze(udid),timeout=62))
                    with STUDIO.lock:
                        STUDIO.pathfinder_report=result
                    STUDIO.log('Pathfinder finished: '+result['verdict']+' (no GPS modified)')
                    return result
                response=OPERATIONS.start('Pathfinder Wi-Fi analysis',check_pathfinder)
            elif path=='/api/device/wifi/direct-test':
                if STUDIO.busy or STUDIO.keeper.snapshot()['target'] is not None or STUDIO.keeper.snapshot()['restorePending'] or STUDIO.playback:
                    raise RuntimeError('Restore GPS and stop other operations before checking the direct endpoint')
                udid=STUDIO.require_device()
                from wifi_transport import test_manual_endpoint
                response=OPERATIONS.start('Direct IP authentication',lambda:asyncio.run(asyncio.wait_for(test_manual_endpoint(udid),timeout=24)))
            elif path=='/api/device/wifi/tunnel-test':
                if STUDIO.busy or STUDIO.keeper.snapshot()['target'] is not None or STUDIO.keeper.snapshot()['restorePending'] or STUDIO.playback:
                    raise RuntimeError('Restore GPS and stop other operations before testing developer tunnel')
                udid=STUDIO.require_device()
                from wifi_transport import verify_developer_tunnel
                response=OPERATIONS.start('Wi-Fi developer tunnel',lambda:asyncio.run(asyncio.wait_for(verify_developer_tunnel(udid),timeout=68)))
            elif path=='/api/device/wifi/forget-cache':
                if STUDIO.busy or STUDIO.playback or STUDIO.keeper.snapshot()['restorePending'] or STUDIO.keeper.snapshot()['target'] is not None:
                    raise RuntimeError('Stop and restore GPS before clearing a saved Wi-Fi endpoint hint.')
                from wifi_transport import forget_cached_endpoint
                response=forget_cached_endpoint(STUDIO.require_device())
            elif path=='/api/device/link/renew':
                if STUDIO.keeper.snapshot()['restorePending'] or STUDIO.prior_recovery:
                    raise RuntimeError('Complete the pending GPS restore before renewing the link.')
                udid=STUDIO.require_device()
                if not STUDIO.keeper.snapshot()['target']:
                    raise RuntimeError('No active GPS target; use Test developer tunnel first.')
                def renew():
                    STUDIO.keeper.renew_link()
                    STUDIO.log('Fresh authenticated device link requested; GPS target retained.')
                STUDIO.worker('Renew GPS device link',renew)
                response={'ok':True,'message':'Reconnection requested without discarding the selected location.'}
            elif path=='/api/device/wifi/probe':
                if STUDIO.busy or STUDIO.keeper.snapshot()['target'] is not None or STUDIO.playback:
                    raise RuntimeError('Stop GPS simulation and other device operations before testing the separate Wi-Fi tunnel')
                udid=STUDIO.require_device()
                from wifi_transport import probe
                response=OPERATIONS.start('Wi-Fi connection probe',lambda:asyncio.run(asyncio.wait_for(probe(udid),timeout=28)))
            elif path=='/api/device/diagnose':STUDIO.diagnose();response={'ok':True}
            elif path=='/api/device/retry':STUDIO.retry();response={'ok':True}
            elif path=='/api/device/recover':STUDIO.recover_previous();response={'ok':True}
            elif path=='/api/teleport':
                STUDIO.teleport(point(body.get('lat'),body.get('lng')),text_arg(body.get('name','Manual location')))
                response={'ok':True}
            elif path=='/api/restore':STUDIO.restore();response={'ok':True}
            elif path=='/api/nudge':
                p=STUDIO.state()['current']
                if not p:raise ValueError('Set a location first')
                STUDIO.teleport(move(p,num(body.get('bearing'),0,360,'Bearing'),num(body.get('meters'),1,1000,'Metres')),'Nudge')
                response={'ok':True}
            elif path=='/api/route/plan':
                r=build_route(body.get('stops'),str(body.get('mode','drive')))
                STUDIO.plan=r;STUDIO.plan_id=r['id'];response=r
            elif path=='/api/route/save':
                rid=str(body.get('id',''))
                if rid==STUDIO.plan_id:r=jcopy(STUDIO.plan)
                else:r=STORE.route(rid)
                r['name']=text_arg(body.get('name'),75) or 'My route'
                STORE.upsert('routes',r,80);response=r
            elif path=='/api/route/delete':
                rid=str(body.get('id'))
                with STORE.lock:
                    linked=[j.get('name','Unnamed schedule') for j in STORE.data['schedules']
                            if j.get('action')=='route' and j.get('routeId')==rid]
                    if linked:raise ValueError('Delete the schedule using this route first: '+str(linked[0])[:80])
                    STORE.remove('routes',rid)
                response={'ok':True}
            elif path=='/api/route/start':
                rid=str(body.get('id',''))
                r=jcopy(STUDIO.plan) if rid==STUDIO.plan_id and STUDIO.plan else STORE.route(rid)
                STUDIO.start_route(r,body.get('speed',40),body.get('traffic',{}),
                    body.get('loop','once'),bool(body.get('restore',False)),
                    {'speedMode':body.get('speedMode','fixed'), 'speedMin':body.get('speedMin',10),
                     'speedMax':body.get('speedMax',55)})
                response={'ok':True}
            elif path=='/api/route/update':STUDIO.route_update(body);response={'ok':True}
            elif path=='/api/route/pause':STUDIO.pause(body['paused']);response={'ok':True}
            elif path=='/api/route/manualstop':STUDIO.manual_stop(body.get('seconds',20));response={'ok':True}
            elif path=='/api/route/stop':STUDIO.stop_route();response={'ok':True}
            elif path=='/api/gpx/import':
                content=body.get('gpx','')
                if not isinstance(content,str):raise ValueError('GPX must be text')
                coords=parse_gpx(content.encode('utf8'))
                r={'id':secrets.token_hex(10),'name':text_arg(body.get('name'),75) or 'Imported GPX',
                   'stops':[coords[0],coords[-1]],'geometry':coords,'mode':'gpx',
                   'meters':round(RoutePath(coords).length,1),'created':datetime.now().isoformat(timespec='seconds')}
                STUDIO.plan=r;STUDIO.plan_id=r['id'];response=r
            elif path=='/api/favorite':
                if body.get('action')=='add':
                    p=point(body.get('lat'),body.get('lng'))
                    f=dict(p,id=secrets.token_hex(10),name=text_arg(body.get('name'),80) or 'Favorite',
                           folder=text_arg(body.get('folder'),32))
                    STORE.upsert('favorites',f,250)
                elif body.get('action')=='delete':STORE.remove('favorites',str(body.get('id')))
                else:raise ValueError('Invalid favorite action')
                response={'ok':True}
            elif path=='/api/history/clear':
                with STORE.lock:STORE.data['history']=[];STORE.save()
                response={'ok':True}
            elif path=='/api/schedule/save':
                data={'id':text_arg(body.get('id'),28) or secrets.token_hex(10),
                      'name':text_arg(body.get('name'),90) or 'Scheduled action',
                      'enabled':bool(body.get('enabled',True)), 'repeat':body.get('repeat','once'),
                      'action':body.get('action','set'),'when':body.get('when',''),
                      'clock':body.get('clock',''), 'weekday':body.get('weekday',0),
                      'lat':body.get('lat'),'lng':body.get('lng'),
                      'routeId':body.get('routeId'),'speed':body.get('speed',40),
                      'loop':body.get('loop','once'),'traffic':traffic_settings(body.get('traffic',{})),
                      'restore':bool(body.get('restore',False)),
                      'speedMode':body.get('speedMode','fixed'),'speedMin':body.get('speedMin',10),
                      'speedMax':body.get('speedMax',55),'lastFire':None}
                if data['action']=='route':STORE.route(data['routeId'])
                schedule_validate(data)
                with STORE.lock:
                    old=next((x for x in STORE.data['schedules'] if x.get('id')==data['id']),None)
                    if old and all(old.get(k)==data.get(k) for k in ('repeat','when','clock','weekday','action','routeId','lat','lng')):
                        data['lastFire']=old.get('lastFire')
                STORE.upsert('schedules',data,100)
                STUDIO.refresh_wake();response={'ok':True,'id':data['id']}
            elif path=='/api/schedule/delete':STORE.remove('schedules',str(body.get('id')));STUDIO.refresh_wake();response={'ok':True}
            elif path=='/api/schedule/toggle':
                with STORE.lock:
                    item=next((i for i in STORE.data['schedules'] if i['id']==body.get('id')),None)
                    if not item:raise ValueError('Schedule not found')
                    item['enabled']=bool(body.get('enabled'));STORE.save()
                STUDIO.refresh_wake();response={'ok':True}
            elif path=='/api/settings':
                with STORE.lock:
                    next_settings=dict(STORE.data['settings'])
                    if 'keepAwake' in body:next_settings['keepAwake']=bool(body['keepAwake'])
                    if 'rateHz' in body:next_settings['rateHz']=num(body['rateHz'],.25,10,'Update frequency')
                    if 'ratePolicy' in body:
                        if body['ratePolicy'] not in ('adaptive','fixed'):raise ValueError('Rate policy must be adaptive or fixed')
                        next_settings['ratePolicy']=body['ratePolicy']
                    if 'retryMode' in body:
                        if body['retryMode'] not in ('gentle','balanced','responsive'):
                            raise ValueError('Reconnect policy must be gentle, balanced or responsive')
                        next_settings['retryMode']=body['retryMode']
                    if 'autoRestoreMinutes' in body:
                        duration=int(body['autoRestoreMinutes'])
                        if duration not in (0,30,60,120,240,720,1440):raise ValueError('Invalid automatic restore duration')
                        next_settings['autoRestoreMinutes']=duration
                    if 'transport' in body:
                        candidate=body['transport']
                        if candidate not in device.TRANSPORT_MODES:raise ValueError('Transport must be Auto, USB, or Wi-Fi')
                        if STUDIO.keeper.snapshot()['target'] is not None or STUDIO.playback:
                            raise ValueError('Restore GPS and stop routes before changing transport')
                        next_settings['transport']=candidate
                    effective_rate=next_settings['rateHz']
                    STORE.data['settings']=next_settings
                    STORE.save()
                STUDIO.keeper.set_rate_hz(effective_rate)
                STUDIO.keeper.set_rate_policy(next_settings.get('ratePolicy','adaptive'))
                STUDIO.keeper.set_retry_mode(next_settings.get('retryMode','balanced'))
                with STUDIO.lock:
                    if STUDIO.playback is not None:
                        STUDIO.playback.rate_hz=effective_rate
                STUDIO.refresh_wake();response={'ok':True,'effectiveRateHz':effective_rate}
            elif path=='/api/backup/import':
                # Only backup expected collections; never accept arbitrary paths or device IDs.
                incoming=body.get('backup')
                if not isinstance(incoming,dict):raise ValueError('Backup must be a JSON object')
                staged={}
                for key,maxitems in [('favorites',250),('routes',80),('schedules',100)]:
                    items=incoming.get(key,[])
                    if not isinstance(items,list) or len(items)>maxitems:
                        raise ValueError('Invalid '+key+' collection')
                    for item in items:
                        if not isinstance(item,dict) or not isinstance(item.get('id'),str) or not 1<=len(item['id'])<=100:
                            raise ValueError('Invalid '+key+' item identifier')
                        if not isinstance(item.get('name'),str) or not 1<=len(item['name'])<=150:
                            raise ValueError('Invalid '+key+' name')
                        if key=='favorites':
                            point(item['lat'],item['lng'])
                            if not isinstance(item.get('folder',''),str):raise ValueError('Invalid favorite folder')
                        if key=='routes':
                            RoutePath(item['geometry'])
                            stops=item.get('stops')
                            if not isinstance(stops,list) or not 2<=len(stops)<=24:
                                raise ValueError('Route stops are missing or invalid')
                            for stop in stops:point(stop['lat'],stop['lng'])
                        if key=='schedules':
                            if item.get('repeat') not in ('once','daily','weekdays','weekly'):
                                raise ValueError('Invalid schedule repetition')
                            if type(item.get('enabled')) is not bool:
                                raise ValueError('Schedule enabled flag must be true or false')
                            if item.get('action') not in ('set','route','restore'):
                                raise ValueError('Invalid schedule action')
                            # Preserve already-fired history; validate past one-time schedules without
                            # rejecting a valid backup because the date has passed.
                            if item.get('repeat')=='once':
                                datetime.fromisoformat(item['when'])
                                if item.get('action') not in ('set','route','restore'):
                                    raise ValueError('Invalid schedule action')
                                if item.get('action')=='set':point(item['lat'],item['lng'])
                                if item.get('action')=='route' and not isinstance(item.get('routeId'),str):
                                    raise ValueError('Invalid route reference')
                            else:schedule_validate(item)
                    staged[key]=items
                routes={r['id'] for r in staged.get('routes',[])}
                for job in staged.get('schedules',[]):
                    if job.get('action')=='route' and job.get('routeId') not in routes:
                        raise ValueError('Backup contains a schedule referencing a missing route')
                with STORE.lock:
                    for key,items in staged.items():STORE.data[key]=items
                    STORE.save()
                response={'ok':True}
            else:self.reply({'error':'Not found'},404);return
            self.reply(response)
        except (ValueError,RuntimeError,TypeError,KeyError,IndexError) as e:self.reply({'error':str(e)[:550]},400)
        except Exception as e:
            LOGGER.exception('Unhandled HTTP operation error')
            self.reply({'error':'Unexpected error: '+str(e)[:350]},500)


def native_window(url):
    global NATIVE_WINDOW
    """Use the OS webview as a true native desktop window when available.

    pywebview uses Edge WebView2 on Windows and Cocoa/WebKit on macOS. Import
    lazily so source installs without the optional GUI still run via a browser.
    """
    if os.getenv('KARELESS_NO_NATIVE','').lower() in ('1','true','yes'):
        return False
    if sys.platform not in ('win32','darwin'):
        return False
    try:
        import webview
    except (ImportError, OSError) as e:
        LOGGER.info('Native window library unavailable: %s',e)
        return False
    try:
        win=webview.create_window('Kareless', url, width=1440, height=920,
                                  min_size=(960,650),background_color='#0b1221',
                                  text_select=True)
        NATIVE_WINDOW=win
        webview.start(debug=False, private_mode=True)
        # Once closed, the server keeps the GPS stream alive; launching the app
        # again re-opens its existing localhost interface.
        return True
    except Exception:
        NATIVE_WINDOW=None
        LOGGER.exception('Native UI failed; falling back to a standalone browser window')
        return False


def open_desktop_window(url):
    """Prefer a standalone Edge application window on Windows; fallback to browser."""
    if sys.platform=='win32':
        candidates=[]
        for key in ('PROGRAMFILES(X86)','PROGRAMFILES','LOCALAPPDATA'):
            root=os.environ.get(key)
            if root:
                candidates.append(Path(root)/'Microsoft'/'Edge'/'Application'/'msedge.exe')
        for executable in candidates:
            if executable.is_file():
                try:
                    subprocess.Popen([str(executable),'--app='+url,'--window-size=1450,900'],
                                     stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL,
                                     creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                    return
                except OSError:pass
    webbrowser.open(url)



def guard_legacy_instance():
    for candidate,info in local_engine_healths(range(38923,38929),timeout=.16):
        try:
            if info and info.get('app') in ('pinshift-studio','kareless'):
                raise RuntimeError(RESTORE_OLD_SESSION)
        except RuntimeError:raise
        except (OSError,ValueError,TimeoutError):pass

def start(port=APP_PORT,open_browser=True):
    guard_legacy_instance()
    # The default range avoids hard failure if an unrelated local service owns
    # the primary port, and lets double-clicking the shortcut reopen Kareless.
    candidates=list(range(APP_PORT,APP_PORT+6)) if port==APP_PORT else [port]
    server=None
    matching_port=None
    # Inspect the entire range before binding or reusing a process. A match on
    # an early port must not hide a different controller on a later port.
    for candidate,info in local_engine_healths(candidates,timeout=.5):
        try:
            if info and info.get('app') in ('kareless','pinshift-studio'):
                if not matching_engine_identity(info):
                    raise RuntimeError(RESTORE_OLD_SESSION)
                if matching_port is None:matching_port=candidate
        except RuntimeError:raise
        except Exception:pass
    if matching_port is not None:
        if open_browser:open_desktop_window('http://127.0.0.1:'+str(matching_port))
        STUDIO.shutdown()
        return
    for candidate in candidates:
        try:
            server=ThreadingHTTPServer(('127.0.0.1',candidate),Handler)
            break
        except OSError:continue
    if server is None:
        raise RuntimeError('Could not open Kareless localhost port; free a port from 39061 to 39066')
    server.daemon_threads=True
    url='http://127.0.0.1:'+str(server.server_address[1])
    LOGGER.info('Kareless %s starting at %s',APP_VERSION,url)
    if getattr(sys,'stdout',None) is not None:
        print('Kareless 2.22.0',url,'(press Ctrl+C to close)',flush=True)
    thread=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.2},
                            name='Kareless HTTP engine',daemon=True)
    thread.start()
    # Non-blocking automatic release check on startup; never auto-downloads or
    # installs without explicit approval.
    if UPDATER.snapshot().get('configured'):
        try:UPDATER.start_check()
        except UpdateError:pass
    try:
        if open_browser:
            if native_window(url):
                # A native desktop app should stop on window close. Minimize it
                # for long GPS sessions; closing triggers a best-effort restore
                # via the existing shutdown/recovery-journal lifecycle.
                LOGGER.info('Native window closed; stopping engine and requesting GPS restore')
                server.shutdown()
            else:
                # Browser fallback cannot reliably detect window close.
                # Use Settings > Quit & restore GPS in this mode.
                open_desktop_window(url)
        while thread.is_alive():
            thread.join(timeout=.35)
    except KeyboardInterrupt:
        server.shutdown()
    finally:
        server.server_close()
        STUDIO.shutdown()


if __name__=='__main__':
    start(_RAW_STARTUP_ARGS.port,not _RAW_STARTUP_ARGS.no_browser)

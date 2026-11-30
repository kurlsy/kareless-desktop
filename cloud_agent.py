"""Opt-in outbound cloud control with OS-vault credentials and strict redirects.

Cloud service authorization is separate from the website license adapter.
Apple pairing credentials are never included in cloud requests.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from receipts import ReceiptStore
from membership_storage import SecureCredentialStore, CredentialStoreError


class _CloudVault(SecureCredentialStore):
    SERVICE = 'Kareless outbound cloud connector'


class _RejectRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


class CloudAgent:
    def __init__(self,path,studio):
        self.path=Path(path);self.studio=studio
        self.receipts=ReceiptStore(self.path.with_name("command-receipts.json"))
        self.lock=threading.RLock();self.stop_event=threading.Event()
        self.thread=None;self.settings=None;self._generation=0
        self.last_error='';self.last_contact=0.;self.completed=0
        try:
            if self.path.exists():
                data=self._read_config()
                metadata=self._metadata(data)
                vault=self._vault(metadata)
                if 'token' in data:
                    # Purely local migration: bind to the existing origin and
                    # device identity, verify the OS-vault write, then atomically
                    # replace plaintext metadata. No remote request occurs here.
                    token=self._valid_token(data['token'])
                    # Restrict the recoverable legacy file while migration is
                    # pending; successful persistence removes its plaintext.
                    os.chmod(self.path,0o600)
                    self._persist(metadata,token)
                else:
                    token=self._valid_token(vault.load())
                if metadata['enabled']:
                    self.settings=dict(metadata,token=token)
        except (OSError,ValueError,TypeError,CredentialStoreError):
            # Keep the old file recoverable if secure persistence did not finish.
            # Never start the connector with an unprotected fallback credential.
            self.last_error='Cloud control is disabled because its credential could not be loaded securely. Unlock the OS credential vault and restart, or reconnect with a new enrollment code.'
        if self.settings:self.start()

    @staticmethod
    def check_url(url):
        if not isinstance(url,str) or len(url)>2048 or url!=url.strip():
            raise ValueError('Invalid Cloud URL')
        p=urllib.parse.urlsplit(url)
        if p.username or p.password or p.query or p.fragment or p.path not in ('','/'):
            raise ValueError('Cloud URL must be the HTTPS origin only')
        public_build=bool(getattr(sys,'frozen',False)) or os.getenv('KARELESS_PUBLIC_BUILD','false').lower()=='true'
        local_development=not public_build and p.scheme=='http' and p.hostname in ('localhost','127.0.0.1')
        if p.scheme!='https' and not local_development:
            raise ValueError('Cloud URL must use HTTPS')
        if not p.hostname or any(c.isspace() for c in p.netloc):raise ValueError('Missing or invalid Cloud host')
        try:p.port
        except ValueError as exc:raise ValueError('Invalid Cloud port') from exc
        return f'{p.scheme}://{p.netloc}'

    @staticmethod
    def _valid_token(token):
        if not isinstance(token,str) or not re.fullmatch(r'[A-Za-z0-9_-]{32,256}',token):
            raise ValueError('Invalid Cloud credential')
        return token

    def _metadata(self,data):
        if not isinstance(data,dict) or type(data.get('enabled')) is not bool:
            raise ValueError('Invalid Cloud configuration')
        device=data.get('deviceId');org=data.get('orgId')
        if not isinstance(device,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',device):
            raise ValueError('Invalid Cloud device')
        if org is not None and (not isinstance(org,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',org)):
            raise ValueError('Invalid Cloud organization')
        return {'version':2,'enabled':data['enabled'],'url':self.check_url(data.get('url')),'deviceId':device,'orgId':org}

    def _read_config(self):
        if self.path.is_symlink() or self.path.stat().st_size>16384:
            raise ValueError('Invalid Cloud configuration file')
        return json.loads(self.path.read_text('utf8'))

    def _vault(self,metadata):
        # An independent namespace and device-scoped identity prevent a changed
        # URL/deviceId from loading another connection's OS-vault credential.
        scope=self.path.with_suffix('.credentials')/metadata['deviceId']
        return _CloudVault(scope,metadata['url'])

    def _write(self,settings):
        metadata=self._metadata(settings)  # Explicit allowlist never includes token.
        self.path.parent.mkdir(parents=True,exist_ok=True)
        temp=self.path.with_name(self.path.name+'.'+secrets.token_hex(8)+'.new')
        try:
            fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'w',encoding='utf8') as stream:
                json.dump(metadata,stream,indent=2)
                stream.flush();os.fsync(stream.fileno())
            os.replace(temp,self.path)
        finally:
            temp.unlink(missing_ok=True)

    def _persist(self,metadata,token):
        vault=self._vault(metadata)
        vault.store(self._valid_token(token))
        if vault.load()!=token:
            raise CredentialStoreError('Cloud credential could not be verified in the OS vault')
        self._write(metadata)

    @staticmethod
    def _open_json(req,limit):
        try:
            opener=urllib.request.build_opener(_RejectRedirect())
            with opener.open(req,timeout=12) as response:
                raw=response.read(limit+1)
                if len(raw)>limit:raise ValueError('Response too large')
                body=json.loads(raw)
                if not isinstance(body,dict):raise ValueError('Expected an object')
                return body
        except urllib.error.HTTPError as exc:
            # Provider bodies and exception URLs are not included in diagnostics.
            raise RuntimeError('Cloud request was rejected (HTTP '+str(exc.code)+').') from None
        except (OSError,ValueError,TimeoutError):
            raise RuntimeError('Cloud service could not be reached securely or returned an invalid response.') from None

    def request(self,method,path,body=None,settings=None):
        with self.lock:c=dict(settings if settings is not None else self.settings or {})
        if not c:raise RuntimeError('Cloud agent is not enrolled')
        if not isinstance(path,str) or not re.fullmatch(r'/v1/[A-Za-z0-9/_-]+',path):
            raise ValueError('Invalid Cloud API path')
        url=self.check_url(c['url'])+path
        headers={'Accept':'application/json','Authorization':'Bearer '+self._valid_token(c.get('token'))}
        data=None
        if body is not None:
            headers['Content-Type']='application/json';data=json.dumps(body).encode('utf8')
        req=urllib.request.Request(url,headers=headers,method=method,data=data)
        return self._open_json(req,1000000)

    def enroll(self,origin,code,name='Kareless desktop'):
        url=self.check_url(origin)
        if not isinstance(code,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,256}',code):
            raise ValueError('Enter a valid single-use enrollment code')
        if not isinstance(name,str) or not 1<=len(name.strip())<=90:
            raise ValueError('Enter a device name of at most 90 characters')
        with self.lock:
            self._generation+=1;generation=self._generation
        req=urllib.request.Request(url+'/v1/agents/enroll',method='POST',data=json.dumps({'code':code,'name':name.strip()}).encode('utf8'),
            headers={'Content-Type':'application/json','Accept':'application/json'})
        obj=self._open_json(req,16384)
        config=self._metadata({'enabled':True,'url':url,'deviceId':obj.get('deviceId'),'orgId':obj.get('orgId')})
        token=self._valid_token(obj.get('agentToken'))
        with self.lock:
            if generation!=self._generation:raise RuntimeError('Cloud connection changed; start enrollment again')
            # Keep the old connection unchanged until the new secure storage
            # and metadata are complete. No code/token is written into JSON.
            self._persist(config,token)
            old=dict(self.settings or {})
            self.stop_event.set();self.thread=None
            self.settings=dict(config,token=token);self.last_error=''
            self._generation+=1
            if old and (old['url'],old['deviceId'])!=(config['url'],config['deviceId']):
                try:self._vault(old).clear()
                except CredentialStoreError:
                    self.last_error='The previous connection is disabled, but its old OS-vault entry could not be removed.'
            self.start()
        return {'enabled':True,'deviceId':config['deviceId'],'url':url}

    def disable(self):
        with self.lock:
            self._generation+=1;self.stop_event.set()
            old=dict(self.settings or {});thread=self.thread
            self.settings=None;self.thread=None
            if not old:
                try:old=self._metadata(self._read_config())
                except (OSError,ValueError,TypeError):pass
            # Removing metadata prevents re-enrollment on restart even if the
            # OS vault is currently locked. This is an explicit user disconnect.
            self.path.unlink(missing_ok=True)
            self.last_error=''
            if old:
                try:self._vault(old).clear()
                except CredentialStoreError:
                    self.last_error='Cloud control is disabled. The OS-vault credential could not be removed; unlock the vault and reconnect or remove that entry manually.'
        if thread and threading.current_thread() is not thread:thread.join(timeout=3)

    def start(self):
        with self.lock:
            if not self.settings or (self.thread and self.thread.is_alive()):return
            self.stop_event=threading.Event()
            self.thread=threading.Thread(target=self.run,args=(self.stop_event,),name='Kareless outbound Cloud agent',daemon=True)
            self.thread.start()

    def status(self):
        with self.lock:
            c=self.settings or {}
            return {'enabled':bool(c),'url':c.get('url'),'deviceId':c.get('deviceId'),
                    'lastContact':self.last_contact,'lastError':self.last_error,'completed':self.completed}

    def perform(self,c,cancel=None):
        if not isinstance(c,dict):raise ValueError('Invalid Cloud command')
        action=c.get('action')
        if action=='set_location':
            from core import point
            p=c.get('payload') or {}
            loc=point(p.get('lat'),p.get('lng'))
            self.studio.teleport(loc,'Cloud authorized location')
            self.wait_operation(cancel=cancel)
            snap=self.studio.keeper.snapshot()
            if not snap['target'] or snap['target']!=loc or snap['lastError']:
                raise RuntimeError('Device did not acknowledge the cloud location')
        elif action=='restore_gps':
            self.studio.restore()
            self.wait_operation(cancel=cancel)
            snap=self.studio.keeper.snapshot()
            if snap['restorePending'] or snap['target'] is not None:
                raise RuntimeError('GPS restore was not acknowledged by the device')
        elif action=='stop_route':
            self.studio.stop_route()
        else:
            raise RuntimeError('Cloud action not permitted on this agent')
        return 'Accepted by the local device engine; verify actual GPS on the iPhone'

    def wait_operation(self,timeout=70,cancel=None):
        until=time.monotonic()+timeout
        # Studio.worker marks busy before returning; it finishes in another thread.
        while self.studio.busy and time.monotonic()<until:
            if (cancel or self.stop_event).wait(.2):raise RuntimeError('Cloud agent disabled')
        if self.studio.busy:raise RuntimeError('Local device operation timed out')
        if self.studio.last_error:raise RuntimeError(self.studio.last_error[:220])

    def run(self,cancel):
        beat=0
        while not cancel.is_set():
            with self.lock:config=dict(self.settings or {})
            if not config:break
            dev=config['deviceId']
            try:
                if time.monotonic()-beat>18:
                    quality=self.studio.keeper.snapshot().get('quality','unknown')
                    self.request('POST',f'/v1/agents/{dev}/heartbeat',{'quality':quality},config)
                    beat=time.monotonic()
                body=self.request('GET',f'/v1/agents/{dev}/poll',settings=config)
                with self.lock:self.last_contact=time.time();self.last_error=''
                command=body.get('command') if isinstance(body,dict) else None
                if command:
                    if cancel.is_set():break
                    prior=self.receipts.get(command['id'])
                    if prior is not None:
                        ok,result=prior['ok'],prior['message']
                    else:
                        try:
                            result=self.perform(command,cancel=cancel);ok=True
                        except Exception as exc:result=str(exc)[:220];ok=False
                        # Persist before ACK so a lost response cannot replay the command.
                        self.receipts.save(command['id'],ok,result)
                    self.request('POST',f'/v1/agents/{dev}/commands/{command["id"]}/ack',
                                 {'ok':ok,'message':result,'leaseToken':command.get('leaseToken','')},config)
                    with self.lock:self.completed+=1
            except Exception as exc:
                with self.lock:self.last_error=str(exc)[:220]
                if cancel.wait(8):break
            if cancel.wait(3):break

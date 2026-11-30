"""Console-free desktop entrypoint. Closing the browser does not stop the GPS worker.
Use the Quit button inside the app to restore GPS and exit cleanly.
"""
from __future__ import annotations
import os
from pathlib import Path
import sys
import traceback
import json
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from startup_health import DeadlineHTTPConnection as HTTPConnection
import webbrowser
import subprocess

def launcher_payload_identity():
    value=os.getenv('KARELESS_PAYLOAD_SHA256','')
    return value if len(value)==64 and all(c in '0123456789abcdef' for c in value) else ''

def local_engine_health(port):
    connection=HTTPConnection('127.0.0.1',port,timeout=.24)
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

def local_engine_healths(ports):
    """Probe bounded loopback ports together, then inspect in stable port order."""
    ports=tuple(ports)
    if not ports:return []
    def probe(port):
        try:return local_engine_health(port)
        except (OSError,ValueError,HTTPException):return None
    with ThreadPoolExecutor(max_workers=min(12,len(ports)),
                            thread_name_prefix='Kareless startup probe') as executor:
        # Materialize every result before any caller reopens or starts an engine.
        # A fast matching port must never conceal a slower conflicting session.
        results=list(executor.map(probe,ports))
    return list(zip(ports,results))

def open_previous_instance():
    """Reconnect to Kareless; refuse to compete with an older GPS engine."""
    expected_payload=launcher_payload_identity()
    matching_url=None
    ports=list(range(38923,38929))+list(range(39061,39067))
    for port,info in local_engine_healths(ports):
        url=f'http://127.0.0.1:{port}'
        try:
            if not info:continue
            product=info.get('app')
            if product not in ('pinshift-studio','kareless'):
                continue
            if (product!='kareless' or info.get('version')!='2.22.0' or not expected_payload or
                    info.get('payloadSha256')!=expected_payload):
                raise RuntimeError('A different or unidentified location-control session is already running. Open it, choose Quit & restore GPS, and close the old session before starting this Kareless build.')
            if matching_url is None:matching_url=url
        except RuntimeError:
            raise
        except Exception:
            continue
    if matching_url is not None:
        if sys.platform == 'win32':
            for prefix in (os.environ.get('PROGRAMFILES(X86)',''),
                           os.environ.get('PROGRAMFILES',''),os.environ.get('LOCALAPPDATA','')):
                executable=Path(prefix)/'Microsoft'/'Edge'/'Application'/'msedge.exe'
                if prefix and executable.exists():
                    subprocess.Popen([str(executable),'--app='+matching_url],
                                     creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),
                                     stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                    return True
        webbrowser.open(matching_url)
        return True
    return False


def show_fatal(details, *, interactive=True):
    folder=Path(os.getenv('KARELESS_DATA_DIR', str(Path.home()/'.kareless')))/'logs'
    try:
        folder.mkdir(parents=True,exist_ok=True)
        (folder/'fatal.log').write_text(details,encoding='utf8')
    except Exception:pass
    if not interactive:
        if sys.stderr is not None: print(details, file=sys.stderr)
        return
    if sys.platform=='win32':
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None,
                'Kareless could not start. Details saved to:\n'+str(folder/'fatal.log'),
                'Kareless',0x10)
            return
        except Exception:pass
    if sys.platform=='darwin':
        try:
            import subprocess
            subprocess.run(['osascript','-e','display alert "Kareless could not start" message "Check ~/.kareless/logs/fatal.log"'],timeout=8)
        except Exception:pass



def packaged_self_check():
    """Safe packaging preflight; never talks to a real phone."""
    import json
    os.environ['KARELESS_DEMO']='1'
    import app
    import device
    import copilot
    import update_check
    from update_config import UPDATE_PUBLIC_KEY_HEX
    resources=[app.ROOT/'assets'/name for name in ('index.html','app.js','style.css','kareless.png')]
    problems=[f'Missing bundled resource: {path}' for path in resources if not path.is_file()]
    if len(UPDATE_PUBLIC_KEY_HEX) != 64: problems.append('Publisher update verification key invalid')
    if getattr(sys,'frozen',False):
        if not (Path(sys.executable).parent/'KarelessUpdater.exe' if sys.platform=='win32' else Path(sys.executable).parent/'KarelessUpdater').is_file():
            problems.append('Missing native update helper')
        companion=Path(device.MOBILE[0])
        if not companion.is_file():
            problems.append(f'Missing device CLI: {companion}')
        else:
            try:
                result=subprocess.run([str(companion),'--help'],timeout=30,
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                if result.returncode:
                    problems.append(f'Bundled device CLI help failed (exit {result.returncode})')
            except (OSError, subprocess.TimeoutExpired):
                problems.append('Bundled device CLI help could not complete')
    if getattr(sys,'frozen',False):
        # A demo-mode self-check must still verify modules imported lazily by
        # the real Wi-Fi tunnel, not just GUI assets and the CLI companion.
        for name in ('pymobiledevice3.remote.userspace_tunnel',
                     'pymobiledevice3.remote.tunnel_service',
                     'pymobiledevice3.services.dvt.instruments.dvt_provider',
                     'pymobiledevice3.services.dvt.instruments.location_simulation'):
            try:__import__(name)
            except Exception as exc:problems.append('Bundled device module unavailable: '+name+' ('+str(exc)[:160]+')')
    try:
        import membership_client
        assert membership_client.MembershipClient
    except Exception as exc:
        problems.append('Membership module not bundled: '+str(exc)[:160])
    try:
        import pathfinder
        assert pathfinder.STAGE_NAMES
    except Exception as exc:
        problems.append('Pathfinder addon not bundled: '+str(exc)[:160])
    try:
        import webview
    except (ImportError, OSError) as exc:
        problems.append('Native window dependency unavailable: '+str(exc))
    report={'product':'Kareless','version':'2.22.0','packaged':bool(getattr(sys,'frozen',False)),
            'ok':not problems,'errors':problems}
    folder=app.DATA/'logs'
    folder.mkdir(parents=True,exist_ok=True)
    (folder/'install-check.json').write_text(json.dumps(report,indent=2),encoding='utf8')
    if problems:raise RuntimeError('; '.join(problems))
    return True

if __name__=='__main__':
    try:
        if sys.argv[1:] == ['--install-bundle']:
            if sys.platform != 'win32' or not getattr(sys, 'frozen', False):
                raise RuntimeError('Open the packaged Windows installer to install this bundle.')
            from scripts.install_local_desktop import main as install_desktop
            raise SystemExit(install_desktop(Path(sys.executable).resolve().parent.parent))
        if '--self-check' in sys.argv:
            packaged_self_check()
            raise SystemExit(0)
        if open_previous_instance():
            raise SystemExit(0)
        os.chdir(Path(__file__).resolve().parent)
        import app
        app.start()
    except Exception:
        show_fatal(traceback.format_exc(), interactive='--self-check' not in sys.argv)
        raise SystemExit(1)

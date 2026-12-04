#!/usr/bin/env python3
"""Stage GPIO + MQTT + WWW + adaptive preview. Default dry run. No config edits."""
import argparse
import ast
import configparser
from http.cookiejar import MozillaCookieJar
import ipaddress
import hashlib
import fcntl
import json
import math
import os
from pathlib import Path
import runpy
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

ROOT=Path(__file__).resolve().parents[1]
CORE=runpy.run_path(str(ROOT/"tools/install-1454-core.py"))
GPIO=CORE["GPIO"]
AM=runpy.run_path(str(ROOT/"tools/patch-adaptive-preview.py"))
RES=runpy.run_path(str(ROOT/"tools/patch-core-resources.py"))
SERIAL=runpy.run_path(str(ROOT/"tools/patch-serial-charts.py"))
AUTH=runpy.run_path(str(ROOT/"tools/patch-local-auth.py"))
ENERGY=runpy.run_path(str(ROOT/"tools/patch-energy.py"))
BACKUP=runpy.run_path(str(ROOT/"tools/patch-backup.py"))

def safe_literals(source):
    # Keep generated long HTML and embedded module literals ASCII on disk,
    # without changing their decoded Unicode contents.
    tree=ast.parse(source)
    lines=source.splitlines(keepends=True)
    for n in reversed(tree.body):
        if isinstance(n,ast.Assign) and len(n.targets)==1 and isinstance(n.targets[0],ast.Name) and n.targets[0].id.startswith("_WV_") and isinstance(n.value,ast.Constant) and isinstance(n.value.value,str):
            lines[n.lineno-1:n.end_lineno]=[n.targets[0].id+" = "+ascii(n.value.value)+"\n"]
        elif isinstance(n,ast.Expr) and isinstance(n.value,ast.Call) and isinstance(n.value.func,ast.Name) and n.value.func.id=="exec":
            args=n.value.args
            if len(args)==2 and isinstance(args[0],ast.Call) and isinstance(args[0].func,ast.Name) and args[0].func.id=="compile" and len(args[0].args)==3 and all(isinstance(a,ast.Constant) and isinstance(a.value,str) for a in args[0].args) and ast.unparse(args[1])=="_am_module.__dict__":
                values=[ascii(a.value) for a in args[0].args]
                lines[n.lineno-1:n.end_lineno]=["exec(compile("+", ".join(values)+"), _am_module.__dict__)\n"]
    return "".join(lines)

def validate_bytes(data,path,interpreter=None):
    data.decode("utf-8",errors="strict")
    compile(data,str(path),"exec")
    if interpreter is not None:
        # Validate exact bytes with the interpreter used by haier.service.
        # Compilation only: never import or execute the application.
        subprocess.run([str(interpreter),"-c",
                        "import sys; b=sys.stdin.buffer.read(); b.decode('utf-8'); compile(b,sys.argv[1],'exec')",
                        str(path)],input=data,check=True,timeout=30)
    return hashlib.sha256(data).hexdigest()

def verify_installed(path,expected,interpreter):
    actual=path.read_bytes()
    if actual!=expected:
        raise RuntimeError("Written bytes differ from staged file: "+str(path))
    return validate_bytes(actual,path,interpreter)

def plan(root):
    result=[]
    for rel in ("HPi/GPIO.py","main.py"):
        p=root/rel
        if p.is_symlink() or not p.is_file():
            raise ValueError("Expected regular file: "+str(p))
        raw=p.read_bytes()
        old=raw.decode("utf-8")
        if rel=="main.py":
            base=CORE["MQTT"]["patch"](GPIO["patch_main"](CORE["WD"]["patch"](old)))
            new=BACKUP["patch"](ENERGY["patch"](AUTH["patch"](SERIAL["patch"](RES["patch"](AM["patch"](base))))))
        else:
            new=GPIO["patch_gpio"](old)
        if rel=="main.py":
            new=safe_literals(new)
        data=new.encode("utf-8")
        validate_bytes(data,p)
        if data!=raw:
            result.append((p,raw,data))
    return result

def systemctl(*args):
    return subprocess.run(["systemctl",*args],check=True,timeout=150,
                          stdout=subprocess.PIPE,text=True).stdout.strip()

class MaintenanceBlocked(RuntimeError):
    """No service stop is permitted without positive idle evidence."""

def idle_evidence(rows, now, confirmed=False):
    """Three distinct observations of natural idle, with no gaps or stale last sample."""
    def number(x):
        return type(x) in (int,float) and math.isfinite(x)
    def series_ok(series, fresh=False):
        if len(series)<3:
            return False
        recent=series[-3:]
        if not all(number(t) for t,_ in recent):
            return False
        times=[t for t,_ in recent]
        if not (0<=now-times[-1]<=35 and times[-1]-times[0]>=55
                and all(0<b-a<=45 for a,b in zip(times,times[1:]))):
            return False
        if fresh:
            stamps=[]
            for t,d in recent:
                stamp=d.get("frame")
                if not (d.get("idle") is True and d.get("co_off") is not True
                        and d.get("fact")==0 and d.get("fset")==0
                        and number(stamp) and 0<=t-stamp<=35):
                    return False
                stamps.append(stamp)
            return all(b>a for a,b in zip(stamps,stamps[1:]))
        for _,d in recent:
            ci=d.get("compinfo")
            if not (isinstance(ci,list) and len(ci)>=2 and
                    all(number(x) and x==0 for x in ci[:2]) and
                    d.get("error")==0 and d.get("threeway")=="CH" and d.get("tempzone")=="normal"
                    and all(d.get(k)=="off" for k in ("defrost","dhw_heating","dhw_ondemand",
                        "ch_cooling","antifreeze","antifreeze_custom","heater",
                        "service_set_pump","service_set_heater","anti_legionella_active",
                        "dhw_heater_assist_active"))):
                return False
        return True
    telemetry=[(t,d) for t,kind,d in rows if kind=="maintenance"]
    snapshots=[(t,d) for t,kind,d in rows if kind=="snapshot"]
    # A more recent snapshot can veto even a valid maintenance observation.
    if not series_ok(snapshots):
        return False
    if telemetry:
        return series_ok(telemetry, fresh=True)
    # Bootstrap older releases: logs alone cannot establish RS485 freshness.
    return confirmed

def confirmed_co_off_panel(state):
    """Authenticated legacy runtime positively identifies an inactive circuit."""
    if not isinstance(state,dict):
        return False
    adaptive=state.get("adaptive")
    controls=state.get("controls")
    values=state.get("values")
    frames=state.get("frames")
    if not all(isinstance(v,dict) for v in (adaptive,controls,values,frames)):
        return False
    if not (state.get("control_ready") is True
            and adaptive.get("ready") is False
            and adaptive.get("activation_blocker")=="CO wyłączone. Adaptive czeka na ponowne włączenie ogrzewania"
            and adaptive.get("control") in ("auto","legacy","manual","shadow")
            and adaptive.get("pending") is False
            and "fault" in adaptive and adaptive["fault"] is None
            and adaptive.get("auto_resume_pending") is False
            and adaptive.get("experiment_resume_pending") is False
            and controls.get("pch")=="off" and controls.get("pdhw")=="off"
            and values.get("defrost") is False
            and all(type(values.get(k)) in (int,float) and values[k]==0
                    for k in ("fact","fset"))):
        return False
    for key in ("r141","r241"):
        frame=frames.get(key)
        if not isinstance(frame,dict):
            return False
        age=frame.get("age_s")
        if not (frame.get("fresh") is True and type(age) in (int,float) and 0<=age<=15):
            return False
    return True


def co_off_evidence(rows, now, panel_confirmed=False):
    """Accept an explicitly OFF circuit, not an arbitrary missing valve/state."""
    def number(x):
        return type(x) in (int,float) and math.isfinite(x)

    def series(kind):
        recent=[(t,d) for t,k,d in rows if k==kind][-3:]
        if len(recent)!=3 or not all(number(t) and isinstance(d,dict) for t,d in recent):
            return []
        times=[t for t,_ in recent]
        if not (number(now) and 0<=now-times[-1]<=35 and times[-1]-times[0]>=55
                and all(0<b-a<=45 for a,b in zip(times,times[1:]))):
            return []
        return recent

    snapshots, maintenance=series("snapshot"), series("maintenance")
    if not snapshots or not maintenance:
        return False
    for _,d in snapshots:
        ci=d.get("compinfo")
        if not (isinstance(ci,list) and len(ci)>=2
                and all(number(x) and x==0 for x in ci[:2])
                and number(d.get("error")) and d["error"]==0 and d.get("tempzone")=="normal"
                # An inactive circuit may omit threeway from status_snapshot.
                # Independent live OFF proof or explicit fresh co_off frames
                # are still mandatory below; an absent field alone proves nothing.
                and ("threeway" not in d or d["threeway"] in ("","CH"))
                and all(d.get(k)=="off" for k in
                        ("pch","pdhw","ch_heating","defrost","dhw_heating","dhw_ondemand",
                         "ch_cooling","antifreeze","antifreeze_custom","heater",
                         "service_set_pump","service_set_heater","anti_legionella_active",
                         "dhw_heater_assist_active"))):
            return False
    stamps=[]
    for t,d in maintenance:
        stamp=d.get("frame")
        if not (d.get("co_off") is True and d.get("idle") is True
                and all(number(d.get(k)) and d[k]==0 for k in ("fact","fset"))
                and number(stamp) and 0<=t-stamp<=35):
            break
        stamps.append(stamp)
    if len(stamps)==3 and all(b>a for a,b in zip(stamps,stamps[1:])):
        return True
    # Old runtime reports an empty maintenance sample when snapshot() raises
    # InactiveCircuit. Only independently confirmed live panel evidence can
    # distinguish that case from a stale/invalid frame. Never accept it alone.
    return panel_confirmed is True and all(
        d.get("idle") is False and "frame" in d and d["frame"] is None
        and "fact" not in d and "fset" not in d and "co_off" not in d
        for _,d in maintenance)


class LocalPanelIdle:
    """Independent live frame evidence for a preview predating maintenance logs."""
    def __init__(self, root):
        session=Path("/root/.haierpi-adaptive-status/session.cookies")
        if not session.is_file():
            raise RuntimeError("No saved local panel session. Use the attended --apply-confirmed-idle procedure.")
        config=configparser.ConfigParser(interpolation=None,strict=False)
        config.read([str(root/"config.ini.repo"),"/opt/config.ini"])
        host=config.get("MAIN","bindaddress").strip()
        ip=ipaddress.ip_address({"":"127.0.0.1","localhost":"127.0.0.1","0.0.0.0":"127.0.0.1","::":"::1"}.get(host,host))
        # Accept only an address actually assigned to this machine.
        with socket.socket(socket.AF_INET6 if ip.version==6 else socket.AF_INET,socket.SOCK_STREAM) as check:
            check.bind((str(ip),0))
        host=f"[{ip}]" if ip.version==6 else str(ip)
        self.url=f'http://{host}:{config.getint("MAIN","bindport")}/v2/api/state'
        jar=MozillaCookieJar(str(session))
        jar.load(ignore_discard=True)
        # The maintenance request must stay on the configured local origin.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,*args):
                return None
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect(),
                                                urllib.request.HTTPCookieProcessor(jar))
        self.samples=[]
        self.invocation=None
        self.off_samples=[]
        self.off_invocation=None

    def read(self):
        with self.opener.open(self.url,timeout=6) as response:
            if response.headers.get_content_type()!="application/json":
                raise RuntimeError("Local panel session is not authenticated. Refresh the saved session or use the attended installer.")
            body=response.read(1024*1024+1)
        if len(body)>1024*1024:
            raise ValueError("Unexpectedly large local panel response")
        return json.loads(body)

    def observe(self,invocation):
        start=time.monotonic()
        try:
            state=self.read()
        except urllib.error.HTTPError as err:
            self.samples.clear()
            if err.code>=500:
                raise MaintenanceBlocked("Local panel temporarily unavailable") from err
            raise RuntimeError("Local panel access denied or redirected. Check the saved panel session.") from err
        except (urllib.error.URLError,TimeoutError,ConnectionError) as err:
            self.samples.clear()
            raise MaintenanceBlocked("Local panel temporarily unavailable") from err
        now=time.monotonic()
        adaptive=state.get("adaptive") or {}
        cap=adaptive.get("capacity_live") or {}
        values=state.get("values") or {}
        frames=state.get("frames") or {}
        frequencies=(values.get("fact"),values.get("fset"),cap.get("fact"),cap.get("fset"))
        if (self.invocation!=invocation or (self.samples and now-self.samples[-1]>45)):
            self.samples.clear()
        self.invocation=invocation
        if not (now-start<=5 and state.get("control_ready") is True and adaptive.get("ready") is True
                and adaptive.get("pending") is False and adaptive.get("fault","unknown") is None
                and adaptive.get("activation_blocker","unknown") is None and adaptive.get("zone")=="normal"
                and adaptive.get("auto_resume_pending") is False and adaptive.get("experiment_resume_pending") is False
                and cap.get("state")=="idle" and values.get("defrost") is False
                and all(type(v) in (int,float) and v==0 for v in frequencies)):
            self.samples.clear()
            return False
        for key in ("r141","r241"):
            frame=frames.get(key) or {}
            age=frame.get("age_s")
            if not (frame.get("fresh") is True and type(age) in (int,float) and 0<=age<=15):
                self.samples.clear()
                return False
        # At most 15 s of frame age plus 5 s of HTTP latency, so observations
        # at least 28 s apart necessarily represent distinct hardware samples.
        if not self.samples or now-self.samples[-1]>=28:
            self.samples.append(now)
            self.samples=self.samples[-3:]
        return len(self.samples)==3

    def observe_co_off(self,invocation):
        """Three fresh independent authenticated OFF observations."""
        start=time.monotonic()
        try:
            state=self.read()
        except (OSError,ValueError,RuntimeError,urllib.error.URLError):
            self.off_samples.clear()
            return False
        now=time.monotonic()
        if (self.off_invocation!=invocation or
                (self.off_samples and now-self.off_samples[-1]>45)):
            self.off_samples.clear()
        self.off_invocation=invocation
        if not (0<=now-start<=5 and confirmed_co_off_panel(state)):
            self.off_samples.clear()
            return False
        if not self.off_samples or now-self.off_samples[-1]>=28:
            self.off_samples.append(now)
            self.off_samples=self.off_samples[-3:]
        return (len(self.off_samples)==3 and self.off_samples[-1]-self.off_samples[0]>=55
                and 0<=now-self.off_samples[-1]<=35)


def require_natural_idle(confirmed=False,panel=None,off_panel=None):
    invocation=systemctl("show","-p","InvocationID","--value","haier")
    if len(invocation)!=32 or any(c not in "0123456789abcdef" for c in invocation):
        raise MaintenanceBlocked("Cannot identify active service")
    systemctl("is-active","--quiet","haier")
    log=subprocess.run(["journalctl","--no-pager","-o","json","--since","-5min",
                        "_SYSTEMD_INVOCATION_ID="+invocation],
                       check=True,capture_output=True,text=True,timeout=15).stdout
    rows=[]
    for line in log.splitlines():
        try:
            item=json.loads(line)
            msg=item.get("MESSAGE","")
            if not isinstance(msg,str):
                continue
            for prefix,kind in (("Adaptive maintenance: ","maintenance"),("status_snapshot: ","snapshot")):
                if prefix in msg:
                    stamp=int(item["__MONOTONIC_TIMESTAMP"])/1e6
                    try:
                        data=json.loads(msg.split(prefix,1)[1])
                    except ValueError:
                        data={}
                    if not isinstance(data,dict):
                        data={}
                    # The runtime timestamp verifies this is evidence from the current boot.
                    if kind=="maintenance" and (type(data.get("time")) not in (int,float) or
                            not 0<=stamp-data["time"]<=5):
                        data={}
                    rows.append((stamp,kind,data))
                    break
        except (ValueError,TypeError,KeyError):
            continue
    rows.sort(key=lambda x:x[0])
    live_confirmed=panel.observe(invocation) if panel is not None else False
    natural=(panel is None or live_confirmed) and idle_evidence(rows,time.monotonic(),confirmed or live_confirmed)
    if not natural:
        off=panel is None and co_off_evidence(rows,time.monotonic())
        if not off and panel is None and off_panel is not None:
            # The True argument below only checks eligibility for a live
            # read. It never authorizes maintenance without actual panel proof.
            if co_off_evidence(rows,time.monotonic(),panel_confirmed=True):
                off=off_panel.observe_co_off(invocation) and co_off_evidence(
                    rows,time.monotonic(),panel_confirmed=True)
            else:
                off_panel.off_samples.clear()
        if not off:
            raise MaintenanceBlocked("Update deferred: compressor running, priority active, or idle telemetry not verified. Nothing restarted. Older preview with CO off also requires fresh authenticated panel evidence.")
    if systemctl("show","-p","InvocationID","--value","haier")!=invocation:
        raise MaintenanceBlocked("Service changed during maintenance check")

def recent_health():
    invocation=systemctl("show","-p","InvocationID","--value","haier")
    if len(invocation)!=32 or not all(c in "0123456789abcdef" for c in invocation):
        raise RuntimeError("Cannot identify new service invocation")
    deadline=time.monotonic()+180
    while time.monotonic()<deadline:
        systemctl("is-active","--quiet","haier")
        log=subprocess.run(["journalctl","--no-pager","-o","cat","_SYSTEMD_INVOCATION_ID="+invocation],
                           check=True,capture_output=True,text=True,timeout=15).stdout
        ready=log.count("Adaptive integration: four complete recent frames")>=2
        snapshots=[]
        for l in log.splitlines():
            if "status_snapshot: " in l:
                try:
                    d=json.loads(l.split("status_snapshot: ",1)[1])
                    if (isinstance(d,dict) and isinstance(d.get("twitwo"),list) and len(d["twitwo"])==2
                        and isinstance(d.get("compinfo"),list) and len(d["compinfo"])>=2):
                        snapshots.append(d)
                except (ValueError,TypeError):
                    pass
        if ready and snapshots:
            return
        time.sleep(5)
    raise RuntimeError("Fresh pump telemetry not confirmed after restart")

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",type=Path,default=Path("/opt/haier"))
    mode=p.add_mutually_exclusive_group()
    mode.add_argument("--apply",action="store_true")
    mode.add_argument("--apply-confirmed-idle",action="store_true")
    mode.add_argument("--apply-when-idle",action="store_true")
    a=p.parse_args()
    interpreter=a.root/"env/bin/python"
    if not (a.apply or a.apply_confirmed_idle or a.apply_when_idle):
        pending=plan(a.root)
        for path,_,data in pending:
            digest=validate_bytes(data,path,interpreter if interpreter.is_file() else None)
            print("Validated SHA256:",digest,path)
        print("Dry-run OK. Files to update:",*[str(x[0]) for x in pending],sep="\n")
        print("No service restart or configuration changes.")
        return
    if os.geteuid()!=0 or a.root.resolve()!=Path("/opt/haier"):
        raise ValueError("Live installation requires root and /opt/haier")
    if a.apply_when_idle:
        apply_when_idle(a.root)
    else:
        apply(a.root,confirmed=a.apply_confirmed_idle)

def apply_when_idle(root):
    pending=plan(root)
    if not pending:
        print("Preview already installed; no restart.")
        return
    panel=None
    off_panel=None
    if "Adaptive maintenance: " not in (root/"main.py").read_text(encoding="utf-8"):
        panel=LocalPanelIdle(root)
        print("First upgrade: checking live RS485 readings through the local panel and service journal.",flush=True)
    else:
        try:
            off_panel=LocalPanelIdle(root)
        except (OSError,ValueError,RuntimeError,configparser.Error):
            print("No usable saved panel session for legacy CO-off verification. Natural idle or explicit new maintenance evidence is still supported.",flush=True)
    expected={path:hashlib.sha256(raw).digest() for path,raw,_ in pending}
    del pending  # Release staged application bytes during a long compressor run.
    print("Waiting for verified natural idle or positively confirmed CO-off. The haier service keeps running.",flush=True)
    while True:
        try:
            require_natural_idle(panel=panel,off_panel=off_panel)
            apply(root,confirmed=False,expected=expected,panel=panel,off_panel=off_panel)
            return
        except MaintenanceBlocked:
            # All maintenance deferrals occur before the service is stopped.
            time.sleep(30)

def apply(root,confirmed=False,expected=None,panel=None,off_panel=None):
    interpreter=root/"env/bin/python"
    with open("/run/lock/haierpi-1454.lock","w") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        pending=plan(root)
        if not pending:
            print("Preview already installed; no restart.")
            return
        if expected is not None and expected != {path:hashlib.sha256(raw).digest() for path,raw,_ in pending}:
            raise RuntimeError("Installed files changed while waiting. Run the installer again to review the new plan.")
        systemctl("is-active","--quiet","haier")
        if not interpreter.is_file():
            raise RuntimeError("Service interpreter not found: "+str(interpreter))
        for path,_,data in pending:
            print("Validated SHA256:",validate_bytes(data,path,interpreter),path,flush=True)
        for path,_,_ in pending:
            if os.statvfs(path).f_flag&os.ST_RDONLY:
                raise RuntimeError("Read-only storage; no remount: "+str(path))
        require_natural_idle(confirmed,panel=panel,off_panel=off_panel)
        backup=Path(tempfile.mkdtemp(prefix=".before-adaptive-",dir=root))
        for path,_,_ in pending:
            dest=backup/path.relative_to(root)
            dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(path,dest)
        try:
            require_natural_idle(confirmed,panel=panel,off_panel=off_panel)
        except MaintenanceBlocked:
            shutil.rmtree(backup)
            raise
        print("Rollback backup:",backup,flush=True)
        written=[]
        stopped=False
        try:
            # Avoid concurrent shutdown/startup access to the application file.
            systemctl("stop","haier")
            stopped=True
            for path,raw,new in pending:
                if path.read_bytes()!=raw:
                    raise RuntimeError("File changed during installation: "+str(path))
                # Record rollback before writing: an exception after replace
                # must still restore the original bytes.
                written.append((path,raw))
                GPIO["atomic_write"](path,new)
                print("Verified on disk SHA256:",verify_installed(path,new,interpreter),path,flush=True)
            systemctl("start","haier")
            print("Checking new service and complete RS485 frames...",flush=True)
            recent_health()
        except BaseException:
            print("Preview startup failed: restoring backup.",flush=True)
            # Print startup errors before rollback replaces the failed invocation.
            try:
                invocation=systemctl("show","-p","InvocationID","--value","haier")
                if len(invocation)==32 and all(c in "0123456789abcdef" for c in invocation):
                    log=subprocess.run(["journalctl","--no-pager","-o","cat","_SYSTEMD_INVOCATION_ID="+invocation],capture_output=True,text=True,errors="replace",timeout=15).stdout
                    for line in log.splitlines():
                        if any(x in line for x in ("SyntaxError:","Traceback","NameError:","ImportError:","AttributeError:","TypeError:","PermissionError:","UnicodeDecodeError:","ValueError:")):
                            # Never print source lines or configuration secrets.
                            print(line[:300],flush=True)
            except Exception:
                pass
            if stopped:
                systemctl("stop","haier")
            for path,raw in reversed(written):
                GPIO["atomic_write"](path,raw)
                verify_installed(path,raw,interpreter)
            if stopped or written:
                systemctl("start","haier")
            raise
        print("Preview installed. Fresh pump telemetry confirmed. Check current owner in /v2/; saved Auto may resume.")
        print("Open /v2/ using the existing login. Check MQTT heartbeat separately.")
        print("Backup:",backup)

if __name__=="__main__":
    try:
        main()
    except MaintenanceBlocked as err:
        print(str(err),flush=True)
        raise SystemExit(75)

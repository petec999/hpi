#!/usr/bin/env python3
"""Read-only Unified Shadow 0.3 exporter. No control requests or core patches.

Uses the existing local panel session and existing HA MQTT discovery settings.
The collector archives the original rows in SQLite and publishes a bounded,
versioned, non-retained diagnostic view to HA. Comfort guards are not changed.
"""
import argparse
import collections
import configparser
import hashlib
import http.cookiejar
import ipaddress
import json
import math
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import zlib

VERSION = '1.0'
CONFIG = Path('/opt/config.ini')
PANEL_DEFAULTS = Path('/opt/haier/config.ini.repo')
COOKIE = Path('/root/.haierpi-adaptive-status/session.cookies')
STATE = Path('/var/lib/haierpi-shadow-export')
PROGRAM = Path('/usr/local/lib/haierpi-shadow-export.py')
PYTHON = Path('/opt/haier/env/bin/python')
SERVICE_NAME = 'haierpi-shadow-export.service'
TIMER_NAME = 'haierpi-shadow-export.timer'
UNIT_DIR = Path('/etc/systemd/system')
MAX_BODY = 16 * 1024 * 1024
MAX_DB = 24 * 1024 * 1024
MIN_FREE = 24 * 1024 * 1024
DAYS = 14
MAX_ROWS = 44000
MAX_CAPTURES = 1600
CHUNKS = 6
MAX_PAYLOAD = 10500
WINDOW_SECONDS = 75 * 60
MAX_WINDOW_ROWS = 160
MAX_SOURCE_ROWS = 2880
COLUMNS = ('at', 'phase', 'quality', 'power_status', 'power_reason', 'variants',
           'defrost_exit_at', 'baseline_twi_c', 'two', 'twi', 'target', 'fact',
           'fset', 'tao', 'indoor', 'curve_status', 'curve_reason', 'curve_native',
           'curve_shadow', 'frost_status', 'frost_evaluated_at',
           'frost_eligible_windows', 'a4a', 'issues')
NUMERIC = {'at','variants','defrost_exit_at','baseline_twi_c','two','twi','target',
           'fact','fset','tao','indoor','curve_native','curve_shadow','frost_evaluated_at',
           'frost_eligible_windows'}
META_KEYS = ('samples','current_age_s','covered_seconds','gap_seconds','observer_errors',
             'candidate_samples','candidate_defrost_associations')

class Blocked(Exception):
    """A safe, credential-free error."""

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def need(condition, reason):
    if not condition:
        raise Blocked(reason)

def number(v):
    return type(v) in (float, int) and math.isfinite(v)

def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')

def read_config(path=CONFIG, defaults=False):
    cfg = configparser.ConfigParser(interpolation=None, strict=False)
    files = [str(PANEL_DEFAULTS), str(path)] if defaults else [str(path)]
    need(str(path) in cfg.read(files, encoding='utf-8'), 'configuration_unreadable')
    return cfg

def fetch_report(cfg, cookie=COOKIE, opener=None):
    if opener is None:
        # Same local-origin constraint as the previously used maintenance reader.
        host = cfg.get('MAIN', 'bindaddress').strip()
        ip = ipaddress.ip_address({'':'127.0.0.1','localhost':'127.0.0.1',
                                  '0.0.0.0':'127.0.0.1','::':'::1'}.get(host,host))
        with socket.socket(socket.AF_INET6 if ip.version == 6 else socket.AF_INET) as sock:
            sock.bind((str(ip),0))
        origin = 'http://{}:{}'.format('[{}]'.format(ip) if ip.version == 6 else ip,
                                       cfg.getint('MAIN','bindport'))
        jar = http.cookiejar.MozillaCookieJar(str(cookie))
        try:
            jar.load(ignore_discard=True, ignore_expires=False)
        except (OSError, http.cookiejar.LoadError):
            raise Blocked('panel_session_unavailable') from None
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                             urllib.request.HTTPCookieProcessor(jar))
    else:
        # Only used by offline tests; no alternative production origin.
        origin = 'http://127.0.0.1'
    req = urllib.request.Request(origin+'/v2/api/adaptive-report', method='GET',
                                 headers={'Accept':'application/json'})
    try:
        with opener.open(req, timeout=30) as res:
            need(res.status == 200 and res.headers.get_content_type() == 'application/json',
                 'panel_session_or_content_unavailable')
            size = res.headers.get('Content-Length')
            need(size is None or 0 <= int(size) <= MAX_BODY, 'report_size_limit')
            raw = res.read(MAX_BODY+1)
    except urllib.error.HTTPError as e:
        raise Blocked('panel_http_{}'.format(e.code)) from None
    need(len(raw) <= MAX_BODY, 'report_size_limit')
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError):
        raise Blocked('report_invalid_json') from None
    return validate(data)

def validate(data):
    h = data.get('unified_shadow_history') if isinstance(data, dict) else None
    need(isinstance(h, dict), 'history_missing')
    need(h.get('version') == '0.3' and h.get('diagnostic_only') is True
         and h.get('write_authorized') is False, 'history_contract_mismatch')
    need(h.get('columns') == list(COLUMNS), 'history_columns_mismatch')
    rows = h.get('timeline')
    need(isinstance(rows,list) and type(h.get('samples')) is int and
         len(rows) == h['samples'] <= MAX_SOURCE_ROWS, 'history_count_mismatch')
    for key in META_KEYS:
        v = h.get(key)
        need((key == 'current_age_s' and v is None) or (number(v) and v >= 0), 'history_metadata_invalid')
    for row in rows:
        need(isinstance(row,list) and len(row)==len(COLUMNS), 'history_row_shape')
        for k,v in zip(COLUMNS,row):
            if k in NUMERIC:
                need(v is None or number(v), 'history_numeric_invalid')
            elif k == 'issues':
                need(isinstance(v,list) and len(v)<=32 and all(isinstance(s,str) and len(s)<=100 for s in v),
                     'history_issues_invalid')
            elif k == 'a4a':
                need(v is None or type(v) is bool, 'history_boolean_invalid')
            else:
                need(v is None or isinstance(v,str) and len(v)<=100, 'history_label_invalid')
        need(number(row[0]) and row[0]>0, 'history_timestamp_invalid')
    # Copy only the agreed schema, never an entire panel response or credentials.
    return {'version':'0.3','diagnostic_only':True,'write_authorized':False,
            'columns':list(COLUMNS),'timeline':rows, **{k:h[k] for k in META_KEYS}}

def mqtt_config(cfg):
    need(cfg.has_section('MQTT'), 'mqtt_config_missing')
    m = cfg['MQTT']
    need(m.get('mqtt','').strip()=='1', 'mqtt_disabled')
    need(m.get('mqtt_ssl','0').strip().lower() in ('0','','false'), 'mqtt_tls_requires_matching_setup')
    need(cfg.get('HOMEASSISTANT','ha_mqtt_discovery',fallback='0').strip()=='1', 'mqtt_discovery_disabled')
    host = m.get('address','').strip()
    port = m.getint('port')
    base = m.get('main_topic','').strip().strip('/')
    prefix = cfg.get('HOMEASSISTANT','ha_mqtt_discovery_prefix',fallback='homeassistant').strip().strip('/')
    need(host and 1<=port<=65535 and base and prefix, 'mqtt_settings_invalid')
    need(all(not any(c in s for c in ('+','#','\0','\r','\n')) for s in (base,prefix)), 'mqtt_topic_invalid')
    # Send private measurements only to an existing LAN broker. Pin the resolved
    # address and refuse any public/mixed DNS result, rather than weakening TLS.
    addrs = list(dict.fromkeys(x[4][0] for x in socket.getaddrinfo(host,port,type=socket.SOCK_STREAM)))
    nets = [ipaddress.ip_network(x) for x in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16',
                                             '127.0.0.0/8','169.254.0.0/16','fc00::/7','fe80::/10','::1/128')]
    need(bool(addrs) and all(any(ipaddress.ip_address(a.split('%')[0]) in n for n in nets) for a in addrs),
         'mqtt_broker_not_confirmed_local')
    return {'host':addrs[0],'port':port,'base':base,'prefix':prefix,
            'user':m.get('username',''),'password':m.get('password','')}

def open_archive(directory=STATE):
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    need(not directory.is_symlink() and (directory.stat().st_mode & 0o077)==0,'archive_directory_not_private')
    need(shutil.disk_usage(directory).free >= MIN_FREE, 'archive_disk_space_low')
    path=directory/'history.sqlite3'
    need(not path.is_symlink(),'archive_path_not_regular')
    fresh=not path.exists()
    db=sqlite3.connect(str(path),timeout=4)
    if fresh:
        db.execute('PRAGMA page_size=4096')
        db.execute('PRAGMA auto_vacuum=INCREMENTAL')
    db.execute('PRAGMA journal_mode=DELETE')
    db.execute('PRAGMA synchronous=FULL')
    pages=db.execute('PRAGMA page_size').fetchone()[0]
    cap=db.execute('PRAGMA max_page_count={}'.format(MAX_DB//pages)).fetchone()[0]
    need(cap*pages<=MAX_DB,'archive_size_exceeds_limit')
    db.executescript('''CREATE TABLE IF NOT EXISTS samples(
      id INTEGER PRIMARY KEY, digest BLOB NOT NULL UNIQUE,
      at REAL NOT NULL, received REAL NOT NULL, payload BLOB NOT NULL);
      CREATE INDEX IF NOT EXISTS sample_received ON samples(received);
      CREATE TABLE IF NOT EXISTS captures(
      id TEXT PRIMARY KEY, at REAL NOT NULL, payload BLOB NOT NULL);''')
    return db

def pack(value):
    return zlib.compress(encode(value),6)

def unpack(value):
    return json.loads(zlib.decompress(value))

def archive(db,h,now,capture_id):
    rows=h['timeline']
    cutoff=now-DAYS*86400
    with db:
        db.execute('DELETE FROM samples WHERE received < ?', (cutoff,))
        db.execute('DELETE FROM captures WHERE at < ?', (cutoff,))
        n=0
        for row in rows:
            raw=encode(row)
            n+=db.execute('INSERT OR IGNORE INTO samples(digest,at,received,payload) VALUES(?,?,?,?)',
                          (hashlib.sha256(raw).digest(),row[0],now,zlib.compress(raw,6))).rowcount
        count=db.execute('SELECT COUNT(*) FROM samples').fetchone()[0]
        if count>MAX_ROWS:
            db.execute('DELETE FROM samples WHERE id IN (SELECT id FROM samples ORDER BY received,id LIMIT ?)',
                       (count-MAX_ROWS,))
        meta={k:h[k] for k in META_KEYS}
        db.execute('INSERT INTO captures(id,at,payload) VALUES(?,?,?)',(capture_id,now,pack(meta)))
        db.execute('DELETE FROM captures WHERE id IN (SELECT id FROM captures ORDER BY at DESC LIMIT -1 OFFSET ?)',
                   (MAX_CAPTURES,))
    # Bound allocated pages; avoid a large VACUUM and temporary full copy.
    db.execute('PRAGMA incremental_vacuum(64)')
    count,first,last=db.execute('SELECT COUNT(*),MIN(at),MAX(at) FROM samples').fetchone()
    return {'archive_rows':count,'archive_first_at':first,'archive_last_at':last,
            'new_rows':n,'archive_bytes':db.execute('PRAGMA page_count').fetchone()[0]*db.execute('PRAGMA page_size').fetchone()[0],
            'archive_retention_days':DAYS}

def classify(rows):
    issues=collections.Counter(); phases=collections.Counter(); powers=collections.Counter(); curves=collections.Counter(); frost=collections.Counter()
    complete=indoor_only=indoor_confirmed=0
    for row in rows:
        r=dict(zip(COLUMNS,row)); flags=set(r['issues'])
        issues.update(flags); phases.update([r['phase'] or 'unknown'])
        powers.update([r['power_reason'] or 'unknown']); curves.update([r['curve_reason'] or 'unknown'])
        frost.update([r['frost_status'] or 'unknown'])
        if number(r['indoor']) and 'indoor_unconfirmed' not in flags:
            indoor_confirmed+=1
        hardware=(r['phase']=='co_run' and all(number(r[k]) for k in ('two','twi','target','tao','fact','fset'))
                  and min(r['fact'],r['fset'])>0 and flags <= {'indoor_unconfirmed'})
        complete+=int(hardware)
        indoor_only+=int(hardware and flags=={'indoor_unconfirmed'})
    return {'issues':dict(issues),'phases':dict(phases),'power_reasons':dict(powers),
            'curve_reasons':dict(curves),'frost_statuses':dict(frost),
            'hardware_complete_rows':complete,'hardware_indoor_only_rows':indoor_only,
            'indoor_confirmed_rows':indoor_confirmed,
            'comfort_guard_unchanged':True}

def make_views(h, archive_meta, now, capture_id):
    rows=h['timeline']; newest=rows[-1][0] if rows else None
    # Use original ordering; wall clock changes are not silently interpolated.
    lower=newest-WINDOW_SECONDS if newest is not None else 0
    window=[r for r in rows if lower<=r[0]<=newest] if rows else []
    truncated=len(window)>MAX_WINDOW_ROWS
    window=window[-MAX_WINDOW_ROWS:]
    groups=[]; current=[]
    def batch(rows_,slot):
        return {'capture_id':capture_id,'captured_at':now,'slot':slot,
                'columns':list(COLUMNS),'timeline':rows_}
    # Pack backwards so the most recent records survive size limits.
    for row in reversed(window):
        candidate=[row]+current
        if len(encode(batch(candidate,CHUNKS)))>MAX_PAYLOAD:
            if current:
                groups.append(current); current=[]
            if len(encode(batch([row],CHUNKS)))>MAX_PAYLOAD:
                truncated=True; break
            if len(groups)>=CHUNKS:
                truncated=True; break
        current=[row]+current
    if current and len(groups)<CHUNKS:
        groups.append(current)
    groups=list(reversed(groups))
    sent=sum(len(g) for g in groups)
    truncated=truncated or sent<len(window)
    chunks=[batch(groups[i] if i<len(groups) else [],i+1) for i in range(CHUNKS)]
    recent=[r for group in groups for r in group]
    age=h['current_age_s']; fresh=number(age) and 0<=age<=65 and bool(rows)
    wall_skew=(now-newest) if newest is not None else None
    # The source provides monotonic age; flag a contradictory wall timestamp.
    fresh=fresh and number(wall_skew) and -120<=wall_skew<=180
    summary={'schema':1,'exporter_version':VERSION,'source_version':h['version'],
             'diagnostic_only':True,'write_authorized':False,'capture_id':capture_id,
             'captured_at':now,'status':'ok' if fresh else 'stale',
             'latest_at':newest,'latest':dict(zip(COLUMNS,rows[-1])) if fresh else None,
             'wall_age_s':wall_skew,'source_age_s':age,'window_rows':sent,
             'window_truncated':truncated,'window_first_at':recent[0][0] if recent else None,
             'window_last_at':recent[-1][0] if recent else None,'chunk_slots':CHUNKS,
             **{k:h[k] for k in META_KEYS},**archive_meta,**classify(rows)}
    need(len(encode(summary))<=MAX_PAYLOAD,'summary_size_limit')
    return summary,chunks

def discovery(m):
    ident=hashlib.sha256(m['base'].encode()).hexdigest()[:12]
    topic=m['base']+'/diagnostics/unified_shadow_export/v1'
    slots=[('summary','HaierPi Unified Shadow Archive','haierpi_unified_shadow_archive','status')]
    slots += [('part{}'.format(i),'HaierPi Unified Shadow Part {}'.format(i),
               'haierpi_unified_shadow_part_{}'.format(i),'capture_id') for i in range(1,CHUNKS+1)]
    for key,name,entity,field in slots:
        state=topic+'/'+key
        config={'name':name,'unique_id':'hpi_shadow_{}_{}'.format(ident,key),
                'default_entity_id':'sensor.'+entity,'state_topic':state,'json_attributes_topic':state,
                'value_template':'{{ value_json.'+field+' }}','expire_after':1200,
                'entity_category':'diagnostic','icon':'mdi:database-outline',
                'device':{'identifiers':['hpi_shadow_export_'+ident],'name':'HaierPi Shadow Export','manufacturer':'HaierPi'}}
        yield m['prefix']+'/sensor/hpi_shadow_'+ident+'/'+key+'/config',config,state

def publish(m,summary,chunks):
    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        raise Blocked('mqtt_client_missing') from None
    # Paho 1.x and 2.x use the legacy callback signature by default here.
    client=mqtt.Client(client_id='hpi-shadow-export-'+hashlib.sha256(m['base'].encode()).hexdigest()[:10],
                       protocol=mqtt.MQTTv311)
    if m['user'] or m['password']:
        client.username_pw_set(m['user'],m['password'])
    done=threading.Event(); connected=[]
    def on_connect(client,userdata,flags,rc,*extra):
        connected.append(rc==0); done.set()
    client.on_connect=on_connect
    def send(topic,body,retain):
        raw=encode(body)
        need(len(raw)<=MAX_PAYLOAD,'mqtt_payload_size_limit')
        result=client.publish(topic,raw,qos=1,retain=retain)
        need(result.rc==mqtt.MQTT_ERR_SUCCESS,'mqtt_publish_failed')
        result.wait_for_publish(timeout=8)
        need(result.is_published(),'mqtt_puback_timeout')
    try:
        client.connect(m['host'],m['port'],keepalive=30)
        client.loop_start()
        need(done.wait(8) and connected and connected[-1],'mqtt_connack_failed')
        configs=list(discovery(m))
        for dt,config,_ in configs:
            send(dt,config,True)
        # Give new HA discovery subscriptions a short chance to be established.
        # PUBACK proves broker receipt only; initial HA delivery is verified separately.
        time.sleep(2)
        # The matching capture id is the commit marker: consumers must never
        # combine chunks whose ids differ from the summary's id.
        for (_,_,topic),chunk in zip(configs[1:],chunks):
            send(topic,chunk,False)
        send(configs[0][2],summary,False)
    finally:
        client.disconnect(); client.loop_stop()

def capture(directory=STATE):
    cfg=read_config(defaults=True)
    m=mqtt_config(read_config())
    now=time.time(); cid=uuid.uuid4().hex
    try:
        h=fetch_report(cfg)
        now=time.time()
        db=open_archive(directory)
        try:
            meta=archive(db,h,now,cid)
        finally:
            db.close()
        summary,chunks=make_views(h,meta,now,cid)
    except Exception as e:
        # Publish an explicit failure, not a stale successful capture. Preserve
        # the database and never log arbitrary exception text or response bodies.
        reason=str(e) if isinstance(e,Blocked) else type(e).__name__
        summary={'schema':1,'exporter_version':VERSION,'capture_id':cid,'captured_at':time.time(),
                 'status':'error','reason':reason,'diagnostic_only':True,'write_authorized':False}
        chunks=[{'capture_id':cid,'captured_at':summary['captured_at'],'slot':i+1,
                 'columns':list(COLUMNS),'timeline':[]} for i in range(CHUNKS)]
        try:
            publish(m,summary,chunks)
        except Exception:
            pass
        raise Blocked(reason) from None
    publish(m,summary,chunks)
    # Only small aggregate diagnostics in the system journal.
    print(json.dumps({k:summary[k] for k in ('status','capture_id','samples','archive_rows','new_rows',
                                          'window_rows','window_truncated','hardware_indoor_only_rows','indoor_confirmed_rows')},
                     ensure_ascii=False),flush=True)
    need(summary['status']=='ok','source_history_stale')

SERVICE='''[Unit]
Description=HaierPi Unified Shadow diagnostic archive (read-only panel)
After=network-online.target haier.service
Wants=network-online.target
[Service]
Type=oneshot
ExecStart=/opt/haier/env/bin/python -I -B /usr/local/lib/haierpi-shadow-export.py run
StateDirectory=haierpi-shadow-export
StateDirectoryMode=0700
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=read-only
Nice=10
IOSchedulingClass=idle
TimeoutStartSec=90
'''
TIMER='''[Unit]
Description=Archive HaierPi Shadow history every 15 minutes
[Timer]
OnCalendar=*-*-* *:05,20,35,50:00
OnBootSec=2min
AccuracySec=15s
Persistent=true
Unit=haierpi-shadow-export.service
[Install]
WantedBy=timers.target
'''

def run_systemctl(*args):
    subprocess.run(['systemctl',*args],check=True,timeout=100)

def atomic_write(path,raw,mode):
    # Do not silently overwrite an unrelated or modified installation.
    need(not path.is_symlink(),'installation_path_symlink')
    if path.exists():
        need(path.is_file() and path.read_bytes()==raw,'installation_file_conflict')
        return False
    fd,tmp=tempfile.mkstemp(prefix='.shadow-export-',dir=str(path.parent))
    try:
        with os.fdopen(fd,'wb') as f:
            os.fchmod(f.fileno(),mode); f.write(raw); f.flush(); os.fsync(f.fileno())
        # A hard link is an atomic create-if-absent, not an overwrite.
        os.link(tmp,str(path))
    finally:
        os.unlink(tmp)
    return True

def install():
    need(os.geteuid()==0,'root_required')
    need(PYTHON.is_file(),'haier_python_missing')
    subprocess.run([str(PYTHON),'-I','-B','-c','import paho.mqtt.client, sqlite3'],check=True,timeout=15)
    need(shutil.disk_usage('/var/lib').free>=MIN_FREE+MAX_DB,'archive_disk_space_low')
    # Validate session, report size/schema and existing MQTT config before writes.
    cfg=read_config(defaults=True); h=fetch_report(cfg)
    need(h['timeline'] and number(h['current_age_s']) and h['current_age_s']<=65,'source_history_stale')
    mqtt_config(read_config())
    plan=[(PROGRAM,Path(__file__).read_bytes(),0o755),(UNIT_DIR/SERVICE_NAME,SERVICE.encode(),0o644),
          (UNIT_DIR/TIMER_NAME,TIMER.encode(),0o644)]
    for path,raw,_ in plan:
        need(not path.is_symlink() and (not path.exists() or path.is_file() and path.read_bytes()==raw),
             'installation_file_conflict')
    created=[]
    try:
        for path,raw,mode in plan:
            if atomic_write(path,raw,mode):
                created.append(path)
        run_systemctl('daemon-reload')
        # First real collection must succeed before the new timer is enabled.
        run_systemctl('start',SERVICE_NAME)
        run_systemctl('enable','--now',TIMER_NAME)
    except Exception:
        # Never stop/restart haier.service or roll back existing user files.
        if UNIT_DIR/TIMER_NAME in created:
            subprocess.run(['systemctl','disable','--now',TIMER_NAME],check=False,timeout=30)
        for path in reversed(created):
            path.unlink(missing_ok=True)
        subprocess.run(['systemctl','daemon-reload'],check=False,timeout=30)
        raise
    print('Exporter installed; haier.service was not restarted. Verify HA summary and matching chunks.')

def export_rows(hours,directory=STATE):
    path=directory/'history.sqlite3'
    need(path.is_file() and not path.is_symlink(),'archive_missing')
    db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)
    try:
        print(json.dumps({'columns':list(COLUMNS),'schema':1},ensure_ascii=False))
        for at,received,raw in db.execute('SELECT at,received,payload FROM samples WHERE at>=? ORDER BY id',
                                          (time.time()-hours*3600,)):
            print(json.dumps({'received_at':received,'row':unpack(raw)},ensure_ascii=False))
    finally:
        db.close()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['check','install','run','export'])
    parser.add_argument('--hours',type=int,default=24)
    args=parser.parse_args()
    os.umask(0o077)
    try:
        if args.action=='check':
            h=fetch_report(read_config(defaults=True)); mqtt_config(read_config())
            print(json.dumps({'version':h['version'],'samples':h['samples'],'age_s':h['current_age_s'],
                              'mqtt_config_valid':True,'issues':classify(h['timeline'])['issues']},ensure_ascii=False))
        elif args.action=='install':
            install()
        elif args.action=='run':
            capture()
        else:
            need(1<=args.hours<=DAYS*24,'export_hours_out_of_range')
            export_rows(args.hours)
    except Exception as e:
        print('STOP: '+(str(e) if isinstance(e,Blocked) else type(e).__name__),file=sys.stderr,flush=True)
        return 1
    return 0

if __name__=='__main__':
    sys.exit(main())

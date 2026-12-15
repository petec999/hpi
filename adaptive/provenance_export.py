"""Independent read-only evidence channel for the existing Unified exporter.

Only local diagnostic archive writes and caller-owned MQTT publication are
intended. No network, HA command, config or actuator APIs in this module.
"""
from hashlib import sha256
from math import isfinite
import json
from pathlib import Path
import shutil
import sqlite3
import zlib

# The offline builder embeds the exact native contract with this module so the
# production script can still run with Python -I. No sys.path changes needed.
from adaptive.native_provenance import (FIELD, COLUMNS, SOURCE, valid_fields,
    FRAMES, MAX_ROWS as NATIVE_CAP, number)

LEGACY = ('at','phase','quality','power_status','power_reason','variants',
          'defrost_exit_at','baseline_twi_c','two','twi','target','fact','fset','tao',
          'indoor','curve_status','curve_reason','curve_native','curve_shadow','frost_status',
          'frost_evaluated_at','frost_eligible_windows','a4a','issues')
PUBLISHED_COLUMNS = ('legacy_index','legacy_sha256') + COLUMNS
CHUNKS = 6
MAX_PAYLOAD = 10500
MAX_DB = 16*1024*1024
MIN_FREE = 24*1024*1024
DAYS = 14
MAX_ROWS = 44000
MAX_WINDOW = 160


def encode(x):
    return json.dumps(x,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf-8')


def digest(row):
    # Identical canonical row hash to the unmodified v1 exporter.
    return sha256(encode(row)).hexdigest()


def session_ok(s):
    return isinstance(s,str) and len(s)==32 and all(c in '0123456789abcdef' for c in s)


def require(c,reason):
    if not c:
        raise ValueError(reason)


def unconfirmed(reason='native_provenance_missing'):
    return dict(status='unavailable', reason=reason, session_id=None, records=[])


def validate(h):
    """Pair exactly one sidecar row with each original v0.3 row.

    Return an explicitly unavailable sidecar for old/invalid evidence. This
    function never upgrades old history, and never modifies the caller's h.
    """
    try:
        p=h.get(FIELD)
        if p is None:
            return unconfirmed()
        require(isinstance(p,dict) and p.get('schema')==1 and p.get('status')=='available'
                and p.get('diagnostic_only') is True and p.get('write_authorized') is False
                and p.get('source')==SOURCE and session_ok(p.get('session_id'))
                and p.get('columns')==list(COLUMNS),'native_contract_mismatch')
        rows, side = h.get('timeline'), p.get('timeline')
        require(h.get('version')=='0.3' and h.get('diagnostic_only') is True and h.get('write_authorized') is False
                and h.get('columns')==list(LEGACY) and isinstance(rows,list) and isinstance(side,list)
                and type(p.get('samples')) is int and len(rows)==len(side)==p['samples']<=NATIVE_CAP,
                'native_row_count_mismatch')
        records=[]; prev=None; stamps=None
        for legacy,raw in zip(rows,side):
            require(isinstance(legacy,list) and len(legacy)==len(LEGACY)
                    and isinstance(raw,list) and len(raw)==len(COLUMNS),'native_row_shape')
            z=dict(zip(COLUMNS,raw)); old=dict(zip(LEGACY,legacy))
            require(number(z['at']) and z['at']>0 and z['at']==old['at']
                    and number(z['mono']) and z['mono']>=0
                    and (prev is None or z['mono']>prev),'native_time_mismatch')
            prev=z['mono']
            if z['status']=='confirmed':
                require(valid_fields(z) and number(old['target']) and old['target']==z['r101_target_c'],
                        'native_readback_mismatch')
                require(old.get('quality') in ('qualified','limited') and old.get('phase')!='unknown',
                        'native_sample_unqualified')
                # Independently prove that no second confirmed tick reuses an
                # earlier frame; do not make a new segment by copying a cache.
                t=tuple(z[k.lower()+'_mono'] for k in FRAMES)
                require(stamps is None or all(a>b for a,b in zip(t,stamps)),'native_frame_reused')
                stamps=t
            else:
                require(z['status']=='unconfirmed' and z['reason']=='no_native_evidence'
                        and all(x is None for x in raw[4:]),'native_unconfirmed_has_values')
            records.append(dict(legacy_sha256=digest(legacy),evidence=list(raw)))
        return dict(status='ok',reason='validated_native_pairs',session_id=p['session_id'],records=records)
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError) as e:
        # Never echo report contents, paths or arbitrary exception text.
        return unconfirmed('native_provenance_invalid')


def archive(directory, side, now):
    """A separate bounded SQLite file. Never open/alter history.sqlite3."""
    if side.get('status')!='ok':
        return {'archive_rows':None,'archive_new_rows':0}
    require(number(now) and now>0 and session_ok(side.get('session_id')),'archive_input_invalid')
    require(isinstance(side.get('records'),list) and len(side['records'])<=NATIVE_CAP,'archive_input_invalid')
    directory=Path(directory)
    require(directory.is_dir() and not directory.is_symlink() and (directory.stat().st_mode & 0o077)==0,'archive_directory_not_private')
    require(shutil.disk_usage(directory).free>=MIN_FREE,'archive_space_low')
    path=directory/'native-provenance.sqlite3'
    require(not path.is_symlink() and (not path.exists() or path.is_file()),'archive_path_invalid')
    fresh=not path.exists(); db=sqlite3.connect(str(path),timeout=4)
    try:
        if fresh:
            db.execute('PRAGMA page_size=4096');db.execute('PRAGMA auto_vacuum=INCREMENTAL')
            path.chmod(0o600)
        require((path.stat().st_mode & 0o077)==0,'archive_file_not_private')
        db.execute('PRAGMA journal_mode=DELETE');db.execute('PRAGMA synchronous=FULL')
        page=db.execute('PRAGMA page_size').fetchone()[0]
        cap=db.execute('PRAGMA max_page_count={}'.format(MAX_DB//page)).fetchone()[0]
        require(cap*page<=MAX_DB,'archive_size_limit')
        db.execute('CREATE TABLE IF NOT EXISTS evidence(session TEXT, mono REAL, at REAL NOT NULL, received REAL, legacy_digest TEXT NOT NULL, payload BLOB NOT NULL, PRIMARY KEY(session,mono))')
        db.execute('CREATE INDEX IF NOT EXISTS evidence_received ON evidence(received)')
        db.execute('CREATE INDEX IF NOT EXISTS evidence_digest ON evidence(legacy_digest)')
        db.execute('CREATE INDEX IF NOT EXISTS evidence_at ON evidence(at)')
        added=0
        with db:
            db.execute('DELETE FROM evidence WHERE received < ?', (now-DAYS*86400,))
            for r in side['records']:
                raw=encode(r['evidence']); mono=r['evidence'][1]; key=(side['session_id'],mono)
                before=db.execute('SELECT legacy_digest,payload FROM evidence WHERE session=? AND mono=?',key).fetchone()
                if before:
                    require(before[0]==r['legacy_sha256'] and zlib.decompress(before[1])==raw,'archive_conflicting_native_sample')
                    continue
                added+=db.execute('INSERT INTO evidence(session,mono,at,received,legacy_digest,payload) VALUES(?,?,?,?,?,?)',(*key,r['evidence'][0],now,r['legacy_sha256'],zlib.compress(raw,6))).rowcount
            n=db.execute('SELECT COUNT(*) FROM evidence').fetchone()[0]
            if n>MAX_ROWS:
                db.execute('DELETE FROM evidence WHERE rowid IN (SELECT rowid FROM evidence ORDER BY received,rowid LIMIT ?)',(n-MAX_ROWS,))
        db.execute('PRAGMA incremental_vacuum(32)')
        n=db.execute('SELECT COUNT(*) FROM evidence').fetchone()[0]
        return dict(archive_rows=n,archive_new_rows=added,archive_retention_days=DAYS,
                    archive_bytes=db.execute('PRAGMA page_count').fetchone()[0]*page)
    finally:
        db.close()


def make_views(h, legacy_summary, legacy_chunks, side, archive_meta):
    """Mirror only the actually transmitted legacy rows; same capture marker.

    Match by original object identity (make_views preserves row objects), or
    by a unique digest. A duplicate/ambiguous match never becomes evidence.
    """
    cid=legacy_summary['capture_id']; now=legacy_summary['captured_at']
    base=dict(schema=1, diagnostic_only=True, write_authorized=False,
              capture_id=cid,captured_at=now,source_version='0.3',
              columns=list(PUBLISHED_COLUMNS),chunk_slots=CHUNKS)
    def chunk(slot,rows):
        return dict(capture_id=cid,captured_at=now,slot=slot,columns=list(PUBLISHED_COLUMNS),timeline=rows)
    def failed(reason):
        return (dict(base,status='unavailable',reason=reason,session_id=None,
                     window_rows=0,confirmed_rows=0),[chunk(i+1,[]) for i in range(CHUNKS)])
    try:
        if side.get('status')!='ok':
            return failed(side.get('reason','native_provenance_missing'))
        require(legacy_summary.get('status')=='ok','legacy_capture_not_current')
        require(all(c.get('capture_id')==cid and c.get('captured_at')==now
                    and c.get('columns')==list(LEGACY) and c.get('slot')==i+1
                    for i,c in enumerate(legacy_chunks)),'legacy_chunk_mismatch')
        window=[r for c in legacy_chunks for r in c['timeline']]
        require(len(window)==legacy_summary['window_rows']<=MAX_WINDOW,'legacy_window_mismatch')
        source=h['timeline']; records=side['records']; require(len(source)==len(records),'native_source_mismatch')
        byid={id(r):i for i,r in enumerate(source)}; byhash={}
        for i,r in enumerate(records):
            byhash.setdefault(r['legacy_sha256'],[]).append(i)
        out=[]; prev=-1
        for i,r in enumerate(window):
            key=digest(r); idx=byid.get(id(r))
            if idx is None:
                candidates=byhash.get(key,[]);require(len(candidates)==1,'native_join_ambiguous');idx=candidates[0]
            require(idx>prev and records[idx]['legacy_sha256']==key,'native_join_order');prev=idx
            out.append([i,key,*records[idx]['evidence']])
        groups=[]; cur=[]
        for r in out:
            if len(encode(chunk(CHUNKS,cur+[r])))>MAX_PAYLOAD:
                require(bool(cur),'native_row_payload_limit');groups.append(cur);cur=[]
            cur.append(r)
        if cur:groups.append(cur)
        require(len(groups)<=CHUNKS,'native_window_payload_limit')
        chunks=[chunk(i+1,groups[i] if i<len(groups) else []) for i in range(CHUNKS)]
        require(all(len(encode(c))<=MAX_PAYLOAD for c in chunks),'native_window_payload_limit')
        summary=dict(base,status='ok',reason='validated_native_pairs',session_id=side['session_id'],
                     window_rows=len(out),confirmed_rows=sum(r[4]=='confirmed' for r in out),
                     source_rows=len(source),**archive_meta)
        require(len(encode(summary))<=MAX_PAYLOAD,'native_summary_payload_limit')
        return summary,chunks
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
        return failed('native_window_unavailable')


def discovery(m):
    """Use the already verified LAN broker settings; disjoint read-only topics."""
    ident=sha256(m['base'].encode()).hexdigest()[:12]
    root=m['base']+'/diagnostics/unified_native_evidence/v1'
    slots=[('summary','HaierPi Unified Native Evidence','haierpi_unified_native_evidence','status')]
    slots += [('part{}'.format(i),'HaierPi Unified Native Evidence Part {}'.format(i),
               'haierpi_unified_native_evidence_part_{}'.format(i),'capture_id') for i in range(1,CHUNKS+1)]
    for key,name,entity,field in slots:
        state=root+'/'+key
        config=dict(name=name,unique_id='hpi_native_evidence_{}_{}'.format(ident,key),
                    default_entity_id='sensor.'+entity,state_topic=state,json_attributes_topic=state,
                    value_template='{{ value_json.'+field+' }}',expire_after=1200,
                    entity_category='diagnostic',icon='mdi:database-outline',
                    device=dict(identifiers=['hpi_shadow_export_'+ident],name='HaierPi Shadow Export',manufacturer='HaierPi'))
        yield m['prefix']+'/sensor/hpi_native_evidence_'+ident+'/'+key+'/config',config,state


def publish_views(send,m,views):
    """The legacy publisher supplies the same bounded QoS1 send function.
    New chunks first, new summary commit marker last. No actuator topics.
    """
    summary,chunks=views; configs=list(discovery(m))
    require(len(chunks)==CHUNKS,'native_chunks_missing')
    for dt,config,_ in configs:send(dt,config,True)
    for (_,_,topic),c in zip(configs[1:],chunks):send(topic,c,False)
    send(configs[0][2],summary,False)


def replay_rows(h, side):
    """Rehydrate native STOP inputs without upgrading comfort/energy flags.

    Keep unconfirmed rows as gaps. Call per native session, never concatenate
    sessions. No state or clock is synthesized from legacy-only rows.
    """
    require(side.get('status')=='ok' and session_ok(side.get('session_id')),'native_replay_not_available')
    require(len(h['timeline'])==len(side['records']),'native_replay_count')
    result=[]
    for old,rec in zip(h['timeline'],side['records']):
        require(digest(old)==rec['legacy_sha256'],'native_replay_digest')
        z=dict(zip(COLUMNS,rec['evidence'])); r=dict(zip(LEGACY,old))
        require(z['at']==r['at'],'native_replay_time')
        qualified=z['status']=='confirmed' and valid_fields(z)
        r.update(mono=z['mono'],valid=qualified,owner=z['owner'] if qualified else None,
                 preset=z['preset'] if qualified else None,flimit=z['flimit'] if qualified else None,
                 target=z['r101_target_c'] if qualified else None)
        result.append(r)
    return result


def consume_views(legacy_summary,legacy_chunks,summary,chunks,now):
    """Strict transport validation; raw JSON types must be preserved for hash.

    Return a native replay input with actual stamps. Refuse mixed generation,
    partial chunks, stale current snapshot and all legacy-only evidence.
    Historical archive consumers use the separate session/mono keys instead.
    """
    require(isinstance(legacy_summary,dict) and isinstance(summary,dict),'summary_missing')
    require(number(now),'consumer_time_invalid')
    cid=legacy_summary.get('capture_id'); captured=legacy_summary.get('captured_at')
    require(session_ok(cid) and number(captured) and 0<=now-captured<=1200,'capture_stale')
    for s in (legacy_summary,summary):
        require(s.get('status')=='ok' and s.get('schema')==1 and s.get('diagnostic_only') is True
                and s.get('write_authorized') is False and s.get('capture_id')==cid
                and s.get('captured_at')==captured,'capture_mismatch')
    require(legacy_summary.get('source_version')=='0.3' and summary.get('source_version')=='0.3'
            and session_ok(summary.get('session_id')) and summary.get('columns')==list(PUBLISHED_COLUMNS),
            'source_contract_mismatch')
    def flatten(parts,columns):
        require(isinstance(parts,list) and len(parts)==CHUNKS,'chunks_missing')
        rows=[]
        for i,p in enumerate(parts):
            require(isinstance(p,dict) and p.get('slot')==i+1 and p.get('capture_id')==cid
                    and p.get('captured_at')==captured and p.get('columns')==list(columns)
                    and isinstance(p.get('timeline'),list) and len(encode(p))<=MAX_PAYLOAD,'chunk_mismatch')
            rows.extend(p['timeline'])
        return rows
    old=flatten(legacy_chunks,LEGACY); new=flatten(chunks,PUBLISHED_COLUMNS)
    require(len(old)==len(new)==legacy_summary.get('window_rows')==summary.get('window_rows')<=MAX_WINDOW,'window_incomplete')
    require(len(old)>0,'window_empty')
    require(old[0][0]==legacy_summary.get('window_first_at') and old[-1][0]==legacy_summary.get('window_last_at'),'window_boundary_mismatch')
    for i,(l,r) in enumerate(zip(old,new)):
        require(isinstance(l,list) and len(l)==len(LEGACY) and isinstance(r,list)
                and len(r)==len(PUBLISHED_COLUMNS) and type(r[0]) is int and r[0]==i
                and r[1]==digest(l) and r[2]==l[0],'window_pair_mismatch')
    h=dict(version='0.3',diagnostic_only=True,write_authorized=False,columns=list(LEGACY),timeline=old)
    h[FIELD]=dict(schema=1,status='available',diagnostic_only=True,write_authorized=False,source=SOURCE,
                  session_id=summary['session_id'],columns=list(COLUMNS),samples=len(new),timeline=[r[2:] for r in new])
    side=validate(h)
    require(side['status']=='ok','native_evidence_invalid')
    require(summary.get('confirmed_rows')==sum(r[4]=='confirmed' for r in new),'native_count_mismatch')
    return dict(session_id=side['session_id'],capture_id=cid,captured_at=captured,rows=replay_rows(h,side),
                diagnostic_only=True,write_authorized=False)


def export_history(hours,directory,now,stream):
    """Local JSONL. Join existing legacy archive by its exact original digest.

    Never repair old data or merge sessions. Unmatched rows are explicit gaps;
    retention and wall-clock jumps may affect the requested selection. No MQTT.
    """
    require(type(hours) is int and 1<=hours<=DAYS*24 and number(now),'invalid_export_range')
    directory=Path(directory).resolve(strict=True)
    files=[directory/'native-provenance.sqlite3',directory/'history.sqlite3']
    require(all(p.is_file() and not p.is_symlink() for p in files),'archive_missing')
    def line(obj):
        stream.write(encode(obj).decode('utf-8')+'\n')
    a=sqlite3.connect(files[0].as_uri()+'?mode=ro',uri=True)
    try:
        b=sqlite3.connect(files[1].as_uri()+'?mode=ro',uri=True)
        try:
            line(dict(schema=1,diagnostic_only=True,write_authorized=False,
                      legacy_columns=list(LEGACY),native_columns=list(COLUMNS),
                      selected_by='wall_time',start_at=now-hours*3600,end_at=now))
            cursor=a.execute('SELECT session,mono,at,legacy_digest,payload FROM evidence WHERE at>=? AND at<=? ORDER BY session,mono',(now-hours*3600,now))
            counts={'matched':0,'unmatched':0}
            for session,mono,at,sha,payload in cursor:
                z=json.loads(zlib.decompress(payload));require(session_ok(session) and isinstance(z,list) and len(z)==len(COLUMNS) and z[:2]==[at,mono],'archive_native_mismatch')
                require(isinstance(sha,str) and len(sha)==64 and all(c in '0123456789abcdef' for c in sha),'archive_digest_invalid')
                found=b.execute('SELECT payload FROM samples WHERE digest=?',(bytes.fromhex(sha),)).fetchone()
                if found is None:
                    counts['unmatched']+=1
                    line(dict(session_id=session,mono=mono,at=at,status='gap',reason='legacy_row_missing'))
                    continue
                old=json.loads(zlib.decompress(found[0]));require(isinstance(old,list) and len(old)==len(LEGACY) and old[0]==at and digest(old)==sha,'archive_legacy_mismatch')
                h=dict(version='0.3',diagnostic_only=True,write_authorized=False,columns=list(LEGACY),timeline=[old])
                h[FIELD]=dict(schema=1,status='available',diagnostic_only=True,write_authorized=False,source=SOURCE,session_id=session,columns=list(COLUMNS),samples=1,timeline=[z])
                require(validate(h)['status']=='ok','archive_native_invalid')
                counts['matched']+=1;line(dict(session_id=session,mono=mono,at=at,status='matched',legacy_sha256=sha,legacy=old,evidence=z))
            line(dict(complete=True,**counts))
        finally:b.close()
    finally:a.close()

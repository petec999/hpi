"""Bounded read-only projection of an existing native Unified history report.

The caller supplies full existing history from the same authenticated read as
Maintenance. No polling, write, new transport, or recovered timestamps.
"""
from hashlib import sha256
from adaptive.provenance_export import validate,replay_rows,encode

TAIL=48
MAX_BYTES=40000

def body_id(body):
    return sha256(encode(body)).hexdigest()

def validate_latest(h, now):
    side=validate(h)
    if side.get("status")!="ok" or not side.get("records"):
        raise ValueError("fast_native_provenance_invalid")
    if len(h["timeline"])>TAIL:raise ValueError("fast_native_tail_limit")
    rows=replay_rows(h,side)
    if not 0<=now-rows[-1]["at"]<=65:
        raise ValueError("fast_native_sample_stale")
    return side,rows

def build_fast_packet(native_history, now):
    """Project existing same-session typed rows, no qualifier changes."""
    h=native_history
    source=validate(h)
    if source.get("status")!="ok" or not source.get("records"):
        raise ValueError("fast_full_history_invalid")
    p=h["native_provenance_v1"]
    old=h["timeline"][-TAIL:]
    new=p["timeline"][-TAIL:]
    tail=dict(version="0.3",diagnostic_only=True,write_authorized=False,
        columns=list(h["columns"]),timeline=old,
        native_provenance_v1=dict(p,timeline=new,samples=len(new)))
    side,rows=validate_latest(tail,now)
    # This digest binds the exact projected typed rows, not authentication.
    body=dict(schema=1,diagnostic_only=True,write_authorized=False,
        intervention_authorized=False,captured_at=now,session_id=side["session_id"],history=tail)
    if len(encode(body))>MAX_BYTES:raise ValueError("fast_packet_too_large")
    return dict(body,packet_sha256=body_id(body))

def consume_fast_packet(packet,now):
    if (not isinstance(packet,dict) or packet.get("schema")!=1
        or packet.get("diagnostic_only") is not True or packet.get("write_authorized") is not False
        or packet.get("intervention_authorized") is not False):
        raise ValueError("fast_packet_contract")
    body={k:v for k,v in packet.items() if k!="packet_sha256"}
    if len(encode(body))>MAX_BYTES or body_id(body)!=packet.get("packet_sha256"):
        raise ValueError("fast_packet_digest")
    at=body.get("captured_at")
    if type(at) not in (int,float) or not 0<=now-at<=65:
        raise ValueError("fast_packet_stale")
    side,rows=validate_latest(body["history"],now)
    if side["session_id"]!=body.get("session_id") or rows[-1]["at"]>at:
        raise ValueError("fast_packet_session_or_time")
    # Local packet identifier for modulation analyzer only. Never confuse with
    # MQTT capture_id or use to qualify slow HA data.
    return dict(capture_id=packet["packet_sha256"][:32],session_id=side["session_id"],
                captured_at=at,rows=rows,diagnostic_only=True,write_authorized=False,
                source="verified_fast_history_packet_v1")

"""Offline transaction tests using reconstructed gateway bytes and fake panel."""
import contextlib
import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch
import install_native_frame_v03_gateway as m

class Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name)
        self.gateway=root/"gateway"
        self.helper=root/"base.py"
        self.backup=root/"backup"
        self.gateway.write_bytes(ORIGINAL)
        self.helper.write_bytes(b"fake helper")
        self.candidate=m.build(ORIGINAL)
        self.assertEqual(m.sha(self.candidate),m.TARGET_SHA)
        self.report_count=0
        self.fail_on=0
        self.main=m.OLD_MAIN
        self.invocation="test-invocation"
        self.plan={"state":"staged","immutable":{"id":m.PLAN_ID},"digest":""}
        self.plan["digest"]=m.sha(self.encode(self.plan["immutable"]))
        for key,value in dict(GATEWAY=self.gateway,HELPER=self.helper,BACKUP=self.backup,
            HELPER_SHA=m.sha(self.helper.read_bytes()),PLAN_DIGEST=self.plan["digest"],
            read_checked=lambda p:p.read_bytes(),load=self.fake_load).items():
            p=patch.object(m,key,value)
            p.start()
            self.addCleanup(p.stop)

    def encode(self,v):
        return json.dumps(v,sort_keys=True,separators=(",",":")).encode()
    def fake_load(self,raw):
        test=self
        class Gateway:
            def localdir(self):pass
            def lock(self):return contextlib.nullcontext()
            def info(self):return {"main_sha256":test.main,"service":"active","invocation":test.invocation}
            def plan_status(self):return dict(test.plan)
            def verify_plan(self,*a):return b"original",b"candidate"
            def encoded(self,v):return test.encode(v)
            def atomic(self,p,data,mode):
                # Only test temp paths are permitted.
                assert p in (test.gateway,test.backup)
                tmp=p.with_suffix(".tmp")
                tmp.write_bytes(data)
                tmp.replace(p)
            def adaptive_report(self):
                test.report_count+=1
                if test.fail_on==test.report_count:
                    raise RuntimeError("fake panel failure")
                r={"report_revision":"unified_audit_v01","unified_audit":{"available":True},
                   "adaptive":{},"values":{},"frames":{},"sections":{}}
                if raw==test.candidate:
                    r["native_frame_watch"]={"schema":3,"available":False,
                        "diagnostic_only":True,"write_authorized":False}
                return r
        return Gateway()

    def test_dry_run_install_and_rollback(self):
        r=m.transact("dry-run")
        self.assertEqual(r["state"],"dry_run_pass")
        self.assertEqual(self.gateway.read_bytes(),ORIGINAL)
        self.assertFalse(self.backup.exists())
        r=m.transact("install")
        self.assertEqual(r["state"],"installed")
        self.assertEqual(r["gateway_sha256"],m.TARGET_SHA)
        self.assertFalse(r["service_restarted"])
        self.assertEqual(self.backup.read_bytes(),ORIGINAL)
        self.assertEqual(self.gateway.read_bytes(),self.candidate)
        # Runtime has independently been applied. Gateway rollback is still allowed.
        self.main=m.NEW_MAIN
        self.plan["state"]="applied"
        r=m.transact("rollback")
        self.assertEqual(r["state"],"rolled_back")
        self.assertEqual(self.gateway.read_bytes(),ORIGINAL)
        self.assertEqual(self.backup.read_bytes(),ORIGINAL)
        self.assertEqual(r["main_sha256"],m.NEW_MAIN)

    def test_post_write_failure_restores_exact_original(self):
        self.fail_on=3
        with self.assertRaisesRegex(RuntimeError,"transaction_failed_original_restored"):
            m.transact("install")
        self.assertEqual(self.gateway.read_bytes(),ORIGINAL)
        self.assertEqual(self.backup.read_bytes(),ORIGINAL)

    def test_rollback_failure_restores_candidate(self):
        m.transact("install")
        self.fail_on=self.report_count+3
        with self.assertRaisesRegex(RuntimeError,"transaction_failed_original_restored"):
            m.transact("rollback")
        self.assertEqual(self.gateway.read_bytes(),self.candidate)

    def test_preflight_failure_and_changed_plan_no_write(self):
        self.fail_on=2
        with self.assertRaisesRegex(RuntimeError,"fake panel failure"):
            m.transact("install")
        self.assertFalse(self.backup.exists())
        self.plan["state"]="queued"
        with self.assertRaisesRegex(RuntimeError,"deployment_in_progress"):
            m.transact("install")
        self.assertEqual(self.gateway.read_bytes(),ORIGINAL)

    def test_pin_and_backup_fail_closed(self):
        self.helper.write_bytes(b"changed")
        with self.assertRaisesRegex(RuntimeError,"base_helper_mismatch"):
            m.transact("install")
        self.helper.write_bytes(b"fake helper")
        self.backup.write_bytes(b"wrong backup")
        with self.assertRaisesRegex(RuntimeError,"backup_mismatch"):
            m.transact("install")
        self.assertEqual(self.gateway.read_bytes(),ORIGINAL)
        self.gateway.write_bytes(b"foreign gateway")
        with self.assertRaisesRegex(RuntimeError,"unexpected_gateway_sha256"):
            m.transact("install")
        self.assertEqual(self.gateway.read_bytes(),b"foreign gateway")

if __name__=="__main__":
    if len(sys.argv)!=3:raise SystemExit("usage: test installer ORIGINAL_GATEWAY AUDIT_PATCH")
    ORIGINAL=runpy.run_path(sys.argv[2])["build"](Path(sys.argv[1]).read_bytes())
    assert m.sha(ORIGINAL)==m.BASE_SHA
    sys.argv=sys.argv[:1]
    unittest.main(verbosity=2)

import json
from datetime import datetime

from deploy import hk_probe, observer


def test_short_notice_and_late_finish_do_not_prove_full_delivery(tmp_path):
    now = datetime.fromisoformat('2026-12-18T09:26:00+08:00')
    plan = observer.schedule(now)
    receipt = tmp_path/'analysis-20261218-preopen.json'
    r = dict(status='accepted', has_msgid=True, errcode=0, http=200, length=0,
             time='2026-12-18T08:50:00+08:00', finish='2026-12-18T08:50:02+08:00')

    def assess():
        receipt.write_text(json.dumps(r))
        records = hk_probe.collect(plan, tmp_path, tmp_path, tmp_path)
        records['00'] = [now.isoformat()]*2
        return observer.assess(now, plan, records)

    checks = assess()
    assert checks['09'] and not checks['15']
    r['length'] = 85
    assert assess()['15']
    r['finish'] = '2026-12-18T09:25:00+08:00'
    checks = assess()
    assert not checks['09'] and '15' not in checks

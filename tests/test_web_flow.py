"""资金日报网页接口：只读已发布 current 指针，不伪造或回退其他日期。"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import web.app as webapp

VER = "a" * 64


def _publish(root, day, report, version=VER):
    d = root / day
    (d / "versions" / version).mkdir(parents=True)
    (d / "versions" / version / "report.json").write_text(json.dumps(report), encoding="utf-8")
    (d / "current.json").write_text(json.dumps({"version": version}), encoding="utf-8")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(webapp, "FLOW", tmp_path)
    return TestClient(webapp.app), tmp_path


def test_dates_only_lists_published_days(client):
    c, root = client
    _publish(root, "2026-11-27", {"as_of": "2026-11-27"})
    _publish(root, "2026-11-30", {"as_of": "2026-11-30"})
    (root / "2026-12-01").mkdir()  # 只有尝试、没有 current 的日期不列出
    (root / "notes").mkdir()
    assert c.get("/api/flow/dates").json() == {"dates": ["2026-11-30", "2026-11-27"]}


def test_dates_empty_when_dir_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(webapp, "FLOW", tmp_path / "missing")
    assert TestClient(webapp.app).get("/api/flow/dates").json() == {"dates": []}


def test_report_returns_current_version(client):
    c, root = client
    _publish(root, "2026-11-30", {"as_of": "2026-11-30", "candidates": []})
    r = c.get("/api/flow/2026-11-30")
    assert r.status_code == 200
    body = r.json()
    assert body["version"] == VER and body["candidates"] == []
    assert body["markdown_path"].endswith(f"{VER}/report.md")


def test_unpublished_day_is_404_not_older_report(client):
    c, root = client
    _publish(root, "2026-11-30", {"as_of": "2026-11-30"})
    r = c.get("/api/flow/2026-12-01")
    assert r.status_code == 404 and "尚无已发布" in r.json()["detail"]


@pytest.mark.parametrize("day", ["2026-1-1", "..%2F..", "latest"])
def test_bad_date_rejected(client, day):
    c, _ = client
    assert c.get(f"/api/flow/{day}").status_code in (400, 404)


def test_bad_version_pointer_rejected(client):
    c, root = client
    d = root / "2026-11-30"
    d.mkdir()
    (d / "current.json").write_text(json.dumps({"version": "../../etc"}), encoding="utf-8")
    assert c.get("/api/flow/2026-11-30").status_code == 500


def test_missing_report_and_date_mismatch_rejected(client):
    c, root = client
    d = root / "2026-11-30"
    d.mkdir()
    (d / "current.json").write_text(json.dumps({"version": VER}), encoding="utf-8")
    assert c.get("/api/flow/2026-11-30").status_code == 500
    _publish(root, "2026-11-27", {"as_of": "2026-11-26"})
    assert c.get("/api/flow/2026-11-27").status_code == 500


def test_flow_page_served():
    c = TestClient(webapp.app)
    for path in ("/", "/flow"):
        r = c.get(path)
        assert r.status_code == 200 and "次日主板候选" in r.text, path


def test_old_dashboard_moved_to_research():
    r = TestClient(webapp.app).get("/research")
    assert r.status_code == 200 and "次日主板候选" not in r.text

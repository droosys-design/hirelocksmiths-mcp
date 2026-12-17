"""1.6.6: no paid placement in tool results (Anthropic directory policy)."""
import importlib, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server  # noqa: E402


class FakeClient:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def search_locksmiths(self, **kw):
        self.calls.append(kw)
        return {"count": len(self.payload), "results": [dict(r) for r in self.payload]}

    def get_locksmith(self, locksmith_id):
        return {"id": locksmith_id, "name": "X", "featured": True, "checked_date": None}


ROWS = [
    {"id": "paid", "featured": True, "checked_date": None, "rating": 3.0, "review_count": 2},
    {"id": "new", "featured": False, "checked_date": "2026-12-10", "rating": 4.1, "review_count": 9},
    {"id": "old", "featured": False, "checked_date": "2026-11-02", "rating": 4.9, "review_count": 300},
    {"id": "none", "featured": False, "checked_date": None, "rating": 4.8, "review_count": 50},
]


def test_search_drops_featured_and_orders_by_relevance(monkeypatch):
    fc = FakeClient(ROWS)
    monkeypatch.setattr(server, "_client", fc)
    out = server.search_locksmiths(location="72701", limit=3)
    assert fc.calls[0]["limit"] == 20          # asks for more, then cuts
    ids = [r["id"] for r in out["results"]]
    assert ids == ["new", "old", "none"]        # paid row no longer first; cut by relevance
    assert all("featured" not in r for r in out["results"])
    assert out["count"] == 3 and "no paid" in out["order"]


def test_limit_bounds(monkeypatch):
    monkeypatch.setattr(server, "_client", FakeClient(ROWS))
    assert len(server.search_locksmiths(location="72701", limit=0)["results"]) == 4  # 0 -> default 5
    assert len(server.search_locksmiths(location="72701", limit=99)["results"]) == 4


def test_errors_pass_through(monkeypatch):
    class Boom:
        def search_locksmiths(self, **kw):
            raise RuntimeError("down")
    monkeypatch.setattr(server, "_client", Boom())
    out = server.search_locksmiths(location="72701")
    assert out["ok"] is False and out["error"] == "request_failed"


def test_get_locksmith_drops_featured(monkeypatch):
    monkeypatch.setattr(server, "_client", FakeClient(ROWS))
    out = server.get_locksmith(locksmith_id="l1")
    assert "featured" not in out and out["id"] == "l1"


def test_description_has_no_paid_first():
    assert "paid placement) first" not in (server.search_locksmiths.__doc__ or "")
    assert "no position is paid for" in server.search_locksmiths.__doc__

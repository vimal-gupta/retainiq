"""The anonymous audit: a live Places lookup that stores nothing and cannot be used to run up the bill."""
import io
import json

import pytest

from retainiq.ratelimit import SlidingWindowLimiter
from retainiq.reputation.places import Places, PlacesError
from retainiq.tests.test_auth_api import World

PLACE = {"place_id": "ChIJexample", "name": "Glow <Skin> Clinic", "address": "12 Road, Pune", "rating": 4.3, "review_count": 87,
         "maps_url": "https://maps.google.com/?cid=1"}


class FakePlaces:
    def __init__(self, result=(PLACE,), error=False):
        self.calls, self.result, self.error = [], list(result), error

    def search(self, text):
        self.calls.append(text)
        if self.error:
            raise PlacesError("boom")
        return self.result


@pytest.fixture
def world(clone_db, org_ids):
    w = World(clone_db, org_ids)
    w.svc.places = FakePlaces()
    return w


def look(client, name="Glow Skin", city="Pune", **headers):
    return client.post("/reputation/audit", data={"clinic": name, "city": city}, headers=headers)


def test_anyone_sees_the_live_rating_with_google_attribution(world):
    r = look(world.client())
    assert r.status_code == 200 and world.svc.places.calls == ["Glow Skin, Pune"]
    assert "4.3" in r.text and "87" in r.text and 'translate="no">Google Maps<' in r.text
    assert "Glow &lt;Skin&gt; Clinic" in r.text and "<Skin>" not in r.text and "<script" not in r.text
    assert "/reputation/request?" in r.text and "place_id=ChIJexample" in r.text


def test_nothing_from_google_is_stored(world):
    look(world.client())
    tables = [t for (t,) in world.q("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")]
    for t in tables:
        assert world.q(f"SELECT count(*) FROM {t} x WHERE x::text LIKE '%ChIJexample%' OR x::text LIKE '%12 Road%'")[0][0] == 0, t


def test_bad_input_and_cross_site_posts_cost_nothing(world):
    c = world.client()
    assert look(c, name="").status_code == 422
    assert look(c, name="x" * 200).status_code == 422
    assert look(c, **{"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert world.svc.places.calls == []


def test_one_visitor_and_the_whole_day_are_both_capped(world):
    world.svc.audit_ip_limiter = SlidingWindowLimiter(2, 3600)
    c = world.client()
    assert [look(c).status_code for _ in range(3)] == [200, 200, 429]
    world.svc.audit_ip_limiter = SlidingWindowLimiter(100, 3600)
    world.svc.audit_daily_limiter = SlidingWindowLimiter(0, 86400)
    assert look(c).status_code == 429 and len(world.svc.places.calls) == 2


def test_without_a_key_or_when_google_fails_it_says_so(world):
    world.svc.places = None
    assert "not available" in look(world.client()).text
    world.svc.places = FakePlaces(error=True)
    r = look(world.client())
    assert r.status_code == 503 and "boom" not in r.text
    world.svc.places = FakePlaces(result=())
    assert "No business found" in look(world.client()).text


def test_the_request_to_google_asks_only_for_what_is_shown():
    seen = {}

    def opener(req, timeout):
        seen.update(url=req.full_url, headers={k.lower(): v for k, v in req.header_items()}, body=json.loads(req.data))
        return io.BytesIO(json.dumps({"places": [{"id": "p1", "displayName": {"text": "A"}, "formattedAddress": "B", "rating": 4.0,
                                                  "userRatingCount": 3, "googleMapsUri": "https://maps.google.com/?cid=2"}, {"id": "p2"}]}).encode())

    found = Places("k-123", opener=opener).search("A, Pune")
    assert seen["url"] == "https://places.googleapis.com/v1/places:searchText" and seen["headers"]["x-goog-api-key"] == "k-123"
    assert seen["headers"]["x-goog-fieldmask"] == "places.id,places.displayName,places.formattedAddress,places.rating,places.userRatingCount,places.googleMapsUri"
    assert seen["body"] == {"textQuery": "A, Pune", "pageSize": 3}
    assert found[0]["rating"] == 4.0 and found[1]["rating"] is None and found[1]["name"] == ""

    def failing(req, timeout):
        raise OSError("k-123 leaked in an error")

    with pytest.raises(PlacesError) as e:
        Places("k-123", opener=failing).search("A")
    assert "k-123" not in str(e.value)

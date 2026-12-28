"""Google Places text search, for the public audit.

Google's terms allow only the place ID to be stored, so results are passed straight to the page: nothing here caches, logs or
persists them. The API key stays in the environment and never appears in an error.
"""
import json
import os
import urllib.request

URL = "https://places.googleapis.com/v1/places:searchText"
# The field mask sets what Google bills for: ask only for what the page shows.
FIELDS = "places.id,places.displayName,places.formattedAddress,places.rating,places.userRatingCount,places.googleMapsUri"
MAX_RESULTS = 3


class PlacesError(Exception):
    pass


class Places:
    def __init__(self, api_key: str, *, opener=urllib.request.urlopen, timeout: float = 8.0):
        self._key, self._open, self.timeout = api_key, opener, timeout

    @classmethod
    def from_env(cls) -> "Places | None":
        key = os.environ.get("GOOGLE_PLACES_API_KEY", "").strip()
        return cls(key) if key else None

    def search(self, text: str) -> list[dict]:
        req = urllib.request.Request(URL, data=json.dumps({"textQuery": text, "pageSize": MAX_RESULTS}).encode(),
                                     headers={"Content-Type": "application/json", "X-Goog-Api-Key": self._key, "X-Goog-FieldMask": FIELDS})
        try:
            with self._open(req, timeout=self.timeout) as r:
                places = json.loads(r.read(200_000)).get("places", [])
            return [{"place_id": str(p.get("id", "")), "name": str((p.get("displayName") or {}).get("text", "")),
                     "address": str(p.get("formattedAddress", "")), "rating": p.get("rating"), "review_count": p.get("userRatingCount"),
                     "maps_url": str(p.get("googleMapsUri", ""))} for p in places[:MAX_RESULTS]]
        except Exception as e:      # network, quota, bad key or an unexpected shape: the visitor is told the same thing
            raise PlacesError(f"Places lookup failed ({type(e).__name__})") from None

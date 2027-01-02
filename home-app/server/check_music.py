"""For check-music.sh: each step of music by voice, and where it stops."""
import json
import sys
import urllib.error
import urllib.parse

sys.path.insert(0, "/app")
import around  # noqa: E402
import jetson  # noqa: E402
import voice_music  # noqa: E402

print("1. Switch and account:", voice_music.report())


def ask(what, path):
    try:
        status, data = around.fetch(around.SPOTIFY + path, None, {"Authorization": "Bearer " + around.spotify_token()})
        found = json.loads(data.decode() or "{}")
        lists = {k: [i.get("name") for i in (v.get("items") or []) if i][:3] for k, v in found.items() if isinstance(v, dict) and "items" in v}
        print("  ", what, "HTTP", status, lists or "{} found".format(len(found.get("items") or [])))
    except urllib.error.HTTPError as e:
        print("  ", what, "HTTP", e.code, e.read(300).decode(errors="replace").replace("\n", " "))
    except Exception as e:
        print("  ", what, type(e).__name__, e)


print("2. What Spotify answers:")
ask("search ", "/search?" + urllib.parse.urlencode({"q": "Seedhe Maut", "type": "track,album,playlist", "limit": 10}))
ask("own playlists", "/me/playlists?limit=50&offset=0")
print("3. What SARA would choose:")
for name, kind in (("Seedhe Maut", None), ("Seedhe Maut", "playlist"), ("Seedhe Maut", "artist"), ("Nanchaku", "song")):
    try:
        got = voice_music.find(None, {"name": name, "kind": kind})
        print("  ", name, kind, "->", got["kind"], "|", got["title"], "|", got["by"])
    except Exception as e:
        print("  ", name, kind, "->", type(e).__name__, e)
print("4. The last things said, and what the Jetson made of them:")
try:
    said = jetson.ask("GET", "/voice/history", timeout=15)
    for row in sorted(said, key=lambda r: r["id"])[-10:]:
        did = [{k: a.get(k) for k in ("kind", "name", "category") if a.get(k)} for a in row.get("actions") or []]
        print("  ", str(row["created_at"])[11:19], "|", row["text"], "|", did, "|", row["reply"][:90], "|", row.get("model_id"))
except Exception as e:
    print("  ", type(e).__name__, e)

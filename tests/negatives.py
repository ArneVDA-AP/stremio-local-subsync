"""Score every wrong film/subtitle pair with the saved speech windows, to place the acceptance threshold."""
import pickle, sys
import numpy as np
from subsync import align, stremio
from subsync.server import _fetch
from subsync.subtitles import parse
from tests.bench import BASE, CACHE, FILMS, errors_by_text
import statistics, urllib.parse
align.MIN_Z = 0
subs = {}
store = CACHE / "subs.pickle"
if store.exists(): subs = pickle.loads(store.read_bytes())
else:
    for n,(imdb,_,t) in FILMS.items():
        subs[n] = [("truth", _fetch(BASE + urllib.parse.quote(t)))]
        for s in stremio.ask_addon({"base":"https://opensubtitles-v3.strem.io","types":[],"idPrefixes":[]},"movie",imdb,"")[:40:2]:
            try: subs[n].append((s["lang"]+s["id"], _fetch(s["url"])))
            except Exception: pass
    store.write_bytes(pickle.dumps(subs))
neg, pos = [], []
for n in FILMS:
    w = sorted(pickle.loads((CACHE/f"{n}.pickle").read_bytes())["windows"].values(), key=lambda w: w.start)
    truth = parse(subs[n][0][1])
    for m in FILMS:
        for name, raw in subs[m]:
            try: cues = parse(raw)
            except Exception: continue
            for k in (w, w[::2]):
                f = align.fit(k, cues)
                if m != n: neg.append((round(f.z,1), len(k), n, m, name, len(f.pieces)))
                elif k is w:
                    e = errors_by_text(align.apply(cues, align.Fit(True,f.z,f.ratio,f.pieces)), truth)
                    pos.append((round(f.z,1), n, name, len(f.pieces), round(f.ratio,4), round(statistics.median(map(abs,e)),2) if len(e)>7 else None))
neg.sort(reverse=True); pos.sort()
print("negatives", len(neg), neg[:12]); print("percentiles", np.percentile([x[0] for x in neg],[50,95,99,100]))
print("lowest right-film scores (score, film, sub, pieces, ratio, median error by words):")
for p in pos[:32]: print(p)
print(len(pos))
